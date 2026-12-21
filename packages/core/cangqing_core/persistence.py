"""Durable Core run snapshots, events and idempotency records.

The adapter intentionally uses only stdlib SQLite and optional psycopg.  It
does not import Cangqing application code, so the Core package remains usable
independently.  One short-lived connection is used per operation; this favors
simple correctness and restart recovery over high-throughput event ingestion.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS core_run (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    request_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    ended_at TEXT,
    conversation_id TEXT,
    usage_json TEXT NOT NULL DEFAULT '{}',
    audit_ids_json TEXT NOT NULL DEFAULT '[]',
    error_json TEXT,
    approval_id TEXT,
    processed_approvals_json TEXT NOT NULL DEFAULT '[]',
    resume_json TEXT,
    artifacts_json TEXT NOT NULL DEFAULT '[]',
    last_seq INTEGER NOT NULL DEFAULT -1,
    PRIMARY KEY (tenant_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_core_run_conversation
    ON core_run (tenant_id, conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_core_run_status
    ON core_run (status, created_at);

CREATE TABLE IF NOT EXISTS core_run_event (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    ts TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_core_run_event_tenant
    ON core_run_event (tenant_id, run_id, seq);

CREATE TABLE IF NOT EXISTS core_idempotency (
    tenant_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    run_id TEXT NOT NULL,
    approval_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS core_run_lease (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    owner_instance TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    cancel_reason TEXT,
    PRIMARY KEY (tenant_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_core_run_lease_heartbeat
    ON core_run_lease (heartbeat_at);
"""

POSTGRES_SCHEMA = """
CREATE TABLE IF NOT EXISTS core_run (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    request_json JSONB NOT NULL,
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    started_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    conversation_id TEXT,
    usage_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    audit_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    error_json JSONB,
    approval_id TEXT,
    processed_approvals_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    resume_json JSONB,
    artifacts_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    last_seq INTEGER NOT NULL DEFAULT -1,
    PRIMARY KEY (tenant_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_core_run_conversation
    ON core_run (tenant_id, conversation_id, created_at);
CREATE INDEX IF NOT EXISTS idx_core_run_status
    ON core_run (status, created_at);

CREATE TABLE IF NOT EXISTS core_run_event (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    data_json JSONB NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_core_run_event_tenant
    ON core_run_event (tenant_id, run_id, seq);

CREATE TABLE IF NOT EXISTS core_idempotency (
    tenant_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    run_id TEXT NOT NULL,
    approval_id TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (tenant_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS core_run_lease (
    tenant_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    owner_instance TEXT NOT NULL,
    heartbeat_at TIMESTAMPTZ NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    cancel_reason TEXT,
    PRIMARY KEY (tenant_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_core_run_lease_heartbeat
    ON core_run_lease (heartbeat_at);
"""


def utcnow_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def sqlite_path_from_url(url: str) -> str:
    raw = url.split("://", 1)[1] if "://" in url else url
    if raw.startswith("//"):
        return raw[1:]
    if raw.startswith("/"):
        return raw[1:]
    return raw


class LeaseFenced(RuntimeError):
    """当前实例不再持有 run 租约，拒绝写入过期执行者的状态。"""


def _json_value(value: Any) -> Any:
    """Parse JSON returned as text by SQLite or already-decoded by psycopg."""
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


class RunPersistence:
    def __init__(self, url: str) -> None:
        self.url = url
        scheme = url.split(":", 1)[0].lower()
        if scheme in {"postgres", "postgresql"}:
            self.backend = "postgresql"
        elif scheme == "sqlite":
            self.backend = "sqlite"
        else:
            raise ValueError(f"unsupported Core database URL: {scheme!r}")

    def _connect(self):
        if self.backend == "sqlite":
            path = sqlite_path_from_url(self.url)
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(path, timeout=30)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=30000")
            return conn
        import psycopg

        return psycopg.connect(self.url)

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.backend == "postgresql" else sql

    def initialize(self) -> None:
        conn = self._connect()
        try:
            if self.backend == "sqlite":
                conn.executescript(SQLITE_SCHEMA)
                conn.commit()
            else:
                with conn.cursor() as cur:
                    for statement in POSTGRES_SCHEMA.split(";"):
                        if statement.strip():
                            cur.execute(statement)
                conn.commit()
        finally:
            conn.close()

    def execute(self, sql: str, params: tuple | list = (), *, conn: Any = None) -> None:
        own_connection = conn is None
        conn = conn or self._connect()
        try:
            if self.backend == "sqlite":
                cur = conn.execute(sql, params)
                rowcount = int(cur.rowcount)
            else:
                with conn.cursor() as cur:
                    cur.execute(self._sql(sql), params)
                    rowcount = int(cur.rowcount)
            if own_connection:
                conn.commit()
            return rowcount
        finally:
            if own_connection:
                conn.close()

    def query(self, sql: str, params: tuple | list = ()) -> list[tuple]:
        conn = self._connect()
        try:
            if self.backend == "sqlite":
                return list(conn.execute(sql, params).fetchall())
            with conn.cursor() as cur:
                cur.execute(self._sql(sql), params)
                return list(cur.fetchall())
        finally:
            conn.close()

    def get_run(self, tenant_id: str, run_id: str) -> dict[str, Any] | None:
        rows = self.query(
            "SELECT r.tenant_id, r.run_id, r.request_json, r.status, r.created_at, r.started_at, "
            "r.ended_at, r.conversation_id, r.usage_json, r.audit_ids_json, r.error_json, "
            "r.approval_id, r.processed_approvals_json, r.resume_json, r.artifacts_json, "
            "r.last_seq, l.owner_instance FROM core_run r LEFT JOIN core_run_lease l "
            "ON r.tenant_id = l.tenant_id AND r.run_id = l.run_id "
            "WHERE r.tenant_id = ? AND r.run_id = ?",
            (tenant_id, run_id),
        )
        if not rows:
            return None
        columns = [
            "tenant_id", "run_id", "request_json", "status", "created_at", "started_at",
            "ended_at", "conversation_id", "usage_json", "audit_ids_json", "error_json",
            "approval_id", "processed_approvals_json", "resume_json", "artifacts_json", "last_seq",
            "owner_instance",
        ]
        row = dict(zip(columns, rows[0]))
        for key in (
            "request_json", "usage_json", "audit_ids_json", "error_json",
            "processed_approvals_json", "resume_json", "artifacts_json",
        ):
            row[key] = _json_value(row[key])
        return row

    def save_run(self, values: dict[str, Any], *, conn: Any = None) -> None:
        if values.get("owner_instance") and conn is None:
            with self.transaction() as owned_conn:
                self.save_run(values, conn=owned_conn)
            return
        if values.get("owner_instance"):
            self.fence_write(conn, values, values.get("heartbeat_at") or utcnow_iso())
        self.execute(
            "INSERT INTO core_run (tenant_id, run_id, request_json, status, created_at, "
            "started_at, ended_at, conversation_id, usage_json, audit_ids_json, error_json, "
            "approval_id, processed_approvals_json, resume_json, artifacts_json, last_seq) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT (tenant_id, run_id) DO UPDATE SET "
            "status=excluded.status, started_at=excluded.started_at, ended_at=excluded.ended_at, "
            "conversation_id=excluded.conversation_id, usage_json=excluded.usage_json, "
            "audit_ids_json=excluded.audit_ids_json, error_json=excluded.error_json, "
            "approval_id=excluded.approval_id, "
            "processed_approvals_json=excluded.processed_approvals_json, "
            "resume_json=excluded.resume_json, artifacts_json=excluded.artifacts_json, "
            "last_seq=excluded.last_seq",
            (
                values["tenant_id"], values["run_id"], json.dumps(values["request"], ensure_ascii=False),
                values["status"], values["created_at"], values["started_at"], values["ended_at"],
                values.get("conversation_id"), json.dumps(values.get("usage") or {}, ensure_ascii=False),
                json.dumps(values.get("audit_ids") or [], ensure_ascii=False),
                json.dumps(values["error"], ensure_ascii=False) if values.get("error") else None,
                values.get("approval_id"),
                json.dumps(sorted(values.get("processed_approvals") or []), ensure_ascii=False),
                json.dumps(values.get("resume"), ensure_ascii=False) if values.get("resume") else None,
                json.dumps(values.get("artifacts") or [], ensure_ascii=False),
                int(values.get("last_seq", -1)),
            ),
            conn=conn,
        )

    def save_event(
        self, *, tenant_id: str, run_id: str, seq: int, event_id: str,
        event_type: str, ts: str, data: dict[str, Any], conn: Any = None,
    ) -> None:
        self.execute(
            "INSERT INTO core_run_event (tenant_id, run_id, seq, event_id, event_type, ts, data_json) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT (run_id, seq) DO NOTHING",
            (tenant_id, run_id, seq, event_id, event_type, ts, json.dumps(data, ensure_ascii=False)),
            conn=conn,
        )

    def list_events(self, tenant_id: str, run_id: str, after: int) -> list[dict[str, Any]]:
        rows = self.query(
            "SELECT event_id, event_type, run_id, seq, ts, data_json FROM core_run_event "
            "WHERE tenant_id = ? AND run_id = ? AND seq > ? ORDER BY seq ASC",
            (tenant_id, run_id, after),
        )
        return [
            {
                "id": row[0], "type": row[1], "run_id": row[2], "seq": row[3],
                "ts": row[4], "data": _json_value(row[5]),
            }
            for row in rows
        ]

    def get_idempotency(
        self, tenant_id: str, key: str
    ) -> tuple[str, dict[str, Any]] | None:
        rows = self.query(
            "SELECT fingerprint, run_id, approval_id FROM core_idempotency "
            "WHERE tenant_id = ? AND idempotency_key = ?",
            (tenant_id, key),
        )
        if not rows:
            return None
        fingerprint, run_id, approval_id = rows[0]
        value: dict[str, Any] = {"run_id": run_id}
        if approval_id:
            value["approval_id"] = approval_id
        return str(fingerprint), value

    def save_idempotency(
        self, *, tenant_id: str, key: str, fingerprint: str, run_id: str,
        approval_id: str | None, created_at: str, conn: Any = None,
    ) -> None:
        self.execute(
            "INSERT INTO core_idempotency (tenant_id, idempotency_key, fingerprint, run_id, "
            "approval_id, created_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT (tenant_id, idempotency_key) DO NOTHING",
            (tenant_id, key, fingerprint, run_id, approval_id, created_at),
            conn=conn,
        )

    def save_event_and_run(self, *, event: dict[str, Any], run: dict[str, Any]) -> None:
        """Commit an event and its run snapshot in one transaction."""
        with self.transaction() as conn:
            self.save_event(
                tenant_id=event["tenant_id"], run_id=event["run_id"],
                seq=event["seq"], event_id=event["id"], event_type=event["type"],
                ts=event["ts"], data=event["data"], conn=conn,
            )
            self.save_run(run, conn=conn)

    def save_run_and_idempotency(
        self, values: dict[str, Any], idempotency: dict[str, Any] | None = None
    ) -> None:
        with self.transaction() as conn:
            self.save_run(values, conn=conn)
            if idempotency:
                self.save_idempotency(**idempotency, conn=conn)

    def create_run(
        self, values: dict[str, Any], idempotency: dict[str, Any] | None,
    ) -> tuple[dict[str, Any] | None, bool]:
        """原子创建 run；若幂等键已被其他实例占用，返回已有记录。"""
        with self.transaction(immediate=True) as conn:
            if idempotency and self.backend == "postgresql":  # pragma: no cover
                self.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(?, 0))",
                    (f"core-idempotency:{values['tenant_id']}:{idempotency['key']}",),
                    conn=conn,
                )
            if idempotency:
                rows = self.query_with_conn(
                    conn,
                    "SELECT fingerprint, run_id, approval_id FROM core_idempotency "
                    "WHERE tenant_id = ? AND idempotency_key = ?",
                    (values["tenant_id"], idempotency["key"]),
                )
                if rows:
                    fingerprint, run_id, approval_id = rows[0]
                    return {
                        "fingerprint": str(fingerprint), "run_id": str(run_id),
                        "approval_id": approval_id,
                    }, False
            if values.get("owner_instance"):
                self.execute(
                    "INSERT INTO core_run_lease (tenant_id, run_id, owner_instance, "
                    "heartbeat_at, cancel_requested) VALUES (?,?,?,?,0)",
                    (values["tenant_id"], values["run_id"], values["owner_instance"],
                     values["heartbeat_at"]), conn=conn,
                )
            self.save_run(values, conn=conn)
            if idempotency:
                self.save_idempotency(**idempotency, conn=conn)
        return None, True

    def resume_waiting_run(
        self, values: dict[str, Any], idempotency: dict[str, Any] | None = None,
    ) -> bool:
        """仅当数据库中的 run 仍在等待审批时，原子切换 owner 并保存恢复内容。"""
        with self.transaction(immediate=True) as conn:
            rowcount = self.execute(
                "UPDATE core_run SET status = 'queued' WHERE tenant_id = ? AND run_id = ? "
                "AND status = 'waiting_approval'",
                (values["tenant_id"], values["run_id"]), conn=conn,
            )
            if rowcount != 1:
                return False
            params: list[Any] = [
                values["owner_instance"], values["heartbeat_at"],
                values["tenant_id"], values["run_id"],
            ]
            # waiting_approval 没有在途执行器，任一接收请求的实例都可接管；
            # 状态条件 UPDATE 已保证只有一个恢复事务成功。
            rowcount = self.execute(
                "UPDATE core_run_lease SET owner_instance = ?, heartbeat_at = ?, "
                "cancel_requested = 0, cancel_reason = NULL "
                "WHERE tenant_id = ? AND run_id = ?",
                tuple(params[:4]), conn=conn,
            )
            if rowcount == 0:
                existing = self.query_with_conn(
                    conn,
                    "SELECT 1 FROM core_run_lease WHERE tenant_id = ? AND run_id = ?",
                    (values["tenant_id"], values["run_id"]),
                )
                self.execute(
                    "INSERT INTO core_run_lease (tenant_id, run_id, owner_instance, "
                    "heartbeat_at, cancel_requested) VALUES (?,?,?,?,0)",
                    (values["tenant_id"], values["run_id"], values["owner_instance"],
                     values["heartbeat_at"]), conn=conn,
                )
            self.save_run(values, conn=conn)
            if idempotency:
                self.save_idempotency(**idempotency, conn=conn)
        return True

    def query_with_conn(self, conn: Any, sql: str, params: tuple | list = ()) -> list[tuple]:
        if self.backend == "sqlite":
            return list(conn.execute(sql, params).fetchall())
        with conn.cursor() as cur:
            cur.execute(self._sql(sql), params)
            return list(cur.fetchall())

    def max_event_seq(self, tenant_id: str, run_id: str) -> int:
        rows = self.query(
            "SELECT COALESCE(MAX(seq), -1) FROM core_run_event "
            "WHERE tenant_id = ? AND run_id = ?",
            (tenant_id, run_id),
        )
        return int(rows[0][0]) if rows else -1

    @contextmanager
    def transaction(self, *, immediate: bool = False):
        """Yield an open connection and commit/rollback atomically."""
        conn = self._connect()
        try:
            if immediate and self.backend == "sqlite":
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def interrupted_runs(self) -> list[tuple[str, str]]:
        """兼容旧调用：返回所有非终态 run。新 RunStore 使用 expired_runs。"""
        rows = self.query(
            "SELECT tenant_id, run_id FROM core_run WHERE status IN ('queued', 'running')"
        )
        return [(str(row[0]), str(row[1])) for row in rows]

    # ------------------------------------------------------------- leases
    def claim_lease(
        self, tenant_id: str, run_id: str, owner_instance: str, heartbeat_at: str,
        *, expired_before: str | None = None,
    ) -> bool:
        """为新运行或过期运行原子取得/续租；健康实例的租约不可被抢。"""
        with self.transaction() as conn:
            rowcount = self.execute(
                "UPDATE core_run_lease SET heartbeat_at = ? "
                "WHERE tenant_id = ? AND run_id = ? AND owner_instance = ?",
                (heartbeat_at, tenant_id, run_id, owner_instance),
                conn=conn,
            )
            if rowcount:
                return True
            if expired_before is not None:
                rowcount = self.execute(
                    "UPDATE core_run_lease SET owner_instance = ?, heartbeat_at = ?, "
                    "cancel_requested = 0, cancel_reason = NULL "
                    "WHERE tenant_id = ? AND run_id = ? AND heartbeat_at < ?",
                    (owner_instance, heartbeat_at, tenant_id, run_id, expired_before),
                    conn=conn,
                )
                if rowcount:
                    return True
            rowcount = self.execute(
                "INSERT INTO core_run_lease (tenant_id, run_id, owner_instance, "
                "heartbeat_at, cancel_requested) VALUES (?,?,?,?,0) "
                "ON CONFLICT (tenant_id, run_id) DO NOTHING",
                (tenant_id, run_id, owner_instance, heartbeat_at),
                conn=conn,
            )
            return rowcount == 1

    def adopt_waiting_run(
        self, tenant_id: str, run_id: str, owner_instance: str,
        heartbeat_at: str, new_status: str,
    ) -> bool:
        """原子认领 waiting_approval 的恢复/取消，避免两个实例同时执行。"""
        if new_status not in {"queued", "cancelling"}:
            raise ValueError("invalid waiting transition")
        with self.transaction() as conn:
            rowcount = self.execute(
                "UPDATE core_run SET status = ? WHERE tenant_id = ? AND run_id = ? "
                "AND status = 'waiting_approval'",
                (new_status, tenant_id, run_id), conn=conn,
            )
            if rowcount != 1:
                return False
            rowcount = self.execute(
                "UPDATE core_run_lease SET owner_instance = ?, heartbeat_at = ?, "
                "cancel_requested = 0, cancel_reason = NULL "
                "WHERE tenant_id = ? AND run_id = ?",
                (owner_instance, heartbeat_at, tenant_id, run_id), conn=conn,
            )
            if rowcount == 0:
                self.execute(
                    "INSERT INTO core_run_lease (tenant_id, run_id, owner_instance, "
                    "heartbeat_at, cancel_requested) VALUES (?,?,?,?,0)",
                    (tenant_id, run_id, owner_instance, heartbeat_at), conn=conn,
                )
            return True

    def heartbeat_lease(
        self, tenant_id: str, run_id: str, owner_instance: str, heartbeat_at: str,
    ) -> bool:
        return self.execute(
            "UPDATE core_run_lease SET heartbeat_at = ? WHERE tenant_id = ? "
            "AND run_id = ? AND owner_instance = ?",
            (heartbeat_at, tenant_id, run_id, owner_instance),
        ) == 1

    def release_lease(
        self, tenant_id: str, run_id: str, owner_instance: str,
        *, expected_status: str | None = None,
    ) -> None:
        """释放 lease；expected_status 防止旧 owner 的延迟释放删掉新 lease。

        审批路径先写 waiting_approval，再释放 lease；同一实例可能在这两步
        之间恢复运行并把 lease 重新指向自己。若旧释放只按 owner 删除，会把
        刚恢复的 lease 删掉，随后心跳失租。传入 expected_status 后，只有
        core_run 仍处于该状态时才删除。
        """
        sql = (
            "DELETE FROM core_run_lease WHERE tenant_id = ? AND run_id = ? "
            "AND owner_instance = ?"
        )
        params: list[Any] = [tenant_id, run_id, owner_instance]
        if expected_status is not None:
            sql += (
                " AND EXISTS (SELECT 1 FROM core_run WHERE tenant_id = ? "
                "AND run_id = ? AND status = ?)"
            )
            params.extend([tenant_id, run_id, expected_status])
        self.execute(sql, tuple(params))

    def request_cancel(
        self, tenant_id: str, run_id: str, reason: str | None,
    ) -> bool:
        """持久化取消意图；返回 run 是否有 lease（可能由其他实例执行）。"""
        rowcount = self.execute(
            "UPDATE core_run_lease SET cancel_requested = 1, cancel_reason = ? "
            "WHERE tenant_id = ? AND run_id = ?",
            (reason, tenant_id, run_id),
        )
        return rowcount == 1

    def cancel_request(self, tenant_id: str, run_id: str) -> tuple[bool, str | None]:
        rows = self.query(
            "SELECT cancel_requested, cancel_reason FROM core_run_lease "
            "WHERE tenant_id = ? AND run_id = ?",
            (tenant_id, run_id),
        )
        if not rows:
            return False, None
        return bool(rows[0][0]), rows[0][1]

    def expired_runs(self, cutoff: str) -> list[dict[str, Any]]:
        rows = self.query(
            "SELECT r.tenant_id, r.run_id, r.status, l.owner_instance, l.heartbeat_at, "
            "l.cancel_requested FROM core_run r LEFT JOIN core_run_lease l "
            "ON r.tenant_id = l.tenant_id AND r.run_id = l.run_id "
            "WHERE r.status IN ('queued', 'running') "
            "AND (l.run_id IS NULL OR l.heartbeat_at < ?)",
            (cutoff,),
        )
        return [
            {"tenant_id": str(row[0]), "run_id": str(row[1]), "status": row[2],
             "owner_instance": row[3], "heartbeat_at": row[4],
             "cancel_requested": bool(row[5])}
            for row in rows
        ]

    def fence_write(self, conn: Any, run: dict[str, Any], heartbeat_at: str) -> None:
        """在事件/快照同一事务内校验 owner 并续租，防止旧执行者继续写入。"""
        if not run.get("owner_instance"):
            return  # 兼容尚未分配 instance 的直接持久化调用。
        rowcount = self.execute(
            "UPDATE core_run_lease SET heartbeat_at = ? WHERE tenant_id = ? "
            "AND run_id = ? AND owner_instance = ?",
            (heartbeat_at, run["tenant_id"], run["run_id"], run["owner_instance"]),
            conn=conn,
        )
        if rowcount != 1:
            raise LeaseFenced(f"run lease lost: {run['run_id']}")
