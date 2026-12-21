"""P0-C2：动态工具发现 / 按需加载 / 权限策略 / 注入预算 / Tool Router。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cangqing_product.runtime.connectors.discovery import RuleLexicalAdapter
from cangqing_product.runtime.connectors.injection import (
    InjectionLimits,
    ToolInjectionPolicy,
    injection_limits,
)
from cangqing_product.runtime.connectors.manager import (
    get_connector_runtime_manager,
    reset_connector_runtime_manager,
)
from cangqing_product.runtime.connectors.permissions import ToolPermissionPolicy
from cangqing_product.runtime.connectors.registry import ToolMetadata, reset_tool_registry
from cangqing_product.runtime.connectors.router import ToolRouter, validate_arguments
from cangqing_product.runtime.connectors.toolset import (
    ActiveToolSet,
    LoadedExternalTool,
)
from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall, ToolSpec
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.observability.metrics import (
    RunMetrics,
    reset_current_metrics,
    set_current_metrics,
)
from cangqing_product.runtime.storage.db import Database

SERVICE_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = SERVICE_ROOT / "tests_legacy" / "fixtures" / "contract-reviewer"
MCP_FIXTURE = SERVICE_ROOT / "tests_legacy" / "fixtures" / "mcp_crm_server.py"


@pytest.fixture(autouse=True)
def _clean_singletons():
    reset_connector_runtime_manager()
    reset_tool_registry()
    yield
    reset_connector_runtime_manager()
    reset_tool_registry()


class FakeGuard:
    """模拟 AclGuard：rules_for 为快照；传入 rules 时按快照判定。"""

    def __init__(self, denied: set[str] | None = None) -> None:
        self.denied = set(denied or set())
        self.records: list[dict[str, Any]] = []

    def rules_for(self, subject: str) -> list[Any]:
        return [
            SimpleNamespace(
                subject=subject, resource=name, effect="deny", fields=None,
            )
            for name in sorted(self.denied)
        ]

    @staticmethod
    def _matches(rule: Any, tool_name: str) -> bool:
        resource = str(getattr(rule, "resource", ""))
        if resource == tool_name or resource == "*":
            return True
        return resource.endswith(".*") and tool_name.startswith(resource[:-1])

    def is_denied(self, subject: str, tool_name: str, *, rules: Any = None) -> bool:
        if rules is not None:
            return any(self._matches(rule, tool_name) for rule in rules)
        return tool_name in self.denied

    def decide(self, subject: str, tool_name: str, *, rules: Any = None) -> Any:
        items = rules if rules is not None else self.rules_for(subject)
        for rule in items:
            if self._matches(rule, tool_name):
                return rule
        return None

    def record_denied(self, **kwargs: Any) -> None:
        self.records.append(kwargs)


def _meta(
    provider: str,
    connector_id: str,
    tool_name: str,
    *,
    description: str = "",
    category: str = "general",
    read_only: bool = True,
) -> ToolMetadata:
    tool_id = (
        f"wecom:{tool_name.split('.', 1)[1]}" if provider == "wecom"
        else f"mcp:{connector_id}:{tool_name.split('.', 1)[1]}"
    )
    return ToolMetadata(
        tool_id=tool_id,
        tool_name=tool_name,
        description=description,
        provider=provider,
        connector_id=connector_id,
        tool_category=category,
        capability=f"{provider}:{category}:{description[:20]}",
        input_schema_version="v1",
        read_only=read_only,
    )


# ---------------------------------------------------------------- 权限策略
def test_permission_policy_env_mode_switch(monkeypatch):
    monkeypatch.delenv("CQ_EXTERNAL_TOOL_POLICY", raising=False)
    meta = _meta("wecom", "wecom", "wecom.app-meeting")
    default = ToolPermissionPolicy(
        tenant_id="default", employee_id="emp-1", allowed_tools=[],
        declared_servers=set(), guard=FakeGuard(),
    )
    assert default.mode == "tenant_open"
    assert default.check_tool(meta).allowed is True
    monkeypatch.setenv("CQ_EXTERNAL_TOOL_POLICY", "allowlist")
    allow = ToolPermissionPolicy(
        tenant_id="default", employee_id="emp-1", allowed_tools=[],
        declared_servers=set(), guard=FakeGuard(),
    )
    assert allow.mode == "allowlist"
    assert allow.check_tool(meta).allowed is False
    monkeypatch.setenv("CQ_EXTERNAL_TOOL_POLICY", "unknown-value")
    assert ToolPermissionPolicy(
        tenant_id="default", employee_id="emp-1", allowed_tools=[],
        declared_servers=set(), guard=FakeGuard(),
    ).mode == "tenant_open"


def test_permission_policy_tenant_open_and_allowlist():
    guard = FakeGuard(denied={"wecom.app-oa"})
    crm = _meta("mcp", "crm", "crm.search_customers")
    other = _meta("mcp", "erp", "erp.search_orders")
    wecom_oa = _meta("wecom", "wecom", "wecom.app-oa", category="approval")
    wecom_doc = _meta("wecom", "wecom", "wecom.app-doc", category="file")

    policy = ToolPermissionPolicy(
        tenant_id="default",
        employee_id="emp-1",
        allowed_tools=["crm.search_customers"],
        declared_servers={"crm"},
        guard=guard,
        mode="tenant_open",
    )
    assert policy.check_tool(crm).allowed is True
    assert policy.check_tool(other).allowed is False  # 未声明连接器
    assert policy.check_tool(other).reason == "permission"
    # tenant_open：企微沿用既有员工可用行为（未在 allowed 中也允许），但 ACL 仍生效
    assert policy.check_tool(wecom_doc).allowed is True
    denied = policy.check_tool(wecom_oa)
    assert denied.allowed is False
    assert denied.detail == "permission_acl 拒绝（数据出口过滤）"
    # 连接器未启用/未配置
    unconfigured = policy.check_tool(crm, connector_enabled=False)
    assert unconfigured.allowed is False and unconfigured.reason == "connector_unavailable"
    unconfigured2 = policy.check_tool(crm, connection_status="unconfigured")
    assert unconfigured2.reason == "connector_unavailable"

    # allowlist：额外要求员工 tools.allowed 显式允许（不替代 ACL / 场景包声明）
    allow = ToolPermissionPolicy(
        tenant_id="default",
        employee_id="emp-1",
        allowed_tools=["crm.search_customers", "wecom.app-doc"],
        declared_servers={"crm"},
        guard=FakeGuard(),
        mode="allowlist",
    )
    assert allow.check_tool(crm).allowed is True
    assert allow.check_tool(wecom_doc).allowed is True
    assert allow.check_tool(wecom_oa).allowed is False
    assert allow.check_tool(wecom_oa).reason == "permission"


def test_permission_policy_acl_refresh_and_user_hook():
    guard = FakeGuard()
    meta = _meta("mcp", "crm", "crm.search_customers")
    policy = ToolPermissionPolicy(
        tenant_id="default",
        employee_id="emp-1",
        allowed_tools=["crm.search_customers"],
        declared_servers={"crm"},
        guard=guard,
    )
    assert policy.check_tool(meta).allowed is True
    guard.denied.add("crm.search_customers")
    # 发现阶段使用缓存的 ACL 规则；加载/调用前显式 reload 或 guard 调用面实时拦截
    assert policy.check_tool(meta).allowed is True
    policy.reload_acl()
    assert policy.check_tool(meta).allowed is False

    user_policy = ToolPermissionPolicy(
        tenant_id="default",
        employee_id="emp-1",
        allowed_tools=["crm.search_customers"],
        declared_servers={"crm"},
        guard=FakeGuard(),
        user_authorizer=lambda _m: False,
    )
    assert user_policy.check_tool(meta).allowed is False
    assert "用户" in user_policy.check_tool(meta).detail


# ---------------------------------------------------------------- 发现策略
def test_rule_lexical_discovery_greeting_exact_and_provider_alias(monkeypatch):
    adapter = RuleLexicalAdapter()
    crm = _meta(
        "mcp", "crm", "crm.search_customers",
        description="按名称搜索客户（只读）", category="crm",
    )
    meeting = _meta(
        "wecom", "wecom", "wecom.app-meeting",
        description="企业微信会议日程接口：查询今日日程、创建会议", category="meeting",
    )
    approval = _meta(
        "wecom", "wecom", "wecom.app-oa",
        description="企业微信审批接口：提交审批、查询模板", category="approval",
    )
    tools = [crm, meeting, approval]

    # 自然问候：规则层直接判定无需外部工具
    assert adapter.discover(query="你好", tools=tools) == []
    assert adapter.discover(query="您好！", tools=tools) == []

    # 精确工具名优先
    ranked = adapter.discover(
        query="请调用 crm.search_customers 查询客户「西安」并回复结果", tools=tools,
    )
    assert ranked and ranked[0].meta.tool_name == "crm.search_customers"
    assert ranked[0].score >= 100
    assert "exact_name" in ranked[0].reason

    # 平台别名 + 分类关键词：只召回企微相关工具，且日程工具排前
    ranked = adapter.discover(query="请调用企业微信只读工具查询今日日程", tools=tools)
    assert ranked
    assert {item.meta.provider for item in ranked} == {"wecom"}
    assert ranked[0].meta.tool_name == "wecom.app-meeting"

    # 别名可通过环境变量覆盖
    monkeypatch.setenv(
        "CQ_TOOL_DISCOVERY_ALIASES", json.dumps({"wecom": ["企微通"]}),
    )
    merged = adapter.alias_map()
    assert merged["wecom"] == ["企微通"]  # env 覆盖对应键别名
    custom_ranked = adapter.discover(query="请用企微通查一查会议日程", tools=tools)
    assert custom_ranked and custom_ranked[0].meta.provider == "wecom"
    monkeypatch.delenv("CQ_TOOL_DISCOVERY_ALIASES")
    assert "企业微信" in adapter.alias_map()["wecom"]

    # provider/category 过滤
    filtered = adapter.discover(
        query="企业微信 审批", tools=tools, provider="wecom", category="approval",
    )
    assert [item.meta.tool_name for item in filtered] == ["wecom.app-oa"]


# ---------------------------------------------------------------- 注入预算
def test_injection_policy_count_token_char_hard_caps(monkeypatch):
    policy = ToolInjectionPolicy(
        InjectionLimits(inject_max=2, token_budget=100, char_hard_cap=200),
    )
    assert policy.check_add(count=0, chars=0, tokens=0, new_chars=150, new_tokens=40) == (True, "")
    assert policy.check_add(count=0, chars=0, tokens=0, new_chars=201, new_tokens=10)[1] == "budget_char_cap"
    assert policy.check_add(count=0, chars=150, tokens=0, new_chars=60, new_tokens=10)[1] == "budget_char_cap"
    assert policy.check_add(count=0, chars=0, tokens=90, new_chars=10, new_tokens=20)[1] == "budget_token"
    assert policy.check_add(count=0, chars=0, tokens=0, new_chars=10, new_tokens=101)[1] == "budget_token"
    assert policy.check_add(count=2, chars=0, tokens=0, new_chars=10, new_tokens=10)[1] == "inject_max"

    monkeypatch.setenv("CQ_TOOL_INJECT_MAX", "3")
    monkeypatch.setenv("CQ_TOOL_SCHEMA_TOKEN_BUDGET", "42")
    monkeypatch.setenv("CQ_TOOL_SCHEMA_CHAR_HARD_CAP", "999")
    limits = injection_limits()
    assert limits.inject_max == 3
    assert limits.token_budget == 42
    assert limits.char_hard_cap == 999


def test_validate_arguments_required_type_enum_nested():
    schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "top_k": {"type": "integer"},
            "mode": {"type": "string", "enum": ["read", "write"]},
            "payload": {
                "type": "object",
                "properties": {"id": {"type": "string"}},
                "required": ["id"],
            },
        },
        "required": ["query"],
    }
    assert validate_arguments(schema, {"query": "x", "top_k": 2, "mode": "read"}) is None
    assert "缺少必填参数" in validate_arguments(schema, {})
    assert "类型应为 string" in validate_arguments(schema, {"query": 1})
    assert "类型应为 integer" in validate_arguments(schema, {"query": "x", "top_k": True})
    assert "不在允许范围" in validate_arguments(schema, {"query": "x", "mode": "other"})
    assert "payload.id" in validate_arguments(schema, {"query": "x", "payload": {}})
    assert validate_arguments({}, {"any": 1}) is None


# ---------------------------------------------------------------- Active Tools
class _FakeProvider:
    def __init__(self, metas: list[ToolMetadata], sizes: dict[str, tuple[int, int]]):
        self._metas = {meta.tool_name: meta for meta in metas}
        self._sizes = sizes
        self.noted: list[tuple[str, str]] = []

    @property
    def has_external_sources(self) -> bool:
        return bool(self._metas)

    def metadata(self, *, refresh_acl: bool = False, provider=None, category=None):
        return list(self._metas.values())

    def get_any_meta(self, ref: str) -> ToolMetadata | None:
        if ref in self._metas:
            return self._metas[ref]
        return next((m for m in self._metas.values() if m.tool_id == ref), None)

    async def materialize(self, meta: ToolMetadata) -> LoadedExternalTool:
        chars, tokens = self._sizes[meta.tool_name]
        spec = ToolSpec(name=meta.tool_name, description="x" * max(0, chars - len(meta.tool_name)), parameters={})
        # 保证 schema_size 与给定 chars 量级一致（测试预算边界用）
        async def _fn(tc: Any) -> Any:
            return {"ok": True}

        return LoadedExternalTool(
            tool_id=meta.tool_id,
            tool_name=meta.tool_name,
            meta=meta,
            spec=spec,
            fn=_fn,
            chars=chars,
            tokens_est=tokens,
        )

    def note_not_injected(self, name: str, reason: str) -> None:
        self.noted.append((name, reason))
        from cangqing_product.runtime.observability.metrics import record_not_injected

        record_not_injected(name, reason)


async def test_active_tool_set_budget_truncation_and_load_errors(monkeypatch):
    monkeypatch.setenv("CQ_TOOL_INJECT_MAX", "1")
    monkeypatch.setenv("CQ_TOOL_SCHEMA_CHAR_HARD_CAP", "500")
    monkeypatch.setenv("CQ_TOOL_SCHEMA_TOKEN_BUDGET", "125")
    metas = [
        _meta("mcp", "crm", "crm.search_customers", description="搜索客户"),
        _meta("mcp", "crm", "crm.get_customer", description="查询客户详情"),
    ]
    provider = _FakeProvider(
        metas,
        {"crm.search_customers": (120, 30), "crm.get_customer": (120, 30)},
    )
    policy = ToolPermissionPolicy(
        tenant_id="default",
        employee_id="emp-1",
        allowed_tools=["crm.search_customers", "crm.get_customer"],
        declared_servers={"crm"},
        guard=FakeGuard(),
    )
    metrics_token = None
    metrics = RunMetrics(run_id="r-budget", session_id="s", employee_id="emp-1")
    metrics_token = set_current_metrics(metrics)
    try:
        active = ActiveToolSet(
            provider=provider,  # type: ignore[arg-type]
            policy=policy,
            internal_specs=[ToolSpec(name="internal.keep", description="内部", parameters={})],
            internal_fns={"internal.keep": lambda tc: None},
        )
        await active.auto_inject("crm 搜索客户")
        # inject_max=1：只注入 1 个外部工具，第二个记录 inject_max
        assert active.external_count == 1
        assert any(reason == "inject_max" for _, reason in provider.noted)
        loaded = active.get_loaded("crm.search_customers")
        assert loaded is not None

        result = await active.load_tool(tool_id="mcp:crm:get_customer")
        assert result["ok"] is False
        assert result["error"] == "inject_max"
        # 工具发现返回轻量结果（无 input_schema），且不加载
        discovered = await active.discover_tools(query="crm 客户")
        assert discovered["tools"] and "input_schema" not in discovered["tools"][0]
        assert discovered["tools"][0]["tool_name"] in {"crm.search_customers", "crm.get_customer"}

        # 同一 Run 内重复 load 不重复注入
        again = await active.load_tool(tool_id="mcp:crm:search_customers")
        assert again["ok"] is True and again.get("already_loaded") is True

        active.clear()
        assert active.external_count == 0
        assert active.specs() and all(not s.name.startswith("crm.") for s in active.specs())
        snapshot = metrics.snapshot()
        assert snapshot["tools"]["not_injected_total"] >= 2
    finally:
        if metrics_token is not None:
            reset_current_metrics(metrics_token)


async def test_active_tool_set_char_cap_rejects_single_tool(monkeypatch):
    monkeypatch.setenv("CQ_TOOL_SCHEMA_CHAR_HARD_CAP", "50")
    meta = _meta("mcp", "crm", "crm.search_customers", description="客户")
    provider = _FakeProvider([meta], {meta.tool_name: (80, 20)})
    policy = ToolPermissionPolicy(
        tenant_id="default",
        employee_id="emp-1",
        allowed_tools=[meta.tool_name],
        declared_servers={"crm"},
        guard=FakeGuard(),
    )
    active = ActiveToolSet(
        provider=provider,  # type: ignore[arg-type]
        policy=policy,
        internal_specs=[],
        internal_fns={},
    )
    result = await active.load_tool(tool_id=meta.tool_id)
    assert result["ok"] is False
    assert result["error"] == "budget_char_cap"
    assert active.external_count == 0


async def test_meta_tools_and_tokens_constant_with_many_external_tools(monkeypatch):
    """外部工具 10→200：普通问候不注入外部 Schema、Token 不随工具数线性增长。"""
    monkeypatch.setenv("CQ_TOOL_DISCOVERY_TOP_K", "8")
    monkeypatch.setenv("CQ_TOOL_INJECT_MAX", "6")

    def _run_with_count(count: int) -> tuple[int, int, dict[str, Any]]:
        metas = [
            _meta(
                "mcp", f"srv{i}", f"srv{i}.search_items_{i}",
                description=f"平台{i}查询条目", category="general",
            )
            for i in range(count)
        ]
        provider = _FakeProvider(metas, {m.tool_name: (80, 20) for m in metas})
        policy = ToolPermissionPolicy(
            tenant_id="default",
            employee_id="emp-1",
            allowed_tools=[m.tool_name for m in metas],
            declared_servers={f"srv{i}" for i in range(count)},
            guard=FakeGuard(),
        )
        active = ActiveToolSet(
            provider=provider,  # type: ignore[arg-type]
            policy=policy,
            internal_specs=[ToolSpec(name="kb.search", description="内部检索", parameters={})],
            internal_fns={"kb.search": lambda tc: None},
        )
        active.add_meta_tools()
        return active

    async def _check(count: int):
        active = _run_with_count(count)
        await active.auto_inject("你好")
        assert active.external_count == 0
        discovered = await active.discover_tools(query="平台7 查询")
        assert len(discovered["tools"]) <= 8  # top_k 上限
        return active.tool_stats(), discovered

    stats10, _ = await _check(10)
    stats200, discovered200 = await _check(200)
    # 仅内部工具 + 2 个元工具，字符数不随外部工具总量增长
    assert stats10[1] == stats200[1] == 3
    assert stats10[2] == stats200[2]
    assert len(discovered200["tools"]) <= 8


class _FakeWecomRuntime:
    def __init__(self, tools: list[Any]) -> None:
        self.tools = tools
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self):
        return list(self.tools)

    async def call_tool(self, name: str, arguments: dict[str, Any]):
        self.calls.append((name, arguments))
        return {"ok": True, "data": {"action": arguments.get("action")}}


def _wecom_tool(name: str, description: str):
    from cangqing_product.runtime.connectors.base import ConnectorTool

    return ConnectorTool(
        name=name,
        description=description,
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string"},
                "payload": {"type": "object"},
            },
            "required": ["action"],
        },
    )


async def test_wecom_dynamic_provider_only_wecom_tools_and_materialize_confirm(tmp_path, monkeypatch):
    from cangqing_product.runtime.connectors.catalog import build_catalog_and_schema
    from cangqing_product.runtime.connectors.manager import ConnectorTarget
    from cangqing_product.runtime.connectors.toolset import ExternalToolProvider
    from cangqing_product.runtime.wecom import mcp_tools as wecom_tools
    from cangqing_product.runtime.wecom.mcp_tools import (
        _wecom_confirmation_resolver,
        _wecom_read_only_resolver,
        materialize_wecom_tool,
    )

    meeting = _wecom_tool(
        "app-meeting",
        "- meeting_list_by_user [meeting.read]：userid\n"
        "- meeting_create [meeting.write]：admin_userid",
    )
    oa = _wecom_tool(
        "app-oa",
        "- approval_template_get [approval.read]：template_id\n"
        "- approval_submit [approval.write]：creator_userid",
    )
    catalog, _ = build_catalog_and_schema(
        provider="wecom",
        connector_id="wecom",
        tenant_id="default",
        fingerprint="fp-wecom",
        tools=[meeting, oa],
        fetched_at=0.0,
        read_only_resolver=_wecom_read_only_resolver,
        requires_confirmation_resolver=_wecom_confirmation_resolver,
    )

    class _FakeManager:
        def peek_catalog(self, tenant_id, provider, connector_id, *, fingerprint=None):
            if provider == "wecom" and connector_id == "wecom":
                if fingerprint is None or fingerprint == "fp-wecom":
                    return catalog
            return None

        async def invalidate(self, **kwargs):
            return 0

    target = ConnectorTarget(
        tenant_id="default",
        provider="wecom",
        connector_id="wecom",
        fingerprint="fp-wecom",
        factory=lambda: _FakeWecomRuntime([meeting, oa]),
    )

    async def _fake_build_target(_db):
        return target

    monkeypatch.setattr(wecom_tools, "build_wecom_target", _fake_build_target)
    monkeypatch.setenv("CQ_TOOL_INJECT_MAX", "1")
    monkeypatch.setenv("CQ_TOOL_SCHEMA_CHAR_HARD_CAP", "8000")
    monkeypatch.setenv("CQ_TOOL_SCHEMA_TOKEN_BUDGET", "1500")

    policy = ToolPermissionPolicy(
        tenant_id="default",
        employee_id="emp-1",
        allowed_tools=["wecom.app-meeting"],
        declared_servers=set(),
        guard=FakeGuard(),
        mode="allowlist",
    )
    provider = ExternalToolProvider(
        db=None,
        tenant_id="default",
        employee_id="emp-1",
        user_id="alice",
        channel="web",
        session_id="s1",
        allowed_tools=["wecom.app-meeting"],
        declared_connectors=[],
        registry=SimpleNamespace(configured=lambda _n: False, config=lambda _n: None, names=lambda: []),
        policy=policy,
        manager=_FakeManager(),
    )
    fake_runtime = _FakeWecomRuntime([meeting, oa])
    provider._wecom_runtime = fake_runtime
    await provider.prepare("请用企业微信查询今日日程")
    visible = provider.metadata(refresh_acl=True)
    # allowlist 模式：只暴露员工显式允许的企微工具
    assert [meta.tool_name for meta in visible] == ["wecom.app-meeting"]

    # 写操作仍走既有 interrupt 人工确认（动态物化不绕过）
    import langgraph.types as langgraph_types

    captured: list[dict[str, Any]] = []
    monkeypatch.setattr(
        langgraph_types, "interrupt",
        lambda payload: captured.append(payload) or "确认",
    )
    spec, fn = await materialize_wecom_tool(
        fake_runtime, "app-oa", channel="web", user_id=None,
    )
    assert spec.name == "wecom.app-oa"
    approved = await fn(
        ToolCall(
            id="w1", name="wecom.app-oa",
            args={"action": "approval_submit", "payload": {"template_id": "t1"}},
        )
    )
    assert approved["ok"] is True
    assert captured and captured[0]["tool"] == "wecom.app-oa"
    monkeypatch.setattr(langgraph_types, "interrupt", lambda payload: "取消")
    denied = await fn(
        ToolCall(
            id="w2", name="wecom.app-oa",
            args={"action": "approval_submit", "payload": {"template_id": "t1"}},
        )
    )
    assert denied["code"] == "CONFIRMATION_REQUIRED"
    assert len(fake_runtime.calls) == 1

    # 动态 Active Tools：仅注入企微相关工具（inject_max=1 时优先日程工具）
    active = ActiveToolSet(
        provider=provider,
        policy=policy,
        internal_specs=[],
        internal_fns={},
    )
    await active.auto_inject("请用企业微信查询今日日程")
    assert active.external_count == 1
    assert active.get_loaded("wecom.app-meeting") is not None
    assert all(name.startswith("wecom.") for name in active._external)


# ---------------------------------------------------------------- Router
async def test_router_rechecks_permission_and_validates_arguments():
    meta = _meta("mcp", "crm", "crm.search_customers", description="搜索客户")
    guard = FakeGuard()
    policy = ToolPermissionPolicy(
        tenant_id="default",
        employee_id="emp-1",
        allowed_tools=["crm.search_customers"],
        declared_servers={"crm"},
        guard=guard,
    )
    calls: list[dict[str, Any]] = []

    async def raw_fn(tc: ToolCall) -> Any:
        calls.append(dict(tc.args or {}))
        return {"ok": True, "rows": []}

    spec = ToolSpec(
        name="crm.search_customers",
        description="",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    )

    async def get_fn(_name: str):
        async def guarded(tc: ToolCall) -> Any:
            if guard.is_denied("emp-1", tc.name):
                return {"error": "permission_denied", "detail": "acl"}
            return await raw_fn(tc)

        return guarded

    connector_state = {"ok": True, "detail": ""}

    async def connector_check(_meta: ToolMetadata):
        return connector_state["ok"], connector_state["detail"]

    router = ToolRouter(
        get_fn=get_fn,
        get_metadata=lambda name: meta if name == meta.tool_name else None,
        get_spec=lambda name: spec if name == meta.tool_name else None,
        policy=policy,
        connector_check=connector_check,
    )
    # 参数校验失败不执行外部调用
    bad = await router.run(ToolCall(id="1", name=meta.tool_name, args={}))
    assert bad["ok"] is False and bad["error"] == "invalid_arguments"
    assert calls == []
    # 正常调用
    ok = await router.run(ToolCall(id="2", name=meta.tool_name, args={"query": "西安"}))
    assert ok["ok"] is True and len(calls) == 1
    # ACL 动态变化后由 guarded fn 实时拒绝（Router 不绕过）
    guard.denied.add(meta.tool_name)
    denied = await router.run(ToolCall(id="3", name=meta.tool_name, args={"query": "西安"}))
    assert denied["error"] == "permission_denied"
    assert len(calls) == 1
    # 连接器当前不可用（配置停用/凭据变化）
    guard.denied.clear()
    connector_state.update(ok=False, detail="连接器已停用或删除")
    unavailable = await router.run(ToolCall(id="4", name=meta.tool_name, args={"query": "西安"}))
    assert unavailable["ok"] is False and unavailable["error"] == "connector_unavailable"
    assert len(calls) == 1


# ---------------------------------------------------------------- 端到端
class _ScriptedModel:
    provider = "scripted"
    model = "scripted"

    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.seen_tools: list[list[str]] = []

    async def ainvoke(self, messages: list[dict[str, Any]], tools: list[Any] | None = None):
        names = [str(getattr(tool, "name", "")) for tool in (tools or [])]
        self.seen_tools.append(names)
        return self.handler(len(self.seen_tools) - 1, names, messages)


def _setup_crm_kernel(tmp_path: Path, monkeypatch, model: Any, *, db_config: bool = False):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_WECOM_MCP_ENABLED", "0")
    if not db_config:
        monkeypatch.setenv(
            "CQ_MCP_CONNECTORS",
            json.dumps(
                {
                    "crm": {
                        "command": sys.executable,
                        "args": [str(MCP_FIXTURE)],
                        "cwd": str(MCP_FIXTURE.parent),
                    }
                }
            ),
        )
    db = Database(f"sqlite:///{tmp_path}/dynamic.db")
    db.init()
    if db_config:
        from cangqing_product.runtime.connectors.store import ConnectorStore

        ConnectorStore(db).upsert(
            name="crm",
            command=sys.executable,
            args=[str(MCP_FIXTURE)],
            cwd=str(MCP_FIXTURE.parent),
            enabled=True,
            timeout_seconds=30,
        )
    data = json.loads(json.dumps(parse_pack_file(FIXTURE / "pack.yaml")))
    data["pack"]["id"] = "crm-dynamic-employee"
    data["pack"]["version"] = "1.0.0"
    data["persona"]["name"] = "CRM 动态员工"
    data["tools"]["allowed"] = ["crm.search_customers"]
    data["tools"]["connectors"] = [
        {"type": "mcp", "server": "crm", "mode": "read-only"}
    ]
    import_pack(
        data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev(),
        employee_id="crm-dynamic-employee", ingest_knowledge=False,
    )
    projects = ProjectStore(db, data_root=tmp_path / "data")
    project = projects.create(
        name="P0C2 项目", employee_id="crm-dynamic-employee", owner_id="alice",
    )
    session = projects.create_session(project["id"], "alice")
    runner = KernelRunner(db, model=model, tenant_id="default")
    return db, projects, project, session, runner


async def test_e2e_dynamic_discover_load_and_resident_cache(tmp_path, monkeypatch):
    from cangqing_product.runtime.connectors.mcp import McpConnector

    list_calls = {"count": 0}
    call_calls = {"count": 0}
    orig_list = McpConnector.list_tools
    orig_call = McpConnector.call_tool

    async def _list(self, *args, **kwargs):
        list_calls["count"] += 1
        return await orig_list(self, *args, **kwargs)

    async def _call(self, *args, **kwargs):
        call_calls["count"] += 1
        return await orig_call(self, *args, **kwargs)

    monkeypatch.setattr(McpConnector, "list_tools", _list)
    monkeypatch.setattr(McpConnector, "call_tool", _call)

    def handler(index: int, names: list[str], messages: list[dict[str, Any]]) -> ModelReply:
        if index == 0:
            assert "crm.search_customers" not in names
            assert "tool.discover" in names and "tool.load" in names
            return ModelReply(
                tool_calls=[
                    ToolCall(id="d1", name="tool.discover", args={"query": "crm 客户"})
                ],
                model="scripted",
            )
        if index == 1:
            # tool.discover 只读本地目录：不启动连接器、不返回 crm schema
            assert "crm.search_customers" not in names
            assert list_calls["count"] == 0
            return ModelReply(
                tool_calls=[
                    ToolCall(
                        id="l1", name="tool.load",
                        args={"tool_id": "mcp:crm:search_customers"},
                    )
                ],
                model="scripted",
            )
        if index == 2:
            assert "crm.search_customers" in names
            return ModelReply(
                tool_calls=[
                    ToolCall(
                        id="c1", name="crm.search_customers", args={"query": "西安"},
                    )
                ],
                model="scripted",
            )
        assert any(m.get("role") == "tool" and "1024" in str(m.get("content")) for m in messages)
        return ModelReply(text="已查到客户 1024。", model="scripted")

    model = _ScriptedModel(handler)
    db, projects, project, session, runner = _setup_crm_kernel(tmp_path, monkeypatch, model)
    try:
        result = await runner.run(
            "crm-dynamic-employee",
            "请帮我处理一个外部平台的事情。",
            channel="web",
            chat_id="c-dyn-1",
            user_id="alice",
            project_id=project["id"],
            session_id=session["session_id"],
        )
        assert result.status == "completed"
        assert "1024" in result.final_text
        assert list_calls["count"] == 1  # 首次物化才 tools/list；tool.load 正常路径读缓存
        assert call_calls["count"] == 1

        # 第二次 Run：显式点名触发自动发现，仍复用 Schema Cache 与常驻连接
        model2 = _ScriptedModel(
            lambda i, names, _m: ModelReply(text="好的", model="scripted")
        )
        result2 = await runner.run(
            "crm-dynamic-employee",
            "请调用 crm.search_customers 查询客户「西安」并回复结果。",
            channel="web",
            chat_id="c-dyn-2",
            user_id="alice",
            project_id=project["id"],
            model=model2,
        )
        assert result2.status == "completed"
        assert "crm.search_customers" in model2.seen_tools[0]
        assert list_calls["count"] == 1  # 未重复 tools/list

        # 第三次 Run：普通问候不注入任何外部 Schema（Active Tools 按 Run 隔离并在结束清理）
        model3 = _ScriptedModel(
            lambda i, names, _m: ModelReply(text="你好", model="scripted")
        )
        result3 = await runner.run(
            "crm-dynamic-employee",
            "你好",
            channel="web",
            chat_id="c-dyn-3",
            user_id="alice",
            project_id=project["id"],
            model=model3,
        )
        assert result3.status == "completed"
        assert all(not name.startswith("crm.") for name in model3.seen_tools[0])

        # 审计：tool.discover/tool.load/crm 工具调用均留痕（不重复）
        rows = db.query(
            "SELECT event_type, payload FROM audit_event WHERE event_type = 'tool_call'"
        )
        tools = []
        for _event, payload in rows:
            try:
                tools.append(json.loads(payload).get("tool"))
            except Exception:
                pass
        assert "tool.discover" in tools and "tool.load" in tools
        assert tools.count("crm.search_customers") >= 1
    finally:
        await get_connector_runtime_manager().shutdown()
        await runner.aclose()
        db.close()


async def test_e2e_call_time_acl_change_denies_and_audits(tmp_path, monkeypatch):
    meta = _meta("mcp", "crm", "crm.search_customers")
    state = {"denied_emitted": False}

    def handler(index: int, names: list[str], messages: list[dict[str, Any]]) -> ModelReply:
        if index == 0:
            assert "crm.search_customers" in names
            # 工具已激活后动态撤销权限：调用面必须实时拒绝并留痕
            state["denied_emitted"] = True
            return ModelReply(
                tool_calls=[
                    ToolCall(id="c1", name="crm.search_customers", args={"query": "西安"})
                ],
                model="scripted",
            )
        return ModelReply(text="已处理", model="scripted")

    class _InsertDenyModel(_ScriptedModel):
        async def ainvoke(self, messages, tools=None):
            if len(self.seen_tools) == 0:
                db_holder["db"].execute(
                    "INSERT INTO permission_acl "
                    "(tenant_id, subject, resource, rows, fields, effect) "
                    "VALUES ('default', 'crm-dynamic-employee', 'crm.search_customers', NULL, NULL, 'deny')"
                )
            return await super().ainvoke(messages, tools=tools)

    model = _InsertDenyModel(handler)
    db_holder: dict[str, Any] = {}
    db, projects, project, session, runner = _setup_crm_kernel(tmp_path, monkeypatch, model)
    db_holder["db"] = db
    try:
        result = await runner.run(
            "crm-dynamic-employee",
            "请调用 crm.search_customers 查询客户「西安」并回复结果。",
            channel="web",
            chat_id="c-deny",
            user_id="alice",
            project_id=project["id"],
            session_id=session["session_id"],
        )
        assert result.status == "completed"
        assert state["denied_emitted"]
        # 模型收到 permission_denied 占位，且审计写入 permission_denied
        rows = db.query(
            "SELECT event_type, payload FROM audit_event WHERE event_type = 'permission_denied'"
        )
        assert rows
        assert any("crm.search_customers" in str(payload) for _, payload in rows)
    finally:
        await get_connector_runtime_manager().shutdown()
        await runner.aclose()
        db.close()


async def test_e2e_connector_disabled_mid_run_blocks_call(tmp_path, monkeypatch):
    from cangqing_product.runtime.connectors.store import ConnectorStore

    calls = {"count": 0}
    state = {"blocked": False}

    class _DisableConnectorModel(_ScriptedModel):
        async def ainvoke(self, messages, tools=None):
            if len(self.seen_tools) == 0:
                assert any(
                    getattr(tool, "name", "") == "crm.search_customers"
                    for tool in (tools or [])
                )
                ConnectorStore(db_holder["db"]).upsert(name="crm", enabled=False)
            return await super().ainvoke(messages, tools=tools)

    def handler(index: int, names: list[str], messages: list[dict[str, Any]]) -> ModelReply:
        if index == 0:
            return ModelReply(
                tool_calls=[
                    ToolCall(id="c1", name="crm.search_customers", args={"query": "西安"})
                ],
                model="scripted",
            )
        tool_contents = [
            str(m.get("content") or "")
            for m in messages
            if m.get("role") == "tool"
        ]
        state["blocked"] = any("connector_unavailable" in item for item in tool_contents)
        return ModelReply(text="已处理", model="scripted")

    model = _DisableConnectorModel(handler)
    db_holder: dict[str, Any] = {}
    db, projects, project, session, runner = _setup_crm_kernel(
        tmp_path, monkeypatch, model, db_config=True,
    )
    db_holder["db"] = db

    from cangqing_product.runtime.connectors.mcp import McpConnector

    original_call = McpConnector.call_tool

    async def _count_call(self, *args, **kwargs):
        calls["count"] += 1
        return await original_call(self, *args, **kwargs)

    monkeypatch.setattr(McpConnector, "call_tool", _count_call)
    try:
        result = await runner.run(
            "crm-dynamic-employee",
            "请调用 crm.search_customers 查询客户「西安」并回复结果。",
            channel="web",
            chat_id="c-deny-disabled",
            user_id="alice",
            project_id=project["id"],
            session_id=session["session_id"],
        )
        assert result.status == "completed"
        assert calls["count"] == 0  # 配置停用后 Router 实时拒绝，不调用连接器
        assert state["blocked"] is True
    finally:
        await get_connector_runtime_manager().shutdown()
        await runner.aclose()
        db.close()
