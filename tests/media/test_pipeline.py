"""测试刮削期资源管线 materialize_images (选源/裁剪/就地超分)."""

import asyncio
import contextlib
import errno
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
import sqlalchemy.exc
from PIL import Image

from amane.config import HotSettings, ScrapingConfig, SrConfig
from amane.enums import DownloadableResource
from amane.media import CropRotation, ResourceStore, manual_crop_image, materialize_images
from amane.media import pipeline as pipeline_mod
from amane.parsing import ContentType
from tests.helpers import LOAD_TOLERANT_TIMEOUT, await_for

if TYPE_CHECKING:
    from amane.net.http import WebClient


class FakeClient:
    """伪 WebClient: download 按 url 写出预设尺寸的图片 (或视频占位); fail 集合内 URL 下载失败."""

    def __init__(
        self,
        sizes: dict[str, tuple[int, int]],
        fail: set[str] | None = None,
        orientations: dict[str, int] | None = None,
    ):
        self._sizes = sizes
        self.fail = fail or set()
        self.orientations = orientations or {}
        self.downloaded: list[str] = []

    async def download(self, url: str, dest: Path, **kwargs) -> bool:
        self.downloaded.append(url)
        if url in self.fail:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        size = self._sizes.get(url)
        if size is None:
            dest.write_bytes(b"video-bytes")  # trailer 等非图
            return True
        img = Image.new("RGB", size, "blue")
        orientation = self.orientations.get(url)
        if orientation is None:
            img.save(dest)
        else:
            exif = img.getexif()
            exif[274] = orientation
            img.save(dest, exif=exif)
        return True

    async def get_filesize(self, url: str, **kwargs) -> int | None:
        return None

    async def resolve_final_url(self, url: str, **kwargs) -> str:
        return url


@pytest.mark.asyncio
async def test_poster_cropped_when_candidate_small(resource_store: ResourceStore, tmp_path: Path):
    """poster 候选偏矮 → 从 thumb 按配置 poster_ratio 靠右裁, 不用候选长宽比."""
    client = FakeClient(
        {
            "https://s/t.jpg": (800, 538),
            "https://s/p.jpg": (300, 420),  # b/h=0.78 < 0.9 → 裁; 候选比 ≈0.714 ≠ 配置 0.7
        }
    )
    cfg = HotSettings()  # sr.enabled 默认 False; poster_ratio 默认 0.7
    out = await materialize_images(
        ["https://s/p.jpg"],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.thumb_urls == ["https://s/t.jpg"]  # 外部列表原样
    assert len(out.poster_urls) == 1
    assert out.poster_urls[0].startswith(pipeline_mod.RESOURCE_URL_PREFIX)  # 内部派生
    # 派生 args 为配置比例, 非候选 300/420
    url_hash = out.poster_urls[0].rsplit("/", 1)[-1]
    got = await resource_store.get_by_url_hash(url_hash)
    assert got is not None
    crop_res, crop_path = got
    assert crop_res.meta is not None
    assert crop_res.meta.get("args") == "0.7000"
    poster = Image.open(crop_path)
    assert poster.size == (376, 538)  # int(538 * 0.7), 非 int(538 * 300/420)=384


@pytest.mark.asyncio
async def test_poster_candidate_taller_later_in_priority_wins(resource_store: ResourceStore, tmp_path: Path):
    """首位候选偏矮时按优先级继续找: 字段优先级只决定尝试顺序, 不保证首位就是够高的那张.

    封面 1000x706, 阈值 0.5: 首位的 300x300 偏矮 (0.42), 第二位的 422x600 (0.85) 才够高.
    """
    client = FakeClient(
        {
            "https://s/t.jpg": (1000, 706),
            "https://s/p1.jpg": (300, 300),
            "https://s/p2.jpg": (422, 600),
        }
    )
    cfg = HotSettings(scraping=ScrapingConfig(field_priority={}, poster_crop_skip_ratio=0.5))

    out = await materialize_images(
        ["https://s/p1.jpg", "https://s/p2.jpg"],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )

    assert out.poster_urls == ["https://s/p2.jpg", "https://s/p1.jpg"]  # 够高的那张前置, 没有退回裁切


@pytest.mark.asyncio
async def test_poster_candidates_all_short_still_crop(resource_store: ResourceStore, tmp_path: Path):
    """全部候选都偏矮时照旧裁切封面; 逐个比过一遍不等于总能挑出一张."""
    client = FakeClient(
        {
            "https://s/t.jpg": (1000, 706),
            "https://s/p1.jpg": (300, 300),
            "https://s/p2.jpg": (300, 340),
        }
    )
    cfg = HotSettings(scraping=ScrapingConfig(field_priority={}, poster_crop_skip_ratio=0.5))

    out = await materialize_images(
        ["https://s/p1.jpg", "https://s/p2.jpg"],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )

    assert len(out.poster_urls) == 1
    assert out.poster_urls[0].startswith(pipeline_mod.RESOURCE_URL_PREFIX)


@pytest.mark.asyncio
async def test_poster_external_when_candidate_tall(resource_store: ResourceStore, tmp_path: Path):
    """poster 候选够高 → 不裁剪, poster 记外部 URL."""
    client = FakeClient(
        {
            "https://s/t.jpg": (800, 538),
            "https://s/p.jpg": (379, 538),  # b/h=1.0 ≥ 0.9 → 不裁
        }
    )
    out = await materialize_images(
        ["https://s/p.jpg"],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        HotSettings(),
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.poster_urls == ["https://s/p.jpg"]  # 外部列表原样


@pytest.mark.asyncio
async def test_poster_size_probed_before_cover_upscale(
    resource_store: ResourceStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """裁切判据按封面超分前的尺寸: 超分会把封面放大数倍, 拿超分后的高度比会把来源海报一概判矮.

    封面 1000x706, 海报 422x600, 阈值 0.5: 600 / 706 ≈ 0.85 高于阈值, 应当保留来源海报.
    """
    from amane.sr.run import SrResult

    async def fake_run_sr(inp: Path, out: Path, cfg: object, data_dir: Path, **kwargs: object) -> SrResult:
        with Image.open(inp) as img:
            Image.new("RGB", (img.width * 2, img.height * 2), "green").save(out)
        return SrResult(success=True, output=out)

    monkeypatch.setattr(pipeline_mod, "run_SR", fake_run_sr)

    client = FakeClient({"https://s/t.jpg": (1000, 706), "https://s/p.jpg": (422, 600)})
    cfg = HotSettings(
        sr=SrConfig(enabled=True),
        scraping=ScrapingConfig(field_priority={}, poster_crop_skip_ratio=0.5),
    )

    out = await materialize_images(
        ["https://s/p.jpg"],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )

    assert out.poster_urls == ["https://s/p.jpg"]  # 来源海报保留, 没有从封面裁切
    thumb = await resource_store.get_by_url("https://s/t.jpg")
    assert thumb is not None and thumb.meta is not None and "sr" in thumb.meta
    assert Image.open(resource_store.full_path(thumb)).size == (2000, 1412)  # 封面仍照常超分


@pytest.mark.asyncio
async def test_no_poster_source_crops_from_thumb(resource_store: ResourceStore, tmp_path: Path):
    """无 poster 候选 → 从 thumb 裁剪 (内部 URL)."""
    client = FakeClient({"https://s/t.jpg": (800, 538)})
    out = await materialize_images(
        [],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        HotSettings(),
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert len(out.poster_urls) == 1
    assert out.poster_urls[0].startswith(pipeline_mod.RESOURCE_URL_PREFIX)


@pytest.mark.parametrize(
    ("content_type", "expect_crop", "desc"),
    [
        (ContentType.CENSORED, True, "有码"),
        (ContentType.UNCENSORED, True, "无码"),
        (ContentType.WESTERN, False, "欧美"),
        (ContentType.FC2, False, "FC2"),
    ],
)
@pytest.mark.asyncio
async def test_poster_crop_gated_by_content_type(
    resource_store: ResourceStore,
    tmp_path: Path,
    content_type: ContentType,
    expect_crop: bool,
    desc: str,
):
    """只对允许的类型裁切; 不允许时也不为裁切临时下载 thumb."""
    cfg = HotSettings(scraping=ScrapingConfig(download_resources=[DownloadableResource.poster]))
    client = FakeClient({"https://s/t.jpg": (800, 538)})
    out = await materialize_images(
        [],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=content_type,
    )
    if expect_crop:
        assert len(out.poster_urls) == 1, desc
        assert out.poster_urls[0].startswith(pipeline_mod.RESOURCE_URL_PREFIX), desc
        assert "https://s/t.jpg" in client.downloaded, desc
    else:
        assert out.poster_urls == [], desc
        assert "https://s/t.jpg" not in client.downloaded, desc


@pytest.mark.asyncio
async def test_trailer_downloaded_external_url(resource_store: ResourceStore, tmp_path: Path):
    client = FakeClient({"https://s/t.jpg": (800, 538)})
    settings = HotSettings()
    settings.scraping.download_resources.append(DownloadableResource.trailer)
    out = await materialize_images(
        [],
        ["https://s/t.jpg"],
        ["https://s/trailer.mp4"],
        resource_store,
        cast("WebClient", client),
        settings,
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.trailer_urls == ["https://s/trailer.mp4"]
    assert "https://s/trailer.mp4" in client.downloaded  # 已下载到本地


@pytest.mark.asyncio
async def test_empty_sources(resource_store: ResourceStore, tmp_path: Path):
    out = await materialize_images(
        [],
        [],
        [],
        resource_store,
        cast("WebClient", FakeClient({})),
        HotSettings(),
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.poster_urls == []
    assert out.thumb_urls == []
    assert out.trailer_urls == []


@pytest.mark.asyncio
async def test_eager_sr_overwrites(resource_store: ResourceStore, tmp_path: Path, monkeypatch):
    """sr.enabled 时, 低质图被就地超分 (meta 打 sr 标记)."""
    from amane.sr.run import SrResult

    async def fake_run_sr(inp, out, cfg, data_dir, **kwargs):
        Image.new("RGB", (1600, 1076), "green").save(out)
        return SrResult(success=True, output=out)

    monkeypatch.setattr(pipeline_mod, "run_SR", fake_run_sr)

    client = FakeClient({"https://s/t.jpg": (800, 538)})  # max=800 < 1200 → 超分
    cfg = HotSettings()
    cfg.sr.enabled = True
    out = await materialize_images(
        [],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )

    thumb_res = await resource_store.get_by_url("https://s/t.jpg")
    assert thumb_res is not None
    assert thumb_res.meta is not None and "sr" in thumb_res.meta
    assert out.thumb_urls == ["https://s/t.jpg"]  # URL 不变 (就地覆盖)


class _GatedClient:
    """伪 WebClient: 下载开始时登记并停住, 由调用方放行 — 钉住「判缓存 → 落盘」的窗口.

    只有首次下载过闸: 后续下载直接落盘, 于是「谁在什么时候覆盖了同一路径」可被断言."""

    def __init__(self, sizes: dict[str, tuple[int, int]], gate: asyncio.Future[None]):
        self._sizes = sizes
        self._gate = gate
        self.downloaded: list[str] = []

    async def download(self, url: str, dest: Path, **kwargs: object) -> bool:
        first = not self.downloaded
        self.downloaded.append(url)
        if first:
            await self._gate  # 停在这里时缓存里还没有这条记录
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", self._sizes[url], "blue").save(dest)
        return True

    async def get_filesize(self, url: str, **kwargs: object) -> int | None:
        return None

    async def resolve_final_url(self, url: str, **kwargs: object) -> str:
        return url


@pytest.mark.asyncio
async def test_concurrent_materialize_keeps_sr_result(
    resource_store: ResourceStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """同一 URL 被两个影片任务并发物化: 后到的调用不得覆盖先落盘的超分结果.

    第一个任务的下载停在闸门上 (缓存里还没有这条记录), 第二个任务同时越过缓存判据. 放行后第一个
    任务走完下载 / 落库 / 超分, 第二个任务若仍去下载, 就把超分结果覆盖回原图, 其落库被 url UNIQUE
    拒绝 — 磁盘退回原图而记录仍记 sr 标记.
    """
    from amane.config import ScrapingConfig
    from amane.sr.run import SrResult

    calls = 0

    async def fake_run_sr(inp, out, cfg, data_dir, **kwargs):
        nonlocal calls
        calls += 1
        Image.new("RGB", (1600, 1076), "green").save(out)
        return SrResult(success=True, output=out)

    monkeypatch.setattr(pipeline_mod, "run_SR", fake_run_sr)

    gate = asyncio.get_running_loop().create_future()
    client = _GatedClient({"https://s/t.jpg": (800, 538)}, gate)
    cfg = HotSettings(
        sr=SrConfig(enabled=True, max_bytes_threshold=64 * 1024),
        scraping=ScrapingConfig(download_resources=[DownloadableResource.thumb], field_priority={}),
    )

    async def run() -> None:
        # 重复下载的落库被 url UNIQUE 拒绝: 文件已覆盖, 记录没写成 — 正是本用例要暴露的路径.
        with contextlib.suppress(sqlalchemy.exc.IntegrityError):
            await materialize_images(
                [],
                ["https://s/t.jpg"],
                [],
                resource_store,
                cast("WebClient", client),
                cfg,
                tmp_path,
                content_type=ContentType.CENSORED,
            )

    async def first_download_started() -> bool:
        return bool(client.downloaded)

    async def sr_done() -> bool:
        return calls == 1

    first = asyncio.create_task(run())
    second = asyncio.create_task(run())
    try:
        await await_for(first_download_started, timeout=LOAD_TOLERANT_TIMEOUT)
        gate.set_result(None)
        # 等下载方完成超分再收尾: 覆盖点若存在, 就落在「磁盘已是超分结果」之后.
        await await_for(sr_done, timeout=LOAD_TOLERANT_TIMEOUT)
        await asyncio.gather(first, second)
    finally:
        if not gate.done():
            gate.set_result(None)
        await asyncio.gather(first, second, return_exceptions=True)

    record = await resource_store.get_by_url("https://s/t.jpg")
    assert record is not None
    disk = resource_store.full_path(record)
    assert record.meta is not None and "sr" in record.meta
    assert resource_store._hash_file(disk) == record.content_hash
    assert Image.open(disk).size == (1600, 1076)  # 磁盘是超分结果, 不是后写的原图
    assert client.downloaded == ["https://s/t.jpg"]  # 记录写完即命中, 不重复下载
    assert calls == 1


@pytest.mark.asyncio
async def test_posters_cached_after_upscale_still_skip_crop(
    resource_store: ResourceStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """缓存回来的已超分封面仍按超分前的尺寸判定, 判据不能只在首次刮削成立.

    封面 1000x706 会被超分 (最长边 < 1200), 海报 700x1200 不会. 第二轮起封面在盘上已是
    2000x1412, 若只量盘上那份, 1200/1412 ≈ 0.85 会被判成偏矮而裁切.
    """
    from amane.sr.run import SrResult

    async def fake_run_sr(inp: Path, out: Path, cfg: object, data_dir: Path, **kwargs: object) -> SrResult:
        with Image.open(inp) as img:
            Image.new("RGB", (img.width * 2, img.height * 2), "green").save(out)
        return SrResult(success=True, output=out)

    monkeypatch.setattr(pipeline_mod, "run_SR", fake_run_sr)

    client = FakeClient({"https://s/t.jpg": (1000, 706), "https://s/p.jpg": (700, 1200)})
    cfg = HotSettings(
        sr=SrConfig(enabled=True),
        scraping=ScrapingConfig(field_priority={}, poster_crop_skip_ratio=0.9),
    )

    for _ in range(2):
        out = await materialize_images(
            ["https://s/p.jpg"],
            ["https://s/t.jpg"],
            [],
            resource_store,
            cast("WebClient", client),
            cfg,
            tmp_path,
            content_type=ContentType.CENSORED,
        )
        assert out.poster_urls == ["https://s/p.jpg"]  # 两轮都保留来源海报

    thumb = await resource_store.get_by_url("https://s/t.jpg")
    assert thumb is not None and thumb.meta is not None
    assert thumb.meta["sr"]["scale"] == 2  # 判裁切据它从盘上尺寸除回


@pytest.mark.asyncio
async def test_short_poster_cached_after_upscale_still_crops(
    resource_store: ResourceStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """候选已被超分并缓存时仍按超分前的尺寸判矮: 盘上放大版会让它冒充够高而漏裁.

    首轮没有封面, 候选 400x600 走到「不裁」分支被超分成 800x1200 并缓存. 次轮来了一张
    1300x900 的封面 (最长边 ≥ 1200, 不超分): 判据若量盘上那份, 1200/900 ≈ 1.33 判成够高,
    而来源比例 600/900 ≈ 0.67 本该裁切.
    """
    from amane.sr.run import SrResult

    async def fake_run_sr(inp: Path, out: Path, cfg: object, data_dir: Path, **kwargs: object) -> SrResult:
        with Image.open(inp) as img:
            Image.new("RGB", (img.width * 2, img.height * 2), "green").save(out)
        return SrResult(success=True, output=out)

    monkeypatch.setattr(pipeline_mod, "run_SR", fake_run_sr)

    client = FakeClient({"https://s/t.jpg": (1300, 900), "https://s/p.jpg": (400, 600)})
    cfg = HotSettings(
        sr=SrConfig(enabled=True),
        scraping=ScrapingConfig(field_priority={}, poster_crop_skip_ratio=0.9),
    )

    # 首轮无封面: 无判据可依, 候选原样保留并被超分.
    await materialize_images(
        ["https://s/p.jpg"],
        [],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    poster = await resource_store.get_by_url("https://s/p.jpg")
    assert poster is not None and poster.meta is not None
    assert poster.meta["sr"]["scale"] == 2  # 判裁切按它除回 400x600
    assert Image.open(resource_store.full_path(poster)).size == (800, 1200)

    # 次轮封面到位, 候选命中缓存: 判据须用来源比例而不是盘上放大版.
    out = await materialize_images(
        ["https://s/p.jpg"],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert len(out.poster_urls) == 1
    assert out.poster_urls[0].startswith(pipeline_mod.RESOURCE_URL_PREFIX)  # 从封面裁, 没有留下放大版候选


@pytest.mark.asyncio
async def test_download_resources_extrafanart_only_skips_thumb(resource_store: ResourceStore, tmp_path: Path):
    """只选剧照时不下载 thumb: 兜底 acquire 的 thumb 只服务于裁切, 而裁切要 poster 一起参与."""
    from amane.config import DownloadableResource

    client = FakeClient({"https://s/t.jpg": (800, 538), "https://s/p.jpg": (400, 600)})
    cfg = HotSettings(scraping=ScrapingConfig(download_resources=[DownloadableResource.extrafanart], field_priority={}))

    await materialize_images(
        ["https://s/p.jpg"],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )

    assert client.downloaded == []
    assert await resource_store.get_by_url("https://s/t.jpg") is None


@pytest.mark.asyncio
async def test_download_resources_gates_acquire(resource_store: ResourceStore, tmp_path: Path):
    """未选中的类型不写入 Resource."""
    from amane.config import DownloadableResource, ScrapingConfig

    client = FakeClient(
        {
            "https://s/t.jpg": (800, 538),
            "https://s/p.jpg": (400, 600),
            "https://s/trailer.mp4": (1, 1),
        }
    )
    cfg = HotSettings(scraping=ScrapingConfig(download_resources=[DownloadableResource.thumb], field_priority={}))
    await materialize_images(
        ["https://s/p.jpg"],
        ["https://s/t.jpg"],
        ["https://s/trailer.mp4"],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
        extrafanart_urls={"javdb": ["https://s/e1.jpg"]},
    )
    assert await resource_store.get_by_url("https://s/t.jpg") is not None
    assert await resource_store.get_by_url("https://s/p.jpg") is None
    assert await resource_store.get_by_url("https://s/trailer.mp4") is None
    assert "https://s/t.jpg" in client.downloaded
    assert "https://s/p.jpg" not in client.downloaded
    assert "https://s/trailer.mp4" not in client.downloaded


@pytest.mark.asyncio
async def test_redundant_candidate_not_downloaded(resource_store: ResourceStore, tmp_path: Path):
    """首选候选成功即停: 同一张图的后续地址不下载, 只在元数据里留作回退."""
    client = FakeClient(sizes={"https://s/hi.jpg": (800, 538), "https://s/std.jpg": (800, 538)})
    out = await materialize_images(
        ["https://s/hi.jpg", "https://s/std.jpg"],
        [],
        [],
        resource_store,
        cast("WebClient", client),
        HotSettings(),
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.poster_urls == ["https://s/hi.jpg", "https://s/std.jpg"]
    assert client.downloaded == ["https://s/hi.jpg"]
    assert await resource_store.get_by_url("https://s/std.jpg") is None


@pytest.mark.asyncio
async def test_poster_reordered_when_first_url_dead(resource_store: ResourceStore, tmp_path: Path):
    """poster 首位 URL 下载失败 → 成功者前置 (无 thumb 不触发裁剪)."""
    client = FakeClient(sizes={"https://s/live.jpg": (400, 600)}, fail={"https://s/dead.jpg"})
    out = await materialize_images(
        ["https://s/dead.jpg", "https://s/live.jpg"],
        [],
        [],
        resource_store,
        cast("WebClient", client),
        HotSettings(),
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.poster_urls == ["https://s/live.jpg", "https://s/dead.jpg"]
    assert "https://s/dead.jpg" in client.downloaded  # 死 URL 仍尝试下载


@pytest.mark.asyncio
async def test_thumb_trailer_reordered_when_first_dead(resource_store: ResourceStore, tmp_path: Path):
    """thumb/trailer 首位 URL 下载失败 → 成功者前置."""
    client = FakeClient(sizes={"https://s/live.jpg": (800, 538)}, fail={"https://s/dead.jpg", "https://s/dead.mp4"})
    settings = HotSettings()
    settings.scraping.download_resources.append(DownloadableResource.trailer)
    out = await materialize_images(
        [],
        ["https://s/dead.jpg", "https://s/live.jpg"],
        ["https://s/dead.mp4", "https://s/trailer.mp4"],
        resource_store,
        cast("WebClient", client),
        settings,
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.thumb_urls == ["https://s/live.jpg", "https://s/dead.jpg"]
    assert out.trailer_urls == ["https://s/trailer.mp4", "https://s/dead.mp4"]


@pytest.mark.asyncio
@pytest.mark.parametrize("deny_staging", [False, True])
async def test_manual_crop_image_external_source(
    resource_store: ResourceStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deny_staging: bool
) -> None:
    client = FakeClient({"https://s/a.jpg": (800, 538)})
    save = Image.Image.save
    rejected: list[Path] = []

    def save_image(image: Image.Image, path: Path, format: str | None = None, **kwargs: object) -> None:
        if deny_staging and ".part" in path.name and image.width == 400:
            rejected.append(path)
            raise OSError(errno.ENOSPC, "not enough space for a sibling image")
        save(image, path, format=format, **kwargs)

    monkeypatch.setattr(Image.Image, "save", save_image)

    url = await manual_crop_image(
        "https://s/a.jpg",
        (0, 0, 400, 538),
        resource_store,
        cast("WebClient", client),
        HotSettings(),
        tmp_path,
        subject="头像",
    )

    assert url.startswith(pipeline_mod.RESOURCE_URL_PREFIX)
    got = await resource_store.get_by_url_hash(url.rsplit("/", 1)[-1])
    assert got is not None
    record, path = got
    assert record.meta == {"op": "crop", "src": "https://s/a.jpg", "args": "box:0,0,400,538"}
    assert Image.open(path).size == (400, 538)
    assert len(rejected) == int(deny_staging)
    assert not any(staged.exists() for staged in rejected)


@pytest.mark.asyncio
async def test_manual_crop_image_rotation_records_args_and_dims(resource_store: ResourceStore, tmp_path: Path):
    """旋转后按互换的宽高校验并裁切; 派生键带角度, 与不转的结果分开."""
    client = FakeClient({"https://s/a.jpg": (800, 538)})
    common = (resource_store, cast("WebClient", client), HotSettings(), tmp_path)

    rotated = await manual_crop_image("https://s/a.jpg", (0, 0, 538, 538), *common, subject="封面图", rotation=90)
    got = await resource_store.get_by_url_hash(rotated.rsplit("/", 1)[-1])
    assert got is not None
    record, path = got
    assert record.meta == {"op": "crop", "src": "https://s/a.jpg", "args": "box:0,0,538,538:r90"}
    assert Image.open(path).size == (538, 538)

    plain = await manual_crop_image("https://s/a.jpg", (0, 0, 538, 538), *common, subject="封面图")
    assert plain != rotated
    again = await manual_crop_image("https://s/a.jpg", (0, 0, 538, 538), *common, subject="封面图", rotation=90)
    assert again == rotated  # 同角度同框命中缓存


@pytest.mark.asyncio
async def test_manual_crop_image_exif_source_uses_oriented_size(resource_store: ResourceStore, tmp_path: Path):
    """方向 6 的源图 (400x300) 按转正后 300x400 校验与裁切."""
    client = FakeClient({"https://s/o6.jpg": (400, 300)}, orientations={"https://s/o6.jpg": 6})
    args = (resource_store, cast("WebClient", client), HotSettings(), tmp_path)

    url = await manual_crop_image("https://s/o6.jpg", (0, 0, 300, 400), *args, subject="头像")
    got = await resource_store.get_by_url_hash(url.rsplit("/", 1)[-1])
    assert got is not None
    record, path = got
    assert record.meta == {"op": "crop", "src": "https://s/o6.jpg", "args": "box:0,0,300,400"}
    assert Image.open(path).size == (300, 400)

    with pytest.raises(ValueError, match="裁切区域无效"):
        await manual_crop_image("https://s/o6.jpg", (0, 0, 400, 300), *args, subject="头像")


@pytest.mark.asyncio
async def test_manual_crop_image_internal_source_records_locator(resource_store: ResourceStore, tmp_path: Path):
    async def producer(dest: Path) -> bool:
        Image.new("RGB", (400, 538), "blue").save(dest)
        return True

    seed = await resource_store.acquire_derived("https://s/orig.jpg", "crop", "box:0,0,400,538", producer)
    assert seed is not None
    internal = f"{pipeline_mod.RESOURCE_URL_PREFIX}/{ResourceStore.url_hash(seed.url)}"

    class _ExplodingClient:
        async def download(self, url: str, dest: Path, **kwargs: object) -> bool:
            raise AssertionError("内部源不应触网")

    url = await manual_crop_image(
        internal,
        (0, 0, 200, 269),
        resource_store,
        cast("WebClient", _ExplodingClient()),
        HotSettings(),
        tmp_path,
        subject="头像",
    )

    got = await resource_store.get_by_url_hash(url.rsplit("/", 1)[-1])
    assert got is not None
    record, path = got
    assert record.meta is not None
    assert record.meta["src"] == seed.url  # 底层 locator, 而非内部 URL
    assert Image.open(path).size == (200, 269)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_url", "box", "rotation", "message"),
    [
        ("https://s/missing.jpg", (0, 0, 10, 10), 0, "无法获取头像"),
        ("data:image/png;base64,AAAA", (0, 0, 10, 10), 0, "无法获取头像"),
        ("https://s/video.mp4", (0, 0, 10, 10), 0, "头像无法读取"),
        ("https://s/a.jpg", (10, 0, 5, 10), 0, "裁切区域无效"),
        ("https://s/a.jpg", (0, 0, 800, 538), 90, "裁切区域无效"),
    ],
)
async def test_manual_crop_image_invalid_inputs(
    resource_store: ResourceStore,
    tmp_path: Path,
    source_url: str,
    box: tuple[int, int, int, int],
    rotation: CropRotation,
    message: str,
):
    client = FakeClient({"https://s/a.jpg": (800, 538)}, fail={"https://s/missing.jpg"})
    with pytest.raises(ValueError, match=message):
        await manual_crop_image(
            source_url,
            box,
            resource_store,
            cast("WebClient", client),
            HotSettings(),
            tmp_path,
            subject="头像",
            rotation=rotation,
        )


@pytest.mark.asyncio
async def test_all_urls_fail_keeps_order(resource_store: ResourceStore, tmp_path: Path):
    """全部 URL 下载失败 → 列表保持原序 (死 URL 留尾供来源恢复后重试)."""
    client = FakeClient(sizes={}, fail={"https://s/a.jpg", "https://s/b.jpg"})
    out = await materialize_images(
        ["https://s/a.jpg", "https://s/b.jpg"],
        [],
        [],
        resource_store,
        cast("WebClient", client),
        HotSettings(),
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.poster_urls == ["https://s/a.jpg", "https://s/b.jpg"]


@pytest.mark.asyncio
async def test_unselected_kind_not_reordered(resource_store: ResourceStore, tmp_path: Path):
    """未选中下载的类型不重排 (无逐 URL 成败信息)."""
    from amane.config import DownloadableResource, ScrapingConfig

    cfg = HotSettings(scraping=ScrapingConfig(download_resources=[DownloadableResource.thumb], field_priority={}))
    client = FakeClient(sizes={"https://s/t.jpg": (800, 538)})
    out = await materialize_images(
        ["https://s/p1.jpg", "https://s/p2.jpg"],
        ["https://s/t.jpg"],
        [],
        resource_store,
        cast("WebClient", client),
        cfg,
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.poster_urls == ["https://s/p1.jpg", "https://s/p2.jpg"]


@pytest.mark.asyncio
async def test_cache_hit_counts_as_success(resource_store: ResourceStore, tmp_path: Path):
    """Resource 缓存命中计成功: 已缓存 URL 前置, 且不重复下载."""
    seed = FakeClient(sizes={"https://s/live.jpg": (800, 538)})
    assert await resource_store.acquire("https://s/live.jpg", cast("WebClient", seed)) is not None

    client = FakeClient(sizes={}, fail={"https://s/dead.jpg"})
    out = await materialize_images(
        ["https://s/dead.jpg", "https://s/live.jpg"],
        [],
        [],
        resource_store,
        cast("WebClient", client),
        HotSettings(),
        tmp_path,
        content_type=ContentType.CENSORED,
    )
    assert out.poster_urls == ["https://s/live.jpg", "https://s/dead.jpg"]
    assert "https://s/live.jpg" not in client.downloaded  # 缓存命中, 无网络请求
    assert "https://s/dead.jpg" in client.downloaded
