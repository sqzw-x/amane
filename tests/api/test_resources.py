"""测试资源 serve 端点 (哑文件服务 + 外链反代) 与本地上传."""

import io
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from amane.api.routes import resources as resources_route
from amane.media import ResourceStore

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from httpx2 import AsyncClient


async def _make_derived(store: ResourceStore) -> tuple[str, str]:
    """造一个裁剪派生资源, 返回 (url_hash, content_hash)."""

    async def producer(dest: Path) -> bool:
        Image.new("RGB", (379, 538), "blue").save(dest)
        return True

    res = await store.acquire_derived("https://s/t.jpg", "crop", "0.7042", producer)
    assert res is not None
    assert res.content_hash is not None
    return ResourceStore.url_hash(res.url), res.content_hash


@pytest.mark.asyncio(loop_scope="function")
async def test_serve_resource_etag(app: FastAPI, client: AsyncClient):
    store = app.state.runtime.resource_store
    h, content_hash = await _make_derived(store)
    etag = f'"{content_hash}"'

    resp = await client.get(f"resources/{h}")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.headers["etag"] == etag
    cache_control = resp.headers.get("cache-control", "")
    assert "no-cache" in cache_control
    assert "immutable" not in cache_control
    assert "max-age" not in cache_control
    assert resp.content[:2] == b"\xff\xd8"  # JPEG magic

    cached = await client.get(f"resources/{h}", headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.headers["etag"] == etag
    assert "no-cache" in cached.headers.get("cache-control", "")
    assert cached.content == b""

    stale = await client.get(f"resources/{h}", headers={"If-None-Match": '"stale-hash"'})
    assert stale.status_code == 200
    assert len(stale.content) > 0


@pytest.mark.asyncio(loop_scope="function")
async def test_serve_resource_hash_format(client: AsyncClient):
    """hash 只接受 _url_hash 的形状: 格式不符由路径校验挡下, 形状合法的才落到查询."""
    cases = [
        ("deadbeefdeadbeef", 404, "missing"),
        ("%", 422, "like-wildcard"),
        ("%2A", 422, "glob-star"),
        ("%2e%2e", 422, "parent"),
        ("DEADBEEFDEADBEEF", 422, "uppercase"),
        ("deadbeefdeadbee", 422, "short"),
        ("deadbeefdeadbeef0", 422, "long"),
        ("deadbeefdeadbeeg", 422, "non-hex"),
    ]
    for url_hash, status, label in cases:
        resp = await client.get(f"resources/{url_hash}")
        assert resp.status_code == status, label


class TestProxyImage:
    """GET /resources/proxy - 代理外链图片"""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_non_http_url_rejected(self, client: AsyncClient):
        resp = await client.get("resources/proxy?url=file:///etc/passwd")
        assert resp.status_code == 400
        assert "仅支持 http/https" in resp.json()["detail"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upstream_error_and_negative_cache(self, client: AsyncClient, app, monkeypatch, public_dns: None):
        """上游失败 → 502 + 负缓存, 二次请求不再打 acquire."""
        mock_store = AsyncMock()
        mock_store.resolve = AsyncMock(return_value=None)
        mock_store.acquire = AsyncMock(return_value=None)
        monkeypatch.setattr(app.state.runtime, "resource_store", mock_store)

        url = "http://example.com/notfound.png"
        first = await client.get(f"resources/proxy?url={url}")
        assert first.status_code == 502
        assert mock_store.acquire.await_count == 1
        assert app.state.runtime.proxy_failure_cache.is_blocked(url)

        second = await client.get(f"resources/proxy?url={url}")
        assert second.status_code == 502
        assert mock_store.acquire.await_count == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_proxy_image_success_and_etag(
        self, client: AsyncClient, app, monkeypatch, tmp_path, public_dns: None
    ):
        """代理成功返回图片 (no-cache + ETag); If-None-Match 命中 → 304."""
        png_data = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f"
            b"\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        img_path = tmp_path / "image.png"
        img_path.write_bytes(png_data)

        record = AsyncMock()
        record.content_hash = "abc123hash"

        mock_store = AsyncMock()
        mock_store.resolve = AsyncMock(return_value=None)
        mock_store.acquire = AsyncMock(return_value=img_path)
        mock_store.get_by_url = AsyncMock(return_value=record)
        monkeypatch.setattr(app.state.runtime, "resource_store", mock_store)

        url = "http://example.com/image.png"
        resp = await client.get(f"resources/proxy?url={url}")
        assert resp.status_code == 200
        assert resp.content == png_data
        assert "no-cache" in resp.headers.get("cache-control", "")
        assert resp.headers["etag"] == '"abc123hash"'
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert not app.state.runtime.proxy_failure_cache.is_blocked(url)

        cached = await client.get(f"resources/proxy?url={url}", headers={"If-None-Match": '"abc123hash"'})
        assert cached.status_code == 304
        assert cached.content == b""
        assert cached.headers["etag"] == '"abc123hash"'
        assert "no-cache" in cached.headers.get("cache-control", "")

    @pytest.mark.asyncio(loop_scope="function")
    async def test_cached_private_url_served_without_egress(
        self, client: AsyncClient, app, monkeypatch: pytest.MonkeyPatch, tmp_path
    ):
        """缓存命中不发起对外请求: 已入库的私网图片直接返回, 不解析地址也不进入下载通道."""
        img_path = tmp_path / "cached.png"
        img_path.write_bytes(b"\x89PNG\r\n\x1a\n")
        record = AsyncMock()
        record.content_hash = "cachedhash"

        store = AsyncMock()
        store.resolve = AsyncMock(return_value=img_path)
        store.get_by_url = AsyncMock(return_value=record)
        store.acquire = AsyncMock()
        monkeypatch.setattr(app.state.runtime, "resource_store", store)

        async def _resolve(host: str, port: int) -> set[str]:
            raise AssertionError("缓存命中不应解析地址")

        monkeypatch.setattr("amane.net.egress.resolve_addresses", _resolve)

        for url in ("http://127.0.0.1:52119/x/1.jpg", "http://10.0.0.5/a.png"):
            resp = await client.get("resources/proxy", params={"url": url})
            assert resp.status_code == 200
            assert resp.headers["etag"] == '"cachedhash"'

        assert store.acquire.await_count == 0

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("url", "detail"),
        [
            ("http://127.0.0.1:8000/api/config", "不支持内网地址"),
            ("http://169.254.169.254/latest/meta-data/", "不支持内网地址"),
            ("http://10.0.0.5/a.png", "不支持内网地址"),
            ("http://[::1]/a.png", "不支持内网地址"),
            # 数值写法与非法端口不是「地址指向内网」, 错误信息要能区分
            ("http://2130706433/a.png", "URL 不受支持"),
            ("http://0177.0.0.1/a.png", "URL 不受支持"),
            ("http://example.com:99999/a.png", "URL 不受支持"),
        ],
    )
    async def test_internal_target_rejected(
        self, client: AsyncClient, app, monkeypatch: pytest.MonkeyPatch, url: str, detail: str
    ):
        """私网 / 回环 / 元数据地址与不合法目标都在出站前被拒, 不进入下载通道."""
        mock_store = AsyncMock()
        mock_store.resolve = AsyncMock(return_value=None)
        monkeypatch.setattr(app.state.runtime, "resource_store", mock_store)

        resp = await client.get("resources/proxy", params={"url": url})

        assert resp.status_code == 400
        assert resp.json()["detail"] == detail
        assert mock_store.acquire.await_count == 0

    @pytest.mark.asyncio(loop_scope="function")
    async def test_malformed_url_rejected(self, client: AsyncClient):
        """解析不了的 URL 回 400, 不能落到未捕获异常变成 500."""
        resp = await client.get("resources/proxy", params={"url": "http://[::1/a.png"})

        assert resp.status_code == 400
        assert resp.json()["detail"] == "URL 无法解析"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_resolution_failure_is_upstream_error(
        self, client: AsyncClient, app, monkeypatch: pytest.MonkeyPatch
    ):
        """公网域名解析失败属于上游不可达: 回 502 并进入负缓存, 不说成地址不合规."""
        url = "https://pics.example/a.png"

        async def _resolve(host: str, port: int) -> set[str]:
            raise OSError("resolver down")

        monkeypatch.setattr("amane.net.egress.resolve_addresses", _resolve)

        resp = await client.get("resources/proxy", params={"url": url})

        assert resp.status_code == 502
        # 解析失败多为瞬态: 不进 15 分钟负缓存, 网络恢复后同一地址还能重试
        assert not app.state.runtime.proxy_failure_cache.is_blocked(url)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_non_image_content_never_replayed(
        self, client: AsyncClient, app, monkeypatch: pytest.MonkeyPatch, public_dns: None
    ):
        """地址判定被绕过时的兜底: 下载到的非图片不写入资源记录并进入负缓存, 已缓存的非图片也不回放."""
        secret = b'{"AccessKeyId": "secret"}'
        store = app.state.runtime.resource_store
        web_client = AsyncMock()
        web_client.resolve_final_url = AsyncMock(side_effect=lambda url, **_: url)

        async def download(_url: str, dest: Path, **_kwargs: object) -> bool:
            dest.write_bytes(secret)
            return True

        web_client.download = AsyncMock(side_effect=download)
        monkeypatch.setattr(app.state.runtime, "web_client", web_client)

        fetched = "http://rebind.example/a.jpg"
        resp = await client.get("resources/proxy", params={"url": fetched})
        assert resp.status_code == 502
        assert secret not in resp.content
        assert await store.get_by_url(fetched) is None
        assert app.state.runtime.proxy_failure_cache.is_blocked(fetched)

        # 刮削下载不限制内容类型, 同一 URL 的非图片可能已经缓存
        cached = "http://scraped.example/b.jpg"
        assert await store.acquire(cached, web_client) is not None
        resp = await client.get("resources/proxy", params={"url": cached})
        assert resp.status_code == 502
        assert secret not in resp.content


class TestUploadResource:
    """POST /resources/upload - 本地上传的图片存成 Resource, 返回可写入图片字段的内部 URL."""

    @staticmethod
    def _png(size: tuple[int, int] = (4, 3)) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", size, "blue").save(buf, format="PNG")
        return buf.getvalue()

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upload_then_serve_and_dedupe(self, client: AsyncClient):
        data = self._png()
        resp = await client.post("resources/upload", files={"file": ("poster.png", data, "image/png")})
        assert resp.status_code == 200
        url = resp.json()["url"]
        assert url.startswith("/api/resources/")

        served = await client.get(url.removeprefix("/api/"))
        assert served.status_code == 200
        assert served.headers["content-type"] == "image/png"
        assert served.content == data

        # 同一份字节再传一次: 复用同一条资源.
        again = await client.post("resources/upload", files={"file": ("other.png", data, "image/png")})
        assert again.status_code == 200
        assert again.json()["url"] == url

    @pytest.mark.asyncio(loop_scope="function")
    async def test_disguised_filename_rejected(self, client: AsyncClient):
        """扩展名与 Content-Type 都是 image/png, 内容却不是图片."""
        resp = await client.post(
            "resources/upload", files={"file": ("poster.png", b"definitely-not-an-image", "image/png")}
        )
        assert resp.status_code == 422
        assert "JPEG / PNG / WebP" in resp.json()["detail"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_unsupported_format_rejected(self, client: AsyncClient):
        buf = io.BytesIO()
        Image.new("RGB", (4, 3), "blue").save(buf, format="GIF")
        resp = await client.post("resources/upload", files={"file": ("poster.gif", buf.getvalue(), "image/gif")})
        assert resp.status_code == 422
        assert "JPEG / PNG / WebP" in resp.json()["detail"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_empty_file_rejected(self, client: AsyncClient):
        resp = await client.post("resources/upload", files={"file": ("poster.png", b"", "image/png")})
        assert resp.status_code == 422
        assert "为空" in resp.json()["detail"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_oversize_rejected(self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
        """上限按块截断, 不把整份请求体读进来."""
        monkeypatch.setattr(resources_route, "MAX_IMAGE_UPLOAD_BYTES", 16)
        resp = await client.post("resources/upload", files={"file": ("poster.png", self._png((40, 40)), "image/png")})
        assert resp.status_code == 413
        assert "MB" in resp.json()["detail"]


class TestImageToken:
    """图片 token: 代理只从缓存读取, 未命中不发起请求; 主 token 仍按完整代理流程处理."""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_proxy_reads_cache_only(self, client: AsyncClient, app, monkeypatch, tmp_path):
        img_path = tmp_path / "cached.png"
        img_path.write_bytes(b"\x89PNG\r\n\x1a\n")
        record = AsyncMock()
        record.content_hash = "cachedhash"

        store = AsyncMock()
        store.resolve = AsyncMock(return_value=img_path)
        store.get_by_url = AsyncMock(return_value=record)
        store.acquire = AsyncMock()
        monkeypatch.setattr(app.state.runtime, "resource_store", store)
        monkeypatch.setattr(app.state.runtime, "api_token", "main-token")
        monkeypatch.setattr(app.state.runtime, "image_token", "img-token")

        url = "http://example.com/cached.png"
        resp = await client.get("resources/proxy", params={"url": url, "token": "img-token"})
        assert resp.status_code == 200
        assert resp.headers["etag"] == '"cachedhash"'
        assert store.acquire.await_count == 0
        assert not app.state.runtime.proxy_failure_cache.is_blocked(url)

        cached = await client.get(
            "resources/proxy",
            params={"url": url, "token": "img-token"},
            headers={"If-None-Match": '"cachedhash"'},
        )
        assert cached.status_code == 304
        assert cached.content == b""

    @pytest.mark.asyncio(loop_scope="function")
    async def test_proxy_miss_does_not_fetch(self, client: AsyncClient, app, monkeypatch):
        store = AsyncMock()
        store.resolve = AsyncMock(return_value=None)
        store.acquire = AsyncMock()
        monkeypatch.setattr(app.state.runtime, "resource_store", store)
        monkeypatch.setattr(app.state.runtime, "api_token", "main-token")
        monkeypatch.setattr(app.state.runtime, "image_token", "img-token")

        url = "http://example.com/missing.png"
        resp = await client.get("resources/proxy", params={"url": url, "token": "img-token"})
        assert resp.status_code == 404
        assert "本地缓存" in resp.json()["detail"]
        assert store.acquire.await_count == 0
        assert not app.state.runtime.proxy_failure_cache.is_blocked(url)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_main_token_still_fetches(self, client: AsyncClient, app, monkeypatch, tmp_path):
        img_path = tmp_path / "fetched.png"
        img_path.write_bytes(b"\x89PNG\r\n\x1a\n")
        record = AsyncMock()
        record.content_hash = "fetchedhash"

        store = AsyncMock()
        store.resolve = AsyncMock(return_value=None)
        store.get_by_url = AsyncMock(return_value=record)
        store.acquire = AsyncMock(return_value=img_path)
        monkeypatch.setattr(app.state.runtime, "resource_store", store)
        monkeypatch.setattr(app.state.runtime, "api_token", "main-token")
        monkeypatch.setattr(app.state.runtime, "image_token", "img-token")

        url = "http://example.com/fetched.png"
        resp = await client.get(
            "resources/proxy",
            params={"url": url, "token": "img-token"},
            headers={"Authorization": "Bearer main-token"},
        )
        assert resp.status_code == 200
        assert store.acquire.await_count == 1
        assert store.resolve.await_count == 1


@pytest.mark.asyncio(loop_scope="function")
async def test_resource_text_served_as_attachment(app: FastAPI, client: AsyncClient):
    """资源字节来自第三方: 记录里的 MIME 是 text/html 时也不能按该类型回放."""
    store = app.state.runtime.resource_store
    payload = b"<html><script>alert(1)</script></html>"

    async def producer(dest: Path) -> bool:
        dest.write_bytes(payload)
        return True

    res = await store.acquire_derived("https://evil.example/x.html", "crop", "0", producer, ext=".html")
    assert res is not None

    resp = await client.get(f"resources/{ResourceStore.url_hash(res.url)}")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["content-disposition"] == "attachment"
    assert resp.content == payload
