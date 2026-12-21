"""G3.1d 外部 IdP：OIDC 授权码流程、属性映射、身份绑定、LDAP 适配边界。

无真实 IdP，用 httpx MockTransport 模拟 token/userinfo；LDAP 因未安装 ldap3
只验证 501 边界（安装 ldap3 后走真实目录联调，见 docs/52 §10）。
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.services import idp
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.services.auth import hash_password
from cangqing_product.runtime.storage.db import Database

OIDC_PROVIDER = {
    "id": "corp",
    "type": "oidc",
    "label": "企业 SSO",
    "issuer": "https://idp.test",
    "client_id": "cid",
    "client_secret": "super-secret",
    "redirect_uri": "http://testserver/api/auth/sso/corp/callback",
    "authorization_endpoint": "https://idp.test/authorize",
    "token_endpoint": "https://idp.test/token",
    "userinfo_endpoint": "https://idp.test/userinfo",
    "claim_username": "preferred_username",
    "claim_department": "department",
    "claim_tenant": "tenant",
    "claim_role": "role",
    "default_tenant": "default",
    "default_role": "member",
    "tenant_map": {"acme": "tenant-acme"},
    "department_autocreate": True,
    "department_name_claim": "department_name",
}

LDAP_PROVIDER = {
    "id": "ad",
    "type": "ldap",
    "label": "AD 域账号",
    "server": "ldap://ad.test",
    "user_dn_template": "{username}@corp.test",
    "base_dn": "dc=corp,dc=test",
}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/idp.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_SECRET_KEY", "idp-test-secret")
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    monkeypatch.setenv("CQ_IDP_PROVIDERS", json.dumps([OIDC_PROVIDER, LDAP_PROVIDER]))
    monkeypatch.delenv("CQ_IDP_CONFIG_FILE", raising=False)
    database = Database()
    database.init()
    return database


@pytest.fixture
def claims_box() -> dict:
    return {
        "sub": "external-001",
        "preferred_username": "alice",
        "name": "Alice",
        "email": "alice@corp.test",
        "department": "RD",
        "department_name": "研发部",
        "tenant": "acme",
        "role": "member",
    }


@pytest.fixture
def mock_idp(monkeypatch, claims_box):
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/token":
            body = request.content.decode()
            assert "grant_type=authorization_code" in body or "grant_type" in body
            return httpx.Response(200, json={"access_token": "tok-1", "token_type": "Bearer"})
        if request.url.path == "/userinfo":
            assert request.headers.get("authorization") == "Bearer tok-1"
            return httpx.Response(200, json=claims_box)
        return httpx.Response(404, json={"detail": "not found"})

    transport = httpx.MockTransport(handler)

    def _client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=transport, timeout=5.0, trust_env=False)

    monkeypatch.setattr(idp, "_client", _client)
    return calls


def _client() -> TestClient:
    return TestClient(build_component_app("gateway"), follow_redirects=False)


def _state_from(login: httpx.Response) -> str:
    location = login.headers["location"]
    assert location.startswith("https://idp.test/authorize?")
    return parse_qs(urlparse(location).query)["state"][0]


def test_providers_endpoint_hides_secrets(db):
    client = _client()
    response = client.get("/api/auth/sso/providers")
    assert response.status_code == 200
    items = response.json()["items"]
    assert {item["id"] for item in items} == {"corp", "ad"}
    assert "super-secret" not in response.text
    assert all(set(item) == {"id", "label", "type"} for item in items)


def test_oidc_flow_maps_tenant_department_and_creates_user(db, mock_idp):
    client = _client()
    login = client.get("/api/auth/sso/corp/login")
    assert login.status_code == 302
    state = _state_from(login)

    callback = client.get(f"/api/auth/sso/corp/callback?code=abc&state={state}")
    assert callback.status_code == 303, callback.text
    assert callback.headers["location"] == "/"
    assert client.get("/api/auth/me").json()["authenticated"] is True
    me = client.get("/api/auth/me").json()["user"]
    assert me["username"] == "alice"
    assert me["tenant_id"] == "tenant-acme"

    dept = db.query(
        "SELECT dept_id, name, external_id FROM department WHERE tenant_id = 'tenant-acme'"
    )
    assert dept == [("RD", "研发部", "RD")]
    assert db.query(
        "SELECT department_id FROM auth_user WHERE tenant_id='tenant-acme' AND username='alice'"
    ) == [("RD",)]
    assert db.query(
        "SELECT tenant_id, username FROM auth_identity WHERE provider='corp' AND subject='external-001'"
    ) == [("tenant-acme", "alice")]
    # 外部账号密码为随机值，不能走密码登录。
    assert client.post("/api/auth/login", json={
        "username": "alice", "password": "anything", "tenant_id": "tenant-acme",
    }).status_code == 401
    assert mock_idp == ["POST /token", "GET /userinfo"]


def test_oidc_rejects_tampered_state(db, mock_idp):
    client = _client()
    login = client.get("/api/auth/sso/corp/login")
    state = _state_from(login)
    tampered = state[:-2] + ("aa" if not state.endswith("aa") else "bb")
    callback = client.get(f"/api/auth/sso/corp/callback?code=abc&state={tampered}")
    assert callback.status_code == 303
    assert "sso_error=idp_bad_state" in callback.headers["location"]
    assert client.get("/api/auth/me").json()["authenticated"] is False
    assert db.query("SELECT COUNT(*) FROM auth_identity") == [(0,)]


def test_oidc_username_collision_gets_suffix(db, mock_idp, claims_box):
    now = "2026-12-10T00:00:00+00:00"
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at) VALUES ('tenant-acme','alice',?,'member','active',?,?)",
        (hash_password("local-pass"), now, now),
    )
    client = _client()
    state = _state_from(client.get("/api/auth/sso/corp/login"))
    assert client.get(
        f"/api/auth/sso/corp/callback?code=abc&state={state}"
    ).status_code == 303
    me = client.get("/api/auth/me").json()["user"]
    assert me["username"] == "alice-2"
    # 原账号不受影响，仍可用密码登录。
    other = _client()
    assert other.post("/api/auth/login", json={
        "username": "alice", "password": "local-pass", "tenant_id": "tenant-acme",
    }).status_code == 200


def test_oidc_blocks_suspended_tenant(db, mock_idp, claims_box):
    from cangqing_product.runtime.storage import tenancy

    tenancy.provision("tenant-blocked", "停用租户")
    tenancy.suspend("tenant-blocked")
    claims_box["tenant"] = "tenant-blocked"
    client = _client()
    state = _state_from(client.get("/api/auth/sso/corp/login"))
    callback = client.get(f"/api/auth/sso/corp/callback?code=abc&state={state}")
    assert callback.status_code == 303
    assert "sso_error=tenant_suspended" in callback.headers["location"]
    assert client.get("/api/auth/me").json()["authenticated"] is False
    assert db.query(
        "SELECT COUNT(*) FROM auth_user WHERE tenant_id='tenant-blocked'"
    ) == [(0,)]


def test_unknown_provider_and_wrong_login_mode(db):
    client = _client()
    missing = client.get("/api/auth/sso/nope/login")
    assert missing.status_code == 404
    assert missing.json()["code"] == "idp_not_found"

    # LDAP provider 走浏览器跳转入口应提示改用账号密码。
    wrong = client.get("/api/auth/sso/ad/login")
    assert wrong.status_code == 400
    assert wrong.json()["code"] == "idp_requires_credentials"

    # OIDC provider 不支持密码表单。
    wrong2 = client.post("/api/auth/sso/corp/login", json={"username": "a", "password": "b"})
    assert wrong2.status_code == 400
    assert wrong2.json()["code"] == "idp_requires_redirect"


def test_ldap_login_reports_unavailable_or_unreachable(db):
    """未装 ldap3 → 501；已装但目录不可达 → 503；都不泄露密码。"""
    client = _client()
    response = client.post("/api/auth/sso/ad/login", json={
        "username": "alice", "password": "secret",
    })
    assert response.status_code in (501, 503)
    assert response.json()["code"] in ("idp_ldap_unavailable", "idp_ldap_unreachable")
    assert "secret" not in response.text


def test_invalid_idp_config_is_reported(db, monkeypatch):
    monkeypatch.setenv("CQ_IDP_PROVIDERS", "{not-json")
    client = _client()
    response = client.get("/api/auth/sso/providers")
    assert response.status_code == 503
    assert response.json()["code"] == "idp_error"
