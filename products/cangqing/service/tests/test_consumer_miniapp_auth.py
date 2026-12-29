"""小程序微信一键登录专项测试（/api/auth/miniapp/session + Bearer 令牌）。

覆盖：本地开发模式（未配置微信小程序凭据，dev_phone 联调手机号）与模拟微信授权
模式（mock openid/phone_code 换取）、手机号 ↔ user_id(uuid) 关联、与 Web 同手机号
复用同一账号、头像/昵称写入 wechat_bind、refresh 换新 access token、Bearer 被
current_user 接受。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from cangqing_product import consumer_auth
from cangqing_product.consumer_auth import create_consumer_auth_router
from cangqing_product.runtime.services import auth as auth_mod
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/mini.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.delenv("CQ_WECHAT_MINIAPP_APP_ID", raising=False)
    monkeypatch.delenv("CQ_WECHAT_MINIAPP_APP_SECRET", raising=False)
    database = Database()
    database.init()
    yield database
    database.close()


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_consumer_auth_router())
    return TestClient(app)


def _bearer_request(token: str) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/consumer/projects",
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {token}".encode("ascii"))],
    }
    return Request(scope)


def _seed_web_user(db, phone="13800000004", user_id="u-web-4", display="网页用户"):
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("default", phone, "x", "member", "active", now, now, user_id,
         display, "", phone, "", "phone"),
    )
    return user_id


def test_miniapp_dev_mode_one_click_binds_phone_to_uuid(db):
    """本地开发模式：一键登录（头像+昵称+联调手机号）→ 手机号关联 user_id。"""
    client = _client()
    resp = client.post(
        "/api/auth/miniapp/session",
        json={
            "code": "wx-login-code",
            "dev_phone": "13800000003",
            "nickname": "小知",
            "avatar_url": "http://tmp/avatar.png",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["access_token"] and data["refresh_token"]
    assert data["is_new_user"] is True
    # 小程序使用 Bearer，不依赖 Cookie 会话
    assert resp.headers.get("set-cookie") is None

    # 手机号与 user_id(uuid) 关联写入 auth_user
    rows = db.query(
        "SELECT user_id, mobile, display_name FROM auth_user "
        "WHERE tenant_id = 'default' AND username = '13800000003'"
    )
    assert len(rows) == 1
    user_id, mobile, display = rows[0]
    assert user_id and len(str(user_id)) >= 16
    assert mobile == "13800000003"
    assert display == "小知"

    # 微信身份（openid / 昵称 / 头像 / user_id）写入 wechat_bind
    binds = db.query(
        "SELECT openid, user_id, nickname, avatar_url FROM wechat_bind "
        "WHERE tenant_id = 'default'"
    )
    assert len(binds) == 1
    assert binds[0][0] == "mp:dev:13800000003"
    assert binds[0][1] == user_id
    assert binds[0][2] == "小知"
    assert binds[0][3] == "http://tmp/avatar.png"

    # 令牌可校验；网关 current_user 接受 Authorization: Bearer
    assert auth_mod.verify_token(data["access_token"]) is not None
    assert auth_mod.verify_token(data["refresh_token"]) is None  # refresh 不能当访问令牌
    resolved = auth_mod.current_user(_bearer_request(data["access_token"]))
    assert resolved is not None and resolved.username == "13800000003"

    # 再次登录：幂等复用同一账号与 user_id，不重复建号
    again = client.post(
        "/api/auth/miniapp/session",
        json={"code": "wx-login-code-2", "dev_phone": "13800000003", "nickname": "小知"},
    )
    assert again.status_code == 200, again.text
    assert again.json()["is_new_user"] is False
    rows = db.query(
        "SELECT user_id FROM auth_user WHERE tenant_id = 'default' AND mobile = ?",
        ("13800000003",),
    )
    assert len(rows) == 1 and rows[0][0] == user_id

    # refresh 换新访问令牌；伪造 refresh 返回 401
    refreshed = client.post(
        "/api/auth/miniapp/refresh", json={"refresh_token": data["refresh_token"]},
    )
    assert refreshed.status_code == 200, refreshed.text
    assert auth_mod.verify_token(refreshed.json()["access_token"]) is not None
    bad = client.post("/api/auth/miniapp/refresh", json={"refresh_token": "bad.token"})
    assert bad.status_code == 401


def test_miniapp_dev_mode_reuses_web_account_same_uuid(db):
    """与 Web 同手机号：小程序一键登录复用同一个 user_id（跨端同一账号）。"""
    web_uid = _seed_web_user(db, phone="13800000004", user_id="u-web-4")
    client = _client()
    resp = client.post(
        "/api/auth/miniapp/session",
        json={"code": "c", "dev_phone": "13800000004", "nickname": "网页用户"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_new_user"] is False
    rows = db.query(
        "SELECT user_id FROM auth_user WHERE tenant_id = 'default' AND mobile = ?",
        ("13800000004",),
    )
    assert len(rows) == 1 and rows[0][0] == web_uid
    bind = db.query(
        "SELECT user_id FROM wechat_bind WHERE openid = 'mp:dev:13800000004'"
    )
    assert bind and bind[0][0] == web_uid


def test_miniapp_dev_mode_requires_dev_phone(db):
    """未配置微信凭据且未提供 dev_phone：明确 503，不伪造登录成功。"""
    client = _client()
    resp = client.post("/api/auth/miniapp/session", json={"code": "wx-code"})
    assert resp.status_code == 503
    assert resp.json()["code"] == "miniapp_login_unavailable"


def test_miniapp_wechat_mode_mocked(db, monkeypatch):
    """配置了微信小程序凭据时走微信校验（mock 微信接口返回）。"""
    monkeypatch.setenv("CQ_WECHAT_MINIAPP_APP_ID", "wx-app-id")
    monkeypatch.setenv("CQ_WECHAT_MINIAPP_APP_SECRET", "wx-app-secret")

    async def fake_openid(code: str):
        assert code == "real-code"
        return "openid-001", "unionid-001"

    async def fake_phone(phone_code: str):
        assert phone_code == "real-phone-code"
        return "13800000005"

    monkeypatch.setattr(consumer_auth, "_miniapp_openid_from_code", fake_openid)
    monkeypatch.setattr(consumer_auth, "_miniapp_phone_from_code", fake_phone)

    client = _client()
    # 未授权手机号 → 不签发令牌，下发一次性 login_ticket 走手机 OTP 绑定
    missing = client.post(
        "/api/auth/miniapp/session", json={"code": "real-code", "dev_phone": "13800000005"},
    )
    assert missing.status_code == 200
    ticket_payload = missing.json()
    assert ticket_payload["need_phone_verification"] is True
    assert ticket_payload["login_ticket"]
    assert "access_token" not in ticket_payload

    resp = client.post(
        "/api/auth/miniapp/session",
        json={
            "code": "real-code",
            "phone_code": "real-phone-code",
            "nickname": "微信昵称",
            "avatar_url": "http://tmp/a.png",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["access_token"]
    rows = db.query(
        "SELECT user_id, mobile FROM auth_user WHERE tenant_id = 'default' AND username = '13800000005'"
    )
    assert len(rows) == 1 and rows[0][1] == "13800000005"
    bind = db.query(
        "SELECT openid, unionid, user_id, nickname, avatar_url FROM wechat_bind "
        "WHERE openid = 'mp:openid-001'"
    )
    assert bind
    assert bind[0][1] == "unionid-001"
    assert bind[0][2] == rows[0][0]
    assert bind[0][3] == "微信昵称"
    assert bind[0][4] == "http://tmp/a.png"


def test_miniapp_phone_login_web_unaffected(db):
    """默认 client=web 的手机号登录仍返回 Cookie 会话、不带 token（Web 行为不回归）。"""
    _seed_web_user(db, phone="13800000002", user_id="u-web-2")
    from datetime import timedelta

    now = datetime.now(timezone.utc)
    db.execute(
        "INSERT INTO phone_otp (id, tenant_id, phone, code, purpose, expires_at, "
        "attempts, used_at, created_at) VALUES (?,?,?,?,?,?,0,'',?)",
        ("otp-1", "default", "13800000002", "654321", "login",
         (now + timedelta(minutes=10)).isoformat(), now.isoformat()),
    )
    client = _client()
    resp = client.post(
        "/api/auth/phone/login", json={"phone": "13800000002", "code": "654321"},
    )
    assert resp.status_code == 200, resp.text
    assert "access_token" not in resp.json()
    assert resp.headers.get("set-cookie")
