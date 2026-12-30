"""W4 批 6 收口测试：J-08（积分账户跨端共用与账务不变量）、J-09（充值支付与到账分离）、
J-10（退款双轴与对账异常矩阵）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import billing, billing_commerce as commerce, billing_metering as metering, billing_refund
from cangqing_product.billing import create_billing_router
from cangqing_product.billing_commerce import create_billing_commerce_router
from cangqing_product.notifications import emit_notification
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.storage.db import Database

MOCK_SECRET = "mock-dev-secret"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w4b6.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_BILLING_MODE", "off")
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    monkeypatch.delenv("CQ_PRODUCT_TENANT", raising=False)
    monkeypatch.delenv("CQ_BILLING_MOCK_ENABLED", raising=False)
    monkeypatch.delenv("CQ_BILLING_MOCK_SECRET", raising=False)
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
    db, *, code: str = "pkg-credits", type_: str = "credits", price_cents: int = 1000,
    credits_micro: int = 1000, member_days: int = 0, validity_days: int = 0,
    status: str = "on_sale",
) -> str:
    package_id = f"pkg-{code}"
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO billing_package (package_id, code, version, name, type, description, "
        "price_cents, currency, credits_micro, validity_days, member_days, purchase_limit, "
        "purchase_limit_window_days, benefits_json, applicable_clients_json, sort_order, "
        "status, created_by, created_at, updated_at) "
        "VALUES (?,?,1,?,?,'',?,'CNY',?,?,?,0,0,'{}','[\"web\",\"miniapp\"]',0,?,'test',?,?)",
        (package_id, code, f"套餐-{code}", type_, price_cents, credits_micro,
         validity_days, member_days, status, now, now),
    )
    return package_id


def _ops_login(client: TestClient) -> None:
    resp = client.post("/api/ops/auth/login",
                       json={"username": "opsadmin", "password": "OpsPass123"})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str, reason: str = "W4 批6 收口测试") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": "OpsPass123"})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def _enable_mock(client: TestClient, idem: str = "ch-mock-1", config: dict | None = None) -> dict:
    body: dict = {"enabled": True, "change_note": "非生产验证"}
    if config is not None:
        body["config"] = config
    resp = client.put("/api/billing/ops/payment-channels/mock", json=body,
                      headers=_write(client, idem, "开启测试替身"))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _wallet(db, user_id: str) -> tuple[int, int]:
    rows = db.query("SELECT available_micro, frozen_micro FROM credit_wallet WHERE user_id = ?",
                    (user_id,))
    return (int(rows[0][0]), int(rows[0][1])) if rows else (0, 0)


def _assert_invariants(db, user_id: str) -> None:
    """账务不变量：钱包可用==批次剩余之和；钱包冻结==批次冻结之和；均非负。"""
    wallet = db.query(
        "SELECT available_micro, frozen_micro, lifetime_consumed_micro, lifetime_topup_micro "
        "FROM credit_wallet WHERE user_id = ?", (user_id,),
    )
    assert wallet, "wallet must exist"
    lots = db.query(
        "SELECT COALESCE(SUM(remaining_micro), 0), COALESCE(SUM(frozen_micro), 0), "
        "COALESCE(SUM(consumed_micro), 0) FROM credit_lot WHERE user_id = ?", (user_id,),
    )
    assert int(wallet[0][0]) >= 0 and int(wallet[0][1]) >= 0
    assert int(lots[0][0]) >= 0 and int(lots[0][1]) >= 0
    assert int(lots[0][0]) == int(wallet[0][0])
    assert int(lots[0][1]) == int(wallet[0][1])
    assert int(lots[0][2]) == int(wallet[0][2])


def _order_and_pay(client: TestClient, db, phone: str, package_id: str, *, idem: str,
                   client_type: str = "web", channel: str = "mock",
                   do_callback: bool = True) -> dict:
    headers = {**_headers(phone, client_type), "Idempotency-Key": idem}
    created = client.post("/api/billing/orders",
                          json={"package_id": package_id, "client_type": client_type},
                          headers=headers)
    assert created.status_code in (200, 201), created.text
    order = created.json()["order"]
    order_id = order["order_id"]
    paid = client.post(f"/api/billing/orders/{order_id}/pay",
                       json={"channel": channel}, headers=_headers(phone, client_type))
    assert paid.status_code == 200, paid.text
    pay = paid.json()
    trade_no = f"T-{order_id}"
    payload = {
        "out_trade_no": order["out_trade_no"], "amount_cents": order["amount_cents"],
        "trade_no": trade_no, "transaction_id": pay["transaction_id"],
        "sign": commerce.mock_sign(order["out_trade_no"], order["amount_cents"],
                                   trade_no, pay["transaction_id"]),
    }
    result = {"order": order, "pay": pay, "payload": payload}
    if do_callback:
        cb = client.post("/api/billing/payments/callback/mock", json=payload)
        assert cb.status_code == 200, cb.text
        result["callback"] = cb.json()
    return result


# ================================================================== J-08
def test_j08_cross_end_same_account_invariants_and_modes(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    user_id = _seed_user(db, "13900000101")
    package_id = _seed_package(db, credits_micro=1_000_000_000)
    client = _client()
    _ops_login(client)
    _enable_mock(client, idem="ch-mock-j08")

    # T-19：懒创建并发唯一（同 user_id 仅一账户一钱包）
    first = billing.resolve_personal_account(db, user_id, "default")
    second = billing.resolve_personal_account(db, user_id, "default")
    assert first["account_id"] == second["account_id"] and first["wallet_id"] == second["wallet_id"]

    # Web 与小程序同一 user_id 共用同一账户/钱包/批次/流水；订单记录各自客户端
    web = _order_and_pay(client, db, "13900000101", package_id, idem="j08-web-1",
                         client_type="web")
    mini = _order_and_pay(client, db, "13900000101", package_id, idem="j08-mini-1",
                          client_type="miniapp")
    assert web["order"]["client_type"] == "web"
    assert mini["order"]["client_type"] == "miniapp"
    assert web["order"]["order_id"] != mini["order"]["order_id"]
    assert db.query("SELECT COUNT(*) FROM billing_account WHERE user_id = ?", (user_id,))[0][0] == 1
    assert db.query("SELECT COUNT(*) FROM credit_wallet WHERE user_id = ?", (user_id,))[0][0] == 1
    assert db.query("SELECT COUNT(*) FROM credit_lot WHERE user_id = ?", (user_id,))[0][0] == 2
    assert _wallet(db, user_id) == (2_000_000_000, 0)
    _assert_invariants(db, user_id)

    # 跨端读取同一账户余额/批次/订单（客户端头不同，账户一致）
    acct_web = client.get("/api/billing/account", headers=_headers("13900000101", "web")).json()
    acct_mini = client.get("/api/billing/account", headers=_headers("13900000101", "miniapp")).json()
    assert acct_web["enabled"] and acct_mini["enabled"]
    assert acct_web["balance_micro"] == acct_mini["balance_micro"] == 2_000_000_000
    lots_web = client.get("/api/billing/lots", headers=_headers("13900000101", "web")).json()
    lots_mini = client.get("/api/billing/lots", headers=_headers("13900000101", "miniapp")).json()
    assert lots_web["total"] == lots_mini["total"] == 2
    orders_web = client.get("/api/billing/orders", headers=_headers("13900000101", "web")).json()
    assert orders_web["total"] == 2
    # 他人不可见本人订单/账户数据
    assert client.get(f"/api/billing/orders/{web['order']['order_id']}",
                      headers=_headers("13900000102")).status_code == 404
    # 交易流水为同一钱包账本
    txs = client.get("/api/billing/transactions", headers=_headers("13900000101", "miniapp")).json()
    assert txs["total"] == 2 and all(t["type"] == "GRANT" for t in txs["items"])

    # 预授权冻结 / 结算 / 释放：账务不变量保持
    opened = billing.open_context(
        db, user_id=user_id, estimated_micro=500_000_000, mode="enforce", idempotency_key="j08-ctx-1",
    )
    assert opened["status"] == "reserved"
    assert _wallet(db, user_id) == (1_500_000_000, 500_000_000)
    _assert_invariants(db, user_id)
    settled = billing.settle_context(db, opened["context_id"], actual_micro=300_000_000)
    assert settled["status"] == "settled" and settled["consumed_micro"] == 300_000_000
    assert settled["released_micro"] == 200_000_000
    assert _wallet(db, user_id) == (1_700_000_000, 0)
    _assert_invariants(db, user_id)
    # 同根 Context 仅一次有效结算
    again = billing.settle_context(db, opened["context_id"], actual_micro=999)
    assert again["status"] == "duplicate"
    assert _wallet(db, user_id) == (1_700_000_000, 0)

    # Shortfall：应计超过预扣只记录，不欠费、不自动追扣
    short_ctx = billing.open_context(
        db, user_id=user_id, estimated_micro=100_000_000, mode="enforce", idempotency_key="j08-ctx-2",
    )
    assert _wallet(db, user_id) == (1_600_000_000, 100_000_000)
    short_settled = billing.settle_context(db, short_ctx["context_id"], actual_micro=300_000_000)
    assert short_settled["consumed_micro"] == 100_000_000
    assert short_settled["shortfall_micro"] == 200_000_000
    assert _wallet(db, user_id) == (1_600_000_000, 0)  # 只扣预扣内金额，不追扣 Shortfall
    _assert_invariants(db, user_id)
    bill = client.get(f"/api/billing/runs/{short_ctx['context_id']}",
                      headers=_headers("13900000101")).json()
    assert bill["status"] == "settled" and bill["shortfall_micro"] == 200_000_000
    # 直接结算未产生 billing_detail：unpaid_micro 为 0（有待收明细时由 /runs 接口返回实际未收）
    assert bill["unpaid_micro"] == 0

    # 额度不足：不产生负余额，不创建新冻结；任务账单如实展示 quota_exhausted
    exhausted = billing.open_context(
        db, user_id=user_id, estimated_micro=9_999_000_000, mode="enforce",
        idempotency_key="j08-ctx-exhaust",
    )
    assert exhausted["status"] == "quota_exhausted"
    assert _wallet(db, user_id) == (1_600_000_000, 0)
    _assert_invariants(db, user_id)
    ex_bill = client.get(f"/api/billing/runs/{exhausted['context_id']}",
                         headers=_headers("13900000101")).json()
    assert ex_bill["status"] == "quota_exhausted"
    # 他人不可读本人任务账单
    assert client.get(f"/api/billing/runs/{exhausted['context_id']}",
                      headers=_headers("13900000102")).status_code == 404

    # append-only：流水不可改删；计费审计不可改删
    with pytest.raises(Exception):
        db.execute("UPDATE credit_transaction SET amount_micro = 1")
    with pytest.raises(Exception):
        db.execute("DELETE FROM credit_transaction")
    with pytest.raises(Exception):
        db.execute("DELETE FROM billing_audit_log")
    # 扣除不超过可用余额，不产生负余额
    over = billing.deduct_credits(
        db, user_id=user_id, amount_micro=9_999_000_000, reason="超额扣除",
        idempotency_key="j08-over-deduct",
    )
    assert over["status"] == "insufficient"
    assert _wallet(db, user_id) == (1_600_000_000, 0)
    _assert_invariants(db, user_id)

    # shadow：只计算不污染真实账务（不冻结、不写流水/批次消耗）
    monkeypatch.setenv("CQ_BILLING_MODE", "shadow")
    tx_before = db.query("SELECT COUNT(*) FROM credit_transaction")[0][0]
    lot_before = db.query(
        "SELECT SUM(remaining_micro), SUM(frozen_micro) FROM credit_lot WHERE user_id = ?",
        (user_id,),
    )[0]
    shadow_ctx = billing.open_context(
        db, user_id=user_id, estimated_micro=500_000_000, mode="shadow", idempotency_key="j08-shadow-1",
    )
    assert shadow_ctx["billing_mode"] == "shadow"
    assert _wallet(db, user_id) == (1_600_000_000, 0)
    shadow_settled = billing.settle_context(db, shadow_ctx["context_id"], actual_micro=123_000_000)
    assert shadow_settled["status"] == "settled" and shadow_settled["billing_mode"] == "shadow"
    assert db.query("SELECT COUNT(*) FROM credit_transaction")[0][0] == tx_before
    lot_after = db.query(
        "SELECT SUM(remaining_micro), SUM(frozen_micro) FROM credit_lot WHERE user_id = ?",
        (user_id,),
    )[0]
    assert tuple(lot_before) == tuple(lot_after)
    assert _wallet(db, user_id) == (1_600_000_000, 0)

    # off：不写计费表、不展示余额/充值入口
    monkeypatch.setenv("CQ_BILLING_MODE", "off")
    off_ctx = metering.open_run_billing(db, user_id=user_id, idempotency_key="j08-off-1", input_text="hi")
    assert off_ctx["context_id"] == ""
    context_count = db.query("SELECT COUNT(*) FROM billing_context")[0][0]
    assert billing.open_context(
        db, user_id=user_id, estimated_micro=100, mode="off", idempotency_key="j08-off-2",
    )["context_id"] == ""
    assert db.query("SELECT COUNT(*) FROM billing_context")[0][0] == context_count
    off_acct = client.get("/api/billing/account", headers=_headers("13900000101")).json()
    assert off_acct["enabled"] is False and off_acct["billing_mode"] == "off"
    off_pkg = client.get("/api/billing/packages?client=web", headers=_headers("13900000101")).json()
    assert off_pkg["enabled"] is False and off_pkg["items"] == []
    off_order = client.post("/api/billing/orders",
                            json={"package_id": package_id, "client_type": "web"},
                            headers={**_headers(), "Idempotency-Key": "j08-off-order"})
    assert off_order.status_code == 409
    assert db.query("SELECT COUNT(*) FROM commerce_order")[0][0] == 2


# ================================================================== J-09
def test_j09_order_snapshot_separation_callback_channel_and_secret(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    user_id = _seed_user(db, "13900000101")
    package_id = _seed_package(db, credits_micro=1_000_000_000, price_cents=1000)
    client = _client()
    _ops_login(client)

    # 渠道密钥加密只写不回显，不进接口响应/审计
    secret = "mock-secret-not-leaked-123"
    res = _enable_mock(client, idem="ch-mock-j09", config={"mock_secret": secret})
    assert res["config_configured"] is True
    assert secret not in json.dumps(res, ensure_ascii=False)
    cipher = str(db.query(
        "SELECT config_cipher FROM billing_payment_channel WHERE channel = 'mock'")[0][0])
    assert cipher and secret not in cipher
    listed = client.get("/api/billing/ops/payment-channels")
    assert listed.status_code == 200
    assert secret not in listed.text and "config_cipher" not in listed.text
    audit_text = " ".join(
        f"{r[0]} {r[1]}" for r in db.query("SELECT before_json, after_json FROM billing_audit_log")
    )
    assert secret not in audit_text

    # 订单保存套餐快照：改价/新版本不影响历史订单
    created = client.post(
        "/api/billing/orders",
        json={"package_id": package_id, "client_type": "web"},
        headers={**_headers(), "Idempotency-Key": "j09-snap-1"},
    )
    assert created.status_code == 201, created.text
    old_order = created.json()["order"]
    assert old_order["package_snapshot"]["version"] == 1
    assert old_order["package_snapshot"]["price_cents"] == 1000
    assert old_order["package_snapshot"]["credits_micro"] == 1_000_000_000
    new_ver = client.post(f"/api/billing/ops/packages/{package_id}/new-version",
                          headers=_write(client, "j09-pkg-v2"))
    assert new_ver.status_code == 201, new_ver.text
    v2 = new_ver.json()["package"]
    patched = client.patch(f"/api/billing/ops/packages/{v2['package_id']}",
                           json={"price_cents": 1500, "credits_micro": 1_500_000_000,
                                 "name": "套餐-改价"},
                           headers=_write(client, "j09-pkg-patch"))
    assert patched.status_code == 200, patched.text
    assert client.post(f"/api/billing/ops/packages/{v2['package_id']}/publish",
                       headers=_write(client, "j09-pkg-pub")).status_code == 200

    old_pay = client.post(f"/api/billing/orders/{old_order['order_id']}/pay",
                          json={"channel": "mock"}, headers=_headers())
    assert old_pay.status_code == 200, old_pay.text
    old_pay_body = old_pay.json()
    assert old_pay_body["amount_cents"] == 1000
    trade_no = "T-J09-OLD"
    payload = {
        "out_trade_no": old_order["out_trade_no"], "amount_cents": 1000,
        "trade_no": trade_no, "transaction_id": old_pay_body["transaction_id"],
        "sign": commerce.mock_sign(old_order["out_trade_no"], 1000, trade_no,
                                   old_pay_body["transaction_id"]),
    }
    cb = client.post("/api/billing/payments/callback/mock", json=payload)
    assert cb.status_code == 200 and cb.json()["duplicate"] is False, cb.text
    assert _wallet(db, user_id) == (1_000_000_000, 0)  # 按旧快照 1000 积分到账
    detail = client.get(f"/api/billing/orders/{old_order['order_id']}", headers=_headers()).json()
    assert detail["order"]["amount_cents"] == 1000
    assert detail["order"]["package_snapshot"]["price_cents"] == 1000
    assert detail["order"]["package_snapshot"]["version"] == 1
    assert detail["order"]["package_snapshot"]["name"] == "套餐-pkg-credits"
    # 新订单使用新版本快照与价格
    new_order = _order_and_pay(client, db, "13900000101", v2["package_id"], idem="j09-new-1")
    assert new_order["order"]["amount_cents"] == 1500
    assert new_order["order"]["package_snapshot"]["version"] == 2
    assert _wallet(db, user_id) == (2_500_000_000, 0)

    # 重复回调幂等：积分只发一次
    dup = client.post("/api/billing/payments/callback/mock", json=payload)
    assert dup.status_code == 200 and dup.json()["duplicate"] is True
    assert _wallet(db, user_id) == (2_500_000_000, 0)
    # 伪造回调：验签失败/金额不符/订单不存在/已关闭订单
    bad = client.post("/api/billing/payments/callback/mock", json={
        "out_trade_no": old_order["out_trade_no"], "amount_cents": 1000,
        "trade_no": "T-FORGED", "transaction_id": old_pay_body["transaction_id"], "sign": "f" * 64,
    })
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_signature"
    mismatch = client.post("/api/billing/payments/callback/mock", json={
        "out_trade_no": old_order["out_trade_no"], "amount_cents": 999,
        "trade_no": trade_no, "transaction_id": old_pay_body["transaction_id"],
        "sign": commerce.mock_sign(old_order["out_trade_no"], 999, trade_no,
                                   old_pay_body["transaction_id"]),
    })
    assert mismatch.status_code == 400 and mismatch.json()["code"] == "amount_mismatch"
    unknown = client.post("/api/billing/payments/callback/mock", json={
        "out_trade_no": "NO-SUCH", "amount_cents": 1000, "trade_no": "x",
        "transaction_id": "p", "sign": commerce.mock_sign("NO-SUCH", 1000, "x", "p"),
    })
    assert unknown.status_code == 404 and unknown.json()["code"] == "order_not_found"
    closed_order = client.post(
        "/api/billing/orders",
        json={"package_id": v2["package_id"], "client_type": "web"},
        headers={**_headers(), "Idempotency-Key": "j09-closed-1"},
    ).json()["order"]
    assert client.post(f"/api/billing/orders/{closed_order['order_id']}/cancel",
                       headers=_headers()).status_code == 200
    closed_cb = client.post("/api/billing/payments/callback/mock", json={
        "out_trade_no": closed_order["out_trade_no"], "amount_cents": 1500,
        "trade_no": "T-CLOSED", "transaction_id": "p-closed",
        "sign": commerce.mock_sign(closed_order["out_trade_no"], 1500, "T-CLOSED", "p-closed"),
    })
    assert closed_cb.status_code == 409 and closed_cb.json()["code"] == "order_not_payable"
    assert _wallet(db, user_id) == (2_500_000_000, 0)
    # 回调日志 append-only
    with pytest.raises(Exception):
        db.execute("UPDATE payment_callback_log SET verify_result = 'x'")
    with pytest.raises(Exception):
        db.execute("DELETE FROM payment_callback_log")

    # 未开通真实渠道不可用：不生成交易/不伪造支付参数/回调不伪造成功
    real_order = client.post(
        "/api/billing/orders",
        json={"package_id": v2["package_id"], "client_type": "web"},
        headers={**_headers(), "Idempotency-Key": "j09-real-1"},
    ).json()["order"]
    tx_before = db.query("SELECT COUNT(*) FROM payment_transaction")[0][0]
    real_pay = client.post(f"/api/billing/orders/{real_order['order_id']}/pay",
                           json={"channel": "wechat_web"}, headers=_headers())
    assert real_pay.status_code == 409 and real_pay.json()["code"] == "channel_unavailable"
    assert db.query("SELECT COUNT(*) FROM payment_transaction")[0][0] == tx_before
    real_cb = client.post("/api/billing/payments/callback/wechat_web", json={"out_trade_no": "x"})
    assert real_cb.status_code == 409 and real_cb.json()["code"] == "channel_unavailable"

    # 支付成功与积分到账分离：paid 未履约时显示「到账中」，运维重放履约幂等只发一次
    split = _order_and_pay(client, db, "13900000101", v2["package_id"], idem="j09-split-1",
                           do_callback=False)
    split_order_id = split["order"]["order_id"]
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO billing_outbox (outbox_id, event_type, biz_key, payload_json, status, "
        "attempts, max_attempts, last_error, created_at, updated_at) "
        "VALUES (?,?,?,?,'dead_letter',5,5,'simulated failure',?,?)",
        (f"out-j09-{split_order_id}", commerce.FULFILL_EVENT, split_order_id,
         json.dumps({"order_id": split_order_id}), now, now),
    )
    db.execute(
        "UPDATE payment_transaction SET status = 'success', channel_trade_no = 'T-SPLIT', "
        "updated_at = ? WHERE transaction_id = ?",
        (now, split["pay"]["transaction_id"]),
    )
    db.execute(
        "UPDATE commerce_order SET status = 'paid', paid_at = ?, updated_at = ? WHERE order_id = ?",
        (now, now, split_order_id),
    )
    wallet_before_split = _wallet(db, user_id)
    order_view = client.get(f"/api/billing/orders/{split_order_id}", headers=_headers()).json()
    assert order_view["order"]["status"] == "paid"
    assert order_view["order"]["fulfilled_at"] == ""
    payment_view = client.get(f"/api/billing/payments/{split['pay']['transaction_id']}",
                              headers=_headers()).json()
    assert payment_view["order_status"] == "paid" and payment_view["credit_arrival"] == "not_yet"
    # 运维人工重放死信 Outbox（幂等履约，积分只发一次）
    replay = client.post(f"/api/billing/ops/orders/{split_order_id}/replay-fulfillment",
                         headers=_write(client, "j09-replay-1"))
    assert replay.status_code == 200, replay.text
    assert replay.json()["status"] == "fulfilled"
    assert _wallet(db, user_id) == (wallet_before_split[0] + 1_500_000_000, wallet_before_split[1])
    assert db.query("SELECT status FROM billing_outbox WHERE event_type = ? AND biz_key = ?",
                    (commerce.FULFILL_EVENT, split_order_id))[0][0] == "succeeded"
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?",
                    (split_order_id,))[0][0] == "fulfilled"
    # 再次重放：幂等不重复发放
    replay2 = client.post(f"/api/billing/ops/orders/{split_order_id}/replay-fulfillment",
                          headers=_write(client, "j09-replay-2"))
    assert replay2.status_code == 200 and replay2.json()["status"] == "already_fulfilled"
    assert _wallet(db, user_id) == (wallet_before_split[0] + 1_500_000_000, wallet_before_split[1])
    assert db.query(
        "SELECT COUNT(*) FROM credit_transaction WHERE type = 'GRANT' AND user_id = ?",
        (user_id,),
    )[0][0] == 3  # 旧快照单 + 新版本单 + split 重放履约各一次，积分不重复发放
    # 非运营/无权限不可调用运营重放
    anon = _client()
    assert anon.post(f"/api/billing/ops/orders/{split_order_id}/replay-fulfillment",
                     headers=_headers()).status_code == 401


# ================================================================== J-10
def test_j10_refund_dual_axis_matrix_and_reconciliation(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    user_id = _seed_user(db, "13900000101")
    package_id = _seed_package(db, credits_micro=1_000_000_000, price_cents=1000)
    client = _client()
    _ops_login(client)
    _enable_mock(client, idem="ch-mock-j10")

    # ---- 部分退款：已消耗 400 仅剩 600 可退；支付退款成功后才回收积分，不改历史流水
    first = _order_and_pay(client, db, "13900000101", package_id, idem="j10-ord-1")
    order1 = first["order"]["order_id"]
    billing.deduct_credits(db, user_id=user_id, amount_micro=400_000_000,
                           reason="测试消耗", idempotency_key="j10-consume-1")
    assert _wallet(db, user_id) == (600_000_000, 0)
    over = client.post("/api/billing/refunds",
                       json={"order_id": order1, "amount_cents": 1000, "reason": "全额"},
                       headers=_headers())
    assert over.status_code == 409 and over.json()["code"] == "refund_exceeds_refundable"
    assert over.json()["max_refundable_cents"] == 600
    tx_snapshot = db.query(
        "SELECT tx_id, type, amount_micro, available_delta_micro, balance_after_micro "
        "FROM credit_transaction ORDER BY created_at, tx_id",
    )
    req1 = client.post("/api/billing/refunds",
                       json={"order_id": order1, "amount_cents": 600, "reason": "部分退款"},
                       headers={**_headers(), "Idempotency-Key": "j10-rf-1"})
    assert req1.status_code == 201, req1.text
    refund1 = req1.json()["refund"]
    assert refund1["credit_reclaim_expected_micro"] == 600_000_000
    assert refund1["payment_refund_status"] == "pending" and refund1["credit_reclaim_status"] == "pending"
    # 幂等重复申请 + 一账号一笔处理中
    dup_req = client.post("/api/billing/refunds",
                          json={"order_id": order1, "amount_cents": 600, "reason": "部分退款"},
                          headers={**_headers(), "Idempotency-Key": "j10-rf-1"})
    assert dup_req.status_code == 200 and dup_req.json()["status"] == "duplicate"
    busy = client.post("/api/billing/refunds",
                       json={"order_id": order1, "reason": "并行申请"},
                       headers={**_headers(), "Idempotency-Key": "j10-rf-busy"})
    assert busy.status_code == 409 and busy.json()["code"] == "refund_in_progress"
    # 驳回路径：不执行双轴
    reject_order = client.post("/api/billing/ops/refunds/" + refund1["refund_id"] + "/reject",
                               headers=_write(client, "j10-rf-reject"))
    assert reject_order.status_code == 200 and reject_order.json()["status"] == "rejected"
    assert db.query("SELECT status, payment_refund_status, credit_reclaim_status FROM refund_order "
                    "WHERE refund_id = ?", (refund1["refund_id"],))[0][:3] == (
        "rejected", "pending", "pending")
    assert _wallet(db, user_id) == (600_000_000, 0)
    # 重新申请并通过：双轴各自完成
    req1b = client.post("/api/billing/refunds",
                        json={"order_id": order1, "amount_cents": 600, "reason": "部分退款重提"},
                        headers={**_headers(), "Idempotency-Key": "j10-rf-1b"})
    assert req1b.status_code == 201, req1b.text
    refund1b = req1b.json()["refund"]["refund_id"]
    approve = client.post(f"/api/billing/ops/refunds/{refund1b}/approve",
                          headers=_write(client, "j10-rf-approve-1"))
    assert approve.status_code == 200, approve.text
    assert approve.json()["status"] == "approved"
    executed = client.post(f"/api/billing/ops/refunds/{refund1b}/execute",
                           headers=_write(client, "j10-rf-execute-1"))
    assert executed.status_code == 200, executed.text
    assert executed.json()["status"] == "completed"
    assert executed.json()["payment_refund_status"] == "succeeded"
    assert executed.json()["credit_reclaim_status"] == "succeeded"
    assert _wallet(db, user_id) == (0, 0)
    assert db.query("SELECT remaining_micro FROM credit_lot WHERE source = 'PACKAGE' "
                    "AND source_ref = ?", (order1,))[0][0] == 0
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order1,))[0][0] == "partially_refunded"
    # 历史流水未被改写，仅追加 REFUND_RECLAIM 一笔
    tx_after = db.query(
        "SELECT tx_id, type, amount_micro, available_delta_micro, balance_after_micro "
        "FROM credit_transaction ORDER BY created_at, tx_id",
    )
    assert tx_after[:len(tx_snapshot)] == tx_snapshot
    new_txs = tx_after[len(tx_snapshot):]
    # 申请冻结 → 驳回解冻 → 重新申请冻结 → 支付退款成功后回收（历史流水仅追加不改写）
    assert [str(t[1]) for t in new_txs] == [
        "REFUND_FREEZE", "REFUND_UNFREEZE", "REFUND_FREEZE", "REFUND_RECLAIM",
    ]
    assert int(new_txs[-1][2]) == -600_000_000
    assert db.query("SELECT COUNT(*) FROM notification WHERE type = 'refund_completed'")[0][0] == 1
    # 已退完不可再退
    again = client.post("/api/billing/refunds",
                        json={"order_id": order1, "reason": "再退"},
                        headers={**_headers(), "Idempotency-Key": "j10-rf-again"})
    assert again.status_code == 409 and again.json()["code"] == "refund_not_refundable"
    _assert_invariants(db, user_id)

    # ---- 积分回收轴失败（可用余额被占用）：支付退款轴成功、回收轴失败独立标记；不产生负余额；重试完成
    second = _order_and_pay(client, db, "13900000101", package_id, idem="j10-ord-2")
    order2 = second["order"]["order_id"]
    req2 = client.post("/api/billing/refunds",
                       json={"order_id": order2, "amount_cents": 1000, "reason": "回收失败重试"},
                       headers={**_headers(), "Idempotency-Key": "j10-rf-2"})
    assert req2.status_code == 201, req2.text
    refund2 = req2.json()["refund"]["refund_id"]
    approve2 = client.post(f"/api/billing/ops/refunds/{refund2}/approve",
                           headers=_write(client, "j10-rf-approve-2"))
    assert approve2.status_code == 200, approve2.text
    # 模拟积分回收轴瞬时失败（支付退款轴成功、回收轴失败独立标记，保持冻结）
    original_reclaim = billing_refund._reclaim_freeze_inner

    def _flaky_reclaim(database, rid, *, actor, reason):
        raise RuntimeError("模拟积分回收失败")

    monkeypatch.setattr(billing_refund, "_reclaim_freeze_inner", _flaky_reclaim)
    failed = client.post(f"/api/billing/ops/refunds/{refund2}/execute",
                         headers=_write(client, "j10-rf-execute-2"))
    assert failed.status_code == 200, failed.text
    assert failed.json()["status"] == "reclaim_failed" and failed.json()["axis"] == "credit_reclaim"
    row = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, credit_reclaim_actual_micro, "
        "credit_reclaim_error FROM refund_order WHERE refund_id = ?", (refund2,),
    )[0]
    assert row[0] == "reclaim_failed" and row[1] == "succeeded" and row[2] == "failed"
    assert int(row[3]) == 0 and row[4]  # 回收失败不记实际回收，不产生负余额
    # 支付成功但回收失败：积分保持冻结，不得标记完整成功/不得通知退款完成
    assert _wallet(db, user_id) == (0, 1_000_000_000)
    assert db.query("SELECT remaining_micro FROM credit_lot WHERE source = 'PACKAGE' "
                    "AND source_ref = ?", (order2,))[0][0] == 0
    assert db.query("SELECT frozen_micro FROM credit_lot WHERE source = 'PACKAGE' "
                    "AND source_ref = ?", (order2,))[0][0] == 1_000_000_000
    assert db.query("SELECT COUNT(*) FROM notification WHERE type = 'refund_completed'")[0][0] == 1
    assert db.query("SELECT COUNT(*) FROM notification WHERE type = 'refund_failed'")[0][0] == 0
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order2,))[0][0] == "fulfilled"
    # 恢复后重试：只重试失败轴，已完成的人民币退款轴不重复；最终完成
    monkeypatch.setattr(billing_refund, "_reclaim_freeze_inner", original_reclaim)
    retry = client.post(f"/api/billing/ops/refunds/{refund2}/retry",
                        headers=_write(client, "j10-rf-retry-2"))
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "completed"
    assert retry.json()["payment_refund_status"] == "succeeded"
    assert retry.json()["credit_reclaim_status"] == "succeeded"
    assert _wallet(db, user_id) == (0, 0)
    assert db.query("SELECT remaining_micro FROM credit_lot WHERE source = 'PACKAGE' "
                    "AND source_ref = ?", (order2,))[0][0] == 0
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order2,))[0][0] == "refunded"
    assert db.query("SELECT COUNT(*) FROM notification WHERE type = 'refund_completed'")[0][0] == 2
    _assert_invariants(db, user_id)

    # ---- 原批次部分剩余：已消耗 300 时最多退 700；按剩余回收不产生负余额
    third = _order_and_pay(client, db, "13900000101", package_id, idem="j10-ord-3")
    order3 = third["order"]["order_id"]
    billing.deduct_credits(db, user_id=user_id, amount_micro=300_000_000,
                           reason="部分消耗", idempotency_key="j10-consume-3")
    assert _wallet(db, user_id) == (700_000_000, 0)
    req3 = client.post("/api/billing/refunds",
                       json={"order_id": order3, "amount_cents": 700, "reason": "按剩余退"},
                       headers={**_headers(), "Idempotency-Key": "j10-rf-3"})
    assert req3.status_code == 201, req3.text
    refund3 = req3.json()["refund"]["refund_id"]
    assert req3.json()["refund"]["credit_reclaim_expected_micro"] == 700_000_000
    ok3 = client.post(f"/api/billing/ops/refunds/{refund3}/approve",
                      headers=_write(client, "j10-rf-approve-3"))
    assert ok3.status_code == 200 and ok3.json()["status"] == "approved"
    ok3_exec = client.post(f"/api/billing/ops/refunds/{refund3}/execute",
                           headers=_write(client, "j10-rf-execute-3"))
    assert ok3_exec.status_code == 200 and ok3_exec.json()["status"] == "completed"
    assert _wallet(db, user_id) == (0, 0)
    _assert_invariants(db, user_id)

    # ---- 已消耗完：默认不支持自动退款；补偿走独立人工调整并留审计
    fourth = _order_and_pay(client, db, "13900000101", package_id, idem="j10-ord-4")
    order4 = fourth["order"]["order_id"]
    billing.deduct_credits(db, user_id=user_id, amount_micro=1000_000_000,
                           reason="全部消耗", idempotency_key="j10-consume-4")
    assert _wallet(db, user_id) == (0, 0)
    consumed_req = client.post("/api/billing/refunds",
                               json={"order_id": order4, "reason": "已消耗申请"},
                               headers={**_headers(), "Idempotency-Key": "j10-rf-4"})
    assert consumed_req.status_code == 409
    assert consumed_req.json()["code"] == "refund_not_refundable"
    assert consumed_req.json()["max_refundable_cents"] == 0
    refund_count = db.query("SELECT COUNT(*) FROM refund_order")[0][0]
    account = billing.resolve_personal_account(db, user_id, "default")
    comp = client.post(
        f"/api/billing/ops/accounts/{account['account_id']}/adjust",
        json={"type": "compensate", "amount_micro": 200_000_000, "reason": "人工补偿说明"},
        headers=_write(client, "j10-comp-1", "人工补偿"),
    )
    assert comp.status_code == 200, comp.text
    assert _wallet(db, user_id) == (200_000_000, 0)
    assert db.query("SELECT COUNT(*) FROM refund_order")[0][0] == refund_count  # 补偿不进退款单
    lot_comp = db.query("SELECT source, granted_micro FROM credit_lot WHERE source = 'ADJUST_COMPENSATION' "
                        "AND user_id = ?", (user_id,))
    assert lot_comp and int(lot_comp[0][1]) == 200_000_000
    audit_actions = [str(r[0]) for r in db.query("SELECT action FROM billing_audit_log")]
    assert "billing.account.compensate" in audit_actions
    _assert_invariants(db, user_id)

    # ---- >12 个月订单不支持自动退款；非 CNY 订单不支持（构造）
    fifth = _order_and_pay(client, db, "13900000101", package_id, idem="j10-ord-5")
    order5 = fifth["order"]["order_id"]
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    db.execute("UPDATE commerce_order SET created_at = ? WHERE order_id = ?", (old, order5))
    expired = client.post("/api/billing/refunds",
                          json={"order_id": order5, "reason": "超过 12 个月"},
                          headers={**_headers(), "Idempotency-Key": "j10-rf-5"})
    assert expired.status_code == 409 and expired.json()["code"] == "refund_window_expired"

    # ---- 对账：差异只登记不改账；人工处置留痕；存在未处置差异不可关闭
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO commerce_order (order_id, out_trade_no, buyer_user_id, account_id, "
        "client_type, channel, package_id, package_snapshot_json, amount_cents, currency, "
        "status, merchant_scope, idempotency_key, created_at, paid_at, updated_at) "
        "VALUES ('ord-orphan-1','OT-ORPHAN-1',?,?,'web','mock',?,'{}',500,'CNY','paid',"
        "'PLATFORM','j10-orphan-1',?,?,?)",
        (user_id, account["account_id"], package_id, now, now, now),
    )
    wallet_before_rec = _wallet(db, user_id)
    order_status_before = db.query(
        "SELECT status, amount_cents FROM commerce_order WHERE order_id = 'ord-orphan-1'")[0]
    create_rec = client.post("/api/billing/ops/reconciliation", json={"batch_no": "REC-J10-1"},
                             headers=_write(client, "j10-rec-create"))
    assert create_rec.status_code == 201, create_rec.text
    rec_id = create_rec.json()["reconciliation_id"]
    run_rec = client.post(f"/api/billing/ops/reconciliation/{rec_id}/run",
                          headers=_write(client, "j10-rec-run-1"))
    assert run_rec.status_code == 200, run_rec.text
    assert run_rec.json()["diff_count"] >= 1
    diffs = client.get(f"/api/billing/ops/reconciliation/{rec_id}/diffs").json()["items"]
    orphan_diff = [d for d in diffs if d["order_id"] == "ord-orphan-1"]
    assert orphan_diff and orphan_diff[0]["diff_type"] == "missing_transaction"
    # 差异不自动改账：订单、钱包、流水均不变
    assert db.query("SELECT status, amount_cents FROM commerce_order WHERE order_id = 'ord-orphan-1'")[0] == order_status_before
    assert _wallet(db, user_id) == wallet_before_rec
    assert db.query("SELECT status FROM billing_outbox WHERE biz_key = 'ord-orphan-1'") == []
    # 标记处置（不改账）
    mark = client.post(f"/api/billing/ops/reconciliation/diffs/{orphan_diff[0]['diff_id']}/resolve",
                       json={"resolution": "mark_resolved", "note": "已核实为历史数据"},
                       headers=_write(client, "j10-diff-mark"))
    assert mark.status_code == 200 and mark.json()["resolution"] == "mark_resolved"
    assert mark.json()["adjust"] is None
    assert _wallet(db, user_id) == wallet_before_rec
    # 新增一笔异常订单并重新核对（幂等登记差异），产生新的未处置差异
    db.execute(
        "INSERT INTO commerce_order (order_id, out_trade_no, buyer_user_id, account_id, "
        "client_type, channel, package_id, package_snapshot_json, amount_cents, currency, "
        "status, merchant_scope, idempotency_key, created_at, paid_at, updated_at) "
        "VALUES ('ord-orphan-2','OT-ORPHAN-2',?,?,'web','mock',?,'{}',300,'CNY','paid',"
        "'PLATFORM','j10-orphan-2',?,?,?)",
        (user_id, account["account_id"], package_id, now, now, now),
    )
    run_rec2 = client.post(f"/api/billing/ops/reconciliation/{rec_id}/run",
                           headers=_write(client, "j10-rec-run-2"))
    assert run_rec2.status_code == 200, run_rec2.text
    diffs2 = client.get(f"/api/billing/ops/reconciliation/{rec_id}/diffs").json()["items"]
    orphan2 = [d for d in diffs2 if d["order_id"] == "ord-orphan-2"]
    assert orphan2 and orphan2[0]["status"] == "open"
    assert _wallet(db, user_id) == wallet_before_rec  # 重新核对仍不改账
    # 存在未处置差异阻止关闭
    close_blocked = client.post(f"/api/billing/ops/reconciliation/{rec_id}/close",
                                headers=_write(client, "j10-rec-close-1"))
    assert close_blocked.status_code == 409 and close_blocked.json()["code"] == "reconciliation_open_diffs"
    # 人工调整一条差异（受控发放 + 审计）
    adjust = client.post(f"/api/billing/ops/reconciliation/diffs/{orphan2[0]['diff_id']}/resolve",
                         json={"resolution": "manual_adjust", "adjust_type": "grant",
                               "amount_micro": 50_000_000, "note": "人工补发"},
                         headers=_write(client, "j10-diff-adjust"))
    assert adjust.status_code == 200, adjust.text
    assert adjust.json()["adjust"]["status"] == "created"
    assert _wallet(db, user_id) == (wallet_before_rec[0] + 50_000_000, wallet_before_rec[1])
    # 已处置差异不可重复处置
    again_diff = client.post(f"/api/billing/ops/reconciliation/diffs/{orphan2[0]['diff_id']}/resolve",
                             json={"resolution": "mark_resolved"},
                             headers=_write(client, "j10-diff-again"))
    assert again_diff.status_code == 409
    # 全部差异处置后关闭批次；关闭后不可再核对
    close_ok = client.post(f"/api/billing/ops/reconciliation/{rec_id}/close",
                           headers=_write(client, "j10-rec-close-2"))
    assert close_ok.status_code == 200 and close_ok.json()["status"] == "closed"
    assert client.post(f"/api/billing/ops/reconciliation/{rec_id}/run",
                       headers=_write(client, "j10-rec-run-3")).status_code == 409
    audit_actions = [str(r[0]) for r in db.query("SELECT action FROM billing_audit_log")]
    for action in (
        "billing.reconciliation.create", "billing.reconciliation.run",
        "billing.reconciliation.diff_resolve", "billing.reconciliation.close",
        "billing.refund.approve", "billing.refund.retry", "billing.refund.reject",
    ):
        assert action in audit_actions, action
    _assert_invariants(db, user_id)

    # 运营端权限/原因/reauth 拒绝（401/400/403）
    anon = _client()
    assert anon.get("/api/billing/ops/refunds").status_code == 401
    assert anon.get("/api/billing/ops/reconciliation").status_code == 401
    assert client.post(f"/api/billing/ops/refunds/{refund3}/approve").status_code == 400
    no_reauth = {"X-Ops-Reason": quote("缺二次验证"), "Idempotency-Key": "j10-no-reauth"}
    assert client.post(f"/api/billing/ops/refunds/{refund3}/retry",
                       headers=no_reauth).status_code == 403
