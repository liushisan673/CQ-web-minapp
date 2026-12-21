"""企微 MCP 工具挂载：配置映射、工具装配、读写判定与审批门。"""

from __future__ import annotations

from cangqing_product.runtime.connectors.base import ConnectorTool
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.wecom.mcp_tools import (
    _build_config,
    _confirm_write,
    action_is_write,
    build_wecom_mcp_tools,
)


DESCRIPTION = (
    "企业微信自建应用「审批」接口。\n\n可选 action：\n"
    "- approval_template_get [approval.read]：template_id\n"
    "- approval_submit [approval.write]：creator_userid"
)


class _FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def list_tools(self) -> list[ConnectorTool]:
        return [
            ConnectorTool(
                name="app-oa",
                description=DESCRIPTION,
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["approval_template_get", "approval_submit"]},
                        "payload": {"type": "object"},
                    },
                    "required": ["action"],
                },
            )
        ]

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return {"action": arguments.get("action"), "data": {"ok": True}}


def test_build_config_maps_channel_account_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path))
    cfg = _build_config(
        "tenant-a",
        {
            "corp_id": "ww_corp",
            "app_secret": "app_secret",
            "agent_id": "1000002",
            "contacts_secret": "contacts_secret",
            "default_cal_id": "cal_1",
        },
    )
    assert cfg.env["WECOM_CORP_ID"] == "ww_corp"
    assert cfg.env["WECOM_APP_SECRET"] == "app_secret"
    assert cfg.env["WECOM_AGENT_ID"] == "1000002"
    assert cfg.env["WECOM_CONTACTS_SECRET"] == "contacts_secret"
    assert cfg.env["WECOM_DEFAULT_CAL_ID"] == "cal_1"
    assert cfg.env["WECOM_SERVICE_DB"].endswith("wecom-mcp.db")
    assert "tenant-a" in cfg.env["WECOM_SERVICE_DB"]
    assert cfg.cwd.name == "wecom-openclaw-plugin"
    assert cfg.entry.name == "tools-stdio.js"

    changed = _build_config(
        "tenant-a",
        {"corp_id": "ww_corp", "app_secret": "rotated_secret", "agent_id": "1000002"},
    )
    assert changed.fingerprint != cfg.fingerprint


def test_action_is_write_reads_scope_and_falls_back_to_name():
    assert action_is_write(DESCRIPTION, "approval_template_get") is False
    assert action_is_write(DESCRIPTION, "approval_submit") is True
    assert action_is_write("- capability_get [公共]：无参数", "capability_get") is False
    # 文档类工具描述里是 [plane]，按动作名兜底
    assert action_is_write("- create [app]", "create") is True
    assert action_is_write("- get_base_info [app]", "get_base_info") is False


async def test_build_wecom_mcp_tools_maps_read_and_gates_write(monkeypatch):
    import langgraph.types as langgraph_types

    runtime = _FakeRuntime()
    specs, fns = await build_wecom_mcp_tools(runtime, channel="wecom")
    assert [spec.name for spec in specs] == ["wecom.app-oa"]
    assert specs[0].parameters["required"] == ["action"]

    read = await fns["wecom.app-oa"](
        ToolCall(
            id="1",
            name="wecom.app-oa",
            args={"action": "approval_template_get", "payload": {"template_id": "t1"}},
        )
    )
    assert read["data"] == {"ok": True}
    assert runtime.calls == [
        ("app-oa", {"action": "approval_template_get", "payload": {"template_id": "t1"}})
    ]

    # 外部渠道写操作同样走 interrupt 人工确认：确认后执行，取消则不执行。
    captured: list[dict] = []
    monkeypatch.setattr(
        langgraph_types, "interrupt",
        lambda payload: captured.append(payload) or "确认",
    )
    approved = await fns["wecom.app-oa"](
        ToolCall(
            id="2",
            name="wecom.app-oa",
            args={"action": "approval_submit", "payload": {"template_id": "t1"}},
        )
    )
    assert approved["data"] == {"ok": True}
    assert len(runtime.calls) == 2
    assert captured[0]["tool"] == "wecom.app-oa"
    assert captured[0]["action"] == "approval_submit"
    assert captured[0]["question"] == "请确认是否提交企业微信审批？"
    assert "wecom.app-oa" not in captured[0]["question"]
    assert isinstance(captured[0]["summary"], list)

    monkeypatch.setattr(langgraph_types, "interrupt", lambda payload: "取消")
    denied = await fns["wecom.app-oa"](
        ToolCall(
            id="3",
            name="wecom.app-oa",
            args={"action": "approval_submit", "payload": {"template_id": "t1"}},
        )
    )
    assert denied["code"] == "CONFIRMATION_REQUIRED"
    assert len(runtime.calls) == 2


def test_resolve_local_external_maps_username_and_user_id(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/identity.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    from cangqing_product.runtime.channels.identity import UserIdentityStore
    from cangqing_product.runtime.storage.db import Database

    db = Database(tenant_id="default")
    db.init()
    now = "2026-12-16T00:00:00+00:00"
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, source) "
        "VALUES ('default', 'admin', 'x', 'admin', 'active', ?, ?, 'uid-admin', '管理员', 'local')",
        (now, now),
    )
    store = UserIdentityStore(db)
    store.bind("wecom", "LiuJiaHui", "admin", display_name="刘佳辉")

    # 绑定表存规范 user_id；按 username 或 user_id 查询都能反查到企微 userid。
    by_username = store.resolve_local_external("wecom", "admin")
    by_user_id = store.resolve_local_external("wecom", "uid-admin")
    assert by_username == {"external_user_id": "LiuJiaHui", "display_name": "刘佳辉"}
    assert by_user_id == by_username
    assert store.resolve_local_external("feishu", "admin") is None
    assert store.resolve_local_external("wecom", "nobody") is None


class _FakeMultiRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def list_tools(self) -> list[ConnectorTool]:
        return [
            ConnectorTool(
                name="app-oa",
                description=DESCRIPTION,
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {"type": "string"},
                        "payload": {"type": "object"},
                    },
                    "required": ["action"],
                },
            ),
            ConnectorTool(
                name="app-meeting",
                description=(
                    "企业微信自建应用「会议」接口。\n"
                    "- meeting_list_by_user [meeting.read]：userid\n"
                    "- meeting_create [meeting.write]：admin_userid"
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "action": {"type": "string"},
                        "payload": {"type": "object"},
                    },
                    "required": ["action"],
                },
            ),
        ]

    async def call_tool(self, name: str, arguments: dict):
        self.calls.append((name, arguments))
        return {"data": {"ok": True}}


async def test_build_wecom_mcp_tools_injects_current_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/identity2.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    import langgraph.types as langgraph_types

    from cangqing_product.runtime.channels.identity import UserIdentityStore
    from cangqing_product.runtime.storage.db import Database

    db = Database(tenant_id="default")
    db.init()
    now = "2026-12-16T00:00:00+00:00"
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, source) "
        "VALUES ('default', 'admin', 'x', 'admin', 'active', ?, ?, 'uid-admin', '管理员', 'local')",
        (now, now),
    )
    UserIdentityStore(db).bind("wecom", "LiuJiaHui", "admin", display_name="刘佳辉")

    runtime = _FakeMultiRuntime()
    meta: dict = {}
    specs, fns = await build_wecom_mcp_tools(
        runtime, channel="web", db=db, user_id="admin", meta_out=meta,
    )
    # P0-C1：身份提示每轮系统上下文注入一次，不再逐工具描述重复拼接
    assert all("LiuJiaHui" not in spec.description for spec in specs)
    assert "LiuJiaHui" in meta["wecom_identity_hint"]
    assert "刘佳辉" in meta["wecom_identity_hint"]
    assert "外部身份" not in meta["wecom_identity_hint"]

    # 只读动作：缺失的本人 userid 由苍擎侧兜底填充。
    read = await fns["wecom.app-meeting"](
        ToolCall(id="1", name="wecom.app-meeting", args={
            "action": "meeting_list_by_user", "payload": {},
        })
    )
    assert read["data"] == {"ok": True}
    assert runtime.calls[-1][1]["payload"]["userid"] == "LiuJiaHui"

    # 写动作：缺失的 creator_userid 自动填充；显式传值不覆盖。
    monkeypatch.setattr(
        langgraph_types, "interrupt", lambda payload: "确认",
    )
    await fns["wecom.app-oa"](
        ToolCall(id="2", name="wecom.app-oa", args={
            "action": "approval_submit", "payload": {"template_id": "t1"},
        })
    )
    assert runtime.calls[-1][1]["payload"]["creator_userid"] == "LiuJiaHui"
    await fns["wecom.app-oa"](
        ToolCall(id="3", name="wecom.app-oa", args={
            "action": "approval_submit",
            "payload": {"template_id": "t1", "creator_userid": "Other"},
        })
    )
    assert runtime.calls[-1][1]["payload"]["creator_userid"] == "Other"

    # 未绑定用户：提示去绑定，不填充参数。
    runtime2 = _FakeMultiRuntime()
    meta2: dict = {}
    specs2, fns2 = await build_wecom_mcp_tools(
        runtime2, channel="web", db=db, user_id="nobody", meta_out=meta2,
    )
    assert all("尚未绑定企业微信外部身份" not in spec.description for spec in specs2)
    assert "尚未绑定企业微信外部身份" in meta2["wecom_identity_hint"]
    await fns2["wecom.app-meeting"](
        ToolCall(id="4", name="wecom.app-meeting", args={
            "action": "meeting_list_by_user", "payload": {},
        })
    )
    assert "userid" not in runtime2.calls[-1][1]["payload"]


def test_confirm_write_interrupt_carries_fresh_approval_id(monkeypatch):
    captured: list[dict] = []

    def fake_interrupt(payload: dict) -> str:
        captured.append(payload)
        return "确认"

    import langgraph.types as langgraph_types

    monkeypatch.setattr(langgraph_types, "interrupt", fake_interrupt)
    assert _confirm_write("wecom.app-oa", "approval_submit", {}, "web") is None
    assert _confirm_write("wecom.app-oa", "approval_submit", {}, "web") is None
    ids = [item["approval_id"] for item in captured]
    assert len(ids) == 2
    assert ids[0] != ids[1]
    assert all(item.startswith("wecom-mcp:") for item in ids)
