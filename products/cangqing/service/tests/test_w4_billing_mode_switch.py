"""W4 计费模式运营端切换测试：off/shadow/enforce 可在运营端设置（DB），
环境变量锁定 CQ_BILLING_MODE_LOCK=1 时只读环境变量。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import billing
from cangqing_product.billing import create_billing_router
from cangqing_product.billing_commerce import create_billing_commerce_router
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w4mode.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_BILLING_MODE", "off")
    monkeypatch.delenv("CQ_BILLING_MODE_LOCK", raising=False)
    monkeypatch.delenv("CQ_PRODUCT_TENANT", raising=False)
    monkeypatch.delenv("CQ_BILLING_MOCK_ENABLED", raising=False)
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


def _headers(phone: str = "13900000101") -> dict[str, str]:
    return {"x-cq-user": phone, "x-cq-role": "member", "x-cq-tenant-id": "default",
            "x-cq-client": "web"}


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


def _seed_package(db) -> str:
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO billing_package (package_id, code, version, name, type, description, "
        "price_cents, currency, credits_micro, validity_days, member_days, purchase_limit, "
        "purchase_limit_window_days, benefits_json, applicable_clients_json, sort_order, "
        "status, created_by, created_at, updated_at) "
        "VALUES ('pkg-mode-1','mode-pkg',1,'模式测试套餐','credits','',1000,'CNY',1000000,"
        "0,0,0,0,'{}','[\"web\",\"miniapp\"]',0,'on_sale','test',?,?)",
        (now, now),
    )
    return "pkg-mode-1"


def _ops_login(client: TestClient, username: str = "opsadmin", password: str = "OpsPass123") -> None:
    resp = client.post("/api/ops/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str, reason: str = "W4 计费模式切换测试",
           password: str = "OpsPass123") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": password})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def test_billing_mode_ops_switch_and_consumer_effects(db):
    user_id = _seed_user(db)
    _seed_package(db)
    client = _client()

    # 默认环境变量 off；未登录不可访问
    assert billing.billing_mode() == "off"
    assert client.get("/api/billing/ops/mode").status_code == 401
    assert client.get("/api/billing/ops/mode", headers=_headers()).status_code == 401

    _ops_login(client)
    status_resp = client.get("/api/billing/ops/mode")
    assert status_resp.status_code == 200, status_resp.text
    body = status_resp.json()
    assert body["billing_mode"] == "off"
    assert body["source"] == "env"
    assert body["env_mode"] == "off"
    assert body["db_mode"] == ""
    assert body["locked"] is False
    assert set(body["available_modes"]) == {"off", "shadow", "enforce"}

    # 写保护：缺原因/缺幂等键/缺一次性 reauth/非法模式
    assert client.put("/api/billing/ops/mode", json={"mode": "enforce"}).status_code == 400
    assert client.put("/api/billing/ops/mode", json={"mode": "enforce"},
                      headers={"X-Ops-Reason": quote("无幂等键")}).status_code == 400
    assert client.put("/api/billing/ops/mode", json={"mode": "enforce"},
                      headers={"X-Ops-Reason": quote("无二次验证"),
                               "Idempotency-Key": "mode-no-reauth"}).status_code == 403
    bad_mode = client.put("/api/billing/ops/mode", json={"mode": "turbo"},
                          headers=_write(client, "mode-bad"))
    assert bad_mode.status_code == 400
    assert "off|shadow|enforce" in bad_mode.json()["detail"]

    # 运营端切换为 enforce：DB 生效、立即影响消费端
    ok = client.put("/api/billing/ops/mode", json={"mode": "enforce"},
                    headers=_write(client, "mode-enforce-1", "开启正式计费"))
    assert ok.status_code == 200, ok.text
    ok_body = ok.json()
    assert ok_body["billing_mode"] == "enforce"
    assert ok_body["source"] == "db" and ok_body["db_mode"] == "enforce"
    assert billing.billing_mode() == "enforce"
    # 落库 billing_rule，且写入计费审计
    rule_row = db.query("SELECT value_json FROM billing_rule WHERE rule_key = 'billing_mode'")
    assert rule_row and json.loads(str(rule_row[0][0]))["value"] == "enforce"
    audit = db.query(
        "SELECT action, before_json, after_json, reason FROM billing_audit_log "
        "WHERE action = 'billing.mode.update' ORDER BY created_at DESC LIMIT 1",
    )
    assert audit and audit[0][0] == "billing.mode.update"
    assert json.loads(str(audit[0][1]))["billing_mode"] == "off"
    assert json.loads(str(audit[0][2]))["billing_mode"] == "enforce"
    assert audit[0][3] == "开启正式计费"
    # 系统状态页展示同步
    sys_status = client.get("/api/ops/system/status")
    assert sys_status.status_code == 200 and sys_status.json()["billing_mode"] == "enforce"

    # 消费端：enforce 下账户/套餐/下单可用
    acct = client.get("/api/billing/account", headers=_headers()).json()
    assert acct["enabled"] is True and acct["billing_mode"] == "enforce"
    pkg = client.get("/api/billing/packages?client=web", headers=_headers()).json()
    assert pkg["enabled"] is True and len(pkg["items"]) == 1
    created = client.post("/api/billing/orders",
                          json={"package_id": "pkg-mode-1", "client_type": "web"},
                          headers={**_headers(), "Idempotency-Key": "mode-order-1"})
    assert created.status_code == 201, created.text

    # 切回 shadow：消费端 billing_mode 即时变化，已写数据保留
    shadow = client.put("/api/billing/ops/mode", json={"mode": "shadow"},
                        headers=_write(client, "mode-shadow-1", "切换影子计费"))
    assert shadow.status_code == 200 and shadow.json()["billing_mode"] == "shadow"
    acct_shadow = client.get("/api/billing/account", headers=_headers()).json()
    assert acct_shadow["enabled"] is True and acct_shadow["billing_mode"] == "shadow"
    assert db.query("SELECT COUNT(*) FROM commerce_order")[0][0] == 1

    # 切回 off：交易/回调/签到未开通、套餐隐藏、账户返回未开通
    off = client.put("/api/billing/ops/mode", json={"mode": "off"},
                     headers=_write(client, "mode-off-1", "关闭计费"))
    assert off.status_code == 200 and off.json()["billing_mode"] == "off"
    assert billing.billing_mode() == "off"
    acct_off = client.get("/api/billing/account", headers=_headers()).json()
    assert acct_off["enabled"] is False and acct_off["billing_mode"] == "off"
    assert client.get("/api/billing/packages?client=web", headers=_headers()).json()["enabled"] is False
    blocked = client.post("/api/billing/orders",
                          json={"package_id": "pkg-mode-1", "client_type": "web"},
                          headers={**_headers(), "Idempotency-Key": "mode-order-2"})
    assert blocked.status_code == 409 and blocked.json()["code"] == "billing_off"
    cb = client.post("/api/billing/payments/callback/mock", json={"out_trade_no": "x"})
    assert cb.status_code == 409 and cb.json()["code"] == "billing_off"
    assert client.post("/api/billing/checkin", headers=_headers()).status_code == 409
    assert db.query("SELECT COUNT(*) FROM commerce_order")[0][0] == 1
    # 审计累计 3 条模式切换（enforce/shadow/off）
    assert db.query(
        "SELECT COUNT(*) FROM billing_audit_log WHERE action = 'billing.mode.update'",
    )[0][0] == 3


def test_billing_mode_lock_prefers_env_and_blocks_ops(db, monkeypatch):
    client = _client()
    _ops_login(client)
    # 先运营端设置为 off，再启用锁定：环境变量优先级最高
    assert client.put("/api/billing/ops/mode", json={"mode": "off"},
                      headers=_write(client, "mode-db-off", "先设为关闭")).status_code == 200
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("CQ_BILLING_MODE_LOCK", "1")
    status = client.get("/api/billing/ops/mode").json()
    assert status["billing_mode"] == "enforce"
    assert status["source"] == "locked_env"
    assert status["locked"] is True
    assert status["env_mode"] == "enforce"
    assert status["db_mode"] == "off"
    assert billing.billing_mode() == "enforce"
    locked = client.put("/api/billing/ops/mode", json={"mode": "shadow"},
                        headers=_write(client, "mode-locked-1", "尝试切换"))
    assert locked.status_code == 409 and locked.json()["code"] == "billing_mode_locked"
    assert billing.billing_mode() == "enforce"
    # 数据库值仍为 off，解锁后恢复运营端设置
    monkeypatch.delenv("CQ_BILLING_MODE_LOCK")
    assert billing.billing_mode() == "off"
    assert client.get("/api/billing/ops/mode").json()["source"] == "db"


def test_billing_mode_requires_switch_permission(db):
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
    assert client.get("/api/billing/ops/mode").status_code == 200
    denied = client.put("/api/billing/ops/mode", json={"mode": "enforce"},
                        headers=_write(client, "mode-viewer-1", "无权限尝试",
                                       password="ViewPass123"))
    assert denied.status_code == 403, denied.text
    assert billing.billing_mode() == "off"
