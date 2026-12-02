"""/presets 端点测试: 类型注册、内容校验、引用失效与删除阻断."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from amane.organize.path_templates import VIDEO_TEMPLATE_DEFAULT

if TYPE_CHECKING:
    from pathlib import Path

    from httpx2 import AsyncClient


async def _create(client: AsyncClient, name: str, content: dict[str, object]) -> dict[str, object]:
    response = await client.post("presets", json={"kind": "output_templates", "name": name, "content": content})
    assert response.status_code == 201, response.text
    return response.json()


class TestPresetCrud:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_list_patch_delete(self, client: AsyncClient):
        assert (await client.get("presets")).json()["items"] == []

        created = await _create(client, "动漫", {"video": "{studio}/{number}/{number}.mp4"})
        assert created["id"] == "output_templates.1"
        assert created["kind"] == "output_templates"
        # 存储稀疏 (与 TOML 同口径), 响应补全: 每个使用方拿到的是完整取值.
        assert isinstance(created["content"], dict)
        content: dict[str, str] = created["content"]
        assert content["video"] == "{studio}/{number}/{number}.mp4"
        assert content["thumb"] == "{link_dir}/thumb.jpg"
        assert len(content) == 9

        renamed = await client.patch(f"presets/{created['id']}", json={"name": "动漫模板"})
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "动漫模板"
        assert renamed.json()["id"] == created["id"]

        assert (await client.delete(f"presets/{created['id']}")).status_code == 204
        assert (await client.get("presets")).json()["items"] == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_kinds_carry_schema(self, client: AsyncClient):
        kinds = (await client.get("presets/kinds")).json()
        assert [kind["key"] for kind in kinds] == ["output_templates", "llm_endpoint"]
        assert kinds[0]["content_schema"]["properties"]["video"]["type"] == "string"
        assert kinds[1]["content_schema"]["properties"]["api_key"]["anyOf"] == [
            {"type": "string"},
            {"type": "null"},
        ]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_kinds_carry_defaults(self, client: AsyncClient):
        """新建预设的初值来自这里: 空对象会让用户从空白表单填, 默认值才是可用起点."""
        kinds = {kind["key"]: kind for kind in (await client.get("presets/kinds")).json()}
        templates = kinds["output_templates"]["defaults"]
        assert templates["video"] == VIDEO_TEMPLATE_DEFAULT
        # 九个模板项都非空, 初值即实际生效值, 用户新建后不必再逐项补.
        assert set(templates) == {
            "video",
            "thumb",
            "poster",
            "fanart",
            "extrafanart",
            "extrafanart_name",
            "nfo",
            "trailer",
            "subtitle",
        }

        endpoint = kinds["llm_endpoint"]["defaults"]
        assert endpoint["api_type"] == "chat"
        assert endpoint["base_url"] == "https://api.openai.com/v1"
        # 凭据没有默认值, 不能让空串混进初值.
        assert "api_key" not in endpoint

    @pytest.mark.asyncio(loop_scope="function")
    async def test_defaults_are_valid_content(self, client: AsyncClient):
        """默认值必须能直接写入: 否则「从默认值新建」会立刻被 422 拒绝."""
        for kind in (await client.get("presets/kinds")).json():
            response = await client.post(
                "presets",
                json={"kind": kind["key"], "name": f"默认 {kind['key']}", "content": kind["defaults"]},
            )
            assert response.status_code == 201, response.text

    @pytest.mark.asyncio(loop_scope="function")
    async def test_unknown_kind_rejected(self, client: AsyncClient):
        response = await client.post("presets", json={"kind": "nope", "name": "x", "content": {}})
        assert response.status_code == 422
        assert "未知的预设类型" in response.text

    @pytest.mark.asyncio(loop_scope="function")
    async def test_invalid_content_rejected(self, client: AsyncClient):
        response = await client.post(
            "presets",
            json={"kind": "output_templates", "name": "x", "content": {"video": "{number}].mp4"}},
        )
        assert response.status_code == 422
        assert (await client.get("presets")).json()["items"] == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_patch_missing_preset(self, client: AsyncClient):
        assert (await client.patch("presets/output_templates.9", json={"name": "x"})).status_code == 404


class TestPresetLifecycle:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_library_round_trips_ref_and_reports_usage(self, client: AsyncClient, repo: object, safe_path: Path):
        preset = await _create(client, "动漫", {"video": "{studio}/{number}/{number}.mp4"})
        target = safe_path / "ref-lib"
        target.mkdir()

        created = await client.post(
            "libraries",
            json={
                "path": str(target),
                "scan": False,
                "templates": {"kind": "output_templates", "id": preset["id"]},
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        # 读取侧: 引用形态给出 ID 与展示名, 不回传展开后的值.
        assert body["templates"]["preset"] == {"id": preset["id"], "name": "动漫"}
        assert body["templates"]["templates"] is None

        expected = {"target": "library", "name": "ref-lib", "field": "templates"}
        usage = (await client.get(f"presets/{preset['id']}/usage")).json()
        assert usage == [expected]

        # 列表接口一次带回引用方, 前端不需要逐个请求.
        listed = (await client.get("presets")).json()["items"]
        assert listed[0]["usage"] == [expected]

        blocked = await client.delete(f"presets/{preset['id']}")
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["usages"] == [expected]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_library_rejects_unknown_ref(self, client: AsyncClient, safe_path: Path):
        target = safe_path / "bad-ref"
        target.mkdir()
        response = await client.post(
            "libraries",
            json={
                "path": str(target),
                "scan": False,
                "templates": {"kind": "output_templates", "id": "output_templates.99"},
            },
        )
        assert response.status_code == 422
        assert "不存在" in response.text

    @pytest.mark.asyncio(loop_scope="function")
    async def test_library_resolves_ref_on_read(self, client: AsyncClient, safe_path: Path):
        preset = await _create(client, "动漫", {"video": "{studio}/{number}/{number}.mp4"})
        target = safe_path / "resolved"
        target.mkdir()
        created = await client.post(
            "libraries",
            json={
                "path": str(target),
                "scan": False,
                "templates": {"kind": "output_templates", "id": preset["id"]},
            },
        )
        assert created.status_code == 201

        # 改预设后, 引用方下次读库即拿到新值; 引用关系本身不变.
        await client.patch(f"presets/{preset['id']}", json={"content": {"video": "{number}.mp4"}})
        detail = (await client.get(f"libraries/{created.json()['id']}")).json()
        assert detail["templates"]["preset"]["id"] == preset["id"]

        # 断开引用后该库持有本地结构体, 不再随预设变化.
        detached = await client.patch(
            f"libraries/{created.json()['id']}",
            json={"templates": {"video": "{number}/{number}.mp4"}},
        )
        assert detached.status_code == 200
        assert detached.json()["templates"]["preset"] is None
        assert detached.json()["templates"]["templates"]["video"] == "{number}/{number}.mp4"
