"""知题计费退款业务闭环（migration 091）。

设计要点：
- 退款分轴表达：``review_status``（审核）、``payment_refund_status``（支付渠道退款）、
  ``credit_reclaim_status``（积分回收）、``status``（整体状态）；状态流转只允许白名单动作。
- 金额只由后端按套餐基础积分计算：``round(actual_paid * remaining_base / original_base, 2)``，
  使用 ``Decimal`` 与分（ROUND_HALF_UP）；赠送积分不进入退款金额。
- 申请即冻结该套餐剩余基础积分（``refund_credit_freeze``），冻结与申请同事务；
  审核拒绝/取消/超期解除冻结；支付明确失败解除冻结；结果不明/积分回收失败保持冻结；
  支付成功后正式回收被冻结积分；只有支付退款成功且积分回收完成才标记 ``completed``。
- 支付渠道通过适配器统一接口执行，退款单号 ``out_refund_no`` 作为渠道幂等标识复用；
  错误按错误码分类（可恢复/不可恢复/结果不明），结果不明优先按原单号查询，超时绝不新建退款请求。
- 自动恢复复用 ``background_job``（调度/重试/死信），有效期与恢复扫描由后台任务驱动；
  死信人工重试只重放恢复任务，不绕过正常积分回收/解冻逻辑。
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from cangqing_product import billing

REFUND_APPLICATION_TTL_DAYS = 7
REFUND_ORDER_WINDOW_DAYS = 365

#: 审核轴
REVIEW_PENDING = "pending"
REVIEW_APPROVED = "approved"
REVIEW_REJECTED = "rejected"
REVIEW_STATUSES = (REVIEW_PENDING, REVIEW_APPROVED, REVIEW_REJECTED)

#: 支付退款轴
PAYMENT_PENDING = "pending"
PAYMENT_PROCESSING = "processing"
PAYMENT_SUCCEEDED = "succeeded"
PAYMENT_FAILED = "failed"
PAYMENT_UNKNOWN = "unknown"
PAYMENT_STATUSES = (PAYMENT_PENDING, PAYMENT_PROCESSING, PAYMENT_SUCCEEDED, PAYMENT_FAILED, PAYMENT_UNKNOWN)

#: 积分回收轴
RECLAIM_PENDING = "pending"
RECLAIM_SUCCEEDED = "succeeded"
RECLAIM_SKIPPED = "skipped"
RECLAIM_FAILED = "failed"
RECLAIM_STATUSES = (RECLAIM_PENDING, RECLAIM_SUCCEEDED, RECLAIM_SKIPPED, RECLAIM_FAILED)

#: 整体状态
STATUS_PENDING_REVIEW = "pending_review"
STATUS_APPROVED = "approved"
STATUS_PROCESSING = "processing"
STATUS_PENDING_CONFIRM = "pending_confirm"
STATUS_FAILED = "failed"
STATUS_RECLAIM_FAILED = "reclaim_failed"
STATUS_COMPLETED = "completed"
STATUS_REJECTED = "rejected"
STATUS_CANCELLED = "cancelled"
STATUS_RESOLVED = "resolved"
STATUS_CLOSED = "closed"
STATUS_EXPIRED = "expired"
REFUND_STATUSES = (
    STATUS_PENDING_REVIEW, STATUS_APPROVED, STATUS_PROCESSING, STATUS_PENDING_CONFIRM,
    STATUS_FAILED, STATUS_RECLAIM_FAILED, STATUS_COMPLETED, STATUS_REJECTED,
    STATUS_CANCELLED, STATUS_EXPIRED,
)
TERMINAL_STATUSES = frozenset({STATUS_COMPLETED, STATUS_REJECTED, STATUS_CANCELLED, STATUS_EXPIRED})

#: 冻结轴
FREEZE_FROZEN = "frozen"
FREEZE_RECLAIMED = "reclaimed"
FREEZE_RELEASED = "released"

#: 状态机动作 → 允许的来源状态
_ACTION_FROM: dict[str, frozenset[str]] = {
    "approve": frozenset({STATUS_PENDING_REVIEW}),
    "reject": frozenset({STATUS_PENDING_REVIEW}),
    "cancel": frozenset({STATUS_PENDING_REVIEW, STATUS_APPROVED, STATUS_FAILED}),
    "expire": frozenset({STATUS_PENDING_REVIEW, STATUS_APPROVED, STATUS_FAILED}),
    "execute": frozenset({STATUS_APPROVED}),
    "retry": frozenset({
        STATUS_FAILED, STATUS_PROCESSING, STATUS_PENDING_CONFIRM, STATUS_RECLAIM_FAILED,
    }),
    "recover": frozenset({
        STATUS_FAILED, STATUS_PROCESSING, STATUS_PENDING_CONFIRM, STATUS_RECLAIM_FAILED,
    }),
}


def can_transition(current_status: str, action: str) -> bool:
    """状态机白名单：判断整体状态是否允许执行指定动作。"""
    return current_status in _ACTION_FROM.get(action, frozenset())


# ------------------------------------------------------------------ 错误分类
NONRECOVERABLE_ERROR_CODES = frozenset({
    "REFUND_NOT_ALLOWED", "REFUND_CLOSED", "BUSINESS_REJECTED", "REFUND_AMOUNT_EXCEEDED",
    "ORDER_NOT_REFUNDABLE", "USER_NOT_MATCH", "PARAM_INVALID", "INVALID_REQUEST",
})
RECOVERABLE_ERROR_CODES = frozenset({
    "CHANNEL_TEMPORARY_ERROR", "SYSTEM_ERROR", "SYSTEM_BUSY", "RATE_LIMITED",
    "CHANNEL_UNAVAILABLE", "CHANNEL_ADAPTER_UNAVAILABLE", "NETWORK_ERROR", "HTTP_5XX",
})
UNKNOWN_ERROR_CODES = frozenset({
    "RESULT_UNKNOWN", "TIMEOUT", "GATEWAY_TIMEOUT", "HTTP_TIMEOUT", "NO_RESPONSE",
})


def classify_channel_error(
    code: str = "", message: str = "", http_status: int | None = None,
) -> str:
    """按渠道错误码与业务语义分类：recoverable / nonrecoverable / unknown。

    未知错误默认 ``unknown``（进入结果待确认并保持冻结），不得直接解冻。
    HTTP 状态码只在错误码未命中时作为辅助判断，且 5xx/408/429 才归可恢复。
    """
    key = str(code or "").strip().upper()
    if key in NONRECOVERABLE_ERROR_CODES:
        return "nonrecoverable"
    if key in RECOVERABLE_ERROR_CODES:
        return "recoverable"
    if key in UNKNOWN_ERROR_CODES:
        return "unknown"
    if http_status is not None:
        try:
            status = int(http_status)
        except (TypeError, ValueError):
            status = 0
        if status in (408, 429) or status >= 500:
            return "recoverable"
        if 400 <= status < 500:
            return "nonrecoverable"
    return "unknown"


# ------------------------------------------------------------------ 退款字段
REFUND_COLUMNS = (
    "refund_id, refund_no, out_refund_no, order_id, payment_transaction_id, user_id, amount_cents, "
    "status, payment_refund_status, credit_reclaim_status, credit_reclaim_expected_micro, "
    "credit_reclaim_actual_micro, credit_reclaim_skipped_micro, credit_reclaim_tx_id, "
    "credit_reclaim_error, reason, reviewed_by, reviewed_at, created_at, updated_at, completed_at, "
    "origin, initiator, review_status, review_reason, reviewed_account_id, executed_by, "
    "executed_account_id, executed_at, execute_reason, freeze_id, idempotency_key, expires_at, "
    "closed_at, close_reason, active_lock, channel, channel_refund_no, channel_refund_status, "
    "channel_error_code, channel_error_message, channel_error_recoverable, channel_raw_json, "
    "query_attempts, next_query_at, "
    "recovery_attempts, last_recovery_error, recovery_exhausted, calc_base_granted_micro, "
    "calc_base_remaining_micro, calc_gift_remaining_micro, calc_paid_cents, calc_refundable_cents, "
    "calc_digest, calc_snapshot_json"
)

REFUND_FIELDS = tuple(name.strip() for name in REFUND_COLUMNS.split(","))


def _json_load(value: Any, default: Any) -> Any:
    try:
        return json.loads(str(value or "")) if isinstance(value, str) else (value if value is not None else default)
    except (ValueError, TypeError):
        return default


def refund_dict(row: Any) -> dict[str, Any]:
    data = dict(zip(REFUND_FIELDS, row))
    out: dict[str, Any] = {
        "refund_id": str(data["refund_id"]), "refund_no": str(data["refund_no"]),
        "out_refund_no": str(data["out_refund_no"]), "order_id": str(data["order_id"]),
        "payment_transaction_id": str(data["payment_transaction_id"]),
        "user_id": str(data["user_id"]),
        "amount_cents": int(data["amount_cents"]),
        "status": str(data["status"]),
        "review_status": str(data["review_status"]),
        "payment_refund_status": str(data["payment_refund_status"]),
        "credit_reclaim_status": str(data["credit_reclaim_status"]),
        "credit_reclaim_expected_micro": int(data["credit_reclaim_expected_micro"]),
        "credit_reclaim_actual_micro": int(data["credit_reclaim_actual_micro"]),
        "credit_reclaim_skipped_micro": int(data["credit_reclaim_skipped_micro"]),
        "credit_reclaim_tx_id": str(data["credit_reclaim_tx_id"]),
        "credit_reclaim_error": str(data["credit_reclaim_error"]),
        "reason": str(data["reason"]),
        "review_reason": str(data["review_reason"]),
        "reviewed_by": str(data["reviewed_by"]),
        "reviewed_at": str(data["reviewed_at"] or ""),
        "executed_by": str(data["executed_by"]),
        "executed_at": str(data["executed_at"] or ""),
        "execute_reason": str(data["execute_reason"]),
        "created_at": str(data["created_at"]), "updated_at": str(data["updated_at"]),
        "completed_at": str(data["completed_at"] or ""),
        "closed_at": str(data["closed_at"] or ""), "close_reason": str(data["close_reason"]),
        "expires_at": str(data["expires_at"] or ""),
        "origin": str(data["origin"]), "initiator": str(data["initiator"]),
        "initiator_account_id": str(data["reviewed_account_id"] if data["origin"] == "ops" else ""),
        "reviewed_account_id": str(data["reviewed_account_id"]),
        "executed_account_id": str(data["executed_account_id"]),
        "freeze_id": str(data["freeze_id"]),
        "idempotency_key": str(data["idempotency_key"]),
        "channel": str(data["channel"]),
        "channel_refund_no": str(data["channel_refund_no"]),
        "channel_refund_status": str(data["channel_refund_status"]),
        "channel_error_code": str(data["channel_error_code"]),
        "channel_error_message": str(data["channel_error_message"]),
        "channel_error_recoverable": bool(int(data["channel_error_recoverable"] or 0)),
        "channel_raw": _json_load(data["channel_raw_json"], {}),
        "query_attempts": int(data["query_attempts"]),
        "next_query_at": str(data["next_query_at"] or ""),
        "recovery_attempts": int(data["recovery_attempts"]),
        "last_recovery_error": str(data["last_recovery_error"]),
        "recovery_exhausted": bool(data["recovery_exhausted"]),
        "calc_base_granted_micro": int(data["calc_base_granted_micro"]),
        "calc_base_remaining_micro": int(data["calc_base_remaining_micro"]),
        "calc_gift_remaining_micro": int(data["calc_gift_remaining_micro"]),
        "calc_paid_cents": int(data["calc_paid_cents"]),
        "calc_refundable_cents": int(data["calc_refundable_cents"]),
        "calc_digest": str(data["calc_digest"]),
        "calc_snapshot": _json_load(data["calc_snapshot_json"], {}),
    }
    accepted = bool(out["channel_refund_no"]) or out["payment_refund_status"] in (
        PAYMENT_SUCCEEDED, PAYMENT_UNKNOWN, PAYMENT_PROCESSING,
    )
    out["can_cancel"] = (out["status"] in (STATUS_PENDING_REVIEW, STATUS_APPROVED, STATUS_FAILED)
                         and not accepted)
    return out


def _iso(offset_seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _uid() -> str:
    return uuid.uuid4().hex


def _parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _load_refund(db: Any, refund_id: str) -> dict[str, Any] | None:
    rows = db.query(f"SELECT {REFUND_COLUMNS} FROM refund_order WHERE refund_id = ?", (refund_id,))
    return refund_dict(rows[0]) if rows else None


def _load_refund_by_idem(db: Any, idem: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {REFUND_COLUMNS} FROM refund_order WHERE idempotency_key = ? OR refund_no = ? "
        "ORDER BY created_at LIMIT 1",
        (idem, idem),
    )
    return refund_dict(rows[0]) if rows else None


def _load_order(db: Any, order_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT order_id, out_trade_no, buyer_user_id, account_id, client_type, channel, package_id, "
        "package_snapshot_json, amount_cents, currency, status, created_at, paid_at, fulfilled_at "
        "FROM commerce_order WHERE order_id = ?",
        (order_id,),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "order_id": str(r[0]), "out_trade_no": str(r[1]), "buyer_user_id": str(r[2]),
        "account_id": str(r[3]), "client_type": str(r[4]), "channel": str(r[5]),
        "package_id": str(r[6]), "package_snapshot": _json_load(r[7], {}),
        "amount_cents": int(r[8]), "currency": str(r[9]), "status": str(r[10]),
        "created_at": str(r[11]), "paid_at": str(r[12] or ""),
        "fulfilled_at": str(r[13] or ""),
    }


def _load_freeze(db: Any, refund_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT freeze_id, refund_id, order_id, user_id, wallet_id, lot_id, base_micro, status, "
        "created_at, updated_at, released_at, reclaimed_at FROM refund_credit_freeze WHERE refund_id = ?",
        (refund_id,),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "freeze_id": str(r[0]), "refund_id": str(r[1]), "order_id": str(r[2]),
        "user_id": str(r[3]), "wallet_id": str(r[4]), "lot_id": str(r[5]),
        "base_micro": int(r[6]), "status": str(r[7]), "created_at": str(r[8]),
        "updated_at": str(r[9]), "released_at": str(r[10] or ""),
        "reclaimed_at": str(r[11] or ""),
    }


# ------------------------------------------------------------------ 通知/事件/审计
def _notify(
    db: Any, tenant_id: str, user_id: str, *, type_: str, title: str, body: str,
    link: str = "/billing", related_ref: str = "", dedupe_key: str = "",
) -> None:
    if not user_id or billing.billing_mode() == "off":
        return
    try:
        from cangqing_product.notifications import emit_notification

        emit_notification(
            tenant_id, user_id, title=title, body=body, type=type_, level="info",
            link=link, related_ref=related_ref, dedupe_key=dedupe_key,
            mandatory=True, db=db,
        )
    except Exception:  # noqa: BLE001 - 通知失败不影响资金与状态机
        pass


def _event(
    db: Any, refund_id: str, event_type: str, *, from_status: str = "", to_status: str = "",
    actor: str = "", reason: str = "", detail: dict[str, Any] | None = None,
) -> None:
    db.execute(
        "INSERT INTO refund_event (event_id, refund_id, event_type, from_status, to_status, "
        "actor, reason, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (f"rev-{_uid()}", refund_id, event_type, from_status[:64], to_status[:64],
         actor[:120], str(reason or "")[:500],
         json.dumps(detail or {}, ensure_ascii=False, default=str)[:4000], _iso()),
    )


def _system_audit(
    db: Any, *, action: str, refund_id: str, order_id: str = "", reason: str = "",
    before: Any = None, after: Any = None, result: str = "success", actor: str = "system:billing_refund",
) -> None:
    try:
        db.execute(
            "INSERT INTO billing_audit_log (audit_id, action, target_type, target_id, "
            "actor_account_id, actor_name, reason, before_json, after_json, result, "
            "request_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                _uid(), action, "refund_order", refund_id, "", actor[:120], str(reason or "")[:500],
                "" if before is None else json.dumps(before, ensure_ascii=False, default=str),
                "" if after is None else json.dumps(after, ensure_ascii=False, default=str),
                result, "", _iso(),
            ),
        )
    except Exception:  # noqa: BLE001 - 审计失败不阻断主流程
        pass


def refund_events(db: Any, refund_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT event_id, event_type, from_status, to_status, actor, reason, detail_json, created_at "
        "FROM refund_event WHERE refund_id = ? ORDER BY created_at, event_id",
        (refund_id,),
    )
    return [{
        "event_id": str(r[0]), "event_type": str(r[1]), "from_status": str(r[2]),
        "to_status": str(r[3]), "actor": str(r[4]), "reason": str(r[5]),
        "detail": _json_load(r[6], {}), "created_at": str(r[7]),
    } for r in rows]


def _rule_int(db: Any, key: str, default: int) -> int:
    try:
        return max(1, int(billing._rule_int(db, key, default)))
    except Exception:  # noqa: BLE001
        return default


# ------------------------------------------------------------------ 退款金额计算
def _package_credit_lots(db: Any, user_id: str, order_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    base_rows = db.query(
        "SELECT lot_id, wallet_id, account_id, granted_micro, remaining_micro, frozen_micro, status, "
        "COALESCE(credit_kind, '') FROM credit_lot "
        "WHERE user_id = ? AND source = 'PACKAGE' AND source_ref = ? "
        "ORDER BY created_at LIMIT 1",
        (user_id, order_id),
    )
    gift_rows = db.query(
        "SELECT lot_id, wallet_id, account_id, granted_micro, remaining_micro, frozen_micro, status, "
        "COALESCE(credit_kind, '') FROM credit_lot "
        "WHERE user_id = ? AND source = 'PACKAGE_GIFT' AND source_ref = ? "
        "ORDER BY created_at LIMIT 1",
        (user_id, order_id),
    )
    base = None
    if base_rows:
        r = base_rows[0]
        base = {
            "lot_id": str(r[0]), "wallet_id": str(r[1]), "account_id": str(r[2]),
            "granted_micro": int(r[3]), "remaining_micro": int(r[4]),
            "frozen_micro": int(r[5]), "status": str(r[6]),
        }
    gift = None
    if gift_rows:
        r = gift_rows[0]
        gift = {
            "lot_id": str(r[0]), "wallet_id": str(r[1]), "account_id": str(r[2]),
            "granted_micro": int(r[3]), "remaining_micro": int(r[4]),
            "frozen_micro": int(r[5]), "status": str(r[6]),
        }
    return base, gift


def _latest_payment_transaction(db: Any, order_id: str) -> str:
    rows = db.query(
        "SELECT transaction_id FROM payment_transaction WHERE order_id = ? AND status = 'success' "
        "ORDER BY created_at DESC LIMIT 1",
        (order_id,),
    )
    return str(rows[0][0]) if rows else ""


def compute_refund_quote(
    db: Any, order: dict[str, Any], *, exclude_refund_id: str = "",
) -> dict[str, Any]:
    """后端权威可退款计算（人民币分，Decimal 四舍五入到分）。

    ``remaining_base_micro`` = 基础积分批次剩余 + 本退款单已冻结的基础积分（执行复核时
    排除自身冻结重新计算），赠送积分不进入金额计算。
    """
    user_id = order["buyer_user_id"]
    order_id = order["order_id"]
    paid = int(order["amount_cents"])
    base, gift = _package_credit_lots(db, user_id, order_id)
    freeze_add_back = 0
    freeze_row = None
    if exclude_refund_id:
        freeze_row = _load_freeze(db, exclude_refund_id)
        if freeze_row and freeze_row["status"] == FREEZE_FROZEN:
            freeze_add_back = freeze_row["base_micro"]
    base_granted = int(base["granted_micro"]) if base else 0
    base_remaining_lot = int(base["remaining_micro"]) if base else 0
    base_remaining = base_remaining_lot + freeze_add_back
    gift_remaining = int(gift["remaining_micro"]) if gift else 0
    already_rows = db.query(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM refund_order WHERE order_id = ? "
        "AND payment_refund_status = 'succeeded' AND refund_id <> ?",
        (order_id, exclude_refund_id),
    )
    already_refunded = int(already_rows[0][0]) if already_rows else 0
    paid_left = max(0, paid - already_refunded)
    tx_id = _latest_payment_transaction(db, order_id)

    reasons: list[str] = []
    refundable = 0
    status = "ok"
    unfulfilled = str(order["status"]) == "paid"
    if order["currency"] != "CNY":
        status, reasons = "not_refundable", ["仅支持 CNY 订单退款"]
    elif already_refunded > 0:
        status, reasons = "refund_not_refundable", ["退款成功后订单永久禁止重复退款"]
    elif order["status"] not in ("paid", "fulfilled", "partially_refunded"):
        status, reasons = "not_refundable", ["当前订单状态不支持退款申请"]
    else:
        created = _parse_dt(order["created_at"])
        if created is not None and (_now_dt() - created).days > REFUND_ORDER_WINDOW_DAYS:
            status, reasons = "refund_window_expired", ["订单超过 12 个月，不支持退款"]
        elif paid_left <= 0:
            status, reasons = "refund_not_refundable", ["订单已全额退款"]
        elif base_granted <= 0:
            if unfulfilled:
                # 已支付未履约（未发放积分）：无可回收积分，按实际支付金额原路退回
                refundable = paid_left
            else:
                status, reasons = "refund_not_refundable", ["套餐未发放基础积分，不支持退款"]
        elif base_remaining <= 0:
            status, reasons = "refund_not_refundable", ["剩余基础积分为 0，不支持退款申请"]
        else:
            raw = (Decimal(paid) * Decimal(base_remaining)) / Decimal(base_granted)
            rounded = int(raw.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            if rounded <= 0 and paid > 0:
                rounded = 1  # 最小 0.01 元
            refundable = min(rounded, paid_left)
            if refundable <= 0:
                status, reasons = "refund_not_refundable", ["可退款金额为 0，不支持退款申请"]

    digest_src = {
        "order_id": order_id, "order_status": str(order["status"]), "amount_cents": paid,
        "currency": order["currency"], "base_granted_micro": base_granted,
        "base_remaining_micro": base_remaining, "gift_remaining_micro": gift_remaining,
        "refundable_cents": refundable, "lot_id": base["lot_id"] if base else "",
        "payment_transaction_id": tx_id,
    }
    digest = hashlib.sha256(
        json.dumps(digest_src, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]
    return {
        "status": status,
        "detail": "，".join(reasons),
        "order_id": order_id,
        "order_status": str(order["status"]),
        "paid_cents": paid,
        "already_refunded_cents": already_refunded,
        "paid_left_cents": paid_left,
        "base_granted_micro": base_granted,
        "base_remaining_micro": base_remaining,
        "base_remaining_lot_micro": base_remaining_lot,
        "gift_remaining_micro": gift_remaining,
        "refundable_cents": refundable,
        "reclaim_expected_micro": base_remaining if base_granted > 0 else 0,
        "lot_id": base["lot_id"] if base else "",
        "gift_lot_id": gift["lot_id"] if gift else "",
        "wallet_id": base["wallet_id"] if base else "",
        "payment_transaction_id": tx_id,
        "digest": digest,
        "expires_rule": "申请后 7 天内需完成审核并使支付渠道受理，否则自动关闭并解除冻结",
    }


def refund_preview(db: Any, order_id: str) -> dict[str, Any]:
    order = _load_order(db, order_id)
    if order is None:
        return {"status": "not_found", "detail": "订单不存在"}
    quote = compute_refund_quote(db, order)
    active = db.query(
        "SELECT refund_id, status FROM refund_order WHERE order_id = ? AND active_lock = ? LIMIT 1",
        (order_id, order_id),
    )
    if active:
        quote["status"] = "refund_in_progress"
        quote["detail"] = "该订单存在处理中的退款申请"
        quote["active_refund_id"] = str(active[0][0])
        quote["active_refund_status"] = str(active[0][1])
    quote["order"] = {
        "order_id": order["order_id"], "out_trade_no": order["out_trade_no"],
        "status": order["status"], "amount_cents": order["amount_cents"],
        "currency": order["currency"], "channel": order["channel"],
        "package_snapshot": order["package_snapshot"], "paid_at": order["paid_at"],
        "created_at": order["created_at"], "user_id": order["buyer_user_id"],
        "account_id": order["account_id"],
    }
    return quote


# ------------------------------------------------------------------ 积分冻结核算
def _freeze_credits_inner(
    db: Any, *, refund_id: str, order: dict[str, Any], quote: dict[str, Any],
    actor: str, reason: str,
) -> str:
    """申请时冻结基础积分（须在事务内调用）；返回 freeze_id，0 积分返回空串。"""
    base = int(quote["base_remaining_micro"])
    lot_id = str(quote["lot_id"] or "")
    user_id = order["buyer_user_id"]
    if base <= 0 or not lot_id:
        return ""
    lot_rows = db.query(
        "SELECT wallet_id, account_id, remaining_micro FROM credit_lot WHERE lot_id = ?", (lot_id,),
    )
    if not lot_rows:
        raise RuntimeError("基础积分批次不存在，无法冻结")
    wallet_id, account_id = str(lot_rows[0][0]), str(lot_rows[0][1])
    now = _iso()
    cur = db.execute(
        "UPDATE credit_wallet SET available_micro = available_micro - ?, "
        "frozen_micro = frozen_micro + ?, updated_at = ? "
        "WHERE wallet_id = ? AND available_micro >= ?",
        (base, base, now, wallet_id, base),
    )
    if getattr(cur, "rowcount", 1) == 0:
        raise RuntimeError("可用积分不足，无法冻结")
    cur = db.execute(
        "UPDATE credit_lot SET remaining_micro = remaining_micro - ?, "
        "frozen_micro = frozen_micro + ? "
        "WHERE lot_id = ? AND status = 'active' AND remaining_micro >= ?",
        (base, base, lot_id, base),
    )
    if getattr(cur, "rowcount", 1) == 0:
        raise RuntimeError("基础积分批次剩余不足，无法冻结")
    freeze_id = f"frz-{_uid()}"
    db.execute(
        "INSERT INTO refund_credit_freeze (freeze_id, refund_id, order_id, user_id, wallet_id, "
        "lot_id, base_micro, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,'frozen',?,?)",
        (freeze_id, refund_id, order["order_id"], user_id, wallet_id, lot_id, base, now, now),
    )
    available, frozen, _status = billing._wallet(db, wallet_id)
    billing._append_transaction(
        db, account={"wallet_id": wallet_id, "account_id": account_id}, user_id=user_id,
        tx_type="REFUND_FREEZE", amount_micro=base, available_delta=-base, frozen_delta=base,
        balance_after=available, frozen_after=frozen, idempotency_key=f"freeze:{refund_id}",
        lot_id=lot_id, ref_type="refund_order", ref_id=refund_id, actor=actor,
        reason=reason or "退款申请冻结基础积分",
    )
    return freeze_id


def _release_freeze_inner(db: Any, refund_id: str, *, reason: str, actor: str) -> bool:
    """解除冻结：frozen → available（须在事务内调用）；幂等。"""
    freeze = _load_freeze(db, refund_id)
    if freeze is None or freeze["status"] != FREEZE_FROZEN:
        return False
    amount = freeze["base_micro"]
    now = _iso()
    if amount > 0:
        cur = db.execute(
            "UPDATE credit_wallet SET frozen_micro = frozen_micro - ?, "
            "available_micro = available_micro + ?, updated_at = ? "
            "WHERE wallet_id = ? AND frozen_micro >= ?",
            (amount, amount, now, freeze["wallet_id"], amount),
        )
        if getattr(cur, "rowcount", 1) == 0:
            raise RuntimeError("冻结余额不足，拒绝解除冻结")
        cur = db.execute(
            "UPDATE credit_lot SET frozen_micro = frozen_micro - ?, "
            "remaining_micro = remaining_micro + ? WHERE lot_id = ? AND frozen_micro >= ?",
            (amount, amount, freeze["lot_id"], amount),
        )
        if getattr(cur, "rowcount", 1) == 0:
            raise RuntimeError("批次冻结积分不足，拒绝解除冻结")
        available, frozen, _status = billing._wallet(db, freeze["wallet_id"])
        billing._append_transaction(
            db, account={"wallet_id": freeze["wallet_id"], "account_id": freeze["wallet_id"]},
            user_id=freeze["user_id"], tx_type="REFUND_UNFREEZE", amount_micro=amount,
            available_delta=amount, frozen_delta=-amount, balance_after=available,
            frozen_after=frozen, idempotency_key=f"unfreeze:{refund_id}",
            lot_id=freeze["lot_id"], ref_type="refund_order", ref_id=refund_id,
            actor=actor, reason=reason or "退款关闭解除积分冻结",
        )
    db.execute(
        "UPDATE refund_credit_freeze SET status = 'released', released_at = ?, updated_at = ? "
        "WHERE freeze_id = ? AND status = 'frozen'",
        (now, now, freeze["freeze_id"]),
    )
    return True


def _reclaim_freeze_inner(db: Any, refund_id: str, *, actor: str, reason: str) -> dict[str, Any]:
    """支付退款成功后回收被冻结的基础积分（须在事务内调用）；幂等、不产生负余额。"""
    freeze = _load_freeze(db, refund_id)
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    expected = int(refund["credit_reclaim_expected_micro"])
    if freeze is None:
        # 未发放积分的已支付订单：无积分可回收
        db.execute(
            "UPDATE refund_order SET credit_reclaim_status = 'succeeded', "
            "credit_reclaim_actual_micro = 0, credit_reclaim_skipped_micro = ?, "
            "credit_reclaim_error = '', recovery_attempts = recovery_attempts + 1, updated_at = ? "
            "WHERE refund_id = ?",
            (expected, _iso(), refund_id),
        )
        _event(db, refund_id, "CREDIT_RECLAIM_SKIPPED", actor=actor, reason=reason,
               detail={"expected_micro": expected})
        return {"status": "succeeded", "actual_micro": 0, "skipped_micro": expected}
    if freeze["status"] == FREEZE_RECLAIMED:
        return {"status": "succeeded", "actual_micro": int(refund["credit_reclaim_actual_micro"])}
    if freeze["status"] != FREEZE_FROZEN:
        raise RuntimeError("积分冻结已解除，无法回收")
    amount = min(int(freeze["base_micro"]), expected if expected > 0 else int(freeze["base_micro"]))
    now = _iso()
    tx_id = ""
    if amount > 0:
        cur = db.execute(
            "UPDATE credit_wallet SET frozen_micro = frozen_micro - ?, "
            "lifetime_refund_micro = lifetime_refund_micro + ?, updated_at = ? "
            "WHERE wallet_id = ? AND frozen_micro >= ?",
            (amount, amount, now, freeze["wallet_id"], amount),
        )
        if getattr(cur, "rowcount", 1) == 0:
            raise RuntimeError("冻结余额不足，拒绝回收")
        cur = db.execute(
            "UPDATE credit_lot SET frozen_micro = frozen_micro - ?, "
            "status = CASE WHEN remaining_micro = 0 AND frozen_micro - ? = 0 THEN 'depleted' ELSE status END "
            "WHERE lot_id = ? AND frozen_micro >= ?",
            (amount, amount, freeze["lot_id"], amount),
        )
        if getattr(cur, "rowcount", 1) == 0:
            raise RuntimeError("批次冻结积分不足，拒绝回收")
        available, frozen, _status = billing._wallet(db, freeze["wallet_id"])
        acct = db.query("SELECT account_id FROM billing_account WHERE user_id = ?", (freeze["user_id"],))
        account_id = str(acct[0][0]) if acct else ""
        tx_id = billing._append_transaction(
            db, account={"wallet_id": freeze["wallet_id"], "account_id": account_id},
            user_id=freeze["user_id"], tx_type="REFUND_RECLAIM", amount_micro=-amount,
            available_delta=0, frozen_delta=-amount, balance_after=available, frozen_after=frozen,
            idempotency_key=f"reclaim:{refund_id}", lot_id=freeze["lot_id"],
            ref_type="refund_order", ref_id=refund_id, actor=actor, reason="退款积分回收",
        )
    db.execute(
        "UPDATE refund_credit_freeze SET status = 'reclaimed', reclaimed_at = ?, updated_at = ? "
        "WHERE freeze_id = ? AND status = 'frozen'",
        (now, now, freeze["freeze_id"]),
    )
    db.execute(
        "UPDATE refund_order SET credit_reclaim_status = 'succeeded', "
        "credit_reclaim_actual_micro = ?, credit_reclaim_skipped_micro = ?, "
        "credit_reclaim_tx_id = ?, credit_reclaim_error = '', "
        "recovery_attempts = recovery_attempts + 1, updated_at = ? WHERE refund_id = ?",
        (amount, max(0, expected - amount), tx_id, now, refund_id),
    )
    _event(db, refund_id, "CREDIT_RECLAIM_SUCCEEDED", actor=actor, reason=reason,
           detail={"actual_micro": amount, "expected_micro": expected, "tx_id": tx_id})
    return {"status": "succeeded", "actual_micro": amount, "tx_id": tx_id}


# ------------------------------------------------------------------ 支付渠道退款适配层
MOCK_REFUND_MODES = frozenset({"success", "recoverable_fail", "nonrecoverable_fail", "unknown", "processing"})


def _mock_refund_mode() -> str:
    mode = str(os.environ.get("CQ_BILLING_MOCK_REFUND_MODE", "success") or "success").strip().lower()
    return mode if mode in MOCK_REFUND_MODES else "success"


def _channel_available(db: Any, channel: str) -> bool:
    from cangqing_product import billing_commerce as commerce

    return bool(commerce.channel_available(db, channel))


def channel_create_refund(db: Any, *, channel: str, refund: dict[str, Any]) -> dict[str, Any]:
    """统一退款渠道接口：发起退款。返回值 status ∈ succeeded/failed/processing/unknown。"""
    out_refund_no = str(refund["out_refund_no"])
    channel = str(channel or "mock")
    if channel != "mock":
        # 真实渠道（微信/支付宝）尚未接入真实生产能力：明确返回未开通，不伪造成功
        return {
            "status": "failed", "recoverable": True, "error_code": "CHANNEL_UNAVAILABLE",
            "error_message": "支付渠道尚未开通真实退款生产能力（需商户凭据与渠道适配实现）",
            "channel_refund_no": "", "raw": {"channel": channel, "implemented": False},
        }
    if not _channel_available(db, "mock"):
        return {
            "status": "failed", "recoverable": True, "error_code": "CHANNEL_UNAVAILABLE",
            "error_message": "支付渠道暂未开通或未启用",
            "channel_refund_no": "", "raw": {"channel": "mock", "available": False},
        }
    mode = _mock_refund_mode()
    channel_refund_no = f"MOCKRF-{out_refund_no}"
    raw = {"channel": "mock", "mode": mode, "out_refund_no": out_refund_no,
           "amount_cents": int(refund["amount_cents"])}
    if mode == "success":
        return {"status": "succeeded", "channel_refund_no": channel_refund_no,
                "error_code": "", "error_message": "", "raw": raw}
    if mode == "recoverable_fail":
        return {"status": "failed", "recoverable": True, "error_code": "CHANNEL_TEMPORARY_ERROR",
                "error_message": "渠道暂时不可用（测试替身模拟可恢复失败）",
                "channel_refund_no": "", "raw": raw}
    if mode == "nonrecoverable_fail":
        return {"status": "failed", "recoverable": False, "error_code": "REFUND_NOT_ALLOWED",
                "error_message": "渠道业务拒绝退款（测试替身模拟不可恢复失败）",
                "channel_refund_no": "", "raw": raw}
    if mode == "processing":
        return {"status": "processing", "channel_refund_no": channel_refund_no,
                "error_code": "", "error_message": "", "raw": raw}
    return {"status": "unknown", "channel_refund_no": channel_refund_no,
            "error_code": "RESULT_UNKNOWN", "error_message": "渠道响应超时/丢失，结果待确认",
            "raw": raw}


def channel_query_refund(db: Any, *, channel: str, refund: dict[str, Any]) -> dict[str, Any]:
    """统一退款渠道接口：按原退款单号查询退款结果（不创建新请求）。"""
    out_refund_no = str(refund["out_refund_no"])
    channel = str(channel or "mock")
    if channel != "mock":
        return {
            "status": "unknown", "recoverable": None, "error_code": "CHANNEL_UNAVAILABLE",
            "error_message": "支付渠道暂未开通结果查询能力",
            "channel_refund_no": str(refund.get("channel_refund_no") or ""), "raw": {"channel": channel},
        }
    if not _channel_available(db, "mock"):
        # 渠道不可用时无法查询结果：保持待确认，不判定失败也不解冻
        return {
            "status": "unknown", "error_code": "CHANNEL_UNAVAILABLE",
            "error_message": "支付渠道暂未启用，无法查询退款结果",
            "channel_refund_no": str(refund.get("channel_refund_no") or ""), "raw": {"channel": "mock"},
        }
    mode = _mock_refund_mode()
    channel_refund_no = str(refund.get("channel_refund_no") or f"MOCKRF-{out_refund_no}")
    raw = {"channel": "mock", "query_mode": mode, "out_refund_no": out_refund_no}
    if mode == "success":
        return {"status": "succeeded", "channel_refund_no": channel_refund_no,
                "error_code": "", "error_message": "", "raw": raw}
    if mode == "recoverable_fail":
        return {"status": "failed", "recoverable": True, "error_code": "CHANNEL_TEMPORARY_ERROR",
                "error_message": "渠道查询返回可恢复失败", "channel_refund_no": "",
                "raw": raw}
    if mode == "nonrecoverable_fail":
        return {"status": "failed", "recoverable": False, "error_code": "REFUND_NOT_ALLOWED",
                "error_message": "渠道查询确认业务拒绝退款", "channel_refund_no": "",
                "raw": raw}
    if mode == "processing":
        return {"status": "processing", "channel_refund_no": channel_refund_no,
                "error_code": "", "error_message": "", "raw": raw}
    return {"status": "unknown", "channel_refund_no": channel_refund_no,
            "error_code": "RESULT_UNKNOWN", "error_message": "渠道结果仍不明确",
            "raw": raw}


# ------------------------------------------------------------------ 创建退款申请
def _start_expiry(now: datetime | None = None) -> str:
    return ((now or _now_dt()) + timedelta(days=REFUND_APPLICATION_TTL_DAYS)).isoformat()


def create_refund(
    db: Any, *, user_id: str, order_id: str, amount_cents: int | None, reason: str,
    idempotency_key: str = "", tenant_id: str = "default", origin: str = "user",
    actor: str = "", account_id: str = "", expected_digest: str = "",
) -> dict[str, Any]:
    """创建退款申请（用户申请立即冻结基础积分；运营直接发起亦同一核心逻辑）。

    - 金额只由后端计算；客户端传入金额仅用于校验：大于可退金额返回
      ``refund_exceeds_refundable``，小于可退金额返回 ``refund_partial_not_supported``。
    - 申请与冻结同一事务；同订单仅一笔有效申请（服务层 + 数据库唯一索引）。
    """
    order = _load_order(db, order_id)
    if order is None:
        return {"status": "not_found", "detail": "订单不存在"}
    if origin == "user" and order["buyer_user_id"] != user_id:
        return {"status": "not_found", "detail": "订单不存在"}
    user_id = order["buyer_user_id"]
    idem = str(idempotency_key or "").strip()[:128]
    if idem:
        existing = _load_refund_by_idem(db, idem)
        if existing:
            return {"status": "duplicate", "refund": existing}
    active = db.query(
        "SELECT refund_id, status FROM refund_order WHERE order_id = ? AND active_lock = ? LIMIT 1",
        (order_id, order_id),
    )
    if active:
        return {"status": "refund_in_progress", "detail": "同一订单仅允许一笔有效退款申请",
                "active_refund_id": str(active[0][0])}
    quote = compute_refund_quote(db, order)
    if quote["status"] != "ok":
        return {
            **quote,
            "max_refundable_cents": quote.get("refundable_cents", 0),
        }
    refundable = int(quote["refundable_cents"])
    if amount_cents is not None:
        requested = int(amount_cents)
        if requested > refundable:
            return {"status": "refund_exceeds_refundable", "max_refundable_cents": refundable,
                    "detail": "申请金额超过后端计算的可退款金额（仅支持一次性退还当前可退款金额）"}
        if requested != refundable:
            return {"status": "refund_partial_not_supported", "max_refundable_cents": refundable,
                    "detail": "每个套餐订单只允许一次性退完当前可退款金额，不支持指定部分退款"}
    if expected_digest and expected_digest != quote["digest"]:
        return {"status": "preview_changed", "preview": quote,
                "detail": "可退款数据已变化，请重新确认后发起"}
    now_dt = _now_dt()
    now = now_dt.isoformat()
    refund_id = f"ref-{_uid()}"
    refund_no = f"RF{now_dt.strftime('%Y%m%d%H%M%S')}{_uid()[:10].upper()}"
    out_refund_no = f"OR{_uid()[:24].upper()}"
    is_ops = origin == "ops"
    status = STATUS_APPROVED if is_ops else STATUS_PENDING_REVIEW
    review_status = REVIEW_APPROVED if is_ops else REVIEW_PENDING
    reviewer = (actor or "ops")[:64] if is_ops else ""
    reviewed_at = now if is_ops else None
    reviewed_account = account_id if is_ops else ""
    snapshot = dict(quote)
    snapshot["snapshot_at"] = now
    try:
        with db.transaction():
            db.execute(
                "INSERT INTO refund_order (refund_id, refund_no, out_refund_no, order_id, "
                "payment_transaction_id, user_id, amount_cents, status, payment_refund_status, "
                "credit_reclaim_status, credit_reclaim_expected_micro, reason, reviewed_by, "
                "reviewed_at, created_at, updated_at, origin, initiator, review_status, "
                "review_reason, reviewed_account_id, idempotency_key, expires_at, active_lock, "
                "channel, calc_base_granted_micro, calc_base_remaining_micro, "
                "calc_gift_remaining_micro, calc_paid_cents, calc_refundable_cents, calc_digest, "
                "calc_snapshot_json) "
                "VALUES (?,?,?,?,?,?,?,?, 'pending', 'pending', ?, ?,?,?,?,?,?,?,?,?,?,?,?,?,?, "
                "?,?,?,?,?,?,?)",
                (
                    refund_id, idem or refund_no, out_refund_no, order_id,
                    quote["payment_transaction_id"], user_id, refundable, status,
                    int(quote["reclaim_expected_micro"]), str(reason or "")[:500],
                    reviewer, reviewed_at, now, now, "ops" if is_ops else "user",
                    (actor or user_id)[:120] if not is_ops else actor[:120],
                    review_status, "", reviewed_account, idem, _start_expiry(now_dt),
                    order_id, str(order["channel"] or "mock"),
                    int(quote["base_granted_micro"]), int(quote["base_remaining_micro"]),
                    int(quote["gift_remaining_micro"]), int(quote["paid_cents"]),
                    refundable, str(quote["digest"]),
                    json.dumps(snapshot, ensure_ascii=False, default=str),
                ),
            )
            _event(
                db, refund_id, "REFUND_SUBMITTED" if not is_ops else "REFUND_INITIATED_BY_OPS",
                to_status=status, actor=actor or user_id,
                reason=str(reason or ""),
                detail={
                    "origin": "ops" if is_ops else "user",
                    "amount_cents": refundable,
                    "base_remaining_micro": quote["base_remaining_micro"],
                    "digest": quote["digest"],
                },
            )
            freeze_id = _freeze_credits_inner(
                db, refund_id=refund_id, order=order, quote=quote,
                actor=actor or (f"consumer:{user_id}" if not is_ops else "ops"),
                reason=f"退款申请冻结基础积分：{str(reason or '')[:200]}",
            )
            if freeze_id:
                db.execute(
                    "UPDATE refund_order SET freeze_id = ?, updated_at = ? WHERE refund_id = ?",
                    (freeze_id, _iso(), refund_id),
                )
                _event(db, refund_id, "CREDIT_FROZEN", actor=actor or user_id,
                       detail={"freeze_id": freeze_id,
                               "base_micro": int(quote["base_remaining_micro"])})
    except Exception as exc:  # noqa: BLE001 - 唯一索引/并发冲突
        if idem:
            existing = _load_refund_by_idem(db, idem)
            if existing:
                return {"status": "duplicate", "refund": existing}
        active = db.query(
            "SELECT refund_id, status FROM refund_order WHERE order_id = ? AND active_lock = ? LIMIT 1",
            (order_id, order_id),
        )
        if active:
            return {"status": "refund_in_progress", "detail": "同一订单仅允许一笔有效退款申请",
                    "active_refund_id": str(active[0][0])}
        existing = _load_refund(db, refund_id)
        if existing:
            raise
        return {"status": "refund_changed",
                "detail": f"积分或订单数据已变化，请重新发起：{type(exc).__name__}"}
    refund = _load_refund(db, refund_id)
    assert refund is not None
    _notify(
        db, tenant_id, user_id, type_="refund_submitted",
        title="退款申请已提交" if not is_ops else "退款已发起",
        body=(f"退款单 {refund['refund_no']} 已提交，待运营审核；预计退款 "
              f"¥{refundable / 100:.2f}，待回收基础积分 {int(quote['base_remaining_micro'])}。"
              if not is_ops else
              f"运营已为订单 {order_id} 发起退款（退款单 {refund['refund_no']}），"
              f"金额 ¥{refundable / 100:.2f}，待回收基础积分 {int(quote['base_remaining_micro'])}。"),
        related_ref=refund_id, dedupe_key=f"refund_submitted:{refund_id}",
    )
    return {
        "status": "created", "refund": refund,
        "max_refundable_cents": refundable,
        "preview": quote,
        "estimate_note": "退款金额由后端按未消费基础积分计算，以最终执行结果为准；申请有效期 7 天",
    }


# ------------------------------------------------------------------ 审核 / 拒绝 / 取消 / 过期
def approve_refund(
    db: Any, refund_id: str, *, actor: str, account_id: str = "", reason: str = "",
    tenant_id: str = "default",
) -> dict[str, Any]:
    """审核通过（仅审核动作，不执行支付退款；支付退款需执行权限单独触发）。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if not can_transition(refund["status"], "approve"):
        return {"status": "not_pending", "detail": "仅待审核退款可审核通过",
                "current_status": refund["status"]}
    if refund["expires_at"] and _parse_dt(refund["expires_at"]) and _parse_dt(refund["expires_at"]) <= _now_dt():
        expired = expire_refund_application(db, refund_id, reason="超过 7 天有效期自动关闭",
                                            tenant_id=tenant_id, actor="system:expiry")
        return {"status": "refund_expired", "detail": "退款申请已超过 7 天有效期并关闭",
                "refund": expired.get("refund")}
    now = _iso()
    cur = db.execute(
        "UPDATE refund_order SET status = ?, review_status = ?, reviewed_by = ?, reviewed_at = ?, "
        "review_reason = ?, reviewed_account_id = ?, updated_at = ? "
        "WHERE refund_id = ? AND status = ?",
        (STATUS_APPROVED, REVIEW_APPROVED, actor[:64], now, str(reason or "")[:500],
         account_id[:64], now, refund_id, STATUS_PENDING_REVIEW),
    )
    if getattr(cur, "rowcount", 1) == 0:
        return {"status": "conflict", "detail": "退款状态已被其他操作变更"}
    _event(db, refund_id, "REFUND_APPROVED", from_status=refund["status"], to_status=STATUS_APPROVED,
           actor=actor, reason=reason)
    _system_audit(db, action="billing.refund.review.approve", refund_id=refund_id,
                  order_id=refund["order_id"], reason=reason,
                  before={"status": refund["status"]}, after={"status": STATUS_APPROVED},
                  actor=actor or "ops")
    _notify(
        db, tenant_id, refund["user_id"], type_="refund_approved", title="退款申请已通过审核",
        body=f"退款单 {refund['refund_no']} 已通过审核，退款金额 ¥{refund['amount_cents'] / 100:.2f}，"
             f"将进入支付渠道退款流程。",
        related_ref=refund_id, dedupe_key=f"refund_approved:{refund_id}",
    )
    return {"status": "approved", "refund_id": refund_id, "review_status": REVIEW_APPROVED}


def reject_refund(
    db: Any, refund_id: str, *, actor: str, account_id: str = "", reason: str = "",
    tenant_id: str = "default",
) -> dict[str, Any]:
    """审核拒绝（必须填写原因）：解除冻结，保留历史申请。"""
    text = str(reason or "").strip()
    if not text:
        return {"status": "reason_required", "detail": "拒绝退款必须填写原因"}
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if not can_transition(refund["status"], "reject"):
        return {"status": "not_pending", "detail": "仅待审核退款可驳回",
                "current_status": refund["status"]}
    now = _iso()
    try:
        with db.transaction():
            cur = db.execute(
                "UPDATE refund_order SET status = ?, review_status = ?, reviewed_by = ?, "
                "reviewed_at = ?, review_reason = ?, reviewed_account_id = ?, closed_at = ?, "
                "close_reason = ?, active_lock = '', updated_at = ? "
                "WHERE refund_id = ? AND status = ?",
                (STATUS_REJECTED, REVIEW_REJECTED, actor[:64], now, text[:500],
                 account_id[:64], now, text[:500], now, refund_id, STATUS_PENDING_REVIEW),
            )
            if getattr(cur, "rowcount", 1) == 0:
                return {"status": "conflict", "detail": "退款状态已被其他操作变更"}
            unfrozen = _release_freeze_inner(db, refund_id, reason=f"审核拒绝：{text[:200]}", actor=actor or "ops")
            _event(db, refund_id, "REFUND_REJECTED", from_status=refund["status"],
                   to_status=STATUS_REJECTED, actor=actor, reason=text,
                   detail={"freeze_released": unfrozen})
    except Exception as exc:  # noqa: BLE001
        return {"status": "conflict", "detail": f"解除冻结失败：{type(exc).__name__}"}
    _system_audit(db, action="billing.refund.review.reject", refund_id=refund_id,
                  order_id=refund["order_id"], reason=text,
                  before={"status": refund["status"]}, after={"status": STATUS_REJECTED},
                  actor=actor or "ops")
    _notify(
        db, tenant_id, refund["user_id"], type_="refund_rejected", title="退款申请已驳回",
        body=f"退款单 {refund['refund_no']} 已被驳回，原因：{text[:200]}。积分冻结已解除，可重新申请。",
        related_ref=refund_id, dedupe_key=f"refund_rejected:{refund_id}",
    )
    return {"status": "rejected", "refund_id": refund_id, "review_status": REVIEW_REJECTED}


def _is_channel_accepted(refund: dict[str, Any]) -> bool:
    """支付渠道是否已受理/已产生结果（受理后不允许取消、不适用普通 7 天有效期）。"""
    return bool(refund["channel_refund_no"]) or refund["payment_refund_status"] in (
        PAYMENT_SUCCEEDED, PAYMENT_UNKNOWN, PAYMENT_PROCESSING,
    )


def cancel_refund(
    db: Any, refund_id: str, *, actor: str, reason: str = "", tenant_id: str = "default",
    user_id: str = "",
) -> dict[str, Any]:
    """合法取消（仅支付渠道受理前）：关闭申请并解除冻结；受理后不允许取消。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if user_id and refund["user_id"] != user_id:
        return {"status": "not_found"}
    if refund["status"] == STATUS_CANCELLED:
        return {"status": "cancelled", "refund_id": refund_id, "refund": refund}
    if not can_transition(refund["status"], "cancel"):
        return {"status": "not_cancellable", "detail": "当前状态不允许取消申请",
                "current_status": refund["status"]}
    if _is_channel_accepted(refund):
        return {"status": "refund_already_accepted",
                "detail": "支付渠道已受理退款，不允许取消，请等待渠道结果", "refund": refund}
    now = _iso()
    close_reason = str(reason or "用户取消退款申请")[:500]
    try:
        with db.transaction():
            cur = db.execute(
                "UPDATE refund_order SET status = ?, closed_at = ?, close_reason = ?, "
                "active_lock = '', updated_at = ? WHERE refund_id = ? AND status = ?",
                (STATUS_CANCELLED, now, close_reason, now, refund_id, refund["status"]),
            )
            if getattr(cur, "rowcount", 1) == 0:
                return {"status": "conflict", "detail": "退款状态已被其他操作变更"}
            unfrozen = _release_freeze_inner(db, refund_id, reason=f"取消退款：{close_reason[:200]}",
                                            actor=actor)
            _event(db, refund_id, "REFUND_CANCELLED", from_status=refund["status"],
                   to_status=STATUS_CANCELLED, actor=actor, reason=close_reason,
                   detail={"freeze_released": unfrozen})
    except Exception as exc:  # noqa: BLE001
        return {"status": "conflict", "detail": f"解除冻结失败：{type(exc).__name__}"}
    _system_audit(db, action="billing.refund.cancel", refund_id=refund_id,
                  order_id=refund["order_id"], reason=close_reason,
                  before={"status": refund["status"]}, after={"status": STATUS_CANCELLED},
                  actor=actor or "system")
    _notify(
        db, tenant_id, refund["user_id"], type_="refund_closed", title="退款申请已关闭",
        body=f"退款单 {refund['refund_no']} 已取消，原因：{close_reason[:200]}；积分冻结已解除。",
        related_ref=refund_id, dedupe_key=f"refund_closed:{refund_id}",
    )
    return {"status": "cancelled", "refund_id": refund_id, "refund": _load_refund(db, refund_id)}


def expire_refund_application(
    db: Any, refund_id: str, *, reason: str = "", tenant_id: str = "default",
    actor: str = "system:expiry", now_dt: datetime | None = None,
) -> dict[str, Any]:
    """关闭单笔超期且支付渠道未受理的退款申请（幂等、并发安全）。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if not can_transition(refund["status"], "expire"):
        return {"status": "skipped", "refund": refund}
    if _is_channel_accepted(refund):
        return {"status": "skipped", "detail": "支付渠道已受理，不适用普通有效期", "refund": refund}
    current = now_dt or _now_dt()
    expires = _parse_dt(refund["expires_at"])
    if expires is not None and expires > current:
        return {"status": "not_expired", "refund": refund}
    now = current.isoformat()
    close_reason = str(reason or "超过 7 天有效期未完成受理，自动关闭")[:500]
    try:
        with db.transaction():
            cur = db.execute(
                "UPDATE refund_order SET status = ?, closed_at = ?, close_reason = ?, "
                "active_lock = '', updated_at = ? WHERE refund_id = ? AND status = ?",
                (STATUS_EXPIRED, now, close_reason, now, refund_id, refund["status"]),
            )
            if getattr(cur, "rowcount", 1) == 0:
                return {"status": "skipped", "detail": "退款状态已被其他操作变更"}
            unfrozen = _release_freeze_inner(db, refund_id, reason=f"超期关闭：{close_reason[:200]}",
                                            actor=actor)
            _event(db, refund_id, "REFUND_EXPIRED", from_status=refund["status"],
                   to_status=STATUS_EXPIRED, actor=actor, reason=close_reason,
                   detail={"freeze_released": unfrozen})
    except Exception as exc:  # noqa: BLE001
        return {"status": "conflict", "detail": f"关闭失败：{type(exc).__name__}"}
    _system_audit(db, action="billing.refund.expire", refund_id=refund_id,
                  order_id=refund["order_id"], reason=close_reason,
                  before={"status": refund["status"]}, after={"status": STATUS_EXPIRED},
                  actor=actor)
    _notify(
        db, tenant_id, refund["user_id"], type_="refund_closed", title="退款申请已关闭",
        body=f"退款单 {refund['refund_no']} 超过 7 天有效期未完成受理，已自动关闭；积分冻结已解除。",
        related_ref=refund_id, dedupe_key=f"refund_closed:{refund_id}",
    )
    return {"status": "expired", "refund_id": refund_id, "refund": _load_refund(db, refund_id)}


def expire_refund_applications(
    db: Any, *, tenant_id: str = "default", now_dt: datetime | None = None, limit: int = 200,
) -> dict[str, Any]:
    """扫描并关闭全部超期未受理申请（定时任务幂等；多 Worker 并发由条件更新保证）。"""
    current = now_dt or _now_dt()
    now_iso = current.isoformat()
    rows = db.query(
        "SELECT refund_id FROM refund_order WHERE active_lock <> '' AND expires_at IS NOT NULL "
        "AND expires_at <= ? AND status IN (?, ?, ?) AND "
        "(channel_refund_no = '' AND payment_refund_status IN (?, ?)) "
        "ORDER BY expires_at LIMIT ?",
        (now_iso, STATUS_PENDING_REVIEW, STATUS_APPROVED, STATUS_FAILED,
         PAYMENT_PENDING, PAYMENT_FAILED, max(1, min(int(limit), 500))),
    )
    closed = 0
    ids: list[str] = []
    for (refund_id,) in rows:
        result = expire_refund_application(
            db, str(refund_id), tenant_id=tenant_id, actor="system:expiry", now_dt=current,
        )
        if result.get("status") == "expired":
            closed += 1
            ids.append(str(refund_id))
    return {"status": "ran", "closed": closed, "refund_ids": ids}


# ------------------------------------------------------------------ 执行支付退款与回收
def _claim_execution(
    db: Any, refund: dict[str, Any], *, actor: str, account_id: str, reason: str, trigger: str,
) -> bool:
    """乐观并发领取执行权：status+updated_at 条件更新为 processing，防止重复提交。"""
    if trigger == "execute" and not can_transition(refund["status"], "execute"):
        return False
    if trigger in ("retry", "recover") and not can_transition(refund["status"], trigger):
        return False
    now = _iso()
    cur = db.execute(
        "UPDATE refund_order SET status = ?, executed_by = CASE WHEN executed_by = '' THEN ? ELSE executed_by END, "
        "executed_account_id = CASE WHEN executed_account_id = '' THEN ? ELSE executed_account_id END, "
        "executed_at = COALESCE(executed_at, ?), "
        "execute_reason = CASE WHEN execute_reason = '' THEN ? ELSE execute_reason END, "
        "updated_at = ? WHERE refund_id = ? AND status = ? AND updated_at = ?",
        (STATUS_PROCESSING, actor[:64], account_id[:64], now, str(reason or "")[:500], now,
         refund["refund_id"], refund["status"], refund["updated_at"]),
    )
    if getattr(cur, "rowcount", 1) == 0:
        return False
    return True


def _derive_overall(refund: dict[str, Any]) -> str:
    status = refund["status"]
    if status in TERMINAL_STATUSES:
        return status
    payment = refund["payment_refund_status"]
    reclaim = refund["credit_reclaim_status"]
    if payment == PAYMENT_SUCCEEDED:
        if reclaim in (RECLAIM_SUCCEEDED, RECLAIM_SKIPPED):
            return STATUS_COMPLETED
        if reclaim == RECLAIM_FAILED:
            return STATUS_RECLAIM_FAILED
        return STATUS_PROCESSING
    if payment == PAYMENT_UNKNOWN:
        return STATUS_PENDING_CONFIRM
    if payment == PAYMENT_PROCESSING:
        return STATUS_PROCESSING
    if payment == PAYMENT_FAILED:
        return STATUS_FAILED
    if status == STATUS_APPROVED:
        return STATUS_APPROVED
    if refund["review_status"] == REVIEW_APPROVED:
        return STATUS_PROCESSING
    return STATUS_PENDING_REVIEW


def _finalize_refund(
    db: Any, refund_id: str, *, tenant_id: str, actor: str, reason: str = "",
    allow_enqueue: bool = True,
) -> dict[str, Any]:
    """根据双轴状态推导整体状态并落终态/通知/恢复任务。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if refund["status"] in TERMINAL_STATUSES:
        return _result_from_refund(refund)
    derived = _derive_overall(refund)
    now = _iso()
    notifications: list[tuple[str, str, str, str]] = []
    enqueue_recovery = False
    if derived == STATUS_COMPLETED:
        try:
            with db.transaction():
                cur = db.execute(
                    "UPDATE refund_order SET status = ?, completed_at = ?, active_lock = '', "
                    "updated_at = ? WHERE refund_id = ? AND status NOT IN (?, ?, ?, ?)",
                    (STATUS_COMPLETED, now, now, refund_id,
                     STATUS_COMPLETED, STATUS_REJECTED, STATUS_CANCELLED, STATUS_EXPIRED),
                )
                if getattr(cur, "rowcount", 1) > 0:
                    succeeded = db.query(
                        "SELECT COALESCE(SUM(amount_cents), 0) FROM refund_order WHERE order_id = ? "
                        "AND payment_refund_status = 'succeeded'",
                        (refund["order_id"],),
                    )
                    total_refunded = int(succeeded[0][0]) if succeeded else refund["amount_cents"]
                    order = _load_order(db, refund["order_id"])
                    order_paid = int(order["amount_cents"]) if order else refund["amount_cents"]
                    new_order_status = "refunded" if total_refunded >= order_paid else "partially_refunded"
                    db.execute(
                        "UPDATE commerce_order SET status = ?, updated_at = ? WHERE order_id = ?",
                        (new_order_status, now, refund["order_id"]),
                    )
                    _event(db, refund_id, "REFUND_COMPLETED", from_status=refund["status"],
                           to_status=STATUS_COMPLETED, actor=actor, reason=reason,
                           detail={"order_status": new_order_status,
                                   "refunded_cents": total_refunded})
        except Exception as exc:  # noqa: BLE001
            db.execute(
                "UPDATE refund_order SET last_recovery_error = ?, updated_at = ? WHERE refund_id = ?",
                (type(exc).__name__[:200], now, refund_id),
            )
            derived = STATUS_RECLAIM_FAILED if refund["payment_refund_status"] == PAYMENT_SUCCEEDED else refund["status"]
        else:
            _system_audit(db, action="billing.refund.completed", refund_id=refund_id,
                          order_id=refund["order_id"], reason=reason,
                          before={"status": refund["status"]}, after={"status": STATUS_COMPLETED},
                          actor=actor or "system")
            notifications.append((
                "refund_completed", "退款已完成",
                f"退款单 {refund['refund_no']} 已完成人民币退款与积分回收，"
                f"退款金额 ¥{refund['amount_cents'] / 100:.2f}。",
                f"refund_completed:{refund_id}",
            ))
    if derived != STATUS_COMPLETED:
        # 更新整体状态与执行信息
        cur = db.execute(
            "UPDATE refund_order SET status = ?, updated_at = ? WHERE refund_id = ? AND status = ?",
            (derived, now, refund_id, refund["status"]),
        )
        updated = _load_refund(db, refund_id)
        assert updated is not None
        refund = updated
        payment = refund["payment_refund_status"]
        reclaim = refund["credit_reclaim_status"]
        freeze = _load_freeze(db, refund_id)
        if derived == STATUS_FAILED:
            recoverable = bool(refund.get("channel_error_recoverable", True))
            if recoverable:
                # 明确可恢复失败：保持冻结，使用原退款单号/幂等标识自动重试，达上限进入死信
                enqueue_recovery = True
            else:
                # 明确不可恢复失败：解除冻结、标记失败、不再自动提交
                try:
                    with db.transaction():
                        unfrozen = _release_freeze_inner(
                            db, refund_id, reason=refund["channel_error_message"] or "支付退款明确不可恢复失败",
                            actor=actor or "system:refund",
                        )
                        db.execute(
                            "UPDATE refund_order SET active_lock = '', updated_at = ? WHERE refund_id = ?",
                            (_iso(), refund_id),
                        )
                    _event(db, refund_id, "CREDIT_FREEZE_RELEASED", actor=actor or "system:refund",
                           reason="支付渠道明确不可恢复失败，解除冻结",
                           detail={"freeze_released": unfrozen})
                except Exception as exc:  # noqa: BLE001
                    db.execute(
                        "UPDATE refund_order SET last_recovery_error = ?, updated_at = ? WHERE refund_id = ?",
                        (f"unfreeze:{type(exc).__name__}"[:200], _iso(), refund_id),
                    )
                refund = _load_refund(db, refund_id) or refund
                notifications.append((
                    "refund_failed", "退款失败",
                    f"退款单 {refund['refund_no']} 支付退款失败："
                    f"{refund['channel_error_message'] or refund['credit_reclaim_error'] or '渠道拒绝'}；"
                    "积分冻结已解除。",
                    f"refund_failed:{refund_id}:payment_refund",
                ))
        elif derived == STATUS_RECLAIM_FAILED:
            enqueue_recovery = True
            notifications.append((
                "refund_processing", "退款处理中",
                f"退款单 {refund['refund_no']} 支付退款已完成，但积分回收尚未成功，"
                "积分保持冻结并自动重试，请勿重复申请。",
                f"refund_reclaim_failed:{refund_id}",
            ))
        elif derived == STATUS_PENDING_CONFIRM:
            enqueue_recovery = True
            notifications.append((
                "refund_processing", "退款处理中",
                f"退款单 {refund['refund_no']} 支付渠道结果待确认，系统将按原退款单号继续查询，"
                "期间积分保持冻结。",
                f"refund_pending_confirm:{refund_id}",
            ))
        elif derived == STATUS_PROCESSING:
            enqueue_recovery = True
        # 恢复次数超上限：标记耗尽并通知失败，等待人工死信处理
        if enqueue_recovery:
            max_attempts = _rule_int(db, "refund_recovery_max_attempts", 5)
            if int(refund["recovery_attempts"]) >= max_attempts:
                db.execute(
                    "UPDATE refund_order SET recovery_exhausted = 1, last_recovery_error = ?, "
                    "updated_at = ? WHERE refund_id = ?",
                    (refund["channel_error_message"] or refund["credit_reclaim_error"]
                     or refund["last_recovery_error"] or "自动恢复次数耗尽", _iso(), refund_id),
                )
                _event(db, refund_id, "RECOVERY_EXHAUSTED", actor=actor,
                       detail={"attempts": int(refund["recovery_attempts"]),
                               "max_attempts": max_attempts})
                notifications.append((
                    "refund_failed", "退款异常待人工处理",
                    f"退款单 {refund['refund_no']} 自动恢复已达上限，已进入死信队列等待运营处理；"
                    "积分保持冻结，未完成前不会标记退款成功。",
                    f"refund_failed:{refund_id}:recovery_exhausted",
                ))
    for type_, title, body, dedupe in notifications:
        _notify(db, tenant_id, refund["user_id"], type_=type_, title=title, body=body,
                related_ref=refund_id, dedupe_key=dedupe)
    if enqueue_recovery and allow_enqueue:
        try:
            enqueue_recovery_job(db, tenant_id, refund_id, actor=actor)
        except Exception:  # noqa: BLE001 - 入队失败不影响主状态
            pass
    final = _load_refund(db, refund_id)
    return _result_from_refund(final) if final else {"status": "not_found"}


def _result_from_refund(refund: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": refund["status"],
        "refund_id": refund["refund_id"],
        "refund": refund,
        "axis": ("credit_reclaim" if refund["payment_refund_status"] == PAYMENT_SUCCEEDED
                 and refund["credit_reclaim_status"] not in (RECLAIM_SUCCEEDED, RECLAIM_SKIPPED)
                 else "payment_refund" if refund["status"] in (STATUS_FAILED, STATUS_PENDING_CONFIRM)
                 else ""),
        "payment_refund_status": refund["payment_refund_status"],
        "credit_reclaim_status": refund["credit_reclaim_status"],
        "review_status": refund["review_status"],
        "detail": refund["channel_error_message"] or refund["credit_reclaim_error"] or "",
    }


def _apply_payment_result(
    db: Any, refund_id: str, result: dict[str, Any], *, actor: str, reason: str = "",
) -> dict[str, Any]:
    """将渠道结果应用到支付退款轴（不直接改其他轴）。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if refund["payment_refund_status"] == PAYMENT_SUCCEEDED:
        return refund
    now = _iso()
    outcome = str(result.get("status") or "unknown")
    raw = json.dumps(result.get("raw") or {}, ensure_ascii=False, default=str)[:4000]
    channel_refund_no = str(result.get("channel_refund_no") or refund["channel_refund_no"] or "")
    error_code = str(result.get("error_code") or "")
    error_message = str(result.get("error_message") or "")
    if outcome == "succeeded":
        db.execute(
            "UPDATE refund_order SET payment_refund_status = ?, channel_refund_no = ?, "
            "channel_refund_status = 'succeeded', channel_error_code = '', channel_error_message = '', "
            "channel_error_recoverable = 1, channel_raw_json = ?, query_attempts = 0, "
            "next_query_at = NULL, updated_at = ? WHERE refund_id = ?",
            (PAYMENT_SUCCEEDED, channel_refund_no, raw, now, refund_id),
        )
        _event(db, refund_id, "PAYMENT_REFUND_SUCCEEDED", actor=actor, reason=reason,
               detail={"channel_refund_no": channel_refund_no, "raw": result.get("raw") or {}})
    elif outcome == "failed":
        # 结果分类：显式 recoverable 字段优先，否则按错误码/业务语义重新分类
        recoverable = result.get("recoverable")
        if recoverable is None:
            category = classify_channel_error(error_code, error_message)
            recoverable = category == "recoverable"
        db.execute(
            "UPDATE refund_order SET payment_refund_status = ?, channel_refund_no = ?, "
            "channel_refund_status = ?, channel_error_code = ?, channel_error_message = ?, "
            "channel_error_recoverable = ?, channel_raw_json = ?, "
            "recovery_attempts = recovery_attempts + 1, updated_at = ? "
            "WHERE refund_id = ?",
            (PAYMENT_FAILED, channel_refund_no, "failed", error_code[:64], error_message[:500],
             1 if recoverable else 0, raw, now, refund_id),
        )
        _event(db, refund_id, "PAYMENT_REFUND_FAILED", actor=actor, reason=reason,
               detail={"error_code": error_code, "error_message": error_message,
                       "recoverable": bool(recoverable), "raw": result.get("raw") or {}})
    elif outcome == "processing":
        db.execute(
            "UPDATE refund_order SET payment_refund_status = ?, channel_refund_no = ?, "
            "channel_refund_status = 'processing', channel_error_code = '', "
            "channel_error_message = '', channel_raw_json = ?, updated_at = ? WHERE refund_id = ?",
            (PAYMENT_PROCESSING, channel_refund_no, raw, now, refund_id),
        )
        _event(db, refund_id, "PAYMENT_REFUND_PROCESSING", actor=actor, reason=reason,
               detail={"channel_refund_no": channel_refund_no})
    else:
        # 结果不明：保持冻结，进入待确认，绝不新建退款请求
        db.execute(
            "UPDATE refund_order SET payment_refund_status = ?, channel_refund_no = ?, "
            "channel_refund_status = 'unknown', channel_error_code = ?, "
            "channel_error_message = ?, channel_raw_json = ?, updated_at = ? WHERE refund_id = ?",
            (PAYMENT_UNKNOWN, channel_refund_no, (error_code or "RESULT_UNKNOWN")[:64],
             (error_message or "支付渠道结果不明，待查询确认")[:500], raw, now, refund_id),
        )
        _event(db, refund_id, "PAYMENT_RESULT_UNKNOWN", actor=actor, reason=reason,
               detail={"channel_refund_no": channel_refund_no, "error_code": error_code})
    updated = _load_refund(db, refund_id)
    assert updated is not None
    return updated


def _reclaim_attempt(db: Any, refund: dict[str, Any], *, actor: str, tenant_id: str) -> None:
    try:
        with db.transaction():
            _reclaim_freeze_inner(db, refund["refund_id"], actor=actor, reason="退款积分回收")
    except Exception as exc:  # noqa: BLE001 - 积分回收失败独立标记，保持冻结
        now = _iso()
        db.execute(
            "UPDATE refund_order SET credit_reclaim_status = ?, credit_reclaim_error = ?, "
            "recovery_attempts = recovery_attempts + 1, updated_at = ? WHERE refund_id = ?",
            (RECLAIM_FAILED, f"{type(exc).__name__}: {str(exc)[:200]}", now, refund["refund_id"]),
        )
        _event(db, refund["refund_id"], "CREDIT_RECLAIM_FAILED", actor=actor,
               reason=str(exc)[:300], detail={"error": type(exc).__name__})
        _system_audit(db, action="billing.refund.credit_reclaim_failed",
                      refund_id=refund["refund_id"], order_id=refund["order_id"],
                      reason=str(exc)[:300], result="failed", actor=actor or "system")


def run_refund_cycle(
    db: Any, refund_id: str, *, actor: str, account_id: str = "", reason: str = "",
    tenant_id: str = "default", trigger: str = "execute",
) -> dict[str, Any]:
    """执行退款：支付退款轴（幂等）→ 成功后积分回收轴 → 整体状态收敛。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if refund["status"] in TERMINAL_STATUSES:
        return _result_from_refund(refund)
    if not can_transition(refund["status"], trigger):
        return {
            "status": "not_executable" if trigger == "execute" else "not_retryable",
            "detail": "当前状态不允许该操作", "current_status": refund["status"],
            "refund": refund,
        }
    if trigger == "execute" and refund["review_status"] != REVIEW_APPROVED:
        return {"status": "not_approved", "detail": "退款申请尚未审核通过"}
    if refund.get("recovery_exhausted") and trigger != "retry":
        return _result_from_refund(refund)
    if not _claim_execution(db, refund, actor=actor, account_id=account_id, reason=reason, trigger=trigger):
        latest = _load_refund(db, refund_id)
        return {"status": "ok_busy" if latest and latest["status"] in TERMINAL_STATUSES else "conflict",
                "detail": "退款正在处理或被其他操作变更", "refund": latest}
    _event(db, refund_id, "REFUND_EXECUTION_STARTED", from_status=refund["status"],
           to_status=STATUS_PROCESSING, actor=actor, reason=reason,
           detail={"trigger": trigger})
    refund = _load_refund(db, refund_id)
    assert refund is not None
    channel = str(refund["channel"] or "mock")
    payment = refund["payment_refund_status"]

    if payment not in (PAYMENT_SUCCEEDED,):
        # 已受理（有渠道退款单号且处于待确认/处理中）只查询原单，不新建退款请求
        try:
            if refund["channel_refund_no"] and payment in (PAYMENT_UNKNOWN, PAYMENT_PROCESSING):
                result = channel_query_refund(db, channel=channel, refund=refund)
                db.execute(
                    "UPDATE refund_order SET query_attempts = query_attempts + 1, updated_at = ? "
                    "WHERE refund_id = ?",
                    (_iso(), refund_id),
                )
            elif payment == PAYMENT_UNKNOWN or payment == PAYMENT_PROCESSING:
                result = channel_query_refund(db, channel=channel, refund=refund)
                db.execute(
                    "UPDATE refund_order SET query_attempts = query_attempts + 1, updated_at = ? "
                    "WHERE refund_id = ?",
                    (_iso(), refund_id),
                )
            else:
                # pending / failed(可恢复，未受理或可重试)：复用原 out_refund_no 幂等提交
                result = channel_create_refund(db, channel=channel, refund=refund)
        except Exception as exc:  # noqa: BLE001 - 未知异常按结果不明处理，保持冻结待确认
            result = {
                "status": "unknown",
                "channel_refund_no": str(refund.get("channel_refund_no") or ""),
                "error_code": "RESULT_UNKNOWN",
                "error_message": f"渠道调用异常，结果不明：{type(exc).__name__}: {str(exc)[:160]}",
                "raw": {"exception": type(exc).__name__},
            }
        refund = _apply_payment_result(db, refund_id, result, actor=actor, reason=reason)
        if result.get("status") in ("unknown", "processing"):
            db.execute(
                "UPDATE refund_order SET recovery_attempts = recovery_attempts + 1, updated_at = ? "
                "WHERE refund_id = ?",
                (_iso(), refund_id),
            )
            refund = _load_refund(db, refund_id) or refund
        if result.get("status") != "unknown":
            _system_audit(
                db, action="billing.refund.payment_refund", refund_id=refund_id,
                order_id=refund["order_id"], reason=result.get("error_message") or "",
                after={"payment_refund_status": refund["payment_refund_status"],
                       "channel_refund_no": refund["channel_refund_no"]},
                result="success" if result.get("status") == "succeeded" else "failed",
                actor=actor or "system:refund_channel",
            )

    if refund["payment_refund_status"] == PAYMENT_SUCCEEDED:
        if refund["credit_reclaim_status"] in (RECLAIM_PENDING, RECLAIM_FAILED):
            _reclaim_attempt(db, refund, actor=actor, tenant_id=tenant_id)
    return _finalize_refund(
        db, refund_id, tenant_id=tenant_id, actor=actor, reason=reason,
        allow_enqueue=(trigger != "recover"),
    )


def execute_refund(
    db: Any, refund_id: str, *, actor: str, account_id: str = "", reason: str = "",
    tenant_id: str = "default", confirmed_digest: str = "",
) -> dict[str, Any]:
    """执行已审核通过的退款；执行前重新读取并计算，数据变化时停止执行并返回最新数据。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if not can_transition(refund["status"], "execute"):
        return {"status": "not_executable", "detail": "仅审核通过待执行的退款可执行",
                "current_status": refund["status"], "refund": refund}
    order = _load_order(db, refund["order_id"])
    if order is None:
        return {"status": "order_not_found"}
    quote = compute_refund_quote(db, order, exclude_refund_id=refund_id)
    if quote["status"] != "ok":
        return {**quote, "status": "refund_changed", "detail": quote.get("detail") or "当前数据不可退款"}
    if quote["digest"] != refund["calc_digest"]:
        if not confirmed_digest or confirmed_digest != quote["digest"]:
            _event(db, refund_id, "EXECUTION_PREVIEW_CHANGED", actor=actor,
                   detail={"old_digest": refund["calc_digest"], "new_digest": quote["digest"],
                           "old_refundable_cents": refund["amount_cents"],
                           "new_refundable_cents": quote["refundable_cents"]})
            return {
                "status": "preview_changed", "preview": quote,
                "detail": "退款预览数据与执行时最新数据不一致，已停止执行，请核对最新数据后重新确认",
            }
        # 已按最新数据二次确认：同步金额/冻结差额并继续
        sync = _sync_refund_with_quote(db, refund_id, refund, order, quote, actor=actor, reason=reason)
        if sync.get("status") != "ok":
            return sync
    return run_refund_cycle(db, refund_id, actor=actor, account_id=account_id,
                            reason=reason, tenant_id=tenant_id, trigger="execute")


def _sync_refund_with_quote(
    db: Any, refund_id: str, refund: dict[str, Any], order: dict[str, Any], quote: dict[str, Any],
    *, actor: str, reason: str,
) -> dict[str, Any]:
    """按最新可退款数据同步退款金额并调整冻结差额（同一事务）。"""
    freeze = _load_freeze(db, refund_id)
    frozen_now = freeze["base_micro"] if freeze and freeze["status"] == FREEZE_FROZEN else 0
    target = int(quote["reclaim_expected_micro"])
    delta = target - frozen_now
    now = _iso()
    try:
        with db.transaction():
            if delta > 0:
                lot_rows = db.query(
                    "SELECT wallet_id, account_id FROM credit_lot WHERE lot_id = ?",
                    (quote["lot_id"],),
                )
                if not lot_rows:
                    raise RuntimeError("基础积分批次不存在")
                wallet_id, account_id = str(lot_rows[0][0]), str(lot_rows[0][1])
                cur = db.execute(
                    "UPDATE credit_wallet SET available_micro = available_micro - ?, "
                    "frozen_micro = frozen_micro + ?, updated_at = ? "
                    "WHERE wallet_id = ? AND available_micro >= ?",
                    (delta, delta, now, wallet_id, delta),
                )
                if getattr(cur, "rowcount", 1) == 0:
                    raise RuntimeError("可用积分不足，无法补冻结")
                cur = db.execute(
                    "UPDATE credit_lot SET remaining_micro = remaining_micro - ?, "
                    "frozen_micro = frozen_micro + ? WHERE lot_id = ? AND remaining_micro >= ?",
                    (delta, delta, quote["lot_id"], delta),
                )
                if getattr(cur, "rowcount", 1) == 0:
                    raise RuntimeError("批次剩余不足，无法补冻结")
                if freeze:
                    db.execute(
                        "UPDATE refund_credit_freeze SET base_micro = base_micro + ?, updated_at = ? "
                        "WHERE freeze_id = ?",
                        (delta, now, freeze["freeze_id"]),
                    )
                else:
                    freeze_id = f"frz-{_uid()}"
                    db.execute(
                        "INSERT INTO refund_credit_freeze (freeze_id, refund_id, order_id, user_id, "
                        "wallet_id, lot_id, base_micro, status, created_at, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,'frozen',?,?)",
                        (freeze_id, refund_id, order["order_id"], order["buyer_user_id"],
                         wallet_id, quote["lot_id"], delta, now, now),
                    )
                    db.execute("UPDATE refund_order SET freeze_id = ? WHERE refund_id = ?",
                               (freeze_id, refund_id))
                available, frozen, _s = billing._wallet(db, wallet_id)
                billing._append_transaction(
                    db, account={"wallet_id": wallet_id, "account_id": account_id},
                    user_id=order["buyer_user_id"], tx_type="REFUND_FREEZE", amount_micro=delta,
                    available_delta=-delta, frozen_delta=delta, balance_after=available,
                    frozen_after=frozen, idempotency_key=f"freeze-extra:{refund_id}:{delta}",
                    lot_id=quote["lot_id"], ref_type="refund_order", ref_id=refund_id,
                    actor=actor, reason="退款执行前按最新数据补冻结",
                )
            elif delta < 0 and freeze and freeze["status"] == FREEZE_FROZEN:
                back = -delta
                cur = db.execute(
                    "UPDATE credit_wallet SET frozen_micro = frozen_micro - ?, "
                    "available_micro = available_micro + ?, updated_at = ? "
                    "WHERE wallet_id = ? AND frozen_micro >= ?",
                    (back, back, now, freeze["wallet_id"], back),
                )
                if getattr(cur, "rowcount", 1) == 0:
                    raise RuntimeError("冻结余额不足，无法释放差额")
                db.execute(
                    "UPDATE credit_lot SET frozen_micro = frozen_micro - ?, "
                    "remaining_micro = remaining_micro + ? WHERE lot_id = ?",
                    (back, back, freeze["lot_id"]),
                )
                db.execute(
                    "UPDATE refund_credit_freeze SET base_micro = base_micro - ?, updated_at = ? "
                    "WHERE freeze_id = ?",
                    (back, now, freeze["freeze_id"]),
                )
            db.execute(
                "UPDATE refund_order SET amount_cents = ?, credit_reclaim_expected_micro = ?, "
                "calc_base_granted_micro = ?, calc_base_remaining_micro = ?, "
                "calc_gift_remaining_micro = ?, calc_paid_cents = ?, calc_refundable_cents = ?, "
                "calc_digest = ?, calc_snapshot_json = ?, updated_at = ? WHERE refund_id = ?",
                (int(quote["refundable_cents"]), target, int(quote["base_granted_micro"]),
                 int(quote["base_remaining_micro"]), int(quote["gift_remaining_micro"]),
                 int(quote["paid_cents"]), int(quote["refundable_cents"]), str(quote["digest"]),
                 json.dumps(quote, ensure_ascii=False, default=str), now, refund_id),
            )
            _event(db, refund_id, "PREVIEW_RECONFIRMED", actor=actor, reason=reason,
                   detail={"digest": quote["digest"], "refundable_cents": quote["refundable_cents"],
                           "reclaim_expected_micro": target, "freeze_delta_micro": delta})
    except Exception as exc:  # noqa: BLE001
        return {"status": "refund_changed", "preview": quote,
                "detail": f"同步最新退款数据失败：{type(exc).__name__}"}
    return {"status": "ok"}


def retry_refund(
    db: Any, refund_id: str, *, actor: str, account_id: str = "", reason: str = "",
    tenant_id: str = "default",
) -> dict[str, Any]:
    """人工重试：按双轴当前状态继续执行未完成轴；已完成轴不重复执行。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found"}
    if not can_transition(refund["status"], "retry"):
        return {"status": "not_retryable", "detail": "仅失败/处理中/待确认/回收失败退款可重试",
                "current_status": refund["status"]}
    if refund["status"] == STATUS_FAILED and not refund.get("channel_error_recoverable", True):
        return {"status": "not_retryable",
                "detail": "支付渠道已明确不可恢复失败且冻结已解除，不再自动提交"}
    db.execute("UPDATE refund_order SET recovery_exhausted = 0 WHERE refund_id = ?", (refund_id,))
    return run_refund_cycle(db, refund_id, actor=actor, account_id=account_id,
                            reason=reason, tenant_id=tenant_id, trigger="retry")


# ------------------------------------------------------------------ 自动恢复与维护任务
JOB_TYPE_RECOVERY = "billing_refund_recovery"
JOB_TYPE_EXPIRE = "billing_refund_expire"
JOB_TYPE_OUTBOX_RELAY = "billing_outbox_relay"


def enqueue_recovery_job(db: Any, tenant_id: str, refund_id: str, *, actor: str = "") -> dict[str, Any] | None:
    """为待恢复退款入队后台恢复任务（幂等 biz_key；由统一调度/死信体系承载重试）。"""
    from cangqing_product import background_jobs as jobs

    refund = _load_refund(db, refund_id)
    if refund is None:
        return None
    max_attempts = _rule_int(db, "refund_recovery_max_attempts", 5)
    interval = _rule_int(db, "refund_recovery_interval_seconds", 120)
    biz_key = (f"refund:{refund_id}:{refund['recovery_attempts']}:{refund['payment_refund_status']}"
               f":{refund['credit_reclaim_status']}:{refund['updated_at']}")
    return jobs.enqueue_job(
        tenant_id, JOB_TYPE_RECOVERY, biz_key[:200],
        {"refund_id": refund_id, "tenant": tenant_id, "retry_interval_seconds": interval},
        db=db, max_attempts=max_attempts,
    )


def recover_refund(
    db: Any, refund_id: str, *, tenant_id: str = "default", actor: str = "system:recovery",
) -> dict[str, Any]:
    """执行一次自动恢复：待确认/处理中→按原单查询；可恢复失败→原单号重试；回收失败→回收。"""
    refund = _load_refund(db, refund_id)
    if refund is None:
        return {"status": "not_found", "needs_retry": False, "reason": "退款单不存在"}
    if refund["status"] in TERMINAL_STATUSES:
        return {"status": "terminal", "needs_retry": False, "reason": ""}
    if not can_transition(refund["status"], "recover"):
        return {"status": "not_needed", "needs_retry": False, "reason": ""}
    max_attempts = _rule_int(db, "refund_recovery_max_attempts", 5)
    if refund["payment_refund_status"] in (PAYMENT_UNKNOWN, PAYMENT_PROCESSING):
        max_attempts = min(max_attempts, _rule_int(db, "refund_channel_query_max_attempts", max_attempts))
    if refund["recovery_exhausted"] or int(refund["recovery_attempts"]) >= max_attempts:
        db.execute(
            "UPDATE refund_order SET recovery_exhausted = 1, last_recovery_error = "
            "COALESCE(NULLIF(last_recovery_error, ''), '自动恢复次数耗尽，进入死信等待人工处理'), "
            "updated_at = ? WHERE refund_id = ?",
            (_iso(), refund_id),
        )
        return {"status": "exhausted", "needs_retry": True,
                "reason": f"退款 {refund_id} 自动恢复次数已达上限，进入死信等待人工处理"}
    result = run_refund_cycle(db, refund_id, actor=actor, reason="自动恢复",
                              tenant_id=tenant_id, trigger="recover")
    latest = _load_refund(db, refund_id)
    if latest is None:
        return result
    if latest["status"] in TERMINAL_STATUSES:
        return {**result, "status": latest["status"], "needs_retry": False, "reason": ""}
    if latest["status"] == STATUS_APPROVED:
        return {**result, "needs_retry": False, "reason": ""}
    reason = (latest["channel_error_message"] or latest["credit_reclaim_error"]
              or latest["last_recovery_error"] or f"退款仍处于 {latest['status']}，继续自动恢复")
    return {**result, "status": latest["status"], "needs_retry": True, "reason": reason}


def run_recovery_job(tenant_id: str, payload: dict[str, Any], *, db: Any = None) -> dict[str, Any]:
    """background_job handler：处理单笔退款恢复；仍需重试时抛出异常交给任务重试/死信。"""
    database = db if db is not None else billing._db(tenant_id)
    refund_id = str(payload.get("refund_id") or "")
    if not refund_id:
        return {"status": "invalid"}
    result = recover_refund(database, refund_id, tenant_id=tenant_id)
    if result.get("needs_retry"):
        raise RuntimeError(str(result.get("reason") or "退款恢复未完成，继续重试"))
    return result


def run_expiry_job(tenant_id: str, payload: dict[str, Any], *, db: Any = None) -> dict[str, Any]:
    database = db if db is not None else billing._db(tenant_id)
    return expire_refund_applications(database, tenant_id=tenant_id)


def run_outbox_relay(db: Any, *, tenant_id: str = "default", limit: int = 20) -> dict[str, Any]:
    """Outbox 恢复中继：消费 RECOVERY_EVENT 与 FULFILL_EVENT（幂等，失败留待重试/死信）。"""
    from cangqing_product import billing_metering as metering

    summary: dict[str, Any] = {"recovery": {}, "fulfilled": 0, "failed": 0, "dead_letter": 0}
    try:
        summary["recovery"] = metering.process_recovery(db, limit=limit)
    except Exception as exc:  # noqa: BLE001
        summary["recovery"] = {"error": type(exc).__name__}
    rows = db.query(
        "SELECT outbox_id, biz_key, attempts, max_attempts FROM billing_outbox "
        "WHERE event_type = 'billing.fulfill_order' AND status IN ('pending', 'failed') "
        "ORDER BY created_at LIMIT ?",
        (max(1, min(int(limit), 100)),),
    )
    from cangqing_product import billing_commerce as commerce

    now = _iso()
    for outbox_id, biz_key, attempts, max_attempts in rows:
        try:
            result = commerce.fulfill_order(db, str(biz_key), tenant_id=tenant_id)
            if result.get("status") in ("fulfilled", "already_fulfilled"):
                db.execute(
                    "UPDATE billing_outbox SET status = 'succeeded', attempts = attempts + 1, "
                    "last_error = '', updated_at = ? WHERE outbox_id = ?",
                    (now, str(outbox_id)),
                )
                summary["fulfilled"] += 1
            else:
                new_attempts = int(attempts or 0) + 1
                status = "dead_letter" if new_attempts >= int(max_attempts or 5) else "pending"
                db.execute(
                    "UPDATE billing_outbox SET status = ?, attempts = ?, last_error = ?, "
                    "updated_at = ? WHERE outbox_id = ?",
                    (status, new_attempts, str(result.get("status") or "")[:200], now, str(outbox_id)),
                )
                summary["dead_letter" if status == "dead_letter" else "failed"] += 1
        except Exception as exc:  # noqa: BLE001
            new_attempts = int(attempts or 0) + 1
            status = "dead_letter" if new_attempts >= int(max_attempts or 5) else "pending"
            db.execute(
                "UPDATE billing_outbox SET status = ?, attempts = ?, last_error = ?, updated_at = ? "
                "WHERE outbox_id = ?",
                (status, new_attempts, type(exc).__name__[:200], now, str(outbox_id)),
            )
            summary["dead_letter" if status == "dead_letter" else "failed"] += 1
    return summary


def ensure_maintenance_jobs(db: Any, tenant_id: str = "default") -> dict[str, Any]:
    """周期维护入队（按日/小时幂等）：退款超期扫描 + Outbox 恢复中继。"""
    from cangqing_product import background_jobs as jobs

    now = _now_dt()
    day_key = now.date().isoformat()
    hour_key = now.strftime("%Y%m%d%H")
    enqueued: dict[str, Any] = {}
    try:
        enqueued["expire"] = jobs.enqueue_job(
            tenant_id, JOB_TYPE_EXPIRE, f"{tenant_id}:billing-refund-expire:{day_key}",
            {"tenant": tenant_id}, db=db,
        )["job_id"]
    except Exception as exc:  # noqa: BLE001
        enqueued["expire_error"] = type(exc).__name__
    try:
        enqueued["relay"] = jobs.enqueue_job(
            tenant_id, JOB_TYPE_OUTBOX_RELAY, f"{tenant_id}:billing-outbox-relay:{hour_key}",
            {"tenant": tenant_id}, db=db,
        )["job_id"]
    except Exception as exc:  # noqa: BLE001
        enqueued["relay_error"] = type(exc).__name__
    # 兜底扫描：待恢复/待确认/处理中/可恢复失败/回收失败且仍占有效申请的退款补入恢复任务
    try:
        stale_before = _iso(-120)
        rows = db.query(
            "SELECT refund_id FROM refund_order WHERE active_lock <> '' AND recovery_exhausted = 0 "
            "AND (status IN (?, ?, ?) OR (status = ? AND updated_at <= ?)) "
            "ORDER BY updated_at LIMIT 100",
            (STATUS_PENDING_CONFIRM, STATUS_FAILED, STATUS_RECLAIM_FAILED, STATUS_PROCESSING, stale_before),
        )
        swept = 0
        for (refund_id,) in rows:
            if enqueue_recovery_job(db, tenant_id, str(refund_id), actor="system:maintenance"):
                swept += 1
        enqueued["recovery_swept"] = swept
    except Exception as exc:  # noqa: BLE001
        enqueued["recovery_sweep_error"] = type(exc).__name__
    return enqueued


# ------------------------------------------------------------------ 死信管理
def _job_row(db: Any, job_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT job_id, tenant_id, job_type, biz_key, status, payload_json, run_at, attempts, "
        "max_attempts, last_error, dead_letter_at, dead_letter_reason, created_at, updated_at "
        "FROM background_job WHERE job_id = ?",
        (job_id,),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "job_id": str(r[0]), "tenant_id": str(r[1]), "job_type": str(r[2]), "biz_key": str(r[3]),
        "status": str(r[4]), "payload": _json_load(r[5], {}), "run_at": str(r[6] or ""),
        "attempts": int(r[7] or 0), "max_attempts": int(r[8] or 0), "last_error": str(r[9] or ""),
        "dead_letter_at": str(r[10] or ""), "dead_letter_reason": str(r[11] or ""),
        "created_at": str(r[12]), "updated_at": str(r[13]),
    }


def _outbox_row(db: Any, outbox_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT outbox_id, event_type, biz_key, payload_json, status, attempts, max_attempts, "
        "last_error, created_at, updated_at FROM billing_outbox WHERE outbox_id = ?",
        (outbox_id,),
    )
    if not rows:
        return None
    r = rows[0]
    return {
        "outbox_id": str(r[0]), "event_type": str(r[1]), "biz_key": str(r[2]),
        "payload": _json_load(r[3], {}), "status": str(r[4]), "attempts": int(r[5] or 0),
        "max_attempts": int(r[6] or 0), "last_error": str(r[7] or ""),
        "created_at": str(r[8]), "updated_at": str(r[9]),
    }


def _ack_map(db: Any) -> dict[tuple[str, str], dict[str, Any]]:
    try:
        rows = db.query(
            "SELECT source_type, source_id, reason, handled_by, handled_at FROM billing_dead_letter_ack",
        )
    except Exception:  # noqa: BLE001
        return {}
    return {(str(r[0]), str(r[1])): {
        "reason": str(r[2]), "handled_by": str(r[3]), "handled_at": str(r[4]),
    } for r in rows}


def list_dead_letters(
    db: Any, *, source_type: str = "", status: str = "dead_letter", page: int = 1, page_size: int = 20,
) -> dict[str, Any]:
    """死信任务列表：billing_outbox（RECOVERY_EVENT/FULFILL_EVENT）+ 计费后台任务死信。"""
    ack = _ack_map(db)
    items: list[dict[str, Any]] = []
    if source_type in ("", "billing_outbox"):
        rows = db.query(
            "SELECT outbox_id, event_type, biz_key, payload_json, status, attempts, max_attempts, "
            "last_error, created_at, updated_at FROM billing_outbox "
            "WHERE status = ? ORDER BY updated_at DESC LIMIT 200",
            (status,),
        )
        for r in rows:
            entry = {
                "source_type": "billing_outbox", "source_id": str(r[0]),
                "task_type": str(r[1]), "biz_key": str(r[2]),
                "payload": _json_load(r[3], {}), "status": str(r[4]),
                "attempts": int(r[5] or 0), "max_attempts": int(r[6] or 0),
                "last_error": str(r[7] or ""), "dead_letter_reason": str(r[7] or ""),
                "created_at": str(r[8]), "updated_at": str(r[9]),
            }
            entry["acknowledged"] = ack.get(("billing_outbox", entry["source_id"]))
            items.append(entry)
    if source_type in ("", "background_job"):
        rows = db.query(
            "SELECT job_id, job_type, biz_key, payload_json, status, attempts, max_attempts, "
            "last_error, dead_letter_at, dead_letter_reason, created_at, updated_at "
            "FROM background_job WHERE job_type LIKE 'billing%' AND status = ? "
            "ORDER BY updated_at DESC LIMIT 200",
            (status,),
        )
        for r in rows:
            entry = {
                "source_type": "background_job", "source_id": str(r[0]),
                "task_type": str(r[1]), "biz_key": str(r[2]),
                "payload": _json_load(r[3], {}), "status": str(r[4]),
                "attempts": int(r[5] or 0), "max_attempts": int(r[6] or 0),
                "last_error": str(r[7] or ""), "dead_letter_at": str(r[8] or ""),
                "dead_letter_reason": str(r[9] or ""),
                "created_at": str(r[10]), "updated_at": str(r[11]),
            }
            entry["acknowledged"] = ack.get(("background_job", entry["source_id"]))
            items.append(entry)
    items.sort(key=lambda x: x["updated_at"], reverse=True)
    total = len(items)
    page = max(1, int(page or 1))
    size = max(1, min(int(page_size or 20), 100))
    return {
        "items": items[(page - 1) * size: page * size],
        "total": total, "page": page, "page_size": size,
    }


def dead_letter_detail(db: Any, source_type: str, source_id: str) -> dict[str, Any] | None:
    if source_type == "billing_outbox":
        row = _outbox_row(db, source_id)
        if row is None:
            return None
        entry = {
            "source_type": source_type, "source_id": source_id, "task_type": row["event_type"],
            "biz_key": row["biz_key"], "payload": row["payload"], "status": row["status"],
            "attempts": row["attempts"], "max_attempts": row["max_attempts"],
            "last_error": row["last_error"], "dead_letter_reason": row["last_error"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }
    elif source_type == "background_job":
        row = _job_row(db, source_id)
        if row is None:
            return None
        entry = {
            "source_type": source_type, "source_id": source_id, "task_type": row["job_type"],
            "biz_key": row["biz_key"], "payload": row["payload"], "status": row["status"],
            "attempts": row["attempts"], "max_attempts": row["max_attempts"],
            "last_error": row["last_error"], "dead_letter_reason": row["dead_letter_reason"],
            "dead_letter_at": row["dead_letter_at"], "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "events": [
                dict(zip(("event_id", "from_status", "to_status", "attempts", "worker", "detail", "created_at"), e))
                for e in db.query(
                    "SELECT event_id, from_status, to_status, attempts, worker, detail, created_at "
                    "FROM background_job_event WHERE job_id = ? ORDER BY created_at",
                    (source_id,),
                )
            ],
        }
    else:
        return None
    entry["acknowledged"] = _ack_map(db).get((source_type, source_id))
    refund_id = str((entry.get("payload") or {}).get("refund_id") or "")
    if refund_id:
        entry["refund"] = _load_refund(db, refund_id)
    return entry


def retry_dead_letter(
    db: Any, source_type: str, source_id: str, *, actor: str, reason: str = "",
) -> dict[str, Any]:
    """人工重试死信（幂等）：只重放原任务，不直接修改账务；“已处理”标记不清账。"""
    from cangqing_product import background_jobs as jobs

    now = _iso()
    if source_type == "background_job":
        row = _job_row(db, source_id)
        if row is None:
            return {"status": "not_found"}
        if row["status"] != "dead_letter":
            if row["status"] in ("pending", "running"):
                return {"status": "already_queued", "detail": "任务已在队列中，无需重复重试",
                        "task": row}
            return {"status": "not_dead_letter", "detail": "仅死信任务可人工重试", "status_now": row["status"]}
        replayed = jobs.replay_dead_letter_job(db, row["tenant_id"], source_id)
        refund_id = str((row["payload"] or {}).get("refund_id") or "")
        if refund_id:
            # 人工重试重置自动恢复计数，但只走正常恢复逻辑（状态/权限/冻结校验不变）
            db.execute(
                "UPDATE refund_order SET recovery_exhausted = 0, recovery_attempts = 0, updated_at = ? "
                "WHERE refund_id = ? AND status NOT IN (?, ?, ?, ?)",
                (_iso(), refund_id, STATUS_COMPLETED, STATUS_REJECTED, STATUS_CANCELLED, STATUS_EXPIRED),
            )
            _event(db, refund_id, "MANUAL_RECOVERY_RETRY", actor=actor, reason=reason,
                   detail={"source_id": source_id})
        _system_audit(db, action="billing.dead_letter.retry", refund_id=refund_id,
                      reason=reason, before={"status": "dead_letter"}, after={"status": "pending"},
                      actor=actor or "ops")
        return {"status": "replayed", "task": _job_row(db, source_id), "detail": "死信任务已重新入队"}
    if source_type == "billing_outbox":
        row = _outbox_row(db, source_id)
        if row is None:
            return {"status": "not_found"}
        if row["status"] in ("pending", "processing"):
            return {"status": "already_queued", "detail": "任务已在队列中，无需重复重试", "task": row}
        if row["status"] != "dead_letter":
            return {"status": "not_dead_letter", "detail": "仅死信任务可人工重试", "status_now": row["status"]}
        cur = db.execute(
            "UPDATE billing_outbox SET status = 'pending', attempts = 0, last_error = '', "
            "run_at = ?, updated_at = ? WHERE outbox_id = ? AND status = 'dead_letter'",
            (now, now, source_id),
        )
        if getattr(cur, "rowcount", 1) == 0:
            return {"status": "already_queued", "detail": "任务状态已变更"}
        try:
            from cangqing_product import background_jobs as jobs_bg

            jobs_bg.enqueue_job(
                "default", JOB_TYPE_OUTBOX_RELAY, f"outbox:{source_id}:{now}",
                {"tenant": "default"}, db=db,
            )
        except Exception:  # noqa: BLE001
            pass
        _system_audit(db, action="billing.dead_letter.retry", refund_id="", reason=reason,
                      before={"status": "dead_letter", "outbox_id": source_id},
                      after={"status": "pending"}, actor=actor or "ops")
        return {"status": "replayed", "task": _outbox_row(db, source_id), "detail": "死信事件已重新入队"}
    return {"status": "invalid_source_type"}


def ack_dead_letter(
    db: Any, source_type: str, source_id: str, *, actor: str, reason: str,
) -> dict[str, Any]:
    """标记已处理（必须填写原因）：只登记处置结论，不修改账务结果。"""
    text = str(reason or "").strip()
    if not text:
        return {"status": "reason_required", "detail": "标记已处理必须填写处理原因"}
    if source_type == "background_job":
        row = _job_row(db, source_id)
    elif source_type == "billing_outbox":
        row = _outbox_row(db, source_id)
    else:
        return {"status": "invalid_source_type"}
    if row is None:
        return {"status": "not_found"}
    existing = db.query(
        "SELECT ack_id, reason, handled_by, handled_at FROM billing_dead_letter_ack "
        "WHERE source_type = ? AND source_id = ?",
        (source_type, source_id),
    )
    if existing:
        return {"status": "already_acknowledged", "detail": "该任务已标记处理",
                "ack": {"reason": str(existing[0][1]), "handled_by": str(existing[0][2]),
                        "handled_at": str(existing[0][3])}}
    now = _iso()
    ack_id = f"ack-{_uid()}"
    db.execute(
        "INSERT INTO billing_dead_letter_ack (ack_id, source_type, source_id, reason, handled_by, handled_at) "
        "VALUES (?,?,?,?,?,?)",
        (ack_id, source_type, source_id, text[:500], actor[:64], now),
    )
    _system_audit(db, action="billing.dead_letter.ack", refund_id=str((row.get("payload") or {}).get("refund_id") or ""),
                  reason=text, before={"status": row.get("status")}, after={"acknowledged": True},
                  actor=actor or "ops")
    return {"status": "acknowledged", "source_type": source_type, "source_id": source_id,
            "reason": text, "handled_by": actor[:64], "handled_at": now,
            "note": "仅标记处置结论，不修改退款/积分账务结果"}


# ------------------------------------------------------------------ 详情/追踪
def refund_tracking(db: Any, refund: dict[str, Any]) -> dict[str, Any]:
    """退款详情追踪：订单、支付、批次消费明细、冻结与计算依据。"""
    order = _load_order(db, refund["order_id"])
    base, gift = _package_credit_lots(db, refund["user_id"], refund["order_id"])
    allocations_rows = db.query(
        "SELECT a.allocation_id, a.lot_id, a.order_id, a.tx_id, a.ref_type, a.ref_id, "
        "a.amount_micro, a.created_at, l.source, l.credit_kind FROM credit_consumption_allocation a "
        "LEFT JOIN credit_lot l ON l.lot_id = a.lot_id "
        "WHERE a.order_id = ? ORDER BY a.created_at, a.allocation_id LIMIT 200",
        (refund["order_id"],),
    ) if order else []
    reservations = db.query(
        "SELECT rl.reservation_id, rl.lot_id, rl.amount_micro, rl.settled_micro, rl.released_micro, "
        "r.created_at FROM credit_reservation_lot rl JOIN credit_reservation r "
        "ON r.reservation_id = rl.reservation_id WHERE rl.lot_id IN (?, ?) "
        "ORDER BY r.created_at LIMIT 200",
        ((base or {}).get("lot_id", ""), (gift or {}).get("lot_id", "")),
    )
    payment = None
    if refund["payment_transaction_id"]:
        tx_rows = db.query(
            "SELECT transaction_id, channel, channel_trade_no, amount_cents, status, created_at "
            "FROM payment_transaction WHERE transaction_id = ?",
            (refund["payment_transaction_id"],),
        )
        if tx_rows:
            payment = {
                "transaction_id": str(tx_rows[0][0]), "channel": str(tx_rows[0][1]),
                "channel_trade_no": str(tx_rows[0][2]), "amount_cents": int(tx_rows[0][3]),
                "status": str(tx_rows[0][4]), "created_at": str(tx_rows[0][5]),
            }
    return {
        "order": order,
        "payment": payment,
        "freeze": _load_freeze(db, refund["refund_id"]),
        "base_lot": base,
        "gift_lot": gift,
        "calc_basis": {
            "formula": "refund_amount = round(paid_cents * remaining_base_micro / original_base_micro, 2)",
            "paid_cents": refund["calc_paid_cents"],
            "base_granted_micro": refund["calc_base_granted_micro"],
            "base_remaining_micro": refund["calc_base_remaining_micro"],
            "gift_remaining_micro": refund["calc_gift_remaining_micro"],
            "refundable_cents": refund["calc_refundable_cents"],
            "digest": refund["calc_digest"],
            "snapshot": refund["calc_snapshot"],
        },
        "consumption_allocations": [{
            "allocation_id": str(r[0]), "lot_id": str(r[1]), "order_id": str(r[2]),
            "tx_id": str(r[3]), "ref_type": str(r[4]), "ref_id": str(r[5]),
            "amount_micro": int(r[6]), "created_at": str(r[7]),
            "lot_source": str(r[8] or ""), "credit_kind": str(r[9] or ""),
        } for r in allocations_rows],
        "reservation_lots": [{
            "reservation_id": str(r[0]), "lot_id": str(r[1]), "amount_micro": int(r[2]),
            "settled_micro": int(r[3]), "released_micro": int(r[4]), "created_at": str(r[5]),
        } for r in reservations],
        "events": refund_events(db, refund["refund_id"]),
    }
