"""W4 批 1 专项测试：B5-1 个人账户账务底座（migration 077）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import billing
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.storage.db import Database

BILLING_TABLES = (
    "billing_account", "credit_wallet", "credit_lot", "credit_transaction",
    "billing_context", "credit_reservation", "credit_reservation_lot",
    "billing_settlement", "pricing_version", "model_pricing", "resource_pricing",
    "billing_rule", "billing_outbox", "billing_audit_log",
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w4.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_BILLING_MODE", "off")
    monkeypatch.delenv("CQ_PRODUCT_TENANT", raising=False)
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
    app.include_router(billing.create_billing_router())
    app.include_router(create_ops_center_router())
    return TestClient(app)


def _user_headers(user: str = "13900000101") -> dict[str, str]:
    return {"x-cq-user": user, "x-cq-role": "member", "x-cq-tenant-id": "default"}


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


def _ops_login(client: TestClient) -> None:
    resp = client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": "OpsPass123"})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str = "idem-1", reason: str = "W4 批1 测试") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": "OpsPass123"})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def _wallet(db) -> tuple[int, int]:
    rows = db.query("SELECT available_micro, frozen_micro FROM credit_wallet")
    return (int(rows[0][0]), int(rows[0][1])) if rows else (0, 0)


def test_migration_077_and_lazy_unique_account(db):
    assert db.schema_current() is True
    assert "077" in db.applied_versions()
    for name in BILLING_TABLES:
        assert name in db.table_names(), name

    first = billing.resolve_personal_account(db, "u-1")
    second = billing.resolve_personal_account(db, "u-1")
    assert first["account_id"] == second["account_id"]
    assert first["wallet_id"] == second["wallet_id"]
    assert db.query("SELECT COUNT(*) FROM billing_account")[0][0] == 1
    assert db.query("SELECT COUNT(*) FROM credit_wallet")[0][0] == 1
    assert _wallet(db) == (0, 0)

    # append-only：流水与计费审计不可改删
    billing.grant_credits(db, user_id="u-1", amount_micro=100, source="TEST", source_ref="r1")
    db.execute(
        "INSERT INTO billing_audit_log (audit_id, action, created_at) VALUES ('a1','billing.test','2026-01-01')"
    )
    for sql in (
        "UPDATE credit_transaction SET amount_micro = 1",
        "DELETE FROM credit_transaction",
        "UPDATE billing_audit_log SET action = 'x'",
        "DELETE FROM billing_audit_log",
    ):
        with pytest.raises(Exception):
            db.execute(sql)


def test_ops_grant_deduct_idempotency_and_audit(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    client = _client()
    user_id = _seed_user(db)

    # 无运营会话/无权限时消费端不得访问运营计费接口
    assert client.get("/api/billing/ops/accounts").status_code == 401
    assert client.get("/api/billing/ops/accounts", headers=_user_headers()).status_code == 401
    _ops_login(client)

    # 缺原因/幂等键/reauth 均拒绝
    assert client.put("/api/billing/ops/rules/register_grant_micro", json={"value": 1}).status_code == 400
    assert client.put("/api/billing/ops/rules/register_grant_micro", json={"value": 100},
                      headers={"X-Ops-Reason": quote("配置注册赠送")}).status_code == 400
    assert client.put("/api/billing/ops/rules/unknown_key", json={"value": 1},
                      headers=_write(client, "rule-unknown")).status_code == 400

    headers = _write(client, "grant-1")
    # 规则由运营端灵活配置，代码不写死数值
    resp = client.put("/api/billing/ops/rules/register_grant_micro", json={"value": 100},
                      headers=headers)
    assert resp.status_code == 200, resp.text
    assert client.get("/api/billing/ops/rules").json()["rules"][0]["configured"] is True or any(
        r["rule_key"] == "register_grant_micro" and r["configured"]
        for r in client.get("/api/billing/ops/rules").json()["rules"]
    )

    grant = client.post("/api/billing/ops/accounts/nonexistent/grant",
                        json={"amount_micro": 500}, headers=_write(client, "grant-missing"))
    assert grant.status_code == 404
    account = billing.resolve_personal_account(db, user_id)
    grant = client.post(
        f"/api/billing/ops/accounts/{account['account_id']}/grant",
        json={"amount_micro": 500, "source": "ADJUST_GRANT", "reason": "首批发放"},
        headers=_write(client, "grant-2"),
    )
    assert grant.status_code == 200, grant.text
    assert _wallet(db) == (500, 0)
    assert db.query("SELECT COUNT(*) FROM credit_lot")[0][0] == 1
    assert db.query("SELECT COUNT(*) FROM credit_transaction")[0][0] == 1

    # 同幂等键/同 source_ref 不重复发放
    for idem, source_ref in (("grant-2", ""), ("grant-3", "grant-2")):
        body = {"amount_micro": 500, "source": "ADJUST_GRANT", "reason": "首批发放"}
        if source_ref:
            body["source_ref"] = source_ref
        dup = client.post(
            f"/api/billing/ops/accounts/{account['account_id']}/grant",
            json=body, headers=_write(client, idem, "重复发放验证"),
        )
        assert dup.status_code == 200 and dup.json()["status"] == "duplicate", dup.text
        assert _wallet(db) == (500, 0)

    # 扣除不得超过可用余额，不产生负余额
    over = client.post(
        f"/api/billing/ops/accounts/{account['account_id']}/adjust",
        json={"type": "deduct", "amount_micro": 900}, headers=_write(client, "deduct-over"),
    )
    assert over.status_code == 409 and over.json()["status"] == "insufficient"
    assert _wallet(db) == (500, 0)
    ok = client.post(
        f"/api/billing/ops/accounts/{account['account_id']}/adjust",
        json={"type": "deduct", "amount_micro": 200}, headers=_write(client, "deduct-ok"),
    )
    assert ok.status_code == 200, ok.text
    assert _wallet(db) == (300, 0)

    # 消费端只看到本人真实数据；运营端审计 append-only
    assert client.get("/api/billing/balance", headers=_user_headers()).json()["available_micro"] == 300
    assert client.get("/api/billing/account", headers=_user_headers()).json()["balance_micro"] == 300
    assert client.get("/api/billing/lots", headers=_user_headers()).json()["total"] == 1
    assert client.get("/api/billing/transactions", headers=_user_headers()).json()["total"] == 2
    audit = client.get("/api/billing/ops/audit")
    assert audit.status_code == 200, audit.text
    assert any(i["action"] == "billing.account.grant" for i in audit.json()["items"])
    # 计费占位兜底（未实现路径）仍保持 501，不伪造数据
    assert client.get("/api/billing/ops/not-implemented").json()["code"] == "billing_not_available"


def test_enforce_preauth_settle_shortfall_and_release(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    billing.grant_credits(db, user_id="u-2", amount_micro=1000, source="TEST", source_ref="lot-1")
    assert _wallet(db) == (1000, 0)

    opened = billing.open_context(db, user_id="u-2", client_type="miniapp", estimated_micro=400)
    assert opened["billing_mode"] == "enforce" and opened["reserved_micro"] == 400
    assert _wallet(db) == (600, 400)
    assert db.query("SELECT status FROM billing_context")[0][0] == "active"
    assert db.query("SELECT status FROM credit_reservation")[0][0] == "ACTIVE"

    settled = billing.settle_context(db, opened["context_id"], actual_micro=150)
    assert settled["consumed_micro"] == 150 and settled["released_micro"] == 250
    assert settled["shortfall_micro"] == 0
    assert _wallet(db) == (850, 0)
    assert billing.settle_context(db, opened["context_id"], actual_micro=150)["status"] == "duplicate"
    assert db.query("SELECT COUNT(*) FROM billing_settlement")[0][0] == 1
    assert billing_mode_tx_types(db) == {"GRANT", "RESERVE", "SETTLE", "RELEASE"}

    # Shortfall 只记录、不欠费、不自动扣款
    opened2 = billing.open_context(db, user_id="u-2", client_type="web", estimated_micro=100)
    settled2 = billing.settle_context(db, opened2["context_id"], actual_micro=500)
    assert settled2["shortfall_micro"] == 400 and settled2["consumed_micro"] == 100
    assert db.query("SELECT shortfall_micro FROM billing_context WHERE context_id = ?",
                    (opened2["context_id"],))[0][0] == 400
    assert _wallet(db) == (750, 0)

    # 明确失败释放冻结；额度不足不创建预扣、不产生负余额
    opened3 = billing.open_context(db, user_id="u-2", estimated_micro=200)
    assert _wallet(db) == (550, 200)
    assert billing.release_context(db, opened3["context_id"], reason="Core 创建明确失败")["released_micro"] == 200
    assert _wallet(db) == (750, 0)
    assert billing.release_context(db, opened3["context_id"])["status"] == "noop"
    exhausted = billing.open_context(db, user_id="u-2", estimated_micro=2000)
    assert exhausted["status"] == "quota_exhausted" and exhausted["reserved_micro"] == 0
    assert db.query("SELECT status FROM billing_context ORDER BY created_at DESC, context_id DESC")[0][0] == "quota_exhausted"
    assert _wallet(db)[0] >= 0 and _wallet(db)[1] == 0


def billing_mode_tx_types(db) -> set[str]:
    return {str(r[0]) for r in db.query("SELECT DISTINCT type FROM credit_transaction")}


def test_off_shadow_simulate_and_dry_run(db, monkeypatch):
    client = _client()
    _ops_login(client)
    _seed_user(db)

    # off：不写任何计费表，消费端显示暂未开通、不伪造余额
    assert billing.open_context(db, user_id="u-3", estimated_micro=100)["created"] is False
    assert db.query("SELECT COUNT(*) FROM billing_account")[0][0] == 0
    assert client.get("/api/billing/account", headers=_user_headers()).json() == {
        "enabled": False, "billing_mode": "off", "detail": "暂未开通",
    }
    assert client.get("/api/billing/lots", headers=_user_headers()).json()["items"] == []

    # 未发布价格版本：模拟器明确不可用，不伪造结果、不写账务
    resp = client.post("/api/billing/ops/simulate", json={"model": "m1", "input_tokens": 100})
    assert resp.status_code == 409 and resp.json()["code"] == "pricing_version_unavailable"
    assert db.query("SELECT COUNT(*) FROM billing_audit_log")[0][0] == 0

    # shadow：只建上下文与模拟结算，不冻结、不写流水
    monkeypatch.setenv("CQ_BILLING_MODE", "shadow")
    opened = billing.open_context(db, user_id="u-3", estimated_micro=300)
    assert opened["billing_mode"] == "shadow" and opened["simulated_only"] is True
    assert _wallet(db) == (0, 0)
    result = billing.settle_context(db, opened["context_id"], actual_micro=120)
    assert result["billing_mode"] == "shadow" and result["simulated_micro"] == 120
    assert db.query("SELECT status FROM billing_settlement")[0][0] == "shadow_computed"
    assert db.query("SELECT COUNT(*) FROM credit_transaction")[0][0] == 0

    # 运营配置生效后 dry-run 计算，仍然不写账务
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO pricing_version (pricing_version_id, version_no, base_tokens_per_credit, "
        "rounding_mode, status, effective_at, created_at) VALUES ('pv1',1,1000,'ceil','active',?,?)",
        (now, now),
    )
    db.execute(
        "INSERT INTO model_pricing (model_pricing_id, pricing_version_id, model_name, "
        "input_multiplier, output_multiplier, created_at) VALUES ('mp1','pv1','m1','2','1',?)",
        (now,),
    )
    before = db.query("SELECT COUNT(*) FROM credit_transaction")[0][0]
    sim = client.post("/api/billing/ops/simulate", json={"model": "m1", "input_tokens": 1000})
    assert sim.status_code == 200, sim.text
    assert sim.json()["dry_run"] is True and sim.json()["writes_ledger"] is False
    assert sim.json()["estimated_credits_micro"] == 2
    assert db.query("SELECT COUNT(*) FROM credit_transaction")[0][0] == before
    assert any(i["action"] == "billing.simulate"
               for i in client.get("/api/billing/ops/audit").json()["items"])
