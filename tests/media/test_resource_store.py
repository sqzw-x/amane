"""测试 ResourceStore 的派生资源 (裁剪), 就地超分与获取失败的收尾."""

import asyncio
from typing import TYPE_CHECKING, Any, ClassVar
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from amane.db.models import Resource
from amane.media import ResourceStore, UpscaleOutcome, derived_locator, internal_url
from amane.media.resource_store import (
    EXTRAFANART_CONCURRENCY,
    RESOURCE_URL_PREFIX,
    _is_placeholder_url,
    internal_url_hash,
    unscaled_size,
)
from amane.net.egress import EgressPolicy
from amane.net.http import RateLimiters, WebClient

if TYPE_CHECKING:
    from pathlib import Path


def test_derived_locator_deterministic():
    a = derived_locator("https://site/t.jpg", "crop", "0.714")
    b = derived_locator("https://site/t.jpg", "crop", "0.714")
    c = derived_locator("https://site/t.jpg", "crop", "0.666")
    d = derived_locator("https://site/other.jpg", "crop", "0.714")
    assert a == b  # 同输入恒等
    assert a != c  # 参数不同
    assert a != d  # 源不同
    assert a.startswith("derived:")


class TestAcquireDerived:
    @pytest.mark.asyncio
    async def test_generate_then_hit_cache(self, resource_store: ResourceStore):
        calls = {"n": 0}

        async def producer(dest: Path) -> bool:
            calls["n"] += 1
            dest.write_bytes(b"cropped-bytes")
            return True

        r1 = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert r1 is not None
        assert r1.meta == {"op": "crop", "src": "https://s/t.jpg", "args": "0.7"}
        assert r1.size == len(b"cropped-bytes")
        assert calls["n"] == 1

        # 第二次相同参数 → 命中缓存, producer 不再调用
        r2 = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert r2 is not None
        assert r2.url == r1.url
        assert calls["n"] == 1

    @pytest.mark.asyncio
    async def test_direct_hit_requires_record_bytes(self, resource_store: ResourceStore):
        """文件存在不等于命中: 盘上字节已不是记录那份时必须重跑 producer, 相符才直接出."""

        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"cropped-bytes")
            return True

        r1 = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert r1 is not None

        # 同一路径被就地改写 (超分 / 外部改写), 文件仍在而记录未变.
        resource_store.full_path(r1).write_bytes(b"stale-other-bytes")
        calls = {"n": 0}

        async def rerun(dest: Path) -> bool:
            calls["n"] += 1
            dest.write_bytes(b"cropped-bytes")
            return True

        r2 = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", rerun)
        assert calls["n"] == 1  # 字节不符 → producer 重跑
        assert r2 is not None
        assert r2.url == r1.url

        r3 = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", rerun)
        assert calls["n"] == 1  # 字节相符 → 直接出
        assert r3 is not None

    @pytest.mark.asyncio
    async def test_producer_failure_returns_none(self, resource_store: ResourceStore):
        async def producer(dest: Path) -> bool:
            return False  # 不生成文件

        r = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert r is None

    @pytest.mark.asyncio
    async def test_different_args_distinct_records(self, resource_store: ResourceStore):
        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"x")
            return True

        r1 = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        r2 = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.6", producer)
        assert r1 is not None and r2 is not None
        assert r1.url != r2.url


class TestUpscaleInPlace:
    @pytest.mark.asyncio
    async def test_overwrites_and_marks_meta(self, resource_store: ResourceStore):
        # 先造一个派生资源作为超分目标
        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"small")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert res is not None
        old_hash = res.content_hash

        async def sr_producer(src: Path, out: Path) -> bool:
            out.write_bytes(b"upscaled-much-larger-bytes")
            return True

        done = await resource_store.upscale_in_place(res, {"tool": "realesrgan", "scale": 4}, sr_producer)
        assert done is UpscaleOutcome.UPSCALED

        updated = await resource_store.get_by_url(res.url)
        assert updated is not None
        assert updated.meta is not None and "sr" in updated.meta
        assert updated.meta["op"] == "crop"  # 保留原派生信息
        assert updated.content_hash != old_hash  # 内容已变
        assert updated.size == len(b"upscaled-much-larger-bytes")

    @pytest.mark.asyncio
    async def test_skips_if_already_sr(self, resource_store: ResourceStore):
        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"x")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert res is not None

        async def sr_producer(src: Path, out: Path) -> bool:
            out.write_bytes(b"sr1")
            return True

        assert await resource_store.upscale_in_place(res, {"scale": 2}, sr_producer) is UpscaleOutcome.UPSCALED
        updated = await resource_store.get_by_url(res.url)
        assert updated is not None
        # 已有 sr 标记 → 再次调用跳过
        assert await resource_store.upscale_in_place(updated, {"scale": 4}, sr_producer) is UpscaleOutcome.SKIPPED

    @pytest.mark.asyncio
    async def test_producer_failure_keeps_original(self, resource_store: ResourceStore):
        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"original")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert res is not None

        async def failing_sr(src: Path, out: Path) -> bool:
            return False

        done = await resource_store.upscale_in_place(res, {"scale": 4}, failing_sr)
        assert done is UpscaleOutcome.FAILED
        updated = await resource_store.get_by_url(res.url)
        assert updated is not None
        assert updated.meta is not None and "sr" not in updated.meta  # 未标记

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("overwrite", "expect_rerun"),
        [
            (b"xYz", True),  # 与 sr1 等长而内容不同: 大小判据无分辨力, 必须落到哈希
            (b"far-longer-than-sr1", True),  # 大小不同
            (b"sr1", False),  # 记录所指的字节仍在盘上: 跳过
        ],
    )
    async def test_marker_follows_disk_content(
        self, resource_store: ResourceStore, overwrite: bytes, expect_rerun: bool
    ):
        """sr 标记的判据是记录的那份字节仍在本文件: 磁盘已被换掉时必须重跑, 不能永久跳过."""

        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"original-bytes")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert res is not None

        async def sr_producer(src: Path, out: Path) -> bool:
            out.write_bytes(b"sr1")
            return True

        assert await resource_store.upscale_in_place(res, {"scale": 2}, sr_producer) is UpscaleOutcome.UPSCALED

        # 模拟并发刮削把文件覆盖回去: 记录不变, 盘上的字节变了.
        resource_store.full_path(res).write_bytes(overwrite)

        marked = await resource_store.get_by_url(res.url)
        assert marked is not None
        rerun = await resource_store.upscale_in_place(marked, {"scale": 4}, sr_producer)

        assert (rerun is UpscaleOutcome.UPSCALED) is expect_rerun
        final = await resource_store.get_by_url(res.url)
        assert final is not None
        assert resource_store.full_path(final).read_bytes() == (b"sr1" if expect_rerun else overwrite)
        assert final.content_hash == ResourceStore._hash_file(resource_store.full_path(final))
        assert final.size == resource_store.full_path(final).stat().st_size

    @pytest.mark.asyncio
    async def test_decision_reads_record_not_caller_copy(self, resource_store: ResourceStore):
        """跳过判据按锁内重读的记录判定: 调用方手上那份副本过期时不得重复超分."""

        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"original-bytes")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert res is not None
        assert res.meta is not None and "sr" not in res.meta  # 副本读在超分之前

        async def sr_producer(src: Path, out: Path) -> bool:
            out.write_bytes(b"sr-bytes")
            return True

        assert await resource_store.upscale_in_place(res, {"scale": 2}, sr_producer) is UpscaleOutcome.UPSCALED

        ran: list[bytes] = []

        async def second_sr(src: Path, out: Path) -> bool:
            ran.append(src.read_bytes())
            out.write_bytes(b"sr-again")
            return True

        # 仍拿着同一份过期副本: 记录已是超分结果且磁盘相符, 必须跳过.
        assert await resource_store.upscale_in_place(res, {"scale": 4}, second_sr) is UpscaleOutcome.SKIPPED
        assert ran == []
        after = await resource_store.get_by_url(res.url)
        assert after is not None
        assert resource_store.full_path(after).read_bytes() == b"sr-bytes"


class TestGetByUrlHash:
    @pytest.mark.asyncio
    async def test_serve_lookup(self, resource_store: ResourceStore):
        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"img")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert res is not None

        h = ResourceStore.url_hash(res.url)
        found = await resource_store.get_by_url_hash(h)
        assert found is not None
        record, path = found
        assert record.url == res.url
        assert path.exists()

    @pytest.mark.asyncio
    async def test_missing_hash_returns_none(self, resource_store: ResourceStore):
        assert await resource_store.get_by_url_hash("deadbeefdeadbeef") is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url_hash",
        [
            "",
            "%",
            "*",
            "?",
            "..",
            "ab%",
            "ab_",
            "DEADBEEFDEADBEEF",
            "deadbeefdeadbee",
            "deadbeefdeadbeef0",
            "deadbeefdeadbeeg",
        ],
        ids=[
            "empty",
            "like-wildcard",
            "glob-star",
            "glob-question",
            "parent",
            "shard-like",
            "shard-underscore",
            "uppercase",
            "short",
            "long",
            "non-hex",
        ],
    )
    async def test_malformed_hash_returns_none(self, resource_store: ResourceStore, url_hash: str):
        """形状不符一律当不存在: GLOB 的 `*` / `?` / `[` 与大小写都会让匹配越出该 hash 的分片."""
        assert await resource_store.get_by_url_hash(url_hash) is None

    @pytest.mark.asyncio
    async def test_wildcard_does_not_reach_existing_record(self, resource_store: ResourceStore):
        """库里有可命中的资源时, 通配输入也不能靠前缀把它取出来."""

        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"img")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert res is not None
        h = ResourceStore.url_hash(res.url)

        for probe in ("%", "*", f"{h[:2]}%", f"{h[:2]}*", f"{h[:-1]}*"):
            assert await resource_store.get_by_url_hash(probe) is None, probe

        found = await resource_store.get_by_url_hash(h)
        assert found is not None and found[0].url == res.url


class TestInternalUrl:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("/api/resources/0123456789abcdef", "0123456789abcdef"),
            ("/api/resources/0123456789abcdef?width=100", "0123456789abcdef"),
            ("/api/resources/0123456789abcdef/extra", "0123456789abcdef"),
            ("/api/resources/", None),
            ("/api/resource/0123456789abcdef", None),
            ("https://site/img.jpg", None),
            ("", None),
        ],
    )
    def test_parse(self, url: str, expected: str | None):
        assert internal_url_hash(url) == expected

    @pytest.mark.asyncio
    async def test_acquire_resolves_without_request(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch
    ):
        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"derived-bytes")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "box:0,0,10,10", producer)
        assert res is not None
        client, session = _stub_client(monkeypatch, final_url="https://s/t.jpg")
        internal = f"{RESOURCE_URL_PREFIX}/{ResourceStore.url_hash(res.url)}"

        path = await resource_store.acquire(internal, client)

        assert path == resource_store.full_path(res)
        assert session.methods == []  # 内部 URL 不发请求
        assert await resource_store.get_by_url(internal) is None  # 也不写记录

    @pytest.mark.asyncio
    async def test_acquire_internal_missing_returns_none(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch
    ):
        client, session = _stub_client(monkeypatch, final_url="https://s/t.jpg")
        assert await resource_store.acquire(f"{RESOURCE_URL_PREFIX}/deadbeefdeadbeef", client) is None
        assert session.methods == []


class TestStoreUpload:
    @pytest.mark.asyncio
    async def test_content_addressed_and_idempotent(self, resource_store: ResourceStore):
        rec = await resource_store.store_upload(b"png-bytes", ext=".png", mime="image/png")
        assert rec.url.startswith("upload:")
        assert rec.mime_type == "image/png"
        assert rec.size == len(b"png-bytes")
        assert rec.content_hash is not None
        path = resource_store.full_path(rec)
        assert path.read_bytes() == b"png-bytes"
        assert path.suffix == ".png"

        # 同一份字节再次上传: 命中同一条记录, 不新增文件.
        again = await resource_store.store_upload(b"png-bytes", ext=".png", mime="image/png")
        assert again.url == rec.url
        assert [p.name for p in path.parent.iterdir()] == [path.name]

        other = await resource_store.store_upload(b"jpeg-bytes", ext=".jpg", mime="image/jpeg")
        assert other.url != rec.url

    @pytest.mark.asyncio
    async def test_reachable_via_internal_url(self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch):
        """引用它的内部 URL 直接解析到本地文件, 不发请求."""
        rec = await resource_store.store_upload(b"bytes", ext=".jpg", mime="image/jpeg")
        url = internal_url(rec.url)
        assert url.startswith(f"{RESOURCE_URL_PREFIX}/")

        client, session = _stub_client(monkeypatch, final_url="https://s/t.jpg")
        assert await resource_store.acquire(url, client) == resource_store.full_path(rec)
        assert session.methods == []

        found = await resource_store.get_by_url_hash(ResourceStore.url_hash(rec.url))
        assert found is not None

    @pytest.mark.asyncio
    async def test_rewrites_when_file_vanished(self, resource_store: ResourceStore):
        rec = await resource_store.store_upload(b"lost-bytes", ext=".jpg", mime="image/jpeg")
        resource_store.full_path(rec).unlink()

        again = await resource_store.store_upload(b"lost-bytes", ext=".jpg", mime="image/jpeg")

        assert again.url == rec.url
        assert resource_store.full_path(again).read_bytes() == b"lost-bytes"


class TestResolveSource:
    @pytest.mark.asyncio
    async def test_internal_returns_locator_and_path(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch
    ):
        async def producer(dest: Path) -> bool:
            dest.write_bytes(b"x")
            return True

        res = await resource_store.acquire_derived("https://s/t.jpg", "crop", "0.7", producer)
        assert res is not None
        client, session = _stub_client(monkeypatch, final_url="https://s/t.jpg")
        internal = f"{RESOURCE_URL_PREFIX}/{ResourceStore.url_hash(res.url)}"

        src = await resource_store.resolve_source(internal, client)

        assert src is not None
        assert src.locator == res.url  # 底层 locator, 而非内部 URL
        assert src.path == resource_store.full_path(res)
        assert session.methods == []

    @pytest.mark.asyncio
    async def test_external_downloads(self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch):
        client, session = _stub_client(monkeypatch, final_url=_REQUEST, content=b"jpeg-bytes")

        src = await resource_store.resolve_source(_REQUEST, client)

        assert src is not None
        assert src.locator == _REQUEST
        assert src.path.read_bytes() == b"jpeg-bytes"
        assert session.methods[0] == "HEAD"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("url", ["data:image/png;base64,AAAA", "ftp://host/img.jpg", "img.jpg", ""])
    async def test_rejects_other_schemes_without_request(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch, url: str
    ):
        client, session = _stub_client(monkeypatch, final_url="https://s/t.jpg")
        assert await resource_store.resolve_source(url, client) is None
        assert session.methods == []


class _StubResponse:
    headers: ClassVar[dict[str, str]] = {}

    def __init__(self, *, url: str, content: bytes = b"", status: int = 200) -> None:
        self.url = url
        self.content = content
        self.status_code = status
        self.quit_now = None

    async def aclose(self) -> None:
        return


class _StubSession:
    """替换 ``WebClient._session``: 按方法返回预设应答, 记录出站方法."""

    def __init__(self, *, final_url: str, content: bytes = b"", statuses: dict[str, int] | None = None) -> None:
        self.methods: list[str] = []
        self._final_url = final_url
        self._content = content
        self._statuses = statuses or {}

    async def request(self, method: str, url: str, **kwargs: Any) -> _StubResponse:
        self.methods.append(method)
        return _StubResponse(url=self._final_url, content=self._content, status=self._statuses.get(method, 200))


def _stub_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    final_url: str,
    content: bytes = b"",
    statuses: dict[str, int] | None = None,
) -> tuple[WebClient, _StubSession]:
    client = WebClient(limiters=RateLimiters(default_rate=100))
    session = _StubSession(final_url=final_url, content=content, statuses=statuses)
    monkeypatch.setattr(client, "_session", session)
    return client, session


@pytest.mark.asyncio
async def test_acquire_forwards_egress_policy(
    resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """策略与上限必须原样到下载通道: 漏传等于端点上的限制静默失效."""
    policy = EgressPolicy()
    client = AsyncMock()
    client.resolve_final_url = AsyncMock(return_value=_REQUEST)
    client.download = AsyncMock(return_value=False)
    monkeypatch.setattr(resource_store, "_compute_path", lambda url: tmp_path / "a.jpg")

    assert await resource_store.acquire(_REQUEST, client, egress=policy, max_bytes=1024) is None

    client.resolve_final_url.assert_awaited_once_with(_REQUEST, egress=policy)
    kwargs = client.download.await_args.kwargs
    assert kwargs["egress"] is policy
    assert kwargs["max_bytes"] == 1024


@pytest.mark.asyncio
async def test_acquire_records_content_type(
    resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """入库按内容写 MIME: 无后缀 URL 的图片不再记成通用二进制."""
    url = "https://img.example.com/actor/12345"
    client = AsyncMock()
    client.resolve_final_url = AsyncMock(return_value=url)

    async def download(_url: str, dest: Path, **_kwargs: object) -> bool:
        dest.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
        return True

    client.download = AsyncMock(side_effect=download)
    monkeypatch.setattr(resource_store, "_compute_path", lambda url: tmp_path / "resources" / "resource.bin")

    assert await resource_store.acquire(url, client) is not None
    record = await resource_store.get_by_url(url)
    assert record is not None
    assert record.mime_type == "image/png"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "image_only", "stored"),
    [
        (b"<html>challenge</html>", True, False),
        (b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00", True, False),  # 能识别, 但不是图片
        (b"", True, False),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8, True, True),
        (b"<html>challenge</html>", False, True),  # 缺省不限制内容类型 (刮削下载)
    ],
)
async def test_acquire_image_only(
    resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch, content: bytes, image_only: bool, stored: bool
):
    """``image_only`` 下非图片内容不写入记录、不保留文件; 缺省时照常写入."""
    client, _ = _stub_client(monkeypatch, final_url=_REQUEST, content=content)
    dest = resource_store._compute_path(_REQUEST)

    path = await resource_store.acquire(_REQUEST, client, image_only=image_only)

    assert (path is not None) is stored
    assert (await resource_store.get_by_url(_REQUEST) is not None) is stored
    assert dest.exists() is stored
    assert _siblings(dest) == []


@pytest.mark.asyncio
async def test_derived_mime_follows_content(resource_store: ResourceStore):
    """派生资源同样按内容写类型; 盘上字节被换掉后重跑并覆盖记录."""
    url = "https://s/derived.jpg"

    async def png(dest: Path) -> bool:
        dest.write_bytes(b"\x89PNG\r\n\x1a\n")
        return True

    first = await resource_store.acquire_derived(url, "crop", "0.7", png)
    assert first is not None
    assert first.mime_type == "image/png"

    # 盘上字节不再是记录所指的那份, 下一次调用必须重跑 producer.
    resource_store.full_path(first).write_bytes(b"stale")

    async def jpeg(dest: Path) -> bool:
        dest.write_bytes(b"\xff\xd8\xff\xe0")
        return True

    second = await resource_store.acquire_derived(url, "crop", "0.7", jpeg)
    assert second is not None
    saved = await resource_store.get_by_url(first.url)
    assert saved is not None
    assert saved.mime_type == "image/jpeg"


_REQUEST = "https://pics.dmm.co.jp/digital/video/mide00030/mide00030pl.jpg"
_PLACEHOLDER = "https://pics.dmm.com/mono/movie/n/now_printing/now_printing.jpg"


class TestPlaceholderRedirect:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (_PLACEHOLDER, True),
            ("https://imgsrc.dmm.com/pics/mono/movie/n/now_printing/now_printing.jpg?h=800&w=800", True),
            ("https://cdn.up-timely.com/noimage.png", True),
            (_REQUEST, False),
            # 只匹配路径, 查询串里的同名字样不算
            ("https://pics.dmm.com/redirect?to=/now_printing/now_printing.jpg", False),
        ],
    )
    def test_detects_placeholder_path(self, url: str, expected: bool):
        assert _is_placeholder_url(url) is expected

    @pytest.mark.asyncio
    async def test_acquire_rejects_placeholder_redirect(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch
    ):
        client, session = _stub_client(monkeypatch, final_url=_PLACEHOLDER, content=b"placeholder-bytes")

        assert await resource_store.acquire(_REQUEST, client) is None
        assert session.methods == ["HEAD"]  # 只探测, 不下载
        assert await resource_store.get_by_url(_REQUEST) is None

    @pytest.mark.asyncio
    async def test_acquire_records_downloaded_size(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch
    ):
        """普通重定向仍下载; 记录写回的 size 就是盘上这份字节的字节数."""
        client, session = _stub_client(monkeypatch, final_url=_REQUEST, content=b"jpeg-bytes")

        path = await resource_store.acquire(_REQUEST, client)

        assert path is not None and path.read_bytes() == b"jpeg-bytes"
        assert session.methods[0] == "HEAD" and "GET" in session.methods
        record = await resource_store.get_by_url(_REQUEST)
        assert record is not None
        assert record.size == resource_store.full_path(record).stat().st_size


class TestUnscaledSize:
    """判裁切取的尺寸: 盘上那份是超分后的字节, 按记录的倍率除回超分前."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("meta", "image", "expect"),
        [
            ({"sr": {"scale": 2}}, (200, 120), (100, 60)),  # 正常整除
            ({"sr": {"scale": 4}}, (1252, 1908), (313, 477)),  # 奇数尺寸也精确除回
            ({"sr": {"model": None, "scale": 2}}, (200, 120), (100, 60)),  # 旧格式 model:null 仍有 scale
            ({"sr": {"scale": 0}}, (200, 120), (200, 120)),  # 倍率非正: 退回盘上
            ({"sr": {"scale": -2}}, (200, 120), (200, 120)),  # 负倍率同样退回
            ({"sr": {"tool": "waifu2x"}}, (200, 120), (200, 120)),  # 缺倍率: 退回盘上
            ({"sr": "garbage"}, (200, 120), (200, 120)),  # 存量脏值: sr 非 dict, 按未记处理
            ({}, (200, 120), (200, 120)),  # 从未超分
            ({"sr": {"scale": 500}}, (200, 120), (200, 120)),  # 除回得 0: 数据脏, 退回盘上
        ],
    )
    async def test_divides_by_scale_then_falls_back_to_disk(
        self,
        tmp_path: Path,
        meta: dict[str, Any],
        image: tuple[int, int],
        expect: tuple[int, int],
    ) -> None:
        src = tmp_path / "resources" / "img.jpg"
        src.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", image, "blue").save(src)
        record = Resource(url="https://s/i.jpg", file_path="img.jpg", meta=meta)

        assert unscaled_size(record, src) == expect

    @pytest.mark.asyncio
    async def test_corrupt_file_has_no_size(self, tmp_path: Path) -> None:
        """读不出尺寸 (破损图) 时返回 None, 由调用方按无判据处理, 不退回假尺寸."""
        src = tmp_path / "resources" / "img.jpg"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"not-an-image")
        record = Resource(url="https://s/i.jpg", file_path="img.jpg", meta={"sr": {"scale": 2}})

        assert unscaled_size(record, src) is None


class TestExtrafanartConcurrency:
    @pytest.mark.asyncio
    async def test_bounds_inflight_downloads(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = AsyncMock()
        client.resolve_final_url = AsyncMock(side_effect=lambda url, **_: url)
        inflight = 0
        peak = 0

        async def download(url: str, dest: Path, **_kwargs: object) -> bool:
            nonlocal inflight, peak
            inflight += 1
            peak = max(peak, inflight)
            await asyncio.sleep(0.05)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"jpeg-bytes")
            inflight -= 1
            return True

        client.download = AsyncMock(side_effect=download)
        urls = [f"https://img.example.com/still/{i}.jpg" for i in range(EXTRAFANART_CONCURRENCY * 3)]

        paths = await resource_store.acquire_extrafanart({"dmm": urls}, ["dmm"], client)

        assert len(paths) == len(urls)
        assert peak <= EXTRAFANART_CONCURRENCY
        assert peak > 1  # 上限是限流不是串行: 改成 1 时上一行仍绿, 这一行才钉得住

    @pytest.mark.asyncio
    async def test_failed_site_falls_through_to_next(self, resource_store: ResourceStore) -> None:
        """本站全失败才换下一个站点; 并发上限不改变站点顺序与「有结果即停」."""
        client = AsyncMock()
        client.resolve_final_url = AsyncMock(side_effect=lambda url, **_: url)

        async def download(url: str, dest: Path, **_kwargs: object) -> bool:
            if "bad" in url:
                return False
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"jpeg-bytes")
            return True

        client.download = AsyncMock(side_effect=download)
        urls_by_site = {
            "dmm": ["https://img.example.com/bad/1.jpg"],
            "javdb": ["https://img.example.com/ok/2.jpg", "https://img.example.com/ok/3.jpg"],
        }

        paths = await resource_store.acquire_extrafanart(urls_by_site, ["dmm", "javdb"], client)

        assert len(paths) == 2

    @pytest.mark.asyncio
    async def test_local_upload_site_is_appended(self, resource_store: ResourceStore) -> None:
        """上传桶不参与「有结果即停」: 站点桶命中后仍追加本地上传的剧照."""
        client = AsyncMock()
        client.resolve_final_url = AsyncMock(side_effect=lambda url, **_: url)

        async def download(url: str, dest: Path, **_kwargs: object) -> bool:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"jpeg-bytes")
            return True

        client.download = AsyncMock(side_effect=download)
        urls_by_site = {
            "dmm": ["https://img.example.com/ok/1.jpg"],
            "upload": ["https://img.example.com/local/2.jpg"],
        }

        paths = await resource_store.acquire_extrafanart(urls_by_site, ["dmm", "upload"], client)

        assert len(paths) == 2


def _siblings(dest: Path) -> list[Path]:
    """dest 所在目录里除 dest 之外的文件; 用于断言下载的临时文件已清理."""
    if not dest.parent.exists():
        return []
    return sorted(p for p in dest.parent.iterdir() if p != dest)


class TestAcquireFailure:
    """获取失败既可能是站点拦下指纹, 也可能是上游没有该图; 两种失败都不写资源记录, 也不留残缺文件."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [403, 404, 500])
    async def test_failed_download_keeps_no_trace(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch, status: int
    ):
        client, session = _stub_client(monkeypatch, final_url=_REQUEST, statuses={"GET": status})
        dest = resource_store._compute_path(_REQUEST)

        assert await resource_store.acquire(_REQUEST, client) is None

        assert not dest.exists()
        assert _siblings(dest) == []  # 下载用的临时文件也已清理
        assert await resource_store.get_by_url(_REQUEST) is None
        assert session.methods[0] == "HEAD" and "GET" in session.methods

    @pytest.mark.asyncio
    async def test_partial_download_is_removed(self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch):
        """分块下载先按 Content-Length 建文件, 失败会留下只写入一部分的文件: 残片必须落在临时文件上并被清理."""
        client, _ = _stub_client(monkeypatch, final_url=_REQUEST)
        dest = resource_store._compute_path(_REQUEST)
        written: list[Path] = []

        async def partial_download(url: str, target: Path, **kwargs: Any) -> bool:
            written.append(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"half")  # 只写入一部分
            return False

        monkeypatch.setattr(client, "download", partial_download)

        assert await resource_store.acquire(_REQUEST, client) is None

        assert written and written[0] != dest  # 不就地写 dest
        assert written[0].parent == dest.parent  # 同目录, 改名才是原子的
        assert written[0].suffix == dest.suffix  # 保留扩展名: download 的实现可能按扩展名推断格式
        assert not written[0].exists()  # 残片已清理
        assert not dest.exists()
        assert _siblings(dest) == []

    @pytest.mark.asyncio
    async def test_failure_keeps_existing_file(self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch):
        """dest 可能已被同一 URL 的另一个调用写好, 失败方不得删掉它."""
        dest = resource_store._compute_path(_REQUEST)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"complete-bytes")
        client, _ = _stub_client(monkeypatch, final_url=_REQUEST, statuses={"GET": 403})

        assert await resource_store.acquire(_REQUEST, client) is None

        assert dest.read_bytes() == b"complete-bytes"


class TestAcquireConcurrency:
    @pytest.mark.asyncio
    async def test_failed_call_leaves_successful_call_intact(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch
    ):
        """并发获取同一 URL: 失败方既不留残缺文件, 也不动成功方写好的文件与记录.

        同一 URL 的写入按 locator 串行, 因此两次调用只有先后两种次序, 都要求失败方无痕.
        """
        released = asyncio.Event()

        class GatedSession(_StubSession):
            """成功方的 GET 停在闸门上, 让失败方先走完. 停住时缓存里还没有这条记录."""

            async def request(self, method: str, url: str, **kwargs: Any) -> _StubResponse:
                if method == "GET":
                    await released.wait()
                return await super().request(method, url, **kwargs)

        ok_client = WebClient(limiters=RateLimiters(default_rate=100))
        monkeypatch.setattr(ok_client, "_session", GatedSession(final_url=_REQUEST, content=b"jpeg-bytes"))
        fail_client, _ = _stub_client(monkeypatch, final_url=_REQUEST, statuses={"GET": 403})

        failing = asyncio.create_task(resource_store.acquire(_REQUEST, fail_client))
        succeeding = asyncio.create_task(resource_store.acquire(_REQUEST, ok_client))
        try:
            released.set()
            path = await succeeding
            assert path is not None and path.read_bytes() == b"jpeg-bytes"
            assert await failing is None  # 成功方写完后, 失败方直接拿到该文件
            record = await resource_store.get_by_url(_REQUEST)
            assert record is not None and resource_store.full_path(record) == path
            assert record.content_hash == ResourceStore._hash_file(path)
        finally:
            released.set()
            await asyncio.gather(failing, succeeding, return_exceptions=True)
            await resource_store.invalidate(_REQUEST)

    @pytest.mark.asyncio
    async def test_second_caller_rechecks_cache_after_first(
        self, resource_store: ResourceStore, monkeypatch: pytest.MonkeyPatch
    ):
        """两方同时越过缓存判据: 先进入者落盘落库后, 后来者必须重判并命中, 不得再下一次."""
        released = asyncio.Event()
        started = asyncio.Event()
        downloads: list[str] = []

        class GatedSession(_StubSession):
            async def request(self, method: str, url: str, **kwargs: Any) -> _StubResponse:
                if method == "GET":
                    downloads.append(url)
                    started.set()
                    await released.wait()
                return await super().request(method, url, **kwargs)

        client = WebClient(limiters=RateLimiters(default_rate=100))
        monkeypatch.setattr(client, "_session", GatedSession(final_url=_REQUEST, content=b"jpeg-bytes"))

        first = asyncio.create_task(resource_store.acquire(_REQUEST, client))
        second = asyncio.create_task(resource_store.acquire(_REQUEST, client))
        try:
            # 先进入者已判过缓存并开始下载, 后来者此刻也判过缓存: 记录还没写.
            await started.wait()
            released.set()
            first_path = await first
            second_path = await second
            assert first_path is not None and first_path.read_bytes() == b"jpeg-bytes"
            assert second_path == first_path
            assert len(downloads) == 1
        finally:
            released.set()
            await asyncio.gather(first, second, return_exceptions=True)
