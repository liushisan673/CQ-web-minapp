"""W4 追加测试：运营端定价管理（价格版本/模型倍率/资源定价，测试版接口）
与外部对账单导入（测试版，JSON/CSV → 差异登记不改账）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import billing, billing_commerce as commerce
from cangqing_product.billing import create_billing_router
from cangqing_product.billing_commerce import create_billing_commerce_router
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w4pricing.db")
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


def _seed_package(db, *, code: str = "pkg-credits", credits_micro: int = 10_000_000,
                  price_cents: int = 1000) -> str:
    package_id = f"pkg-{code}"
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO billing_package (package_id, code, version, name, type, description, "
        "price_cents, currency, credits_micro, validity_days, member_days, purchase_limit, "
        "purchase_limit_window_days, benefits_json, applicable_clients_json, sort_order, "
        "status, created_by, created_at, updated_at) "
        "VALUES (?,?,1,?,?,'',?,'CNY',?,0,0,0,0,'{}','[\"web\",\"miniapp\"]',0,'on_sale','test',?,?)",
        (package_id, code, f"套餐-{code}", "credits", price_cents, credits_micro, now, now),
    )
    return package_id


def _ops_login(client: TestClient, username: str = "opsadmin", password: str = "OpsPass123") -> None:
    resp = client.post("/api/ops/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str, reason: str = "W4 定价/导入测试",
           password: str = "OpsPass123") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": password})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def _enable_mock(client: TestClient, idem: str = "ch-mock-1") -> None:
    resp = client.put("/api/billing/ops/payment-channels/mock",
                      json={"enabled": True, "change_note": "非生产验证"},
                      headers=_write(client, idem, "开启测试替身"))
    assert resp.status_code == 200, resp.text


def _recharge(client: TestClient, phone: str, package_id: str, *, idem: str) -> dict:
    created = client.post(
        "/api/billing/orders",
        json={"package_id": package_id, "client_type": "web"},
        headers={**_headers(phone), "Idempotency-Key": idem},
    )
    assert created.status_code == 201, created.text
    order = created.json()["order"]
    pay = client.post(f"/api/billing/orders/{order['order_id']}/pay",
                      json={"channel": "mock"}, headers=_headers(phone))
    assert pay.status_code == 200, pay.text
    pay_body = pay.json()
    trade_no = f"T-{order['order_id']}"
    payload = {
        "out_trade_no": order["out_trade_no"], "amount_cents": order["amount_cents"],
        "trade_no": trade_no, "transaction_id": pay_body["transaction_id"],
        "sign": commerce.mock_sign(order["out_trade_no"], order["amount_cents"],
                                   trade_no, pay_body["transaction_id"]),
    }
    callback = client.post("/api/billing/payments/callback/mock", json=payload)
    assert callback.status_code == 200, callback.text
    return {"order": order, "pay": pay_body, "trade_no": trade_no, "payload": payload}


# ================================================================== 定价管理
def test_pricing_version_model_resource_flow_and_simulate(db):
    client = _client()
    _ops_login(client)

    # 初始无价格版本：模拟器明确不可用（不伪造结果）
    listed = client.get("/api/billing/ops/pricing-versions")
    assert listed.status_code == 200
    assert listed.json()["items"] == [] and listed.json()["active_version_id"] == ""
    sim_empty = client.post("/api/billing/ops/simulate", json={"model": "m", "input_tokens": 100})
    assert sim_empty.status_code == 409 and sim_empty.json()["code"] == "pricing_version_unavailable"

    # 写保护：缺原因/缺幂等键/缺一次性 reauth/非法参数
    base_body = {"base_tokens_per_credit": 100, "rounding_mode": "ceil"}
    assert client.post("/api/billing/ops/pricing-versions", json=base_body).status_code == 400
    assert client.post("/api/billing/ops/pricing-versions", json=base_body,
                       headers={"X-Ops-Reason": quote("缺幂等键")}).status_code == 400
    assert client.post("/api/billing/ops/pricing-versions", json=base_body,
                       headers={"X-Ops-Reason": quote("缺二次验证"),
                                "Idempotency-Key": "pv-no-reauth"}).status_code == 403
    assert client.post("/api/billing/ops/pricing-versions", json={"base_tokens_per_credit": 0},
                       headers=_write(client, "pv-bad-1")).status_code in (400, 422)
    assert client.post("/api/billing/ops/pricing-versions",
                       json={"base_tokens_per_credit": 100, "rounding_mode": "half"},
                       headers=_write(client, "pv-bad-2")).status_code == 400

    # 新建草稿 v1（base=100、ceil）
    created = client.post("/api/billing/ops/pricing-versions", json=base_body,
                          headers=_write(client, "pv-create-1"))
    assert created.status_code == 201, created.text
    v1 = created.json()["pricing_version"]
    assert v1["version_no"] == 1 and v1["status"] == "draft"
    assert v1["base_tokens_per_credit"] == 100 and v1["rounding_mode"] == "ceil"
    v1_id = v1["pricing_version_id"]

    # 草稿可编辑；非法舍入被拒
    patched = client.patch(f"/api/billing/ops/pricing-versions/{v1_id}",
                           json={"base_tokens_per_credit": 200, "rounding_mode": "round"},
                           headers=_write(client, "pv-patch-1"))
    assert patched.status_code == 200, patched.text
    assert patched.json()["pricing_version"]["base_tokens_per_credit"] == 200
    assert patched.json()["pricing_version"]["rounding_mode"] == "round"
    assert client.patch(f"/api/billing/ops/pricing-versions/{v1_id}",
                        json={"rounding_mode": "x"},
                        headers=_write(client, "pv-patch-bad")).status_code == 400
    assert client.patch("/api/billing/ops/pricing-versions/not-exist",
                        json={"base_tokens_per_credit": 10},
                        headers=_write(client, "pv-patch-missing")).status_code == 404

    # 模型倍率 upsert（草稿可写；同模型名更新不新增）与非法倍率
    model_body = {
        "model_name": "mock-model", "input_multiplier": "2", "output_multiplier": 3,
        "cache_read_multiplier": "1", "cache_write_multiplier": "1", "reasoning_multiplier": "1",
        "cost_input_micro": 100, "cost_output_micro": 200,
    }
    mp = client.put(f"/api/billing/ops/pricing-versions/{v1_id}/models", json=model_body,
                    headers=_write(client, "mp-upsert-1"))
    assert mp.status_code == 200, mp.text
    assert mp.json()["model"]["model_name"] == "mock-model"
    assert mp.json()["model"]["input_multiplier"] == "2"
    assert mp.json()["model"]["cost_input_micro"] == 100
    model_body2 = {**model_body, "input_multiplier": "2.5", "cost_input_micro": 150}
    mp2 = client.put(f"/api/billing/ops/pricing-versions/{v1_id}/models", json=model_body2,
                     headers=_write(client, "mp-upsert-2"))
    assert mp2.status_code == 200
    assert mp2.json()["model"]["model_pricing_id"] == mp.json()["model"]["model_pricing_id"]
    assert db.query("SELECT COUNT(*) FROM model_pricing WHERE pricing_version_id = ?", (v1_id,))[0][0] == 1
    assert client.put(f"/api/billing/ops/pricing-versions/{v1_id}/models",
                      json={**model_body, "input_multiplier": "abc"},
                      headers=_write(client, "mp-upsert-bad")).status_code == 400
    assert client.put(f"/api/billing/ops/pricing-versions/{v1_id}/models",
                      json={**model_body, "input_multiplier": "-1"},
                      headers=_write(client, "mp-upsert-neg")).status_code == 400

    # 资源定价 upsert（0 价合法=默认只计量）
    res = client.put(f"/api/billing/ops/pricing-versions/{v1_id}/resources",
                     json={"resource_key": "web.search", "unit_price_micro": 7},
                     headers=_write(client, "rp-upsert-1"))
    assert res.status_code == 200, res.text
    assert res.json()["resource"]["unit_price_micro"] == 7
    res2 = client.put(f"/api/billing/ops/pricing-versions/{v1_id}/resources",
                      json={"resource_key": "web.search", "unit_price_micro": 9},
                      headers=_write(client, "rp-upsert-2"))
    assert res2.json()["resource"]["unit_price_micro"] == 9
    assert db.query("SELECT COUNT(*) FROM resource_pricing WHERE pricing_version_id = ?", (v1_id,))[0][0] == 1
    res_zero = client.put(f"/api/billing/ops/pricing-versions/{v1_id}/resources",
                          json={"resource_key": "mcp.call", "unit_price_micro": 0},
                          headers=_write(client, "rp-upsert-3"))
    assert res_zero.status_code == 200

    # 模型候选包含已配置的模型名
    options = client.get("/api/billing/ops/model-options")
    assert options.status_code == 200
    assert any(item["model_name"] == "mock-model" for item in options.json()["items"])

    # 详情包含模型倍率与资源定价
    detail = client.get(f"/api/billing/ops/pricing-versions/{v1_id}").json()
    assert detail["pricing_version"]["model_count"] == 1
    assert detail["pricing_version"]["resource_count"] == 2
    assert detail["models"][0]["model_name"] == "mock-model"
    assert {r["resource_key"] for r in detail["resources"]} == {"web.search", "mcp.call"}

    # 发布 v1：立即生效；模拟器使用 v1 的 base=200、rounding=round、input 倍率 2.5
    pub = client.post(f"/api/billing/ops/pricing-versions/{v1_id}/publish",
                      headers=_write(client, "pv-pub-1"))
    assert pub.status_code == 200, pub.text
    assert pub.json()["status"] == "active"
    sim = client.post("/api/billing/ops/simulate",
                      json={"model": "mock-model", "input_tokens": 100, "output_tokens": 10})
    assert sim.status_code == 200, sim.text
    sim_body = sim.json()
    # 输入 100*2.5=250 + 输出 10*3=30 = 280；280/200=1.4 → round → 1
    assert sim_body["pricing_version_id"] == v1_id
    assert sim_body["normalized_tokens"] == pytest.approx(280.0)
    assert sim_body["estimated_credits_micro"] == 1
    assert sim_body["writes_ledger"] is False
    # 已发布版本不可编辑/重复发布；模型/资源增删被拒
    assert client.patch(f"/api/billing/ops/pricing-versions/{v1_id}",
                        json={"base_tokens_per_credit": 1},
                        headers=_write(client, "pv-patch-active")).status_code == 409
    assert client.post(f"/api/billing/ops/pricing-versions/{v1_id}/publish",
                       headers=_write(client, "pv-pub-again")).status_code == 409
    assert client.put(f"/api/billing/ops/pricing-versions/{v1_id}/models", json=model_body,
                      headers=_write(client, "mp-active")).status_code == 409
    assert client.put(f"/api/billing/ops/pricing-versions/{v1_id}/resources",
                      json={"resource_key": "x", "unit_price_micro": 1},
                      headers=_write(client, "rp-active")).status_code == 409

    # 新建草稿 v2 并发布：v1 自动归档，v2 生效（无模型倍率时默认 1 倍；floor 舍入）
    v2 = client.post("/api/billing/ops/pricing-versions",
                     json={"base_tokens_per_credit": 10, "rounding_mode": "floor"},
                     headers=_write(client, "pv-create-2")).json()["pricing_version"]
    assert v2["version_no"] == 2
    v2_id = v2["pricing_version_id"]
    assert client.post(f"/api/billing/ops/pricing-versions/{v2_id}/publish",
                       headers=_write(client, "pv-pub-2")).status_code == 200
    list_after = client.get("/api/billing/ops/pricing-versions").json()
    statuses = {item["pricing_version_id"]: item["status"] for item in list_after["items"]}
    assert statuses[v1_id] == "archived" and statuses[v2_id] == "active"
    assert list_after["active_version_id"] == v2_id
    sim2 = client.post("/api/billing/ops/simulate",
                       json={"model": "mock-model", "input_tokens": 100}).json()
    assert sim2["pricing_version_id"] == v2_id
    assert sim2["normalized_tokens"] == pytest.approx(100.0)
    assert sim2["estimated_credits_micro"] == 10  # 100/10=10 floor
    assert sim2["multipliers"]["input_tokens"] == 1.0  # 新版本未配置模型 → 默认 1

    # 复制 v1 为新草稿 v3：带模型倍率与资源定价；草稿可删除模型/资源
    copied = client.post(f"/api/billing/ops/pricing-versions/{v1_id}/copy",
                         headers=_write(client, "pv-copy-1"))
    assert copied.status_code == 201, copied.text
    v3 = copied.json()["pricing_version"]
    assert v3["version_no"] == 3 and v3["status"] == "draft"
    assert v3["model_count"] == 1 and v3["resource_count"] == 2
    v3_id = v3["pricing_version_id"]
    deleted_model = client.delete(
        f"/api/billing/ops/pricing-versions/{v3_id}/models?model_name=mock-model",
        headers=_write(client, "mp-del-1"),
    )
    assert deleted_model.status_code == 200 and deleted_model.json()["deleted"] is True
    deleted_res = client.delete(
        f"/api/billing/ops/pricing-versions/{v3_id}/resources?resource_key=mcp.call",
        headers=_write(client, "rp-del-1"),
    )
    assert deleted_res.status_code == 200 and deleted_res.json()["deleted"] is True
    detail3 = client.get(f"/api/billing/ops/pricing-versions/{v3_id}").json()
    assert detail3["models"] == [] and [r["resource_key"] for r in detail3["resources"]] == ["web.search"]

    # 归档当前生效版本 v2：无生效价格版本 → 模拟器不可用；归档幂等
    arch = client.post(f"/api/billing/ops/pricing-versions/{v2_id}/archive",
                       headers=_write(client, "pv-archive-1"))
    assert arch.status_code == 200 and arch.json()["status"] == "archived"
    assert client.post(f"/api/billing/ops/pricing-versions/{v2_id}/archive",
                       headers=_write(client, "pv-archive-2")).status_code == 200
    sim3 = client.post("/api/billing/ops/simulate", json={"model": "mock-model", "input_tokens": 10})
    assert sim3.status_code == 409 and sim3.json()["code"] == "pricing_version_unavailable"

    # 审计记录齐全
    actions = {str(r[0]) for r in db.query("SELECT action FROM billing_audit_log")}
    for action in (
        "billing.pricing_version.create", "billing.pricing_version.update",
        "billing.pricing_version.publish", "billing.pricing_version.copy",
        "billing.pricing_version.archive", "billing.model_pricing.upsert",
        "billing.model_pricing.delete", "billing.resource_pricing.upsert",
        "billing.resource_pricing.delete",
    ):
        assert action in actions, action


def test_pricing_permissions_readonly_role(db):
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, "
        "created_at, updated_at) VALUES ('billing_viewer','计费只读','仅查看',?,0,?,?)",
        (json.dumps(["billing.read"]), now, now),
    )
    create_ops_account(
        db, username="viewer", password="ViewPass123", display_name="计费只读账号",
        role_id="billing_viewer", must_change_password=False,
    )
    client = _client()
    _ops_login(client, "viewer", "ViewPass123")
    assert client.get("/api/billing/ops/pricing-versions").status_code == 200
    assert client.get("/api/billing/ops/model-options").status_code == 200
    denied_create = client.post(
        "/api/billing/ops/pricing-versions",
        json={"base_tokens_per_credit": 100, "rounding_mode": "ceil"},
        headers=_write(client, "pv-viewer-create", "无权限", password="ViewPass123"),
    )
    assert denied_create.status_code == 403, denied_create.text
    assert db.query("SELECT COUNT(*) FROM pricing_version")[0][0] == 0


# ================================================================== 对账外部导入
def test_reconciliation_external_import_json_csv_and_guards(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MOCK_ENABLED", "1")
    user_id = _seed_user(db)
    package_id = _seed_package(db)
    client = _client()
    _ops_login(client)
    _enable_mock(client)

    paid = _recharge(client, "13900000101", package_id, idem="imp-ord-1")
    order = paid["order"]
    pay = paid["pay"]
    # 第二个已支付订单但缺成功交易（手工构造 paid 状态订单，无 payment_transaction）
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO commerce_order (order_id, out_trade_no, buyer_user_id, account_id, client_type, "
        "channel, package_id, package_snapshot_json, amount_cents, currency, status, merchant_scope, "
        "idempotency_key, created_at, paid_at, updated_at) "
        "VALUES ('ord-paidsplit','OT-PAIDSPLIT',?,?,'web','mock',?,'{}',700,'CNY','paid','PLATFORM',"
        "'imp-split-1',?,?,?)",
        (user_id, "ba-imp", package_id, now, now, now),
    )
    # 第三个订单：支付交易金额本地与账单不一致（直接构造交易可模拟）
    db.execute(
        "INSERT INTO commerce_order (order_id, out_trade_no, buyer_user_id, account_id, client_type, "
        "channel, package_id, package_snapshot_json, amount_cents, currency, status, merchant_scope, "
        "idempotency_key, created_at, paid_at, updated_at) "
        "VALUES ('ord-amt','OT-AMT',?,?,'web','mock',?,'{}',300,'CNY','fulfilled','PLATFORM',"
        "'imp-amt-1',?,?,?)",
        (user_id, "ba-imp", package_id, now, now, now),
    )
    db.execute(
        "INSERT INTO payment_transaction (transaction_id, order_id, channel, channel_trade_no, "
        "amount_cents, status, idempotency_key, created_at, updated_at) "
        "VALUES ('tx-amt-1','ord-amt','mock','T-AMT-LOCAL',200,'success','imp-amt-tx-1',?,?)",
        (now, now),
    )

    wallet_before = db.query("SELECT available_micro, frozen_micro FROM credit_wallet WHERE user_id = ?",
                             (user_id,))[0]
    tx_count_before = db.query("SELECT COUNT(*) FROM credit_transaction")[0][0]
    order_count_before = db.query("SELECT COUNT(*) FROM commerce_order")[0][0]

    # 写保护：无原因/无二次验证/只读角色被拒
    assert client.post("/api/billing/ops/reconciliation/import",
                       json={"rows": []}).status_code == 400
    assert client.post("/api/billing/ops/reconciliation/import",
                       json={"format": "json", "rows": [{"out_trade_no": "x", "amount_cents": 1}]},
                       headers={"X-Ops-Reason": quote("缺二次验证"),
                                "Idempotency-Key": "imp-no-reauth"}).status_code == 403

    # 空内容 / 非法格式 / 非法金额 / 缺标识
    for body, code in (
        ({}, 400),
        ({"format": "xml", "rows": [{"out_trade_no": "x", "amount_cents": 1}]}, 400),
        ({"format": "csv", "text": "out_trade_no,trade_no,amount_cents\n"}, 400),
        ({"format": "csv", "text": "out_trade_no,trade_no,amount_cents,status\nOT-A,T-A,abc,success\n"}, 400),
        ({"format": "json", "rows": [{"amount_cents": 100}]}, 400),
        ({"format": "json", "text": "not-json"}, 400),
        ({"format": "json", "text": "{\"rows\": \"bad\"}"}, 400),
    ):
        resp = client.post("/api/billing/ops/reconciliation/import", json=body,
                           headers=_write(client, f"imp-invalid-{abs(hash(str(body))) % 100000}"))
        assert resp.status_code == code, (body, resp.status_code, resp.text)

    # JSON 导入：一次覆盖 匹配 / 金额不一致 / 外部有本地无订单 / 缺成功交易 / 状态不一致
    rows = [
        {"out_trade_no": order["out_trade_no"], "trade_no": paid["trade_no"],
         "transaction_id": pay["transaction_id"], "amount_cents": order["amount_cents"],
         "status": "success"},
        {"order_id": "ord-amt", "trade_no": "T-AMT-LOCAL", "amount_cents": 300, "status": "success"},
        {"out_trade_no": "OT-NO-SUCH", "trade_no": "T-NO-SUCH", "amount_cents": 50, "status": "success"},
        {"out_trade_no": "OT-PAIDSPLIT", "trade_no": "T-PAIDSPLIT", "amount_cents": 700,
         "status": "success"},
        {"out_trade_no": order["out_trade_no"], "trade_no": paid["trade_no"],
         "amount_cents": order["amount_cents"], "status": "failed"},
    ]
    imported = client.post(
        "/api/billing/ops/reconciliation/import",
        json={"batch_no": "REC-IMP-1", "source": "wechat_mock", "format": "json",
              "rows": rows, "note": "测试版导入"},
        headers=_write(client, "imp-json-1", "导入外部账单"),
    )
    assert imported.status_code == 201, imported.text
    body = imported.json()
    rec_id = body["reconciliation_id"]
    assert body["status"] == "imported" and body["batch_no"] == "REC-IMP-1"
    assert body["imported_count"] == 5
    assert body["matched_count"] == 1
    assert body["new_diffs"] >= 4
    # 差异类型齐全
    diffs = client.get(f"/api/billing/ops/reconciliation/{rec_id}/diffs").json()["items"]
    types_by_order: dict[str, set[str]] = {}
    for diff in diffs:
        types_by_order.setdefault(diff["order_id"], set()).add(diff["diff_type"])
    assert "amount_mismatch" in types_by_order["ord-amt"]
    assert "missing_order" in types_by_order["OT-NO-SUCH"]
    assert "missing_transaction" in types_by_order["ord-paidsplit"]
    assert "status_mismatch" in types_by_order[order["order_id"]]
    assert all(diff["status"] == "open" for diff in diffs)
    # 本地有成功交易但外部未提供（ord-paidsplit 无 success tx，ord-amt 有 tx-amt-1 但已在外部行出现）→ 无 missing_in_external 或按是否存在：仅当本地成功交易 order 不在外部订单集合才登记
    # 不自动改账：订单、钱包、流水、交易均不变
    assert db.query("SELECT COUNT(*) FROM commerce_order")[0][0] == order_count_before
    assert db.query("SELECT COUNT(*) FROM credit_transaction")[0][0] == tx_count_before
    wallet_after = db.query("SELECT available_micro, frozen_micro FROM credit_wallet WHERE user_id = ?",
                            (user_id,))[0]
    assert tuple(wallet_after) == tuple(wallet_before)
    assert db.query("SELECT status FROM commerce_order WHERE order_id = 'ord-paidsplit'")[0][0] == "paid"
    assert db.query("SELECT status FROM payment_transaction WHERE transaction_id = ?",
                    (pay["transaction_id"],))[0][0] == "success"
    # 批次落库字段
    batch_row = db.query(
        "SELECT status, source, imported_count, matched_count, diff_count, summary_json "
        "FROM payment_reconciliation WHERE reconciliation_id = ?", (rec_id,),
    )[0]
    assert batch_row[0] == "open" and batch_row[1] == "import:wechat_mock"
    assert int(batch_row[2]) == 5 and int(batch_row[3]) == 1
    assert int(batch_row[4]) == len(diffs)
    summary = json.loads(str(batch_row[5]))
    assert summary["import"]["rows"] == 5 and summary["import"]["source"] == "wechat_mock"
    # 审计记录
    audit = db.query("SELECT COUNT(*) FROM billing_audit_log WHERE action = 'billing.reconciliation.import'")
    assert audit[0][0] == 1

    # 重复批次号拒绝（409）；不存在的批次拒绝（404）
    dup_batch = client.post(
        "/api/billing/ops/reconciliation/import",
        json={"batch_no": "REC-IMP-1", "rows": [{"out_trade_no": "x", "amount_cents": 1}]},
        headers=_write(client, "imp-dup-batch"),
    )
    assert dup_batch.status_code == 409
    missing_batch = client.post(
        "/api/billing/ops/reconciliation/import",
        json={"reconciliation_id": "rec-none", "rows": [{"out_trade_no": "x", "amount_cents": 1}]},
        headers=_write(client, "imp-missing-batch"),
    )
    assert missing_batch.status_code == 404

    # 对已有批次重复导入同一内容：差异去重不重复登记；累计 imported_count
    repeat = client.post(
        "/api/billing/ops/reconciliation/import",
        json={"reconciliation_id": rec_id, "rows": [rows[2]]},
        headers=_write(client, "imp-repeat-1"),
    )
    assert repeat.status_code == 201, repeat.text
    assert repeat.json()["new_diffs"] == 0  # 同批次同 order_id+diff_type 已存在，不重复登记
    assert repeat.json()["imported_count"] == 1
    count_after_repeat = db.query(
        "SELECT COUNT(*) FROM payment_reconciliation_diff WHERE reconciliation_id = ?", (rec_id,),
    )[0][0]
    assert count_after_repeat == len(diffs)

    # 完整账单导入（include_missing_local=true）时登记本地成功交易外部缺失 missing_in_external
    missing_local = client.post(
        "/api/billing/ops/reconciliation/import",
        json={"batch_no": "REC-IMP-LOCAL", "include_missing_local": True,
              "rows": [{"out_trade_no": order["out_trade_no"], "trade_no": paid["trade_no"],
                        "amount_cents": order["amount_cents"], "status": "success"}]},
        headers=_write(client, "imp-missing-local-1"),
    )
    assert missing_local.status_code == 201, missing_local.text
    ml_diffs = client.get(
        f"/api/billing/ops/reconciliation/{missing_local.json()['reconciliation_id']}/diffs",
    ).json()["items"]
    assert any(d["diff_type"] == "missing_in_external" and d["order_id"] == "ord-amt" for d in ml_diffs)

    # CSV 导入到新批次：matched 一笔 + 外部孤立一笔
    csv_text = (
        "out_trade_no,trade_no,amount_cents,status\n"
        f"{order['out_trade_no']},{paid['trade_no']},{order['amount_cents']},success\n"
        "OT-CSV-ONLY,T-CSV,88,success\n"
    )
    csv_import = client.post(
        "/api/billing/ops/reconciliation/import",
        json={"batch_no": "REC-IMP-CSV", "source": "alipay_mock", "format": "csv", "text": csv_text},
        headers=_write(client, "imp-csv-1"),
    )
    assert csv_import.status_code == 201, csv_import.text
    csv_body = csv_import.json()
    assert csv_body["imported_count"] == 2 and csv_body["matched_count"] == 1
    csv_diffs = client.get(
        f"/api/billing/ops/reconciliation/{csv_body['reconciliation_id']}/diffs",
    ).json()["items"]
    assert any(d["diff_type"] == "missing_order" and d["order_id"] == "OT-CSV-ONLY" for d in csv_diffs)

    # 已关闭批次不可导入（409 reconciliation_closed）
    closed = client.post(f"/api/billing/ops/reconciliation/{csv_body['reconciliation_id']}/close",
                         headers=_write(client, "imp-close-csv"))
    # 该批次存在未处置差异 → 先处置再关闭
    assert closed.status_code == 409
    for diff in csv_diffs:
        if diff["status"] == "open":
            resolve = client.post(
                f"/api/billing/ops/reconciliation/diffs/{diff['diff_id']}/resolve",
                json={"resolution": "mark_resolved"}, headers=_write(client, f"imp-resolve-{diff['diff_id']}"),
            )
            assert resolve.status_code == 200
    closed2 = client.post(f"/api/billing/ops/reconciliation/{csv_body['reconciliation_id']}/close",
                          headers=_write(client, "imp-close-csv-2"))
    assert closed2.status_code == 200, closed2.text
    closed_import = client.post(
        "/api/billing/ops/reconciliation/import",
        json={"reconciliation_id": csv_body["reconciliation_id"],
              "rows": [{"out_trade_no": order["out_trade_no"], "amount_cents": order["amount_cents"]}]},
        headers=_write(client, "imp-closed-1"),
    )
    assert closed_import.status_code == 409 and closed_import.json()["code"] == "reconciliation_closed"

    # 只读角色不可导入（403）
    now2 = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, "
        "created_at, updated_at) VALUES ('recon_viewer','对账只读','仅查看',?,0,?,?)",
        (json.dumps(["billing.read"]), now2, now2),
    )
    create_ops_account(
        db, username="reconview", password="ViewPass123", display_name="对账只读",
        role_id="recon_viewer", must_change_password=False,
    )
    viewer_client = _client()
    _ops_login(viewer_client, "reconview", "ViewPass123")
    denied = viewer_client.post(
        "/api/billing/ops/reconciliation/import",
        json={"rows": [{"out_trade_no": "x", "amount_cents": 1}]},
        headers=_write(viewer_client, "imp-viewer", "只读角色尝试", password="ViewPass123"),
    )
    assert denied.status_code == 403
