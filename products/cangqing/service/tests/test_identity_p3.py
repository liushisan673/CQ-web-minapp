"""P3 第 1/2 步：身份映射统一 auth_user.user_id + IdP 多部门与角色映射。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from cangqing_product.runtime.auth import rbac
from cangqing_product.runtime.channels.identity import UserIdentityStore
from cangqing_product.runtime.services import idp
from cangqing_product.runtime.storage.db import Database

NOW = datetime.now(timezone.utc).isoformat()


@pytest.fixture
def db(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path}/p3.db"
    monkeypatch.setenv("CQ_DB_URL", url)
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    monkeypatch.delenv("CQ_AUTH_ENABLED", raising=False)
    database = Database(tenant_id="default")
    database.init()
    return database


def _insert_user(
    db: Database, username: str, *, user_id: str, display_name: str = "",
) -> None:
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, source) "
        "VALUES ('default', ?, 'x', 'member', 'active', ?, ?, ?, ?, 'local')",
        (username, NOW, NOW, user_id, display_name or username),
    )


def _provider(**extra) -> dict:
    return {
        "id": "corp",
        "type": "oidc",
        "label": "企业 SSO",
        "claim_username": "preferred_username",
        "claim_name": "name",
        "claim_department": "department",
        "claim_tenant": "tenant",
        "claim_role": "role",
        "default_tenant": "default",
        "default_role": "member",
        "department_autocreate": True,
        "department_name_claim": "department_name",
        **extra,
    }


def test_channel_identity_binds_to_auth_user_id_and_backfills_legacy(db):
    _insert_user(db, "alice", user_id="uid-alice-1", display_name="爱丽丝")
    store = UserIdentityStore(db)

    # 绑定按 username 或 user_id 输入，落库规范为 auth_user.user_id。
    store.bind("wecom", "ext-1", "alice", display_name="外部张三")
    row = db.query(
        "SELECT user_id FROM channel_identity "
        "WHERE tenant_id='default' AND channel='wecom' AND external_user_id='ext-1'"
    )
    assert row == [("uid-alice-1",)]
    # 运行时仍返回 username（兼容既有 session/记忆）。
    assert store.resolve_external("wecom", "ext-1") == "alice"
    bindings = store.list_bindings("wecom")
    assert bindings[0]["user_id"] == "uid-alice-1"
    assert bindings[0]["username"] == "alice"

    store.bind("feishu", "ext-2", "uid-alice-1")
    assert store.resolve_external("feishu", "ext-2") == "alice"

    users = {item["id"]: item for item in store.list_app_users()}
    assert "uid-alice-1" in users
    assert users["uid-alice-1"]["username"] == "alice"
    assert users["uid-alice-1"]["display_name"] == "爱丽丝"

    # 旧数据 user_id 存 username：惰性回填为规范 user_id。
    db.execute(
        "INSERT INTO channel_identity (channel, external_user_id, user_id, display_name, "
        "created_at, updated_at, tenant_id) VALUES "
        "('dingtalk', 'ext-3', 'alice', '', ?, ?, 'default')",
        (NOW, NOW),
    )
    fresh = UserIdentityStore(db)
    assert fresh.resolve_external("dingtalk", "ext-3") == "alice"
    row = db.query(
        "SELECT user_id FROM channel_identity "
        "WHERE tenant_id='default' AND channel='dingtalk' AND external_user_id='ext-3'"
    )
    assert row == [("uid-alice-1",)]

    # 历史未知 app_user 绑定继续兼容（存量测试/旧数据不崩）。
    fresh.bind("weixin", "ext-legacy", "legacy-user")
    assert fresh.resolve_external("weixin", "ext-legacy") == "legacy-user"
    assert "legacy-user" in {item["id"] for item in fresh.list_app_users()}
    assert db.query(
        "SELECT COUNT(*) FROM app_user WHERE tenant_id='default' AND id='legacy-user'"
    ) == [(1,)]


def test_channel_identity_binds_environment_account(db, monkeypatch):
    monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({
        "ops": {"password": "x", "role": "member", "tenant_id": "default"},
    }))
    store = UserIdentityStore(db)
    store.bind("wecom", "ext-env", "ops")
    row = db.query(
        "SELECT user_id FROM channel_identity "
        "WHERE tenant_id='default' AND channel='wecom' AND external_user_id='ext-env'"
    )
    assert row and row[0][0] != "ops" and len(row[0][0]) == 32
    user_id = row[0][0]
    assert store.resolve_external("wecom", "ext-env") == "ops"
    binding = store.list_bindings("wecom")[0]
    assert binding["username"] == "ops"
    assert binding["user_id"] == user_id
    store.bind("feishu", "ext-env-2", user_id)
    assert store.resolve_external("feishu", "ext-env-2") == "ops"


def test_idp_multi_department_primary_and_identity_user_id(db):
    provider = _provider(
        claim_department="departments",
        department_name_claim="department_names",
    )
    claims = {
        "sub": "sub-alice",
        "preferred_username": "alice",
        "name": "Alice",
        "email": "alice@corp.test",
        "tenant": "default",
        "role": "member",
        "departments": ["RD", "MKT"],
        "department_names": ["研发部", "市场部"],
    }
    user, primary, created = idp.sync_identity(provider, claims)
    assert created is True
    assert user.username == "alice"
    assert primary == "RD"

    depts = db.query(
        "SELECT dept_id, name, external_id FROM department "
        "WHERE tenant_id='default' ORDER BY dept_id"
    )
    assert depts == [("MKT", "市场部", "MKT"), ("RD", "研发部", "RD")]
    user_id = db.query(
        "SELECT user_id FROM auth_user WHERE tenant_id='default' AND username='alice'"
    )[0][0]
    assert user_id
    assert db.query(
        "SELECT department_id FROM auth_user "
        "WHERE tenant_id='default' AND username='alice'"
    ) == [("RD",)]
    memberships = db.query(
        "SELECT dept_id, is_primary FROM user_department "
        "WHERE tenant_id='default' AND user_id=? ORDER BY dept_id",
        (user_id,),
    )
    assert memberships == [("MKT", 0), ("RD", 1)]
    identity_row = db.query(
        "SELECT user_id FROM auth_identity "
        "WHERE provider='corp' AND subject='sub-alice'"
    )
    assert identity_row == [(user_id,)]

    # CSV 多部门 claim 同样支持；主部门为第一个。
    claims_csv = {
        **claims,
        "sub": "sub-bob",
        "preferred_username": "bob",
        "name": "Bob",
        "departments": "RD,MKT",
        "department_names": "研发部,市场部",
    }
    bob, bob_primary, bob_created = idp.sync_identity(provider, claims_csv)
    assert bob_created is True and bob.username == "bob"
    assert bob_primary == "RD"
    bob_id = db.query(
        "SELECT user_id FROM auth_user WHERE tenant_id='default' AND username='bob'"
    )[0][0]
    bob_depts = db.query(
        "SELECT dept_id, is_primary FROM user_department "
        "WHERE tenant_id='default' AND user_id=? ORDER BY dept_id",
        (bob_id,),
    )
    assert bob_depts == [("MKT", 0), ("RD", 1)]

    # 旧 auth_identity 行缺 user_id：再次登录时回填；不重复建用户。
    db.execute(
        "UPDATE auth_identity SET user_id='' WHERE provider='corp' AND subject='sub-alice'"
    )
    again, primary_again, created_again = idp.sync_identity(provider, claims)
    assert created_again is False and again.username == "alice"
    assert primary_again == "RD"
    assert db.query(
        "SELECT user_id FROM auth_identity WHERE provider='corp' AND subject='sub-alice'"
    ) == [(user_id,)]


def test_idp_role_map_syncs_user_roles_and_preserves_manual_grants(db):
    rbac.create_role(
        "default", "ops_admin", "运营管理员",
        description="测试自定义角色", data_scope="company",
        permissions=["admin.access", "audit.read"], db=db,
    )
    rbac.create_role(
        "default", "manual_role", "手工角色",
        description="控制台手工授予", data_scope="company",
        permissions=["admin.access"], db=db,
    )
    provider = _provider(
        id="corp4",
        claim_groups="groups",
        role_map={
            "dept-managers": "department_admin",
            "ops": "ops_admin",
            "unknown-group": "missing_role",
        },
    )
    claims = {
        "sub": "sub-carol",
        "preferred_username": "carol",
        "name": "Carol",
        "tenant": "default",
        "role": "member",
        "department": "RD",
        "department_name": "研发部",
        "groups": ["dept-managers", "ops", "unknown-group"],
    }
    user, _primary, _created = idp.sync_identity(provider, claims)
    assert user.username == "carol"
    user_id = db.query(
        "SELECT user_id FROM auth_user WHERE tenant_id='default' AND username='carol'"
    )[0][0]
    grants = db.query(
        "SELECT role_id, scope_type, scope_id, granted_by FROM user_role "
        "WHERE tenant_id='default' AND user_id=? ORDER BY role_id",
        (user_id,),
    )
    assert grants == [
        ("department_admin", "department", "RD", "idp:corp4"),
        ("ops_admin", "company", "", "idp:corp4"),
    ]
    authz = rbac.get_authz("default", "carol", legacy_role="member", db=db)
    assert "admin.access" in authz.permissions
    assert "org.member.manage" in authz.permissions
    assert "audit.read" in authz.permissions
    assert [item["dept_id"] for item in authz.managed_departments] == ["RD"]

    # 手工授予的授权（granted_by 非 IdP）保留。
    db.execute(
        "INSERT INTO user_role (tenant_id, user_id, role_id, scope_type, scope_id, "
        "granted_by, created_at, updated_at) VALUES "
        "('default', ?, 'manual_role', 'company', '', 'admin', ?, ?)",
        (user_id, NOW, NOW),
    )
    # 下次登录 IdP 组清空：仅清理由该 provider 授予的角色，手工角色保留。
    idp.sync_identity(provider, {**claims, "groups": []})
    remaining = db.query(
        "SELECT role_id, granted_by FROM user_role "
        "WHERE tenant_id='default' AND user_id=? ORDER BY role_id",
        (user_id,),
    )
    assert remaining == [("manual_role", "admin")]
