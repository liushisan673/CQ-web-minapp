"""数据库统一入口：PG 优先 / SQLite 降级兼容层。

M1 部署底座（任务 4 降级要求）：
- PostgreSQL 可用时（CQ_DB_URL=postgresql://...，psycopg 已安装）：执行
  deploy/migrations/001_init.sql，audit_event 按月 RANGE 分区 + append-only 触发器。
- PostgreSQL 不可用时：SQLite（stdlib，无新依赖）执行
  deploy/migrations/sqlite/001_init.sql；audit_event 分区降级为单表 + ts 索引
  （偏差记录于 docs/03-M1开发记录.md，恢复路径：换 CQ_DB_URL 重跑 init）。

上层接口不变：所有消费方只 import 本模块，不直接触碰 sqlite3/psycopg。
"""

from __future__ import annotations

import atexit
import hashlib
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from cangqing_product.runtime.storage.paths import migrations_dir

#: 延迟导入观测指标模块：observability 包会间接 import 本模块，顶层导入会形成循环依赖
_METRICS_MOD: Any | None = None


def _metrics_module() -> Any:
    global _METRICS_MOD
    if _METRICS_MOD is None:
        from cangqing_product.runtime.observability import metrics

        _METRICS_MOD = metrics
    return _METRICS_MOD


def _record_db_operation(kind: str, duration_ms: float) -> None:
    _metrics_module().record_db_operation(kind, duration_ms)


def _record_db_transaction() -> None:
    _metrics_module().record_db_transaction()


def _record_db_duration(duration_ms: float) -> None:
    _metrics_module().record_db_duration(duration_ms)

#: 迁移版本（与 deploy/migrations 文件名前缀对应）
CURRENT_VERSION = "096"

_DEFAULT_DATA_DIR = Path(os.environ.get("CQ_DATA_DIR", "data"))

#: §7 表清单（三档终态，一档即建；schema 与档位无关）
TABLES = [
    "employee",
    "session",
    "audit_event",
    "permission_acl",
    "memory_official",
    "memory_learned",
    "memory_user",
    "channel_config",
    "connector_config",
    "entity_ref",
    "entity_link",
    "license_record",
    "pack_instance",
    "llm_provider",
    "knowledge_document",
    "knowledge_chunk",
    "knowledge_folder",
    "knowledge_scene",
    "knowledge_base",
    "knowledge_scene_document",
    "knowledge_document_version",
    "knowledge_scene_chunk",
    "knowledge_scene_agent_binding",
    "knowledge_ingest_run",
    "knowledge_index_outbox",
    "knowledge_config_version",
    "knowledge_asset",
    "knowledge_asset_relation",
    "knowledge_asset_review",
    "knowledge_asset_source",
    "knowledge_directory",
    "knowledge_directory_asset",
    "knowledge_standard",
    "knowledge_document_chapter",
    "knowledge_quality_run",
    "knowledge_quality_issue",
    "knowledge_image_asset",
    "knowledge_exam_paper",
    "knowledge_exam_question",
    "kg_entity",
    "kg_relation",
    "kg_evidence",
    "knowledge_asset_call_log",
    "mcp_connector",
    "project",
    "project_file",
    "project_file_version",
    "project_member",
    "session_message",
    "team_run",
    "team_task",
    "team_handoff",
    "project_team",
    "system_setting",
    "skill",
    "skill_revision",
    "skill_test_run",
    "skill_run_log",
    "skill_dependency",
    "skill_user_override",
    "skill_market",
    "skill_generation",
    "schedule",
    "schedule_run",
    "scheduler_lease",
    "knowledge_vector",
    "knowledge_reindex_state",
    "app_user",
    "channel_identity",
    "channel_account",
    "channel_account_member",
    "channel_account_grant",
    "channel_outbox",
    "core_run",
    "core_run_event",
    "core_idempotency",
    "core_run_lease",
    "auth_user",
    "auth_login_attempt",
    "auth_session",
    "auth_account_lock",
    "tenant",
    "department",
    "auth_identity",
    "user_department",
    "role",
    "permission",
    "role_permission",
    "user_role",
    "channel_department_binding",
    "channel_external_department",
    "channel_weixin_state",
    "channel_weixin_quote",
    "external_skill",
    "human_review",
    "human_review_item",
    "run_trace",
    "run_span",
    "eval_dataset",
    "eval_case",
    "eval_run",
    "eval_result",
    "artifact_change_set",
    "artifact_file_change",
    "artifact_review",
    "project_revision",
    "project_revision_item",
    "artifact_apply_log",
    "project_lock",
    "project_lock_lease",
    "api_idempotency",
    "artifact_version_tag",
    "consumer_profile",
    "phone_otp",
    "wechat_bind",
    "ops_role",
    "ops_account",
    "ops_session",
    "ops_login_attempt",
    "ops_reauth_token",
    "ops_audit_log",
    "agent_version",
    "agent_snapshot_content",
    "agent_execution_snapshot",
    "agent_run_binding",
    "cleanup_job",
    "cleanup_job_step",
    "recycle_entry",
    "auth_verification",
    "privacy_document",
    "privacy_consent_record",
    "user_device",
    "user_activity_event",
    "background_job",
    "background_job_event",
    "ops_end_config",
    "ops_end_config_version",
    "ops_agent_profile",
    "ops_announcement",
    "notification_batch",
    "notification",
    "notification_delivery",
    "notification_read_state",
    "notification_preference",
    "billing_account",
    "credit_wallet",
    "credit_lot",
    "credit_transaction",
    "billing_context",
    "credit_reservation",
    "credit_reservation_lot",
    "billing_settlement",
    "pricing_version",
    "model_pricing",
    "resource_pricing",
    "billing_rule",
    "billing_outbox",
    "billing_audit_log",
    "billing_execution",
    "usage_event",
    "billing_detail",
    "provider_cost_record",
    "billing_package",
    "billing_subscription",
    "commerce_order",
    "payment_transaction",
    "payment_callback_log",
    "refund_order",
    "refund_credit_freeze",
    "refund_event",
    "credit_consumption_allocation",
    "billing_dead_letter_ack",
    "payment_reconciliation",
    "payment_reconciliation_diff",
    "billing_payment_channel",
    "user_checkin",
    "user_daily_stat",
    "ops_metric_daily",
    "client_daily_stat",
    "device_stat_daily",
    "ops_action_idempotency",
    "ops_feedback",
    "minor_mode_policy",
    "minor_mode_policy_version",
    "agent_route_policy",
    "agent_route_policy_revision",
    "agent_route_decision",
    "ops_mcp_profile",
    "ops_mcp_profile_revision",
    "user_mcp_grant",
    "mcp_invocation_log",
    "wechat_channel_config",
    "wechat_channel_binding",
    "wechat_channel_inbound",
    "ops_file_watermark_policy",
    "ops_file_watermark_version",
    "ops_file_watermark_apply_log",
    "ops_file_policy",
    "o5_knowledge_scene",
    "o5_knowledge_base",
    "o5_scene_knowledge_base",
    "o5_scene_agent_binding",
]


def default_db_url() -> str:
    """默认数据库 URL：环境未提供 CQ_DB_URL 时返回 SQLite 降级地址。"""
    return f"sqlite:///{(_DEFAULT_DATA_DIR / 'cangqing_product.runtime.db').as_posix()}"


def sqlite_path_from_url(url: str) -> str:
    """sqlite URL → 文件系统路径（SQLAlchemy 形态约定，任务 4 修复）。

    - ``sqlite:////abs/path.db``（scheme 后 4 斜杠）→ 绝对路径 ``/abs/path.db``
    - ``sqlite:///rel/path.db``（3 斜杠）→ 相对路径 ``rel/path.db``
    - ``sqlite://file.db`` → 相对路径 ``file.db``

    旧实现 ``removeprefix("sqlite://").removeprefix("//")`` 把绝对路径
    ``//abs/...`` 错削成相对 ``abs/...``（丢根斜杠），导致库文件落在
    cwd 相对位置而非 URL 声明位置——测试/服务用绝对路径 URL 时错位。
    """
    raw = url.split("://", 1)[1] if "://" in url else url
    if raw.startswith("//"):  # 绝对路径（4 斜杠形态）
        return raw[1:]
    if raw.startswith("/"):  # 相对路径（3 斜杠形态：/xxx → xxx）
        return raw[1:]
    return raw


# ---------------------------------------------------------------- P0-B 配置
def _env_flag(name: str, default: str = "1") -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        raw = default
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "")


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(minimum, int(str(raw).strip()))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float, minimum: float = 0.1) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(minimum, float(str(raw).strip()))
    except (TypeError, ValueError):
        return default


def db_pool_settings() -> dict[str, Any]:
    """PG 连接池配置（环境变量可覆盖，全部有默认值）。"""
    min_size = _env_int("CQ_DB_POOL_MIN_SIZE", 1, minimum=0)
    max_size = max(min_size, _env_int("CQ_DB_POOL_MAX_SIZE", 8, minimum=1))
    timeout = _env_float("CQ_DB_POOL_TIMEOUT_SECONDS", 10.0, minimum=0.05)
    return {
        "enabled": _env_flag("CQ_DB_POOL_ENABLED", "1"),
        "min_size": min_size,
        "max_size": max_size,
        "timeout": timeout,
    }


class _FallbackPgPool:
    """轻量 PG 连接池（未安装 psycopg_pool 时兜底）：队列 + 健康检查/失效重建。"""

    def __init__(self, url: str, *, min_size: int, max_size: int, timeout: float) -> None:
        self.url = url
        self.max_size = max(1, int(max_size))
        self.timeout = max(0.05, float(timeout))
        self._cond = threading.Condition(threading.Lock())
        self._idle: list[Any] = []
        self._created = 0
        self._closed = False
        # 预热最小连接（失败不阻塞：首次借出时会重试/报错）
        for _ in range(max(0, min(int(min_size), self.max_size))):
            try:
                conn = self._new_conn()
            except Exception:
                break
            self._idle.append(conn)
            self._created += 1

    def _new_conn(self):
        import psycopg

        return psycopg.connect(self.url)

    @staticmethod
    def _healthy(conn: Any) -> bool:
        if conn is None or getattr(conn, "closed", False) or getattr(conn, "broken", False):
            return False
        try:
            conn.rollback()
            return True
        except Exception:  # noqa: BLE001
            return False

    def _acquire(self):
        deadline = time.monotonic() + self.timeout
        with self._cond:
            while True:
                while self._idle:
                    conn = self._idle.pop()
                    if self._healthy(conn):
                        return conn
                    self._created -= 1
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                if self._created < self.max_size and not self._closed:
                    self._created += 1
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("PostgreSQL 连接池等待超时")
                self._cond.wait(remaining)
        try:
            return self._new_conn()
        except Exception:
            with self._cond:
                self._created -= 1
                self._cond.notify()
            raise

    def _release(self, conn: Any, broken: bool) -> None:
        with self._cond:
            if self._closed or broken or not self._healthy(conn):
                self._created -= 1
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
            else:
                self._idle.append(conn)
            self._cond.notify()

    @contextmanager
    def connection(self) -> Iterator[Any]:
        conn = self._acquire()
        broken = False
        try:
            with conn:
                yield conn
        except BaseException:
            broken = True
            raise
        finally:
            if getattr(conn, "closed", False) or getattr(conn, "broken", False):
                broken = True
            self._release(conn, broken)

    def close(self) -> None:
        with self._cond:
            self._closed = True
            while self._idle:
                conn = self._idle.pop()
                self._created -= 1
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
            self._cond.notify_all()


class _PgPoolAdapter:
    """进程内 PG 连接池适配：优先 psycopg_pool，未安装时回退轻量池。"""

    def __init__(self, url: str, *, min_size: int, max_size: int, timeout: float) -> None:
        self.url = url
        self.timeout = timeout
        self.mode = "fallback"
        self._pool: Any | None = None
        try:
            from psycopg_pool import ConnectionPool
        except ImportError:
            self._fallback = _FallbackPgPool(
                url, min_size=min_size, max_size=max_size, timeout=timeout,
            )
        else:
            name = "cq-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
            self._pool = ConnectionPool(
                conninfo=url,
                min_size=min_size,
                max_size=max_size,
                timeout=timeout,
                open=True,
                name=name,
            )
            self._fallback = None
            self.mode = "psycopg_pool"

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[Any]:
        if self._pool is not None:
            with self._pool.connection(
                timeout=self.timeout if timeout is None else timeout
            ) as conn:
                yield conn
            return
        assert self._fallback is not None
        with self._fallback.connection() as conn:
            yield conn

    def close(self) -> None:
        if self._pool is not None:
            try:
                self._pool.close()
            except Exception:  # noqa: BLE001
                pass
            self._pool = None
        if self._fallback is not None:
            self._fallback.close()
            self._fallback = None

    def stats(self) -> dict[str, Any]:
        if self._pool is not None:
            try:
                pool_stats = self._pool.get_stats()
            except Exception:  # noqa: BLE001
                pool_stats = {}
            return {"mode": self.mode, **pool_stats}
        return {"mode": "fallback"}


_POOLS_LOCK = threading.Lock()
_PG_POOLS: dict[tuple[str, int, int, float], _PgPoolAdapter] = {}
_INIT_LOCK = threading.Lock()
_INIT_CACHE: set[tuple[str, str]] = set()


def _get_pg_pool(url: str, settings: dict[str, Any] | None = None) -> _PgPoolAdapter:
    cfg = settings or db_pool_settings()
    key = (url, int(cfg["min_size"]), int(cfg["max_size"]), float(cfg["timeout"]))
    with _POOLS_LOCK:
        pool = _PG_POOLS.get(key)
        if pool is None:
            pool = _PgPoolAdapter(
                url,
                min_size=int(cfg["min_size"]),
                max_size=int(cfg["max_size"]),
                timeout=float(cfg["timeout"]),
            )
            _PG_POOLS[key] = pool
        return pool


def close_db_pools() -> None:
    """关闭进程内全部 PG 连接池（服务关闭/测试 teardown 用）。"""
    with _POOLS_LOCK:
        pools = list(_PG_POOLS.values())
        _PG_POOLS.clear()
    for pool in pools:
        pool.close()


def _peek_pg_pool(url: str) -> _PgPoolAdapter | None:
    with _POOLS_LOCK:
        for key, pool in _PG_POOLS.items():
            if key[0] == url:
                return pool
    return None


def pg_pool_stats() -> dict[str, Any]:
    with _POOLS_LOCK:
        return {
            "pools": len(_PG_POOLS),
            "items": [pool.stats() for pool in _PG_POOLS.values()],
        }


def reset_db_init_cache() -> None:
    """测试/重新校验用：清空进程内 db.init 确认缓存。"""
    with _INIT_LOCK:
        _INIT_CACHE.clear()


def invalidate_db_init_cache(url: str | None = None) -> None:
    """使指定 URL（或全部）的 db.init 确认缓存失效。"""
    with _INIT_LOCK:
        if not url:
            _INIT_CACHE.clear()
            return
        for key in [item for item in _INIT_CACHE if item[0] == url]:
            _INIT_CACHE.discard(key)


def _maybe_invalidate_schema_cache(url: str, sql: str) -> None:
    if sql and "schema_migrations" in str(sql).lower():
        invalidate_db_init_cache(url)


def db_init_cache_enabled() -> bool:
    return _env_flag("CQ_DB_INIT_CACHE_ENABLED", "1")


@atexit.register
def _close_db_pools_at_exit() -> None:
    try:
        close_db_pools()
    except Exception:  # noqa: BLE001
        pass


class Database:
    """薄封装：连接管理 + migration + 健康检查。

    参数 url 示例：
    - ``sqlite:///path/to/cangqing_product.runtime.db``（降级模式，默认）
    - ``postgresql://user:pass@host:5432/cangqing``
    """

    def __init__(
        self, url: str | None = None, tenant_id: str | None = None,
        busy_timeout_ms: int = 30000,
    ) -> None:
        self.url = (url or os.environ.get("CQ_DB_URL") or default_db_url()).strip()
        self.busy_timeout_ms = int(busy_timeout_ms)
        scheme = self.url.split(":", 1)[0].lower()
        if scheme in ("postgres", "postgresql"):
            self.backend = "postgresql"
        elif scheme == "sqlite":
            self.backend = "sqlite"
        else:
            raise ValueError(f"不支持的 CQ_DB_URL scheme: {scheme!r}（仅 postgresql/sqlite）")
        from cangqing_product.runtime.storage.tenant import current_tenant_id, normalize_tenant_id

        self.tenant_id = normalize_tenant_id(
            tenant_id if tenant_id is not None else current_tenant_id()
        )
        self._sqlite: sqlite3.Connection | None = None
        self._in_transaction = False
        self._tx_pg_conn = None
        self._tx_pg_cm = None

    def for_tenant(self, tenant_id: str | None) -> "Database":
        """返回同一连接配置、指定租户的轻量句柄（不另建连接池）。"""
        return Database(self.url, tenant_id=tenant_id)

    # ------------------------------------------------------------------ conn
    def _sqlite_conn(self) -> sqlite3.Connection:
        if self._sqlite is None:
            path = sqlite_path_from_url(self.url)
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            # check_same_thread=False（任务 4 修复）：服务进程内连接跨线程复用
            # （FastAPI async 路由跑事件循环线程、sync 健康检查跑线程池线程）。
            # 安全前提：async 路径单循环串行；线程池路径只读 + WAL 并发读安全。
            conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            # 写锁串行等待（与 langgraph checkpointer 的 aiosqlite 连接并发写同库）；
            # 锁获取专用短句柄可传更小的 busy_timeout，由上层重试循环 + 异步让出等待。
            conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
            self._sqlite = conn
        return self._sqlite

    def _pg_conn(self):  # pragma: no cover - 真实 PG 环境验证在 docs/10
        import psycopg  # 延迟导入：SQLite 模式不依赖

        return psycopg.connect(self.url)

    @contextmanager
    def _pg_connection(self, timeout: float | None = None) -> Iterator[Any]:  # pragma: no cover - PG 专项验证
        """借出 PG 连接：优先连接池；池关闭时保留短连接回退开关。"""
        settings = db_pool_settings()
        if settings["enabled"]:
            pool = _get_pg_pool(self.url, settings)
            with pool.connection(timeout=timeout) as conn:
                yield conn
            return
        conn = self._pg_conn()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def pool_stats(self) -> dict[str, Any]:
        """当前进程 PG 连接池状态（SQLite / 关闭池时返回空）。"""
        if self.backend != "postgresql":
            return {"mode": self.backend}
        return pg_pool_stats()

    def _adapt_sql(self, sql: str) -> str:
        """SQLite 的 ``?`` 占位符 → PostgreSQL 的 ``%s``（上层只写一种 SQL）。"""
        if self.backend == "postgresql":
            return sql.replace("?", "%s")
        return sql

    # ------------------------------------------------------------ migration
    def init(self) -> list[str]:
        """执行未应用的 migration，返回本次应用的版本列表（幂等）。

        版本记录在库内 schema_migrations 表（由 SQL 脚本自身插入），
        每个库独立记账。进程内按 ``(url, CURRENT_VERSION)`` 缓存已确认结果，
        命中直接返回 ``[]``；PG 首次校验只查一次 ``schema_migrations``。
        """
        cache_key = (self.url, CURRENT_VERSION)
        cache_enabled = db_init_cache_enabled()
        if cache_enabled:
            with _INIT_LOCK:
                if cache_key in _INIT_CACHE:
                    return []
        script_dir = migrations_dir() / ("sqlite" if self.backend == "sqlite" else ".")
        todo: list[str] = []
        if self.backend == "sqlite":
            applied = self.applied_versions()
            todo = self._apply_migrations(applied, todo, script_dir)
            if cache_enabled and (CURRENT_VERSION in applied or CURRENT_VERSION in todo):
                with _INIT_LOCK:
                    _INIT_CACHE.add(cache_key)
            return todo
        # PG：先取 advisory lock，再在锁连接上一次性读已应用版本（不再两次建连）。
        pg_lock = None
        try:  # pragma: no cover - 真实 PG 环境验证在 docs/10
            pg_lock = self._pg_conn()
            pg_lock.autocommit = True
            pg_lock.execute("SELECT pg_advisory_lock(hashtext('cangqing_schema_migrations'))")
            # 拿锁后只读一次已应用版本（移除了拿锁前重复读取/建连）
            applied = self.applied_versions()
            todo = self._apply_migrations(applied, todo, script_dir)
            if cache_enabled and (CURRENT_VERSION in applied or CURRENT_VERSION in todo):
                with _INIT_LOCK:
                    _INIT_CACHE.add(cache_key)
            return todo
        finally:
            if pg_lock is not None:
                try:
                    pg_lock.execute(
                        "SELECT pg_advisory_unlock(hashtext('cangqing_schema_migrations'))"
                    )
                finally:
                    pg_lock.close()

    def _apply_migrations(self, applied: set[str], todo: list[str], script_dir) -> list[str]:
        for sql_file in sorted(script_dir.glob("*.sql")):
            version = sql_file.name.split("_", 1)[0]
            if version in applied:
                continue
            sql = sql_file.read_text(encoding="utf-8")
            if self.backend == "sqlite":
                self._sqlite_conn().executescript(sql)
                self._sqlite_conn().commit()
            else:  # pragma: no cover - 真实 PG 环境验证在 docs/10
                conn = self._pg_conn()
                conn.autocommit = True
                try:
                    # PG migration 是多条语句 + plpgsql 函数：必须走 simple query
                    # 协议（psycopg3 的 execute 默认 prepared/extended 只允许单条）。
                    result = conn.pgconn.exec_(sql.encode("utf-8"))
                    # pgconn.exec_ 返回结果对象但不自动抛出 SQLSTATE 错误；
                    # 必须显式检查，否则失败 migration 会被误记为已执行。
                    if result.status not in (
                        1,  # PGRES_COMMAND_OK
                        2,  # PGRES_TUPLES_OK
                        8,  # PGRES_EMPTY_QUERY
                    ):
                        raise RuntimeError(
                            f"PostgreSQL migration {version} failed: "
                            f"{result.error_message.decode('utf-8', errors='replace')}"
                        )
                finally:
                    conn.close()
            todo.append(version)
        return todo

    def applied_versions(self) -> set[str]:
        """已应用 migration 版本（SQLite/PG 查 schema_migrations，表不存在则空）。"""
        try:
            if self.backend == "sqlite":
                rows = self._sqlite_conn().execute(
                    "SELECT version FROM schema_migrations"
                ).fetchall()
            else:  # pragma: no cover
                if self._in_transaction and self._tx_pg_conn is not None:
                    rows = self._tx_pg_conn.execute(
                        "SELECT version FROM schema_migrations"
                    ).fetchall()
                else:
                    with self._pg_connection() as conn:
                        rows = conn.execute(
                            "SELECT version FROM schema_migrations"
                        ).fetchall()
            return {r[0] for r in rows}
        except Exception:
            return set()

    # ------------------------------------------------------------------ api
    def transaction(self):
        """在当前 Database 句柄上执行多语句原子事务。

        事务内的 execute() 不自动提交；异常统一 rollback。SQLite 使用同一
        长连接，PG 在事务期间复用同一连接。不支持嵌套调用。
        """
        db = self

        class _Transaction:
            def __enter__(self):
                if db._in_transaction:
                    raise RuntimeError("Database.transaction 不支持嵌套")
                db._in_transaction = True
                started = time.perf_counter()
                try:
                    if db.backend == "sqlite":
                        # 立即拿写锁：登录限速等“先查后写”事务在 SQLite 上
                        # 也不会因并发读取后分别写入而越过阈值。
                        db._sqlite_conn().execute("BEGIN IMMEDIATE")
                    elif "_pg_conn" in db.__dict__:  # pragma: no cover - 测试注入桩
                        db._tx_pg_conn = db._pg_conn()
                    else:  # pragma: no cover
                        db._tx_pg_cm = db._pg_connection()
                        db._tx_pg_conn = db._tx_pg_cm.__enter__()
                except Exception:
                    db._in_transaction = False
                    if db._tx_pg_cm is not None:  # pragma: no cover
                        try:
                            db._tx_pg_cm.__exit__(None, None, None)
                        except Exception:  # noqa: BLE001
                            pass
                        db._tx_pg_cm = None
                        db._tx_pg_conn = None
                    elif db._tx_pg_conn is not None:  # pragma: no cover
                        db._tx_pg_conn.close()
                        db._tx_pg_conn = None
                    raise
                _record_db_transaction()
                self._started = started
                return db

            def __exit__(self, exc_type, exc, tb):
                try:
                    if db.backend == "sqlite":
                        conn = db._sqlite_conn()
                        if exc_type is None:
                            try:
                                conn.commit()
                            except Exception:
                                conn.rollback()
                                raise
                        else:
                            conn.rollback()
                    else:  # pragma: no cover
                        cm = db._tx_pg_cm
                        conn = db._tx_pg_conn
                        db._tx_pg_cm = None
                        db._tx_pg_conn = None
                        if cm is not None:
                            cm.__exit__(exc_type, exc, tb)
                        elif conn is not None:
                            try:
                                if exc_type is None:
                                    conn.commit()
                                else:
                                    conn.rollback()
                            finally:
                                conn.close()
                finally:
                    db._in_transaction = False
                    _record_db_duration((time.perf_counter() - self._started) * 1000.0)
                return False

        return _Transaction()

    def execute(self, sql: str, params: tuple | list = ()) -> Any:
        """执行单条语句；显式 transaction 内不自动提交。"""
        started = time.perf_counter()
        try:
            if self.backend == "sqlite":
                conn = self._sqlite_conn()
                try:
                    cur = conn.execute(sql, params)
                    if not self._in_transaction:
                        conn.commit()
                    return cur
                except Exception:
                    # 约束冲突后必须结束失败事务；否则后续写入会持续 database is locked。
                    if not self._in_transaction:
                        conn.rollback()
                    raise
            if self._in_transaction and self._tx_pg_conn is not None:  # pragma: no cover
                return self._tx_pg_conn.execute(self._adapt_sql(sql), params)
            with self._pg_connection() as conn:  # pragma: no cover
                return conn.execute(self._adapt_sql(sql), params)
        finally:
            _maybe_invalidate_schema_cache(self.url, sql)
            _record_db_operation("execute", (time.perf_counter() - started) * 1000.0)

    def executemany(self, sql: str, params_list: list[tuple]) -> None:
        """批量写入（同一条 SQL 多组参数），只提交一次。

        切片落库、向量批量 upsert 用；不占用长事务，避免与共享连接上的
        其他异步任务互相影响。
        """
        if not params_list:
            return
        started = time.perf_counter()
        try:
            if self.backend == "sqlite":
                conn = self._sqlite_conn()
                try:
                    conn.executemany(sql, params_list)
                    if not self._in_transaction:
                        conn.commit()
                except Exception:
                    if not self._in_transaction:
                        conn.rollback()
                    raise
                return
            if self._in_transaction and self._tx_pg_conn is not None:  # pragma: no cover
                cur = self._tx_pg_conn.cursor()
                try:
                    cur.executemany(self._adapt_sql(sql), params_list)
                finally:
                    cur.close()
                return
            with self._pg_connection() as conn:  # pragma: no cover
                cur = conn.cursor()
                try:
                    cur.executemany(self._adapt_sql(sql), params_list)
                finally:
                    cur.close()
        finally:
            _maybe_invalidate_schema_cache(self.url, sql)
            _record_db_operation("executemany", (time.perf_counter() - started) * 1000.0)

    def query(self, sql: str, params: tuple | list = ()) -> list[tuple]:
        started = time.perf_counter()
        try:
            if self.backend == "sqlite":
                return self._sqlite_conn().execute(sql, params).fetchall()
            if self._in_transaction and self._tx_pg_conn is not None:  # pragma: no cover
                return self._tx_pg_conn.execute(self._adapt_sql(sql), params).fetchall()
            with self._pg_connection() as conn:  # pragma: no cover
                return conn.execute(self._adapt_sql(sql), params).fetchall()
        finally:
            _record_db_operation("query", (time.perf_counter() - started) * 1000.0)

    def table_names(self) -> set[str]:
        if self.backend == "sqlite":
            rows = self._sqlite_conn().execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            return {r[0] for r in rows}
        rows = self.query(  # pragma: no cover
            "SELECT tablename FROM pg_tables WHERE schemaname='public'"
        )
        return {r[0] for r in rows}  # pragma: no cover

    # --------------------------------------------------------------- health
    def healthy(self) -> bool:
        """连接 + 可查询即健康（组件 /healthz 调用）。

        PG 复用已有池（短超时）；尚未建池时用短连接探活，避免健康检查为不可达
        地址创建常驻池或长时间阻塞。
        """
        if self.backend == "postgresql":
            timeout = _env_float("CQ_DB_HEALTH_TIMEOUT_SECONDS", 2.0, minimum=0.05)
            try:
                pool = _peek_pg_pool(self.url) if db_pool_settings()["enabled"] else None
                if pool is not None:
                    with pool.connection(timeout=timeout) as conn:
                        conn.execute("SELECT 1").fetchall()
                    return True
                import psycopg

                conn = psycopg.connect(self.url, connect_timeout=timeout)
                try:
                    conn.execute("SELECT 1")
                finally:
                    conn.close()
                return True
            except Exception:
                return False
        try:
            self.query("SELECT 1")
            return True
        except Exception:
            return False

    def schema_current(self) -> bool:
        """§7 表清单全部存在且 migration 版本到位。"""
        try:
            return CURRENT_VERSION in self.applied_versions() and set(TABLES) <= self.table_names()
        except Exception:
            return False

    def close(self) -> None:
        if self._sqlite is not None:
            self._sqlite.close()
            self._sqlite = None
        # PG 连接池为进程级共享资源：临时句柄 close 不销毁池；
        # 进程关闭/测试 teardown 使用 close_db_pools()。


def get_database(url: str | None = None) -> Database:
    return Database(url)
