"""/actors/batch HTTP 接线: 收藏、人物档案批量清空与性别批量写入."""

from typing import TYPE_CHECKING

import pytest

from amane.db.models import FacetKind

if TYPE_CHECKING:
    from httpx2 import AsyncClient

    from amane.db.repository import Repository


async def _seed_actors(repo: Repository) -> dict[str, int]:
    await repo.upsert_metadata(number="ACT-BATCH-1", actors=["BatchA", "BatchB"])
    actors, _ = await repo.list_facets(FacetKind.ACTOR)
    return {a.name: a.id for a in actors if a.name.startswith("Batch") and a.id is not None}


class TestActorBatchGender:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_writes_gender_and_locks_fields(self, client: AsyncClient, seed_library: Repository) -> None:
        ids = await _seed_actors(seed_library)
        resp = await client.post(
            "actors/batch/gender",
            json={"ids": [ids["BatchA"], ids["BatchB"], ids["BatchA"], 999_999], "gender": "female"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"updated": 2, "missing": 1}

        for name in ("BatchA", "BatchB"):
            actor = await seed_library.get_actor(ids[name])
            assert actor is not None
            assert actor.gender == "female"
            assert actor.locked_fields == ["gender"]


class TestActorBatchClearPerson:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_clears_person_and_keeps_name(self, client: AsyncClient, seed_library: Repository) -> None:
        ids = await _seed_actors(seed_library)
        actor = await seed_library.get_actor(ids["BatchA"])
        assert actor is not None
        actor.birthday = "1991-01-01"
        actor.raw = {"minnano": {"birthday": "1991-01-01"}}
        actor.locked_fields = ["birthday"]
        await seed_library.save_actor(actor, aliases=["Nick"])

        resp = await client.post("actors/batch", json={"ids": [ids["BatchA"], 999_999], "action": "clear_person"})
        assert resp.status_code == 200
        assert resp.json() == {"changed": 0, "unchanged": 0, "cleared": 1, "missing": 1, "skipped": 0}

        cleared = await seed_library.get_actor(ids["BatchA"])
        assert cleared is not None
        assert cleared.name == "BatchA"
        assert cleared.gender == "unknown"
        assert cleared.birthday is None
        assert cleared.raw == {}
        assert cleared.locked_fields == []
        assert await seed_library.get_actor_aliases(ids["BatchA"]) == []


class TestActorBatchFavorite:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_favorite_writes_shared_tag(self, client: AsyncClient, seed_library: Repository) -> None:
        """演员与影片共用同一功能标签名; 两者都收藏后标签行只有一条."""
        ids = await _seed_actors(seed_library)
        metadata = await seed_library.upsert_metadata(number="SHARED-001")
        assert metadata.id is not None
        # 两侧都收藏: 只有断言它们挂到同一条 user_tag 上, 才真正验证了「共用一条标签」.
        await client.post("metadata/batch", json={"ids": [metadata.id], "action": "favorite"})
        resp = await client.post("actors/batch", json={"ids": [ids["BatchA"], 999_999], "action": "favorite"})
        assert resp.status_code == 200
        assert resp.json() == {"changed": 1, "unchanged": 0, "cleared": 0, "missing": 1, "skipped": 0}

        tags = await client.get("facets/user_tag")
        favorite_tags = [tag for tag in tags.json()["items"] if tag["name"] == "收藏"]
        assert len(favorite_tags) == 1

        detail = await client.get(f"actors/{ids['BatchA']}")
        assert detail.json()["is_favorite"] is True
        assert [tag["name"] for tag in detail.json()["user_tags"]] == ["收藏"]

        again = await client.post("actors/batch", json={"ids": [ids["BatchA"]], "action": "favorite"})
        assert again.json()["changed"] == 0
        assert again.json()["unchanged"] == 1

        unfavorited = await client.post("actors/batch", json={"ids": [ids["BatchA"]], "action": "unfavorite"})
        assert unfavorited.json() == {"changed": 1, "unchanged": 0, "cleared": 0, "missing": 0, "skipped": 0}
        detail = await client.get(f"actors/{ids['BatchA']}")
        assert detail.json()["is_favorite"] is False
        assert detail.json()["user_tags"] == []
        assert await seed_library.find_user_tag("收藏") is not None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_favorite_all_missing_creates_no_tag(self, client: AsyncClient, seed_library: Repository) -> None:
        """全部 id 都不存在时不留下标签行: 什么都没匹配到的请求不该有持久副作用."""
        resp = await client.post("actors/batch", json={"ids": [999_998, 999_999], "action": "favorite"})
        assert resp.json() == {"changed": 0, "unchanged": 0, "cleared": 0, "missing": 2, "skipped": 0}
        assert await seed_library.find_user_tag("收藏") is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_duplicate_ids_counted_as_skipped(self, client: AsyncClient, seed_library: Repository) -> None:
        """请求内重复计入 skipped, 计数口径与影片侧一致: 处理数 + missing + skipped = 请求条目数."""
        ids = await _seed_actors(seed_library)
        resp = await client.post("actors/batch", json={"ids": [ids["BatchA"], ids["BatchA"]], "action": "favorite"})
        assert resp.json() == {"changed": 1, "unchanged": 0, "cleared": 0, "missing": 0, "skipped": 1}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_reports_favorite_per_row(self, client: AsyncClient, seed_library: Repository) -> None:
        """列表逐行回收藏态: 只收藏一个演员时, 另一个仍为未收藏."""
        ids = await _seed_actors(seed_library)
        await client.post("actors/batch", json={"ids": [ids["BatchA"]], "action": "favorite"})
        listing = await client.get("actors", params={"limit": 100})
        by_name = {item["name"]: item["is_favorite"] for item in listing.json()["items"]}
        assert by_name["BatchA"] is True
        assert by_name["BatchB"] is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_favorite_is_tri_state(self, client: AsyncClient, seed_library: Repository) -> None:
        """只有列表与详情填收藏态; 写接口留空, 表示本次响应不为该字段背书, 而不是「未收藏」."""
        ids = await _seed_actors(seed_library)
        await client.post("actors/batch", json={"ids": [ids["BatchA"]], "action": "favorite"})

        detail = await client.get(f"actors/{ids['BatchA']}")
        assert detail.json()["is_favorite"] is True

        patched = await client.patch(f"actors/{ids['BatchA']}", json={"birthday": "1990-01-02"})
        assert patched.status_code == 200
        assert patched.json()["is_favorite"] is None

        locked = await client.put(f"actors/{ids['BatchA']}/locks", json={"fields": []})
        assert locked.status_code == 200
        assert locked.json()["is_favorite"] is None


class TestActorBatchValidation:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_rejects_invalid_bodies(self, client: AsyncClient) -> None:
        """空 id 列表 / 非法性别 / 非法动作 / 超上限都是 422."""
        cases = (
            ("actors/batch/gender", {"ids": [], "gender": "female"}),
            ("actors/batch/gender", {"ids": [1], "gender": "bogus"}),
            ("actors/batch", {"ids": [], "action": "favorite"}),
            ("actors/batch", {"ids": [1], "action": "bogus"}),
            ("actors/batch", {"ids": [1]}),
            ("actors/batch", {"ids": list(range(1001)), "action": "favorite"}),
        )
        for path, body in cases:
            assert (await client.post(path, json=body)).status_code == 422, path
