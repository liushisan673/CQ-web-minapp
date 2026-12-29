"""W3 批 1 专项测试：B7-2 任务治理 + B4 通知公告 + B3-2 端配置/智能体治理（migration 076）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import background_jobs as jobs
from cangqing_product.notifications import create_notification_router
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account, create_ops_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w3.db")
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
    app.include_router(create_ops_center_router())
    app.include_router(create_notification_router())
    return TestClient(app)


def _user_headers(user: str = "13900000101") -> dict[str, str]:
    return {"x-cq-user": user, "x-cq-role": "member", "x-cq-tenant-id": "default"}


def _seed_user(db, phone: str = "13900000101", *, grade: str = "") -> str:
    now = datetime.now(timezone.utc).isoformat()
    user_id = f"u-{phone}"
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
        "VALUES (?,?,?, 'member', 'active', ?,?,?,?, '', ?, '', 'phone')",
        ("default", phone, "x", now, now, user_id, "测试用户", phone),
    )
    if grade:
        db.execute(
            "INSERT INTO consumer_profile (tenant_id, user_id, grade, created_at, updated_at) "
            "VALUES ('default', ?, ?, ?, ?)",
            (user_id, grade, now, now),
        )
    return user_id


def _ops_login(client: TestClient) -> None:
    resp = client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": "OpsPass123"})
    assert resp.status_code == 200, resp.text
    assert OPS_SESSION_COOKIE in resp.headers.get("set-cookie", "")


def _write(client: TestClient, reason: str = "W3 测试操作") -> dict[str, str]:
    resp = client.post("/api/ops/auth/reauth", json={"password": "OpsPass123"})
    assert resp.status_code == 200, resp.text
    return {"X-Ops-Reauth": resp.json()["token"], "X-Ops-Reason": quote(reason)}


def _now_iso(offset_seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def test_migration_076_and_background_job_governance(db):
    assert db.schema_current() is True
    assert "076" in db.applied_versions()
    for name in (
        "background_job", "background_job_event", "ops_end_config",
        "ops_end_config_version", "ops_agent_profile", "ops_announcement",
        "notification_batch", "notification", "notification_delivery",
        "notification_read_state", "notification_preference",
    ):
        assert name in db.table_names()

    # 幂等入队
    first = jobs.enqueue_job("default", "notification_cleanup", "demo:1", {"tenant": "default"}, db=db)
    second = jobs.enqueue_job("default", "notification_cleanup", "demo:1", {"tenant": "default"}, db=db)
    assert first["job_id"] == second["job_id"]
    assert first["status"] == "pending"

    # 领取 + 租约 + 失败退避重试 + 死信
    claimed = jobs.claim_due_jobs("default", db=db, limit=1)
    assert len(claimed) == 1 and claimed[0]["status"] == "running"
    assert claimed[0]["lease_expires_at"]
    state = jobs.finish_job(db, claimed[0], error="temporary failure", worker="test-worker")
    assert state == "pending"
    assert db.query("SELECT status FROM background_job WHERE job_id = ?", (first["job_id"],))[0][0] == "pending"

    # 模拟多次失败至死信（重置退避 run_at 以模拟时间推进）
    for _ in range(10):
        db.execute("UPDATE background_job SET run_at = ? WHERE job_id = ?", (_now_iso(-1), first["job_id"]))
        claimed = jobs.claim_due_jobs("default", db=db, limit=1)
        if not claimed:
            break
        state = jobs.finish_job(db, claimed[0], error="persistent failure", worker="test-worker")
        if state == "dead_letter":
            break
    assert jobs.get_job(db, "default", first["job_id"])["status"] == "dead_letter"
    assert jobs.get_job(db, "default", first["job_id"])["dead_letter_reason"]
    assert len(jobs.job_events(db, first["job_id"], "default")) >= 4

    # 死信人工重放
    replayed = jobs.replay_dead_letter_job(db, "default", first["job_id"])
    assert replayed["status"] == "pending" and replayed["attempts"] == 0

    # 租约过期恢复扫描
    job = jobs.enqueue_job("default", "announcement_expire", "lease:1", db=db)
    db.execute(
        "UPDATE background_job SET status = 'running', lease_owner = 'dead-worker', "
        "lease_expires_at = ?, attempts = 1 WHERE job_id = ?",
        (_now_iso(-60), job["job_id"]),
    )
    result = jobs.recover_stale_jobs("default", db=db)
    assert result["recovered"] == 1
    assert jobs.get_job(db, "default", job["job_id"])["status"] == "pending"


def test_announcement_lifecycle_content_lock_copy_and_read_state(db):
    _seed_user(db, "13900000101")
    _seed_user(db, "13900000102")
    client = _client()
    _ops_login(client)

    created = client.post("/api/ops/announcements", json={
        "title": "系统升级公告", "body": "将于下周升级",
        "level": "notice", "clients": ["web", "miniapp"],
        "popup_enabled": True, "pinned": True,
    }, headers=_write(client))
    assert created.status_code == 201, created.text
    ann_id = created.json()["announcement_id"]

    # 草稿不可见
    assert client.get("/api/announcements?client=miniapp", headers=_user_headers()).json()["total"] == 0

    published = client.post(f"/api/ops/announcements/{ann_id}/publish", json={}, headers=_write(client))
    assert published.status_code == 200 and published.json()["status"] == "published"

    # 展示中禁改正文，仅可改 end_at
    blocked = client.patch(
        f"/api/ops/announcements/{ann_id}",
        json={"body": "篡改正文"}, headers=_write(client),
    )
    assert blocked.status_code == 409 and blocked.json()["code"] == "announcement_content_locked"
    end_ok = client.patch(
        f"/api/ops/announcements/{ann_id}",
        json={"end_at": _now_iso(86400)}, headers=_write(client),
    )
    assert end_ok.status_code == 200
    assert client.delete(f"/api/ops/announcements/{ann_id}", headers=_write(client)).status_code == 409

    # 消费端弹窗/列表/未读（跨端同一 user_id 共享已读）
    popup = client.get("/api/announcements/popup?client=miniapp", headers=_user_headers())
    assert popup.status_code == 200 and popup.json()["announcement_id"] == ann_id
    assert popup.json()["popup_enabled"] is True
    listed = client.get("/api/announcements?client=miniapp", headers=_user_headers())
    assert listed.json()["unread_count"] == 1
    assert client.get("/api/notifications/unread-count?client=miniapp", headers=_user_headers()).json() == {
        "notifications_unread": 0, "announcements_unread": 1, "total_unread": 1,
    }

    # 小程序已读 → Web 同步已读，弹窗不再弹
    read = client.post(f"/api/announcements/{ann_id}/read?client=miniapp", headers=_user_headers())
    assert read.status_code == 200 and read.json()["read_at"]
    again = client.post(f"/api/announcements/{ann_id}/read?client=web", headers=_user_headers())
    assert again.json()["read_at"] == read.json()["read_at"]
    assert client.get("/api/announcements/popup?client=miniapp", headers=_user_headers()).json() is None
    assert client.get("/api/notifications/unread-count?client=web", headers=_user_headers()).json()["total_unread"] == 0
    # 另一用户未读独立
    other = _user_headers("13900000102")
    assert client.get("/api/notifications/unread-count?client=web", headers=other).json()["total_unread"] == 1

    # 复制新草稿 → 新 ID 重新未读
    copied = client.post(f"/api/ops/announcements/{ann_id}/copy", headers=_write(client))
    assert copied.status_code == 201
    assert copied.json()["announcement_id"] != ann_id
    assert copied.json()["status"] == "draft"
    assert copied.json()["copied_from_announcement_id"] == ann_id

    # 下线/过期不计未读、已读保留
    assert client.post(f"/api/ops/announcements/{ann_id}/offline", headers=_write(client)).status_code == 200
    assert client.get(f"/api/announcements/{ann_id}", headers=other).status_code == 404
    assert db.query(
        "SELECT COUNT(1) FROM notification_read_state WHERE item_type = 'announcement' AND item_id = ?",
        (ann_id,),
    )[0][0] == 1
    assert client.post(f"/api/ops/announcements/{ann_id}/archive", headers=_write(client)).status_code == 200


def test_notification_batch_delivery_dedupe_preferences_and_ttl(db):
    _seed_user(db, "13900000101")
    _seed_user(db, "13900000102")
    client = _client()
    _ops_login(client)

    # 无原因/无 reauth 的写操作被拒
    denied = client.post("/api/ops/notifications", json={"title": "测试"})
    assert denied.status_code == 400
    denied_reauth = client.post("/api/ops/notifications", json={"title": "测试"},
                                headers={"X-Ops-Reason": quote("测试原因")})
    assert denied_reauth.status_code == 403 and denied_reauth.json()["code"] == "ops_reauth_required"

    resp = client.post("/api/ops/notifications", json={
        "title": "积分到账提醒", "body": "您的积分已到账",
        "type": "credit", "target_scope": "all", "dedupe_key": "credit-daily-1",
    }, headers={**_write(client), "Idempotency-Key": "idem-1"})
    assert resp.status_code == 201, resp.text
    batch_id = resp.json()["batch_id"]
    # 幂等键重复返回同批次
    dup = client.post("/api/ops/notifications", json={
        "title": "积分到账提醒", "type": "credit", "target_scope": "all", "dedupe_key": "credit-daily-1",
    }, headers={**_write(client), "Idempotency-Key": "idem-1"})
    assert dup.json()["batch_id"] == batch_id

    sent = client.post(f"/api/ops/notifications/{batch_id}/send", headers=_write(client))
    assert sent.status_code == 200, sent.text
    assert sent.json()["preview_target_count"] == 2
    assert sent.json()["delivered_count"] == 2
    assert sent.json()["target_resolved_at"]

    # 用户变化不改已固化目标
    deliveries = client.get(f"/api/ops/notifications/{batch_id}/deliveries").json()
    assert deliveries["summary"]["sent"] == 2
    note = client.get("/api/notifications?status=unread", headers=_user_headers()).json()
    assert note["total"] == 1
    note_id = note["items"][0]["notification_id"]
    assert note["items"][0]["expires_at"]
    # 已读幂等 + 跨端
    r1 = client.post(f"/api/notifications/{note_id}/read", headers=_user_headers()).json()["read_at"]
    r2 = client.post(f"/api/notifications/{note_id}/read", headers=_user_headers()).json()["read_at"]
    assert r1 == r2
    assert client.get("/api/notifications/unread-count", headers=_user_headers()).json()["total_unread"] == 0

    # 偏好仅影响非必达类型
    assert client.put("/api/notification-preferences", json={"type": "recharge_succeeded", "enabled": False},
                      headers=_user_headers()).status_code == 409
    assert client.put("/api/notification-preferences", json={"type": "credit", "enabled": False},
                      headers=_user_headers()).status_code == 200

    # 统一通知服务：必达类型忽略偏好关闭，dedupe_key 幂等
    from cangqing_product.notifications import emit_notification
    nid1, created1 = emit_notification("default", "u-13900000101", title="充值成功",
                                      type="recharge_succeeded", mandatory=True, dedupe_key="recharge:1", db=db)
    nid2, created2 = emit_notification("default", "u-13900000101", title="充值成功",
                                      type="recharge_succeeded", mandatory=True, dedupe_key="recharge:1", db=db)
    assert created1 is True and created2 is False and nid1 == nid2
    nid3, created3 = emit_notification("default", "u-13900000101", title="积分变动",
                                      type="credit", dedupe_key="credit:2", db=db)
    assert created3 is False and nid3 == ""

    # TTL 过期 → 不计未读；归档 ≠ 物理删除（模拟次日维护扫描）
    db.execute("UPDATE notification SET expires_at = ? WHERE notification_id = ?", (_now_iso(-86400 * 200), note_id))
    db.execute("UPDATE background_job SET status = 'pending', run_at = ? WHERE job_type = 'notification_archive'",
               (_now_iso(-1),))
    from cangqing_product.notifications import process_due_jobs
    process_due_jobs("default", db=db)
    assert db.query("SELECT status FROM notification WHERE notification_id = ?", (note_id,))[0][0] == "archived"
    assert client.get("/api/notifications/unread-count", headers=_user_headers()).json()["total_unread"] == 1  # 充值必达未读


def test_ops_end_config_versioning_and_agent_governance(db):
    client = _client()
    _ops_login(client)

    # 未发布端配置返回默认空结构，不含智能体推荐
    home = client.get("/api/storefront/home?client=miniapp")
    assert home.status_code == 200 and home.json()["published"] is False
    assert "recommended_agents" not in home.json()

    saved = client.put("/api/ops/end-config/miniapp/draft", json={
        "draft_version": 0,
        "snapshot": {"maintenance_mode": False, "welcome_message": "欢迎使用",
                     "recommended_agents": ["secret"], "home": {"recommended_agents": ["x"]}},
        "change_summary": "初始化欢迎语",
    }, headers=_write(client))
    assert saved.status_code == 200 and saved.json()["draft_version"] == 1
    assert "recommended_agents" not in saved.json()["draft"]

    # 版本冲突
    conflict = client.put("/api/ops/end-config/miniapp/draft", json={"draft_version": 0, "snapshot": {}},
                          headers=_write(client))
    assert conflict.status_code == 409

    pub = client.post("/api/ops/end-config/miniapp/publish", json={"draft_version": 1}, headers=_write(client))
    assert pub.status_code == 200 and pub.json()["version_no"] == 1
    home = client.get("/api/storefront/home?client=miniapp").json()
    assert home["published"] is True and home["welcome_message"] == "欢迎使用"
    assert "recommended_agents" not in home

    # 回滚生成新版本
    rb = client.post("/api/ops/end-config/miniapp/rollback",
                     json={"version_id": pub.json()["version_id"]}, headers=_write(client))
    assert rb.status_code == 200 and rb.json()["version_no"] == 2

    # B3-2 内部智能体 T-10 治理
    pub_agent = client.post("/api/ops/agents/employee-1/publish-version",
                            json={"listing_status": "listed"}, headers=_write(client))
    assert pub_agent.status_code == 200 and pub_agent.json()["safety_status"] == "normal"
    assert client.post("/api/ops/agents/employee-1/emergency-suspend",
                       json={"reason": "安全检查"}, headers=_write(client)).json()["safety_status"] == "emergency_suspended"
    assert client.post("/api/ops/agents/employee-1/publish-version",
                       json={"listing_status": "listed"}, headers=_write(client)).status_code == 409
    assert client.post("/api/ops/agents/employee-1/emergency-resume",
                       json={"reason": "解除"}, headers=_write(client)).json()["safety_status"] == "normal"

    # 发布/发送写审计
    audit = db.query("SELECT action FROM ops_audit_log ORDER BY created_at")
    actions = {str(r[0]) for r in audit}
    assert "ops.endconfig.publish" in actions
    assert "ops.agent.emergency_suspend" in actions


def test_j07_full_chain_announcements_popup_cross_end_and_ttl(db):
    """J-07 收口：运营端发布 → 两端接收全链路，三对象分离、弹窗规则、已读跨端、TTL/归档。"""
    from cangqing_product.notifications import (
        emit_notification,
        notification_archive_days,
        notification_ttl_days,
        process_due_jobs,
    )

    assert notification_ttl_days() == 90
    assert notification_archive_days() == 180

    _seed_user(db, "13900000101", grade="senior_1")
    _seed_user(db, "13900000102", grade="junior_1")
    client = _client()
    _ops_login(client)
    headers = _user_headers()

    def create_and_publish(title: str, *, popup: bool, clients: list[str],
                           pinned: bool = False, start_at: str | None = None) -> str:
        created = client.post("/api/ops/announcements", json={
            "title": title, "body": f"{title}正文", "level": "notice",
            "clients": clients, "popup_enabled": popup, "pinned": pinned,
        }, headers=_write(client))
        assert created.status_code == 201, created.text
        ann_id = created.json()["announcement_id"]
        pub = client.post(
            f"/api/ops/announcements/{ann_id}/publish",
            json={"start_at": start_at} if start_at else {},
            headers=_write(client),
        )
        assert pub.status_code == 200, pub.text
        return ann_id

    # 三条展示中弹窗公告（不同置顶权重）+ 一条仅 web + 一条排期未开始
    a1 = create_and_publish("弹窗公告一", popup=True, clients=["web", "miniapp"], pinned=True)
    a2 = create_and_publish("弹窗公告二", popup=True, clients=["web", "miniapp"])
    a3 = create_and_publish("弹窗公告三", popup=True, clients=["web", "miniapp"])
    create_and_publish("仅网页公告", popup=True, clients=["web"])
    create_and_publish("排期公告", popup=True, clients=["web", "miniapp"], start_at=_now_iso(86400))
    # 非弹窗公告（列表可见但不应弹）
    create_and_publish("普通公告", popup=False, clients=["web", "miniapp"])

    # 三对象分离：公告不复制为每人 notification
    assert db.query("SELECT COUNT(1) FROM ops_announcement")[0][0] == 6
    assert db.query("SELECT COUNT(1) FROM notification")[0][0] == 0
    assert db.query("SELECT COUNT(1) FROM notification_read_state")[0][0] == 0

    # 客户端过滤 + 排期 + 仅展示中 popup_enabled 未读
    mini_list = client.get("/api/announcements?client=miniapp", headers=headers).json()
    assert mini_list["total"] == 4  # a1/a2/a3/普通公告
    assert mini_list["unread_count"] == 4
    web_list = client.get("/api/announcements?client=web", headers=headers).json()
    assert web_list["total"] == 5  # 多一条仅网页公告
    assert {item["title"] for item in mini_list["items"]} == {"弹窗公告一", "弹窗公告二", "弹窗公告三", "普通公告"}

    # 一次只弹置顶最新一条；关闭即已读，下次进入可弹下一条未读弹窗公告
    popup1 = client.get("/api/announcements/popup?client=miniapp", headers=headers).json()
    assert popup1["announcement_id"] == a1 and popup1["popup_enabled"] is True
    r1 = client.post(f"/api/announcements/{a1}/read?client=miniapp", headers=headers).json()["read_at"]
    popup2 = client.get("/api/announcements/popup?client=miniapp", headers=headers).json()
    assert popup2["announcement_id"] in {a2, a3}
    assert client.post(f"/api/announcements/{popup2['announcement_id']}/read?client=miniapp",
                       headers=headers).status_code == 200
    popup3 = client.get("/api/announcements/popup?client=miniapp", headers=headers).json()
    assert popup3["announcement_id"] in {a2, a3} and popup3["announcement_id"] != popup2["announcement_id"]
    assert client.post(f"/api/announcements/{popup3['announcement_id']}/read?client=miniapp",
                       headers=headers).status_code == 200
    assert client.get("/api/announcements/popup?client=miniapp", headers=headers).json() is None

    # 已读跨端同步：Web 侧已读同 3 条、未读数一致；运营端不代改已读
    web_counts = client.get("/api/notifications/unread-count?client=web", headers=headers).json()
    assert web_counts["announcements_unread"] == 2  # 普通公告 + 仅网页公告未读
    assert web_counts["total_unread"] == 2
    assert client.get("/api/notifications/unread-count?client=miniapp", headers=headers).json()["announcements_unread"] == 1
    assert db.query(
        "SELECT COUNT(1) FROM notification_read_state WHERE item_type = 'announcement' "
        "AND item_id IN (?, ?, ?)", (a1, a2, a3),
    )[0][0] == 3
    assert client.post(f"/api/announcements/{a1}/read?client=web", headers=headers).json()["read_at"] == r1
    ops_read_paths = [getattr(r, "path", "") for r in client.app.routes
                      if getattr(r, "path", "").startswith("/api/ops/") and "/read" in getattr(r, "path", "")]
    assert not ops_read_paths  # 运营端无代改/代查消费端已读状态接口
    assert client.post("/api/announcements/read-all?client=web", headers=headers).json()["updated_count"] == 2
    assert client.get("/api/notifications/unread-count?client=web", headers=headers).json()["total_unread"] == 0
    assert client.get("/api/notifications/unread-count?client=miniapp",
                      headers=_user_headers("13900000102")).json()["total_unread"] == 4

    # 下线/过期不计未读，已读记录保留；TTL 90 天、归档 180 天（归档≠删除）
    assert client.post(f"/api/ops/announcements/{a3}/offline", headers=_write(client)).status_code == 200
    assert client.get("/api/announcements/popup?client=miniapp", headers=headers).json() is None
    nid, created = emit_notification(
        "default", "u-13900000101", title="充值成功", type="recharge_succeeded", mandatory=True, db=db,
    )
    assert created is True
    row = db.query("SELECT created_at, expires_at FROM notification WHERE notification_id = ?", (nid,))[0]
    created_dt = datetime.fromisoformat(str(row[0]))
    expires_dt = datetime.fromisoformat(str(row[1]))
    assert abs((expires_dt - created_dt).days - 90) <= 1
    # 过期不计未读
    db.execute("UPDATE notification SET expires_at = ? WHERE notification_id = ?", (_now_iso(-1), nid))
    assert client.get("/api/notifications/unread-count?client=web", headers=headers).json()["total_unread"] == 0
    # 归档≠物理删除（模拟 180 天维护任务）
    db.execute("UPDATE notification SET expires_at = ? WHERE notification_id = ?", (_now_iso(-86400 * 181), nid))
    db.execute("UPDATE background_job SET status = 'pending', run_at = ? WHERE job_type = 'notification_archive'",
               (_now_iso(-1),))
    process_due_jobs("default", db=db)
    assert db.query("SELECT status FROM notification WHERE notification_id = ?", (nid,))[0][0] == "archived"

