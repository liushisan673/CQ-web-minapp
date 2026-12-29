"""G3.1a 会话治理：服务端会话、单设备吊销、持久锁定与可信代理链。

覆盖 docs/66 B1 的“持久锁定、独立会话列表、单设备吊销、可信代理链”
代码侧验收；真实反向代理部署联调仍需在目标环境补充。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from cangqing_product.runtime.services import auth
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/sessions.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database()
    database.init()
    return database


def _client(monkeypatch, **env: str) -> TestClient:
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_SECRET_KEY", "session-governance-secret")
    monkeypatch.setenv(
        "CQ_AUTH_USERS",
        json.dumps({
            "admin": {"password": "admin-pass", "role": "admin"},
            "member": {"password": "member-pass", "role": "member"},
        }),
    )
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return TestClient(build_component_app("gateway"))


def _login(
    client: TestClient,
    username: str = "admin",
    password: str = "admin-pass",
    user_agent: str = "pytest-device",
) -> dict:
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
        headers={"User-Agent": user_agent},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _sessions(client: TestClient) -> list[dict]:
    response = client.get("/api/auth/sessions")
    assert response.status_code == 200, response.text
    return response.json()["items"]


class TestServerSessions:
    def test_login_creates_server_session_and_lists_current(self, db, monkeypatch):
        client = _client(monkeypatch)
        _login(client)
        items = _sessions(client)
        assert len(items) == 1
        assert items[0]["current"] is True
        assert items[0]["user_agent"] == "pytest-device"
        assert db.query(
            "SELECT username, COUNT(*) FROM auth_session "
            "WHERE username = 'admin' AND revoked_at IS NULL GROUP BY username"
        ) == [("admin", 1)]

    def test_single_device_revoke_blocks_only_that_session(self, db, monkeypatch):
        first = _client(monkeypatch)
        second = TestClient(first.app)
        _login(first)
        # 同一 UA 无设备键会被设备聚合为同一设备；用不同 UA 模拟两台设备
        _login(second, user_agent="pytest-device-2")

        first_items = _sessions(first)
        assert len(first_items) == 2
        other = next(item for item in first_items if not item["current"])
        revoked = first.delete(f"/api/auth/sessions/{other['id']}")
        assert revoked.status_code == 200, revoked.text

        assert second.get("/api/auth/sessions").status_code == 401
        assert first.get("/api/auth/sessions").status_code == 200
        assert len(_sessions(first)) == 1

    def test_revoke_others_keeps_current(self, db, monkeypatch):
        first = _client(monkeypatch)
        second = TestClient(first.app)
        _login(first)
        _login(second, user_agent="pytest-device-2")

        response = first.post("/api/auth/sessions/revoke-others")
        assert response.status_code == 200, response.text
        assert response.json()["revoked"] == 1
        assert second.get("/api/auth/sessions").status_code == 401
        assert len(_sessions(first)) == 1

    def test_logout_revokes_cookie_replay(self, db, monkeypatch):
        client = _client(monkeypatch)
        _login(client)
        token = client.cookies.get("cq_session")
        assert token
        assert client.post("/api/auth/logout").status_code == 200

        replay = TestClient(client.app)
        replay.cookies.set("cq_session", token)
        me = replay.get("/api/auth/me").json()
        assert me["authenticated"] is False

    def test_expired_session_is_rejected(self, db, monkeypatch):
        client = _client(monkeypatch)
        _login(client)
        db.execute(
            "UPDATE auth_session SET expires_at = '2000-01-01T00:00:00+00:00' "
            "WHERE username = 'admin'"
        )
        assert client.get("/api/auth/me").json()["authenticated"] is False

    def test_legacy_token_without_jti_rejected_when_store_required(self, db, monkeypatch):
        monkeypatch.setenv("CQ_AUTH_SESSION_REQUIRED", "1")
        client = _client(monkeypatch)
        legacy = auth.issue_token(auth.ConsoleUser("admin", auth.ROLE_ADMIN))
        client.cookies.set("cq_session", legacy)
        assert client.get("/api/auth/me").json()["authenticated"] is False


class TestPersistentLock:
    def test_failures_create_persistent_lock_and_release_clears_it(self, db, monkeypatch):
        monkeypatch.setenv("CQ_LOGIN_MAX_FAILURES", "2")
        for _ in range(2):
            auth.record_login_failure(
                db, tenant_id="default", username="alice", source_key="source-a",
            )
        remaining = auth.account_lock_remaining(
            db, tenant_id="default", username="alice", source_key="source-a",
        )
        assert remaining > 0
        assert db.query(
            "SELECT COUNT(*) FROM auth_account_lock WHERE tenant_id='default' "
            "AND username='alice' AND source_key='source-a'"
        ) == [(1,)]

        # 管理员解除限制：失败明细与持久锁定一并清理。
        auth.clear_login_failures(db, tenant_id="default", username="alice")
        assert auth.account_lock_remaining(
            db, tenant_id="default", username="alice", source_key="source-a",
        ) == 0
        assert db.query("SELECT COUNT(*) FROM auth_account_lock") == [(0,)]

    def test_login_reports_account_locked_code(self, db, monkeypatch):
        monkeypatch.setenv("CQ_LOGIN_MAX_FAILURES", "2")
        client = _client(monkeypatch)
        source = {"X-Forwarded-For": "203.0.113.77"}
        monkeypatch.setenv("CQ_TRUST_FORWARDED_FOR", "1")
        for _ in range(2):
            assert client.post("/api/auth/login", json={
                "username": "member", "password": "wrong",
            }, headers=source).status_code == 401
        locked = client.post("/api/auth/login", json={
            "username": "member", "password": "member-pass",
        }, headers=source)
        assert locked.status_code == 429
        assert locked.json()["code"] == "account_locked"


def _request(client_host: str, headers: dict[str, str]) -> Request:
    return Request({
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        "client": (client_host, 12345),
        "server": ("testserver", 80),
        "scheme": "http",
        "root_path": "",
    })


class TestTrustedProxyChain:
    def test_forwarded_for_ignored_without_trusted_proxies(self, db, monkeypatch):
        monkeypatch.delenv("CQ_TRUSTED_PROXIES", raising=False)
        monkeypatch.delenv("CQ_TRUST_FORWARDED_FOR", raising=False)
        request = _request("198.51.100.9", {"X-Forwarded-For": "203.0.113.9"})
        assert auth.client_ip(request) == "198.51.100.9"

    def test_cidr_chain_uses_rightmost_untrusted_hop(self, db, monkeypatch):
        monkeypatch.setenv("CQ_TRUSTED_PROXIES", "10.0.0.0/8, 192.168.0.0/16")
        request = _request(
            "10.0.0.2", {"X-Forwarded-For": "203.0.113.9, 10.0.0.3"},
        )
        assert auth.client_ip(request) == "203.0.113.9"

    def test_untrusted_direct_peer_cannot_spoof_forwarded_for(self, db, monkeypatch):
        monkeypatch.setenv("CQ_TRUSTED_PROXIES", "10.0.0.0/8")
        request = _request("198.51.100.9", {"X-Forwarded-For": "203.0.113.9"})
        assert auth.client_ip(request) == "198.51.100.9"
