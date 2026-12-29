"""runner 层留痕封装（§3.1 红线：每次模型/工具调用自动产生 AuditEvent）。

- :class:`AuditRecorder`：AuditEvent 构造 + 落库（audit_event 表，append-only）；
- :class:`AuditedModel` / :class:`AuditedTool`：装饰器包裹模型与工具，
  **员工图代码不碰留痕**——graph/nodes.py 只调用 ctx.model / ctx.run_tool，
  事件在本层自动产生。

payload 脱敏策略（v1）：
- 模型调用：不存完整消息内容（对话原文在 checkpointer），只存
  provider/回合数/消息条数/工具调用名列表/回复预览（截断 200 字）；
- 工具调用：存工具名 + 参数（截断）+ 结果预览（截断）+ 耗时；
  **参数按工具 schema 脱敏**（任务 4）：敏感字段（内置名单 + schema
  ``secret`` 标记）值替换为 ``***``，路径记入 ``redactions``
  （见 :mod:`cangqing_product.runtime.audit.redact`）；
- ``redactions`` 记录被截断/省略的字段路径（§2.3 字段语义）。
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Awaitable, Callable

from cangqing_product.runtime.audit.event_types import AuditEventType
from cangqing_product.runtime.audit.events import AuditEvent
from cangqing_product.runtime.audit.redact import redact_args
from cangqing_product.runtime.kernel.llm.base import ChatModel, ModelReply, ToolCall, ToolSpec
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

#: payload schema 版本（§2.3：按 event_type 分 schema 版本）
PAYLOAD_SCHEMA_VER = "1"

#: 预览截断长度（脱敏策略 v1：原文不落留痕，留 checkpointer）
_PREVIEW = 200

logger_audit = logging.getLogger("cangqing_product.runtime.kernel.runner.audit")

#: P1：非关键审计事件短窗口批量写入（关键安全/终态事件仍实时写）
AUDIT_BATCH_ENABLED_ENV = "CQ_AUDIT_BATCH_ENABLED"
AUDIT_BATCH_TYPES_ENV = "CQ_AUDIT_BATCH_EVENT_TYPES"
_DEFAULT_BATCH_EVENT_TYPES = frozenset({
    "model_call", "model_thought", "prompt_composition",
})
_INSERT_AUDIT_SQL = (
    "INSERT INTO audit_event (event_id, ts, tenant_id, employee_id, session_id, "
    "channel, actor, event_type, payload_schema_ver, payload, redactions) "
    "VALUES (?,?,?,?,?,?,?,?,?,?,?)"
)


def _audit_batch_enabled() -> bool:
    raw = str(os.environ.get(AUDIT_BATCH_ENABLED_ENV, "1") or "").strip().lower()
    return raw not in ("0", "false", "off", "no")


def _audit_batch_types() -> frozenset[str]:
    raw = os.environ.get(AUDIT_BATCH_TYPES_ENV)
    if raw is None or not str(raw).strip():
        return _DEFAULT_BATCH_EVENT_TYPES
    return frozenset(
        item.strip().lower() for item in str(raw).split(",") if item.strip()
    )


#: 同一数据库的待写缓冲（按 DB URL 共享；读前统一 flush，避免读不到未落库事件）
_PENDING_ROWS_BY_DB: dict[str, list[tuple[str, tuple[Any, ...]]]] = {}
_PENDING_ROWS_LOCK = threading.Lock()


def _db_cache_key(db: Any) -> str:
    url = str(getattr(db, "url", "") or "")
    return url or f"id:{id(db)}"


def _write_pending_rows(db: Any, key: str) -> int:
    with _PENDING_ROWS_LOCK:
        items = _PENDING_ROWS_BY_DB.pop(key, [])
    if not items:
        return 0
    try:
        db.executemany(_INSERT_AUDIT_SQL, [params for _sql, params in items])
    except Exception:  # noqa: BLE001 - 批量失败退化为逐条重试，避免丢事件
        logger_audit.warning("非关键审计批量写入失败，尝试逐条写入", exc_info=True)
        for _sql, params in items:
            try:
                db.execute(_INSERT_AUDIT_SQL, params)
            except Exception:  # noqa: BLE001 - 非关键诊断事件失败只告警
                logger_audit.warning(
                    "非关键审计写入失败（event_type=%s）",
                    params[7] if len(params) > 7 else "", exc_info=True,
                )
    return len(items)


def flush_pending_audit(db: Any) -> int:
    """flush 同一数据库上所有非关键缓冲事件（读取/终态前调用）。"""
    try:
        return _write_pending_rows(db, _db_cache_key(db))
    except Exception:  # noqa: BLE001 - 读前 flush 失败不阻断读取
        logger_audit.warning("读前审计 flush 失败", exc_info=True)
        return 0


def _preview(value: Any, limit: int = _PREVIEW) -> str:
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    s = " ".join(s.split())  # 压平换行
    return s[:limit] + ("…[truncated]" if len(s) > limit else "")


#: 当前执行轮次 id（Core run_id），由 runner.run/resume 按任务上下文设置，
#: 并发安全；所有留痕事件自动注入 payload.round_id，供会话页按轮次精确回放。
_CURRENT_ROUND_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "audit_round_id", default=None
)


def set_audit_round_id(round_id: str | None):
    return _CURRENT_ROUND_ID.set(round_id)


def reset_audit_round_id(token: Any) -> None:
    _CURRENT_ROUND_ID.reset(token)


class AuditRecorder:
    """留痕事件构造与落库（runner 层唯一写 audit_event 的通道）。"""

    def __init__(
        self,
        db: Database,
        tenant_id: str | None = None,
    ) -> None:
        self.db = db
        # Store/API 传入的 Database 已绑定租户；不能再把管理审计默认写死
        # 为 default。显式参数保留给跨租户维护任务和既有调用方。
        self.tenant_id = resolve_tenant_id(tenant_id, db=db)

    def _row_params(self, event: AuditEvent) -> tuple[Any, ...]:
        return (
            str(event.event_id),
            event.ts.isoformat(),
            event.tenant_id,
            event.employee_id,
            event.session_id,
            event.channel,
            event.actor,
            event.event_type,
            event.payload_schema_ver,
            json.dumps(event.payload, ensure_ascii=False),
            json.dumps(event.redactions, ensure_ascii=False),
        )

    def _write_now(self, params: tuple[Any, ...]) -> None:
        self.db.execute(_INSERT_AUDIT_SQL, params)

    def flush(self) -> int:
        """批量写出已缓冲的非关键审计事件（终态/查询前调用）。"""
        return _write_pending_rows(self.db, _db_cache_key(self.db))

    def emit(
        self,
        *,
        employee_id: str,
        event_type: str,
        actor: str,
        session_id: str | None = None,
        channel: str | None = None,
        payload: dict[str, Any] | None = None,
        redactions: list[str] | None = None,
    ) -> AuditEvent:
        """构造 AuditEvent 并 append-only 落库；返回事件（含 id/ts）。

        P1：非关键诊断事件（默认 model_call/model_thought/prompt_composition）
        可短窗口批量写入；关键事件（tool_call/permission_denied/human_confirm/
        message_in/message_out 等）保持同步写入。
        """
        payload = dict(payload or {})
        round_id = _CURRENT_ROUND_ID.get()
        if round_id and "round_id" not in payload:
            payload["round_id"] = round_id
        event = AuditEvent(
            event_id=uuid.uuid4(),
            ts=AuditEvent.now(),
            tenant_id=self.tenant_id,
            employee_id=employee_id,
            session_id=session_id,
            channel=channel,
            actor=actor,
            event_type=event_type,
            payload_schema_ver=PAYLOAD_SCHEMA_VER,
            payload=payload or {},
            redactions=redactions or [],
        )
        params = self._row_params(event)
        batchable = (
            _audit_batch_enabled()
            and str(event_type or "").lower() in _audit_batch_types()
        )
        if batchable:
            with _PENDING_ROWS_LOCK:
                _PENDING_ROWS_BY_DB.setdefault(
                    _db_cache_key(self.db), [],
                ).append((_INSERT_AUDIT_SQL, params))
        else:
            self._write_now(params)
        return event

    def query_events(
        self, session_id: str | None = None, employee_id: str | None = None
    ) -> list[dict[str, Any]]:
        """事件检索（控制台/自测用；只读。含 redactions 字段，任务 4）。"""
        self.flush()
        sql = (
            "SELECT event_id, ts, employee_id, session_id, channel, actor, "
            "event_type, payload, redactions "
        )
        conds, params = ["tenant_id = ?"], [self.tenant_id]
        if session_id is not None:
            conds.append("session_id = ?")
            params.append(session_id)
        if employee_id is not None:
            conds.append("employee_id = ?")
            params.append(employee_id)
        if conds:
            sql += "FROM audit_event WHERE " + " AND ".join(conds) + " ORDER BY ts"
        else:
            sql += "FROM audit_event ORDER BY ts"
        return [
            {
                "event_id": str(r[0]),
                "ts": r[1].isoformat() if hasattr(r[1], "isoformat") else r[1],
                "employee_id": r[2],
                "session_id": r[3],
                "channel": r[4],
                "actor": r[5],
                "event_type": r[6],
                "payload": json_load(r[7], {}),
                "redactions": json_load(r[8], []) if r[8] else [],
            }
            for r in self.db.query(sql, params)
        ]


class _AuditCtx:
    """留痕装饰共用的上下文（employee/session/channel + 模型轮次）。"""

    def __init__(
        self,
        recorder: AuditRecorder,
        employee_id: str,
        session_id: str | None,
        channel: str | None,
    ) -> None:
        self.recorder = recorder
        self.employee_id = employee_id
        self.session_id = session_id
        self.channel = channel
        #: 当前模型轮次（0-based）；模型/思考/工具事件共用同一口径，供前端按轮次归组。
        self.turn: int | None = None

    def begin_model_turn(self) -> int:
        self.turn = 0 if self.turn is None else self.turn + 1
        return self.turn


class AuditedModel:
    """模型装饰器：每次模型调用自动产生 ``model_call`` 事件（§3.1）。"""

    def __init__(
        self, inner: ChatModel, actx: _AuditCtx,
        skill_meta: dict[str, Any] | None = None,
        model_observer: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> None:
        self.inner = inner
        self.actx = actx
        self.skill_meta = skill_meta or {}
        self.model_observer = model_observer

    @property
    def provider(self) -> str:
        return self.inner.provider

    async def ainvoke(
        self, messages: list[dict[str, Any]], tools: list[ToolSpec] | None = None
    ) -> ModelReply:
        from cangqing_product.runtime.observability.metrics import current_metrics

        metrics = current_metrics()
        if metrics is not None:
            metrics.begin_model_call()
        turn = self.actx.begin_model_turn()
        started = time.monotonic()
        error: Exception | None = None
        reply: Any | None = None
        if self.model_observer is not None:
            try:
                observed = self.model_observer({"phase": "start", "turn": turn})
                if inspect.isawaitable(observed):
                    await observed
            except Exception:  # noqa: BLE001
                pass
        try:
            stream = getattr(self.inner, "ainvoke_with_observer", None)
            if callable(stream) and self.model_observer is not None:
                reply = await stream(messages, tools, self.model_observer)
            else:
                reply = await self.inner.ainvoke(messages, tools)
            return reply
        except asyncio.CancelledError:
            # 取消不是模型失败；保留 CancelledError，由 finally 记录 cancelled。
            raise
        except Exception as e:  # 留痕后原样上抛（不留痕静默）
            error = e
            raise
        finally:
            duration_ms = int((time.monotonic() - started) * 1000)
            if metrics is not None:
                metrics.end_model_call(
                    duration_ms,
                    usage=getattr(reply, "usage", None) if reply is not None else None,
                )
            payload: dict[str, Any] = {
                "provider": self.inner.provider,
                "turn": turn,
                "in_messages": len(messages),
                "tools_offered": [t.name for t in (tools or [])],
                "skills_injected": self.skill_meta.get("injected", []),
                "skills_skipped": self.skill_meta.get("skipped", []),
                "skill_token_budget": self.skill_meta.get("token_budget", 0),
                "skill_tokens_used": self.skill_meta.get("used_tokens", 0),
                "skill_mode": self.skill_meta.get("mode", "full"),
                **({"skill_test_run_id": self.skill_meta["test_run_id"]}
                   if self.skill_meta.get("test_run_id") else {}),
                "skill_catalog_listed": self.skill_meta.get("catalog_listed", []),
                "skill_catalog_omitted": self.skill_meta.get("catalog_omitted", []),
                "skill_top_k": self.skill_meta.get("top_k"),
                "prompt_sections": self.skill_meta.get("prompt_sections", []),
                "duration_ms": duration_ms,
            }
            redactions = ["messages[*].content"]  # 原文不落留痕（checkpointer 承载）
            if error is not None:
                payload["error"] = type(error).__name__
                redactions.append("error.detail")
            elif reply is None:
                payload["error"] = "CancelledError"
                payload["cancelled"] = True
            else:
                payload["tool_calls"] = [tc.name for tc in reply.tool_calls]
                payload["reply_preview"] = _preview(reply.text or "")
                payload["reply_model"] = getattr(reply, "model", self.inner.provider)
                usage = getattr(reply, "usage", None)
                if usage:
                    payload["usage"] = usage
                redactions.append("reply_full_text")
                reasoning = getattr(reply, "reasoning", None)
                if reasoning:
                    # 思维链单独成事件：前端按 model_call 的 turn 归组展示；
                    # 只保留 8000 字，且标记 reasoning_full 不落库。
                    self.actx.recorder.emit(
                        employee_id=self.actx.employee_id,
                        event_type=AuditEventType.MODEL_THOUGHT.value,
                        actor=f"employee:{self.actx.employee_id}",
                        session_id=self.actx.session_id,
                        channel=self.actx.channel,
                        payload={
                            "turn": turn,
                            "provider": self.inner.provider,
                            "text": reply.reasoning[:8000],
                            "truncated": len(reply.reasoning) > 8000,
                        },
                        redactions=["reasoning_full"],
                    )
            self.actx.recorder.emit(
                employee_id=self.actx.employee_id,
                event_type=AuditEventType.MODEL_CALL.value,
                actor=f"employee:{self.actx.employee_id}",
                session_id=self.actx.session_id,
                channel=self.actx.channel,
                payload=payload,
                redactions=redactions,
            )
            try:
                # 每轮模型调用结束立即 flush 缓冲的 model_thought / model_call /
                # prompt_composition：Core 与产品服务分进程部署时，产品侧审计查询
                # 无法 flush Core 进程内的缓冲，不即时落库会导致运行中过程链路缺失。
                self.actx.recorder.flush()
            except Exception:  # noqa: BLE001 - flush 失败不阻断模型调用
                logger_audit.warning("模型调用后审计 flush 失败", exc_info=True)
            try:
                from cangqing_product.runtime.observability.trace import (
                    _usage_tokens,
                    record_current_span,
                )

                span_usage = getattr(reply, "usage", None) if reply is not None else None
                t_in, t_out = _usage_tokens(span_usage)
                span_status = (
                    "ok" if error is None and reply is not None
                    else ("cancelled" if error is None else "error")
                )
                record_current_span(
                    self.actx.recorder.db,
                    tenant_id=self.actx.recorder.tenant_id,
                    kind="model",
                    name=str(payload.get("reply_model") or self.inner.provider or "model"),
                    duration_ms=int(payload.get("duration_ms") or 0),
                    status=span_status,
                    tokens_in=t_in,
                    tokens_out=t_out,
                    input_sample=[m.get("content") if isinstance(m, dict) else str(m) for m in messages[-2:]],
                    output_sample=(
                        (reply.text or "") if reply is not None else ""
                    ) + (str(payload.get("tool_calls") or "")),
                    error=payload.get("error", ""),
                    meta={"turn": turn, "provider": self.inner.provider},
                )
            except Exception:  # noqa: BLE001 - 可观测失败不影响模型调用
                pass


class AuditedTool:
    """工具装饰器：每次工具执行自动产生 ``tool_call`` 事件（§3.1/§4）。

    工具本体（含 interrupt 人工确认）原样透传，事件记录执行前后。
    参数脱敏（任务 4）：args 中敏感字段（内置名单 + 工具 schema
    secret 标记）值替换为掩码后进 payload，路径记入 redactions。
    """

    def __init__(
        self,
        name: str,
        inner: Callable[[ToolCall], Awaitable[Any]],
        actx: _AuditCtx,
        spec: ToolSpec | None = None,
        observer: Callable[[dict[str, Any]], Awaitable[None] | None] | None = None,
    ) -> None:
        self.name = name
        self.inner = inner
        self.actx = actx
        self.spec = spec
        self.observer = observer

    async def __call__(self, tool_call: ToolCall) -> Any:
        started = time.monotonic()
        error: Exception | None = None
        result: Any = None
        call_id = str(getattr(tool_call, "id", "") or "")
        masked_args, _redaction_paths = redact_args(tool_call.args, self.spec)
        args_preview = _preview(masked_args)
        if self.observer is not None:
            try:
                observed = self.observer({
                    "phase": "started", "tool": self.name,
                    "call_id": call_id,
                    "args_preview": args_preview,
                })
                if inspect.isawaitable(observed):
                    await observed
            except Exception:  # noqa: BLE001 - event observation must not alter tool execution
                pass
        try:
            result = await self.inner(tool_call)
            return result
        except Exception as e:
            error = e
            raise
        finally:
            masked_args, redaction_paths = redact_args(tool_call.args, self.spec)
            duration_ms = int((time.monotonic() - started) * 1000)
            interrupted = type(error).__name__ in ("GraphInterrupt", "GraphBubbleUp")
            from cangqing_product.runtime.observability.metrics import (
                record_tool_call,
            )

            record_tool_call(failed=error is not None and not interrupted)
            # W4/B5-2 Phase 2a：主链路工具写 TOOL/RESOURCE 计量（D9 第一版 0 价，仅计量）
            try:
                from cangqing_product.billing_metering import record_resource_usage

                record_resource_usage(
                    self.name, duration_ms=duration_ms,
                    failed=error is not None and not interrupted,
                )
            except Exception:  # noqa: BLE001 - 计量失败不影响工具执行/审计
                pass
            payload: dict[str, Any] = {
                "tool": self.name,
                "call_id": call_id,
                "args_preview": _preview(masked_args),
                "duration_ms": duration_ms,
            }
            if self.actx.turn is not None:
                payload["turn"] = self.actx.turn
            redactions = ["args_full", "result_full"] + redaction_paths
            if error is not None and type(error).__name__ != "GraphInterrupt":
                payload["error"] = type(error).__name__
            result_preview = ""
            if error is None and result is not None:
                try:
                    result_preview = _preview(result, 400)
                except Exception:  # noqa: BLE001 - 预览失败不影响留痕
                    result_preview = ""
                if result_preview:
                    payload["result_preview"] = result_preview
            if self.observer is not None and type(error).__name__ not in (
                "GraphInterrupt", "GraphBubbleUp"
            ):
                try:
                    observed = self.observer({
                        "phase": "finished", "tool": self.name,
                        "call_id": call_id,
                        "args_preview": payload["args_preview"],
                        "duration_ms": duration_ms,
                        **({"error": payload["error"]} if payload.get("error") else {}),
                        **({"result": result} if error is None else {}),
                        **({"result_preview": result_preview} if result_preview else {}),
                    })
                    if inspect.isawaitable(observed):
                        await observed
                except Exception:  # noqa: BLE001
                    pass
            self.actx.recorder.emit(
                employee_id=self.actx.employee_id,
                event_type=AuditEventType.TOOL_CALL.value,
                actor=f"employee:{self.actx.employee_id}",
                session_id=self.actx.session_id,
                channel=self.actx.channel,
                payload=payload,
                redactions=redactions,
            )
            try:
                from cangqing_product.runtime.observability.trace import (
                    record_current_span,
                )

                record_current_span(
                    self.actx.recorder.db,
                    tenant_id=self.actx.recorder.tenant_id,
                    kind="tool",
                    name=self.name,
                    duration_ms=duration_ms,
                    status="interrupted" if interrupted else ("error" if error is not None else "ok"),
                    input_sample=masked_args,
                    output_sample=result if error is None else "",
                    error=(
                        "" if interrupted or error is None
                        else f"{type(error).__name__}: {error}"[:300]
                    ),
                    meta={"call_id": call_id, "tool": self.name},
                )
            except Exception:  # noqa: BLE001 - 可观测失败不影响工具结果
                pass


def make_audit_ctx(
    recorder: AuditRecorder,
    employee_id: str,
    session_id: str | None,
    channel: str | None,
) -> _AuditCtx:
    """runner 内部装配用（构造 AuditedModel/AuditedTool 的共享上下文）。"""
    return _AuditCtx(recorder, employee_id, session_id, channel)
