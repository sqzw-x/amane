"""ORGANIZE: 只处理范围内的索引, 落盘前删除本次读到的失效行."""

import asyncio
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from PIL import Image

from amane.config import HotSettings, WatermarkConfig
from amane.db.models import MediaFileStatus
from amane.enums import DownloadableResource, LinkMode, MoveMode
from amane.handlers import DeleteHandler, DeletePayload, LibraryTaskLocks, OrganizeHandler, OrganizePayload
from amane.handlers.file import FileOperationsResult, _record_conflicts, commit_organized_media_file
from amane.handlers.models import ORGANIZE_CONFLICT_LIMIT
from amane.library import DeleteOutcome, InventoryStore, LibraryScan, scan_inventory
from amane.media import apply_cover_watermarks_from_info
from amane.observability.models import OrganizeConflict, OrganizeConflictReason

if TYPE_CHECKING:
    from amane.db.repository import Repository
    from amane.media import ResourceStore
    from amane.net.http import WebClient


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    "stored",
    [
        [DownloadableResource.thumb],
        [DownloadableResource.thumb, DownloadableResource.poster],
        [],
        list(DownloadableResource),
    ],
)
async def test_organize_resolve_coerces_json_copy_resources(
    repo: Repository, tmp_path: Path, stored: list[DownloadableResource]
) -> None:
    """JSON 列读回是 str; resolve 必须做成 enum, 否则 model_dump 会 UnexpectedValue."""
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    lib = await repo.create_library(name="t", path=str(lib_root), copy_resources=stored)
    assert lib.id is not None
    payload = OrganizePayload(library_id=lib.id)
    await payload.resolve(repo)
    assert payload.copy_resources == stored
    assert all(type(item) is DownloadableResource for item in payload.copy_resources or [])
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        dumped = payload.model_dump(mode="json")
    assert dumped["copy_resources"] == list(stored)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_resolve_rejects_unknown_copy_resource(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    lib = await repo.create_library(name="t", path=str(lib_root))
    assert lib.id is not None

    async def fake_get(_library_id: int):
        return SimpleNamespace(
            recursive=lib.recursive,
            patterns=lib.patterns,
            path=lib.path,
            write_nfo=lib.write_nfo,
            copy_resources=["nope"],
        )

    monkeypatch.setattr(repo, "get_library", fake_get)
    payload = OrganizePayload(library_id=lib.id)
    with pytest.raises(ValueError, match="nope"):
        await payload.resolve(repo)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_target_occupied_skips_and_reports(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """目标被别的文件占用时不改名、不动磁盘: 行留在源路径, 冲突写进结果; 幽灵行仍被清掉."""
    lib_root = tmp_path / "lib"
    dest_dir = lib_root / "Studio" / "NSFS-039"
    dest_dir.mkdir(parents=True)
    dest = dest_dir / "NSFS-039.mp4"
    dest.write_bytes(b"first")
    src = lib_root / "incoming" / "NSFS-039.mp4"
    src.parent.mkdir()
    src.write_bytes(b"second")
    ghost = dest_dir / "NSFS-039(1).mp4"
    assert not ghost.exists()

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None

    phantom = await repo.create_media_file(
        lib.id, path=str(ghost), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    source = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert phantom.id is not None and source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(lib_root)))
    assert result.success is True
    assert result.result is not None
    assert (result.result.organized, result.result.conflicted, result.result.failed) == (0, 1, 0)
    assert [c.model_dump() for c in result.result.conflicts] == [
        {"path": str(src), "target": str(dest), "reason": OrganizeConflictReason.target_exists}
    ]

    assert dest.read_bytes() == b"first"
    assert src.read_bytes() == b"second"
    assert not ghost.exists()

    assert await repo.get_media_file(phantom.id) is None
    kept_source = await repo.get_media_file(source.id)
    assert kept_source is not None
    assert kept_source.path == str(src)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_unknown_target_state_counts_failed(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """读不出目标状态时记为失败而不是冲突: 不写冲突条目, 行留在源路径, 不动磁盘."""
    lib_root = tmp_path / "lib"
    dest_dir = lib_root / "Studio" / "NSFS-039"
    dest_dir.mkdir(parents=True)
    dest = dest_dir / "NSFS-039.mp4"
    dest.write_bytes(b"first")
    src = lib_root / "incoming" / "NSFS-039.mp4"
    src.parent.mkdir()
    src.write_bytes(b"second")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    def denied(self: Path, other: object) -> bool:
        raise PermissionError(13, "Permission denied", str(other))

    monkeypatch.setattr(Path, "samefile", denied)

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(lib_root)))
    assert result.success is True
    assert result.result is not None
    assert (result.result.organized, result.result.conflicted, result.result.failed) == (0, 0, 1)
    assert result.result.conflicts == []

    assert dest.read_bytes() == b"first"
    assert src.read_bytes() == b"second"
    kept_source = await repo.get_media_file(source.id)
    assert kept_source is not None
    assert kept_source.path == str(src)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_subtitle_target_occupied_is_reported(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """字幕目标被占用: 视频照常落盘, 字幕留在原处, 冲突记进结果."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-039.mp4"
    src.write_bytes(b"video")
    sub = src_dir / "NSFS-039.srt"
    sub.write_text("new subtitle", encoding="utf-8")

    dest_dir = lib_root / "Studio" / "NSFS-039"
    dest_dir.mkdir(parents=True)
    occupied_sub = dest_dir / "NSFS-039.srt"
    occupied_sub.write_text("existing subtitle", encoding="utf-8")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert (result.result.organized, result.result.conflicted, result.result.failed) == (1, 1, 0)
    # path 是留在原处的那条字幕, 而不是已经搬走的视频源路径.
    assert [c.model_dump() for c in result.result.conflicts] == [
        {"path": str(sub), "target": str(occupied_sub), "reason": OrganizeConflictReason.subtitle_target_exists}
    ]

    dest = dest_dir / "NSFS-039.mp4"
    assert dest.exists()
    assert occupied_sub.read_text(encoding="utf-8") == "existing subtitle"
    assert sub.read_text(encoding="utf-8") == "new subtitle"
    updated = await repo.get_media_file(source.id)
    assert updated is not None
    assert updated.path == str(dest)


@pytest.mark.asyncio(loop_scope="function")
async def test_template_extension_does_not_fake_conflict(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """模板写死扩展名时, 占用判定看的仍是真实目标路径 (源文件后缀), 不把模板路径算成冲突."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-041.mkv"
    src.write_bytes(b"video")

    dest_dir = lib_root / "Studio" / "NSFS-041"
    dest_dir.mkdir(parents=True)
    template_path = dest_dir / "NSFS-041.mp4"
    template_path.write_bytes(b"other")

    lib = await repo.create_library(
        name="t", path=str(lib_root), write_nfo=False, video_template="{studio}/{number}/{number}.mp4"
    )
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-041", studio="Studio")
    assert meta.id is not None
    await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-041", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))

    assert result.success is True
    assert result.result is not None
    assert (result.result.organized, result.result.conflicted, result.result.failed) == (1, 0, 0)
    assert (dest_dir / "NSFS-041.mkv").exists()
    assert template_path.read_bytes() == b"other"


def test_record_conflicts_caps_entries(tmp_path: Path) -> None:
    """conflicts 达到上限后只计数: 计数含未列出的条目, 列表长度是上限."""

    def entry(i: int) -> OrganizeConflict:
        return OrganizeConflict(
            path=f"/src/{i}.mp4", target=str(tmp_path / f"{i}.mp4"), reason=OrganizeConflictReason.target_exists
        )

    conflicts = [entry(i) for i in range(ORGANIZE_CONFLICT_LIMIT - 1)]
    dropped = [entry(i) for i in range(ORGANIZE_CONFLICT_LIMIT - 1, ORGANIZE_CONFLICT_LIMIT + 2)]

    count = _record_conflicts(conflicts, dropped)

    assert count == len(dropped)
    assert len(conflicts) == ORGANIZE_CONFLICT_LIMIT


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_appends_cd_suffix(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    """源文件名含分集标记 (CD1) 时, 默认模板可选组写出 -CD1."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-039-CD1.mp4"
    src.write_bytes(b"cd1")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0

    dest = lib_root / "Studio" / "NSFS-039" / "NSFS-039-CD1.mp4"
    assert dest.exists()
    assert not src.exists()
    updated = await repo.get_media_file(source.id)
    assert updated is not None
    assert updated.path == str(dest)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_dash_number_suffix(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    """裸数字分集 (-2) 识别: NSFS-039-2.mp4 按默认后缀整理为 NSFS-039-CD2.mp4."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-039-2.mp4"
    src.write_bytes(b"part2")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0

    dest = lib_root / "Studio" / "NSFS-039" / "NSFS-039-CD2.mp4"
    assert dest.exists()
    assert not src.exists()
    updated = await repo.get_media_file(source.id)
    assert updated is not None
    assert updated.path == str(dest)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_cd_pair_no_collision(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    """CD1/CD2 一对文件同批整理: 各自带后缀落盘, 不再碰撞改名为 (1)."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src1 = src_dir / "NSFS-039-CD1.mp4"
    src2 = src_dir / "NSFS-039-CD2.mp4"
    src1.write_bytes(b"cd1")
    src2.write_bytes(b"cd2")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    first = await repo.create_media_file(
        lib.id, path=str(src1), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    second = await repo.create_media_file(
        lib.id, path=str(src2), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert first.id is not None and second.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0
    assert result.result.organized == 2

    dest_dir = lib_root / "Studio" / "NSFS-039"
    dest1 = dest_dir / "NSFS-039-CD1.mp4"
    dest2 = dest_dir / "NSFS-039-CD2.mp4"
    assert dest1.exists()
    assert dest2.exists()
    assert not (dest_dir / "NSFS-039(1).mp4").exists()
    claimed1 = await repo.get_media_file(first.id)
    claimed2 = await repo.get_media_file(second.id)
    assert claimed1 is not None and claimed2 is not None
    assert claimed1.path == str(dest1)
    assert claimed2.path == str(dest2)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_custom_cd_suffix(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    """自定义分集可选组生效 (模板格式无需可反推, 配置者自行保证幂等)."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-039-CD2.mp4"
    src.write_bytes(b"cd2")

    lib = await repo.create_library(
        name="t",
        path=str(lib_root),
        write_nfo=False,
        video_template="{studio}/{number}/{number}[-第{cd?}集].{ext}",
    )
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0

    dest = lib_root / "Studio" / "NSFS-039" / "NSFS-039-第2集.mp4"
    assert dest.exists()
    updated = await repo.get_media_file(source.id)
    assert updated is not None
    assert updated.path == str(dest)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_writes_subtitle_tag(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    """源文件名含 -C 时, 默认模板可选组写出 -C; 无标记则不写."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    tagged = src_dir / "NSFS-039-C.mp4"
    tagged.write_bytes(b"sub")
    bare = src_dir / "NSFS-040.mp4"
    bare.write_bytes(b"bare")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta_c = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    meta_b = await repo.upsert_metadata(number="NSFS-040", studio="Studio")
    assert meta_c.id is not None and meta_b.id is not None
    src_c = await repo.create_media_file(
        lib.id, path=str(tagged), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta_c.id
    )
    src_b = await repo.create_media_file(
        lib.id, path=str(bare), number="NSFS-040", status=MediaFileStatus.SCRAPED, metadata_id=meta_b.id
    )
    assert src_c.id is not None and src_b.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0

    dest_c = lib_root / "Studio" / "NSFS-039" / "NSFS-039-C.mp4"
    dest_b = lib_root / "Studio" / "NSFS-040" / "NSFS-040.mp4"
    assert dest_c.exists()
    assert dest_b.exists()
    updated_c = await repo.get_media_file(src_c.id)
    updated_b = await repo.get_media_file(src_b.id)
    assert updated_c is not None and updated_c.path == str(dest_c)
    assert updated_b is not None and updated_b.path == str(dest_b)


class _FakeImageClient:
    """只为 ResourceStore 供图: 下载写出真实 JPEG, 其余方法用不到."""

    async def download(self, url: str, dest: Path, **kwargs) -> bool:
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (200, 280), "blue").save(dest)
        return True

    async def resolve_final_url(self, url: str, **kwargs) -> str:
        return url


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_writes_subtitle_tag_for_external_subtitle(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """源文件名无 -C 但同目录有字幕时, 落盘写出 -C, 封面与海报也打中字角标."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "MIDV-123.mp4"
    src.write_bytes(b"video")
    (src_dir / "MIDV-123.srt").write_text("sub")

    lib = await repo.create_library(
        name="t",
        path=str(lib_root),
        write_nfo=False,
        subtitle_extensions=["srt"],
        video_template="{studio}/{number}/{number}[-{sub?}].{ext}",
    )
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="MIDV-123", studio="Studio", thumb_urls=["https://s/t.jpg"])
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id,
        path=str(src),
        number="MIDV-123",
        status=MediaFileStatus.SCRAPED,
        metadata_id=meta.id,
        has_external_subtitle=True,
    )
    assert source.id is not None

    paths_dir = lib_root / "Studio" / "MIDV-123"
    watermark_dir = tmp_path / "watermarks"
    watermark_dir.mkdir()
    Image.new("RGBA", (40, 20), (255, 0, 0, 255)).save(watermark_dir / "subtitle.png")

    config = HotSettings(watermark=WatermarkConfig(enabled=True, scale=0.2))
    with patch(
        "amane.handlers.file.apply_cover_watermarks_from_info", wraps=apply_cover_watermarks_from_info
    ) as watermark:
        org = OrganizeHandler(
            repo, config, resource_store, web_client=cast("WebClient", _FakeImageClient()), watermark_dir=watermark_dir
        )
        result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert (result.result.organized, result.result.failed) == (1, 0)

    dest = paths_dir / "MIDV-123-C.mp4"
    assert dest.exists()
    assert (paths_dir / "MIDV-123.srt").exists()
    updated = await repo.get_media_file(source.id)
    assert updated is not None and updated.path == str(dest)
    assert [call.args[1].has_subtitle for call in watermark.call_args_list] == [True, True]
    for image in (paths_dir / "thumb.jpg", paths_dir / "poster.jpg"):
        with Image.open(image) as painted:
            pixel = painted.convert("RGB").getpixel((20, 20))
        assert isinstance(pixel, tuple)
        assert pixel[0] > 180 and pixel[2] < 80


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(("number", "stamped"), [("HEYZO-1234", True), ("MIDV-123", False)])
async def test_organize_stamps_uncensored_from_entry_type(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path, number: str, stamped: bool
) -> None:
    """文件名没有标记时无码章由条目类型决定: 无码条目盖章, 有码条目留原图."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / f"{number}.mp4"
    src.write_bytes(b"video")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False, video_template="{number}.{ext}")
    assert lib.id is not None
    meta = await repo.upsert_metadata(number=number, thumb_urls=["https://s/t.jpg"])
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(src), number=number, status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    watermark_dir = tmp_path / "watermarks"
    watermark_dir.mkdir()
    Image.new("RGBA", (40, 20), (255, 0, 0, 255)).save(watermark_dir / "uncensored.png")

    config = HotSettings(watermark=WatermarkConfig(enabled=True, scale=0.2))
    org = OrganizeHandler(
        repo, config, resource_store, web_client=cast("WebClient", _FakeImageClient()), watermark_dir=watermark_dir
    )
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert (result.result.organized, result.result.failed) == (1, 0)

    for image in (lib_root / "thumb.jpg", lib_root / "poster.jpg"):
        with Image.open(image) as painted:
            pixel = painted.convert("RGB").getpixel((20, 20))
        assert isinstance(pixel, tuple)
        assert (pixel[0] > 180 and pixel[2] < 80) is stamped


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_does_not_trash_blacklisted(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """整理不扫描磁盘、不回收; 文件黑名单文件即使在范围内也留在原路径."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    ad = src_dir / "新片广告.mp4"
    ad.write_bytes(b"ad")
    video = src_dir / "NSFS-039.mp4"
    video.write_bytes(b"video")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False, blacklist_patterns=["广告"])
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(video), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.organized == 1
    assert ad.exists()
    assert not (lib_root / ".amane_trash").exists()
    assert (lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_media_file_ids_only(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    """勾选快照只整理给出的 id; 其它已刮削文件不动."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    keep = src_dir / "KEEP-001.mp4"
    target = src_dir / "NSFS-039.mp4"
    keep.write_bytes(b"keep")
    target.write_bytes(b"video")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta_keep = await repo.upsert_metadata(number="KEEP-001", studio="Studio")
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta_keep.id is not None and meta.id is not None
    kept = await repo.create_media_file(
        lib.id, path=str(keep), number="KEEP-001", status=MediaFileStatus.SCRAPED, metadata_id=meta_keep.id
    )
    source = await repo.create_media_file(
        lib.id, path=str(target), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert kept.id is not None and source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, media_file_ids=[source.id]))
    assert result.success is True
    assert result.result is not None
    assert result.result.organized == 1
    assert keep.exists()
    assert not target.exists()
    assert (lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4").exists()
    remaining = await repo.get_media_file(kept.id)
    assert remaining is not None and remaining.path == str(keep)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_path_prefix_does_not_prune_outside(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """局部整理只探活本次读到的行; 范围外的失效索引保留."""
    lib_root = tmp_path / "lib"
    inside = lib_root / "incoming"
    inside.mkdir(parents=True)
    video = inside / "NSFS-039.mp4"
    video.write_bytes(b"video")
    ghost = lib_root / "other" / "gone.mp4"

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(video), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    stale = await repo.create_media_file(lib.id, path=str(ghost), number="GONE-001")
    assert source.id is not None and stale.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(inside)))
    assert result.success is True
    assert await repo.get_media_file(stale.id) is not None
    assert await repo.get_media_file(source.id) is not None


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_resolve_rejects_ids_and_path(repo: Repository, tmp_path: Path) -> None:
    """显式 path 与 media_file_ids 不能同时给出."""
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    lib = await repo.create_library(name="t", path=str(lib_root))
    assert lib.id is not None
    payload = OrganizePayload(library_id=lib.id, path=str(lib_root), media_file_ids=[1])
    with pytest.raises(HTTPException) as ei:
        await payload.resolve(repo)
    assert ei.value.status_code == 422


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_resolve_rejects_foreign_ids(repo: Repository, tmp_path: Path) -> None:
    lib_root = tmp_path / "lib"
    other_root = tmp_path / "other"
    lib_root.mkdir()
    other_root.mkdir()
    lib = await repo.create_library(name="t", path=str(lib_root))
    other = await repo.create_library(name="o", path=str(other_root))
    assert lib.id is not None and other.id is not None
    foreign = await repo.create_media_file(other.id, path=str(other_root / "a.mp4"))
    assert foreign.id is not None
    payload = OrganizePayload(library_id=lib.id, media_file_ids=[foreign.id])
    with pytest.raises(HTTPException) as ei:
        await payload.resolve(repo)
    assert ei.value.status_code == 422


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_empty_ids_empty_run(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, media_file_ids=[]))
    assert result.success is True
    assert result.result is not None
    assert result.result.organized == 0


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_ids_requires_library_root(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """库根不存在时 ids 范围也失败, 不删除选中行."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-039.mp4"
    src.write_bytes(b"video")
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    media = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert media.id is not None
    lib_root.rename(tmp_path / "gone")

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, media_file_ids=[media.id]))
    assert result.success is False
    assert result.error is not None
    assert "不是目录" in result.error
    assert await repo.get_media_file(media.id) is not None


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize("case", ["blacklist", "undersized", "in_trash"])
async def test_organize_skips_rule_hits(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path, case: str
) -> None:
    """已入库但命中文件黑名单/过小的行跳过落盘; 回收站内的行删除索引, 不整理出回收站."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    if case == "blacklist":
        src = src_dir / "新片广告.mp4"
        lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False, blacklist_patterns=["广告"])
    elif case == "undersized":
        src = src_dir / "NSFS-039.mp4"
        lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False, min_file_size=50)
    else:
        src = lib_root / ".amane_trash" / "NSFS-039.mp4"
        src.parent.mkdir(parents=True)
        lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    src.write_bytes(b"tiny")
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    media = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert media.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(lib_root)))
    assert result.success is True
    assert result.result is not None
    dest = lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4"
    assert not dest.exists()
    assert src.exists()
    if case == "in_trash":
        assert result.result.organized == 0
        assert await repo.get_media_file(media.id) is None
    else:
        assert result.result.organized == 0
        assert result.result.skipped == 1
        kept = await repo.get_media_file(media.id)
        assert kept is not None
        assert kept.path == str(src)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_serializes_same_library(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """同库两个 ORGANIZE 执行期串行, 两次都能完成."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    video = src_dir / "NSFS-039.mp4"
    video.write_bytes(b"video")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(video), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    first, second = await asyncio.gather(
        org.handle(OrganizePayload(library_id=lib.id, path=str(lib_root))),
        org.handle(OrganizePayload(library_id=lib.id, path=str(lib_root))),
    )
    assert first.success is True and second.success is True
    assert (lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_and_delete_do_not_overlap(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同库 DELETE 与 ORGANIZE 注入同一把锁时, 落盘与删除不交叠."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    video = src_dir / "NSFS-039.mp4"
    ad = src_dir / "广告.mp4"
    video.write_bytes(b"video")
    ad.write_bytes(b"ad")
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False, blacklist_patterns=["广告"])
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    await repo.create_media_file(
        lib.id, path=str(video), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )

    inflight = 0
    max_inflight = 0

    async def tracked_apply(*_args: object, **_kwargs: object) -> FileOperationsResult | None:
        nonlocal inflight, max_inflight
        inflight += 1
        max_inflight = max(max_inflight, inflight)
        await asyncio.sleep(0.05)
        inflight -= 1
        return None

    async def tracked_delete(*_args: object, **_kwargs: object) -> DeleteOutcome:
        nonlocal inflight, max_inflight
        inflight += 1
        max_inflight = max(max_inflight, inflight)
        await asyncio.sleep(0.05)
        inflight -= 1
        return DeleteOutcome(status="deleted")

    monkeypatch.setattr("amane.handlers.file.apply_file_operations", tracked_apply)
    monkeypatch.setattr("amane.handlers.delete.delete_target", tracked_delete)

    inventory = scan_inventory.sync(
        lib_root,
        library_id=lib.id,
        library_root=lib_root,
        recursive=True,
        patterns=[],
        scan=LibraryScan(blacklist_patterns=["广告"]),
    )
    store = InventoryStore()
    store.put(inventory)
    locks = LibraryTaskLocks()
    org = OrganizeHandler(repo, HotSettings(), resource_store, library_locks=locks)
    dele = DeleteHandler(repo, store, library_locks=locks)
    org_result, delete_result = await asyncio.gather(
        org.handle(OrganizePayload(library_id=lib.id, path=str(lib_root))),
        dele.handle(DeletePayload(library_id=lib.id, inventory_id=inventory.inventory_id)),
    )
    assert org_result.success is True and delete_result.success is True
    assert max_inflight == 1


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_moves_same_dir_subtitles(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """同目录多个关联字幕全部搬走, 保持原文件名; 解析不出番号也不与视频同名的字幕留下."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-039.mp4"
    src.write_bytes(b"video")
    (src_dir / "NSFS-039.chs.srt").write_text("sub1")
    (src_dir / "NSFS-039.zh.ass").write_text("sub2")
    (src_dir / "chs.srt").write_text("other")
    (src_dir / "readme.txt").write_text("skip")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert source.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0

    dest_dir = lib_root / "Studio" / "NSFS-039"
    assert (dest_dir / "NSFS-039.mp4").exists()
    assert (dest_dir / "NSFS-039.chs.srt").read_text() == "sub1"
    assert (dest_dir / "NSFS-039.zh.ass").read_text() == "sub2"
    assert (src_dir / "readme.txt").exists()
    assert (src_dir / "chs.srt").read_text() == "other"


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("inherit", "global"),
        ("parent_number", "global"),
        ("custom", "custom"),
        ("custom_miss", None),
        ("disabled", None),
        ("local", "local"),
    ],
)
async def test_organize_subtitle_source_directory(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path, mode: str, expected: str | None
) -> None:
    lib_root = tmp_path / "library"
    src_dir = lib_root / "incoming"
    if mode == "parent_number":
        src_dir /= "NSFS-039"
    src_dir.mkdir(parents=True)
    video = src_dir / ("video.mp4" if mode == "parent_number" else "NSFS-039.mp4")
    video.write_bytes(b"video")
    global_dir = tmp_path / "subtitles"
    nested = global_dir / "nested"
    nested.mkdir(parents=True)
    custom_dir = tmp_path / "custom"
    custom_dir.mkdir()
    name = "NSFS-039.srt"
    (nested / name).write_text("global")
    (global_dir / "NSFS-039-CD2.srt").write_text("wrong disc")
    (global_dir / "NSFS-039.txt").write_text("wrong extension")
    (custom_dir / "subtitle.srt").write_text("no number")
    (custom_dir / "NSFS-040.srt").write_text("wrong number")
    if mode == "custom":
        (custom_dir / name).write_text("custom")
    if mode == "local":
        (src_dir / name).write_text("local")
    if mode == "inherit":
        (src_dir / "NSFS-040.srt").write_text("other video")

    source_dir = {"custom": str(custom_dir), "custom_miss": str(custom_dir), "disabled": ""}.get(mode)
    library = await repo.create_library(
        name="library", path=str(lib_root), write_nfo=False, subtitle_source_dir=source_dir, move_mode=MoveMode.MOVE
    )
    assert library.id is not None
    metadata = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    await repo.create_media_file(
        library.id, path=str(video), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=metadata.id
    )
    config = HotSettings.model_validate({"organize": {"subtitle_source_dir": str(global_dir)}})
    handler = OrganizeHandler(repo, config, resource_store, safe_dirs=[tmp_path])

    result = await handler.handle(OrganizePayload(library_id=library.id, path=str(src_dir)))

    assert result.success is True
    assert result.result is not None and result.result.organized == 1
    destination = lib_root / "Studio" / "NSFS-039"
    assert (destination / "NSFS-039.mp4").is_file()
    assert not video.exists()
    assert sorted(path.name for path in destination.glob("*.srt")) == ([] if expected is None else [name])
    assert not (destination / "NSFS-039.txt").exists()
    if expected is not None:
        assert (destination / name).read_text() == expected
    assert (nested / name).read_text() == "global"
    if mode == "custom":
        assert (custom_dir / name).read_text() == "custom"
    if mode == "local":
        assert not (src_dir / name).exists()
    if mode == "inherit":
        assert (src_dir / "NSFS-040.srt").read_text() == "other video"


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize("original_name", ["MIDV-999.mp4", "video.mp4"])
async def test_organize_subtitle_source_uses_scraped_number(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path, original_name: str
) -> None:
    library_path = tmp_path / "library"
    library_path.mkdir()
    video = library_path / original_name
    video.write_bytes(b"video")
    subtitles = tmp_path / "subtitles"
    subtitles.mkdir()
    (subtitles / "MIDV-123.srt").write_text("correct")
    (subtitles / "MIDV-999.srt").write_text("wrong")

    library = await repo.create_library(
        name="library",
        path=str(library_path),
        video_template="{number}/{number}.{ext}",
        subtitle_template="{link_dir}/{link_name}.{ext}",
        subtitle_source_dir=str(subtitles),
        write_nfo=False,
    )
    assert library.id is not None
    metadata = await repo.upsert_metadata(number="MIDV-123")
    assert metadata.id is not None
    await repo.create_media_file(
        library.id, path=str(video), number="MIDV-123", status=MediaFileStatus.SCRAPED, metadata_id=metadata.id
    )

    handler = OrganizeHandler(repo, HotSettings(), resource_store, safe_dirs=[tmp_path])
    result = await handler.handle(OrganizePayload(library_id=library.id, path=str(library_path)))

    assert result.success is True
    destination = library_path / "MIDV-123"
    assert (destination / "MIDV-123.mp4").is_file()
    assert (destination / "MIDV-123.srt").read_text() == "correct"
    assert (subtitles / "MIDV-123.srt").read_text() == "correct"


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_subtitles_follow_cd(repo: Repository, resource_store: ResourceStore, tmp_path: Path) -> None:
    """多分集: 每集只认番号相同且分集对得上的字幕."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src1 = src_dir / "NSFS-039-CD1.mp4"
    src2 = src_dir / "NSFS-039-CD2.mp4"
    src1.write_bytes(b"cd1")
    src2.write_bytes(b"cd2")
    (src_dir / "NSFS-039-CD1.srt").write_text("cd1sub")
    (src_dir / "NSFS-039-CD2.ass").write_text("cd2sub")
    (src_dir / "NSFS-039.srt").write_text("unmarked")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    for src in (src1, src2):
        mf = await repo.create_media_file(
            lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
        )
        assert mf.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0

    dest_dir = lib_root / "Studio" / "NSFS-039"
    assert (dest_dir / "NSFS-039-CD1.srt").read_text() == "cd1sub"
    assert (dest_dir / "NSFS-039.srt").read_text() == "unmarked"
    assert (dest_dir / "NSFS-039-CD2.ass").read_text() == "cd2sub"


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_empty_subtitle_extensions_leaves_subs(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """空扩展名列表关闭字幕发现."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-039.mp4"
    src.write_bytes(b"video")
    sub = src_dir / "chs.srt"
    sub.write_text("keep")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False, subtitle_extensions=[])
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert sub.exists()
    assert not (lib_root / "Studio" / "NSFS-039" / "chs.srt").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_pairs_flat_subtitles_by_number(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """平铺目录: 字幕按番号配对, 不会全部进入第一部."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    first = src_dir / "ABC-123.mp4"
    second = src_dir / "DEF-456.mp4"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    (src_dir / "ABC-123.srt").write_text("first")
    (src_dir / "DEF-456.srt").write_text("second")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta_a = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    meta_b = await repo.upsert_metadata(number="DEF-456", studio="Studio")
    assert meta_a.id is not None and meta_b.id is not None
    for src, number, meta_id in (
        (first, "ABC-123", meta_a.id),
        (second, "DEF-456", meta_b.id),
    ):
        mf = await repo.create_media_file(
            lib.id, path=str(src), number=number, status=MediaFileStatus.SCRAPED, metadata_id=meta_id
        )
        assert mf.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0

    dest_a = lib_root / "Studio" / "ABC-123"
    dest_b = lib_root / "Studio" / "DEF-456"
    assert (dest_a / "ABC-123.srt").read_text() == "first"
    assert (dest_b / "DEF-456.srt").read_text() == "second"
    assert not (dest_a / "DEF-456.srt").exists()
    assert not (dest_b / "ABC-123.srt").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_pairs_number_and_cd_with_multi_lang(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """两番号 × 两分集: 各集只带走本番号本分集的多语字幕."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    videos = {
        "ABC-123-CD1.mp4": "a1",
        "ABC-123-CD2.mp4": "a2",
        "DEF-456-CD1.mp4": "d1",
        "DEF-456-CD2.mp4": "d2",
    }
    for name, body in videos.items():
        (src_dir / name).write_bytes(body.encode())
    (src_dir / "ABC-123-CD1.chs.srt").write_text("a1-chs")
    (src_dir / "ABC-123-CD1.en.srt").write_text("a1-en")
    (src_dir / "ABC-123-CD2.chs.srt").write_text("a2-chs")
    (src_dir / "ABC-123-CD2.en.srt").write_text("a2-en")
    (src_dir / "DEF-456-CD1.srt").write_text("d1-sub")
    (src_dir / "DEF-456-CD2.ass").write_text("d2-sub")

    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta_a = await repo.upsert_metadata(number="ABC-123", studio="Studio")
    meta_b = await repo.upsert_metadata(number="DEF-456", studio="Studio")
    assert meta_a.id is not None and meta_b.id is not None
    for name, number, meta_id in (
        ("ABC-123-CD1.mp4", "ABC-123", meta_a.id),
        ("ABC-123-CD2.mp4", "ABC-123", meta_a.id),
        ("DEF-456-CD1.mp4", "DEF-456", meta_b.id),
        ("DEF-456-CD2.mp4", "DEF-456", meta_b.id),
    ):
        mf = await repo.create_media_file(
            lib.id, path=str(src_dir / name), number=number, status=MediaFileStatus.SCRAPED, metadata_id=meta_id
        )
        assert mf.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0

    dest_a = lib_root / "Studio" / "ABC-123"
    dest_b = lib_root / "Studio" / "DEF-456"
    assert (dest_a / "ABC-123-CD1.chs.srt").read_text() == "a1-chs"
    assert (dest_a / "ABC-123-CD1.en.srt").read_text() == "a1-en"
    assert (dest_a / "ABC-123-CD2.chs.srt").read_text() == "a2-chs"
    assert (dest_a / "ABC-123-CD2.en.srt").read_text() == "a2-en"
    assert (dest_b / "DEF-456-CD1.srt").read_text() == "d1-sub"
    assert (dest_b / "DEF-456-CD2.ass").read_text() == "d2-sub"
    assert not (dest_a / "DEF-456-CD1.srt").exists()
    assert not (dest_b / "ABC-123-CD1.chs.srt").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_writes_strm_and_nfo_next_to_link(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """视频在库内整理; strm + 默认 NFO 写到库外 link_template."""
    lib_root = tmp_path / "lib"
    local = tmp_path / "emby"
    lib_root.mkdir()
    local.mkdir()
    src = lib_root / "incoming" / "NSFS-039.mp4"
    src.parent.mkdir()
    src.write_bytes(b"video")

    lib = await repo.create_library(
        name="t",
        path=str(lib_root),
        link_template=str(local / "{studio}" / "{number}" / "{number}.{ext}"),
        link_mode=LinkMode.STRM,
        copy_resources=[],
    )
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    media = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert media.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store, safe_dirs=[tmp_path])
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src.parent)))
    assert result.success is True
    assert result.result is not None
    assert result.result.organized == 1
    assert result.result.failed == 0

    dest = lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4"
    strm = local / "Studio" / "NSFS-039" / "NSFS-039.strm"
    nfo = local / "Studio" / "NSFS-039" / "NSFS-039.nfo"
    assert dest.exists()
    assert not src.exists()
    assert strm.read_text(encoding="utf-8") == f"{dest}\n"
    assert nfo.exists()
    updated = await repo.get_media_file(media.id)
    assert updated is not None
    assert updated.path == str(dest)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_strm_content_template_uses_actual_dest(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """正文用实际整理后的路径相对库根目录; 引用 relpath 且目标路径在库外时失败, 目标路径仍回写."""
    lib_root = tmp_path / "lib"
    local = tmp_path / "emby"
    lib_root.mkdir()
    local.mkdir()
    src = lib_root / "incoming" / "NSFS-039.mp4"
    src.parent.mkdir()
    src.write_bytes(b"video")

    lib = await repo.create_library(
        name="t",
        path=str(lib_root),
        link_template=str(local / "{number}.{ext}"),
        link_mode=LinkMode.STRM,
        strm_content_template="/{video_relpath}",
        copy_resources=[],
        write_nfo=False,
    )
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    media = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert media.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store, safe_dirs=[tmp_path])
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src.parent)))
    assert result.success is True
    dest = lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4"
    strm = local / "NSFS-039.strm"
    assert dest.exists()
    assert strm.read_text(encoding="utf-8") == "/Studio/NSFS-039/NSFS-039.mp4\n"


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize("kind", ["two_files", "empty", "missing_subdir", "missing_library"])
async def test_reports_progress(repo: Repository, resource_store: ResourceStore, tmp_path: Path, kind: str) -> None:
    """范围内索引按条数上报 determinate 进度; 跳过的文件仍计入 current. 库不存在或目录不存在不上报."""
    lib_root = tmp_path / "lib"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None

    events: list[tuple[int, int, str]] = []

    async def capture(current: int, total: int, message: str = "") -> None:
        events.append((current, total, message))

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    org.set_progress_callback(capture)

    if kind == "missing_subdir":
        result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir / "missing")))
        assert result.success is False
        assert result.error is not None
        assert "不是目录" in result.error
        assert events == []
        return

    if kind == "missing_library":
        result = await org.handle(OrganizePayload(library_id=lib.id + 999, path=str(src_dir)))
        assert result.success is False
        assert result.error is not None
        assert "不存在" in result.error
        assert events == []
        return

    if kind == "empty":
        result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
        assert result.success is True
        assert result.result is not None
        assert result.result.organized == 0
        assert events[-1] == (1, 1, "done")
        return

    src1 = src_dir / "NSFS-039.mp4"
    src2 = src_dir / "SKIP-001.mp4"
    src1.write_bytes(b"a")
    src2.write_bytes(b"b")
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    await repo.create_media_file(
        lib.id, path=str(src1), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    await repo.create_media_file(lib.id, path=str(src2), number="SKIP-001")

    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.organized == 1
    assert result.result.skipped == 1

    assert (0, 2, "prune") in events
    assert (0, 2, "organize") in events
    organize_at = events.index((0, 2, "organize"))
    after = events[organize_at:]
    assert after[-1] == (2, 2, "done")
    assert any(m == src1.name for _, _, m in after)
    assert any(m == src2.name for _, _, m in after)


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    "case",
    [
        "inside_update",
        "inside_occupant",
        "outside_source_gone",
        "outside_source_kept",
    ],
)
async def test_commit_organized_media_file(repo: Repository, tmp_path: Path, case: str) -> None:
    """目标路径在本库内则改 path; 已被占用则删本行; 不在本库内且源不在磁盘则删行."""
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None

    src = lib_root / "incoming" / "NSFS-039.mp4"
    src.parent.mkdir()
    placed = lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4"
    outside = tmp_path / "other" / "NSFS-039.mp4"

    if case == "inside_update":
        src.write_bytes(b"v")
        media = await repo.create_media_file(
            lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
        )
        assert media.id is not None
        await commit_organized_media_file(repo, media, placed, lib_root)
        updated = await repo.get_media_file(media.id)
        assert updated is not None
        assert updated.path == str(placed)
        return

    if case == "inside_occupant":
        src.write_bytes(b"v")
        media = await repo.create_media_file(
            lib.id,
            path=str(src),
            number="NSFS-039",
            status=MediaFileStatus.SCRAPED,
            metadata_id=meta.id,
            oshash="abc",
        )
        occupant = await repo.create_media_file(lib.id, path=str(placed), number=None)
        assert media.id is not None and occupant.id is not None
        await commit_organized_media_file(repo, media, placed, lib_root)
        assert await repo.get_media_file(media.id) is None
        kept = await repo.get_media_file(occupant.id)
        assert kept is not None
        assert kept.metadata_id == meta.id
        assert kept.status == MediaFileStatus.SCRAPED
        assert kept.oshash == "abc"
        assert kept.number == "NSFS-039"
        return

    if case == "outside_source_gone":
        media = await repo.create_media_file(
            lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
        )
        assert media.id is not None
        outside.parent.mkdir()
        outside.write_bytes(b"v")
        await commit_organized_media_file(repo, media, outside, lib_root)
        assert await repo.get_media_file(media.id) is None
        assert await repo.get_metadata(meta.id) is not None
        return

    src.write_bytes(b"v")
    media = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    assert media.id is not None
    outside.parent.mkdir()
    outside.write_bytes(b"copy")
    await commit_organized_media_file(repo, media, outside, lib_root)
    kept = await repo.get_media_file(media.id)
    assert kept is not None
    assert kept.path == str(src)


@pytest.mark.asyncio(loop_scope="function")
async def test_commit_organized_media_file_absorbs_concurrent_collision(repo: Repository, tmp_path: Path) -> None:
    """同一目标被两行指向时后到的一行接管占用行, 不撞 path 的 UNIQUE.

    整理范围内两行渲染到同一目标 (或其它写入路径同时改同一行) 时, 先查后写会让两个会话都看到
    路径空闲, 后提交的那个整条任务失败.
    """
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    placed = lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4"
    src_a = lib_root / "incoming-a" / "NSFS-039.mp4"
    src_b = lib_root / "incoming-b" / "NSFS-039.mp4"
    for src in (src_a, src_b):
        src.parent.mkdir()
        src.write_bytes(b"video")

    first = await repo.create_media_file(
        lib.id, path=str(src_a), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    second = await repo.create_media_file(lib.id, path=str(src_b), number="NSFS-039")
    assert first.id is not None and second.id is not None

    results = await asyncio.gather(
        commit_organized_media_file(repo, first, placed, lib_root),
        commit_organized_media_file(repo, second, placed, lib_root),
        return_exceptions=True,
    )
    assert [r for r in results if isinstance(r, BaseException)] == []

    rows = await repo.list_media_files(library_id=lib.id, limit=None)
    assert [row.path for row in rows] == [str(placed)]
    survivor = rows[0]
    assert survivor.metadata_id == meta.id
    assert survivor.status == MediaFileStatus.SCRAPED


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize("mode", [MoveMode.MOVE, MoveMode.COPY])
async def test_organize_placed_outside_library(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path, mode: MoveMode
) -> None:
    """目标路径不在本库内: move 删行; copy 保留源路径. 目标路径上已有占用行时不触发 UNIQUE."""
    lib_root = tmp_path / "download"
    other = tmp_path / "media"
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    other.mkdir()
    src = src_dir / "NSFS-039.mp4"
    src.write_bytes(b"video")
    placed = other / "Studio" / "NSFS-039" / "NSFS-039.mp4"

    lib = await repo.create_library(
        name="dl",
        path=str(lib_root),
        write_nfo=False,
        copy_resources=[],
        move_mode=mode,
        video_template=f"{other.as_posix()}/{{studio}}/{{number}}/{{number}}.{{ext}}",
    )
    assert lib.id is not None
    store_lib = await repo.create_library(name="store", path=str(other), write_nfo=False)
    assert store_lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    source = await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    occupant = await repo.create_media_file(store_lib.id, path=str(placed), number="NSFS-039")
    assert source.id is not None and occupant.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store, safe_dirs=[tmp_path])
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(src_dir)))
    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0
    assert result.result.organized == 1
    assert placed.exists()
    assert await repo.get_metadata(meta.id) is not None
    assert await repo.get_media_file(occupant.id) is not None
    remaining = await repo.get_media_file(source.id)
    if mode is MoveMode.MOVE:
        assert not src.exists()
        assert remaining is None
    else:
        assert src.exists()
        assert remaining is not None
        assert remaining.path == str(src)


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_prunes_path_outside_library_root(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """落盘前删除不在本库内的索引, 即使该文件仍在磁盘上."""
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    stray = tmp_path / "away" / "NSFS-039.mp4"
    stray.parent.mkdir()
    stray.write_bytes(b"out")
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    stray_row = await repo.create_media_file(lib.id, path=str(stray), number="NSFS-039")
    assert stray_row.id is not None

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    result = await org.handle(OrganizePayload(library_id=lib.id, path=str(lib_root)))
    assert result.success is True
    assert await repo.get_media_file(stray_row.id) is None
    assert stray.exists()


async def _seed_movable_video(repo: Repository, lib_root: Path) -> tuple[int, Path]:
    """库根下 incoming/ 里一条待整理的已刮削记录, 返回 (library_id, source)."""
    src_dir = lib_root / "incoming"
    src_dir.mkdir(parents=True)
    src = src_dir / "NSFS-039.mp4"
    src.write_bytes(b"video")
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )
    return lib.id, src


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_prunes_emptied_source_dir(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """默认清除本次移动腾空的目录; 库根自身不删."""
    lib_root = tmp_path / "lib"
    library_id, src = await _seed_movable_video(repo, lib_root)

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    payload = OrganizePayload(library_id=library_id)
    await payload.resolve(repo)
    result = await org.handle(payload)

    assert result.success is True
    assert result.result is not None
    assert result.result.failed == 0
    assert result.result.pruned_dirs == 1
    assert not src.exists()
    assert not src.parent.exists()
    assert lib_root.is_dir()
    assert (lib_root / "Studio" / "NSFS-039" / "NSFS-039.mp4").exists()


@pytest.mark.asyncio(loop_scope="function")
async def test_organize_keeps_source_dir_when_prune_disabled(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path
) -> None:
    """关闭开关时保留腾空的目录."""
    lib_root = tmp_path / "lib"
    library_id, src = await _seed_movable_video(repo, lib_root)

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    payload = OrganizePayload(library_id=library_id, prune_empty_dirs=False)
    await payload.resolve(repo)
    result = await org.handle(payload)

    assert result.success is True
    assert result.result is not None
    assert result.result.pruned_dirs == 0
    assert src.parent.is_dir()
    assert not src.exists()


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize("mode", [MoveMode.COPY, MoveMode.HARDLINK, MoveMode.SYMLINK])
async def test_organize_other_modes_leave_source_dir(
    repo: Repository, resource_store: ResourceStore, tmp_path: Path, mode: MoveMode
) -> None:
    """复制 / 硬链接 / 符号链接不移走源文件, 目录不会变空, 开关无效."""
    lib_root = tmp_path / "lib"
    lib_root.mkdir()
    src_dir = lib_root / "incoming"
    src_dir.mkdir()
    src = src_dir / "NSFS-039.mp4"
    src.write_bytes(b"video")
    lib = await repo.create_library(name="t", path=str(lib_root), write_nfo=False, move_mode=mode)
    assert lib.id is not None
    meta = await repo.upsert_metadata(number="NSFS-039", studio="Studio")
    assert meta.id is not None
    await repo.create_media_file(
        lib.id, path=str(src), number="NSFS-039", status=MediaFileStatus.SCRAPED, metadata_id=meta.id
    )

    org = OrganizeHandler(repo, HotSettings(), resource_store)
    payload = OrganizePayload(library_id=lib.id)
    await payload.resolve(repo)
    result = await org.handle(payload)

    assert result.success is True
    assert result.result is not None
    assert result.result.pruned_dirs == 0
    assert src.exists()
    assert src_dir.is_dir()
