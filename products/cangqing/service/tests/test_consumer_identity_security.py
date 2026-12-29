"""B1 收尾专项测试：账号安全、reauth、换绑/解绑、注销冷静期、小程序 Token 会话。

覆盖 migration 074、密码设置/重置/登录、reauth、微信身份列表与解绑、
手机号换绑、注销申请/撤销与冷静期写闸门、小程序 login_ticket 完成绑定、
Refresh 轮换检测与 miniapp 登出。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import consumer_auth
from cangqing_product.consumer_auth import (
    account_public_fields,
    consumer_deletion_pending,
    create_consumer_auth_router,
)
from cangqing_product.runtime.services import auth as auth_mod
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "cd" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/b1.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.delenv("CQ_PRODUCT_TENANT", raising=False)
    monkeypatch.delenv("CQ_WECHAT_MINIAPP_APP_ID", raising=False)
    monkeypatch.delenv("CQ_WECHAT_MINIAPP_APP_SECRET", raising=False)
    database = Database()
    database.init()
    yield database
    database.close()


def _app_client() -> TestClient:
    app = FastAPI()
    app.include_router(create_consumer_auth_router())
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
            (now + timedelta(minutes=10)).isoformat(), now.isoformat(),
        ),
    )


def _register_phone(
    client: TestClient, db, phone: str = "13900000001", *,
    password: str | None = "Pass1234", grade: str = "junior_1",
    headers: dict[str, str] | None = None,
) -> dict:
    _seed_otp(db, phone, "register", "654321")
    body: dict = {"phone": phone, "code": "654321", "grade": grade}
    if password:
        body["password"] = password
    resp = client.post("/api/auth/phone/register", json=body, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _reauth(client: TestClient, db, phone: str, username: str | None = None) -> str:
    _seed_otp(db, phone, "reauth", "222333")
    resp = client.post(
        "/api/auth/reauth/verify",
        json={"code": "222333"},
        headers=_headers(username or phone),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["reauth_token"]


def test_migration_074_schema(db):
    assert db.schema_current() is True
    assert "074" in db.applied_versions()
    tables = set(db.table_names())
    assert "auth_verification" in tables
    user_cols = {row[1] for row in db.query("PRAGMA table_info(auth_user)")}
    for name in (
        "phone_verified_at", "password_usable", "deletion_requested_at",
        "deletion_effective_at", "deleted_at",
    ):
        assert name in user_cols
    session_cols = {row[1] for row in db.query("PRAGMA table_info(auth_session)")}
    for name in ("client_type", "device_info", "refresh_token_hash", "refresh_expires_at"):
        assert name in session_cols


def test_phone_register_password_login_and_payload(db):
    client = _app_client()
    data = _register_phone(client, db, "13900000011", password="Pass1234")
    user = data["user"]
    assert user["masked_phone"] == "139****0011"
    assert user["phone_bound"] is True
    assert user["password_usable"] is True
    assert user["grade"] == "junior_1"
    assert data["needs_grade"] is False
    assert user["user_id"]

    # 密码登录（小程序客户端返回 Bearer）
    ok = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000011", "password": "Pass1234", "client": "miniapp"},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["access_token"] and body["refresh_token"]
    assert body["user"]["user_id"] == user["user_id"]
    assert body["needs_grade"] is False

    wrong = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000011", "password": "BadPass"},
    )
    assert wrong.status_code == 401

    # 未设置密码的手机注册账号不可用随机占位密码登录
    _register_phone(client, db, "13900000012", password=None)
    no_pwd = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000012", "password": "anything"},
    )
    assert no_pwd.status_code == 401


def test_reauth_password_set_and_reset(db):
    client = _app_client()
    _register_phone(client, db, "13900000021", password=None)
    headers = _headers("13900000021")

    # 未携带 reauth：拒绝
    denied = client.post(
        "/api/auth/password/set",
        json={"password": "NewPass123", "reauth_token": "bad"},
        headers=headers,
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "reauth_required"

    token = _reauth(client, db, "13900000021")
    # 一次性：成功使用后再次使用同一 token 拒绝
    ok = client.post(
        "/api/auth/password/set",
        json={"password": "NewPass123", "reauth_token": token},
        headers=headers,
    )
    assert ok.status_code == 200, ok.text
    reuse = client.post(
        "/api/auth/password/set",
        json={"password": "OtherPass123", "reauth_token": token},
        headers=headers,
    )
    assert reuse.status_code == 403
    assert client.post(
        "/api/auth/password/login",
        json={"phone": "13900000021", "password": "NewPass123"},
    ).status_code == 200

    # 找回密码：手机 OTP 重置，吊销全部会话
    _seed_otp(db, "13900000021", "reset_password", "888999")
    reset = client.post(
        "/api/auth/password/reset",
        json={"phone": "13900000021", "code": "888999", "new_password": "ResetPass123"},
    )
    assert reset.status_code == 200, reset.text
    assert client.post(
        "/api/auth/password/login",
        json={"phone": "13900000021", "password": "NewPass123"},
    ).status_code == 401
    assert client.post(
        "/api/auth/password/login",
        json={"phone": "13900000021", "password": "ResetPass123"},
    ).status_code == 200
    revoked = db.query(
        "SELECT COUNT(*) FROM auth_session WHERE tenant_id='default' AND username='13900000021' "
        "AND revoked_at IS NOT NULL"
    )
    assert int(revoked[0][0]) >= 1


def test_identities_bind_unbind_and_last_login_protection(db):
    client = _app_client()
    _register_phone(client, db, "13900000031", password="Pass1234")
    headers = _headers("13900000031")

    # 开发模式绑定当前微信
    bind = client.post("/api/auth/miniapp/bind", json={"nickname": "小知"}, headers=headers)
    assert bind.status_code == 200, bind.text
    identities = client.get("/api/auth/identities", headers=headers)
    assert identities.status_code == 200
    items = identities.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["provider"] == "wechat"
    assert item["provider_type"] == "miniapp"
    assert item["openid_masked"].startswith("mp:") and "13900000031" not in item["openid_masked"]
    assert item["can_unbind"] is True

    # 未 reauth 解绑拒绝
    no_reauth = client.request(
        "DELETE", f"/api/auth/identities/{item['identity_id']}", headers=headers,
    )
    assert no_reauth.status_code == 403
    token = _reauth(client, db, "13900000031")
    ok = client.request(
        "DELETE", f"/api/auth/identities/{item['identity_id']}",
        headers={**headers, "x-reauth-token": token},
    )
    assert ok.status_code == 200, ok.text
    assert client.get("/api/auth/identities", headers=headers).json()["items"] == []

    # 仅有微信、无手机号的账号不允许解绑（唯一登录方式）
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, email, mobile, title, source, "
        "password_usable) VALUES (?,?,?, 'member', 'active', ?,?,?,?, '', '', '', 'wechat', 1)",
        ("default", "wx_only", "x", now, now, "u-wx-only", "微信用户"),
    )
    db.execute(
        "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, nickname, "
        "avatar_url, bound_at) VALUES (?,?,?,?,?,?,?,?)",
        ("default", "wxonlyopenid", "", "u-wx-only", "wx_only", "微信用户", "", now),
    )
    from cangqing_product.runtime.services.auth import hash_password

    db.execute(
        "UPDATE auth_user SET password_hash = ? WHERE tenant_id='default' AND username='wx_only'",
        (hash_password("Pass1234"),),
    )
    wx_headers = _headers("wx_only")
    verify = client.post(
        "/api/auth/reauth/verify",
        json={"password": "Pass1234"},
        headers=wx_headers,
    )
    assert verify.status_code == 200, verify.text
    wx_token = verify.json()["reauth_token"]
    wx_items = client.get("/api/auth/identities", headers=wx_headers).json()["items"]
    assert wx_items and wx_items[0]["can_unbind"] is False
    denied = client.request(
        "DELETE", f"/api/auth/identities/{wx_items[0]['identity_id']}",
        headers={**wx_headers, "x-reauth-token": wx_token},
    )
    assert denied.status_code == 400
    assert denied.json()["code"] == "last_login_method"


def test_phone_change_flow_and_conflict(db):
    client = _app_client()
    _register_phone(client, db, "13900000041", password="Pass1234")
    _register_phone(client, db, "13900000042", password="Pass1234")
    headers = _headers("13900000041")

    # 目标手机号已占用 → 409，不消耗 reauth token
    token = _reauth(client, db, "13900000041")
    _seed_otp(db, "13900000042", "change_phone_new", "111222")
    conflict = client.post(
        "/api/auth/phone/change",
        json={"new_phone": "13900000042", "code": "111222", "reauth_token": token},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "phone_conflict"

    # 换绑到新手机号（复用同一个未消耗 reauth token）
    _seed_otp(db, "13900000049", "change_phone_new", "333444")
    changed = client.post(
        "/api/auth/phone/change",
        json={"new_phone": "13900000049", "code": "333444", "reauth_token": token},
        headers=headers,
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["masked_phone"] == "139****0049"
    row = db.query(
        "SELECT username, mobile, phone_verified_at FROM auth_user "
        "WHERE tenant_id='default' AND username='13900000041'"
    )[0]
    assert row[1] == "13900000049" and row[2]
    # 新号码可密码登录并复用同一 user_id
    login = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000049", "password": "Pass1234"},
    )
    assert login.status_code == 200, login.text
    # 旧号码不能再作为手机号登录
    old_login = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000041", "password": "Pass1234"},
    )
    assert old_login.status_code == 401


def test_account_delete_request_withdraw_and_gateway_block(db, monkeypatch):
    client = _app_client()
    _register_phone(client, db, "13900000051", password="Pass1234")
    login = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000051", "password": "Pass1234", "client": "miniapp"},
    )
    assert login.status_code == 200, login.text
    access_token = login.json()["access_token"]
    headers = _headers("13900000051")

    token = _reauth(client, db, "13900000051")
    req = client.post(
        "/api/auth/account/delete/request",
        json={"reauth_token": token, "reason": "测试注销"},
        headers=headers,
    )
    assert req.status_code == 200, req.text
    body = req.json()
    assert body["status"] == "pending_deletion"
    assert body["cooling_off_days"] == 30
    assert body["deletion_effective_at"]
    assert consumer_deletion_pending("default", "13900000051") is True
    fields = account_public_fields("default", "13900000051")
    assert fields["deletion_pending"] is True

    # 全部会话被吊销（含当前 Bearer 会话）
    active = db.query(
        "SELECT COUNT(*) FROM auth_session WHERE tenant_id='default' AND username='13900000051' "
        "AND revoked_at IS NULL"
    )
    assert int(active[0][0]) == 0

    # 冷静期内网关写操作被拦截（新项目/新 Run/上传等）
    from cangqing_product.runtime.services.console_gateway import build_console_gateway

    monkeypatch.setenv("CQ_PRODUCT_URL", "http://product.test")
    gateway_app = FastAPI()
    build_console_gateway(gateway_app)
    gw = TestClient(gateway_app)
    blocked = gw.post(
        "/api/consumer/projects",
        json={"name": "x"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert blocked.status_code in (401, 403)
    # 账户会话已吊销：Bearer 失效后统一拒绝
    if blocked.status_code == 403:
        assert blocked.json().get("code") in (
            "account_pending_deletion", "unauthorized",
        )

    # 冷静期内可撤销（沿用原账户）
    withdraw = client.post("/api/auth/account/delete/withdraw", headers=headers)
    assert withdraw.status_code == 200, withdraw.text
    assert consumer_deletion_pending("default", "13900000051") is False
    fields = account_public_fields("default", "13900000051")
    assert fields["deletion_pending"] is False

    # 撤销后可正常登录
    again = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000051", "password": "Pass1234"},
    )
    assert again.status_code == 200, again.text
    # 重复撤销 → 400
    second = client.post("/api/auth/account/delete/withdraw", headers=headers)
    assert second.status_code == 400


def test_gateway_blocks_write_only_while_pending_deletion(db, monkeypatch):
    """网关写闸门（不吊销会话时也能拦截新业务写操作）。"""
    client = _app_client()
    _register_phone(client, db, "13900000061", password="Pass1234")
    login = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000061", "password": "Pass1234", "client": "miniapp"},
    )
    access_token = login.json()["access_token"]
    now_dt = datetime.now(timezone.utc)
    db.execute(
        "UPDATE auth_user SET deletion_requested_at = ?, deletion_effective_at = ? "
        "WHERE tenant_id='default' AND username='13900000061'",
        (now_dt.isoformat(), (now_dt + timedelta(days=30)).isoformat()),
    )
    from cangqing_product.runtime.services.console_gateway import build_console_gateway

    monkeypatch.setenv("CQ_PRODUCT_URL", "http://product.test")
    gateway_app = FastAPI()
    build_console_gateway(gateway_app)
    gw = TestClient(gateway_app)
    blocked = gw.post(
        "/api/consumer/projects",
        json={"name": "x"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "account_pending_deletion"
    # 账号安全类写操作不在闸门拦截范围（继续转发，而非 403 pending）
    allowed = gw.post(
        "/api/auth/reauth/send-code",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert not (
        allowed.status_code == 403
        and allowed.json().get("code") == "account_pending_deletion"
    )


def test_miniapp_ticket_complete_refresh_rotation_logout(db, monkeypatch):
    client = _app_client()
    monkeypatch.setenv("CQ_WECHAT_MINIAPP_APP_ID", "wx-app-id")
    monkeypatch.setenv("CQ_WECHAT_MINIAPP_APP_SECRET", "wx-app-secret")

    async def fake_openid(code: str):
        assert code == "real-code"
        return "openid-xyz", "unionid-xyz"

    monkeypatch.setattr(consumer_auth, "_miniapp_openid_from_code", fake_openid)

    ticket_resp = client.post("/api/auth/miniapp/session", json={"code": "real-code"})
    assert ticket_resp.status_code == 200, ticket_resp.text
    ticket = ticket_resp.json()["login_ticket"]
    assert ticket_resp.json()["need_phone_verification"] is True

    _seed_otp(db, "13900000071", "login", "555666")
    completed = client.post(
        "/api/auth/miniapp/phone/complete",
        json={"login_ticket": ticket, "phone": "13900000071", "code": "555666"},
    )
    assert completed.status_code == 200, completed.text
    tokens = completed.json()
    assert tokens["access_token"] and tokens["refresh_token"]
    assert tokens["user"]["phone_bound"] is True
    assert tokens["is_new_user"] is True

    # ticket 一次性
    reuse = client.post(
        "/api/auth/miniapp/phone/complete",
        json={"login_ticket": ticket, "phone": "13900000071", "code": "555666"},
    )
    assert reuse.status_code == 400

    # Refresh 轮换：旧 refresh 复用被拒绝
    refreshed = client.post(
        "/api/auth/miniapp/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert refreshed.status_code == 200, refreshed.text
    new_tokens = refreshed.json()
    reused = client.post(
        "/api/auth/miniapp/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert reused.status_code == 401
    assert reused.json()["code"] == "refresh_reused"
    rotated = client.post(
        "/api/auth/miniapp/refresh",
        json={"refresh_token": new_tokens["refresh_token"]},
    )
    assert rotated.status_code == 200, rotated.text

    # 小程序登出吊销当前会话（Bearer 会话后续 refresh 失效）
    session_id = db.query(
        "SELECT id FROM auth_session WHERE tenant_id='default' AND username='13900000071' "
        "AND revoked_at IS NULL ORDER BY created_at DESC LIMIT 1"
    )[0][0]
    logout = client.post(
        "/api/auth/miniapp/logout",
        headers=_headers("13900000071", session_id=str(session_id)),
    )
    assert logout.status_code == 200, logout.text
    assert logout.json()["revoked"] >= 1
    after_logout = client.post(
        "/api/auth/miniapp/refresh",
        json={"refresh_token": rotated.json()["refresh_token"]},
    )
    assert after_logout.status_code == 401


def test_sessions_dedupe_same_device_and_friendly_labels(db, monkeypatch):
    """同设备重复登录只保留一条活跃会话；不同设备保留；列表聚合旧重复数据并给简洁设备标签。"""
    from cangqing_product.runtime.services import auth as auth_service

    client = _app_client()
    chrome_ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    _register_phone(
        client, db, "13900000091", password="Pass1234",
        headers={"X-Device-Key": "web-device-A", "User-Agent": chrome_ua},
    )
    # 同一设备键 + 同一 UA 重复密码登录 → 只保留 1 条 web 活跃会话
    for _ in range(2):
        resp = client.post(
            "/api/auth/password/login",
            json={"phone": "13900000091", "password": "Pass1234"},
            headers={"X-Device-Key": "web-device-A", "User-Agent": chrome_ua},
        )
        assert resp.status_code == 200, resp.text
    active = db.query(
        "SELECT id, device_info FROM auth_session WHERE tenant_id='default' "
        "AND username='13900000091' AND client_type='web' AND revoked_at IS NULL"
    )
    assert len(active) == 1
    assert str(active[0][1]).startswith("dk:")
    # 换一个设备键（即使 UA 相同）保留为另一台设备
    second = client.post(
        "/api/auth/password/login",
        json={"phone": "13900000091", "password": "Pass1234"},
        headers={"X-Device-Key": "web-device-B", "User-Agent": chrome_ua},
    )
    assert second.status_code == 200
    active = db.query(
        "SELECT id FROM auth_session WHERE tenant_id='default' "
        "AND username='13900000091' AND client_type='web' AND revoked_at IS NULL"
    )
    assert len(active) == 2

    items = auth_service.list_sessions("default", "13900000091")
    assert len(items) == 2
    assert all(item["device_label"] == "Chrome 131 · Windows" for item in items)
    assert all("device_info" not in item for item in items)

    # 旧版重复会话（无设备键、相同 UA）聚合为一条，退出时一并吊销
    now = datetime.now(timezone.utc)
    for i in range(2):
        db.execute(
            "INSERT INTO auth_session "
            "(id, tenant_id, username, source_key, user_agent, created_at, last_seen_at, "
            "expires_at, user_id, client_type, device_info) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"legacy-{i}", "default", "13900000091", "127.0.0.1",
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
                "AppleWebKit/605.1.15 (KHTML, like Gecko) MicroMessenger/8.0.50 miniProgram",
                now.isoformat(), now.isoformat(), (now + timedelta(days=1)).isoformat(),
                "", "miniapp", "",
            ),
        )
    grouped = auth_service.list_sessions("default", "13900000091")
    miniapp_group = [item for item in grouped if item["client_type"] == "miniapp"]
    assert len(miniapp_group) == 1
    assert miniapp_group[0]["session_count"] == 2
    assert miniapp_group[0]["device_label"] == "微信小程序 · iOS 17"
    assert set(miniapp_group[0]["session_ids"]) == {"legacy-0", "legacy-1"}
    assert auth_service.revoke_session(
        miniapp_group[0]["id"], tenant_id="default", username="13900000091",
        include_device_group=True,
    ) is True
    rows = db.query(
        "SELECT id FROM auth_session WHERE id IN ('legacy-0','legacy-1') AND revoked_at IS NULL"
    )
    assert rows == []


def test_miniapp_phone_login_and_register_endpoints(db):
    client = _app_client()
    _seed_otp(db, "13900000081", "register", "101010")
    reg = client.post(
        "/api/auth/miniapp/phone/register",
        json={"phone": "13900000081", "code": "101010", "display_name": "小程序用户"},
    )
    assert reg.status_code == 200, reg.text
    reg_body = reg.json()
    assert reg_body["access_token"] and reg_body["refresh_token"]
    assert reg_body["needs_grade"] is True

    _seed_otp(db, "13900000081", "login", "202020")
    login = client.post(
        "/api/auth/miniapp/phone/login",
        json={"phone": "13900000081", "code": "202020"},
    )
    assert login.status_code == 200, login.text
    assert login.json()["user"]["user_id"] == reg_body["user"]["user_id"]

    # Bearer 访问需登录接口：缺少网关身份头时拒绝
    unauthorized = client.get("/api/auth/identities")
    assert unauthorized.status_code == 401
