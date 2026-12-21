"""W9：产品服务进程内运行时（kernel/channel/gateway 认证）直连验证。

开启 ``CQ_RUNTIME_INPROCESS=1`` 时，产品服务在自己的进程内挂载运行时 ASGI
应用，不再依赖 8001/8002 的 HTTP 门面；本测试验证读取、员工与登录入口。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cangqing_product.bff import create_app


@pytest.fixture
def inprocess_app(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_RUNTIME_INPROCESS", "1")
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'w9-inprocess.db'}")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_ENABLED", "0")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    from cangqing_product.runtime.storage.db import Database

    Database().init()
    return create_app()


def test_inprocess_runtime_serves_projects_employees_and_auth(inprocess_app):
    identity = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
    with TestClient(inprocess_app) as client:
        projects = client.get("/api/projects", headers=identity)
        employees = client.get("/api/employees", headers=identity)
        me = client.get("/api/auth/me")

    assert projects.status_code == 200, projects.text
    assert projects.json()["total"] == 0
    assert employees.status_code == 200, employees.text
    assert me.status_code == 200, me.text
    assert me.json()["user"]["username"] == "dev"


def test_inprocess_runtime_login_endpoint_is_native(inprocess_app):
    with TestClient(inprocess_app) as client:
        response = client.post(
            "/api/auth/login", json={"username": "dev", "password": "x"}
        )

    assert response.status_code == 200, response.text
    assert response.json()["auth_enabled"] is False


def test_inprocess_runtime_knowledge_folder_delete_and_document_move(inprocess_app):
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
    from cangqing_product.runtime.storage.db import Database

    db = Database()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack", "1.0.0", "active", "{}"),
    )
    store = KnowledgeStore(db)
    doc = store.add_chunked_document(
        "emp-1", "faq.md", "# 付款条款\n\n内容", source="upload", ingest_status="ready"
    )
    identity = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
    with TestClient(inprocess_app) as client:
        created = client.post(
            "/api/knowledge/folders",
            headers=identity,
            json={"employee_id": "emp-1", "name": "测试目录", "parent_id": ""},
        )
        assert created.status_code == 200, created.text
        folder_id = created.json()["folder"]["id"]

        moved = client.post(
            f"/api/knowledge/documents/{doc['id']}/move",
            headers=identity,
            json={"employee_id": "emp-1", "folder_id": folder_id},
        )
        assert moved.status_code == 200, moved.text
        assert moved.json()["folder_id"] == folder_id

        deleted = client.delete(
            f"/api/knowledge/folders/{folder_id}",
            headers=identity,
            params={"employee_id": "emp-1"},
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["moved_documents"] == 1
