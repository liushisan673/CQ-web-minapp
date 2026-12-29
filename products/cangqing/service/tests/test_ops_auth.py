"""运营端 O0 独立身份/会话/权限最小闭环（migration 070）。"""

from __future__ import annotations

import json

import httpx
import pytest

from cangqing_product.bff import create_app
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def ops_db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'ops.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    db = Database()
    db.init()
    create_ops_account(
        db,
        username="opsadmin",
        password="OpsPass123",
        display_name="运营管理员",
        must_change_password=False,
    )
    yield db
    db.close()


async def _client():
    app = create_app()
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops.local"
    )


async def test_me_unauthenticated_returns_false(ops_db):
    async with await _client() as client:
        response = await client.get("/api/ops/auth/me")
    assert response.status_code == 200
    payload = response.json()
    assert payload["authenticated"] is False
    assert payload["user"] is None


async def test_login_sets_independent_session_cookie_and_me(ops_db):
    async with await _client() as client:
        response = await client.post(
            "/api/ops/auth/login",
            json={"username": "opsadmin", "password": "OpsPass123"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["detail"] == "ok"
        assert payload["user"]["username"] == "opsadmin"
        assert "ops.agent.read" in payload["user"]["permissions"]
        assert "ops.account.manage" in payload["user"]["permissions"]

        set_cookie = response.headers.get("set-cookie", "")
        assert f"{OPS_SESSION_COOKIE}=" in set_cookie
        assert "HttpOnly" in set_cookie
        # 不复用租户控制台 Cookie 名称
        assert "cq_session=" not in set_cookie

        me = await client.get("/api/ops/auth/me")
        assert me.status_code == 200
        body = me.json()
        assert body["authenticated"] is True
        assert body["user"]["username"] == "opsadmin"
        assert body["system"]["billing_mode"] == "off"
        from cangqing_product.runtime.storage.db import CURRENT_VERSION

        assert body["system"]["migration_version"] == CURRENT_VERSION


async def test_login_failures_and_rate_limit(ops_db, monkeypatch):
    monkeypatch.setenv("CQ_OPS_LOGIN_MAX_FAILURES", "2")
    async with await _client() as client:
        first = await client.post(
            "/api/ops/auth/login", json={"username": "opsadmin", "password": "wrong-1"}
        )
        second = await client.post(
            "/api/ops/auth/login", json={"username": "opsadmin", "password": "wrong-2"}
        )
        assert first.status_code == 401
        assert second.status_code == 401

        # 达到失败阈值后账号被短暂锁定
        third = await client.post(
            "/api/ops/auth/login", json={"username": "opsadmin", "password": "OpsPass123"}
        )
        assert third.status_code in (429, 401)


async def test_password_change_and_logout(ops_db):
    async with await _client() as client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"username": "opsadmin", "password": "OpsPass123"},
        )
        assert login.status_code == 200

        wrong = await client.post(
            "/api/ops/auth/password",
            json={"current_password": "bad", "new_password": "NewPass456"},
        )
        assert wrong.status_code == 400

        changed = await client.post(
            "/api/ops/auth/password",
            json={"current_password": "OpsPass123", "new_password": "NewPass456"},
        )
        assert changed.status_code == 200

        logout = await client.post("/api/ops/auth/logout")
        assert logout.status_code == 200
        me = await client.get("/api/ops/auth/me")
        assert me.json()["authenticated"] is False

        # 旧密码失效，新密码可登录
        old_login = await client.post(
            "/api/ops/auth/login",
            json={"username": "opsadmin", "password": "OpsPass123"},
        )
        assert old_login.status_code == 401
        new_login = await client.post(
            "/api/ops/auth/login",
            json={"username": "opsadmin", "password": "NewPass456"},
        )
        assert new_login.status_code == 200


async def test_sessions_reauth_permissions_and_audit_is_append_only(ops_db):
    async with await _client() as client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"username": "opsadmin", "password": "OpsPass123"},
        )
        assert login.status_code == 200

        sessions = await client.get("/api/ops/auth/sessions")
        assert sessions.status_code == 200
        items = sessions.json()["items"]
        assert len(items) == 1
        assert items[0]["current"] is True
        # 会话接口不返回 token/cookie 明文
        assert "cq_ops_session" not in json.dumps(sessions.json())

        reauth = await client.post(
            "/api/ops/auth/reauth", json={"password": "OpsPass123"}
        )
        assert reauth.status_code == 200
        assert reauth.json()["token"]
        assert reauth.json()["expires_in"] > 0

        permissions = await client.get("/api/ops/permissions")
        assert permissions.status_code == 200
        codes = {item["code"] for item in permissions.json()["items"]}
        assert {"ops.agent.read", "billing.read", "ops.user.read"} <= codes

        status = await client.get("/api/ops/system/status")
        assert status.status_code == 200
        assert status.json()["modules"]["billing"] is False

        overview = await client.get("/api/ops/dashboard/overview")
        assert overview.status_code == 200
        assert overview.json()["items"] == []

        attempts = await client.get("/api/ops/auth/login-attempts")
        assert attempts.status_code == 200
        assert attempts.json()["total"] >= 1

        # 审计表 append-only：改删被触发器拒绝
        with pytest.raises(Exception):
            ops_db.execute("UPDATE ops_audit_log SET result = 'tampered'")
        with pytest.raises(Exception):
            ops_db.execute("DELETE FROM ops_audit_log")


async def test_limited_role_is_denied_audit_permission(ops_db):
    now = "2026-12-28T00:00:00+00:00"
    ops_db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('reader', '只读', '', ?, 0, ?, ?)",
        (json.dumps(["ops.agent.read"]), now, now),
    )
    create_ops_account(
        ops_db,
        username="reader1",
        password="ReaderPass123",
        display_name="只读运营",
        role_id="reader",
        must_change_password=False,
    )
    async with await _client() as client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"username": "reader1", "password": "ReaderPass123"},
        )
        assert login.status_code == 200
        payload = login.json()
        assert payload["user"]["permissions"] == ["ops.agent.read"]
        denied = await client.get("/api/ops/auth/login-attempts")
        assert denied.status_code == 403


async def test_reauth_and_sensitive_routes_require_session(ops_db):
    async with await _client() as client:
        for method, path in (
            ("GET", "/api/ops/auth/sessions"),
            ("GET", "/api/ops/permissions"),
            ("GET", "/api/ops/system/status"),
            ("GET", "/api/ops/dashboard/overview"),
            ("POST", "/api/ops/auth/reauth"),
        ):
            response = await client.request(method, path, json={"password": "OpsPass123"})
            assert response.status_code == 401, path
