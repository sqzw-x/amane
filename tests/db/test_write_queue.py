import asyncio
from hashlib import sha256
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event
from sqlmodel.ext.asyncio.session import AsyncSession

from amane.db.models import Resource, TaskStatus, TaskType
from amane.db.repository import Repository
from amane.handlers.file import commit_organized_media_file
from amane.media import ResourceStore
from tests.helpers import LOAD_TOLERANT_TIMEOUT

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine
    from sqlalchemy.pool import ConnectionPoolEntry, PoolProxiedConnection


class ObservedWriteLock(asyncio.Lock):
    def __init__(self) -> None:
        super().__init__()
        self.queued: asyncio.Queue[asyncio.Task[object]] = asyncio.Queue()

    async def acquire(self) -> bool:
        task = asyncio.current_task()
        if self.locked() and task is not None:
            self.queued.put_nowait(task)
        return await super().acquire()


@pytest.mark.asyncio
async def test_resource_registration_and_organize_queue_before_checkout(
    resource_engine: AsyncEngine, tmp_path: Path
) -> None:
    lock = ObservedWriteLock()
    repo = Repository(resource_engine, write_lock=lock)
    store = ResourceStore(resource_engine, tmp_path / "resources", write_lock=lock)
    library = await repo.create_library(name="test", path=str(tmp_path))
    assert library.id is not None
    source = tmp_path / "MIDV-001.mp4"
    target = tmp_path / "organized" / source.name
    media = await repo.create_media_file(library.id, path=str(source))
    assert media.id is not None

    url = "https://images.example.invalid/poster.jpg"
    client = AsyncMock()
    client.resolve_final_url.side_effect = lambda candidate, **_kwargs: candidate
    downloading = asyncio.Event()

    async def download(_url: str, path: Path, **_kwargs: object) -> bool:
        path.write_bytes(b"jpeg-bytes")
        downloading.set()
        return True

    client.download.side_effect = download
    cached_url = "https://images.example.invalid/cached.jpg"
    cached = await store.acquire(cached_url, client)
    assert cached is not None
    downloading.clear()
    unexpected = asyncio.Event()
    checked_out = 0

    def checkout(_dbapi_connection: object, _entry: ConnectionPoolEntry, _proxy: PoolProxiedConnection) -> None:
        nonlocal checked_out
        checked_out += 1
        task = asyncio.current_task()
        if lock.locked() and task is not None and task.get_name() == "resource" and downloading.is_set():
            unexpected.set()

    def checkin(_dbapi_connection: object, _entry: ConnectionPoolEntry) -> None:
        nonlocal checked_out
        checked_out -= 1

    event.listen(resource_engine.sync_engine, "checkout", checkout)
    event.listen(resource_engine.sync_engine, "checkin", checkin)
    try:
        async with (
            asyncio.timeout(LOAD_TOLERANT_TIMEOUT),
            asyncio.TaskGroup() as tasks,
            lock,
            resource_engine.begin() as holder,
        ):
            await holder.exec_driver_sql("BEGIN IMMEDIATE")
            acquire = tasks.create_task(store.acquire(url, client), name="resource")
            organize = tasks.create_task(commit_organized_media_file(repo, media, target, tmp_path))
            for _ in range(2):
                queued = tasks.create_task(lock.queued.get())
                checked_out_early = tasks.create_task(unexpected.wait())
                try:
                    await asyncio.wait(
                        (queued, checked_out_early, acquire, organize), return_when=asyncio.FIRST_COMPLETED
                    )
                    assert not unexpected.is_set(), "资源登记在取得写入锁之前借出了连接"
                    assert queued.done(), "写入完成前未进入共享队列"
                    assert queued.result() in (acquire, organize)
                finally:
                    queued.cancel()
                    checked_out_early.cancel()
            assert await repo.get_library(library.id) is not None
            assert await store.resolve(cached_url) == cached
            assert checked_out == 1
        assert acquire.result() is not None
        assert await store.get_by_url(url) is not None
        stored = await repo.get_media_file(media.id)
        assert stored is not None and stored.path == str(target)
        assert checked_out == 0
    finally:
        event.remove(resource_engine.sync_engine, "checkout", checkout)
        event.remove(resource_engine.sync_engine, "checkin", checkin)


@pytest.mark.asyncio
async def test_cancelling_write_rolls_back_followups_and_releases_queue(
    repo: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = await repo.create_task(TaskType.REFRESH, {})
    assert parent.id is not None
    assert await repo.claim_next_task() is not None
    followups: list[tuple[str, TaskType, dict[str, object], int]] = [
        ("scrape", TaskType.SCRAPE, {"number": "MIDV-001"}, 0)
    ]
    before_commit = asyncio.Event()

    async def pause_commit(session: AsyncSession) -> None:
        await session.flush()
        before_commit.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", pause_commit)
        async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT), asyncio.TaskGroup() as tasks:
            writing = tasks.create_task(repo.complete_task_with_followups(parent.id, {}, followups))
            await before_commit.wait()
            writing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await writing

    async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT):
        current = await repo.get_task(parent.id)
        assert current is not None and current.status is TaskStatus.RUNNING
        assert await repo.list_children(parent.id) == []
        children = await repo.complete_task_with_followups(parent.id, {}, followups)
        assert len(children) == 1
        assert await repo.list_children(parent.id) == [(children[0], "scrape")]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["download", "derived", "upscale", "invalidate"])
async def test_cancelling_queued_resource_write_keeps_visible_state(
    resource_engine: AsyncEngine, tmp_path: Path, operation: str
) -> None:
    lock = ObservedWriteLock()
    store = ResourceStore(resource_engine, tmp_path / "resources", write_lock=lock)
    url = "https://images.example.invalid/queued.jpg"
    original = b"original"
    visible = original

    async def seed(path: Path) -> bool:
        path.write_bytes(original)
        return True

    async def replace(path: Path) -> bool:
        path.write_bytes(b"replacement")
        return True

    async def upscale(_src: Path, dst: Path) -> bool:
        return await replace(dst)

    record = None
    if operation == "download":
        dest = store._compute_path(url)
    else:
        record = await store.acquire_derived(url, "crop", "1", seed)
        assert record is not None
        dest = store.full_path(record)
        if operation == "derived":
            # 已有记录但文件被外部替换, 派生资源需要重新生成.
            visible = b"locally changed"
            dest.write_bytes(visible)
        url = record.url

    client = AsyncMock()
    client.resolve_final_url.return_value = url

    async def download(_url: str, path: Path, **_kwargs: object) -> bool:
        return await replace(path)

    client.download.side_effect = download

    async def change() -> None:
        if operation == "download":
            await store.acquire(url, client)
        elif operation == "derived":
            await store.acquire_derived("https://images.example.invalid/queued.jpg", "crop", "1", replace)
        elif operation == "upscale":
            assert record is not None
            await store.upscale_in_place(record, {"scale": 2}, upscale)
        else:
            await store.invalidate(url)

    async def assert_snapshot() -> None:
        found = await store.get_by_url(url)
        if record is None:
            assert found is None and not dest.exists()
        else:
            assert found is not None and found.content_hash == sha256(original).hexdigest()
            assert dest.read_bytes() == visible

    async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT), asyncio.TaskGroup() as tasks, lock:
        updating = tasks.create_task(change())
        assert await lock.queued.get() is updating
        await assert_snapshot()
        updating.cancel()
        with pytest.raises(asyncio.CancelledError):
            await updating

    await assert_snapshot()
    assert set(dest.parent.iterdir()) == ({dest} if record is not None else set())
    async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT):
        await change()
    found = await store.get_by_url(url)
    if operation == "invalidate":
        assert found is None and not dest.exists()
    else:
        assert found is not None and found.content_hash == sha256(dest.read_bytes()).hexdigest()
        assert dest.read_bytes() == b"replacement"


@pytest.mark.asyncio
async def test_resource_publication_waiting_for_sqlite_keeps_old_file(
    resource_engine: AsyncEngine, tmp_path: Path
) -> None:
    store = ResourceStore(resource_engine, tmp_path / "resources")
    record = await _seed_publication_resource(store)
    target = store.full_path(record)
    waiting = asyncio.Event()

    def observe_begin(
        _connection: object, _cursor: object, statement: str, _params: object, _ctx: object, _many: bool
    ) -> None:
        if statement == "BEGIN IMMEDIATE":
            waiting.set()

    try:
        async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT), asyncio.TaskGroup() as tasks:
            async with resource_engine.begin() as holder:
                await holder.exec_driver_sql("BEGIN IMMEDIATE")
                event.listen(resource_engine.sync_engine, "before_cursor_execute", observe_begin)
                updating = tasks.create_task(store.upscale_in_place(record, {"scale": 2}, _replace_resource))
                await waiting.wait()
                found = await store.get_by_url(record.url)
                assert found is not None and found.content_hash == record.content_hash
                assert target.read_bytes() == b"original"
                updating.cancel()
            with pytest.raises(asyncio.CancelledError):
                await updating
    finally:
        if event.contains(resource_engine.sync_engine, "before_cursor_execute", observe_begin):
            event.remove(resource_engine.sync_engine, "before_cursor_execute", observe_begin)

    assert target.read_bytes() == b"original"
    assert set(target.parent.iterdir()) == {target}
    await store.upscale_in_place(record, {"scale": 2}, _replace_resource)
    assert target.read_bytes() == b"replacement"


async def _seed_publication_resource(store: ResourceStore) -> Resource:
    async def seed(path: Path) -> bool:
        path.write_bytes(b"original")
        return True

    record = await store.acquire_derived("https://images.example.invalid/recovery.jpg", "crop", "1", seed)
    assert record is not None
    return record


async def _replace_resource(_src: Path, dst: Path) -> bool:
    dst.write_bytes(b"replacement")
    return True


@pytest.mark.asyncio
async def test_upscale_accepts_legacy_null_resource_metadata(resource_engine: AsyncEngine, tmp_path: Path) -> None:
    store = ResourceStore(resource_engine, tmp_path / "resources")
    record = await _seed_publication_resource(store)
    async with resource_engine.begin() as conn:
        await conn.exec_driver_sql("UPDATE resources SET meta = NULL WHERE url = ?", (record.url,))

    await store.upscale_in_place(record, {"scale": 2}, _replace_resource)

    found = await store.get_by_url(record.url)
    assert found is not None and found.meta == {"sr": {"scale": 2}}
    assert found.content_hash == sha256(b"replacement").hexdigest()
    assert store.full_path(found).read_bytes() == b"replacement"


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [False, True], ids=["rollback", "already-committed"])
async def test_resource_publication_recovers_according_to_commit_result(
    resource_engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, committed: bool
) -> None:
    store = ResourceStore(resource_engine, tmp_path / "resources")
    record = await _seed_publication_resource(store)
    target = store.full_path(record)
    commit = AsyncSession.commit

    def fail(_session: object) -> None:
        raise RuntimeError("injected commit failure")

    async def inject_failure(session: AsyncSession) -> None:
        assert target.read_bytes() == b"replacement"
        phase = "after_commit" if committed else "before_commit"
        event.listen(session.sync_session, phase, fail, once=True)
        await commit(session)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", inject_failure)
        with pytest.raises(RuntimeError, match="injected commit failure"):
            await store.upscale_in_place(record, {"scale": 2}, _replace_resource)

    assert target.read_bytes() == (b"replacement" if committed else b"original")
    found = await store.get_by_url(record.url)
    assert found is not None and found.content_hash == sha256(target.read_bytes()).hexdigest()
    assert set(target.parent.iterdir()) == {target}
    async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT):
        await store.invalidate(record.url)
        assert await store.get_by_url(record.url) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("commit_fails", [False, True], ids=["commit", "rollback"])
async def test_repeated_cancellation_waits_for_published_resource_to_finish(
    resource_engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commit_fails: bool
) -> None:
    lock = ObservedWriteLock()
    store = ResourceStore(resource_engine, tmp_path / "resources", write_lock=lock)
    record = await _seed_publication_resource(store)
    repo = Repository(resource_engine, write_lock=lock)
    target = store.full_path(record)
    commit = AsyncSession.commit
    ready, release = asyncio.Event(), asyncio.Event()

    async def pause_commit(session: AsyncSession) -> None:
        if not ready.is_set():
            assert target.read_bytes() == b"replacement"
            ready.set()
            await release.wait()
            if commit_fails:
                raise RuntimeError("injected failure after cancellation")
        await commit(session)

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", pause_commit)
        async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT), asyncio.TaskGroup() as tasks:
            try:
                publishing = tasks.create_task(store.upscale_in_place(record, {"scale": 2}, _replace_resource))
                await ready.wait()
                publishing.cancel()

                async def next_writer() -> None:
                    await repo.create_library(name="next writer", path=str(tmp_path))

                next_write = tasks.create_task(next_writer())
                assert await lock.queued.get() is next_write
                assert not publishing.done()
                publishing.cancel()
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError) as cancelled:
                await publishing
            if commit_fails:
                assert isinstance(cancelled.value.__cause__, RuntimeError)
                assert str(cancelled.value.__cause__) == "injected failure after cancellation"

    found = await store.get_by_url(record.url)
    expected = b"original" if commit_fails else b"replacement"
    assert target.read_bytes() == expected
    assert found is not None and found.content_hash == sha256(expected).hexdigest()
    assert [library.name for library in await repo.list_libraries()] == ["next writer"]
    assert set(target.parent.iterdir()) == {target}
