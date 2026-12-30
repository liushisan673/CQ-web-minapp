"""W5 批 5 · J-20 跨端联合验收（经营分析面板与用户运营中心）。

覆盖 02 §8 J-20：
- 面板指标具备口径/来源/周期/更新时间/权限，真实聚合无 mock/假曲线；空数据不填假 0；
  使用时长基于有效活跃事件非登录减退出；聚合可重跑；
- 用户列表含 UUID/手机号（按权限脱敏）/微信分字段/注册与上次登录/状态/积分/使用时长；
  普通运营看不到私人会话正文/文件/Core 数据；完整手机号需权限+审计；
- 封禁/解封/强制下线/注销处理/消费端数据清理具备权限+影响预览+原因+reauth+幂等+审计；
- 注销处理遵循 30 天冷静期不绕过、不覆盖；无改绑/解绑/重置密码/合并入口；
- consumer_erase 只清消费端数据且 Core 前后不变（审计/财务保留）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import user_analytics as ua
from cangqing_product.consumer_workspace import run_due_cleanup_jobs
from cangqing_product.minor_mode import create_minor_mode_router
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.ops_feedback import create_ops_feedback_router
from cangqing_product.ops_users import create_ops_users_router
from cangqing_product.runtime.storage.db import Database
from cangqing_product.user_analytics import create_user_analytics_router


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w5j20.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    monkeypatch.setenv("CQ_BILLING_MODE", "off")
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    database = Database()
    database.init()
    now = datetime.now(timezone.utc).isoformat()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack-1", "1.0.0", "active", '{"name":"测试员工"}'),
    )
    database.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('analyst', '分析只读', '仅测试', '[\"ops.analytics.read\"]', 0, ?, ?) "
        "ON CONFLICT (role_id) DO NOTHING", (now, now),
    )
    database.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('usermgr', '用户管理', '仅测试', '[\"ops.user.read\",\"ops.user.manage\"]', 0, ?, ?) "
        "ON CONFLICT (role_id) DO NOTHING", (now, now),
    )
    create_ops_account(database, username="opsadmin", password="OpsPass123",
                       display_name="超级运营", must_change_password=False)
    create_ops_account(database, username="opsanalyst", password="OpsPass123",
                       display_name="分析员", must_change_password=False, role_id="analyst")
    create_ops_account(database, username="opsusermgr", password="OpsPass123",
                       display_name="用户管理员", must_change_password=False, role_id="usermgr")
    yield database
    database.close()


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_ops_router())
    app.include_router(create_user_analytics_router())
    app.include_router(create_ops_users_router())
    app.include_router(create_ops_feedback_router())
    app.include_router(create_minor_mode_router())
    app.include_router(create_ops_center_router())
    return TestClient(app)


def _ops_login(client: TestClient, username: str = "opsadmin") -> None:
    resp = client.post("/api/ops/auth/login", json={"username": username, "password": "OpsPass123"})
    assert resp.status_code == 200, resp.text


def _write(client: TestClient, idem: str, reason: str = "J-20 验收测试") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": "OpsPass123"})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason),
            "Idempotency-Key": idem}


def _seed_user(db, user_id: str, phone: str, *, status: str = "active",
               deletion_requested: str | None = None, deletion_effective: str | None = None) -> str:
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, email, mobile, title, source, "
        "deletion_requested_at, deletion_effective_at) "
        "VALUES ('default', ?, 'x', 'member', ?, ?, ?, ?, '测试用户', '', ?, '', 'phone', ?, ?)",
        (phone, status, now, now, user_id, phone, deletion_requested, deletion_effective),
    )
    return user_id


def _seed_core(db, run_id: str = "core-j20-1") -> None:
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO core_run (run_id, tenant_id, request_json, status, created_at, usage_json) "
        "VALUES (?, 'default', '{\"topic\":\"keep\"}', 'completed', ?, '{}')", (run_id, now),
    )
    db.execute(
        "INSERT INTO core_run_event (tenant_id, run_id, seq, event_id, event_type, ts, data_json) "
        "VALUES ('default', ?, 0, ?, 'run_completed', ?, '{\"result\":\"keep\"}')",
        (run_id, f"evt-{run_id}", now),
    )


def _core_snapshot(db) -> dict[str, list[tuple]]:
    return {
        "core_run": db.query("SELECT run_id, request_json, status FROM core_run ORDER BY run_id"),
        "core_run_event": db.query("SELECT run_id, seq, event_type, data_json FROM core_run_event ORDER BY run_id, seq"),
    }


def test_j20_panel_metrics_governance_permissions_and_empty_states(db):
    client = _client()
    _ops_login(client, "opsanalyst")

    # 空数据态：不填假 0；指标含口径/来源/周期/更新时间/版本/可用性
    overview = client.get("/api/ops/analytics/overview")
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["available"] is True
    metrics = body["metrics"]
    for key in ("registered_users", "new_users", "dau", "wau", "mau",
                "active_seconds", "session_count", "message_count"):
        item = metrics[key]
        for field in ("definition", "source", "period", "definition_status",
                      "updated_at", "timezone", "version", "available", "empty"):
            assert field in item, f"{key} 缺少 {field}"
        assert item["version"] == "1.0" and item["timezone"] == "Asia/Shanghai"
    assert metrics["dau"]["empty"] is True and metrics["dau"]["value"] is None
    for key in ("conversion", "credits", "cost"):
        assert metrics[key]["available"] is False and "未开通" in metrics[key]["unavailable_reason"]

    assert client.get("/api/ops/analytics/trends", params={"metric": "dau"}).json()["empty"] is True
    activity = client.get("/api/ops/analytics/activity").json()
    assert activity["empty"] is True
    assert "非登录减退出" in activity["method"]
    assert client.get("/api/ops/analytics/retention").json()["empty"] is True
    assert client.get("/api/ops/analytics/distribution").json()["empty"] is True
    assert client.get("/api/ops/analytics/devices").json()["empty"] is True
    assert client.get("/api/ops/analytics/conversion").json()["available"] is False

    # 权限边界：仅 analytics.read 角色不能下钻/导出/访问用户与反馈/登录记录
    assert client.get("/api/ops/users").status_code == 403
    assert client.get("/api/ops/feedback").status_code == 403
    assert client.post("/api/ops/analytics/export", headers={"X-Ops-Reason": quote("越权导出")}).status_code == 403
    assert client.get("/api/ops/login-records", params={"scope": "ops"}).status_code == 403
    assert client.get("/api/ops/login-records", params={"scope": "consumer"}).status_code == 403

    # 真实事件采集 + 聚合后指标/趋势/活跃时间段可见；响应不含私人内容
    uid = _seed_user(db, "user-j20-1", "13900000101")
    now = datetime.now(timezone.utc)
    today = now.astimezone(ua.SHANGHAI_TZ).date().isoformat()
    ua.record_activity_event(db, "default", uid, active_seconds=120, event_type="message_send",
                             session_id="sess-j20-1", occurred_at=now.isoformat(), idempotency_key="j20-ev-1")
    ua.record_activity_event(db, "default", uid, active_seconds=30, event_type="app_active",
                             session_id="sess-j20-1", occurred_at=now.isoformat(), idempotency_key="j20-ev-2")
    db.execute(
        "INSERT INTO session (id, employee_id, channel, chat_id, user_id, created_at, updated_at, "
        "tenant_id, owner_user_id, client_type) VALUES ('sess-j20-1', 'emp-1', 'web', 'chat-1', ?, ?, ?, "
        "'default', ?, 'web')", (uid, now.isoformat(), now.isoformat(), uid),
    )
    db.execute(
        "INSERT INTO session_message (id, session_id, role, content, created_at, tenant_id) "
        "VALUES ('msg-j20-1', 'sess-j20-1', 'user', '私人会话正文-不可外泄', ?, 'default')",
        (now.isoformat(),),
    )
    ua.aggregate_daily(today, "default", db=db)
    ua.aggregate_daily(today, "default", db=db)  # 可重跑幂等

    after = client.get("/api/ops/analytics/overview").json()["metrics"]
    assert after["dau"]["empty"] is False and after["dau"]["value"] == 1
    assert after["active_seconds"]["value"] == 150
    assert after["message_count"]["value"] == 1
    trend = client.get("/api/ops/analytics/trends", params={"metric": "dau", "granularity": "day"}).json()
    assert trend["empty"] is False and any(p["value"] == 1 for p in trend["points"])
    active = client.get("/api/ops/analytics/activity").json()
    assert active["empty"] is False and active["total_active_seconds"] == 150
    # 面板接口不返回私人会话正文/文件/Core 数据
    for path in ("/api/ops/analytics/overview", "/api/ops/analytics/activity",
                 "/api/ops/analytics/distribution", "/api/ops/analytics/devices"):
        text = client.get(path).text
        assert "私人会话正文" not in text and "req" not in text

    # 导出：超管有权限；缺原因 400；成功写审计且 CSV 含表头
    _ops_login(client, "opsadmin")
    assert client.post("/api/ops/analytics/export").status_code == 400
    exported = client.post("/api/ops/analytics/export", headers={"X-Ops-Reason": quote("J-20 导出验收")})
    assert exported.status_code == 200 and "text/csv" in exported.headers["content-type"]
    assert "统计日期" in exported.text
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.analytics.export'")


def test_j20_user_list_detail_boundaries_and_pii_audit(db):
    client = _client()
    uid = _seed_user(db, "user-j20-2", "13900000102")
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    db.execute(
        "INSERT INTO wechat_bind (tenant_id, openid, unionid, user_id, username, nickname, bound_at) "
        "VALUES ('default', 'mp:j20openid123456', 'unionj20xyz98765', ?, '13900000102', '小苍', ?)",
        (uid, now_iso),
    )
    db.execute(
        "INSERT INTO user_device (device_id, user_id, device_key_hash, client_type, device_type, "
        "os_name, first_seen_at, last_seen_at, status, consent_version, created_at, updated_at) "
        "VALUES ('dev-j20', ?, 'hash-secret-j20', 'miniapp', 'mobile', 'iOS', ?, ?, 'active', 'v1', ?, ?)",
        (uid, now_iso, now_iso, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO auth_session (id, tenant_id, username, user_agent, created_at, last_seen_at, "
        "expires_at, user_id, client_type, device_info) "
        "VALUES ('sess-login-j20', 'default', '13900000102', 'UA', ?, ?, ?, ?, 'miniapp', 'iPhone · iOS')",
        (now_iso, now_iso, (now + timedelta(days=1)).isoformat(), uid),
    )
    db.execute(
        "INSERT INTO user_daily_stat (stat_date, user_id, client_type, active_seconds, session_count, "
        "message_count, run_count, credits_consumed, recharge_cents, refund_cents, updated_at) "
        "VALUES ('2026-12-29', ?, 'miniapp', 300, 2, 4, 1, 0, 0, 0, ?)", (uid, now_iso),
    )
    db.execute(
        "INSERT INTO session (id, employee_id, channel, chat_id, user_id, created_at, updated_at, "
        "tenant_id, owner_user_id) VALUES ('sess-secret-j20', 'emp-1', 'web', 'chat-2', ?, ?, ?, 'default', ?)",
        (uid, now_iso, now_iso, uid),
    )
    db.execute(
        "INSERT INTO session_message (id, session_id, role, content, created_at, tenant_id) "
        "VALUES ('msg-secret-j20', 'sess-secret-j20', 'user', '私人会话正文-用户详情不可见', ?, 'default')",
        (now_iso,),
    )

    # 具备 ops.user.read / ops.user.manage 但无 pii.read / billing.read
    _ops_login(client, "opsusermgr")
    lst = client.get("/api/ops/users", params={"q": "13900000102"})
    assert lst.status_code == 200, lst.text
    item = lst.json()["items"][0]
    assert item["user_id"] == uid
    assert item["phone_masked"] == "139****0102" and item["phone_full"] is None
    assert item["wechat_bound"] is True
    assert item["open_id_masked"] and item["union_id_masked"] and item["wechat_nickname"] == "小苍"
    assert item["credit"]["available"] is False
    assert "13900000102" not in lst.text
    assert "微信号" not in lst.text and "hash-secret-j20" not in lst.text
    assert "私人会话正文" not in lst.text

    detail = client.get(f"/api/ops/users/{uid}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["phone_full"] is None
    assert body["privacy_consents"] is None  # 无 ops.privacy.read
    assert body["credit_summary"]["available"] is False  # 无 billing.read
    assert body["usage"]["active_seconds"] == 300
    assert "hash-secret-j20" not in detail.text and "私人会话正文" not in detail.text
    assert "impact" in body

    devices = client.get(f"/api/ops/users/{uid}/devices").json()
    assert devices["device_key_hash_exposed"] is False
    assert devices["items"][0]["device_id"] == "dev-j20"
    login_records = client.get(f"/api/ops/users/{uid}/login-records")
    assert login_records.status_code == 200 and "13900000102" not in login_records.text

    # 无完整手机号权限不写 pii 审计
    assert not db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.user.pii.view'")

    # 超管具备 ops.user.pii.read：列表按条件查询返回完整手机号并写审计
    _ops_login(client, "opsadmin")
    full = client.get("/api/ops/users", params={"q": "13900000102"}).json()["items"][0]
    assert full["phone_full"] == "13900000102"
    full_detail = client.get(f"/api/ops/users/{uid}").json()
    assert full_detail["phone_full"] == "13900000102"
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.user.pii.view'")

    # 不提供改绑手机/解绑第三方/重置密码/合并账号入口
    for path in ("reset-password", "unbind-wechat", "change-phone", "merge"):
        resp = client.post(f"/api/ops/users/{uid}/{path}", headers=_write(client, f"j20-forbid-{path}", "不应存在"))
        assert resp.status_code in (404, 405), f"{path} 不应存在入口: {resp.status_code} {resp.text}"


def test_j20_consumer_erase_only_consumer_data_and_core_unchanged(db):
    client = _client()
    _ops_login(client, "opsadmin")
    uid = _seed_user(db, "user-j20-3", "13900000103")
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    # 消费端数据
    db.execute(
        "INSERT INTO project (id, name, description, employee_id, owner_id, workspace_dir, status, "
        "created_at, updated_at, tenant_id, owner_user_id, project_kind) "
        "VALUES ('proj-j20', '我的项目', '', 'emp-1', ?, 'proj-j20', 'active', ?, ?, 'default', ?, 'standard')",
        (uid, now_iso, now_iso, uid),
    )
    db.execute(
        "INSERT INTO session (id, employee_id, channel, chat_id, user_id, project_id, created_at, "
        "updated_at, tenant_id, owner_user_id) VALUES ('sess-j20-erase', 'emp-1', 'web', 'chat-e', ?, "
        "'proj-j20', ?, ?, 'default', ?)", (uid, now_iso, now_iso, uid),
    )
    db.execute(
        "INSERT INTO session_message (id, session_id, role, content, created_at, tenant_id) "
        "VALUES ('msg-j20-erase', 'sess-j20-erase', 'user', '待清理消息', ?, 'default')", (now_iso,),
    )
    db.execute(
        "INSERT INTO recycle_entry (id, tenant_id, owner_user_id, entry_type, ref_id, project_id, "
        "title, meta, deleted_at, purge_at) VALUES ('rc-j20', 'default', ?, 'session', "
        "'sess-j20-erase', 'proj-j20', '待清理会话', '{}', ?, ?)",
        (uid, now_iso, (now + timedelta(days=7)).isoformat()),
    )
    db.execute(
        "INSERT INTO consumer_profile (tenant_id, user_id, grade, created_at, updated_at) "
        "VALUES ('default', ?, '初二', ?, ?)", (uid, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO user_device (device_id, user_id, device_key_hash, client_type, device_type, "
        "os_name, first_seen_at, last_seen_at, status, consent_version, created_at, updated_at) "
        "VALUES ('dev-j20-erase', ?, 'hash-j20-erase', 'web', 'desktop', 'Windows', ?, ?, "
        "'active', 'v1', ?, ?)", (uid, now_iso, now_iso, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO notification (notification_id, user_id, type, title, body, created_at, updated_at) "
        "VALUES ('ntf-j20-sys', ?, 'system', '普通通知', '', ?, ?)", (uid, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO notification (notification_id, user_id, type, title, body, created_at, updated_at) "
        "VALUES ('ntf-j20-bill', ?, 'recharge_succeeded', '充值成功', '', ?, ?)", (uid, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO notification_delivery (delivery_id, batch_id, notification_id, user_id, status, "
        "attempts, last_error, created_at, updated_at) VALUES ('dlv-j20', 'b-j20', 'ntf-j20-sys', ?, "
        "'sent', 1, '', ?, ?)", (uid, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO notification_read_state (read_id, user_id, item_type, item_id, client_type, "
        "read_at, created_at) VALUES ('rd-j20', ?, 'notification', 'ntf-j20-sys', 'web', ?, ?)",
        (uid, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO notification_preference (preference_id, user_id, type, enabled, updated_at) "
        "VALUES ('pref-j20', ?, 'system', 1, ?)", (uid, now_iso),
    )
    db.execute(
        "INSERT INTO user_activity_event (event_id, user_id, session_id, client_type, event_type, "
        "active_seconds, occurred_at, idempotency_key, source, created_at) "
        "VALUES ('ev-j20-erase', ?, 'sess-j20-erase', 'web', 'app_active', 10, ?, 'j20-erase-ev', 'client', ?)",
        (uid, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO privacy_consent_record (consent_id, user_id, doc_type, doc_version, client_type, "
        "accepted_at, created_at) VALUES ('consent-j20', ?, 'privacy_policy', 'v1', 'web', ?, ?)",
        (uid, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO auth_session (id, tenant_id, username, user_agent, created_at, last_seen_at, "
        "expires_at, user_id, client_type) VALUES ('sess-login-j20-erase', 'default', '13900000103', "
        "'UA', ?, ?, ?, ?, 'web')", (now_iso, now_iso, (now + timedelta(days=1)).isoformat(), uid),
    )

    # Core / 审计 / 财务基线
    _seed_core(db, "core-j20-erase")
    db.execute(
        "INSERT INTO ops_audit_log (audit_id, account_id, action, target_type, target_id, created_at) "
        "VALUES ('audit-j20-keep', 'ops', 'ops.test.keep', 'consumer_user', ?, ?)", (uid, now_iso),
    )
    db.execute(
        "INSERT INTO billing_account (account_id, user_id, status, created_at, updated_at) "
        "VALUES ('ba-j20', ?, 'active', ?, ?)", (uid, now_iso, now_iso),
    )
    db.execute(
        "INSERT INTO credit_wallet (wallet_id, account_id, user_id, available_micro, frozen_micro, "
        "status, updated_at) VALUES ('wal-j20', 'ba-j20', ?, 5000, 0, 'active', ?)", (uid, now_iso),
    )
    db.execute(
        "INSERT INTO credit_transaction (tx_id, wallet_id, account_id, user_id, type, amount_micro, "
        "available_delta_micro, frozen_delta_micro, balance_after_micro, frozen_after_micro, "
        "idempotency_key, created_at) VALUES ('tx-j20', 'wal-j20', 'ba-j20', ?, 'GRANT', 5000, 5000, 0, "
        "5000, 0, 'idem-tx-j20', ?)", (uid, now_iso),
    )
    db.execute(
        "INSERT INTO user_daily_stat (stat_date, user_id, client_type, active_seconds, session_count, "
        "message_count, run_count, credits_consumed, recharge_cents, refund_cents, updated_at) "
        "VALUES ('2026-12-29', ?, 'web', 60, 1, 1, 0, 0, 0, 0, ?)", (uid, now_iso),
    )
    core_before = _core_snapshot(db)

    # 影响预览
    impact = client.get(f"/api/ops/users/{uid}/impact").json()
    assert impact["core_untouched"] is True and impact["audit_finance_untouched"] is True
    assert impact["consumer_data"]["sessions"] == 1
    assert impact["consumer_data"]["projects"] == 1
    assert impact["consumer_data"]["devices"] == 1
    assert impact["consumer_data"]["notifications"] == 2
    assert impact["consumer_data"]["activity_events"] == 1
    assert impact["consumer_data"]["active_sessions"] == 1

    # 写操作：缺 reauth 拒绝；带齐后创建 cleanup_job:consumer_erase
    denied = client.post(f"/api/ops/users/{uid}/erase-consumer-data",
                         headers={"X-Ops-Reason": quote("清理"), "Idempotency-Key": "j20-erase-no-reauth"})
    assert denied.status_code == 403 and denied.json().get("code") == "ops_reauth_required"
    erase = client.post(f"/api/ops/users/{uid}/erase-consumer-data",
                        headers=_write(client, "j20-erase-1", "用户申请清理消费端数据"))
    assert erase.status_code == 200, erase.text
    erase_body = erase.json()
    job_id = erase_body["cleanup_job_id"]
    assert job_id and erase_body["core_untouched"] is True
    assert erase_body["impact"]["consumer_data"]["sessions"] == 1

    # 幂等重放：同 Idempotency-Key 不再创建任务
    replay = client.post(f"/api/ops/users/{uid}/erase-consumer-data",
                         headers={"X-Ops-Reason": quote("用户申请清理消费端数据"), "Idempotency-Key": "j20-erase-1"})
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    assert replay.json()["cleanup_job_id"] == job_id
    assert len(db.query("SELECT id FROM cleanup_job WHERE job_type = 'consumer_erase' AND biz_key = ?",
                        (f"user:{uid}",))) == 1

    # 清理任务执行与追踪
    processed = run_due_cleanup_jobs("default", db=db)
    assert job_id in processed
    job = client.get(f"/api/ops/cleanup-jobs/{job_id}").json()
    assert job["status"] == "succeeded", job
    assert len(job["steps"]) == 3 and all(s["status"] == "succeeded" for s in job["steps"])

    # 消费端数据已清理
    assert db.query("SELECT COUNT(*) FROM project WHERE id = 'proj-j20'")[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM session WHERE id = 'sess-j20-erase'")[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM session_message WHERE id = 'msg-j20-erase'")[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM recycle_entry WHERE id = 'rc-j20'")[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM consumer_profile WHERE user_id = ?", (uid,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM user_device WHERE user_id = ?", (uid,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM notification_preference WHERE user_id = ?", (uid,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM notification_read_state WHERE user_id = ?", (uid,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM notification_delivery WHERE user_id = ?", (uid,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM notification WHERE notification_id = 'ntf-j20-sys'")[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM user_activity_event WHERE user_id = ?", (uid,))[0][0] == 0
    # 账单类通知保留（财务保留边界）
    assert db.query("SELECT COUNT(*) FROM notification WHERE notification_id = 'ntf-j20-bill'")[0][0] == 1

    # Core / 审计 / 财务 / 账号主体 / 协议记录 / 聚合保留
    assert _core_snapshot(db) == core_before
    assert db.query("SELECT COUNT(*) FROM ops_audit_log WHERE audit_id = 'audit-j20-keep'")[0][0] == 1
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.user.erase_consumer_data' AND target_id = ?", (uid,))
    assert db.query("SELECT available_micro FROM credit_wallet WHERE wallet_id = 'wal-j20'")[0][0] == 5000
    assert db.query("SELECT COUNT(*) FROM credit_transaction WHERE tx_id = 'tx-j20'")[0][0] == 1
    assert db.query("SELECT status FROM billing_account WHERE account_id = 'ba-j20'")[0][0] == "active"
    assert db.query("SELECT COUNT(*) FROM privacy_consent_record WHERE consent_id = 'consent-j20'")[0][0] == 1
    assert db.query("SELECT status, deleted_at FROM auth_user WHERE user_id = ?", (uid,))[0][0] == "active"
    assert db.query("SELECT COUNT(*) FROM user_daily_stat WHERE user_id = ?", (uid,))[0][0] == 1


def test_j20_sensitive_actions_permissions_cooling_and_idempotency(db):
    client = _client()
    uid = _seed_user(db, "user-j20-4", "13900000104")
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    db.execute(
        "INSERT INTO auth_session (id, tenant_id, username, user_agent, created_at, last_seen_at, "
        "expires_at, user_id, client_type) VALUES ('sess-act-j20', 'default', '13900000104', 'UA', "
        "?, ?, ?, ?, 'web')", (now_iso, now_iso, (now + timedelta(days=1)).isoformat(), uid),
    )
    _seed_core(db, "core-j20-act")
    core_snapshot = _core_snapshot(db)

    # opsusermgr 有 ops.user.manage 但无 ops.user.erase：清理被拒
    _ops_login(client, "opsusermgr")
    no_erase = client.post(f"/api/ops/users/{uid}/erase-consumer-data",
                           headers=_write(client, "j20-noerase-1", "无清理权限"))
    assert no_erase.status_code == 403

    # 写操作保护：缺原因/缺幂等键/缺 reauth 均拒绝
    assert client.post(f"/api/ops/users/{uid}/disable").status_code == 400
    assert client.post(f"/api/ops/users/{uid}/disable",
                       headers={"X-Ops-Reason": quote("封禁")}).status_code == 400
    no_reauth = client.post(f"/api/ops/users/{uid}/disable",
                            headers={"X-Ops-Reason": quote("封禁"), "Idempotency-Key": "j20-dis-no-reauth"})
    assert no_reauth.status_code == 403 and no_reauth.json().get("code") == "ops_reauth_required"

    # 封禁：影响摘要 + 吊销会话 + 审计；幂等重放
    disabled = client.post(f"/api/ops/users/{uid}/disable", headers=_write(client, "j20-dis-1", "违规封禁"))
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["status"] == "disabled" and disabled.json()["sessions_revoked"] == 1
    assert "impact" in disabled.json()
    assert db.query("SELECT status FROM auth_user WHERE user_id = ?", (uid,))[0][0] == "disabled"
    assert db.query("SELECT revoked_at FROM auth_session WHERE id = 'sess-act-j20'")[0][0] is not None
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.user.disable' AND target_id = ?", (uid,))
    audit_rows_before = db.query("SELECT COUNT(*) FROM ops_audit_log WHERE action = 'ops.user.disable'")[0][0]
    replay = client.post(f"/api/ops/users/{uid}/disable",
                         headers={"X-Ops-Reason": quote("违规封禁"), "Idempotency-Key": "j20-dis-1"})
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    assert db.query("SELECT COUNT(*) FROM ops_audit_log WHERE action = 'ops.user.disable'")[0][0] == audit_rows_before

    # 解封 + 强制下线
    enabled = client.post(f"/api/ops/users/{uid}/enable", headers=_write(client, "j20-en-1", "申诉通过"))
    assert enabled.status_code == 200
    assert db.query("SELECT status FROM auth_user WHERE user_id = ?", (uid,))[0][0] == "active"
    forced = client.post(f"/api/ops/users/{uid}/force-logout", headers=_write(client, "j20-fl-1", "安全下线"))
    assert forced.status_code == 200 and "impact" in forced.json()
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.user.force_logout' AND target_id = ?", (uid,))

    # 注销处理：未申请 400；冷静期内 409；运营状态操作不覆盖注销字段
    no_req = client.post(f"/api/ops/users/{uid}/deletion/process", headers=_write(client, "j20-del-0", "查看注销"))
    assert no_req.status_code == 400 and no_req.json().get("code") == "no_deletion_request"
    requested = now_iso
    effective = (now + timedelta(days=30)).isoformat()
    db.execute("UPDATE auth_user SET deletion_requested_at = ?, deletion_effective_at = ? WHERE user_id = ?",
               (requested, effective, uid))
    # 封禁不得清除/覆盖注销冷静期字段
    assert client.post(f"/api/ops/users/{uid}/disable", headers=_write(client, "j20-dis-2", "冷静期封禁")).status_code == 200
    row = db.query("SELECT status, deletion_requested_at, deletion_effective_at FROM auth_user WHERE user_id = ?", (uid,))[0]
    assert row[0] == "disabled" and str(row[1]) and str(row[2])
    assert client.post(f"/api/ops/users/{uid}/enable", headers=_write(client, "j20-en-2", "恢复")).status_code == 200
    cooling = client.post(f"/api/ops/users/{uid}/deletion/process", headers=_write(client, "j20-del-1", "协助处理"))
    assert cooling.status_code == 409 and cooling.json().get("code") == "deletion_cooling_off"

    # 冷静期期满后受控完成：Core 不变、财务保留、账号停用匿名化并写审计
    db.execute("UPDATE auth_user SET deletion_effective_at = ? WHERE user_id = ?",
               ((now - timedelta(days=1)).isoformat(), uid))
    done = client.post(f"/api/ops/users/{uid}/deletion/process", headers=_write(client, "j20-del-2", "期满完成注销"))
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "deleted"
    assert db.query("SELECT status, deleted_at FROM auth_user WHERE user_id = ?", (uid,))[0][0] == "disabled"
    assert db.query("SELECT deleted_at FROM auth_user WHERE user_id = ?", (uid,))[0][0] is not None
    assert _core_snapshot(db) == core_snapshot
    assert db.query("SELECT 1 FROM ops_audit_log WHERE action = 'ops.user.deletion_process' AND target_id = ?", (uid,))
