"""Composition adapter: execute Core runs through the Cangqing KernelRunner.

Imported only by the deployment entry point.  ``packages/core`` itself never
imports this module or the legacy application.

The current KernelRunner API returns a final RunResult and interrupt list, so
this adapter emits model_message at completion rather than inventing token
deltas.  Tool-level streaming requires a separate graph streaming bridge.
In-flight cancellation cancels the awaitable runner task; synchronous model
calls that do not release the event loop can still delay cancellation.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from cangqing_core.errors import CoreError
from cangqing_core.executor import ApprovalRequested, ExecutionContext, EventSink

from cangqing_product.runtime.kernel.runner.confirm import (
    classify_confirmation,
    confirmation_prompt,
)
from cangqing_product.runtime.observability.metrics import (
    RunMetrics,
    metrics_mark_visible_delta,
    metrics_mark_visible_message_fallback,
    mono_now_ms,
    reset_current_metrics,
    set_current_metrics,
    trace_meta_enabled,
)
from cangqing_product.runtime.observability.observation_writer import (
    async_observations_enabled,
    submit_observation,
)
from cangqing_product.runtime.services.stream_delta import DeltaMerger

logger = logging.getLogger("cangqing_product.runtime.services.cangqing_executor")


def _requested_max_turns(request: Any) -> int | None:
    """从 Core 请求 ``agent.model_policy.max_turns`` 读取调用方期望的轮次上限。"""
    policy = getattr(getattr(request, "agent", None), "model_policy", None)
    if policy is None:
        return None
    raw = policy.get("max_turns") if isinstance(policy, dict) else getattr(policy, "max_turns", None)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


class CangqingKernelExecutor:
    def __init__(self, runner: Any, message_store: Any = None) -> None:
        self.runner = runner
        self.message_store = message_store

    async def execute(self, context: ExecutionContext, sink: EventSink) -> None:
        metrics = RunMetrics.from_request(context)
        token = set_current_metrics(metrics) if metrics is not None else None
        outcome = "completed"
        # W4/B5-2：Core metadata 透传的 billing_context_id → 进程内计量上下文
        billing_token = None
        billing_context_id = ""
        try:
            from cangqing_product.billing_metering import (
                bind_billing_context, finalize_run_billing, reset_billing_context,
            )

            metadata = getattr(context.request, "metadata", None)
            if isinstance(metadata, dict):
                billing_context_id = str(metadata.get("billing_context_id") or "")
            if billing_context_id:
                billing_token = bind_billing_context(billing_context_id)
            await self._execute(context, sink, metrics)
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except ApprovalRequested:
            outcome = "interrupted"
            raise
        except Exception:
            outcome = "failed"
            raise
        finally:
            if metrics is not None:
                summary = metrics.finalize(outcome=outcome)
                # 非关键观测（run_trace.meta 性能汇总）异步/短窗口批量写入；
                # 关键终态消息/审计仍在主链路同步完成。
                if async_observations_enabled():
                    submit_observation(lambda m=metrics, s=summary: self._merge_metrics_trace(m, s))
                else:
                    self._merge_metrics_trace(metrics, summary)
                if token is not None:
                    reset_current_metrics(token)
            if billing_token is not None:
                try:
                    finalize_run_billing(
                        getattr(self.runner, "db", None), billing_context_id, outcome,
                    )
                except Exception:  # noqa: BLE001 - 结算失败不改写 Run 结果、由 outbox 恢复
                    logger.debug("billing finalize failed", exc_info=True)
                finally:
                    reset_billing_context(billing_token)

    def _merge_metrics_trace(self, metrics: RunMetrics, summary: dict[str, Any]) -> None:
        """把指标汇总合并进 run_trace.meta（单次写入，非逐 delta）。"""
        if not trace_meta_enabled():
            return
        trace_id = str(metrics.anchors.get("trace_id") or "")
        runner = self.runner
        db = getattr(runner, "db", None)
        if not trace_id or db is None:
            return
        try:
            from cangqing_product.runtime.observability.trace import TraceRecorder

            TraceRecorder(
                db, tenant_id=getattr(runner, "tenant_id", None)
            ).merge_meta(trace_id, {"perf": summary})
        except Exception:  # noqa: BLE001 - 观测失败不影响业务
            logger.debug("run_trace 指标写入失败", exc_info=True)

    async def _execute(
        self, context: ExecutionContext, sink: EventSink,
        metrics: RunMetrics | None = None,
    ) -> None:
        request = context.request
        metadata = request.metadata
        requested_max_turns = _requested_max_turns(request)
        employee_id = str(metadata.get("employee_id") or "")
        project_id = str(metadata.get("project_id") or "")
        client_type = str(metadata.get("client_type") or "web").strip().lower() or "web"
        session_id = request.conversation_id or None
        if not employee_id:
            raise CoreError(
                "invalid_request",
                "苍擎运行需要 metadata.employee_id",
                status_code=422,
            )
        user_id = request.actor.id
        actor_name = str(getattr(request.actor, "display_name", None) or user_id)
        workspace_user_meta = {
            "entry": "workspace",
            "sender_id": user_id,
            "sender_name": actor_name,
        }
        await sink.emit(
            "run_started",
            {
                "agent_id": request.agent.id,
                "employee_id": employee_id,
                "project_id": project_id,
                "session_id": session_id,
            },
        )
        if context.cancel_event.is_set():
            raise asyncio.CancelledError

        if context.resume is None and self.message_store is not None and session_id:
            # KernelRunner persists checkpoints/audit, while the web channel
            # owns project transcript messages.  Preserve that channel duty
            # for Core runs as well.
            self.message_store.append_message(
                session_id, "user", request.input.message, meta=workspace_user_meta,
            )
            try:
                from cangqing_product.runtime.kernel.projects.store import (
                    summarize_session_title,
                )

                title = summarize_session_title(request.input.message)
                ensure_title = getattr(self.message_store, "ensure_session_title", None)
                if title and callable(ensure_title):
                    ensure_title(session_id, title)
            except Exception:  # noqa: BLE001 - 标题生成失败不阻断主流程
                pass

        # 外部渠道入口触发的人工确认中断：控制台回复「确认」/「取消」同样续跑，
        # 其他内容提示先确认，避免在挂起线程上直接开新一轮。
        # P0-B：单次预检合并 员工/会话/图/快照/挂起中断，并复用给 run/resume。
        preflight: Any | None = None
        pending: list[dict[str, Any]] = []
        if context.resume is None and session_id:
            preflight_fn = getattr(self.runner, "preflight", None)
            if callable(preflight_fn):
                try:
                    preflight = await preflight_fn(
                        session_id,
                        employee_id=employee_id,
                        require_active=True,
                    )
                    pending = [
                        item for item in (preflight.pending_interrupts or [])
                        if isinstance(item, dict)
                    ]
                except Exception:  # noqa: BLE001 - 预检失败回退旧路径，不阻断对话
                    preflight = None
                    pending = await self._pending_interrupts(session_id)
            else:
                pending = await self._pending_interrupts(session_id)
        decision = classify_confirmation(request.input.message) if pending else None
        # 终态助手消息必须在 message_out 之前落库（刷新恢复时 process watch 以
        # message_out 为权威结束信号；若消息未落库会导致刷新后只看到用户输入）。
        assistant_persisted = {"done": False}
        model_turn = 0
        turn_texts: dict[int, str] = {}
        persisted_intermediate_turns: set[int] = set()

        def _persist_intermediate(turn: int) -> None:
            """中间输出段落库：该轮还会继续调用工具/下一轮模型时保留为独立消息。"""
            if not turn or turn in persisted_intermediate_turns:
                return
            text = turn_texts.get(turn, "")
            if not text.strip():
                return
            if self.message_store is None or not session_id:
                return
            self.message_store.append_message(
                session_id, "assistant", text,
                meta={
                    "entry": "workspace",
                    "intermediate": True,
                    "turn": turn,
                    **({"round_id": context.run_id} if context.run_id else {}),
                },
            )
            persisted_intermediate_turns.add(turn)

        def _persist_final_assistant(text: str) -> None:
            if not text or assistant_persisted["done"]:
                return
            if self.message_store is None or not session_id:
                return
            meta = {
                "entry": "workspace",
                "turn": model_turn or 1,
                **({"round_id": context.run_id} if context.run_id else {}),
            }
            message_id = self.message_store.append_message(
                session_id, "assistant", text, meta=meta,
            )
            assistant_persisted["done"] = True
            assistant_persisted["message_id"] = str(message_id or "")
            assistant_persisted["meta"] = meta
        if pending and decision is None:
            persist_started = mono_now_ms()
            reminder = confirmation_prompt(pending, reminder=True)
            if self.message_store is not None and session_id:
                self.message_store.append_message(
                    session_id, "assistant", reminder, meta={"entry": "workspace"},
                )
            await sink.emit("model_message", {
                "text": reminder,
                "session_id": session_id or "",
                "employee_id": employee_id,
            })
            metrics_mark_visible_message_fallback()
            await sink.emit("run_finished", {
                "status": "completed",
                "usage": {},
                "audit_ids": [],
                "session_id": session_id or "",
                "meta": {},
            })
            if metrics is not None:
                metrics.add_timing("persistence_duration", mono_now_ms() - persist_started)
            return

        # 大附件自动入库（放到线程里，避免解析/切片阻塞事件循环）。
        run_message = request.input.message
        if context.resume is None:
            try:
                raw_attachments = metadata.get("attachments")
                attachments = (
                    [str(item) for item in raw_attachments if item]
                    if isinstance(raw_attachments, list) else None
                )
                runner_db = getattr(self.runner, "db", None)
                if runner_db is not None:
                    from cangqing_product.runtime.kernel.knowledge.ingest import (
                        prepare_message,
                    )

                    run_message, _ingested = await asyncio.to_thread(
                        prepare_message,
                        runner_db,
                        tenant_id=getattr(self.runner, "tenant_id", None),
                        employee_id=employee_id,
                        project_id=project_id,
                        message=request.input.message,
                        attachments=attachments,
                    )
            except Exception:  # noqa: BLE001 - 入库失败不阻断本轮对话
                logger.exception("附件自动入库异常: session=%s", session_id)

        emitted_artifacts: set[str] = set()

        # P0-E：模型 delta 合并（首 chunk 直发 + 窗口聚合 + 边界强制 flush）。
        async def _emit_model_delta(text: str, turn: int) -> None:
            await sink.emit("model_delta", {
                "text": text, "turn": turn, "session_id": session_id or "",
            })

        delta_merger = DeltaMerger(
            _emit_model_delta, on_emit=metrics_mark_visible_delta,
        )

        async def flush_model_delta() -> None:
            try:
                await delta_merger.flush()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 流式 flush 失败不阻断终态落库
                logger.debug("模型 delta flush 失败", exc_info=True)

        async def observe_tool(event: dict[str, Any]) -> None:
            # 工具调用前强制 flush，保证模型正文先于工具事件、turn 归属正确
            await flush_model_delta()
            phase = str(event.get("phase") or "")
            if phase == "started" and model_turn > 0:
                # 模型正文后还跟随工具调用：该段正文属于中间输出，先落库保留。
                _persist_intermediate(model_turn)
            data = {
                "tool": event.get("tool"),
                "args_preview": event.get("args_preview"),
                "session_id": session_id or "",
                "project_id": project_id,
                "turn": model_turn or 1,
                **({"call_id": str(event["call_id"])} if event.get("call_id") else {}),
            }
            if phase == "started":
                await sink.emit("tool_call_started", data)
                return
            if phase != "finished":
                return
            await sink.emit("tool_result", {
                **data,
                "duration_ms": event.get("duration_ms") or 0,
                **({"error": event["error"]} if event.get("error") else {}),
                **(
                    {"result_preview": event["result_preview"]}
                    if event.get("result_preview") else {}
                ),
            })
            await self._emit_file_artifacts(
                event.get("tool"), event.get("result"), project_id,
                session_id, sink, emitted_artifacts,
            )

        async def observe_model(event: dict[str, Any]) -> None:
            nonlocal model_turn
            # AuditedModel 在每次 ainvoke 开始时发送 phase=start，用于区分轮次。
            if event.get("phase") == "start":
                await flush_model_delta()
                if model_turn > 0:
                    # 进入下一轮模型调用前，上一轮正文确定是中间输出，落库保留分段。
                    _persist_intermediate(model_turn)
                model_turn += 1
                return
            text = str(event.get("text") or "")
            if not text:
                return
            if model_turn <= 0:
                model_turn = 1
            turn_texts[model_turn] = turn_texts.get(model_turn, "") + text
            await delta_merger.add(text, model_turn)

        if context.resume is not None:
            decision = str(context.resume.get("decision") or "approved")
            approval_input = context.resume.get("input") or {}
            resume_value = approval_input.get("resume_value")
            if resume_value is None:
                resume_value = "确认" if decision == "approved" else "拒绝"
            confirm_user = str((context.resume or {}).get("actor_id") or user_id)
            cancelled = (
                decision.lower() in {"rejected", "cancel", "cancelled", "denied"}
                or str(resume_value) in {"取消", "cancel", "rejected", "拒绝"}
            )
            self._record_human_confirm(
                employee_id=employee_id,
                session_id=session_id or "",
                user_id=confirm_user,
                answer=str(resume_value),
                approved=not cancelled,
                round_id=context.run_id,
                approval_id=str((context.resume or {}).get("approval_id") or ""),
            )
            operation = self.runner.resume(
                session_id,
                resume_value,
                channel="web",
                user_id=(context.resume or {}).get("actor_id"),
                tool_observer=observe_tool,
                model_observer=observe_model,
                round_id=context.run_id,
                max_turns=requested_max_turns,
            )
        elif pending and decision:
            resume_value = "确认" if decision == "confirm" else "取消"
            self._record_human_confirm(
                employee_id=employee_id,
                session_id=session_id or "",
                user_id=user_id,
                answer=resume_value,
                approved=decision == "confirm",
                round_id=context.run_id,
            )
            resume_kwargs: dict[str, Any] = {
                "channel": "web",
                "user_id": user_id,
                "tool_observer": observe_tool,
                "model_observer": observe_model,
                "round_id": context.run_id,
                "on_final_text": _persist_final_assistant,
                "max_turns": requested_max_turns,
            }
            if preflight is not None:
                resume_kwargs["preflight"] = preflight
            operation = self.runner.resume(
                session_id,
                resume_value,
                **resume_kwargs,
            )
        else:
            message = run_message
            if not message:
                raise CoreError(
                    "invalid_request", "苍擎单员工对话需要 input.message", status_code=422
                )
            run_kwargs: dict[str, Any] = {
                "channel": "web",
                "chat_id": session_id or context.run_id,
                "user_id": user_id,
                "session_id": session_id,
                "project_id": project_id or None,
                "tool_observer": observe_tool,
                "model_observer": observe_model,
                "round_id": context.run_id,
                "on_final_text": _persist_final_assistant,
                "max_turns": requested_max_turns,
            }
            if preflight is not None:
                run_kwargs["preflight"] = preflight
            operation = self.runner.run(
                employee_id,
                message,
                **run_kwargs,
            )
        try:
            result = await self._await_cancellable(operation, context.cancel_event)
        except BaseException:
            # 异常/取消边界：先 flush 已收到的可见正文，避免已生成内容丢失
            await flush_model_delta()
            raise
        await flush_model_delta()
        if context.cancel_event.is_set():
            raise asyncio.CancelledError

        actual_session = str(getattr(result, "session_id", session_id or ""))
        interrupts = list(getattr(result, "interrupts", []) or [])
        if getattr(result, "status", "completed") == "interrupted" or interrupts:
            first = interrupts[0] if interrupts else {}
            # 每次中断必须使用唯一 approval_id：同一 run 内可能出现多次写操作
            # 确认，若复用固定 id（如 `<session>:pending`），Core 会因该 id 已
            # 计入 processed_approvals 而返回 409「approval_id 无效或已处理」。
            approval_id = str(
                first.get("approval_id")
                or first.get("interrupt_id")
                or first.get("tool_call_id")
                or f"{actual_session}:{uuid.uuid4().hex}"
            )
            raise ApprovalRequested(
                approval_id,
                {
                    "session_id": actual_session,
                    "project_id": project_id,
                    "interrupts": interrupts,
                },
            )

        # 消费端（Web/小程序）不做通用 Diff 审查：本轮生成的正式交付文档自动入库为
        # 项目正式文件，并作为 artifact_created 推送给对话，保证对话卡片/小程序/项目文件可见。
        # 控制台（client_type=console）仍保留待审查流程。
        accepted_deliverables: list[dict[str, Any]] = []
        runner_db = getattr(self.runner, "db", None)
        if client_type != "console" and project_id and context.run_id and runner_db is not None:
            try:
                from cangqing_product.runtime.kernel.projects.changes import ChangeService

                accepted_deliverables = await asyncio.to_thread(
                    ChangeService(
                        runner_db, tenant_id=getattr(self.runner, "tenant_id", None),
                    ).auto_accept_turn_deliverables,
                    project_id, context.run_id,
                )
            except Exception:  # noqa: BLE001 - 自动入库失败保留待审查，不影响回复
                logger.warning(
                    "交付文档自动入库失败: project=%s run=%s",
                    project_id, context.run_id, exc_info=True,
                )
        for deliverable in accepted_deliverables:
            path = str(deliverable.get("path") or "")
            if not path or path in emitted_artifacts:
                continue
            try:
                from urllib.parse import quote

                await sink.artifact(
                    file_id=f"{project_id}:{path}",
                    path=path,
                    size=int(deliverable.get("size") or 0),
                    sha256=deliverable.get("sha256") or "",
                    content_type=deliverable.get("content_type") or "",
                    download_url=f"/api/kernel/projects/{project_id}/file?path={quote(path)}",
                )
                emitted_artifacts.add(path)
            except Exception:  # noqa: BLE001 - artifact 注册失败不影响回复
                logger.warning("交付文档 artifact 推送失败: %s", path, exc_info=True)

        artifact_meta = [
            {
                "path": str(item.get("path") or ""),
                "size": int(item.get("size") or 0),
                "sha256": str(item.get("sha256") or ""),
                "content_type": str(item.get("content_type") or ""),
            }
            for item in accepted_deliverables
            if item.get("path")
        ]
        persist_started = mono_now_ms()
        # model_message 前再次强制 flush，保证流式与最终消息顺序一致
        await flush_model_delta()
        final_text = getattr(result, "final_text", None) or ""
        if (
            final_text and not assistant_persisted["done"]
            and self.message_store is not None and actual_session
        ):
            meta = {
                "entry": "workspace",
                "turn": model_turn or 1,
                **({"round_id": context.run_id} if context.run_id else {}),
                **({"artifacts": artifact_meta} if artifact_meta else {}),
            }
            message_id = self.message_store.append_message(
                actual_session, "assistant", final_text, meta=meta,
            )
            assistant_persisted["done"] = True
            assistant_persisted["message_id"] = str(message_id or "")
            assistant_persisted["meta"] = meta
        if artifact_meta and final_text and self.message_store is not None and actual_session:
            message_id = str(assistant_persisted.get("message_id") or "")
            if message_id:
                meta = dict(assistant_persisted.get("meta") or {
                    "entry": "workspace",
                    "turn": model_turn or 1,
                    **({"round_id": context.run_id} if context.run_id else {}),
                })
                meta["artifacts"] = artifact_meta
                try:
                    self.message_store.update_message(
                        actual_session, message_id, final_text, meta=meta,
                    )
                except Exception:  # noqa: BLE001 - 产物元数据落库失败不影响回复
                    logger.warning("交付文档消息元数据更新失败: session=%s", actual_session, exc_info=True)
        if final_text:
            await sink.emit(
                "model_message",
                {
                    "text": final_text,
                    "session_id": actual_session,
                    "employee_id": employee_id,
                },
            )
            metrics_mark_visible_message_fallback()
        event_ids = list(getattr(result, "event_ids", []) or [])
        await sink.emit(
            "run_finished",
            {
                "status": "completed",
                "usage": {},
                "audit_ids": event_ids,
                "session_id": actual_session,
                "meta": getattr(result, "meta", {}) or {},
            },
        )
        if metrics is not None:
            metrics.add_timing("persistence_duration", mono_now_ms() - persist_started)

    async def _pending_interrupts(self, session_id: str) -> list[dict[str, Any]]:
        """回退路径：预检不可用/失败时按旧方式查询挂起中断。"""
        pending_fn = getattr(self.runner, "pending_interrupts", None)
        if pending_fn is None:
            return []
        try:
            value = pending_fn(session_id)
            if hasattr(value, "__await__"):
                value = await value
            return [item for item in (value or []) if isinstance(item, dict)]
        except Exception:  # noqa: BLE001 - 查询失败按无挂起处理
            return []

    def _record_human_confirm(
        self,
        *,
        employee_id: str,
        session_id: str,
        user_id: str | None,
        answer: str,
        approved: bool,
        round_id: str | None,
        approval_id: str = "",
    ) -> None:
        """人工确认落审计：历史回放也能看到确认/取消节点（docs/会话执行链路）。"""
        if not session_id:
            return
        recorder = getattr(self.runner, "recorder", None)
        if recorder is None:
            return
        try:
            recorder.emit(
                employee_id=employee_id,
                event_type="human_confirm",
                actor=f"human:{user_id or 'console-user'}",
                session_id=session_id,
                channel="web",
                payload={
                    "decision": "confirm" if approved else "cancel",
                    "answer": str(answer),
                    **({"approval_id": approval_id} if approval_id else {}),
                    **({"round_id": round_id} if round_id else {}),
                },
            )
        except Exception:  # noqa: BLE001 - 留痕失败不阻断恢复
            logger.warning("human_confirm 留痕失败", exc_info=True)

    async def _emit_file_artifacts(
        self, tool: Any, result: Any, project_id: str, session_id: str | None,
        sink: EventSink, emitted: set[str],
    ) -> None:
        """Register only paths returned by this run's file-producing tools."""
        if not project_id or self.message_store is None or not isinstance(result, dict):
            return
        paths: list[str] = []
        direct = result.get("path")
        if tool in {"project.write_file", "office.write_docx", "office.write_xlsx",
                    "office.write_pptx"} and direct:
            paths.append(str(direct))
        if tool == "skill.exec" and isinstance(result.get("files"), list):
            paths.extend(
                str(item.get("path")) for item in result["files"]
                if isinstance(item, dict) and item.get("path")
            )
        for path in dict.fromkeys(paths):
            if not path or path in emitted:
                continue
            try:
                files = self.message_store.list_files(project_id)
                saved = next((item for item in files if item.get("path") == path), None)
                if saved is None:
                    continue
                from urllib.parse import quote

                download_url = (
                    f"/api/kernel/projects/{project_id}/file?path={quote(path)}"
                )
                await sink.artifact(
                    file_id=f"{project_id}:{path}",
                    path=path,
                    size=int(saved.get("size") or 0),
                    sha256=saved.get("sha256"),
                    content_type=saved.get("content_type"),
                    download_url=download_url,
                )
                emitted.add(path)
            except Exception:  # noqa: BLE001 - artifact registration must not fail the run
                continue

    @staticmethod
    async def _await_cancellable(operation: Any, cancel_event: asyncio.Event) -> Any:
        task = asyncio.ensure_future(operation)
        cancel_waiter = asyncio.create_task(cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                {task, cancel_waiter}, return_when=asyncio.FIRST_COMPLETED
            )
            if cancel_waiter in done and not task.done():
                task.cancel()
            if task.cancelled():
                raise asyncio.CancelledError
            return await task
        finally:
            if not cancel_waiter.done():
                cancel_waiter.cancel()
            # Await cancellation to avoid orphan waiter warnings.
            await asyncio.gather(cancel_waiter, return_exceptions=True)
