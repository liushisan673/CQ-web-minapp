"""P0-A 会话响应性能基准脚本（docs/88 §11.1/§11.3）。

设计目标：
- 固定消息、固定环境、可重复运行；统一按 §11.1 口径采集三类指标：
  * First Model Delta：模型请求发出 → 首个模型 delta（含隐藏思考）
  * User-visible TTFT：BFF 请求入口 → SSE 首个可见正文（客户端收到时刻）
  * Total Latency：BFF 请求入口 → Run 终态且必要持久化完成（SSE run_finished 收到时刻）
- 覆盖 §11.3 十类场景中可编排子集；企微场景在缺少企微凭据/工具夹具时明确 skip，不编造数据。
- 冷/热分离：每个场景默认重建独立临时栈（fresh DB/app/runner），首条请求记为 cold，
  其余为 warm；同一 Python 进程内模块级缓存（如 ONNX 会话）不保证重置，报告中注明。
- 模型模式：
  * fake（默认）：确定性流式假模型，带固定模拟延迟，用于采集系统链路基线；
  * real：通过环境变量配置的真实 OpenAI 兼容模型（CQ_BENCH_MODEL_* 或 CQ_LLM_*），
    工具类场景首轮使用脚本化 tool_call 以保证场景可编排，最终回复由真实模型生成。
- 不读取/输出任何密钥；只输出耗时、计数、工具名与场景元数据。

用法示例：
  python benchmarks/p0a_benchmark.py --model fake --samples 3 \
      --output benchmarks/results/p0a_baseline_fake.json
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import math
import os
import platform
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402

from cangqing_core.app import create_app as create_core_app  # noqa: E402
from cangqing_product.bff import create_app as create_bff_app  # noqa: E402
from cangqing_product.runtime.kernel.graph import (  # noqa: E402
    compile as compile_graph,
    import_pack,
    load_employee,
    parse_pack_file,
)
from cangqing_product.runtime.kernel.graph.nodes import ReplaceMessages  # noqa: E402
from cangqing_product.runtime.kernel.license import LicenseFacade  # noqa: E402
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall  # noqa: E402
from cangqing_product.runtime.kernel.llm.openai_compatible import (  # noqa: E402
    OpenAICompatibleModel,
)
from cangqing_product.runtime.kernel.projects import ProjectStore  # noqa: E402
from cangqing_product.runtime.kernel.runner.executor import KernelRunner  # noqa: E402
from cangqing_product.runtime.observability.metrics import (  # noqa: E402
    metrics_mark_model_first_delta,
    metrics_mark_model_request_sent,
    wall_now_ms,
)
from cangqing_product.runtime.services.app import build_component_app  # noqa: E402
from cangqing_product.runtime.services.cangqing_executor import (  # noqa: E402
    CangqingKernelExecutor,
)
from cangqing_product.runtime.storage.db import Database  # noqa: E402
from cangqing_product.runtime.storage.tenant import tenant_thread_id  # noqa: E402

FIXTURE_ROOT = SERVICE_ROOT / "tests_legacy" / "fixtures" / "contract-reviewer"
MCP_FIXTURE = SERVICE_ROOT / "tests_legacy" / "fixtures" / "mcp_crm_server.py"

# Core 共享区在无 persistence 组合下 heartbeat 日志会周期性报 AttributeError（既有行为，不属于 P0-A）
logging.getLogger("cangqing_core.runtime").setLevel(logging.CRITICAL)

#: 固定场景定义（消息固定不变，保证可复现）
SCENARIOS: dict[str, dict[str, Any]] = {
    "1": {
        "name": "普通问候（不需要工具）",
        "message": "你好，请用一句话回复：你好！",
    },
    "2": {
        "name": "普通知识问答（不调用外部工具）",
        "message": "请直接回答、不要调用工具：用两句话解释什么是合同的不可抗力条款。",
    },
    "3": {
        "name": "单个内部工具调用（kb.search）",
        "message": "请调用 kb.search 检索付款条款并总结关键付款节点。",
        "script_tool": "kb.search",
    },
    "4": {
        "name": "企业微信单个只读工具调用",
        "message": "请调用企业微信只读工具查询今日日程。",
        "requires_wecom": True,
    },
    "5": {
        "name": "企业微信多工具组合调用（含多轮回环）",
        "message": "请调用企业微信工具查询日程并查看对应的会议材料。",
        "requires_wecom": True,
    },
    "6": {
        "name": "多外部平台环境只调用一个平台",
        "message": "请调用 crm.search_customers 查询客户「西安」并回复结果。",
        "script_tool": "crm.search_customers",
        "setup": "multi_platform",
    },
    "7": {
        "name": "复杂任务需要任务规划（≥2 成员/多阶段）",
        "message": (
            "请先完成合同条款风险分析，然后由协作专员撰写审查报告，"
            "最后汇总交付结论。"
        ),
        "setup": "team",
    },
    "8": {
        "name": "长会话问答（>40 条消息历史）",
        "message": "请继续回答：这是长会话中的新问题，请用一句话回复。",
        "setup": "long_session",
    },
    "9": {
        "name": "需要知识库检索的问答（首次 + 热检索）",
        "message": "请检索知识库中关于付款条款的内容，然后回答付款期限。",
        "script_tool": "kb.search",
        "setup": "kb",
    },
    "10": {
        "name": "多用户/多会话并发执行（共享常驻连接器）",
        "message": "并发测试：请用一句话回复。",
        "setup": "concurrency",
    },
}


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    index = min(len(ordered) - 1, max(0, int(math.ceil(p / 100.0 * len(ordered))) - 1))
    return round(ordered[index], 3)


def summarize(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
    }


class FakeBenchModel:
    """确定性流式假模型：不访问网络，按固定延迟输出（用于系统链路基线）。"""

    provider = "bench-fake"

    def __init__(self, *, first_delta_ms: float = 5.0, chunk_gap_ms: float = 2.0) -> None:
        self.first_delta_ms = max(0.0, first_delta_ms)
        self.chunk_gap_ms = max(0.0, chunk_gap_ms)

    async def ainvoke(self, messages, tools=None):
        return await self._reply(messages, tools, None)

    async def ainvoke_with_observer(self, messages, tools=None, observer=None):
        return await self._reply(messages, tools, observer)

    @staticmethod
    def _last_user(messages: list[dict[str, Any]]) -> str:
        for message in reversed(messages or []):
            if str(message.get("role") or "") == "user":
                return str(message.get("content") or "")
        return ""

    @staticmethod
    def _has_tool_result_since_user(messages: list[dict[str, Any]]) -> bool:
        found = False
        for message in reversed(messages or []):
            role = str(message.get("role") or "")
            if role == "user":
                break
            if role == "tool":
                found = True
        return found

    @staticmethod
    def _tool_names(tools: list[Any] | None) -> set[str]:
        return {str(getattr(t, "name", "") or "") for t in (tools or [])}

    async def _reply(self, messages, tools, observer):
        joined = "\n".join(
            str(m.get("content") or "") for m in (messages or []) if isinstance(m, dict)
        )
        # 规划器提示（Planner 调用，不经 AuditedModel）
        if "你是多智能体任务计划器" in joined:
            primary_match = re.search(r"主员工：([^\n]+)", joined)
            primary = primary_match.group(1).strip() if primary_match else ""
            listed = re.findall(r"^- ([^\s（｜]+)", joined, flags=re.M)
            specialist = next((item for item in listed if item and item != primary), "")
            plan = {
                "needs_collaboration": True,
                "confidence": 0.92,
                "stages": [
                    {
                        "goal": "分析合同条款风险",
                        "employee_id": primary or "contract-reviewer",
                        "depends_on": [],
                        "required_tools": [],
                    },
                    {
                        "goal": "撰写审查报告并汇总",
                        "employee_id": specialist or primary or "contract-reviewer",
                        "depends_on": [0],
                        "required_tools": [],
                    },
                ],
                "reason": "多阶段协作",
            }
            return ModelReply(text=json.dumps(plan, ensure_ascii=False), model=self.provider)
        # 会话压缩提示（compact_messages 经 get_model 调用时通常走 mock，这里兜底）
        if "你在压缩一段企业数字员工的会话历史" in joined:
            return ModelReply(text="压缩摘要：保留历史任务目标与关键结论。", model=self.provider)

        last_user = self._last_user(messages)
        names = self._tool_names(tools)
        if not self._has_tool_result_since_user(messages):
            scripted: tuple[str, dict[str, Any]] | None = None
            if "kb.search" in last_user or "检索知识库" in last_user:
                if "kb.search" in names:
                    scripted = ("kb.search", {"query": "付款条款", "top_k": 2})
            elif "crm.search_customers" in last_user:
                if "crm.search_customers" in names:
                    scripted = ("crm.search_customers", {"query": "西安"})
            if scripted is not None:
                tool_name, args = scripted
                metrics_mark_model_request_sent()
                if self.first_delta_ms:
                    await asyncio.sleep(self.first_delta_ms / 1000.0)
                metrics_mark_model_first_delta("tool_call")
                return ModelReply(
                    tool_calls=[ToolCall(id=f"bench-{tool_name}", name=tool_name, args=args)],
                    model=self.provider,
                    usage={"prompt_tokens": max(1, len(joined) // 4), "completion_tokens": 8},
                )

        metrics_mark_model_request_sent()
        if self.first_delta_ms:
            await asyncio.sleep(self.first_delta_ms / 1000.0)
        # 先产生隐藏思考 delta（不推送给前端），再产生可见正文
        metrics_mark_model_first_delta("reasoning")
        if self.chunk_gap_ms:
            await asyncio.sleep(self.chunk_gap_ms / 1000.0)
        metrics_mark_model_first_delta("content")
        pieces = ["这是", "基准", "回复。"]
        if observer is not None:
            for index, piece in enumerate(pieces):
                if self.chunk_gap_ms and index:
                    await asyncio.sleep(self.chunk_gap_ms / 1000.0)
                observed = observer({"text": piece})
                if inspect.isawaitable(observed):
                    await observed
        return ModelReply(
            text="".join(pieces),
            model=self.provider,
            usage={"prompt_tokens": max(1, len(joined) // 4), "completion_tokens": 12},
        )


class RealScenarioModel:
    """真实模型 + 可编排工具首轮：工具场景首轮返回脚本 tool_call，其余交给真实模型。"""

    def __init__(self, inner: OpenAICompatibleModel) -> None:
        self.inner = inner
        self.provider = inner.provider

    @property
    def model(self) -> str:
        return self.inner.model

    async def ainvoke(self, messages, tools=None):
        return await self.ainvoke_with_observer(messages, tools, None)

    async def ainvoke_with_observer(self, messages, tools=None, observer=None):
        joined = "\n".join(
            str(m.get("content") or "") for m in (messages or []) if isinstance(m, dict)
        )
        last_user = FakeBenchModel._last_user(messages)
        names = FakeBenchModel._tool_names(tools)
        if (
            "你是多智能体任务计划器" not in joined
            and "你在压缩一段企业数字员工的会话历史" not in joined
            and not FakeBenchModel._has_tool_result_since_user(messages)
        ):
            scripted: tuple[str, dict[str, Any]] | None = None
            if "kb.search" in last_user or "检索知识库" in last_user:
                if "kb.search" in names:
                    scripted = ("kb.search", {"query": "付款条款", "top_k": 2})
            elif "crm.search_customers" in last_user:
                if "crm.search_customers" in names:
                    scripted = ("crm.search_customers", {"query": "西安"})
            if scripted is not None:
                tool_name, args = scripted
                return ModelReply(
                    tool_calls=[ToolCall(id=f"bench-{tool_name}", name=tool_name, args=args)],
                    model=self.model,
                    usage={"prompt_tokens": max(1, len(joined) // 4), "completion_tokens": 8},
                )
        return await self.inner.ainvoke_with_observer(messages, tools, observer)


def _env_flag(name: str, default: str = "1") -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        raw = default
    return str(raw).strip().lower() not in ("0", "false", "no", "off", "")


class BenchHarness:
    """单场景独立栈：临时 DB + 真实 BFF/Core/Kernel + 观测收集。"""

    def __init__(self, scenario_key: str, *, model_mode: str, workdir: Path) -> None:
        self.scenario_key = scenario_key
        self.scenario = SCENARIOS[scenario_key]
        self.model_mode = model_mode
        self.workdir = workdir
        self._old_env: dict[str, str | None] = {}
        self.request_count = 0
        self._client: httpx.AsyncClient | None = None
        self._runner: KernelRunner | None = None
        self._core_app: Any = None
        self._bff_app: Any = None
        self.db: Database | None = None

    def _set_env(self, key: str, value: str) -> None:
        if key not in self._old_env:
            self._old_env[key] = os.environ.get(key)
        os.environ[key] = value

    async def setup(self) -> None:
        self._set_env("CQ_DB_URL", f"sqlite:///{self.workdir / 'bench.db'}")
        self._set_env("CQ_DATA_DIR", str(self.workdir / "data"))
        self._set_env("CQ_MASTER_KEY", "ab" * 32)
        self._set_env("CQ_AUTH_ENABLED", "0")
        self._set_env("CQ_TRUST_GATEWAY_HEADERS", "1")
        self._set_env("CQ_RUNTIME_INPROCESS", "0")
        self._set_env("CQ_PERF_METRICS_ENABLED", "1")
        self._set_env("CQ_PERF_METRICS_TRACE_META", "1")
        self._set_env("CQ_PERF_METRICS_LOG", "1")
        self._set_env("CQ_TENANT_KEY", "default")
        if self.scenario.get("requires_wecom"):
            self._set_env("CQ_WECOM_MCP_ENABLED", "0")
        if self.model_mode == "fake":
            self._set_env("CQ_LLM_PROVIDER", "mock")
        if self.scenario.get("setup") == "multi_platform":
            configs = {
                name: {
                    "command": sys.executable,
                    "args": [str(MCP_FIXTURE)],
                    "cwd": str(MCP_FIXTURE.parent),
                }
                for name in ("crm", "ding", "fei", "erp")
            }
            self._set_env("CQ_MCP_CONNECTORS", json.dumps(configs, ensure_ascii=False))

        self.db = Database()
        self.db.init()
        data = parse_pack_file(FIXTURE_ROOT / "pack.yaml")
        setup = self.scenario.get("setup")
        employee_id = "contract-reviewer"
        if setup == "multi_platform":
            employee_id = "bench-crm"
            data = json.loads(json.dumps(data))
            data["pack"]["id"] = "bench-crm"
            data["persona"]["name"] = "CRM 基准员工"
            data["tools"]["allowed"] = ["crm.search_customers"]
            data["tools"]["connectors"] = [
                {"type": "mcp", "server": name, "mode": "read-only"}
                for name in ("crm", "ding", "fei", "erp")
            ]
            import_pack(
                data, self.db, content_root=FIXTURE_ROOT,
                license_facade=None, employee_id=employee_id, ingest_knowledge=False,
            )
        else:
            import_pack(
                data, self.db, content_root=FIXTURE_ROOT,
                license_facade=LicenseFacade.load_dev(),
            )
        self.projects = ProjectStore(self.db, data_root=self.workdir / "data")
        project = self.projects.create(
            name=f"P0A 基准 {self.scenario_key}", employee_id=employee_id,
            owner_id="alice",
        )
        self.project_id = project["id"]
        session = self.projects.create_session(self.project_id, "alice")
        self.session_id = session["session_id"]

        if setup in ("kb",) or self.scenario.get("script_tool") == "kb.search":
            from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

            KnowledgeStore(self.db).add_chunked_document(
                employee_id,
                "付款条款.md",
                "# 付款条款\n\n合同验收合格后 30 日内支付合同金额的 90%，质保金 10% 于质保期满后支付。",
                source="upload",
                ingest_status="ready",
            )
        if setup == "team":
            from cangqing_product.runtime.kernel.team.router import TeamRouter

            spec_data = json.loads(json.dumps(data))
            spec_data["pack"]["id"] = "bench-specialist"
            spec_data["pack"]["version"] = "1.0.0"
            spec_data["persona"]["name"] = "协作专员"
            spec_data["tools"]["allowed"] = ["kb.search"]
            import_pack(
                spec_data, self.db, content_root=FIXTURE_ROOT,
                license_facade=None, employee_id="bench-specialist", ingest_knowledge=False,
            )
            TeamRouter(self.db, tenant_id="default").set_team(
                self.project_id, ["bench-specialist"],
            )

        if self.model_mode == "fake":
            model: Any = FakeBenchModel()
        else:
            base_url = (
                os.environ.get("CQ_BENCH_MODEL_BASE_URL")
                or os.environ.get("CQ_LLM_BASE_URL")
                or ""
            )
            api_key = (
                os.environ.get("CQ_BENCH_MODEL_API_KEY")
                or os.environ.get("CQ_LLM_API_KEY")
                or ""
            )
            model_name = (
                os.environ.get("CQ_BENCH_MODEL_NAME")
                or os.environ.get("CQ_LLM_MODEL")
                or ""
            )
            if not (base_url and model_name):
                raise RuntimeError(
                    "real 模型模式需要 CQ_BENCH_MODEL_BASE_URL/API_KEY/NAME 或 CQ_LLM_* 环境变量"
                )
            # compact_messages 会经 get_model() 读取环境变量兜底配置
            self._set_env("CQ_LLM_PROVIDER", "openai_compatible")
            self._set_env("CQ_LLM_BASE_URL", base_url)
            self._set_env("CQ_LLM_API_KEY", api_key)
            self._set_env("CQ_LLM_MODEL", model_name)
            inner = OpenAICompatibleModel(
                base_url=base_url, api_key=api_key, model=model_name,
                provider_label="bench-real",
            )
            model = RealScenarioModel(inner)

        self._runner = KernelRunner(self.db, model=model, tenant_id="default")
        if setup == "long_session":
            await self._seed_long_session(employee_id)

        core_app = create_core_app(
            auth_secret="bench-secret",
            executor=CangqingKernelExecutor(self._runner, message_store=self.projects),
            heartbeat_seconds=30.0,
        )
        self._core_app = core_app
        kernel_app = build_component_app("kernel")
        dummy = FastAPI()

        @dummy.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
        async def _dummy(path: str) -> Any:
            return {"detail": "not used in benchmark"}

        self._bff_app = create_bff_app(
            jwt_secret="bench-secret",
            core_transport=httpx.ASGITransport(app=core_app),
            kernel_transport=httpx.ASGITransport(app=kernel_app),
            channel_transport=httpx.ASGITransport(app=dummy),
            gateway_transport=httpx.ASGITransport(app=dummy),
            tenant_key="default",
        )
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self._bff_app), base_url="http://bff",
            timeout=180.0,
        )

    async def _seed_long_session(self, employee_id: str) -> None:
        assert self._runner is not None and self.db is not None
        checkpointer = await self._runner._ensure_checkpointer()
        instance = load_employee(self.db, employee_id)
        graph = compile_graph(instance, checkpointer)
        config = {
            "configurable": {
                "thread_id": tenant_thread_id(self._runner.tenant_id, self.session_id),
            }
        }
        prior: list[dict[str, Any]] = []
        for index in range(21):
            prior.append({"role": "user", "content": f"历史问题 {index}: 请确认付款条款要点。"})
            prior.append({"role": "assistant", "content": f"历史回答 {index}: 已确认。"})
        await graph.aupdate_state(
            config, {"messages": ReplaceMessages(prior)},
            as_node=instance.graph_def.node,
        )

    async def run_one(
        self, *, user: str = "alice", session_id: str | None = None,
        message: str | None = None, identity_summary: bool = True,
    ) -> dict[str, Any]:
        assert self._client is not None and self.db is not None
        sid = session_id or self.session_id
        text = message or str(self.scenario["message"])
        headers = {
            "x-cq-user": user,
            "x-cq-role": "member",
            "x-cq-tenant-id": "default",
        }
        temperature = "cold" if self.request_count == 0 else "warm"
        self.request_count += 1
        t_send = wall_now_ms()
        try:
            response = await self._client.post(
                "/api/runs",
                headers=headers,
                json={
                    "project_id": self.project_id,
                    "session_id": sid,
                    "employee_id": "bench-crm"
                    if self.scenario.get("setup") == "multi_platform"
                    else "contract-reviewer",
                    "message": text,
                },
            )
        except Exception as exc:  # noqa: BLE001
            return {
                "temperature": temperature, "ok": False, "status": "failed",
                "error": f"create_run_error: {type(exc).__name__}: {exc}",
            }
        t_created = wall_now_ms()
        if response.status_code != 202:
            return {
                "temperature": temperature, "ok": False, "status": "failed",
                "error": f"create_run_http_{response.status_code}: {response.text[:300]}",
            }
        run_id = str(response.json().get("run_id") or "")
        first_visible_ms: float | None = None
        terminal_ms: float | None = None
        terminal_status = "unknown"
        delta_count = 0
        error_note = ""
        try:
            async with self._client.stream(
                "GET", f"/api/runs/{run_id}/events", headers=headers,
            ) as stream:
                async for line in stream.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        payload = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    event_type = str(payload.get("type") or "")
                    if event_type == "model_delta":
                        chunk = payload.get("text_delta")
                        if chunk is None:
                            chunk = payload.get("text")
                        if str(chunk or ""):
                            delta_count += 1
                            if first_visible_ms is None:
                                first_visible_ms = wall_now_ms()
                    elif event_type == "error":
                        error_note = str(
                            payload.get("message")
                            or (payload.get("error") or {}).get("message")
                            or "run_error"
                        )[:500]
                    elif event_type == "run_finished":
                        terminal_ms = wall_now_ms()
                        terminal_status = str(payload.get("status") or "completed")
                        if not error_note and payload.get("error"):
                            error_note = str(payload.get("error"))[:500]
                        break
        except Exception as exc:  # noqa: BLE001
            terminal_status = "failed"
            terminal_ms = wall_now_ms()
            error_note = f"stream_error: {type(exc).__name__}: {exc}"
        if terminal_ms is None:
            terminal_ms = wall_now_ms()
            if terminal_status == "unknown":
                terminal_status = "failed"
                error_note = error_note or "stream_ended_without_run_finished"
        perf = await self._wait_trace_perf(run_id)
        ok = terminal_status == "completed" and perf is not None
        return {
            "run_id": run_id,
            "temperature": temperature,
            "ok": ok,
            "status": terminal_status,
            "error": error_note,
            "client": {
                "create_ms": round(t_created - t_send, 3),
                "user_visible_ttft_ms": (
                    round(first_visible_ms - t_send, 3) if first_visible_ms else None
                ),
                "total_latency_ms": round(terminal_ms - t_send, 3),
                "model_delta_count": delta_count,
            },
            "server": perf,
        }

    async def _wait_trace_perf(self, run_id: str) -> dict[str, Any] | None:
        assert self.db is not None
        for _ in range(100):
            rows = self.db.query(
                "SELECT meta FROM run_trace WHERE run_id = ?", (run_id,),
            )
            if rows:
                try:
                    meta = json.loads(rows[0][0] or "{}")
                except ValueError:
                    meta = {}
                perf = meta.get("perf") if isinstance(meta, dict) else None
                if perf:
                    return perf
            await asyncio.sleep(0.02)
        return None

    async def close(self) -> None:
        try:
            if self._client is not None:
                await self._client.aclose()
            if self._runner is not None:
                await self._runner.aclose()
            if self._core_app is not None:
                store = getattr(getattr(self._core_app, "state", None), "store", None)
                if store is not None:
                    await store.close()
            from cangqing_product.runtime.connectors.manager import (
                shutdown_connector_runtime_manager,
            )

            await shutdown_connector_runtime_manager()
        finally:
            if self.db is not None:
                self.db.close()
            for key, value in self._old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _scenario_supported(key: str) -> tuple[bool, str]:
    scenario = SCENARIOS[key]
    if scenario.get("requires_wecom"):
        creds = bool(
            os.environ.get("CQ_WECOM_APP_CORP_ID")
            and os.environ.get("CQ_WECOM_APP_SECRET")
        )
        if not creds:
            return False, "wecom_credentials_not_configured"
        # 首期基准未实现企微工具参数脚本化，避免伪造调用
        return False, "wecom_scenario_not_scripted_in_p0a"
    return True, ""


async def run_scenario(
    key: str, *, model_mode: str, samples: int, warmup: int, concurrency: int,
) -> dict[str, Any]:
    scenario = SCENARIOS[key]
    supported, reason = _scenario_supported(key)
    if not supported:
        return {
            "scenario": key,
            "name": scenario["name"],
            "skipped": True,
            "skip_reason": reason,
            "cold": [], "warm": [],
        }
    with tempfile.TemporaryDirectory(
        prefix=f"p0a-{key}-", ignore_cleanup_errors=True,
    ) as tmp:
        harness = BenchHarness(key, model_mode=model_mode, workdir=Path(tmp))
        try:
            await harness.setup()
            results: dict[str, list[dict[str, Any]]] = {"cold": [], "warm": []}
            if scenario.get("setup") == "concurrency":
                cold = await harness.run_one()
                results["cold"].append(cold)
                # 多用户/多会话
                harness.projects.add_member(harness.project_id, "bob", "member")
                sessions = {
                    "alice-1": harness.session_id,
                    "alice-2": harness.projects.create_session(
                        harness.project_id, "alice",
                    )["session_id"],
                    "bob-1": harness.projects.create_session(
                        harness.project_id, "bob",
                    )["session_id"],
                }
                plan = [
                    ("alice", sessions["alice-1"]),
                    ("bob", sessions["bob-1"]),
                    ("alice", sessions["alice-2"]),
                ]
                for _ in range(max(0, warmup)):
                    await asyncio.gather(*[
                        harness.run_one(
                            user=user, session_id=sid,
                            message=f"并发热身：请用一句话回复（{user}-{i}）。",
                        )
                        for i, (user, sid) in enumerate(plan[: max(1, concurrency)])
                    ])
                for _ in range(max(1, samples)):
                    batch = await asyncio.gather(*[
                        harness.run_one(
                            user=user, session_id=sid,
                            message=f"并发测试 {i}：请用一句话回复。",
                            identity_summary=False,
                        )
                        for i, (user, sid) in enumerate(plan[: max(1, concurrency)])
                    ])
                    results["warm"].extend(batch)
            else:
                cold = await harness.run_one()
                results["cold"].append(cold)
                for index in range(max(0, warmup)):
                    await harness.run_one(message=f"热身消息 {index}：请用一句话回复。")
                for _ in range(max(1, samples)):
                    results["warm"].append(await harness.run_one())
            return {
                "scenario": key,
                "name": scenario["name"],
                "skipped": False,
                "cold": results["cold"],
                "warm": results["warm"],
            }
        finally:
            await harness.close()


def aggregate_samples(samples: list[dict[str, Any]]) -> dict[str, Any]:
    ok_samples = [s for s in samples if s.get("ok") and isinstance(s.get("server"), dict)]
    failed = [s for s in samples if not s.get("ok") and s.get("status") != "cancelled"]
    cancelled = [s for s in samples if s.get("status") == "cancelled"]
    out: dict[str, Any] = {
        "samples": len(samples),
        "completed": len(ok_samples),
        "failed": len(failed),
        "cancelled": len(cancelled),
        "client": {},
        "server_timing_ms": {},
        "server_counters": {},
        "tools": {},
        "model": {},
        "db": {},
        "missing_perf": len([s for s in samples if not s.get("server")]),
    }
    client_keys = ("create_ms", "user_visible_ttft_ms", "total_latency_ms", "model_delta_count")
    for key in client_keys:
        values = [
            float(s["client"][key]) for s in ok_samples
            if isinstance(s.get("client"), dict) and s["client"].get(key) is not None
        ]
        out["client"][key] = summarize(values)
    timing_keys: set[str] = set()
    for sample in ok_samples:
        perf = sample["server"]
        timing_keys.update((perf.get("timings_ms") or {}).keys())
    for key in sorted(timing_keys):
        values = [
            float(s["server"]["timings_ms"][key])
            for s in ok_samples
            if key in (s["server"].get("timings_ms") or {})
        ]
        out["server_timing_ms"][key] = summarize(values)
    for key in ("tool_calls", "tool_call_failures", "tool_schema_refresh_count", "prompt_tokens", "output_tokens"):
        values = [
            float((s["server"].get("counters") or {}).get(key, 0))
            for s in ok_samples
        ]
        out["server_counters"][key] = summarize(values)
    for key in ("discovered", "injected", "schema_chars", "schema_tokens_est", "not_injected_total"):
        values = [
            float((s["server"].get("tools") or {}).get(key, 0))
            for s in ok_samples
        ]
        out["tools"][key] = summarize(values)
    for key in ("calls", "prompt_tokens", "output_tokens", "first_delta_ms"):
        values = [
            float(s["server"]["model"].get(key))
            for s in ok_samples
            if isinstance(s["server"].get("model"), dict)
            and s["server"]["model"].get(key) is not None
        ]
        out["model"][key] = summarize(values)
    for key in ("queries", "executes", "transactions", "duration_ms"):
        values = [
            float((s["server"].get("db") or {}).get(key, 0))
            for s in ok_samples
        ]
        out["db"][key] = summarize(values)
    connector_starts = [
        float((s["server"].get("connectors") or {}).get("starts", 0))
        for s in ok_samples
    ]
    out["connectors"] = {
        "starts": summarize(connector_starts),
        "start_duration_ms": summarize([
            float((s["server"].get("connectors") or {}).get("start_duration_ms", 0))
            for s in ok_samples
        ]),
    }
    out["planning"] = {}
    for key in ("triggered", "success", "timeout", "degraded", "skipped", "declined"):
        if key == "triggered":
            count = sum(
                1 for s in ok_samples
                if (s["server"].get("planning") or {}).get("triggered")
            )
            out["planning"]["triggered_samples"] = count
        else:
            values = [
                float((s["server"].get("planning") or {}).get(key, 0))
                for s in ok_samples
            ]
            out["planning"][key] = summarize(values)
    return out


def build_report(
    raw: list[dict[str, Any]], *, model_mode: str, args: argparse.Namespace,
    elapsed_s: float,
) -> dict[str, Any]:
    scenarios_report: dict[str, Any] = {}
    for item in raw:
        key = item["scenario"]
        if item.get("skipped"):
            scenarios_report[key] = {
                "name": item["name"],
                "skipped": True,
                "skip_reason": item["skip_reason"],
            }
            continue
        scenarios_report[key] = {
            "name": item["name"],
            "skipped": False,
            "cold": aggregate_samples(item.get("cold") or []),
            "warm": aggregate_samples(item.get("warm") or []),
            "raw": item,
        }
    return {
        "report_schema": "p0a-baseline-v1",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "elapsed_seconds": round(elapsed_s, 2),
        "environment": {
            "model_mode": model_mode,
            "model_name": (
                os.environ.get("CQ_BENCH_MODEL_NAME")
                or os.environ.get("CQ_LLM_MODEL")
                or ("bench-fake" if model_mode == "fake" else "")
            ),
            "db_backend": "sqlite(temp file)",
            "python": platform.python_version(),
            "platform": platform.platform(),
            "samples_per_scenario": args.samples,
            "warmup_per_scenario": args.warmup,
            "concurrency": args.concurrency,
            "cold_definition": "每个场景新建独立临时 DB/BFF/Core/runner 后的首条请求；同一 Python 进程内模块级缓存不重置",
            "timing_definitions": {
                "first_model_delta": "模型适配层发出请求 → 首个模型 delta（含 hidden reasoning）",
                "user_visible_ttft": "BFF /api/runs 入口 → 客户端 SSE 收到首个非空可见 model_delta（ASGI 客户端接收时刻，不含浏览器渲染）",
                "total_latency": "BFF /api/runs 入口 → 客户端 SSE 收到 run_finished 且服务端完成终态持久化",
            },
            "notes": [
                *(
                    ["fake 模式注入固定模拟延迟：first_delta=5ms、delta 间隔=2ms，仅用于系统链路基线，不代表真实模型延迟"]
                    if model_mode == "fake"
                    else ["real 模式使用真实 OpenAI 兼容模型；工具类场景首轮为脚本化 tool_call，最终回复由真实模型生成"]
                ),
                "场景 4/5 企微需要真实凭据与工具参数夹具，P0-A 基线中标注 skipped，不编造指标",
                "历史值（1284ms/3477ms/4256ms 等）为混合口径参考，未混入本报告统计",
            ],
        },
        "scenarios": scenarios_report,
    }


def markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# P0-A 基线报告（自动生成）",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 模型模式：{report['environment']['model_mode']} / `{report['environment']['model_name']}`",
        f"- DB：{report['environment']['db_backend']}",
        f"- 耗时：{report['elapsed_seconds']}s",
        "",
        "## 指标口径",
        "",
        "- First Model Delta：模型请求发出 → 首个模型 delta（含隐藏思考）",
        "- User-visible TTFT：BFF `/api/runs` 入口 → 客户端 SSE 首个可见 `model_delta`",
        "- Total Latency：BFF `/api/runs` 入口 → 客户端收到 `run_finished` 且终态持久化完成",
        "",
        "## 场景结果",
        "",
        "| 场景 | 温度 | n | 完成 | 失败 | 取消 | User-visible TTFT P50/P95 (ms) | First Model Delta P50/P95 (ms) | Total Latency P50/P95 (ms) | runtime_prepare P50/P95 (ms) | prompt_tokens P50 |",
        "|---|---|---:|---:|---:|---:|---|---|---|---|---|",
    ]
    for key in sorted(report["scenarios"], key=lambda x: int(x)):
        item = report["scenarios"][key]
        if item.get("skipped"):
            lines.append(
                f"| {key} {item['name']} | - | - | - | - | - | skipped: {item['skip_reason']} | - | - | - | - |"
            )
            continue
        for temp in ("cold", "warm"):
            agg = item[temp]
            def fmt(summary: dict[str, Any]) -> str:
                if not summary or summary.get("n", 0) == 0:
                    return "-"
                return f"{summary.get('p50', 0)}/{summary.get('p95', 0)}"
            ttft = fmt(agg["client"].get("user_visible_ttft_ms"))
            fmd = fmt(agg["server_timing_ms"].get("first_model_delta"))
            total = fmt(agg["client"].get("total_latency_ms"))
            prep = fmt(agg["server_timing_ms"].get("runtime_prepare_duration"))
            tokens = round(agg["model"].get("prompt_tokens", {}).get("p50", 0), 2) if agg["model"].get("prompt_tokens", {}).get("n") else 0
            lines.append(
                f"| {key} {item['name']} | {temp} | {agg['samples']} | {agg['completed']} | "
                f"{agg['failed']} | {agg['cancelled']} | {ttft} | {fmd} | {total} | {prep} | {tokens} |"
            )
    failure_lines: list[str] = []
    for key in sorted(report["scenarios"], key=lambda x: int(x)):
        item = report["scenarios"][key]
        if item.get("skipped"):
            continue
        raw = item.get("raw") or {}
        for temp in ("cold", "warm"):
            for sample in raw.get(temp) or []:
                if sample.get("ok"):
                    continue
                failure_lines.append(
                    f"- 场景 {key} {temp}: status={sample.get('status')} "
                    f"error={str(sample.get('error') or '')[:300]}"
                )
    if failure_lines:
        lines += ["", "## 失败/取消样本", "", *failure_lines[:50]]
    lines += [
        "",
        "## 说明",
        "",
        *[f"- {note}" for note in report["environment"]["notes"]],
        "",
    ]
    return "\n".join(lines)


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    keys = (
        [item.strip() for item in args.scenarios.split(",") if item.strip()]
        if args.scenarios
        else sorted(SCENARIOS, key=lambda x: int(x))
    )
    started = time.perf_counter()
    raw: list[dict[str, Any]] = []
    for key in keys:
        if key not in SCENARIOS:
            continue
        print(f"[p0a] running scenario {key}: {SCENARIOS[key]['name']}", flush=True)
        result = await run_scenario(
            key, model_mode=args.model, samples=args.samples,
            warmup=args.warmup, concurrency=args.concurrency,
        )
        raw.append(result)
        if result.get("skipped"):
            print(f"[p0a] scenario {key} skipped: {result['skip_reason']}", flush=True)
        else:
            cold_ok = sum(1 for s in result["cold"] if s.get("ok"))
            warm_ok = sum(1 for s in result["warm"] if s.get("ok"))
            print(
                f"[p0a] scenario {key} done: cold {cold_ok}/{len(result['cold'])}, "
                f"warm {warm_ok}/{len(result['warm'])}",
                flush=True,
            )
    elapsed = time.perf_counter() - started
    return build_report(raw, model_mode=args.model, args=args, elapsed_s=elapsed)


def main() -> None:
    parser = argparse.ArgumentParser(description="P0-A 苍擎会话性能基准")
    parser.add_argument("--model", choices=("fake", "real"), default="fake")
    parser.add_argument("--scenarios", default="", help="逗号分隔场景编号，默认 1-10")
    parser.add_argument("--samples", type=int, default=3, help="每场景热态采样批次/次数")
    parser.add_argument("--warmup", type=int, default=1, help="每场景热态热身次数")
    parser.add_argument("--concurrency", type=int, default=3, help="场景 10 并发数")
    parser.add_argument("--output", default="", help="JSON 报告输出路径")
    parser.add_argument("--markdown-output", default="", help="Markdown 摘要输出路径")
    args = parser.parse_args()
    report = asyncio.run(main_async(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    md = markdown_report(report)
    if args.markdown_output:
        out_md = Path(args.markdown_output)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
