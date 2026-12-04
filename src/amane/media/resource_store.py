"""URL 级下载缓存. 未被 Metadata 引用的条目由 CLEANUP 回收, 不做 LRU.

派生资源用合成 locator ``derived:{sha256(src)}:{op}:{args}``.
就地超分覆盖原文件, URL 不变, meta 打 ``sr`` 标记.
内部 URL ``/api/resources/{hash}`` 是对既有 Resource 的引用, 解析为本地文件而不发请求.
"""

import asyncio
import hashlib
import re
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from shutil import copy2
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from uuid import uuid4

import structlog
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from ..db.models import Resource
from ..db.repos.base import acquire_write_lock
from .file_type import detect_media_type, is_image_mime
from .images import probe_size

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine

    from sqlalchemy.ext.asyncio import AsyncEngine

    from ..net.egress import EgressPolicy
    from ..net.http import WebClient

logger = structlog.get_logger()

RESOURCE_URL_PREFIX = "/api/resources"

EXTRAFANART_CONCURRENCY = 4

# 上游把已下架资源重定向到 200 的占位图 (DMM 的 now_printing, up-timely 的 noimage) 时不能算获取成功:
# 否则该 URL 会被判为可用并前置, 前端最终显示占位图本身.
_PLACEHOLDER_PATH_MARKERS: tuple[str, ...] = ("/now_printing/", "/noimage.")


def unscaled_size(record: Resource, path: Path) -> tuple[int, int] | None:
    """判裁切用的尺寸: 超分就地放大盘上字节, 按记录的倍率除回超分前的尺寸.

    只量盘上那份会让超分过的图在下次物化时按放大后的高度比较, 有缓存时阈值失效. 超分输出是
    精确整数倍, 除回与当初记下等价, 且对升级前就已超分的行同样成立.

    倍率缺失或非正、盘上读不出尺寸、除回得 0, 一律退回量盘上那份.
    """
    size = probe_size(path)
    if size is None:
        return None
    sr = (record.meta or {}).get("sr")
    scale = sr.get("scale") if isinstance(sr, dict) else None
    if not isinstance(scale, int) or scale <= 0:
        return size
    reduced = (size[0] // scale, size[1] // scale)
    return reduced if reduced[0] > 0 and reduced[1] > 0 else size


def _is_placeholder_url(url: str) -> bool:
    path = urlsplit(url).path.lower()
    return any(marker in path for marker in _PLACEHOLDER_PATH_MARKERS)


def internal_url_hash(url: str) -> str | None:
    """内部 URL 的 hash; 非内部 URL 返回 None. 查询串与额外路径段一律剥离."""
    prefix = f"{RESOURCE_URL_PREFIX}/"
    if not url.startswith(prefix):
        return None
    token = url[len(prefix) :].split("?", 1)[0].split("/", 1)[0]
    return token or None


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:16]


URL_HASH_PATTERN = r"^[0-9a-f]{16}$"
"""资源 hash 的形状, 与 ``_url_hash`` 一致; 路由按它约束路径参数, 查询按它拒绝越出分片的输入."""

_URL_HASH_RE = re.compile(URL_HASH_PATTERN)


def derived_locator(src_url: str, op: str, args: str) -> str:
    # 同一 (src_url, op, args) 恒得同一 locator, 无需反推 url.
    inner = hashlib.sha256(src_url.encode()).hexdigest()
    return f"derived:{inner}:{op}:{args}"


def _guess_ext(url: str) -> str:
    path = url.split("?")[0]
    ext = Path(path).suffix.lower()
    if ext and len(ext) <= 5:
        return ext
    return ".bin"


@dataclass
class AcquireResult:
    success: bool
    path: Path | None = None
    used_url: str | None = None
    failed: list[str] | None = None


@dataclass
class _LockEntry:
    lock: asyncio.Lock
    waiters: int = 0


@dataclass(frozen=True)
class ResolvedSource:
    """处理入口的源解析结果: 底层 locator 与本地文件."""

    locator: str
    path: Path


class UpscaleOutcome(StrEnum):
    """``SKIPPED`` 表示盘上已是记录所指的那份字节, 调用方不应计作失败."""

    UPSCALED = "upscaled"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass
class _ResourcePublication:
    """正式路径的单次变更及恢复材料.

    替换先备份旧文件, 以便保留一次原子重命名. 失效则把旧文件移至备份路径, 无须复制.
    恢复失败时保留备份, 供人工恢复.
    """

    target: Path
    staged: Path | None = None
    backup: Path = field(init=False)
    keep_backup: bool = False
    _has_backup: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self.backup = self.target.with_name(f"{self.target.name}.{uuid4().hex}.backup")

    def prepare_backup(self) -> None:
        if self.staged is None:
            return
        try:
            self.backup.hardlink_to(self.target)
        except FileNotFoundError:
            return
        except OSError:
            copy2(self.target, self.backup)
        self._has_backup = True

    def publish(self) -> None:
        if self.staged is not None:
            self.staged.replace(self.target)
        else:
            with suppress(FileNotFoundError):
                self.target.replace(self.backup)
                self._has_backup = True

    def restore(self) -> None:
        if self._has_backup:
            self.backup.replace(self.target)
        elif self.staged is not None:
            self.target.unlink(missing_ok=True)

    def cleanup(self) -> None:
        if not self.keep_backup:
            self.backup.unlink(missing_ok=True)
        if self.staged is not None:
            self.staged.unlink(missing_ok=True)


async def _finish_before_cancel(operation: Coroutine[object, object, None]) -> None:
    """等操作收尾后再传播取消, 以免调用方提前清理临时文件或释放写锁.

    shield 只保护子任务, 外层每次取消仍会抛出异常. 保留首次取消并继续等待,
    等待期间的操作异常作为取消的原因保留.
    """
    task = asyncio.create_task(operation)
    cancelled: asyncio.CancelledError | None = None
    while True:
        try:
            await asyncio.shield(task)
            break
        except asyncio.CancelledError as exc:
            if task.cancelled():
                if cancelled is not None:
                    raise cancelled from exc
                raise
            if cancelled is None:
                cancelled = exc
        except Exception as exc:
            if cancelled is not None:
                raise cancelled from exc
            raise
    if cancelled is not None:
        raise cancelled


def _record_snapshot(record: Resource | None) -> str | None:
    # SQLite 读回的时间戳不带时区; 资源变更只比较路径与内容相关字段.
    return record.model_dump_json(exclude={"downloaded_at"}) if record is not None else None


class ResourceStore:
    def __init__(self, engine: AsyncEngine, base_dir: Path, *, write_lock: asyncio.Lock | None = None):
        self._engine = engine
        self._write_lock = write_lock if write_lock is not None else asyncio.Lock()
        self._base_dir = base_dir
        self._guards: dict[str, _LockEntry] = {}
        self._guards_lock = asyncio.Lock()
        base_dir.mkdir(parents=True, exist_ok=True)

    def _session(self) -> AsyncSession:
        return AsyncSession(self._engine, expire_on_commit=False)

    @asynccontextmanager
    async def _write_session(self) -> AsyncGenerator[AsyncSession]:
        async with self._write_lock, self._session() as session:
            yield session

    @asynccontextmanager
    async def _serialized(self, locator: str) -> AsyncGenerator[None]:
        """按 locator 串行内容写入; 无人在用时回收条目, 长跑的进程不积累锁."""
        async with self._guards_lock:
            entry = self._guards.get(locator)
            if entry is None:
                entry = _LockEntry(asyncio.Lock())
                self._guards[locator] = entry
            entry.waiters += 1
        try:
            async with entry.lock:
                yield
        finally:
            async with self._guards_lock:
                entry.waiters -= 1
                if entry.waiters == 0:
                    del self._guards[locator]

    def _compute_path(self, url: str, ext: str | None = None) -> Path:
        h = _url_hash(url)
        suffix = ext if ext is not None else _guess_ext(url)
        if suffix and not suffix.startswith("."):
            suffix = f".{suffix}"
        return self._base_dir / h[:2] / f"{h}{suffix}"

    def _relative_path(self, full_path: Path) -> str:
        # 必须用 POSIX 分隔符; 否则 Windows 反斜杠路径与 GLOB '{h[:2]}/{h}.*' 匹配不到.
        return full_path.relative_to(self._base_dir).as_posix()

    def full_path(self, resource: Resource) -> Path:
        return self._base_dir / resource.file_path

    @property
    def data_dir(self) -> Path:
        return self._base_dir.parent

    async def resolve(self, url: str) -> Path | None:
        record = await self.get_by_url(url)
        if record is None:
            return None
        full_path = self.full_path(record)
        if full_path.exists():
            return full_path
        # 此时同一 URL 可能正被其他任务补齐, 取得定位符锁后再判定是否删除旧记录.
        async with self._serialized(url):
            return await self._resolve_locked(url)

    async def _resolve_locked(self, url: str) -> Path | None:
        record = await self.get_by_url(url)
        if record is None:
            return None
        full_path = self.full_path(record)
        if full_path.exists():
            return full_path
        logger.warning("resource file missing, invalidating record", url=url, path=str(full_path))
        await self._delete_record(record)
        return None

    async def _delete_record(self, record: Resource) -> None:
        async with self._write_session() as session:
            await session.delete(record)
            await session.commit()

    async def _publish_resource(
        self, file: _ResourcePublication, *, url: str, previous: Resource | None, updated: Resource | None
    ) -> Resource | None:
        """调用方持有定位符锁. 排队期间保留正式路径, 备份复制也在主库锁外完成."""
        before = _record_snapshot(previous)
        try:
            if file.staged is not None:
                await _finish_before_cancel(asyncio.to_thread(file.prepare_backup))
            async with self._write_session() as session:
                # 其他进程仍可能持有 SQLite 写锁, 取得该锁后才允许变更正式路径.
                await acquire_write_lock(session)
                current = (await session.exec(select(Resource).where(Resource.url == url))).first()
                # 准备临时文件期间, 另一进程可能已提交同一资源. 不覆盖其记录或正式文件.
                if _record_snapshot(current) != before:
                    raise RuntimeError(f"资源发布前记录已变更: {url}")
                if updated is None:
                    assert current is not None
                    await session.delete(current)
                    current = None
                elif current is None:
                    current = updated
                    session.add(current)
                else:
                    current.file_path = updated.file_path
                    current.size = updated.size
                    current.content_hash = updated.content_hash
                    current.mime_type = updated.mime_type
                    current.meta = updated.meta
                    session.add(current)
                # 在发布文件前执行 SQL 写入, 使约束错误发生在正式路径变更之前.
                await session.flush()
                after = _record_snapshot(current)
                file.publish()
                await _finish_before_cancel(self._commit_publication(session, file, url, before, after))
                return current
        finally:
            file.cleanup()

    async def _commit_publication(
        self, session: AsyncSession, file: _ResourcePublication, url: str, before: str | None, after: str | None
    ) -> None:
        try:
            await session.commit()
        except Exception, asyncio.CancelledError:
            # 提交已经生效时, 提交回调仍可能抛错. 归还当前连接后重新查询已提交状态,
            # 只在旧记录仍有效时恢复文件. 复查与恢复期间继续持有主库锁及定位符锁.
            file.keep_backup = True
            try:
                await session.close()
                observed = _record_snapshot(await self.get_by_url(url))
                if observed != after:
                    if observed != before:
                        raise RuntimeError(f"资源发布后记录与提交前后均不一致: {url}")
                    file.restore()
            except Exception:
                logger.exception("resource publication recovery failed", url=url, backup=str(file.backup))
                raise
            file.keep_backup = False
            raise
        finally:
            await session.close()

    async def acquire(
        self,
        url: str,
        client: WebClient,
        *,
        egress: EgressPolicy | None = None,
        max_bytes: int | None = None,
        image_only: bool = False,
    ) -> Path | None:
        """``egress`` / ``max_bytes`` 原样交给下载通道: URL 来自第三方数据时由调用方给出策略.
        ``image_only`` 只约束本次下载: 内容不是图片时丢弃下载结果, 不写入记录; 缓存命中照常返回."""
        # 内部 URL 是对既有 Resource 的引用: 直接解析本地文件, 不下载也不写记录.
        internal = internal_url_hash(url)
        if internal is not None:
            found = await self.get_by_url_hash(internal)
            return found[1] if found else None

        # 同一 URL 的内容写入串行: 一起到达的调用都判缓存未命中, 若各自下载并改名到同一路径,
        # 后写会覆盖先写 (含先写方刚做完的就地超分), 而先写方的记录仍然作数.
        async with self._serialized(url):
            return await self._acquire_locked(url, client, egress=egress, max_bytes=max_bytes, image_only=image_only)

    async def _acquire_locked(
        self,
        url: str,
        client: WebClient,
        *,
        egress: EgressPolicy | None,
        max_bytes: int | None,
        image_only: bool,
    ) -> Path | None:
        # 缓存命中且文件存在则直出. 判据是记录 + 文件存在, 不看哈希: 超分是就地覆盖, 哈希每次都会变.
        cached = await self._resolve_locked(url)
        if cached:
            return cached

        # 上游改派占位图时跳过, 不占用 dest 也不写记录.
        final_url = await client.resolve_final_url(url, egress=egress)
        if _is_placeholder_url(final_url):
            logger.warning("resource is upstream placeholder", url=url, final_url=final_url)
            return None

        dest = self._compute_path(url)
        dest.parent.mkdir(parents=True, exist_ok=True)

        # 临时路径保留原扩展名, 供下载器识别输出格式.
        tmp = dest.with_name(f"{dest.stem}.{uuid4().hex}.part{dest.suffix}")
        try:
            if not await client.download(url, tmp, egress=egress, max_bytes=max_bytes):
                logger.warning("resource download failed", url=url, host=urlsplit(url).hostname)
                return None
            mime = detect_media_type(tmp)
            if image_only and not is_image_mime(mime):
                logger.warning("resource is not an image", url=url, mime=mime)
                return None
            record = Resource(
                url=url,
                file_path=self._relative_path(dest),
                content_hash=self._hash_file(tmp),
                size=tmp.stat().st_size,
                mime_type=mime,
            )
            await self._publish_resource(_ResourcePublication(dest, tmp), url=url, previous=None, updated=record)
            return dest
        finally:
            tmp.unlink(missing_ok=True)

    async def resolve_source(self, url: str, client: WebClient) -> ResolvedSource | None:
        """处理入口的源解析: 内部 URL 定位既有 Resource, 外部仅接受 http(s), 其余返回 None."""
        internal = internal_url_hash(url)
        if internal is not None:
            found = await self.get_by_url_hash(internal)
            if found is None:
                return None
            return ResolvedSource(locator=found[0].url, path=found[1])

        if not url.startswith(("http://", "https://")):
            return None
        path = await self.acquire(url, client)
        if path is None:
            return None
        return ResolvedSource(locator=url, path=path)

    async def get_by_url(self, url: str) -> Resource | None:
        async with self._session() as session:
            result = await session.exec(select(Resource).where(Resource.url == url))
            return result.first()

    async def list_all(self) -> list[Resource]:
        async with self._session() as session:
            result = await session.exec(select(Resource))
            return list(result.all())

    async def get_by_url_hash(self, url_hash: str) -> tuple[Resource, Path] | None:
        """按 hash 定位资源; 文件名即 ``_url_hash(url)``, 无需在 DB 存 hash 列.

        形状不符的输入直接当作不存在: GLOB 的 ``*`` / ``?`` / ``[`` 与大小写都会让匹配越出该 hash 的
        分片, 命中别的资源的文件.
        """
        if _URL_HASH_RE.fullmatch(url_hash) is None:
            return None
        async with self._session() as session:
            # GLOB 区分大小写且前缀是字面量, 命中 ix_resources_file_path 的范围查找; LIKE 不区分大小写,
            # 普通 B-tree 索引用不上.
            pattern = f"{url_hash[:2]}/{url_hash}.*"
            result = await session.exec(select(Resource).where(col(Resource.file_path).op("GLOB")(pattern)))
            record = result.first()
            if record is None:
                return None
            full_path = self._base_dir / record.file_path
            if not full_path.exists():
                return None
            return record, full_path

    @staticmethod
    def url_hash(url: str) -> str:
        return _url_hash(url)

    async def acquire_derived(
        self,
        src_url: str,
        op: str,
        args: str,
        producer: Callable[[Path], Awaitable[bool]],
        *,
        ext: str = ".jpg",
    ) -> Resource | None:
        # 同 (src_url, op, args) 命中已有记录且磁盘仍是记录的那份字节则直出. producer 失败返回 None.
        locator = derived_locator(src_url, op, args)
        dest = self._compute_path(locator, ext=ext)
        async with self._serialized(locator):
            existing = await self.get_by_url(locator)
            if existing is not None and self._matches_record(self.full_path(existing), existing):
                return existing

            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f"{dest.stem}.{uuid4().hex}.part{dest.suffix}")
            try:
                ok = await producer(tmp)
                if not ok or not tmp.exists():
                    logger.warning("derived producer failed", src=src_url, op=op, args=args)
                    return None
                record = Resource(
                    url=locator,
                    file_path=self._relative_path(dest),
                    content_hash=self._hash_file(tmp),
                    size=tmp.stat().st_size,
                    mime_type=detect_media_type(tmp),
                    meta={"op": op, "src": src_url, "args": args},
                )
                return await self._publish_resource(
                    _ResourcePublication(dest, tmp), url=locator, previous=existing, updated=record
                )
            finally:
                tmp.unlink(missing_ok=True)

    async def upscale_in_place(
        self,
        resource: Resource,
        sr_args: dict,
        producer: Callable[[Path, Path], Awaitable[bool]],
    ) -> UpscaleOutcome:
        """``sr`` 标记的判据是该标记所指的那份字节仍在盘上; 磁盘已被换掉时按未超分处理, 重跑后重新
        记录 — 标记与内容因此不会永久不一致.
        """
        async with self._serialized(resource.url):
            # 调用方的 Resource 可能已过期, 标记与哈希按定位符锁内重读的记录判定.
            record = await self.get_by_url(resource.url)
            if record is None:
                return UpscaleOutcome.SKIPPED
            src = self.full_path(record)
            if not src.exists():
                logger.warning("upscale source missing", url=record.url, path=str(src))
                return UpscaleOutcome.SKIPPED

            # 临时文件按调用命名: 同一路径的并发超分不共用半截文件.
            tmp = src.with_name(f"{src.stem}.{uuid4().hex}.sr_tmp{src.suffix}")
            try:
                try:
                    if record.meta and "sr" in record.meta and self._matches_record(src, record):
                        return UpscaleOutcome.SKIPPED
                    ok = await producer(src, tmp)
                except Exception as exc:
                    logger.warning("upscale producer error", url=record.url, error=str(exc))
                    return UpscaleOutcome.FAILED
                if not ok or not tmp.exists():
                    logger.warning("upscale producer failed", url=record.url)
                    return UpscaleOutcome.FAILED
                updated = Resource(
                    url=record.url,
                    file_path=record.file_path,
                    content_hash=self._hash_file(tmp),
                    size=tmp.stat().st_size,
                    mime_type=detect_media_type(tmp),
                    meta={**(record.meta or {}), "sr": sr_args},
                )
                await self._publish_resource(
                    _ResourcePublication(src, tmp), url=record.url, previous=record, updated=updated
                )
                return UpscaleOutcome.UPSCALED
            except OSError as exc:
                logger.warning("upscale in place error", url=record.url, error=str(exc))
                return UpscaleOutcome.FAILED
            finally:
                tmp.unlink(missing_ok=True)

    async def acquire_first(self, urls: list[str], client: WebClient) -> AcquireResult:
        if not urls:
            return AcquireResult(success=False, failed=[])

        # 逐 URL 尝试, 成功即停.
        failed: list[str] = []
        for url in urls:
            path = await self.acquire(url, client)
            if path:
                return AcquireResult(success=True, path=path, used_url=url, failed=failed)
            failed.append(url)
            logger.debug("download source failed, trying next", url=url)

        logger.warning("all download sources exhausted", urls_tried=len(urls))
        return AcquireResult(success=False, path=None, used_url=None, failed=failed)

    async def acquire_extrafanart(
        self,
        urls_by_site: dict[str, list[str]],
        priority: list[str],
        client: WebClient,
    ) -> list[Path]:
        for site in priority:
            if site not in urls_by_site:
                continue
            gate = asyncio.Semaphore(EXTRAFANART_CONCURRENCY)
            results = await asyncio.gather(*[self._gated_acquire(gate, u, client) for u in urls_by_site[site]])
            paths = [p for p in results if p is not None]
            if paths:
                return paths
        return []

    async def _gated_acquire(self, gate: asyncio.Semaphore, url: str, client: WebClient) -> Path | None:
        async with gate:
            return await self.acquire(url, client)

    async def invalidate(self, url: str) -> None:
        async with self._serialized(url):
            record = await self.get_by_url(url)
            if record is None:
                return
            await self._publish_resource(
                _ResourcePublication(self.full_path(record)), url=url, previous=record, updated=None
            )

    async def purge_unreferenced(self, live_urls: set[str], live_hashes: set[str]) -> int:
        # 存活: url 在 live_urls, 或 url_hash 在 live_hashes (内部相对 URL /api/resources/{hash}).
        removed = 0
        for resource in await self.list_all():
            if resource.url in live_urls or _url_hash(resource.url) in live_hashes:
                continue
            await self.invalidate(resource.url)
            removed += 1
        return removed

    @staticmethod
    def _hash_file(path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return h.hexdigest()

    def _matches_record(self, path: Path, record: Resource) -> bool:
        """路径上的字节是否仍是 ``record`` 记的那份."""
        if record.content_hash is None or record.size is None or not path.exists():
            return False
        if path.stat().st_size != record.size:
            return False
        return self._hash_file(path) == record.content_hash
