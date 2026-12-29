"""W2 批 4 跨端联调收口回归：J-01 / J-04 / J-19 与消费端匿名白名单。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from cangqing_product.consumer_auth import (
    consumer_deletion_pending,
    create_consumer_auth_router,
)
from cangqing_product.consumer_privacy import create_consumer_privacy_router
from cangqing_product.ops import (
    OPS_SESSION_COOKIE,
    create_ops_account,
    create_ops_router,
)
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.services import auth as auth_mod
from cangqing_product.runtime.services import console_gateway
from cangqing_product.runtime.services.console_gateway import build_console_gateway
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w2.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_SECRET_KEY", "w2-cross-end-secret")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    monkeypatch.delenv("CQ_PRODUCT_TENANT", raising=False)
    monkeypatch.delenv("CQ_AUTH_USERS", raising=False)
    monkeypatch.delenv("CQ_WECHAT_MINIAPP_APP_ID", raising=False)
    monkeypatch.delenv("CQ_WECHAT_MINIAPP_APP_SECRET", raising=False)
    database = Database()
    database.init()
    create_ops_account(
        database,
        username="opsadmin",
        password="OpsPass123",
        display_name="运营管理员",
        must_change_password=False,
    )
    yield database
    database.close()


def _product_client() -> TestClient:
    app = FastAPI()
    app.include_router(create_consumer_auth_router())
    app.include_router(create_consumer_privacy_router())
    app.include_router(create_ops_router())
    app.include_router(create_ops_center_router())
    return TestClient(app)


def _gateway_client(monkeypatch) -> TestClient:
    monkeypatch.setenv("CQ_PRODUCT_URL", "http://product.test")
    app = FastAPI()
    build_console_gateway(app)
    return TestClient(app)


def _headers(username: str, *, session_id: str = "") -> dict[str, str]:
    headers = {
        "x-cq-user": username,
        "x-cq-role": "member",
        "x-cq-tenant-id": "default",
    }
    if session_id:
        headers["x-cq-session-id"] = session_id
    return headers


def _seed_otp(db, phone: str, purpose: str, code: str = "123456") -> None:
    now = datetime.now(timezone.utc)
    db.execute(
        "INSERT INTO phone_otp (id, tenant_id, phone, code, purpose, expires_at, "
        "attempts, used_at, created_at) VALUES (?,?,?,?,?,?,0,'',?)",
        (
            f"otp-{phone}-{purpose}-{now.timestamp()}",
            "default", phone, code, purpose,
            (now + timedelta(minutes=10)).isoformat(),
            now.isoformat(),
        ),
    )


def _register_phone(
    client: TestClient, db, phone: str, *, password: str = "Pass1234",
    extra: dict | None = None,
):
    _seed_otp(db, phone, "register", "654321")
    body = {
        "phone": phone, "code": "654321", "grade": "junior_1", "password": password,
    }
    if extra:
        body.update(extra)
    resp = client.post("/api/auth/phone/register", json=body)
    assert resp.status_code == 200, resp.text
    return resp


def _reauth(client: TestClient, db, phone: str, username: str | None = None) -> str:
    _seed_otp(db, phone, "reauth", "222333")
    resp = client.post(
        "/api/auth/reauth/verify",
        json={"code": "222333"},
        headers=_headers(username or phone),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["reauth_token"]


# ------------------------------------------------------------------ J-01
def test_j01_same_account_cross_end_and_session_isolation(db, monkeypatch):
    product = _product_client()
    phone = "13900001001"
    reg = _register_phone(product, db, phone)
    web_token = reg.cookies.get("cq_session")
    assert web_token
    user_id = reg.json()["user"]["user_id"]
    assert user_id and len(user_id) >= 16

    # 客户端附带的 tenant_id 无效：仍落服务端固定租户
    row = db.query(
        "SELECT tenant_id, user_id FROM auth_user WHERE mobile = ?", (phone,),
    )
    assert len(row) == 1 and row[0][0] == "default" and row[0][1] == user_id

    # 小程序同手机号登录 -> 同一 user_id；不依赖 Cookie
    mini = product.post(
        "/api/auth/password/login",
        json={"phone": phone, "password": "Pass1234", "client": "miniapp"},
    )
    assert mini.status_code == 200, mini.text
    mini_body = mini.json()
    assert mini_body["user"]["user_id"] == user_id
    assert "cq_session=" not in mini.headers.get("set-cookie", "")
    access = mini_body["access_token"]
    refresh = mini_body["refresh_token"]

    # 网关 /api/auth/me：Web Cookie 与小程序 Bearer 返回同一 user_id
    gw = _gateway_client(monkeypatch)
    cookie_me = gw.get("/api/auth/me", cookies={"cq_session": web_token})
    assert cookie_me.status_code == 200
    assert cookie_me.json()["authenticated"] is True
    assert cookie_me.json()["user"]["user_id"] == user_id
    bearer_me = gw.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"})
    assert bearer_me.status_code == 200
    assert bearer_me.json()["authenticated"] is True
    assert bearer_me.json()["user"]["user_id"] == user_id

    # Web 登出只吊销 Web Cookie 会话，不影响小程序 Bearer
    logout = gw.post("/api/auth/logout", cookies={"cq_session": web_token})
    assert logout.status_code == 200
    assert gw.get("/api/auth/me", cookies={"cq_session": web_token}).json()["authenticated"] is False
    assert gw.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"}).json()["authenticated"] is True

    # 重新 Web 登录；小程序登出只吊销 Bearer 会话，不影响 Web Cookie
    web2 = product.post(
        "/api/auth/password/login", json={"phone": phone, "password": "Pass1234"},
    )
    assert web2.status_code == 200
    web2_token = web2.cookies.get("cq_session")
    assert web2_token
    mini_session = auth_mod.verify_token(access)
    assert mini_session is not None and mini_session.session_id
    mini_logout = product.post(
        "/api/auth/miniapp/logout",
        headers={
            **_headers(phone, session_id=mini_session.session_id),
            "Authorization": f"Bearer {access}",
        },
    )
    assert mini_logout.status_code == 200, mini_logout.text
    assert gw.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"}).json()["authenticated"] is False
    assert gw.get("/api/auth/me", cookies={"cq_session": web2_token}).json()["authenticated"] is True
    assert product.post(
        "/api/auth/miniapp/refresh", json={"refresh_token": refresh},
    ).status_code == 401

    # 客户端传 tenant_id 额外字段不生效（固定租户 default）
    _seed_otp(db, "13900001002", "register", "654321")
    reg2 = product.post(
        "/api/auth/phone/register",
        json={
            "phone": "13900001002", "code": "654321", "grade": "junior_1",
            "password": "Pass1234", "tenant_id": "evil-tenant",
        },
    )
    assert reg2.status_code == 200, reg2.text
    assert db.query(
        "SELECT tenant_id FROM auth_user WHERE mobile = ?", ("13900001002",),
    )[0][0] == "default"
    login_with_tenant = product.post(
        "/api/auth/password/login",
        json={
            "phone": "13900001002", "password": "Pass1234",
            "tenant_id": "evil-tenant", "client": "miniapp",
        },
    )
    assert login_with_tenant.status_code == 200, login_with_tenant.text
    assert login_with_tenant.json()["user"]["tenant_id"] == "default"

    # 运营账号不能登录消费端，消费账号不能登录运营端
    assert gw.post(
        "/api/auth/login", json={"username": "opsadmin", "password": "OpsPass123"},
    ).status_code == 401
    assert product.post(
        "/api/auth/password/login", json={"phone": "opsadmin", "password": "OpsPass123"},
    ).status_code == 401
    ops = _product_client()
    assert ops.post(
        "/api/ops/auth/login", json={"username": phone, "password": "Pass1234"},
    ).status_code == 401
    ops_login = ops.post(
        "/api/ops/auth/login", json={"username": "opsadmin", "password": "OpsPass123"},
    )
    assert ops_login.status_code == 200, ops_login.text
    ops_cookie = ops_login.cookies.get(OPS_SESSION_COOKIE)
    assert ops_cookie

    # 运营会话访问消费端被拒（网关无 cq_session -> 401）
    assert gw.get(
        "/api/consumer/projects", cookies={OPS_SESSION_COOKIE: ops_cookie},
    ).status_code == 401

    # 消费端/租户会话访问 /api/ops/*、/api/billing/ops/*：401/403
    for method, path in (
        ("GET", "/api/ops/accounts"),
        ("GET", "/api/ops/audit"),
        ("GET", "/api/ops/auth/sessions"),
        ("GET", "/api/billing/ops/audit"),
        ("POST", "/api/billing/ops/orders"),
    ):
        resp = gw.request(method, path, cookies={"cq_session": web2_token})
        assert resp.status_code in (401, 403), (path, resp.status_code, resp.text)

    # 直接到产品 BFF：仅消费会话/网关注入头也无法通过运营会话校验
    assert product.get(
        "/api/ops/accounts",
        cookies={"cq_session": web2_token},
        headers=_headers(phone),
    ).status_code == 401
    assert product.get(
        "/api/billing/ops/audit",
        cookies={"cq_session": web2_token},
        headers=_headers(phone),
    ).status_code == 401

    # 运营会话访问运营接口正常；计费运营接口占位 501（不伪造数据）
    assert product.get(
        "/api/ops/accounts", cookies={OPS_SESSION_COOKIE: ops_cookie},
    ).status_code == 200
    billing_placeholder = product.get(
        "/api/billing/ops/audit", cookies={OPS_SESSION_COOKIE: ops_cookie},
    )
    assert billing_placeholder.status_code == 501
    assert billing_placeholder.json()["code"] == "billing_not_available"


def test_j01_gateway_ops_paths_use_independent_ops_session(db, monkeypatch):
    gw = _gateway_client(monkeypatch)
    calls: list[dict] = []

    async def fake_proxy(request, component, path, **kwargs):
        calls.append(
            {
                "component": component,
                "path": path,
                "actor": kwargs.get("actor"),
                "role": kwargs.get("role"),
                "tenant_id": kwargs.get("tenant_id"),
                "headers": {key.lower(): value for key, value in request.headers.items()},
            }
        )
        return JSONResponse({"proxied": path})

    monkeypatch.setattr(console_gateway, "_proxy", fake_proxy)

    # 无 ops 会话：即使带消费/租户 Cookie 也 401，不转发
    assert gw.get(
        "/api/ops/accounts", cookies={"cq_session": "tenant-session"},
    ).status_code == 401
    assert gw.post(
        "/api/billing/ops/orders", cookies={"cq_session": "tenant-session"},
    ).status_code == 401
    assert calls == []

    # 匿名运营登录/探活/退出按运营规则转发，不注入消费身份头
    login = gw.post("/api/ops/auth/login", json={"username": "opsadmin", "password": "x"})
    assert login.status_code == 200
    assert calls[-1]["path"] == "api/ops/auth/login" and calls[-1]["actor"] is None
    me = gw.get("/api/ops/auth/me")
    assert me.status_code == 200 and calls[-1]["path"] == "api/ops/auth/me"

    # 携带 cq_ops_session 后透传转发，不注入 x-cq-* 消费身份
    ok = gw.get("/api/ops/accounts", cookies={OPS_SESSION_COOKIE: "ops-token"})
    assert ok.status_code == 200
    last = calls[-1]
    assert last["component"] == "product" and last["path"] == "api/ops/accounts"
    assert last["actor"] is None and last["role"] is None and last["tenant_id"] is None
    assert "x-cq-user" not in last["headers"]
    assert "x-cq-role" not in last["headers"]
    # 同时带消费 Cookie 也不串扰
    ok2 = gw.get(
        "/api/ops/audit",
        cookies={"cq_session": "consumer", OPS_SESSION_COOKIE: "ops-token"},
    )
    assert ok2.status_code == 200 and calls[-1]["path"] == "api/ops/audit"


# ------------------------------------------------------------------ J-04
def test_j04_deletion_reauth_revoke_all_gate_and_withdraw(db, monkeypatch):
    product = _product_client()
    phone = "13900001005"
    reg = _register_phone(product, db, phone)
    user_id = reg.json()["user"]["user_id"]
    mini = product.post(
        "/api/auth/password/login",
        json={"phone": phone, "password": "Pass1234", "client": "miniapp"},
    )
    assert mini.status_code == 200
    access = mini.json()["access_token"]
    refresh = mini.json()["refresh_token"]

    headers = _headers(phone)
    active_before = db.query(
        "SELECT COUNT(*) FROM auth_session WHERE username = ? AND revoked_at IS NULL",
        (phone,),
    )[0][0]
    assert active_before >= 2
    core_tables = ("core_run", "core_run_event")
    core_before = {table: db.query(f"SELECT COUNT(*) FROM {table}")[0][0] for table in core_tables}
    audit_before = db.query("SELECT COUNT(*) FROM audit_event")[0][0]

    # 无 reauth / 错误 reauth：均被拒绝且不改状态、不吊销会话
    no_reauth = product.post("/api/auth/account/delete/request", json={}, headers=headers)
    assert no_reauth.status_code in (403, 422)
    bad = product.post(
        "/api/auth/account/delete/request", json={"reauth_token": "bad"}, headers=headers,
    )
    assert bad.status_code == 403
    assert consumer_deletion_pending("default", phone) is False
    assert db.query(
        "SELECT COUNT(*) FROM auth_session WHERE username = ? AND revoked_at IS NULL",
        (phone,),
    )[0][0] == active_before

    # reauth 后提交注销申请：进入 30 天冷静期并吊销全部会话（Web + 小程序）
    token = _reauth(product, db, phone)
    requested = product.post(
        "/api/auth/account/delete/request",
        json={"reauth_token": token, "reason": "测试注销"},
        headers=headers,
    )
    assert requested.status_code == 200, requested.text
    body = requested.json()
    assert body["status"] == "pending_deletion"
    assert body["cooling_off_days"] == 30
    assert body["deletion_effective_at"]
    assert "cq_session" in requested.headers.get("set-cookie", "")
    assert consumer_deletion_pending("default", phone) is True
    assert db.query(
        "SELECT COUNT(*) FROM auth_session WHERE username = ? AND revoked_at IS NULL",
        (phone,),
    )[0][0] == 0
    gw = _gateway_client(monkeypatch)
    assert gw.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {access}"},
    ).json()["authenticated"] is False
    assert product.post(
        "/api/auth/miniapp/refresh", json={"refresh_token": refresh},
    ).status_code == 401

    # 冷静期内可重新登录撤销：沿用原账号
    relogin = product.post(
        "/api/auth/password/login", json={"phone": phone, "password": "Pass1234"},
    )
    assert relogin.status_code == 200, relogin.text
    assert relogin.json()["user"]["user_id"] == user_id
    assert relogin.json()["user"]["deletion_pending"] is True
    fresh_token = relogin.cookies.get("cq_session")
    assert fresh_token
    me = gw.get("/api/auth/me", cookies={"cq_session": fresh_token})
    assert me.status_code == 200
    assert me.json()["authenticated"] is True
    assert me.json()["user"]["deletion_pending"] is True

    # 写闸门覆盖项目/上传/Run/计费/充值/订单/会话写操作
    calls: list[str] = []

    async def fake_proxy(request, component, path, **kwargs):
        calls.append(path)
        return JSONResponse({"proxied": path})

    monkeypatch.setattr(console_gateway, "_proxy", fake_proxy)
    blocked = [
        ("POST", "/api/projects", {"name": "p"}),
        ("POST", "/api/consumer/projects", {"name": "p"}),
        ("POST", "/api/consumer/projects/p1/files", {}),
        ("PUT", "/api/consumer/projects/p1", {"name": "n"}),
        ("POST", "/api/consumer/workspace/default-project", {}),
        ("DELETE", "/api/consumer/projects/p1", None),
        ("POST", "/api/runs", {"message": "hi"}),
        ("POST", "/api/runs/r1/cancel", {}),
        ("POST", "/api/runs/r1/steer", {"message": "x"}),
        ("POST", "/api/billing/orders", {"package_id": "pkg"}),
        ("POST", "/api/billing/recharge", {"amount_cents": 100}),
        ("POST", "/api/billing/accounts/a1/grant", {"credits": 10}),
        ("POST", "/api/billing/refund", {"order_id": "o1"}),
        ("PATCH", "/api/sessions/s1", {"name": "x"}),
    ]
    for method, path, payload in blocked:
        resp = gw.request(method, path, json=payload, cookies={"cq_session": fresh_token})
        assert resp.status_code == 403, (path, resp.status_code, resp.text)
        assert resp.json()["code"] == "account_pending_deletion", path
    assert calls == []
    # 账号安全类写操作（reauth 发送）不被 pending 闸门拦截
    allowed = gw.post("/api/auth/reauth/send-code", cookies={"cq_session": fresh_token})
    assert allowed.json().get("code") != "account_pending_deletion"

    # 冷静期内撤销：沿用原账号，不重复建户，字段清空
    withdraw = product.post("/api/auth/account/delete/withdraw", headers=headers)
    assert withdraw.status_code == 200, withdraw.text
    assert withdraw.json()["status"] == "active"
    assert consumer_deletion_pending("default", phone) is False
    rows = db.query(
        "SELECT user_id, status, deleted_at, deletion_requested_at, deletion_effective_at "
        "FROM auth_user WHERE tenant_id = 'default' AND username = ?",
        (phone,),
    )
    assert len(rows) == 1
    assert rows[0][0] == user_id and rows[0][1] == "active"
    assert rows[0][2] is None and rows[0][3] is None and rows[0][4] is None
    assert db.query("SELECT COUNT(*) FROM auth_user WHERE mobile = ?", (phone,))[0][0] == 1

    # 撤销后原账号可登录且写闸门解除
    login_again = product.post(
        "/api/auth/password/login", json={"phone": phone, "password": "Pass1234"},
    )
    assert login_again.status_code == 200
    assert login_again.json()["user"]["user_id"] == user_id
    calls.clear()
    allowed_write = gw.post(
        "/api/consumer/projects", json={"name": "ok"}, cookies={"cq_session": fresh_token},
    )
    assert allowed_write.status_code == 200
    assert calls == ["api/consumer/projects"]

    core_after = {table: db.query(f"SELECT COUNT(*) FROM {table}")[0][0] for table in core_tables}
    assert core_before == core_after
    # 审计事件只追加不删除（认证事件会新增，但不得清理历史）
    assert db.query("SELECT COUNT(*) FROM audit_event")[0][0] >= audit_before


def test_j04_completion_with_billing_cleanup(db):
    product = _product_client()
    phone = "13900001006"
    reg = _register_phone(product, db, phone)
    user_id = reg.json()["user"]["user_id"]
    headers = _headers(phone)
    core_tables = ("core_run", "core_run_event")

    no_request = product.post("/api/auth/account/delete/confirm", headers=headers)
    assert no_request.status_code == 400
    assert no_request.json()["code"] == "no_deletion_request"

    token = _reauth(product, db, phone)
    request = product.post(
        "/api/auth/account/delete/request",
        json={"reauth_token": token},
        headers=headers,
    )
    assert request.status_code == 200, request.text
    cooling = product.post("/api/auth/account/delete/confirm", headers=headers)
    assert cooling.status_code == 409
    assert cooling.json()["code"] == "deletion_cooling_off"
    assert cooling.json()["remaining_seconds"] > 0

    # 模拟冷静期已到期：期满完成清理（账号停用匿名化/释放手机号/计费账户 closed/
    # 消费端数据清理；财务按伪名保留；Core 数据不变）
    from cangqing_product import billing

    billing.resolve_personal_account(db, user_id, "default")
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    db.execute(
        "UPDATE auth_user SET deletion_effective_at = ? WHERE tenant_id = 'default' AND username = ?",
        (past, phone),
    )
    core_before = {table: db.query(f"SELECT COUNT(*) FROM {table}")[0][0] for table in core_tables}
    due = product.post("/api/auth/account/delete/confirm", headers=headers)
    assert due.status_code == 200, due.text
    body = due.json()
    assert body["status"] == "deleted"
    assert body["code"] == "account_deletion_completed"
    assert body["cleaned"]["bill_account_closed"] is True
    assert body["cleaned"]["phone_released"] is True
    row = db.query(
        "SELECT status, deleted_at, deletion_requested_at, deletion_effective_at, user_id, "
        "username, mobile FROM auth_user WHERE tenant_id = 'default' AND user_id = ?",
        (user_id,),
    )[0]
    assert row[0] == "disabled" and row[1] is not None and row[2] is not None
    assert row[4] == user_id
    assert str(row[5]).startswith("deleted_") and str(row[6]) == ""
    assert db.query("SELECT COUNT(*) FROM auth_user WHERE mobile = ?", (phone,))[0][0] == 0
    acct = db.query("SELECT status FROM billing_account WHERE user_id = ?", (user_id,))
    assert acct and acct[0][0] == "closed"
    wallet = db.query("SELECT status FROM credit_wallet WHERE user_id = ?", (user_id,))
    assert wallet and wallet[0][0] == "frozen"
    core_after = {table: db.query(f"SELECT COUNT(*) FROM {table}")[0][0] for table in core_tables}
    assert core_before == core_after
    # 完成注销后不可找回/撤销（终态）
    withdrawn = product.post("/api/auth/account/delete/withdraw", headers=headers)
    assert withdrawn.status_code in (401, 403)
    assert db.query("SELECT COUNT(*) FROM auth_user WHERE user_id = ?", (user_id,))[0][0] == 1


# ------------------------------------------------------------------ J-19
def test_j19_device_consent_minimal_fields_cross_end_and_versions(db):
    product = _product_client()
    phone = "13900001011"
    reg = _register_phone(product, db, phone)
    user_id = reg.json()["user"]["user_id"]
    headers_a = _headers(phone)
    headers_b = _headers("13900001012")

    ops = _product_client()
    assert ops.post(
        "/api/ops/auth/login", json={"username": "opsadmin", "password": "OpsPass123"},
    ).status_code == 200

    # 未发布设备告知：不登记
    no_notice = product.post(
        "/api/devices/register",
        json={"client_type": "web", "device_key": "raw-key", "consent_version": "v1"},
        headers=headers_a,
    )
    assert no_notice.status_code == 409
    assert no_notice.json()["code"] == "device_notice_unavailable"
    assert db.query("SELECT COUNT(*) FROM user_device")[0][0] == 0

    def publish_doc(doc_type: str, version: str, title: str) -> str:
        created = ops.post(
            "/api/ops/privacy-documents",
            json={
                "doc_type": doc_type, "version": version, "title": title,
                "content": f"{title} {version} 正文",
            },
        )
        assert created.status_code == 200, created.text
        doc_id = created.json()["document"]["doc_id"]
        published = ops.post(
            f"/api/ops/privacy-documents/{doc_id}/publish", json={},
        )
        assert published.status_code == 200, published.text
        return doc_id

    notice_v1_id = publish_doc("device_info_notice", "v1", "设备信息采集告知")
    # 未同意/无版本/错误版本/仅伪造版本字符串均拒绝登记
    no_version = product.post(
        "/api/devices/register",
        json={"client_type": "web", "device_key": "raw-key"},
        headers=headers_a,
    )
    assert no_version.status_code == 409
    assert no_version.json()["code"] == "device_consent_required"
    outdated = product.post(
        "/api/devices/register",
        json={"client_type": "web", "device_key": "raw-key", "consent_version": "v0"},
        headers=headers_a,
    )
    assert outdated.status_code == 409
    assert outdated.json()["code"] == "privacy_version_outdated"
    unaccepted = product.post(
        "/api/devices/register",
        json={"client_type": "web", "device_key": "raw-key", "consent_version": "v1"},
        headers=headers_a,
    )
    assert unaccepted.status_code == 409
    assert unaccepted.json()["code"] == "device_consent_required"
    assert db.query("SELECT COUNT(*) FROM user_device")[0][0] == 0

    # Web 接受告知；小程序重复接受幂等且保留首次 client_type（跨端共享 user_id）
    accepted = product.post(
        "/api/privacy/consents",
        json={"doc_type": "device_info_notice", "doc_version": "v1", "client_type": "web"},
        headers=headers_a,
    )
    assert accepted.status_code == 200 and accepted.json()["duplicate"] is False
    dup = product.post(
        "/api/privacy/consents",
        json={"doc_type": "device_info_notice", "doc_version": "v1", "client_type": "miniapp"},
        headers=headers_a,
    )
    assert dup.status_code == 200 and dup.json()["duplicate"] is True
    assert dup.json()["consent"]["client_type"] == "web"
    consents = product.get("/api/privacy/consents", headers=headers_a).json()["items"]
    assert len(consents) == 1 and consents[0]["doc_version"] == "v1"

    raw_key = "secret-device-key-raw-123"
    reg_web = product.post(
        "/api/devices/register",
        json={
            "client_type": "web", "device_key": raw_key, "device_type": "desktop",
            "device_model": "TestModel", "os_name": "Windows", "os_version": "11",
            "browser_name": "Chrome", "browser_version": "131", "app_version": "0.1.0",
            "consent_version": "v1",
            # 超范围/敏感额外字段应被忽略，不落库不回显
            "imei": "860000000000000", "location": {"lat": 1, "lng": 2}, "user_id": "hijack",
        },
        headers=headers_a,
    )
    assert reg_web.status_code == 200, reg_web.text
    device = reg_web.json()["device"]
    assert device["client_type"] == "web" and device["consent_version"] == "v1"
    assert device["device_label"] == "Chrome 131 · Windows 11"
    reg_text = json.dumps(reg_web.json(), ensure_ascii=False)
    for secret in (raw_key, "860000000000000", "hijack"):
        assert secret not in reg_text
    assert "device_key_hash" not in device and "last_ip_masked" not in device
    row = db.query(
        "SELECT user_id, device_key_hash, device_type, os_name, browser_name, app_version, consent_version "
        "FROM user_device WHERE device_id = ?",
        (device["device_id"],),
    )[0]
    assert row[0] == user_id
    assert row[1] == hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
    assert row[1] != raw_key
    assert tuple(row[2:]) == ("desktop", "Windows", "Chrome", "0.1.0", "v1")

    # 仅本人可查/移除
    assert product.get("/api/devices", headers=headers_a).json()["items"][0]["device_id"] == device["device_id"]
    assert product.get("/api/devices", headers=headers_b).json()["items"] == []
    assert product.delete(f"/api/devices/{device['device_id']}", headers=headers_b).status_code == 404

    # 设备告知独立版本 v2：v1 归档历史保留，未接受 v2 不得登记
    publish_doc("device_info_notice", "v2", "设备信息采集告知")
    versions = ops.get("/api/ops/privacy-documents/device_info_notice/versions")
    assert versions.status_code == 200
    by_version = {item["version"]: item for item in versions.json()["items"]}
    assert by_version["v1"]["status"] == "archived" and by_version["v1"]["doc_id"] == notice_v1_id
    assert by_version["v2"]["status"] == "published"
    # 同类型同版本草稿不可覆盖历史
    duplicate = ops.post(
        "/api/ops/privacy-documents",
        json={"doc_type": "device_info_notice", "version": "v1", "title": "覆盖", "content": "x"},
    )
    assert duplicate.status_code == 409
    # 草稿可改/删，不影响生效版本与历史
    draft = ops.post(
        "/api/ops/privacy-documents",
        json={"doc_type": "device_info_notice", "version": "v3", "title": "草稿", "content": "draft"},
    )
    assert draft.status_code == 200, draft.text
    draft_id = draft.json()["document"]["doc_id"]
    assert ops.patch(
        f"/api/ops/privacy-documents/{draft_id}", json={"title": "草稿修改"},
    ).status_code == 200
    current = product.get("/api/privacy/documents/device_info_notice/current").json()["document"]
    assert current["version"] == "v2"
    assert ops.delete(f"/api/ops/privacy-documents/{draft_id}").status_code == 200

    stale = product.post(
        "/api/devices/register",
        json={"client_type": "web", "device_key": raw_key, "consent_version": "v1"},
        headers=headers_a,
    )
    assert stale.status_code == 409 and stale.json()["code"] == "privacy_version_outdated"
    not_agreed_v2 = product.post(
        "/api/devices/register",
        json={"client_type": "web", "device_key": raw_key, "consent_version": "v2"},
        headers=headers_a,
    )
    assert not_agreed_v2.status_code == 409
    assert not_agreed_v2.json()["code"] == "device_consent_required"

    # 小程序端接受 v2（同一 user_id 跨端共享），第二台设备登记并更新 Web 设备同意版本
    acc2 = product.post(
        "/api/privacy/consents",
        json={"doc_type": "device_info_notice", "doc_version": "v2", "client_type": "miniapp"},
        headers=headers_a,
    )
    assert acc2.status_code == 200 and acc2.json()["duplicate"] is False
    reg_mini = product.post(
        "/api/devices/register",
        json={
            "client_type": "miniapp", "device_key": "mini-device-key",
            "device_type": "mobile", "os_name": "iOS", "os_version": "17",
            "app_version": "1.0.0", "consent_version": "v2",
        },
        headers=headers_a,
    )
    assert reg_mini.status_code == 200, reg_mini.text
    mini_device = reg_mini.json()["device"]
    assert mini_device["client_type"] == "miniapp" and mini_device["consent_version"] == "v2"
    refreshed_web = product.post(
        "/api/devices/register",
        json={"client_type": "web", "device_key": raw_key, "consent_version": "v2"},
        headers=headers_a,
    )
    assert refreshed_web.status_code == 200
    assert refreshed_web.json()["device"]["device_id"] == device["device_id"]
    assert refreshed_web.json()["device"]["consent_version"] == "v2"
    listed = product.get("/api/devices", headers=headers_a).json()["items"]
    assert {item["client_type"] for item in listed} == {"web", "miniapp"}
    removed = product.delete(f"/api/devices/{device['device_id']}", headers=headers_a)
    assert removed.status_code == 200
    remaining = product.get("/api/devices", headers=headers_a).json()["items"]
    assert [item["device_id"] for item in remaining] == [mini_device["device_id"]]
    # 历史接受记录只增保留（v1 + v2）
    consent_items = product.get("/api/privacy/consents", headers=headers_a).json()["items"]
    assert {item["doc_version"] for item in consent_items} == {"v1", "v2"}

    # 四类协议独立版本 + 跨端幂等接受 + 已发布不可改/删
    for doc_type, version in (
        ("privacy_policy", "2026.12"),
        ("user_agreement", "2026.12"),
        ("third_party_services", "2026.12"),
        ("personal_info_collection_list", "2026.12"),
    ):
        doc_id = publish_doc(doc_type, version, doc_type)
        hist = product.get(f"/api/privacy/documents/{doc_type}/versions/{version}")
        assert hist.status_code == 200 and hist.json()["document"]["version"] == version
        first = product.post(
            "/api/privacy/consents",
            json={"doc_type": doc_type, "doc_version": version, "client_type": "web"},
            headers=headers_a,
        )
        second = product.post(
            "/api/privacy/consents",
            json={"doc_type": doc_type, "doc_version": version, "client_type": "miniapp"},
            headers=headers_a,
        )
        assert first.status_code == 200 and second.status_code == 200
        assert second.json()["duplicate"] is True
        assert ops.patch(
            f"/api/ops/privacy-documents/{doc_id}", json={"title": "改"},
        ).status_code == 409
        assert ops.delete(f"/api/ops/privacy-documents/{doc_id}").status_code == 409


# ------------------------------------------------------------------ 匿名白名单回归
def test_w2_anonymous_whitelist_and_other_endpoints_401(db, monkeypatch):
    gw = _gateway_client(monkeypatch)
    calls: list[dict] = []

    async def fake_proxy(request, component, path, **kwargs):
        calls.append(
            {"path": path, "actor": kwargs.get("actor"), "component": component}
        )
        return JSONResponse({"proxied": path})

    monkeypatch.setattr(console_gateway, "_proxy", fake_proxy)

    public = [
        ("GET", "/api/consumer/grade-options", None),
        ("POST", "/api/auth/phone/send-code", {"phone": "13900000000"}),
        ("POST", "/api/auth/phone/register", {}),
        ("POST", "/api/auth/phone/login", {}),
        ("POST", "/api/auth/password/login", {}),
        ("POST", "/api/auth/password/reset", {}),
        ("POST", "/api/auth/miniapp/session", {}),
        ("POST", "/api/auth/miniapp/refresh", {}),
        ("POST", "/api/auth/miniapp/phone/login", {}),
        ("POST", "/api/auth/miniapp/phone/register", {}),
        ("POST", "/api/auth/miniapp/phone/complete", {}),
        ("GET", "/api/auth/wechat/status", None),
        ("GET", "/api/auth/wechat/providers", None),
        ("GET", "/api/auth/wechat/login", None),
        ("GET", "/api/auth/wechat/callback", None),
        ("GET", "/api/privacy/documents/privacy_policy/current", None),
        ("GET", "/api/privacy/documents/privacy_policy/versions/2026.12", None),
        ("POST", "/api/billing/payments/callback/mock", {}),
        ("POST", "/api/billing/payments/callback/wechat_web", {}),
    ]
    for method, path, payload in public:
        resp = gw.request(method, path, json=payload)
        assert resp.status_code == 200, (path, resp.status_code, resp.text)
        assert calls[-1]["path"] == f"api/{path[len('/api/'):]}"
        assert calls[-1]["actor"] is None

    calls.clear()
    protected = [
        ("GET", "/api/projects", None),
        ("POST", "/api/consumer/projects", {"name": "p"}),
        ("GET", "/api/runs", None),
        ("POST", "/api/runs", {"message": "x"}),
        ("GET", "/api/privacy/consents", None),
        (
            "POST",
            "/api/privacy/consents",
            {"doc_type": "privacy_policy", "doc_version": "x", "client_type": "web"},
        ),
        ("GET", "/api/devices", None),
        ("POST", "/api/devices/register", {}),
        ("GET", "/api/auth/sessions", None),
        ("POST", "/api/auth/password/set", {}),
        ("POST", "/api/auth/phone/change", {}),
        ("PUT", "/api/consumer/profile", {"grade": "junior_1"}),
        ("GET", "/api/ops/accounts", None),
        ("POST", "/api/ops/accounts", {}),
        ("GET", "/api/ops/audit", None),
        ("GET", "/api/billing/ops/audit", None),
        ("POST", "/api/billing/orders", {"package_id": "pkg-x"}),
    ]
    for method, path, payload in protected:
        resp = gw.request(method, path, json=payload)
        assert resp.status_code == 401, (path, resp.status_code, resp.text)
    assert calls == []
