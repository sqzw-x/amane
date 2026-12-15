"""测试 amane.pipeline - ScrapeHandler 和 RefreshHandler"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from amane.aggregate import AggregatedMetadata
from amane.config import HotSettings, ScrapingConfig
from amane.crawlers.models import FetchOptions, MediaMetadata, SearchQuery
from amane.db.models import MediaFileStatus, Task, TaskStatus, TaskType
from amane.enums import MetadataField, SiteName
from amane.handlers import CacheKind, RefreshHandler, RefreshPayload, ScanMode, ScrapeHandler, ScrapePayload
from amane.library import CleanupInventory, InventorySource, InventoryStore, LibraryFileKind, LibraryHit, scan_inventory
from amane.net.errors import FailureKind, RequestError, RequestFailure
from amane.observability import Recorder
from amane.parsing import ContentType
from amane.plugins.models import SourceDescriptor

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from amane.db.repository import Repository
    from amane.media import ResourceStore

# --- 辅助类 ---


class MockCrawler:
    name = SiteName.JAVDB

    def __init__(self, client=None):
        self.client = client

    async def fetch(self, query, options=None) -> MediaMetadata | None:
        return MediaMetadata.model_validate(
            {
                "number": "MIDV-123",
                "title": "Mock Title",
                "actors": ["Actor A"],
                "tags": ["Drama"],
                "studio": "MockStudio",
            }
        )


class EmptySearchCrawler:
    """返回空搜索结果的爬虫"""

    name = SiteName.FC2

    def __init__(self, client=None):
        self.client = client

    async def fetch(self, query, options=None) -> MediaMetadata | None:
        return None


class FakeFactory:
    """伪造的 CrawlerFactory, 返回预配置的爬虫实例"""

    def __init__(self, crawlers: dict):
        self._crawlers = crawlers

    async def get(self, name: str):
        return self._crawlers.get(name)

    async def get_crawlers(self, names: Iterable[str]) -> dict:
        result = {}
        for name in names:
            crawler = await self.get(name)
            if crawler is not None:
                result[name] = crawler
        return result


@pytest.fixture
def factory():
    return FakeFactory({"javdb": MockCrawler()})


@pytest.fixture
def handler(repo, factory, resource_store):
    return ScrapeHandler(repo=repo, factory=factory, resource_store=resource_store, pipeline_config=HotSettings())


# --- ScrapeHandler 测试 ---


class TestScrapeHandler:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_successful_scrape(self, repo: Repository, handler):
        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        result = await handler.handle(
            ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED)
        )
        assert result.success is True
        # 验证元数据已存储
        metadata = await repo.get_metadata_by_number("MIDV-123")
        assert metadata is not None
        assert metadata.title == "Mock Title"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_payload_content_type_lands_on_new_entry(self, repo: Repository, resource_store):
        """payload 的条目类型写进新建条目, 不按番号重新推断."""
        factory = RecordingFactory({"javdb": MockCrawler()})
        config = _config_with({ContentType.WESTERN: [SiteName.JAVDB]})
        h = ScrapeHandler(repo=repo, factory=factory, resource_store=resource_store, pipeline_config=config)

        media = await repo.create_media_file(library_id=1, path="/media/MD-0123.mp4")
        result = await h.handle(
            ScrapePayload(media_file_id=media.id, number="MD-0123", content_type=ContentType.WESTERN)
        )

        assert result.success is True
        metadata = await repo.get_metadata_by_number("MD-0123")
        assert metadata is not None
        assert metadata.content_type is ContentType.WESTERN

    @pytest.mark.asyncio(loop_scope="function")
    async def test_skips_locked_fields_end_to_end(self, repo: Repository, handler):
        """自动刮削跳过锁定字段, 未锁定字段正常更新, 锁定字段的来源标注保留."""
        seeded = await repo.upsert_metadata(
            number="MIDV-123", title="Manual", tags=["keep"], field_sources={"title": "manual-src"}
        )
        assert seeded.id is not None
        await repo.set_metadata_locks(seeded.id, [MetadataField.TITLE])

        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        result = await handler.handle(
            ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED)
        )

        assert result.success is True
        updated = await repo.get_metadata_by_number("MIDV-123")
        assert updated is not None
        assert updated.title == "Manual"
        assert updated.tags == ["Drama"]
        assert updated.field_sources["title"] == "manual-src"
        assert updated.locked_fields == ["title"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_reports_determinate_progress(self, repo: Repository, handler):
        """ScrapeHandler 上报 determinate 进度: 字段获取 → materialize → done."""
        events: list[tuple[int, int, str]] = []

        async def capture(current: int, total: int, message: str = "") -> None:
            events.append((current, total, message))

        handler.set_progress_callback(capture)
        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        result = await handler.handle(
            ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED)
        )
        assert result.success is True

        assert events
        total = events[-1][1]
        assert total > 0
        assert events[0] == (0, total, "fetch")
        assert events[-1] == (total, total, "done")
        assert all(t == total for _, t, _ in events)
        assert [c for c, _, _ in events] == sorted(c for c, _, _ in events)
        assert any(m == "materialize" for _, _, m in events)
        # 获取结束抬到标量满分 (= total - 2, 留给 materialize/persist)
        assert any(c == total - 2 and m == "fetch" for c, _, m in events)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_updates_media_file_status(self, repo: Repository, handler):
        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        assert media.id is not None
        await handler.handle(
            ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED)
        )
        updated = await repo.get_media_file(media.id)
        assert updated is not None
        assert updated.status == MediaFileStatus.SCRAPED

    @pytest.mark.asyncio(loop_scope="function")
    async def test_missing_payload_fields_raises(self, handler):
        """parse_payload 在字段缺失时抛出异常"""
        with pytest.raises((TypeError, KeyError, ValidationError)):
            handler.parse_payload({"media_file_id": 1})

    @pytest.mark.asyncio(loop_scope="function")
    async def test_no_results_marks_failed(self, repo: Repository, resource_store, tmp_path: Path):
        """所有爬虫返回空结果时标记失败, 站点明细随失败结果返回"""
        empty_factory = FakeFactory({"javdb": EmptySearchCrawler()})
        h = ScrapeHandler(
            repo=repo,
            factory=empty_factory,
            resource_store=resource_store,
            pipeline_config=HotSettings(),
        )
        media = await repo.create_media_file(library_id=1, path="/media/TEST-001.mp4")
        # 站点明细来自 `Recorder`, 没有它时失败载荷只有 `failed_sites`.
        recorder = Recorder.begin(
            tmp_path, Task(id=91, type=TaskType.SCRAPE, status=TaskStatus.RUNNING, payload={}), HotSettings()
        )
        try:
            result = await h.handle(
                ScrapePayload(media_file_id=media.id, number="TEST-001", content_type=ContentType.CENSORED)
            )
        finally:
            recorder.close()

        assert result.success is False
        # 失败也要带结果载荷, 否则界面只剩一句错误, 说不清是哪个站点怎么了.
        assert result.result is not None
        assert result.result.metadata_id is None
        assert result.result.failed_sites == ["javdb"]
        assert [(row.site, row.outcome, row.reason) for row in result.result.outcomes] == [
            ("javdb", "failed", "no_usable_metadata")
        ]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_empty_scalars_with_image_still_succeeds(self, repo: Repository, resource_store):
        """标量全空但有海报 → 仍算抓到数据, 不整单失败."""

        class PosterOnlyCrawler:
            name = SiteName.JAVDB

            def __init__(self, client=None):
                self.client = client

            async def fetch(self, query, options=None) -> MediaMetadata | None:
                return MediaMetadata(number=query.number, poster_urls=["http://p.jpg"])

        h = ScrapeHandler(
            repo=repo,
            factory=FakeFactory({"javdb": PosterOnlyCrawler()}),
            resource_store=resource_store,
            pipeline_config=HotSettings(),
        )
        media = await repo.create_media_file(library_id=1, path="/media/POSTER-001.mp4")
        result = await h.handle(
            ScrapePayload(media_file_id=media.id, number="POSTER-001", content_type=ContentType.CENSORED)
        )
        assert result.success is True
        assert result.result is not None
        assert result.result.field_sources == {}
        metadata = await repo.get_metadata_by_number("POSTER-001")
        assert metadata is not None
        assert metadata.poster_urls == ["http://p.jpg"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_locked_source_preserved_when_scalars_empty(self, repo: Repository, resource_store):
        """标量全空的成功刮削也不冲掉锁定字段的来源标注."""
        seeded = await repo.upsert_metadata(number="POSTER-001", title="Manual", field_sources={"title": "manual-src"})
        assert seeded.id is not None
        await repo.set_metadata_locks(seeded.id, [MetadataField.TITLE])

        class PosterOnlyCrawler:
            name = SiteName.JAVDB

            def __init__(self, client=None):
                self.client = client

            async def fetch(self, query, options=None) -> MediaMetadata | None:
                return MediaMetadata(number=query.number, poster_urls=["http://p.jpg"])

        h = ScrapeHandler(
            repo=repo,
            factory=FakeFactory({"javdb": PosterOnlyCrawler()}),
            resource_store=resource_store,
            pipeline_config=HotSettings(),
        )
        media = await repo.create_media_file(library_id=1, path="/media/POSTER-001.mp4")
        result = await h.handle(
            ScrapePayload(media_file_id=media.id, number="POSTER-001", content_type=ContentType.CENSORED)
        )

        assert result.success is True
        metadata = await repo.get_metadata_by_number("POSTER-001")
        assert metadata is not None
        assert metadata.title == "Manual"
        assert metadata.field_sources == {"title": "manual-src"}
        assert metadata.poster_urls == ["http://p.jpg"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_declared_source_receives_partial_result(self, repo: Repository, resource_store):
        """第二段来源收到第一段已定值的标量与已抓到的图片地址, 第一段来源收到 None."""

        class RecordingFetcher:
            def __init__(self, metadata: MediaMetadata) -> None:
                self._metadata = metadata
                self.partials: list[AggregatedMetadata | None] = []

            async def fetch(self, query, options=None) -> MediaMetadata | None:
                self.partials.append(query.partial_result)
                return self._metadata

        declared = RecordingFetcher(
            MediaMetadata(number="PHASE-001", title="FromDeclared", poster_urls=["http://p2.jpg"])
        )
        first_phase = RecordingFetcher(
            MediaMetadata(number="PHASE-001", title="FromPhase1", poster_urls=["http://p1.jpg"])
        )
        catalog = (SourceDescriptor(id="javdb", name="javdb", traits=frozenset({"needs_partial"})),)
        h = ScrapeHandler(
            repo=repo,
            factory=FakeFactory({"dmm": first_phase, "javdb": declared}),
            resource_store=resource_store,
            pipeline_config=HotSettings(),
            source_catalog=catalog,
        )
        media = await repo.create_media_file(library_id=1, path="/media/PHASE-001.mp4")
        result = await h.handle(
            ScrapePayload(media_file_id=media.id, number="PHASE-001", content_type=ContentType.CENSORED)
        )

        assert result.success is True
        assert first_phase.partials == [None]
        assert len(declared.partials) == 1
        # dmm 是默认路由里各标量字段的链首且在第一段已返回, 其取值必须出现在第二段的入参上.
        assert declared.partials[0] is not None
        assert declared.partials[0].title == "FromPhase1"
        assert declared.partials[0].poster_urls == ["http://p1.jpg"]
        # 段间只作参考: 入库列表仍按字段链拼接两段贡献.
        metadata = await repo.get_metadata_by_number("PHASE-001")
        assert metadata is not None
        assert metadata.poster_urls == ["http://p1.jpg", "http://p2.jpg"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_builtin_trait_defers_without_injected_catalog(self, repo: Repository, resource_store):
        """未注入来源目录时, 内置来源的 traits 由 profile 合成的 descriptor 提供."""

        class RecordingFetcher:
            def __init__(self, metadata: MediaMetadata) -> None:
                self._metadata = metadata
                self.partials: list[AggregatedMetadata | None] = []

            async def fetch(self, query, options=None) -> MediaMetadata | None:
                self.partials.append(query.partial_result)
                return self._metadata

        declared = RecordingFetcher(MediaMetadata(number="PHASE-002", title="FromOfficial"))
        first_phase = RecordingFetcher(MediaMetadata(number="PHASE-002", title="FromDMM"))
        h = ScrapeHandler(
            repo=repo,
            factory=FakeFactory({"dmm": first_phase, "official": declared}),
            resource_store=resource_store,
            pipeline_config=_config_with({ContentType.CENSORED: [SiteName.DMM, SiteName.OFFICIAL]}),
        )
        media = await repo.create_media_file(library_id=1, path="/media/PHASE-002.mp4")
        result = await h.handle(
            ScrapePayload(media_file_id=media.id, number="PHASE-002", content_type=ContentType.CENSORED)
        )

        assert result.success is True
        assert first_phase.partials == [None]
        assert declared.partials[0] is not None
        assert declared.partials[0].title == "FromDMM"

    @pytest.mark.parametrize(
        ("content_type", "expect_internal"),
        [
            (ContentType.CENSORED, True),
            (ContentType.WESTERN, False),
        ],
    )
    @pytest.mark.asyncio(loop_scope="function")
    async def test_materializes_poster_by_content_type(
        self, repo: Repository, resource_store, content_type: ContentType, expect_internal: bool
    ):
        """有 web_client 时, scrape 物化: 仅有码与无码把偏矮的候选裁成内部海报."""
        from typing import ClassVar, cast

        from PIL import Image

        from amane.media.pipeline import RESOURCE_URL_PREFIX
        from amane.net.http import WebClient

        class ImgCrawler:
            name = SiteName.JAVDB

            def __init__(self, client=None):
                pass

            async def fetch(self, query, options=None) -> MediaMetadata | None:
                return MediaMetadata(
                    number="MIDV-123",
                    title="T",
                    thumb_urls=["https://s/t.jpg"],
                    poster_urls=["https://s/p.jpg"],
                )

        class FakeWebClient:
            sizes: ClassVar = {"https://s/t.jpg": (800, 538), "https://s/p.jpg": (300, 420)}

            async def download(self, url, dest, **kwargs) -> bool:
                dest.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", self.sizes[url], "blue").save(dest)
                return True

            async def get_filesize(self, url, **kwargs):
                return None

            async def resolve_final_url(self, url, **kwargs) -> str:
                return url

        h = ScrapeHandler(
            repo=repo,
            factory=FakeFactory({"javdb": ImgCrawler()}),
            resource_store=resource_store,
            pipeline_config=HotSettings(),
            web_client=cast("WebClient", FakeWebClient()),
        )
        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        result = await h.handle(ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=content_type))
        assert result.success is True
        metadata = await repo.get_metadata_by_number("MIDV-123")
        assert metadata is not None
        assert metadata.poster_urls is not None and len(metadata.poster_urls) == 1
        if expect_internal:
            assert metadata.poster_urls[0].startswith(RESOURCE_URL_PREFIX)  # 内部派生 (裁剪)
        else:
            assert metadata.poster_urls == ["https://s/p.jpg"]  # 外部候选原样
        assert metadata.thumb_urls == ["https://s/t.jpg"]  # 外部原样


# --- content_routes 资格真值 + 有序路由 ---


class RecordingFactory:
    """记录被请求的站点名, 返回这些名字对应的 MockCrawler."""

    def __init__(self, available: dict):
        self._available = available
        self.requested: list[str] = []

    async def get_crawlers(self, names):
        self.requested = list(names)
        return {n: self._available[n] for n in names if n in self._available}


def _config_with(routes, field_priority=None, field_blacklist=None):
    scraping = ScrapingConfig(
        content_routes=routes,
        field_priority=field_priority or {},
        field_blacklist=field_blacklist or {},
    )
    return HotSettings(scraping=scraping)


class TestContentRoutesFiltering:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_only_routed_sites_requested(self, repo: Repository, resource_store):
        """content_routes 决定 content_type 下哪些站点被请求."""
        available = {
            "javdb": MockCrawler(),
            "dmm": MockCrawler(),
            "javbus": MockCrawler(),
        }
        factory = RecordingFactory(available)
        config = _config_with({ContentType.CENSORED: [SiteName.JAVDB, SiteName.DMM]})
        h = ScrapeHandler(repo=repo, factory=factory, resource_store=resource_store, pipeline_config=config)

        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        await h.handle(ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED))

        assert set(factory.requested) == {SiteName.JAVDB, SiteName.DMM}
        assert SiteName.JAVBUS not in factory.requested

    @pytest.mark.asyncio(loop_scope="function")
    async def test_empty_route_returns_error(self, repo: Repository, resource_store):
        """content_routes 对应项为空列表时该类型刮削失败."""
        factory = RecordingFactory({"javbus": MockCrawler()})
        config = _config_with({ContentType.CENSORED: [SiteName.JAVBUS], ContentType.FC2: []})
        h = ScrapeHandler(repo=repo, factory=factory, resource_store=resource_store, pipeline_config=config)

        media = await repo.create_media_file(library_id=1, path="/media/FC2-1.mp4")
        result = await h.handle(ScrapePayload(media_file_id=media.id, number="FC2-1", content_type=ContentType.FC2))

        assert result.success is False
        assert result.error is not None
        assert "没有可用来源" in result.error

    @pytest.mark.asyncio(loop_scope="function")
    async def test_prefer_outside_route_not_requested(self, repo: Repository, resource_store):
        """prefer 不在 route 内的站不会被 get_crawlers 请求."""
        available = {
            "javdb": MockCrawler(),
            "iqqtv": MockCrawler(),
        }
        factory = RecordingFactory(available)
        config = _config_with(
            {ContentType.CENSORED: [SiteName.JAVDB]}, {MetadataField.TITLE: [SiteName.IQQTV, SiteName.JAVDB]}
        )
        h = ScrapeHandler(repo=repo, factory=factory, resource_store=resource_store, pipeline_config=config)

        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        await h.handle(ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED))

        assert list(factory.requested) == [SiteName.JAVDB]
        assert SiteName.IQQTV not in factory.requested

    @pytest.mark.asyncio(loop_scope="function")
    async def test_title_blacklist_uses_next_site(self, repo: Repository, resource_store):
        """title 排除 javdb 后取 dmm; studio 仍可用 javdb."""

        class TitledCrawler:
            def __init__(self, title: str, studio: str):
                self._title = title
                self._studio = studio

            async def fetch(self, query, options=None) -> MediaMetadata | None:
                return MediaMetadata.model_validate(
                    {"number": "MIDV-123", "title": self._title, "studio": self._studio}
                )

        factory = RecordingFactory(
            {
                "javdb": TitledCrawler("FromJavDB", "StudioJavDB"),
                "dmm": TitledCrawler("FromDMM", "StudioDMM"),
            }
        )
        config = _config_with(
            {ContentType.CENSORED: [SiteName.JAVDB, SiteName.DMM]},
            field_blacklist={MetadataField.TITLE: [SiteName.JAVDB]},
        )
        h = ScrapeHandler(repo=repo, factory=factory, resource_store=resource_store, pipeline_config=config)

        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        result = await h.handle(
            ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED)
        )
        assert result.success is True

        metadata = await repo.get_metadata_by_number("MIDV-123")
        assert metadata is not None
        assert metadata.title == "FromDMM"
        assert metadata.studio == "StudioJavDB"
        assert set(factory.requested) == {SiteName.JAVDB, SiteName.DMM}


class TestRawCacheWriteback:
    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("raw_sites", "use_cache", "expected_sites", "expected_title"),
        [
            (
                frozenset({"freejavbt", "javdb"}),
                frozenset({CacheKind.metadata}),
                frozenset({"freejavbt", "javdb"}),
                "CachedJavDB",
            ),
            (
                frozenset({"freejavbt"}),
                frozenset({CacheKind.metadata}),
                frozenset({"freejavbt", "javdb"}),
                "Mock Title",
            ),
            (frozenset({"freejavbt", "javdb"}), frozenset(), frozenset({"javdb"}), "Mock Title"),
        ],
        ids=["removed-site-preserved", "new-site-added", "force-replaces"],
    )
    async def test_metadata_cache_raw_is_replace_add_only(
        self,
        repo: Repository,
        resource_store,
        raw_sites: frozenset[str],
        use_cache: frozenset[CacheKind],
        expected_sites: frozenset[str],
        expected_title: str,
    ):
        """metadata 缓存生效时 raw 只替换/新增; 强制刮削仍由本次结果整体替换."""
        raw: dict[str, dict] = {}
        if "freejavbt" in raw_sites:
            raw["freejavbt"] = MediaMetadata.model_validate({"number": "MIDV-123", "title": "FreeTitle"}).model_dump()
        if "javdb" in raw_sites:
            raw["javdb"] = MediaMetadata.model_validate({"number": "MIDV-123", "title": "CachedJavDB"}).model_dump()
        await repo.upsert_metadata("MIDV-123", raw=raw)

        config = _config_with({ContentType.CENSORED: [SiteName.JAVDB]})
        factory = RecordingFactory({"javdb": MockCrawler()})
        h = ScrapeHandler(repo=repo, factory=factory, resource_store=resource_store, pipeline_config=config)

        result = await h.handle(
            ScrapePayload(number="MIDV-123", content_type=ContentType.CENSORED, use_cache=set(use_cache))
        )
        assert result.success is True

        metadata = await repo.get_metadata_by_number("MIDV-123")
        assert metadata is not None
        assert set(metadata.raw) == expected_sites
        assert metadata.raw["javdb"]["title"] == expected_title
        if "freejavbt" in expected_sites:
            assert metadata.raw["freejavbt"]["title"] == "FreeTitle"


# --- 翻译集成测试 ---


class TestScrapeTranslation:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_translator_applied_to_title(self, repo: Repository, factory, resource_store):
        """配置 translator + field_language 时, 标题被翻译后再持久化."""
        from amane.enums import Language, MetadataField

        class StubTranslator:
            async def translate(self, text, target, field, *, use_cache=True):
                return f"[{target}]{text}"

        config = HotSettings()
        config.scraping.field_language = {MetadataField.TITLE: Language.ZH_CN}
        config.llm.translate_fields = [MetadataField.TITLE]
        h = ScrapeHandler(
            repo=repo,
            factory=factory,
            resource_store=resource_store,
            pipeline_config=config,
            translator=StubTranslator(),
        )
        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        await h.handle(ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED))

        metadata = await repo.get_metadata_by_number("MIDV-123")
        assert metadata is not None
        assert metadata.title == "[zh_cn]Mock Title"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_translator_failure_keeps_original(self, repo: Repository, factory, resource_store):
        """translator 抛异常时降级保留原值, 刮削不失败 (失败即跳过)."""
        from amane.enums import Language, MetadataField

        class BrokenTranslator:
            async def translate(self, text, target, field, *, use_cache=True):
                raise RuntimeError("llm down")

        config = HotSettings()
        config.scraping.field_language = {MetadataField.TITLE: Language.ZH_CN}
        h = ScrapeHandler(
            repo=repo,
            factory=factory,
            resource_store=resource_store,
            pipeline_config=config,
            translator=BrokenTranslator(),
        )
        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123.mp4")
        result = await h.handle(
            ScrapePayload(media_file_id=media.id, number="MIDV-123", content_type=ContentType.CENSORED)
        )

        assert result.success is True
        metadata = await repo.get_metadata_by_number("MIDV-123")
        assert metadata is not None
        assert metadata.title == "Mock Title"


# --- RefreshHandler 测试 ---


class TestRefreshHandler:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_scan_and_add_files(self, repo: Repository, tmp_path):
        """扫描目录, 注册新文件"""
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
        (tmp_path / "SSIS-456.mkv").write_bytes(b"\x00" * 100)
        (tmp_path / "readme.txt").write_text("not a media file")

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path)))

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 2
        assert result.result.removed == 0
        assert result.result.scrape == 2

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("subtitle_extensions", "subtitle_name", "stored", "expected"),
        [
            pytest.param([".srt"], "MIDV-771.srt", False, True, id="命中置真"),
            pytest.param([".srt"], None, True, False, id="同目录无字幕置假"),
            pytest.param([], "MIDV-771.srt", True, False, id="库关闭字幕发现置假"),
        ],
    )
    async def test_scan_syncs_external_subtitle(
        self,
        repo: Repository,
        tmp_path: Path,
        subtitle_extensions: list[str],
        subtitle_name: str | None,
        stored: bool,
        expected: bool,
    ):
        """存量行的外挂字幕标记只在库扫描时补齐: 迁移不回填, 登记与改 path 都不覆盖既有行."""
        video = tmp_path / "MIDV-771.mp4"
        video.write_bytes(b"\x00" * 100)
        if subtitle_name is not None:
            (tmp_path / subtitle_name).touch()
        lib = await repo.create_library(
            name="t", path=str(tmp_path), write_nfo=False, subtitle_extensions=subtitle_extensions
        )
        assert lib.id is not None
        media = await repo.create_media_file(library_id=lib.id, path=str(video), has_external_subtitle=stored)
        assert media.id is not None

        result = await RefreshHandler(repo=repo).handle(
            RefreshPayload(library_id=lib.id, path=str(tmp_path), scrape=set())
        )

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 0
        synced = await repo.get_media_file(media.id)
        assert synced is not None
        assert synced.has_external_subtitle is expected

    @pytest.mark.asyncio(loop_scope="function")
    async def test_scan_syncs_only_walked_rows(self, repo: Repository, tmp_path: Path):
        """按遍历所见回写: 范围外的行不动, 已一致的行不写库."""
        lib_root = tmp_path / "lib"
        (lib_root / "hit").mkdir(parents=True)
        (lib_root / "hit" / "MIDV-772.mp4").write_bytes(b"\x00" * 100)
        (lib_root / "kept").mkdir()
        (lib_root / "kept" / "MIDV-773.mp4").write_bytes(b"\x00" * 100)
        (lib_root / "kept" / "MIDV-773.srt").touch()
        (lib_root / "outside").mkdir()
        (lib_root / "outside" / "MIDV-774.mp4").write_bytes(b"\x00" * 100)
        (lib_root / "outside" / "MIDV-774.srt").touch()
        lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False, subtitle_extensions=[".srt"])
        assert lib.id is not None
        stale = await repo.create_media_file(
            library_id=lib.id, path=str(lib_root / "hit" / "MIDV-772.mp4"), has_external_subtitle=True
        )
        kept = await repo.create_media_file(
            library_id=lib.id, path=str(lib_root / "kept" / "MIDV-773.mp4"), has_external_subtitle=True
        )
        outside = await repo.create_media_file(
            library_id=lib.id, path=str(lib_root / "outside" / "MIDV-774.mp4"), has_external_subtitle=False
        )
        assert stale.id is not None and kept.id is not None and outside.id is not None
        kept_before = await repo.get_media_file(kept.id)
        assert kept_before is not None

        result = await RefreshHandler(repo=repo).handle(
            RefreshPayload(library_id=lib.id, path=str(lib_root / "hit"), scrape=set())
        )

        assert result.success is True
        synced = await repo.get_media_file(stale.id)
        assert synced is not None
        assert synced.has_external_subtitle is False
        untouched_by_scope = await repo.get_media_file(outside.id)
        assert untouched_by_scope is not None
        assert untouched_by_scope.has_external_subtitle is False
        # 范围内已一致的行不写库: 写库会刷新 updated_at.
        kept_after = await repo.get_media_file(kept.id)
        assert kept_after is not None
        assert kept_after.has_external_subtitle is True
        assert kept_after.updated_at == kept_before.updated_at

    @pytest.mark.asyncio(loop_scope="function")
    async def test_unscoped_scan_writes_cleanup_inventory(self, repo: Repository, tmp_path: Path):
        """整库范围的入库扫描顺带产出清单: 无效文件与空目录都在里面, 面板不必再扫一次."""
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
        (tmp_path / "ad.mp4").write_bytes(b"\x00" * 10)
        (tmp_path / "empty").mkdir()
        lib = await repo.create_library(name="t", path=str(tmp_path), write_nfo=False, blacklist_patterns=["ad"])
        assert lib.id is not None
        store = InventoryStore()

        result = await RefreshHandler(repo=repo, inventory_store=store).handle(
            RefreshPayload(library_id=lib.id, path=str(tmp_path), scrape=set())
        )

        assert result.success is True
        inventory = store.latest(lib.id, InventorySource.RULES)
        assert inventory is not None
        assert inventory.scope_path is None
        assert {entry.path.name for entry in inventory.entries} == {"ad.mp4", "empty"}
        assert [hit.path.name for hit in inventory.media_hits] == ["MIDV-123.mp4"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_scoped_scan_leaves_inventory_alone(self, repo: Repository, tmp_path: Path):
        """子目录巡检不代表整库, 不覆盖面板用的清单."""
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "ad.mp4").write_bytes(b"\x00" * 10)
        lib = await repo.create_library(name="t", path=str(tmp_path), write_nfo=False, blacklist_patterns=["ad"])
        assert lib.id is not None
        store = InventoryStore()

        result = await RefreshHandler(repo=repo, inventory_store=store).handle(
            RefreshPayload(library_id=lib.id, path=str(sub), scrape=set())
        )

        assert result.success is True
        assert store.latest(lib.id, InventorySource.RULES) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_truncated_inventory_keeps_media_complete(
        self,
        repo: Repository,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        candidates_first_scandir: None,
    ):
        """清单触顶不影响入库扫描的媒体收集: add+remove 据此判定存在性, 缺项会删掉磁盘上还在的索引行."""
        for index in range(20):
            (tmp_path / f"NSFS-{index:03d}.mp4").write_bytes(b"\x00" * 100)
        for index in range(3):
            (tmp_path / f"ad-{index}.mp4").write_bytes(b"\x00" * 10)
        lib = await repo.create_library(name="t", path=str(tmp_path), write_nfo=False, blacklist_patterns=["ad-"])
        assert lib.id is not None
        rows = []
        for index in range(20):
            row = await repo.create_media_file(lib.id, path=str(tmp_path / f"NSFS-{index:03d}.mp4"))
            assert row.id is not None
            rows.append(row)

        real_scan = scan_inventory

        async def small_limit(scope_dir, **kwargs):
            kwargs["limit"] = 1
            return await real_scan(scope_dir, **kwargs)

        monkeypatch.setattr("amane.handlers.refresh.scan_inventory", small_limit)

        result = await RefreshHandler(repo=repo).handle(
            RefreshPayload(
                library_id=lib.id,
                path=str(tmp_path),
                scan={ScanMode.add, ScanMode.remove},
                scrape=set(),
            )
        )

        assert result.success is True
        assert result.result is not None
        assert result.result.removed == 0
        for row in rows:
            assert await repo.get_media_file(row.id) is not None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_handle_files(self, repo: Repository, tmp_path):
        """新文件被注册; PENDING 状态的文件被刮削; SKIP 状态的文件不被刮削."""

        async def new_file(name, db: bool, status: MediaFileStatus = MediaFileStatus.PENDING):
            path = tmp_path / name
            path.write_bytes(b"\x00" * 100)
            if db:
                return await repo.create_media_file(library_id=1, path=str(path), status=status)
            return None

        await new_file("MIDV-123.mp4", db=True, status=MediaFileStatus.PENDING)  # 已注册 PENDING -> 刮削
        await new_file("MIDV-124.mp4", db=False)  # 未注册 -> 注册并刮削 (PENDING)
        await new_file("MIDV-125.mp4", db=True, status=MediaFileStatus.SKIP)  # SKIP -> 不刮削

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path)))

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 1  # 仅 MIDV-124 是新文件
        assert result.result.removed == 0
        assert result.result.scrape == 2  # MIDV-123 + MIDV-124 (MIDV-125 是 SKIP 不刮削)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_recursive_scan(self, repo: Repository, tmp_path):
        """递归扫描子目录"""
        subdir = tmp_path / "season1"
        subdir.mkdir()
        (subdir / "EP01.mp4").write_bytes(b"\x00" * 100)
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path), recursive=True))

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 2
        assert result.result.removed == 0
        assert result.result.scrape == 2

    @pytest.mark.asyncio(loop_scope="function")
    async def test_non_recursive_scan(self, repo: Repository, tmp_path):
        """非递归扫描不进入子目录"""
        subdir = tmp_path / "season1"
        subdir.mkdir()
        (subdir / "EP01.mp4").write_bytes(b"\x00" * 100)
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path), recursive=False))

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 1
        assert result.result.removed == 0
        assert result.result.scrape == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_custom_patterns(self, repo: Repository, tmp_path):
        """自定义 glob 模式过滤"""
        (tmp_path / "video.mp4").write_bytes(b"\x00" * 100)
        (tmp_path / "video.mkv").write_bytes(b"\x00" * 100)

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path), patterns=["*.mp4"]))

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 1
        assert result.result.removed == 0
        assert result.result.scrape == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_blacklisted_files_skipped_and_records_removed(self, repo: Repository, tmp_path):
        """黑名单命中的文件不进扫描; ScanMode.remove 时旧记录被当作失效清除."""
        lib = await repo.create_library(name="t", path=str(tmp_path), blacklist_patterns=["广告", "(?i)ads"])
        assert lib.id is not None
        ad = tmp_path / "新片广告.mp4"
        ad.write_bytes(b"\x00" * 100)
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
        old = await repo.create_media_file(lib.id, path=str(ad), status=MediaFileStatus.SCRAPED, metadata_id=42)
        assert old.id is not None

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(
            RefreshPayload(
                library_id=lib.id,
                path=str(tmp_path),
                scan={ScanMode.add, ScanMode.remove},
                scrape=set(),
            )
        )

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 1
        assert result.result.removed == 1
        # 旧记录已被清除; 注意 id 会被 SQLite 复用, 断言用路径而不是 id
        assert await repo.get_media_file_by_path(str(ad)) is None
        assert await repo.get_media_file_by_path(str(tmp_path / "MIDV-123.mp4")) is not None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_undersized_videos_skipped_and_records_removed(self, repo: Repository, tmp_path):
        """低于 min_file_size 的视频不进扫描; nfo 即使很小也不当视频过滤; ScanMode.remove 清旧记录."""
        lib = await repo.create_library(name="t", path=str(tmp_path), min_file_size=50)
        assert lib.id is not None
        ad = tmp_path / "ad.mp4"
        ad.write_bytes(b"tiny")
        (tmp_path / "MIDV-123.mp4").write_bytes(b"x" * 100)
        (tmp_path / "note.nfo").write_bytes(b"nfo")
        old = await repo.create_media_file(lib.id, path=str(ad), status=MediaFileStatus.SCRAPED, metadata_id=42)
        assert old.id is not None

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(
            RefreshPayload(
                library_id=lib.id,
                path=str(tmp_path),
                scan={ScanMode.add, ScanMode.remove},
                scrape=set(),
            )
        )

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 1
        assert result.result.removed == 1
        assert await repo.get_media_file_by_path(str(ad)) is None
        assert await repo.get_media_file_by_path(str(tmp_path / "MIDV-123.mp4")) is not None
        assert await repo.get_media_file_by_path(str(tmp_path / "note.nfo")) is None

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize("recursive", [True, False], ids=["recursive", "nonrecursive"])
    async def test_add_and_remove_limits_deletions_to_scan_scope(
        self, repo: Repository, tmp_path: Path, recursive: bool
    ) -> None:
        scope = tmp_path / "selected"
        nested = scope / "nested"
        sibling = tmp_path / "selected-other"
        nested.mkdir(parents=True)
        sibling.mkdir()
        kept = scope / "MIDV-101.mp4"
        missing = scope / "MIDV-102.mp4"
        deep = nested / "MIDV-103.mp4"
        outside = sibling / "MIDV-104.mp4"
        kept.touch()
        outside.touch()
        library = await repo.create_library(name="t", path=str(tmp_path))
        assert library.id is not None
        metadata = await repo.upsert_metadata("MIDV-104")
        assert metadata.id is not None
        for path in (kept, missing, deep):
            await repo.create_media_file(library.id, path=str(path))
        await repo.create_media_file(
            library.id, path=str(outside), status=MediaFileStatus.SCRAPED, metadata_id=metadata.id
        )

        result = await RefreshHandler(repo).handle(
            RefreshPayload(
                library_id=library.id,
                path=str(scope),
                recursive=recursive,
                scan={ScanMode.add, ScanMode.remove},
                scrape=set(),
            )
        )

        assert result.success and result.result is not None
        assert result.result.removed == (2 if recursive else 1)
        assert await repo.get_media_file_by_path(str(kept)) is not None
        assert await repo.get_media_file_by_path(str(missing)) is None
        assert (await repo.get_media_file_by_path(str(deep)) is None) == recursive
        retained = await repo.get_media_file_by_path(str(outside))
        assert retained is not None and retained.metadata_id == metadata.id

    @pytest.mark.asyncio(loop_scope="function")
    async def test_remove_only_checks_db_paths(self, repo: Repository, tmp_path):
        """仅 remove 不对整树 glob, 对库内路径 exists: 磁盘上没有的记录删掉, 还在的保留."""
        lib = await repo.create_library(name="t", path=str(tmp_path))
        assert lib.id is not None
        keep = tmp_path / "MIDV-123.mp4"
        keep.write_bytes(b"\x00" * 100)
        await repo.create_media_file(lib.id, path=str(keep))
        gone = await repo.create_media_file(lib.id, path=str(tmp_path / "missing.mp4"))
        assert gone.id is not None

        result = await RefreshHandler(repo=repo).handle(
            RefreshPayload(library_id=lib.id, path=str(tmp_path), scan={ScanMode.remove}, scrape=set())
        )

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 0
        assert result.result.removed == 1
        assert await repo.get_media_file_by_path(str(keep)) is not None
        assert await repo.get_media_file_by_path(str(tmp_path / "missing.mp4")) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_remove_only_keeps_nfd_file_indexed_as_nfc(self, repo: Repository, tmp_path):
        """仅 remove 用库内 NFC 判断存在时, 磁盘 NFD 文件不得当作缺失."""
        nfd = tmp_path / "\u3057\u3099.mp4"
        nfd.write_bytes(b"\x00" * 100)
        lib = await repo.create_library(name="t", path=str(tmp_path))
        assert lib.id is not None
        media = await repo.create_media_file(lib.id, path=str(nfd))
        assert media.id is not None
        assert media.path == str(tmp_path / "\u3058.mp4")

        result = await RefreshHandler(repo=repo).handle(
            RefreshPayload(library_id=lib.id, path=str(tmp_path), scan={ScanMode.remove}, scrape=set())
        )
        assert result.success is True
        assert result.result is not None
        assert result.result.removed == 0
        assert await repo.get_media_file(media.id) is not None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_scan_nfc_identity_does_not_add_or_remove(
        self, repo: Repository, tmp_path, monkeypatch: pytest.MonkeyPatch
    ):
        """目录列出 NFD、库内已是 NFC 时, add+remove 不新增也不删除."""
        nfc = "\u3058"
        nfd = "\u3057\u3099"
        lib = await repo.create_library(name="t", path=str(tmp_path))
        assert lib.id is not None
        stored = tmp_path / f"{nfc}.mp4"
        stored.write_bytes(b"\x00" * 100)
        media = await repo.create_media_file(lib.id, path=str(stored))
        assert media.path == str(stored)

        listed = tmp_path / f"{nfd}.mp4"
        library_id = lib.id
        assert library_id is not None

        async def fake_scan(*_args: object, **_kwargs: object) -> CleanupInventory:
            return CleanupInventory(
                inventory_id="test",
                library_id=library_id,
                root=tmp_path,
                scope_path=None,
                recursive=True,
                patterns=(),
                source=InventorySource.RULES,
                created_at=datetime.now(UTC),
                media_hits=[LibraryHit(listed, LibraryFileKind.MEDIA)],
            )

        monkeypatch.setattr("amane.handlers.refresh.scan_inventory", fake_scan)
        result = await RefreshHandler(repo=repo).handle(
            RefreshPayload(
                library_id=lib.id,
                path=str(tmp_path),
                scan={ScanMode.add, ScanMode.remove},
                scrape=set(),
            )
        )
        assert result.success is True
        assert result.result is not None
        assert result.result.added == 0
        assert result.result.removed == 0
        files = await repo.list_media_files(library_id=lib.id, limit=None)
        assert [f.id for f in files] == [media.id]
        assert files[0].path == str(stored)

    @pytest.mark.parametrize(
        ("scan_modes", "scrape_statuses", "expected_scrape_tasks"),
        [
            ({ScanMode.add}, set(), 0),
            ({ScanMode.add}, {MediaFileStatus.PENDING}, 1),
        ],
    )
    @pytest.mark.asyncio(loop_scope="function")
    async def test_scan_mode_controls_scrape(
        self,
        repo: Repository,
        tmp_path,
        scan_modes: set[ScanMode],
        scrape_statuses: set[MediaFileStatus],
        expected_scrape_tasks: int,
    ):
        """scan + scrape 决定是否注册文件、是否派生 SCRAPE; REFRESH 不整理文件."""
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(
            RefreshPayload(
                library_id=1,
                path=str(tmp_path),
                scan=scan_modes,
                scrape=scrape_statuses,
            )
        )

        assert result.success is True
        assert result.result is not None
        assert result.result.added == 1
        assert result.result.scrape == expected_scrape_tasks

        scrapes = [f for f in (result.followups or []) if f.task_type == TaskType.SCRAPE]
        assert len(scrapes) == expected_scrape_tasks

    @pytest.mark.asyncio(loop_scope="function")
    async def test_invalid_directory_fails(self, repo: Repository, tmp_path):
        """不存在的目录返回失败"""
        handler = RefreshHandler(repo=repo)
        result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path / "nonexistent")))

        assert result.success is False
        assert result.error is not None
        assert "不是目录" in result.error

    @pytest.mark.asyncio(loop_scope="function")
    async def test_submits_scrape_tasks_with_correct_payload(self, repo: Repository, tmp_path):
        """验证派生 SCRAPE followup payload 正确 (use_cache 透传)"""
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path), use_cache=set()))

        scrapes = [f for f in (result.followups or []) if f.task_type == TaskType.SCRAPE]
        assert len(scrapes) == 1
        assert scrapes[0].payload["number"] == "MIDV-123"
        assert scrapes[0].payload["use_cache"] == []  # 空集透传 = 全部强制刷新
        assert scrapes[0].key == f"scrape:{scrapes[0].payload['media_file_id']}"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_scrape_fanout_not_capped_by_list_page_size(self, repo: Repository, tmp_path):
        """list_media_files 默认 50 是 GET /media 分页; REFRESH fan-out 必须全量入队."""
        n = 51
        for i in range(n):
            await repo.create_media_file(
                library_id=1, path=str(tmp_path / f"MIDV-{i:03d}.mp4"), status=MediaFileStatus.PENDING
            )

        handler = RefreshHandler(repo=repo)
        result = await handler.handle(
            RefreshPayload(library_id=1, path=str(tmp_path), scan=set(), scrape={MediaFileStatus.PENDING})
        )

        assert result.success is True
        assert result.result is not None
        assert result.result.scrape == n
        scrapes = [f for f in (result.followups or []) if f.task_type == TaskType.SCRAPE]
        assert len(scrapes) == n

    @pytest.mark.asyncio(loop_scope="function")
    async def test_pending_scan_dedupes_scrape_per_media_file(self, repo: Repository, tmp_path: Path) -> None:
        """连续 pending 扫描按 media_file_id 复用 QUEUED / RUNNING 的 SCRAPE; 不同文件与新文件照常."""
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        (tmp_path / "one" / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
        (tmp_path / "two" / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
        handler = RefreshHandler(repo=repo)

        async def scan(expected: int) -> list[Task]:
            result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path)))
            assert result.success is True
            assert result.result is not None
            assert result.result.scrape == expected
            parent = await repo.create_task(TaskType.REFRESH, {"library_id": 1}, priority=10)
            assert parent.id is not None
            claimed = await repo.claim_next_task()
            assert claimed is not None and claimed.id == parent.id
            followups = [(f.key, f.task_type, f.payload, f.priority) for f in (result.followups or [])]
            return await repo.complete_task_with_followups(parent.id, result.as_dict(), followups)

        first = await scan(2)
        first_ids = sorted(task.id for task in first if task.id is not None)
        assert len(first_ids) == 2 and len(set(first_ids)) == 2
        assert {task.payload["number"] for task in first} == {"MIDV-123"}
        assert len({task.payload["media_file_id"] for task in first}) == 2

        running = await repo.claim_next_task()
        assert running is not None and running.type == TaskType.SCRAPE and running.id is not None
        running_id = running.id

        second = await scan(2)
        assert sorted(task.id for task in second if task.id is not None) == first_ids
        assert await repo.count_tasks(task_types=[TaskType.SCRAPE]) == 2
        running_task = await repo.get_task(running_id)
        assert running_task is not None and running_task.status == TaskStatus.RUNNING

        (tmp_path / "one" / "SSIS-456.mp4").write_bytes(b"\x00" * 100)
        third = await scan(3)
        third_ids = sorted(task.id for task in third if task.id is not None)
        assert len(third_ids) == 3
        assert set(first_ids) < set(third_ids)
        assert sorted(task.payload["number"] for task in third) == ["MIDV-123", "MIDV-123", "SSIS-456"]
        assert await repo.count_tasks(task_types=[TaskType.SCRAPE]) == 3

    @pytest.mark.asyncio(loop_scope="function")
    async def test_pending_scan_forwards_use_cache_to_reused_scrape(self, repo: Repository, tmp_path: Path) -> None:
        """强制刷新扫描复用排队中的 SCRAPE 时, use_cache 以新扫描为准."""
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
        handler = RefreshHandler(repo=repo)

        async def scan(use_cache: set[CacheKind]) -> Task:
            result = await handler.handle(RefreshPayload(library_id=1, path=str(tmp_path), use_cache=use_cache))
            assert result.success is True and result.followups is not None
            assert len(result.followups) == 1
            parent = await repo.create_task(TaskType.REFRESH, {"library_id": 1}, priority=10)
            assert parent.id is not None
            claimed = await repo.claim_next_task()
            assert claimed is not None and claimed.id == parent.id
            followups = [(f.key, f.task_type, f.payload, f.priority) for f in result.followups]
            children = await repo.complete_task_with_followups(parent.id, result.as_dict(), followups)
            assert len(children) == 1
            return children[0]

        cached = await scan({CacheKind.metadata, CacheKind.trans})
        assert cached.id is not None
        assert set(cached.payload["use_cache"]) == {"metadata", "trans"}

        forced = await scan(set())
        assert forced.id == cached.id
        stored = await repo.get_task(cached.id)
        assert stored is not None
        assert stored.payload["use_cache"] == []
        assert await repo.count_tasks(task_types=[TaskType.SCRAPE]) == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_pending_scan_keeps_manual_number_override(self, repo: Repository, tmp_path: Path) -> None:
        """手动番号覆盖排队时, 后续扫描复用任务只吸收 use_cache, number / content_type 不变."""
        (tmp_path / "MIDV-123.mp4").write_bytes(b"\x00" * 100)
        library = await repo.create_library(name="t", path=str(tmp_path))
        assert library.id is not None
        media = await repo.create_media_file(library.id, path=str(tmp_path / "MIDV-123.mp4"))
        assert media.id is not None
        manual = await repo.create_task(
            TaskType.SCRAPE,
            {
                "number": "MANUAL-999",
                "content_type": "hentai",
                "media_file_id": media.id,
                "use_cache": ["metadata"],
            },
        )
        assert manual.id is not None

        result = await RefreshHandler(repo=repo).handle(
            RefreshPayload(library_id=library.id, path=str(tmp_path), use_cache=set())
        )
        assert result.success is True and result.result is not None
        assert result.result.scrape == 1
        parent = await repo.create_task(TaskType.REFRESH, {"library_id": library.id}, priority=10)
        assert parent.id is not None
        claimed = await repo.claim_next_task()
        assert claimed is not None and claimed.id == parent.id
        followups = [(f.key, f.task_type, f.payload, f.priority) for f in (result.followups or [])]
        children = await repo.complete_task_with_followups(parent.id, result.as_dict(), followups)

        assert [task.id for task in children] == [manual.id]
        stored = await repo.get_task(manual.id)
        assert stored is not None
        assert stored.payload == {
            "number": "MANUAL-999",
            "content_type": "hentai",
            "media_file_id": media.id,
            "use_cache": [],
        }
        assert await repo.count_tasks(task_types=[TaskType.SCRAPE]) == 1


class _StillsCrawler:
    """按站点给出固定剧照; ``error`` 非空时该站以该失败上报."""

    def __init__(self, extrafanart: list[str], error: RequestError | None = None) -> None:
        self._extrafanart = extrafanart
        self._error = error

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        if self._error is not None:
            raise self._error
        return MediaMetadata(number=query.number, title="t", extrafanart=self._extrafanart)


def _stills(site: str) -> list[str]:
    return [f"https://{site}.example/still.jpg"]


def _blocked(site: str) -> RequestError:
    failure = RequestFailure(kind=FailureKind.HTTP_STATUS, status=403, message="HTTP 403")
    return RequestError(f"https://{site}.example", failure)


def _stills_handler(
    site_order: list[SiteName], crawlers: dict[str, _StillsCrawler], *, repo: Repository, resource_store: ResourceStore
) -> ScrapeHandler:
    config = _config_with(
        {ContentType.CENSORED: [SiteName.DMM, SiteName.OFFICIAL, SiteName.JAVDB, SiteName.JAVBUS]},
        {MetadataField.EXTRAFANART: site_order},
    )
    return ScrapeHandler(
        repo=repo, factory=RecordingFactory(crawlers), resource_store=resource_store, pipeline_config=config
    )


class TestStillsPriorityOnRescrape:
    """改了剧照字段优先级后重新刮削即按新顺序重算, 与是否命中站点快照、是否另有站失败无关."""

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("use_cache", "failing"),
        [
            (None, None),
            (None, SiteName.DMM),
            (set(), None),
            (set(), SiteName.DMM),
            ({CacheKind.trans}, SiteName.DMM),
        ],
        ids=[
            "cached_no_failure",
            "cached_dmm_blocked",
            "forced_no_failure",
            "forced_dmm_blocked",
            "trans_only_cache_dmm_blocked",
        ],
    )
    async def test_first_still_follows_current_priority(
        self, repo: Repository, resource_store, use_cache: set[CacheKind] | None, failing: SiteName | None
    ):
        crawlers = {"dmm": _StillsCrawler(_stills("dmm")), "official": _StillsCrawler(_stills("official"))}
        await _stills_handler([SiteName.DMM], crawlers, repo=repo, resource_store=resource_store).handle(
            ScrapePayload(number="IPZZ-003", content_type=ContentType.CENSORED)
        )

        entry = await repo.get_metadata_by_number("IPZZ-003")
        assert entry is not None
        assert entry.extrafanart == _stills("dmm")

        if failing is not None:
            crawlers[str(failing)] = _StillsCrawler([], _blocked(str(failing)))
        payload = ScrapePayload(number="IPZZ-003", content_type=ContentType.CENSORED)
        if use_cache is not None:
            payload.use_cache = use_cache
        await _stills_handler([SiteName.OFFICIAL], crawlers, repo=repo, resource_store=resource_store).handle(payload)

        reloaded = await repo.get_metadata_by_number("IPZZ-003")
        assert reloaded is not None
        assert reloaded.extrafanart == _stills("official")

    @pytest.mark.asyncio(loop_scope="function")
    async def test_priority_without_new_data_keeps_previous_site(self, repo: Repository, resource_store):
        """新首站在本次刮削没有剧照时不能凭空清空: 聚合只收有值的站点, 旧站排到次位."""
        crawlers = {"dmm": _StillsCrawler(_stills("dmm")), "official": _StillsCrawler([])}
        await _stills_handler([SiteName.DMM], crawlers, repo=repo, resource_store=resource_store).handle(
            ScrapePayload(number="IPZZ-003", content_type=ContentType.CENSORED)
        )
        await _stills_handler([SiteName.OFFICIAL], crawlers, repo=repo, resource_store=resource_store).handle(
            ScrapePayload(number="IPZZ-003", content_type=ContentType.CENSORED)
        )

        reloaded = await repo.get_metadata_by_number("IPZZ-003")
        assert reloaded is not None
        assert list(reloaded.extrafanart_urls) == ["dmm"]
        assert reloaded.extrafanart == _stills("dmm")
