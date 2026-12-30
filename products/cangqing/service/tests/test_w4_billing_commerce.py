"""W4 批 3 专项测试：B5-3 交易闭环（migration 079）。

覆盖：套餐版本/上架快照、mock 测试替身充值到账与回调验签/金额/幂等、
充值后消耗耗尽 quota_exhausted、off 不写 / shadow 不写账、渠道资质未就绪
不可启用且密钥加密不回显、退款双轴与规则（已消耗比例、12 个月窗口、
一账号一笔处理中、负余额保护、失败重试）、对账差异登记不改账/关闭需处置、
会员/签到/注册赠送运营端配置化、注销期满清理保留财务与 Core。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import billing, billing_commerce as commerce, billing_metering as metering
from cangqing_product.billing import create_billing_router
from cangqing_product.billing_commerce import create_billing_commerce_router
from cangqing_product.consumer_auth import create_consumer_auth_router
from cangqing_product.notifications import emit_notification
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.storage.db import Database

COMMERCE_TABLES = (
    "billing_package", "billing_subscription", "commerce_order", "payment_transaction",
    "payment_callback_log", "refund_order", "payment_reconciliation",
    "payment_reconciliation_diff", "billing_payment_channel", "user_checkin",
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w4b3.db")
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


def _client(*, with_auth: bool = False) -> TestClient:
    app = FastAPI()
    app.include_router(create_ops_router())
    if with_auth:
        app.include_router(create_consumer_auth_router())
    app.include_router(create_billing_router())
    app.include_router(create_billing_commerce_router())
    # ops_center 的计费占位兜底路由须排在真实计费路由之后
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
    status: str = "on_sale", clients: str = '["web","miniapp"]',
) -> str:
    package_id = f"pkg-{code}"
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO billing_package (package_id, code, version, name, type, description, "
        "price_cents, currency, credits_micro, validity_days, member_days, purchase_limit, "
        "purchase_limit_window_days, benefits_json, applicable_clients_json, sort_order, "
        "status, created_by, created_at, updated_at) "
        "VALUES (?,?,1,?,?,'',?,'CNY',?,?,?,0,0,'{}',?,0,?,'test',?,?)",
        (package_id, code, f"套餐-{code}", type_, price_cents, credits_micro,
         validity_days, member_days, clients, status, now, now),
    )
    return package_id


def _ops_login(client: TestClient) -> None:
    resp = client.post("/api/ops/auth/login",
                       json={"username": "opsadmin", "password": "OpsPass123"})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str, reason: str = "W4 批3 测试") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": "OpsPass123"})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def _enable_mock(client: TestClient, *, config: dict | None = None, idem: str = "ch-mock-1",
                 reason: str = "开启测试替身") -> dict:
    body: dict = {"enabled": True, "change_note": "非生产验证"}
    if config is not None:
        body["config"] = config
    resp = client.put("/api/billing/ops/payment-channels/mock", json=body,
                      headers=_write(client, idem, reason))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _wallet(db, user_id: str) -> tuple[int, int]:
    rows = db.query("SELECT available_micro, frozen_micro FROM credit_wallet WHERE user_id = ?",
                    (user_id,))
    return (int(rows[0][0]), int(rows[0][1])) if rows else (0, 0)


def _recharge(client: TestClient, db, phone: str, package_id: str, *, idem: str = "ord-1",
              user_id: str = "") -> dict:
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
    return {"order": order, "pay": pay, "payload": payload, "callback": callback.json(),
            "user_id": user_id or f"u-{phone}"}


def _seed_pricing(db, *, base: int = 100) -> None:
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO pricing_version (pricing_version_id, version_no, base_tokens_per_credit, "
        "rounding_mode, status, effective_at, created_at) VALUES ('pv1',1,?,'ceil','active',?,?)",
        (base, now, now),
    )


# ------------------------------------------------------------------ 迁移/套餐
def test_migration_079_package_versioning_and_order_snapshot(db, monkeypatch):
    assert db.schema_current() is True and "079" in db.applied_versions()
    for name in COMMERCE_TABLES:
        assert name in db.table_names(), name
    channels = {r[0]: (bool(r[1]), bool(r[2])) for r in db.query(
        "SELECT channel, enabled, available FROM billing_payment_channel",
    )}
    assert set(channels) == set(commerce.CHANNELS)
    assert all(enabled is False and available is False for enabled, available in channels.values())
    assert commerce.channel_available(db, "mock") is False

    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    _seed_user(db)
    client = _client()
    _ops_login(client)

    # 写操作鉴权链：缺原因/幂等键/reauth 均拒绝
    assert client.put("/api/billing/ops/payment-channels/mock",
                      json={"enabled": True}).status_code == 400
    assert client.put("/api/billing/ops/payment-channels/mock", json={"enabled": True},
                      headers={"X-Ops-Reason": quote("x")}).status_code == 400
    assert client.put("/api/billing/ops/payment-channels/mock", json={"enabled": True},
                      headers={"X-Ops-Reason": quote("x"),
                               "Idempotency-Key": "k"}).status_code == 403

    # 套餐创建/发布/改价新版本；已发布版本不可改价
    body = {
        "code": "pro-1000", "name": "1000 积分包", "type": "credits",
        "price_cents": 1000, "credits_micro": 1000, "validity_days": 30,
    }
    resp = client.post("/api/billing/ops/packages", json=body,
                       headers=_write(client, "pkg-create-1"))
    assert resp.status_code == 201, resp.text
    v1 = resp.json()["package"]
    assert v1["version"] == 1 and v1["status"] == "draft"
    resp = client.post(f"/api/billing/ops/packages/{v1['package_id']}/publish",
                       headers=_write(client, "pkg-pub-1"))
    assert resp.status_code == 200 and resp.json()["status"] == "on_sale"
    patched = client.patch(f"/api/billing/ops/packages/{v1['package_id']}",
                           json={"price_cents": 999}, headers=_write(client, "pkg-patch-1"))
    assert patched.status_code == 409 and patched.json()["code"] == "package_not_draft"

    # 下单快照绑定 v1（1000 分）
    created = client.post("/api/billing/orders",
                          json={"package_id": v1["package_id"], "client_type": "web"},
                          headers={**_headers(), "Idempotency-Key": "snap-ord-1"})
    assert created.status_code == 201, created.text
    order = created.json()["order"]
    assert order["package_snapshot"]["version"] == 1
    assert order["package_snapshot"]["price_cents"] == 1000
    # 同幂等键重复下单返回同一订单，不重复建单
    dup = client.post("/api/billing/orders",
                      json={"package_id": v1["package_id"], "client_type": "web"},
                      headers={**_headers(), "Idempotency-Key": "snap-ord-1"})
    assert dup.status_code == 200 and dup.json()["status"] == "duplicate"
    assert dup.json()["order"]["order_id"] == order["order_id"]
    assert db.query("SELECT COUNT(*) FROM commerce_order")[0][0] == 1
    # 缺幂等键下单 400
    assert client.post("/api/billing/orders",
                       json={"package_id": v1["package_id"], "client_type": "web"},
                       headers=_headers()).status_code == 400

    # 改价：复制新版本，编辑草稿并发布，旧版本自动下架
    new_ver = client.post(f"/api/billing/ops/packages/{v1['package_id']}/new-version",
                          headers=_write(client, "pkg-ver-2"))
    assert new_ver.status_code == 201, new_ver.text
    v2 = new_ver.json()["package"]
    assert v2["version"] == 2 and v2["status"] == "draft"
    patched2 = client.patch(f"/api/billing/ops/packages/{v2['package_id']}",
                            json={"price_cents": 1200}, headers=_write(client, "pkg-patch-2"))
    assert patched2.status_code == 200 and patched2.json()["package"]["price_cents"] == 1200
    assert client.post(f"/api/billing/ops/packages/{v2['package_id']}/publish",
                       headers=_write(client, "pkg-pub-2")).status_code == 200
    statuses = dict(db.query("SELECT package_id, status FROM billing_package"))
    assert statuses[v1["package_id"]] == "off_sale" and statuses[v2["package_id"]] == "on_sale"

    # 消费端仅见现售版本；旧订单快照保持 1000 分/版本 1
    listed = client.get("/api/billing/packages?client=web", headers=_headers())
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [p["package_id"] for p in items] == [v2["package_id"]]
    detail = client.get(f"/api/billing/orders/{order['order_id']}", headers=_headers())
    assert detail.status_code == 200
    assert detail.json()["order"]["package_snapshot"]["price_cents"] == 1000
    assert detail.json()["order"]["package_snapshot"]["version"] == 1
    # 非本人不可见
    assert client.get(f"/api/billing/orders/{order['order_id']}",
                      headers=_headers("13900000102")).status_code == 404


# ------------------------------------------------------------------ 充值到账/消耗耗尽
def test_mock_recharge_callback_idempotency_credit_and_exhaustion(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    user_id = _seed_user(db)
    package_id = _seed_package(db)
    client = _client()
    _ops_login(client)

    # 真实渠道资质未就绪不可启用/配置
    real = client.put("/api/billing/ops/payment-channels/wechat_web",
                      json={"enabled": True}, headers=_write(client, "ch-real-1"))
    assert real.status_code == 409 and real.json()["code"] == "channel_unavailable"
    bad_field = client.put("/api/billing/ops/payment-channels/mock",
                           json={"config": {"nope": "x"}},
                           headers=_write(client, "ch-bad-field"))
    assert bad_field.status_code == 400

    # 密钥只写不回显，DB 中为密文
    secret = "super-secret-mock-key"
    res = _enable_mock(client, config={"mock_secret": secret}, idem="ch-mock-enable")
    assert res["enabled"] is True and res["available"] is True
    assert res["config_configured"] is True
    assert secret not in json.dumps(res)
    cipher = db.query("SELECT config_cipher FROM billing_payment_channel WHERE channel = 'mock'")[0][0]
    assert secret not in str(cipher) and len(str(cipher)) > 16
    listed = client.get("/api/billing/ops/payment-channels")
    assert listed.status_code == 200
    assert secret not in listed.text
    assert "config_cipher" not in listed.text
    # 普通消费者不可访问运营渠道接口
    anon = _client()
    assert anon.get("/api/billing/ops/payment-channels", headers=_headers()).status_code == 401

    # 下单 → mock 支付参数 → 回调到账
    created = client.post("/api/billing/orders",
                          json={"package_id": package_id, "client_type": "web"},
                          headers={**_headers(), "Idempotency-Key": "recharge-1"})
    assert created.status_code == 201, created.text
    order = created.json()["order"]
    order_id, out_trade_no, amount = order["order_id"], order["out_trade_no"], order["amount_cents"]
    assert amount == 1000
    pay = client.post(f"/api/billing/orders/{order_id}/pay", json={"channel": "mock"},
                      headers=_headers())
    assert pay.status_code == 200, pay.text
    pay_body = pay.json()
    tx_id = pay_body["transaction_id"]
    assert pay_body["channel"] == "mock" and pay_body["pay_params"]["mock_callback_required"] is True
    # 重复支付复用同一待支付交易
    again_pay = client.post(f"/api/billing/orders/{order_id}/pay", json={"channel": "mock"},
                            headers=_headers())
    assert again_pay.status_code == 200 and again_pay.json()["transaction_id"] == tx_id

    # 验签失败不改订单不写账
    bad_sign = client.post("/api/billing/payments/callback/mock", json={
        "out_trade_no": out_trade_no, "amount_cents": amount,
        "trade_no": "T1", "transaction_id": tx_id, "sign": "0" * 64,
    })
    assert bad_sign.status_code == 400 and bad_sign.json()["code"] == "invalid_signature"
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order_id,))[0][0] != "paid"
    assert _wallet(db, user_id) == (0, 0)
    assert db.query(
        "SELECT verify_result FROM payment_callback_log WHERE verify_result = 'bad_signature'",
    )
    # 金额不符拒绝
    wrong_amt = client.post("/api/billing/payments/callback/mock", json={
        "out_trade_no": out_trade_no, "amount_cents": amount + 1,
        "trade_no": "T1", "transaction_id": tx_id,
        "sign": commerce.mock_sign(out_trade_no, amount + 1, "T1", tx_id),
    })
    assert wrong_amt.status_code == 400 and wrong_amt.json()["code"] == "amount_mismatch"
    assert _wallet(db, user_id) == (0, 0)

    # 正确回调：订单 paid/fulfilled 与 outbox 同事务，积分只发一次
    trade_no = "T-ok-1"
    payload = {
        "out_trade_no": out_trade_no, "amount_cents": amount,
        "trade_no": trade_no, "transaction_id": tx_id,
        "sign": commerce.mock_sign(out_trade_no, amount, trade_no, tx_id),
    }
    ok = client.post("/api/billing/payments/callback/mock", json=payload)
    assert ok.status_code == 200 and ok.json()["code"] == "SUCCESS", ok.text
    assert ok.json()["duplicate"] is False and ok.json()["fulfilled"] is True
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order_id,))[0][0] == "fulfilled"
    assert _wallet(db, user_id) == (1000, 0)
    lot = db.query(
        "SELECT lot_id, granted_micro, remaining_micro, source, source_ref FROM credit_lot "
        "WHERE user_id = ? AND source = 'PACKAGE'", (user_id,),
    )
    assert len(lot) == 1 and lot[0][2] == 1000 and lot[0][4] == order_id
    outbox = db.query("SELECT status FROM billing_outbox WHERE event_type = ? AND biz_key = ?",
                      (commerce.FULFILL_EVENT, order_id))
    assert outbox and outbox[0][0] == "succeeded"
    notes = db.query("SELECT type, title FROM notification WHERE user_id = ?", (user_id,))
    assert any(str(r[0]) == "recharge_succeeded" for r in notes)
    # 重复回调幂等，不重复发积分
    dup = client.post("/api/billing/payments/callback/mock", json=payload)
    assert dup.status_code == 200 and dup.json()["duplicate"] is True
    assert _wallet(db, user_id) == (1000, 0)
    assert db.query("SELECT COUNT(*) FROM credit_transaction WHERE type = 'GRANT'")[0][0] == 1

    # 消费端订单/支付查询（仅本人）
    detail = client.get(f"/api/billing/orders/{order_id}", headers=_headers())
    assert detail.status_code == 200
    assert detail.json()["order"]["status"] == "fulfilled"
    assert detail.json()["payments"][0]["status"] == "success"
    assert detail.json()["refunds"] == []
    assert client.get(f"/api/billing/orders/{order_id}",
                      headers=_headers("13900000102")).status_code == 404
    pay_detail = client.get(f"/api/billing/payments/{tx_id}", headers=_headers())
    assert pay_detail.status_code == 200
    assert pay_detail.json()["order_status"] == "fulfilled"
    assert pay_detail.json()["credit_arrival"] == "fulfilled"
    assert client.get(f"/api/billing/payments/{tx_id}",
                      headers=_headers("13900000102")).status_code == 404

    # 充值后消耗耗尽：预授权超额返回 quota_exhausted，不产生负余额
    _seed_pricing(db, base=100)
    rule = client.put("/api/billing/ops/rules/preauth_safety_factor", json={"value": 1000},
                      headers=_write(client, "rule-safety"))
    assert rule.status_code == 200, rule.text
    opened = metering.open_run_billing(
        db, user_id=user_id, idempotency_key="run-exhaust-1", input_text="x" * 2000,
    )
    assert opened["status"] == "quota_exhausted"
    assert _wallet(db, user_id)[0] >= 0 and _wallet(db, user_id) == (1000, 0)


# ------------------------------------------------------------------ off/shadow/渠道门禁
def test_off_shadow_and_channel_guards(db, monkeypatch):
    user_id = _seed_user(db)
    package_id = _seed_package(db)
    client = _client()
    _ops_login(client)

    # off：所有交易端点明确未开通，不写任何订单/回调/账务
    packages = client.get("/api/billing/packages?client=web", headers=_headers())
    assert packages.status_code == 200
    assert packages.json()["enabled"] is False
    assert packages.json()["billing_mode"] == "off"
    assert client.post("/api/billing/orders",
                       json={"package_id": package_id, "client_type": "web"},
                       headers={**_headers(), "Idempotency-Key": "off-ord"}).status_code == 409
    callback = client.post("/api/billing/payments/callback/mock", json={
        "out_trade_no": "x", "amount_cents": 1, "trade_no": "t", "transaction_id": "p", "sign": "s",
    })
    assert callback.status_code == 409 and callback.json()["code"] == "billing_off"
    assert client.get("/api/billing/member", headers=_headers()).json()["enabled"] is False
    checkin = client.post("/api/billing/checkin", headers=_headers())
    assert checkin.status_code == 409 and checkin.json()["code"] == "checkin_unavailable"
    for table in ("commerce_order", "payment_transaction", "payment_callback_log", "credit_wallet"):
        assert db.query(f"SELECT COUNT(*) FROM {table}")[0][0] == 0, table

    # enforce 但渠道未启用：下单后支付返回 channel_unavailable，不生成虚假支付参数/回调日志
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    created = client.post("/api/billing/orders",
                          json={"package_id": package_id, "client_type": "web"},
                          headers={**_headers(), "Idempotency-Key": "guard-ord-1"})
    assert created.status_code == 201, created.text
    order_id = created.json()["order"]["order_id"]
    blocked = client.post(f"/api/billing/orders/{order_id}/pay", json={"channel": "mock"},
                          headers=_headers())
    assert blocked.status_code == 409 and blocked.json()["code"] == "channel_unavailable"
    assert db.query("SELECT COUNT(*) FROM payment_transaction")[0][0] == 0
    no_channel_cb = client.post("/api/billing/payments/callback/mock", json={
        "out_trade_no": "x", "amount_cents": 1, "trade_no": "t", "transaction_id": "p", "sign": "s",
    })
    assert no_channel_cb.status_code == 409 and no_channel_cb.json()["code"] == "channel_unavailable"
    # 真实渠道回调同样不伪造成功
    real_cb = client.post("/api/billing/payments/callback/wechat_web", json={"anything": True})
    assert real_cb.status_code == 409 and real_cb.json()["code"] == "channel_unavailable"

    # shadow：可走通支付/履约但不写积分账务（不产生真实到账）
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    monkeypatch.setenv("CQ_BILLING_MODE", "shadow")
    _enable_mock(client, idem="ch-mock-shadow")
    res = _recharge(client, db, "13900000101", package_id, idem="shadow-ord-1")
    assert res["callback"]["fulfilled"] is True
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?",
                    (res["order"]["order_id"],))[0][0] == "fulfilled"
    assert db.query("SELECT COUNT(*) FROM credit_transaction")[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM credit_lot")[0][0] == 0
    assert _wallet(db, user_id) == (0, 0)


# ------------------------------------------------------------------ 退款双轴
def test_refund_dual_axis_rules_and_failure_retry(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    user_id = _seed_user(db)
    package_id = _seed_package(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, idem="ch-mock-refund")

    first = _recharge(client, db, "13900000101", package_id, idem="refund-ord-1")
    order_id = first["order"]["order_id"]
    assert _wallet(db, user_id) == (1000, 0)

    # 消耗 400 后仅剩 600 可退；申请金额超过可退金额被拒并返回后端计算的可退金额
    billing.deduct_credits(db, user_id=user_id, amount_micro=400,
                           reason="测试消耗", actor="system:test", idempotency_key="consume-1")
    assert _wallet(db, user_id) == (600, 0)
    too_much = client.post("/api/billing/refunds",
                           json={"order_id": order_id, "amount_cents": 1000, "reason": "全额退"},
                           headers=_headers())
    assert too_much.status_code == 409
    assert too_much.json()["code"] == "refund_exceeds_refundable"
    assert too_much.json()["max_refundable_cents"] == 600

    requested = client.post(
        "/api/billing/refunds",
        json={"order_id": order_id, "amount_cents": 600, "reason": "部分退款"},
        headers={**_headers(), "Idempotency-Key": "rf-1"},
    )
    assert requested.status_code == 201, requested.text
    refund = requested.json()["refund"]
    refund_id = refund["refund_id"]
    assert refund["status"] == "pending_review"
    assert refund["credit_reclaim_expected_micro"] == 600
    assert refund["payment_refund_status"] == "pending"
    assert refund["credit_reclaim_status"] == "pending"
    # 申请即冻结：可用 0、冻结 600
    assert _wallet(db, user_id) == (0, 600)
    # 同幂等键重复申请返回同一退款单；同订单仅允许一笔有效退款申请
    dup = client.post("/api/billing/refunds",
                      json={"order_id": order_id, "amount_cents": 600, "reason": "部分退款"},
                      headers={**_headers(), "Idempotency-Key": "rf-1"})
    assert dup.status_code == 200 and dup.json()["status"] == "duplicate"
    assert dup.json()["refund"]["refund_id"] == refund_id
    second = client.post("/api/billing/refunds",
                         json={"order_id": order_id, "amount_cents": 100, "reason": "再申请"},
                         headers={**_headers(), "Idempotency-Key": "rf-2"})
    assert second.status_code == 409 and second.json()["code"] == "refund_in_progress"

    # 消费者仅能看本人退款单
    assert client.get("/api/billing/refunds", headers=_headers()).json()["total"] == 1
    assert client.get(f"/api/billing/refunds/{refund_id}",
                      headers=_headers("13900000102")).status_code == 404

    # 审核通过 → 执行支付退款 → 积分回收：支付退款成功后才回收，不产生负余额
    approve = client.post(f"/api/billing/ops/refunds/{refund_id}/approve",
                          headers=_write(client, "rf-approve-1"))
    assert approve.status_code == 200, approve.text
    assert approve.json()["status"] == "approved"
    assert _wallet(db, user_id) == (0, 600)
    execute = client.post(f"/api/billing/ops/refunds/{refund_id}/execute",
                          headers=_write(client, "rf-execute-1"))
    assert execute.status_code == 200, execute.text
    result = execute.json()
    assert result["status"] == "completed"
    assert result["payment_refund_status"] == "succeeded"
    assert result["credit_reclaim_status"] == "succeeded"
    assert _wallet(db, user_id) == (0, 0)
    wallet = db.query(
        "SELECT available_micro, lifetime_refund_micro FROM credit_wallet WHERE user_id = ?",
        (user_id,),
    )[0]
    assert int(wallet[1]) == 600
    reclaim_tx = db.query("SELECT amount_micro, type FROM credit_transaction WHERE type = 'REFUND_RECLAIM'")
    assert len(reclaim_tx) == 1 and int(reclaim_tx[0][0]) == -600
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order_id,))[0][0] == "partially_refunded"
    assert db.query("SELECT status, credit_reclaim_actual_micro FROM refund_order WHERE refund_id = ?",
                    (refund_id,))[0][:2] == ("completed", 600)
    assert db.query("SELECT COUNT(*) FROM notification WHERE type = 'refund_completed'")[0][0] == 1
    # 退款单审计已写入
    actions = [str(r[0]) for r in db.query("SELECT action FROM billing_audit_log")]
    assert "billing.refund.approve" in actions and "billing.refund.execute" in actions

    # 已消耗完的订单不可退款
    second_order = _recharge(client, db, "13900000101", package_id, idem="refund-ord-2")
    order2 = second_order["order"]["order_id"]
    billing.deduct_credits(db, user_id=user_id, amount_micro=1000,
                           reason="全部消耗", actor="system:test", idempotency_key="consume-2")
    assert _wallet(db, user_id) == (0, 0)
    consumed_refund = client.post("/api/billing/refunds",
                                  json={"order_id": order2, "reason": "已消耗完申请"},
                                  headers=_headers())
    assert consumed_refund.status_code == 409
    assert consumed_refund.json()["code"] == "refund_not_refundable"
    assert consumed_refund.json()["max_refundable_cents"] == 0

    # 超过 12 个月订单不支持自动退款
    third_order = _recharge(client, db, "13900000101", package_id, idem="refund-ord-3")
    order3 = third_order["order"]["order_id"]
    old = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    db.execute("UPDATE commerce_order SET created_at = ? WHERE order_id = ?", (old, order3))
    expired = client.post("/api/billing/refunds",
                          json={"order_id": order3, "reason": "超期"},
                          headers=_headers())
    assert expired.status_code == 409 and expired.json()["code"] == "refund_window_expired"

    # 支付退款轴失败与重试（独立状态）：关闭 mock 渠道后执行 → 支付轴可恢复失败，积分保持冻结
    fourth = _recharge(client, db, "13900000101", package_id, idem="refund-ord-4")
    order4 = fourth["order"]["order_id"]
    req4 = client.post("/api/billing/refunds",
                       json={"order_id": order4, "amount_cents": 1000, "reason": "失败重试测试"},
                       headers={**_headers(), "Idempotency-Key": "rf-4"})
    assert req4.status_code == 201, req4.text
    refund4 = req4.json()["refund"]["refund_id"]
    disable = client.post("/api/billing/ops/payment-channels/mock/disable",
                          headers=_write(client, "ch-mock-disable"))
    assert disable.status_code == 200 and disable.json()["available"] is False
    approve4 = client.post(f"/api/billing/ops/refunds/{refund4}/approve",
                           headers=_write(client, "rf-4-approve"))
    assert approve4.status_code == 200 and approve4.json()["status"] == "approved"
    failed = client.post(f"/api/billing/ops/refunds/{refund4}/execute",
                         headers=_write(client, "rf-4-execute"))
    assert failed.status_code == 200, failed.text
    assert failed.json()["status"] == "failed"
    assert failed.json()["axis"] == "payment_refund"
    failed_row = db.query(
        "SELECT status, payment_refund_status, credit_reclaim_status, credit_reclaim_actual_micro "
        "FROM refund_order WHERE refund_id = ?", (refund4,),
    )[0]
    assert tuple(failed_row) == ("failed", "failed", "pending", 0)
    # 可恢复失败：支付退款未成功前不回收积分且保持冻结
    assert _wallet(db, user_id) == (1000, 1000)
    # 渠道恢复后重试成功完成双轴（复用原 out_refund_no）
    client.put("/api/billing/ops/payment-channels/mock", json={"enabled": True},
               headers=_write(client, "ch-mock-reenable"))
    retry = client.post(f"/api/billing/ops/refunds/{refund4}/retry",
                        headers=_write(client, "rf-4-retry"))
    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == "completed"
    assert _wallet(db, user_id) == (1000, 0)
    assert db.query("SELECT status FROM commerce_order WHERE order_id = ?", (order4,))[0][0] == "refunded"


# ------------------------------------------------------------------ 对账
def test_reconciliation_diff_no_auto_adjust_and_close_guard(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    user_id = _seed_user(db)
    package_id = _seed_package(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, idem="ch-mock-rec")
    _recharge(client, db, "13900000101", package_id, idem="rec-ord-ok")
    assert _wallet(db, user_id) == (1000, 0)

    # 异常订单：已支付但无成功支付交易（差异只登记，不改订单/不改账）
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO commerce_order (order_id, out_trade_no, buyer_user_id, account_id, "
        "client_type, channel, package_id, package_snapshot_json, amount_cents, currency, "
        "status, merchant_scope, idempotency_key, created_at, paid_at, updated_at) "
        "VALUES ('ord-orphan','OT-ORPHAN',?,?,'web','mock',?,'{}',500,'CNY','paid','PLATFORM',"
        "'rec-ord-orphan',?,?,?)",
        (user_id, "ba-test", package_id, now, now, now),
    )

    create = client.post("/api/billing/ops/reconciliation", json={"batch_no": "REC-W4-1"},
                         headers=_write(client, "rec-create-1"))
    assert create.status_code == 201, create.text
    rec_id = create.json()["reconciliation_id"]
    # 重复批次号 409
    assert client.post("/api/billing/ops/reconciliation", json={"batch_no": "REC-W4-1"},
                       headers=_write(client, "rec-create-dup")).status_code == 409
    # 测试版外部账单导入：空内容返回 400 invalid_import，不伪造导入结果
    empty_import = client.post("/api/billing/ops/reconciliation/import", json={},
                               headers=_write(client, "rec-import-1"))
    assert empty_import.status_code == 400 and empty_import.json()["code"] == "invalid_import"

    run = client.post(f"/api/billing/ops/reconciliation/{rec_id}/run",
                      headers=_write(client, "rec-run-1"))
    assert run.status_code == 200, run.text
    assert run.json()["matched_count"] >= 1 and run.json()["diff_count"] >= 1
    diffs = client.get(f"/api/billing/ops/reconciliation/{rec_id}/diffs")
    assert diffs.status_code == 200
    items = diffs.json()["items"]
    orphan_diff = [d for d in items if d["order_id"] == "ord-orphan"]
    assert orphan_diff and orphan_diff[0]["diff_type"] == "missing_transaction"
    assert orphan_diff[0]["status"] == "open"
    # 对账未自动改账：订单状态与余额保持不变
    assert db.query("SELECT status FROM commerce_order WHERE order_id = 'ord-orphan'")[0][0] == "paid"
    assert _wallet(db, user_id) == (1000, 0)
    # 存在未处置差异不可关闭
    close = client.post(f"/api/billing/ops/reconciliation/{rec_id}/close",
                        headers=_write(client, "rec-close-1"))
    assert close.status_code == 409 and close.json()["code"] == "reconciliation_open_diffs"

    # 差异人工调整（受控调整并审计）
    diff_id = orphan_diff[0]["diff_id"]
    adjust = client.post(f"/api/billing/ops/reconciliation/diffs/{diff_id}/resolve",
                         json={"resolution": "manual_adjust", "adjust_type": "grant",
                               "amount_micro": 50, "note": "人工补发"},
                         headers=_write(client, "diff-adjust-1"))
    assert adjust.status_code == 200, adjust.text
    assert adjust.json()["status"] == "resolved"
    assert _wallet(db, user_id) == (1050, 0)
    # 已处置差异不可重复处置
    again = client.post(f"/api/billing/ops/reconciliation/diffs/{diff_id}/resolve",
                        json={"resolution": "mark_resolved"},
                        headers=_write(client, "diff-adjust-2"))
    assert again.status_code == 409
    close2 = client.post(f"/api/billing/ops/reconciliation/{rec_id}/close",
                         headers=_write(client, "rec-close-2"))
    assert close2.status_code == 200 and close2.json()["status"] == "closed"
    assert client.post(f"/api/billing/ops/reconciliation/{rec_id}/run",
                       headers=_write(client, "rec-run-2")).status_code == 409
    # 审计链记录对账操作
    actions = [str(r[0]) for r in db.query("SELECT action FROM billing_audit_log")]
    assert "billing.reconciliation.run" in actions
    assert "billing.reconciliation.diff_resolve" in actions
    assert "billing.reconciliation.close" in actions


# ------------------------------------------------------------------ 会员/签到/注册赠送
def test_member_checkin_and_register_grant_configurable(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    user_id = _seed_user(db)
    member_package = _seed_package(db, code="vip-30d", type_="member", price_cents=500,
                                   credits_micro=0, member_days=30)
    client = _client(with_auth=True)
    _ops_login(client)
    _enable_mock(client, idem="ch-mock-member")

    # 未配置签到/注册赠送：不写死数值、不伪造成功
    status = client.get("/api/billing/checkin", headers=_headers())
    assert status.status_code == 200 and status.json()["enabled"] is False
    assert client.post("/api/billing/checkin", headers=_headers()).status_code == 409
    assert client.post("/api/billing/orders",
                       json={"package_id": member_package, "client_type": "web"},
                       headers={**_headers(), "Idempotency-Key": "member-ord-0"}).status_code == 201

    # 运营配置签到奖励（普通/会员分别配置）
    for key, value, idem in (
        ("checkin_grant_micro", 10, "rule-checkin-1"),
        ("checkin_member_grant_micro", 20, "rule-checkin-2"),
    ):
        resp = client.put(f"/api/billing/ops/rules/{key}", json={"value": value},
                          headers=_write(client, idem))
        assert resp.status_code == 200, resp.text
    status = client.get("/api/billing/checkin", headers=_headers())
    assert status.json()["enabled"] is True and status.json()["checked_in"] is False
    assert status.json()["reward_micro"] == 10
    checked = client.post("/api/billing/checkin", headers=_headers())
    assert checked.status_code == 200, checked.text
    assert checked.json()["status"] == "checked_in" and checked.json()["reward_micro"] == 10
    assert _wallet(db, user_id)[0] == 10
    # 同用户+日期幂等（跨端同账号一致）
    again = client.post("/api/billing/checkin", headers=_headers(client="miniapp"))
    assert again.status_code == 200 and again.json()["status"] == "already_checked_in"
    assert again.json()["reward_micro"] == 10
    assert _wallet(db, user_id)[0] == 10
    assert client.get("/api/billing/checkins", headers=_headers()).json()["total"] == 1
    assert db.query("SELECT COUNT(*) FROM credit_lot WHERE source = 'CHECKIN'")[0][0] == 1

    # 注册赠送：配置后生效，按 user_id 幂等；有效期取运营配置
    assert client.put("/api/billing/ops/rules/register_grant_micro", json={"value": 300},
                      headers=_write(client, "rule-reg-1")).status_code == 200
    assert client.put("/api/billing/ops/rules/register_grant_validity_days", json={"value": 7},
                      headers=_write(client, "rule-reg-2")).status_code == 200
    _seed_otp(db, "13900000109", "register", "654321")
    reg = client.post("/api/auth/phone/register", json={
        "phone": "13900000109", "code": "654321", "grade": "junior_1", "password": "Pass1234",
    })
    assert reg.status_code == 200, reg.text
    new_user_id = reg.json()["user"]["user_id"]
    reg_lots = db.query(
        "SELECT granted_micro, expires_at FROM credit_lot WHERE user_id = ? AND source = 'REGISTER'",
        (new_user_id,),
    )
    assert len(reg_lots) == 1 and int(reg_lots[0][0]) == 300 and reg_lots[0][1]
    assert _wallet(db, new_user_id)[0] == 300
    commerce.apply_register_grant(db, new_user_id)
    assert len(db.query(
        "SELECT lot_id FROM credit_lot WHERE user_id = ? AND source = 'REGISTER'", (new_user_id,),
    )) == 1
    assert _wallet(db, new_user_id)[0] == 300

    # 会员：购买会员套餐生效；自动续费关闭；会员签到使用会员奖励
    member_order = _recharge(client, db, "13900000101", member_package, idem="member-ord-1")
    member = client.get("/api/billing/member", headers=_headers())
    assert member.status_code == 200, member.text
    body = member.json()
    assert body["enabled"] is True and body["is_member"] is True
    assert body["auto_renew"] is False and body["expires_at"]
    assert db.query("SELECT COUNT(*) FROM billing_subscription WHERE user_id = ? AND status = 'active'",
                    (user_id,))[0][0] == 1
    # 另一用户：非会员状态 + 会员签到奖励 20
    other_phone = "13900000108"
    other_user = _seed_user(db, other_phone)
    other = client.get("/api/billing/member", headers=_headers(other_phone))
    assert other.json()["is_member"] is False
    _recharge(client, db, other_phone, member_package, idem="member-ord-2")
    assert client.get("/api/billing/member",
                      headers=_headers(other_phone)).json()["is_member"] is True
    member_checkin = client.post("/api/billing/checkin", headers=_headers(other_phone))
    assert member_checkin.status_code == 200, member_checkin.text
    assert member_checkin.json()["reward_micro"] == 20 and member_checkin.json()["is_member"] is True
    assert _wallet(db, other_user)[0] == 20
    assert member_order["callback"]["fulfilled"] is True


def _seed_otp(db, phone: str, purpose: str, code: str = "123456") -> None:
    now = datetime.now(timezone.utc)
    db.execute(
        "INSERT INTO phone_otp (id, tenant_id, phone, code, purpose, expires_at, "
        "attempts, used_at, created_at) VALUES (?,?,?,?,?,?,0,'',?)",
        (f"otp-{phone}-{purpose}-{now.timestamp()}", "default", phone, code, purpose,
         (now + timedelta(minutes=10)).isoformat(), now.isoformat()),
    )


# ------------------------------------------------------------------ 注销期满清理
def test_account_deletion_completion_preserves_finance_and_core(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    phone = "13900000107"
    user_id = _seed_user(db, phone)
    package_id = _seed_package(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client, idem="ch-mock-del")
    _recharge(client, db, phone, package_id, idem="del-ord-1")
    assert _wallet(db, user_id) == (1000, 0)

    now = datetime.now(timezone.utc).isoformat()
    # 消费端个人数据 + 普通通知 + 账单通知 + 会话
    db.execute(
        "INSERT INTO consumer_profile (tenant_id, user_id, grade, created_at, updated_at) "
        "VALUES ('default', ?, 'junior_1', ?, ?)", (user_id, now, now),
    )
    db.execute(
        "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, nickname, bound_at) "
        "VALUES ('default', ?, '', ?, ?, '微信', ?)", (f"dev:{phone}", user_id, phone, now),
    )
    db.execute(
        "INSERT INTO auth_session (id, tenant_id, username, created_at, last_seen_at, expires_at) "
        "VALUES ('sess-del-1','default',?,?,?,?)",
        (phone, now, now, (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()),
    )
    emit_notification("default", user_id, title="系统提示", type="system", db=db)
    emit_notification("default", user_id, title="充值成功", type="recharge_succeeded",
                      mandatory=True, dedupe_key="keep-bill", db=db)
    db.execute(
        "INSERT INTO notification_read_state (read_id, user_id, item_type, item_id, client_type, "
        "read_at, created_at) VALUES ('rs-1', ?, 'notification', 'n-1', 'web', ?, ?)",
        (user_id, now, now),
    )
    assert db.query("SELECT COUNT(*) FROM notification WHERE user_id = ?", (user_id,))[0][0] == 3

    finance_before = {
        table: db.query(f"SELECT COUNT(*) FROM {table}")[0][0]
        for table in ("credit_transaction", "commerce_order", "payment_transaction",
                      "billing_outbox", "billing_audit_log")
    }
    core_tables = ("core_run", "core_run_event")
    core_before = {t: db.query(f"SELECT COUNT(*) FROM {t}")[0][0] for t in core_tables}
    audit_actions_before = db.query("SELECT COUNT(*) FROM audit_event")[0][0]

    cleaned = commerce.complete_account_deletion(
        db, {"username": phone, "user_id": user_id}, actor="test:deletion",
    )
    assert cleaned["bill_account_closed"] is True and cleaned["wallet_frozen"] is True
    assert cleaned["phone_released"] is True
    assert cleaned["wechat_unbound"] == 1
    assert cleaned["sessions_revoked"] == 1
    assert cleaned["notifications_cleaned"] == 1
    assert cleaned["cleanup_warnings"] == []

    # 账号停用匿名化并释放手机号
    row = db.query(
        "SELECT status, deleted_at, username, mobile, display_name, password_usable "
        "FROM auth_user WHERE tenant_id = 'default' AND user_id = ?", (user_id,),
    )[0]
    assert row[0] == "disabled" and row[1] is not None
    assert str(row[2]).startswith("deleted_") and row[3] == "" and row[4] == "已注销用户"
    assert int(row[5]) == 0
    assert db.query("SELECT COUNT(*) FROM auth_user WHERE mobile = ?", (phone,))[0][0] == 0
    # 计费账户关闭、钱包冻结（不删除财务关联）
    assert db.query("SELECT status FROM billing_account WHERE user_id = ?", (user_id,))[0][0] == "closed"
    assert db.query("SELECT status FROM credit_wallet WHERE user_id = ?", (user_id,))[0][0] == "frozen"
    # 消费端个人数据清理；账单类通知保留
    assert db.query("SELECT COUNT(*) FROM consumer_profile WHERE user_id = ?", (user_id,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM wechat_bind WHERE user_id = ?", (user_id,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM auth_session WHERE username = ?", (phone,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM notification_read_state WHERE user_id = ?", (user_id,))[0][0] == 0
    notes = {str(r[0]): int(r[1]) for r in db.query(
        "SELECT type, COUNT(*) FROM notification WHERE user_id = ? GROUP BY type", (user_id,),
    )}
    assert notes == {"recharge_succeeded": 2}
    # 财务/审计/订单/流水保留；Core 数据不变；审计追加
    for table, before in finance_before.items():
        after = db.query(f"SELECT COUNT(*) FROM {table}")[0][0]
        if table == "billing_audit_log":
            assert after >= before
        else:
            assert after == before, table
    for table, before in core_before.items():
        assert db.query(f"SELECT COUNT(*) FROM {table}")[0][0] == before, table
    assert db.query("SELECT COUNT(*) FROM audit_event")[0][0] >= audit_actions_before
    audit = db.query("SELECT COUNT(*) FROM billing_audit_log WHERE action = 'billing.account.close_on_deletion'")
    assert audit[0][0] >= 1
    # 账户关闭后禁止新充值/新发放（不产生负余额或新流水）
    closed_order = commerce.create_order(
        db, user_id=user_id, package_id=package_id, client_type="web",
        idempotency_key="del-ord-2",
    )
    assert closed_order["status"] == "frozen"
    closed_grant = billing.grant_credits(
        db, user_id=user_id, amount_micro=100, source="TEST", source_ref="del-grant",
        idempotency_key="del-grant",
    )
    assert closed_grant["status"] == "frozen"
    assert _wallet(db, user_id) == (1000, 0)
