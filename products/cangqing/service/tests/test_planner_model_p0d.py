"""P0-D：规划器门控/超时/降级指标、模型客户端复用、默认模型缓存与 Prompt/Schema 去重。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolSpec
from cangqing_product.runtime.kernel.llm.openai_compatible import (
    OpenAICompatibleModel,
    close_model_http_clients,
    reset_model_http_clients,
)
from cangqing_product.runtime.kernel.llm.registry import (
    get_model,
    reset_model_config_cache,
)
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.kernel.runner.prompt_assembler import PromptAssembler
from cangqing_product.runtime.kernel.runner.sessions import get_or_create_session
from cangqing_product.runtime.kernel.team.planner import (
    DEFAULT_PLAN_TIMEOUT,
    Planner,
    plan_gate,
    should_plan,
)
from cangqing_product.runtime.kernel.team.router import TeamRouter
from cangqing_product.runtime.observability.metrics import (
    RunMetrics,
    reset_current_metrics,
    set_current_metrics,
)
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "tests_legacy" / "fixtures" / "contract-reviewer"

CARDS = [
    {"employee_id": "primary", "name": "主员工", "is_primary": True},
    {"employee_id": "specialist", "name": "专员", "is_primary": False},
]


def _plan() -> dict[str, Any]:
    return {
        "needs_collaboration": True,
        "confidence": 0.9,
        "stages": [
            {"goal": "分析", "employee_id": "specialist", "depends_on": []},
            {"goal": "汇总", "employee_id": "primary", "depends_on": [0]},
        ],
        "reason": "两阶段协作",
    }


# ---------------------------------------------------------------- 规划门控
def test_plan_gate_and_should_plan_lightweight():
    assert DEFAULT_PLAN_TIMEOUT == 5.0
    assert plan_gate("请先分析然后汇总", member_count=1) is False
    assert plan_gate("你好", member_count=2) is False
    assert plan_gate("请用两句话解释什么是合同的不可抗力条款", member_count=2) is False
    assert plan_gate("请先分析真题，然后组织稿件", member_count=2) is True
    assert plan_gate("分析后汇总", member_count=1, explicit=True) is True
    # should_plan 直接调用也收紧为“需要多阶段意图”
    assert should_plan("请用两句话解释什么是合同的不可抗力条款", CARDS) is False
    assert should_plan("请先分析真题，然后组织稿件", CARDS) is True
    assert should_plan("短", CARDS[:1], explicit=True) is True


async def test_planner_timeout_and_degrade_metrics(caplog):
    class _SlowModel:
        provider = "mock"

        async def ainvoke(self, messages, tools=None):
            await asyncio.sleep(0.2)
            return ModelReply(text=json.dumps(_plan(), ensure_ascii=False), model="mock")

    class _FailModel:
        provider = "mock"

        async def ainvoke(self, messages, tools=None):
            raise RuntimeError("model unavailable")

    class _SuccessModel:
        provider = "mock"

        async def ainvoke(self, messages, tools=None):
            return ModelReply(text=json.dumps(_plan(), ensure_ascii=False), model="mock")

    class _DeclineModel:
        provider = "mock"

        async def ainvoke(self, messages, tools=None):
            return ModelReply(
                text=json.dumps({"needs_collaboration": False}, ensure_ascii=False),
                model="mock",
            )

    # timeout
    metrics = RunMetrics(run_id="r-timeout")
    token = set_current_metrics(metrics)
    try:
        result = await Planner(_SlowModel(), timeout=0.05).plan(
            "先分析再汇总", CARDS, primary_id="primary",
        )
        assert result is None
        snap = metrics.snapshot()
        assert snap["planning"]["timeout"] == 1
        assert snap["planning"]["model_calls"] == 1
        assert snap["planning"]["success"] == 0
    finally:
        reset_current_metrics(token)

    # failure -> degraded
    metrics = RunMetrics(run_id="r-degrade")
    token = set_current_metrics(metrics)
    try:
        result = await Planner(_FailModel(), timeout=1.0).plan(
            "先分析再汇总", CARDS, primary_id="primary",
        )
        assert result is None
        assert metrics.snapshot()["planning"]["degraded"] == 1
    finally:
        reset_current_metrics(token)

    # success
    metrics = RunMetrics(run_id="r-success")
    token = set_current_metrics(metrics)
    try:
        result = await Planner(_SuccessModel(), timeout=1.0).plan(
            "先分析再汇总", CARDS, primary_id="primary",
        )
        assert result is not None
        assert metrics.snapshot()["planning"]["success"] == 1
    finally:
        reset_current_metrics(token)

    # declined
    metrics = RunMetrics(run_id="r-decline")
    token = set_current_metrics(metrics)
    try:
        assert await Planner(_DeclineModel(), timeout=1.0).plan(
            "先分析再汇总", CARDS, primary_id="primary",
        ) is None
        assert metrics.snapshot()["planning"]["declined"] == 1
    finally:
        reset_current_metrics(token)


def _setup_team_db(tmp_path: Path) -> tuple[Database, str, str]:
    db = Database(f"sqlite:///{tmp_path}/planner-gate.db")
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    second = json.loads(json.dumps(data))
    second["pack"]["id"] = "specialist-pack-p0d"
    second["pack"]["version"] = "1.0.0"
    second["persona"]["name"] = "专项专员"
    import_pack(second, db, content_root=FIXTURE, employee_id="specialist-p0d")
    project = ProjectStore(db).create(
        name="P0D 协作项目", employee_id="contract-reviewer", owner_id="alice",
    )
    TeamRouter(db).set_team(project["id"], ["specialist-p0d"])
    session = ProjectStore(db).create_session(project["id"], "alice")
    return db, project["id"], session["session_id"]


class _RecordingModel:
    provider = "mock"

    def __init__(self, text: str = "done") -> None:
        self.text = text
        self.calls = 0
        self.prompts: list[str] = []

    async def ainvoke(self, messages, tools=None):
        self.calls += 1
        self.prompts.append("\n".join(str(m.get("content") or "") for m in messages))
        if "多智能体任务计划器" in self.prompts[-1]:
            return ModelReply(
                text=json.dumps(
                    {
                        "needs_collaboration": True,
                        "confidence": 0.95,
                        "stages": [
                            {"goal": "分析真题", "employee_id": "specialist-p0d", "depends_on": []},
                            {"goal": "组织稿件", "employee_id": "contract-reviewer", "depends_on": [0]},
                        ],
                        "reason": "两阶段协作",
                    },
                    ensure_ascii=False,
                ),
                model="mock",
            )
        return ModelReply(text=self.text, model="mock")


async def test_executor_planner_gate_skips_cards_for_simple_and_single_member(tmp_path, monkeypatch):
    db, project_id, session_id = _setup_team_db(tmp_path)
    cards_built = {"count": 0}
    original = TeamRouter.build_agent_cards

    def counting(self, pid: str):
        cards_built["count"] += 1
        return original(self, pid)

    monkeypatch.setattr(TeamRouter, "build_agent_cards", counting)

    model = _RecordingModel()
    runner = KernelRunner(db, model=model)
    try:
        # 团队 ≥2 但简单问答/问候：不构建能力卡、不调规划模型
        for text in ("你好", "请用两句话解释什么是合同的不可抗力条款"):
            metrics = RunMetrics(run_id="r-skip")
            token = set_current_metrics(metrics)
            try:
                plan = await runner._maybe_plan(
                    project_id, "contract-reviewer", text, session_id, "web",
                    model=model,
                )
                assert plan is None
                assert metrics.snapshot()["planning"]["skipped"] == 1
                assert metrics.snapshot()["planning"]["triggered"] is False
            finally:
                reset_current_metrics(token)
        assert cards_built["count"] == 0
        assert model.calls == 0

        # 单成员项目即使复杂任务也门控跳过（不构建能力卡）
        solo_project = ProjectStore(db).create(
            name="单成员项目", employee_id="contract-reviewer", owner_id="alice",
        )
        solo_session = ProjectStore(db).create_session(solo_project["id"], "alice")
        plan = await runner._maybe_plan(
            solo_project["id"], "contract-reviewer", "请先分析真题，然后组织一份稿件",
            solo_session["session_id"], "web", model=model,
        )
        assert plan is None
        assert cards_built["count"] == 0
        assert model.calls == 0

        # 团队 ≥2 且多阶段：正常进入规划并产出计划
        metrics = RunMetrics(run_id="r-plan")
        token = set_current_metrics(metrics)
        try:
            plan = await runner._maybe_plan(
                project_id, "contract-reviewer",
                "请先分析真题的题型和考点，然后按结论组织一份稿件",
                session_id, "web", model=model,
            )
            assert plan is not None
            snap = metrics.snapshot()
            assert snap["planning"]["triggered"] is True
            assert snap["planning"]["success"] == 1
            assert snap["planning"]["model_calls"] == 1
            assert snap["planning"]["skipped"] == 0
        finally:
            reset_current_metrics(token)
        assert cards_built["count"] == 1
        assert model.calls == 1
        assert "多智能体任务计划器" in model.prompts[0]
    finally:
        await runner.aclose()
        db.close()


# ---------------------------------------------------------------- 模型配置缓存
def test_default_model_config_cache_and_invalidation(tmp_path, monkeypatch):
    from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore

    monkeypatch.setenv("CQ_LLM_PROVIDER", "database")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.delenv("CQ_MODEL_CONFIG_CACHE_TTL_SECONDS", raising=False)
    monkeypatch.delenv("CQ_MODEL_CONFIG_CACHE_ENABLED", raising=False)
    reset_model_config_cache()
    db = Database(f"sqlite:///{tmp_path}/models.db")
    db.init()
    store = ModelConfigStore(db, tenant_id="default")
    created = store.create(
        name="测试供应商",
        template_id="deepseek",
        base_url="https://api.example.com/v1",
        api_key="secret-1",
        models=["m1"],
        default_model="m1",
    )

    calls = {"default": 0}
    original_default = ModelConfigStore.default_provider

    def counting(self):
        calls["default"] += 1
        return original_default(self)

    monkeypatch.setattr(ModelConfigStore, "default_provider", counting)

    model1 = get_model(db=db, tenant_id="default")
    model2 = get_model(db=db, tenant_id="default")
    assert calls["default"] == 1  # 第二轮命中配置缓存，不重复查库/解密
    assert model1.base_url == model2.base_url == "https://api.example.com/v1"
    assert model1.model == "m1" and model1.api_key == "secret-1"
    assert model1 is not model2  # 每轮可独立持有配置，共享底层 HTTP 客户端

    # 配置变更主动失效
    store.update(created.id, base_url="https://api2.example.com/v1")
    model3 = get_model(db=db, tenant_id="default")
    assert calls["default"] == 2
    assert model3.base_url == "https://api2.example.com/v1"

    # TTL=0 关闭缓存命中
    monkeypatch.setenv("CQ_MODEL_CONFIG_CACHE_TTL_SECONDS", "0")
    get_model(db=db, tenant_id="default")
    get_model(db=db, tenant_id="default")
    assert calls["default"] == 4

    # 开关关闭
    monkeypatch.setenv("CQ_MODEL_CONFIG_CACHE_ENABLED", "0")
    monkeypatch.setenv("CQ_MODEL_CONFIG_CACHE_TTL_SECONDS", "60")
    get_model(db=db, tenant_id="default")
    assert calls["default"] == 5
    reset_model_config_cache()
    db.close()


# ---------------------------------------------------------------- HTTP 客户端复用
class _FakeSSEResponse:
    headers = {"content-type": "text/event-stream"}
    status_code = 200

    def __init__(self, text: str = "hi") -> None:
        self._lines = [
            'data: {"choices":[{"delta":{"content":"%s"}}]}' % text,
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
            "data: [DONE]",
        ]

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aread(self) -> bytes:
        return b""


class _FakeStreamContext:
    async def __aenter__(self):
        return _FakeSSEResponse()

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeAsyncClient:
    instances: list["_FakeAsyncClient"] = []

    def __init__(self, timeout=None, **kwargs) -> None:
        self.timeout = timeout
        self.requests: list[dict[str, Any]] = []
        self.is_closed = False
        type(self).instances.append(self)

    def stream(self, method, url, json=None, headers=None, **kwargs):
        self.requests.append(
            {"method": method, "url": url, "json": json, "headers": dict(headers or {})}
        )
        return _FakeStreamContext()

    async def aclose(self) -> None:
        self.is_closed = True


async def test_openai_client_reused_by_endpoint_timeout_and_released(monkeypatch):
    from cangqing_product.runtime.kernel.llm import openai_compatible

    _FakeAsyncClient.instances.clear()
    reset_model_http_clients()
    monkeypatch.setattr(openai_compatible.httpx, "AsyncClient", _FakeAsyncClient)
    try:
        model = OpenAICompatibleModel(
            base_url="http://model.fake/v1", api_key="key-1", model="m", timeout=10,
        )
        reply1 = await model.ainvoke([{"role": "user", "content": "hi"}])
        reply2 = await model.ainvoke([{"role": "user", "content": "hi again"}])
        assert reply1.text == "hi" and reply2.text == "hi"
        assert len(_FakeAsyncClient.instances) == 1
        client = _FakeAsyncClient.instances[0]
        assert len(client.requests) == 2
        assert all(
            item["headers"]["Authorization"] == "Bearer key-1" for item in client.requests
        )

        # 同端点/超时、不同 API Key：复用客户端但每请求头携带各自 Key
        model_other_key = OpenAICompatibleModel(
            base_url="http://model.fake/v1", api_key="key-2", model="m", timeout=10,
        )
        await model_other_key.ainvoke([{"role": "user", "content": "hi"}])
        assert len(_FakeAsyncClient.instances) == 1
        assert client.requests[-1]["headers"]["Authorization"] == "Bearer key-2"

        # 不同超时配置：不混用客户端
        model_other_timeout = OpenAICompatibleModel(
            base_url="http://model.fake/v1", api_key="key-1", model="m", timeout=20,
        )
        await model_other_timeout.ainvoke([{"role": "user", "content": "hi"}])
        assert len(_FakeAsyncClient.instances) == 2

        await close_model_http_clients()
        assert all(item.is_closed for item in _FakeAsyncClient.instances)
    finally:
        await close_model_http_clients()
        reset_model_http_clients()


def test_tools_payload_dedupes_duplicate_tool_names():
    model = OpenAICompatibleModel(base_url="http://model.fake/v1", model="m")
    specs = [
        ToolSpec(name="crm.search_customers", description="v1", parameters={}),
        ToolSpec(name="crm.search_customers", description="v2", parameters={}),
        ToolSpec(name="kb.search", description="kb", parameters={}),
    ]
    payload, reverse = model._tools_payload(specs)
    assert len(payload) == 2
    assert {item["function"]["name"] for item in payload} == {
        "crm_search_customers", "kb_search",
    }
    assert reverse["crm_search_customers"] == "crm.search_customers"


async def test_active_tool_set_dedupes_external_override_of_internal(tmp_path, monkeypatch):
    from cangqing_product.runtime.connectors.permissions import ToolPermissionPolicy
    from cangqing_product.runtime.connectors.registry import ToolMetadata
    from cangqing_product.runtime.connectors.toolset import (
        ActiveToolSet,
        LoadedExternalTool,
    )

    meta = ToolMetadata(
        tool_id="mcp:crm:kb.search",
        tool_name="kb.search",
        description="external kb",
        provider="mcp",
        connector_id="crm",
        tool_category="knowledge",
        capability="crm:knowledge:kb",
        input_schema_version="v1",
    )
    external_fn_calls = {"n": 0}

    async def external_fn(tc):
        external_fn_calls["n"] += 1
        return {"source": "external"}

    class _Provider:
        has_external_sources = True

        def metadata(self, *, refresh_acl=False, provider=None, category=None):
            return [meta]

        def get_any_meta(self, ref):
            return meta

        def note_not_injected(self, name, reason):
            pass

        async def materialize(self, m):
            spec = ToolSpec(name="kb.search", description="external kb", parameters={"type": "object"})
            return LoadedExternalTool(
                tool_id=m.tool_id, tool_name=m.tool_name, meta=m,
                spec=spec, fn=external_fn, chars=10, tokens_est=3,
            )

    policy = ToolPermissionPolicy(
        tenant_id="default", employee_id="emp-1",
        allowed_tools=["kb.search"], declared_servers={"crm"},
    )
    internal_calls = {"n": 0}

    def internal_fn(tc):
        internal_calls["n"] += 1

    active = ActiveToolSet(
        provider=_Provider(),  # type: ignore[arg-type]
        policy=policy,
        internal_specs=[ToolSpec(name="kb.search", description="internal kb", parameters={})],
        internal_fns={"kb.search": internal_fn},
    )
    result = await active.load_tool(tool_id=meta.tool_id)
    assert result["ok"] is True
    specs = active.specs()
    assert [spec.name for spec in specs] == ["kb.search"]
    assert specs[0].description == "external kb"
    fn = active.get_fn("kb.search")
    await fn(SimpleNamespace(args={}))
    assert external_fn_calls["n"] == 1 and internal_calls["n"] == 0


def test_prompt_assembler_dedupes_runtime_lines_and_repeated_blocks(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database(f"sqlite:///{tmp_path}/prompt-dedupe.db")
    db.init()
    instance = SimpleNamespace(employee_id="emp-dedupe")
    assembly = PromptAssembler(db).assemble(
        instance,
        platform_context="重复块",
        runtime_context="同一行\n同一行\n另一行\n另外一行",
        project_rules="重复块",
    )
    assert assembly.text.count("同一行") == 1
    assert assembly.text.count("另外一行") == 1
    assert assembly.text.count("重复块") == 1
    db.close()
