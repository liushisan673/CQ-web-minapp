"""G3.1b 租户生命周期：开通、停用、恢复、注销、管理员移交。

对应 docs/66 B1「完整租户生命周期」与 docs/52 §5；组织同步与外部 IdP 不在本轮。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage import tenancy


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/tenancy.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    database = Database()
    database.init()
    return database


def _admin_headers(tenant: str = "default", user: str = "platform") -> dict[str, str]:
    return {"x-cq-user": user, "x-cq-role": "admin", "X-CQ-Tenant-ID": tenant}


def _kernel(db) -> TestClient:
    return TestClient(build_component_app("kernel"))


def _gateway(monkeypatch) -> TestClient:
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_SECRET_KEY", "tenancy-secret")
    monkeypatch.setenv(
        "CQ_AUTH_USERS",
        json.dumps({"root": {"password": "root-pass", "role": "admin"}}),
    )
    return TestClient(build_component_app("gateway"))


def _provision(kernel: TestClient, tenant_id: str = "tenant-b", admin: str = "tadmin"):
    response = kernel.post("/tenants", headers=_admin_headers(), json={
        "tenant_id": tenant_id,
        "name": "租户 B",
        "admin_username": admin,
        "admin_password": "tenant-pass-1",
    })
    assert response.status_code == 200, response.text
    return response.json()["tenant"]


def test_provision_registers_tenant_and_creates_admin(db):
    kernel = _kernel(db)
    tenant = _provision(kernel)
    assert tenant["tenant_id"] == "tenant-b"
    assert tenant["status"] == tenancy.STATUS_ACTIVE
    listed = kernel.get("/tenants", headers=_admin_headers()).json()
    assert [item["tenant_id"] for item in listed["items"]] == ["default", "tenant-b"]
    assert db.query(
        "SELECT role, status FROM auth_user WHERE tenant_id='tenant-b' AND username='tadmin'"
    ) == [("admin", "active")]
    # 重复开通 409；非法标识 409。
    assert kernel.post("/tenants", headers=_admin_headers(), json={
        "tenant_id": "tenant-b", "admin_password": "tenant-pass-1",
    }).status_code == 409
    assert kernel.post("/tenants", headers=_admin_headers(), json={
        "tenant_id": "bad tenant", "admin_password": "tenant-pass-1",
    }).status_code == 409


def test_suspend_blocks_login_revokes_sessions_and_resume_restores(db, monkeypatch):
    kernel = _kernel(db)
    _provision(kernel)
    gateway = _gateway(monkeypatch)
    login = gateway.post("/api/auth/login", json={
        "username": "tadmin", "password": "tenant-pass-1", "tenant_id": "tenant-b",
    })
    assert login.status_code == 200, login.text
    assert gateway.get("/api/auth/me").json()["authenticated"] is True

    suspended = kernel.post("/tenants/tenant-b/suspend", headers=_admin_headers())
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["tenant"]["status"] == tenancy.STATUS_SUSPENDED
    assert suspended.json()["revoked"] == 1

    # 旧会话立即失效，登录被 403 拦截且不泄露账号是否存在。
    assert gateway.get("/api/auth/me").json()["authenticated"] is False
    blocked = gateway.post("/api/auth/login", json={
        "username": "tadmin", "password": "tenant-pass-1", "tenant_id": "tenant-b",
    })
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "tenant_suspended"
    assert "tenant-pass-1" not in blocked.text

    resumed = kernel.post("/tenants/tenant-b/resume", headers=_admin_headers())
    assert resumed.status_code == 200
    assert resumed.json()["tenant"]["status"] == tenancy.STATUS_ACTIVE
    assert gateway.post("/api/auth/login", json={
        "username": "tadmin", "password": "tenant-pass-1", "tenant_id": "tenant-b",
    }).status_code == 200

    # 审计留痕。
    audit = "\n".join(str(row[0]) for row in db.query(
        "SELECT payload FROM audit_event WHERE event_type='admin_action'"
    ))
    assert "tenant_create" in audit and "tenant_suspend" in audit and "tenant_resume" in audit


def test_deleted_tenant_is_unreachable_and_api_guard_blocks(db, monkeypatch):
    kernel = _kernel(db)
    _provision(kernel)
    gateway = _gateway(monkeypatch)
    assert gateway.post("/api/auth/login", json={
        "username": "tadmin", "password": "tenant-pass-1", "tenant_id": "tenant-b",
    }).status_code == 200

    deleted = kernel.delete("/tenants/tenant-b", headers=_admin_headers())
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["tenant"]["status"] == tenancy.STATUS_DELETED
    assert deleted.json()["tenant"]["retention_until"]

    assert gateway.get("/api/auth/me").json()["authenticated"] is False
    blocked = gateway.post("/api/auth/login", json={
        "username": "tadmin", "password": "tenant-pass-1", "tenant_id": "tenant-b",
    })
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "tenant_deleted"

    # 产品服务门禁：已注销租户的注入身份一律 403（数据不可访问）。
    from cangqing_product.identity import identity_guard
    from starlette.requests import Request

    request = Request({
        "type": "http", "method": "GET", "path": "/employees",
        "query_string": b"", "headers": [
            (b"x-cq-user", b"tadmin"), (b"x-cq-role", b"admin"),
            (b"x-cq-tenant-id", b"tenant-b"),
        ],
        "client": ("127.0.0.1", 1), "server": ("testserver", 80),
        "scheme": "http", "root_path": "",
    })
    _identity, error = identity_guard(request)
    assert error is not None and error.status_code == 403
    assert json.loads(error.body)["code"] == "tenant_deleted"

    # 注销后不能再次停用；默认租户不可注销。
    assert kernel.post("/tenants/tenant-b/suspend", headers=_admin_headers()).status_code == 409
    assert kernel.delete("/tenants/default", headers=_admin_headers()).status_code == 400


def test_admin_handover_replaces_admin_and_revokes_sessions(db, monkeypatch):
    kernel = _kernel(db)
    _provision(kernel)
    gateway = _gateway(monkeypatch)
    assert gateway.post("/api/auth/login", json={
        "username": "tadmin", "password": "tenant-pass-1", "tenant_id": "tenant-b",
    }).status_code == 200

    handover = kernel.post("/tenants/tenant-b/admin", headers=_admin_headers(), json={
        "username": "newadmin", "password": "new-pass-123",
    })
    assert handover.status_code == 200, handover.text
    assert handover.json()["admin"] == "newadmin"
    assert handover.json()["revoked"] == 1

    assert gateway.get("/api/auth/me").json()["authenticated"] is False
    other = TestClient(gateway.app)
    assert other.post("/api/auth/login", json={
        "username": "newadmin", "password": "new-pass-123", "tenant_id": "tenant-b",
    }).status_code == 200
    # 原管理员降为成员：仍可登录，但不再具备管理权限。
    demoted = other.post("/api/auth/login", json={
        "username": "tadmin", "password": "tenant-pass-1", "tenant_id": "tenant-b",
    })
    assert demoted.status_code == 200
    assert demoted.json()["user"]["role"] == "member"


def test_tenant_governance_requires_platform_admin(db):
    kernel = _kernel(db)
    member = {"x-cq-user": "bob", "x-cq-role": "member", "X-CQ-Tenant-ID": "default"}
    assert kernel.get("/tenants", headers=member).status_code == 403
    assert kernel.post("/tenants", headers=member, json={
        "tenant_id": "tenant-x", "admin_password": "tenant-pass-1",
    }).status_code == 403
    # 非 default 租户的管理员也不是平台管理员。
    tenant_admin = {"x-cq-user": "tadmin", "x-cq-role": "admin", "X-CQ-Tenant-ID": "tenant-b"}
    assert kernel.get("/tenants", headers=tenant_admin).status_code == 403


def test_unknown_tenants_stay_compatible(db):
    """未登记租户视为可用，避免升级后历史/dev 租户被一刀切拦截。"""
    assert tenancy.block_reason("tenant-unregistered") is None
    assert tenancy.block_reason("default") is None
