"""/metadata HTTP 接线: 状态码、JSON 形状、422. 列表筛选/级联删除见 tests/db; 合并规则见 tests/aggregate."""

from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from PIL import Image
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from amane.db.models import FacetKind, MediaFileStatus, Metadata, TaskType
from amane.enums import ActorGender

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from httpx2 import AsyncClient

    from amane.db.repository import Repository


@pytest_asyncio.fixture(autouse=True)
async def _seed_library(repo: Repository) -> None:
    """FK 约束要求归属库存在; 这些测试以 library_id=1 创建 MediaFile."""
    if await repo.get_library(1) is None:
        await repo.create_library(name="default", path="/")


_FILTER_LIMIT_CASES = [
    ({"actor_id": list(range(101)), "match_any": "actor"}, 422, "actor_id"),
    ({"actor_id": list(range(100)), "tag_id": list(range(100)), "director_id": [1]}, 422, "合计"),
    ({"actor_id": [*range(100), 1], "match_any": "actor"}, 200, None),
]


class TestMetadataHttp:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_filter_query(self, client: AsyncClient, repo: Repository) -> None:
        for params, status, detail_part in _FILTER_LIMIT_CASES:
            response = await client.get("metadata", params=params)
            assert response.status_code == status, (params, response.json())
            if detail_part is not None:
                assert detail_part in response.json()["detail"]

        invalid = await client.get("metadata", params={"match_any": ["actor", "studio"]})
        assert invalid.status_code == 422
        error = invalid.json()["detail"][0]
        assert error["loc"] == ["query", "match_any", 1]
        assert error["input"] == "studio"

        await repo.upsert_metadata(number="MATCH-001", actors=["Alice"], tags=["t1"])
        await repo.upsert_metadata(number="MATCH-002", actors=["Bob"], tags=["t2"])
        actors, _ = await repo.list_facets(FacetKind.ACTOR)
        tags, _ = await repo.list_facets(FacetKind.TAG)
        page = await client.get(
            "metadata",
            params={
                "actor_id": [actor.id for actor in actors],
                "tag_id": [tag.id for tag in tags],
                "match_any": ["actor", "tag", "actor"],
                "sort_by": "number",
                "order": "asc",
                "offset": 1,
                "limit": 1,
            },
        )
        assert page.status_code == 200
        body = page.json()
        assert body["total"] == 2
        assert [item["number"] for item in body["items"]] == ["MATCH-002"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_item_omits_raw_and_field_sources(self, client: AsyncClient, repo: Repository):
        """列表项是精简模型, raw / field_sources 只在详情返回; 聚合字段仍在."""
        meta = await repo.upsert_metadata(
            number="SLIM-001",
            title="Slim",
            raw={"javdb": {"title": "Slim"}},
            field_sources={"title": "javdb"},
        )
        assert meta.id is not None

        listed = (await client.get("metadata?search=SLIM-001")).json()["items"][0]
        assert "raw" not in listed
        assert "field_sources" not in listed
        assert listed["file_count"] == 0
        assert "file_phase" in listed
        assert listed["locked_fields"] == []

        detail = (await client.get(f"metadata/{meta.id}")).json()["metadata"]
        assert detail["raw"] == {"javdb": {"title": "Slim"}}
        assert detail["field_sources"] == {"title": "javdb"}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_phase_comes_from_number_without_files(self, client: AsyncClient, repo: Repository):
        """有码 / 无码取番号类别: 没有挂载文件也亮, 无码再并上文件的无码标记."""
        uncensored = await repo.upsert_metadata(number="HEYZO-1234")
        marked = await repo.upsert_metadata(number="MIDV-002")
        assert uncensored.id is not None and marked.id is not None
        media = await repo.create_media_file(library_id=1, path="/video/MIDV-002-无码.mp4")
        assert media.id is not None
        await repo.update_media_file(media.id, metadata_id=marked.id)

        listed = await client.get("metadata?sort_by=number&order=asc")
        items = {item["number"]: item for item in listed.json()["items"]}
        assert items["HEYZO-1234"]["file_count"] == 0
        assert items["HEYZO-1234"]["file_phase"] == {
            "has_subtitle": False,
            "censored": False,
            "uncensored": True,
            "mosaics": [],
            "definition": None,
        }
        assert items["MIDV-002"]["file_phase"]["censored"] is True
        assert items["MIDV-002"]["file_phase"]["uncensored"] is True
        assert items["MIDV-002"]["file_phase"]["mosaics"] == ["uncensored"]

        detail = await client.get(f"metadata/{uncensored.id}")
        assert detail.json()["metadata"]["file_phase"]["uncensored"] is True
        assert detail.json()["files"] == []

        uncensored_filtered = await client.get("metadata?uncensored=true")
        assert {item["number"] for item in uncensored_filtered.json()["items"]} == {"HEYZO-1234", "MIDV-002"}
        by_type = await client.get("metadata?content_type=uncensored")
        assert [item["number"] for item in by_type.json()["items"]] == ["HEYZO-1234"]
        by_mosaic = await client.get("metadata?mosaic=uncensored")
        assert [item["number"] for item in by_mosaic.json()["items"]] == ["MIDV-002"]
        assert (await client.get("metadata?mosaic=censored")).status_code == 422

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_detail_update_delete(self, client: AsyncClient, repo: Repository):
        empty = await client.get("metadata")
        assert empty.status_code == 200
        assert empty.json()["items"] == []
        assert empty.json()["total"] == 0
        assert (await client.get("metadata?definition=bogus")).status_code == 422

        meta = await repo.upsert_metadata(
            number="ABC-001",
            title="Test",
            actors=["Mei", "MaleA"],
            actor_genders={"Mei": ActorGender.FEMALE},
        )
        assert meta.id is not None
        media = await repo.create_media_file(library_id=1, path="/video/MIDV-001-C.mp4", number="ABC-001")
        assert media.id is not None
        await repo.update_media_file(media.id, status=MediaFileStatus.SCRAPED, metadata_id=meta.id)

        listed = await client.get("metadata?search=ABC")
        assert listed.status_code == 200
        item = listed.json()["items"][0]
        assert item["file_count"] == 1
        assert item["file_phase"]["has_subtitle"] is True

        detail = await client.get(f"metadata/{meta.id}")
        assert detail.status_code == 200
        body = detail.json()
        assert body["metadata"]["title"] == "Test"
        assert len(body["files"]) == 1
        assert body["actor_genders"] == {"Mei": "female", "MaleA": "unknown"}
        assert set(body["actor_ids"]) == {"Mei", "MaleA"}
        assert (await client.get("metadata/9999")).status_code == 404

        ok = await client.patch(f"metadata/{meta.id}", json={"release": "2020-01-15T00:00:00Z"})
        assert ok.status_code == 200
        assert ok.json()["release"] == "2020-01-15"
        assert (await client.patch(f"metadata/{meta.id}", json={"release": "not-a-date"})).status_code == 422

        urls = await client.patch(
            f"metadata/{meta.id}",
            json={
                "poster_urls": ["https://a/p.jpg", "https://b/p.jpg"],
                "scores": {"javdb": 4.5},
                "external_ids": {"javdb": "abc"},
            },
        )
        assert urls.status_code == 200
        data = urls.json()
        assert data["poster_urls"] == ["https://a/p.jpg", "https://b/p.jpg"]
        assert data["poster_url"] == "https://a/p.jpg"
        assert data["score"] == 4.5
        assert (await client.patch("metadata/9999", json={"title": "X"})).status_code == 404
        assert (await client.patch(f"metadata/{meta.id}", json={})).status_code == 422
        extra = await client.patch(f"metadata/{meta.id}", json={"title": "New", "unknown_field": "ignored"})
        assert extra.status_code == 200
        assert extra.json()["title"] == "New"
        for bad_payload in ({"runtime": "not_an_int"}, {"actors": "not_a_list"}):
            assert (await client.patch(f"metadata/{meta.id}", json=bad_payload)).status_code == 422

        deleted = await client.delete(f"metadata/{meta.id}")
        assert deleted.status_code == 204
        assert (await client.delete("metadata/9999")).status_code == 404

    @pytest.mark.asyncio(loop_scope="function")
    async def test_detail_file_rows_carry_derived_phase(self, client: AsyncClient, repo: Repository):
        """详情里的文件行与条目相位同源: 有码条目的文件行带 censored, 带无码标记的再带 uncensored."""
        meta = await repo.upsert_metadata(number="MIDV-123")
        assert meta.id is not None
        plain = await repo.create_media_file(library_id=1, path="/video/MIDV-123.mp4", metadata_id=meta.id)
        marked = await repo.create_media_file(library_id=1, path="/video/MIDV-124-无码.mp4", metadata_id=meta.id)
        assert plain.id is not None and marked.id is not None

        detail = await client.get(f"metadata/{meta.id}")
        rows = {row["id"]: row for row in detail.json()["files"]}
        assert (rows[plain.id]["censored"], rows[plain.id]["uncensored"]) == (True, False)
        assert (rows[marked.id]["censored"], rows[marked.id]["uncensored"]) == (False, True)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_sort_by_score(self, client: AsyncClient, repo: Repository):
        """HTTP 接线: 接受 score 排序, 响应 score 是 scores 首值而非最大值; 未知排序字段 422."""
        await repo.upsert_metadata(number="S-1", title="One", scores={"a": 1.0, "b": 4.5})

        listed = await client.get("metadata?sort_by=score&order=desc")
        assert listed.status_code == 200
        assert [i["score"] for i in listed.json()["items"]] == [1.0]
        assert (await client.get("metadata?sort_by=bogus")).status_code == 422

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_random_sort_stable_per_seed(self, client: AsyncClient, repo: Repository):
        """随机排序按种子固定顺序: 同种子分页可拼接, 换种子换顺序, 缺种子 422."""
        for index in range(1, 25):
            await repo.upsert_metadata(number=f"RND-{index:03d}")

        full = await client.get("metadata?sort_by=random&seed=123&limit=24")
        assert full.status_code == 200
        order = [item["number"] for item in full.json()["items"]]
        assert len(order) == 24
        assert order != sorted(order)

        again = await client.get("metadata?sort_by=random&seed=123&limit=24")
        assert [item["number"] for item in again.json()["items"]] == order

        page1 = await client.get("metadata?sort_by=random&seed=123&limit=10")
        page2 = await client.get("metadata?sort_by=random&seed=123&limit=10&offset=10")
        assert [i["number"] for i in page1.json()["items"]] + [i["number"] for i in page2.json()["items"]] == order[:20]

        other = await client.get("metadata?sort_by=random&seed=124&limit=24")
        assert [item["number"] for item in other.json()["items"]] != order
        assert (await client.get("metadata?sort_by=random")).status_code == 422
        assert full.json()["total"] == 24

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_random_sort_contract(self, client: AsyncClient, repo: Repository):
        """随机排序的契约: 忽略升降序, 种子是 32 位无符号, 语义检索接管时不要求种子."""
        await repo.upsert_metadata(number="RND-C-001")
        await repo.upsert_metadata(number="RND-C-002")

        ascending = await client.get("metadata?sort_by=random&seed=123&order=asc")
        descending = await client.get("metadata?sort_by=random&seed=123&order=desc")
        assert [i["number"] for i in ascending.json()["items"]] == [i["number"] for i in descending.json()["items"]]

        assert (await client.get("metadata?sort_by=random&seed=-1")).status_code == 422
        assert (await client.get("metadata?sort_by=random&seed=4294967296")).status_code == 422
        for boundary in (0, 4294967295):
            assert (await client.get(f"metadata?sort_by=random&seed={boundary}")).status_code == 200

        # 语义参数出现时排序被接管, 种子即使缺失也不构成错误.
        assert (await client.get("metadata?sort_by=random&semantic_query=test")).status_code != 422

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_random_sort_empty_library(self, client: AsyncClient):
        """空库随机排序返回空集而不是错误."""
        empty = await client.get("metadata?sort_by=random&seed=7")
        assert empty.status_code == 200
        assert empty.json()["items"] == []
        assert empty.json()["total"] == 0

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_vr_filter_and_field(self, client: AsyncClient, repo: Repository):
        """HTTP 接线: vr 三态筛选与响应字段同源; 非法取值 422, 且不成为可写字段."""
        await repo.upsert_metadata(number="VR-001", tags=["VR"])
        await repo.upsert_metadata(number="MIDV-123", tags=["単体作品"])

        listed = await client.get("metadata?vr=true&sort_by=number&order=asc")
        assert listed.status_code == 200
        assert [(i["number"], i["vr"]) for i in listed.json()["items"]] == [("VR-001", True)]
        only_2d = await client.get("metadata?vr=false&sort_by=number&order=asc")
        assert [(i["number"], i["vr"]) for i in only_2d.json()["items"]] == [("MIDV-123", False)]
        both = await client.get("metadata?sort_by=number&order=asc")
        assert [i["vr"] for i in both.json()["items"]] == [False, True]

        assert (await client.get("metadata?vr=bogus")).status_code == 422
        assert "vr" not in (await client.get("metadata/schema")).json()["properties"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_library_filter(self, client: AsyncClient, repo: Repository):
        """HTTP 接线: library_id 可重复, 多库取并集; 非法 id 422."""
        second = await repo.create_library(name="second", path="/second")
        assert second.id is not None
        in_first = await repo.upsert_metadata(number="LIB-FIRST")
        in_second = await repo.upsert_metadata(number="LIB-SECOND")
        assert in_first.id is not None and in_second.id is not None
        await repo.create_media_file(library_id=1, path="/lib/first.mp4", metadata_id=in_first.id)
        await repo.create_media_file(library_id=second.id, path="/lib/second.mp4", metadata_id=in_second.id)

        first = await client.get("metadata", params={"library_id": 1, "sort_by": "number", "order": "asc"})
        assert first.status_code == 200
        assert [i["number"] for i in first.json()["items"]] == ["LIB-FIRST"]

        both = await client.get(
            "metadata",
            params=[("library_id", 1), ("library_id", second.id), ("sort_by", "number"), ("order", "asc")],
        )
        assert both.status_code == 200
        assert [i["number"] for i in both.json()["items"]] == ["LIB-FIRST", "LIB-SECOND"]

        assert (await client.get("metadata?library_id=abc")).status_code == 422

    @pytest.mark.asyncio(loop_scope="function")
    async def test_schema_includes_editable_fields(self, client: AsyncClient):
        resp = await client.get("metadata/schema")
        assert resp.status_code == 200
        props = resp.json()["properties"]
        for key in ("title", "actors", "poster_urls", "scores", "external_ids", "source_urls"):
            assert key in props
        # 锁列由 PUT /locks 管理, 不经 PATCH 写入.
        assert "locked_fields" not in props

    @pytest.mark.asyncio(loop_scope="function")
    async def test_merge_http(self, client: AsyncClient, repo: Repository):
        meta = await repo.upsert_metadata(
            number="ABC-001",
            title="javdb title",
            field_sources={"title": "javdb"},
            raw={"javdb": {"title": "javdb title"}, "dmm": {"title": "dmm title"}},
        )
        assert meta.id is not None
        resp = await client.post(f"metadata/{meta.id}/merge", json={"selections": {"title": "dmm"}})
        assert resp.status_code == 200
        assert resp.json()["title"] == "dmm title"
        assert resp.json()["field_sources"]["title"] == "dmm"
        assert resp.json()["locked_fields"] == ["title"]

        none_meta = await repo.upsert_metadata(
            number="ABC-004", field_sources={"title": "javdb"}, raw={"javdb": {"title": None}}
        )
        assert none_meta.id is not None
        assert (
            await client.post(f"metadata/{none_meta.id}/merge", json={"selections": {"title": "javdb"}})
        ).status_code == 400
        assert (await client.post(f"metadata/{meta.id}/merge", json={"selections": {}})).status_code == 400
        assert (await client.post("metadata/9999/merge", json={"selections": {"title": "javdb"}})).status_code == 404
        bad = await client.post(f"metadata/{meta.id}/merge", json={"selections": {"title": "nonexistent"}})
        assert bad.status_code == 422
        assert "nonexistent" in bad.json()["detail"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_merge_entries_http(self, client: AsyncClient, repo: Repository):
        target = await repo.upsert_metadata(number="MRG-100", title="target", raw={"javdb": {"title": "target"}})
        source = await repo.upsert_metadata(number="MRG-0100", title="source", raw={"dmm": {"title": "source"}})
        assert target.id is not None and source.id is not None

        resp = await client.post(
            "metadata/merge-entries",
            json={"target_id": target.id, "source_ids": [source.id, source.id]},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == target.id
        assert body["title"] == "target"
        assert body["raw"] == {"javdb": {"title": "target"}, "dmm": {"title": "source"}}
        assert (await client.get(f"metadata/{source.id}")).status_code == 404

        extra = await repo.upsert_metadata(number="MRG-200")
        assert extra.id is not None
        empty = await client.post("metadata/merge-entries", json={"target_id": target.id, "source_ids": []})
        assert empty.status_code == 422
        assert (
            await client.post("metadata/merge-entries", json={"target_id": 9999, "source_ids": [extra.id]})
        ).status_code == 404
        assert (
            await client.post("metadata/merge-entries", json={"target_id": target.id, "source_ids": [target.id]})
        ).status_code == 400
        missing = await client.post("metadata/merge-entries", json={"target_id": target.id, "source_ids": [9999]})
        assert missing.status_code == 400
        assert "9999" in missing.json()["detail"]
        assert (await client.get(f"metadata/{extra.id}")).status_code == 200

    @pytest.mark.asyncio(loop_scope="function")
    async def test_merge_entries_rescrape_http(self, client: AsyncClient, repo: Repository):
        alone = await repo.upsert_metadata(number="MRG-300", raw={"javdb": {"title": "target"}})
        gone = await repo.upsert_metadata(number="MRG-0300", raw={"dmm": {"title": "source"}})
        assert alone.id is not None and gone.id is not None

        defaults = await client.post("metadata/merge-entries", json={"target_id": alone.id, "source_ids": [gone.id]})
        assert defaults.status_code == 200
        assert await repo.list_tasks(task_types=[TaskType.SCRAPE]) == []

        target = await repo.upsert_metadata(number="MRG-301", raw={"javdb": {"title": "target"}})
        source = await repo.upsert_metadata(number="MRG-0301", raw={"dmm": {"title": "source"}})
        assert target.id is not None and source.id is not None

        resp = await client.post(
            "metadata/merge-entries",
            json={"target_id": target.id, "source_ids": [source.id], "rescrape": True},
        )
        assert resp.status_code == 200
        tasks = await repo.list_tasks(task_types=[TaskType.SCRAPE])
        assert len(tasks) == 1
        assert tasks[0].payload["number"] == target.number
        assert tasks[0].payload["content_type"] == target.content_type.value
        assert set(tasks[0].payload["use_cache"]) == {"metadata", "trans"}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_crop_poster_http(self, client: AsyncClient, repo: Repository, app: FastAPI):
        meta = await repo.upsert_metadata(
            number="CROP-001", thumb_urls=["https://example.com/t.jpg"], poster_urls=["https://example.com/old-p.jpg"]
        )
        assert meta.id is not None

        async def fake_download(url: str, dest: Path, **kwargs: object) -> bool:
            dest.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (800, 538), "blue").save(dest)
            return True

        async def fake_resolve(url: str, **kwargs: object) -> str:
            return url

        app.state.runtime.web_client.download = fake_download  # type: ignore[method-assign]
        app.state.runtime.web_client.resolve_final_url = fake_resolve  # type: ignore[method-assign]

        resp = await client.post(
            f"metadata/{meta.id}/crop-poster", json={"left": 421, "top": 0, "right": 800, "bottom": 538}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["poster_urls"]) == 1
        assert data["poster_urls"][0].startswith("/api/resources/")
        assert data["thumb_urls"] == ["https://example.com/t.jpg"]
        # 裁切写入 poster_urls 并自动锁定.
        assert data["locked_fields"] == ["poster_urls"]

        # 顺时针 90° 后宽高互换: 同一份封面换角度得到另一份派生结果
        rotated = await client.post(
            f"metadata/{meta.id}/crop-poster",
            json={"left": 0, "top": 0, "right": 538, "bottom": 538, "rotation": 90},
        )
        assert rotated.status_code == 200
        assert rotated.json()["poster_urls"] != data["poster_urls"]
        # 按未旋转尺寸的框在旋转后越界
        assert (
            await client.post(
                f"metadata/{meta.id}/crop-poster",
                json={"left": 0, "top": 0, "right": 800, "bottom": 538, "rotation": 90},
            )
        ).status_code == 400
        assert (
            await client.post(
                f"metadata/{meta.id}/crop-poster",
                json={"left": 0, "top": 0, "right": 538, "bottom": 538, "rotation": 45},
            )
        ).status_code == 422

        no_thumb = await repo.upsert_metadata(number="CROP-003", poster_urls=["https://example.com/p.jpg"])
        assert no_thumb.id is not None
        missing_thumb = await client.post(
            f"metadata/{no_thumb.id}/crop-poster", json={"left": 0, "top": 0, "right": 10, "bottom": 10}
        )
        assert missing_thumb.status_code == 400
        assert "封面" in missing_thumb.json()["detail"]

        inverted = await client.post(
            f"metadata/{meta.id}/crop-poster", json={"left": 100, "top": 0, "right": 50, "bottom": 100}
        )
        assert inverted.status_code == 422
        assert (
            await client.post("metadata/99999/crop-poster", json={"left": 0, "top": 0, "right": 10, "bottom": 10})
        ).status_code == 404

    @pytest.mark.asyncio(loop_scope="function")
    async def test_locks_http(self, client: AsyncClient, repo: Repository):
        meta = await repo.upsert_metadata(number="LOCK-101", title="X")
        assert meta.id is not None

        locked = await client.put(f"metadata/{meta.id}/locks", json={"fields": ["title", "poster_urls"]})
        assert locked.status_code == 200
        assert set(locked.json()["locked_fields"]) == {"title", "poster_urls"}

        # 重复值按集合去重, 顺序稳定.
        dup = await client.put(f"metadata/{meta.id}/locks", json={"fields": ["poster_urls", "title", "title"]})
        assert dup.status_code == 200
        assert dup.json()["locked_fields"] == ["title", "poster_urls"]

        # 手动 PATCH 无视锁, 并把写入字段并入锁.
        patched = await client.patch(f"metadata/{meta.id}", json={"title": "Manual"})
        assert patched.status_code == 200
        assert patched.json()["title"] == "Manual"
        assert set(patched.json()["locked_fields"]) == {"title", "poster_urls"}

        # 自动刮削写入跳过锁定字段, 未锁定字段正常更新.
        updated = await repo.upsert_metadata(number="LOCK-101", title="Scraped", actors=["A"])
        assert updated.title == "Manual"
        body = (await client.get(f"metadata/{meta.id}")).json()["metadata"]
        assert body["actors"] == ["A"]

        cleared = await client.put(f"metadata/{meta.id}/locks", json={"fields": []})
        assert cleared.status_code == 200
        assert cleared.json()["locked_fields"] == []

        bad = await client.put(f"metadata/{meta.id}/locks", json={"fields": ["bogus"]})
        assert bad.status_code == 422
        assert (await client.put("metadata/9999/locks", json={"fields": []})).status_code == 404

    @pytest.mark.asyncio(loop_scope="function")
    async def test_response_drops_unknown_locked_values(self, client: AsyncClient, repo: Repository):
        """库内非法存量锁值不使读路径 500, 并去重."""
        meta = await repo.upsert_metadata(number="LOCK-102")
        assert meta.id is not None
        async with repo._session() as session:
            row = await session.get(Metadata, meta.id)
            assert row is not None
            row.locked_fields = ["title", "title", "bogus"]
            session.add(row)
            await session.commit()

        detail = await client.get(f"metadata/{meta.id}")
        assert detail.status_code == 200
        assert detail.json()["metadata"]["locked_fields"] == ["title"]

        listed = await client.get("metadata?search=LOCK-102")
        assert listed.status_code == 200
        assert listed.json()["items"][0]["locked_fields"] == ["title"]


class TestMetadataPatch:
    """PATCH 只写显式提供的字段: 省略键不改, 可空列给 null 即清空."""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_writes_only_given_fields(self, client: AsyncClient, repo: Repository):
        cases = [
            ({"title": "新标题"}, {"title": "新标题", "studio": "原片商"}),
            ({"title": None}, {"title": None, "studio": "原片商"}),
            ({"studio": None}, {"studio": None, "title": "原标题"}),
            ({"release": None}, {"release": None}),
        ]
        for index, (payload, expected) in enumerate(cases):
            meta = await repo.upsert_metadata(
                number=f"PATCH-W-{index}", title="原标题", studio="原片商", release="2020-01-15"
            )
            assert meta.id is not None

            resp = await client.patch(f"metadata/{meta.id}", json=payload)
            assert resp.status_code == 200
            detail = (await client.get(f"metadata/{meta.id}")).json()["metadata"]
            for field, value in expected.items():
                assert detail[field] == value, (payload, field)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_rejects_empty_body_and_invalid_values(self, client: AsyncClient, repo: Repository):
        """number 不在可写字段集内, 其显式 null 落到「没有需要修改的字段」; actors 等非空列由派生模型拒绝."""
        meta = await repo.upsert_metadata(number="PATCH-R", title="原标题")
        assert meta.id is not None

        for payload in ({}, {"number": None}, {"actors": None}, {"release": 20200101}):
            resp = await client.patch(f"metadata/{meta.id}", json=payload)
            assert resp.status_code == 422, payload
        detail = (await client.get(f"metadata/{meta.id}")).json()["metadata"]
        assert detail["title"] == "原标题"


class TestMetadataTranslate:
    """POST /metadata/translate 按需翻译单个编辑字段."""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_translate_validation_gating_and_results(
        self, app: FastAPI, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 1. 非法字段或入参形态错误 → 422
        bad_payloads: list[dict[str, object]] = [
            {"field": "release", "text": "2024-01-01"},
            {"field": "runtime", "text": "120"},
            {"field": "score", "text": "9.0"},
            {"field": "poster_urls", "items": ["https://example.com/a.jpg"]},
            {"field": "title", "items": ["a"]},
            {"field": "title"},
            {"field": "tags", "text": "a, b"},
            {"field": "tags"},
        ]
        for payload in bad_payloads:
            resp = await client.post("metadata/translate", json=payload)
            assert resp.status_code == 422, payload

        # 2. 未启用 / 缺密钥 / 缺模型 → 503
        disabled = await client.post("metadata/translate", json={"field": "title", "text": "Hello"})
        assert disabled.status_code == 503
        assert "未启用" in disabled.json()["detail"]

        assert (await client.patch("config", json={"llm": {"enabled": True}})).status_code == 200
        no_key = await client.post("metadata/translate", json={"field": "title", "text": "Hello"})
        assert no_key.status_code == 503
        assert "密钥" in no_key.json()["detail"]

        assert (
            await client.patch("config", json={"llm": {"enabled": True, "api_key": "test-key", "model": ""}})
        ).status_code == 200
        no_model = await client.post("metadata/translate", json={"field": "title", "text": "Hello"})
        assert no_model.status_code == 503
        assert "模型" in no_model.json()["detail"]

        # 3. 完整配置后走热重载重建的 translator: 用 FunctionModel 替代出网请求
        assert (
            await client.patch(
                "config",
                json={"llm": {"enabled": True, "api_key": "test-key", "model": "test-model", "rate_limit": 100.0}},
            )
        ).status_code == 200
        runtime = app.state.runtime
        assert runtime.translator is not None

        calls: list[str] = []
        translations = {
            "彼女が可愛すぎる": "她太可爱了",
            "Hello studio": "你好片商",
            "中出し": "内射",
            "OL": "职场女性",
        }
        empty_mode = False

        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            part = messages[-1].parts[-1]
            assert isinstance(part, UserPromptPart) and isinstance(part.content, str)
            user_text = part.content
            calls.append(user_text)
            if empty_mode:
                return ModelResponse(parts=[TextPart("")])
            return ModelResponse(parts=[TextPart(translations.get(user_text, f"译:{user_text}"))])

        monkeypatch.setattr(runtime.translator, "_model", FunctionModel(respond))

        # 标量字段 (LLM)
        title_ok = await client.post("metadata/translate", json={"field": "title", "text": "彼女が可愛すぎる"})
        assert title_ok.status_code == 200
        assert title_ok.json() == {"text": "她太可爱了", "items": None, "changed": True}

        studio_ok = await client.post("metadata/translate", json={"field": "studio", "text": "Hello studio"})
        assert studio_ok.status_code == 200
        assert studio_ok.json() == {"text": "你好片商", "items": None, "changed": True}

        # 列表字段: 混合跨语系与纯汉字, 仅变化项替换
        tags_ok = await client.post("metadata/translate", json={"field": "tags", "items": ["巨乳", "中出し", "OL"]})
        assert tags_ok.status_code == 200
        assert tags_ok.json() == {"text": None, "items": ["巨乳", "内射", "职场女性"], "changed": True}

        # 中文繁→简走内置 zhconv, 不调用 LLM
        before_calls = len(calls)
        zhconv_ok = await client.post("metadata/translate", json={"field": "plot", "text": "後愛上你"})
        assert zhconv_ok.status_code == 200
        assert zhconv_ok.json() == {"text": "后爱上你", "items": None, "changed": True}
        assert len(calls) == before_calls

        # 已是目标语言 / 空值 → changed=False
        for payload, expected in [
            ({"field": "title", "text": "你好世界"}, {"text": "你好世界", "items": None, "changed": False}),
            ({"field": "title", "text": ""}, {"text": "", "items": None, "changed": False}),
            ({"field": "tags", "items": ["巨乳", "人妻"]}, {"text": None, "items": ["巨乳", "人妻"], "changed": False}),
            ({"field": "tags", "items": []}, {"text": None, "items": [], "changed": False}),
        ]:
            noop = await client.post("metadata/translate", json=payload)
            assert noop.status_code == 200
            assert noop.json() == expected

        # 上游返回空内容 / 异常 → 502
        empty_mode = True
        failed = await client.post("metadata/translate", json={"field": "title", "text": "New text"})
        assert failed.status_code == 502
        assert "空内容" in failed.json()["detail"]
