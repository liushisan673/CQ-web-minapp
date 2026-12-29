"""B9-1 隐私协议/接受记录/设备管理专项测试（migration 075）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product.consumer_privacy import create_consumer_privacy_router
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account, create_ops_router
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/b9.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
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
    app.include_router(create_consumer_privacy_router())
    return TestClient(app)


def _headers(user: str = "13900000101") -> dict[str, str]:
    return {
        "x-cq-user": user,
        "x-cq-role": "member",
        "x-cq-tenant-id": "default",
    }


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
    assert OPS_SESSION_COOKIE in resp.headers.get("set-cookie", "")


def test_migration_075_schema(db):
    assert db.schema_current() is True
    assert "075" in db.applied_versions()
    tables = set(db.table_names())
    for name in (
        "privacy_document", "privacy_consent_record", "user_device", "user_activity_event",
    ):
        assert name in tables


def test_privacy_document_publish_and_consent_flow(db):
    user_id = _seed_user(db)
    client = _client()

    # 未发布：公开读取 404
    current = client.get("/api/privacy/documents/privacy_policy/current")
    assert current.status_code == 404
    assert current.json()["code"] == "privacy_document_not_found"

    # 运营端登录并创建草稿、发布
    _ops_login(client)
    created = client.post("/api/ops/privacy-documents", json={
        "doc_type": "privacy_policy",
        "version": "2026.12",
        "title": "隐私政策",
        "content": "# 隐私政策\n测试内容",
    })
    assert created.status_code == 200, created.text
    doc = created.json()["document"]
    assert doc["status"] == "draft"
    # 草稿不可公开读取
    assert client.get("/api/privacy/documents/privacy_policy/current").status_code == 404

    # 草稿可修改
    patched = client.patch(f"/api/ops/privacy-documents/{doc['doc_id']}", json={
        "content": "# 隐私政策\n更新内容",
    })
    assert patched.status_code == 200, patched.text

    published = client.post(f"/api/ops/privacy-documents/{doc['doc_id']}/publish", json={})
    assert published.status_code == 200, published.text
    assert published.json()["document"]["status"] == "published"
    # 已发布不可修改/删除
    assert client.patch(f"/api/ops/privacy-documents/{doc['doc_id']}", json={"title": "x"}).status_code == 409
    assert client.delete(f"/api/ops/privacy-documents/{doc['doc_id']}").status_code == 409

    # 公开读取当前生效版本
    current = client.get("/api/privacy/documents/privacy_policy/current")
    assert current.status_code == 200, current.text
    body = current.json()["document"]
    assert body["version"] == "2026.12"
    assert body["title"] == "隐私政策"
    assert "created_by" not in body

    # 接受记录：版本不匹配 409
    mismatch = client.post(
        "/api/privacy/consents",
        json={"doc_type": "privacy_policy", "doc_version": "2025.01", "client_type": "web"},
        headers=_headers(),
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["code"] == "privacy_version_outdated"

    accepted = client.post(
        "/api/privacy/consents",
        json={"doc_type": "privacy_policy", "doc_version": "2026.12", "client_type": "web"},
        headers=_headers(),
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["duplicate"] is False
    again = client.post(
        "/api/privacy/consents",
        json={"doc_type": "privacy_policy", "doc_version": "2026.12", "client_type": "miniapp"},
        headers=_headers(),
    )
    assert again.status_code == 200
    assert again.json()["duplicate"] is True
    assert again.json()["consent"]["client_type"] == "web"

    consents = client.get("/api/privacy/consents", headers=_headers())
    assert consents.status_code == 200
    items = consents.json()["items"]
    assert len(items) == 1
    assert items[0]["doc_version"] == "2026.12"
    assert items[0]["doc_type"] == "privacy_policy"

    # 运营端查看接受记录
    op_list = client.get("/api/ops/privacy-consents", params={"doc_type": "privacy_policy"})
    assert op_list.status_code == 200
    assert op_list.json()["total"] == 1
    assert op_list.json()["items"][0]["user_id"] == user_id

    # 新版本发布后当前版本切换，旧版本归档，不再允许按旧版本接受
    created2 = client.post("/api/ops/privacy-documents", json={
        "doc_type": "privacy_policy",
        "version": "2027.01",
        "title": "隐私政策",
        "content": "# 隐私政策\n新版本",
    })
    doc2_id = created2.json()["document"]["doc_id"]
    assert client.post(f"/api/ops/privacy-documents/{doc2_id}/publish", json={}).status_code == 200
    current2 = client.get("/api/privacy/documents/privacy_policy/current")
    assert current2.json()["document"]["version"] == "2027.01"
    old_accept = client.post(
        "/api/privacy/consents",
        json={"doc_type": "privacy_policy", "doc_version": "2026.12", "client_type": "web"},
        headers=_headers(),
    )
    assert old_accept.status_code == 409
    # 历史版本只读可查
    hist = client.get("/api/privacy/documents/privacy_policy/versions/2026.12")
    assert hist.status_code == 200
    assert hist.json()["document"]["version"] == "2026.12"


def test_devices_register_list_remove_and_minimal_fields(db):
    _seed_user(db)
    client = _client()
    headers = _headers()
    _ops_login(client)
    notice = client.post(
        "/api/ops/privacy-documents",
        json={
            "doc_type": "device_info_notice",
            "version": "device_notice_2026.12",
            "title": "设备信息采集告知",
            "content": "设备信息采集告知正文",
        },
    )
    assert notice.status_code == 200, notice.text
    notice_id = notice.json()["document"]["doc_id"]
    assert client.post(f"/api/ops/privacy-documents/{notice_id}/publish", json={}).status_code == 200
    consent = client.post(
        "/api/privacy/consents",
        json={
            "doc_type": "device_info_notice",
            "doc_version": "device_notice_2026.12",
            "client_type": "web",
        },
        headers=headers,
    )
    assert consent.status_code == 200, consent.text

    reg = client.post(
        "/api/devices/register",
        json={
            "client_type": "web",
            "device_key": "device-key-001",
            "device_type": "desktop",
            "os_name": "Windows",
            "os_version": "11",
            "browser_name": "Chrome",
            "app_version": "0.1.0",
            "consent_version": "device_notice_2026.12",
        },
        headers=headers,
    )
    assert reg.status_code == 200, reg.text
    device = reg.json()["device"]
    assert device["device_id"]
    assert device["status"] == "active"
    assert "device_key_hash" not in device
    assert "last_ip_masked" not in device

    # 同设备重复登记：幂等 upsert 不新增记录
    again = client.post(
        "/api/devices/register",
        json={
            "client_type": "web",
            "device_key": "device-key-001",
            "app_version": "0.2.0",
            "consent_version": "device_notice_2026.12",
        },
        headers=headers,
    )
    assert again.status_code == 200
    assert again.json()["device"]["device_id"] == device["device_id"]
    assert again.json()["device"]["app_version"] == "0.2.0"
    listed = client.get("/api/devices", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1
    assert listed.json()["items"][0]["device_id"] == device["device_id"]

    # 跨用户不可移除
    other = client.delete(f"/api/devices/{device['device_id']}", headers=_headers("13900000102"))
    assert other.status_code == 404
    removed = client.delete(f"/api/devices/{device['device_id']}", headers=headers)
    assert removed.status_code == 200
    assert client.get("/api/devices", headers=headers).json()["items"] == []
    # 已移除设备重新登记会恢复 active 且复用同一 device_id
    revived = client.post(
        "/api/devices/register",
        json={
            "client_type": "web",
            "device_key": "device-key-001",
            "consent_version": "device_notice_2026.12",
        },
        headers=headers,
    )
    assert revived.status_code == 200
    assert revived.json()["device"]["device_id"] == device["device_id"]
    assert revived.json()["device"]["status"] == "active"


def test_privacy_ops_requires_permission_session(db):
    client = _client()
    # 未登录运营会话：拒绝
    unauth = client.get("/api/ops/privacy-documents")
    assert unauth.status_code == 401
    # 未登录消费端访问接受记录：需要网关注入身份（无头时 401/503）
    no_identity = client.get("/api/privacy/consents")
    assert no_identity.status_code in (401, 503)
