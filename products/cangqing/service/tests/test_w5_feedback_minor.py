"""W5 批 2 专项测试：B6 收尾（用户反馈状态流转/乐观锁/补偿联动 + 未成年人模式结构占位）。

覆盖：migration 081 双份表、消费端提交与脱敏、运营端列表/详情/状态流转白名单、
乐观锁 version 冲突 409、补偿联动走 B5-1 grant_credits 并回写 compensation_tx_id 与审计、
计费 off 时拒绝补偿不伪造、未成年人模式 P-01 未确认仅结构/未开通且不硬编码规则不绕过限制。
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product.minor_mode import create_minor_mode_router
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.ops_feedback import create_ops_feedback_router
from cangqing_product.runtime.storage.db import CURRENT_VERSION, Database

B6_TABLES = ("ops_feedback", "minor_mode_policy", "minor_mode_policy_version")


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w5b6.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    monkeypatch.setenv("CQ_BILLING_MODE", "off")
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    database = Database()
    database.init()
    create_ops_account(database, username="opsadmin", password="OpsPass123",
                       display_name="运营管理员", must_change_password=False)
    now = datetime.now(timezone.utc).isoformat()
    database.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('fb_reader', '反馈只读', '仅测试', '[\"ops.feedback.read\"]', 0, ?, ?) "
        "ON CONFLICT (role_id) DO NOTHING", (now, now),
    )
    create_ops_account(database, username="opsreader", password="OpsPass123",
                       display_name="反馈只读", must_change_password=False, role_id="fb_reader")
    database.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
        "VALUES ('default', '13900000101', 'x', 'member', 'active', ?,?, 'user-fb-1', '测试用户', '', '13900000101', '', 'phone')",
        (now, now),
    )
    yield database
    database.close()


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_ops_router())
    app.include_router(create_ops_feedback_router())
    app.include_router(create_minor_mode_router())
    app.include_router(create_ops_center_router())
    return TestClient(app)


def _ops_login(client: TestClient, username: str = "opsadmin") -> None:
    resp = client.post("/api/ops/auth/login", json={"username": username, "password": "OpsPass123"})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str, reason: str = "W5 反馈处理",
           password: str = "OpsPass123") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": password})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def _headers(phone: str = "13900000101") -> dict[str, str]:
    return {"x-cq-user": phone, "x-cq-role": "member", "x-cq-tenant-id": "default", "x-cq-client": "web"}


def test_migration_081_and_consumer_feedback(db):
    assert int(CURRENT_VERSION) >= 81
    assert db.schema_current() is True and "081" in db.applied_versions()
    for table in B6_TABLES:
        assert table in db.table_names()
    policy = db.query("SELECT status, version, p01_confirmed, rules_json FROM minor_mode_policy WHERE policy_id = 'default'")
    assert policy[0][0] == "draft" and policy[0][2] == 0 and policy[0][3] == "{}"

    client = _client()
    submitted = client.post(
        "/api/feedback",
        json={"category": "bug", "content": "充值后页面未刷新", "contact": "13900000101", "client_type": "miniapp"},
        headers=_headers(),
    )
    assert submitted.status_code == 201, submitted.text
    fid = submitted.json()["feedback_id"]
    assert submitted.json()["version"] == 1
    row = db.query("SELECT contact_masked, status, user_id, content FROM ops_feedback WHERE feedback_id = ?", (fid,))
    assert row[0][0] == "139****0101" and row[0][1] == "pending" and row[0][2] == "user-fb-1"
    assert row[0][3] == "充值后页面未刷新"
    mine = client.get("/api/feedback", headers=_headers()).json()["items"]
    assert len(mine) == 1 and mine[0]["feedback_id"] == fid
    assert "contact_masked" not in mine[0]  # 消费端不回显联系方式


def test_feedback_status_transition_optimistic_lock_and_audit(db):
    client = _client()
    _ops_login(client)
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO ops_feedback (feedback_id, tenant_id, user_id, client_type, category, content, "
        "contact_masked, status, version, assignee_id, handling_note, compensation_tx_id, created_at, updated_at) "
        "VALUES ('fb-1', 'default', 'user-fb-1', 'web', 'suggestion', '希望增加夜间模式', '', "
        "'pending', 1, '', '', '', ?, ?)", (now, now),
    )
    lst = client.get("/api/ops/feedback", params={"status": "pending", "category": "suggestion"})
    assert lst.status_code == 200 and lst.json()["total"] == 1
    detail = client.get("/api/ops/feedback/fb-1").json()
    assert detail["version"] == 1
    assert "resolved" in detail["allowed_transitions"]

    # 写保护：原因/reauth/幂等
    assert client.patch("/api/ops/feedback/fb-1", json={"version": 1, "status": "in_progress"}).status_code == 400
    assert client.patch("/api/ops/feedback/fb-1", json={"version": 1, "status": "in_progress"},
                        headers={"X-Ops-Reason": quote("处理")}).status_code == 400
    assert client.patch("/api/ops/feedback/fb-1", json={"version": 1, "status": "in_progress"},
                        headers={"X-Ops-Reason": quote("处理"), "Idempotency-Key": "fb-k1"}).status_code == 403

    # 合法流转 + 乐观锁版本自增
    resp = client.patch("/api/ops/feedback/fb-1", json={"version": 1, "status": "in_progress",
                                                       "handling_note": "已受理"},
                        headers=_write(client, "fb-k1", "受理反馈"))
    assert resp.status_code == 200, resp.text
    assert resp.json()["feedback"]["version"] == 2 and resp.json()["feedback"]["status"] == "in_progress"
    # 幂等重放
    replay = client.patch("/api/ops/feedback/fb-1", json={"version": 1, "status": "in_progress"},
                          headers={"X-Ops-Reason": quote("受理反馈"), "Idempotency-Key": "fb-k1"})
    assert replay.status_code == 200 and replay.json()["duplicate"] is True

    # 乐观锁冲突：旧 version 拒绝
    conflict = client.patch("/api/ops/feedback/fb-1", json={"version": 1, "status": "resolved"},
                            headers=_write(client, "fb-k2", "重复领取"))
    assert conflict.status_code == 409 and conflict.json()["code"] == "feedback_version_conflict"
    # 非法状态流转：resolved -> pending 不允许
    ok = client.patch("/api/ops/feedback/fb-1", json={"version": 2, "status": "resolved"},
                      headers=_write(client, "fb-k3", "已解决"))
    assert ok.status_code == 200 and ok.json()["feedback"]["version"] == 3
    bad = client.patch("/api/ops/feedback/fb-1", json={"version": 3, "status": "pending"},
                       headers=_write(client, "fb-k4", "非法回退"))
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_status_transition"
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.feedback.update'")

    # 只读角色不可处理
    _ops_login(client, "opsreader")
    denied = client.patch("/api/ops/feedback/fb-1", json={"version": 3, "status": "resolved"},
                          headers=_write(client, "fb-k5", "无权处理"))
    assert denied.status_code == 403


def test_feedback_compensation_requires_billing(db, monkeypatch):
    client = _client()
    _ops_login(client)
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO ops_feedback (feedback_id, tenant_id, user_id, client_type, category, content, "
        "contact_masked, status, version, assignee_id, handling_note, compensation_tx_id, created_at, updated_at) "
        "VALUES ('fb-comp', 'default', 'user-fb-1', 'web', 'complaint', '积分扣除异常', '', "
        "'in_progress', 1, '', '', '', ?, ?)", (now, now),
    )
    # 计费 off：拒绝补偿，不伪造成功、不回写 compensation_tx_id
    blocked = client.patch("/api/ops/feedback/fb-comp", json={"version": 1, "status": "resolved",
                                                              "compensation_micro": 1000},
                           headers=_write(client, "fb-c1", "补偿"))
    assert blocked.status_code == 409 and blocked.json()["code"] == "billing_not_available"
    assert db.query("SELECT compensation_tx_id FROM ops_feedback WHERE feedback_id = 'fb-comp'")[0][0] == ""

    # 计费 shadow：真实走 B5-1 grant_credits 并回写 lot_id + 写计费审计
    monkeypatch.setenv("CQ_BILLING_MODE", "shadow")
    done = client.patch("/api/ops/feedback/fb-comp", json={"version": 1, "status": "resolved",
                                                           "compensation_micro": 1000,
                                                           "compensation_reason": "积分异常补偿"},
                        headers=_write(client, "fb-c2", "补偿发放"))
    assert done.status_code == 200, done.text
    assert done.json()["compensation"]["status"] in ("created", "duplicate")
    lot_id = done.json()["feedback"]["compensation_tx_id"]
    assert lot_id
    assert db.query("SELECT COUNT(*) FROM credit_lot WHERE lot_id = ?", (lot_id,))[0][0] == 1
    assert db.query("SELECT 1 FROM billing_audit_log WHERE action = 'billing.account.feedback_compensation'")
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.feedback.update'")


def test_minor_mode_structure_placeholder_no_hardcoded_rules(db):
    client = _client()
    _ops_login(client)
    policy = client.get("/api/ops/minor-mode/policy")
    assert policy.status_code == 200
    body = policy.json()
    assert body["available"] is False and body["p01_confirmed"] is False
    assert body["rules"] == {} and body["version"] == 0
    assert "P-01" in body["notice"]
    assert client.get("/api/ops/minor-mode/versions").json()["empty"] is True

    # 未确认前拒绝配置与发布，返回 409 且不生成版本、不写规则
    patch = client.patch("/api/ops/minor-mode/policy", headers=_write(client, "mm-k1", "配置规则"))
    assert patch.status_code == 409 and patch.json()["code"] == "minor_mode_rules_pending"
    publish = client.post("/api/ops/minor-mode/publish", headers=_write(client, "mm-k2", "发布规则"))
    assert publish.status_code == 409 and publish.json()["code"] == "minor_mode_rules_pending"
    assert db.query("SELECT version, rules_json FROM minor_mode_policy WHERE policy_id = 'default'") == [(0, "{}")]
    assert db.query("SELECT COUNT(*) FROM minor_mode_policy_version")[0][0] == 0
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.minor_mode.pending'")
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.minor_mode.publish_pending'")

    # 只读角色不可写
    _ops_login(client, "opsreader")
    assert client.post("/api/ops/minor-mode/publish",
                       headers=_write(client, "mm-k3", "无权发布")).status_code == 403
