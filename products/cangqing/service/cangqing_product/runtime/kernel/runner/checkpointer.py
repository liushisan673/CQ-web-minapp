"""checkpointer 装配（§3.1：checkpointer 落 postgres，降级环境走 SQLite）。

后端选择（与 storage.Database 同轴，CQ_DB_URL 决定）：
- postgresql + langgraph-checkpoint-postgres 可用 → ``AsyncPostgresSaver``
  （目标态；本沙箱无 PG，路径待真实环境验证）；
- sqlite（降级）→ ``AsyncSqliteSaver``（langgraph-checkpoint-sqlite，
  表落在独立的 checkpoints 库文件 ``<data>/<stem>-checkpoints.db``：
  checkpoints / writes）；
- 依赖缺失 → ``InMemorySaver``（最后兜底，进程重启即失，自测留痕仍真实）。

统一为异步形态（目标态 AsyncPostgresSaver；服务层 FastAPI 异步同构）。
"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.storage.db import Database


class CheckpointerUnavailable(Exception):
    """请求持久 checkpointer 但环境不可用且未允许内存兜底。"""


def sqlite_checkpoints_path(db: Database) -> str:
    """SQLite 降级态下 checkpointer 的独立库文件路径（与业务库同目录）。

    独立文件原因（任务 4 修复，已实测复现）：AsyncSqliteSaver 的
    aiosqlite 连接与 storage.Database 的同步连接并发写**同一个**库文件时，
    会对 write 锁形成长时间互等（WAL + busy_timeout 亦未可靠解除，
    表现为 runner e2e 随机 ``database is locked`` / 挂起，任务 3 遗留）。
    拆成独立文件后两条连接各写各的文件，零竞争、确定性通过。
    PG 目标态不受影响（单库 MVCC）。
    """
    from pathlib import Path

    from cangqing_product.runtime.storage.db import sqlite_path_from_url

    p = Path(sqlite_path_from_url(db.url))
    return str(p.with_name(p.stem + "-checkpoints.db"))


async def make_checkpointer(
    db: Database, allow_memory_fallback: bool = True
) -> Any:
    """按 DB 后端装配 langgraph 异步 checkpointer（含 setup 建表）。

    :param db: 统一数据库入口（backend 决定实现）。
    :param allow_memory_fallback: 依赖不可用时是否允许内存兜底
        （生产 PG 环境建议 False 以暴露装配问题）。
    """
    if db.backend == "postgresql":
        saver = await _postgres_saver(db)
        if saver is not None:
            await saver.setup()
            return saver
    elif db.backend == "sqlite":
        saver = await _sqlite_saver(db)
        if saver is not None:
            await saver.setup()
            return saver
    if not allow_memory_fallback:
        raise CheckpointerUnavailable(
            f"backend={db.backend} 的持久 checkpointer 不可用且未允许内存兜底"
        )
    from langgraph.checkpoint.memory import InMemorySaver

    return InMemorySaver()


async def _sqlite_saver(db: Database) -> Any | None:
    """SQLite checkpointer（降级态；独立库文件，与业务库物理隔离）。

    单连接独占该文件（checkpoints / writes 两表由 saver.setup() 建），
    不再与业务库产生跨连接写竞争；WAL + busy_timeout 保留为防御性设置。
    """
    try:
        import aiosqlite
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
    except ImportError:
        return None
    path = sqlite_checkpoints_path(db)
    conn = await aiosqlite.connect(path, timeout=30.0)
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA busy_timeout=30000")
    saver = AsyncSqliteSaver(conn)
    saver._owns_conn = True  # noqa: SLF001 - 关闭职责归 saver 生命周期
    return saver


async def _postgres_saver(db: Database) -> Any | None:  # pragma: no cover - docs/10 真实 PG 验证
    """PG checkpointer（目标态；docs/10 真实 PG 环境验证）。

    langgraph AsyncPostgresSaver 要求 autocommit + prepare_threshold=0
    （官方 from_conn_string 同款参数），并使用 dict row factory。
    """
    try:
        import psycopg
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg.rows import dict_row
    except ImportError:
        return None
    conn = await psycopg.AsyncConnection.connect(
        db.url,
        autocommit=True,
        prepare_threshold=0,
        row_factory=dict_row,
    )
    saver = AsyncPostgresSaver(conn)
    saver._owns_conn = True  # noqa: SLF001
    return saver


def checkpointer_backend_name(saver: Any) -> str:
    """留痕/健康检查用：checkpointer 实现标识。"""
    name = type(saver).__name__
    if "Postgres" in name:
        return "postgres"
    if "Sqlite" in name:
        return "sqlite"
    return "memory"
