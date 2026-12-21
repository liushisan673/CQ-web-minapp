"""边界 4：外部平台部门树自动同步（适配器 MockTransport + API/落库验收）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.channels.dingtalk.org_sync import DingTalkOrgSyncAdapter
from cangqing_product.runtime.channels.feishu.org_sync import FeishuOrgSyncAdapter
from cangqing_product.runtime.channels.org_sync import (
    ChannelOrgSyncService,
    ExternalDepartment,
    ExternalMember,
    OrgSyncAdapter,
    OrgSyncError,
)
from cangqing_product.runtime.channels.wecom import org_sync as wecom_org_sync
from cangqing_product.runtime.channels.wecom.org_sync import WecomOrgSyncAdapter
from cangqing_product.runtime.channels.weixin.org_sync import WeixinOrgSyncAdapter
from cangqing_product.runtime.services.app import (
    build_component_app,
    reset_channel_runtime,
)
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.wecom.client import reset_token_cache

NOW = datetime.now(timezone.utc).isoformat()
ADMIN = {"x-cq-user": "platform", "x-cq-role": "admin", "X-CQ-Tenant-ID": "default"}
MEMBER = {"x-cq-user": "alice", "x-cq-role": "member", "X-CQ-Tenant-ID": "default"}


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)


# ---------------------------------------------------------------- 适配器用例
@pytest.fixture(autouse=True)
def _clear_wecom_token_cache():
    reset_token_cache()
    yield
    reset_token_cache()


async def test_wecom_org_sync_adapter_tree_and_multidept():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(
                200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200},
            )
        if request.url.path == "/cgi-bin/department/list":
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "department": [
                        {"id": 1, "name": "总部", "parentid": 0, "order": 1},
                        {"id": 2, "name": "研发部", "parentid": 1, "order": 2},
                        {"id": 3, "name": "市场部", "parentid": 1, "order": 3},
                    ],
                },
            )
        if request.url.path == "/cgi-bin/user/list":
            dept = int(request.url.params["department_id"])
            users = {
                1: [],
                2: [{
                    "userid": "zhangsan", "name": "张三",
                    "department": [2, 3], "main_department": 2,
                    "unionid": "union-zhang",
                }],
                3: [
                    {
                        "userid": "zhangsan", "name": "张三",
                        "department": [2, 3], "main_department": 2,
                        "unionid": "union-zhang",
                    },
                    {
                        "userid": "lisi", "name": "李四",
                        "department": [3], "unionid": "union-li",
                    },
                ],
            }[dept]
            return httpx.Response(200, json={"errcode": 0, "userlist": users})
        raise AssertionError(request.url)

    async with _client(handler) as http:
        adapter = WecomOrgSyncAdapter(
            {"corp_id": "corp-1", "app_secret": "secret-1"}, http_client=http,
        )
        depts, members = await adapter.fetch()
    assert [(d.external_dept_id, d.external_parent_id, d.name) for d in depts] == [
        ("1", "0", "总部"), ("2", "1", "研发部"), ("3", "1", "市场部"),
    ]
    by_id = {m.external_user_id: m for m in members}
    assert by_id["zhangsan"].dept_ids == ["2", "3"]
    assert by_id["zhangsan"].primary_dept_id == "2"
    assert by_id["zhangsan"].external_union_id == "union-zhang"
    assert by_id["lisi"].dept_ids == ["3"]
    assert by_id["lisi"].primary_dept_id == "3"


async def test_feishu_org_sync_adapter_pagination_and_multidept():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/open-apis/auth/v3/tenant_access_token/internal":
            assert request.method == "POST"
            body = json.loads(request.content)
            assert body["app_id"] == "cli-1"
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-1", "expire": 7200},
            )
        assert request.headers.get("authorization") == "Bearer t-1"
        if request.url.path == "/open-apis/contact/v3/departments":
            parent = request.url.params["parent_department_id"]
            token = request.url.params.get("page_token", "")
            if parent == "0" and not token:
                return httpx.Response(200, json={"code": 0, "data": {
                    "items": [{
                        "open_department_id": "od-1",
                        "parent_department_id": "0",
                        "name": "研发部", "order": "1",
                    }],
                    "has_more": True, "page_token": "p2",
                }})
            if parent == "0" and token == "p2":
                return httpx.Response(200, json={"code": 0, "data": {
                    "items": [{
                        "open_department_id": "od-2",
                        "parent_department_id": "0",
                        "name": "市场部",
                    }],
                    "has_more": False,
                }})
            if parent == "od-1":
                return httpx.Response(200, json={"code": 0, "data": {
                    "items": [{
                        "open_department_id": "od-1a",
                        "parent_department_id": "od-1",
                        "name": "研发一组",
                    }],
                    "has_more": False,
                }})
            return httpx.Response(200, json={"code": 0, "data": {
                "items": [], "has_more": False,
            }})
        if request.url.path == "/open-apis/contact/v3/users":
            dept = request.url.params["department_id"]
            token = request.url.params.get("page_token", "")
            if dept == "od-1":
                return httpx.Response(200, json={"code": 0, "data": {
                    "items": [{
                        "open_id": "ou-a", "union_id": "on-a", "name": "爱丽丝",
                        "department_ids": ["od-1", "od-1a"],
                        "primary_department_id": "od-1a",
                    }],
                    "has_more": False,
                }})
            if dept == "od-1a" and not token:
                return httpx.Response(200, json={"code": 0, "data": {
                    "items": [{
                        "open_id": "ou-a", "union_id": "on-a", "name": "爱丽丝",
                        "department_ids": ["od-1", "od-1a"],
                        "primary_department_id": "od-1a",
                    }],
                    "has_more": True, "page_token": "u2",
                }})
            if dept == "od-1a" and token == "u2":
                return httpx.Response(200, json={"code": 0, "data": {
                    "items": [{
                        "open_id": "ou-b", "union_id": "on-b", "name": "鲍勃",
                        "department_ids": ["od-1a"],
                    }],
                    "has_more": False,
                }})
            return httpx.Response(200, json={"code": 0, "data": {
                "items": [], "has_more": False,
            }})
        raise AssertionError(request.url)

    async with _client(handler) as http:
        adapter = FeishuOrgSyncAdapter(
            {"app_id": "cli-1", "app_secret": "sec-1"}, http_client=http,
        )
        depts, members = await adapter.fetch()
    assert {d.external_dept_id: d.external_parent_id for d in depts} == {
        "od-1": "0", "od-2": "0", "od-1a": "od-1",
    }
    by_id = {m.external_user_id: m for m in members}
    assert by_id["ou-a"].dept_ids == ["od-1", "od-1a"]
    assert by_id["ou-a"].primary_dept_id == "od-1a"
    assert by_id["ou-a"].external_union_id == "on-a"
    assert by_id["ou-b"].dept_ids == ["od-1a"]
    assert by_id["ou-b"].primary_dept_id == "od-1a"


async def test_dingtalk_org_sync_adapter_tree_and_user_pagination():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/gettoken":
            assert request.url.params["appkey"] == "app-1"
            assert request.url.params["appsecret"] == "sec-1"
            return httpx.Response(200, json={"errcode": 0, "access_token": "dt-1"})
        assert request.url.params["access_token"] == "dt-1"
        body = json.loads(request.content or b"{}")
        if request.url.path == "/topapi/v2/department/listsub":
            dept_id = body["dept_id"]
            mapping = {
                1: [
                    {"dept_id": 2, "name": "研发部", "parent_id": 1},
                    {"dept_id": 3, "name": "市场部", "parent_id": 1},
                ],
                2: [{"dept_id": 4, "name": "平台组", "parent_id": 2}],
                3: [],
                4: [],
            }
            return httpx.Response(
                200, json={"errcode": 0, "result": mapping.get(dept_id, [])},
            )
        if request.url.path == "/topapi/v2/user/list":
            dept_id = body["dept_id"]
            cursor = body.get("cursor", 0)
            if dept_id == 2 and cursor == 0:
                result = {
                    "list": [{
                        "userid": "u1", "unionid": "un-1", "name": "张三",
                        "dept_id_list": [2, 4],
                    }],
                    "has_more": True, "next_cursor": 1,
                }
            elif dept_id == 2 and cursor == 1:
                result = {
                    "list": [{
                        "userid": "u2", "unionid": "un-2", "name": "李四",
                        "dept_id_list": [2],
                    }],
                    "has_more": False,
                }
            elif dept_id == 3 and cursor == 0:
                result = {
                    "list": [{
                        "userid": "u3", "unionid": "un-3", "name": "王五",
                        "dept_id_list": [3],
                    }],
                    "has_more": False,
                }
            elif dept_id == 4 and cursor == 0:
                result = {
                    "list": [{
                        "userid": "u1", "unionid": "un-1", "name": "张三",
                        "dept_id_list": [2, 4],
                    }],
                    "has_more": False,
                }
            else:
                result = {"list": [], "has_more": False}
            return httpx.Response(200, json={"errcode": 0, "result": result})
        raise AssertionError(request.url)

    async with _client(handler) as http:
        adapter = DingTalkOrgSyncAdapter(
            {"client_id": "app-1", "client_secret": "sec-1"}, http_client=http,
        )
        depts, members = await adapter.fetch()
    assert {d.external_dept_id: d.external_parent_id for d in depts} == {
        "2": "1", "3": "1", "4": "2",
    }
    by_id = {m.external_user_id: m for m in members}
    assert set(by_id) == {"u1", "u2", "u3"}
    assert by_id["u1"].dept_ids == ["2", "4"]
    assert by_id["u1"].primary_dept_id == "2"
    assert by_id["u1"].external_union_id == "un-1"


async def test_org_sync_adapters_missing_credentials_and_permission_errors():
    for factory in (
        lambda: WecomOrgSyncAdapter({}),
        lambda: FeishuOrgSyncAdapter({"app_id": "x"}),
        lambda: DingTalkOrgSyncAdapter({"client_id": "x"}),
    ):
        with pytest.raises(OrgSyncError) as exc:
            factory()
        assert exc.value.code == "credentials_missing"

    with pytest.raises(OrgSyncError) as unsupported:
        await WeixinOrgSyncAdapter({}).fetch()
    assert unsupported.value.code == "unsupported"

    async def wecom_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(
                200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200},
            )
        return httpx.Response(200, json={"errcode": 60011, "errmsg": "no privilege"})

    async with _client(wecom_handler) as http:
        with pytest.raises(OrgSyncError) as wecom_exc:
            await WecomOrgSyncAdapter(
                {"corp_id": "c", "app_secret": "s"}, http_client=http,
            ).fetch()
    assert wecom_exc.value.code == "permission_denied"

    async def feishu_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(
                200, json={"code": 0, "tenant_access_token": "t-1"},
            )
        return httpx.Response(
            200, json={"code": 99991672, "msg": "permission denied"},
        )

    async with _client(feishu_handler) as http:
        with pytest.raises(OrgSyncError) as feishu_exc:
            await FeishuOrgSyncAdapter(
                {"app_id": "cli", "app_secret": "sec"}, http_client=http,
            ).fetch()
    assert feishu_exc.value.code == "permission_denied"

    async def ding_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/gettoken":
            return httpx.Response(200, json={"errcode": 0, "access_token": "dt"})
        return httpx.Response(200, json={"errcode": 60011, "errmsg": "无权限"})

    async with _client(ding_handler) as http:
        with pytest.raises(OrgSyncError) as ding_exc:
            await DingTalkOrgSyncAdapter(
                {"client_id": "app", "client_secret": "sec"}, http_client=http,
            ).fetch()
    assert ding_exc.value.code == "permission_denied"


# ---------------------------------------------------------------- API 用例
class FakeAdapter(OrgSyncAdapter):
    channel = "wecom"

    def __init__(self, depts, members):
        self.depts = list(depts)
        self.members = list(members)
        self.closed = False

    async def fetch(self):
        return list(self.depts), list(self.members)

    async def aclose(self):
        self.closed = True


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'org_sync.db'}")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    monkeypatch.setenv("CQ_CHANNEL_OUTBOX_INTERVAL", "0")
    monkeypatch.setenv("CQ_RUNTIME_INPROCESS", "1")
    database = Database(tenant_id="default")
    database.init()
    database.execute(
        "INSERT INTO employee (tenant_id, id, name, pack_id, pack_version, status) "
        "VALUES ('default', 'emp-1', '员工', 'p', '1', 'active')"
    )
    reset_channel_runtime()
    yield database
    reset_channel_runtime()


def _channel() -> TestClient:
    return TestClient(build_component_app("channel"))


def _insert_dept(db: Database, dept_id: str, name: str, **extra) -> None:
    db.execute(
        "INSERT INTO department (tenant_id, dept_id, parent_id, name, sort_order, "
        "status, external_id, manager_user_id, created_at, updated_at) "
        "VALUES ('default', ?, ?, ?, ?, 'active', ?, '', ?, ?)",
        (
            dept_id, extra.get("parent_id", ""), name,
            int(extra.get("sort_order") or 0),
            extra.get("external_id", ""), NOW, NOW,
        ),
    )


def _insert_user(db: Database, username: str, user_id: str, display: str = "") -> None:
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, source) "
        "VALUES ('default', ?, 'x', 'member', 'active', ?, ?, ?, ?, 'local')",
        (username, NOW, NOW, user_id, display or username),
    )


def _insert_identity(
    db: Database, channel: str, external_user_id: str, user_id: str,
    *, union_id: str = "", display: str = "",
) -> None:
    db.execute(
        "INSERT INTO channel_identity (channel, external_user_id, user_id, "
        "display_name, external_union_id, created_at, updated_at, tenant_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'default')",
        (channel, external_user_id, user_id, display, union_id, NOW, NOW),
    )


def _insert_binding(db: Database, channel: str, external_id: str, dept_id: str) -> None:
    db.execute(
        "INSERT INTO channel_department_binding "
        "(tenant_id, channel, external_dept_id, department_id, created_at, updated_at) "
        "VALUES ('default', ?, ?, ?, ?, ?)",
        (channel, external_id, dept_id, NOW, NOW),
    )


def _insert_membership(
    db: Database, user_id: str, dept_id: str, *,
    is_primary: bool = False, source: str = "manual",
) -> None:
    db.execute(
        "INSERT INTO user_department "
        "(tenant_id, user_id, dept_id, is_primary, position, is_leader, "
        "source, created_at, updated_at, stale_at) "
        "VALUES ('default', ?, ?, ?, '', 0, ?, ?, ?, NULL)",
        (user_id, dept_id, 1 if is_primary else 0, source, NOW, NOW),
    )


def _all_rows(db: Database, sql: str, params: tuple = ()) -> list[tuple]:
    return db.query(sql, params)


def _patch_adapter(monkeypatch, adapter_factory):
    from cangqing_product.runtime.channels import org_sync as org_sync_module

    monkeypatch.setattr(
        org_sync_module, "build_org_sync_adapter",
        lambda channel, credentials, http_client=None: adapter_factory(
            channel, credentials,
        ),
    )


def _setup_company_app(db: Database, channel: str = "wecom") -> None:
    ChannelAccountStore(db).create(
        channel,
        label=f"{channel} 公司应用",
        employee_id="emp-1",
        mode="app",
        scope="company",
        enabled=True,
        credentials={
            "corp_id": "corp-1",
            "app_secret": "secret-1",
            "app_id": "cli-1",
            "client_id": "app-1",
            "client_secret": "sec-1",
        },
    )


def _standard_tree():
    depts = [
        ExternalDepartment("ext-1", "0", "研发部", 1),
        ExternalDepartment("ext-2", "0", "市场部", 2),
        ExternalDepartment("ext-3", "0", "未映射部", 3),
    ]
    members = [
        ExternalMember(
            "wecom-alice", "爱丽丝", "union-alice",
            ["ext-1", "ext-2"], "ext-2",
        ),
        ExternalMember(
            "wecom-bob", "鲍勃", "union-bob", ["ext-2"], "ext-2",
        ),
        ExternalMember("wecom-carol", "卡罗尔", "", ["ext-1"], "ext-1"),
        ExternalMember("wecom-ghost", "幽灵", "", ["ext-1"], "ext-1"),
    ]
    return depts, members


def test_org_sync_dry_run_apply_manual_preserve_and_idempotent(db, monkeypatch):
    _insert_dept(db, "D1", "研发部")
    _insert_dept(db, "D2", "市场部", external_id="ext-2")
    _insert_dept(db, "D_MANUAL", "手工归属部")
    _insert_dept(db, "D_OLD", "旧同步部")
    _insert_user(db, "alice", "uid-alice", "爱丽丝")
    _insert_user(db, "bob", "uid-bob", "鲍勃")
    # alice 的 identity 旧数据存 username，应能解析到 uid-alice
    _insert_identity(db, "wecom", "wecom-alice", "alice", union_id="union-alice")
    # bob 仅通过 union_id 匹配已有 channel_identity
    _insert_identity(db, "wecom", "legacy-bob-openid", "uid-bob", union_id="union-bob")
    # ghost 绑定到不存在的目录用户
    _insert_identity(db, "wecom", "wecom-ghost", "ghost", display="幽灵")
    _insert_binding(db, "wecom", "ext-1", "D1")
    _insert_membership(db, "uid-alice", "D_MANUAL", is_primary=True, source="manual")
    _insert_membership(db, "uid-alice", "D_OLD", source="channel:wecom")
    _setup_company_app(db, "wecom")

    depts, members = _standard_tree()
    _patch_adapter(monkeypatch, lambda channel, creds: FakeAdapter(depts, members))
    client = _channel()

    # dry-run 不写业务库，返回计划/未匹配用户
    preview = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": True, "auto_create": False},
    )
    assert preview.status_code == 200, preview.text
    payload = preview.json()
    assert payload["dry_run"] is True
    counts = payload["counts"]
    assert counts["departments_fetched"] == 3
    assert counts["departments_matched"] == 1
    assert counts["departments_bound"] == 1
    assert counts["departments_unmapped"] == 1
    assert counts["departments_created"] == 0
    assert counts["members_matched"] == 2
    assert counts["members_unmatched"] == 2
    assert counts["memberships_created"] == 3  # alice D1/D2 + bob D2
    assert counts["memberships_stale_marked"] == 1  # alice D_OLD
    plan = {item["external_dept_id"]: item for item in payload["department_plan"]}
    assert plan["ext-1"]["action"] == "matched"
    assert plan["ext-2"]["action"] == "bind"
    assert plan["ext-2"]["department_id"] == "D2"
    assert plan["ext-3"]["action"] == "unmapped"
    reasons = {item["external_user_id"]: item["reason"]
               for item in payload["unmatched_members"]}
    assert reasons == {"wecom-carol": "identity_missing", "wecom-ghost": "user_not_found"}

    assert _all_rows(
        db, "SELECT COUNT(*) FROM channel_external_department",
    )[0][0] == 0
    assert _all_rows(
        db, "SELECT COUNT(*) FROM channel_department_binding "
        "WHERE external_dept_id = 'ext-2'",
    )[0][0] == 0
    assert _all_rows(
        db, "SELECT COUNT(*) FROM channel_identity WHERE external_user_id = 'wecom-carol'",
    )[0][0] == 0
    assert _all_rows(
        db, "SELECT COUNT(*) FROM user_department WHERE user_id = 'uid-alice'",
    )[0][0] == 2  # manual + 旧同步，未新增

    # apply
    applied = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": False, "auto_create": False},
    )
    assert applied.status_code == 200, applied.text
    result = applied.json()
    counts = result["counts"]
    assert counts["memberships_created"] == 3
    assert counts["memberships_stale_marked"] == 1
    assert counts["departments_bound"] == 1
    assert result["errors"] == []
    snapshot = {
        row[0]: (row[1], row[2], row[3])
        for row in db.query(
            "SELECT external_dept_id, external_parent_id, name, status "
            "FROM channel_external_department WHERE channel = 'wecom'",
        )
    }
    assert snapshot["ext-1"] == ("0", "研发部", "active")
    assert snapshot["ext-3"][2] == "active"
    assert _all_rows(
        db, "SELECT department_id FROM channel_department_binding "
        "WHERE external_dept_id = 'ext-2'",
    )[0][0] == "D2"

    rows = db.query(
        "SELECT dept_id, is_primary, source, stale_at FROM user_department "
        "WHERE user_id = 'uid-alice' ORDER BY dept_id",
    )
    by_dept = {row[0]: row for row in rows}
    assert by_dept["D_MANUAL"][1] == 1 and by_dept["D_MANUAL"][2] == "manual"
    assert by_dept["D_MANUAL"][3] is None
    assert by_dept["D1"][2] == "channel:wecom" and by_dept["D1"][3] is None
    assert by_dept["D2"][2] == "channel:wecom" and by_dept["D2"][1] == 0
    assert by_dept["D_OLD"][3] is not None
    bob_rows = db.query(
        "SELECT dept_id, is_primary, source, stale_at FROM user_department "
        "WHERE user_id = 'uid-bob'",
    )
    assert bob_rows == [("D2", 1, "channel:wecom", None)]
    assert db.query(
        "SELECT department_id FROM auth_user WHERE user_id = 'uid-bob'",
    )[0][0] == "D2"
    pending = db.query(
        "SELECT user_id FROM channel_identity WHERE external_user_id = 'wecom-carol'",
    )
    assert pending == [("",)]
    ghost = db.query(
        "SELECT user_id FROM channel_identity WHERE external_user_id = 'wecom-ghost'",
    )
    assert ghost == [("ghost",)]

    audit_rows = db.query(
        "SELECT payload FROM audit_event WHERE event_type = 'admin_action' "
        "AND tenant_id = 'default'",
    )
    sync_audits = [row[0] for row in audit_rows if "channel_org_sync" in str(row[0])]
    assert len(sync_audits) == 2
    assert '"dry_run": false' in str(sync_audits[-1])

    # 重复执行幂等：无新增/更新/删除
    again = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": False, "auto_create": False},
    )
    assert again.status_code == 200, again.text
    again_counts = again.json()["counts"]
    assert again_counts["departments_bound"] == 0
    assert again_counts["departments_created"] == 0
    assert again_counts["memberships_created"] == 0
    assert again_counts["memberships_updated"] == 0
    assert again_counts["memberships_removed"] == 0
    assert again_counts["memberships_stale_marked"] == 0
    assert again.json()["errors"] == []

    # 显式 remove_stale 才删除同步来源的陈旧关系；手工部门不动
    cleaned = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": False, "auto_create": False, "remove_stale": True},
    )
    assert cleaned.status_code == 200, cleaned.text
    assert cleaned.json()["counts"]["memberships_removed"] == 1
    remaining = db.query(
        "SELECT dept_id, source FROM user_department WHERE user_id = 'uid-alice' "
        "ORDER BY dept_id",
    )
    assert ("D_OLD", "channel:wecom") not in remaining
    assert ("D_MANUAL", "manual") in remaining

    # GET /channel-departments 返回映射 + 外部部门快照与同步状态
    status = client.get("/channel-departments", headers=ADMIN).json()
    assert status["sync"]["active"] == 3
    assert status["sync"]["mapped"] == 2
    assert status["sync"]["unmapped"] == 1
    assert len(status["external_departments"]) == 3
    assert any(item["external_dept_id"] == "ext-1" and item["mapped"]
               for item in status["external_departments"])


def test_org_sync_auto_create_and_stale_diff(db, monkeypatch):
    _insert_user(db, "alice", "uid-alice", "爱丽丝")
    _insert_identity(db, "wecom", "wecom-alice", "uid-alice")
    _setup_company_app(db, "wecom")
    client = _channel()

    tree_a_depts = [
        ExternalDepartment("ext-1", "0", "研发部", 1),
        ExternalDepartment("ext-2", "ext-1", "研发一组", 2),
    ]
    tree_a_members = [
        ExternalMember("wecom-alice", "爱丽丝", "", ["ext-2"], "ext-2"),
    ]
    _patch_adapter(
        monkeypatch,
        lambda channel, creds: FakeAdapter(tree_a_depts, tree_a_members),
    )

    preview = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": True, "auto_create": True},
    )
    assert preview.status_code == 200, preview.text
    plan = {item["external_dept_id"]: item
            for item in preview.json()["department_plan"]}
    assert plan["ext-1"]["action"] == "create"
    assert plan["ext-2"]["action"] == "create"
    assert plan["ext-2"]["parent_department_id"] == plan["ext-1"]["department_id"]
    assert preview.json()["counts"]["departments_created"] == 2
    assert db.query(
        "SELECT COUNT(*) FROM department WHERE dept_id LIKE 'wecom_%'",
    )[0][0] == 0

    applied = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": False, "auto_create": True},
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["counts"]["departments_created"] == 2
    created = {
        row[0]: (row[1], row[2], row[3])
        for row in db.query(
            "SELECT dept_id, parent_id, name, external_id FROM department "
            "WHERE dept_id LIKE 'wecom_%' ORDER BY dept_id",
        )
    }
    assert created["wecom_ext-1"][1] == "研发部"
    assert created["wecom_ext-1"][2] == "wecom:ext-1"
    assert created["wecom_ext-2"][0] == "wecom_ext-1"
    assert db.query(
        "SELECT dept_id, is_primary, source FROM user_department "
        "WHERE user_id = 'uid-alice'",
    ) == [("wecom_ext-2", 1, "channel:wecom")]

    again = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": False, "auto_create": True},
    )
    assert again.json()["counts"]["departments_created"] == 0
    assert again.json()["counts"]["departments_bound"] == 0
    assert again.json()["counts"]["memberships_created"] == 0
    assert again.json()["counts"]["memberships_updated"] == 0

    # 部门移动 + 成员移出：默认标记 stale（不删除），差异报告含 moved/stale
    tree_b_depts = [
        ExternalDepartment("ext-1", "0", "研发部", 1),
        ExternalDepartment("ext-2", "0", "研发一组", 2),
    ]
    tree_b_members = [
        ExternalMember("wecom-alice", "爱丽丝", "", ["ext-1"], "ext-1"),
    ]
    _patch_adapter(
        monkeypatch,
        lambda channel, creds: FakeAdapter(tree_b_depts, tree_b_members),
    )
    moved = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": False, "auto_create": False},
    )
    assert moved.status_code == 200, moved.text
    moved_payload = moved.json()
    assert moved_payload["moved_departments"] == [{
        "external_dept_id": "ext-2",
        "name": "研发一组",
        "old_parent_id": "ext-1",
        "new_parent_id": "0",
    }]
    assert moved_payload["counts"]["memberships_stale_marked"] == 1
    stale_row = db.query(
        "SELECT stale_at FROM user_department WHERE user_id = 'uid-alice' "
        "AND dept_id = 'wecom_ext-2'",
    )
    assert stale_row[0][0] is not None
    new_row = db.query(
        "SELECT is_primary, stale_at FROM user_department "
        "WHERE user_id = 'uid-alice' AND dept_id = 'wecom_ext-1'",
    )
    assert new_row == [(1, None)]

    # 外部部门删除：快照标 stale；显式 remove_stale 删除同步成员关系
    tree_c_depts = [ExternalDepartment("ext-1", "0", "研发部", 1)]
    _patch_adapter(
        monkeypatch,
        lambda channel, creds: FakeAdapter(tree_c_depts, tree_b_members),
    )
    removed = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": False, "auto_create": False, "remove_stale": True},
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["counts"]["departments_stale"] == 1
    statuses = {
        row[0]: row[1]
        for row in db.query(
            "SELECT external_dept_id, status FROM channel_external_department "
            "WHERE channel = 'wecom'",
        )
    }
    assert statuses["ext-1"] == "active"
    assert statuses["ext-2"] == "stale"
    assert db.query(
        "SELECT COUNT(*) FROM user_department WHERE user_id = 'uid-alice' "
        "AND dept_id = 'wecom_ext-2'",
    )[0][0] == 0


def test_org_sync_permissions_unsupported_and_error_isolation(db, monkeypatch):
    _insert_user(db, "alice", "uid-alice", "爱丽丝")
    _insert_user(db, "bob", "uid-bob", "鲍勃")
    _insert_user(db, "cadmin", "uid-cadmin", "渠道管理员")
    _insert_dept(db, "D1", "研发部")
    _insert_identity(db, "wecom", "wecom-alice", "uid-alice")
    _insert_identity(db, "wecom", "wecom-bob", "uid-bob")
    _insert_binding(db, "wecom", "ext-1", "D1")
    # 仅授予 channel.company.manage（公司级）的普通成员可调用
    db.execute(
        "INSERT INTO role (tenant_id, role_id, name, description, builtin, "
        "data_scope, created_at, updated_at) "
        "VALUES ('default', 'channel_ops', '渠道运营', '', 0, 'all', ?, ?)",
        (NOW, NOW),
    )
    db.execute(
        "INSERT INTO role_permission (tenant_id, role_id, permission_code) "
        "VALUES ('default', 'channel_ops', 'channel.company.manage')",
    )
    db.execute(
        "INSERT INTO user_role (tenant_id, user_id, role_id, scope_type, scope_id, "
        "granted_by, created_at, updated_at) "
        "VALUES ('default', 'uid-cadmin', 'channel_ops', 'company', '', 'platform', ?, ?)",
        (NOW, NOW),
    )
    client = _channel()

    depts = [ExternalDepartment("ext-1", "0", "研发部")]
    members = [
        ExternalMember("wecom-alice", "爱丽丝", "", ["ext-1"], "ext-1"),
        ExternalMember("wecom-bob", "鲍勃", "", ["ext-1"], "ext-1"),
    ]
    _patch_adapter(monkeypatch, lambda channel, creds: FakeAdapter(depts, members))

    # 普通成员无 channel.company.manage → 403
    assert client.post(
        "/channel-org/sync/wecom", headers=MEMBER,
        json={"dry_run": True},
    ).status_code == 403

    # 凭据缺失（公司级应用账号不存在）→ 400
    kernel = TestClient(build_component_app("kernel"))
    assert kernel is not None
    missing = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": True},
    )
    assert missing.status_code == 400
    assert "凭据缺失" in missing.json()["detail"]

    # 微信个人号明确不支持
    unsupported = client.post(
        "/channel-org/sync/weixin", headers=ADMIN,
        json={"dry_run": True},
    )
    assert unsupported.status_code == 400
    assert "不支持" in unsupported.json()["detail"]

    _setup_company_app(db, "wecom")
    # 自定义角色携带 channel.company.manage 可通过
    allowed = client.post(
        "/channel-org/sync/wecom",
        headers={"x-cq-user": "cadmin", "x-cq-role": "member",
                 "X-CQ-Tenant-ID": "default"},
        json={"dry_run": True},
    )
    assert allowed.status_code == 200, allowed.text
    listed = client.get(
        "/channel-departments",
        headers={"x-cq-user": "cadmin", "x-cq-role": "member",
                 "X-CQ-Tenant-ID": "default"},
    )
    assert listed.status_code == 200, listed.text

    # 单用户异常不阻断整体并记录 errors
    original = ChannelOrgSyncService._apply_user_memberships

    def flaky(self, **kwargs):
        if kwargs.get("user_id") == "uid-bob":
            raise RuntimeError("模拟单用户写入失败")
        return original(self, **kwargs)

    monkeypatch.setattr(ChannelOrgSyncService, "_apply_user_memberships", flaky)
    applied = client.post(
        "/channel-org/sync/wecom", headers=ADMIN,
        json={"dry_run": False},
    )
    assert applied.status_code == 200, applied.text
    payload = applied.json()
    assert payload["errors"] == [{
        "scope": "member",
        "user_id": "uid-bob",
        "username": "bob",
        "message": "模拟单用户写入失败",
    }]
    assert db.query(
        "SELECT dept_id, source FROM user_department WHERE user_id = 'uid-alice'",
    ) == [("D1", "channel:wecom")]
    assert db.query(
        "SELECT COUNT(*) FROM user_department WHERE user_id = 'uid-bob'",
    )[0][0] == 0
