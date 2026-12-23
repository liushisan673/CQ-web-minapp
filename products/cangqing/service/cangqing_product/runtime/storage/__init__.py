# cangqing_product.runtime.storage — 数据存储兼容层（M1 骨架与部署底座）
#
# 设计依据：设计文档 §7（数据库核心表，三档终态、一档即建）、§1.1（postgres/qdrant）。
#
# 职责：
# - 统一数据库入口：优先 PostgreSQL（CQ_DB_URL=postgres://...），环境不可用时降级
#   SQLite（CQ_DB_URL=sqlite:///...，默认）。上层接口不感知后端差异（M1 任务要求 4）。
# - migration 执行：PG 走 deploy/migrations/001_init.sql；
#   SQLite 走 deploy/migrations/sqlite/001_init.sql（audit_event 分区降级为单表+索引，
#   偏差已记录 docs/03-M1开发记录.md）。
# - 健康检查：Database.healthy() 供各组件 /healthz 使用。
#
# schema 与档位无关（§1.2）：所有表一次建齐，license 软开关不删表。

from cangqing_product.runtime.storage.db import Database, default_db_url, get_database
from cangqing_product.runtime.storage.vector import VectorStore, get_vector_store, InMemoryVectorStore

__all__ = [
    "Database",
    "default_db_url",
    "get_database",
    "VectorStore",
    "get_vector_store",
    "InMemoryVectorStore",
]
