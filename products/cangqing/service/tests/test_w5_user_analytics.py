"""W5 批 1 专项测试：B9-2 活跃事件采集/日聚合/经营指标接口 + O2 运营用户管理与消费端清理。

覆盖：migration 080 双份表、采集幂等/防刷、聚合可重跑、指标口径元信息与可用性标记、
空数据不填假 0/画像最小分组阈值、导出权限与 CSV 防注入、用户列表脱敏与完整手机号审计、
状态操作权限+影响预览+原因+reauth+幂等+审计、consumer_erase 只清消费端且 Core/审计/财务不变。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import user_analytics as ua
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.ops_users import create_ops_users_router
from cangqing_product.runtime.storage.db import CURRENT_VERSION, Database
from cangqing_product.user_analytics import create_user_analytics_router

W5_TABLES = (
    "user_daily_stat", "ops_metric_daily", "client_daily_stat",
    "device_stat_daily", "ops_action_idempotency",
)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w5userops.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    monkeypatch.setenv("CQ_BILLING_MODE", "off")
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    monkeypatch.setenv("CQ_OPS_MIN_GROUP_THRESHOLD", "5")
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack-1", "1.0.0", "active", '{"name":"测试员工"}'),
    )
    create_ops_account(
        database, username="opsadmin", password="OpsPass123",
        display_name="运营管理员", must_change_password=False,
    )
    now = datetime.now(timezone.utc).isoformat()
    database.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('viewer', '只读角色', '仅测试', '[]', 0, ?, ?) "
        "ON CONFLICT (role_id) DO NOTHING", (now, now),
    )
    create_ops_account(
        database, username="opsviewer", password="OpsPass123",
        display_name="只读运营", must_change_password=False, role_id="viewer",
    )
    yield database
    database.close()


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_ops_router())
    app.include_router(create_user_analytics_router())
    app.include_router(create_ops_users_router())
    app.include_router(create_ops_center_router())
    return TestClient(app)


def _ops_login(client: TestClient, username: str = "opsadmin") -> None:
    resp = client.post("/api/ops/auth/login", json={"username": username, "password": "OpsPass123"})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str, reason: str = "W5 用户运营测试",
           password: str = "OpsPass123") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": password})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def _headers(phone: str = "13900000101", client: str = "web") -> dict[str, str]:
    return {"x-cq-user": phone, "x-cq-role": "member", "x-cq-tenant-id": "default",
            "x-cq-client": client}


def _seed_user(db, user_id: str = "user-w5-1", phone: str = "13900000101") -> str:
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
        "VALUES (?,?,?, 'member', 'active', ?,?,?,?, '', ?, '', 'phone')",
        ("default", phone, "x", now, now, user_id, "测试用户", phone),
    )
    return user_id


def test_migration_080_and_activity_capture(db, monkeypatch):
    assert int(CURRENT_VERSION) >= 80
    assert db.schema_current() is True and "080" in db.applied_versions()
    for table in W5_TABLES:
        assert table in db.table_names()

    monkeypatch.setenv("CQ_ACTIVITY_MAX_EVENT_SECONDS", "600")
    now = datetime.now(timezone.utc)
    first = ua.record_activity_event(
        db, "default", "user-w5-1", client_type="miniapp", event_type="app_active",
        active_seconds=900, occurred_at=(now - timedelta(minutes=2)).isoformat(),
        idempotency_key="idem-w5-1",
    )
    assert first["duplicate"] is False
    assert first["active_seconds"] == 600  # 单段上限防刷
    again = ua.record_activity_event(
        db, "default", "user-w5-1", client_type="miniapp", event_type="app_active",
        active_seconds=900, occurred_at=(now - timedelta(minutes=2)).isoformat(),
        idempotency_key="idem-w5-1",
    )
    assert again["duplicate"] is True and again["event_id"] == first["event_id"]
    assert len(db.query("SELECT event_id FROM user_activity_event WHERE idempotency_key = 'idem-w5-1'")) == 1
    future = ua.record_activity_event(
        db, "default", "user-w5-1", occurred_at=(now + timedelta(hours=5)).isoformat(),
        active_seconds=10, idempotency_key="idem-w5-future",
    )
    assert future["active_seconds"] == 10
    with pytest.raises(ValueError, match="too_old"):
        ua.record_activity_event(
            db, "default", "user-w5-1", occurred_at=(now - timedelta(days=30)).isoformat(),
        )


def test_aggregate_daily_idempotent_and_background_job(db):
    now = datetime.now(timezone.utc)
    today = now.astimezone(ua.SHANGHAI_TZ).date().isoformat()
    ua.record_activity_event(db, "default", "user-w5-1", active_seconds=120,
                             event_type="message_send", session_id="s1",
                             occurred_at=now.isoformat(), idempotency_key="agg-1")
    ua.record_activity_event(db, "default", "user-w5-1", active_seconds=60,
                             event_type="app_active", session_id="s1",
                             occurred_at=now.isoformat(), idempotency_key="agg-2")
    ua.record_activity_event(db, "default", "user-w5-2", active_seconds=30,
                             event_type="run_finish", occurred_at=now.isoformat(), idempotency_key="agg-3")
    first = ua.aggregate_daily(today, "default", db=db)
    assert first["users"] == 2
    second = ua.aggregate_daily(today, "default", db=db)
    assert second["users"] == 2
    rows = db.query("SELECT SUM(active_seconds), SUM(session_count), SUM(message_count) FROM user_daily_stat WHERE stat_date = ?", (today,))
    assert (rows[0][0], rows[0][1], rows[0][2]) == (210, 1, 1)
    assert len(db.query("SELECT * FROM ops_metric_daily WHERE stat_date = ?", (today,))) > 0
    assert len(db.query("SELECT * FROM client_daily_stat WHERE stat_date = ?", (today,))) == 1

    job = ua.enqueue_daily_aggregation(today, "default", db=db)
    assert job["job_type"] == "analytics_daily_aggregate"
    assert ua.enqueue_daily_aggregation(today, "default", db=db)["job_id"] == job["job_id"]
    summary = ua.run_due_aggregations("default", db=db)
    assert summary["succeeded"] >= 1


def test_o1_analytics_definitions_empty_and_export(db):
    client = _client()
    _ops_login(client)
    overview = client.get("/api/ops/analytics/overview")
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["available"] is True
    metrics = body["metrics"]
    assert "definition" in metrics["registered_users"] and "source" in metrics["registered_users"]
    assert metrics["dau"]["empty"] is True and metrics["dau"]["value"] is None  # 空数据不填假 0
    assert metrics["conversion"]["available"] is False and "未开通" in metrics["conversion"]["unavailable_reason"]
    assert metrics["credits"]["available"] is False
    assert metrics["cost"]["available"] is False

    assert client.get("/api/ops/analytics/trends").json()["empty"] is True
    assert client.get("/api/ops/analytics/activity").json()["empty"] is True
    assert client.get("/api/ops/analytics/retention").json()["empty"] is True
    assert client.get("/api/ops/analytics/distribution").status_code == 200
    assert client.get("/api/ops/analytics/devices").status_code == 200
    assert client.get("/api/ops/analytics/conversion").json()["available"] is False

    # 导出：无原因 400；带原因成功且 CSV 防注入 + 审计
    assert client.post("/api/ops/analytics/export").status_code == 400
    exported = client.post("/api/ops/analytics/export", headers={"X-Ops-Reason": quote("核对数据")})
    assert exported.status_code == 200 and "text/csv" in exported.headers["content-type"]
    audits = db.query("SELECT action FROM ops_audit_log WHERE action = 'ops.analytics.export'")
    assert audits


def test_o1_dashboard_date_and_client_filters_are_applied(db, monkeypatch):
    monkeypatch.setenv("CQ_OPS_MIN_GROUP_THRESHOLD", "1")
    client = _client()
    _ops_login(client)
    now = datetime.now(timezone.utc)
    today = now.astimezone(ua.SHANGHAI_TZ).date().isoformat()
    ua.record_activity_event(
        db, "default", "user-web-filter", client_type="web", event_type="message_send",
        active_seconds=60, session_id="web-session", occurred_at=now.isoformat(),
        idempotency_key="filter-web",
    )
    ua.record_activity_event(
        db, "default", "user-mini-filter", client_type="miniapp", event_type="message_send",
        active_seconds=120, session_id="mini-session", occurred_at=now.isoformat(),
        idempotency_key="filter-mini",
    )
    ua.aggregate_daily(today, "default", db=db)

    overview = client.get("/api/ops/analytics/overview", params={
        "from": today, "to": today, "client": "web",
    })
    assert overview.status_code == 200, overview.text
    metrics = overview.json()["metrics"]
    assert metrics["dau"]["value"] == 1
    assert metrics["active_seconds"]["value"] == 60
    assert metrics["session_count"]["value"] == 1
    assert metrics["message_count"]["value"] == 1

    # DAU 始终是所选结束日的单日活跃用户，不能把整个区间的去重人数当成 DAU。
    yesterday_dt = datetime.fromisoformat(today).replace(tzinfo=ua.SHANGHAI_TZ) - timedelta(days=1)
    yesterday = yesterday_dt.date().isoformat()
    ua.record_activity_event(
        db, "default", "user-yesterday-only", client_type="web", event_type="app_active",
        active_seconds=30, session_id="yesterday-session", occurred_at=yesterday_dt.isoformat(),
        idempotency_key="filter-yesterday",
    )
    ua.aggregate_daily(yesterday, "default", db=db)
    range_overview = client.get("/api/ops/analytics/overview", params={
        "from": yesterday, "to": today,
    }).json()
    assert range_overview["metrics"]["dau"]["value"] == 2
    assert range_overview["metrics"]["wau"]["value"] == 3

    trend = client.get("/api/ops/analytics/trends", params={
        "metric": "active_seconds", "granularity": "day",
        "from": today, "to": today, "client": "web",
    })
    assert trend.status_code == 200, trend.text
    assert trend.json()["client_filter_applied"] is True
    assert sum(point["value"] for point in trend.json()["points"]) == 60

    unfiltered_trend = client.get("/api/ops/analytics/trends", params={
        "metric": "recharge_cents", "granularity": "day",
        "from": today, "to": today, "client": "web",
    })
    assert unfiltered_trend.json()["client_filter_applied"] is False

    distribution = client.get("/api/ops/analytics/distribution", params={
        "from": today, "to": today,
    }).json()
    clients = {row["label"]: row["users"] for row in distribution["rows"]["client"]}
    assert clients.get("web") == 1 and clients.get("miniapp") == 1

    exported = client.post(
        f"/api/ops/analytics/export?from={today}&to={today}&client=web",
        headers={"X-Ops-Reason": quote("按客户端核对")},
    )
    assert exported.status_code == 200, exported.text
    csv_text = exported.content.decode("utf-8-sig")
    assert "web" in csv_text and "miniapp" not in csv_text


def test_o1_analytics_min_group_threshold(db):
    client = _client()
    _ops_login(client)
    now = datetime.now(timezone.utc).isoformat()
    # 单个小样本分组即使被标记为「其他」也不能展示，避免聚合后仍低于阈值。
    for i in range(3):
        uid = f"u-min-{i}"
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
            "VALUES ('default', ?, 'x', 'member', 'active', ?,?,?,?, '', ?, '', 'phone')",
            (f"1390000020{i}", now, now, uid, "用户", f"1390000020{i}"),
        )
        db.execute(
            "INSERT INTO consumer_profile (tenant_id, user_id, grade, created_at, updated_at) "
            "VALUES ('default', ?, '初一', ?, ?)", (uid, now, now),
        )
    dist = client.get("/api/ops/analytics/distribution").json()
    assert dist["min_group_threshold"] == 5
    assert dist["empty"] is True
    assert dist["rows"]["grade"] == []

    # 多个小分组合并后达到阈值 5，才允许展示脱敏的「其他」总量。
    for i in range(2):
        uid = f"u-min-extra-{i}"
        phone = f"1390000030{i}"
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
            "VALUES ('default', ?, 'x', 'member', 'active', ?,?,?,?, '', ?, '', 'phone')",
            (phone, now, now, uid, "用户", phone),
        )
        db.execute(
            "INSERT INTO consumer_profile (tenant_id, user_id, grade, created_at, updated_at) "
            "VALUES ('default', ?, '初二', ?, ?)", (uid, now, now),
        )
    dist = client.get("/api/ops/analytics/distribution").json()
    grades = {g["label"]: g["users"] for g in dist["rows"]["grade"]}
    assert grades == {"其他（小样本合并）": 5}


def test_o2_users_list_detail_pii_and_permissions(db):
    client = _client()
    _ops_login(client)
    uid = _seed_user(db)
    db.execute(
        "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, nickname, bound_at) "
        "VALUES ('default', 'mp:openid1234567890', 'unionid9876543210', ?, '13900000101', '小明', ?)",
        (uid, datetime.now(timezone.utc).isoformat()),
    )
    db.execute(
        "INSERT INTO user_device (device_id, user_id, device_key_hash, client_type, device_type, "
        "os_name, first_seen_at, last_seen_at, status, consent_version, created_at, updated_at) "
        "VALUES ('dev-1', ?, 'hash-abc', 'miniapp', 'mobile', 'iOS', ?, ?, 'active', 'v1', ?, ?)",
        (uid, datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat(),
         datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc).isoformat()),
    )
    # 仅 ops.user.read 角色：手机号默认脱敏，无完整号
    now_role = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('user_reader', '用户只读', '仅测试', '[\"ops.user.read\",\"ops.analytics.read\"]', 0, ?, ?) "
        "ON CONFLICT (role_id) DO NOTHING", (now_role, now_role),
    )
    create_ops_account(db, username="opsreader", password="OpsPass123",
                       display_name="用户只读", must_change_password=False, role_id="user_reader")
    _ops_login(client, "opsreader")
    lst = client.get("/api/ops/users").json()
    assert lst["total"] == 1
    item = lst["items"][0]
    assert item["phone_masked"] == "139****0101" and item["phone_full"] is None
    assert item["open_id_masked"] and item["union_id_masked"] and item["wechat_nickname"] == "小明"
    assert "微信号" not in str(item)

    detail = client.get(f"/api/ops/users/{uid}").json()
    assert detail["phone_full"] is None
    assert "device_key_hash" not in str(detail)
    assert client.get(f"/api/ops/users/{uid}/devices").json()["device_key_hash_exposed"] is False
    assert client.get(f"/api/ops/users/{uid}/stats").status_code == 200
    assert client.get(f"/api/ops/users/{uid}/login-records").status_code == 200
    assert client.get(f"/api/ops/users/{uid}/audit").status_code == 200
    assert client.get(f"/api/ops/users/{uid}/credit-summary").json()["available"] is False

    # 超管（含 ops.user.pii.read）：按条件查询返回完整号并写审计
    _ops_login(client, "opsadmin")
    full = client.get("/api/ops/users", params={"q": "13900000101"}).json()["items"][0]
    assert full["phone_full"] == "13900000101"
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.user.pii.view'")


def test_o2_status_actions_and_consumer_erase_boundary(db):
    client = _client()
    _ops_login(client)
    uid = _seed_user(db)
    now = datetime.now(timezone.utc).isoformat()
    # 消费端数据 + Core 事实 + 财务/审计基线
    db.execute("INSERT INTO session (id, employee_id, channel, chat_id, user_id, created_at, updated_at, tenant_id, owner_user_id) "
               "VALUES ('s-w5', 'emp-1', 'web', 'chat-1', ?, ?, ?, 'default', ?)", (uid, now, now, uid))
    db.execute("INSERT INTO session_message (id, session_id, role, content, created_at) "
               "VALUES ('m-w5', 's-w5', 'user', '私人会话正文', ?)", (now,))
    db.execute("INSERT INTO core_run (run_id, tenant_id, request_json, status, created_at) "
               "VALUES ('core-w5', 'default', '{}', 'running', ?)", (now,))
    db.execute("INSERT INTO ops_audit_log (audit_id, account_id, action, target_type, target_id, created_at) "
               "VALUES ('audit-w5', 'a', 'ops.user.test', 'consumer_user', ?, ?)", (uid, now))
    db.execute("INSERT INTO billing_account (account_id, user_id, status, created_at, updated_at) "
               "VALUES ('ba-w5', ?, 'active', ?, ?)", (uid, now, now))
    db.execute("INSERT INTO credit_transaction (tx_id, wallet_id, account_id, user_id, type, "
               "amount_micro, available_delta_micro, frozen_delta_micro, balance_after_micro, "
               "frozen_after_micro, idempotency_key, created_at) "
               "VALUES ('tx-w5', 'w', 'ba-w5', ?, 'GRANT', 1000, 1000, 0, 1000, 0, 'idem-tx-w5', ?)", (uid, now))
    db.execute("INSERT INTO auth_session (id, tenant_id, username, user_agent, created_at, last_seen_at, "
               "expires_at, user_id) VALUES ('as-w5', 'default', '13900000101', 'ua', ?, ?, ?, ?)",
               (now, now, (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), uid))
    db.execute(
        "INSERT INTO user_activity_event (event_id, user_id, client_type, event_type, active_seconds, "
        "occurred_at, idempotency_key, source, created_at) VALUES ('ev-w5', ?, 'web', 'app_active', 10, ?, '', 'client', ?)",
        (uid, now, now),
    )

    # 影响预览
    impact = client.get(f"/api/ops/users/{uid}/impact").json()
    assert impact["core_untouched"] is True and impact["audit_finance_untouched"] is True
    assert impact["consumer_data"]["sessions"] == 1

    # 写操作保护：缺原因/幂等/reauth 均拒绝
    assert client.post(f"/api/ops/users/{uid}/disable").status_code == 400
    assert client.post(f"/api/ops/users/{uid}/disable", headers={"X-Ops-Reason": quote("封禁")}).status_code == 400
    assert client.post(f"/api/ops/users/{uid}/disable", headers={"X-Ops-Reason": quote("封禁"),
                                                               "Idempotency-Key": "k-dis-1"}).status_code == 403

    # 封禁 + 幂等重放
    dis = client.post(f"/api/ops/users/{uid}/disable", headers=_write(client, "k-dis-1", "违规封禁"))
    assert dis.status_code == 200, dis.text
    assert dis.json()["status"] == "disabled" and dis.json()["sessions_revoked"] == 1
    replay = client.post(f"/api/ops/users/{uid}/disable", headers={"X-Ops-Reason": quote("违规封禁"),
                                                                  "Idempotency-Key": "k-dis-1"})
    assert replay.status_code == 200 and replay.json()["duplicate"] is True

    # 解封与强制下线
    assert client.post(f"/api/ops/users/{uid}/enable", headers=_write(client, "k-en-1", "申诉通过")).status_code == 200
    assert client.post(f"/api/ops/users/{uid}/force-logout", headers=_write(client, "k-fl-1", "安全下线")).status_code == 200

    # 注销处理：未申请 400；冷静期内 409（不绕过）
    assert client.post(f"/api/ops/users/{uid}/deletion/process",
                       headers=_write(client, "k-del-0", "查看")).status_code == 400
    db.execute("UPDATE auth_user SET deletion_requested_at = ?, deletion_effective_at = ? WHERE user_id = ?",
               (now, (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(), uid))
    cool = client.post(f"/api/ops/users/{uid}/deletion/process", headers=_write(client, "k-del-1", "协助处理"))
    assert cool.status_code == 409 and cool.json()["code"] == "deletion_cooling_off"

    # consumer_erase：创建清理任务、执行只清消费端数据
    erase = client.post(f"/api/ops/users/{uid}/erase-consumer-data",
                        headers=_write(client, "k-erase-1", "用户申请清理消费端数据"))
    assert erase.status_code == 200, erase.text
    job_id = erase.json()["cleanup_job_id"]
    assert erase.json()["core_untouched"] is True
    from cangqing_product.consumer_workspace import run_due_cleanup_jobs

    run_due_cleanup_jobs("default", db=db)
    job = client.get(f"/api/ops/cleanup-jobs/{job_id}").json()
    assert job["status"] == "succeeded", job
    assert len(db.query("SELECT * FROM session_message WHERE session_id = 's-w5'")) == 0
    assert len(db.query("SELECT * FROM session WHERE id = 's-w5'")) == 0
    assert len(db.query("SELECT * FROM user_activity_event WHERE user_id = ?", (uid,))) == 0
    # Core / 审计 / 财务不变
    assert len(db.query("SELECT * FROM core_run WHERE run_id = 'core-w5'")) == 1
    assert len(db.query("SELECT * FROM ops_audit_log WHERE audit_id = 'audit-w5'")) == 1
    assert len(db.query("SELECT * FROM billing_account WHERE account_id = 'ba-w5'")) == 1
    assert len(db.query("SELECT * FROM credit_transaction WHERE tx_id = 'tx-w5'")) == 1
    assert db.query("SELECT status FROM auth_user WHERE user_id = ?", (uid,))[0][0] == "active"


def test_read_only_role_denied_write(db):
    client = _client()
    _ops_login(client, "opsviewer")
    uid = _seed_user(db)
    assert client.get("/api/ops/users").status_code == 403
    assert client.get("/api/ops/analytics/overview").status_code == 403
    assert client.post(f"/api/ops/users/{uid}/disable",
                       headers=_write(client, "k-ro-1", "无权封禁")).status_code == 403


def test_unified_login_records_permissions_and_masking(db):
    """O9 统一登录记录：运营端/消费端按权限与脱敏边界返回。"""
    client = _client()
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO ops_login_attempt (attempt_id, username, ip, result, reason, created_at) "
        "VALUES ('att-1', 'opsadmin', '203.0.113.9', 'success', 'ok', ?)", (now,),
    )
    uid = _seed_user(db, "user-lr-1", "13900000101")
    db.execute(
        "INSERT INTO auth_session (id, tenant_id, username, user_agent, created_at, last_seen_at, "
        "expires_at, user_id, client_type, device_info) "
        "VALUES ('sess-lr-1', 'default', '13900000101', 'UA', ?, ?, ?, ?, 'web', 'Chrome · iOS')",
        (now, now, (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), uid),
    )
    _ops_login(client)
    ops = client.get("/api/ops/login-records", params={"scope": "ops"})
    assert ops.status_code == 200, ops.text
    ops_body = ops.json()
    assert ops_body["scope"] == "ops" and ops_body["total"] >= 1
    seeded = next(item for item in ops_body["items"] if item["attempt_id"] == "att-1")
    assert seeded["ip"] == "203.0.*.*"

    consumer = client.get("/api/ops/login-records", params={"scope": "consumer"})
    assert consumer.status_code == 200, consumer.text
    body = consumer.json()
    assert body["scope"] == "consumer" and body["total"] == 1
    item = body["items"][0]
    assert item["user_id"] == uid
    assert item["username_masked"] == "139****0101" and "13900000101" not in str(item)
    assert item["client_type"] == "web" and item["status"] == "active"
    assert item["device_summary"] == "Chrome · iOS"
    assert "content" not in item and "message" not in item
    assert client.get("/api/ops/login-records", params={"scope": "bad"}).status_code == 400

    # 无权限角色拒绝
    _ops_login(client, "opsviewer")
    assert client.get("/api/ops/login-records", params={"scope": "ops"}).status_code == 403
    assert client.get("/api/ops/login-records", params={"scope": "consumer"}).status_code == 403
