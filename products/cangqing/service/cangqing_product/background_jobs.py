"""B7-2 产品后台任务治理（migration 076）。

提供统一任务事实源 ``background_job`` 的租约领取、失败退避重试、死信、
恢复扫描与状态审计（``background_job_event``）；``scheduler`` 只负责定时
触发/入队，Redis 不作为任务唯一状态，Agent Run 不纳入本平台。

使用方式：业务模块通过 ``enqueue_job`` 入队，维护循环或端点调用
``run_due_jobs`` 传入 ``handlers: dict[str, Callable]`` 执行；``recover_stale_jobs``
回收租约过期的 running 任务及 ``cleanup_job`` 遗留租约。
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

JOB_STATUSES = ("pending", "running", "succeeded", "failed", "dead_letter")
JOB_TYPES = (
    "notification_delivery",
    "notification_cleanup",
    "announcement_read_cleanup",
    "announcement_expire",
    "notification_archive",
    "analytics_daily_aggregate",
    "knowledge_ingest",
    "knowledge_index_cleanup",
    "knowledge_index_repair",
    "knowledge_index_rebuild",
    "knowledge_quality_check",
    "knowledge_image_extract",
    "knowledge_image_process",
    "knowledge_graph_extract",
    "billing_refund_recovery",
    "billing_refund_expire",
    "billing_outbox_relay",
)

_JOB_COLUMNS = (
    "job_id, tenant_id, job_type, biz_key, status, payload_json, run_at, "
    "lease_owner, lease_expires_at, attempts, max_attempts, last_error, "
    "dead_letter_at, dead_letter_reason, created_at, updated_at"
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = str(os.environ.get(name, "") or "").strip()
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def lease_seconds() -> int:
    return _env_int("CQ_BACKGROUND_JOB_LEASE_SECONDS", 300)


def max_attempts_default() -> int:
    return _env_int("CQ_BACKGROUND_JOB_MAX_ATTEMPTS", 5)


def _db(tenant: str) -> Any:
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant)


def _job_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    item = dict(zip(_JOB_COLUMNS.replace(" ", "").split(","), row))
    try:
        item["payload"] = json.loads(item.pop("payload_json") or "{}")
    except ValueError:
        item["payload"] = {}
    return item


def _record_event(
    db: Any,
    *,
    job_id: str,
    tenant_id: str,
    from_status: str,
    to_status: str,
    attempts: int,
    worker: str = "",
    detail: str = "",
) -> None:
    db.execute(
        "INSERT INTO background_job_event "
        "(event_id, job_id, tenant_id, from_status, to_status, attempts, worker, detail, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (
            uuid.uuid4().hex, job_id, tenant_id, from_status, to_status,
            int(attempts or 0), worker[:120], detail[:1000], _iso(),
        ),
    )


def enqueue_job(
    tenant: str,
    job_type: str,
    biz_key: str,
    payload: dict[str, Any] | None = None,
    *,
    run_at: datetime | None = None,
    max_attempts: int | None = None,
    db: Any = None,
) -> dict[str, Any]:
    """幂等入队：同一 ``(tenant, job_type, biz_key)`` 重复调用返回既有任务。"""
    database = db if db is not None else _db(tenant)
    now = _iso()
    existing = database.query(
        f"SELECT {_JOB_COLUMNS} FROM background_job "
        "WHERE tenant_id = ? AND job_type = ? AND biz_key = ? LIMIT 1",
        (tenant, job_type, biz_key),
    )
    if existing:
        return _job_dict(existing[0])
    job_id = uuid.uuid4().hex
    database.execute(
        "INSERT INTO background_job "
        "(job_id, tenant_id, job_type, biz_key, status, payload_json, run_at, "
        "lease_owner, lease_expires_at, attempts, max_attempts, last_error, "
        "dead_letter_at, dead_letter_reason, created_at, updated_at) "
        "VALUES (?,?,?,?, 'pending', ?, ?, '', NULL, 0, ?, '', NULL, '', ?, ?)",
        (
            job_id, tenant, job_type, biz_key,
            json.dumps(payload or {}, ensure_ascii=False, default=str),
            _iso(run_at or _now()),
            max(1, int(max_attempts or max_attempts_default())),
            now, now,
        ),
    )
    _record_event(
        database, job_id=job_id, tenant_id=tenant, from_status="",
        to_status="pending", attempts=0, detail="enqueue",
    )
    rows = database.query(
        f"SELECT {_JOB_COLUMNS} FROM background_job WHERE job_id = ?", (job_id,)
    )
    return _job_dict(rows[0])


def get_job(db: Any, tenant: str, job_id: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {_JOB_COLUMNS} FROM background_job "
        "WHERE job_id = ? AND tenant_id = ? LIMIT 1",
        (job_id, tenant),
    )
    return _job_dict(rows[0]) if rows else None


def list_jobs(
    db: Any,
    tenant: str,
    *,
    status: str = "",
    job_type: str = "",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    where = ["tenant_id = ?"]
    params: list[Any] = [tenant]
    if status:
        where.append("status = ?")
        params.append(status)
    if job_type:
        where.append("job_type = ?")
        params.append(job_type)
    clause = " AND ".join(where)
    total = int(db.query(f"SELECT COUNT(1) FROM background_job WHERE {clause}", tuple(params))[0][0])
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 100))
    rows = db.query(
        f"SELECT {_JOB_COLUMNS} FROM background_job WHERE {clause} "
        "ORDER BY created_at DESC LIMIT ? OFFSET ?",
        tuple(params) + (page_size, (page - 1) * page_size),
    )
    return {
        "items": [_job_dict(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def _finish_job(
    db: Any,
    job: dict[str, Any],
    *,
    status: str,
    worker: str,
    error: str = "",
    detail: str = "",
    run_at: datetime | None = None,
) -> None:
    db.execute(
        "UPDATE background_job SET status = ?, last_error = ?, lease_owner = '', "
        "lease_expires_at = NULL, run_at = ?, dead_letter_at = CASE WHEN ? = 'dead_letter' "
        "THEN ? ELSE dead_letter_at END, "
        "dead_letter_reason = CASE WHEN ? = 'dead_letter' THEN ? ELSE dead_letter_reason END, "
        "updated_at = ? WHERE job_id = ? AND tenant_id = ? AND status = 'running'",
        (
            status, (error or "")[:2000], _iso(run_at or _now()),
            status, _iso(), status, (error or "达到最大重试次数")[:500],
            _iso(), job["job_id"], job["tenant_id"],
        ),
    )
    _record_event(
        db, job_id=job["job_id"], tenant_id=job["tenant_id"],
        from_status="running", to_status=status, attempts=job["attempts"],
        worker=worker, detail=detail or (error[:400] if error else status),
    )


def recover_stale_jobs(tenant: str, *, db: Any = None, limit: int = 50) -> dict[str, int]:
    """恢复扫描：租约过期的 running 任务回到 pending 或进入死信。

    同时回收 ``cleanup_job``（B2）遗留的过期租约，保持与统一任务平台一致。
    """
    database = db if db is not None else _db(tenant)
    now = _now()
    now_iso = _iso(now)
    result = {"recovered": 0, "dead_letter": 0, "cleanup_recovered": 0}
    stale = database.query(
        f"SELECT {_JOB_COLUMNS} FROM background_job "
        "WHERE tenant_id = ? AND status = 'running' AND lease_expires_at IS NOT NULL "
        "AND lease_expires_at <= ? ORDER BY lease_expires_at LIMIT ?",
        (tenant, now_iso, max(1, min(int(limit or 50), 200))),
    )
    for row in stale:
        job = _job_dict(row)
        can_retry = int(job["attempts"] or 0) < int(job["max_attempts"] or 5)
        to_status = "pending" if can_retry else "dead_letter"
        database.execute(
            "UPDATE background_job SET status = ?, lease_owner = '', lease_expires_at = NULL, "
            "run_at = ?, dead_letter_at = CASE WHEN ? = 'dead_letter' THEN ? ELSE dead_letter_at END, "
            "dead_letter_reason = CASE WHEN ? = 'dead_letter' THEN ? ELSE dead_letter_reason END, "
            "updated_at = ? WHERE job_id = ? AND status = 'running'",
            (
                to_status, now_iso, to_status, now_iso, to_status,
                "租约过期且达到最大重试次数", now_iso, job["job_id"],
            ),
        )
        _record_event(
            database, job_id=job["job_id"], tenant_id=tenant,
            from_status="running", to_status=to_status, attempts=job["attempts"],
            detail="lease_expired_recovery",
        )
        result["recovered" if can_retry else "dead_letter"] += 1

    # cleanup_job 租约回收（B2 最小 worker 遗留任务）
    try:
        stale_cleanup = database.query(
            "SELECT id, attempts, max_attempts FROM cleanup_job "
            "WHERE tenant_id = ? AND status = 'running' AND lease_expires_at IS NOT NULL "
            "AND lease_expires_at <= ? LIMIT ?",
            (tenant, now_iso, max(1, min(int(limit or 50), 200))),
        )
        for job_id, attempts, max_attempts in stale_cleanup:
            retry = int(attempts or 0) < int(max_attempts or 5)
            database.execute(
                "UPDATE cleanup_job SET status = ?, lease_owner = '', lease_expires_at = NULL, "
                "run_at = ?, last_error = ?, updated_at = ? "
                "WHERE id = ? AND status = 'running'",
                (
                    "pending" if retry else "failed",
                    now_iso if retry else "",
                    "" if retry else "租约过期且达到最大重试次数",
                    now_iso, job_id,
                ),
            )
            result["cleanup_recovered"] += 1
    except Exception:  # noqa: BLE001 - cleanup_job 未迁移时跳过
        pass
    return result


def claim_due_jobs(
    tenant: str,
    *,
    db: Any = None,
    limit: int = 20,
    worker: str | None = None,
) -> list[dict[str, Any]]:
    """领取到期任务并加租约；条件更新保证并发下单领取者。"""
    database = db if db is not None else _db(tenant)
    owner = worker or f"bg-{uuid.uuid4().hex[:8]}"
    now = _now()
    now_iso = _iso(now)
    lease_until = _iso(now + timedelta(seconds=lease_seconds()))
    claimed: list[dict[str, Any]] = []
    with database.transaction():
        due = database.query(
            "SELECT job_id FROM background_job "
            "WHERE tenant_id = ? AND status = 'pending' AND (run_at IS NULL OR run_at <= ?) "
            "ORDER BY run_at LIMIT ?",
            (tenant, now_iso, max(1, min(int(limit or 20), 100))),
        )
        for (job_id,) in due:
            cur = database.execute(
                "UPDATE background_job SET status = 'running', lease_owner = ?, "
                "lease_expires_at = ?, attempts = attempts + 1, updated_at = ? "
                "WHERE job_id = ? AND tenant_id = ? AND status = 'pending' "
                "AND (run_at IS NULL OR run_at <= ?)",
                (owner, lease_until, now_iso, job_id, tenant, now_iso),
            )
            if getattr(cur, "rowcount", 0) != 1:
                continue
            rows = database.query(
                f"SELECT {_JOB_COLUMNS} FROM background_job WHERE job_id = ?", (job_id,)
            )
            job = _job_dict(rows[0])
            _record_event(
                database, job_id=job_id, tenant_id=tenant,
                from_status="pending", to_status="running", attempts=job["attempts"],
                worker=owner, detail="lease_claim",
            )
            claimed.append(job)
    return claimed


def finish_job(
    db: Any,
    job: dict[str, Any],
    *,
    error: str = "",
    worker: str = "",
    detail: str = "",
) -> str:
    """根据执行结果完成任务：失败按退避重试，达上限进入死信。"""
    if not error:
        _finish_job(db, job, status="succeeded", worker=worker, detail=detail or "completed")
        return "succeeded"
    attempts = int(job["attempts"] or 0)
    max_attempts = int(job["max_attempts"] or max_attempts_default())
    if attempts < max_attempts:
        interval = 0
        try:
            interval = int((job.get("payload") or {}).get("retry_interval_seconds") or 0)
        except (TypeError, ValueError):
            interval = 0
        backoff = timedelta(seconds=interval) if interval > 0 else timedelta(minutes=2 * attempts)
        _finish_job(
            db, job, status="pending", worker=worker, error=error,
            detail="retry_scheduled", run_at=_now() + backoff,
        )
        return "pending"
    _finish_job(
        db, job, status="dead_letter", worker=worker, error=error,
        detail="dead_letter",
    )
    return "dead_letter"


def replay_dead_letter_job(db: Any, tenant: str, job_id: str) -> dict[str, Any] | None:
    """死信人工重放：仅允许 dead_letter 状态，重置重试计数并立即入队。"""
    job = get_job(db, tenant, job_id)
    if job is None or job["status"] != "dead_letter":
        return None
    now_iso = _iso()
    db.execute(
        "UPDATE background_job SET status = 'pending', attempts = 0, last_error = '', "
        "run_at = ?, dead_letter_at = NULL, dead_letter_reason = '', updated_at = ? "
        "WHERE job_id = ? AND tenant_id = ? AND status = 'dead_letter'",
        (now_iso, now_iso, job_id, tenant),
    )
    _record_event(
        db, job_id=job_id, tenant_id=tenant, from_status="dead_letter",
        to_status="pending", attempts=0, detail="manual_replay",
    )
    return get_job(db, tenant, job_id)


def run_due_jobs(
    tenant: str,
    handlers: dict[str, Callable[[dict[str, Any]], None]],
    *,
    db: Any = None,
    limit: int = 20,
    worker: str | None = None,
) -> dict[str, int]:
    """扫描并执行到期任务；单个任务失败不影响其他任务。"""
    database = db if db is not None else _db(tenant)
    owner = worker or f"bg-{uuid.uuid4().hex[:8]}"
    summary = recover_stale_jobs(tenant, db=database)
    summary.update({"claimed": 0, "succeeded": 0, "retried": 0, "dead_letter": 0, "no_handler": 0})
    for job in claim_due_jobs(tenant, db=database, limit=limit, worker=owner):
        summary["claimed"] += 1
        handler = handlers.get(job["job_type"])
        if handler is None:
            result = finish_job(
                database, job, error=f"未注册任务处理器: {job['job_type']}", worker=owner,
            )
        else:
            error = ""
            try:
                handler(job["payload"] or {})
            except Exception as exc:  # noqa: BLE001 - 失败退避重试/死信
                error = str(exc)
            result = finish_job(database, job, error=error, worker=owner)
        summary[{"succeeded": "succeeded", "pending": "retried", "dead_letter": "dead_letter"}[result]] += 1
    return summary


def job_events(db: Any, job_id: str, tenant: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT event_id, from_status, to_status, attempts, worker, detail, created_at "
        "FROM background_job_event WHERE job_id = ? AND tenant_id = ? ORDER BY created_at",
        (job_id, tenant),
    )
    return [
        dict(zip(
            ("event_id", "from_status", "to_status", "attempts", "worker", "detail", "created_at"),
            row,
        ))
        for row in rows
    ]


def default_handlers(tenant: str, *, db: Any = None) -> dict[str, Callable[[dict[str, Any]], None]]:
    """统一业务 handler 注册表：通知/公告 + O5 知识加工/索引 + 经营日聚合。

    仅在调度/任务扫描时惰性组装，避免模块导入环。
    """
    handlers: dict[str, Callable[[dict[str, Any]], None]] = {}
    try:
        from cangqing_product.notifications import HANDLERS as notification_handlers

        handlers.update(notification_handlers)
    except Exception:  # noqa: BLE001 - 可选模块未就绪不影响其他任务
        logger.warning("加载通知类后台任务 handler 失败", exc_info=True)
    try:
        from cangqing_product.knowledge_ingestion import HANDLERS as knowledge_handlers

        handlers.update(knowledge_handlers)
    except Exception:  # noqa: BLE001
        logger.warning("加载知识加工后台任务 handler 失败", exc_info=True)
    try:
        from cangqing_product.knowledge_quality import HANDLERS as quality_handlers

        handlers.update(quality_handlers)
    except Exception:  # noqa: BLE001
        logger.warning("加载知识质量后台任务 handler 失败", exc_info=True)
    try:
        from cangqing_product.knowledge_images import HANDLERS as image_handlers

        handlers.update(image_handlers)
    except Exception:  # noqa: BLE001
        logger.warning("加载图片素材后台任务 handler 失败", exc_info=True)
    try:
        from cangqing_product.knowledge_graph import HANDLERS as graph_handlers

        handlers.update(graph_handlers)
    except Exception:  # noqa: BLE001
        logger.warning("加载知识图谱后台任务 handler 失败", exc_info=True)
    try:
        from cangqing_product import billing_refund

        def _refund_recovery(payload: dict[str, Any], _tenant: str = tenant, _db: Any = db) -> None:
            billing_refund.run_recovery_job(_tenant, payload, db=_db)

        def _refund_expire(payload: dict[str, Any], _tenant: str = tenant, _db: Any = db) -> None:
            billing_refund.run_expiry_job(_tenant, payload, db=_db)

        def _billing_outbox_relay(payload: dict[str, Any], _tenant: str = tenant, _conn: Any = db) -> None:
            if _conn is not None:
                target = _conn
            else:
                from cangqing_product.runtime.storage.db import Database

                target = Database(tenant_id=_tenant)
            billing_refund.run_outbox_relay(target, tenant_id=_tenant)

        handlers[billing_refund.JOB_TYPE_RECOVERY] = _refund_recovery
        handlers[billing_refund.JOB_TYPE_EXPIRE] = _refund_expire
        handlers[billing_refund.JOB_TYPE_OUTBOX_RELAY] = _billing_outbox_relay
    except Exception:  # noqa: BLE001
        logger.warning("加载退款/计费异常恢复后台任务 handler 失败", exc_info=True)
    try:
        from cangqing_product.user_analytics import aggregate_daily

        def _analytics(payload: dict[str, Any]) -> None:
            aggregate_daily(
                str(payload.get("stat_date") or ""),
                str(payload.get("tenant") or tenant),
                db=db,
            )

        handlers["analytics_daily_aggregate"] = _analytics
    except Exception:  # noqa: BLE001
        logger.debug("经营日聚合 handler 不可用", exc_info=True)
    return handlers


def run_due_for_tenant(tenant: str, *, db: Any = None, limit: int = 20) -> dict[str, int]:
    """扫描并执行指定租户到期的统一后台任务（供 Scheduler 维护循环调用）。"""
    database = db if db is not None else _db(tenant)
    return run_due_jobs(
        tenant, default_handlers(tenant, db=database), db=database, limit=limit,
    )


def due_tenants(db: Any, *, limit: int = 20) -> list[str]:
    """列出当前存在到期 pending 或租约过期 running 任务的租户（跨租户维护扫描用）。"""
    now_iso = _iso()
    rows = db.query(
        "SELECT DISTINCT tenant_id FROM background_job WHERE "
        "(status = 'pending' AND (run_at IS NULL OR run_at <= ?)) OR "
        "(status = 'running' AND lease_expires_at IS NOT NULL AND lease_expires_at <= ?) "
        "ORDER BY tenant_id LIMIT ?",
        (now_iso, now_iso, max(1, min(int(limit or 20), 100))),
    )
    return [str(row[0]) for row in rows if row and row[0]]
