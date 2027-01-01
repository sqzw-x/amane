"""配置 API 端点的集成测试"""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from amane.config import HotSettings
from amane.net import backends
from tests.api.conftest import hot_for_tests

if TYPE_CHECKING:
    from httpx2 import AsyncClient


class TestConfigHttp:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_patch_schema(self, client: AsyncClient):
        resp = await client.get("config")
        assert resp.status_code == 200
        assert HotSettings.model_validate(resp.json()) == hot_for_tests()
        data = resp.json()
        assert isinstance(data["scraping"]["download_resources"], list)
        assert isinstance(data["worker"]["concurrency"], int)
        assert isinstance(data["worker"]["poll_interval"], float)

        schema = await client.get("config/schema")
        assert schema.status_code == 200
        assert schema.json()["type"] == "object"
        assert "properties" in schema.json()

        empty = await client.patch("config", json={})
        assert empty.status_code == 200
        assert HotSettings.model_validate(empty.json()) == hot_for_tests()
        assert (await client.patch("config", json={"worker": {"concurrency": 999}})).status_code == 422

        patched = await client.patch(
            "config",
            json={
                "network": {"proxy": "http://new"},
                "worker": {"concurrency": 8},
                "scraping": {
                    "crop_poster": False,
                    "field_priority": {"actors": ["javdb", "theporndb"]},
                    "field_blacklist": {"title": ["javbus"]},
                },
            },
        )
        assert patched.status_code == 200
        body = patched.json()
        assert body["worker"]["concurrency"] == 8
        assert body["scraping"]["crop_poster"] is False
        assert body["scraping"]["field_priority"]["actors"] == ["javdb", "theporndb"]
        assert body["scraping"]["field_blacklist"]["title"] == ["javbus"]

        await client.patch("config", json={"network": {"proxy": "socks5://test"}})
        got = await client.get("config")
        assert got.json()["network"]["proxy"] == "socks5://test"
        assert got.json()["worker"]["concurrency"] == 8

    @pytest.mark.asyncio(loop_scope="function")
    async def test_feature_tag_name_normalized(self, client: AsyncClient):
        """功能标签名去掉首尾空白; 空名不能表达「关闭」, 直接拒绝."""
        default = await client.get("config")
        assert default.json()["feature_tags"]["favorite"] == "收藏"

        patched = await client.patch("config", json={"feature_tags": {"favorite": "  红心 "}})
        assert patched.status_code == 200
        assert patched.json()["feature_tags"]["favorite"] == "红心"

        for bad in ("", "   ", "\t"):
            assert (await client.patch("config", json={"feature_tags": {"favorite": bad}})).status_code == 422


class TestConfigRebuild:
    """PUT /config 触发 runtime rebuild + event broadcast"""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_triggers_worker_rebuild(self, client: AsyncClient, app):
        old_concurrency = app.state.runtime.worker._concurrency

        resp = await client.patch("config", json={"worker": {"concurrency": 3}})
        assert resp.status_code == 200
        assert resp.json()["worker"]["concurrency"] == 3

        new_concurrency = app.state.runtime.worker._concurrency
        assert new_concurrency == 3
        assert new_concurrency != old_concurrency

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_preserves_worker_functionality(self, client: AsyncClient, safe_path):
        scan_dir = safe_path / "after-rebuild"
        scan_dir.mkdir()

        await client.patch("config", json={"worker": {"concurrency": 5}})

        lib = (await client.post("libraries", json={"path": str(scan_dir)})).json()
        resp = await client.post("tasks", json={"type": "refresh", "library_id": lib["id"]})
        task_id = resp.json()["id"]

        for _ in range(40):
            check = await client.get(f"tasks/{task_id}")
            if check.json()["status"] in ("done", "failed"):
                break
            await asyncio.sleep(0.05)

        final = await client.get(f"tasks/{task_id}")
        assert final.json()["status"] == "done"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_r18_dsn_change_rebuilds_read_engine(self, client: AsyncClient, app):
        runtime = app.state.runtime
        assert runtime.r18_db is None

        resp = await client.patch(
            "config", json={"r18": {"dsn": "postgresql://u:p@127.0.0.1:5432/postgres", "db_name": "r18dev"}}
        )
        assert resp.status_code == 200

        assert runtime.r18_db is not None
        assert runtime.r18_handle is not None
        assert runtime.r18_handle.engine is runtime.r18_db
        crawler = await runtime.factory.get("r18dev")
        assert crawler is not None
        assert crawler._db is runtime.r18_db

    @pytest.mark.asyncio(loop_scope="function")
    async def test_browser_change_rebuilds_pool_and_unrelated_change_keeps_it(self, client: AsyncClient, app):
        runtime = app.state.runtime
        pool = runtime.browser
        assert pool is not None

        resp = await client.patch("config", json={"network": {"browser": {"backend": "solver"}}})
        assert resp.status_code == 200

        rebuilt = runtime.browser
        assert rebuilt is not None
        assert rebuilt is not pool

        # 旧池随使用它的退役 worker 排空后关闭
        await asyncio.gather(*list(runtime._retire_tasks), return_exceptions=True)
        assert pool._closed is True

        resp = await client.patch("config", json={"worker": {"concurrency": 4}})
        assert resp.status_code == 200
        assert runtime.browser is rebuilt
        assert rebuilt._closed is False


class TestConfigBrowserAvailability:
    """浏览器后端可用性只在配置写入时检查本次改动的生效值."""

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("payload", "reason"),
        [
            pytest.param(
                lambda tmp: {"network": {"browser": {"backend": "bsk"}}},
                "未找到 bsk CLI",
                id="bsk-missing-from-path",
            ),
            pytest.param(
                lambda tmp: {"network": {"browser": {"backend": "bsk", "bsk_path": str(tmp / "absent")}}},
                "未找到 bsk CLI",
                id="bsk-declared-path-missing",
            ),
            pytest.param(
                lambda tmp: {"network": {"browser": {"backend": "patchright"}}},
                "未包含 patchright",
                id="module-backend-missing",
            ),
            pytest.param(
                lambda tmp: {"scraping": {"site_config": {"javbus": {"browser_backend": "camoufox"}}}},
                "未包含 camoufox",
                id="site-override-module-missing",
            ),
        ],
    )
    async def test_changed_unavailable_backend_rejected(
        self,
        client: AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        payload: Callable[[Path], dict[str, object]],
        reason: str,
    ):
        monkeypatch.setattr("amane.net.bsk.shutil.which", lambda name: None)
        monkeypatch.setattr(backends, "module_available", lambda module: False)

        resp = await client.patch("config", json=payload(tmp_path))

        assert resp.status_code == 422
        assert reason in resp.json()["detail"]
        config = (await client.get("config")).json()
        assert config["network"]["browser"]["backend"] == "off"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_unavailable_after_save_does_not_block_other_saves(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        monkeypatch.setattr("amane.net.bsk.shutil.which", lambda name: None)
        bsk = tmp_path / "bsk"
        bsk.write_text("", encoding="utf-8")
        selected = await client.patch("config", json={"network": {"browser": {"backend": "bsk", "bsk_path": str(bsk)}}})
        assert selected.status_code == 200
        bsk.unlink()

        unrelated = await client.patch("config", json={"worker": {"concurrency": 4}})

        assert unrelated.status_code == 200
        assert unrelated.json()["worker"]["concurrency"] == 4
        assert unrelated.json()["network"]["browser"]["backend"] == "bsk"

        switched = await client.patch("config", json={"network": {"browser": {"backend": "off"}}})
        assert switched.status_code == 200

    @pytest.mark.asyncio(loop_scope="function")
    async def test_changing_bsk_path_rechecks_selected_bsk(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        monkeypatch.setattr("amane.net.bsk.shutil.which", lambda name: None)
        bsk = tmp_path / "bsk"
        bsk.write_text("", encoding="utf-8")
        selected = await client.patch("config", json={"network": {"browser": {"backend": "bsk", "bsk_path": str(bsk)}}})
        assert selected.status_code == 200

        rejected = await client.patch(
            "config",
            json={"network": {"browser": {"backend": "bsk", "bsk_path": str(tmp_path / "absent")}}},
        )

        assert rejected.status_code == 422
        assert "未找到 bsk CLI" in rejected.json()["detail"]
        config = (await client.get("config")).json()
        assert config["network"]["browser"]["bsk_path"] == str(bsk)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_changing_bsk_path_rechecks_unchanged_site_override(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        monkeypatch.setattr("amane.net.bsk.shutil.which", lambda name: None)
        bsk = tmp_path / "bsk"
        bsk.write_text("", encoding="utf-8")
        selected = await client.patch(
            "config",
            json={
                "network": {"browser": {"bsk_path": str(bsk)}},
                "scraping": {"site_config": {"javbus": {"browser_backend": "bsk"}}},
            },
        )
        assert selected.status_code == 200

        rejected = await client.patch(
            "config",
            json={"network": {"browser": {"backend": "off", "bsk_path": str(tmp_path / "absent")}}},
        )

        assert rejected.status_code == 422
        assert "未找到 bsk CLI" in rejected.json()["detail"]
