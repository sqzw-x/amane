import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, cast, get_type_hints

import pytest
from sqlalchemy import update
from sqlalchemy.pool import QueuePool
from sqlmodel import col, select

from amane.aggregate.actor import AggregatedActor
from amane.db.models import (
    Actor,
    FacetKind,
    FacetRule,
    FacetRuleAction,
    MediaFile,
    MediaFileStatus,
    MediaSortField,
    Metadata,
    MetadataSortField,
    RoutineType,
    SortOrder,
    Task,
    TaskSortField,
    TaskStatus,
    TaskType,
    metadata_number_predicate,
)
from amane.db.repo_types import (
    _MEDIA_SORT_COLUMNS,
    _METADATA_SORT_COLUMNS,
    _TASK_SORT_COLUMNS,
    ActorBrowseParams,
    ActorPersonFields,
    MetadataFields,
    WriteMode,
)
from amane.db.repos.facet_helpers import load_all_rules, load_rules_for_names
from amane.db.repos.metadata import _merge_raw_snapshots
from amane.enums import ActorField, ActorGender, LibraryAutomation, MetadataField
from amane.organize.path_templates import VIDEO_TEMPLATE_DEFAULT
from amane.parsing import ContentType, Mosaic
from amane.utils.path import path_is_under, path_key, resolved_path
from tests.helpers import assert_exhaustive_enum, finish_task

if TYPE_CHECKING:
    from amane.db.repository import Repository


@pytest.mark.parametrize(
    "sort_map,field_enum",
    [
        (_MEDIA_SORT_COLUMNS, MediaSortField),
        (_TASK_SORT_COLUMNS, TaskSortField),
    ],
)
def test_sort_field_map_exhaustive(sort_map, field_enum):
    assert_exhaustive_enum(sort_map.keys(), field_enum, f"{field_enum.__name__} not fully covered")


def test_metadata_sort_field_map_covers_columns():
    """FILE_COUNT / SCORE / RANDOM 走计算表达式, 不进列映射; 其余排序字段必须有列."""
    assert set(_METADATA_SORT_COLUMNS) == set(MetadataSortField) - {
        MetadataSortField.FILE_COUNT,
        MetadataSortField.SCORE,
        MetadataSortField.RANDOM,
    }


@pytest.mark.parametrize(
    ("target", "sources", "expect"),
    [
        (
            {"javdb": {"title": "target"}},
            [{"javdb": {"title": "source"}, "dmm": {"title": "a"}}],
            {"javdb": {"title": "target"}, "dmm": {"title": "a"}},
        ),
        (
            {"javdb": {"title": "target"}},
            [
                {"shared": {"from": "a"}},
                {"shared": {"from": "b"}, "extra": {"from": "b"}},
            ],
            {"javdb": {"title": "target"}, "shared": {"from": "a"}, "extra": {"from": "b"}},
        ),
        ({}, [], {}),
        ({}, [{}], {}),
    ],
    ids=["target_wins", "first_source_wins", "both_empty", "empty_snapshot"],
)
def test_merge_raw_snapshots(
    target: dict[str, dict[str, object]],
    sources: list[dict[str, dict[str, object]]],
    expect: dict[str, dict[str, object]],
) -> None:
    assert _merge_raw_snapshots(target, sources) == expect


class TestMediaFileRepo:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_and_get(self, repo: Repository):
        media = await repo.create_media_file(library_id=1, path="/video/ABC-123.mp4", number="ABC-123")
        assert media.id is not None
        assert media.status == MediaFileStatus.PENDING

        fetched = await repo.get_media_file(media.id)
        assert fetched is not None
        assert fetched.path == "/video/ABC-123.mp4"
        assert fetched.has_subtitle is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_by_path(self, repo: Repository):
        await repo.create_media_file(library_id=1, path="/video/ABC-123.mp4", number="ABC-123")
        found = await repo.get_media_file_by_path("/video/ABC-123.mp4")
        assert found is not None
        assert found.number == "ABC-123"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_by_path_not_found(self, repo: Repository):
        assert await repo.get_media_file_by_path("/nonexistent") is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_path_identity_is_nfc(self, repo: Repository):
        """写入与按路径查找一律 NFC; NFD 查询命中已存的 NFC 行."""
        nfc = "/video/\u3058.mp4"
        nfd = "/video/\u3057\u3099.mp4"
        assert nfc != nfd
        created = await repo.create_media_file(library_id=1, path=nfd, number="NFC-1")
        assert created.id is not None
        assert created.path == nfc
        found = await repo.get_media_file_by_path(nfd)
        assert found is not None
        assert found.id == created.id
        assert found.path == nfc
        updated = await repo.update_media_file(created.id, path=nfd)
        assert updated is not None
        assert updated.path == nfc
        valid = await repo.get_valid([nfd])
        assert {f.id for f in valid} == {created.id}
        invalid = await repo.get_invalid([nfd], library_id=1)
        assert all(f.id != created.id for f in invalid)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_path_key_follows_path_writes(self, repo: Repository):
        """path_key 是 path 的派生列: 创建/更新/改路径都要同步, NFD 也按 NFC 算."""
        nfd = "/video/\u3057\u3099.mp4"
        media = await repo.create_media_file(library_id=1, path=nfd)
        assert media.id is not None
        assert media.path_key == path_key(media.path)
        updated = await repo.update_media_file(media.id, path="/video/other/../new.mp4")
        assert updated is not None
        assert updated.path_key == path_key(updated.path)
        write = await repo.update_media_file_path(media.id, "/video/again.mp4")
        assert write.updated is not None
        assert write.updated.path_key == path_key(write.updated.path)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_media_files_under_prefix_semantics(self, repo: Repository):
        """前缀按路径段匹配: root 自身与子孙命中, show2/showcase 与其它库不命中."""
        show = [
            await repo.create_media_file(library_id=1, path=p)
            for p in ("/video/show", "/video/show/a.mp4", "/video/show/sub/b.mp4", "/video/show/../show2/c.mp4")
        ]
        for p in ("/video/show2/d.mp4", "/video/showcase/e.mp4", "/video/other/f.mp4"):
            await repo.create_media_file(library_id=1, path=p)
        await repo.create_media_file(library_id=2, path="/video/show/other-lib.mp4")

        found = await repo.list_media_files_under(1, "/video/show")
        assert {m.id for m in found if m.id is not None} == {
            m.id for m in (show[0], show[1], show[2]) if m.id is not None
        }
        # 尾斜杠、NFD 写法与父级 ``..`` 都走同一套 path_key 归一.
        assert len(await repo.list_media_files_under(1, "/video/show/")) == 3
        assert len(await repo.list_media_files_under(1, "/video/./show")) == 3
        show2 = await repo.list_media_files_under(1, "/video/show2")
        assert {m.id for m in show2} == {show[3].id, 5}
        assert await repo.list_media_files_under(1, "/video/nonexistent") == []

    @pytest.mark.skipif(os.name != "posix", reason="POSIX Path 对双斜杠有特殊语义")
    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_media_files_under_path_is_under_boundary(self, repo: Repository):
        """SQL path_key 前缀是 path_is_under 的超集; 双斜杠路径不能误命中."""
        media = await repo.create_media_file(library_id=1, path="//video/show.mp4")
        assert path_is_under(media.path, "/") is False
        assert await repo.list_media_files_under(1, "/") == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_status(self, repo: Repository):
        media = await repo.create_media_file(library_id=1, path="/video/X.mp4")
        assert media.id is not None
        await repo.update_media_file(media.id, status=MediaFileStatus.SCRAPED)
        fetched = await repo.get_media_file(media.id)
        assert fetched is not None
        assert fetched.status == MediaFileStatus.SCRAPED

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_by_status(self, repo: Repository):
        await repo.create_media_file(library_id=1, path="/a.mp4")
        await repo.create_media_file(library_id=1, path="/b.mp4")
        m3 = await repo.create_media_file(library_id=1, path="/c.mp4")
        assert m3.id is not None
        await repo.update_media_file(m3.id, status=MediaFileStatus.SCRAPED)

        pending = await repo.list_media_files(status=[MediaFileStatus.PENDING])
        assert len(pending) == 2
        scraped = await repo.list_media_files(status=[MediaFileStatus.SCRAPED])
        assert len(scraped) == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_existing_paths_empty(self, repo: Repository):
        result = await repo.get_valid([])
        assert result == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_existing_paths(self, repo: Repository):
        await repo.create_media_file(library_id=1, path="/video/A.mp4")
        await repo.create_media_file(library_id=1, path="/video/B.mp4")

        result = await repo.get_valid(["/video/A.mp4", "/video/C.mp4", "/video/B.mp4"])
        assert {f.path for f in result} == {"/video/A.mp4", "/video/B.mp4"}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_valid_chunks_union(self, repo: Repository, monkeypatch: pytest.MonkeyPatch):
        """路径多于 SQL_IN_CHUNK_SIZE 时分批 IN, 并集完整、不含缺失路径."""
        from amane.db.repos import base as repos_base

        monkeypatch.setattr(repos_base, "SQL_IN_CHUNK_SIZE", 2)
        paths = [f"/video/{i}.mp4" for i in range(5)]
        for path in paths:
            await repo.create_media_file(library_id=1, path=path)
        result = await repo.get_valid([*paths, "/video/missing.mp4"])
        assert {f.path for f in result} == set(paths)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_invalid_empty_disk_returns_library(self, repo: Repository):
        """disk_paths 为空且指定 library 时, 该库全部记录视为失效."""
        lib = await repo.create_library(name="empty-disk", path="/e")
        assert lib.id is not None
        keep_other = await repo.create_library(name="other", path="/o")
        assert keep_other.id is not None
        gone = await repo.create_media_file(library_id=lib.id, path="/e/1.mp4")
        await repo.create_media_file(library_id=keep_other.id, path="/o/1.mp4")
        invalid = await repo.get_invalid([], library_id=lib.id)
        assert {f.id for f in invalid} == {gone.id}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_invalid_scoped_to_library(self, repo: Repository):
        """失效清理按 library_id 收窄, 不把其它库的文件当成无效."""
        lib_a = await repo.create_library(name="a", path="/a")
        lib_b = await repo.create_library(name="b", path="/b")
        assert lib_a.id is not None and lib_b.id is not None
        await repo.create_media_file(library_id=lib_a.id, path="/a/1.mp4")
        gone = await repo.create_media_file(library_id=lib_a.id, path="/a/missing.mp4")
        keep_b = await repo.create_media_file(library_id=lib_b.id, path="/b/1.mp4")
        assert gone.id is not None and keep_b.id is not None

        invalid = await repo.get_invalid(["/a/1.mp4"], library_id=lib_a.id)
        assert {f.id for f in invalid} == {gone.id}
        assert await repo.get_media_file(keep_b.id) is not None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_media_file(self, repo: Repository):
        media = await repo.create_media_file(library_id=1, path="/video/OLD.mp4", number="OLD-001")
        assert media.id is not None

        updated = await repo.update_media_file(media.id, path="/video/NEW.mp4", number="NEW-001", size=1024)
        assert updated is not None
        assert updated.path == "/video/NEW.mp4"
        assert updated.number == "NEW-001"
        assert updated.size == 1024

    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_media_file_parses_phase_from_path(self, repo: Repository):
        media = await repo.create_media_file(library_id=1, path="/media/MIDV-123-UC-4K.mp4")
        assert media.mosaic is Mosaic.CRACKED
        assert media.has_subtitle is True
        assert media.definition == "4K"

        plain = await repo.create_media_file(library_id=1, path="/media/HEYZO-1234.mp4")
        assert plain.mosaic is None
        assert plain.has_subtitle is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_path_recomputes_phase(self, repo: Repository):
        media = await repo.create_media_file(library_id=1, path="/video/MIDV-123.mp4")
        assert media.id is not None
        assert media.mosaic is None
        updated = await repo.update_media_file(media.id, path="/video/MIDV-123-U.mp4")
        assert updated is not None
        assert updated.mosaic is Mosaic.CRACKED

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_media_files_phase_filters(self, repo: Repository):
        await repo.create_media_file(library_id=1, path="/v/MIDV-001-C.mp4")
        await repo.create_media_file(library_id=1, path="/v/MIDV-002-无码.mp4")
        await repo.create_media_file(library_id=1, path="/v/HEYZO-1234.mp4")
        await repo.create_media_file(library_id=1, path="/v/MIDV-003-U.mp4")

        subs = await repo.list_media_files(has_subtitle=True, limit=None)
        assert {f.path for f in subs} == {"/v/MIDV-001-C.mp4"}
        uncensored = await repo.list_media_files(uncensored=True, limit=None)
        assert {f.path for f in uncensored} == {"/v/MIDV-002-无码.mp4"}
        cracked = await repo.list_media_files(mosaic=Mosaic.CRACKED, limit=None)
        assert [f.path for f in cracked] == ["/v/MIDV-003-U.mp4"]
        assert await repo.count_media_files(uncensored=True) == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_media_files_uncensored_joins_entry_type(self, repo: Repository):
        """无码按所属条目的类型判定, 与这一份文件有没有标记无关; 未绑定条目的文件只看自身标记."""
        uncensored_entry = await repo.upsert_metadata(number="HEYZO-1234")
        censored_entry = await repo.upsert_metadata(number="MIDV-123")
        assert uncensored_entry.id is not None and censored_entry.id is not None
        inherited = await repo.create_media_file(
            library_id=1, path="/v/HEYZO-1234.mp4", metadata_id=uncensored_entry.id
        )
        cracked = await repo.create_media_file(
            library_id=1, path="/v/HEYZO-1235-U.mp4", metadata_id=uncensored_entry.id
        )
        plain = await repo.create_media_file(library_id=1, path="/v/MIDV-123.mp4", metadata_id=censored_entry.id)
        marked = await repo.create_media_file(library_id=1, path="/v/MIDV-124-无码.mp4", metadata_id=censored_entry.id)
        orphan_marked = await repo.create_media_file(library_id=1, path="/v/PLAIN-1-无码.mp4")
        orphan = await repo.create_media_file(library_id=1, path="/v/PLAIN-2.mp4")
        assert inherited.id and cracked.id and plain.id and marked.id and orphan_marked.id and orphan.id

        def paths(files: list[MediaFile]) -> set[str]:
            return {f.path for f in files}

        yes = paths(await repo.list_media_files(uncensored=True, limit=None))
        no = paths(await repo.list_media_files(uncensored=False, limit=None))
        assert yes == {"/v/HEYZO-1234.mp4", "/v/HEYZO-1235-U.mp4", "/v/MIDV-124-无码.mp4", "/v/PLAIN-1-无码.mp4"}
        assert no == {"/v/MIDV-123.mp4", "/v/PLAIN-2.mp4"}
        # 两侧互补: 没有一行同时落空 (mosaic 为空的行尤其容易被 NULL 语义漏掉)
        assert yes | no == paths(await repo.list_media_files(limit=None))
        assert yes & no == set()
        assert (
            await repo.count_media_files(uncensored=True) + await repo.count_media_files(uncensored=False)
            == await repo.count_media_files()
        )

    @pytest.mark.asyncio(loop_scope="function")
    async def test_content_types_by_metadata_ids_skips_missing(self, repo: Repository):
        """不存在的 id 不报错也不落进结果: 调用方按"没有条目"回退到只看标记."""
        meta = await repo.upsert_metadata(number="HEYZO-1234")
        assert meta.id is not None
        assert await repo.content_types_by_metadata_ids([meta.id, 9999]) == {meta.id: ContentType.UNCENSORED}
        assert await repo.content_types_by_metadata_ids([]) == {}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_has_subtitle_filter_unions_both_sources(self, repo: Repository):
        by_name = await repo.create_media_file(library_id=1, path="/v/MIDV-001-C.mp4")
        by_file = await repo.create_media_file(library_id=1, path="/v/MIDV-002.mp4")
        plain = await repo.create_media_file(library_id=1, path="/v/MIDV-003.mp4")
        assert by_file.id is not None
        updated = await repo.update_media_file(by_file.id, has_external_subtitle=True)
        assert updated is not None

        assert by_name.has_subtitle is True
        assert updated.has_subtitle is True
        assert plain.has_subtitle is False

        found = await repo.list_media_files(has_subtitle=True, limit=None)
        assert {f.path for f in found} == {"/v/MIDV-001-C.mp4", "/v/MIDV-002.mp4"}
        without = await repo.list_media_files(has_subtitle=False, limit=None)
        assert {f.path for f in without} == {"/v/MIDV-003.mp4"}
        assert await repo.count_media_files(has_subtitle=True) == 2
        assert await repo.count_media_files(has_subtitle=False) == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_has_subtitle_filter_unions_both_sources(self, repo: Repository):
        by_name = await repo.upsert_metadata(number="SUB-NAME")
        by_file = await repo.upsert_metadata(number="SUB-FILE")
        plain = await repo.upsert_metadata(number="SUB-PLAIN")
        assert by_name.id and by_file.id and plain.id
        named = await repo.create_media_file(library_id=1, path="/v/MIDV-001-C.mp4")
        external = await repo.create_media_file(library_id=1, path="/v/MIDV-002.mp4")
        rest = await repo.create_media_file(library_id=1, path="/v/MIDV-003.mp4")
        assert named.id and external.id and rest.id
        await repo.update_media_file(named.id, metadata_id=by_name.id)
        await repo.update_media_file(external.id, metadata_id=by_file.id, has_external_subtitle=True)
        await repo.update_media_file(rest.id, metadata_id=plain.id)

        items, total = await repo.list_metadata(
            has_subtitle=True, sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC
        )
        assert total == 2
        assert [m.number for m in items] == ["SUB-FILE", "SUB-NAME"]
        items, total = await repo.list_metadata(has_subtitle=False)
        assert total == 1
        assert items[0].number == "SUB-PLAIN"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_vr_filter_reads_tags(self, repo: Repository):
        """VR 判定只依据标签: 厂商前缀含 VR 的牌号 (MDVR) 与含 VR 字样的非 VR 番号 (SVR) 同样不命中."""
        tagged = await repo.upsert_metadata(number="VR-001", tags=["VR専用", "単体作品"])
        by_number = await repo.upsert_metadata(number="MDVR-123", tags=["単体作品"])
        false_positive = await repo.upsert_metadata(number="SVR-123", tags=["ハイビジョン"])
        assert (tagged.vr, by_number.vr, false_positive.vr) == (True, False, False)

        items, total = await repo.list_metadata(vr=True, sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC)
        assert total == 1
        assert [(m.number, m.vr) for m in items] == [("VR-001", True)]
        items, total = await repo.list_metadata(vr=False, sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC)
        assert total == 2
        assert [m.number for m in items] == ["MDVR-123", "SVR-123"]
        items, total = await repo.list_metadata(sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC)
        assert total == 3

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_vr_follows_tag_rewrite(self, repo: Repository):
        """标签重命名后判定随之变化: 谓词现算, 没有物化列需要回填."""
        meta = await repo.upsert_metadata(number="VR-002", tags=["バーチャル"])
        assert meta.vr is False

        tag_id = (await repo.list_facets(FacetKind.TAG, search="バーチャル"))[0][0].id
        await repo.rename_facet(FacetKind.TAG, tag_id, "VR")

        items, total = await repo.list_metadata(vr=True, sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC)
        assert total == 1
        assert [m.number for m in items] == ["VR-002"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_media_file_not_found(self, repo: Repository):
        result = await repo.update_media_file(9999, path="/x.mp4")
        assert result is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_media_file_not_found(self, repo: Repository):
        result = await repo.delete_media_file(9999)
        assert result is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_media_files_with_search(self, repo: Repository):
        await repo.create_media_file(library_id=1, path="/video/MIDV-123.mp4", number="MIDV-123")
        await repo.create_media_file(library_id=1, path="/video/ABC-456.mp4", number="ABC-456")

        result = await repo.list_media_files(search="MIDV")
        assert len(result) == 1
        assert result[0].number == "MIDV-123"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_media_files_search_by_path(self, repo: Repository):
        await repo.create_media_file(library_id=1, path="/video/MIDV-123.mp4", number="MIDV-123")
        await repo.create_media_file(library_id=1, path="/other/ABC-456.mp4", number="ABC-456")

        result = await repo.list_media_files(search="other")
        assert len(result) == 1
        assert result[0].path == "/other/ABC-456.mp4"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_media_files_empty_ids(self, repo: Repository):
        await repo.create_media_file(library_id=1, path="/video/A.mp4")
        assert await repo.list_media_files(ids=[], limit=None) == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_media_files_ids_chunks(self, repo: Repository, monkeypatch: pytest.MonkeyPatch):
        """ids 多于 SQL_IN_CHUNK_SIZE 且 limit None 时分批 IN, 并集完整."""
        from amane.db.repos import base as repos_base

        monkeypatch.setattr(repos_base, "SQL_IN_CHUNK_SIZE", 2)
        created = [await repo.create_media_file(library_id=1, path=f"/video/{i}.mp4") for i in range(5)]
        ids = [m.id for m in created if m.id is not None]
        result = await repo.list_media_files(ids=ids, limit=None)
        assert {f.path for f in result} == {f"/video/{i}.mp4" for i in range(5)}

    @pytest.mark.parametrize(
        "status_filter,search,expected_count",
        [
            (None, None, 3),
            ([MediaFileStatus.PENDING], None, 2),
            ([MediaFileStatus.SCRAPED], None, 1),
            (None, "ABC", 2),
            ([MediaFileStatus.PENDING], "ABC", 2),
        ],
    )
    @pytest.mark.asyncio(loop_scope="function")
    async def test_count_media_files(self, repo: Repository, status_filter, search, expected_count):
        await repo.create_media_file(library_id=1, path="/video/ABC-123.mp4", number="ABC-123")
        await repo.create_media_file(library_id=1, path="/video/ABC-456.mp4", number="ABC-456")
        m3 = await repo.create_media_file(library_id=1, path="/video/XYZ-789.mp4", number="XYZ-789")
        assert m3.id is not None
        await repo.update_media_file(m3.id, status=MediaFileStatus.SCRAPED)

        count = await repo.count_media_files(status=status_filter, search=search)
        assert count == expected_count

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_path_absorbs_occupant(self, repo: Repository):
        """目标已被另一行占用时交回那一行, 不写本行也不撞 path 的 UNIQUE."""
        first = await repo.create_media_file(library_id=1, path="/video/A.mp4", number="A")
        second = await repo.create_media_file(library_id=1, path="/video/B.mp4", number="B")
        assert first.id is not None and second.id is not None

        write = await repo.update_media_file_path(second.id, "/video/A.mp4")

        assert write.updated is None
        assert write.occupant is not None and write.occupant.id == first.id
        kept = await repo.get_media_file(second.id)
        assert kept is not None and kept.path == "/video/B.mp4"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_path_to_own_path_rewrites(self, repo: Repository):
        """目标就是本行当前路径时照写: 占用判定不能把本行当成障碍."""
        media = await repo.create_media_file(library_id=1, path="/video/A.mp4", number="A")
        assert media.id is not None

        write = await repo.update_media_file_path(media.id, "/video/A.mp4")

        assert write.occupant is None
        assert write.updated is not None and write.updated.path == "/video/A.mp4"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_path_after_row_deleted(self, repo: Repository):
        """本行已被删除时不重建记录: 写回拿到的是不存在的行."""
        media = await repo.create_media_file(library_id=1, path="/video/A.mp4", number="A")
        assert media.id is not None
        assert await repo.delete_media_file(media.id)

        write = await repo.update_media_file_path(media.id, "/video/B.mp4")

        assert write.updated is None
        assert write.occupant is None
        assert await repo.get_media_file(media.id) is None


class _RecordingMediaHook:
    """记录条目图片变化通知; 用来断言「没有变化」不触发向量重建."""

    def __init__(self) -> None:
        self.changed: list[int] = []

    async def metadata_changed(self, metadata_id: int) -> None:
        self.changed.append(metadata_id)


class TestOrderedMappingColumns:
    """站点分组列的首项即取值: 键序变化必须落库, 否则改了字段优先级重刮也读不到新顺序."""

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("first", "second", "expected_url"),
        [
            ({"dmm": ["d/1"]}, {"official": ["o/1"]}, "o/1"),
            ({"dmm": ["d/1"], "official": ["o/1"]}, {"official": ["o/1"], "dmm": ["d/1"]}, "o/1"),
            ({"dmm": ["d/1"]}, {"official": ["o/1"], "dmm": ["d/1"]}, "o/1"),
        ],
        ids=["replace_only_site", "reorder_existing_sites", "prepend_new_site"],
    )
    async def test_upsert_persists_key_order(self, repo: Repository, first: dict, second: dict, expected_url: str):
        entry = await repo.upsert_metadata(number="IPZZ-003", extrafanart_urls=first)
        assert entry.id is not None

        await repo.upsert_metadata(number="IPZZ-003", extrafanart_urls=second)

        reloaded = await repo.get_metadata(entry.id)
        assert reloaded is not None
        assert list(reloaded.extrafanart_urls) == list(second)
        assert reloaded.extrafanart == [expected_url]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_persists_key_order(self, repo: Repository):
        """PATCH / merge 走的是同一个列, 界面改首站同样要落库."""
        entry = await repo.upsert_metadata(number="IPZZ-003", extrafanart_urls={"dmm": ["d/1"], "official": ["o/1"]})
        assert entry.id is not None

        await repo.update_metadata(
            entry.id, mode=WriteMode.MANUAL, extrafanart_urls={"official": ["o/1"], "dmm": ["d/1"]}
        )

        reloaded = await repo.get_metadata(entry.id)
        assert reloaded is not None
        assert list(reloaded.extrafanart_urls) == ["official", "dmm"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_scores_reorder_moves_the_displayed_score(self, repo: Repository):
        """评分同为首项即取值, 站点顺序换了单值 score 要跟着换."""
        entry = await repo.upsert_metadata(number="IPZZ-003", scores={"dmm": 4.5, "official": 80.0})
        assert entry.id is not None
        assert entry.score == 4.5

        await repo.upsert_metadata(number="IPZZ-003", scores={"official": 80.0, "dmm": 4.5})

        reloaded = await repo.get_metadata(entry.id)
        assert reloaded is not None
        assert reloaded.score == 80.0

    @pytest.mark.asyncio(loop_scope="function")
    async def test_key_order_change_triggers_media_hook(self, repo: Repository):
        """键序参与真值: 语义索引只取第一个有落盘图片的站点, 换首站必须重算向量."""
        hook = _RecordingMediaHook()
        repo.set_media_hook(hook)
        entry = await repo.upsert_metadata(number="IPZZ-003", extrafanart_urls={"dmm": ["d/1"], "official": ["o/1"]})
        assert entry.id is not None
        # 插入本身就该通知一次, 清掉后才看得出「只有顺序变了」是否触发.
        hook.changed.clear()

        await repo.upsert_metadata(number="IPZZ-003", extrafanart_urls={"official": ["o/1"], "dmm": ["d/1"]})

        assert hook.changed == [entry.id]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_same_order_does_not_trigger_media_hook(self, repo: Repository):
        """顺序没变时图片签名不变, 不得把每次刮削都变成一次语义索引重建."""
        hook = _RecordingMediaHook()
        repo.set_media_hook(hook)
        entry = await repo.upsert_metadata(number="IPZZ-003", extrafanart_urls={"official": ["o/1"]})
        assert entry.id is not None
        hook.changed.clear()

        await repo.upsert_metadata(number="IPZZ-003", extrafanart_urls={"official": ["o/1"]})

        assert hook.changed == []


class TestMetadataRepo:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_and_get(self, repo: Repository):
        meta = await repo.upsert_metadata(
            number="MIDV-123",
            title="Test Title",
            actors=["A", "B"],
            tags=["tag1"],
        )
        assert meta.id is not None

        fetched = await repo.get_metadata(meta.id)
        assert fetched is not None
        assert fetched.title == "Test Title"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_by_number(self, repo: Repository):
        await repo.upsert_metadata(number="MIDV-123", title="X")
        found = await repo.get_metadata_by_number("MIDV-123")
        assert found is not None
        assert found.title == "X"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_by_number_case_insensitive(self, repo: Repository):
        await repo.upsert_metadata(number="MIDV-123", title="X")
        found = await repo.get_metadata_by_number("midv-123")
        assert found is not None
        assert found.number == "MIDV-123"
        assert found.title == "X"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_update(self, repo: Repository):
        await repo.upsert_metadata(number="MIDV-123", title="Old", content_type=ContentType.CENSORED)
        await repo.upsert_metadata(number="MIDV-123", title="New", actors=["C"], content_type=ContentType.UNCENSORED)
        found = await repo.get_metadata_by_number("MIDV-123")
        assert found is not None
        assert found.title == "New"
        assert found.actors == ["C"]
        assert found.content_type is ContentType.CENSORED

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_merge_raw(self, repo: Repository):
        """merge_raw 只替换/新增传入站点的快照; 默认仍整体替换."""
        await repo.upsert_metadata(number="MIDV-123", raw={"a": {"title": "A"}})
        await repo.upsert_metadata(
            number="MIDV-123",
            raw={"a": {"title": "A2"}, "b": {"title": "B"}},
            merge_raw=True,
        )
        found = await repo.get_metadata_by_number("MIDV-123")
        assert found is not None
        assert found.raw == {"a": {"title": "A2"}, "b": {"title": "B"}}

        await repo.upsert_metadata(number="MIDV-123", raw={"c": {"title": "C"}})
        found = await repo.get_metadata_by_number("MIDV-123")
        assert found is not None
        assert found.raw == {"c": {"title": "C"}}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_cleans_actor_alias_names(self, repo: Repository):
        meta = await repo.upsert_metadata(
            number="MIDV-123", title="X", actors=["河北彩花（河北彩伽）", "三上悠亜(みかみ ゆあ, Mikami Yua)"]
        )
        # 真值只留展示名
        assert meta.actors == ["河北彩花", "三上悠亜"]

        actors = await repo.get_actors_by_names(["河北彩花", "三上悠亜"])
        aliases_by_name: dict[str, list[str]] = {}
        for a in actors:
            assert a.id is not None
            aliases_by_name[a.name] = await repo.get_actor_aliases(a.id)
        assert aliases_by_name["河北彩花"] == ["河北彩伽"]
        assert aliases_by_name["三上悠亜"] == ["みかみ ゆあ", "Mikami Yua"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_actor_alias_clean_idempotent(self, repo: Repository):
        await repo.upsert_metadata(number="MIDV-123", actors=["A（B）"])
        await repo.upsert_metadata(number="MIDV-123", actors=["A（B）"], title="Y")

        meta = await repo.get_metadata_by_number("MIDV-123")
        assert meta is not None
        assert meta.actors == ["A"]
        actors = await repo.get_actors_by_names(["A"])
        # 重刮不重复入表
        assert actors[0].id is not None
        assert await repo.get_actor_aliases(actors[0].id) == ["B"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_actor_alias_clean_merges_existing_aliases(self, repo: Repository):
        await repo.upsert_metadata(number="MIDV-001", actors=["河北彩花"])
        actors = await repo.get_actors_by_names(["河北彩花"])
        assert actors[0].id is not None
        # 档案刮削已写入的别名保留, 影片侧清洗追加在末尾
        await repo.update_actor(actors[0].id, aliases=["Mikami Yua"])

        await repo.upsert_metadata(number="MIDV-002", actors=["河北彩花（河北彩伽）"])

        actors = await repo.get_actors_by_names(["河北彩花"])
        assert actors[0].id is not None
        assert await repo.get_actor_aliases(actors[0].id) == ["Mikami Yua", "河北彩伽"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_actor_normalizes_overview(self, repo: Repository):
        """演员简介与影片简介同一处理: HTML 片段与实体在落库时收成纯文本."""
        await repo.upsert_metadata(number="MIDV-003", actors=["简介 太郎"])
        actors = await repo.get_actors_by_names(["简介 太郎"])
        assert actors[0].id is not None

        updated = await repo.update_actor(actors[0].id, overview="前戏<br>高潮 &amp; 尾声")

        assert updated is not None
        assert updated.overview == "前戏\n高潮 & 尾声"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_metadata_cleans_actor_alias_names(self, repo: Repository):
        meta = await repo.upsert_metadata(number="MIDV-123", title="X")
        assert meta.id is not None
        updated = await repo.update_metadata(meta.id, actors=["A（B、C）"])
        assert updated is not None
        assert updated.actors == ["A"]
        actors = await repo.get_actors_by_names(["A"])
        assert actors[0].id is not None
        assert await repo.get_actor_aliases(actors[0].id) == ["B", "C"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_alias_clean_targets_renamed_actor(self, repo: Repository):
        # 改名后旧展示名入别名行; 重刮同名 (含括号别名) 折回改名后的实体, 不留孤儿实体.
        await repo.upsert_metadata(number="MIDV-001", actors=["A"])
        facets, _ = await repo.list_facets(FacetKind.ACTOR, search="A")
        assert facets[0].name == "A"
        await repo.rename_facet(FacetKind.ACTOR, facets[0].id, "C")

        meta = await repo.upsert_metadata(number="MIDV-002", actors=["A（B）"])

        assert meta.actors == ["C"]
        assert await repo.get_actors_by_names(["A"]) == []
        actors = await repo.get_actors_by_names(["C"])
        assert actors[0].id is not None
        assert await repo.get_actor_aliases(actors[0].id) == ["A", "B"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_bare_alias_name_folds_to_display(self, repo: Repository):
        """站点给的裸别名 (无括号) 也折到已认定演员, 不再创建重复实体."""
        await repo.upsert_metadata(number="MIDV-001", actors=["A"])
        actor = (await repo.get_actors_by_names(["A"]))[0]
        assert actor.id is not None
        await repo.update_actor(actor.id, aliases=["OldName"])

        meta = await repo.upsert_metadata(number="MIDV-002", actors=["OldName"])
        assert meta.actors == ["A"]
        assert await repo.get_actors_by_names(["OldName"]) == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_display_switch_to_existing_alias(self, repo: Repository):
        """展示名可切换到已有别名: 旧展示名入表, 新展示名出表, 存量影片改写."""
        await repo.upsert_metadata(number="MIDV-001", actors=["Canonical"])
        await repo.upsert_metadata(number="MIDV-002", actors=["Canonical"])
        actor = (await repo.get_actors_by_names(["Canonical"]))[0]
        assert actor.id is not None
        await repo.update_actor(actor.id, aliases=["Preferred", "Alt"])

        await repo.rename_facet(FacetKind.ACTOR, actor.id, "Preferred")

        items, _ = await repo.list_facets(FacetKind.ACTOR)
        names = {i.name for i in items}
        assert "Canonical" not in names and "Preferred" in names
        alias_names = await repo.get_actor_aliases(actor.id)
        assert alias_names == ["Alt", "Canonical"]
        metas = await repo.get_metadata_by_number("MIDV-001")
        assert metas is not None
        assert metas.actors == ["Preferred"]
        # 重刮旧名折回新展示名
        meta2 = await repo.upsert_metadata(number="MIDV-003", actors=["Canonical"])
        assert meta2.actors == ["Preferred"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_shared_alias_resolves_both_and_keeps_ambiguity(self, repo: Repository):
        """同名别名属于两个演员: 搜索命中两者, 裸名写入保持名字本身为新实体 (可再合并)."""
        await repo.upsert_metadata(number="S-1", actors=["One"])
        await repo.upsert_metadata(number="S-2", actors=["Two"])
        one = (await repo.get_actors_by_names(["One"]))[0]
        two = (await repo.get_actors_by_names(["Two"]))[0]
        assert one.id is not None and two.id is not None
        await repo.update_actor(one.id, aliases=["共享名"])
        await repo.update_actor(two.id, aliases=["共享名"])

        items, total = await repo.browse_actors(ActorBrowseParams(search="共享名"))
        assert total == 2
        assert {i.name for i in items} == {"One", "Two"}

        # 歧义时以名字本身为展示名 (确定性, 可再合并)
        meta = await repo.upsert_metadata(number="S-3", actors=["共享名"])
        assert meta.actors == ["共享名"]
        assert (await repo.get_actors_by_names(["共享名"])) != []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_blocks_own_names_keeps_shared(self, repo: Repository):
        """删除演员拉黑其独有名 (展示名+别名); 共享别名不拉黑, 另一演员仍可解析."""
        await repo.upsert_metadata(number="D-1", actors=["One", "Two"])
        one = (await repo.get_actors_by_names(["One"]))[0]
        two = (await repo.get_actors_by_names(["Two"]))[0]
        assert one.id is not None and two.id is not None
        await repo.update_actor(one.id, aliases=["独有名", "共享名"])
        await repo.update_actor(two.id, aliases=["共享名"])

        await repo.batch_delete_facets(FacetKind.ACTOR, [one.id], add_rule=True)

        meta = await repo.upsert_metadata(number="D-2", actors=["独有名", "共享名", "OK"])
        assert meta.actors == ["Two", "OK"]
        rules = await repo.list_facet_rules(FacetKind.ACTOR)
        by_source = {r.source_name for r in rules}
        assert {"One", "独有名"} <= by_source
        assert all(r.action == "block" for r in rules if r.source_name in by_source)
        assert "共享名" not in by_source

    @pytest.mark.asyncio(loop_scope="function")
    async def test_batch_delete_shared_alias_actors_blocks_shared_name(self, repo: Repository):
        """同批删除两个共享别名的演员: 该别名随之无主, 必须拉黑, 否则重刮复活."""
        await repo.upsert_metadata(number="D-SH-1", actors=["One", "Two"])
        one = (await repo.get_actors_by_names(["One"]))[0]
        two = (await repo.get_actors_by_names(["Two"]))[0]
        assert one.id is not None and two.id is not None
        await repo.update_actor(one.id, aliases=["独有名A", "共享名"])
        await repo.update_actor(two.id, aliases=["独有名B", "共享名"])

        deleted, missing = await repo.batch_delete_facets(FacetKind.ACTOR, [one.id, two.id], add_rule=True)
        assert (deleted, missing) == (2, 0)

        blocked = {r.source_name for r in await repo.list_facet_rules(FacetKind.ACTOR)}
        assert {"One", "Two", "独有名A", "独有名B", "共享名"} <= blocked

        refreshed = await repo.upsert_metadata(number="D-SH-2", actors=["共享名", "独有名A", "OK"])
        assert refreshed.actors == ["OK"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_actor_alias_rule_write_guard(self, repo: Repository):
        """规则唯一写点拒绝 (actor, alias); rename 走别名行, 不写规则 (见 rename 用例)."""
        from amane.db.repos.facet_helpers import _set_facet_rule

        async with repo._session() as session:
            with pytest.raises(ValueError, match="actor_aliases 表取代"):
                await _set_facet_rule(session, FacetKind.ACTOR, "X", FacetRuleAction.ALIAS, "Y")
        assert await repo.list_facet_rules(FacetKind.ACTOR) == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_case_insensitive_preserves_number(self, repo: Repository):
        first = await repo.upsert_metadata(number="abc-001", title="Old")
        second = await repo.upsert_metadata(number="ABC-001", title="New")
        assert second.id == first.id
        assert second.number == "abc-001"
        assert second.title == "New"
        items, total = await repo.list_metadata()
        assert total == 1
        assert items[0].number == "abc-001"

    @pytest.mark.parametrize(
        "numbers",
        [
            pytest.param(["MD-408"] * 8, id="same-spelling"),
            pytest.param(["md-408", "MD-408"] * 4, id="mixed-case"),
        ],
    )
    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_concurrent_same_number(self, repo: Repository, numbers: list[str]):
        """同号并发写入不违反 ix_metadata_number: 判定与写入同处一个写事务."""
        metas = await asyncio.gather(
            *(repo.upsert_metadata(number=number, title=f"part-{i}") for i, number in enumerate(numbers))
        )
        assert len({meta.id for meta in metas}) == 1
        items, total = await repo.list_metadata()
        assert total == 1
        assert items[0].number.lower() == "md-408"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_number_lookup_seeks_index(self, repo: Repository):
        """查号按 ix_metadata_number 查找: 计划退化为扫描后成本随表行数线性增长."""
        await repo.upsert_metadata(number="MD-408", title="X")
        stmt = select(Metadata.id).where(metadata_number_predicate("md-408"))
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        async with repo._session() as session:
            connection = await session.connection()
            rows = (await connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}")).all()
        plan = " ".join(str(row[-1]) for row in rows)
        assert "SEARCH" in plan
        assert "SCAN" not in plan

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_empty(self, repo: Repository):
        items, total = await repo.list_metadata()
        assert items == []
        assert total == 0

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata(self, repo: Repository):
        await repo.upsert_metadata(number="ABC-001", title="First")
        await repo.upsert_metadata(number="ABC-002", title="Second")
        await repo.upsert_metadata(number="XYZ-999", title="Third")

        items, total = await repo.list_metadata()
        assert total == 3
        assert len(items) == 3

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_with_keyword(self, repo: Repository):
        await repo.upsert_metadata(number="ABC-001", title="Alpha")
        await repo.upsert_metadata(number="ABC-002", title="Beta")
        await repo.upsert_metadata(number="XYZ-999", title="Alpha")

        items, total = await repo.list_metadata(keyword="Alpha")
        assert total == 2
        assert len(items) == 2

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_keyword_by_number(self, repo: Repository):
        await repo.upsert_metadata(number="ABC-001", title="First")
        await repo.upsert_metadata(number="XYZ-999", title="Second")

        items, total = await repo.list_metadata(keyword="ABC")
        assert total == 1
        assert items[0].number == "ABC-001"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_pagination(self, repo: Repository):
        for i in range(5):
            await repo.upsert_metadata(number=f"NUM-{i:03d}", title=f"Title {i}")

        items, total = await repo.list_metadata(offset=0, limit=2)
        assert total == 5
        assert len(items) == 2

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_updated_before(self, repo: Repository):
        before = datetime.now(UTC)
        await repo.upsert_metadata(number="ABC-001")

        # 门槛早于插入时间 → 空; 晚于 → 全命中
        items, total = await repo.list_metadata(updated_before=before)
        assert total == 0
        items, total = await repo.list_metadata(updated_before=datetime.now(UTC) + timedelta(seconds=1))
        assert total == 1
        assert items[0].number == "ABC-001"

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("has_files", "expected_numbers"),
        [
            (True, ["HAS-1", "HAS-2"]),
            (False, ["NONE-1"]),
            (None, ["HAS-1", "HAS-2", "NONE-1"]),
        ],
    )
    async def test_list_metadata_has_files(self, repo: Repository, has_files: bool | None, expected_numbers: list[str]):
        has1 = await repo.upsert_metadata(number="HAS-1", title="With one")
        has2 = await repo.upsert_metadata(number="HAS-2", title="With two")
        await repo.upsert_metadata(number="NONE-1", title="Orphan")
        assert has1.id is not None and has2.id is not None

        m1 = await repo.create_media_file(library_id=1, path="/v/has1.mp4", number="HAS-1")
        assert m1.id is not None
        await repo.update_media_file(m1.id, metadata_id=has1.id)
        m2a = await repo.create_media_file(library_id=1, path="/v/has2a.mp4", number="HAS-2")
        m2b = await repo.create_media_file(library_id=1, path="/v/has2b.mp4", number="HAS-2")
        assert m2a.id is not None and m2b.id is not None
        await repo.update_media_file(m2a.id, metadata_id=has2.id)
        await repo.update_media_file(m2b.id, metadata_id=has2.id)
        # 未关联 metadata 的文件不应影响筛选
        await repo.create_media_file(library_id=1, path="/v/orphan-file.mp4", number="ORPHAN")

        items, total = await repo.list_metadata(
            has_files=has_files, sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC
        )
        assert total == len(expected_numbers)
        assert [m.number for m in items] == expected_numbers

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("order", "expected_numbers"),
        [
            (SortOrder.ASC, ["NONE", "ONE", "TWO"]),
            (SortOrder.DESC, ["TWO", "ONE", "NONE"]),
        ],
    )
    async def test_list_metadata_sort_by_file_count(
        self, repo: Repository, order: SortOrder, expected_numbers: list[str]
    ):
        none = await repo.upsert_metadata(number="NONE", title="Zero")
        one = await repo.upsert_metadata(number="ONE", title="One")
        two = await repo.upsert_metadata(number="TWO", title="Two")
        assert none.id is not None and one.id is not None and two.id is not None

        m1 = await repo.create_media_file(library_id=1, path="/v/one.mp4", number="ONE")
        assert m1.id is not None
        await repo.update_media_file(m1.id, metadata_id=one.id)
        m2a = await repo.create_media_file(library_id=1, path="/v/two-a.mp4", number="TWO")
        m2b = await repo.create_media_file(library_id=1, path="/v/two-b.mp4", number="TWO")
        assert m2a.id is not None and m2b.id is not None
        await repo.update_media_file(m2a.id, metadata_id=two.id)
        await repo.update_media_file(m2b.id, metadata_id=two.id)

        items, total = await repo.list_metadata(sort_by=MetadataSortField.FILE_COUNT, order=order)
        assert total == 3
        assert [m.number for m in items] == expected_numbers

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_has_files_with_keyword(self, repo: Repository):
        linked = await repo.upsert_metadata(number="LINK-1", title="Alpha Linked")
        await repo.upsert_metadata(number="NONE-1", title="Alpha Orphan")
        await repo.upsert_metadata(number="OTHER", title="Beta Linked")
        assert linked.id is not None
        media = await repo.create_media_file(library_id=1, path="/v/link.mp4", number="LINK-1")
        assert media.id is not None
        await repo.update_media_file(media.id, metadata_id=linked.id)

        items, total = await repo.list_metadata(keyword="Alpha", has_files=True)
        assert total == 1
        assert items[0].number == "LINK-1"

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("selected", "expected_numbers"),
        [
            ("a", ["L-A", "L-CROSS"]),
            ("b", ["L-B", "L-CROSS"]),
            (("a", "b"), ["L-A", "L-B", "L-CROSS"]),
            (("missing",), []),
            (None, ["L-A", "L-B", "L-CROSS", "L-NONE"]),
        ],
    )
    async def test_list_metadata_library_filter(
        self,
        repo: Repository,
        selected: str | tuple[str, ...] | None,
        expected_numbers: list[str],
    ):
        """同一筛选内多库取并集; 跨库条目只出现一次; 无关联文件的条目不命中任何库."""
        lib_a = await repo.create_library(name="a", path="/lib/a")
        lib_b = await repo.create_library(name="b", path="/lib/b")
        assert lib_a.id is not None and lib_b.id is not None

        only_a = await repo.upsert_metadata(number="L-A")
        only_b = await repo.upsert_metadata(number="L-B")
        cross = await repo.upsert_metadata(number="L-CROSS")
        await repo.upsert_metadata(number="L-NONE")
        assert only_a.id is not None and only_b.id is not None and cross.id is not None

        await repo.create_media_file(library_id=lib_a.id, path="/lib/a/a.mp4", metadata_id=only_a.id)
        await repo.create_media_file(library_id=lib_b.id, path="/lib/b/b.mp4", metadata_id=only_b.id)
        await repo.create_media_file(library_id=lib_a.id, path="/lib/a/cross.mp4", metadata_id=cross.id)
        await repo.create_media_file(library_id=lib_b.id, path="/lib/b/cross.mp4", metadata_id=cross.id)

        keys = [selected] if isinstance(selected, str) else list(selected or [])
        known = {"a": lib_a.id, "b": lib_b.id}
        library_ids = [known.get(key, 9999) for key in keys] or None

        items, total = await repo.list_metadata(
            library_ids=library_ids, sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC
        )
        assert total == len(expected_numbers)
        assert [m.number for m in items] == expected_numbers
        ids = await repo.list_metadata_ids(library_ids=library_ids)
        assert {m.id for m in items} == set(ids)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_count_media_by_metadata_ids(self, repo: Repository):
        a = await repo.upsert_metadata(number="CNT-A", title="A")
        b = await repo.upsert_metadata(number="CNT-B", title="B")
        c = await repo.upsert_metadata(number="CNT-C", title="C")
        assert a.id is not None and b.id is not None and c.id is not None

        ma = await repo.create_media_file(library_id=1, path="/v/a.mp4", number="CNT-A")
        assert ma.id is not None
        await repo.update_media_file(ma.id, metadata_id=a.id)
        mb1 = await repo.create_media_file(library_id=1, path="/v/b1.mp4", number="CNT-B")
        mb2 = await repo.create_media_file(library_id=1, path="/v/b2.mp4", number="CNT-B")
        assert mb1.id is not None and mb2.id is not None
        await repo.update_media_file(mb1.id, metadata_id=b.id)
        await repo.update_media_file(mb2.id, metadata_id=b.id)

        counts = await repo.count_media_by_metadata_ids([a.id, b.id, c.id])
        assert counts == {a.id: 1, b.id: 2}
        assert await repo.count_media_by_metadata_ids([]) == {}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_metadata_file_phase_filters(self, repo: Repository):
        sub = await repo.upsert_metadata(number="SUB-1")
        marked = await repo.upsert_metadata(number="MIDV-002")
        uncensored = await repo.upsert_metadata(number="HEYZO-1234")
        plain = await repo.upsert_metadata(number="PLAIN-1")
        assert sub.id and marked.id and uncensored.id and plain.id

        m_sub = await repo.create_media_file(library_id=1, path="/v/MIDV-001-C.mp4")
        m_marked = await repo.create_media_file(library_id=1, path="/v/MIDV-002-无码.mp4")
        m_plain = await repo.create_media_file(library_id=1, path="/v/MIDV-003.mp4")
        assert m_sub.id and m_marked.id and m_plain.id
        await repo.update_media_file(m_sub.id, metadata_id=sub.id)
        await repo.update_media_file(m_marked.id, metadata_id=marked.id)
        await repo.update_media_file(m_plain.id, metadata_id=plain.id)

        items, total = await repo.list_metadata(has_subtitle=True)
        assert total == 1
        assert items[0].number == "SUB-1"
        # 无码: 条目类型为无码 (没有文件也命中), 或存在带无码标记的文件
        items, total = await repo.list_metadata(uncensored=True, sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC)
        assert [m.number for m in items] == ["HEYZO-1234", "MIDV-002"]
        items, total = await repo.list_metadata(uncensored=False, sort_by=MetadataSortField.NUMBER, order=SortOrder.ASC)
        assert [m.number for m in items] == ["PLAIN-1", "SUB-1"]
        items, total = await repo.list_metadata(content_type=ContentType.UNCENSORED)
        assert [m.number for m in items] == ["HEYZO-1234"]
        items, total = await repo.list_metadata(mosaic=Mosaic.UNCENSORED)
        assert [m.number for m in items] == ["MIDV-002"]

        summaries = await repo.summarize_media_by_metadata([sub, marked, uncensored, plain])
        assert summaries[sub.id].file_count == 1
        assert summaries[sub.id].phase.has_subtitle is True
        assert summaries[uncensored.id].file_count == 0
        assert summaries[uncensored.id].phase.uncensored is True
        assert summaries[marked.id].phase.censored is True
        assert summaries[marked.id].phase.uncensored is True
        assert summaries[plain.id].phase.uncensored is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_metadata(self, repo: Repository):
        meta = await repo.upsert_metadata(number="ABC-001", title="Old Title", actors=["A"])
        assert meta.id is not None

        updated = await repo.update_metadata(meta.id, title="New Title", plot="A plot")
        assert updated is not None
        assert updated.title == "New Title"
        assert updated.plot == "A plot"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_plot_plain_text_on_write(self, repo: Repository):
        """长文本入库归一: upsert (刮削) 与 update_metadata (PATCH / merge) 两条写路径都覆盖."""
        meta = await repo.upsert_metadata(number="ABC-002", plot="前戏<br>高潮 &amp; 尾声")
        assert meta.plot == "前戏\n高潮 & 尾声"
        assert meta.id is not None

        updated = await repo.update_metadata(meta.id, plot="改<br>写")
        assert updated is not None
        assert updated.plot == "改\n写"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_metadata_not_found(self, repo: Repository):
        result = await repo.update_metadata(9999, title="X")
        assert result is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_metadata(self, repo: Repository):
        meta = await repo.upsert_metadata(number="ABC-001", title="Test")
        assert meta.id is not None

        result = await repo.delete_metadata(meta.id)
        assert result is True
        assert await repo.get_metadata(meta.id) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_metadata_not_found(self, repo: Repository):
        result = await repo.delete_metadata(9999)
        assert result is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_metadata_cascade(self, repo: Repository):
        meta = await repo.upsert_metadata(number="ABC-001", title="Test")
        assert meta.id is not None

        # 创建关联的 MediaFile
        media = await repo.create_media_file(library_id=1, path="/video/ABC-001.mp4", number="ABC-001")
        assert media.id is not None
        await repo.update_media_file(media.id, status=MediaFileStatus.SCRAPED, metadata_id=meta.id)

        # 删除 Metadata 应级联清除 MediaFile 的关联
        await repo.delete_metadata(meta.id)

        updated_media = await repo.get_media_file(media.id)
        assert updated_media is not None
        assert updated_media.metadata_id is None
        assert updated_media.status == MediaFileStatus.PENDING

    @pytest.mark.asyncio(loop_scope="function")
    async def test_batch_delete_metadata_counts_and_cascades(self, repo: Repository):
        m1 = await repo.upsert_metadata(number="BD-001")
        m2 = await repo.upsert_metadata(number="BD-002")
        assert m1.id is not None and m2.id is not None
        media = await repo.create_media_file(library_id=1, path="/video/BD-001.mp4", number="BD-001")
        assert media.id is not None
        await repo.update_media_file(media.id, status=MediaFileStatus.SCRAPED, metadata_id=m1.id)

        deleted, missing = await repo.batch_delete_metadata([m1.id, m2.id, 9999])
        assert (deleted, missing) == (2, 1)
        assert await repo.get_metadata(m1.id) is None
        assert await repo.get_metadata(m2.id) is None
        updated = await repo.get_media_file(media.id)
        assert updated is not None
        assert updated.metadata_id is None
        assert updated.status == MediaFileStatus.PENDING

        zero, all_miss = await repo.batch_delete_metadata([8888, 7777])
        assert (zero, all_miss) == (0, 2)

    @pytest.mark.asyncio(loop_scope="function")
    async def test_merge_metadata_entries_moves_links_and_merges_raw(self, repo: Repository):
        target = await repo.upsert_metadata(
            number="MRG-001",
            title="target",
            actors=["Target"],
            field_sources={"title": "javdb"},
            raw={"javdb": {"title": "target"}, "dmm": {"title": "target-dmm"}},
        )
        source_a = await repo.upsert_metadata(
            number="MRG-0001",
            title="source a",
            raw={"javdb": {"title": "source-a"}, "shared": {"from": "a"}},
        )
        source_b = await repo.upsert_metadata(
            number="MRG-0002",
            title="source b",
            raw={"shared": {"from": "b"}, "extra": {"from": "b"}},
        )
        assert target.id is not None and source_a.id is not None and source_b.id is not None
        await repo.set_metadata_locks(target.id, [MetadataField.TITLE])
        media = await repo.create_media_file(library_id=1, path="/video/MRG-0001.mp4", number="MRG-0001")
        assert media.id is not None
        await repo.update_media_file(media.id, status=MediaFileStatus.SCRAPED, metadata_id=source_a.id)
        await repo.create_comment(source_a.id, "from a")
        await repo.create_comment(source_b.id, "from b")
        keep, added = (await repo.ensure_user_tags(["keep", "added"]))[0]
        assert keep.id is not None and added.id is not None
        await repo.apply_metadata_user_tags([target.id, source_a.id], [keep.id], action="attach")
        await repo.apply_metadata_user_tags([source_b.id], [added.id], action="attach")

        merged = await repo.merge_metadata_entries(target.id, [source_a.id, source_a.id, source_b.id])

        assert merged is not None
        assert merged.id == target.id
        assert merged.title == "target"
        assert merged.actors == ["Target"]
        assert merged.field_sources == {"title": "javdb"}
        assert merged.locked_fields == ["title"]
        assert merged.raw == {
            "javdb": {"title": "target"},
            "dmm": {"title": "target-dmm"},
            "shared": {"from": "a"},
            "extra": {"from": "b"},
        }
        assert await repo.get_metadata(source_a.id) is None
        assert await repo.get_metadata(source_b.id) is None

        files = await repo.get_media_by_metadata_id(target.id)
        assert [file.id for file in files] == [media.id]
        assert files[0].status == MediaFileStatus.SCRAPED
        assert [c.body for c in await repo.list_comments(target.id)] == ["from b", "from a"]
        assert [tag.name for tag in await repo.list_metadata_user_tags(target.id)] == ["added", "keep"]
        assert await repo.list_comments(source_a.id) == []
        assert await repo.list_metadata_user_tags(source_b.id) == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_merge_metadata_entries_rejects_invalid_sources(self, repo: Repository):
        target = await repo.upsert_metadata(number="MRG-010")
        source = await repo.upsert_metadata(number="MRG-0011")
        assert target.id is not None and source.id is not None

        assert await repo.merge_metadata_entries(9999, [source.id]) is None
        with pytest.raises(ValueError, match="合并目标不能是来源之一"):
            await repo.merge_metadata_entries(target.id, [target.id])
        with pytest.raises(ValueError, match="影片 9999 不存在"):
            await repo.merge_metadata_entries(target.id, [9999])
        with pytest.raises(ValueError, match="未提供要合并的影片"):
            await repo.merge_metadata_entries(target.id, [])

        assert await repo.get_metadata(source.id) is not None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_media_by_metadata_id(self, repo: Repository):
        meta = await repo.upsert_metadata(number="ABC-001", title="Test")
        assert meta.id is not None

        await repo.create_media_file(library_id=1, path="/video/ABC-001-a.mp4", number="ABC-001")
        await repo.create_media_file(library_id=1, path="/video/ABC-001-b.mp4", number="ABC-001")

        # 关联 MediaFile 到 Metadata
        media_files = await repo.list_media_files()
        for mf in media_files:
            assert mf.id is not None
            await repo.update_media_file(mf.id, status=MediaFileStatus.SCRAPED, metadata_id=meta.id)

        associated = await repo.get_media_by_metadata_id(meta.id)
        assert len(associated) == 2

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_media_by_metadata_id_empty(self, repo: Repository):
        result = await repo.get_media_by_metadata_id(9999)
        assert result == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_skips_locked_fields_and_updates_raw(self, repo: Repository):
        meta = await repo.upsert_metadata(
            number="LOCK-001",
            title="Old",
            actors=["A"],
            poster_urls=["https://old/p.jpg"],
            field_sources={"title": "javdb"},
            raw={"javdb": {"title": "Old"}},
        )
        assert meta.id is not None
        await repo.set_metadata_locks(meta.id, [MetadataField.TITLE, MetadataField.POSTER_URLS])

        updated = await repo.upsert_metadata(
            number="LOCK-001",
            title="New",
            actors=["B"],
            poster_urls=["https://new/p.jpg"],
            field_sources={"title": "dmm", "actors": "dmm"},
            raw={"dmm": {"title": "New"}},
        )

        assert updated.title == "Old"
        assert updated.poster_urls == ["https://old/p.jpg"]
        assert updated.actors == ["B"]
        # 锁定字段来源保留, 未锁定字段正常写入.
        assert updated.field_sources == {"title": "javdb", "actors": "dmm"}
        assert updated.raw == {"dmm": {"title": "New"}}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_tolerates_unknown_locked_value(self, repo: Repository):
        meta = await repo.upsert_metadata(number="LOCK-002", title="Old")
        assert meta.id is not None
        async with repo._session() as session:
            row = await session.get(Metadata, meta.id)
            assert row is not None
            row.locked_fields = ["not-a-field", "title"]
            session.add(row)
            await session.commit()

        updated = await repo.upsert_metadata(number="LOCK-002", title="New")

        assert updated.title == "Old"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_auto_mode_respects_locks(self, repo: Repository):
        meta = await repo.upsert_metadata(number="LOCK-003", title="Old")
        assert meta.id is not None
        await repo.set_metadata_locks(meta.id, [MetadataField.TITLE])

        updated = await repo.update_metadata(meta.id, title="New", plot="P")

        assert updated is not None
        assert updated.title == "Old"
        assert updated.plot == "P"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_manual_ignores_lock_and_auto_locks_written_fields(self, repo: Repository):
        meta = await repo.upsert_metadata(number="LOCK-004", title="Old")
        assert meta.id is not None
        await repo.set_metadata_locks(meta.id, [MetadataField.ACTORS])

        updated = await repo.update_metadata(
            meta.id, mode=WriteMode.MANUAL, title="New", poster_urls=["https://p/1.jpg"]
        )

        assert updated is not None
        assert updated.title == "New"
        assert set(updated.locked_fields) == {"actors", "title", "poster_urls"}

    @pytest.mark.parametrize(
        ("updates", "expected_lock"),
        [
            ({"title": "X"}, "title"),
            ({"scores": {"javdb": 4.5}}, "score"),
            ({"extrafanart_urls": {"javdb": ["https://f/1.jpg"]}}, "extrafanart"),
        ],
    )
    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_manual_auto_lock_maps_column_names(self, repo: Repository, updates: dict, expected_lock: str):
        meta = await repo.upsert_metadata(number="LOCK-005")
        assert meta.id is not None

        updated = await repo.update_metadata(meta.id, mode=WriteMode.MANUAL, **updates)

        assert updated is not None
        assert updated.locked_fields == [expected_lock]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_manual_does_not_lock_provenance_fields(self, repo: Repository):
        meta = await repo.upsert_metadata(number="LOCK-006")
        assert meta.id is not None

        updated = await repo.update_metadata(
            meta.id,
            mode=WriteMode.MANUAL,
            field_sources={"title": "javdb"},
            raw={"javdb": {"title": "X"}},
        )

        assert updated is not None
        assert updated.locked_fields == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_set_metadata_locks_replaces_and_orders(self, repo: Repository):
        meta = await repo.upsert_metadata(number="LOCK-007", title="X")
        assert meta.id is not None

        locked = await repo.set_metadata_locks(meta.id, [MetadataField.SCORE, MetadataField.TITLE])
        assert locked is not None
        assert locked.locked_fields == ["title", "score"]
        assert locked.updated_at == meta.updated_at

        cleared = await repo.set_metadata_locks(meta.id, [])
        assert cleared is not None
        assert cleared.locked_fields == []

        assert await repo.set_metadata_locks(9999, [MetadataField.TITLE]) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_preserves_locked_source_when_incoming_empty(self, repo: Repository):
        """本次来源为空也要保留锁定字段的既有来源, 未锁定字段的来源照常清空."""
        meta = await repo.upsert_metadata(
            number="LOCK-010", title="Old", field_sources={"title": "javdb", "actors": "javdb"}
        )
        assert meta.id is not None
        await repo.set_metadata_locks(meta.id, [MetadataField.TITLE])

        updated = await repo.upsert_metadata(number="LOCK-010", title=None, actors=["New"], field_sources={})

        assert updated.title == "Old"
        assert updated.actors == ["New"]
        assert updated.field_sources == {"title": "javdb"}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_auto_preserves_locked_source_when_incoming_empty(self, repo: Repository):
        meta = await repo.upsert_metadata(number="LOCK-011", title="Old", field_sources={"title": "javdb"})
        assert meta.id is not None
        await repo.set_metadata_locks(meta.id, [MetadataField.TITLE])

        updated = await repo.update_metadata(meta.id, title=None, field_sources={})

        assert updated is not None
        assert updated.title == "Old"
        assert updated.field_sources == {"title": "javdb"}

    @pytest.mark.parametrize(
        ("field", "original_kwargs", "incoming_kwargs"),
        [
            (MetadataField.ACTORS, {"actors": ["A"]}, {"actors": ["B"]}),
            (MetadataField.TAGS, {"tags": ["t1"]}, {"tags": ["t2"]}),
            (
                MetadataField.EXTRAFANART,
                {"extrafanart_urls": {"javdb": ["https://f/1.jpg"]}},
                {"extrafanart_urls": {"dmm": ["https://f/2.jpg"]}},
            ),
            (MetadataField.SCORE, {"scores": {"javdb": 4.0}}, {"scores": {"dmm": 5.0}}),
        ],
    )
    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_keeps_locked_value_by_column_shape(
        self,
        repo: Repository,
        field: MetadataField,
        original_kwargs: dict[str, object],
        incoming_kwargs: dict[str, object],
    ):
        await repo.upsert_metadata(number="LOCK-012", **cast("MetadataFields", original_kwargs))
        meta = await repo.get_metadata_by_number("LOCK-012")
        assert meta is not None and meta.id is not None
        await repo.set_metadata_locks(meta.id, [field])

        incoming = cast("MetadataFields", {**incoming_kwargs, "plot": "unlocked-update"})
        updated = await repo.upsert_metadata(number="LOCK-012", **incoming)

        (column,) = original_kwargs
        assert getattr(updated, column) == original_kwargs[column]
        assert updated.plot == "unlocked-update"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_locked_actors_still_filtered_by_block_rule(self, repo: Repository):
        """锁拦截自动刮削取值; 写入路径内的 block 规则仍作用于锁定 actors."""
        meta = await repo.upsert_metadata(number="LOCK-013", actors=["Blocked", "Keep"])
        assert meta.id is not None
        await repo.set_metadata_locks(meta.id, [MetadataField.ACTORS])
        actors = await repo.get_actors_by_names(["Blocked"])
        assert actors[0].id is not None
        await repo.batch_delete_facets(FacetKind.ACTOR, [actors[0].id], add_rule=True)

        # 绕过 delete 的剔除写回被 block 的名字, 归一路径必须仍剔除.
        async with repo._session() as session:
            row = await session.get(Metadata, meta.id)
            assert row is not None
            row.actors = ["Blocked", "Keep"]
            session.add(row)
            await session.commit()

        updated = await repo.upsert_metadata(number="LOCK-013", actors=["New"])

        assert updated.actors == ["Keep"]


class TestActorLocks:
    """Actor 人物字段锁定: AUTO 跳过锁定列, MANUAL 自动并入, 清空 / 合并的锁语义."""

    @staticmethod
    async def _actor(repo: Repository, name: str) -> Actor:
        await repo.upsert_metadata(number=f"AL-{name}", actors=[name])
        actor = (await repo.get_actors_by_names([name]))[0]
        assert actor.id is not None
        return actor

    @pytest.mark.asyncio(loop_scope="function")
    async def test_save_actor_skips_locked_fields_and_keeps_sources(self, repo: Repository):
        actor = await self._actor(repo, "Locked")
        actor.birthday = "1990-01-01"
        actor.image_urls = ["https://old/a.jpg"]
        actor.field_sources = {"birthday": "minnano"}
        actor.raw = {"minnano": {"birthday": "1990-01-01"}}
        await repo.save_actor(actor)
        assert actor.id is not None
        await repo.set_actor_locks(actor.id, [ActorField.BIRTHDAY, ActorField.IMAGE_URLS])

        actor.birthday = "2000-01-01"
        actor.height = 160
        actor.image_urls = ["https://old/a.jpg", "https://new/b.jpg"]
        actor.field_sources = {"birthday": "dmm", "height": "dmm"}
        actor.raw = {"dmm": {"birthday": "2000-01-01"}}
        saved = await repo.save_actor(actor)

        assert saved is not None
        assert saved.birthday == "1990-01-01"
        assert saved.image_urls == ["https://old/a.jpg"]
        assert saved.height == 160
        # 锁定字段来源保留, 未锁定字段正常写入; raw 始终更新.
        assert saved.field_sources == {"birthday": "minnano", "height": "dmm"}
        assert saved.raw == {"dmm": {"birthday": "2000-01-01"}}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_save_actor_locked_empty_field_not_filled(self, repo: Repository):
        actor = await self._actor(repo, "KeepEmpty")
        assert actor.id is not None
        await repo.set_actor_locks(actor.id, [ActorField.BIRTHDAY])

        actor.birthday = "2000-01-01"
        actor.field_sources = {"birthday": "dmm"}
        saved = await repo.save_actor(actor)

        assert saved is not None
        assert saved.birthday is None
        assert saved.field_sources == {}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_save_actor_tolerates_unknown_locked_value(self, repo: Repository):
        actor = await self._actor(repo, "BadLock")
        actor.birthday = "1990-01-01"
        await repo.save_actor(actor)
        assert actor.id is not None
        async with repo._session() as session:
            row = await session.get(Actor, actor.id)
            assert row is not None
            row.locked_fields = ["not-a-field", "birthday"]
            session.add(row)
            await session.commit()

        actor.birthday = "2000-01-01"
        saved = await repo.save_actor(actor)

        assert saved is not None
        assert saved.birthday == "1990-01-01"

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_actor_auto_mode_respects_locks(self, repo: Repository):
        actor = await self._actor(repo, "AutoMode")
        actor.birthday = "1990-01-01"
        await repo.save_actor(actor)
        assert actor.id is not None
        await repo.set_actor_locks(actor.id, [ActorField.BIRTHDAY])

        updated = await repo.update_actor(actor.id, birthday="2000-01-01", height=160)

        assert updated is not None
        assert updated.birthday == "1990-01-01"
        assert updated.height == 160

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_actor_auto_preserves_locked_source(self, repo: Repository):
        actor = await self._actor(repo, "AutoSource")
        actor.birthday = "1990-01-01"
        actor.field_sources = {"birthday": "minnano"}
        await repo.save_actor(actor)
        assert actor.id is not None
        await repo.set_actor_locks(actor.id, [ActorField.BIRTHDAY])

        updated = await repo.update_actor(actor.id, birthday=None, field_sources={"birthday": "dmm", "height": "dmm"})

        assert updated is not None
        assert updated.birthday == "1990-01-01"
        assert updated.field_sources == {"birthday": "minnano", "height": "dmm"}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_actor_manual_ignores_lock_and_auto_locks_written_fields(self, repo: Repository):
        actor = await self._actor(repo, "ManualMode")
        assert actor.id is not None
        await repo.set_actor_locks(actor.id, [ActorField.BIRTHDAY])

        updated = await repo.update_actor(
            actor.id, mode=WriteMode.MANUAL, birthday="2000-01-01", image_urls=["https://a/b.jpg"]
        )

        assert updated is not None
        assert updated.birthday == "2000-01-01"
        assert set(updated.locked_fields) == {"birthday", "image_urls"}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_actor_manual_null_stays_locked(self, repo: Repository):
        actor = await self._actor(repo, "ClearOne")
        actor.birthday = "1990-01-01"
        await repo.save_actor(actor)
        assert actor.id is not None

        cleared = await repo.update_actor(actor.id, mode=WriteMode.MANUAL, birthday=None)
        assert cleared is not None
        assert cleared.birthday is None
        assert cleared.locked_fields == ["birthday"]

        # 显式清空后 AUTO 不再填回.
        filled = await repo.update_actor(actor.id, birthday="2000-01-01")
        assert filled is not None
        assert filled.birthday is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_actor_manual_does_not_lock_provenance_fields(self, repo: Repository):
        actor = await self._actor(repo, "Provenance")
        assert actor.id is not None

        updated = await repo.update_actor(
            actor.id,
            mode=WriteMode.MANUAL,
            aliases=["Alias"],
            provider_ids={"theporndb": "1"},
            source_urls={"minnano": "https://m/a"},
            field_sources={"birthday": "minnano"},
            raw={"minnano": {"birthday": "x"}},
        )

        assert updated is not None
        assert updated.locked_fields == ["aliases"]  # 别名是人物字段, 手改即锁; 来源映射字段不锁
        assert await repo.get_actor_aliases(actor.id) == ["Alias"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_set_actor_locks_replaces_and_orders(self, repo: Repository):
        actor = await self._actor(repo, "Ordered")
        assert actor.id is not None

        locked = await repo.set_actor_locks(actor.id, [ActorField.IMAGE_URLS, ActorField.GENDER])
        assert locked is not None
        assert locked.locked_fields == ["gender", "image_urls"]  # 枚举声明序
        assert locked.updated_at == actor.updated_at

        cleared = await repo.set_actor_locks(actor.id, [])
        assert cleared is not None
        assert cleared.locked_fields == []

        assert await repo.set_actor_locks(9999, [ActorField.GENDER]) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_clear_actor_person_resets_fields_sources_and_locks(self, repo: Repository):
        actor = await self._actor(repo, "ToClear")
        actor.gender = ActorGender.FEMALE
        actor.birthday = "1990-01-01"
        actor.height = 160
        actor.image_urls = ["https://a/b.jpg"]
        actor.provider_ids = {"theporndb": "1"}
        actor.source_urls = {"minnano": "https://m/a"}
        actor.field_sources = {"birthday": "minnano"}
        actor.raw = {"minnano": {"birthday": "1990-01-01"}}
        await repo.save_actor(actor, aliases=["OldAlias"])
        assert actor.id is not None
        await repo.set_actor_locks(actor.id, [ActorField.BIRTHDAY])

        cleared = await repo.clear_actor_person(actor.id)

        assert cleared is not None
        assert cleared.name == "ToClear"
        assert cleared.gender == ActorGender.FEMALE  # 性别保留 (刮削路由)
        assert cleared.birthday is None
        assert cleared.height is None
        assert cleared.image_urls == []
        assert cleared.provider_ids == {}
        assert cleared.source_urls == {}
        assert cleared.field_sources == {}
        assert cleared.locked_fields == []
        assert cleared.raw == {}  # 刮削缓存一并清空, 使清空后重刮不再回灌旧快照
        assert await repo.get_actor_aliases(actor.id) == []
        assert await repo.clear_actor_person(9999) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_merge_actor_carries_source_locks(self, repo: Repository):
        target = await self._actor(repo, "MergeTarget")
        source = await self._actor(repo, "MergeSource")
        assert target.id is not None and source.id is not None
        await repo.set_actor_locks(target.id, [ActorField.IMAGE_URLS])
        await repo.set_actor_locks(source.id, [ActorField.BIRTHDAY])

        item = await repo.merge_facets(FacetKind.ACTOR, target.id, [source.id])

        assert item is not None
        merged = await repo.get_actor(target.id)
        assert merged is not None
        assert merged.locked_fields == ["birthday", "image_urls"]

        # 源锁定的空 birthday 合并后仍受保护, AUTO 不填回.
        merged.birthday = "2000-01-01"
        saved = await repo.save_actor(merged)
        assert saved is not None
        assert saved.birthday is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_clean_actor_names_skips_locked_gender(self, repo: Repository):
        locked = await self._actor(repo, "GenderLocked")
        assert locked.id is not None
        locked_id = locked.id
        await repo.set_actor_locks(locked_id, [ActorField.GENDER])

        await repo.upsert_metadata(
            number="AL-gender-1",
            actors=["GenderLocked", "GenderFree"],
            actor_genders={"GenderLocked": ActorGender.FEMALE, "GenderFree": ActorGender.FEMALE},
        )

        refetched = await repo.get_actor(locked_id)
        assert refetched is not None
        assert refetched.gender == ActorGender.UNKNOWN
        free = (await repo.get_actors_by_names(["GenderFree"]))[0]
        assert free.gender == ActorGender.FEMALE

    @pytest.mark.asyncio(loop_scope="function")
    async def test_clean_actor_names_skips_locked_aliases(self, repo: Repository):
        actor = await self._actor(repo, "AliasFrozen")
        assert actor.id is not None
        await repo.save_actor(actor, aliases=["手填"])
        await repo.set_actor_locks(actor.id, [ActorField.ALIASES])

        await repo.upsert_metadata(number="AL-alias-1", actors=["AliasFrozen(站点名)"])

        assert await repo.get_actor_aliases(actor.id) == ["手填"]

    @staticmethod
    async def _rule(repo: Repository, kind: FacetKind, source: str, action: FacetRuleAction, target: str | None = None):
        async with repo._session() as session:
            session.add(FacetRule(kind=kind, source_name=source, action=action, target_name=target))
            await session.commit()

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_applies_block_rule(self, repo: Repository):
        await self._rule(repo, FacetKind.SERIES, "被剔除", FacetRuleAction.BLOCK)

        meta = await repo.upsert_metadata(number="TGT-1", series="被剔除")

        assert meta.series is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_upsert_applies_alias_and_blocked_target(self, repo: Repository):
        await self._rule(repo, FacetKind.SERIES, "别名", FacetRuleAction.ALIAS, "正式")
        aliased = await repo.upsert_metadata(number="TGT-2", series="别名")
        assert aliased.series == "正式"

        await self._rule(repo, FacetKind.SERIES, "正式", FacetRuleAction.BLOCK)
        blocked = await repo.upsert_metadata(number="TGT-3", series="别名")
        assert blocked.series is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_actor_split_alias_is_blocked(self, repo: Repository):
        """候选名覆盖 name(alias) 拆出的展示名, 否则清洗阶段的 block 会漏查."""
        await self._rule(repo, FacetKind.ACTOR, "废名", FacetRuleAction.BLOCK)

        meta = await repo.upsert_metadata(number="TGT-4", actors=["废名(别名)"])

        assert meta.actors == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_metadata_applies_block_rule(self, repo: Repository):
        meta = await repo.upsert_metadata(number="TGT-5", series="保留")
        assert meta.id is not None
        await self._rule(repo, FacetKind.SERIES, "被剔除", FacetRuleAction.BLOCK)

        updated = await repo.update_metadata(meta.id, series="被剔除")

        assert updated is not None and updated.series is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_actor_alias_row_and_parentheses_name_is_blocked(self, repo: Repository):
        """括号拆名与别名行是两条索引路径, 交叉时同样判到展示名."""
        actor = await self._actor(repo, "Mei")
        assert actor.id is not None
        await repo.save_actor(actor, aliases=["みい"])
        await self._rule(repo, FacetKind.ACTOR, "Mei", FacetRuleAction.BLOCK)

        meta = await repo.upsert_metadata(number="TGT-8", actors=["みい(别名甲)", "保留"])

        assert meta.actors == ["保留"]

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.asyncio(loop_scope="function")
    async def test_actor_alias_row_display_name_is_blocked(self, repo: Repository):
        """别名表可以把入参名映射到另一个展示名, block 判的是展示名."""
        actor = await self._actor(repo, "Mei")
        assert actor.id is not None
        await repo.save_actor(actor, aliases=["みい"])
        await self._rule(repo, FacetKind.ACTOR, "Mei", FacetRuleAction.BLOCK)

        via_alias = await repo.upsert_metadata(number="TGT-6", actors=["みい"])
        assert via_alias.actors == []

        kept = await repo.upsert_metadata(number="TGT-7", actors=["みい", "别人"])
        assert kept.actors == ["别人"]

    @pytest.mark.asyncio(loop_scope="function")
    async def test_save_actor_skips_locked_aliases(self, repo: Repository):
        actor = await self._actor(repo, "SaveFrozen")
        assert actor.id is not None
        await repo.save_actor(actor, aliases=["keep"])
        await repo.set_actor_locks(actor.id, [ActorField.ALIASES])

        saved = await repo.save_actor(actor, aliases=["站点名"])
        assert saved is not None
        assert await repo.get_actor_aliases(actor.id) == ["keep"]

        await repo.set_actor_locks(actor.id, [])
        await repo.save_actor(actor, aliases=["站点名"])
        assert await repo.get_actor_aliases(actor.id) == ["站点名"]

    def test_actor_field_matches_person_surface(self) -> None:
        """ActorField 覆盖人物可写字段全集与别名; 漏加成员会静默不可锁或运行期属性错误."""
        identity = {"id", "name", "created_at", "updated_at", "locked_fields"}
        non_person = {"provider_ids", "source_urls", "field_sources", "raw"}
        # 别名真值在 actor_aliases 行, 不在 Actor 列上, 单独补回.
        assert set(ActorField) == (set(Actor.model_fields) - identity - non_person) | {ActorField.ALIASES}
        assert set(ActorField) == set(get_type_hints(ActorPersonFields)) - non_person
        assert set(ActorField) == set(AggregatedActor.model_fields) - non_person


class TestRuleLoadEquivalence:
    """全表读取与定向读取须给出同一份规则, 否则两条路径的折叠结果不一致."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "rows",
        [
            [
                ("series", "A", FacetRuleAction.ALIAS, "B"),
                ("series", "B", FacetRuleAction.BLOCK, None),
                ("tag", "T", FacetRuleAction.BLOCK, None),
                ("actor", "演员", FacetRuleAction.BLOCK, None),
                ("user_tag", "用户标签", FacetRuleAction.BLOCK, None),
            ],
            [("studio", "S", FacetRuleAction.ALIAS, "S2")],
            [],
        ],
        ids=["alias_to_blocked", "alias_only", "empty"],
    )
    async def test_same_entries(
        self, repo: Repository, rows: list[tuple[str, str, FacetRuleAction, str | None]]
    ) -> None:
        async with repo._session() as session:
            for kind, source, action, target in rows:
                session.add(FacetRule(kind=FacetKind(kind), source_name=source, action=action, target_name=target))
            await session.commit()

        async with repo._session() as session:
            full = await load_all_rules(session)
            names = {kind: sorted(rules) for kind, rules in full.items() if rules}
            targeted = await load_rules_for_names(session, names) if names else {}
        for kind, rules in full.items():
            assert targeted.get(kind, {}) == rules, kind
        # user_tag 不进规则表读取面: 硬删且不写规则, 这里只锁住它不会从 SQL 路径漏出来.
        assert FacetKind.USER_TAG not in full
        assert FacetKind.USER_TAG not in targeted


class TestTaskRepo:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_and_get(self, repo: Repository):
        task = await repo.create_task(task_type=TaskType.SCRAPE, payload={"media_file_id": 1}, priority=5)
        assert task.id is not None
        assert task.status == TaskStatus.QUEUED

    @pytest.mark.asyncio(loop_scope="function")
    async def test_claim_next_task(self, repo: Repository):
        await repo.create_task(task_type=TaskType.SCRAPE, payload={}, priority=1)
        await repo.create_task(task_type=TaskType.SCRAPE, payload={}, priority=10)
        await repo.create_task(task_type=TaskType.REFRESH, payload={}, priority=5)

        # 应返回优先级最高的队列中任务
        claimed = await repo.claim_next_task()
        assert claimed is not None
        assert claimed.priority == 10
        assert claimed.status == TaskStatus.RUNNING

        # 下一个应该是优先级 5
        claimed2 = await repo.claim_next_task()
        assert claimed2 is not None
        assert claimed2.priority == 5

    @pytest.mark.asyncio(loop_scope="function")
    async def test_claim_returns_none_when_empty(self, repo: Repository):
        assert await repo.claim_next_task() is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_complete_task(self, repo: Repository):
        task = await repo.create_task(task_type=TaskType.SCRAPE, payload={})
        assert task.id is not None
        await repo.claim_next_task()  # 标记为 RUNNING
        await repo.complete_task(task.id, result={"status": "ok"})

        fetched = await repo.get_task(task.id)
        assert fetched is not None
        assert fetched.status == TaskStatus.DONE
        assert fetched.result == {"status": "ok"}
        assert fetched.finished_at is not None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_fail_task(self, repo: Repository):
        task = await repo.create_task(task_type=TaskType.SCRAPE, payload={})
        assert task.id is not None
        await repo.claim_next_task()
        await repo.fail_task(task.id, error="Connection timeout")

        fetched = await repo.get_task(task.id)
        assert fetched is not None
        assert fetched.status == TaskStatus.FAILED
        assert fetched.error == "Connection timeout"
        assert fetched.retries == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_fail_task_clears_previous_result(self, repo: Repository):
        """不带载荷地失败会清掉运行中行遗留的载荷 (带载荷落库由 worker 与 API 层测试覆盖)."""
        task = await repo.create_task(task_type=TaskType.SCRAPE, payload={})
        assert task.id is not None
        await repo.claim_next_task()
        async with repo._session() as session:
            await session.exec(update(Task).where(col(Task.id) == task.id).values(result={"old": True}))
            await session.commit()

        assert await repo.fail_task(task.id, error="again") is True

        fetched = await repo.get_task(task.id)
        assert fetched is not None
        assert fetched.status == TaskStatus.FAILED
        assert fetched.result is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_task(self, repo: Repository):
        task = await repo.create_task(task_type=TaskType.REFRESH, payload={})
        assert task.id is not None

        result = await repo.delete_task(task.id)
        assert result is True
        assert await repo.get_task(task.id) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_task_not_found(self, repo: Repository):
        result = await repo.delete_task(9999)
        assert result is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_tasks_with_filters(self, repo: Repository):
        await repo.create_task(task_type=TaskType.SCRAPE, payload={})
        await repo.create_task(task_type=TaskType.REFRESH, payload={})

        scrape = await repo.list_tasks(task_types=[TaskType.SCRAPE])
        assert len(scrape) == 1
        scan = await repo.list_tasks(task_types=[TaskType.REFRESH])
        assert len(scan) == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_count_tasks(self, repo: Repository):
        await repo.create_task(task_type=TaskType.SCRAPE, payload={})
        await repo.create_task(task_type=TaskType.SCRAPE, payload={})
        await repo.create_task(task_type=TaskType.REFRESH, payload={})

        assert await repo.count_tasks() == 3
        assert await repo.count_tasks(task_types=[TaskType.SCRAPE]) == 2
        assert await repo.count_tasks(task_types=[TaskType.REFRESH]) == 1
        # 全部新建任务为 QUEUED, 无 DONE
        assert await repo.count_tasks(statuses=[TaskStatus.DONE]) == 0

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_tasks_pagination(self, repo: Repository):
        for i in range(5):
            await repo.create_task(task_type=TaskType.SCRAPE, payload={"i": i}, priority=i)

        page1 = await repo.list_tasks(limit=2, offset=0, sort_by=TaskSortField.PRIORITY, order=SortOrder.ASC)
        page2 = await repo.list_tasks(limit=2, offset=2, sort_by=TaskSortField.PRIORITY, order=SortOrder.ASC)
        assert [t.priority for t in page1] == [0, 1]
        assert [t.priority for t in page2] == [2, 3]

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("order", "expected"),
        [
            (SortOrder.ASC, [1, 5, 10]),
            (SortOrder.DESC, [10, 5, 1]),
        ],
    )
    async def test_list_tasks_sort_by_priority(self, repo: Repository, order: SortOrder, expected: list[int]):
        for p in (5, 1, 10):
            await repo.create_task(task_type=TaskType.SCRAPE, payload={}, priority=p)

        items = await repo.list_tasks(sort_by=TaskSortField.PRIORITY, order=order)
        assert [t.priority for t in items] == expected

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("task_type", "first", "second", "same"),
        [
            (TaskType.ORGANIZE, {"library_id": 1}, {"library_id": 1}, False),
            (TaskType.ORGANIZE, {"library_id": 1}, {"library_id": 1, "write_nfo": False}, False),
            (TaskType.ORGANIZE, {"library_id": 1}, {"library_id": 2}, False),
            (TaskType.DELETE, {"library_id": 1}, {"library_id": 1}, False),
            (TaskType.ACTOR_SCRAPE, {"actor_id": 3}, {"actor_id": 3}, True),
            (TaskType.ACTOR_SCRAPE, {"actor_id": 3}, {"actor_id": 3, "use_cache": []}, True),
            (TaskType.ACTOR_SCRAPE, {"actor_id": 3}, {"actor_id": 4}, False),
            (TaskType.SCRAPE, {"number": "A"}, {"number": "A"}, False),
            (TaskType.ORGANIZE, {}, {"library_id": 1}, False),
            (TaskType.ORGANIZE, {"library_id": "1"}, {"library_id": "1"}, False),
        ],
    )
    async def test_create_task_reuses_active_exclusive(
        self,
        repo: Repository,
        task_type: TaskType,
        first: dict[str, object],
        second: dict[str, object],
        same: bool,
    ):
        a = await repo.create_task(task_type=task_type, payload=first)
        b = await repo.create_task(task_type=task_type, payload=second)
        assert a.id is not None and b.id is not None
        assert (a.id == b.id) is same
        expected_count = 1 if same else 2
        assert await repo.count_tasks(task_types=[task_type]) == expected_count

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize("status", [TaskStatus.DONE, TaskStatus.FAILED])
    async def test_create_task_allows_new_after_terminal(self, repo: Repository, status: TaskStatus):
        first = await repo.create_task(task_type=TaskType.ORGANIZE, payload={"library_id": 1})
        assert first.id is not None
        if status == TaskStatus.DONE:
            await finish_task(repo, first.id)
        else:
            assert await repo.fail_task(first.id, "boom") is True
        second = await repo.create_task(task_type=TaskType.ORGANIZE, payload={"library_id": 1})
        assert second.id is not None
        assert second.id != first.id

    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_task_does_not_reuse_running_organize(self, repo: Repository):
        first = await repo.create_task(task_type=TaskType.ORGANIZE, payload={"library_id": 1})
        claimed = await repo.claim_next_task()
        assert claimed is not None and claimed.id == first.id
        second = await repo.create_task(task_type=TaskType.ORGANIZE, payload={"library_id": 1})
        assert second.id != first.id

    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_task_concurrent_same_library(self, repo: Repository):
        first, second = await asyncio.gather(
            repo.create_task(task_type=TaskType.ORGANIZE, payload={"library_id": 7}),
            repo.create_task(task_type=TaskType.ORGANIZE, payload={"library_id": 7}),
        )
        assert first.id is not None and second.id is not None
        assert first.id != second.id
        assert await repo.count_tasks(task_types=[TaskType.ORGANIZE]) == 2

    @pytest.mark.asyncio(loop_scope="function")
    async def test_complete_followups_concurrent_exclusive(self, repo: Repository):
        """完成事务的入队互斥: 并发完成两个父任务、各自派生同 actor 的 ACTOR_SCRAPE, 只应建一行."""
        a = await repo.create_task(task_type=TaskType.SCRAPE, payload={"number": "A"})
        b = await repo.create_task(task_type=TaskType.SCRAPE, payload={"number": "B"})
        assert a.id is not None and b.id is not None
        await repo.claim_next_task()
        await repo.claim_next_task()

        results = await asyncio.gather(
            repo.complete_task_with_followups(
                a.id, result={}, followups=[("actor-scrape", TaskType.ACTOR_SCRAPE, {"actor_id": 5}, -1)]
            ),
            repo.complete_task_with_followups(
                b.id, result={}, followups=[("actor-scrape", TaskType.ACTOR_SCRAPE, {"actor_id": 5}, -1)]
            ),
        )
        # 两个完成事务各自返回同一个被复用的子任务行 (无重复提交).
        actor_ids = [t.id for batch in results for t in batch if t.id is not None]
        assert len(actor_ids) == 2
        assert actor_ids[0] == actor_ids[1]
        assert await repo.count_tasks(task_types=[TaskType.ACTOR_SCRAPE]) == 1

    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_tasks_batch_does_not_reuse_organize(self, repo: Repository):
        rows = await repo.create_tasks(TaskType.ORGANIZE, [{"library_id": 1}, {"library_id": 1}, {"library_id": 2}])
        assert rows[0].id != rows[1].id
        assert rows[2].id != rows[0].id
        assert await repo.count_tasks(task_types=[TaskType.ORGANIZE]) == 3

    @pytest.mark.asyncio(loop_scope="function")
    async def test_retry_creates_new_organize_when_active(self, repo: Repository):
        failed = await repo.create_task(task_type=TaskType.ORGANIZE, payload={"library_id": 1})
        assert failed.id is not None
        await repo.fail_task(failed.id, "boom")
        active = await repo.create_task(task_type=TaskType.ORGANIZE, payload={"library_id": 1})
        retried = await repo.retry_tasks([failed])
        assert len(retried) == 1
        assert retried[0].id != active.id
        assert retried[0].id != failed.id
        assert await repo.count_tasks(task_types=[TaskType.ORGANIZE]) == 3


class TestListSorting:
    """跨资源的服务端排序: 字段 + 升降序 + 分页稳定性 (并列值用 id 作次级键)."""

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("sort_by", "order", "expected_numbers"),
        [
            (MetadataSortField.NUMBER, SortOrder.ASC, ["AAA-001", "BBB-002", "CCC-003"]),
            (MetadataSortField.NUMBER, SortOrder.DESC, ["CCC-003", "BBB-002", "AAA-001"]),
            (MetadataSortField.TITLE, SortOrder.ASC, ["BBB-002", "CCC-003", "AAA-001"]),
        ],
    )
    async def test_metadata_sort(
        self, repo: Repository, sort_by: MetadataSortField, order: SortOrder, expected_numbers: list[str]
    ):
        await repo.upsert_metadata(number="AAA-001", title="Zebra")
        await repo.upsert_metadata(number="BBB-002", title="Apple")
        await repo.upsert_metadata(number="CCC-003", title="Mango")

        items, _ = await repo.list_metadata(sort_by=sort_by, order=order)
        assert [m.number for m in items] == expected_numbers

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("order", "expected_numbers", "expected_scores"),
        [
            (SortOrder.DESC, ["HIGH", "MULTI", "LOW", "NONE"], [4.5, 2.0, 1.0, None]),
            (SortOrder.ASC, ["NONE", "LOW", "MULTI", "HIGH"], [None, 1.0, 2.0, 4.5]),
        ],
    )
    async def test_metadata_sort_by_score(
        self,
        repo: Repository,
        order: SortOrder,
        expected_numbers: list[str],
        expected_scores: list[float | None],
    ):
        """排序键取 scores 首值而非最大值, 与 `Metadata.score` 同值; 无评分的行按可空列语义参与排序, 不被排除."""
        await repo.upsert_metadata(number="HIGH", title="High", scores={"a": 4.5})
        await repo.upsert_metadata(number="MULTI", title="Multi", scores={"a": 2.0, "b": 9.0})
        await repo.upsert_metadata(number="LOW", title="Low", scores={"a": 1.0})
        await repo.upsert_metadata(number="NONE", title="None", scores={})

        items, total = await repo.list_metadata(sort_by=MetadataSortField.SCORE, order=order)
        assert total == 4
        assert [m.number for m in items] == expected_numbers
        assert [m.score for m in items] == expected_scores

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize(
        ("sort_by", "order", "expected_numbers"),
        [
            (MediaSortField.NUMBER, SortOrder.ASC, ["A-1", "B-2", "C-3"]),
            (MediaSortField.NUMBER, SortOrder.DESC, ["C-3", "B-2", "A-1"]),
            (MediaSortField.PATH, SortOrder.ASC, ["A-1", "B-2", "C-3"]),
        ],
    )
    async def test_media_sort(
        self, repo: Repository, sort_by: MediaSortField, order: SortOrder, expected_numbers: list[str]
    ):
        await repo.create_media_file(library_id=1, path="/m/a.mp4", number="A-1")
        await repo.create_media_file(library_id=1, path="/m/b.mp4", number="B-2")
        await repo.create_media_file(library_id=1, path="/m/c.mp4", number="C-3")

        items = await repo.list_media_files(sort_by=sort_by, order=order)
        assert [m.number for m in items] == expected_numbers

    @pytest.mark.asyncio(loop_scope="function")
    async def test_pagination_stable_on_ties(self, repo: Repository):
        """主排序键全部并列时, 次级 id 键保证分页不重不漏."""
        for i in range(6):
            await repo.create_media_file(library_id=1, path=f"/m/{i}.mp4", number="SAME")

        page1 = await repo.list_media_files(sort_by=MediaSortField.NUMBER, order=SortOrder.ASC, limit=3, offset=0)
        page2 = await repo.list_media_files(sort_by=MediaSortField.NUMBER, order=SortOrder.ASC, limit=3, offset=3)
        ids = [m.id for m in page1] + [m.id for m in page2]
        assert len(set(ids)) == 6  # 无重复, 无遗漏


class TestLibraryRepo:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_and_list(self, repo: Repository):
        await repo.create_library(name="incoming", path="/media/incoming", patterns=["*.mp4"])
        await repo.create_library(name="other", path="/media/other", automation=LibraryAutomation.NONE)

        all_paths = await repo.list_libraries()
        assert len(all_paths) == 2

        watched = await repo.list_libraries(watch_only=True)
        assert len(watched) == 1
        # 库路径在入口解析为真实路径: 期望值同样按真实路径算, 免得在 Windows 上把盘符相对路径当别名.
        assert watched[0].path == str(resolved_path("/media/incoming"))

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_library(self, repo: Repository):
        lib = await repo.create_library(name="x", path="/media/x")
        assert lib.id is not None
        removed = await repo.delete_library(lib.id)
        assert removed == 0
        assert await repo.list_libraries() == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_library_cascades_media(self, repo: Repository):
        """删除 Library 级联删除其下所有 MediaFile, 且不影响其它库的文件."""
        lib = await repo.create_library(name="x", path="/media/x")
        other = await repo.create_library(name="y", path="/media/y")
        assert lib.id is not None and other.id is not None

        await repo.create_media_file(library_id=lib.id, path="/media/x/a.mp4")
        await repo.create_media_file(library_id=lib.id, path="/media/x/b.mp4")
        keep = await repo.create_media_file(library_id=other.id, path="/media/y/c.mp4")
        assert keep.id is not None

        removed = await repo.delete_library(lib.id)
        assert removed == 2

        # 该库下的文件全部删除, 其它库文件保留
        assert await repo.count_media_files(library_id=lib.id) == 0
        assert await repo.get_media_file(keep.id) is not None
        assert await repo.get_library(lib.id) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_library_not_found(self, repo: Repository):
        assert await repo.delete_library(9999) == 0

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_library(self, repo: Repository):
        lib = await repo.create_library(name="test", path="/media/test")
        assert lib.id is not None

        fetched = await repo.get_library(lib.id)
        assert fetched is not None
        assert fetched.path == str(resolved_path("/media/test"))

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_library_not_found(self, repo: Repository):
        assert await repo.get_library(9999) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_library_for_path(self, repo: Repository):
        await repo.create_library(name="root", path="/media/jav")
        sub = await repo.create_library(name="sub", path="/media/jav/sub")
        sub_path = Path(resolved_path("/media/jav/sub"))

        # 最长前缀匹配
        matched = await repo.get_library_for_path(str(sub_path / "a.mp4"))
        assert matched is not None and matched.id == sub.id
        # 无匹配
        assert await repo.get_library_for_path(str(Path(resolved_path("/orphan")) / "b.mp4")) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_library(self, repo: Repository):
        lib = await repo.create_library(name="old", path="/media/old", automation=LibraryAutomation.SCRAPE)
        assert lib.id is not None

        updated = await repo.update_library(lib.id, path="/media/new", automation=LibraryAutomation.NONE)
        assert updated is not None
        assert updated.path == str(resolved_path("/media/new"))
        assert updated.automation == LibraryAutomation.NONE

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_library_not_found(self, repo: Repository):
        result = await repo.update_library(9999, automation=LibraryAutomation.NONE)
        assert result is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_path_template_roundtrip(self, repo: Repository):
        """video_template 结构校验: 未闭合可选组在 repo 层拦截."""
        lib = await repo.create_library(name="t", path="/media/t")
        assert lib is not None and lib.id is not None
        assert lib.video_template == VIDEO_TEMPLATE_DEFAULT

        updated = await repo.update_library(lib.id, video_template="{number}/{number}[-CD{cd?}].{ext}")
        assert updated is not None
        assert updated.video_template == "{number}/{number}[-CD{cd?}].{ext}"

        with pytest.raises(ValueError, match="未闭合"):
            await repo.update_library(lib.id, video_template="{number}[-CD{cd?}.{ext}")
        with pytest.raises(ValueError, match="映射键未知"):
            await repo.update_library(lib.id, video_template="{mosaic?|uncencored=U}.{ext}")
        with pytest.raises(ValueError, match="没有匹配"):
            await repo.create_library(name="bad", path="/media/bad", video_template="{number}].{ext}")

    @pytest.mark.asyncio(loop_scope="function")
    async def test_subtitle_extensions_roundtrip(self, repo: Repository):
        lib = await repo.create_library(name="t", path="/media/t")
        assert lib is not None and lib.id is not None
        assert lib.subtitle_extensions == [".srt", ".ass", ".ssa", ".vtt", ".sub"]

        updated = await repo.update_library(lib.id, subtitle_extensions=["SRT", ".ass"])
        assert updated is not None
        assert updated.subtitle_extensions == [".srt", ".ass"]

        cleared = await repo.update_library(lib.id, subtitle_extensions=[])
        assert cleared is not None
        assert cleared.subtitle_extensions == []

        with pytest.raises(ValueError):
            await repo.update_library(lib.id, subtitle_extensions=[".srt/x"])

    @pytest.mark.asyncio(loop_scope="function")
    async def test_min_file_size_roundtrip(self, repo: Repository):
        lib = await repo.create_library(name="t", path="/media/t", min_file_size=50 * 1024 * 1024)
        assert lib.min_file_size == 50 * 1024 * 1024
        assert lib.id is not None
        updated = await repo.update_library(lib.id, min_file_size=0)
        assert updated is not None
        assert updated.min_file_size == 0
        with pytest.raises(ValueError, match="min_file_size"):
            await repo.update_library(lib.id, min_file_size=-1)


class TestScheduleRepo:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_create_and_get(self, repo: Repository):
        sched = await repo.create_schedule(
            cron="0 */6 * * *",
            task_type=RoutineType.CLEANUP,
            name="periodic scan",
            payload={"path": "/media"},
            enabled=True,
        )
        assert sched.id is not None
        assert sched.cron == "0 */6 * * *"
        assert sched.task_type == RoutineType.CLEANUP
        assert sched.name == "periodic scan"

        fetched = await repo.get_schedule(sched.id)
        assert fetched is not None
        assert fetched.payload == {"path": "/media"}

    @pytest.mark.asyncio(loop_scope="function")
    async def test_get_not_found(self, repo: Repository):
        assert await repo.get_schedule(9999) is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_empty(self, repo: Repository):
        result = await repo.list_schedules()
        assert result == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_list_with_items(self, repo: Repository):
        await repo.create_schedule(cron="0 0 * * *", task_type=RoutineType.CLEANUP, payload={})
        await repo.create_schedule(cron="0 12 * * *", task_type=RoutineType.CLEANUP, payload={})

        result = await repo.list_schedules()
        assert len(result) == 2

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_schedule(self, repo: Repository):
        sched = await repo.create_schedule(cron="0 0 * * *", task_type=RoutineType.CLEANUP, payload={}, name="old")
        assert sched.id is not None

        updated = await repo.update_schedule(sched.id, name="new", enabled=False)
        assert updated is not None
        assert updated.name == "new"
        assert updated.enabled is False

    @pytest.mark.asyncio(loop_scope="function")
    async def test_update_not_found(self, repo: Repository):
        result = await repo.update_schedule(9999, enabled=False)
        assert result is None

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete(self, repo: Repository):
        sched = await repo.create_schedule(cron="0 0 * * *", task_type=RoutineType.CLEANUP, payload={})
        assert sched.id is not None

        result = await repo.delete_schedule(sched.id)
        assert result is True
        assert await repo.list_schedules() == []

    @pytest.mark.asyncio(loop_scope="function")
    async def test_delete_not_found(self, repo: Repository):
        result = await repo.delete_schedule(9999)
        assert result is False


class TestRepositoryInit:
    @pytest.mark.asyncio(loop_scope="function")
    async def test_initialize_runs_without_error(self, repo: Repository):
        """initialize() 在当前已创建表的内存 DB 中应无错误执行"""
        await repo.initialize()


class TestMediaHookOutsideWriteSession:
    """条目写库后的图片通知不得留在写事务内.

    实现方 (语义服务) 会另开连接回查条目, 留在事务内则一次写入同时占两条连接; 并发写入互相
    等对方的第二条连接, 连接池耗尽后按 pool_timeout 超时.
    """

    @pytest.mark.asyncio(loop_scope="function")
    @pytest.mark.parametrize("write", ["upsert_existing", "upsert_new", "update"])
    async def test_hook_runs_after_session_closes(self, repo: Repository, write: str) -> None:
        seeded = await repo.upsert_metadata(number="HOOK-001", studio="S")
        assert seeded.id is not None
        poster_urls = ["https://example.com/1.jpg"]

        checked_out_during_hook: list[int] = []

        class _Hook:
            async def metadata_changed(self, metadata_id: int) -> None:
                # 钩子自己也要开一次读: 未修的写法在这里必然再借一条连接.
                pool = cast("QueuePool", repo._engine.pool)
                checked_out_during_hook.append(pool.checkedout())
                rows, _total = await repo.list_metadata(ids=[metadata_id], limit=1)
                assert rows

        repo.set_media_hook(_Hook())
        try:
            if write == "upsert_existing":
                await repo.upsert_metadata(number="HOOK-001", poster_urls=poster_urls)
            elif write == "upsert_new":
                await repo.upsert_metadata(number="HOOK-002", poster_urls=poster_urls)
            else:
                await repo.update_metadata(seeded.id, poster_urls=poster_urls)
        finally:
            repo.set_media_hook(None)

        assert checked_out_during_hook == [0], "通知触发时写会话应已关闭"
