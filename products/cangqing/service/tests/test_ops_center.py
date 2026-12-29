"""运营端 O9 操作审计与账号/角色管理专项测试（复用 migration 070）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product.ops import (
    ALL_PERMISSION_CODES,
    OPS_SESSION_COOKIE,
    create_ops_account,
    create_ops_router,
)
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.runtime.services.auth import verify_password
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def ops_db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'ops_center.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    monkeypatch.setenv("CQ_OPS_REAUTH_TTL", "300")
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


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(create_ops_router())
    app.include_router(create_ops_center_router())
    return TestClient(app)


def _login(client: TestClient, username: str, password: str):
    return client.post(
        "/api/ops/auth/login", json={"username": username, "password": password}
    )


def _reauth_headers(client: TestClient, password: str = "OpsPass123", reason: str = "测试原因"):
    resp = client.post("/api/ops/auth/reauth", json={"password": password})
    assert resp.status_code == 200, resp.text
    return {
        "X-Ops-Reauth": resp.json()["token"],
        "X-Ops-Reason": quote(reason),
    }


def _now_iso(offset_seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def _seed_audit(db, **overrides) -> str:
    audit_id = overrides.get("audit_id", f"aud-{overrides.get('action', 'x')}-{overrides.get('target_id', '')}")
    values = {
        "audit_id": audit_id,
        "account_id": "acc-seed",
        "account_name": "seed_user",
        "action": "ops.account.update",
        "target_type": "ops_account",
        "target_id": "acc-1",
        "before_json": "",
        "after_json": "",
        "reason": "",
        "result": "success",
        "error_summary": "",
        "ip": "192.168.1.9",
        "user_agent": "pytest",
        "request_id": "req-1",
        "created_at": _now_iso(),
    }
    values.update(overrides)
    db.execute(
        "INSERT INTO ops_audit_log (audit_id, account_id, account_name, action, target_type, "
        "target_id, before_json, after_json, reason, result, error_summary, ip, user_agent, "
        "request_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            values["audit_id"], values["account_id"], values["account_name"], values["action"],
            values["target_type"], values["target_id"], values["before_json"],
            values["after_json"], values["reason"], values["result"], values["error_summary"],
            values["ip"], values["user_agent"], values["request_id"], values["created_at"],
        ),
    )
    return values["audit_id"]


def test_o9_requires_session_and_permissions(ops_db):
    client = _client()
    assert client.get("/api/ops/audit").status_code == 401
    assert client.get("/api/ops/accounts").status_code == 401
    assert client.get("/api/ops/roles").status_code == 401
    assert client.post("/api/ops/roles", json={"name": "x", "permissions": []}).status_code == 401

    now = _now_iso()
    ops_db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('agent_only', '仅智能体', '', ?, 0, ?, ?)",
        (json.dumps(["ops.agent.read"]), now, now),
    )
    create_ops_account(
        ops_db, username="agent1", password="AgentPass123",
        display_name="智能体运营", role_id="agent_only", must_change_password=False,
    )
    assert _login(client, "agent1", "AgentPass123").status_code == 200
    assert client.get("/api/ops/audit").status_code == 403
    assert client.get("/api/ops/accounts").status_code == 403
    assert client.get("/api/ops/roles").status_code == 403
    assert client.get("/api/ops/auth/login-attempts").status_code == 403

    assert _login(client, "opsadmin", "OpsPass123").status_code == 200
    status = client.get("/api/ops/system/status")
    assert status.status_code == 200
    assert status.json()["modules"]["audit"] is True
    assert status.json()["modules"]["ops_accounts"] is True


def test_audit_query_detail_diff_masking_export_and_readonly(ops_db):
    before = {
        "display_name": "旧名",
        "status": "active",
        "password": "old-pass-secret",
        "mobile": "13812345678",
    }
    after = {
        "display_name": "新名",
        "status": "active",
        "password": "new-pass-secret",
        "mobile": "13987654321",
        "api_key": "sk-secret-value",
    }
    audit_id = _seed_audit(
        ops_db,
        target_id="acc-1",
        before_json=json.dumps(before, ensure_ascii=False),
        after_json=json.dumps(after, ensure_ascii=False),
        reason="调整账号资料",
    )
    _seed_audit(
        ops_db,
        audit_id="aud-failed",
        action="ops.role.create",
        target_type="ops_role",
        target_id="role-1",
        result="failed",
        error_summary="name_exists",
        created_at=_now_iso(-60),
    )
    _seed_audit(
        ops_db,
        audit_id="aud-csv",
        action="ops.agent.create",
        target_type="ops_agent",
        target_id="+cmd",
        reason="=SUM(A1:A2)",
        created_at=_now_iso(-120),
    )

    client = _client()
    assert _login(client, "opsadmin", "OpsPass123").status_code == 200

    listed = client.get(
        "/api/ops/audit",
        params={"action": "ops.account.update", "page": 1, "page_size": 1},
    )
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["total"] == 1
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["action_label"] == "修改运营账号"
    assert item["ip"] == "192.168.*.*"
    assert "before_json" not in item and "after_json" not in item
    facets = body["facets"]
    assert any(entry["value"] == "ops.account.update" for entry in facets["actions"])

    detail = client.get(f"/api/ops/audit/{audit_id}")
    assert detail.status_code == 200, detail.text
    detail_text = json.dumps(detail.json(), ensure_ascii=False)
    for secret in ("old-pass-secret", "new-pass-secret", "sk-secret-value", "13812345678"):
        assert secret not in detail_text
    detail_item = detail.json()["item"]
    changes = {entry["field"]: entry for entry in detail_item["diff"]}
    assert changes["display_name"]["before"] == "旧名"
    assert changes["display_name"]["after"] == "新名"
    assert "status" not in changes
    assert changes["password"]["masked"] is True
    assert changes["password"]["before"] == "已配置"
    assert changes["password"]["after"] == "已更新"
    assert changes["api_key"]["masked"] is True
    assert changes["mobile"]["before"] == "138****5678"
    assert changes["mobile"]["after"] == "139****4321"
    assert detail_item["before"]["password"] == "已配置"
    assert detail_item["before"]["mobile"] == "138****5678"

    # 查看详情留审计
    view_rows = ops_db.query(
        "SELECT action FROM ops_audit_log WHERE target_id = ? AND action = 'ops.audit.view'",
        (audit_id,),
    )
    assert len(view_rows) == 1

    # 筛选：失败结果与关键词
    failed = client.get("/api/ops/audit", params={"result": "failed"})
    assert failed.status_code == 200
    assert [row["audit_id"] for row in failed.json()["items"]] == ["aud-failed"]
    keyword = client.get("/api/ops/audit", params={"keyword": "调整账号"})
    assert keyword.status_code == 200
    assert keyword.json()["total"] == 1
    bad_time = client.get("/api/ops/audit", params={"start": "not-a-time"})
    assert bad_time.status_code == 400

    # 导出：CSV 注入防护 + 脱敏 + 留审计
    exported = client.post(
        "/api/ops/audit/export", params={"action": "ops.agent.create"},
    )
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    csv_text = exported.content.decode("utf-8-sig")
    assert "'=SUM(A1:A2)" in csv_text
    assert "'+cmd" in csv_text
    export_rows = ops_db.query(
        "SELECT action FROM ops_audit_log WHERE action = 'ops.audit.export'"
    )
    assert len(export_rows) == 1

    # 只读：无改删接口（405），数据库触发器仍拒绝改删
    assert client.delete(f"/api/ops/audit/{audit_id}").status_code == 405
    assert client.patch(f"/api/ops/audit/{audit_id}", json={}).status_code == 405
    with pytest.raises(Exception):
        ops_db.execute("UPDATE ops_audit_log SET result = 'tampered'")
    with pytest.raises(Exception):
        ops_db.execute("DELETE FROM ops_audit_log")


def test_login_attempts_filters_and_pagination(ops_db):
    ops_db.execute(
        "INSERT INTO ops_login_attempt (attempt_id, username, ip, result, reason, created_at) "
        "VALUES (?,?,?,?,?,?)",
        ("att-1", "opsadmin", "10.1.2.3", "success", "ok", _now_iso(-30)),
    )
    ops_db.execute(
        "INSERT INTO ops_login_attempt (attempt_id, username, ip, result, reason, created_at) "
        "VALUES (?,?,?,?,?,?)",
        ("att-2", "opsadmin", "10.1.2.4", "failed", "invalid_credentials", _now_iso(-20)),
    )
    ops_db.execute(
        "INSERT INTO ops_login_attempt (attempt_id, username, ip, result, reason, created_at) "
        "VALUES (?,?,?,?,?,?)",
        ("att-3", "other", "10.1.2.5", "locked", "account_locked", _now_iso(-10)),
    )
    client = _client()
    assert _login(client, "opsadmin", "OpsPass123").status_code == 200

    page = client.get(
        "/api/ops/auth/login-attempts",
        params={"page": 1, "page_size": 1},
    )
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["page"] == 1
    assert body["page_size"] == 1
    assert body["total"] >= 4
    assert len(body["items"]) == 1
    assert "**" in body["items"][0]["ip"]

    filtered = client.get(
        "/api/ops/auth/login-attempts",
        params={"result": "failed", "username": "opsadmin"},
    )
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["attempt_id"] == "att-2"
    assert filtered.json()["items"][0]["ip"] == "10.1.*.*"
    assert client.get(
        "/api/ops/auth/login-attempts", params={"start": "bad"}
    ).status_code == 400


def test_accounts_lifecycle_reauth_last_super_and_audit(ops_db):
    admin = _client()
    assert _login(admin, "opsadmin", "OpsPass123").status_code == 200

    # 写操作要求 reauth（一次性令牌）
    no_reauth = admin.post(
        "/api/ops/accounts",
        json={"username": "ops2", "display_name": "副管理员", "role_id": "super_admin"},
    )
    assert no_reauth.status_code == 403
    assert no_reauth.json()["code"] == "ops_reauth_required"

    headers = _reauth_headers(admin, reason="创建副管理员")
    created = admin.post(
        "/api/ops/accounts",
        json={"username": "ops2", "display_name": "副管理员", "role_id": "super_admin"},
        headers=headers,
    )
    assert created.status_code == 200, created.text
    payload = created.json()
    temp_password = payload["temporary_password"]
    assert payload["temporary_password_issued"] is True
    account = payload["account"]
    assert account["must_change_password"] is True
    assert "password_hash" not in account
    assert account["last_login_ip"] == ""
    row = ops_db.query(
        "SELECT account_id, password_hash, must_change_password FROM ops_account WHERE username = 'ops2'"
    )[0]
    ops2_id = str(row[0])
    assert temp_password not in str(row[1])
    assert verify_password(temp_password, str(row[1]))
    assert int(row[2]) == 1
    # 临时密码不写入审计
    audit_rows = ops_db.query(
        "SELECT before_json, after_json, reason FROM ops_audit_log WHERE action = 'ops.account.create'"
    )
    assert audit_rows
    audit_dump = json.dumps(audit_rows, ensure_ascii=False)
    assert temp_password not in audit_dump
    assert "temporary_password_issued" in audit_dump

    # 同一 reauth 令牌不可复用
    reused = admin.post(
        "/api/ops/accounts",
        json={"username": "ops9", "display_name": "x", "role_id": "super_admin"},
        headers=headers,
    )
    assert reused.status_code == 403
    assert reused.json()["code"] == "ops_reauth_required"

    # 首登强制改密：改密前仅允许 me/password/logout/reauth
    ops2 = _client()
    login2 = _login(ops2, "ops2", temp_password)
    assert login2.status_code == 200, login2.text
    assert login2.json()["must_change_password"] is True
    blocked = ops2.get("/api/ops/audit")
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "password_change_required"
    changed = ops2.post(
        "/api/ops/auth/password",
        json={"current_password": temp_password, "new_password": "Ops2Pass456"},
    )
    assert changed.status_code == 200, changed.text
    assert ops2.get("/api/ops/audit").status_code == 200

    # 列表与筛选
    listed = admin.get("/api/ops/accounts")
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    assert "password_hash" not in json.dumps(listed.json(), ensure_ascii=False)
    filtered = admin.get("/api/ops/accounts", params={"username": "ops2"})
    assert filtered.json()["total"] == 1

    # 编辑显示名/角色 & 审计字段级 diff
    updated = admin.patch(
        f"/api/ops/accounts/{ops2_id}",
        json={"display_name": "副管理员二号"},
        headers=_reauth_headers(admin),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["account"]["display_name"] == "副管理员二号"
    update_audit = ops_db.query(
        "SELECT after_json FROM ops_audit_log WHERE action = 'ops.account.update' ORDER BY created_at DESC LIMIT 1"
    )[0]
    assert "副管理员二号" in str(update_audit[0])

    # 当前账号自我保护
    admin_id = admin.get("/api/ops/auth/me").json()["user"]["account_id"]
    assert admin.post(
        f"/api/ops/accounts/{admin_id}/reset-password", headers=_reauth_headers(admin),
    ).status_code == 400
    assert admin.post(
        f"/api/ops/accounts/{admin_id}/disable", headers=_reauth_headers(admin),
    ).status_code == 400
    assert admin.delete(
        f"/api/ops/accounts/{admin_id}/sessions", headers=_reauth_headers(admin),
    ).status_code == 400
    assert admin.patch(
        f"/api/ops/accounts/{admin_id}",
        json={"role_id": "super_admin"},
        headers=_reauth_headers(admin),
    ).status_code == 200  # 相同角色视为无变更
    not_super = admin.post(
        "/api/ops/roles",
        json={"name": "无权限组", "permissions": ["ops.agent.read"]},
        headers=_reauth_headers(admin),
    )
    assert not_super.status_code == 200, not_super.text
    viewer_role_id = not_super.json()["role"]["role_id"]
    self_role = admin.patch(
        f"/api/ops/accounts/{admin_id}",
        json={"role_id": viewer_role_id},
        headers=_reauth_headers(admin),
    )
    assert self_role.status_code == 400

    # 非超管账号管理角色：最后超管保护
    manager_role = admin.post(
        "/api/ops/roles",
        json={
            "name": "账号管理员",
            "permissions": ["ops.account.manage", "ops.role.manage"],
        },
        headers=_reauth_headers(admin),
    )
    assert manager_role.status_code == 200, manager_role.text
    manager_role_id = manager_role.json()["role"]["role_id"]
    manager_created = admin.post(
        "/api/ops/accounts",
        json={"username": "manager1", "display_name": "账号管理员", "role_id": manager_role_id},
        headers=_reauth_headers(admin),
    )
    assert manager_created.status_code == 200, manager_created.text
    manager_id = manager_created.json()["account"]["account_id"]
    ops_db.execute("UPDATE ops_account SET must_change_password = 0 WHERE account_id = ?", (manager_id,))
    manager = _client()
    assert _login(manager, "manager1", manager_created.json()["temporary_password"]).status_code == 200
    assert manager.get("/api/ops/accounts").status_code == 200

    # 先停用 ops2，使 opsadmin 成为唯一活跃超管
    pre_disable = admin.post(
        f"/api/ops/accounts/{ops2_id}/disable", headers=_reauth_headers(admin),
    )
    assert pre_disable.status_code == 200, pre_disable.text

    # 降级/停用最后一个超管均被拒绝
    demote = manager.patch(
        f"/api/ops/accounts/{admin_id}",
        json={"role_id": viewer_role_id},
        headers=_reauth_headers(manager, password=manager_created.json()["temporary_password"]),
    )
    assert demote.status_code == 409
    assert demote.json()["code"] == "last_super_admin"
    disable_super = manager.post(
        f"/api/ops/accounts/{admin_id}/disable",
        headers=_reauth_headers(manager, password=manager_created.json()["temporary_password"]),
    )
    assert disable_super.status_code == 409
    assert disable_super.json()["code"] == "last_super_admin"
    # 无角色权限时修改角色被拒
    ops_db.execute(
        "UPDATE ops_role SET permissions_json = ? WHERE role_id = ?",
        (json.dumps(["ops.account.manage"]), manager_role_id),
    )
    role_denied = manager.patch(
        f"/api/ops/accounts/{ops2_id}",
        json={"role_id": manager_role_id},
        headers=_reauth_headers(manager, password=manager_created.json()["temporary_password"]),
    )
    assert role_denied.status_code == 403
    ops_db.execute(
        "UPDATE ops_role SET permissions_json = ? WHERE role_id = ?",
        (json.dumps(["ops.account.manage", "ops.role.manage"]), manager_role_id),
    )

    # 重新启用 ops2 并登录，验证停用会撤销会话并禁止登录
    pre_enable = admin.post(
        f"/api/ops/accounts/{ops2_id}/enable", headers=_reauth_headers(admin),
    )
    assert pre_enable.status_code == 200, pre_enable.text
    ops2 = _client()
    assert _login(ops2, "ops2", "Ops2Pass456").status_code == 200
    assert ops2.get("/api/ops/auth/me").json()["authenticated"] is True
    disabled = admin.post(
        f"/api/ops/accounts/{ops2_id}/disable", headers=_reauth_headers(admin),
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["account"]["status"] == "disabled"
    assert ops2.get("/api/ops/auth/me").json()["authenticated"] is False
    assert _login(_client(), "ops2", "Ops2Pass456").status_code == 403
    enabled = admin.post(
        f"/api/ops/accounts/{ops2_id}/enable", headers=_reauth_headers(admin),
    )
    assert enabled.status_code == 200
    ops2 = _client()
    assert _login(ops2, "ops2", "Ops2Pass456").status_code == 200

    # 强制下线
    forced = admin.delete(
        f"/api/ops/accounts/{ops2_id}/sessions", headers=_reauth_headers(admin),
    )
    assert forced.status_code == 200
    assert forced.json()["revoked"] >= 1
    assert ops2.get("/api/ops/auth/me").json()["authenticated"] is False

    # 解锁（失败次数/锁定时间清理）
    ops_db.execute(
        "UPDATE ops_account SET failed_attempts = 8, locked_until = ? WHERE account_id = ?",
        (_now_iso(600), ops2_id),
    )
    locked = admin.get("/api/ops/accounts", params={"username": "ops2"}).json()["items"][0]
    assert locked["locked"] is True
    unlocked = admin.post(
        f"/api/ops/accounts/{ops2_id}/unlock", headers=_reauth_headers(admin),
    )
    assert unlocked.status_code == 200
    assert unlocked.json()["account"]["locked"] is False
    assert unlocked.json()["account"]["failed_attempts"] == 0
    assert _login(_client(), "ops2", "Ops2Pass456").status_code == 200

    # 重置密码：一次性临时密码 + 吊销会话 + 首登强制改密
    reset = admin.post(
        f"/api/ops/accounts/{ops2_id}/reset-password", headers=_reauth_headers(admin),
    )
    assert reset.status_code == 200, reset.text
    temp2 = reset.json()["temporary_password"]
    assert temp2 != temp_password
    ops_db_row = ops_db.query(
        "SELECT password_hash, must_change_password FROM ops_account WHERE account_id = ?",
        (ops2_id,),
    )[0]
    assert verify_password(temp2, str(ops_db_row[0]))
    assert int(ops_db_row[1]) == 1
    assert _login(_client(), "ops2", "Ops2Pass456").status_code == 401
    relogin = _login(_client(), "ops2", temp2)
    assert relogin.status_code == 200
    assert relogin.json()["must_change_password"] is True

    # 操作审计均留痕
    actions = {
        str(row[0]) for row in ops_db.query("SELECT DISTINCT action FROM ops_audit_log")
    }
    assert {
        "ops.account.create",
        "ops.account.update",
        "ops.account.disable",
        "ops.account.enable",
        "ops.account.force_logout",
        "ops.account.unlock",
        "ops.account.reset_password",
    } <= actions


def test_roles_crud_builtin_readonly_in_use_and_immediate_effect(ops_db):
    admin = _client()
    assert _login(admin, "opsadmin", "OpsPass123").status_code == 200

    roles = admin.get("/api/ops/roles")
    assert roles.status_code == 200, roles.text
    builtin = roles.json()["items"][0]
    assert builtin["role_id"] == "super_admin"
    assert builtin["is_builtin"] is True
    assert builtin["permission_count"] == len(ALL_PERMISSION_CODES)

    readonly = admin.patch(
        "/api/ops/roles/super_admin",
        json={"description": "改内置"},
        headers=_reauth_headers(admin),
    )
    assert readonly.status_code == 409
    assert readonly.json()["code"] == "builtin_role_readonly"
    assert admin.delete(
        "/api/ops/roles/super_admin", headers=_reauth_headers(admin),
    ).status_code == 409

    # 无 reauth 拒绝
    assert admin.post(
        "/api/ops/roles", json={"name": "只读审计", "permissions": ["ops.audit.read"]},
    ).status_code == 403

    # 通配符/未知权限码被拒绝
    wildcard = admin.post(
        "/api/ops/roles",
        json={"name": "伪超管", "permissions": ["*"]},
        headers=_reauth_headers(admin),
    )
    assert wildcard.status_code == 400
    unknown = admin.post(
        "/api/ops/roles",
        json={"name": "未知", "permissions": ["ops.not.exists"]},
        headers=_reauth_headers(admin),
    )
    assert unknown.status_code == 400

    created = admin.post(
        "/api/ops/roles",
        json={
            "name": "审计查看",
            "description": "只读审计",
            "permissions": ["ops.agent.read", "ops.audit.read", "ops.audit.read"],
        },
        headers=_reauth_headers(admin, reason="创建审计角色"),
    )
    assert created.status_code == 200, created.text
    role = created.json()["role"]
    assert role["is_builtin"] is False
    assert role["permissions"] == ["ops.audit.read", "ops.agent.read"] or set(role["permissions"]) == {
        "ops.audit.read", "ops.agent.read",
    }
    assert role["permission_count"] == 2
    role_id = role["role_id"]

    duplicate = admin.post(
        "/api/ops/roles",
        json={"name": "审计查看", "permissions": []},
        headers=_reauth_headers(admin),
    )
    assert duplicate.status_code == 409

    create_ops_account(
        ops_db, username="viewer1", password="ViewerPass123",
        display_name="审计查看", role_id=role_id, must_change_password=False,
    )
    viewer = _client()
    assert _login(viewer, "viewer1", "ViewerPass123").status_code == 200
    assert viewer.get("/api/ops/audit").status_code == 200
    assert viewer.get("/api/ops/roles").status_code == 403

    # 有引用禁删
    in_use = admin.delete(
        f"/api/ops/roles/{role_id}", headers=_reauth_headers(admin),
    )
    assert in_use.status_code == 409
    assert in_use.json()["code"] == "role_in_use"
    assert in_use.json()["account_count"] == 1

    # 权限变更即时生效（同一会话下一次请求即按新权限判定）
    updated = admin.patch(
        f"/api/ops/roles/{role_id}",
        json={"permissions": ["ops.agent.read"]},
        headers=_reauth_headers(admin, reason="移除审计权限"),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["affected_accounts"] == 1
    assert viewer.get("/api/ops/audit").status_code == 403
    assert viewer.get("/api/ops/roles").status_code == 403

    # 移除引用后可删除
    viewer_id = ops_db.query(
        "SELECT account_id FROM ops_account WHERE username = 'viewer1'"
    )[0][0]
    ops_db.execute(
        "UPDATE ops_account SET role_id = 'super_admin' WHERE account_id = ?", (viewer_id,),
    )
    deleted = admin.delete(
        f"/api/ops/roles/{role_id}", headers=_reauth_headers(admin, reason="清理角色"),
    )
    assert deleted.status_code == 200, deleted.text
    assert admin.get(
        f"/api/ops/roles"
    ).json()["items"]

    # 角色变更均留审计，敏感字段不泄漏
    actions = {
        str(row[0]) for row in ops_db.query("SELECT DISTINCT action FROM ops_audit_log")
    }
    assert {"ops.role.create", "ops.role.update", "ops.role.delete"} <= actions
    role_audit = ops_db.query(
        "SELECT before_json, after_json FROM ops_audit_log WHERE action = 'ops.role.update' LIMIT 1"
    )[0]
    assert "permissions" in str(role_audit[0]) or "permissions" in str(role_audit[1])

    # 角色列表返回账号数
    roles_after = admin.get("/api/ops/roles").json()["items"]
    super_row = next(item for item in roles_after if item["role_id"] == "super_admin")
    assert super_row["account_count"] >= 2
