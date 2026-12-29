"""KernelRunner —— 内核执行器（§3.1：执行/会话/中断恢复统一门面）。

一轮对话的完整链路::

    load_employee → get_or_create_session（thread_id）
    → message_in 留痕 → compile(instance, checkpointer)
    → graph.ainvoke(消息, thread_id)   ← 模型/工具调用逐次自动留痕
    → message_out 留痕 → RunResult

中断恢复：人工确认类工具（interrupt）→ RunResult(status=interrupted) →
``resume(session_id, resume_value)`` 经 Command(resume=...) 续跑
（checkpointer 快照续接，状态不丢）。

权限执行点（§2.4，任务 4 装配）：工具装配时经
:class:`cangqing_product.runtime.auth.guard.AclGuard` 双重执行——
1. 装配面过滤：无权工具不进 tools_offered（无权数据不进 LLM 上下文）；
2. 调用面拦截：模型仍发起调用 → permission_denied 留痕 + 错误占位。

真实会话历史由 checkpointer 承载（thread_id= session.id）；
system prompt 仅在会话首轮注入（记忆 official 区读取）。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cangqing_product.runtime.audit.event_types import AuditEventType
from cangqing_product.runtime.auth.guard import AclGuard
from cangqing_product.runtime.kernel.graph import compile
from cangqing_product.runtime.kernel.graph.context import KernelContext
from cangqing_product.runtime.kernel.graph.limits import resolve_max_turns
from cangqing_product.runtime.kernel.graph.nodes import ReplaceMessages
from cangqing_product.runtime.kernel.graph.instance import EmployeeInstance, EmployeeInactive, load_employee
from cangqing_product.runtime.kernel.llm.base import ChatModel, ToolCall, ToolSpec
from cangqing_product.runtime.kernel.llm.registry import get_model
from cangqing_product.runtime.kernel.memory import MemoryZones
from cangqing_product.runtime.kernel.runner.audit import (
    AuditRecorder,
    AuditedModel,
    AuditedTool,
    make_audit_ctx,
    reset_audit_round_id,
    set_audit_round_id,
    _preview,
)
from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
from cangqing_product.runtime.kernel.runner.checkpointer import (
    checkpointer_backend_name,
    make_checkpointer,
)
from cangqing_product.runtime.kernel.runner.sessions import (
    SessionNotFound,
    get_or_create_session,
    get_session,
    touch_session,
)
from cangqing_product.runtime.observability.metrics import (
    RunMetrics,
    current_metrics,
    metrics_add_timing,
    metrics_enabled,
    metrics_mark_message_in,
    mono_now_ms,
    record_planning_outcome,
    record_planning_triggered,
    reset_current_metrics,
    set_current_metrics,
    trace_meta_enabled,
)
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id, tenant_scope, tenant_thread_id

logger = logging.getLogger(__name__)


def _load_employee_tenant(db: Database, employee_id: str, tenant_id: str) -> EmployeeInstance:
    """load_employee 的租户安全包装（单次查询，不再先 SELECT 1 再重复加载）。"""
    tenant_db = (
        db if getattr(db, "tenant_id", None) == tenant_id
        else db.for_tenant(tenant_id)
    )
    return load_employee(tenant_db, employee_id)


def _should_inject_wecom_identity(
    channel: str | None, specs: list[Any], provider: Any,
) -> bool:
    """企微身份提示注入范围：企微渠道，或本轮真实注入了企微工具。"""
    if str(channel or "").strip().lower() == "wecom":
        return True
    if provider is None or not getattr(provider, "wecom_available", False):
        return False
    get_meta = getattr(provider, "get_any_meta", None)
    if not callable(get_meta):
        return False
    for spec in specs or []:
        meta = get_meta(str(getattr(spec, "name", "")))
        if meta is not None and str(getattr(meta, "provider", "") or "") == "wecom":
            return True
    return False


#: 模型名里出现这些片段时按“支持图片”处理；可用 CQ_VISION_MODELS 覆盖。
_VISION_NAME_HINTS = (
    "4v", "4.5v", "4.6v", "vision", "-vl", "vl-", "5v", "qwen3.8-flash",
)


def _model_name(model: Any) -> str:
    return str(
        getattr(model, "model", "")
        or getattr(model, "model_name", "")
        or getattr(getattr(model, "inner", None), "model", "")
        or ""
    ).lower()


def _supports_vision(model: Any) -> bool:
    name = _model_name(model)
    if not name:
        return False
    configured = [
        item.strip().lower()
        for item in os.environ.get("CQ_VISION_MODELS", "").split(",")
        if item.strip()
    ]
    return any(hint in name for hint in (configured or list(_VISION_NAME_HINTS)))


def _image_content_parts(attachments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把本地图片附件转成 OpenAI 多模态 content parts（仅视觉模型使用）。"""
    try:
        max_mb = max(1, min(int(os.environ.get("CQ_VISION_MAX_IMAGE_MB", "10")), 50))
        max_images = max(1, min(int(os.environ.get("CQ_VISION_MAX_IMAGES", "3")), 10))
    except ValueError:
        max_mb, max_images = 10, 3
    limit = max_mb * 1024 * 1024
    parts: list[dict[str, Any]] = []
    for item in attachments:
        if len(parts) >= max_images:
            break
        mime = str(item.get("mime_type") or "")
        path = str(item.get("ref") or "")
        if not mime.startswith("image/") or not path:
            continue
        try:
            data = Path(path).read_bytes()
        except OSError:
            continue
        if not data or len(data) > limit:
            continue
        encoded = base64.b64encode(data).decode("ascii")
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{encoded}"},
            }
        )
    return parts


def _truncate_branch_messages(messages: list[Any], keep: int) -> list[Any]:
    """按落库消息条数截取 checkpointer 上下文（docs/41）。

    只统计 user 与最终 assistant 消息，跳过带 tool_calls 的中间 assistant
    和 tool 结果，保证分支点与 ``session_message`` 的下标对齐。
    """
    if keep <= 0:
        return []
    count = 0
    for index, message in enumerate(messages):
        role = message.get("role") if isinstance(message, dict) else getattr(message, "role", "")
        tool_calls = message.get("tool_calls") if isinstance(message, dict) else getattr(message, "tool_calls", None)
        if role == "assistant" and tool_calls:
            continue
        if role in ("user", "assistant"):
            count += 1
            if count >= keep:
                return messages[: index + 1]
    return messages


def _drop_orphan_tool_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """丢弃没有前置 assistant(tool_calls) 的 tool 消息。

    早期记忆压缩裁剪可能切断工具调用链，在历史里留下孤立 tool 消息；
    OpenAI 兼容接口会以 400 拒绝（tool 消息必须回应前置 tool_calls）。
    """
    out: list[dict[str, Any]] = []
    pending: set[str] = set()
    dropped = 0
    for message in messages:
        role = message.get("role")
        if role == "assistant":
            pending = {
                str(tc.get("id"))
                for tc in (message.get("tool_calls") or [])
                if isinstance(tc, dict)
            }
        elif role == "tool":
            if str(message.get("tool_call_id") or "") not in pending:
                dropped += 1
                continue
            pending.discard(str(message.get("tool_call_id") or ""))
        elif role == "user":
            pending = set()
        out.append(message)
    if dropped:
        logger.warning("历史消息包含 %s 条孤立 tool 消息，已跳过", dropped)
    return out


@dataclass
class KernelPreflight:
    """单次预检结果（P0-B §8.1）：员工/会话/图/快照/挂起中断合并装配。"""

    employee_id: str
    session_id: str
    instance: EmployeeInstance
    session: dict[str, Any]
    checkpointer: Any
    graph: Any
    snapshot: Any
    pending_interrupts: list[dict[str, Any]] = field(default_factory=list)


def _pending_from_snapshot(snapshot: Any) -> list[dict[str, Any]]:
    raw = getattr(snapshot, "interrupts", None) if snapshot is not None else None
    if not raw:
        tasks = getattr(snapshot, "tasks", None) or ()
        raw = [
            item
            for task in tasks
            for item in (getattr(task, "interrupts", None) or ())
        ]
    out: list[dict[str, Any]] = []
    for item in raw or ():
        value = getattr(item, "value", item)
        if isinstance(value, dict):
            out.append(value)
        elif value is not None:
            out.append({"value": str(value)})
    return out


@dataclass
class RunResult:
    """一轮对话的执行结果（渠道层收口的最小回包）。"""

    employee_id: str
    session_id: str
    status: str                          # completed | interrupted
    final_text: str | None = None
    interrupts: list[dict[str, Any]] = field(default_factory=list)
    event_ids: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    #: 本轮模型/工具产出的文件（name/size/mime_type/本地绝对路径 ref），
    #: 由渠道 inbox 收集并挂上，渠道出站发送（G5b 附件输出）。
    attachments: list[dict[str, Any]] = field(default_factory=list)


class KernelRunner:
    """执行器门面：图编译 + checkpointer + 会话 + 留痕的装配与运行。"""

    def __init__(
        self,
        db: Database,
        model: ChatModel | None = None,
        checkpointer: Any | None = None,
        tenant_id: str = "default",
        steer_hub: Any | None = None,
    ) -> None:
        self.db = db.for_tenant(tenant_id) if tenant_id is not None else db
        self.model = model            # None → get_model()（环境变量选 provider）
        self.checkpointer = checkpointer
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        #: 每会话 steering 队列 + 运行登记（docs/38 阶段 B/C；渠道层注入，
        #: None = 未启用 steering）。duck-typed：kernel 不 import 渠道层。
        self.steer_hub = steer_hub
        self._cp_ready = self.checkpointer is not None
        self.recorder = AuditRecorder(db, tenant_id)

    def _resolve_model(self, model: ChatModel | None = None) -> ChatModel:
        """显式注入优先；默认供应商必须属于当前 runner 租户。

        W4/B5-2：含显式注入模型在内的全部模型入口统一经 MeteredModel 包装
        （计费开启且已绑定 Root Context 时生效，幂等、不改 Core 契约）。
        """
        from cangqing_product.billing_metering import meter_model

        return meter_model(model or self.model or get_model(db=self.db, tenant_id=self.tenant_id))

    async def _ensure_checkpointer(self) -> Any:
        if not self._cp_ready:
            self.checkpointer = await make_checkpointer(self.db)
            self._cp_ready = True
        return self.checkpointer

    async def _maybe_to_thread(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        """PG 同步 DB 准备阻塞项迁到线程池；SQLite 保持原同步路径避免连接竞争。"""
        if self.db.backend == "postgresql" and os.environ.get(
            "CQ_DB_TO_THREAD_ENABLED", "1"
        ).strip().lower() not in ("0", "false", "no", "off"):
            return await asyncio.to_thread(func, *args, **kwargs)
        return func(*args, **kwargs)

    def _prepare_skills(self, employee_id: str, user_id: str | None, user_text: str):
        """技能单次装配（P0-B §8.1）：一次 effective_skills + 一次目录扫描。"""
        from cangqing_product.runtime.kernel.skills import SkillStore
        from cangqing_product.runtime.kernel.skills.runtime import list_runnable

        try:
            runnable = list_runnable(employee_id, self.tenant_id)
        except Exception:  # noqa: BLE001 - 技能运行时不可用不影响提示词装配
            runnable = []
        store = SkillStore(self.db, tenant_id=self.tenant_id)
        effective = store.effective_skills(
            employee_id, user_id=user_id, runnable=runnable,
        )
        prompt, meta = store.render_runtime_prompt_with_meta(
            employee_id, user_text, user_id=user_id, effective_skills=effective,
        )
        return effective, runnable, prompt, meta

    async def preflight(
        self,
        session_id: str,
        *,
        employee_id: str | None = None,
        require_active: bool = True,
    ) -> KernelPreflight:
        """单次预检：员工/会话/checkpointer/编译图/状态快照/挂起中断（§8.1）。

        CangqingKernelExecutor 用结果判断人工确认提醒，并把同一份预检传入
        ``run(..., preflight=...)`` / ``resume(..., preflight=...)``，避免
        ``pending_interrupts()`` 与执行入口重复加载与装配。
        """
        session = get_session(self.db, session_id, tenant_id=self.tenant_id)
        if session is None:
            raise SessionNotFound(f"会话不存在: {session_id}")
        emp_id = str(employee_id or session.get("employee_id") or "")
        instance = _load_employee_tenant(self.db, emp_id, self.tenant_id)
        if require_active:
            self._require_active(instance)
        checkpointer = await self._ensure_checkpointer()
        graph = compile(instance, checkpointer)
        thread_id = tenant_thread_id(self.tenant_id, session_id)
        snapshot = await graph.aget_state({"configurable": {"thread_id": thread_id}})
        return KernelPreflight(
            employee_id=emp_id,
            session_id=session_id,
            instance=instance,
            session=session,
            checkpointer=checkpointer,
            graph=graph,
            snapshot=snapshot,
            pending_interrupts=_pending_from_snapshot(snapshot),
        )

    def _begin_run_metrics(
        self, *, round_id: str | None, session_id: str | None = None,
        employee_id: str = "",
    ) -> tuple[Any, RunMetrics | None]:
        """无外层收集器（非 Core 组合根路径）时，由 KernelRunner 自建收集器。"""
        if current_metrics() is not None or not metrics_enabled():
            return None, None
        metrics = RunMetrics(
            run_id=round_id or "",
            session_id=session_id or "",
            employee_id=employee_id or "",
            tenant_id=self.tenant_id,
        )
        return set_current_metrics(metrics), metrics

    def _finish_run_metrics(
        self, token: Any, metrics: RunMetrics | None, *, outcome: str = "completed"
    ) -> None:
        if metrics is None or token is None:
            return
        try:
            summary = metrics.finalize(outcome=outcome)
            trace_id = metrics.anchors.get("trace_id")
            if trace_meta_enabled() and trace_id:
                from cangqing_product.runtime.observability.trace import TraceRecorder

                TraceRecorder(self.db, tenant_id=self.tenant_id).merge_meta(
                    str(trace_id), {"perf": summary}
                )
        finally:
            reset_current_metrics(token)

    async def aclose(self) -> None:
        """释放 checkpointer 连接（长生命周期进程/测试 teardown 用）。"""
        cp = self.checkpointer
        if cp is not None:
            conn = getattr(cp, "conn", None)
            if conn is not None and hasattr(conn, "close"):
                try:
                    await conn.close()
                except Exception:  # noqa: BLE001 - 幂等收尾
                    pass
            self.checkpointer = None
            self._cp_ready = False

    # ------------------------------------------------------------------ 装配
    async def _build_context(
        self,
        instance: EmployeeInstance,
        session_id: str | None,
        channel: str | None,
        model: ChatModel | None = None,
        extra_tools: tuple[list[Any], dict[str, Any]] | None = None,
        user_id: str | None = None,
        skill_meta: dict[str, Any] | None = None,
        plan: dict[str, Any] | None = None,
        tool_observer: Any | None = None,
        model_observer: Any | None = None,
        change_context: Any | None = None,
        effective_skills: list[dict[str, Any]] | None = None,
        runnable_skills: list[dict[str, Any]] | None = None,
        session_project_id: str | None = None,
        discovery_query: str = "",
        explicit_tool_names: set[str] | None = None,
        max_turns: int | None = None,
    ) -> tuple[KernelContext, list[str], list[str]]:
        """装配 KernelContext（模型/工具均经审计装饰 + ACL 双执行点）。

        :return: (ctx, skipped_tools, acl_denied_tools)。
            skipped = 白名单内无实现的工具名（外部连接器工具由动态发现/加载负责）；
            acl_denied = 被 ACL deny 规则过滤的工具名（§2.4 数据出口）。
        """
        base_model = self._resolve_model(model)
        actx = make_audit_ctx(self.recorder, instance.employee_id, session_id, channel)
        audited_model = base_model if isinstance(base_model, AuditedModel) else AuditedModel(
            base_model, actx, skill_meta=skill_meta, model_observer=model_observer,
        )

        tool_build_started = mono_now_ms()
        builtin_meta: dict[str, Any] = {}
        specs, fns = await build_builtin_tools(
            self.db, instance.employee_id, instance.allowed_tools(),
            session_id=session_id, user_id=user_id, channel=channel,
            emit_event=self.recorder.emit, change_context=change_context,
            effective_skills=effective_skills,
            runnable_skills=runnable_skills,
            employee_config=instance.config,
            session_project_id=session_project_id,
            meta_out=builtin_meta,
            include_external=False,
        )
        metrics_add_timing("tool_discovery_duration", mono_now_ms() - tool_build_started)
        discovered_tool_count = len(specs)

        # §2.4 数据出口过滤（任务 4）：装配面 + 调用面双执行点
        injection_started = mono_now_ms()
        guard = AclGuard(self.db, emit_event=self.recorder.emit)
        specs, acl_denied = guard.filter_specs(specs, instance.employee_id)

        # 调用方注入的临时工具（docs/40 P2：团队内 team.spawn_task）。
        # 不走场景包白名单与 ACL——它是运行期能力，不是员工的常驻工具。
        if extra_tools:
            extra_specs, extra_fns = extra_tools
            existing = {s.name for s in specs}
            specs = specs + [s for s in extra_specs if s.name not in existing]
            fns.update(extra_fns)

        # 轻量多智能体：主会话（web）可按需派生 subagent。
        # 仅 web 通道装配，subagent 会话（channel="subagent"）不装配，
        # 从而强制委派深度 = 1，避免递归爆炸。
        subagent_roster = ""
        if channel == "web" and session_id:
            try:
                if session_project_id is not None:
                    project_id = session_project_id
                else:
                    rows = self.db.query(
                        "SELECT project_id FROM session WHERE id = ? AND tenant_id = ?",
                        (session_id, self.tenant_id),
                    )
                    project_id = str(rows[0][0]) if rows and rows[0][0] else ""
                if project_id:
                    team_rows = self.db.query(
                        "SELECT pt.employee_id, e.name, pt.capability, e.capability "
                        "FROM project_team pt JOIN employee e "
                        "ON e.id = pt.employee_id AND e.tenant_id = pt.tenant_id "
                        "WHERE pt.project_id = ? AND pt.employee_id != ? AND pt.tenant_id = ? "
                        "ORDER BY pt.created_at ASC",
                        (project_id, instance.employee_id, self.tenant_id),
                    )
                    if team_rows:
                        from cangqing_product.runtime.kernel.team.router import resolve_capability

                        roster_lines = []
                        for emp_id, emp_name, capability, employee_capability in team_rows:
                            cap, _source = resolve_capability(
                                self.db, str(emp_id), name=str(emp_name),
                                project_capability=str(capability or ""),
                                employee_capability=str(employee_capability or ""),
                                tenant_id=self.tenant_id,
                            )
                            try:
                                specialist = _load_employee_tenant(self.db, str(emp_id), self.tenant_id)
                                tools_hint = "、".join(specialist.allowed_tools()[:12]) or "无"
                            except Exception:  # noqa: BLE001 - 单个专员读取失败不影响名单
                                tools_hint = "未知"
                            roster_lines.append(
                                f"- {emp_id}（{emp_name}）：{cap}｜可用工具：{tools_hint}"
                            )
                        subagent_roster = (
                            "【可调用专员】当本轮任务包含你能力卡之外的专项阶段时，"
                            "可调用 spawn_subagent 工具把该阶段交给对应专员，"
                            "专员在独立上下文里执行，只回传阶段结论。\n"
                            + "\n".join(roster_lines)
                            + "\n\n决策规则：先看任务是否能拆成多个阶段、阶段之间是否有依赖、"
                            "该阶段是否属于某位专员的职责；符合这些条件就交给专员，"
                            "单目标的简单请求由你直接处理。"
                        )
                        spawn_spec = ToolSpec(
                            name="spawn_subagent",
                            description=(
                                "把一个自包含的专项阶段派发给指定专员执行。"
                                "专员在独立上下文里运行，只返回阶段结论摘要。"
                            ),
                            parameters={
                                "type": "object",
                                "properties": {
                                    "specialist_id": {
                                        "type": "string",
                                        "description": "专员 id，从【可调用专员】名单中选取",
                                    },
                                    "task": {
                                        "type": "string",
                                        "description": (
                                            "自包含的任务书：说明要做什么、输入材料、"
                                            "期望产出。专员看不到当前对话，必须把背景写全。"
                                        ),
                                    },
                                    "required_tools": {
                                        "type": "array",
                                        "items": {"type": "string"},
                                        "description": (
                                            "可选：完成任务必需的工具名（如 project.delete_file）。"
                                            "专员不具备时会立即拒绝派发，不创建子会话。"
                                        ),
                                    },
                                    "stage_index": {
                                        "type": "integer",
                                        "description": "可选：本轮计划中的阶段序号（从 1 开始）。",
                                    },
                                },
                                "required": ["specialist_id", "task"],
                            },
                        )
                        existing = {s.name for s in specs}
                        if spawn_spec.name not in existing:
                            specs.append(spawn_spec)

                        async def _spawn_subagent(tc: ToolCall, _pid: str = project_id,
                                                  _uid: str = (user_id or "subagent")) -> Any:
                            specialist_id = str(tc.args.get("specialist_id") or "").strip()
                            task = str(tc.args.get("task") or "").strip()
                            required_tools = tc.args.get("required_tools") or []
                            stage_index = tc.args.get("stage_index")
                            stage_extra = (
                                {"stage_index": stage_index}
                                if isinstance(stage_index, int) and not isinstance(stage_index, bool)
                                else {}
                            )
                            if isinstance(required_tools, str):
                                required_tools = [required_tools]
                            if not specialist_id or not task:
                                return {"ok": False, "error": "specialist_id 和 task 必填"}
                            if specialist_id not in {str(r[0]) for r in team_rows}:
                                return {"ok": False, "error": f"专员不存在: {specialist_id}"}
                            # 派发前校验必需工具：不满足则立即失败，不创建子会话（docs/42 §2.5）
                            if required_tools:
                                try:
                                    specialist = _load_employee_tenant(self.db, specialist_id)
                                    available = set(specialist.allowed_tools())
                                except Exception as exc:  # noqa: BLE001
                                    return {"ok": False, "error": f"专员配置读取失败: {exc}"}
                                missing = [str(t) for t in required_tools if str(t) not in available]
                                if missing:
                                    return {
                                        "ok": False,
                                        "error": (
                                            f"专员 {specialist_id} 缺少工具 {', '.join(missing)}，"
                                            "未创建子会话；请改派其他专员或由主智能体处理。"
                                        ),
                                    }
                            import uuid
                            chat_id = f"subagent:{session_id}:{uuid.uuid4().hex[:8]}"

                            def _delegate(status: str, **extra: Any) -> None:
                                try:
                                    self.recorder.emit(
                                        employee_id=instance.employee_id,
                                        event_type=AuditEventType.DELEGATION.value,
                                        actor=f"employee:{instance.employee_id}",
                                        session_id=session_id,
                                        channel=channel,
                                        payload={
                                            "status": status,
                                            "specialist_id": specialist_id,
                                            "task_preview": _preview(task, 500),
                                            "parent_session_id": session_id,
                                            **extra,
                                        },
                                    )
                                except Exception:  # noqa: BLE001 - 留痕失败不影响委派
                                    logger.warning("delegation 留痕失败", exc_info=True)

                            _delegate("started", **stage_extra)
                            try:
                                result = await self.run(
                                    specialist_id, task,
                                    channel="subagent", chat_id=chat_id,
                                    user_id=_uid, project_id=_pid,
                                    origin_type="subagent", origin_id=str(session_id or ""),
                                    origin_meta={
                                        "parent_session_id": str(session_id or ""),
                                        "specialist_id": specialist_id,
                                        "child_chat_id": chat_id,
                                    },
                                )
                                text = (result.final_text or "").strip()
                                if not text:
                                    _delegate("failed", child_session_id=result.session_id,
                                              error="empty_result", **stage_extra)
                                    return {"ok": False, "error": "专员未返回结果"}
                                # 只回传结论摘要（限制长度），避免子任务全文撑爆主上下文
                                summary = text if len(text) <= 2000 else text[:2000] + "\n…（已截断）"
                                _delegate("finished", child_session_id=result.session_id,
                                          result_preview=_preview(summary, 500), **stage_extra)
                                return {"ok": True, "result": summary, "session_id": result.session_id}
                            except Exception as exc:  # noqa: BLE001
                                _delegate("failed", error=type(exc).__name__, **stage_extra)
                                return {"ok": False, "error": f"专员执行失败: {exc}"}

                        fns[spawn_spec.name] = _spawn_subagent
            except Exception:  # noqa: BLE001 - subagent 装配失败不影响主对话
                logger.exception("subagent 工具装配失败: session=%s", session_id)

        # 计划即约束（docs/42 §13.4）：校验通过的计划注入本轮系统提示。
        # 只有装配了专员名单（可派生 subagent）时才有意义。
        if plan and subagent_roster:
            from cangqing_product.runtime.kernel.team.planner import render_plan_prompt

            subagent_roster = (
                subagent_roster + "\n\n"
                + render_plan_prompt(plan, primary_id=instance.employee_id)
            )

        # P0-C2：外部工具不再全量装配 —— 经 ToolPermissionPolicy / DiscoveryAdapter /
        # 注入预算进入当前 Run 的 Active Tools；内部 always 工具保持既有语义。
        active_set = None
        policy = None
        provider = None
        declared: list[Any] = []
        try:
            from cangqing_product.runtime.connectors.acl import ConnectorAclRuntime
            from cangqing_product.runtime.connectors.base import ConnectorRegistry
            from cangqing_product.runtime.connectors.manager import (
                get_connector_runtime_manager,
            )
            from cangqing_product.runtime.connectors.permissions import ToolPermissionPolicy
            from cangqing_product.runtime.connectors.store import ConnectorStore
            from cangqing_product.runtime.connectors.toolset import (
                ActiveToolSet,
                ExternalToolProvider,
            )
            from cangqing_product.runtime.kernel.runner.builtin_tools import (
                _declared_connectors,
            )

            declared = _declared_connectors(
                self.db, instance.employee_id, employee_config=instance.config,
            )
            try:
                registry = ConnectorStore(self.db, tenant_id=self.tenant_id).registry()
            except Exception:  # noqa: BLE001 - 旧库未迁移时退回 env 配置
                registry = ConnectorRegistry()
            policy = ToolPermissionPolicy(
                tenant_id=self.tenant_id,
                employee_id=instance.employee_id,
                allowed_tools=instance.allowed_tools(),
                declared_servers={str(decl.server) for decl in declared},
                guard=guard,
                user_id=user_id,
                session_id=session_id,
                channel=channel,
            )
            acl_runtime = ConnectorAclRuntime(
                db=self.db,
                employee_id=instance.employee_id,
                user_id=user_id,
                session_id=session_id,
                channel=channel,
                emit_event=self.recorder.emit,
            )
            provider = ExternalToolProvider(
                db=self.db,
                tenant_id=self.tenant_id,
                employee_id=instance.employee_id,
                user_id=user_id,
                channel=channel,
                session_id=session_id,
                allowed_tools=instance.allowed_tools(),
                declared_connectors=declared,
                registry=registry,
                policy=policy,
                acl_runtime=acl_runtime,
                manager=get_connector_runtime_manager(),
            )
            await provider.prepare(
                discovery_query or "", explicit_names=explicit_tool_names,
            )
            active_set = ActiveToolSet(
                provider=provider,
                policy=policy,
                internal_specs=specs,
                internal_fns=fns,
            )
            active_set.add_meta_tools()
            await active_set.auto_inject(
                discovery_query or "", explicit_names=explicit_tool_names,
            )
            specs = active_set.specs()
            fns = active_set.fns()
            # 企微身份提示仅在企业微信渠道，或本轮确实注入/发现企微工具时注入，
            # 避免普通 Web 会话（出题、写文档等）系统提示被无关身份说明污染。
            if user_id and _should_inject_wecom_identity(channel, specs, provider):
                try:
                    from cangqing_product.runtime.wecom.mcp_tools import (
                        wecom_identity_context,
                    )

                    hint = wecom_identity_context(self.db, user_id)
                    if hint:
                        builtin_meta["wecom_identity_hint"] = hint
                except Exception:  # noqa: BLE001 - 身份提示失败不影响工具目录
                    pass
        except Exception:  # noqa: BLE001 - 外部工具失败不影响内部工具对话
            logger.exception("动态外部工具装配失败: employee=%s", instance.employee_id)

        external_prefixes = {str(decl.server) for decl in declared} | {"wecom"}
        skipped = [
            t for t in instance.allowed_tools()
            if t not in fns and str(t).split(".", 1)[0] not in external_prefixes
        ]
        spec_by_name = {s.name: s for s in specs}

        def _wrap_tool(name: str, raw_fn: Any, spec: Any = None) -> Any:
            audited = raw_fn if isinstance(raw_fn, AuditedTool) else AuditedTool(
                name, raw_fn, actx, spec=spec, observer=tool_observer,
            )
            # 调用面拦截（deny → permission_denied 留痕 + DENIED_RESULT）
            return guard.guard_tool(
                name, audited,
                employee_id=instance.employee_id,
                session_id=session_id,
                channel=channel,
            )

        audited_fns: dict[str, Any] = {
            name: _wrap_tool(name, fn, spec_by_name.get(name))
            for name, fn in fns.items()
        }

        async def _resolve_router_fn(name: str) -> Any:
            fn = audited_fns.get(name)
            if fn is None and active_set is not None:
                loaded = active_set.get_loaded(name)
                if loaded is not None:
                    fn = _wrap_tool(name, loaded.fn, loaded.spec)
                    audited_fns[name] = fn
            return fn

        from cangqing_product.runtime.connectors.router import ToolRouter

        router = ToolRouter(
            get_fn=_resolve_router_fn,
            get_metadata=(
                active_set.get_metadata if active_set is not None
                else (lambda _name: None)
            ),
            get_spec=(
                active_set.get_spec if active_set is not None
                else (lambda name: spec_by_name.get(name))
            ),
            policy=policy,
            connector_check=(
                provider.check_connector_current if provider is not None else None
            ),
            resolve_name=active_set.resolve_name if active_set is not None else None,
        )

        async def _run_tool(tool_call: ToolCall) -> Any:
            return await router.run(tool_call)

        # docs/38 阶段 B：会话运行中时给图节点一个步边界 drain 视图
        steer_view = None
        if self.steer_hub is not None and session_id:
            steer_view = self.steer_hub.view(session_id)

        ctx = KernelContext(
            instance=instance,
            model=audited_model,
            tool_specs=specs,
            run_tool=_run_tool,
            steer=steer_view,
            subagent_roster=subagent_roster,
            runtime_context=str(builtin_meta.get("wecom_identity_hint") or ""),
            tool_specs_provider=(
                active_set.specs if active_set is not None else None
            ),
            tool_provider=active_set,
            max_turns=resolve_max_turns(
                getattr(getattr(instance, "graph_def", None), "max_turns", None),
                max_turns,
            ),
        )
        metrics = current_metrics()
        if metrics is not None:
            if active_set is not None:
                discovered_metric, injected_metric, schema_chars, schema_tokens = (
                    active_set.tool_stats()
                )
            else:
                injected_metric = len(specs)
                schema_chars = 0
                schema_tokens = 0
                for spec in specs:
                    chars = (
                        len(spec.name)
                        + len(spec.description or "")
                        + len(json.dumps(
                            spec.parameters or {}, ensure_ascii=False, separators=(",", ":"),
                        ))
                    )
                    schema_chars += chars
                    schema_tokens += max(1, (chars + 3) // 4) if chars else 0
                discovered_metric = discovered_tool_count
            metrics.set_tool_schema_stats(
                discovered=discovered_metric,
                injected=injected_metric,
                chars=schema_chars,
                tokens_est=schema_tokens,
            )
            for name in acl_denied:
                metrics.record_not_injected(name, "permission")
            for name in skipped:
                metrics.record_not_injected(name, "connector_unavailable")
        metrics_add_timing("tool_injection_duration", mono_now_ms() - injection_started)
        return ctx, skipped, acl_denied

    def _initial_messages(
        self, instance: EmployeeInstance, state_messages: list[dict], user_text: str | None,
        user_id: str | None = None, skills_prompt: str | None = None,
        subagent_roster: str = "", skill_meta: dict[str, Any] | None = None,
        session_id: str | None = None, channel: str | None = None,
        user_content: Any | None = None, runtime_context: str = "",
    ) -> ReplaceMessages:
        """刷新员工上下文并追加本轮 user；显式替换旧消息通道。

        老会话也重新读取 Skills，确保编辑、启停和用户覆盖立即生效；压缩摘要
        等其他 system 消息保留，不重复堆积员工 system prompt。
        """
        history = list(state_messages)
        while history and history[0].get("role") == "system":
            content = str(history[0].get("content") or "")
            if content.startswith("[Archived Context Summary]"):
                break
            history.pop(0)

        if skills_prompt is None:
            from cangqing_product.runtime.kernel.skills import SkillStore

            skills_prompt, skill_meta = SkillStore(
                self.db, tenant_id=self.tenant_id
            ).render_runtime_prompt_with_meta(
                instance.employee_id, user_text, user_id=user_id
            )
        prompt_started = mono_now_ms()
        from cangqing_product.runtime.kernel.runner.prompt_assembler import PromptAssembler

        assembly = PromptAssembler(self.db).assemble(
            instance, user_id=user_id, skills_prompt=skills_prompt or "",
            skill_meta=skill_meta, subagent_roster=subagent_roster,
            runtime_context=runtime_context,
        )
        prompt = assembly.text
        if skill_meta is not None:
            skill_meta["prompt_sections"] = assembly.sections
            try:
                self.recorder.emit(
                    employee_id=instance.employee_id,
                    event_type=AuditEventType.PROMPT_COMPOSITION.value,
                    actor=f"employee:{instance.employee_id}",
                    session_id=session_id, channel=channel,
                    payload={"sections": assembly.sections,
                             "skill_mode": skill_meta.get("mode", "full"),
                             "skill_top_k": skill_meta.get("top_k"),
                             "total_tokens": sum(s["tokens"] for s in assembly.sections)},
                    redactions=["prompt_full_text"],
                )
            except Exception:  # noqa: BLE001 - 构成审计失败不影响对话
                logger.debug("prompt_composition 留痕失败", exc_info=True)
        out: list[dict[str, Any]] = []
        if prompt:
            out.append({"role": "system", "content": prompt})
        out.extend(history)
        if user_content is not None:
            out.append({"role": "user", "content": user_content})
        elif user_text is not None:
            out.append({"role": "user", "content": user_text})
        metrics_add_timing("prompt_build_duration", mono_now_ms() - prompt_started)
        return ReplaceMessages(out)

    # ---------------------------------------------------------- 按需协作计划
    def _session_project_id(self, session_id: str) -> str:
        try:
            rows = self.db.query(
                "SELECT project_id FROM session WHERE id = ? AND tenant_id = ?",
                (session_id, self.tenant_id),
            )
            return str(rows[0][0] or "") if rows else ""
        except Exception:  # noqa: BLE001 - 读取失败按非项目会话处理
            return ""

    async def _maybe_plan(
        self,
        project_id: str,
        employee_id: str,
        user_text: str,
        session_id: str,
        channel: str | None,
        model: ChatModel | None = None,
    ) -> dict[str, Any] | None:
        """生成并校验本轮协作计划；不满足条件一律返回 None（docs/42 §13）。"""
        if channel != "web" or not project_id:
            record_planning_outcome("skipped")
            return None
        try:
            from cangqing_product.runtime.kernel.team.planner import (
                Planner,
                plan_gate,
                should_plan,
            )
            from cangqing_product.runtime.kernel.team.router import TeamRouter

            router = TeamRouter(self.db)
            # P0-D §8.3：轻量门控前置（先看团队人数/多阶段连接词，不满足直接跳过，
            # 不构建能力卡、不调用规划模型）。
            member_count = router.planning_member_count(project_id)
            if not plan_gate(user_text, member_count=member_count):
                record_planning_outcome("skipped")
                return None
            cards = router.build_agent_cards(project_id)
            if not should_plan(user_text, cards):
                record_planning_outcome("skipped")
                return None
            record_planning_triggered()
            plan = await Planner(self._resolve_model(model)).plan(
                user_text, cards, primary_id=employee_id
            )
            if not plan:
                return None
            try:
                self.recorder.emit(
                    employee_id=employee_id,
                    event_type=AuditEventType.PLAN_CREATED.value,
                    actor=f"employee:{employee_id}",
                    session_id=session_id,
                    channel=channel,
                    payload={
                        "confidence": plan.get("confidence"),
                        "stages": plan.get("stages"),
                        "reason": plan.get("reason"),
                    },
                )
            except Exception:  # noqa: BLE001 - 留痕失败不影响本轮执行
                logger.debug("plan_created 留痕失败", exc_info=True)
            return plan
        except Exception:  # noqa: BLE001 - 计划器异常回退单执行者
            logger.exception("协作计划生成失败: session=%s", session_id)
            record_planning_outcome("degraded")
            return None

    def _record_plan_deviation(
        self,
        instance: EmployeeInstance,
        session_id: str,
        channel: str | None,
        plan: dict[str, Any],
    ) -> None:
        """计划中应派给专员的阶段未发生委派时留痕（docs/42 §13.4）。"""
        expected = {
            str(stage.get("employee_id"))
            for stage in plan.get("stages", [])
            if str(stage.get("employee_id")) != instance.employee_id
        }
        if not expected:
            return
        try:
            events = self.recorder.query_events(session_id=session_id)
            started = {
                str((event.get("payload") or {}).get("specialist_id"))
                for event in events
                if event.get("event_type") == AuditEventType.DELEGATION.value
                and (event.get("payload") or {}).get("status") == "started"
            }
            missing = sorted(expected - started)
            if not missing:
                return
            self.recorder.emit(
                employee_id=instance.employee_id,
                event_type=AuditEventType.PLAN_DEVIATION.value,
                actor=f"employee:{instance.employee_id}",
                session_id=session_id,
                channel=channel,
                payload={
                    "missing_specialists": missing,
                    "reason": "计划中的专员阶段未执行（委派失败或模型未遵循）",
                },
            )
        except Exception:  # noqa: BLE001 - 偏差留痕失败不影响本轮结果
            logger.debug("plan_deviation 留痕失败", exc_info=True)

    # ------------------------------------------------------------------- run
    @staticmethod
    def _require_active(instance: EmployeeInstance) -> None:
        """上下岗语义：仅 active 员工可执行对话（控制台下岗后立即生效）。"""
        if instance.status != "active":
            raise EmployeeInactive(
                f"员工未上岗（{instance.employee_id} status={instance.status}），"
                "请先在控制台完成上岗"
            )

    async def run(
        self,
        employee_id: str,
        user_text: str,
        *,
        channel: str = "web",
        chat_id: str,
        user_id: str,
        session_id: str | None = None,
        model: ChatModel | None = None,
        extra_tools: tuple[list[Any], dict[str, Any]] | None = None,
        project_id: str | None = None,
        tool_observer: Any | None = None,
        model_observer: Any | None = None,
        attachments: list[dict[str, Any]] | None = None,
        message_type: str | None = None,
        account_id: str | None = None,
        chat_type: str | None = None,
        round_id: str | None = None,
        origin_type: str | None = None,
        origin_id: str | None = None,
        origin_meta: dict[str, Any] | None = None,
        change_context: Any | None = None,
        preflight: KernelPreflight | None = None,
        on_final_text: Any | None = None,
        max_turns: int | None = None,
    ) -> RunResult:
        """执行一轮对话（新会话自动创建；已有会话续接 checkpointer 历史）。

        ``extra_tools``：调用方临时注入的工具（name → fn），用于团队任务的
        运行期能力（docs/40 P2 ``team.spawn_task``）；普通对话传 None。
        ``project_id``：把会话绑定到项目工作区（团队任务等场景），让员工
        获得 project.list_files/read_file/write_file 等工具。
        ``attachments``：渠道附件元数据（名称/大小/MIME/本地路径），只进
        message_in 审计与后续多模态扩展，不改变纯文本链路。
        ``account_id`` / ``chat_type``：渠道来源账号与单聊/群聊标记（docs/85 P2.5）。
        ``round_id``：本轮执行归属 id（Core run_id），自动写入留痕 payload，
        供控制台会话页按轮次精确回放执行链路。
        """
        token = set_audit_round_id(round_id)
        metrics_token, metrics = self._begin_run_metrics(
            round_id=round_id, session_id=session_id, employee_id=employee_id,
        )
        outcome = "completed"
        try:
            with tenant_scope(self.tenant_id):
                return await self._run_in_tenant_scope(
                    employee_id, user_text, channel=channel, chat_id=chat_id,
                    user_id=user_id, session_id=session_id, model=model,
                    extra_tools=extra_tools, project_id=project_id,
                    tool_observer=tool_observer, model_observer=model_observer,
                    attachments=attachments, message_type=message_type,
                    account_id=account_id, chat_type=chat_type,
                    round_id=round_id, origin_type=origin_type, origin_id=origin_id,
                    origin_meta=origin_meta, change_context=change_context,
                    preflight=preflight, on_final_text=on_final_text,
                    max_turns=max_turns,
                )
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "failed"
            raise
        finally:
            self._finish_run_metrics(metrics_token, metrics, outcome=outcome)
            reset_audit_round_id(token)

    async def _run_in_tenant_scope(
        self, employee_id: str, user_text: str, *, channel: str, chat_id: str,
        user_id: str, session_id: str | None, model: ChatModel | None,
        extra_tools: tuple[list[Any], dict[str, Any]] | None,
        project_id: str | None, tool_observer: Any | None,
        model_observer: Any | None,
        attachments: list[dict[str, Any]] | None = None,
        message_type: str | None = None,
        account_id: str | None = None,
        chat_type: str | None = None,
        round_id: str | None = None,
        origin_type: str | None = None,
        origin_id: str | None = None,
        origin_meta: dict[str, Any] | None = None,
        change_context: Any | None = None,
        preflight: KernelPreflight | None = None,
        on_final_text: Any | None = None,
        max_turns: int | None = None,
    ) -> RunResult:
        use_preflight = (
            preflight is not None
            and preflight.session_id == session_id
            and preflight.employee_id == employee_id
        )
        if use_preflight and preflight is not None:
            instance = preflight.instance
            self._require_active(instance)
            session = preflight.session
            session_project = project_id or str(session.get("project_id") or "")
            session_user = (
                user_id if session_project else str(session.get("user_id") or user_id)
            )
        else:
            instance = _load_employee_tenant(self.db, employee_id, self.tenant_id)
            self._require_active(instance)
            if session_id is None:
                session_id = get_or_create_session(
                    self.db, employee_id, channel, chat_id, user_id,
                    project_id=project_id, tenant_id=self.tenant_id,
                    account_id=account_id, chat_type=chat_type,
                )
            session_row = self.db.query(
                "SELECT user_id, project_id FROM session WHERE id = ? AND tenant_id = ?",
                (session_id, self.tenant_id),
            )
            if session_id and not session_row:
                raise SessionNotFound(f"会话不存在: {session_id}")
            # 项目会话由多个成员共享：用户级技能覆盖/记忆必须按本轮操作者，
            # 不能沿用创建者。普通渠道会话仍固定使用其绑定用户。
            stored_project_id = str(session_row[0][1] or "") if session_row else ""
            session_project = project_id or stored_project_id
            session_user = user_id if session_project else (
                str(session_row[0][0]) if session_row else user_id
            )
        # 按需协作计划（docs/42 §13）：只有项目会话且装配了专员时才可能产生计划。
        # 模型超时/解析失败/校验不通过均返回 None，退回单执行者。
        planning_started = mono_now_ms()
        plan = await self._maybe_plan(
            session_project, employee_id, user_text, session_id, channel, model
        )
        metrics_add_timing("planning_duration", mono_now_ms() - planning_started)
        effective_skills, runnable_skills, skills_prompt, skill_meta = (
            await self._maybe_to_thread(
                self._prepare_skills, employee_id, session_user, user_text,
            )
        )
        if change_context is None:
            from cangqing_product.runtime.kernel.projects.changes import ChangeContext

            meta = dict(origin_meta or {})
            resolved_origin = origin_type or (
                "subagent" if channel == "subagent" else
                ("web_session" if channel in (None, "web") else "channel_session")
            )
            resolved_origin_id = origin_id or (
                str(meta.get("parent_session_id") or "") if resolved_origin == "subagent" else ""
            ) or str(session_id or "")
            change_context = ChangeContext(
                session_id=session_id, employee_id=employee_id, user_id=session_user,
                origin_type=resolved_origin, origin_id=resolved_origin_id,
                origin_meta=meta,
                turn_key=round_id or f"{session_id}:{uuid.uuid4().hex[:12]}",
                round_id=round_id,
            )
        ctx, skipped, acl_denied = await self._build_context(
            instance, session_id, channel, model, extra_tools,
            user_id=session_user, skill_meta=skill_meta, plan=plan,
            tool_observer=tool_observer, model_observer=model_observer,
            change_context=change_context,
            effective_skills=effective_skills,
            runnable_skills=runnable_skills,
            session_project_id=session_project,
            discovery_query=user_text or "",
            explicit_tool_names=set(),
            max_turns=max_turns,
        )

        # 收消息留痕（§2.3 收发消息；actor = human:user_id）
        message_in_payload: dict[str, Any] = {
            "text_preview": _preview(user_text), "channel": channel,
            "chat_id": chat_id, "user_id": user_id,
            "msg_type": message_type or "text",
        }
        if attachments:
            message_in_payload["attachments"] = attachments
        self.recorder.emit(
            employee_id=employee_id,
            event_type=AuditEventType.MESSAGE_IN.value,
            actor=f"human:{user_id}",
            session_id=session_id,
            channel=channel,
            payload=message_in_payload,
            redactions=["text_full"],
        )
        metrics_mark_message_in()

        if use_preflight:
            assert preflight is not None
            checkpointer = preflight.checkpointer
            graph = preflight.graph
            snapshot = preflight.snapshot
        else:
            checkpointer = await self._ensure_checkpointer()
            graph = compile(instance, checkpointer)
            snapshot = None
        thread_id = tenant_thread_id(self.tenant_id, session_id)
        config = {"configurable": {"thread_id": thread_id, "kernel_ctx": ctx}}

        # 会话历史（首轮空 → 注入 system prompt）
        if snapshot is None:
            snap = await graph.aget_state(config)
        else:
            snap = snapshot
        prior = list(snap.values.get("messages", [])) if snap is not None else []
        prior = _drop_orphan_tool_messages(prior)
        from cangqing_product.runtime.kernel.runner.memory_compact import compact_messages

        prior = await compact_messages(
            prior, employee_id=instance.employee_id,
            db=self.db, tenant_id=self.tenant_id,
        )
        # 硬轮次上限按「本轮」计数：以进入本轮前的历史 assistant 条数为基线
        ctx.turn_baseline = sum(1 for m in prior if m.get("role") == "assistant")
        user_content: Any | None = None
        if attachments and _supports_vision(self._resolve_model(model)):
            image_parts = _image_content_parts(attachments)
            if image_parts:
                user_content = [
                    {"type": "text", "text": user_text or "请查看附件图片"},
                    *image_parts,
                ]
        messages = await self._maybe_to_thread(
            self._initial_messages,
            instance, prior, user_text, user_id=session_user,
            skills_prompt=skills_prompt, subagent_roster=ctx.subagent_roster,
            skill_meta=skill_meta, session_id=session_id, channel=channel,
            user_content=user_content,
            runtime_context=ctx.runtime_context,
        )

        from cangqing_product.runtime.observability import (
            TraceRecorder,
            reset_current_trace,
            set_current_trace,
        )

        trace_recorder = TraceRecorder(self.db, tenant_id=self.tenant_id)
        trace_id = trace_recorder.start_run(
            session_id=session_id, employee_id=employee_id,
            project_id=session_project, channel=channel,
            model=str(getattr(model or self.model, "provider", "") or ""),
            run_id=round_id or "",
        )
        metrics = current_metrics()
        if metrics is not None:
            metrics.set_trace(trace_id)
        trace_token = set_current_trace(trace_id or None)
        task = asyncio.current_task()
        if self.steer_hub is not None and task is not None:
            self.steer_hub.register(session_id, task)
        try:
            result = await graph.ainvoke({"messages": messages}, config)
            finalized = self._finalize(
                instance, session_id, channel, result, config, skipped, acl_denied,
                plan=plan, on_final_text=on_final_text,
                project_id=session_project,
                change_turn_key=getattr(change_context, "turn_key", None),
            )
            trace_recorder.finish_run(
                trace_id, status=finalized.status,
                meta={"turns": finalized.meta.get("turns", 0), "run_id": round_id or ""},
            )
            return finalized
        except asyncio.CancelledError:
            trace_recorder.finish_run(trace_id, status="cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - 失败也记录 trace 终态
            trace_recorder.finish_run(
                trace_id, status="failed",
                error=f"{type(exc).__name__}: {exc}",
            )
            raise
        finally:
            if ctx.tool_provider is not None:
                ctx.tool_provider.clear()
            reset_current_trace(trace_token)
            try:
                flush_recorder = getattr(self.recorder, "flush", None)
                if callable(flush_recorder):
                    flush_recorder()
            except Exception:  # noqa: BLE001 - 非关键审计 flush 失败不阻断终态
                logger.debug("审计批量 flush 失败", exc_info=True)
            if self.steer_hub is not None and task is not None:
                self.steer_hub.unregister(session_id, task)

    # ---------------------------------------------------------- 挂起中断查询
    async def pending_interrupts(self, session_id: str) -> list[dict[str, Any]]:
        """查询会话是否处于人工确认中断挂起状态，返回中断载荷列表。

        外部渠道文本确认与控制台续跑都先用它判断「下一条消息是否为确认」；
        无会话、无快照或读取失败返回空列表（不阻断正常对话）。
        """
        if not session_id:
            return []
        try:
            preflight = await self.preflight(
                session_id, employee_id=None, require_active=False,
            )
        except Exception:  # noqa: BLE001 - 查询失败按无挂起处理
            logger.debug("查询会话挂起中断失败: session=%s", session_id, exc_info=True)
            return []
        return list(preflight.pending_interrupts)

    # ---------------------------------------------------------------- resume
    async def resume(
        self,
        session_id: str,
        resume_value: Any,
        *,
        channel: str | None = None,
        model: ChatModel | None = None,
        tool_observer: Any | None = None,
        model_observer: Any | None = None,
        user_id: str | None = None,
        round_id: str | None = None,
        preflight: KernelPreflight | None = None,
        on_final_text: Any | None = None,
        max_turns: int | None = None,
    ) -> RunResult:
        """中断恢复：从 checkpointer 快照续跑（人工确认回填）。"""
        token = set_audit_round_id(round_id)
        metrics_token, metrics = self._begin_run_metrics(
            round_id=round_id, session_id=session_id,
        )
        outcome = "completed"
        try:
            with tenant_scope(self.tenant_id):
                return await self._resume_in_tenant_scope(
                    session_id, resume_value, channel=channel, model=model,
                    tool_observer=tool_observer, model_observer=model_observer,
                    user_id=user_id, round_id=round_id, preflight=preflight,
                    on_final_text=on_final_text, max_turns=max_turns,
                )
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception:
            outcome = "failed"
            raise
        finally:
            self._finish_run_metrics(metrics_token, metrics, outcome=outcome)
            reset_audit_round_id(token)

    async def _resume_in_tenant_scope(
        self, session_id: str, resume_value: Any, *, channel: str | None,
        model: ChatModel | None, tool_observer: Any | None,
        model_observer: Any | None, user_id: str | None = None,
        round_id: str | None = None, preflight: KernelPreflight | None = None,
        on_final_text: Any | None = None, max_turns: int | None = None,
    ) -> RunResult:
        from langgraph.types import Command

        use_preflight = preflight is not None and preflight.session_id == session_id
        if use_preflight and preflight is not None:
            session = preflight.session
            if preflight.employee_id != str(session.get("employee_id") or ""):
                use_preflight = False
            else:
                instance = preflight.instance
                self._require_active(instance)
        if not use_preflight:
            session = get_session(self.db, session_id, tenant_id=self.tenant_id)
            if session is None:
                raise SessionNotFound(f"会话不存在: {session_id}")
            instance = _load_employee_tenant(
                self.db, session["employee_id"], self.tenant_id,
            )
            self._require_active(instance)
        employee_id = session["employee_id"]
        ch = channel or session["channel"]
        # 共享项目由当前批准人继续执行；普通渠道会话仍绑定原用户。
        resume_user = user_id if session.get("project_id") else session.get("user_id")
        # 恢复时没有新的用户问题：目录仍常驻，正文不按旧问题重新猜测。
        effective_skills, runnable_skills, _skills_prompt, skill_meta = (
            await self._maybe_to_thread(
                self._prepare_skills, employee_id, resume_user, "",
            )
        )
        from cangqing_product.runtime.kernel.projects.changes import ChangeContext

        resume_change_ctx = ChangeContext(
            session_id=session_id, employee_id=employee_id, user_id=resume_user,
            origin_type=("web_session" if ch in (None, "web") else "channel_session"),
            origin_id=str(session_id or ""), origin_meta={"resumed": True},
            turn_key=round_id or f"{session_id}:resume:{uuid.uuid4().hex[:10]}",
            round_id=round_id,
        )
        # P0-C2：中断恢复需重建 Active Tools —— 从快照待定工具调用/最近用户输入
        # 提取发现提示，保证被中断的工具可重新加载后再重放（语义不变）。
        if use_preflight:
            assert preflight is not None
            checkpointer = preflight.checkpointer
            graph = preflight.graph
            snapshot = preflight.snapshot
        else:
            checkpointer = await self._ensure_checkpointer()
            graph = compile(instance, checkpointer)
            thread_id_pre = tenant_thread_id(self.tenant_id, session_id)
            snapshot = await graph.aget_state(
                {"configurable": {"thread_id": thread_id_pre}}
            )
        pre_messages = list(snapshot.values.get("messages", [])) if snapshot is not None else []
        pending_tool_names: set[str] = set()
        for message in reversed(pre_messages):
            if message.get("role") == "assistant" and message.get("tool_calls"):
                for call in message.get("tool_calls") or []:
                    call_id = str(call.get("id") or "")
                    already = any(
                        item.get("role") == "tool"
                        and str(item.get("tool_call_id") or "") == call_id
                        for item in pre_messages
                    )
                    if not already and call.get("name"):
                        pending_tool_names.add(str(call.get("name")))
                break
        last_user_text = next(
            (
                str(item.get("content") or "")
                for item in reversed(pre_messages)
                if item.get("role") == "user"
            ),
            "",
        )
        resume_discovery_query = " ".join(
            [last_user_text, *sorted(pending_tool_names)]
        ).strip()
        ctx, skipped, acl_denied = await self._build_context(
            instance, session_id, ch, model,
            user_id=resume_user, skill_meta=skill_meta,
            tool_observer=tool_observer, model_observer=model_observer,
            change_context=resume_change_ctx,
            effective_skills=effective_skills,
            runnable_skills=runnable_skills,
            session_project_id=str(session.get("project_id") or ""),
            discovery_query=resume_discovery_query,
            explicit_tool_names=pending_tool_names,
            max_turns=max_turns,
        )
        ctx.turn_baseline = sum(
            1 for m in pre_messages if m.get("role") == "assistant"
        )

        thread_id = tenant_thread_id(self.tenant_id, session_id)
        config = {"configurable": {"thread_id": thread_id, "kernel_ctx": ctx}}
        state_messages = pre_messages
        refreshed_messages = await self._maybe_to_thread(
            self._initial_messages,
            instance, state_messages, None, user_id=resume_user,
            skills_prompt=_skills_prompt, skill_meta=skill_meta,
            session_id=session_id, channel=ch,
            runtime_context=ctx.runtime_context,
        )
        from cangqing_product.runtime.observability import (
            TraceRecorder,
            reset_current_trace,
            set_current_trace,
        )

        trace_recorder = TraceRecorder(self.db, tenant_id=self.tenant_id)
        trace_id = trace_recorder.start_run(
            session_id=session_id, employee_id=employee_id,
            project_id=str(session.get("project_id") or ""), channel=ch,
            model=str(getattr(model or self.model, "provider", "") or ""),
            run_id=round_id or "",
            meta={"resumed": True},
        )
        metrics = current_metrics()
        if metrics is not None:
            metrics.set_trace(trace_id)
        trace_token = set_current_trace(trace_id or None)
        task = asyncio.current_task()
        if self.steer_hub is not None and task is not None:
            self.steer_hub.register(session_id, task)
        try:
            result = await graph.ainvoke(
                Command(resume=resume_value, update={"messages": refreshed_messages}),
                config,
            )
            finalized = self._finalize(
                instance, session_id, ch, result, config, skipped, acl_denied,
                on_final_text=on_final_text,
                project_id=str(session.get("project_id") or ""),
                change_turn_key=resume_change_ctx.turn_key,
            )
            trace_recorder.finish_run(
                trace_id, status=finalized.status,
                meta={"turns": finalized.meta.get("turns", 0), "resumed": True},
            )
            return finalized
        except asyncio.CancelledError:
            trace_recorder.finish_run(trace_id, status="cancelled")
            raise
        except Exception as exc:  # noqa: BLE001
            trace_recorder.finish_run(
                trace_id, status="failed", error=f"{type(exc).__name__}: {exc}",
            )
            raise
        finally:
            if ctx.tool_provider is not None:
                ctx.tool_provider.clear()
            reset_current_trace(trace_token)
            try:
                flush_recorder = getattr(self.recorder, "flush", None)
                if callable(flush_recorder):
                    flush_recorder()
            except Exception:  # noqa: BLE001 - 非关键审计 flush 失败不阻断终态
                logger.debug("审计批量 flush 失败", exc_info=True)
            if self.steer_hub is not None and task is not None:
                self.steer_hub.unregister(session_id, task)

    # ---------------------------------------------------------------- branch
    async def clone_thread(
        self, source_session_id: str, target_session_id: str, employee_id: str,
        up_to_message_count: int | None = None,
    ) -> bool:
        """复制源会话的 checkpointer 消息上下文到目标会话（docs/41）。

        只复制 ``messages`` 通道；源会话没有快照（尚未跑过模型）时返回
        ``False``，调用方仍保留 ``session_message`` 的消息表复制。
        ``up_to_message_count`` 指定只复制前 N 条落库消息对应的模型上下文。
        """
        instance = _load_employee_tenant(self.db, employee_id, self.tenant_id)
        self._require_active(instance)
        checkpointer = await self._ensure_checkpointer()
        graph = compile(instance, checkpointer)
        snap = await graph.aget_state(
            {"configurable": {"thread_id": tenant_thread_id(self.tenant_id, source_session_id)}}
        )
        messages = list(snap.values.get("messages", [])) if snap is not None else []
        if up_to_message_count is not None:
            messages = _truncate_branch_messages(messages, up_to_message_count)
        if not messages:
            return False
        await graph.aupdate_state(
            {"configurable": {"thread_id": tenant_thread_id(self.tenant_id, target_session_id)}},
            {"messages": messages},
            as_node=instance.graph_def.node,
        )
        return True

    async def rewind_thread(
        self, session_id: str, keep_message_count: int,
    ) -> bool:
        """把会话 checkpointer 上下文截断到前 N 条落库 user/assistant 消息（编辑/回退/重新输出）。"""
        rows = self.db.query(
            "SELECT employee_id FROM session WHERE id = ? AND tenant_id = ?",
            (session_id, self.tenant_id),
        )
        if not rows or not rows[0][0]:
            return False
        instance = _load_employee_tenant(self.db, str(rows[0][0]), self.tenant_id)
        checkpointer = await self._ensure_checkpointer()
        graph = compile(instance, checkpointer)
        config = {"configurable": {"thread_id": tenant_thread_id(self.tenant_id, session_id)}}
        snap = await graph.aget_state(config)
        messages = list(snap.values.get("messages", [])) if snap is not None else []
        if not messages:
            return False
        truncated = _truncate_branch_messages(messages, keep_message_count)
        if len(truncated) == len(messages):
            return False
        await graph.aupdate_state(
            config,
            {"messages": ReplaceMessages(truncated)},
            as_node=instance.graph_def.node,
        )
        return True

    # --------------------------------------------------------------- 收口
    def _finalize(
        self,
        instance: EmployeeInstance,
        session_id: str,
        channel: str | None,
        result: Any,
        config: dict,
        skipped_tools: list[str],
        acl_denied_tools: list[str] | None = None,
        plan: dict[str, Any] | None = None,
        on_final_text: Any | None = None,
        project_id: str | None = None,
        change_turn_key: str | None = None,
    ) -> RunResult:
        """执行结果收口：中断识别 / message_out 留痕 / RunResult。"""
        interrupts = self._extract_interrupts(result)
        state_messages: list[dict] = []
        if isinstance(result, dict):
            state_messages = list(result.get("messages", []))

        if not interrupts and project_id and change_turn_key:
            try:
                from cangqing_product.runtime.kernel.projects.changes import ChangeService

                ChangeService(self.db, tenant_id=self.tenant_id).auto_accept_turn_intermediates(
                    project_id, str(change_turn_key),
                )
            except Exception:  # noqa: BLE001 - 自动接受中间产物失败不影响回复
                logger.warning(
                    "自动接受中间产物失败: project=%s turn=%s",
                    project_id, change_turn_key, exc_info=True,
                )

        final_text = None
        if not interrupts:
            final_text = next(
                (m.get("content") for m in reversed(state_messages)
                 if m.get("role") == "assistant"),
                None,
            )
            if final_text is not None:
                # P0/P1 修复：先确保终态助手消息落库，再写 message_out，
                # 避免刷新恢复时前端先看到 message_out 而 assistant 尚不可见。
                if on_final_text is not None:
                    on_final_text(final_text)
                # 发消息留痕（actor = employee:emp_id）
                self.recorder.emit(
                    employee_id=instance.employee_id,
                    event_type=AuditEventType.MESSAGE_OUT.value,
                    actor=f"employee:{instance.employee_id}",
                    session_id=session_id,
                    channel=channel,
                    payload={"text_preview": _preview(final_text)},
                    redactions=["text_full"],
                )

        touch_session(self.db, session_id, tenant_id=self.tenant_id)
        if plan:
            self._record_plan_deviation(instance, session_id, channel, plan)
        events = self.recorder.query_events(session_id=session_id)
        return RunResult(
            employee_id=instance.employee_id,
            session_id=session_id,
            status="interrupted" if interrupts else "completed",
            final_text=final_text,
            interrupts=interrupts,
            event_ids=[str(e["event_id"]) for e in events],
            events=events,
            meta={
                "employee_name": instance.name,
                "checkpointer": checkpointer_backend_name(self.checkpointer)
                if self.checkpointer is not None
                else "memory",
                "skipped_tools": skipped_tools,  # 连接器类工具 M2 装配
                "acl_denied_tools": acl_denied_tools or [],  # §2.4 装配面过滤
                "turns": sum(1 for m in state_messages if m.get("role") == "assistant"),
            },
        )

    @staticmethod
    def _extract_interrupts(result: Any) -> list[dict[str, Any]]:
        """从 ainvoke 结果提取中断信息（langgraph __interrupt__ 条目）。"""
        raw = result.get("__interrupt__", []) if isinstance(result, dict) else []
        out: list[dict[str, Any]] = []
        for item in raw:
            value = getattr(item, "value", None)
            if isinstance(value, dict):
                out.append(value)
            elif value is not None:
                out.append({"value": str(value)})
        return out
