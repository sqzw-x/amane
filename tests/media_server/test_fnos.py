from __future__ import annotations

import json
from collections.abc import Callable

import httpx2
import pytest

from amane.config import MediaServerConfig
from amane.media_server import MediaPerson, MediaServerError
from amane.media_server_fnos import FnOSMediaServerClient, FnOSSearchTruncatedError


def _transport(handler: Callable[[httpx2.Request], httpx2.Response]) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def _detail(guid: str = "g1", name: str = "Alice") -> dict[str, object]:
    return {
        "guid": guid,
        "trim_id": "t1",
        "is_official": False,
        "name": name,
        "name_locked": False,
        "biography": "old",
        "biography_locked": False,
        "profile_path": "/old.jpg",
        "profile_path_locked": False,
    }


@pytest.mark.asyncio(loop_scope="function")
async def test_fnos_search_detail_save_and_upload() -> None:
    requests: list[httpx2.Request] = []
    save_count = 0
    config = MediaServerConfig(kind="fnos", url="http://fnos.local", api_key="token")

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal save_count
        requests.append(request)
        if request.url.path == "/v/api/v1/person/search":
            return httpx2.Response(200, json={"code": 0, "data": [{"guid": "g1", "name": "Alice"}]})
        if request.url.path == "/v/api/v1/person/getEditDetail":
            assert json.loads(request.content) == {"guid": "g1"}
            detail = _detail()
            if save_count:
                detail["biography"] = "new"
            if save_count > 1:
                detail["profile_path"] = "/tmp/a.jpg"
            return httpx2.Response(200, json={"code": 0, "data": detail})
        if request.url.path == "/v/api/v1/person/saveEditDetail":
            save_count += 1
            if save_count == 1:
                assert json.loads(request.content)["biography"] == "new"
            else:
                assert json.loads(request.content)["profile_path"] == "/tmp/a.jpg"
            return httpx2.Response(200, json={"code": 0, "data": {}})
        if request.url.path == "/v/api/v1/image/temp/upload":
            assert request.headers["content-type"].startswith("multipart/form-data")
            return httpx2.Response(200, json={"code": 0, "data": {"hash_path": "/tmp/a.jpg"}})
        raise AssertionError(request.url)

    async with FnOSMediaServerClient(config, client=_transport(handler)) as client:
        persons = await client.search_persons("Alice")
        assert persons[0].overview == "old"
        assert persons[0].has_primary_image
        await client.update_person(persons[0], {"Overview": "new"})
        await client.upload_primary_image("g1", b"image", content_type="image/jpeg")

    assert len(requests) == 9
    assert all(request.headers["authx"].startswith("nonce=") for request in requests)
    assert all(request.headers["authorization"] == "token" for request in requests)


@pytest.mark.asyncio(loop_scope="function")
async def test_fnos_update_preserves_current_fields_and_rejects_missing_detail() -> None:
    config = MediaServerConfig(kind="fnos", url="http://fnos.local", api_key="token")
    detail = _detail()
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("getEditDetail"):
            value = dict(detail)
            if any(req.url.path.endswith("saveEditDetail") for req in requests):
                value["biography"] = "new"
            return httpx2.Response(200, json={"code": 0, "data": value})
        if request.url.path.endswith("saveEditDetail"):
            requests.append(request)
            payload = json.loads(request.content)
            assert payload["guid"] == "g1"
            assert payload["profile_path"] == "/old.jpg"
            assert payload["biography_locked"] is False
            return httpx2.Response(200, json={"code": 0})
        raise AssertionError(request.url)

    async with FnOSMediaServerClient(config, client=_transport(handler)) as client:
        person = await client.get_edit_detail("g1")
        await client.update_person(person, {"Overview": "new"})

    async with FnOSMediaServerClient(
        config, client=_transport(lambda _: httpx2.Response(200, json={"code": 0, "data": {}}))
    ) as client:
        with pytest.raises(MediaServerError, match="必需字段"):
            await client.get_edit_detail("g1")


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("locked", "existing", "incoming", "should_save"),
    [(True, "old", "new", False), (False, "old", "new", True), (False, "", "new", True)],
)
async def test_fnos_write_respects_lock_and_fill_policy(
    locked: bool, existing: str, incoming: str, should_save: bool
) -> None:
    config = MediaServerConfig(kind="fnos", url="http://fnos.local", api_key="token")
    detail = _detail()
    detail["biography"] = existing
    detail["biography_locked"] = locked
    saves: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("getEditDetail"):
            return httpx2.Response(200, json={"code": 0, "data": detail})
        if request.url.path.endswith("saveEditDetail"):
            payload = json.loads(request.content)
            saves.append(payload)
            detail.update(payload)
            return httpx2.Response(200, json={"code": 0, "data": {}})
        raise AssertionError(request.url)

    async with FnOSMediaServerClient(config, client=_transport(handler)) as client:
        person = await client.get_edit_detail("g1")
        updates = {"Overview": incoming}
        await client.update_person(person, updates)

    if should_save:
        assert saves[0]["biography"] == incoming
    else:
        assert saves == []


@pytest.mark.asyncio(loop_scope="function")
async def test_fnos_update_without_supported_field_does_not_save() -> None:
    config = MediaServerConfig(kind="fnos", url="http://fnos.local", api_key="token")
    person = MediaPerson(id="g1", name="Alice", overview="old", raw={})
    requests: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.url.path)
        if request.url.path.endswith("getEditDetail"):
            return httpx2.Response(200, json={"code": 0, "data": _detail()})
        raise AssertionError(request.url)

    async with FnOSMediaServerClient(config, client=_transport(handler)) as client:
        await client.update_person(person, {"PremiereDate": "2000-01-01"})

    assert requests == ["/v/api/v1/person/getEditDetail"]


@pytest.mark.asyncio(loop_scope="function")
async def test_fnos_update_rejects_identity_change_before_save() -> None:
    config = MediaServerConfig(kind="fnos", url="http://fnos.local", api_key="token")
    detail = _detail(name="Mallory")
    saves = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal saves
        if request.url.path.endswith("getEditDetail"):
            return httpx2.Response(200, json={"code": 0, "data": detail})
        if request.url.path.endswith("saveEditDetail"):
            saves += 1
            return httpx2.Response(200, json={"code": 0})
        raise AssertionError(request.url)

    async with FnOSMediaServerClient(config, client=_transport(handler)) as client:
        with pytest.raises(MediaServerError, match="身份校验"):
            await client.update_person(MediaPerson(id="g1", name="Alice"), {"Overview": "bio"})
    assert saves == 0


@pytest.mark.asyncio(loop_scope="function")
async def test_fnos_search_reads_all_pages_and_deduplicates_person_ids() -> None:
    config = MediaServerConfig(kind="fnos", url="http://fnos.local", api_key="token")
    search_requests: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/person/search"):
            body = json.loads(request.content)
            search_requests.append(body)
            page = body["page"]
            items = (
                [{"guid": f"noise-{i}", "name": f"Noise{i}"} for i in range(49)] + [{"guid": "g1", "name": "Alice"}]
                if page == 1
                else [{"guid": "g2", "name": "Alice"}, {"guid": "g1", "name": "Alice"}]
            )
            return httpx2.Response(200, json={"code": 0, "data": {"list": items, "total": 52}})
        if request.url.path.endswith("/person/getEditDetail"):
            guid = json.loads(request.content)["guid"]
            return httpx2.Response(200, json={"code": 0, "data": _detail(guid)})
        raise AssertionError(request.url)

    async with FnOSMediaServerClient(config, client=_transport(handler)) as client:
        persons = await client.search_persons("Alice")

    assert [person.id for person in persons] == [f"noise-{i}" for i in range(49)] + ["g1", "g2"]
    assert [body["page"] for body in search_requests] == [1, 2]


@pytest.mark.asyncio(loop_scope="function")
async def test_fnos_search_rejects_malformed_pagination_total() -> None:
    config = MediaServerConfig(kind="fnos", url="http://fnos.local", api_key="token")

    async with FnOSMediaServerClient(
        config,
        client=_transport(lambda _: httpx2.Response(200, json={"code": 0, "data": {"list": [], "total": -1}})),
    ) as client:
        with pytest.raises(FnOSSearchTruncatedError, match="分页总数无效"):
            await client.search_persons("Alice")


@pytest.mark.asyncio(loop_scope="function")
async def test_fnos_rejects_oversized_response() -> None:
    config = MediaServerConfig(kind="fnos", url="http://fnos.local", api_key="token")
    async with FnOSMediaServerClient(
        config,
        client=_transport(lambda _: httpx2.Response(200, content=b"x" * (16 * 1024 * 1024 + 1))),
    ) as client:
        with pytest.raises(MediaServerError, match="超过 16 MiB"):
            await client.search_persons("Alice")
