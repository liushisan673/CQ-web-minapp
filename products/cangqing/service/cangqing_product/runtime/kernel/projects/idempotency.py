"""API 幂等记录（api_idempotency，§10.5）。"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from cangqing_product.runtime.kernel.projects import config
from cangqing_product.runtime.kernel.projects.errors import (
    IdempotencyConflict,
    IdempotencyInProgress,
    IdempotentReplay,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def request_fingerprint(
    *, operation: str, tenant_id: str, project_id: str,
    change_set_id: str | None = None, scope_digest: str = "",
    params: dict[str, Any] | None = None,
) -> str:
    payload = {
        "operation": operation,
        "tenant_id": tenant_id,
        "project_id": project_id,
        "change_set_id": change_set_id or "",
        "scope_digest": scope_digest,
        "params": params or {},
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _row_dict(row: tuple) -> dict[str, Any]:
    return {
        "id": str(row[0]), "status": row[1],
        "request_fingerprint": row[2], "response_status": row[3],
        "response_json": row[4], "expires_at": str(row[5]),
    }


def begin(
    db: Any, *, tenant_id: str, project_id: str, idempotency_key: str,
    operation: str, fingerprint: str, change_set_id: str | None = None,
    scope_digest: str = "",
) -> str:
    """登记 processing 记录；命中已完成返回 IdempotentReplay，处理中/冲突抛错。"""
    now = _now()
    now_iso = _iso(now)
    expires = _iso(now + timedelta(hours=config.idempotency_ttl_hours()))

    def _lookup() -> dict[str, Any] | None:
        rows = db.query(
            "SELECT id, status, request_fingerprint, response_status, response_json, expires_at "
            "FROM api_idempotency WHERE tenant_id = ? AND project_id = ? AND idempotency_key = ?",
            (tenant_id, project_id, idempotency_key),
        )
        return _row_dict(rows[0]) if rows else None

    existing = _lookup()
    if existing:
        if existing["expires_at"] <= now_iso:
            db.execute("DELETE FROM api_idempotency WHERE id = ?", (existing["id"],))
            existing = None
    if existing:
        if existing["request_fingerprint"] != fingerprint:
            raise IdempotencyConflict(
                "幂等键已用于不同的操作或参数，禁止复用",
                code="idempotency_conflict",
            )
        if existing["status"] == "processing":
            raise IdempotencyInProgress(
                "相同幂等键的请求正在处理中，请稍后重试获取首次结果",
                code="idempotency_in_progress",
            )
        try:
            body = json.loads(existing["response_json"] or "{}")
        except (TypeError, ValueError):
            body = {}
        raise IdempotentReplay(int(existing["response_status"] or 200), body)

    record_id = uuid.uuid4().hex
    try:
        db.execute(
            "INSERT INTO api_idempotency "
            "(id, tenant_id, project_id, idempotency_key, operation, change_set_id, "
            "scope_digest, request_fingerprint, status, created_at, expires_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                record_id, tenant_id, project_id, idempotency_key, operation,
                change_set_id, scope_digest, fingerprint, "processing", now_iso, expires,
            ),
        )
    except Exception:
        # 并发插入冲突：重新读取判定处理中/已完成
        existing = _lookup()
        if existing is None:
            raise
        if existing["request_fingerprint"] != fingerprint:
            raise IdempotencyConflict(
                "幂等键已用于不同的操作或参数，禁止复用",
                code="idempotency_conflict",
            )
        if existing["status"] == "processing":
            raise IdempotencyInProgress(
                "相同幂等键的请求正在处理中，请稍后重试获取首次结果",
                code="idempotency_in_progress",
            )
        try:
            body = json.loads(existing["response_json"] or "{}")
        except (TypeError, ValueError):
            body = {}
        raise IdempotentReplay(int(existing["response_status"] or 200), body)
    return record_id


def complete(
    db: Any, record_id: str | None, *, status_code: int, body: dict[str, Any],
    apply_id: str | None = None, review_id: str | None = None,
) -> None:
    if not record_id:
        return
    try:
        db.execute(
            "UPDATE api_idempotency SET status = 'completed', response_status = ?, "
            "response_json = ?, apply_id = ?, review_id = ? WHERE id = ?",
            (
                int(status_code),
                json.dumps(body, ensure_ascii=False, default=str),
                apply_id or body.get("apply_id"), review_id,
                record_id,
            ),
        )
    except Exception:
        pass


def abort(db: Any, record_id: str | None) -> None:
    if not record_id:
        return
    try:
        db.execute(
            "DELETE FROM api_idempotency WHERE id = ? AND status = 'processing'",
            (record_id,),
        )
    except Exception:
        pass


def cleanup_expired(db: Any, tenant_id: str | None = None) -> int:
    now_iso = _iso(_now())
    if tenant_id:
        cur = db.execute(
            "DELETE FROM api_idempotency WHERE tenant_id = ? AND expires_at <= ?",
            (tenant_id, now_iso),
        )
    else:
        cur = db.execute("DELETE FROM api_idempotency WHERE expires_at <= ?", (now_iso,))
    return int(getattr(cur, "rowcount", 0) or 0)
