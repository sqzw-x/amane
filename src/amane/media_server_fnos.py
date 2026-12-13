"""FnOS 影视人物客户端, using the web API's signed requests."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from httpx2 import AsyncClient, HTTPError, InvalidURL, Timeout

from .media_server import MediaPerson, MediaServerError, normalize_person_name

if TYPE_CHECKING:
    from .config import MediaServerConfig

_TIMEOUT_S = 30.0
_MAX_BODY = 16 * 1024 * 1024

_API_PREFIX = "/v/api/v1"
_CLIENT_VERSION = "640"
_SIGNATURE_KEY = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"
_SIGNATURE_SALT = bytes(
    value ^ 169
    for value in (
        152,
        159,
        234,
        234,
        236,
        235,
        154,
        237,
        132,
        232,
        235,
        157,
        155,
        132,
        153,
        158,
        158,
        237,
        132,
        154,
        159,
        232,
        152,
        132,
        239,
        154,
        156,
        156,
        154,
        155,
        157,
        236,
        157,
        155,
        154,
        158,
    )
)
_TRANSPORT_ERRORS = (HTTPError, InvalidURL)


class FnOSSearchTruncatedError(MediaServerError):
    """FnOS search pagination could not be verified as complete."""


class FnOSMediaServerClient:
    """Adapter for FnOS person search, edit details and profile images."""

    def __init__(self, config: MediaServerConfig, *, client: AsyncClient | None = None) -> None:
        if not config.url:
            raise MediaServerError("media_server.url 未配置")
        if not config.api_key:
            raise MediaServerError("media_server.api_key 未配置")
        self._base = config.url.rstrip("/")
        self._token = config.api_key
        self._client = client or AsyncClient(
            timeout=Timeout(_TIMEOUT_S), verify=config.verify_tls, follow_redirects=True
        )

    async def __aenter__(self) -> FnOSMediaServerClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def search_persons(self, term: str) -> list[MediaPerson]:
        page_size = 50
        page = 1
        items: list[dict[str, Any]] = []
        total: int | None = None
        while True:
            payload = await self._request_json(
                "POST", "/person/search", {"keyword": term, "page": page, "page_size": page_size}
            )
            page_items = _items(payload)
            raw_total = payload.get("total", payload.get("total_count"))
            if raw_total is not None:
                if not isinstance(raw_total, int) or isinstance(raw_total, bool) or raw_total < 0:
                    raise FnOSSearchTruncatedError("FnOS 人物搜索分页总数无效")
                if total is not None and total != raw_total:
                    raise FnOSSearchTruncatedError("FnOS 人物搜索分页总数发生变化")
                total = raw_total
            items.extend(page_items)
            if total is None:
                if len(page_items) >= page_size:
                    raise FnOSSearchTruncatedError("FnOS 人物搜索结果可能被分页截断: 缺少总数")
                break
            if len(items) > total:
                raise FnOSSearchTruncatedError("FnOS 人物搜索结果超过分页总数")
            if len(items) == total:
                break
            if len(page_items) < page_size:
                raise FnOSSearchTruncatedError("FnOS 人物搜索分页提前结束")
            page += 1
            if page > 1000:
                raise FnOSSearchTruncatedError("FnOS 人物搜索超过安全分页上限")
        persons: list[MediaPerson] = []
        seen_ids: set[str] = set()
        for item in items:
            if not _valid_person(item) or item["guid"] in seen_ids:
                continue
            seen_ids.add(item["guid"])
            persons.append(await self.get_edit_detail(item["guid"]))
        return persons

    async def list_persons(self) -> list[MediaPerson]:
        raise MediaServerError("FnOS 不支持安全的全量人物列表; 请按演员名称检索")

    async def get_edit_detail(self, person_id: str) -> MediaPerson:
        payload = await self._request_json("POST", "/person/getEditDetail", {"guid": person_id})
        if not isinstance(payload, dict) or not _valid_detail(payload, person_id):
            raise MediaServerError("FnOS 编辑详情响应缺少必需字段")
        return MediaPerson(
            id=person_id,
            name=_text(payload["name"]),
            overview=_optional_text(payload["biography"]),
            has_primary_image=bool(_optional_text(payload["profile_path"])),
            raw=dict(payload),
        )

    async def update_person(self, person: MediaPerson, updates: Mapping[str, object]) -> None:
        expected_name = person.name
        person = await self.get_edit_detail(person.id)
        data = person.raw
        if normalize_person_name(expected_name) != normalize_person_name(_text(data["name"])):
            raise MediaServerError("FnOS 人物身份校验失败: 名称不一致")
        if not isinstance(data["biography_locked"], bool) or not isinstance(data["profile_path_locked"], bool):
            raise MediaServerError("FnOS 锁定状态无效, 拒绝写入")
        if not isinstance(data["is_official"], bool):
            raise MediaServerError("FnOS 官方人物状态无效, 拒绝写入")
        biography_update = updates.get("Overview")
        if biography_update is not None and not isinstance(biography_update, str):
            raise MediaServerError("FnOS 人物简介值类型无效")
        biography = data["biography"]
        if biography_update and not data["biography_locked"]:
            biography = biography_update
        if biography == data["biography"]:
            return
        profile_path = data["profile_path"]
        saved = await self._request_json(
            "POST",
            "/person/saveEditDetail",
            {
                "guid": data["guid"],
                "is_official": data["is_official"],
                "name": data["name"] or person.name,
                "name_locked": data["name_locked"],
                "biography": biography,
                "biography_locked": data["biography_locked"],
                "profile_path": profile_path,
                "profile_path_locked": data["profile_path_locked"],
            },
        )
        await self._verify_saved(person.id, expected_name, saved, biography, profile_path)

    async def upload_primary_image(self, person_id: str, data: bytes, *, content_type: str) -> None:
        if len(data) > _MAX_BODY - 1024:
            raise MediaServerError("FnOS 头像上传请求超过 16 MiB 限制")
        boundary = f"amane-{secrets.token_hex(12)}"
        filename = "profile.jpg"
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode()
            + data
            + f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="image_type"\r\n\r\nposter\r\n--{boundary}--\r\n'.encode()
        )
        payload = await self._request_json(
            "POST", "/image/temp/upload", body, content_type=f"multipart/form-data; boundary={boundary}"
        )
        hash_path = payload.get("hash_path") if isinstance(payload, dict) else None
        if not isinstance(hash_path, str) or not hash_path:
            raise MediaServerError("FnOS 图片上传响应缺少 hash_path")
        person = await self.get_edit_detail(person_id)
        if not isinstance(person.raw["profile_path_locked"], bool) or not isinstance(
            person.raw["biography_locked"], bool
        ):
            raise MediaServerError("FnOS 锁定状态无效, 拒绝写入")
        if person.raw["profile_path_locked"]:
            raise MediaServerError("FnOS 人物头像已锁定, 不写入")
        saved = await self._request_json(
            "POST",
            "/person/saveEditDetail",
            {
                "guid": person.raw["guid"],
                "is_official": person.raw["is_official"],
                "name": person.raw["name"],
                "name_locked": person.raw["name_locked"],
                "biography": person.raw["biography"],
                "biography_locked": person.raw["biography_locked"],
                "profile_path": hash_path,
                "profile_path_locked": person.raw["profile_path_locked"],
            },
        )
        await self._verify_saved(person.id, person.name, saved, person.raw["biography"], hash_path)

    async def _verify_saved(
        self, person_id: str, expected_name: str, response: Mapping[str, Any], biography: object, profile_path: object
    ) -> None:
        if response.get("guid") not in (None, person_id):
            raise MediaServerError("FnOS 保存响应身份不一致")
        detail = await self.get_edit_detail(person_id)
        if normalize_person_name(detail.name) != normalize_person_name(expected_name):
            raise MediaServerError("FnOS 保存后人物身份不一致")
        if detail.raw["biography"] != biography or detail.raw["profile_path"] != profile_path:
            raise MediaServerError("FnOS 保存后字段未生效")

    async def _request_json(
        self, method: str, path: str, payload: object, *, content_type: str = "application/json"
    ) -> dict[str, Any]:
        if isinstance(payload, bytes):
            body = payload
        else:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        if len(body) > _MAX_BODY:
            raise MediaServerError("FnOS 请求超过 16 MiB 限制")
        full_path = _API_PREFIX + path
        query = ""
        body_hash = hashlib.md5(b"{}" if content_type.startswith("multipart/form-data") else body).hexdigest()
        nonce = str(secrets.randbelow(900000) + 100000)
        timestamp = str(int(time.time() * 1000))
        signature_input = "_".join(
            (_SIGNATURE_KEY, full_path, nonce, timestamp, body_hash, _SIGNATURE_SALT.decode("latin1"))
        )
        headers = {
            "Accept": "application/json",
            "Content-Type": content_type,
            "X-Trim-Client": "web",
            "X-Trim-Client-Version": _CLIENT_VERSION,
            "authorization": self._token,
            "authx": f"nonce={nonce}&timestamp={timestamp}&sign={hashlib.md5(signature_input.encode('latin1')).hexdigest()}",
        }
        try:
            async with self._client.stream(
                method, self._base + full_path + query, content=body, headers=headers
            ) as response:
                if response.status_code == 401:
                    raise MediaServerError("FnOS 认证失败 (HTTP 401)")
                if response.status_code >= 300:
                    raise MediaServerError(f"FnOS HTTP {response.status_code}")
                response_body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(response_body) + len(chunk) > _MAX_BODY:
                        raise MediaServerError("FnOS 响应超过 16 MiB 限制")
                    response_body.extend(chunk)
        except _TRANSPORT_ERRORS as exc:
            raise MediaServerError(f"连接 FnOS 失败: {type(exc).__name__}") from exc
        try:
            envelope = json.loads(response_body)
        except ValueError as exc:
            raise MediaServerError("FnOS 响应不是 JSON") from exc
        if not isinstance(envelope, dict) or envelope.get("code") not in (None, 0):
            message = (
                envelope.get("msg", envelope.get("message", "未知错误")) if isinstance(envelope, dict) else "未知错误"
            )
            raise MediaServerError(f"FnOS API 错误: {message}")
        value = envelope.get("data", envelope)
        return value if isinstance(value, dict) else {"items": value}


def _items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    value: object = payload
    if isinstance(payload.get("items"), list):
        value = payload["items"]
    elif isinstance(payload.get("list"), list):
        value = payload["list"]
    elif isinstance(payload.get("persons"), list):
        value = payload["persons"]
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _valid_person(value: Mapping[str, Any]) -> bool:
    return (
        isinstance(value.get("guid"), str)
        and bool(value["guid"])
        and isinstance(value.get("name"), str)
        and bool(value["name"])
    )


def _valid_detail(value: Mapping[str, Any], person_id: str) -> bool:
    required = (
        "guid",
        "is_official",
        "name",
        "name_locked",
        "biography",
        "biography_locked",
        "profile_path",
        "profile_path_locked",
    )
    return (
        value.get("guid") == person_id
        and all(key in value and value[key] is not None for key in required)
        and all(
            isinstance(value[key], bool)
            for key in ("is_official", "name_locked", "biography_locked", "profile_path_locked")
        )
        and all(isinstance(value[key], str) for key in ("name", "biography", "profile_path"))
    )


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None
