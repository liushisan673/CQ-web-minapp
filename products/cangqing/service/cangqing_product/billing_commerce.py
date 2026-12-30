"""W4/B5-3 交易闭环：套餐/订单/支付/退款双轴/对账/渠道/会员/签到（migration 079）。

消费端（仅本人，Bearer/Cookie 解析 ``user_id``；不传归属 ID）：
- ``GET /api/billing/packages?client=web|miniapp``
- ``POST /api/billing/orders``、``GET /api/billing/orders``、``/orders/{id}``、
  ``POST /orders/{id}/pay|cancel``、``GET /api/billing/payments/{id}``
- ``POST /api/billing/refunds``、``GET /api/billing/refunds``、``/refunds/{id}``
- ``GET /api/billing/member``、``GET/POST /api/billing/checkin``、``GET /api/billing/checkins``
- 匿名回调：``POST /api/billing/payments/callback/{channel}``

运营端（独立 ``cq_ops_session`` + ``billing.*`` 权限 + 原因 + 一次性 reauth + 幂等键 + 计费审计）：
- ``/api/billing/ops/packages*``、``/api/billing/ops/payment-channels*``、
  ``/api/billing/ops/orders*``、``/api/billing/ops/payments/{id}``、
  ``/api/billing/ops/refunds*``、``/api/billing/ops/reconciliation*``

支付：真实渠道（微信/支付宝）资质未就绪返回 ``channel_unavailable``、不伪造真实支付；
``mock`` 测试替身仅在非生产显式开启（``CQ_BILLING_MOCK_ENABLED=1``）用于验证
「充值 → 回调幂等 → Outbox → 积分到账 → 消耗耗尽 → quota_exhausted」与退款双轴。
回调日志、流水、审计 append-only；支付退款成功后才触发积分回收；对账差异不自动改账。
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import math
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from cangqing_product import billing, billing_refund

CHANNELS = ("wechat_web", "alipay_web", "wechat_miniapp", "mock")
REAL_CHANNELS = frozenset({"wechat_web", "alipay_web", "wechat_miniapp"})
CLIENT_CHANNEL = {"web": "wechat_web", "miniapp": "wechat_miniapp"}
CLIENT_TYPES = ("web", "miniapp")
REFUND_WINDOW_DAYS = 365  # 已确认退款规则：微信/支付宝超过 12 个月订单不支持退款
FULFILL_EVENT = "billing.fulfill_order"


# ------------------------------------------------------------------ 工具
def _iso(offset_seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def _uid() -> str:
    return uuid.uuid4().hex


def _json(value: Any, default: Any) -> Any:
    try:
        return json.loads(str(value or "")) if isinstance(value, str) else (value if value is not None else default)
    except (ValueError, TypeError):
        return default


def _mock_enabled() -> bool:
    return str(os.environ.get("CQ_BILLING_MOCK_ENABLED", "0") or "").strip().lower() in ("1", "true", "yes", "on")


def _mock_secret() -> str:
    return str(os.environ.get("CQ_BILLING_MOCK_SECRET", "mock-dev-secret") or "mock-dev-secret")


def mock_sign(out_trade_no: str, amount_cents: int, trade_no: str, transaction_id: str) -> str:
    """测试替身回调签名（HMAC-SHA256）；仅非生产验证使用，不用于真实渠道。"""
    message = f"{out_trade_no}|{int(amount_cents)}|{trade_no}|{transaction_id}".encode("utf-8")
    return hmac.new(_mock_secret().encode("utf-8"), message, hashlib.sha256).hexdigest()


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _page(values: tuple[int, int]) -> tuple[int, int]:
    page = max(1, int(values[0] or 1))
    size = max(1, min(int(values[1] or 20), 100))
    return page, size


def _storage_unavailable() -> JSONResponse:
    return JSONResponse(
        {"detail": "计费交易存储不可用，请确认已执行 migration 079", "code": "billing_unavailable"},
        status_code=503,
    )


def _cipher() -> Any:
    from cangqing_product.runtime.channels.config import CredentialCipher

    return CredentialCipher()


# ------------------------------------------------------------------ 套餐
_PACKAGE_COLUMNS = (
    "package_id, code, version, name, type, description, price_cents, currency, credits_micro, "
    "validity_days, member_days, purchase_limit, purchase_limit_window_days, benefits_json, "
    "applicable_clients_json, sort_order, status, created_by, created_at, updated_at"
)


def _package_dict(row: Any) -> dict[str, Any]:
    return {
        "package_id": str(row[0]), "code": str(row[1]), "version": int(row[2]),
        "name": str(row[3]), "type": str(row[4]), "description": str(row[5]),
        "price_cents": int(row[6]), "currency": str(row[7]), "credits_micro": int(row[8]),
        "validity_days": int(row[9]), "member_days": int(row[10]),
        "purchase_limit": int(row[11]), "purchase_limit_window_days": int(row[12]),
        "benefits": _json(row[13], {}),
        "applicable_clients": [c for c in _json(row[14], []) if c in CLIENT_TYPES],
        "sort_order": int(row[15]), "status": str(row[16]), "created_by": str(row[17]),
        "created_at": str(row[18]), "updated_at": str(row[19]),
    }


def _gift_credits_micro(package: dict[str, Any]) -> int:
    """套餐赠送积分（micro）：由运营在 benefits.gift_credits_micro 配置，缺省 0；不超过总积分。"""
    benefits = package.get("benefits")
    if not isinstance(benefits, dict):
        try:
            benefits = _json(benefits, {})
        except Exception:  # noqa: BLE001
            benefits = {}
    raw = benefits.get("gift_credits_micro", package.get("gift_credits_micro", 0)) if isinstance(benefits, dict) else 0
    try:
        gift = max(0, int(raw or 0))
    except (TypeError, ValueError):
        gift = 0
    return min(gift, max(0, int(package.get("credits_micro") or 0)))


def _parse_package_fields(payload: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if "name" in payload:
        name = str(payload.get("name") or "").strip()
        if not name or len(name) > 120:
            raise ValueError("name 不能为空且不超过 120 字")
        fields["name"] = name
    if "type" in payload:
        value = str(payload.get("type") or "")
        if value not in ("member", "credits"):
            raise ValueError("type 仅支持 member|credits")
        fields["type"] = value
    if "description" in payload:
        fields["description"] = str(payload.get("description") or "")[:2000]
    if "price_cents" in payload:
        value = int(payload.get("price_cents") or 0)
        if value < 0:
            raise ValueError("price_cents 不能为负")
        fields["price_cents"] = value
    if "currency" in payload:
        value = str(payload.get("currency") or "CNY").upper()
        if value != "CNY":
            raise ValueError("当前仅支持 CNY")
        fields["currency"] = value
    for key in ("credits_micro", "member_days", "purchase_limit", "purchase_limit_window_days", "sort_order"):
        if key in payload:
            value = int(payload.get(key) or 0)
            if (key == "credits_micro" and value < 0) or (key != "credits_micro" and value < 0):
                raise ValueError(f"{key} 不能为负")
            fields[key] = value
    if "validity_days" in payload:
        value = int(payload.get("validity_days") or 0)
        if value < 0:
            raise ValueError("validity_days 不能为负")
        fields["validity_days"] = value
    if "benefits" in payload:
        fields["benefits_json"] = json.dumps(payload.get("benefits") or {}, ensure_ascii=False)
    if "applicable_clients" in payload:
        clients = [str(c) for c in (payload.get("applicable_clients") or []) if str(c) in CLIENT_TYPES]
        if not clients:
            raise ValueError("applicable_clients 至少包含 web 或 miniapp")
        fields["applicable_clients_json"] = json.dumps(clients, ensure_ascii=False)
    return fields


def _next_package_version(db: Any, code: str) -> int:
    rows = db.query("SELECT COALESCE(MAX(version), 0) FROM billing_package WHERE code = ?", (code,))
    return int(rows[0][0]) + 1 if rows else 1


# ------------------------------------------------------------------ 渠道
def _channel_row(db: Any, channel: str) -> tuple[Any, ...] | None:
    rows = db.query(
        "SELECT channel, name, enabled, available, merchant_scope, schema_json, config_cipher, "
        "change_log_json, updated_by, updated_at FROM billing_payment_channel WHERE channel = ?",
        (channel,),
    )
    return rows[0] if rows else None


def channel_available(db: Any, channel: str) -> bool:
    row = _channel_row(db, channel)
    if row is None:
        return False
    if not bool(row[2]):
        return False
    if channel == "mock":
        return _mock_enabled()
    return bool(row[3])  # 真实渠道需资质开通后由运营标记可用


# ------------------------------------------------------------------ 订单/支付
def _order_dict(row: Any) -> dict[str, Any]:
    return {
        "order_id": str(row[0]), "out_trade_no": str(row[1]),
        "client_type": str(row[3]), "channel": str(row[4]),
        "package_id": str(row[5]), "package_snapshot": _json(row[6], {}),
        "amount_cents": int(row[7]), "currency": str(row[8]), "status": str(row[9]),
        "merchant_scope": str(row[10]), "created_at": str(row[12]),
        "paid_at": str(row[13] or ""), "fulfilled_at": str(row[14] or ""),
        "closed_at": str(row[15] or ""), "updated_at": str(row[16]),
    }


_ORDER_COLUMNS = (
    "order_id, out_trade_no, buyer_user_id, client_type, channel, package_id, "
    "package_snapshot_json, amount_cents, currency, status, merchant_scope, idempotency_key, "
    "created_at, paid_at, fulfilled_at, closed_at, updated_at"
)


def create_order(
    db: Any, *, user_id: str, package_id: str, client_type: str, idempotency_key: str,
    channel: str = "", tenant_id: str = "default",
) -> dict[str, Any]:
    if client_type not in CLIENT_TYPES:
        return {"status": "invalid", "detail": "client_type 仅支持 web|miniapp"}
    idem = str(idempotency_key or "").strip()
    if not idem:
        return {"status": "invalid", "detail": "下单需提供 Idempotency-Key"}
    existing = db.query(
        f"SELECT {_ORDER_COLUMNS} FROM commerce_order WHERE idempotency_key = ?", (idem,),
    )
    if existing:
        return {"status": "duplicate", "order": _order_dict(existing[0])}
    rows = db.query(
        f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE package_id = ?", (package_id,),
    )
    if not rows:
        return {"status": "not_found", "detail": "套餐不存在"}
    package = _package_dict(rows[0])
    if package["status"] != "on_sale":
        return {"status": "not_on_sale", "detail": "套餐未上架，暂不可购买"}
    if client_type not in package["applicable_clients"]:
        return {"status": "client_not_applicable", "detail": "该套餐不适用于当前客户端"}
    if package["purchase_limit"] > 0 and package["purchase_limit_window_days"] > 0:
        since = _iso(-package["purchase_limit_window_days"] * 86400)
        counted = db.query(
            "SELECT COUNT(*) FROM commerce_order WHERE buyer_user_id = ? AND package_id = ? "
            "AND status IN ('paid','fulfilled','partially_refunded','refunded') AND created_at >= ?",
            (user_id, package_id, since),
        )
        if counted and int(counted[0][0]) >= package["purchase_limit"]:
            return {"status": "purchase_limit_reached", "detail": "已达该套餐限购数量"}
    account = billing.resolve_personal_account(db, user_id, tenant_id)
    if account["account_status"] != "active" or account["wallet_status"] != "active":
        return {"status": "frozen", "detail": "账户冻结/关闭，暂不可充值"}
    resolved_channel = str(channel or CLIENT_CHANNEL.get(client_type, "")).strip()
    if resolved_channel and resolved_channel not in CHANNELS:
        return {"status": "invalid", "detail": "未知支付渠道"}
    order_id = f"ord-{_uid()}"
    out_trade_no = f"CQ{_now_dt().strftime('%Y%m%d%H%M%S')}{_uid()[:12].upper()}"
    now = _iso()
    snapshot = {
        "package_id": package["package_id"], "code": package["code"], "version": package["version"],
        "name": package["name"], "type": package["type"], "price_cents": package["price_cents"],
        "currency": package["currency"], "credits_micro": package["credits_micro"],
        "gift_credits_micro": _gift_credits_micro(package),
        "validity_days": package["validity_days"], "member_days": package["member_days"],
        "benefits": package["benefits"],
    }
    with db.transaction():
        db.execute(
            "INSERT INTO commerce_order (order_id, out_trade_no, buyer_user_id, account_id, "
            "client_type, channel, package_id, package_snapshot_json, amount_cents, currency, "
            "status, merchant_scope, idempotency_key, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,'created','PLATFORM',?,?,?)",
            (order_id, out_trade_no, user_id, account["account_id"], client_type,
             resolved_channel, package_id, json.dumps(snapshot, ensure_ascii=False),
             package["price_cents"], package["currency"], idem, now, now),
        )
    return {"status": "created", "order": {
        "order_id": order_id, "out_trade_no": out_trade_no, "client_type": client_type,
        "channel": resolved_channel, "package_id": package_id, "package_snapshot": snapshot,
        "amount_cents": package["price_cents"], "currency": package["currency"],
        "status": "created", "created_at": now,
    }}


def pay_order(
    db: Any, *, user_id: str, order_id: str, channel: str = "", idempotency_key: str = "",
) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_ORDER_COLUMNS} FROM commerce_order WHERE order_id = ?", (order_id,),
    )
    if not rows or str(rows[0][2]) != user_id:
        return {"status": "not_found", "detail": "订单不存在"}
    order = _order_dict(rows[0])
    if order["status"] == "closed":
        return {"status": "closed", "detail": "订单已关闭"}
    if order["status"] in ("paid", "fulfilled", "partially_refunded", "refunded"):
        return {"status": "already_paid", "order": order}
    resolved_channel = str(channel or order["channel"] or CLIENT_CHANNEL.get(order["client_type"], ""))
    if resolved_channel not in CHANNELS:
        return {"status": "invalid", "detail": "未知支付渠道"}
    if not channel_available(db, resolved_channel):
        return {"status": "channel_unavailable", "channel": resolved_channel,
                "detail": "支付渠道暂未开通或未启用，不生成虚假支付参数"}
    idem = str(idempotency_key or f"pay:{order_id}:{resolved_channel}").strip()
    existing = db.query(
        "SELECT transaction_id, status, pay_params_json FROM payment_transaction "
        "WHERE order_id = ? AND channel = ? AND status IN ('created','pending') ORDER BY created_at DESC LIMIT 1",
        (order_id, resolved_channel),
    )
    if existing and str(existing[0][0]):
        transaction_id = str(existing[0][0])
        pay_params = _json(existing[0][2], {})
    else:
        transaction_id = f"pay-{_uid()}"
        if resolved_channel == "mock":
            mock_trade_no = f"MOCK-{order_id}"
            pay_params = {
                "channel": "mock", "transaction_id": transaction_id,
                "out_trade_no": order["out_trade_no"], "amount_cents": order["amount_cents"],
                "mock_callback_required": True,
                "mock_callback_payload": {
                    "out_trade_no": order["out_trade_no"],
                    "amount_cents": order["amount_cents"],
                    "trade_no": mock_trade_no,
                    "transaction_id": transaction_id,
                    "sign": mock_sign(order["out_trade_no"], order["amount_cents"],
                                      mock_trade_no, transaction_id),
                },
            }
        else:
            pay_params = {"channel": resolved_channel, "transaction_id": transaction_id}
        now = _iso()
        with db.transaction():
            db.execute(
                "INSERT INTO payment_transaction (transaction_id, order_id, channel, amount_cents, "
                "status, pay_params_json, idempotency_key, created_at, updated_at) "
                "VALUES (?,?,?,?, 'pending', ?, ?, ?, ?)",
                (transaction_id, order_id, resolved_channel, order["amount_cents"],
                 json.dumps(pay_params, ensure_ascii=False), f"{idem}:{transaction_id}", now, now),
            )
            db.execute(
                "UPDATE commerce_order SET status = 'pending_payment', channel = ?, updated_at = ? "
                "WHERE order_id = ? AND status IN ('created','pending_payment')",
                (resolved_channel, now, order_id),
            )
    return {
        "status": "pending", "order_id": order_id, "out_trade_no": order["out_trade_no"],
        "transaction_id": transaction_id, "channel": resolved_channel,
        "amount_cents": order["amount_cents"], "pay_params": pay_params,
    }


def cancel_order(db: Any, *, user_id: str, order_id: str) -> dict[str, Any]:
    rows = db.query("SELECT buyer_user_id, status FROM commerce_order WHERE order_id = ?", (order_id,))
    if not rows or str(rows[0][0]) != user_id:
        return {"status": "not_found", "detail": "订单不存在"}
    if str(rows[0][1]) not in ("created", "pending_payment"):
        return {"status": "not_cancellable", "detail": "仅未支付订单可关闭"}
    now = _iso()
    with db.transaction():
        db.execute(
            "UPDATE payment_transaction SET status = 'closed', updated_at = ? "
            "WHERE order_id = ? AND status IN ('created','pending')",
            (now, order_id),
        )
        db.execute(
            "UPDATE commerce_order SET status = 'closed', closed_at = ?, updated_at = ? "
            "WHERE order_id = ? AND status IN ('created','pending_payment')",
            (now, now, order_id),
        )
    return {"status": "closed", "order_id": order_id}


def _log_callback(
    db: Any, *, channel: str, order_id: str, out_trade_no: str, amount_cents: int,
    verify_result: str, processed: bool, payload_digest: str,
) -> None:
    try:
        db.execute(
            "INSERT INTO payment_callback_log (callback_id, channel, order_id, out_trade_no, "
            "amount_cents, verify_result, processed, payload_digest, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (f"cb-{_uid()}", channel, order_id, out_trade_no, int(amount_cents or 0),
             verify_result, 1 if processed else 0, payload_digest[:64], _iso()),
        )
    except Exception:  # noqa: BLE001
        pass


def handle_mock_callback(db: Any, payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """测试替身回调：验签/金额/幂等；订单 PAID 与 Outbox 同事务；积分异步发放。"""
    channel = "mock"
    out_trade_no = str(payload.get("out_trade_no") or "").strip()
    trade_no = str(payload.get("trade_no") or "").strip()
    transaction_id = str(payload.get("transaction_id") or "").strip()
    amount = int(payload.get("amount_cents") or 0)
    sign = str(payload.get("sign") or "").strip()
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    if not channel_available(db, channel):
        _log_callback(db, channel=channel, order_id="", out_trade_no=out_trade_no, amount_cents=amount,
                      verify_result="channel_unavailable", processed=False, payload_digest=digest)
        return {"detail": "支付渠道暂未开通", "code": "channel_unavailable"}, 409
    expected_sign = mock_sign(out_trade_no, amount, trade_no, transaction_id)
    if not sign or not hmac.compare_digest(sign, expected_sign):
        _log_callback(db, channel=channel, order_id="", out_trade_no=out_trade_no, amount_cents=amount,
                      verify_result="bad_signature", processed=False, payload_digest=digest)
        return {"detail": "回调验签失败", "code": "invalid_signature"}, 400
    rows = db.query(
        "SELECT order_id, amount_cents, status, buyer_user_id FROM commerce_order WHERE out_trade_no = ?",
        (out_trade_no,),
    )
    if not rows:
        _log_callback(db, channel=channel, order_id="", out_trade_no=out_trade_no, amount_cents=amount,
                      verify_result="unknown_order", processed=False, payload_digest=digest)
        return {"detail": "订单不存在", "code": "order_not_found"}, 404
    order_id, order_amount, order_status, _buyer = str(rows[0][0]), int(rows[0][1]), str(rows[0][2]), str(rows[0][3])
    if amount != order_amount:
        _log_callback(db, channel=channel, order_id=order_id, out_trade_no=out_trade_no, amount_cents=amount,
                      verify_result="amount_mismatch", processed=False, payload_digest=digest)
        return {"detail": "回调金额与订单不一致", "code": "amount_mismatch"}, 400
    if order_status in ("paid", "fulfilled", "partially_refunded", "refunded"):
        _log_callback(db, channel=channel, order_id=order_id, out_trade_no=out_trade_no, amount_cents=amount,
                      verify_result="duplicate", processed=False, payload_digest=digest)
        return {"code": "SUCCESS", "order_id": order_id, "duplicate": True}, 200
    if order_status not in ("created", "pending_payment"):
        _log_callback(db, channel=channel, order_id=order_id, out_trade_no=out_trade_no, amount_cents=amount,
                      verify_result="closed_order", processed=False, payload_digest=digest)
        return {"detail": "订单状态不可支付", "code": "order_not_payable"}, 409
    tx = db.query(
        "SELECT transaction_id, status FROM payment_transaction WHERE order_id = ? AND channel = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (order_id, channel),
    )
    tx_id = str(tx[0][0]) if tx else (transaction_id or f"pay-{_uid()}")
    now = _iso()
    with db.transaction():
        if tx:
            db.execute(
                "UPDATE payment_transaction SET status = 'success', channel_trade_no = ?, "
                "updated_at = ? WHERE transaction_id = ?",
                (trade_no, now, tx_id),
            )
        else:
            db.execute(
                "INSERT INTO payment_transaction (transaction_id, order_id, channel, channel_trade_no, "
                "amount_cents, status, idempotency_key, created_at, updated_at) "
                "VALUES (?,?,?,?,?, 'success', ?, ?, ?)",
                (tx_id, order_id, channel, trade_no, amount, f"callback:{out_trade_no}:{tx_id}", now, now),
            )
        cur = db.execute(
            "UPDATE commerce_order SET status = 'paid', paid_at = ?, updated_at = ? "
            "WHERE order_id = ? AND status IN ('created','pending_payment')",
            (now, now, order_id),
        )
        if getattr(cur, "rowcount", 1) == 0:
            raise RuntimeError("订单状态并发变更")
        db.execute(
            "INSERT INTO billing_outbox (outbox_id, event_type, biz_key, payload_json, status, "
            "created_at, updated_at) VALUES (?,?,?,?,'pending',?,?) "
            "ON CONFLICT(event_type, biz_key) DO NOTHING",
            (f"out-{_uid()}", FULFILL_EVENT, order_id,
             json.dumps({"order_id": order_id}, ensure_ascii=False), now, now),
        )
    _log_callback(db, channel=channel, order_id=order_id, out_trade_no=out_trade_no, amount_cents=amount,
                  verify_result="ok", processed=True, payload_digest=digest)
    result = fulfill_order(db, order_id)
    return {"code": "SUCCESS", "order_id": order_id, "duplicate": False,
            "fulfilled": result.get("status") == "fulfilled", "detail": result.get("status")}, 200


def fulfill_order(db: Any, order_id: str, *, tenant_id: str = "default") -> dict[str, Any]:
    """幂等履约：支付成功 ≠ 积分到账；积分只发一次；会员按订单延长（手动续费）。"""
    rows = db.query(
        f"SELECT {_ORDER_COLUMNS} FROM commerce_order WHERE order_id = ?", (order_id,),
    )
    if not rows:
        return {"status": "not_found"}
    order = _order_dict(rows[0])
    buyer = str(rows[0][2])
    if order["status"] == "fulfilled":
        return {"status": "already_fulfilled"}
    if order["status"] != "paid":
        return {"status": "order_not_paid"}
    snapshot = order["package_snapshot"]
    credits = int(snapshot.get("credits_micro") or 0)
    gift_credits = min(int(snapshot.get("gift_credits_micro") or 0), credits)
    base_credits = max(0, credits - gift_credits)
    validity_days = int(snapshot.get("validity_days") or 0)
    member_days = int(snapshot.get("member_days") or 0)
    now_dt = _now_dt()
    now = _iso()
    credits_granted = 0
    if credits > 0 and billing.billing_mode() == "enforce":
        expires = _iso(validity_days * 86400) if validity_days > 0 else ""
        # 基础积分与赠送积分分批次发放：套餐内赠送积分优先消费，赠送积分不产生退款金额
        base_granted = billing.grant_credits(
            db, user_id=buyer, amount_micro=base_credits, source="PACKAGE", source_ref=order_id,
            reason=f"购买套餐（基础积分）：{snapshot.get('name', '')}", actor="system:fulfillment",
            expires_at=expires, idempotency_key=f"fulfill:{order_id}", tenant_id=tenant_id,
            credit_kind="base",
        ) if base_credits > 0 else {"status": "created"}
        gift_granted = billing.grant_credits(
            db, user_id=buyer, amount_micro=gift_credits, source="PACKAGE_GIFT", source_ref=order_id,
            reason=f"购买套餐（赠送积分）：{snapshot.get('name', '')}", actor="system:fulfillment",
            expires_at=expires, idempotency_key=f"fulfill-gift:{order_id}", tenant_id=tenant_id,
            credit_kind="gift",
        ) if gift_credits > 0 else {"status": "created"}
        base_ok = base_credits == 0 or base_granted.get("status") in ("created", "duplicate")
        gift_ok = gift_credits == 0 or gift_granted.get("status") in ("created", "duplicate")
        credits_granted = (base_credits + gift_credits) if (base_ok and gift_ok) else 0
    if member_days > 0:
        existing = db.query(
            "SELECT subscription_id FROM billing_subscription WHERE source_order_id = ?", (order_id,),
        )
        if not existing:
            active = db.query(
                "SELECT expires_at FROM billing_subscription WHERE user_id = ? AND status = 'active' "
                "ORDER BY expires_at DESC LIMIT 1",
                (buyer,),
            )
            base = now_dt
            base_raw = _parse_dt(active[0][0]) if active else None
            if base_raw is not None and base_raw > base:
                base = base_raw
            new_expires = base + timedelta(days=member_days)
            db.execute(
                "INSERT INTO billing_subscription (subscription_id, user_id, package_id, package_code, "
                "period_days, status, started_at, expires_at, source_order_id, created_at, updated_at) "
                "VALUES (?,?,?,?,?,'active',?,?,?,?,?)",
                (f"sub-{_uid()}", buyer, order["package_id"], str(snapshot.get("code") or ""),
                 member_days, base.isoformat(), new_expires.isoformat(), order_id, now, now),
            )
    db.execute(
        "UPDATE commerce_order SET status = 'fulfilled', fulfilled_at = ?, updated_at = ? "
        "WHERE order_id = ? AND status = 'paid'",
        (now, now, order_id),
    )
    try:
        db.execute(
            "UPDATE billing_outbox SET status = 'succeeded', attempts = attempts + 1, updated_at = ? "
            "WHERE event_type = ? AND biz_key = ?",
            (now, FULFILL_EVENT, order_id),
        )
    except Exception:  # noqa: BLE001
        pass
    _emit_billing_notification(
        db, tenant_id, buyer, type_="recharge_succeeded",
        title="充值成功", body=f"订单 {order['out_trade_no']} 支付成功，积分已到账",
        link="/billing", related_ref=order_id, dedupe_key=f"recharge:{order_id}",
    )
    return {"status": "fulfilled", "order_id": order_id, "credits_micro": credits_granted,
            "member_days": member_days, "billing_mode": billing.billing_mode()}


def _emit_billing_notification(
    db: Any, tenant_id: str, user_id: str, *, type_: str, title: str, body: str = "",
    link: str = "", related_ref: str = "", dedupe_key: str = "",
) -> None:
    """充值/退款通知必发（B4 统一通知服务）；通知失败不影响资金与任务。"""
    if billing.billing_mode() == "off":
        return
    try:
        from cangqing_product.notifications import emit_notification

        emit_notification(
            tenant_id, user_id, title=title, body=body, type=type_, level="info",
            link=link, related_ref=related_ref, dedupe_key=dedupe_key,
            mandatory=True, db=db,
        )
    except Exception:  # noqa: BLE001 - 事件与通知解耦
        pass


# ------------------------------------------------------------------ 会员/签到
def member_status(db: Any, user_id: str) -> dict[str, Any]:
    now = _now_dt()
    rows = db.query(
        "SELECT subscription_id, package_id, package_code, period_days, started_at, expires_at, "
        "status, source_order_id FROM billing_subscription WHERE user_id = ? "
        "ORDER BY expires_at DESC",
        (user_id,),
    )
    active = None
    for r in rows:
        expires = _parse_dt(r[5])
        if str(r[6]) == "active" and expires is not None and expires > now:
            active = r
            break
    if active is None:
        return {"is_member": False, "expires_at": "", "package_code": "", "subscriptions": []}
    return {
        "is_member": True, "subscription_id": str(active[0]), "package_id": str(active[1]),
        "package_code": str(active[2]), "period_days": int(active[3]),
        "started_at": str(active[4]), "expires_at": str(active[5]),
        "auto_renew": False,
        "subscriptions": [{
            "subscription_id": str(r[0]), "package_id": str(r[1]), "package_code": str(r[2]),
            "period_days": int(r[3]), "started_at": str(r[4]), "expires_at": str(r[5]),
            "status": str(r[6]), "source_order_id": str(r[7]),
        } for r in rows[:20]],
    }


def checkin(db: Any, *, user_id: str, tenant_id: str = "default") -> dict[str, Any]:
    """每日签到：运营配置奖励；按用户+日期幂等；跨端同账号一致；未配置不伪造。"""
    if billing.billing_mode() == "off":
        return {"status": "unavailable", "detail": "暂未开通"}
    now_dt = _now_dt()
    day = now_dt.date().isoformat()
    member = member_status(db, user_id)["is_member"]
    key = "checkin_member_grant_micro" if member else "checkin_grant_micro"
    reward = billing._rule_int(db, key, 0)
    existing = db.query(
        "SELECT checkin_id, checkin_date, reward_micro, is_member, created_at FROM user_checkin "
        "WHERE user_id = ? AND checkin_date = ?",
        (user_id, day),
    )
    if existing:
        return {"status": "already_checked_in", "checkin_date": day,
                "reward_micro": int(existing[0][2]), "is_member": bool(existing[0][3]),
                "already_checked_in": True, "checkin_id": str(existing[0][0])}
    if reward <= 0:
        return {"status": "unavailable",
                "detail": "签到奖励未配置，暂未开通" if member else "签到暂未开通",
                "config_key": key}
    account = billing.resolve_personal_account(db, user_id, tenant_id)
    if account["account_status"] != "active" or account["wallet_status"] != "active":
        return {"status": "frozen", "detail": "账户冻结/关闭，暂不可签到"}
    checkin_id = f"chk-{_uid()}"
    try:
        cur = db.execute(
            "INSERT INTO user_checkin (checkin_id, user_id, checkin_date, reward_micro, is_member, "
            "idempotency_key, created_at) VALUES (?,?,?,?,?,?,?)",
            (checkin_id, user_id, day, reward, 1 if member else 0, f"checkin:{user_id}:{day}", _iso()),
        )
    except Exception:  # noqa: BLE001 - 并发重复签到命中唯一约束
        return {"status": "already_checked_in", "checkin_date": day, "already_checked_in": True}
    if getattr(cur, "rowcount", 1) == 0:
        return {"status": "already_checked_in", "checkin_date": day, "already_checked_in": True}
    granted = billing.grant_credits(
        db, user_id=user_id, amount_micro=reward, source="CHECKIN", source_ref=day,
        reason="每日签到奖励", actor="system:checkin", idempotency_key=f"checkin:{user_id}:{day}",
        tenant_id=tenant_id,
    )
    if granted.get("status") in ("frozen", "invalid"):
        try:
            db.execute("DELETE FROM user_checkin WHERE checkin_id = ?", (checkin_id,))
        except Exception:  # noqa: BLE001
            pass
        return {"status": "frozen", "detail": granted.get("detail", "账户冻结/关闭，暂不可签到")}
    return {"status": "checked_in", "checkin_id": checkin_id, "checkin_date": day,
            "reward_micro": reward, "is_member": member, "already_checked_in": False}


def apply_register_grant(db: Any, user_id: str, *, tenant_id: str = "default") -> None:
    """注册赠送：按运营配置的 ``register_grant_micro``/有效期；未配置不发放（不写死）。"""
    if billing.billing_mode() == "off":
        return
    try:
        amount = billing._rule_int(db, "register_grant_micro", 0)
        if amount <= 0:
            return
        days = billing._rule_int(db, "register_grant_validity_days", 0)
        expires = _iso(days * 86400) if days > 0 else ""
        billing.grant_credits(
            db, user_id=user_id, amount_micro=amount, source="REGISTER", source_ref=user_id,
            reason="新用户注册赠送", actor="system:register", expires_at=expires,
            idempotency_key=f"register:{user_id}", tenant_id=tenant_id,
        )
    except Exception:  # noqa: BLE001 - 注册赠送失败不阻断注册
        pass


# ------------------------------------------------------------------ 退款
# 退款核心领域逻辑位于 ``billing_refund``（migration 091）：状态机、积分冻结、
# 金额计算、支付渠道适配、自动恢复与死信管理。此处保留兼容入口。
_REFUND_COLUMNS = billing_refund.REFUND_COLUMNS


def _refund_dict(row: Any) -> dict[str, Any]:
    return billing_refund.refund_dict(row)


def create_refund(
    db: Any, *, user_id: str, order_id: str, amount_cents: int | None, reason: str,
    idempotency_key: str = "",
) -> dict[str, Any]:
    return billing_refund.create_refund(
        db, user_id=user_id, order_id=order_id, amount_cents=amount_cents, reason=reason,
        idempotency_key=idempotency_key,
    )


def review_refund(
    db: Any, refund_id: str, *, action: str, actor: str = "", reason: str = "",
    order_channel: str = "", tenant_id: str = "default",
) -> dict[str, Any]:
    if action == "approve":
        return billing_refund.approve_refund(
            db, refund_id, actor=actor, reason=reason, tenant_id=tenant_id,
        )
    if action == "reject":
        return billing_refund.reject_refund(
            db, refund_id, actor=actor, reason=reason, tenant_id=tenant_id,
        )
    if action == "retry":
        return billing_refund.retry_refund(
            db, refund_id, actor=actor, reason=reason, tenant_id=tenant_id,
        )
    if action == "execute":
        return billing_refund.execute_refund(
            db, refund_id, actor=actor, reason=reason, tenant_id=tenant_id,
        )
    return {"status": "invalid", "detail": "未知操作"}


# ------------------------------------------------------------------ 对账
def run_reconciliation(db: Any, reconciliation_id: str, *, actor: str = "") -> dict[str, Any]:
    """内部对账：成功支付交易 vs 已支付订单金额；差异只登记，不自动改账。"""
    rows = db.query("SELECT reconciliation_id, status FROM payment_reconciliation WHERE reconciliation_id = ?",
                    (reconciliation_id,))
    if not rows:
        return {"status": "not_found"}
    if str(rows[0][1]) == "closed":
        return {"status": "closed", "detail": "批次已关闭"}
    orders = db.query(
        "SELECT order_id, amount_cents, status FROM commerce_order "
        "WHERE status IN ('paid','fulfilled','partially_refunded','refunded')",
    )
    transactions = db.query(
        "SELECT transaction_id, order_id, amount_cents FROM payment_transaction WHERE status = 'success'",
    )
    tx_by_order: dict[str, list[tuple[str, int]]] = {}
    for tx_id, order_id, amount in transactions:
        tx_by_order.setdefault(str(order_id), []).append((str(tx_id), int(amount)))
    now = _iso()
    matched, diffs = 0, 0
    order_ids = {str(r[0]) for r in orders}
    for order_id, amount, _status in orders:
        oid = str(order_id)
        txs = tx_by_order.get(oid, [])
        tx_total = sum(a for _t, a in txs)
        if not txs:
            existing = db.query(
                "SELECT diff_id FROM payment_reconciliation_diff WHERE reconciliation_id = ? "
                "AND order_id = ? AND diff_type = 'missing_transaction'",
                (reconciliation_id, oid),
            )
            if not existing:
                db.execute(
                    "INSERT INTO payment_reconciliation_diff (diff_id, reconciliation_id, order_id, "
                    "diff_type, expected_json, actual_json, status, created_at, updated_at) "
                    "VALUES (?,?,?,'missing_transaction',?,?,'open',?,?)",
                    (f"diff-{_uid()}", reconciliation_id, oid,
                     json.dumps({"amount_cents": int(amount)}), json.dumps({}), now, now),
                )
            diffs += 1
        elif tx_total != int(amount):
            existing = db.query(
                "SELECT diff_id FROM payment_reconciliation_diff WHERE reconciliation_id = ? "
                "AND order_id = ? AND diff_type = 'amount_mismatch'",
                (reconciliation_id, oid),
            )
            if not existing:
                db.execute(
                    "INSERT INTO payment_reconciliation_diff (diff_id, reconciliation_id, order_id, "
                    "payment_transaction_id, diff_type, expected_json, actual_json, status, created_at, updated_at) "
                    "VALUES (?,?,?,?,'amount_mismatch',?,?,'open',?,?)",
                    (f"diff-{_uid()}", reconciliation_id, oid, txs[0][0],
                     json.dumps({"amount_cents": int(amount)}),
                     json.dumps({"amount_cents": tx_total}), now, now),
                )
            diffs += 1
        else:
            matched += 1
    for tx_order_id in tx_by_order:
        if tx_order_id not in order_ids:
            existing = db.query(
                "SELECT diff_id FROM payment_reconciliation_diff WHERE reconciliation_id = ? "
                "AND order_id = ? AND diff_type = 'missing_order'",
                (reconciliation_id, tx_order_id),
            )
            if not existing:
                db.execute(
                    "INSERT INTO payment_reconciliation_diff (diff_id, reconciliation_id, order_id, "
                    "diff_type, expected_json, actual_json, status, created_at, updated_at) "
                    "VALUES (?,?,?,'missing_order',?,?,'open',?,?)",
                    (f"diff-{_uid()}", reconciliation_id, tx_order_id, json.dumps({}),
                     json.dumps({"amount_cents": sum(a for _t, a in tx_by_order[tx_order_id])}), now, now),
                )
            diffs += 1
    db.execute(
        "UPDATE payment_reconciliation SET matched_count = ?, diff_count = ?, summary_json = ?, "
        "created_by = CASE WHEN created_by = '' THEN ? ELSE created_by END WHERE reconciliation_id = ?",
        (matched, diffs, json.dumps({"orders": len(orders), "success_transactions": len(transactions)}),
         actor[:64], reconciliation_id),
    )
    return {"status": "ran", "reconciliation_id": reconciliation_id,
            "matched_count": matched, "diff_count": diffs}


# ------------------------------------------------------------------ 外部账单导入（测试版）
_IMPORT_STRING_FIELDS = (
    "out_trade_no", "order_id", "trade_no", "transaction_id", "channel", "paid_at",
)
_IMPORT_SUCCESS_STATUSES = frozenset({"success", "paid", "succeeded", "1", "true", "ok"})


def _normalize_import_row(raw: dict[str, Any], index: int) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for field in _IMPORT_STRING_FIELDS:
        value = raw.get(field, "")
        row[field] = str(value if value is not None else "").strip()[:200]
    amount_raw = raw.get("amount_cents")
    try:
        row["amount_cents"] = int(float(amount_raw if amount_raw not in (None, "") else 0))
    except (TypeError, ValueError):
        raise ValueError(f"第 {index} 行 amount_cents 不是有效整数") from None
    if row["amount_cents"] < 0:
        raise ValueError(f"第 {index} 行 amount_cents 不能为负")
    status = str(raw.get("status") or "success").strip().lower()[:32] or "success"
    row["status"] = status
    if not (row["out_trade_no"] or row["order_id"] or row["trade_no"] or row["transaction_id"]):
        raise ValueError(
            f"第 {index} 行缺少订单/交易标识（out_trade_no/order_id/trade_no/transaction_id 至少一个）"
        )
    return row


def _parse_import_rows(body: "ReconciliationImportIn") -> list[dict[str, Any]]:
    """测试版解析：JSON（rows 或 text 为数组）或 CSV 文本（首行表头）。"""
    fmt = str(body.format or "json").strip().lower()
    rows: list[dict[str, Any]] = []
    if fmt == "csv":
        text = str(body.text or "").strip()
        if not text:
            raise ValueError("CSV 导入内容为空")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ValueError("CSV 缺少表头行")
        field_map = {str(name or "").strip(): str(name) for name in reader.fieldnames}
        for index, raw in enumerate(reader, start=1):
            if not any(str(v or "").strip() for v in raw.values()):
                continue
            mapped = {key: raw.get(src, "") for key, src in field_map.items()}
            rows.append(_normalize_import_row(mapped, index))
    elif fmt == "json":
        raw_rows: list[Any] = list(body.rows or [])
        if not raw_rows and str(body.text or "").strip():
            try:
                parsed = json.loads(str(body.text))
            except ValueError:
                raise ValueError("JSON 导入内容解析失败") from None
            if isinstance(parsed, dict):
                parsed = parsed.get("rows")
            if not isinstance(parsed, list):
                raise ValueError("JSON 导入内容需为数组，或 {\"rows\": [...]}")
            raw_rows = parsed
        if not raw_rows:
            raise ValueError("导入内容为空（rows 或 text 至少提供一个）")
        for index, raw in enumerate(raw_rows, start=1):
            if not isinstance(raw, dict):
                raise ValueError(f"第 {index} 行不是 JSON 对象")
            rows.append(_normalize_import_row(raw, index))
    else:
        raise ValueError("format 仅支持 json|csv")
    if not rows:
        raise ValueError("导入内容为空")
    if len(rows) > 5000:
        raise ValueError("单次导入行数过多（最多 5000 行）")
    return rows


def import_reconciliation_statement(
    db: Any,
    *,
    reconciliation_id: str = "",
    batch_no: str = "",
    source: str = "external",
    rows: list[dict[str, Any]] | None = None,
    note: str = "",
    actor: str = "",
    include_missing_local: bool = False,
) -> dict[str, Any]:
    """外部账单导入（测试版）：与本地订单/支付交易核对，差异只登记、不自动改账。

    差异类型：missing_order（外部有本地无订单）、missing_transaction（订单已支付但缺成功交易）、
    amount_mismatch（金额不一致）、status_mismatch（状态不一致）、missing_in_external（本地成功交易外部账单缺失）。
    """
    rows = rows or []
    now = _iso()
    if reconciliation_id:
        existing = db.query(
            "SELECT reconciliation_id, batch_no, status FROM payment_reconciliation "
            "WHERE reconciliation_id = ?", (reconciliation_id,),
        )
        if not existing:
            return {"status": "not_found"}
        if str(existing[0][2]) == "closed":
            return {"status": "closed"}
        rec_id, rec_no = str(existing[0][0]), str(existing[0][1])
        source_label = ""
    else:
        rec_no = str(batch_no or "").strip()[:64] or (
            f"REC{_now_dt().strftime('%Y%m%d%H%M%S')}-{_uid()[:6].upper()}"
        )
        if db.query("SELECT reconciliation_id FROM payment_reconciliation WHERE batch_no = ?", (rec_no,)):
            return {"status": "duplicate_batch"}
        rec_id = f"rec-{_uid()}"
        source_label = f"import:{source}"[:40]
        db.execute(
            "INSERT INTO payment_reconciliation (reconciliation_id, batch_no, status, source, "
            "imported_count, created_by, created_at) VALUES (?,?, 'open', ?, 0, ?, ?)",
            (rec_id, rec_no, source_label, actor[:64], now),
        )

    new_diff_ids: list[str] = []

    def _add_diff(*, order_id: str, diff_type: str, payment_transaction_id: str = "",
                  expected: dict[str, Any] | None = None, actual: dict[str, Any] | None = None) -> bool:
        dup = db.query(
            "SELECT diff_id FROM payment_reconciliation_diff WHERE reconciliation_id = ? "
            "AND order_id = ? AND diff_type = ?",
            (rec_id, order_id, diff_type),
        )
        if dup:
            return False
        diff_id = f"diff-{_uid()}"
        db.execute(
            "INSERT INTO payment_reconciliation_diff (diff_id, reconciliation_id, order_id, "
            "payment_transaction_id, diff_type, expected_json, actual_json, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,'open',?,?)",
            (diff_id, rec_id, order_id, payment_transaction_id, diff_type,
             json.dumps(expected or {}, ensure_ascii=False),
             json.dumps(actual or {}, ensure_ascii=False), now, now),
        )
        new_diff_ids.append(diff_id)
        return True

    def _find_order(row: dict[str, Any]) -> Any:
        for column in ("out_trade_no", "order_id"):
            value = row.get(column) or ""
            if not value:
                continue
            found = db.query(
                f"SELECT order_id, amount_cents, status FROM commerce_order WHERE {column} = ? LIMIT 1",
                (value,),
            )
            if found:
                return found[0]
        for column in ("transaction_id", "channel_trade_no"):
            value = (row.get("transaction_id") if column == "transaction_id" else row.get("trade_no")) or ""
            if not value:
                continue
            found = db.query(
                f"SELECT order_id FROM payment_transaction WHERE {column} = ? LIMIT 1", (value,),
            )
            if found:
                order = db.query(
                    "SELECT order_id, amount_cents, status FROM commerce_order WHERE order_id = ?",
                    (str(found[0][0]),),
                )
                if order:
                    return order[0]
        return None

    matched = 0
    external_orders: set[str] = set()
    for row in rows:
        order = _find_order(row)
        if order is None:
            _add_diff(
                order_id=str(row.get("order_id") or row.get("out_trade_no") or row.get("trade_no") or "unknown"),
                diff_type="missing_order",
                expected={"amount_cents": int(row["amount_cents"]), "status": row["status"],
                          "out_trade_no": row.get("out_trade_no", ""), "trade_no": row.get("trade_no", "")},
                actual={},
            )
            continue
        order_id, order_amount, order_status = str(order[0]), int(order[1]), str(order[2])
        external_orders.add(order_id)
        tx_rows: list[Any] = []
        if row.get("transaction_id"):
            tx_rows = db.query(
                "SELECT transaction_id, amount_cents, status FROM payment_transaction "
                "WHERE transaction_id = ?", (row["transaction_id"],),
            )
        if not tx_rows and row.get("trade_no"):
            tx_rows = db.query(
                "SELECT transaction_id, amount_cents, status FROM payment_transaction "
                "WHERE channel_trade_no = ? ORDER BY created_at DESC LIMIT 1", (row["trade_no"],),
            )
        if not tx_rows:
            tx_rows = db.query(
                "SELECT transaction_id, amount_cents, status FROM payment_transaction "
                "WHERE order_id = ? AND status = 'success' ORDER BY created_at DESC LIMIT 1",
                (order_id,),
            )
        tx = tx_rows[0] if tx_rows else None
        tx_id = str(tx[0]) if tx else ""
        tx_amount = int(tx[1]) if tx else None
        tx_status = str(tx[2]) if tx else ""
        external_success = str(row["status"]) in _IMPORT_SUCCESS_STATUSES
        order_paid = order_status in ("paid", "fulfilled", "partially_refunded", "refunded")
        if not external_success:
            if order_paid or (tx is not None and tx_status == "success"):
                _add_diff(
                    order_id=order_id, payment_transaction_id=tx_id, diff_type="status_mismatch",
                    expected={"external_status": row["status"], "amount_cents": int(row["amount_cents"])},
                    actual={"order_status": order_status, "transaction_status": tx_status},
                )
            else:
                matched += 1
            continue
        if not order_paid:
            _add_diff(
                order_id=order_id, payment_transaction_id=tx_id, diff_type="status_mismatch",
                expected={"external_status": row["status"], "amount_cents": int(row["amount_cents"])},
                actual={"order_status": order_status, "transaction_status": tx_status},
            )
        elif tx is None:
            _add_diff(
                order_id=order_id, diff_type="missing_transaction",
                expected={"amount_cents": int(row["amount_cents"]), "trade_no": row.get("trade_no", "")},
                actual={"order_status": order_status, "order_amount_cents": order_amount},
            )
        elif tx_status != "success":
            _add_diff(
                order_id=order_id, payment_transaction_id=tx_id, diff_type="status_mismatch",
                expected={"external_status": row["status"]},
                actual={"transaction_status": tx_status},
            )
        elif tx_amount is not None and int(tx_amount) != int(row["amount_cents"]):
            _add_diff(
                order_id=order_id, payment_transaction_id=tx_id, diff_type="amount_mismatch",
                expected={"amount_cents": int(row["amount_cents"]), "source": "external"},
                actual={"amount_cents": int(tx_amount), "source": "local"},
            )
        else:
            matched += 1

    # 本地成功支付交易但外部账单未提供 → 可选登记 missing_in_external
    # （仅在导入完整账单时传入 include_missing_local=true，避免多次分批导入误报）
    if include_missing_local:
        local_txs = db.query(
            "SELECT transaction_id, order_id, amount_cents FROM payment_transaction WHERE status = 'success'",
        )
        for tx_id_raw, tx_order_id, tx_amount_raw in local_txs:
            if str(tx_order_id) not in external_orders:
                _add_diff(
                    order_id=str(tx_order_id), payment_transaction_id=str(tx_id_raw),
                    diff_type="missing_in_external",
                    expected={"amount_cents": int(tx_amount_raw), "source": "local"},
                    actual={},
                )

    total_diffs_row = db.query(
        "SELECT COUNT(*) FROM payment_reconciliation_diff WHERE reconciliation_id = ?", (rec_id,),
    )
    total_diffs = int(total_diffs_row[0][0]) if total_diffs_row else len(new_diff_ids)
    summary = {
        "import": {
            "rows": len(rows), "matched": matched, "new_diffs": len(new_diff_ids),
            "source": source[:40], "note": note[:200],
        },
    }
    db.execute(
        "UPDATE payment_reconciliation SET imported_count = imported_count + ?, matched_count = ?, "
        "diff_count = ?, summary_json = ?, created_by = CASE WHEN created_by = '' THEN ? ELSE created_by END "
        "WHERE reconciliation_id = ?",
        (len(rows), matched, total_diffs, json.dumps(summary, ensure_ascii=False),
         actor[:64], rec_id),
    )
    return {
        "status": "imported", "reconciliation_id": rec_id, "batch_no": rec_no,
        "imported_count": len(rows), "matched_count": matched,
        "diff_count": total_diffs, "new_diffs": len(new_diff_ids),
    }


# ------------------------------------------------------------------ 注销期满清理
def complete_account_deletion(db: Any, row: dict[str, Any], *, actor: str = "") -> dict[str, Any]:
    """J-04 注销期满完成：停用账号/解绑微信/清理消费端个人数据/计费账户 closed。

    财务数据（订单/支付/退款/流水/对账/必要审计）按伪名化 ``user_id`` 保留、不改写历史；
    Core 数据不变（不改 ``core_run``/``core_run_event``）。
    """
    user_id = str(row.get("user_id") or "")
    username = str(row.get("username") or row.get("mobile") or "")
    tenant = str(db.tenant_id or "default")
    now = _iso()
    cleaned: dict[str, Any] = {
        "bill_account_closed": False, "wallet_frozen": False, "wechat_unbound": 0,
        "consumer_data": 0, "sessions_revoked": 0, "projects_cleaned": 0,
        "sessions_cleaned": 0, "notifications_cleaned": 0, "phone_released": False,
        "cleanup_warnings": [],
    }
    if user_id:
        acct = db.query("SELECT account_id FROM billing_account WHERE user_id = ?", (user_id,))
        if acct:
            with db.transaction():
                db.execute(
                    "UPDATE billing_account SET status = 'closed', updated_at = ? "
                    "WHERE user_id = ?",
                    (now, user_id),
                )
                db.execute(
                    "UPDATE credit_wallet SET status = 'frozen', updated_at = ? WHERE user_id = ?",
                    (now, user_id),
                )
            cleaned["bill_account_closed"] = True
            cleaned["wallet_frozen"] = True
        # 清理消费端个人内容：项目（含项目内会话/文件/派知识库）、独立会话
        try:
            projects = db.query(
                "SELECT id FROM project WHERE tenant_id = ? AND owner_user_id = ?",
                (tenant, user_id),
            )
        except Exception:  # noqa: BLE001
            projects = []
        if projects:
            try:
                from cangqing_product.runtime.kernel.projects.store import ProjectStore

                store = ProjectStore(db, tenant_id=tenant)
                for (project_id,) in projects:
                    try:
                        if store.delete(str(project_id)):
                            cleaned["projects_cleaned"] += 1
                    except Exception as exc:  # noqa: BLE001 - 项目有定时任务/锁等阻塞时记录待人工
                        cleaned["cleanup_warnings"].append(
                            f"project {project_id}: {type(exc).__name__}"
                        )
            except Exception as exc:  # noqa: BLE001
                cleaned["cleanup_warnings"].append(f"project_store: {type(exc).__name__}")
        try:
            sessions = db.query(
                "SELECT id FROM session WHERE tenant_id = ? AND owner_user_id = ?",
                (tenant, user_id),
            )
            for (session_id,) in sessions:
                try:
                    db.execute(
                        "DELETE FROM session_message WHERE session_id = ? AND tenant_id = ?",
                        (str(session_id), tenant),
                    )
                    db.execute(
                        "DELETE FROM session WHERE id = ? AND tenant_id = ?",
                        (str(session_id), tenant),
                    )
                    cleaned["sessions_cleaned"] += 1
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001
            pass
        # 清理消费端资料/设备/通知偏好/普通通知与已读（账单类通知保留）
        for table, column in (
            ("consumer_profile", "user_id"),
            ("user_device", "user_id"),
            ("notification_preference", "user_id"),
            ("notification_read_state", "user_id"),
        ):
            try:
                cur = db.execute(f"DELETE FROM {table} WHERE {column} = ?", (user_id,))
                cleaned["consumer_data"] += int(getattr(cur, "rowcount", 0) or 0)
            except Exception:  # noqa: BLE001
                pass
        try:
            cur = db.execute(
                "DELETE FROM notification WHERE user_id = ? "
                "AND type NOT IN ('recharge_succeeded', 'refund_completed')",
                (user_id,),
            )
            cleaned["notifications_cleaned"] = int(getattr(cur, "rowcount", 0) or 0)
            db.execute("DELETE FROM notification_delivery WHERE user_id = ?", (user_id,))
        except Exception:  # noqa: BLE001
            pass
        try:
            cur = db.execute(
                "DELETE FROM wechat_bind WHERE user_id = ? OR username = ?", (user_id, username),
            )
            cleaned["wechat_unbound"] = int(getattr(cur, "rowcount", 0) or 0)
        except Exception:  # noqa: BLE001
            pass
        try:
            cur = db.execute(
                "DELETE FROM auth_session WHERE user_id = ? OR (tenant_id = ? AND username = ?)",
                (user_id, tenant, username),
            )
            cleaned["sessions_revoked"] = int(getattr(cur, "rowcount", 0) or 0)
        except Exception:  # noqa: BLE001
            pass
        try:
            cur = db.execute(
                "DELETE FROM recycle_entry WHERE tenant_id = ? AND owner_user_id = ? "
                "AND restored_at IS NULL",
                (tenant, user_id),
            )
            cleaned["consumer_data"] += int(getattr(cur, "rowcount", 0) or 0)
        except Exception:  # noqa: BLE001
            pass
    # 释放手机号并匿名化资料（财务/审计按 user_id 伪名保留，不改写历史）
    placeholder = f"deleted_{user_id or _uid()[:16]}"
    with db.transaction():
        db.execute(
            "UPDATE auth_user SET status = 'disabled', deleted_at = ?, updated_at = ?, "
            "username = ?, mobile = '', display_name = '已注销用户', email = '', "
            "password_hash = '', password_usable = 0 "
            "WHERE tenant_id = ? AND username = ?",
            (now, now, placeholder, tenant, username),
        )
    row_exists = db.query(
        "SELECT 1 FROM auth_user WHERE tenant_id = ? AND user_id = ? AND username = ?",
        (tenant, user_id, placeholder),
    )
    cleaned["phone_released"] = bool(row_exists)
    try:
        billing.billing_audit(
            db, _DummyRequest(),
            action="billing.account.close_on_deletion", target_type="auth_user",
            target_id=user_id, actor_name=actor or "system:deletion",
            reason="注销冷静期期满完成", after=cleaned,
        )
    except Exception:  # noqa: BLE001
        pass
    return cleaned


class _DummyRequest:
    headers: dict[str, str] = {}


# ------------------------------------------------------------------ 路由
class PackageIn(BaseModel):
    code: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    type: str = "member"
    description: str = ""
    price_cents: int = 0
    currency: str = "CNY"
    credits_micro: int = 0
    validity_days: int = 0
    member_days: int = 0
    purchase_limit: int = 0
    purchase_limit_window_days: int = 0
    benefits: dict[str, Any] = Field(default_factory=dict)
    applicable_clients: list[str] = Field(default_factory=lambda: ["web", "miniapp"])
    sort_order: int = 0


class PackagePatchIn(BaseModel):
    name: str | None = None
    type: str | None = None
    description: str | None = None
    price_cents: int | None = None
    currency: str | None = None
    credits_micro: int | None = None
    validity_days: int | None = None
    member_days: int | None = None
    purchase_limit: int | None = None
    purchase_limit_window_days: int | None = None
    benefits: dict[str, Any] | None = None
    applicable_clients: list[str] | None = None
    sort_order: int | None = None


class ChannelPutIn(BaseModel):
    enabled: bool | None = None
    config: dict[str, Any] | None = None
    change_note: str = ""


class OrderIn(BaseModel):
    package_id: str
    client_type: str = ""
    channel: str = ""


class PayIn(BaseModel):
    channel: str = ""


class RefundIn(BaseModel):
    order_id: str
    amount_cents: int | None = None
    reason: str = Field(min_length=1, max_length=500)


class DirectRefundIn(BaseModel):
    """运营直接发起退款：必须带原因 + 预览摘要（二次确认，防止预览与执行数据不一致）。"""

    order_id: str
    reason: str = Field(min_length=1, max_length=500)
    preview_digest: str = Field(min_length=1, max_length=64)


class ExecuteRefundIn(BaseModel):
    preview_digest: str = ""  # 预览数据变化后需用最新 digest 二次确认


class DeadLetterAckIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class RefundCancelIn(BaseModel):
    reason: str = Field(default="", max_length=500)


class ReconcileIn(BaseModel):
    batch_no: str = ""


class DiffResolveIn(BaseModel):
    resolution: str = "mark_resolved"
    adjust_type: str = "grant"
    amount_micro: int = 0
    note: str = ""


class ReconciliationImportIn(BaseModel):
    """外部对账单导入（测试版）：JSON 数组或 CSV 文本；格式经财务确认后再调整。"""

    reconciliation_id: str = ""
    batch_no: str = ""
    source: str = "external"
    format: str = "json"
    rows: list[Any] = Field(default_factory=list)
    text: str = ""
    note: str = ""
    include_missing_local: bool = False


def _ops_audit(db: Any, request: Request, session: dict[str, Any], *, action: str,
               target_type: str, target_id: str, reason: str, before: Any = None,
               after: Any = None) -> None:
    billing.billing_audit(
        db, request, action=action, target_type=target_type, target_id=target_id,
        actor_account_id=session["account"]["account_id"],
        actor_name=session["account"]["username"], reason=reason, before=before, after=after,
    )


REFUND_ACTION_APPROVE = "billing.refund.review"
REFUND_ACTION_EXECUTE = "billing.refund.execute"
REFUND_ACTION_DEADLETTER = "billing.refund.deadletter"
REFUND_ACTION_LEGACY = "billing.refund.manage"


def _refund_guard(
    db: Any, request: Request, permission: str,
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """退款细粒度权限校验：独立权限或综合退款管理权限（billing.refund.manage）均可。"""
    from cangqing_product.ops import (
        _current_session, _password_change_required, _role_permissions,
    )

    session, error = _current_session(db, request)
    if error is not None:
        return None, error
    assert session is not None
    if session["account"]["must_change_password"]:
        return None, _password_change_required()
    _role_name, permissions = _role_permissions(db, session["account"]["role_id"])
    if permission in permissions or REFUND_ACTION_LEGACY in permissions:
        return session, None
    return None, JSONResponse({"detail": f"缺少权限码：{permission}（或 {REFUND_ACTION_LEGACY}）"}, status_code=403)


def _refund_write_guard(
    db: Any, request: Request, permission: str,
) -> tuple[dict[str, Any] | None, str, str, JSONResponse | None]:
    """退款写操作：权限 + 原因 + 一次性 reauth + 幂等键。"""
    session, error = _refund_guard(db, request, permission)
    if error is not None:
        return None, "", "", error
    assert session is not None
    reason = unquote(str(request.headers.get("x-ops-reason", "") or "")).strip()[:500]
    if not reason:
        return None, "", "", JSONResponse({"detail": "写操作需提供 X-Ops-Reason 原因"}, status_code=400)
    idem = str(request.headers.get("idempotency-key", "") or "").strip()[:128]
    if not idem:
        return None, "", "", JSONResponse({"detail": "写操作需提供 Idempotency-Key"}, status_code=400)
    from cangqing_product.ops_center import _consume_reauth, _reauth_required

    if not _consume_reauth(db, request, session["account"]["account_id"]):
        return None, "", "", _reauth_required()
    return session, reason, idem, None


def _refund_client_payload(refund: dict[str, Any], *, ops: bool = False) -> dict[str, Any]:
    data = dict(refund)
    if ops:
        data["masked_user_id"] = billing._mask(str(refund.get("user_id") or ""))
        data.pop("user_id", None)
    return data


def create_billing_commerce_router() -> APIRouter:
    router = APIRouter()

    # ============================================== 消费端：套餐
    @router.get("/api/billing/packages")
    async def list_packages(request: Request, client: str = "web") -> JSONResponse:
        try:
            db, _tenant, _user = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if client not in CLIENT_TYPES:
            return JSONResponse({"detail": "client 仅支持 web|miniapp"}, status_code=400)
        if billing.billing_mode() == "off":
            return JSONResponse({"enabled": False, "billing_mode": "off", "items": []})
        try:
            rows = db.query(
                f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE status = 'on_sale' "
                f"ORDER BY sort_order, created_at",
            )
            items = [_package_dict(r) for r in rows]
            return JSONResponse({"enabled": True, "items": [
                p for p in items if client in p["applicable_clients"]
            ]})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ============================================== 消费端：订单/支付
    @router.post("/api/billing/orders")
    async def create_order_endpoint(body: OrderIn, request: Request) -> JSONResponse:
        try:
            db, tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"detail": "暂未开通", "code": "billing_off"}, status_code=409)
        client_type = str(body.client_type or request.headers.get("x-cq-client", "web") or "web").strip().lower()
        result = create_order(
            db, user_id=user_id, package_id=body.package_id, client_type=client_type,
            idempotency_key=str(request.headers.get("idempotency-key", "") or ""),
            channel=body.channel, tenant_id=tenant,
        )
        if result["status"] in ("invalid",):
            return JSONResponse({"detail": result.get("detail", "参数无效")}, status_code=400)
        if result["status"] in ("not_found",):
            return JSONResponse({"detail": result.get("detail", "不存在")}, status_code=404)
        if result["status"] in ("not_on_sale", "client_not_applicable", "purchase_limit_reached", "frozen"):
            return JSONResponse({"detail": result.get("detail", "不可购买"),
                                 "code": result["status"]}, status_code=409)
        return JSONResponse(result, status_code=201 if result["status"] == "created" else 200)

    @router.get("/api/billing/orders")
    async def list_orders(request: Request, status: str = "", page: int = 1,
                          page_size: int = 20) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"enabled": False, "items": [], "total": 0})
        pg, size = _page((page, page_size))
        try:
            where = "buyer_user_id = ?"
            params: list[Any] = [user_id]
            if status:
                where += " AND status = ?"
                params.append(status)
            rows = db.query(
                f"SELECT {_ORDER_COLUMNS} FROM commerce_order WHERE {where} "
                f"ORDER BY created_at DESC, order_id DESC LIMIT ? OFFSET ?",
                (*params, size, (pg - 1) * size),
            )
            total = db.query(f"SELECT COUNT(*) FROM commerce_order WHERE {where}", tuple(params))
            return JSONResponse({
                "enabled": True, "items": [_order_dict(r) for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/orders/{order_id}")
    async def get_order(order_id: str, request: Request) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"detail": "暂未开通"}, status_code=409)
        try:
            rows = db.query(
                f"SELECT {_ORDER_COLUMNS} FROM commerce_order WHERE order_id = ?", (order_id,),
            )
            if not rows or str(rows[0][2]) != user_id:
                return JSONResponse({"detail": "订单不存在"}, status_code=404)
            payments = db.query(
                "SELECT transaction_id, channel, amount_cents, status, created_at, updated_at "
                "FROM payment_transaction WHERE order_id = ? ORDER BY created_at DESC",
                (order_id,),
            )
            refunds = db.query(
                f"SELECT {_REFUND_COLUMNS} FROM refund_order WHERE order_id = ? ORDER BY created_at DESC",
                (order_id,),
            )
            return JSONResponse({
                "order": _order_dict(rows[0]),
                "payments": [{
                    "transaction_id": str(r[0]), "channel": str(r[1]),
                    "amount_cents": int(r[2]), "status": str(r[3]),
                    "created_at": str(r[4]), "updated_at": str(r[5]),
                } for r in payments],
                "refunds": [_refund_dict(r) for r in refunds],
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/orders/{order_id}/pay")
    async def pay_order_endpoint(order_id: str, request: Request, body: PayIn | None = None) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"detail": "暂未开通", "code": "billing_off"}, status_code=409)
        result = pay_order(
            db, user_id=user_id, order_id=order_id,
            channel=str((body.channel if body else "") or ""),
            idempotency_key=str(request.headers.get("idempotency-key", "") or ""),
        )
        if result["status"] == "not_found":
            return JSONResponse({"detail": "订单不存在"}, status_code=404)
        if result["status"] in ("invalid", "closed", "not_cancellable"):
            return JSONResponse({"detail": result.get("detail", "不可支付")}, status_code=409)
        if result["status"] == "channel_unavailable":
            return JSONResponse({"detail": result.get("detail", "支付渠道暂未开通"),
                                 "code": "channel_unavailable", "channel": result.get("channel", "")},
                                status_code=409)
        if result["status"] == "already_paid":
            return JSONResponse({"detail": "订单已支付", "code": "already_paid",
                                 "order": result.get("order")}, status_code=409)
        return JSONResponse(result)

    @router.post("/api/billing/orders/{order_id}/cancel")
    async def cancel_order_endpoint(order_id: str, request: Request) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        result = cancel_order(db, user_id=user_id, order_id=order_id)
        if result["status"] == "not_found":
            return JSONResponse({"detail": "订单不存在"}, status_code=404)
        if result["status"] != "closed":
            return JSONResponse({"detail": result.get("detail", "不可关闭")}, status_code=409)
        return JSONResponse(result)

    @router.get("/api/billing/payments/{transaction_id}")
    async def get_payment(transaction_id: str, request: Request) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"detail": "暂未开通"}, status_code=409)
        try:
            rows = db.query(
                "SELECT t.transaction_id, t.order_id, t.channel, t.amount_cents, t.status, "
                "t.created_at, t.updated_at, o.status, o.fulfilled_at, o.buyer_user_id "
                "FROM payment_transaction t JOIN commerce_order o ON o.order_id = t.order_id "
                "WHERE t.transaction_id = ?",
                (transaction_id,),
            )
            if not rows or str(rows[0][9]) != user_id:
                return JSONResponse({"detail": "支付交易不存在"}, status_code=404)
            return JSONResponse({
                "transaction_id": str(rows[0][0]), "order_id": str(rows[0][1]),
                "channel": str(rows[0][2]), "amount_cents": int(rows[0][3]),
                "payment_status": str(rows[0][4]), "order_status": str(rows[0][7]),
                "fulfilled_at": str(rows[0][8] or ""), "created_at": str(rows[0][5]),
                "updated_at": str(rows[0][6]),
                "credit_arrival": "fulfilled" if str(rows[0][7]) == "fulfilled" else "not_yet",
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/payments/callback/{channel}")
    async def payment_callback(channel: str, request: Request) -> JSONResponse:
        """匿名回调：验签 + 幂等 + 金额/商户校验；不信任回调中的用户字段。"""
        if channel not in CHANNELS:
            return JSONResponse({"detail": "未知支付渠道", "code": "channel_unavailable"}, status_code=404)
        if billing.billing_mode() == "off":
            # 计费关闭模式不写回调日志、不改订单/钱包、不伪造到账
            return JSONResponse({"detail": "暂未开通", "code": "billing_off"}, status_code=409)
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "回调报文无效", "code": "invalid_payload"}, status_code=400)
        if not isinstance(payload, dict):
            return JSONResponse({"detail": "回调报文无效", "code": "invalid_payload"}, status_code=400)
        db = billing._db()
        try:
            if channel == "mock":
                body, status_code = handle_mock_callback(db, payload)
            else:
                # 真实渠道（微信/支付宝）资质未就绪：不验签伪造成功
                body, status_code = ({"detail": "支付渠道暂未开通", "code": "channel_unavailable"}, 409)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()
        return JSONResponse(body, status_code=status_code)

    # ============================================== 消费端：退款
    @router.post("/api/billing/refunds")
    async def create_refund_endpoint(body: RefundIn, request: Request) -> JSONResponse:
        try:
            db, tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"detail": "暂未开通", "code": "billing_off"}, status_code=409)
        result = billing_refund.create_refund(
            db, user_id=user_id, order_id=body.order_id, amount_cents=body.amount_cents,
            reason=body.reason, tenant_id=tenant,
            idempotency_key=str(request.headers.get("idempotency-key", "") or ""),
        )
        status = result["status"]
        if status == "not_found":
            return JSONResponse({"detail": result.get("detail", "订单不存在")}, status_code=404)
        if status == "duplicate":
            return JSONResponse({"status": "duplicate", "refund": result["refund"]},
                                status_code=200)
        if status == "created":
            return JSONResponse(result, status_code=201)
        payload: dict[str, Any] = {"detail": result.get("detail", "不可退款"), "code": status}
        if "max_refundable_cents" in result:
            payload["max_refundable_cents"] = result["max_refundable_cents"]
        if "preview" in result:
            payload["preview"] = result["preview"]
        return JSONResponse(payload, status_code=409)

    @router.get("/api/billing/refunds")
    async def list_refunds(request: Request, status: str = "", page: int = 1,
                           page_size: int = 20) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"enabled": False, "items": [], "total": 0})
        pg, size = _page((page, page_size))
        try:
            where = "user_id = ?"
            params: list[Any] = [user_id]
            if status:
                where += " AND status = ?"
                params.append(status)
            rows = db.query(
                f"SELECT {_REFUND_COLUMNS} FROM refund_order WHERE {where} "
                f"ORDER BY created_at DESC, refund_id DESC LIMIT ? OFFSET ?",
                (*params, size, (pg - 1) * size),
            )
            total = db.query(f"SELECT COUNT(*) FROM refund_order WHERE {where}", tuple(params))
            return JSONResponse({
                "enabled": True, "items": [_refund_dict(r) for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/refunds/{refund_id}")
    async def get_refund(refund_id: str, request: Request) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"detail": "暂未开通"}, status_code=409)
        try:
            rows = db.query(
                f"SELECT {_REFUND_COLUMNS} FROM refund_order WHERE refund_id = ? AND user_id = ?",
                (refund_id, user_id),
            )
            if not rows:
                return JSONResponse({"detail": "退款单不存在"}, status_code=404)
            refund = _refund_dict(rows[0])
            return JSONResponse({
                "refund": refund,
                "events": billing_refund.refund_events(db, refund_id),
                "can_cancel": refund["status"] in ("pending_review", "approved", "failed")
                and not billing_refund._is_channel_accepted(refund),
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/refunds/{refund_id}/cancel")
    async def cancel_refund_endpoint(refund_id: str, request: Request,
                                     body: RefundCancelIn | None = None) -> JSONResponse:
        try:
            db, tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"detail": "暂未开通", "code": "billing_off"}, status_code=409)
        result = billing_refund.cancel_refund(
            db, refund_id, actor=f"consumer:{user_id}", user_id=user_id,
            reason=(body.reason if body else "") or "用户取消退款申请", tenant_id=tenant,
        )
        if result["status"] == "not_found":
            return JSONResponse({"detail": "退款单不存在"}, status_code=404)
        if result["status"] in ("not_cancellable", "refund_already_accepted", "conflict"):
            return JSONResponse({"detail": result.get("detail", "不可取消"), "code": result["status"]},
                                status_code=409)
        return JSONResponse(result)

    # ============================================== 消费端：会员/签到
    @router.get("/api/billing/member")
    async def get_member(request: Request) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"enabled": False, "billing_mode": "off", "detail": "暂未开通"})
        try:
            status = member_status(db, user_id)
            packages = db.query(
                f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE status = 'on_sale' "
                f"AND type = 'member' ORDER BY sort_order, created_at",
            )
            return JSONResponse({
                "enabled": True, "auto_renew": False, **status,
                "packages": [_package_dict(r) for r in packages],
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/checkin")
    async def checkin_status(request: Request) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"enabled": False, "detail": "暂未开通"})
        try:
            now = _now_dt()
            day = now.date().isoformat()
            member = member_status(db, user_id)["is_member"]
            key = "checkin_member_grant_micro" if member else "checkin_grant_micro"
            reward = billing._rule_int(db, key, 0)
            rows = db.query(
                "SELECT checkin_date, reward_micro, is_member FROM user_checkin "
                "WHERE user_id = ? AND checkin_date = ?",
                (user_id, day),
            )
            configured = reward > 0
            return JSONResponse({
                "enabled": configured, "checkin_date": day,
                "checked_in": bool(rows), "reward_micro": int(rows[0][1]) if rows else reward,
                "is_member": bool(rows[0][2]) if rows else member,
                "detail": "" if configured else "签到暂未开通",
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/checkin")
    async def post_checkin(request: Request) -> JSONResponse:
        try:
            db, tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        result = checkin(db, user_id=user_id, tenant_id=tenant)
        if result["status"] == "unavailable":
            return JSONResponse({"detail": result.get("detail", "暂未开通"),
                                 "code": "checkin_unavailable"}, status_code=409)
        if result["status"] == "frozen":
            return JSONResponse({"detail": result.get("detail", "账户冻结"), "code": "account_frozen"},
                                status_code=409)
        return JSONResponse(result)

    @router.get("/api/billing/checkins")
    async def list_checkins(request: Request, page: int = 1, page_size: int = 20) -> JSONResponse:
        try:
            db, _tenant, user_id = billing._authed(request)
        except Exception:  # noqa: BLE001
            return JSONResponse({"detail": "缺少登录身份"}, status_code=401)
        if billing.billing_mode() == "off":
            return JSONResponse({"enabled": False, "items": [], "total": 0})
        pg, size = _page((page, page_size))
        try:
            rows = db.query(
                "SELECT checkin_id, checkin_date, reward_micro, is_member, created_at "
                "FROM user_checkin WHERE user_id = ? ORDER BY checkin_date DESC LIMIT ? OFFSET ?",
                (user_id, size, (pg - 1) * size),
            )
            total = db.query("SELECT COUNT(*) FROM user_checkin WHERE user_id = ?", (user_id,))
            return JSONResponse({
                "enabled": True,
                "items": [{
                    "checkin_id": str(r[0]), "checkin_date": str(r[1]),
                    "reward_micro": int(r[2]), "is_member": bool(r[3]), "created_at": str(r[4]),
                } for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ============================================== 运营端：套餐
    @router.get("/api/billing/ops/packages")
    async def ops_packages(request: Request, status: str = "", code: str = "",
                           page: int = 1, page_size: int = 50) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        pg, size = _page((page, page_size))
        try:
            where = ["1=1"]
            params: list[Any] = []
            if status:
                where.append("status = ?")
                params.append(status)
            if code:
                where.append("code = ?")
                params.append(code)
            clause = " AND ".join(where)
            rows = db.query(
                f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE {clause} "
                f"ORDER BY code, version DESC LIMIT ? OFFSET ?",
                (*params, size, (pg - 1) * size),
            )
            total = db.query(f"SELECT COUNT(*) FROM billing_package WHERE {clause}", tuple(params))
            return JSONResponse({
                "items": [_package_dict(r) for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/packages")
    async def ops_package_create(body: PackageIn, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.product.manage")
        if error is not None:
            return error
        assert session is not None
        code = body.code.strip().lower()
        if not all(c.isalnum() or c in "_-" for c in code):
            return JSONResponse({"detail": "code 仅支持字母数字_-"}, status_code=400)
        try:
            fields = _parse_package_fields({
                "name": body.name, "type": body.type, "description": body.description,
                "price_cents": body.price_cents, "currency": body.currency,
                "credits_micro": body.credits_micro, "validity_days": body.validity_days,
                "member_days": body.member_days, "purchase_limit": body.purchase_limit,
                "purchase_limit_window_days": body.purchase_limit_window_days,
                "benefits": body.benefits, "applicable_clients": body.applicable_clients,
                "sort_order": body.sort_order,
            })
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        package_id = f"pkg-{_uid()}"
        version = _next_package_version(db, code)
        now = _iso()
        try:
            db.execute(
                "INSERT INTO billing_package (package_id, code, version, name, type, description, "
                "price_cents, currency, credits_micro, validity_days, member_days, purchase_limit, "
                "purchase_limit_window_days, benefits_json, applicable_clients_json, sort_order, "
                "status, created_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'draft',?,?,?)",
                (package_id, code, version, fields.get("name", body.name), fields.get("type", "member"),
                 fields.get("description", ""), fields.get("price_cents", 0),
                 fields.get("currency", "CNY"), fields.get("credits_micro", 0),
                 fields.get("validity_days", 0), fields.get("member_days", 0),
                 fields.get("purchase_limit", 0), fields.get("purchase_limit_window_days", 0),
                 fields.get("benefits_json", "{}"),
                 fields.get("applicable_clients_json", '["web","miniapp"]'),
                 fields.get("sort_order", 0), session["account"]["username"], now, now),
            )
            _ops_audit(db, request, session, action="billing.package.create",
                       target_type="billing_package", target_id=package_id, reason=reason,
                       after={"code": code, "version": version})
            row = db.query(f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE package_id = ?", (package_id,))
            return JSONResponse({"package": _package_dict(row[0])}, status_code=201)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/packages/{package_id}")
    async def ops_package_detail(package_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            rows = db.query(f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE package_id = ?",
                            (package_id,))
            if not rows:
                return JSONResponse({"detail": "套餐不存在"}, status_code=404)
            return JSONResponse({"package": _package_dict(rows[0])})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.patch("/api/billing/ops/packages/{package_id}")
    async def ops_package_patch(package_id: str, body: PackagePatchIn, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.product.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query(f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE package_id = ?",
                            (package_id,))
            if not rows:
                return JSONResponse({"detail": "套餐不存在"}, status_code=404)
            current = _package_dict(rows[0])
            if current["status"] != "draft":
                return JSONResponse({"detail": "仅草稿版本可编辑；改价请复制新版本", "code": "package_not_draft"},
                                    status_code=409)
            payload = {k: v for k, v in body.model_dump().items() if v is not None}
            try:
                fields = _parse_package_fields(payload)
            except ValueError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=400)
            if not fields:
                return JSONResponse({"detail": "无可更新字段"}, status_code=400)
            sets = ", ".join(f"{key} = ?" for key in fields)
            db.execute(
                f"UPDATE billing_package SET {sets}, updated_at = ? WHERE package_id = ?",
                (*fields.values(), _iso(), package_id),
            )
            _ops_audit(db, request, session, action="billing.package.update",
                       target_type="billing_package", target_id=package_id, reason=reason,
                       before={k: current.get(k) for k in fields if k != "benefits_json"},
                       after=payload)
            row = db.query(f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE package_id = ?", (package_id,))
            return JSONResponse({"package": _package_dict(row[0])})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/packages/{package_id}/publish")
    async def ops_package_publish(package_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.product.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query(f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE package_id = ?",
                            (package_id,))
            if not rows:
                return JSONResponse({"detail": "套餐不存在"}, status_code=404)
            pkg = _package_dict(rows[0])
            if pkg["price_cents"] <= 0 and pkg["type"] == "member":
                return JSONResponse({"detail": "上架前需配置有效售价"}, status_code=409)
            now = _iso()
            with db.transaction():
                db.execute(
                    "UPDATE billing_package SET status = 'off_sale', updated_at = ? "
                    "WHERE code = ? AND status = 'on_sale' AND package_id <> ?",
                    (now, pkg["code"], package_id),
                )
                db.execute(
                    "UPDATE billing_package SET status = 'on_sale', updated_at = ? WHERE package_id = ?",
                    (now, package_id),
                )
            _ops_audit(db, request, session, action="billing.package.publish",
                       target_type="billing_package", target_id=package_id, reason=reason,
                       before={"status": pkg["status"]}, after={"status": "on_sale"})
            return JSONResponse({"package_id": package_id, "status": "on_sale"})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/packages/{package_id}/unpublish")
    async def ops_package_unpublish(package_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.product.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query("SELECT status FROM billing_package WHERE package_id = ?", (package_id,))
            if not rows:
                return JSONResponse({"detail": "套餐不存在"}, status_code=404)
            db.execute(
                "UPDATE billing_package SET status = 'off_sale', updated_at = ? WHERE package_id = ?",
                (_iso(), package_id),
            )
            _ops_audit(db, request, session, action="billing.package.unpublish",
                       target_type="billing_package", target_id=package_id, reason=reason,
                       before={"status": str(rows[0][0])}, after={"status": "off_sale"})
            return JSONResponse({"package_id": package_id, "status": "off_sale"})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/packages/{package_id}/new-version")
    async def ops_package_new_version(package_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.product.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query(f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE package_id = ?",
                            (package_id,))
            if not rows:
                return JSONResponse({"detail": "套餐不存在"}, status_code=404)
            pkg = _package_dict(rows[0])
            new_id = f"pkg-{_uid()}"
            version = _next_package_version(db, pkg["code"])
            now = _iso()
            db.execute(
                "INSERT INTO billing_package (package_id, code, version, name, type, description, "
                "price_cents, currency, credits_micro, validity_days, member_days, purchase_limit, "
                "purchase_limit_window_days, benefits_json, applicable_clients_json, sort_order, "
                "status, created_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'draft',?,?,?)",
                (new_id, pkg["code"], version, pkg["name"], pkg["type"], pkg["description"],
                 pkg["price_cents"], pkg["currency"], pkg["credits_micro"], pkg["validity_days"],
                 pkg["member_days"], pkg["purchase_limit"], pkg["purchase_limit_window_days"],
                 json.dumps(pkg["benefits"], ensure_ascii=False),
                 json.dumps(pkg["applicable_clients"], ensure_ascii=False),
                 pkg["sort_order"], session["account"]["username"], now, now),
            )
            _ops_audit(db, request, session, action="billing.package.new_version",
                       target_type="billing_package", target_id=new_id, reason=reason,
                       before={"source_package_id": package_id, "version": pkg["version"]},
                       after={"version": version})
            row = db.query(f"SELECT {_PACKAGE_COLUMNS} FROM billing_package WHERE package_id = ?", (new_id,))
            return JSONResponse({"package": _package_dict(row[0])}, status_code=201)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ============================================== 运营端：支付渠道
    @router.get("/api/billing/ops/payment-channels")
    async def ops_channels(request: Request) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            rows = db.query(
                "SELECT channel, name, enabled, available, merchant_scope, schema_json, "
                "config_cipher, change_log_json, updated_by, updated_at FROM billing_payment_channel "
                "ORDER BY channel",
            )
            return JSONResponse({"channels": [{
                "channel": str(r[0]), "name": str(r[1]),
                "enabled": bool(r[2]), "available": channel_available(db, str(r[0])),
                "merchant_scope": str(r[4]), "schema": _json(r[5], {}),
                "config_configured": bool(str(r[6] or "")),
                "change_log": _json(r[7], [])[-20:],
                "updated_by": str(r[8]), "updated_at": str(r[9]),
                "note": "真实渠道资质未就绪，暂不可用" if str(r[0]) in REAL_CHANNELS else
                        "测试替身仅非生产验证使用",
            } for r in rows]})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.put("/api/billing/ops/payment-channels/{channel}")
    async def ops_channel_put(channel: str, body: ChannelPutIn, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.payment.manage")
        if error is not None:
            return error
        assert session is not None
        if channel not in CHANNELS:
            return JSONResponse({"detail": "未知支付渠道"}, status_code=400)
        row = _channel_row(db, channel)
        if row is None:
            return JSONResponse({"detail": "渠道不存在"}, status_code=404)
        if body.enabled is True and not channel_available_allowed(channel):
            return JSONResponse({"detail": "渠道资质未就绪或测试替身未开启，不可启用",
                                 "code": "channel_unavailable"}, status_code=409)
        changes: list[dict[str, Any]] = []
        if body.config is not None:
            schema = _json(row[5], {})
            allowed_fields = [str(f) for f in (schema.get("fields") or [])]
            unknown = [k for k in body.config if allowed_fields and k not in allowed_fields]
            if unknown:
                return JSONResponse({"detail": f"未知渠道配置字段：{', '.join(unknown)}"},
                                    status_code=400)
            sealed = _cipher().seal({k: str(v) for k, v in body.config.items()})
            db.execute(
                "UPDATE billing_payment_channel SET config_cipher = ?, updated_by = ?, updated_at = ? "
                "WHERE channel = ?",
                (sealed, session["account"]["username"], _iso(), channel),
            )
            changes.append({"config_updated": True, "fields": sorted(body.config.keys())})
        if body.enabled is not None:
            db.execute(
                "UPDATE billing_payment_channel SET enabled = ?, available = ?, updated_by = ?, "
                "updated_at = ? WHERE channel = ?",
                (1 if body.enabled else 0,
                 1 if (body.enabled and channel == "mock" and _mock_enabled()) else 0,
                 session["account"]["username"], _iso(), channel),
            )
            changes.append({"enabled": body.enabled})
        log = _json(row[7], [])
        if not isinstance(log, list):
            log = []
        log.append({"at": _iso(), "by": session["account"]["username"],
                    "reason": reason, "change_note": str(body.change_note or "")[:200],
                    "changes": changes})
        db.execute(
            "UPDATE billing_payment_channel SET change_log_json = ?, updated_at = ? WHERE channel = ?",
            (json.dumps(log[-50:], ensure_ascii=False), _iso(), channel),
        )
        _ops_audit(db, request, session, action="billing.channel.update",
                   target_type="billing_payment_channel", target_id=channel, reason=reason,
                   before={"enabled": bool(row[2]), "config_configured": bool(str(row[6] or ""))},
                   after={"changes": changes})
        return JSONResponse({"channel": channel, "enabled": bool(body.enabled) if body.enabled is not None else bool(row[2]),
                             "available": channel_available(db, channel),
                             "config_configured": bool(str(row[6] or "")) or body.config is not None})

    @router.post("/api/billing/ops/payment-channels/{channel}/enable")
    async def ops_channel_enable(channel: str, request: Request) -> JSONResponse:
        return await _channel_toggle(channel, request, True)

    @router.post("/api/billing/ops/payment-channels/{channel}/disable")
    async def ops_channel_disable(channel: str, request: Request) -> JSONResponse:
        return await _channel_toggle(channel, request, False)

    @router.post("/api/billing/ops/payment-channels/{channel}/test")
    async def ops_channel_test(channel: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, error = billing._ops_guard(db, request, "billing.payment.manage")
        if error is not None:
            return error
        assert session is not None
        if channel not in CHANNELS:
            return JSONResponse({"detail": "未知支付渠道"}, status_code=400)
        row = _channel_row(db, channel)
        if row is None:
            return JSONResponse({"detail": "渠道不存在"}, status_code=404)
        if channel == "mock":
            ok = channel_available(db, "mock")
            detail = "测试替身可用（仅非生产验证）" if ok else "测试替身未开启（CQ_BILLING_MOCK_ENABLED=1 且已启用）"
        else:
            ok = channel_available(db, channel)
            detail = "渠道可用" if ok else "支付渠道未开通资质，暂不可测试"
        _ops_audit(db, request, session, action="billing.channel.test",
                   target_type="billing_payment_channel", target_id=channel,
                   reason="渠道测试", after={"ok": ok})
        return JSONResponse({"channel": channel, "ok": ok, "available": ok, "detail": detail})

    # ============================================== 运营端：订单/支付
    @router.get("/api/billing/ops/orders")
    async def ops_orders(request: Request, user_id: str = "", status: str = "", channel: str = "",
                         order_id: str = "", page: int = 1, page_size: int = 20) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        pg, size = _page((page, page_size))
        try:
            where = ["1=1"]
            params: list[Any] = []
            if user_id:
                where.append("buyer_user_id = ?")
                params.append(user_id)
            if status:
                where.append("status = ?")
                params.append(status)
            if channel:
                where.append("channel = ?")
                params.append(channel)
            if order_id:
                where.append("(order_id = ? OR out_trade_no = ?)")
                params += [order_id, order_id]
            clause = " AND ".join(where)
            rows = db.query(
                f"SELECT {_ORDER_COLUMNS} FROM commerce_order WHERE {clause} "
                f"ORDER BY created_at DESC, order_id DESC LIMIT ? OFFSET ?",
                (*params, size, (pg - 1) * size),
            )
            total = db.query(f"SELECT COUNT(*) FROM commerce_order WHERE {clause}", tuple(params))
            return JSONResponse({
                "items": [{
                    **_order_dict(r), "masked_user_id": billing._mask(str(r[2])),
                } for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/orders/{order_id}")
    async def ops_order_detail(order_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query(f"SELECT {_ORDER_COLUMNS} FROM commerce_order WHERE order_id = ?", (order_id,))
            if not rows:
                return JSONResponse({"detail": "订单不存在"}, status_code=404)
            payments = db.query(
                "SELECT transaction_id, channel, channel_trade_no, amount_cents, status, "
                "created_at, updated_at FROM payment_transaction WHERE order_id = ? ORDER BY created_at DESC",
                (order_id,),
            )
            refunds = db.query(
                f"SELECT {_REFUND_COLUMNS} FROM refund_order WHERE order_id = ? ORDER BY created_at DESC",
                (order_id,),
            )
            outbox = db.query(
                "SELECT status, attempts, last_error, updated_at FROM billing_outbox "
                "WHERE event_type = ? AND biz_key = ?",
                (FULFILL_EVENT, order_id),
            )
            _ops_audit(db, request, session, action="billing.order.view",
                       target_type="commerce_order", target_id=order_id, reason="查看订单")
            return JSONResponse({
                "order": {**_order_dict(rows[0]), "masked_user_id": billing._mask(str(rows[0][2]))},
                "payments": [{
                    "transaction_id": str(r[0]), "channel": str(r[1]),
                    "channel_trade_no": str(r[2]), "amount_cents": int(r[3]),
                    "status": str(r[4]), "created_at": str(r[5]), "updated_at": str(r[6]),
                } for r in payments],
                "refunds": [_refund_dict(r) for r in refunds],
                "fulfillment": None if not outbox else {
                    "status": str(outbox[0][0]), "attempts": int(outbox[0][1]),
                    "last_error": str(outbox[0][2]), "updated_at": str(outbox[0][3]),
                },
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/orders/{order_id}/replay-fulfillment")
    async def ops_order_replay(order_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.payment.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            result = fulfill_order(db, order_id)
            if result.get("status") not in ("fulfilled", "already_fulfilled"):
                return JSONResponse({"detail": "订单未支付或不存在，不可重放履约",
                                     "code": "order_not_paid"}, status_code=409)
            _ops_audit(db, request, session, action="billing.order.replay_fulfillment",
                       target_type="commerce_order", target_id=order_id, reason=reason,
                       after={"result": result.get("status")})
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/orders/{order_id}/close")
    async def ops_order_close(order_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.payment.manage")
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order_id,))
            if not rows:
                return JSONResponse({"detail": "订单不存在"}, status_code=404)
            if str(rows[0][0]) not in ("created", "pending_payment"):
                return JSONResponse({"detail": "仅未支付订单可关闭", "code": "order_not_closable"},
                                    status_code=409)
            now = _iso()
            with db.transaction():
                db.execute(
                    "UPDATE payment_transaction SET status = 'closed', updated_at = ? "
                    "WHERE order_id = ? AND status IN ('created','pending')", (now, order_id),
                )
                db.execute(
                    "UPDATE commerce_order SET status = 'closed', closed_at = ?, updated_at = ? "
                    "WHERE order_id = ? AND status IN ('created','pending_payment')", (now, now, order_id),
                )
            _ops_audit(db, request, session, action="billing.order.close",
                       target_type="commerce_order", target_id=order_id, reason=reason,
                       before={"status": str(rows[0][0])}, after={"status": "closed"})
            return JSONResponse({"order_id": order_id, "status": "closed"})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/orders/{order_id}/query-channel")
    async def ops_order_query_channel(order_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.payment.manage")
        if error is not None:
            return error
        try:
            rows = db.query("SELECT status, channel FROM commerce_order WHERE order_id = ?", (order_id,))
            if not rows:
                return JSONResponse({"detail": "订单不存在"}, status_code=404)
            tx = db.query(
                "SELECT transaction_id, status FROM payment_transaction WHERE order_id = ? "
                "ORDER BY created_at DESC LIMIT 1", (order_id,),
            )
            channel = str(rows[0][1])
            return JSONResponse({
                "order_id": order_id, "order_status": str(rows[0][0]),
                "channel": channel, "channel_query_supported": False,
                "transaction": None if not tx else {"transaction_id": str(tx[0][0]), "status": str(tx[0][1])},
                "detail": "当前渠道未开通查单能力，以上为本地记录状态" if channel in REAL_CHANNELS
                          else "测试替身不支持渠道查单，以本地回调记录为准",
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/payments/{transaction_id}")
    async def ops_payment_detail(transaction_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            rows = db.query(
                "SELECT t.transaction_id, t.order_id, t.channel, t.channel_trade_no, t.amount_cents, "
                "t.status, t.created_at, t.updated_at, o.out_trade_no, o.amount_cents, o.status "
                "FROM payment_transaction t JOIN commerce_order o ON o.order_id = t.order_id "
                "WHERE t.transaction_id = ?", (transaction_id,),
            )
            if not rows:
                return JSONResponse({"detail": "支付交易不存在"}, status_code=404)
            callbacks = db.query(
                "SELECT callback_id, verify_result, processed, created_at FROM payment_callback_log "
                "WHERE order_id = ? ORDER BY created_at DESC LIMIT 20", (str(rows[0][1]),),
            )
            return JSONResponse({
                "transaction": {
                    "transaction_id": str(rows[0][0]), "order_id": str(rows[0][1]),
                    "channel": str(rows[0][2]), "channel_trade_no": str(rows[0][3]),
                    "amount_cents": int(rows[0][4]), "status": str(rows[0][5]),
                    "created_at": str(rows[0][6]), "updated_at": str(rows[0][7]),
                    "order_out_trade_no": str(rows[0][8]), "order_amount_cents": int(rows[0][9]),
                    "order_status": str(rows[0][10]),
                },
                "callbacks": [{
                    "callback_id": str(r[0]), "verify_result": str(r[1]),
                    "processed": bool(r[2]), "created_at": str(r[3]),
                } for r in callbacks],
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ============================================== 运营端：退款
    @router.get("/api/billing/ops/refunds")
    async def ops_refunds(request: Request, status: str = "", review_status: str = "",
                          payment_refund_status: str = "", credit_reclaim_status: str = "",
                          origin: str = "", user_id: str = "", order_id: str = "",
                          page: int = 1, page_size: int = 20) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        pg, size = _page((page, page_size))
        try:
            billing_refund.expire_refund_applications(db, tenant_id=db.tenant_id, limit=50)
            where = ["1=1"]
            params: list[Any] = []
            for column, value in (
                ("status", status), ("review_status", review_status),
                ("payment_refund_status", payment_refund_status),
                ("credit_reclaim_status", credit_reclaim_status),
                ("origin", origin), ("user_id", user_id), ("order_id", order_id),
            ):
                if value:
                    where.append(f"{column} = ?")
                    params.append(value)
            clause = " AND ".join(where)
            rows = db.query(
                f"SELECT {_REFUND_COLUMNS} FROM refund_order WHERE {clause} "
                f"ORDER BY created_at DESC, refund_id DESC LIMIT ? OFFSET ?",
                (*params, size, (pg - 1) * size),
            )
            total = db.query(f"SELECT COUNT(*) FROM refund_order WHERE {clause}", tuple(params))
            return JSONResponse({
                "items": [_refund_client_payload(_refund_dict(r), ops=True) for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/refunds/preview")
    async def ops_refund_preview(request: Request, order_id: str = "") -> JSONResponse:
        db = billing._db()
        _session, error = _refund_guard(db, request, REFUND_ACTION_EXECUTE)
        if error is not None:
            return error
        if not order_id.strip():
            return JSONResponse({"detail": "需提供 order_id"}, status_code=400)
        try:
            result = billing_refund.refund_preview(db, order_id.strip())
            if result["status"] == "not_found":
                return JSONResponse({"detail": "订单不存在"}, status_code=404)
            if result.get("order"):
                result["order"]["user_id"] = billing._mask(str(result["order"].get("user_id") or ""))
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/refunds")
    async def ops_refund_initiate(body: DirectRefundIn, request: Request) -> JSONResponse:
        """运营直接发起退款（执行权限；原因 + 二次确认摘要；创建冻结与执行共用核心逻辑）。"""
        db = billing._db()
        session, reason, idem, error = _refund_write_guard(db, request, REFUND_ACTION_EXECUTE)
        if error is not None:
            return error
        assert session is not None
        try:
            preview = billing_refund.refund_preview(db, body.order_id)
            if preview["status"] == "not_found":
                return JSONResponse({"detail": "订单不存在"}, status_code=404)
            if preview["digest"] != body.preview_digest:
                return JSONResponse({
                    "detail": "预览数据与当前最新数据不一致，请重新核对后二次确认",
                    "code": "preview_changed", "preview": preview,
                }, status_code=409)
            created = billing_refund.create_refund(
                db, user_id="", order_id=body.order_id, amount_cents=None, reason=body.reason,
                idempotency_key=idem, tenant_id=db.tenant_id, origin="ops",
                actor=session["account"]["username"], account_id=session["account"]["account_id"],
                expected_digest=body.preview_digest,
            )
            if created["status"] == "duplicate":
                return JSONResponse({"status": "duplicate", "refund": created["refund"]}, status_code=200)
            if created["status"] != "created":
                return JSONResponse({"detail": created.get("detail", "发起退款失败"),
                                     "code": created["status"],
                                     **({"preview": created["preview"]} if "preview" in created else {}),
                                     **({"max_refundable_cents": created["max_refundable_cents"]}
                                        if "max_refundable_cents" in created else {})},
                                    status_code=409)
            refund = created["refund"]
            result = billing_refund.run_refund_cycle(
                db, refund["refund_id"], actor=session["account"]["username"],
                account_id=session["account"]["account_id"], reason=reason,
                tenant_id=db.tenant_id, trigger="execute",
            )
            _ops_audit(db, request, session, action="billing.refund.initiate",
                       target_type="refund_order", target_id=refund["refund_id"], reason=reason,
                       before={"preview": preview},
                       after={"status": result.get("status"),
                              "payment_refund_status": result.get("payment_refund_status"),
                              "credit_reclaim_status": result.get("credit_reclaim_status")})
            return JSONResponse(result, status_code=201)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/refunds/{refund_id}")
    async def ops_refund_detail(refund_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            refund = billing_refund._load_refund(db, refund_id)
            if refund is None:
                return JSONResponse({"detail": "退款单不存在"}, status_code=404)
            tracking = billing_refund.refund_tracking(db, refund)
            return JSONResponse({
                "refund": _refund_client_payload(refund, ops=True),
                "tracking": tracking,
                "expires_at": refund["expires_at"],
                "application_ttl_days": billing_refund.REFUND_APPLICATION_TTL_DAYS,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/refunds/{refund_id}/events")
    async def ops_refund_events(refund_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            refund = billing_refund._load_refund(db, refund_id)
            if refund is None:
                return JSONResponse({"detail": "退款单不存在"}, status_code=404)
            return JSONResponse({"refund_id": refund_id,
                                 "events": billing_refund.refund_events(db, refund_id)})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    async def _refund_review_action(refund_id: str, request: Request, action: str) -> JSONResponse:
        db = billing._db()
        permission = (REFUND_ACTION_APPROVE if action in ("approve", "reject")
                      else REFUND_ACTION_EXECUTE if action in ("execute", "retry")
                      else REFUND_ACTION_APPROVE)
        session, reason, _idem, error = _refund_write_guard(db, request, permission)
        if error is not None:
            return error
        assert session is not None
        try:
            before = billing_refund._load_refund(db, refund_id)
            if before is None:
                return JSONResponse({"detail": "退款单不存在"}, status_code=404)
            if action == "approve":
                result = billing_refund.approve_refund(
                    db, refund_id, actor=session["account"]["username"],
                    account_id=session["account"]["account_id"], reason=reason,
                    tenant_id=db.tenant_id,
                )
            elif action == "reject":
                result = billing_refund.reject_refund(
                    db, refund_id, actor=session["account"]["username"],
                    account_id=session["account"]["account_id"], reason=reason,
                    tenant_id=db.tenant_id,
                )
            elif action == "execute":
                body = ExecuteRefundIn()
                try:
                    raw = await request.json()
                    if isinstance(raw, dict):
                        body = ExecuteRefundIn(**raw)
                except Exception:  # noqa: BLE001 - 无 body 时按默认空确认摘要执行
                    body = ExecuteRefundIn()
                result = billing_refund.execute_refund(
                    db, refund_id, actor=session["account"]["username"],
                    account_id=session["account"]["account_id"], reason=reason,
                    tenant_id=db.tenant_id, confirmed_digest=body.preview_digest,
                )
            elif action == "retry":
                result = billing_refund.retry_refund(
                    db, refund_id, actor=session["account"]["username"],
                    account_id=session["account"]["account_id"], reason=reason,
                    tenant_id=db.tenant_id,
                )
            elif action == "cancel":
                result = billing_refund.cancel_refund(
                    db, refund_id, actor=session["account"]["username"], reason=reason,
                    tenant_id=db.tenant_id,
                )
            else:
                return JSONResponse({"detail": "未知操作"}, status_code=400)
            status = result.get("status", "")
            if status == "not_found":
                return JSONResponse({"detail": "退款单不存在"}, status_code=404)
            if status == "reason_required":
                return JSONResponse({"detail": result.get("detail", "必须填写原因"),
                                     "code": status}, status_code=400)
            error_codes = {
                "not_pending", "not_executable", "not_retryable", "conflict",
                "preview_changed", "refund_changed", "refund_expired",
                "not_cancellable", "refund_already_accepted",
            }
            if status in error_codes:
                payload = {"detail": result.get("detail", "状态不允许"), "code": status}
                if "preview" in result:
                    payload["preview"] = result["preview"]
                return JSONResponse(payload, status_code=409)
            _ops_audit(db, request, session, action=f"billing.refund.{action}",
                       target_type="refund_order", target_id=refund_id, reason=reason,
                       before={"status": before["status"],
                               "review_status": before["review_status"],
                               "payment_refund_status": before["payment_refund_status"],
                               "credit_reclaim_status": before["credit_reclaim_status"]},
                       after={k: result.get(k) for k in (
                           "status", "payment_refund_status", "credit_reclaim_status",
                           "review_status", "axis", "detail")})
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/refunds/{refund_id}/approve")
    async def ops_refund_approve(refund_id: str, request: Request) -> JSONResponse:
        return await _refund_review_action(refund_id, request, "approve")

    @router.post("/api/billing/ops/refunds/{refund_id}/reject")
    async def ops_refund_reject(refund_id: str, request: Request) -> JSONResponse:
        return await _refund_review_action(refund_id, request, "reject")

    @router.post("/api/billing/ops/refunds/{refund_id}/execute")
    async def ops_refund_execute(refund_id: str, request: Request) -> JSONResponse:
        return await _refund_review_action(refund_id, request, "execute")

    @router.post("/api/billing/ops/refunds/{refund_id}/retry")
    async def ops_refund_retry(refund_id: str, request: Request) -> JSONResponse:
        return await _refund_review_action(refund_id, request, "retry")

    @router.post("/api/billing/ops/refunds/{refund_id}/cancel")
    async def ops_refund_cancel(refund_id: str, request: Request) -> JSONResponse:
        return await _refund_review_action(refund_id, request, "cancel")

    # ============================================== 运营端：死信任务
    @router.get("/api/billing/ops/dead-letters")
    async def ops_dead_letters(request: Request, source_type: str = "",
                               status: str = "dead_letter", page: int = 1,
                               page_size: int = 20) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            return JSONResponse(billing_refund.list_dead_letters(
                db, source_type=source_type, status=status, page=page, page_size=page_size,
            ))
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/dead-letters/{source_type}/{source_id}")
    async def ops_dead_letter_detail(source_type: str, source_id: str,
                                     request: Request) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            detail = billing_refund.dead_letter_detail(db, source_type, source_id)
            if detail is None:
                return JSONResponse({"detail": "任务不存在"}, status_code=404)
            if isinstance(detail.get("refund"), dict):
                detail["refund"] = _refund_client_payload(detail["refund"], ops=True)
            return JSONResponse({"task": detail})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/dead-letters/{source_type}/{source_id}/retry")
    async def ops_dead_letter_retry(source_type: str, source_id: str,
                                    request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = _refund_write_guard(db, request, REFUND_ACTION_DEADLETTER)
        if error is not None:
            return error
        assert session is not None
        try:
            result = billing_refund.retry_dead_letter(
                db, source_type, source_id, actor=session["account"]["username"], reason=reason,
            )
            if result["status"] == "not_found":
                return JSONResponse({"detail": "任务不存在"}, status_code=404)
            if result["status"] in ("not_dead_letter", "invalid_source_type"):
                return JSONResponse({"detail": result.get("detail", "状态不允许"),
                                     "code": result["status"]}, status_code=409)
            _ops_audit(db, request, session, action="billing.refund.dead_letter.retry",
                       target_type="billing_dead_letter", target_id=f"{source_type}:{source_id}",
                       reason=reason, before={"source_type": source_type},
                       after={"status": result.get("status")})
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/dead-letters/{source_type}/{source_id}/ack")
    async def ops_dead_letter_ack(source_type: str, source_id: str, body: DeadLetterAckIn,
                                  request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = _refund_write_guard(db, request, REFUND_ACTION_DEADLETTER)
        if error is not None:
            return error
        assert session is not None
        try:
            result = billing_refund.ack_dead_letter(
                db, source_type, source_id, actor=session["account"]["username"],
                reason=body.reason,
            )
            if result["status"] == "not_found":
                return JSONResponse({"detail": "任务不存在"}, status_code=404)
            if result["status"] in ("reason_required", "invalid_source_type"):
                return JSONResponse({"detail": result.get("detail", "参数无效"),
                                     "code": result["status"]}, status_code=400)
            _ops_audit(db, request, session, action="billing.refund.dead_letter.ack",
                       target_type="billing_dead_letter", target_id=f"{source_type}:{source_id}",
                       reason=reason, after={"status": result.get("status")})
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ============================================== 运营端：对账
    @router.get("/api/billing/ops/reconciliation")
    async def ops_reconciliation_list(request: Request, page: int = 1, page_size: int = 20) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        pg, size = _page((page, page_size))
        try:
            rows = db.query(
                "SELECT reconciliation_id, batch_no, status, source, imported_count, matched_count, "
                "diff_count, summary_json, created_by, created_at, closed_at FROM payment_reconciliation "
                "ORDER BY created_at DESC LIMIT ? OFFSET ?", (size, (pg - 1) * size),
            )
            total = db.query("SELECT COUNT(*) FROM payment_reconciliation")
            return JSONResponse({
                "items": [{
                    "reconciliation_id": str(r[0]), "batch_no": str(r[1]), "status": str(r[2]),
                    "source": str(r[3]), "imported_count": int(r[4]), "matched_count": int(r[5]),
                    "diff_count": int(r[6]), "summary": _json(r[7], {}),
                    "created_by": str(r[8]), "created_at": str(r[9]),
                    "closed_at": str(r[10] or ""),
                } for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/reconciliation")
    async def ops_reconciliation_create(body: ReconcileIn, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(
            db, request, "billing.reconciliation.manage",
        )
        if error is not None:
            return error
        assert session is not None
        batch_no = str(body.batch_no or "").strip() or f"REC{_now_dt().strftime('%Y%m%d%H%M%S')}-{_uid()[:6].upper()}"
        reconciliation_id = f"rec-{_uid()}"
        now = _iso()
        try:
            existing = db.query("SELECT reconciliation_id FROM payment_reconciliation WHERE batch_no = ?",
                                (batch_no,))
            if existing:
                return JSONResponse({"detail": "对账批次号已存在"}, status_code=409)
            db.execute(
                "INSERT INTO payment_reconciliation (reconciliation_id, batch_no, status, source, "
                "created_by, created_at) VALUES (?,?,'open','internal',?,?)",
                (reconciliation_id, batch_no, session["account"]["username"], now),
            )
            _ops_audit(db, request, session, action="billing.reconciliation.create",
                       target_type="payment_reconciliation", target_id=reconciliation_id,
                       reason=reason, after={"batch_no": batch_no})
            return JSONResponse({"reconciliation_id": reconciliation_id, "batch_no": batch_no,
                                 "status": "open"}, status_code=201)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/reconciliation/{reconciliation_id}")
    async def ops_reconciliation_detail(reconciliation_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        try:
            rows = db.query(
                "SELECT reconciliation_id, batch_no, status, source, imported_count, matched_count, "
                "diff_count, summary_json, created_by, created_at, closed_at FROM payment_reconciliation "
                "WHERE reconciliation_id = ?", (reconciliation_id,),
            )
            if not rows:
                return JSONResponse({"detail": "对账批次不存在"}, status_code=404)
            r = rows[0]
            return JSONResponse({"batch": {
                "reconciliation_id": str(r[0]), "batch_no": str(r[1]), "status": str(r[2]),
                "source": str(r[3]), "imported_count": int(r[4]), "matched_count": int(r[5]),
                "diff_count": int(r[6]), "summary": _json(r[7], {}),
                "created_by": str(r[8]), "created_at": str(r[9]), "closed_at": str(r[10] or ""),
            }})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/reconciliation/{reconciliation_id}/run")
    async def ops_reconciliation_run(reconciliation_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(
            db, request, "billing.reconciliation.manage",
        )
        if error is not None:
            return error
        assert session is not None
        try:
            result = run_reconciliation(db, reconciliation_id, actor=session["account"]["username"])
            if result["status"] == "not_found":
                return JSONResponse({"detail": "对账批次不存在"}, status_code=404)
            if result["status"] == "closed":
                return JSONResponse({"detail": "批次已关闭"}, status_code=409)
            _ops_audit(db, request, session, action="billing.reconciliation.run",
                       target_type="payment_reconciliation", target_id=reconciliation_id,
                       reason=reason, after=result)
            return JSONResponse(result)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/billing/ops/reconciliation/{reconciliation_id}/diffs")
    async def ops_reconciliation_diffs(reconciliation_id: str, request: Request,
                                       status: str = "", page: int = 1, page_size: int = 50) -> JSONResponse:
        db = billing._db()
        _session, error = billing._ops_guard(db, request, "billing.read")
        if error is not None:
            return error
        pg, size = _page((page, page_size))
        try:
            where = "reconciliation_id = ?"
            params: list[Any] = [reconciliation_id]
            if status:
                where += " AND status = ?"
                params.append(status)
            rows = db.query(
                "SELECT diff_id, order_id, payment_transaction_id, diff_type, expected_json, actual_json, "
                f"status, resolution, resolved_by, created_at, updated_at FROM payment_reconciliation_diff "
                f"WHERE {where} ORDER BY created_at LIMIT ? OFFSET ?",
                (*params, size, (pg - 1) * size),
            )
            total = db.query(f"SELECT COUNT(*) FROM payment_reconciliation_diff WHERE {where}",
                             tuple(params))
            return JSONResponse({
                "items": [{
                    "diff_id": str(r[0]), "order_id": str(r[1]),
                    "payment_transaction_id": str(r[2]), "diff_type": str(r[3]),
                    "expected": _json(r[4], {}), "actual": _json(r[5], {}),
                    "status": str(r[6]), "resolution": str(r[7]), "resolved_by": str(r[8]),
                    "created_at": str(r[9]), "updated_at": str(r[10]),
                } for r in rows],
                "total": int(total[0][0]) if total else 0, "page": pg, "page_size": size,
            })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/reconciliation/diffs/{diff_id}/resolve")
    async def ops_reconcile_diff_resolve(diff_id: str, body: DiffResolveIn, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, idem, error = billing._ops_write_guard(
            db, request, "billing.reconciliation.manage",
        )
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query(
                "SELECT diff_id, reconciliation_id, order_id, diff_type, status, expected_json, "
                "actual_json FROM payment_reconciliation_diff WHERE diff_id = ?", (diff_id,),
            )
            if not rows:
                return JSONResponse({"detail": "差异不存在"}, status_code=404)
            if str(rows[0][4]) != "open":
                return JSONResponse({"detail": "差异已处置"}, status_code=409)
            resolution = str(body.resolution or "mark_resolved")
            if resolution not in ("mark_resolved", "manual_adjust"):
                return JSONResponse({"detail": "resolution 仅支持 mark_resolved|manual_adjust"},
                                    status_code=400)
            adjust_result: dict[str, Any] | None = None
            if resolution == "manual_adjust":
                if body.adjust_type not in ("grant", "deduct") or body.amount_micro <= 0:
                    return JSONResponse({"detail": "人工调整需提供 adjust_type 与正整数 amount_micro"},
                                        status_code=400)
                order_rows = db.query("SELECT buyer_user_id FROM commerce_order WHERE order_id = ?",
                                      (str(rows[0][2]),))
                if not order_rows:
                    return JSONResponse({"detail": "差异无关联订单，无法人工调整"}, status_code=409)
                target_user = str(order_rows[0][0])
                if body.adjust_type == "deduct":
                    adjust_result = billing.deduct_credits(
                        db, user_id=target_user, amount_micro=body.amount_micro,
                        reason=str(body.note or reason), actor=session["account"]["username"],
                        idempotency_key=f"rec:{diff_id}", tenant_id=db.tenant_id,
                    )
                else:
                    adjust_result = billing.grant_credits(
                        db, user_id=target_user, amount_micro=body.amount_micro,
                        source="ADJUST_COMPENSATION", source_ref=f"rec:{diff_id}",
                        reason=str(body.note or reason), actor=session["account"]["username"],
                        idempotency_key=f"rec:{diff_id}", tenant_id=db.tenant_id,
                    )
                if adjust_result.get("status") in ("frozen", "invalid", "insufficient"):
                    return JSONResponse({"detail": adjust_result.get("detail", "人工调整被拒绝"),
                                         "code": adjust_result.get("status")}, status_code=409)
            now = _iso()
            db.execute(
                "UPDATE payment_reconciliation_diff SET status = 'resolved', resolution = ?, "
                "resolved_by = ?, updated_at = ? WHERE diff_id = ?",
                (json.dumps({"type": resolution, "note": str(body.note or "")[:300],
                             "adjust": adjust_result}, ensure_ascii=False),
                 session["account"]["username"], now, diff_id),
            )
            _ops_audit(db, request, session, action="billing.reconciliation.diff_resolve",
                       target_type="payment_reconciliation_diff", target_id=diff_id,
                       reason=reason, before={"status": "open"},
                       after={"resolution": resolution, "adjust": adjust_result})
            return JSONResponse({"diff_id": diff_id, "status": "resolved",
                                 "resolution": resolution, "adjust": adjust_result})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/reconciliation/{reconciliation_id}/close")
    async def ops_reconciliation_close(reconciliation_id: str, request: Request) -> JSONResponse:
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(
            db, request, "billing.reconciliation.manage",
        )
        if error is not None:
            return error
        assert session is not None
        try:
            rows = db.query("SELECT status FROM payment_reconciliation WHERE reconciliation_id = ?",
                            (reconciliation_id,))
            if not rows:
                return JSONResponse({"detail": "对账批次不存在"}, status_code=404)
            if str(rows[0][0]) == "closed":
                return JSONResponse({"reconciliation_id": reconciliation_id, "status": "closed"})
            open_diffs = db.query(
                "SELECT COUNT(*) FROM payment_reconciliation_diff WHERE reconciliation_id = ? AND status = 'open'",
                (reconciliation_id,),
            )
            if open_diffs and int(open_diffs[0][0]) > 0:
                return JSONResponse({"detail": "存在未处置差异，不可关闭", "code": "reconciliation_open_diffs",
                                     "open_diffs": int(open_diffs[0][0])}, status_code=409)
            db.execute(
                "UPDATE payment_reconciliation SET status = 'closed', closed_at = ? WHERE reconciliation_id = ?",
                (_iso(), reconciliation_id),
            )
            _ops_audit(db, request, session, action="billing.reconciliation.close",
                       target_type="payment_reconciliation", target_id=reconciliation_id,
                       reason=reason, before={"status": "open"}, after={"status": "closed"})
            return JSONResponse({"reconciliation_id": reconciliation_id, "status": "closed"})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/billing/ops/reconciliation/import")
    async def ops_reconciliation_import(request: Request,
                                       body: ReconciliationImportIn | None = None) -> JSONResponse:
        """外部账单导入（测试版）：JSON/CSV → 核对登记差异，不自动改账；写操作需原因+reauth+幂等+审计。"""
        db = billing._db()
        session, reason, _idem, error = billing._ops_write_guard(
            db, request, "billing.reconciliation.manage",
        )
        if error is not None:
            return error
        assert session is not None
        payload = body or ReconciliationImportIn()
        try:
            rows = _parse_import_rows(payload)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc), "code": "invalid_import"}, status_code=400)
        try:
            result = import_reconciliation_statement(
                db,
                reconciliation_id=payload.reconciliation_id.strip(),
                batch_no=payload.batch_no.strip(),
                source=(payload.source or "external").strip() or "external",
                rows=rows,
                note=payload.note,
                actor=session["account"]["username"],
                include_missing_local=bool(payload.include_missing_local),
            )
            if result["status"] == "not_found":
                return JSONResponse({"detail": "对账批次不存在"}, status_code=404)
            if result["status"] == "closed":
                return JSONResponse({"detail": "对账批次已关闭，不可导入",
                                     "code": "reconciliation_closed"}, status_code=409)
            if result["status"] == "duplicate_batch":
                return JSONResponse({"detail": "对账批次号已存在"}, status_code=409)
            _ops_audit(
                db, request, session, action="billing.reconciliation.import",
                target_type="payment_reconciliation", target_id=result["reconciliation_id"],
                reason=reason,
                after={"imported_count": result["imported_count"],
                       "matched_count": result["matched_count"],
                       "diff_count": result["diff_count"],
                       "source": payload.source, "format": payload.format},
            )
            return JSONResponse({
                **result,
                "note": "测试版外部对账单导入（格式待财务确认后调整）；差异只登记、不自动改账",
            }, status_code=201)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    return router


def channel_available_allowed(channel: str) -> bool:
    """启用渠道前的资质检查：真实渠道资质未就绪禁止启用；测试替身需显式开关。"""
    if channel == "mock":
        return _mock_enabled()
    return False


async def _channel_toggle(channel: str, request: Request, enabled: bool) -> JSONResponse:
    db = billing._db()
    session, reason, _idem, error = billing._ops_write_guard(db, request, "billing.payment.manage")
    if error is not None:
        return error
    assert session is not None
    if channel not in CHANNELS:
        return JSONResponse({"detail": "未知支付渠道"}, status_code=400)
    row = _channel_row(db, channel)
    if row is None:
        return JSONResponse({"detail": "渠道不存在"}, status_code=404)
    if enabled and not channel_available_allowed(channel):
        return JSONResponse({"detail": "渠道资质未就绪或测试替身未开启，不可启用",
                             "code": "channel_unavailable"}, status_code=409)
    db.execute(
        "UPDATE billing_payment_channel SET enabled = ?, available = ?, updated_by = ?, updated_at = ? "
        "WHERE channel = ?",
        (1 if enabled else 0,
         1 if (enabled and channel == "mock" and _mock_enabled()) else 0,
         session["account"]["username"], _iso(), channel),
    )
    _ops_audit(db, request, session, action="billing.channel.enable" if enabled else "billing.channel.disable",
               target_type="billing_payment_channel", target_id=channel, reason=reason,
               after={"enabled": enabled})
    return JSONResponse({"channel": channel, "enabled": enabled, "available": channel_available(db, channel)})
