import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from .profiling import DbLogPolicy, install_profiling
from .sqlite_migrate import upgrade_sqlite_database

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

logger = structlog.get_logger()

# 写锁等待上限. 驱动默认 5s, 并发 worker 与 API 同进程写单库、机械盘持锁时间长时不足.
BUSY_TIMEOUT_MS = 30_000

# 启动期统计不为写锁等待连接默认的上限: 上一个实例退出时可能仍持有写锁.
STATS_BUSY_TIMEOUT_MS = 1_000

# 分析的采样上限: 启动期只做有界分析, 统计里的每键平均行数取采样值.
# 与 SQLite 自身 optimize 的默认 (SQLITE_DEFAULT_OPTIMIZE_LIMIT) 一致.
STATS_ANALYSIS_LIMIT = 2_000


async def _refresh_planner_stats(engine: AsyncEngine) -> None:
    """补齐 ``sqlite_stat1``: 从未 ANALYZE 过, 规划器对等值谓词一律估 10 行, 会选错索引."""
    started = time.perf_counter()
    error: str | None = None
    try:
        async with engine.connect() as conn:
            await conn.exec_driver_sql(f"PRAGMA busy_timeout={STATS_BUSY_TIMEOUT_MS}")
            try:
                # 不用 PRAGMA optimize: 它依据 btree 路径的粗略行数估计判断是否重新分析, 阈值边缘
                # 的结论跨平台不一致; 带采样上限的 ANALYZE 行为确定, 代价只与采样上限和索引数有关.
                await conn.exec_driver_sql(f"PRAGMA analysis_limit={STATS_ANALYSIS_LIMIT}")
                await conn.exec_driver_sql("ANALYZE")
                await conn.commit()
            finally:
                # 连接会还回池: 等待上限与采样上限都不留给业务连接.
                await conn.exec_driver_sql(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
                await conn.exec_driver_sql("PRAGMA analysis_limit=0")
    except Exception as e:
        # 统计只影响计划选择, 不阻断启动.
        error = str(e)
    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    if error is None:
        logger.info("planner stats refreshed", elapsed_ms=elapsed_ms)
    else:
        logger.warning("planner stats refresh failed", elapsed_ms=elapsed_ms, error=error)


async def create_async_engine_from_path(db_path: Path | str, *, policy: DbLogPolicy | None = None) -> AsyncEngine:
    """先 ``upgrade_sqlite_database``, 再开业务引擎. 事务性 DDL 仅用于迁移连接.

    ``policy`` 给出时注册慢路径日志.
    """
    path = Path(db_path)
    try:
        upgrade_sqlite_database(path)
    except Exception as e:
        raise RuntimeError(f"Database migration failed: {e}") from e

    url = f"sqlite+aiosqlite:///{path}"
    engine = create_async_engine(url, echo=False)

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, connection_record):
        # 这些设置都是连接级的: 每个新连接都必须重设, 漏设即退回驱动默认.
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        # WAL 下掉电最多丢最近若干已提交事务且不损坏库, 换来提交不再逐笔 fsync.
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    # 统计刷新早于业务慢路径日志: 它是库级维护, 不进入慢语句统计.
    await _refresh_planner_stats(engine)

    if policy is not None:
        install_profiling(engine, policy)

    logger.info("database ready", path=str(path))
    return engine


@asynccontextmanager
async def get_session(engine: AsyncEngine) -> AsyncGenerator[AsyncSession]:
    """``expire_on_commit=False``, 提交后仍可读取实例属性."""
    async with AsyncSession(engine, expire_on_commit=False) as session:
        yield session
