import asyncio
from hashlib import sha256
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event
from sqlalchemy.pool import QueuePool
from sqlmodel.ext.asyncio.session import AsyncSession

from amane.db.models import TaskStatus, TaskType
from amane.db.repository import Repository
from amane.handlers.file import commit_organized_media_file
from amane.media import ResourceStore, UpscaleOutcome
from amane.media import resource_store as resource_store_module
from tests.helpers import LOAD_TOLERANT_TIMEOUT

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine

    from amane.db.models import Resource


_URL = "https://images.example.invalid/queued.jpg"
_OLD = b"original"
_NEW = b"replacement"


class ObservedWriteLock(asyncio.Lock):
    def __init__(self) -> None:
        super().__init__()
        self.queued: asyncio.Queue[asyncio.Task[object]] = asyncio.Queue()

    async def acquire(self) -> bool:
        task = asyncio.current_task()
        if self.locked() and task is not None:
            self.queued.put_nowait(task)
        return await super().acquire()

    async def expect_waiter(self, *writers: asyncio.Task[object]) -> None:
        waiting = asyncio.create_task(self.queued.get())
        try:
            await asyncio.wait((waiting, *writers), return_when=asyncio.FIRST_COMPLETED)
            assert waiting.done() and waiting.result() in writers, "写入未进入共享队列"
        finally:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)


async def _write_original(path: Path) -> bool:
    path.write_bytes(_OLD)
    return True


async def _write_replacement(path: Path) -> bool:
    path.write_bytes(_NEW)
    return True


async def _replace_resource(_src: Path, dst: Path) -> bool:
    return await _write_replacement(dst)


async def _seed_publication_resource(store: ResourceStore) -> Resource:
    record = await store.acquire_derived(_URL, "crop", "1", _write_original)
    assert record is not None
    return record


def _download_client() -> AsyncMock:
    async def download(_url: str, path: Path, **_kwargs: object) -> bool:
        return await _write_replacement(path)

    client = AsyncMock()
    client.resolve_final_url.side_effect = lambda url, **_kwargs: url
    client.download.side_effect = download
    return client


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
    cached = await _seed_publication_resource(store)
    pool = resource_engine.pool
    assert isinstance(pool, QueuePool)

    async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT), asyncio.TaskGroup() as tasks, lock:
        acquiring = tasks.create_task(store.acquire(_URL, _download_client()))
        organizing = tasks.create_task(commit_organized_media_file(repo, media, target, tmp_path))
        await lock.expect_waiter(acquiring, organizing)
        await lock.expect_waiter(acquiring, organizing)
        assert await repo.get_library(library.id) is not None
        assert await store.resolve(cached.url) == store.full_path(cached)
        assert pool.checkedout() == 0

    assert acquiring.result() is not None and await store.get_by_url(_URL) is not None
    stored = await repo.get_media_file(media.id)
    assert stored is not None and stored.path == str(target)
    assert pool.checkedout() == 0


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
    record = None if operation == "download" else await _seed_publication_resource(store)
    url = record.url if record is not None else _URL
    target = store.full_path(record) if record is not None else store._compute_path(url)
    visible = _OLD if record is not None else None
    if operation == "derived":
        # 字节与旧记录不符, 触发派生资源重建.
        visible = b"locally changed"
        target.write_bytes(visible)

    async def change() -> None:
        if operation == "download":
            await store.acquire(url, _download_client())
        elif operation == "derived":
            await store.acquire_derived(_URL, "crop", "1", _write_replacement)
        elif operation == "upscale":
            assert record is not None
            await store.upscale_in_place(record, {"scale": 2}, _replace_resource)
        else:
            await store.invalidate(url)

    async def assert_snapshot() -> None:
        found = await store.get_by_url(url)
        if visible is None:
            assert found is None and not target.exists()
        else:
            assert found is not None and found.content_hash == sha256(_OLD).hexdigest()
            assert target.read_bytes() == visible

    async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT), asyncio.TaskGroup() as tasks, lock:
        updating = tasks.create_task(change())
        await lock.expect_waiter(updating)
        await assert_snapshot()
        updating.cancel()
        with pytest.raises(asyncio.CancelledError):
            await updating

    await assert_snapshot()
    assert set(target.parent.iterdir()) == ({target} if record is not None else set())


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("commit_error", "cancel"),
    [
        pytest.param("after_commit", False, id="已提交后抛错"),
        pytest.param(None, True, id="提交成功并取消"),
        pytest.param("before_commit", True, id="提交失败并取消"),
    ],
)
async def test_resource_publication_finishes_before_returning(
    resource_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    commit_error: str | None,
    cancel: bool,
) -> None:
    lock = ObservedWriteLock()
    store = ResourceStore(resource_engine, tmp_path / "resources", write_lock=lock)
    repo = Repository(resource_engine, write_lock=lock)
    record = await _seed_publication_resource(store)
    target = store.full_path(record)
    commit = AsyncSession.commit
    ready, release = asyncio.Event(), asyncio.Event()
    failure = RuntimeError("injected commit failure")

    def fail(_session: object) -> None:
        raise failure

    async def pause_commit(session: AsyncSession) -> None:
        if not ready.is_set():
            assert target.read_bytes() == _NEW
            ready.set()
            await release.wait()
            if commit_error is not None:
                event.listen(session.sync_session, commit_error, fail, once=True)
        await commit(session)

    async def publish() -> RuntimeError | None:
        try:
            await store.upscale_in_place(record, {"scale": 2}, _replace_resource)
        except RuntimeError as exc:
            return exc
        return None

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", pause_commit)
        async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT), asyncio.TaskGroup() as tasks:
            try:
                publishing = tasks.create_task(publish())
                await ready.wait()
                if cancel:
                    publishing.cancel()
                    next_write = tasks.create_task(repo.create_library(name="test", path=str(tmp_path)))
                    await lock.expect_waiter(next_write)
                    assert not publishing.done()
                    publishing.cancel()
            finally:
                release.set()
            if cancel:
                with pytest.raises(asyncio.CancelledError) as cancelled:
                    await publishing
                assert cancelled.value.__cause__ is (failure if commit_error else None)
            else:
                assert await publishing is failure

    expected = _OLD if commit_error == "before_commit" else _NEW
    assert target.read_bytes() == expected
    found = await store.get_by_url(record.url)
    assert found is not None and found.content_hash == sha256(expected).hexdigest()
    assert set(target.parent.iterdir()) == {target}


@pytest.mark.asyncio
async def test_rollback_holds_sqlite_lock_against_other_store_publication(
    resource_engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = ResourceStore(resource_engine, tmp_path / "resources", write_lock=asyncio.Lock())
    second = ResourceStore(resource_engine, tmp_path / "resources", write_lock=asyncio.Lock())
    record = await _seed_publication_resource(first)
    target = first.full_path(record)
    commit = AsyncSession.commit
    lock_sqlite = resource_store_module.acquire_write_lock
    recovery_locked, competing_waiting, release_recovery = asyncio.Event(), asyncio.Event(), asyncio.Event()
    lock_calls = 0

    async def commit_fails_once(session: AsyncSession) -> None:
        nonlocal commit_fails_once_called
        if not commit_fails_once_called:
            commit_fails_once_called = True
            raise RuntimeError("rollback first publication")
        await commit(session)

    commit_fails_once_called = False

    async def observe_sqlite_lock(session: AsyncSession) -> None:
        nonlocal lock_calls
        lock_calls += 1
        call = lock_calls
        if call == 3:
            competing_waiting.set()
        await lock_sqlite(session)
        if call == 2:
            recovery_locked.set()
            await release_recovery.wait()

    async def publish_first() -> RuntimeError | None:
        try:
            await first.upscale_in_place(record, {"scale": 2}, _replace_resource)
        except RuntimeError as exc:
            return exc
        return None

    async def replace_second(_src: Path, dst: Path) -> bool:
        dst.write_bytes(b"second publication")
        return True

    try:
        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", commit_fails_once)
            patch.setattr("amane.media.resource_store.acquire_write_lock", observe_sqlite_lock)
            async with asyncio.timeout(LOAD_TOLERANT_TIMEOUT), asyncio.TaskGroup() as tasks:
                failed = tasks.create_task(publish_first())
                await recovery_locked.wait()
                competing = tasks.create_task(second.upscale_in_place(record, {"scale": 3}, replace_second))
                await competing_waiting.wait()
                assert not competing.done()
                release_recovery.set()
                assert await failed is not None
                assert await competing is UpscaleOutcome.UPSCALED
    finally:
        release_recovery.set()

    updated = await second.get_by_url(record.url)
    assert updated is not None
    assert target.read_bytes() == b"second publication"
    assert updated.content_hash == sha256(target.read_bytes()).hexdigest()
    assert set(target.parent.iterdir()) == {target}
