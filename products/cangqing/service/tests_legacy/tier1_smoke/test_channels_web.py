"""M1 任务4 回归：Web 渠道 + 留痕事件流 + 渠道配置加密 + ACL 执行点。

覆盖（对应任务要求 1-6）：
- registry：discover_plugins() 发现 web 插件（manifest 扫描）；
  entry_points 代码位预留但不开放；
- channel_config：AES-GCM 加密凭据（候选【待定】）落库、明文不落盘、
  启用状态 upsert；
- Web 渠道一轮对话：基类收口（信封→inbox→留痕→出站），
  全程事件流 AuditQuery 可检索（message_in → model_call/tool_call
  → message_out）；
- auth：员工绑定工具粗粒度 ACL——装配面过滤（无权工具不进
  tools_offered）+ 调用面拦截（permission_denied 留痕）；
- redact：工具 payload 按工具 schema 脱敏 + redactions 路径。

测试约定：同一 runner 的多轮（run/resume）必须在**同一个事件循环**
内完成（AsyncSqliteSaver 的 asyncio.Lock 绑定首个 loop）——
服务进程（uvicorn 单循环）天然满足；测试用单个 asyncio.run 包场景。
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from pathlib import Path

import pytest

from cangqing_product.runtime.audit import AuditQuery, redact_args
from cangqing_product.runtime.audit.event_types import AuditEventType
from cangqing_product.runtime.channels import (
    ChannelConfigStore,
    ChannelEnvelope,
    ChannelPlugin,
    ChannelPolicy,
    ChannelRejected,
    CredentialCipher,
    RunnerInbox,
    discover_plugins,
    load_runtime,
)
from cangqing_product.runtime.channels.base import OutboxMessage
from cangqing_product.runtime.channels.registry import ENABLE_ENTRY_POINTS
from cangqing_product.runtime.channels.web.runtime import WebChannel
from cangqing_product.runtime.auth import AclGuard, DENIED_RESULT
from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall, ToolSpec
from cangqing_product.runtime.kernel.llm.mock import MockChatModel
from cangqing_product.runtime.kernel.runner import AuditRecorder, AuditedTool, KernelRunner
from cangqing_product.runtime.kernel.runner.audit import make_audit_ctx
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{tmp_path}/kernel.db")
    d.init()
    return d


@pytest.fixture
def dev_license():
    return LicenseFacade.load_dev()


@pytest.fixture
def employee(db, dev_license):
    data = parse_pack_file(FIXTURE / "pack.yaml")
    return import_pack(data, db, content_root=FIXTURE, license_facade=dev_license)


def _chat_model() -> MockChatModel:
    """一轮含工具调用的对话脚本：工具 → 文本收口（无中断，一轮完整）。"""
    return MockChatModel(script=[
        ModelReply(tool_calls=[
            ToolCall(id="c1", name="kb.search", args={"query": "付款条款 风险"}),
        ]),
        ModelReply(text="(mock) 已检索资料库：付款条款预付比例超50%属于高风险。"),
    ])


# ------------------------------------------------------------------ registry
class TestRegistry:
    def test_discover_finds_web_plugin(self):
        plugins = discover_plugins()
        assert "web" in plugins
        plugin = plugins["web"]
        assert isinstance(plugin, ChannelPlugin)
        assert plugin.display_name == "控制台对话端"
        assert plugin.runtime == "cangqing_product.runtime.channels.web.runtime:WebChannel"
        assert plugin.dependencies == ()  # 无外部依赖（§5.3）
        assert plugin.setup.fields and plugin.setup.fields[0].name == "allow_from"

    def test_load_runtime_web_class(self):
        plugins = discover_plugins()
        cls = load_runtime(plugins["web"].runtime)
        assert cls is WebChannel

    def test_entry_points_reserved_but_disabled(self):
        """entry_points 代码位预留（§5.2），v1 不开放。"""
        assert ENABLE_ENTRY_POINTS is False


# ------------------------------------------------------------ channel_config
class TestChannelConfig:
    def test_cipher_roundtrip_and_nondeterministic(self):
        cipher = CredentialCipher(master_key=b"k" * 32)
        token = cipher.encrypt("app_secret_value")
        assert cipher.decrypt(token) == "app_secret_value"
        assert "app_secret_value" not in token
        # 随机 nonce：同明文两次加密密文不同
        assert cipher.encrypt("same") != cipher.encrypt("same")

    def test_wrong_key_fails(self):
        sealed = CredentialCipher(master_key=b"a" * 32).seal({"k": "v"})
        with pytest.raises(Exception):
            CredentialCipher(master_key=b"b" * 32).unseal(sealed)

    def test_master_key_from_env_hex(self, monkeypatch):
        monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
        cipher = CredentialCipher()
        assert cipher.master_key == bytes.fromhex("ab" * 32)

    def test_missing_master_key_dev_fallback_warns(self, monkeypatch):
        monkeypatch.delenv("CQ_MASTER_KEY", raising=False)
        with pytest.warns(UserWarning, match="开发密钥"):
            CredentialCipher()

    def test_store_upsert_roundtrip(self, db, monkeypatch):
        monkeypatch.setenv("CQ_MASTER_KEY", "cd" * 32)
        store = ChannelConfigStore(db)
        state = store.upsert(
            "web", enabled=True, credentials={"allow_from": "u-001,u-002"}
        )
        assert state.enabled is True
        assert store.credentials("web") == {"allow_from": "u-001,u-002"}
        # 只切开关：凭据保持
        store.upsert("web", enabled=False)
        assert store.is_enabled("web") is False
        assert store.credentials("web") == {"allow_from": "u-001,u-002"}

    def test_credentials_merge_keeps_unsent_fields(self, db, monkeypatch):
        """控制台只提交填写的字段：未提交的 secret/employee_id 保留旧值。"""
        monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
        store = ChannelConfigStore(db)
        store.upsert(
            "wecom", enabled=True,
            credentials={"bot_id": "b1", "secret": "s1", "employee_id": "e1"},
        )
        store.upsert("wecom", enabled=True, credentials={"bot_name": "小明明"})
        assert store.credentials("wecom") == {
            "bot_id": "b1", "secret": "s1", "employee_id": "e1", "bot_name": "小明明",
        }
        # 空 dict = 显式清除（控制台「清除凭据」）
        store.upsert("wecom", enabled=True, credentials={})
        assert store.credentials("wecom") == {}

    def test_credentials_not_plaintext_on_disk(self, db, tmp_path, monkeypatch):
        """凭据不落平文件：库文件字节中不含明文凭据。"""
        monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
        store = ChannelConfigStore(db)
        secret_value = "feishu-app-secret-xyz-不可出现"
        store.upsert("feishu", enabled=True, credentials={"app_secret": secret_value})
        raw = db.query(
            "SELECT credentials FROM channel_config WHERE channel_name = 'feishu'"
        )[0][0]
        assert secret_value not in raw
        assert "app_secret" not in raw  # 键名也整包加密
        db_file = tmp_path / "kernel.db"
        assert db_file.exists()  # URL 解析修复后库文件落在声明位置
        db_bytes = db_file.read_bytes()
        assert secret_value.encode("utf-8") not in db_bytes

    def test_web_default_enabled_external_not(self, db):
        store = ChannelConfigStore(db)
        assert store.is_enabled("web") is True      # 内置渠道默认启用（M1 内测）
        assert store.is_enabled("feishu") is False  # 外部渠道须显式启用


# ------------------------------------------------------------------ 基类收口
class TestBaseChannel:
    def test_envelope_channel_mismatch_rejected(self, db):
        async def inbox(employee_id, envelope, *, session_id=None):
            raise AssertionError("不应被路由")

        web = WebChannel(inbox=inbox)
        bad = ChannelEnvelope(channel="feishu", chat_id="c", sender="u", content="x")
        with pytest.raises(ValueError, match="渠道不匹配"):
            asyncio.run(web.deliver(bad, "contract-reviewer"))

    def test_allow_from_whitelist(self, db, employee):
        runner = KernelRunner(db, model=_chat_model())
        web = WebChannel(
            inbox=RunnerInbox(runner),
            credentials={"allow_from": "u-001"},
        )
        with pytest.raises(ChannelRejected, match="allowFrom"):
            asyncio.run(web.console_chat("contract-reviewer", "c1", "u-999", "hi"))


# ----------------------------------------------------------- Web 渠道 e2e（核心）
class TestWebChannelE2E:
    def test_full_round_event_stream_queryable(self, db, employee):
        """任务要求 6：一轮对话全程事件流完整落库并可检索。"""
        runner = KernelRunner(db, model=_chat_model())
        web = WebChannel(inbox=RunnerInbox(runner))

        result = asyncio.run(web.console_chat(
            "contract-reviewer", "chat-1", "u-001", "帮我看付款条款风险",
        ))
        assert result.status == "completed"
        assert result.final_text and "高风险" in result.final_text

        # 出站：OutboxMessage 已 send（基类收口 out 路径）
        assert len(web.sent) == 1
        assert isinstance(web.sent[0], OutboxMessage)
        assert web.sent[0].chat_id == "chat-1"
        assert web.sent[0].content == result.final_text

        # 只读检索：全程事件流（message_in → model_call + tool_call … → message_out）
        q = AuditQuery(db)
        events = q.by_session(result.session_id)
        types = [e["event_type"] for e in events]
        assert types[0] == "message_in"
        assert "model_call" in types and "tool_call" in types
        assert types[-1] == "message_out"
        # 全部事件 channel 字段 = web（渠道贯通标记）
        assert all(e["channel"] == "web" for e in events)
        # 收发 actor 语义（human 进 / employee 出）
        assert events[0]["actor"] == "human:u-001"
        assert events[-1]["actor"] == "employee:contract-reviewer"

        # 检索面过滤组合 + 分页
        page = q.search(session_id=result.session_id, event_type="tool_call")
        assert page.total == 1 and page.items[0]["payload"]["tool"] == "kb.search"
        page2 = q.search(employee_id="contract-reviewer", channel="web", limit=1)
        assert page2.total == len(events) and len(page2.items) == 1
        page3 = q.search(text="kb.search")
        assert page3.total >= 1

        # 工具事件带脱敏标记（redactions 字段语义，§2.3）
        tool_event = page.items[0]
        assert "args_full" in tool_event["redactions"]
        assert "result_full" in tool_event["redactions"]

    def test_two_rounds_same_session_session_id_carry(self, db, employee):
        runner = KernelRunner(db, model=_chat_model())
        web = WebChannel(inbox=RunnerInbox(runner))

        async def scenario():
            r1 = await web.console_chat(
                "contract-reviewer", "chat-2", "u-002", "第一轮",
            )
            # 第二轮带 session_id：渠道 → inbox → checkpointer 历史续接
            r2 = await web.console_chat(
                "contract-reviewer", "chat-2", "u-002", "第二轮",
                session_id=r1.session_id,
            )
            return r1, r2

        r1, r2 = asyncio.run(scenario())
        assert r2.session_id == r1.session_id
        assert r2.status == "completed"
        events = AuditQuery(db).by_session(r1.session_id)
        assert [e["event_type"] for e in events].count("message_in") == 2
        assert events[-1]["event_type"] == "message_out"
        # 两轮各出站一条
        assert len(web.sent) == 2

    def test_interrupt_resume_through_channel_session(self, db, employee):
        """渠道会话承载 interrupt 人工确认（contract.confirm）并 resume。"""
        runner = KernelRunner(db, model=MockChatModel(script=[
            ModelReply(tool_calls=[ToolCall(
                id="c1", name="contract.confirm",
                args={"risk_summary": "付款条款高风险"},
            )]),
            ModelReply(text="(mock) 确认后的风险结论。"),
        ]))
        web = WebChannel(inbox=RunnerInbox(runner))

        async def scenario():
            r1 = await web.console_chat(
                "contract-reviewer", "chat-3", "u-003", "看风险",
            )
            r2 = await runner.resume(r1.session_id, "同意")
            return r1, r2

        r1, r2 = asyncio.run(scenario())
        assert r1.status == "interrupted"
        assert not web.sent  # 中断轮无出站
        assert r2.status == "completed"
        assert r2.final_text is not None
        events = AuditQuery(db).by_session(r1.session_id)
        assert events[-1]["event_type"] == "message_out"


# ---------------------------------------------------------------- ACL 执行点
def _deny(db, subject: str, resource: str) -> None:
    db.execute(
        "INSERT INTO permission_acl (subject, resource, rows, fields, effect) "
        "VALUES (?, ?, NULL, NULL, 'deny')",
        (subject, resource),
    )


class TestAclGuard:
    def test_assembly_face_filters_tools_offered(self, db, employee):
        """数据出口过滤：无权工具不进 LLM 上下文（tools_offered）。"""
        _deny(db, "contract-reviewer", "crm.customer_search")
        runner = KernelRunner(db, model=_chat_model())
        r = asyncio.run(runner.run(
            "contract-reviewer", "查客户", chat_id="c", user_id="u",
        ))
        assert r.meta["acl_denied_tools"] == ["crm.customer_search"]
        model_events = [
            e for e in r.events if e["event_type"] == "model_call"
        ]
        offered = model_events[0]["payload"]["tools_offered"]
        assert "crm.customer_search" not in offered
        assert "kb.search" in offered  # 未被 deny 的照常可用

    def test_call_face_interception_audits(self, db, employee):
        """兜底执行点：模型仍调用被拒工具 → 拦截 + permission_denied 留痕。"""
        _deny(db, "contract-reviewer", "crm.customer_search")
        runner = KernelRunner(db, model=MockChatModel(script=[
            ModelReply(tool_calls=[ToolCall(
                id="c1", name="crm.customer_search", args={"name": "西安"},
            )]),
            ModelReply(text="(mock) 被拦截后的回答。"),
        ]))
        r = asyncio.run(runner.run(
            "contract-reviewer", "查客户", chat_id="c2", user_id="u",
        ))
        assert r.status == "completed"
        types = [e["event_type"] for e in r.events]
        assert "permission_denied" in types
        # 拦截事件字段语义
        denied = [e for e in r.events if e["event_type"] == "permission_denied"][0]
        assert denied["payload"]["tool"] == "crm.customer_search"
        assert denied["payload"]["subject"] == "contract-reviewer"
        assert denied["actor"] == "employee:contract-reviewer"
        # 被拒工具未真正执行（无对应 tool_call 事件）
        tool_events = [e for e in r.events if e["event_type"] == "tool_call"]
        assert all(e["payload"]["tool"] != "crm.customer_search" for e in tool_events)
        # 检索面可查（控制台权限审计）
        page = AuditQuery(db).search(event_type="permission_denied")
        assert page.total == 1

    def test_guard_tool_returns_denied_result(self, db):
        """guard_tool 直调路径：返回 DENIED_RESULT（无数据进上下文）。"""
        _deny(db, "e1", "crm.*")

        async def real_tool(tc):
            return {"rows": ["敏感数据"]}

        guard = AclGuard(db)
        wrapped = guard.guard_tool(
            "crm.customer_search", real_tool, employee_id="e1", channel="web",
        )
        out = asyncio.run(wrapped(ToolCall(id="x", name="crm.customer_search", args={})))
        assert out == DENIED_RESULT
        assert "敏感数据" not in json.dumps(out, ensure_ascii=False)

    def test_wildcard_subject_and_prefix_resource(self, db):
        _deny(db, "*", "crm.*")
        guard = AclGuard(db)
        assert guard.is_denied("any-employee", "crm.customer_search") is True
        assert guard.is_denied("any-employee", "kb.search") is False

    def test_allow_rule_and_fields_deny(self, db):
        # allow 规则不拦截
        db.execute(
            "INSERT INTO permission_acl (subject, resource, rows, fields, effect) "
            "VALUES ('e1', 'kb.search', NULL, NULL, 'allow')"
        )
        guard = AclGuard(db)
        assert guard.is_denied("e1", "kb.search") is False
        # fields=[] 语义 = 拒绝（M0 冻结）
        db.execute(
            "INSERT INTO permission_acl (subject, resource, rows, fields, effect) "
            "VALUES ('e1', 'crm.customer_search', NULL, '[]', 'allow')"
        )
        assert guard.is_denied("e1", "crm.customer_search") is True

    def test_no_rules_default_allow(self, db):
        """无规则 = 场景包白名单基础授权放行（粗粒度语义）。"""
        guard = AclGuard(db)
        assert guard.is_denied("contract-reviewer", "kb.search") is False


# ---------------------------------------------------------------- 脱敏
class TestRedaction:
    def test_secret_field_names_builtin(self):
        masked, paths = redact_args({"query": "付款", "api_key": "sk-123", "token": "t"})
        assert masked["query"] == "付款"
        assert masked["api_key"] == "***"
        assert masked["token"] == "***"
        assert paths == ["args.api_key", "args.token"]

    def test_schema_secret_marker(self):
        spec = ToolSpec(
            name="crm.login",
            parameters={"properties": {
                "account": {"type": "string"},
                "password": {"type": "string", "x-cangqing-secret": True},
            }},
        )
        masked, paths = redact_args(
            {"account": "boss", "password": "p@ss"}, spec
        )
        assert masked["password"] == "***"
        assert paths == ["args.password"]

    def test_audited_tool_event_masked(self, db):
        """工具事件 payload：敏感参数掩码 + redactions 路径落库。"""
        recorder = AuditRecorder(db)
        actx = make_audit_ctx(recorder, "e1", "s1", "web")
        spec = ToolSpec(
            name="crm.customer_search",
            parameters={"properties": {
                "name": {"type": "string"},
                "access_key": {"type": "string", "secret": True},
            }},
        )

        async def inner(tc):
            return {"rows": []}

        audited = AuditedTool("crm.customer_search", inner, actx, spec=spec)
        asyncio.run(audited(ToolCall(
            id="c1", name="crm.customer_search",
            args={"name": "西安", "access_key": "sk-live-999"},
        )))
        events = recorder.query_events(session_id="s1")
        assert len(events) == 1
        ev = events[0]
        assert ev["event_type"] == AuditEventType.TOOL_CALL.value
        assert "sk-live-999" not in ev["payload"]["args_preview"]
        assert "***" in ev["payload"]["args_preview"]
        assert "args.access_key" in ev["redactions"]
