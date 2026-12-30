"""知题计费退款闭环专项测试（migration 091）。

覆盖：后端退款金额计算（基础/赠送积分、FIFO、Decimal 舍入）、积分冻结/解冻/回收、
用户申请-审核-执行、运营直接发起（预览+二次确认）、渠道错误分类（可恢复/不可恢复/
结果不明）、结果查询、自动恢复与死信管理、7 天有效期、同订单唯一有效申请、并发/幂等、
预览与执行数据不一致、多套餐消费、权限拆分、通知与审计。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import background_jobs as jobs
from cangqing_product import billing, billing_commerce as commerce, billing_refund as refund
from cangqing_product.billing import create_billing_router
from cangqing_product.billing_commerce import create_billing_commerce_router
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/refund.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    monkeypatch.delenv("CQ_BILLING_MOCK_REFUND_MODE", raising=False)
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    database = Database()
    database.init()
    create_ops_account(
        database, username="opsadmin", password="OpsPass123",
        display_name="运营管理员", must_change_password=False,
    )
    yield database
    database.close()


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_ops_router())
    app.include_router(create_billing_router())
    app.include_router(create_billing_commerce_router())
    app.include_router(create_ops_center_router())
    return TestClient(app)


def _headers(phone: str = "13900000101", client: str = "web") -> dict[str, str]:
    return {"x-cq-user": phone, "x-cq-role": "member", "x-cq-tenant-id": "default",
            "x-cq-client": client}


def _seed_user(db, phone: str = "13900000101") -> str:
    now = datetime.now(timezone.utc).isoformat()
    user_id = f"u-{phone}"
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
        "VALUES (?,?,?, 'member', 'active', ?,?,?,?, '', ?, '', 'phone')",
        ("default", phone, "x", now, now, user_id, "测试用户", phone),
    )
    return user_id


def _seed_package(
    db, *, code: str = "pkg-credits", price_cents: int = 1000, credits_micro: int = 1000,
    gift_credits_micro: int = 0,
) -> str:
    package_id = f"pkg-{code}"
    now = datetime.now(timezone.utc).isoformat()
    benefits = json.dumps({"gift_credits_micro": gift_credits_micro}, ensure_ascii=False)
    db.execute(
        "INSERT INTO billing_package (package_id, code, version, name, type, description, "
        "price_cents, currency, credits_micro, validity_days, member_days, purchase_limit, "
        "purchase_limit_window_days, benefits_json, applicable_clients_json, sort_order, "
        "status, created_by, created_at, updated_at) "
        "VALUES (?,?,1,?, 'credits','',?, 'CNY', ?,0,0,0,0,?, '[\"web\",\"miniapp\"]',0, "
        "'on_sale','test',?,?)",
        (package_id, code, f"套餐-{code}", price_cents, credits_micro, benefits, now, now),
    )
    return package_id


def _ops_login(client: TestClient) -> None:
    resp = client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": "OpsPass123"})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str, reason: str = "退款专项测试", *,
           username: str = "opsadmin", password: str = "OpsPass123") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": password})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def _enable_mock(client: TestClient, idem: str = "ch-mock-1") -> None:
    resp = client.put("/api/billing/ops/payment-channels/mock",
                      json={"enabled": True, "change_note": "测试"},
                      headers=_write(client, idem, "开启测试替身"))
    assert resp.status_code == 200, resp.text


def _wallet(db, user_id: str) -> tuple[int, int]:
    rows = db.query("SELECT available_micro, frozen_micro FROM credit_wallet WHERE user_id = ?",
                    (user_id,))
    return (int(rows[0][0]), int(rows[0][1])) if rows else (0, 0)


def _recharge(client: TestClient, db, phone: str, package_id: str, *, idem: str = "ord-1") -> dict:
    headers = {**_headers(phone), "Idempotency-Key": idem}
    created = client.post("/api/billing/orders",
                          json={"package_id": package_id, "client_type": "web"},
                          headers=headers)
    assert created.status_code in (200, 201), created.text
    order = created.json()["order"]
    order_id = order["order_id"]
    paid = client.post(f"/api/billing/orders/{order_id}/pay",
                       json={"channel": "mock"}, headers=_headers(phone))
    assert paid.status_code == 200, paid.text
    pay = paid.json()
    trade_no = f"T-{order_id}"
    payload = {
        "out_trade_no": order["out_trade_no"], "amount_cents": order["amount_cents"],
        "trade_no": trade_no, "transaction_id": pay["transaction_id"],
        "sign": commerce.mock_sign(order["out_trade_no"], order["amount_cents"],
                                   trade_no, pay["transaction_id"]),
    }
    callback = client.post("/api/billing/payments/callback/mock", json=payload)
    assert callback.status_code == 200, callback.text
    return {"order": order, "order_id": order_id, "user_id": f"u-{phone}"}


def _apply(client: TestClient, order_id: str, *, phone: str = "13900000101",
           idem: str = "rf-1", reason: str = "测试退款", amount_cents: int | None = None):
    body: dict = {"order_id": order_id, "reason": reason}
    if amount_cents is not None:
        body["amount_cents"] = amount_cents
    return client.post("/api/billing/refunds", json=body,
                       headers={**_headers(phone), "Idempotency-Key": idem})


def _approve(client: TestClient, refund_id: str, idem: str = "ap-1", *,
             username: str = "opsadmin", password: str = "OpsPass123"):
    return client.post(f"/api/billing/ops/refunds/{refund_id}/approve",
                       headers=_write(client, idem, "审核通过", username=username, password=password))


def _execute(client: TestClient, refund_id: str, idem: str = "ex-1", *,
             body: dict | None = None, username: str = "opsadmin", password: str = "OpsPass123"):
    return client.post(f"/api/billing/ops/refunds/{refund_id}/execute",
                       json=body or {}, headers=_write(client, idem, "执行退款",
                                                       username=username, password=password))


def _create_custom_role(db, role_id: str, permissions: list[str]) -> None:
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, "
        "created_at, updated_at) VALUES (?,?,?,?,0,?,?)",
        (role_id, role_id, role_id, json.dumps(permissions), now, now),
    )


# ------------------------------------------------------------------ 单元：金额/状态机/错误分类
def test_refund_amount_decimal_rounding_and_gift_rule(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-unit")
    package_id = _seed_package(db, code="p-gift", price_cents=999, credits_micro=1000,
                               gift_credits_micro=200)
    res = _recharge(client, db, "13900000101", package_id, idem="unit-ord-1")
    order_id = res["order_id"]
    rows = db.query(
        "SELECT source, credit_kind, granted_micro FROM credit_lot WHERE user_id = ? "
        "AND source_ref = ? ORDER BY source DESC",
        (user_id, order_id),
    )
    kinds = {str(r[0]): (str(r[1]), int(r[2])) for r in rows}
    assert kinds["PACKAGE"] == ("base", 800)
    assert kinds["PACKAGE_GIFT"] == ("gift", 200)
    # 未消费时：只按基础积分比例计算，赠送积分不进入金额；999 * 800/800 = 999
    quote = refund.compute_refund_quote(db, refund._load_order(db, order_id))
    assert quote["status"] == "ok"
    assert quote["base_granted_micro"] == 800
    assert quote["base_remaining_micro"] == 800
    assert quote["gift_remaining_micro"] == 200
    assert quote["refundable_cents"] == 999

    # 消费 100：赠送积分先被消费 => 赠送剩 100，基础仍 800；金额不变
    billing.deduct_credits(db, user_id=user_id, amount_micro=100, reason="消耗",
                           actor="test", idempotency_key="unit-consume-1")
    quote2 = refund.compute_refund_quote(db, refund._load_order(db, order_id))
    assert quote2["gift_remaining_micro"] == 100
    assert quote2["base_remaining_micro"] == 800
    assert quote2["refundable_cents"] == 999
    # 消费 150（继续消费赠送 100 + 基础 50）=> 基础剩 750；999 * 750/800 = 936.5625 → 937 分
    billing.deduct_credits(db, user_id=user_id, amount_micro=150, reason="消耗",
                           actor="test", idempotency_key="unit-consume-2")
    quote3 = refund.compute_refund_quote(db, refund._load_order(db, order_id))
    assert quote3["gift_remaining_micro"] == 0
    assert quote3["base_remaining_micro"] == 750
    assert quote3["refundable_cents"] == 937
    # 消费追踪：消费分配记录到批次与订单
    allocations = db.query(
        "SELECT lot_id, order_id, amount_micro FROM credit_consumption_allocation "
        "WHERE user_id = ? ORDER BY created_at",
        (user_id,),
    )
    assert len(allocations) >= 3
    assert all(str(r[1]) == order_id for r in allocations)
    assert sum(int(r[2]) for r in allocations) == 250


def test_fifo_consumption_across_packages_and_gift_priority(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-fifo")
    p1 = _seed_package(db, code="fifo-1", price_cents=1000, credits_micro=500,
                       gift_credits_micro=100)
    p2 = _seed_package(db, code="fifo-2", price_cents=2000, credits_micro=500,
                       gift_credits_micro=50)
    o1 = _recharge(client, db, "13900000101", p1, idem="fifo-ord-1")["order_id"]
    o2 = _recharge(client, db, "13900000101", p2, idem="fifo-ord-2")["order_id"]
    # 套餐1：赠送 100 + 基础 400；套餐2：赠送 50 + 基础 450
    billing.deduct_credits(db, user_id=user_id, amount_micro=120, reason="消耗",
                           actor="test", idempotency_key="fifo-c1")
    lots = [(str(r[0]), str(r[1]), int(r[2])) for r in db.query(
        "SELECT source, source_ref, remaining_micro FROM credit_lot WHERE user_id = ?",
        (user_id,),
    )]
    by_order = {(src, ref): rem for src, ref, rem in lots}
    assert by_order[("PACKAGE_GIFT", o1)] == 0
    assert by_order[("PACKAGE", o1)] == 380
    assert by_order[("PACKAGE_GIFT", o2)] == 50
    assert by_order[("PACKAGE", o2)] == 450
    # 再消费 420：耗完套餐1剩余 380 基础 → 进入套餐2赠送 40
    billing.deduct_credits(db, user_id=user_id, amount_micro=420, reason="消耗",
                           actor="test", idempotency_key="fifo-c2")
    lots2 = [(str(r[0]), str(r[1]), int(r[2])) for r in db.query(
        "SELECT source, source_ref, remaining_micro FROM credit_lot WHERE user_id = ?",
        (user_id,),
    )]
    by_order2 = {(src, ref): rem for src, ref, rem in lots2}
    assert by_order2[("PACKAGE", o1)] == 0
    assert by_order2[("PACKAGE_GIFT", o2)] == 10
    assert by_order2[("PACKAGE", o2)] == 450
    # 套餐1 无剩余基础积分 → 拒绝申请；套餐2 仍可退（赠送不进入金额）
    assert _apply(client, o1, idem="fifo-rf-1").status_code == 409
    quote2 = refund.compute_refund_quote(db, refund._load_order(db, o2))
    assert quote2["base_remaining_micro"] == 450
    assert quote2["gift_remaining_micro"] == 10
    assert quote2["refundable_cents"] == 2000


def test_state_machine_whitelist_and_channel_error_classification():
    assert refund.can_transition("pending_review", "approve")
    assert refund.can_transition("pending_review", "reject")
    assert not refund.can_transition("approved", "approve")
    assert not refund.can_transition("completed", "retry")
    assert refund.can_transition("approved", "execute")
    assert not refund.can_transition("pending_review", "execute")
    assert refund.can_transition("failed", "retry")
    assert refund.can_transition("reclaim_failed", "recover")
    assert not refund.can_transition("pending_review", "retry")
    assert refund.classify_channel_error("REFUND_NOT_ALLOWED") == "nonrecoverable"
    assert refund.classify_channel_error("CHANNEL_TEMPORARY_ERROR") == "recoverable"
    assert refund.classify_channel_error("RESULT_UNKNOWN") == "unknown"
    assert refund.classify_channel_error("UNKNOWN_X") == "unknown"
    assert refund.classify_channel_error("", "", http_status=503) == "recoverable"
    assert refund.classify_channel_error("", "", http_status=400) == "nonrecoverable"
    assert refund.classify_channel_error("", "", http_status=504) == "recoverable"


# ------------------------------------------------------------------ 集成：主链路
def test_user_apply_approve_execute_full_closure(db, monkeypatch):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-flow")
    package_id = _seed_package(db, price_cents=1000, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="flow-ord-1")["order_id"]
    billing.deduct_credits(db, user_id=user_id, amount_micro=400, reason="消耗",
                           actor="test", idempotency_key="flow-c1")
    assert _wallet(db, user_id) == (600, 0)

    # 指定部分退款金额：不支持，返回后端计算的可退款金额
    partial = _apply(client, order_id, idem="flow-rf-part", amount_cents=100)
    assert partial.status_code == 409
    assert partial.json()["code"] == "refund_partial_not_supported"
    assert partial.json()["max_refundable_cents"] == 600
    too_much = _apply(client, order_id, idem="flow-rf-much", amount_cents=1000)
    assert too_much.status_code == 409 and too_much.json()["code"] == "refund_exceeds_refundable"

    created = _apply(client, order_id, idem="flow-rf-1")
    assert created.status_code == 201, created.text
    rf = created.json()["refund"]
    refund_id = rf["refund_id"]
    assert rf["status"] == "pending_review" and rf["review_status"] == "pending"
    assert rf["amount_cents"] == 600
    assert rf["credit_reclaim_expected_micro"] == 600
    assert rf["freeze_id"]
    assert rf["expires_at"]
    # 申请即冻结：可用 0，冻结 600；已冻结积分不可消费
    assert _wallet(db, user_id) == (0, 600)
    freeze = db.query("SELECT status, base_micro FROM refund_credit_freeze WHERE refund_id = ?",
                      (refund_id,))[0]
    assert (str(freeze[0]), int(freeze[1])) == ("frozen", 600)
    consume = billing.deduct_credits(db, user_id=user_id, amount_micro=10, reason="并发消费",
                                     actor="test", idempotency_key="flow-c2")
    assert consume["status"] == "insufficient"

    # 幂等重复申请返回原单；同订单并发/重复申请被拒（数据库 active_lock 唯一约束兜底）
    dup = _apply(client, order_id, idem="flow-rf-1")
    assert dup.status_code == 200 and dup.json()["status"] == "duplicate"
    second = _apply(client, order_id, idem="flow-rf-2")
    assert second.status_code == 409 and second.json()["code"] == "refund_in_progress"
    with pytest.raises(Exception):
        db.execute(
            "INSERT INTO refund_order (refund_id, refund_no, out_refund_no, order_id, user_id, "
            "amount_cents, status, created_at, updated_at, active_lock) "
            "VALUES ('ref-dup-db','RF-DUP','OR-DUP',?,'u-x',1,'pending_review',?,?,?)",
            (order_id, refund._iso(), refund._iso(), order_id),
        )

    # 审核通过：仅审核，不执行支付退款；积分保持冻结
    approve = _approve(client, refund_id, "flow-ap-1")
    assert approve.status_code == 200, approve.text
    assert approve.json()["status"] == "approved"
    assert db.query("SELECT payment_refund_status, status FROM refund_order WHERE refund_id = ?",
                    (refund_id,))[0][:2] == ("pending", "approved")
    assert _wallet(db, user_id) == (0, 600)
    # 审核通过不可重复审核
    assert _approve(client, refund_id, "flow-ap-2").status_code == 409

    # 执行退款：支付退款成功 → 回收冻结积分 → 完成
    execute = _execute(client, refund_id, "flow-ex-1")
    assert execute.status_code == 200, execute.text
    result = execute.json()
    assert result["status"] == "completed"
    assert result["payment_refund_status"] == "succeeded"
    assert result["credit_reclaim_status"] == "succeeded"
    assert _wallet(db, user_id) == (0, 0)
    row = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, amount_cents, "
        "credit_reclaim_actual_micro, channel_refund_no, freeze_id, active_lock "
        "FROM refund_order WHERE refund_id = ?", (refund_id,),
    )[0]
    assert tuple(row[:5]) == ("completed", "succeeded", "succeeded", 600, 600)
    assert str(row[5]).startswith("MOCKRF-")
    assert str(row[7]) == ""
    order_status = db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order_id,))[0][0]
    assert order_status == "partially_refunded"
    # 通知：提交/审核通过/处理中/完成 均准确；完成仅一条
    types = [str(r[0]) for r in db.query("SELECT type FROM notification ORDER BY created_at")]
    assert "refund_submitted" in types and "refund_approved" in types
    assert types.count("refund_completed") == 1
    # 审计与事件
    actions = [str(r[0]) for r in db.query("SELECT action FROM billing_audit_log")]
    assert "billing.refund.approve" in actions and "billing.refund.execute" in actions
    events = refund.refund_events(db, refund_id)
    event_types = [e["event_type"] for e in events]
    for expected in ("REFUND_SUBMITTED", "CREDIT_FROZEN", "REFUND_APPROVED",
                     "PAYMENT_REFUND_SUCCEEDED", "CREDIT_RECLAIM_SUCCEEDED", "REFUND_COMPLETED"):
        assert expected in event_types
    # 退款成功后订单永久禁止重复退款
    again = _apply(client, order_id, idem="flow-rf-3")
    assert again.status_code == 409


def test_reject_releases_freeze_and_keeps_history_then_reapply(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-rej")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="rej-ord-1")["order_id"]
    created = _apply(client, order_id, idem="rej-rf-1")
    refund_id = created.json()["refund"]["refund_id"]
    assert _wallet(db, user_id) == (0, 1000)

    # 拒绝必须填写原因（缺少 X-Ops-Reason 原因头即拒绝）
    no_reason = client.post(f"/api/billing/ops/refunds/{refund_id}/reject",
                            headers=_write(client, "rej-ap-0", ""))
    assert no_reason.status_code == 400
    rejected = client.post(f"/api/billing/ops/refunds/{refund_id}/reject",
                           headers=_write(client, "rej-ap-1", "资料不全"))
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    assert _wallet(db, user_id) == (1000, 0)
    row = db.query("SELECT review_status, review_reason, close_reason, active_lock, status "
                   "FROM refund_order WHERE refund_id = ?", (refund_id,))[0]
    assert tuple(row[:3]) == ("rejected", "资料不全", "资料不全")
    assert str(row[3]) == ""
    # 历史申请保留，可重新申请并生成新单
    reapplied = _apply(client, order_id, idem="rej-rf-2")
    assert reapplied.status_code == 201, reapplied.text
    assert reapplied.json()["refund"]["refund_id"] != refund_id
    total = db.query("SELECT COUNT(*) FROM refund_order WHERE order_id = ?", (order_id,))[0][0]
    assert int(total) == 2


def test_cancel_before_channel_accept_releases_freeze(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-cancel")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="cancel-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="cancel-rf-1").json()["refund"]["refund_id"]
    assert _wallet(db, user_id) == (0, 1000)
    cancel = client.post(f"/api/billing/refunds/{refund_id}/cancel", json={"reason": "不需要了"},
                         headers=_headers())
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["status"] == "cancelled"
    assert _wallet(db, user_id) == (1000, 0)
    # 他人不可取消/查看
    assert client.post(f"/api/billing/refunds/{refund_id}/cancel", json={},
                       headers=_headers("13900000102")).status_code == 404
    # 已取消不可再审
    assert _approve(client, refund_id, "cancel-ap-1").status_code == 409
    # 已取消订单可重新申请
    assert _apply(client, order_id, idem="cancel-rf-2").status_code == 201


def test_ops_direct_refund_requires_preview_digest_and_executes(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-direct")
    package_id = _seed_package(db, price_cents=1000, credits_micro=1000, gift_credits_micro=100)
    order_id = _recharge(client, db, "13900000101", package_id, idem="dir-ord-1")["order_id"]
    billing.deduct_credits(db, user_id=user_id, amount_micro=100, reason="消耗",
                           actor="test", idempotency_key="dir-c1")  # 先消耗赠送 100
    preview = client.get(f"/api/billing/ops/refunds/preview?order_id={order_id}")
    assert preview.status_code == 200, preview.text
    p = preview.json()
    assert p["status"] == "ok"
    assert p["paid_cents"] == 1000 and p["base_remaining_micro"] == 900
    assert p["refundable_cents"] == 1000
    assert p["gift_remaining_micro"] == 0

    # 缺少确认摘要 / 原因 / 幂等键 / reauth 均拒绝
    assert client.post("/api/billing/ops/refunds",
                       json={"order_id": order_id, "reason": "直接退"},
                       headers=_write(client, "dir-rf-0")).status_code == 422
    bad_digest = client.post("/api/billing/ops/refunds",
                             json={"order_id": order_id, "reason": "直接退",
                                   "preview_digest": "wrong"},
                             headers=_write(client, "dir-rf-1"))
    assert bad_digest.status_code == 409 and bad_digest.json()["code"] == "preview_changed"
    assert _wallet(db, user_id) == (900, 0)  # 未执行未冻结

    result = client.post("/api/billing/ops/refunds",
                         json={"order_id": order_id, "reason": "运营直接退款",
                               "preview_digest": p["digest"]},
                         headers=_write(client, "dir-rf-2", "运营核实后退款"))
    assert result.status_code == 201, result.text
    body = result.json()
    assert body["status"] == "completed"
    rf = body["refund"]
    assert rf["origin"] == "ops" and rf["review_status"] == "approved"
    assert rf["amount_cents"] == 1000
    assert _wallet(db, user_id) == (0, 0)
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order_id,))[0][0] == "refunded"
    # 同幂等键重复提交返回已存在单据，不重复退款
    dup = client.post("/api/billing/ops/refunds",
                      json={"order_id": order_id, "reason": "运营直接退款",
                            "preview_digest": p["digest"]},
                      headers=_write(client, "dir-rf-2", "运营核实后退款"))
    assert dup.status_code in (200, 409)
    assert _wallet(db, user_id) == (0, 0)
    actions = [str(r[0]) for r in db.query("SELECT action FROM billing_audit_log")]
    assert "billing.refund.initiate" in actions


# ------------------------------------------------------------------ 支付失败分类/结果不明/自动恢复
def test_payment_nonrecoverable_failure_releases_freeze_and_no_auto_retry(db, monkeypatch):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-nr")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="nr-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="nr-rf-1").json()["refund"]["refund_id"]
    assert _approve(client, refund_id, "nr-ap-1").status_code == 200
    assert _wallet(db, user_id) == (0, 1000)
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "nonrecoverable_fail")
    result = _execute(client, refund_id, "nr-ex-1")
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["status"] == "failed"
    row = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, channel_error_code, "
        "channel_error_recoverable, active_lock FROM refund_order WHERE refund_id = ?",
        (refund_id,),
    )[0]
    assert str(row[0]) == "failed" and str(row[1]) == "failed"
    assert str(row[3]) == "REFUND_NOT_ALLOWED" and int(row[4]) == 0
    assert str(row[5]) == ""
    # 不可恢复失败：解除冻结、不再自动提交
    assert _wallet(db, user_id) == (1000, 0)
    assert db.query("SELECT status FROM refund_credit_freeze WHERE refund_id = ?",
                    (refund_id,))[0][0] == "released"
    recovery_jobs = db.query(
        "SELECT COUNT(*) FROM background_job WHERE job_type = 'billing_refund_recovery' "
        "AND biz_key LIKE ?", (f"%{refund_id}%",),
    )[0][0]
    assert int(recovery_jobs) == 0
    retry = client.post(f"/api/billing/ops/refunds/{refund_id}/retry",
                        headers=_write(client, "nr-retry-1"))
    assert retry.status_code == 409
    types = [str(r[0]) for r in db.query("SELECT type FROM notification")]
    assert "refund_failed" in types
    assert "refund_completed" not in types


def test_payment_recoverable_failure_retries_with_same_out_refund_no(db, monkeypatch):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-rec-fail")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="recf-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="recf-rf-1").json()["refund"]["refund_id"]
    out_no = db.query("SELECT out_refund_no FROM refund_order WHERE refund_id = ?",
                      (refund_id,))[0][0]
    assert _approve(client, refund_id, "recf-ap-1").status_code == 200
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "recoverable_fail")
    first = _execute(client, refund_id, "recf-ex-1").json()
    assert first["status"] == "failed"
    row = db.query(
        "SELECT payment_refund_status, channel_error_code, channel_error_recoverable, status "
        "FROM refund_order WHERE refund_id = ?", (refund_id,),
    )[0]
    assert str(row[0]) == "failed" and str(row[1]) == "CHANNEL_TEMPORARY_ERROR"
    assert int(row[2]) == 1 and str(row[3]) == "failed"
    # 可恢复失败保持冻结，并自动入队恢复任务
    assert _wallet(db, user_id) == (0, 1000)
    assert int(db.query(
        "SELECT COUNT(*) FROM background_job WHERE job_type = 'billing_refund_recovery' "
        "AND payload_json LIKE ?", (f"%{refund_id}%",),
    )[0][0]) >= 1
    # 渠道恢复后，自动恢复任务用原退款单号成功完成
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "success")
    summary = jobs.run_due_for_tenant("default", db=db, limit=10)
    assert summary["succeeded"] >= 1
    after = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, out_refund_no, active_lock "
        "FROM refund_order WHERE refund_id = ?", (refund_id,),
    )[0]
    assert tuple(after[:3]) == ("completed", "succeeded", "succeeded")
    assert str(after[3]) == str(out_no)
    assert _wallet(db, user_id) == (0, 0)
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order_id,))[0][0] == "refunded"


def test_payment_unknown_queries_original_request_then_success(db, monkeypatch):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-unknown")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="unk-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="unk-rf-1").json()["refund"]["refund_id"]
    out_no = db.query("SELECT out_refund_no FROM refund_order WHERE refund_id = ?",
                      (refund_id,))[0][0]
    assert _approve(client, refund_id, "unk-ap-1").status_code == 200
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "unknown")
    result = _execute(client, refund_id, "unk-ex-1").json()
    assert result["status"] == "pending_confirm"
    row = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, channel_refund_no "
        "FROM refund_order WHERE refund_id = ?", (refund_id,),
    )[0]
    assert tuple(row[:3]) == ("pending_confirm", "unknown", "pending")
    assert str(row[3]) == f"MOCKRF-{out_no}"
    # 结果不明保持冻结，不判失败、不新建退款请求
    assert _wallet(db, user_id) == (0, 1000)
    assert db.query("SELECT status FROM refund_credit_freeze WHERE refund_id = ?",
                    (refund_id,))[0][0] == "frozen"
    # 渠道查询确认成功（仍是原单号）→ 自动回收 → 完成
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "success")
    jobs.run_due_for_tenant("default", db=db, limit=10)
    after = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, out_refund_no, channel_refund_no "
        "FROM refund_order WHERE refund_id = ?", (refund_id,),
    )[0]
    assert tuple(after[:3]) == ("completed", "succeeded", "succeeded")
    assert str(after[3]) == str(out_no) and str(after[4]) == f"MOCKRF-{out_no}"
    # 只有一个渠道退款请求（按原 out_refund_no 查询，未新建请求）
    events = [e["event_type"] for e in refund.refund_events(db, refund_id)]
    assert "PAYMENT_REFUND_SUCCEEDED" in events
    assert events.count("PAYMENT_RESULT_UNKNOWN") == 1
    assert _wallet(db, user_id) == (0, 0)


def test_payment_unknown_then_query_confirms_failure_nonrecoverable(db, monkeypatch):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-unkfail")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="ukf-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="ukf-rf-1").json()["refund"]["refund_id"]
    assert _approve(client, refund_id, "ukf-ap-1").status_code == 200
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "unknown")
    assert _execute(client, refund_id, "ukf-ex-1").json()["status"] == "pending_confirm"
    assert _wallet(db, user_id) == (0, 1000)
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "nonrecoverable_fail")
    jobs.run_due_for_tenant("default", db=db, limit=10)
    row = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, channel_error_recoverable "
        "FROM refund_order WHERE refund_id = ?", (refund_id,),
    )[0]
    assert str(row[0]) == "failed" and str(row[1]) == "failed" and str(row[2]) == "pending"
    assert int(row[3]) == 0
    assert _wallet(db, user_id) == (1000, 0)
    assert db.query("SELECT status FROM refund_credit_freeze WHERE refund_id = ?",
                    (refund_id,))[0][0] == "released"


def test_payment_success_but_reclaim_failure_keeps_frozen_and_auto_recovers(db, monkeypatch):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-reclaim")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="rcf-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="rcf-rf-1").json()["refund"]["refund_id"]
    assert _approve(client, refund_id, "rcf-ap-1").status_code == 200

    original_reclaim = refund._reclaim_freeze_inner
    calls = {"count": 0}

    def flaky_reclaim(database, rid, *, actor, reason):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("模拟积分回收瞬时失败")
        return original_reclaim(database, rid, actor=actor, reason=reason)

    monkeypatch.setattr(refund, "_reclaim_freeze_inner", flaky_reclaim)
    result = _execute(client, refund_id, "rcf-ex-1").json()
    assert result["status"] == "reclaim_failed"
    row = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, credit_reclaim_error, "
        "active_lock FROM refund_order WHERE refund_id = ?", (refund_id,),
    )[0]
    assert tuple(row[:3]) == ("reclaim_failed", "succeeded", "failed")
    assert "模拟积分回收瞬时失败" in str(row[3])
    assert str(row[4]) == order_id
    # 支付成功但回收失败：保持冻结，不能标记完整成功
    assert _wallet(db, user_id) == (0, 1000)
    assert db.query("SELECT status FROM refund_credit_freeze WHERE refund_id = ?",
                    (refund_id,))[0][0] == "frozen"
    types = [str(r[0]) for r in db.query("SELECT type FROM notification")]
    assert "refund_completed" not in types
    assert int(db.query(
        "SELECT COUNT(*) FROM background_job WHERE job_type = 'billing_refund_recovery' "
        "AND payload_json LIKE ?", (f"%{refund_id}%",),
    )[0][0]) >= 1
    # 自动恢复重试成功 → 回收积分 → 完成
    monkeypatch.setattr(refund, "_reclaim_freeze_inner", original_reclaim)
    jobs.run_due_for_tenant("default", db=db, limit=10)
    after = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, completed_at "
        "FROM refund_order WHERE refund_id = ?", (refund_id,),
    )[0]
    assert tuple(after[:3]) == ("completed", "succeeded", "succeeded")
    assert after[3]
    assert _wallet(db, user_id) == (0, 0)
    assert db.query("SELECT status FROM refund_credit_freeze WHERE refund_id = ?",
                    (refund_id,))[0][0] == "reclaimed"
    assert db.query("SELECT COUNT(*) FROM notification WHERE type = 'refund_completed'")[0][0] == 1
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order_id,))[0][0] == "refunded"


def test_recovery_retries_exhausted_enter_dead_letter_and_manual_handling(db, monkeypatch):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-dl")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="dl-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="dl-rf-1").json()["refund"]["refund_id"]
    assert _approve(client, refund_id, "dl-ap-1").status_code == 200
    # 限制自动恢复最多 2 次，渠道持续可恢复失败 → 重试耗尽进入死信
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO billing_rule (rule_id, rule_key, value_json, status, updated_by, updated_at) "
        "VALUES ('r-rf-max','refund_recovery_max_attempts','{\"value\":2}','active','test',?) "
        "ON CONFLICT (rule_key) DO UPDATE SET value_json = excluded.value_json",
        (now,),
    )
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "recoverable_fail")
    assert _execute(client, refund_id, "dl-ex-1").json()["status"] == "failed"
    # 驱动后台任务直至死信（退避时间：每次令 run_at 立即到期）
    for _ in range(6):
        db.execute("UPDATE background_job SET run_at = ? WHERE job_type = 'billing_refund_recovery' "
                   "AND status = 'pending'", (refund._iso(-5),))
        jobs.run_due_for_tenant("default", db=db, limit=10)
    dead_jobs = db.query(
        "SELECT job_id, status, attempts, last_error FROM background_job "
        "WHERE job_type = 'billing_refund_recovery' AND status = 'dead_letter' "
        "AND payload_json LIKE ?", (f"%{refund_id}%",),
    )
    assert len(dead_jobs) == 1, db.query("SELECT job_id, status, attempts FROM background_job")
    job_id = str(dead_jobs[0][0])
    assert int(dead_jobs[0][2]) >= 2
    rf = refund._load_refund(db, refund_id)
    assert rf["status"] == "failed" and rf["recovery_exhausted"] is True
    assert _wallet(db, user_id) == (0, 1000)  # 仍冻结
    types = [str(r[0]) for r in db.query("SELECT type FROM notification")]
    assert "refund_failed" in types and "refund_completed" not in types

    # 死信列表/详情/权限
    listing = client.get("/api/billing/ops/dead-letters?source_type=background_job")
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    assert any(i["source_id"] == job_id for i in items)
    detail = client.get(f"/api/billing/ops/dead-letters/background_job/{job_id}")
    assert detail.status_code == 200 and detail.json()["task"]["refund"]["refund_id"] == refund_id

    # 人工标记已处理必须填原因，且不修改账务
    no_reason = client.post(f"/api/billing/ops/dead-letters/background_job/{job_id}/ack",
                            json={"reason": ""},
                            headers=_write(client, "dl-ack-0"))
    assert no_reason.status_code == 422
    ack = client.post(f"/api/billing/ops/dead-letters/background_job/{job_id}/ack",
                      json={"reason": "已核对渠道，等待人工补单"},
                      headers=_write(client, "dl-ack-1", "核对渠道"))
    assert ack.status_code == 200, ack.text
    assert ack.json()["status"] == "acknowledged"
    assert _wallet(db, user_id) == (0, 1000)
    assert refund._load_refund(db, refund_id)["status"] == "failed"
    ack_dup = client.post(f"/api/billing/ops/dead-letters/background_job/{job_id}/ack",
                          json={"reason": "重复标记"},
                          headers=_write(client, "dl-ack-2", "核对渠道"))
    assert ack_dup.status_code == 200 and ack_dup.json()["status"] == "already_acknowledged"

    # 渠道恢复后人工重试死信：仅重放恢复任务，走正常回收逻辑 → 完成
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "success")
    replay = client.post(f"/api/billing/ops/dead-letters/background_job/{job_id}/retry",
                         headers=_write(client, "dl-retry-1", "渠道恢复后重试"))
    assert replay.status_code == 200, replay.text
    assert replay.json()["status"] == "replayed"
    jobs.run_due_for_tenant("default", db=db, limit=10)
    after = refund._load_refund(db, refund_id)
    assert after["status"] == "completed"
    assert _wallet(db, user_id) == (0, 0)


# ------------------------------------------------------------------ 有效期
def test_expired_application_auto_closed_and_freeze_released(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-exp")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="exp-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="exp-rf-1").json()["refund"]["refund_id"]
    assert _wallet(db, user_id) == (0, 1000)
    old_exp = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    db.execute("UPDATE refund_order SET expires_at = ? WHERE refund_id = ?", (old_exp, refund_id))
    # 定时维护任务（由 Scheduler tick 入队）关闭超期申请并解除冻结
    refund.ensure_maintenance_jobs(db, "default")
    summary = jobs.run_due_for_tenant("default", db=db, limit=10)
    assert summary["succeeded"] >= 1
    row = db.query("SELECT status, close_reason, closed_at, active_lock FROM refund_order "
                   "WHERE refund_id = ?", (refund_id,))[0]
    assert str(row[0]) == "expired" and str(row[1])
    assert row[2] and str(row[3]) == ""
    assert _wallet(db, user_id) == (1000, 0)
    assert db.query("SELECT status FROM refund_credit_freeze WHERE refund_id = ?",
                    (refund_id,))[0][0] == "released"
    types = [str(r[0]) for r in db.query("SELECT type FROM notification")]
    assert "refund_closed" in types
    # 幂等：重复执行不再变更
    again = refund.expire_refund_applications(db, tenant_id="default")
    assert again["closed"] == 0
    # 超期后审核通过会被拒绝并关闭
    refund2_id = _apply(client, order_id, idem="exp-rf-2").json()["refund"]["refund_id"]
    db.execute("UPDATE refund_order SET expires_at = ? WHERE refund_id = ?", (old_exp, refund2_id))
    assert _approve(client, refund2_id, "exp-ap-2").status_code == 409
    assert refund._load_refund(db, refund2_id)["status"] == "expired"


def test_channel_accepted_refund_not_closed_by_expiry_and_continues_recovery(db, monkeypatch):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-accepted")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="acc-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="acc-rf-1").json()["refund"]["refund_id"]
    assert _approve(client, refund_id, "acc-ap-1").status_code == 200
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "unknown")
    assert _execute(client, refund_id, "acc-ex-1").json()["status"] == "pending_confirm"
    # 已受理（有渠道退款单号）→ 即使超过 7 天也不被普通超期任务关闭
    old_exp = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    db.execute("UPDATE refund_order SET expires_at = ? WHERE refund_id = ?", (old_exp, refund_id))
    result = refund.expire_refund_applications(db, tenant_id="default")
    assert result["closed"] == 0
    rf = refund._load_refund(db, refund_id)
    assert rf["status"] == "pending_confirm" and rf["channel_refund_no"]
    # 继续查询恢复直到成功
    monkeypatch.setenv("CQ_BILLING_MOCK_REFUND_MODE", "success")
    jobs.run_due_for_tenant("default", db=db, limit=10)
    assert refund._load_refund(db, refund_id)["status"] == "completed"
    assert _wallet(db, user_id) == (0, 0)


# ------------------------------------------------------------------ 预览变化/并发/权限
def test_preview_changed_at_execute_stops_and_requires_reconfirm(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-change")
    package_id = _seed_package(db, price_cents=1000, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="chg-ord-1")["order_id"]
    # 先在 AI 预扣中占用 200（未结算），再申请退款 → 只冻结当前剩余 800
    context = billing.open_context(db, user_id=user_id, estimated_micro=200, tenant_id="default")
    assert context["billing_mode"] == "enforce" and context["reserved_micro"] == 200
    refund_id = _apply(client, order_id, idem="chg-rf-1").json()["refund"]["refund_id"]
    rf = refund._load_refund(db, refund_id)
    assert rf["amount_cents"] == 800 and rf["credit_reclaim_expected_micro"] == 800
    assert _approve(client, refund_id, "chg-ap-1").status_code == 200
    # 预扣被释放（未消费）→ 基础积分剩余增加 → 执行时数据与预览不一致
    released = billing.release_context(db, context["context_id"], reason="会话取消")
    assert released["status"] == "released"
    # 冻结仍为 800，批次剩余 200，总计 1000 可退
    result = _execute(client, refund_id, "chg-ex-1")
    assert result.status_code == 409, result.text
    assert result.json()["code"] == "preview_changed"
    preview = result.json()["preview"]
    assert preview["base_remaining_micro"] == 1000
    assert preview["refundable_cents"] == 1000
    # 未执行任何支付退款/回收；积分保持原冻结
    rf = refund._load_refund(db, refund_id)
    assert rf["status"] == "approved" and rf["payment_refund_status"] == "pending"
    assert rf["amount_cents"] == 800
    # 必须按最新数据重新确认（digest）后才会执行，并补齐冻结到 1000
    confirm = _execute(client, refund_id, "chg-ex-2", body={"preview_digest": preview["digest"]})
    assert confirm.status_code == 200, confirm.text
    body = confirm.json()
    assert body["status"] == "completed"
    final = refund._load_refund(db, refund_id)
    assert final["amount_cents"] == 1000 and final["credit_reclaim_actual_micro"] == 1000
    assert _wallet(db, user_id) == (0, 0)
    assert db.query("SELECT amount_micro FROM credit_transaction WHERE type = 'REFUND_RECLAIM'")[0][0] == -1000


def test_concurrent_execute_and_duplicate_application_are_safe(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-race")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="race-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="race-rf-1").json()["refund"]["refund_id"]
    assert _approve(client, refund_id, "race-ap-1").status_code == 200
    # 并发执行：仅一次成功执行，另一次被乐观锁/终态拒绝，积分只回收一次
    results: list[dict] = []
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        local = Database()
        try:
            results.append(refund.execute_refund(
                local, refund_id, actor="tester", reason=f"并发{idx}", tenant_id="default",
            ))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            local.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    completed = [r for r in results if r.get("status") == "completed"]
    assert len(completed) == 1
    assert _wallet(db, user_id) == (0, 0)
    reclaim_tx = db.query("SELECT COUNT(*) FROM credit_transaction WHERE type = 'REFUND_RECLAIM'")[0][0]
    assert int(reclaim_tx) == 1
    # 并发/重复申请：active_lock 唯一索引保证同订单只有一笔有效申请
    order2 = _recharge(client, db, "13900000101", package_id, idem="race-ord-2")["order_id"]
    results2: list[dict] = []

    def apply_worker(idx: int) -> None:
        local = Database()
        try:
            results2.append(refund.create_refund(
                local, user_id=user_id, order_id=order2, amount_cents=None, reason="并发申请",
                idempotency_key=f"race-apply-{idx}", tenant_id="default",
            ))
        finally:
            local.close()

    threads = [threading.Thread(target=apply_worker, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    created = [r for r in results2 if r["status"] == "created"]
    assert len(created) == 1
    assert all(r["status"] in ("created", "refund_in_progress") for r in results2)
    active_count = db.query("SELECT COUNT(*) FROM refund_order WHERE order_id = ? AND active_lock = ?",
                            (order2, order2))[0][0]
    assert int(active_count) == 1


def test_refund_permission_split_and_review_execute_separation(db):
    user_id = _seed_user(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-perm")
    # 审核角色（仅审核权限，不含执行/综合管理）
    _create_custom_role(db, "refund_reviewer", [
        "billing.read", "billing.refund.review",
    ])
    create_ops_account(db, username="reviewer", password="Review1234",
                       display_name="审核员", role_id="refund_reviewer",
                       must_change_password=False)
    # 执行角色（仅执行权限，不含审核）
    _create_custom_role(db, "refund_executor", [
        "billing.read", "billing.refund.execute",
    ])
    create_ops_account(db, username="executor", password="Exec1234",
                       display_name="执行员", role_id="refund_executor",
                       must_change_password=False)
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="perm-ord-1")["order_id"]
    refund_id = _apply(client, order_id, idem="perm-rf-1").json()["refund"]["refund_id"]

    def _login_as(username: str, password: str) -> None:
        resp = client.post("/api/ops/auth/login", json={"username": username, "password": password})
        assert resp.status_code == 200, resp.text

    # 仅执行权限不能审核用户申请
    _login_as("executor", "Exec1234")
    assert _approve(client, refund_id, "perm-ap-x", username="executor",
                    password="Exec1234").status_code == 403
    # 仅审核权限可以通过审核，但不能执行支付退款
    _login_as("reviewer", "Review1234")
    ok = _approve(client, refund_id, "perm-ap-1", username="reviewer", password="Review1234")
    assert ok.status_code == 200, ok.text
    assert _execute(client, refund_id, "perm-ex-x", username="reviewer",
                    password="Review1234").status_code == 403
    # 仅执行权限可执行支付退款
    _login_as("executor", "Exec1234")
    executed = _execute(client, refund_id, "perm-ex-1", username="executor", password="Exec1234")
    assert executed.status_code == 200, executed.text
    assert executed.json()["status"] == "completed"
    # 仅执行权限不能处置死信（无 billing.refund.deadletter / manage）
    dl_denied = client.get("/api/billing/ops/dead-letters")
    assert dl_denied.status_code == 200  # billing.read 可查询
    denied_retry = client.post("/api/billing/ops/dead-letters/background_job/none/retry",
                               headers=_write(client, "perm-dl-x", "尝试重试",
                                              username="executor", password="Exec1234"))
    assert denied_retry.status_code == 403


def test_outbox_dead_letter_listing_ack_and_manual_retry(db):
    """RECOVERY_EVENT / FULFILL_EVENT 等 Outbox 死信：查询/详情/重试/标记已处理。"""
    client = _client()
    _ops_login(client)
    _enable_mock(client, "ch-mock-outbox-dl")
    package_id = _seed_package(db, credits_micro=1000)
    order_id = _recharge(client, db, "13900000101", package_id, idem="odl-ord-1")["order_id"]
    now = refund._iso()
    existing = db.query(
        "SELECT outbox_id FROM billing_outbox WHERE event_type = 'billing.fulfill_order' AND biz_key = ?",
        (order_id,),
    )
    assert existing, "充值回调应写入 FULFILL_EVENT outbox"
    outbox_id = str(existing[0][0])
    db.execute(
        "UPDATE billing_outbox SET status = 'dead_letter', attempts = 5, max_attempts = 5, "
        "last_error = 'timeout', updated_at = ? WHERE outbox_id = ?",
        (now, outbox_id),
    )
    listing = client.get("/api/billing/ops/dead-letters?source_type=billing_outbox")
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    assert any(i["source_id"] == outbox_id and i["task_type"] == "billing.fulfill_order" for i in items)
    detail = client.get(f"/api/billing/ops/dead-letters/billing_outbox/{outbox_id}")
    assert detail.status_code == 200
    assert detail.json()["task"]["payload"]["order_id"] == order_id
    ack = client.post(f"/api/billing/ops/dead-letters/billing_outbox/{outbox_id}/ack",
                      json={"reason": "已核对该订单已完成履约"},
                      headers=_write(client, "odl-ack-1", "核对履约"))
    assert ack.status_code == 200 and ack.json()["status"] == "acknowledged"
    retry = client.post(f"/api/billing/ops/dead-letters/billing_outbox/{outbox_id}/retry",
                        headers=_write(client, "odl-retry-1", "重新履约核对"))
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "replayed"
    # 重放只把事件重新入队，不直接改账；恢复中继执行后按幂等履约标记成功
    assert db.query("SELECT status, attempts FROM billing_outbox WHERE outbox_id = ?",
                    (outbox_id,))[0][:2] == ("pending", 0)
    jobs.run_due_for_tenant("default", db=db, limit=10)
    assert db.query("SELECT status FROM billing_outbox WHERE outbox_id = ?",
                    (outbox_id,))[0][0] == "succeeded"


def test_shadow_mode_refund_reclaim_not_bypassing(db):
    """billing_mode off 时退款接口不可用（避免绕过真实账务）。"""
    db.execute("DELETE FROM billing_rule WHERE rule_key = 'billing_mode'")
    client = _client()
    user_id = _seed_user(db)
    package_id = _seed_package(db, credits_micro=1000)
    # 直接改模式为 off 后申请退款被拒绝
    import os

    os.environ["CQ_BILLING_MODE"] = "off"
    try:
        res = _apply(client, "ord-not-exist", idem="off-rf-1")
        assert res.status_code == 409
    finally:
        os.environ["CQ_BILLING_MODE"] = "enforce"
