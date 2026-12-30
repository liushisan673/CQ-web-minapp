"""W4/B5-1 个人账户账务底座（migration 077）。

账务不变量（对应《积分与用量计费中心实施规划》V2.8 §4.6/§8.12/§13.4）：
- 固定产品租户 → 一个 ``user_id`` 唯一对应一个 ``billing_account`` / ``credit_wallet``；懒创建且并发唯一。
- 预授权是 ``available_micro → frozen_micro`` 的冻结占用，不是实际消费；释放/结算用独立短事务。
- 余额更新全部是条件更新（``WHERE available_micro >= ?`` / CHECK 非负），不产生负余额。
- ``credit_transaction`` 与 ``billing_audit_log`` append-only（迁移内触发器拒 UPDATE/DELETE）。
- ``off`` 不写计费表、不创建 Context；``shadow`` 只模拟不冻结；``enforce`` 才真实预扣/结算。
- Shortfall 仅记录 ``shortfall_micro``，不欠费、不自动追扣。

消费端：``GET /api/billing/account|balance|lots|transactions``（仅本人）。
运营端：``/api/billing/ops/accounts*|rules|simulate|audit``（独立运营会话 + ``billing.*`` 权限
+ 原因 + 一次性 reauth + 幂等键 + 计费审计）。不提供跨用户自助接口，不接受客户端账户 ID。
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

BILLING_MODES = ("off", "shadow", "enforce")
CLIENT_TYPES = ("web", "miniapp")
ADJUST_TYPES = ("grant", "deduct", "compensate")
CONTEXT_STATUSES = frozenset({
    "created", "active", "waiting_approval", "quota_exhausted",
    "closing", "settling", "settled", "released", "expired",
})

#: 运营端可配置的规则键（数值/开关全部由运营端提供，代码不写死业务数值）。
RULE_KEYS = frozenset({
    "register_grant_micro", "register_grant_validity_days",
    "checkin_grant_micro", "checkin_member_grant_micro",
    "low_balance_threshold_micro", "reservation_ttl_seconds",
    "max_output_tokens", "preauth_safety_factor", "input_token_estimate_divisor",
    "min_preauth_micro", "max_preauth_micro",
    "settlement_retry_max", "outbox_retry_max",
    "refund_recovery_max_attempts", "refund_recovery_interval_seconds",
    "refund_channel_query_max_attempts",
})


def _iso(offset_seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def _uid() -> str:
    return uuid.uuid4().hex


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


#: 计费模式在运营端通过 ``billing_rule`` 单独存储（key 不在 RULE_KEYS 通用规则白名单中）。
BILLING_MODE_RULE_KEY = "billing_mode"
#: 环境变量锁定开关：设为 1 时计费模式只读环境变量 ``CQ_BILLING_MODE``，运营端不可切换。
BILLING_MODE_LOCK_ENV = "CQ_BILLING_MODE_LOCK"


def _env_billing_mode() -> str:
    mode = str(os.environ.get("CQ_BILLING_MODE", "off") or "off").strip().lower()
    return mode if mode in BILLING_MODES else "off"


def _billing_mode_lock() -> bool:
    lock = str(os.environ.get(BILLING_MODE_LOCK_ENV, "") or "").strip().lower()
    return lock in ("1", "true", "yes", "on")


def _db_billing_mode() -> str:
    """读取运营端设置的计费模式；表未迁移/不可用时返回空字符串（回退环境变量）。"""
    try:
        db = _db()
        rows = db.query(
            "SELECT value_json FROM billing_rule WHERE rule_key = ? AND status = 'active' LIMIT 1",
            (BILLING_MODE_RULE_KEY,),
        )
        if not rows:
            return ""
        value = _json(rows[0][0], {})
        raw = value.get("value") if isinstance(value, dict) else value
        mode = str(raw or "").strip().lower()
        return mode if mode in BILLING_MODES else ""
    except Exception:  # noqa: BLE001 - 存储未就绪时按未设置处理
        return ""


def billing_mode_status() -> dict[str, Any]:
    """当前有效计费模式及来源：环境变量锁定 > 运营端设置（DB）> 环境变量 > 默认 off。"""
    env_mode = _env_billing_mode()
    locked = _billing_mode_lock()
    db_mode = _db_billing_mode()
    if locked:
        effective, source = env_mode, "locked_env"
    elif db_mode:
        effective, source = db_mode, "db"
    elif str(os.environ.get("CQ_BILLING_MODE", "") or "").strip():
        effective, source = env_mode, "env"
    else:
        effective, source = "off", "default"
    return {
        "billing_mode": effective,
        "source": source,
        "env_mode": env_mode,
        "db_mode": db_mode,
        "locked": locked,
        "lock_env": BILLING_MODE_LOCK_ENV,
        "available_modes": list(BILLING_MODES),
    }


def billing_mode() -> str:
    return str(billing_mode_status()["billing_mode"])


def _json(value: Any, default: Any) -> Any:
    try:
        return json.loads(str(value or "")) if isinstance(value, str) else (value if value is not None else default)
    except (ValueError, TypeError):
        return default


def _db(tenant: str = "default") -> Any:
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant)


def _authed(request: Request) -> tuple[Any, str, str]:
    from cangqing_product.consumer import profile_user_id
    from cangqing_product.identity import gateway_actor

    actor, _role, tenant = gateway_actor(request)
    return _db(tenant), tenant, profile_user_id(tenant, actor)


def _mask(value: str) -> str:
    text = str(value or "")
    return text if len(text) <= 8 else f"{text[:4]}****{text[-4:]}"


def _storage_unavailable() -> JSONResponse:
    return JSONResponse(
        {"detail": "计费账务存储不可用，请确认已执行 migration 077", "code": "billing_unavailable"},
        status_code=503,
    )


# ------------------------------------------------------------------ 运营鉴权
def _ops_guard(db: Any, request: Request, permission: str) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    from cangqing_product.ops import _current_session, _forbidden, _password_change_required, _role_permissions

    session, error = _current_session(db, request)
    if error is not None:
        return None, error
    assert session is not None
    if session["account"]["must_change_password"]:
        return None, _password_change_required()
    _role_name, permissions = _role_permissions(db, session["account"]["role_id"])
    if permission not in permissions:
        return None, _forbidden(f"缺少权限码：{permission}")
    return session, None


def _ops_write_guard(
    db: Any, request: Request, permission: str,
) -> tuple[dict[str, Any] | None, str, str, JSONResponse | None]:
    """运营端资金写操作：会话 + 权限 + 原因 + 一次性 reauth + 幂等键。"""
    session, error = _ops_guard(db, request, permission)
    if error is not None:
        return None, "", "", error
    assert session is not None
    reason = unquote(str(request.headers.get("x-ops-reason", "") or "")).strip()[:500]
    if not reason:
        return None, "", "", JSONResponse({"detail": "写操作需提供 X-Ops-Reason 原因"}, status_code=400)
    idem = str(request.headers.get("idempotency-key", "") or "").strip()[:128]
    if not idem:
        return None, "", "", JSONResponse({"detail": "资金写操作需提供 Idempotency-Key"}, status_code=400)
    from cangqing_product.ops_center import _consume_reauth, _reauth_required

    if not _consume_reauth(db, request, session["account"]["account_id"]):
        return None, "", "", _reauth_required()
    return session, reason, idem, None


def billing_audit(
    db: Any, request: Request, *, action: str, target_type: str = "", target_id: str = "",
    actor_account_id: str = "", actor_name: str = "", reason: str = "",
    before: Any = None, after: Any = None, result: str = "success",
) -> None:
    """写入 append-only 计费审计（不记密钥/完整 PII）。"""
    try:
        db.execute(
            "INSERT INTO billing_audit_log (audit_id, action, target_type, target_id, "
            "actor_account_id, actor_name, reason, before_json, after_json, result, "
            "request_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                _uid(), action, target_type, target_id, actor_account_id, actor_name,
                reason[:500],
                "" if before is None else json.dumps(before, ensure_ascii=False, default=str),
                "" if after is None else json.dumps(after, ensure_ascii=False, default=str),
                result, request.headers.get("x-request-id", "")[:64], _iso(),
            ),
        )
    except Exception:  # noqa: BLE001 - 审计失败不阻断已通过校验的主流程
        pass


# ------------------------------------------------------------------ 账务领域
def resolve_personal_account(db: Any, user_id: str, tenant_id: str = "default") -> dict[str, str]:
    """T-19：一人一账户一钱包，懒创建且并发唯一（唯一约束兜底）。"""
    key = str(user_id or "").strip()
    if not key:
        raise ValueError("user_id required")
    now = _iso()
    with db.transaction():
        rows = db.query(
            "SELECT a.account_id, w.wallet_id, a.status, w.status FROM billing_account a "
            "JOIN credit_wallet w ON w.account_id = a.account_id WHERE a.user_id = ?",
            (key,),
        )
        if rows:
            return {
                "account_id": str(rows[0][0]), "wallet_id": str(rows[0][1]),
                "account_status": str(rows[0][2]), "wallet_status": str(rows[0][3]),
            }
        account_id, wallet_id = f"ba-{_uid()}", f"cw-{_uid()}"
        try:
            db.execute(
                "INSERT INTO billing_account (account_id, tenant_id, user_id, status, created_at, updated_at) "
                "VALUES (?,?,?,'active',?,?)",
                (account_id, tenant_id, key, now, now),
            )
            db.execute(
                "INSERT INTO credit_wallet (wallet_id, account_id, user_id, updated_at) VALUES (?,?,?,?)",
                (wallet_id, account_id, key, now),
            )
            return {
                "account_id": account_id, "wallet_id": wallet_id,
                "account_status": "active", "wallet_status": "active",
            }
        except Exception:  # noqa: BLE001 - 并发下唯一约束：重读已存在账户
            rows = db.query(
                "SELECT a.account_id, w.wallet_id, a.status, w.status FROM billing_account a "
                "JOIN credit_wallet w ON w.account_id = a.account_id WHERE a.user_id = ?",
                (key,),
            )
            if rows:
                return {
                    "account_id": str(rows[0][0]), "wallet_id": str(rows[0][1]),
                    "account_status": str(rows[0][2]), "wallet_status": str(rows[0][3]),
                }
            raise


def _wallet(db: Any, wallet_id: str) -> tuple[int, int, str]:
    rows = db.query(
        "SELECT available_micro, frozen_micro, status FROM credit_wallet WHERE wallet_id = ?",
        (wallet_id,),
    )
    if not rows:
        raise ValueError("wallet not found")
    return int(rows[0][0]), int(rows[0][1]), str(rows[0][2])


def _append_transaction(
    db: Any, *, account: dict[str, str], user_id: str, tx_type: str, amount_micro: int,
    available_delta: int, frozen_delta: int, balance_after: int, frozen_after: int,
    idempotency_key: str, lot_id: str = "", reservation_id: str = "",
    ref_type: str = "", ref_id: str = "", actor: str = "", reason: str = "",
) -> str:
    tx_id = f"tx-{_uid()}"
    db.execute(
        "INSERT INTO credit_transaction (tx_id, wallet_id, account_id, user_id, lot_id, "
        "reservation_id, type, amount_micro, available_delta_micro, frozen_delta_micro, "
        "balance_after_micro, frozen_after_micro, ref_type, ref_id, reversal_of_tx_id, "
        "idempotency_key, actor, reason, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'',?,?,?,?)",
        (
            tx_id, account["wallet_id"], account["account_id"], user_id,
            lot_id, reservation_id, tx_type, amount_micro, available_delta, frozen_delta,
            balance_after, frozen_after, ref_type, ref_id, idempotency_key, actor, reason[:500], _iso(),
        ),
    )
    return tx_id


#: 套餐积分批次：套餐内赠送积分优先于基础积分消费；多个套餐之间按购买时间 FIFO。
_PACKAGE_LOT_SOURCES = frozenset({"PACKAGE", "PACKAGE_GIFT"})


def ordered_consumable_lots(
    db: Any, wallet_id: str, *, now: str, usable_only: bool = True,
) -> list[tuple[str, int]]:
    """返回按消费优先级排序的可用批次 ``[(lot_id, remaining_micro), ...]``。

    规则：套餐批次优先于其他来源；套餐之间按订单购买时间（FIFO）排序，
    同一套餐内赠送批次（PACKAGE_GIFT）先于基础批次（PACKAGE）；其他批次沿用
    到期时间优先的既有规则。
    """
    expiry_clause = "AND (l.expires_at IS NULL OR l.expires_at > ?)" if usable_only else ""
    params: list[Any] = [wallet_id]
    if usable_only:
        params.append(now)
    rows = db.query(
        "SELECT l.lot_id, l.remaining_micro FROM credit_lot l "
        "LEFT JOIN commerce_order o ON o.order_id = l.source_ref "
        "WHERE l.wallet_id = ? AND l.status = 'active' AND l.remaining_micro > 0 "
        f"{expiry_clause} "
        "ORDER BY CASE WHEN l.source IN ('PACKAGE','PACKAGE_GIFT') THEN 0 ELSE 1 END, "
        "CASE WHEN l.source IN ('PACKAGE','PACKAGE_GIFT') THEN COALESCE(o.created_at, l.created_at) ELSE '' END, "
        "CASE WHEN l.source = 'PACKAGE_GIFT' THEN 0 WHEN l.source = 'PACKAGE' THEN 1 ELSE 2 END, "
        "CASE WHEN l.source IN ('PACKAGE','PACKAGE_GIFT') THEN '' ELSE COALESCE(l.expires_at, '9999') END, "
        "CASE WHEN l.source IN ('PACKAGE','PACKAGE_GIFT') THEN '' ELSE l.created_at END",
        tuple(params),
    )
    return [(str(r[0]), int(r[1])) for r in rows]


def _record_consumption_allocation(
    db: Any, *, wallet_id: str, user_id: str, lot_id: str, amount_micro: int,
    tx_id: str = "", ref_type: str = "", ref_id: str = "",
) -> None:
    """记录消费到具体批次的分配明细（用于套餐消费追踪与退款核算）。"""
    order_id = ""
    try:
        rows = db.query(
            "SELECT source, source_ref FROM credit_lot WHERE lot_id = ?", (lot_id,),
        )
        if rows and str(rows[0][0]) in ("PACKAGE", "PACKAGE_GIFT"):
            order_id = str(rows[0][1] or "")
        db.execute(
            "INSERT INTO credit_consumption_allocation (allocation_id, wallet_id, user_id, lot_id, "
            "order_id, tx_id, ref_type, ref_id, amount_micro, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (f"alloc-{_uid()}", wallet_id, user_id, lot_id, order_id, tx_id,
             ref_type, ref_id, int(amount_micro), _iso()),
        )
    except Exception:  # noqa: BLE001 - 旧库未迁移时不影响既有消费链路
        pass


def grant_credits(
    db: Any, *, user_id: str, amount_micro: int, source: str, source_ref: str,
    reason: str = "", actor: str = "", expires_at: str = "", idempotency_key: str = "",
    tenant_id: str = "default", credit_kind: str = "",
) -> dict[str, Any]:
    """后台发放/补偿：只生成批次与流水，余额走条件更新；同 source_ref 幂等。"""
    amount = int(amount_micro)
    if amount <= 0:
        return {"status": "invalid", "detail": "发放数量必须为正整数"}
    account = resolve_personal_account(db, user_id, tenant_id)
    if account["wallet_status"] != "active" or account["account_status"] != "active":
        return {"status": "frozen", "detail": "账户冻结/关闭，禁止发放"}
    ref = str(source_ref or idempotency_key or _uid())
    idem = str(idempotency_key or f"grant:{account['wallet_id']}:{source}:{ref}")
    lifetime_col = "lifetime_compensation_micro" if source in ("ADJUST_COMPENSATION",) else "lifetime_topup_micro"
    now = _iso()
    with db.transaction():
        exists = db.query(
            "SELECT lot_id, granted_micro FROM credit_lot WHERE wallet_id = ? AND source = ? AND source_ref = ?",
            (account["wallet_id"], source, ref),
        )
        if exists:
            return {"status": "duplicate", "lot_id": str(exists[0][0]), "amount_micro": int(exists[0][1])}
        cur = db.execute(
            f"UPDATE credit_wallet SET available_micro = available_micro + ?, "
            f"{lifetime_col} = {lifetime_col} + ?, updated_at = ? "
            f"WHERE wallet_id = ? AND status = 'active' AND available_micro >= 0",
            (amount, amount, now, account["wallet_id"]),
        )
        if getattr(cur, "rowcount", 1) == 0:
            return {"status": "frozen", "detail": "钱包不可用"}
        available, frozen, _status = _wallet(db, account["wallet_id"])
        lot_id = f"lot-{_uid()}"
        kind = str(credit_kind or "").strip().lower()
        if not kind and source == "PACKAGE":
            kind = "base"
        db.execute(
            "INSERT INTO credit_lot (lot_id, wallet_id, account_id, user_id, source, source_ref, "
            "granted_micro, remaining_micro, expires_at, status, created_at, credit_kind) "
            "VALUES (?,?,?,?,?,?,?,?,?,'active',?,?)",
            (lot_id, account["wallet_id"], account["account_id"], user_id, source, ref,
             amount, amount, expires_at or None, now, kind),
        )
        _append_transaction(
            db, account=account, user_id=user_id, tx_type="GRANT", amount_micro=amount,
            available_delta=amount, frozen_delta=0, balance_after=available, frozen_after=frozen,
            idempotency_key=idem, lot_id=lot_id, ref_type="credit_lot", ref_id=lot_id,
            actor=actor, reason=reason,
        )
        return {"status": "created", "lot_id": lot_id, "amount_micro": amount,
                "available_micro": available, "frozen_micro": frozen}


def deduct_credits(
    db: Any, *, user_id: str, amount_micro: int, reason: str = "", actor: str = "",
    idempotency_key: str = "", tenant_id: str = "default",
) -> dict[str, Any]:
    """后台扣除：按批次到期顺序扣，条件更新不允许超过可用余额。"""
    amount = int(amount_micro)
    if amount <= 0:
        return {"status": "invalid", "detail": "扣除数量必须为正整数"}
    account = resolve_personal_account(db, user_id, tenant_id)
    if account["wallet_status"] != "active" or account["account_status"] != "active":
        return {"status": "frozen", "detail": "账户冻结/关闭，禁止扣除"}
    idem = str(idempotency_key or "").strip()
    if not idem:
        return {"status": "invalid", "detail": "扣除需幂等键"}
    now = _iso()
    with db.transaction():
        if db.query("SELECT tx_id FROM credit_transaction WHERE idempotency_key = ?", (idem,)):
            return {"status": "duplicate", "detail": "幂等键已处理"}
        cur = db.execute(
            "UPDATE credit_wallet SET available_micro = available_micro - ?, "
            "lifetime_consumed_micro = lifetime_consumed_micro + ?, updated_at = ? "
            "WHERE wallet_id = ? AND status = 'active' AND available_micro >= ?",
            (amount, amount, now, account["wallet_id"], amount),
        )
        if getattr(cur, "rowcount", 1) == 0:
            return {"status": "insufficient", "detail": "可用积分不足，不产生负余额"}
        remaining = amount
        lots = ordered_consumable_lots(db, account["wallet_id"], now=now, usable_only=False)
        allocations: list[tuple[str, int]] = []
        for lot_id, lot_remaining in lots:
            take = min(remaining, int(lot_remaining))
            if take <= 0:
                continue
            left = int(lot_remaining) - take
            db.execute(
                "UPDATE credit_lot SET remaining_micro = ?, consumed_micro = consumed_micro + ?, "
                "status = CASE WHEN ? = 0 THEN 'depleted' ELSE status END WHERE lot_id = ?",
                (left, take, left, lot_id),
            )
            allocations.append((lot_id, take))
            remaining -= take
            if remaining == 0:
                break
        if remaining > 0:  # 账务不变量被破坏时回滚整个短事务
            raise RuntimeError("批次与钱包余额不一致")
        available, frozen, _status = _wallet(db, account["wallet_id"])
        tx_id = _append_transaction(
            db, account=account, user_id=user_id, tx_type="DEDUCT", amount_micro=-amount,
            available_delta=-amount, frozen_delta=0, balance_after=available, frozen_after=frozen,
            idempotency_key=idem, ref_type="ops_adjust", ref_id=idem, actor=actor, reason=reason,
        )
        for lot_id, take in allocations:
            _record_consumption_allocation(
                db, wallet_id=account["wallet_id"], user_id=user_id, lot_id=lot_id,
                amount_micro=take, tx_id=tx_id, ref_type="ops_adjust", ref_id=idem,
            )
        return {"status": "created", "amount_micro": amount,
                "available_micro": available, "frozen_micro": frozen}


def active_pricing(db: Any) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT pricing_version_id, version_no, base_tokens_per_credit, rounding_mode "
        "FROM pricing_version WHERE status = 'active' LIMIT 1",
    )
    if not rows:
        return None
    return {
        "pricing_version_id": str(rows[0][0]), "version_no": int(rows[0][1]),
        "base_tokens_per_credit": int(rows[0][2]), "rounding_mode": str(rows[0][3]),
    }


def simulate_pricing(db: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """dry-run：纯计算，不写账务/不预扣/不改余额；未配置价格版本明确不可用。"""
    pricing = active_pricing(db)
    if pricing is None or pricing["base_tokens_per_credit"] <= 0:
        return {"available": False, "code": "pricing_version_unavailable",
                "detail": "尚未发布生效价格版本，暂不提供模拟结果"}
    model = str(payload.get("model") or "").strip()[:120]
    rows = db.query(
        "SELECT input_multiplier, output_multiplier, cache_read_multiplier, "
        "cache_write_multiplier, reasoning_multiplier FROM model_pricing "
        "WHERE pricing_version_id = ? AND model_name = ?",
        (pricing["pricing_version_id"], model),
    )
    def _mult(value: Any) -> float:
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return 1.0

    multipliers = [_mult(v) for v in rows[0]] if rows else [1.0] * 5
    buckets = (
        ("input_tokens", multipliers[0]), ("output_tokens", multipliers[1]),
        ("cache_read_tokens", multipliers[2]), ("cache_write_tokens", multipliers[3]),
        ("reasoning_tokens", multipliers[4]),
    )
    normalized = 0.0
    breakdown: dict[str, float] = {}
    for key, mult in buckets:
        try:
            tokens = max(0.0, float(payload.get(key) or 0))
        except (TypeError, ValueError):
            tokens = 0.0
        weighted = tokens * mult
        breakdown[key] = weighted
        normalized += weighted
    import math
    raw = normalized / float(pricing["base_tokens_per_credit"])
    rounding = pricing["rounding_mode"]
    credits_micro = int(math.ceil(raw) if rounding == "ceil" else math.floor(raw) if rounding == "floor" else round(raw))
    return {
        "available": True, "dry_run": True, "writes_ledger": False,
        "pricing_version_id": pricing["pricing_version_id"], "version_no": pricing["version_no"],
        "model": model, "multipliers": dict(zip((k for k, _ in buckets), multipliers)),
        "normalized_tokens": normalized, "token_breakdown": breakdown,
        "rounding_mode": rounding, "estimated_credits_micro": max(0, credits_micro),
    }


def _rule_int(db: Any, key: str, default: int) -> int:
    rows = db.query("SELECT value_json FROM billing_rule WHERE rule_key = ? AND status = 'active'", (key,))
    if not rows:
        return default
    value = _json(rows[0][0], {})
    try:
        return int(value.get("value", default)) if isinstance(value, dict) else int(value)
    except (TypeError, ValueError):
        return default


def open_context(
    db: Any, *, user_id: str, client_type: str = "web", run_id: str = "",
    session_id: str = "", estimated_micro: int = 0, mode: str = "",
    idempotency_key: str = "", tenant_id: str = "default",
) -> dict[str, Any]:
    """根 Run 计费上下文：off 不写表；shadow 只建上下文不冻结；enforce 预授权冻结。

    预授权额度由调用方按配置化估算给出；本函数不固定统一预扣金额。
    """
    billing_mode_value = mode if mode in BILLING_MODES else billing_mode()
    if billing_mode_value == "off":
        return {"billing_mode": "off", "created": False, "context_id": ""}
    idem = str(idempotency_key or "").strip()
    if idem:
        existing = db.query(
            "SELECT context_id, billing_mode, reserved_micro FROM billing_context WHERE idempotency_key = ?",
            (idem,),
        )
        if existing:
            return {"billing_mode": str(existing[0][1]), "created": False,
                    "context_id": str(existing[0][0]), "duplicate": True,
                    "reserved_micro": int(existing[0][2])}
    account = resolve_personal_account(db, user_id, tenant_id)
    pricing = active_pricing(db)
    now = _iso()
    context_id = f"bctx-{_uid()}"
    ttl = max(60, _rule_int(db, "reservation_ttl_seconds", 3600))
    with db.transaction():
        db.execute(
            "INSERT INTO billing_context (context_id, context_type, root_context_id, user_id, "
            "account_id, wallet_id, run_id, session_id, client_type, billing_mode, "
            "pricing_version_id, pricing_snapshot_json, reserved_micro, status, expires_at, "
            "idempotency_key, created_at, updated_at) "
            "VALUES (?,'ROOT',?,?,?,?,?,?,?,?,?,?,?,'active',?,?,?,?)",
            (
                context_id, context_id, user_id, account["account_id"], account["wallet_id"],
                run_id, session_id, client_type, billing_mode_value,
                pricing["pricing_version_id"] if pricing else "",
                json.dumps(pricing or {}, ensure_ascii=False), 0,
                _iso(ttl), idem, now, now,
            ),
        )
    if billing_mode_value == "shadow":
        return {"billing_mode": "shadow", "created": True, "context_id": context_id,
                "reserved_micro": 0, "simulated_only": True}
    result = reserve_credits(
        db, user_id=user_id, context_id=context_id, amount_micro=int(estimated_micro),
        tenant_id=tenant_id,
    )
    return {"billing_mode": "enforce", "created": True, "context_id": context_id, **result}


def reserve_credits(
    db: Any, *, user_id: str, context_id: str, amount_micro: int,
    tenant_id: str = "default",
) -> dict[str, Any]:
    """Run 级预授权：``available → frozen``，条件更新 + 批次分配，短事务。"""
    amount = int(amount_micro or 0)
    if amount <= 0:
        return {"status": "skipped", "reserved_micro": 0}
    account = resolve_personal_account(db, user_id, tenant_id)
    if account["wallet_status"] != "active" or account["account_status"] != "active":
        return {"status": "frozen", "detail": "账户冻结/关闭"}
    now = _iso()
    with db.transaction():
        cur = db.execute(
            "UPDATE credit_wallet SET available_micro = available_micro - ?, "
            "frozen_micro = frozen_micro + ?, updated_at = ? "
            "WHERE wallet_id = ? AND status = 'active' AND available_micro >= ?",
            (amount, amount, now, account["wallet_id"], amount),
        )
        if getattr(cur, "rowcount", 1) == 0:
            db.execute(
                "UPDATE billing_context SET status = 'quota_exhausted', updated_at = ? WHERE context_id = ?",
                (now, context_id),
            )
            return {"status": "quota_exhausted", "reserved_micro": 0,
                    "detail": "可用积分不足，不创建 Core Run"}
        reservation_id = f"res-{_uid()}"
        rows = db.query(
            "SELECT expires_at, status FROM billing_context WHERE context_id = ?", (context_id,),
        )
        expires_at = str(rows[0][0]) if rows else ""
        db.execute(
            "INSERT INTO credit_reservation (reservation_id, context_id, wallet_id, user_id, "
            "amount_micro, outstanding_micro, status, expires_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,'ACTIVE',?,?,?)",
            (reservation_id, context_id, account["wallet_id"], user_id,
             amount, amount, expires_at or None, now, now),
        )
        remaining = amount
        lots = ordered_consumable_lots(db, account["wallet_id"], now=now, usable_only=True)
        for lot_id, lot_remaining in lots:
            take = min(remaining, int(lot_remaining))
            if take <= 0:
                continue
            db.execute(
                "UPDATE credit_lot SET remaining_micro = remaining_micro - ?, "
                "frozen_micro = frozen_micro + ? WHERE lot_id = ?",
                (take, take, lot_id),
            )
            db.execute(
                "INSERT INTO credit_reservation_lot (reservation_lot_id, reservation_id, lot_id, "
                "amount_micro, created_at) VALUES (?,?,?,?,?)",
                (f"rl-{_uid()}", reservation_id, lot_id, take, now),
            )
            remaining -= take
            if remaining == 0:
                break
        if remaining > 0:
            raise RuntimeError("批次与钱包余额不一致")
        db.execute(
            "UPDATE billing_context SET reserved_micro = reserved_micro + ?, status = 'active', "
            "updated_at = ? WHERE context_id = ?",
            (amount, now, context_id),
        )
        available, frozen, _status = _wallet(db, account["wallet_id"])
        _append_transaction(
            db, account=account, user_id=user_id, tx_type="RESERVE", amount_micro=amount,
            available_delta=-amount, frozen_delta=amount, balance_after=available,
            frozen_after=frozen, idempotency_key=f"reserve:{reservation_id}",
            reservation_id=reservation_id, ref_type="billing_context", ref_id=context_id,
        )
        return {"status": "reserved", "reservation_id": reservation_id, "reserved_micro": amount,
                "available_micro": available, "frozen_micro": frozen}


def _outstanding_reservation(db: Any, reservation_id: str) -> tuple[Any, ...] | None:
    rows = db.query(
        "SELECT reservation_id, context_id, wallet_id, user_id, amount_micro, settled_micro, "
        "released_micro, outstanding_micro, status FROM credit_reservation WHERE reservation_id = ?",
        (reservation_id,),
    )
    return rows[0] if rows else None


def release_context(db: Any, context_id: str, *, reason: str = "") -> dict[str, Any]:
    """释放预授权：frozen → available，状态 RELEASED；幂等。"""
    now = _iso()
    with db.transaction():
        rows = db.query(
            "SELECT reservation_id FROM credit_reservation WHERE context_id = ? AND status = 'ACTIVE'",
            (context_id,),
        )
        if not rows:
            return {"status": "noop"}
        released_total = 0
        for (reservation_id,) in rows:
            res = _outstanding_reservation(db, reservation_id)
            if res is None:
                continue
            amount = int(res[7])
            if amount <= 0:
                continue
            cur = db.execute(
                "UPDATE credit_wallet SET available_micro = available_micro + ?, "
                "frozen_micro = frozen_micro - ?, updated_at = ? "
                "WHERE wallet_id = ? AND frozen_micro >= ?",
                (amount, amount, now, res[2], amount),
            )
            if getattr(cur, "rowcount", 1) == 0:
                raise RuntimeError("冻结余额不足，拒绝释放")
            lots = db.query(
                "SELECT reservation_lot_id, lot_id, amount_micro, settled_micro, released_micro "
                "FROM credit_reservation_lot WHERE reservation_id = ?",
                (reservation_id,),
            )
            for rl_id, lot_id, allocated, settled, released in lots:
                back = int(allocated) - int(settled) - int(released)
                if back <= 0:
                    continue
                db.execute(
                    "UPDATE credit_lot SET remaining_micro = remaining_micro + ?, "
                    "frozen_micro = frozen_micro - ? WHERE lot_id = ?",
                    (back, back, lot_id),
                )
                db.execute(
                    "UPDATE credit_reservation_lot SET released_micro = released_micro + ? "
                    "WHERE reservation_lot_id = ?",
                    (back, rl_id),
                )
            db.execute(
                "UPDATE credit_reservation SET released_micro = released_micro + ?, "
                "outstanding_micro = 0, status = 'RELEASED', updated_at = ? WHERE reservation_id = ?",
                (amount, now, reservation_id),
            )
            rows_wallet = db.query(
                "SELECT account_id, user_id FROM billing_account WHERE user_id = ?", (res[3],),
            )
            account = {"wallet_id": str(res[2]),
                       "account_id": str(rows_wallet[0][0]) if rows_wallet else ""}
            available, frozen, _status = _wallet(db, str(res[2]))
            _append_transaction(
                db, account=account, user_id=str(res[3]), tx_type="RELEASE", amount_micro=amount,
                available_delta=amount, frozen_delta=-amount, balance_after=available,
                frozen_after=frozen, idempotency_key=f"release:{reservation_id}",
                reservation_id=reservation_id, ref_type="billing_context", ref_id=context_id,
                reason=reason,
            )
            released_total += amount
        db.execute(
            "UPDATE billing_context SET status = 'released', updated_at = ? WHERE context_id = ?",
            (now, context_id),
        )
        return {"status": "released", "released_micro": released_total}


def settle_context(db: Any, context_id: str, *, actual_micro: int = 0) -> dict[str, Any]:
    """最终结算：frozen → 已消费；同根 Context 仅一次有效结算；Shortfall 只记录不欠费。

    结算/释放全部在同一短事务内完成（``Database.transaction`` 不支持嵌套）。
    """
    now = _iso()
    with db.transaction():
        if db.query("SELECT settlement_id FROM billing_settlement WHERE root_context_id = ?", (context_id,)):
            return {"status": "duplicate"}
        ctx = db.query(
            "SELECT billing_mode, user_id, account_id, wallet_id FROM billing_context WHERE context_id = ?",
            (context_id,),
        )
        if not ctx:
            return {"status": "not_found"}
        mode, user_id, account_id, wallet_id = (str(ctx[0][0]), str(ctx[0][1]),
                                                str(ctx[0][2]), str(ctx[0][3]))
        account = {"account_id": account_id, "wallet_id": wallet_id}
        if mode == "shadow":
            simulated = max(0, int(actual_micro or 0))
            db.execute(
                "INSERT INTO billing_settlement (settlement_id, root_context_id, simulated_micro, "
                "status, settled_at) VALUES (?,?,?,'shadow_computed',?)",
                (f"set-{_uid()}", context_id, simulated, now),
            )
            db.execute(
                "UPDATE billing_context SET actual_micro = ?, status = 'settled', settled_at = ?, "
                "updated_at = ? WHERE context_id = ?",
                (int(actual_micro or 0), now, now, context_id),
            )
            return {"status": "settled", "simulated_micro": simulated, "consumed_micro": 0,
                    "shortfall_micro": 0, "billing_mode": "shadow"}
        rows = db.query(
            "SELECT reservation_id, outstanding_micro FROM credit_reservation "
            "WHERE context_id = ? AND status = 'ACTIVE'",
            (context_id,),
        )
        reserved = sum(int(r[1]) for r in rows)
        requested = max(0, int(actual_micro or 0))
        shortfall = max(0, requested - reserved)
        left = min(reserved, requested)
        consumed = 0
        released = 0
        for reservation_id, outstanding in rows:
            outstanding = int(outstanding)
            use = min(left, outstanding)
            rest = outstanding - use
            if outstanding > 0:
                cur = db.execute(
                    "UPDATE credit_wallet SET frozen_micro = frozen_micro - ?, "
                    "available_micro = available_micro + ?, "
                    "lifetime_consumed_micro = lifetime_consumed_micro + ?, updated_at = ? "
                    "WHERE wallet_id = ? AND frozen_micro >= ?",
                    (outstanding, rest, use, now, wallet_id, outstanding),
                )
                if getattr(cur, "rowcount", 1) == 0:
                    raise RuntimeError("冻结余额不足，拒绝结算")
            lots = db.query(
                "SELECT reservation_lot_id, lot_id, amount_micro, settled_micro, released_micro "
                "FROM credit_reservation_lot WHERE reservation_id = ?",
                (reservation_id,),
            )
            use_left, rest_left = use, rest
            for rl_id, lot_id, allocated, settled, released_micro in lots:
                open_amount = int(allocated) - int(settled) - int(released_micro)
                take_use = min(use_left, open_amount)
                take_rest = min(rest_left, open_amount - take_use)
                if take_use > 0:
                    db.execute(
                        "UPDATE credit_lot SET frozen_micro = frozen_micro - ?, "
                        "consumed_micro = consumed_micro + ? WHERE lot_id = ?",
                        (take_use, take_use, lot_id),
                    )
                    db.execute(
                        "UPDATE credit_reservation_lot SET settled_micro = settled_micro + ? "
                        "WHERE reservation_lot_id = ?",
                        (take_use, rl_id),
                    )
                    use_left -= take_use
                if take_rest > 0:
                    db.execute(
                        "UPDATE credit_lot SET frozen_micro = frozen_micro - ?, "
                        "remaining_micro = remaining_micro + ? WHERE lot_id = ?",
                        (take_rest, take_rest, lot_id),
                    )
                    db.execute(
                        "UPDATE credit_reservation_lot SET released_micro = released_micro + ? "
                        "WHERE reservation_lot_id = ?",
                        (take_rest, rl_id),
                    )
                    rest_left -= take_rest
                if use_left == 0 and rest_left == 0:
                    break
            if use_left or rest_left:
                raise RuntimeError("预授权批次明细与冻结金额不一致")
            db.execute(
                "UPDATE credit_reservation SET settled_micro = settled_micro + ?, "
                "released_micro = released_micro + ?, outstanding_micro = 0, "
                "status = ?, updated_at = ? WHERE reservation_id = ?",
                (use, rest, "SETTLED" if use > 0 else "RELEASED", now, reservation_id),
            )
            available, frozen, _status = _wallet(db, wallet_id)
            if use > 0:
                _append_transaction(
                    db, account=account, user_id=user_id, tx_type="SETTLE", amount_micro=-use,
                    available_delta=0, frozen_delta=-use, balance_after=available, frozen_after=frozen,
                    idempotency_key=f"settle:{context_id}:{reservation_id}",
                    reservation_id=str(reservation_id), ref_type="billing_context", ref_id=context_id,
                )
            if rest > 0:
                _append_transaction(
                    db, account=account, user_id=user_id, tx_type="RELEASE", amount_micro=rest,
                    available_delta=rest, frozen_delta=-rest, balance_after=available,
                    frozen_after=frozen, idempotency_key=f"release:{context_id}:{reservation_id}",
                    reservation_id=str(reservation_id), ref_type="billing_context", ref_id=context_id,
                    reason="结算释放未消费预授权",
                )
            consumed += use
            released += rest
            left -= use
        db.execute(
            "INSERT INTO billing_settlement (settlement_id, root_context_id, amount_micro, "
            "shortfall_micro, status, settled_at) VALUES (?,?,?,?,'settled',?)",
            (f"set-{_uid()}", context_id, consumed, shortfall, now),
        )
        db.execute(
            "UPDATE billing_context SET actual_micro = ?, consumed_micro = ?, shortfall_micro = ?, "
            "status = 'settled', settled_at = ?, updated_at = ? WHERE context_id = ?",
            (requested, consumed, shortfall, now, now, context_id),
        )
        return {"status": "settled", "consumed_micro": consumed, "released_micro": released,
                "shortfall_micro": shortfall, "simulated_micro": 0, "billing_mode": "enforce"}


# ------------------------------------------------------------------ 路由
class GrantIn(BaseModel):
    amount_micro: int = Field(gt=0)
    source: str = "ADJUST_GRANT"
    source_ref: str = ""
    expires_at: str = ""
    reason: str = ""


class AdjustIn(BaseModel):
    type: str
    amount_micro: int = Field(gt=0)
    reason: str = ""


class RuleIn(BaseModel):
    value: Any
    reason: str = ""


class BillingModeIn(BaseModel):
    mode: str = ""
    reason: str = ""


class SimulateIn(BaseModel):
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0


ROUNDING_MODES = ("ceil", "round", "floor")


class PricingVersionIn(BaseModel):
    base_tokens_per_credit: int = Field(gt=0)
    rounding_mode: str = "ceil"
    effective_at: str = ""


class PricingVersionPatchIn(BaseModel):
    base_tokens_per_credit: int | None = None
    rounding_mode: str | None = None
    effective_at: str | None = None


class PublishIn(BaseModel):
    effective_at: str = ""


class ModelPricingIn(BaseModel):
    model_name: str = Field(min_length=1, max_length=120)
    input_multiplier: Any = "1"
    output_multiplier: Any = "1"
    cache_read_multiplier: Any = "1"
    cache_write_multiplier: Any = "1"
    reasoning_multiplier: Any = "1"
    cost_input_micro: int = Field(default=0, ge=0)
    cost_output_micro: int = Field(default=0, ge=0)


class ResourcePricingIn(BaseModel):
    resource_key: str = Field(min_length=1, max_length=120)
    unit_price_micro: int = Field(default=0, ge=0)


def create_billing_router() -> APIRouter:
    router = APIRouter()

    # ---------------------------------------------------------- 消费端自助（本人）
    @router.get("/api/billing/account")
    async def my_account(request: Request) -> JSONResponse:
        try:
            db, tenant, user_id = _authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        mode = billing_mode()
        if mode == "off":
            return JSONResponse({"enabled": False, "billing_mode": "off", "detail": "暂未开通"})
        try:
            account = resolve_personal_account(db, user_id, tenant)
            rows = db.query(
                "SELECT available_micro, frozen_micro, lifetime_topup_micro, lifetime_consumed_micro, "
                "lifetime_refund_micro, lifetime_compensation_micro, status, updated_at "
                "FROM credit_wallet WHERE wallet_id = ?",
                (account["wallet_id"],),
            )
            row = rows[0] if rows else (0, 0, 0, 0, 0, 0, "active", "")
            return JSONResponse({
                "enabled": True, "billing_mode": mode,
                "account_status": account["account_status"], "wallet_status": account["wallet_status"],
                "available_micro": int(row[0]), "frozen_micro": int(row[1]),
                "balance_micro": int(row[0]) + int(row[1]),
                "lifetime_topup_micro": int(row[2]), "lifetime_consumed_micro": int(row[3]),
                "lifetime_refund_micro": int(row[4]), "lifetime_compensation_micro": int(row[5]),
                "status": str(row[6]), "updated_at": str(row[7] or ""),
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/balance")
    async def my_balance(request: Request) -> JSONResponse:
        try:
            db, tenant, user_id = _authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing_mode() == "off":
            return JSONResponse({"enabled": False, "billing_mode": "off", "detail": "暂未开通"})
        try:
            account = resolve_personal_account(db, user_id, tenant)
            available, frozen, _status = _wallet(db, account["wallet_id"])
            rows = db.query(
                "SELECT lot_id, remaining_micro, expires_at FROM credit_lot "
                "WHERE wallet_id = ? AND status = 'active' AND remaining_micro > 0 "
                "AND expires_at IS NOT NULL ORDER BY expires_at LIMIT 1",
                (account["wallet_id"],),
            )
            soonest = rows[0] if rows else None
            return JSONResponse({
                "enabled": True, "available_micro": available, "frozen_micro": frozen,
                "balance_micro": available + frozen, "status": account["wallet_status"],
                "expiring_soon": None if soonest is None else {
                    "lot_id": str(soonest[0]), "remaining_micro": int(soonest[1]),
                    "expires_at": str(soonest[2] or ""),
                },
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/lots")
    async def my_lots(request: Request, page: int = 1, page_size: int = 20) -> JSONResponse:
        try:
            db, tenant, user_id = _authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing_mode() == "off":
            return JSONResponse({"enabled": False, "billing_mode": "off", "items": [], "total": 0})
        pg, size = max(1, page), max(1, min(page_size, 100))
        try:
            account = resolve_personal_account(db, user_id, tenant)
            rows = db.query(
                "SELECT lot_id, source, granted_micro, remaining_micro, frozen_micro, consumed_micro, "
                "expired_micro, expires_at, status, created_at FROM credit_lot WHERE wallet_id = ? "
                "ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (account["wallet_id"], size, (pg - 1) * size),
            )
            total = db.query("SELECT COUNT(*) FROM credit_lot WHERE wallet_id = ?", (account["wallet_id"],))
            return JSONResponse({
                "enabled": True, "items": [_lot_dict(r) for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/transactions")
    async def my_transactions(request: Request, page: int = 1, page_size: int = 20) -> JSONResponse:
        try:
            db, _tenant, user_id = _authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing_mode() == "off":
            return JSONResponse({"enabled": False, "billing_mode": "off", "items": [], "total": 0})
        pg, size = max(1, page), max(1, min(page_size, 100))
        try:
            rows = db.query(
                "SELECT tx_id, type, amount_micro, available_delta_micro, frozen_delta_micro, "
                "balance_after_micro, frozen_after_micro, ref_type, ref_id, reason, created_at "
                "FROM credit_transaction WHERE user_id = ? ORDER BY created_at DESC, tx_id DESC "
                "LIMIT ? OFFSET ?",
                (user_id, size, (pg - 1) * size),
            )
            total = db.query("SELECT COUNT(*) FROM credit_transaction WHERE user_id = ?", (user_id,))
            return JSONResponse({
                "enabled": True,
                "items": [{
                    "tx_id": str(r[0]), "type": str(r[1]), "amount_micro": int(r[2]),
                    "available_delta_micro": int(r[3]), "frozen_delta_micro": int(r[4]),
                    "balance_after_micro": int(r[5]), "frozen_after_micro": int(r[6]),
                    "ref_type": str(r[7]), "ref_id": str(r[8]), "reason": str(r[9]),
                    "created_at": str(r[10]),
                } for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/usage")
    async def my_usage(request: Request, page: int = 1, page_size: int = 20) -> JSONResponse:
        try:
            db, _tenant, user_id = _authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing_mode() == "off":
            return JSONResponse({"enabled": False, "billing_mode": "off", "items": [], "total": 0})
        pg, size = max(1, page), max(1, min(page_size, 100))
        try:
            rows = db.query(
                "SELECT usage_event_id, root_context_id, event_type, model, input_tokens, "
                "output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens, "
                "total_tokens, chargeable, amount_micro, billing_mode, error_kind, created_at "
                "FROM usage_event WHERE user_id = ? ORDER BY created_at DESC, usage_event_id DESC "
                "LIMIT ? OFFSET ?",
                (user_id, size, (pg - 1) * size),
            )
            total = db.query("SELECT COUNT(*) FROM usage_event WHERE user_id = ?", (user_id,))
            return JSONResponse({
                "enabled": True,
                "items": [{
                    "usage_event_id": str(r[0]), "context_id": str(r[1]),
                    "event_type": str(r[2]), "model": str(r[3]),
                    "input_tokens": int(r[4]), "output_tokens": int(r[5]),
                    "cache_read_tokens": int(r[6]), "cache_write_tokens": int(r[7]),
                    "reasoning_tokens": int(r[8]), "total_tokens": int(r[9]),
                    "chargeable": bool(r[10]), "amount_micro": int(r[11]),
                    "billing_mode": str(r[12]), "error_kind": str(r[13]),
                    "created_at": str(r[14]),
                } for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/runs/{context_id}")
    async def my_run_bill(context_id: str, request: Request) -> JSONResponse:
        """本人任务账单：预扣/已用/结算/状态如实展示，不显示假成功。"""
        try:
            db, _tenant, user_id = _authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing_mode() == "off":
            return JSONResponse({"enabled": False, "billing_mode": "off", "detail": "暂未开通"})
        try:
            rows = db.query(
                "SELECT context_id, billing_mode, status, reserved_micro, actual_micro, "
                "consumed_micro, shortfall_micro, pricing_version_id, created_at, settled_at "
                "FROM billing_context WHERE context_id = ? AND user_id = ?",
                (context_id, user_id),
            )
            if not rows:
                return JSONResponse({"detail": "任务账单不存在"}, status_code=404)
            r = rows[0]
            usage = db.query(
                "SELECT COUNT(*), COALESCE(SUM(amount_micro), 0) FROM usage_event "
                "WHERE root_context_id = ? AND chargeable = 1",
                (context_id,),
            )
            details = db.query(
                "SELECT COALESCE(SUM(settled_micro), 0), COALESCE(SUM(unpaid_micro), 0) "
                "FROM billing_detail WHERE usage_event_id IN "
                "(SELECT usage_event_id FROM usage_event WHERE root_context_id = ?)",
                (context_id,),
            )
            return JSONResponse({
                "enabled": True, "context_id": str(r[0]), "billing_mode": str(r[1]),
                "status": str(r[2]), "reserved_micro": int(r[3]), "actual_micro": int(r[4]),
                "consumed_micro": int(r[5]), "shortfall_micro": int(r[6]),
                "pricing_version_id": str(r[7]), "created_at": str(r[8]),
                "settled_at": str(r[9] or ""),
                "chargeable_events": int(usage[0][0]) if usage else 0,
                "accrued_micro": int(usage[0][1]) if usage else 0,
                "settled_micro": int(details[0][0]) if details else 0,
                "unpaid_micro": int(details[0][1]) if details else 0,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------------- 运营端：账户
    @router.get("/api/billing/ops/accounts")
    async def ops_accounts(request: Request, keyword: str = "", status: str = "",
                           page: int = 1, page_size: int = 20) -> JSONResponse:
        db = _db()
        session, error = _ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        pg, size = max(1, page), max(1, min(page_size, 100))
        try:
            where, params = ["1=1"], []
            if status:
                where.append("a.status = ?")
                params.append(status)
            if keyword:
                where.append("(a.user_id LIKE ? OR a.account_id LIKE ?)")
                params += [f"%{keyword[:64]}%", f"%{keyword[:64]}%"]
            clause = " AND ".join(where)
            rows = db.query(
                f"SELECT a.account_id, a.user_id, a.status, a.created_at, w.wallet_id, "
                f"w.available_micro, w.frozen_micro, w.status FROM billing_account a "
                f"LEFT JOIN credit_wallet w ON w.account_id = a.account_id WHERE {clause} "
                f"ORDER BY a.created_at DESC LIMIT ? OFFSET ?",
                (*params, size, (pg - 1) * size),
            )
            total = db.query(f"SELECT COUNT(*) FROM billing_account a WHERE {clause}", tuple(params))
            return JSONResponse({
                "items": [{
                    "account_id": str(r[0]), "masked_user_id": _mask(r[1]), "status": str(r[2]),
                    "created_at": str(r[3]), "wallet_id": str(r[4] or ""),
                    "available_micro": int(r[5] or 0), "frozen_micro": int(r[6] or 0),
                    "wallet_status": str(r[7] or ""),
                } for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/accounts/{account_id}")
    async def ops_account_detail(account_id: str, request: Request) -> JSONResponse:
        db = _db()
        session, error = _ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            rows = db.query(
                "SELECT account_id, user_id, status, created_at FROM billing_account WHERE account_id = ?",
                (account_id,),
            )
            if not rows:
                return JSONResponse({"detail": "账户不存在"}, status_code=404)
            wallets = db.query(
                "SELECT wallet_id, available_micro, frozen_micro, lifetime_topup_micro, "
                "lifetime_consumed_micro, status FROM credit_wallet WHERE account_id = ?",
                (account_id,),
            )
            wallet_id = str(wallets[0][0]) if wallets else ""
            lots = db.query(
                "SELECT lot_id, source, granted_micro, remaining_micro, frozen_micro, consumed_micro, "
                "expired_micro, expires_at, status, created_at FROM credit_lot WHERE wallet_id = ? "
                "ORDER BY created_at DESC LIMIT 100",
                (wallet_id,),
            ) if wallet_id else []
            txs = db.query(
                "SELECT tx_id, type, amount_micro, available_delta_micro, frozen_delta_micro, "
                "balance_after_micro, created_at FROM credit_transaction WHERE wallet_id = ? "
                "ORDER BY created_at DESC LIMIT 100",
                (wallet_id,),
            ) if wallet_id else []
            reservations = db.query(
                "SELECT reservation_id, context_id, amount_micro, outstanding_micro, status, created_at "
                "FROM credit_reservation WHERE wallet_id = ? ORDER BY created_at DESC LIMIT 100",
                (wallet_id,),
            ) if wallet_id else []
            assert session is not None
            billing_audit(
                db, request, action="billing.account.view", target_type="billing_account",
                target_id=account_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"],
            )
            return JSONResponse({
                "account": {"account_id": str(rows[0][0]), "masked_user_id": _mask(rows[0][1]),
                            "status": str(rows[0][2]), "created_at": str(rows[0][3])},
                "wallet": None if not wallets else {
                    "wallet_id": wallet_id, "available_micro": int(wallets[0][1]),
                    "frozen_micro": int(wallets[0][2]), "lifetime_topup_micro": int(wallets[0][3]),
                    "lifetime_consumed_micro": int(wallets[0][4]), "status": str(wallets[0][5]),
                },
                "lots": [_lot_dict(r) for r in lots],
                "transactions": [{
                    "tx_id": str(r[0]), "type": str(r[1]), "amount_micro": int(r[2]),
                    "available_delta_micro": int(r[3]), "frozen_delta_micro": int(r[4]),
                    "balance_after_micro": int(r[5]), "created_at": str(r[6]),
                } for r in txs],
                "reservations": [{
                    "reservation_id": str(r[0]), "context_id": str(r[1]),
                    "amount_micro": int(r[2]), "outstanding_micro": int(r[3]),
                    "status": str(r[4]), "created_at": str(r[5]),
                } for r in reservations],
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/accounts/{account_id}/grant")
    async def ops_grant(account_id: str, body: GrantIn, request: Request) -> JSONResponse:
        db = _db()
        session, reason, idem, error = _ops_write_guard(db, request, "billing.account.adjust")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query("SELECT user_id, tenant_id FROM billing_account WHERE account_id = ?", (account_id,))
            if not rows:
                return JSONResponse({"detail": "账户不存在"}, status_code=404)
            source = str(body.source or "ADJUST_GRANT")[:64]
            result = grant_credits(
                db, user_id=str(rows[0][0]), amount_micro=body.amount_micro, source=source,
                source_ref=str(body.source_ref or idem), reason=str(body.reason or reason),
                actor=session["account"]["username"], expires_at=body.expires_at,
                idempotency_key=idem, tenant_id=str(rows[0][1] or "default"),
            )
            if result["status"] in ("frozen", "invalid"):
                return JSONResponse({"detail": result.get("detail", "发放被拒绝"), **result}, status_code=409)
            billing_audit(
                db, request, action="billing.account.grant", target_type="billing_account",
                target_id=account_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason, after=result,
            )
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/accounts/{account_id}/adjust")
    async def ops_adjust(account_id: str, body: AdjustIn, request: Request) -> JSONResponse:
        db = _db()
        session, reason, idem, error = _ops_write_guard(db, request, "billing.account.adjust")
        if error is not None:
            return error
        assert session is not None
        if body.type not in ADJUST_TYPES:
            return JSONResponse({"detail": "type 仅支持 grant|deduct|compensate"}, status_code=400)
        try:
            rows = db.query("SELECT user_id, tenant_id FROM billing_account WHERE account_id = ?", (account_id,))
            if not rows:
                return JSONResponse({"detail": "账户不存在"}, status_code=404)
            user_id, tenant_id = str(rows[0][0]), str(rows[0][1] or "default")
            if body.type == "deduct":
                result = deduct_credits(
                    db, user_id=user_id, amount_micro=body.amount_micro,
                    reason=str(body.reason or reason), actor=session["account"]["username"],
                    idempotency_key=idem, tenant_id=tenant_id,
                )
            else:
                result = grant_credits(
                    db, user_id=user_id, amount_micro=body.amount_micro,
                    source="ADJUST_COMPENSATION" if body.type == "compensate" else "ADJUST_GRANT",
                    source_ref=idem, reason=str(body.reason or reason),
                    actor=session["account"]["username"], idempotency_key=idem, tenant_id=tenant_id,
                )
            if result["status"] in ("frozen", "invalid", "insufficient"):
                return JSONResponse({"detail": result.get("detail", "调整被拒绝"), **result}, status_code=409)
            billing_audit(
                db, request, action=f"billing.account.{body.type}", target_type="billing_account",
                target_id=account_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason, after=result,
            )
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------------- 运营端：规则/模拟/审计
    @router.get("/api/billing/ops/rules")
    async def ops_rules(request: Request) -> JSONResponse:
        db = _db()
        session, error = _ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            rows = db.query(
                "SELECT rule_key, value_json, status, updated_by, updated_at FROM billing_rule "
                "ORDER BY rule_key",
            )
            configured = {str(r[0]): _json(r[1], {}) for r in rows}
            return JSONResponse({
                "billing_mode": billing_mode(), "available_keys": sorted(RULE_KEYS),
                "rules": [{
                    "rule_key": key, "configured": key in configured,
                    "value": configured.get(key),
                } for key in sorted(RULE_KEYS)],
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/mode")
    async def ops_billing_mode(request: Request) -> JSONResponse:
        """当前有效计费模式与来源（环境变量锁定/运营端设置/环境变量/默认）。"""
        db = _db()
        _session, error = _ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            status = billing_mode_status()
            status["rule_key"] = BILLING_MODE_RULE_KEY
            return JSONResponse(status)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.put("/api/billing/ops/mode")
    async def ops_billing_mode_set(body: BillingModeIn, request: Request) -> JSONResponse:
        """运营端切换计费模式（off/shadow/enforce）：权限+原因+一次性 reauth+幂等键+计费审计。"""
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        mode = str(body.mode or "").strip().lower()
        if mode not in BILLING_MODES:
            return JSONResponse({"detail": "mode 仅支持 off|shadow|enforce"}, status_code=400)
        if _billing_mode_lock():
            return JSONResponse(
                {
                    "detail": "部署环境已锁定计费模式（CQ_BILLING_MODE_LOCK=1），运营端不可切换；请在服务端调整 CQ_BILLING_MODE 并重启",
                    "code": "billing_mode_locked",
                    "lock_env": BILLING_MODE_LOCK_ENV,
                },
                status_code=409,
            )
        try:
            before = billing_mode_status()
            db.execute(
                "INSERT INTO billing_rule (rule_id, rule_key, value_json, status, updated_by, updated_at) "
                "VALUES (?,?,?,'active',?,?) ON CONFLICT(rule_key) DO UPDATE SET "
                "value_json = excluded.value_json, status = 'active', "
                "updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                (f"rule-{_uid()}", BILLING_MODE_RULE_KEY,
                 json.dumps({"value": mode}, ensure_ascii=False),
                 session["account"]["username"], _iso()),
            )
            after = billing_mode_status()
            after["rule_key"] = BILLING_MODE_RULE_KEY
            billing_audit(
                db, request, action="billing.mode.update", target_type="billing_rule",
                target_id=BILLING_MODE_RULE_KEY,
                actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason,
                before={"billing_mode": before["billing_mode"], "source": before["source"]},
                after={"billing_mode": after["billing_mode"], "source": after["source"],
                       "mode": mode},
            )
            return JSONResponse(after)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.put("/api/billing/ops/rules/{rule_key}")
    async def ops_rule_upsert(rule_key: str, body: RuleIn, request: Request) -> JSONResponse:
        db = _db()
        session, reason, idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        if rule_key not in RULE_KEYS:
            return JSONResponse({"detail": "未知规则键"}, status_code=400)
        if not isinstance(body.value, (int, float, str, bool, dict, list)):
            return JSONResponse({"detail": "规则值格式无效"}, status_code=400)
        value = body.value if isinstance(body.value, dict) else {"value": body.value}
        try:
            before = db.query("SELECT value_json FROM billing_rule WHERE rule_key = ?", (rule_key,))
            db.execute(
                "INSERT INTO billing_rule (rule_id, rule_key, value_json, status, updated_by, updated_at) "
                "VALUES (?,?,?,'active',?,?) ON CONFLICT(rule_key) DO UPDATE SET "
                "value_json = excluded.value_json, updated_by = excluded.updated_by, "
                "updated_at = excluded.updated_at",
                (f"rule-{_uid()}", rule_key, json.dumps(value, ensure_ascii=False),
                 session["account"]["username"], _iso()),
            )
            billing_audit(
                db, request, action="billing.rule.upsert", target_type="billing_rule",
                target_id=rule_key, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason,
                before=_json(before[0][0], {}) if before else None, after=value,
            )
            return JSONResponse({"rule_key": rule_key, "value": value, "updated": True})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------------- 运营端：定价（价格版本/模型倍率/资源定价）
    # 测试版接口：结构先行，真实财务/产品口径确认后再调整；草稿不影响生效版本，发布后立即生效。
    @router.get("/api/billing/ops/pricing-versions")
    async def ops_pricing_versions(request: Request) -> JSONResponse:
        db = _db()
        _session, error = _ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            rows = db.query(
                "SELECT v.pricing_version_id, v.version_no, v.base_tokens_per_credit, v.rounding_mode, "
                "v.status, v.effective_at, v.created_by, v.created_at, "
                "(SELECT COUNT(*) FROM model_pricing m WHERE m.pricing_version_id = v.pricing_version_id) AS model_count, "
                "(SELECT COUNT(*) FROM resource_pricing r WHERE r.pricing_version_id = v.pricing_version_id) AS resource_count "
                "FROM pricing_version v ORDER BY v.version_no DESC",
            )
            items = [_pricing_version_dict(r) for r in rows]
            active_id = next((item["pricing_version_id"] for item in items if item["status"] == "active"), "")
            return JSONResponse({"items": items, "active_version_id": active_id, "total": len(items)})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/pricing-versions")
    async def ops_pricing_version_create(body: PricingVersionIn, request: Request) -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        rounding = str(body.rounding_mode or "ceil").strip().lower()
        if rounding not in ROUNDING_MODES:
            return JSONResponse({"detail": "rounding_mode 仅支持 ceil|round|floor"}, status_code=400)
        if int(body.base_tokens_per_credit or 0) <= 0:
            return JSONResponse({"detail": "base_tokens_per_credit 必须大于 0"}, status_code=400)
        try:
            max_rows = db.query("SELECT COALESCE(MAX(version_no), 0) FROM pricing_version")
            next_no = int(max_rows[0][0]) + 1 if max_rows else 1
            version_id = f"pv-{_uid()}"
            now = _iso()
            db.execute(
                "INSERT INTO pricing_version (pricing_version_id, version_no, base_tokens_per_credit, "
                "rounding_mode, status, effective_at, created_by, created_at) "
                "VALUES (?,?,?,?,'draft',?,?,?)",
                (version_id, next_no, int(body.base_tokens_per_credit), rounding,
                 body.effective_at or None, session["account"]["username"], now),
            )
            billing_audit(
                db, request, action="billing.pricing_version.create", target_type="pricing_version",
                target_id=version_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason,
                after={"version_no": next_no, "base_tokens_per_credit": int(body.base_tokens_per_credit),
                       "rounding_mode": rounding},
            )
            rows = db.query(
                "SELECT v.pricing_version_id, v.version_no, v.base_tokens_per_credit, v.rounding_mode, "
                "v.status, v.effective_at, v.created_by, v.created_at, 0, 0 FROM pricing_version v "
                "WHERE v.pricing_version_id = ?", (version_id,),
            )
            return JSONResponse({"pricing_version": _pricing_version_dict(rows[0])}, status_code=201)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/pricing-versions/{version_id}")
    async def ops_pricing_version_detail(version_id: str, request: Request) -> JSONResponse:
        db = _db()
        _session, error = _ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            rows = db.query(
                "SELECT v.pricing_version_id, v.version_no, v.base_tokens_per_credit, v.rounding_mode, "
                "v.status, v.effective_at, v.created_by, v.created_at, "
                "(SELECT COUNT(*) FROM model_pricing m WHERE m.pricing_version_id = v.pricing_version_id), "
                "(SELECT COUNT(*) FROM resource_pricing r WHERE r.pricing_version_id = v.pricing_version_id) "
                "FROM pricing_version v WHERE v.pricing_version_id = ?", (version_id,),
            )
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            models = db.query(
                "SELECT model_pricing_id, pricing_version_id, model_name, input_multiplier, "
                "output_multiplier, cache_read_multiplier, cache_write_multiplier, reasoning_multiplier, "
                "cost_input_micro, cost_output_micro, created_at FROM model_pricing "
                "WHERE pricing_version_id = ? ORDER BY model_name", (version_id,),
            )
            resources = db.query(
                "SELECT resource_pricing_id, pricing_version_id, resource_key, unit_price_micro, created_at "
                "FROM resource_pricing WHERE pricing_version_id = ? ORDER BY resource_key", (version_id,),
            )
            return JSONResponse({
                "pricing_version": _pricing_version_dict(rows[0]),
                "models": [_model_pricing_dict(r) for r in models],
                "resources": [_resource_pricing_dict(r) for r in resources],
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.patch("/api/billing/ops/pricing-versions/{version_id}")
    async def ops_pricing_version_patch(version_id: str, body: PricingVersionPatchIn, request: Request) -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query(
                "SELECT status, base_tokens_per_credit, rounding_mode, effective_at FROM pricing_version "
                "WHERE pricing_version_id = ?", (version_id,),
            )
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            if str(rows[0][0]) != "draft":
                return JSONResponse({"detail": "仅草稿价格版本可编辑；改价请复制新版本", "code": "pricing_version_not_draft"},
                                    status_code=409)
            updates: list[str] = []
            params: list[Any] = []
            after: dict[str, Any] = {}
            before: dict[str, Any] = {
                "base_tokens_per_credit": int(rows[0][1]), "rounding_mode": str(rows[0][2]),
                "effective_at": str(rows[0][3] or ""),
            }
            if body.base_tokens_per_credit is not None:
                if int(body.base_tokens_per_credit) <= 0:
                    return JSONResponse({"detail": "base_tokens_per_credit 必须大于 0"}, status_code=400)
                updates.append("base_tokens_per_credit = ?")
                params.append(int(body.base_tokens_per_credit))
                after["base_tokens_per_credit"] = int(body.base_tokens_per_credit)
            if body.rounding_mode is not None:
                rounding = str(body.rounding_mode).strip().lower()
                if rounding not in ROUNDING_MODES:
                    return JSONResponse({"detail": "rounding_mode 仅支持 ceil|round|floor"}, status_code=400)
                updates.append("rounding_mode = ?")
                params.append(rounding)
                after["rounding_mode"] = rounding
            if body.effective_at is not None:
                updates.append("effective_at = ?")
                params.append(body.effective_at or None)
                after["effective_at"] = body.effective_at or ""
            if not updates:
                return JSONResponse({"detail": "无可更新字段"}, status_code=400)
            db.execute(
                f"UPDATE pricing_version SET {', '.join(updates)} WHERE pricing_version_id = ?",
                (*params, version_id),
            )
            billing_audit(
                db, request, action="billing.pricing_version.update", target_type="pricing_version",
                target_id=version_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason, before=before, after=after,
            )
            updated = db.query(
                "SELECT v.pricing_version_id, v.version_no, v.base_tokens_per_credit, v.rounding_mode, "
                "v.status, v.effective_at, v.created_by, v.created_at, "
                "(SELECT COUNT(*) FROM model_pricing m WHERE m.pricing_version_id = v.pricing_version_id), "
                "(SELECT COUNT(*) FROM resource_pricing r WHERE r.pricing_version_id = v.pricing_version_id) "
                "FROM pricing_version v WHERE v.pricing_version_id = ?", (version_id,),
            )
            return JSONResponse({"pricing_version": _pricing_version_dict(updated[0])})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/pricing-versions/{version_id}/publish")
    async def ops_pricing_version_publish(version_id: str, request: Request,
                                          body: PublishIn | None = None) -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query(
                "SELECT status, base_tokens_per_credit, version_no FROM pricing_version "
                "WHERE pricing_version_id = ?", (version_id,),
            )
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            if str(rows[0][0]) != "draft":
                return JSONResponse({"detail": "仅草稿价格版本可发布；已发布/已归档版本不可重复发布",
                                     "code": "pricing_version_not_draft"}, status_code=409)
            if int(rows[0][1]) <= 0:
                return JSONResponse({"detail": "基础兑换比例必须大于 0 才能发布"}, status_code=409)
            now = _iso()
            effective = (body.effective_at if body and body.effective_at else "") or now
            old_active = db.query("SELECT pricing_version_id, version_no FROM pricing_version WHERE status = 'active'")
            with db.transaction():
                db.execute(
                    "UPDATE pricing_version SET status = 'archived' WHERE status = 'active' AND pricing_version_id <> ?",
                    (version_id,),
                )
                db.execute(
                    "UPDATE pricing_version SET status = 'active', effective_at = ? WHERE pricing_version_id = ?",
                    (effective, version_id),
                )
            billing_audit(
                db, request, action="billing.pricing_version.publish", target_type="pricing_version",
                target_id=version_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason,
                before={"active_version_id": str(old_active[0][0]) if old_active else ""},
                after={"active_version_id": version_id, "version_no": int(rows[0][2]),
                       "effective_at": effective},
            )
            return JSONResponse({"pricing_version_id": version_id, "status": "active",
                                 "version_no": int(rows[0][2]), "effective_at": effective})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/pricing-versions/{version_id}/archive")
    async def ops_pricing_version_archive(version_id: str, request: Request) -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query("SELECT status FROM pricing_version WHERE pricing_version_id = ?", (version_id,))
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            before_status = str(rows[0][0])
            if before_status == "archived":
                return JSONResponse({"pricing_version_id": version_id, "status": "archived"})
            db.execute(
                "UPDATE pricing_version SET status = 'archived' WHERE pricing_version_id = ?",
                (version_id,),
            )
            billing_audit(
                db, request, action="billing.pricing_version.archive", target_type="pricing_version",
                target_id=version_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason,
                before={"status": before_status}, after={"status": "archived"},
            )
            return JSONResponse({"pricing_version_id": version_id, "status": "archived"})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/pricing-versions/{version_id}/copy")
    async def ops_pricing_version_copy(version_id: str, request: Request) -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query(
                "SELECT pricing_version_id, version_no, base_tokens_per_credit, rounding_mode "
                "FROM pricing_version WHERE pricing_version_id = ?", (version_id,),
            )
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            max_rows = db.query("SELECT COALESCE(MAX(version_no), 0) FROM pricing_version")
            next_no = int(max_rows[0][0]) + 1 if max_rows else 1
            new_id = f"pv-{_uid()}"
            now = _iso()
            db.execute(
                "INSERT INTO pricing_version (pricing_version_id, version_no, base_tokens_per_credit, "
                "rounding_mode, status, effective_at, created_by, created_at) "
                "VALUES (?,?,?,?,'draft',NULL,?,?)",
                (new_id, next_no, int(rows[0][2]), str(rows[0][3]),
                 session["account"]["username"], now),
            )
            models = db.query(
                "SELECT model_name, input_multiplier, output_multiplier, cache_read_multiplier, "
                "cache_write_multiplier, reasoning_multiplier, cost_input_micro, cost_output_micro "
                "FROM model_pricing WHERE pricing_version_id = ?", (version_id,),
            )
            for m in models:
                db.execute(
                    "INSERT INTO model_pricing (model_pricing_id, pricing_version_id, model_name, "
                    "input_multiplier, output_multiplier, cache_read_multiplier, cache_write_multiplier, "
                    "reasoning_multiplier, cost_input_micro, cost_output_micro, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (f"mp-{_uid()}", new_id, str(m[0]), str(m[1]), str(m[2]), str(m[3]),
                     str(m[4]), str(m[5]), int(m[6]), int(m[7]), now),
                )
            resources = db.query(
                "SELECT resource_key, unit_price_micro FROM resource_pricing WHERE pricing_version_id = ?",
                (version_id,),
            )
            for r in resources:
                db.execute(
                    "INSERT INTO resource_pricing (resource_pricing_id, pricing_version_id, resource_key, "
                    "unit_price_micro, created_at) VALUES (?,?,?,?,?)",
                    (f"rp-{_uid()}", new_id, str(r[0]), int(r[1]), now),
                )
            billing_audit(
                db, request, action="billing.pricing_version.copy", target_type="pricing_version",
                target_id=new_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason,
                before={"source_version_id": version_id, "version_no": int(rows[0][1])},
                after={"version_no": next_no, "models": len(models), "resources": len(resources)},
            )
            created = db.query(
                "SELECT v.pricing_version_id, v.version_no, v.base_tokens_per_credit, v.rounding_mode, "
                "v.status, v.effective_at, v.created_by, v.created_at, "
                "(SELECT COUNT(*) FROM model_pricing m WHERE m.pricing_version_id = v.pricing_version_id), "
                "(SELECT COUNT(*) FROM resource_pricing r WHERE r.pricing_version_id = v.pricing_version_id) "
                "FROM pricing_version v WHERE v.pricing_version_id = ?", (new_id,),
            )
            return JSONResponse({"pricing_version": _pricing_version_dict(created[0])}, status_code=201)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.put("/api/billing/ops/pricing-versions/{version_id}/models")
    async def ops_model_pricing_upsert(version_id: str, body: ModelPricingIn, request: Request) -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query("SELECT status FROM pricing_version WHERE pricing_version_id = ?", (version_id,))
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            if str(rows[0][0]) != "draft":
                return JSONResponse({"detail": "仅草稿价格版本可编辑模型倍率；请先复制新版本",
                                     "code": "pricing_version_not_draft"}, status_code=409)
            model_name = str(body.model_name or "").strip()[:120]
            if not model_name:
                return JSONResponse({"detail": "model_name 不能为空"}, status_code=400)
            multipliers: dict[str, str] = {}
            for field_name in ("input_multiplier", "output_multiplier", "cache_read_multiplier",
                               "cache_write_multiplier", "reasoning_multiplier"):
                raw = getattr(body, field_name)
                try:
                    val = float(raw)
                except (TypeError, ValueError):
                    return JSONResponse({"detail": f"{field_name} 需为有效数字"}, status_code=400)
                if val < 0:
                    return JSONResponse({"detail": f"{field_name} 不能为负"}, status_code=400)
                multipliers[field_name] = str(raw).strip()
            existing = db.query(
                "SELECT model_pricing_id FROM model_pricing WHERE pricing_version_id = ? AND model_name = ?",
                (version_id, model_name),
            )
            now = _iso()
            before = None
            if existing:
                before_row = db.query(
                    "SELECT input_multiplier, output_multiplier, cache_read_multiplier, "
                    "cache_write_multiplier, reasoning_multiplier, cost_input_micro, cost_output_micro "
                    "FROM model_pricing WHERE model_pricing_id = ?", (str(existing[0][0]),),
                )
                if before_row:
                    before = {
                        "input_multiplier": str(before_row[0][0]), "output_multiplier": str(before_row[0][1]),
                        "cache_read_multiplier": str(before_row[0][2]),
                        "cache_write_multiplier": str(before_row[0][3]),
                        "reasoning_multiplier": str(before_row[0][4]),
                        "cost_input_micro": int(before_row[0][5]),
                        "cost_output_micro": int(before_row[0][6]),
                    }
                db.execute(
                    "UPDATE model_pricing SET input_multiplier = ?, output_multiplier = ?, "
                    "cache_read_multiplier = ?, cache_write_multiplier = ?, reasoning_multiplier = ?, "
                    "cost_input_micro = ?, cost_output_micro = ? WHERE model_pricing_id = ?",
                    (multipliers["input_multiplier"], multipliers["output_multiplier"],
                     multipliers["cache_read_multiplier"], multipliers["cache_write_multiplier"],
                     multipliers["reasoning_multiplier"], int(body.cost_input_micro),
                     int(body.cost_output_micro), str(existing[0][0])),
                )
                mp_id = str(existing[0][0])
            else:
                mp_id = f"mp-{_uid()}"
                db.execute(
                    "INSERT INTO model_pricing (model_pricing_id, pricing_version_id, model_name, "
                    "input_multiplier, output_multiplier, cache_read_multiplier, cache_write_multiplier, "
                    "reasoning_multiplier, cost_input_micro, cost_output_micro, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (mp_id, version_id, model_name, multipliers["input_multiplier"],
                     multipliers["output_multiplier"], multipliers["cache_read_multiplier"],
                     multipliers["cache_write_multiplier"], multipliers["reasoning_multiplier"],
                     int(body.cost_input_micro), int(body.cost_output_micro), now),
                )
            after = {"model_name": model_name, **multipliers,
                     "cost_input_micro": int(body.cost_input_micro),
                     "cost_output_micro": int(body.cost_output_micro)}
            billing_audit(
                db, request, action="billing.model_pricing.upsert", target_type="model_pricing",
                target_id=mp_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason, before=before, after=after,
            )
            row = db.query(
                "SELECT model_pricing_id, pricing_version_id, model_name, input_multiplier, output_multiplier, "
                "cache_read_multiplier, cache_write_multiplier, reasoning_multiplier, cost_input_micro, "
                "cost_output_micro, created_at FROM model_pricing WHERE model_pricing_id = ?", (mp_id,),
            )
            return JSONResponse({"model": _model_pricing_dict(row[0])})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.delete("/api/billing/ops/pricing-versions/{version_id}/models")
    async def ops_model_pricing_delete(version_id: str, request: Request, model_name: str = "") -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        name = str(model_name or "").strip()
        if not name:
            return JSONResponse({"detail": "缺少 model_name"}, status_code=400)
        try:
            rows = db.query("SELECT status FROM pricing_version WHERE pricing_version_id = ?", (version_id,))
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            if str(rows[0][0]) != "draft":
                return JSONResponse({"detail": "仅草稿价格版本可删除模型倍率", "code": "pricing_version_not_draft"},
                                    status_code=409)
            db.execute(
                "DELETE FROM model_pricing WHERE pricing_version_id = ? AND model_name = ?",
                (version_id, name),
            )
            billing_audit(
                db, request, action="billing.model_pricing.delete", target_type="model_pricing",
                target_id=f"{version_id}:{name}", actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason,
                before={"model_name": name}, after={"deleted": True},
            )
            return JSONResponse({"deleted": True, "model_name": name})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.put("/api/billing/ops/pricing-versions/{version_id}/resources")
    async def ops_resource_pricing_upsert(version_id: str, body: ResourcePricingIn, request: Request) -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query("SELECT status FROM pricing_version WHERE pricing_version_id = ?", (version_id,))
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            if str(rows[0][0]) != "draft":
                return JSONResponse({"detail": "仅草稿价格版本可编辑资源定价；请先复制新版本",
                                     "code": "pricing_version_not_draft"}, status_code=409)
            key = str(body.resource_key or "").strip()[:120]
            if not key:
                return JSONResponse({"detail": "resource_key 不能为空"}, status_code=400)
            existing = db.query(
                "SELECT resource_pricing_id, unit_price_micro FROM resource_pricing "
                "WHERE pricing_version_id = ? AND resource_key = ?", (version_id, key),
            )
            if existing:
                db.execute(
                    "UPDATE resource_pricing SET unit_price_micro = ? WHERE resource_pricing_id = ?",
                    (int(body.unit_price_micro), str(existing[0][0])),
                )
                rp_id = str(existing[0][0])
                before = {"unit_price_micro": int(existing[0][1])}
            else:
                rp_id = f"rp-{_uid()}"
                db.execute(
                    "INSERT INTO resource_pricing (resource_pricing_id, pricing_version_id, resource_key, "
                    "unit_price_micro, created_at) VALUES (?,?,?,?,?)",
                    (rp_id, version_id, key, int(body.unit_price_micro), _iso()),
                )
                before = None
            billing_audit(
                db, request, action="billing.resource_pricing.upsert", target_type="resource_pricing",
                target_id=rp_id, actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason, before=before,
                after={"resource_key": key, "unit_price_micro": int(body.unit_price_micro)},
            )
            row = db.query(
                "SELECT resource_pricing_id, pricing_version_id, resource_key, unit_price_micro, created_at "
                "FROM resource_pricing WHERE resource_pricing_id = ?", (rp_id,),
            )
            return JSONResponse({"resource": _resource_pricing_dict(row[0])})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.delete("/api/billing/ops/pricing-versions/{version_id}/resources")
    async def ops_resource_pricing_delete(version_id: str, request: Request, resource_key: str = "") -> JSONResponse:
        db = _db()
        session, reason, _idem, error = _ops_write_guard(db, request, "billing.pricing.manage")
        if error is not None:
            return error
        assert session is not None
        key = str(resource_key or "").strip()
        if not key:
            return JSONResponse({"detail": "缺少 resource_key"}, status_code=400)
        try:
            rows = db.query("SELECT status FROM pricing_version WHERE pricing_version_id = ?", (version_id,))
            if not rows:
                return JSONResponse({"detail": "价格版本不存在"}, status_code=404)
            if str(rows[0][0]) != "draft":
                return JSONResponse({"detail": "仅草稿价格版本可删除资源定价", "code": "pricing_version_not_draft"},
                                    status_code=409)
            db.execute(
                "DELETE FROM resource_pricing WHERE pricing_version_id = ? AND resource_key = ?",
                (version_id, key),
            )
            billing_audit(
                db, request, action="billing.resource_pricing.delete", target_type="resource_pricing",
                target_id=f"{version_id}:{key}", actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"], reason=reason,
                before={"resource_key": key}, after={"deleted": True},
            )
            return JSONResponse({"deleted": True, "resource_key": key})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/model-options")
    async def ops_billing_model_options(request: Request) -> JSONResponse:
        """模型名候选（供模型倍率配置输入提示）：来自模型供应商配置与既有模型倍率记录。"""
        db = _db()
        _session, error = _ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            names: set[str] = set()
            try:
                for row in db.query("SELECT name, models_json, default_model FROM llm_provider"):
                    raw = _json(row[1], [])
                    if isinstance(raw, list):
                        for item in raw:
                            candidates: list[Any] = []
                            if isinstance(item, str):
                                candidates = [item]
                            elif isinstance(item, dict):
                                candidates = [item.get("id"), item.get("model"), item.get("name")]
                            for candidate in candidates:
                                if isinstance(candidate, str) and candidate.strip():
                                    names.add(candidate.strip()[:120])
                                    break
                    default_model = str(row[2] or "").strip()
                    if default_model:
                        names.add(default_model[:120])
            except Exception:  # noqa: BLE001 - 模型配置表未就绪时跳过
                pass
            for row in db.query("SELECT DISTINCT model_name FROM model_pricing"):
                if str(row[0] or "").strip():
                    names.add(str(row[0]).strip()[:120])
            items = [{"model_name": name} for name in sorted(names)][:200]
            return JSONResponse({
                "items": items,
                "sources": ["llm_provider.models_json/default_model", "model_pricing.model_name"],
                "note": "测试版候选来源；可直接输入任意模型名",
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/simulate")
    async def ops_simulate(body: SimulateIn, request: Request) -> JSONResponse:
        db = _db()
        session, error = _ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            result = simulate_pricing(db, body.model_dump())
            if not result.get("available"):
                return JSONResponse(result, status_code=409)
            assert session is not None
            billing_audit(
                db, request, action="billing.simulate", target_type="pricing_simulation",
                actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"],
                after={"model": result["model"], "dry_run": True,
                       "estimated_credits_micro": result["estimated_credits_micro"]},
            )
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/audit")
    async def ops_billing_audit(request: Request, action: str = "", page: int = 1,
                                page_size: int = 20) -> JSONResponse:
        db = _db()
        session, error = _ops_guard(db, request, "billing.audit.read")
        if error is not None:
            return error
        pg, size = max(1, page), max(1, min(page_size, 100))
        try:
            where, params = ("WHERE action = ?", (action,)) if action else ("", ())
            rows = db.query(
                f"SELECT audit_id, action, target_type, target_id, actor_name, reason, result, "
                f"before_json, after_json, created_at FROM billing_audit_log {where} "
                f"ORDER BY created_at DESC, audit_id DESC LIMIT ? OFFSET ?",
                (*params, size, (pg - 1) * size),
            )
            total = db.query(f"SELECT COUNT(*) FROM billing_audit_log {where}", params)
            assert session is not None
            billing_audit(
                db, request, action="billing.audit.view", target_type="billing_audit_log",
                actor_account_id=session["account"]["account_id"],
                actor_name=session["account"]["username"],
            )
            return JSONResponse({
                "items": [{
                    "audit_id": str(r[0]), "action": str(r[1]), "target_type": str(r[2]),
                    "target_id": str(r[3]), "actor_name": str(r[4]), "reason": str(r[5]),
                    "result": str(r[6]), "before": _json(r[7], {}), "after": _json(r[8], {}),
                    "created_at": str(r[9]),
                } for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    return router


def _pricing_version_dict(r: Any) -> dict[str, Any]:
    return {
        "pricing_version_id": str(r[0]), "version_no": int(r[1]),
        "base_tokens_per_credit": int(r[2]), "rounding_mode": str(r[3]),
        "status": str(r[4]), "effective_at": str(r[5] or ""),
        "created_by": str(r[6] or ""), "created_at": str(r[7] or ""),
        "model_count": int(r[8] or 0), "resource_count": int(r[9] or 0),
    }


def _model_pricing_dict(r: Any) -> dict[str, Any]:
    return {
        "model_pricing_id": str(r[0]), "pricing_version_id": str(r[1]),
        "model_name": str(r[2]), "input_multiplier": str(r[3]),
        "output_multiplier": str(r[4]), "cache_read_multiplier": str(r[5]),
        "cache_write_multiplier": str(r[6]), "reasoning_multiplier": str(r[7]),
        "cost_input_micro": int(r[8] or 0), "cost_output_micro": int(r[9] or 0),
        "created_at": str(r[10] or ""),
    }


def _resource_pricing_dict(r: Any) -> dict[str, Any]:
    return {
        "resource_pricing_id": str(r[0]), "pricing_version_id": str(r[1]),
        "resource_key": str(r[2]), "unit_price_micro": int(r[3] or 0),
        "created_at": str(r[4] or ""),
    }


def _lot_dict(r: Any) -> dict[str, Any]:
    return {
        "lot_id": str(r[0]), "source": str(r[1]), "granted_micro": int(r[2]),
        "remaining_micro": int(r[3]), "frozen_micro": int(r[4]), "consumed_micro": int(r[5]),
        "expired_micro": int(r[6]), "expires_at": str(r[7] or ""), "status": str(r[8]),
        "created_at": str(r[9]),
    }
