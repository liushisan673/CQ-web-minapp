"""Deployable Core service composed with the real Cangqing kernel.

Run from the ``cangqing/`` directory after installing both ``cangqing`` and
``cangqing-core``::

    set AICORE_JWT_SECRET=...
    set CQ_TENANT_KEY=default
    python -m services.core_server  # uses uvicorn --factory

``packages/core`` remains independent of cangqing_product.runtime.  This module lives in the
legacy composition root and supplies the executor and tenant data source.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from cangqing_core.app import create_app
from cangqing_core.errors import CoreError
from cangqing_core.executor import ExecutionContext

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.kernel.team import TeamRunNotFound
from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_product.runtime.storage.tenant import SharedTenantDataSource, normalize_tenant_id, tenant_scope

logger = logging.getLogger("cangqing_product.runtime.services.core_server")


def product_tenant_key(global_tenant_id: str) -> str:
    """Resolve a Core tenant UUID to the legacy Cangqing tenant key.

    Only the documented default UUID maps implicitly.  Other tenants must be
    explicitly enabled through ``CQ_CORE_TENANT_MAP`` as comma-separated
    ``uuid=legacy_key`` pairs.  This prevents an unprovisioned tenant from
    silently reading/writing the default tenant's database.
    """
    from cangqing_product.identity import DEFAULT_GLOBAL_TENANT

    value = str(global_tenant_id).strip().lower()
    if value == DEFAULT_GLOBAL_TENANT:
        return normalize_tenant_id(os.environ.get("CQ_TENANT_KEY", "default"))
    mappings = os.environ.get("CQ_CORE_TENANT_MAP", "")
    for item in mappings.split(","):
        if "=" not in item:
            continue
        global_id, legacy_key = item.split("=", 1)
        if global_id.strip().lower() == value:
            return normalize_tenant_id(legacy_key.strip())
    raise KeyError(value)


class TenantKernelExecutor:
    """Select an isolated runner/store for each authenticated Core tenant."""

    def __init__(self, database_url: str | None = None, model: Any = None) -> None:
        self.model = model
        self.data_source = SharedTenantDataSource(database_url)
        self.database_url = self.data_source.url
        self._runners: dict[str, KernelRunner] = {}
        self._projects: dict[str, ProjectStore] = {}
        self._initialized_tenants: set[str] = set()

    def _runner(self, tenant_id: str) -> tuple[str, KernelRunner, ProjectStore]:
        try:
            tenant_key = product_tenant_key(tenant_id)
        except KeyError as exc:
            raise CoreError(
                "tenant_not_provisioned",
                "Core 租户尚未映射到苍擎数据源",
                status_code=403,
            ) from exc
        with tenant_scope(tenant_key):
            runner = self._runners.get(tenant_key)
            projects = self._projects.get(tenant_key)
            if runner is None or projects is None:
                db = getattr(runner, "db", None) if runner is not None else None
                if db is None:
                    db = self.data_source.for_tenant(tenant_key)
                if tenant_key not in self._initialized_tenants:
                    db.init()
                    self._initialized_tenants.add(tenant_key)
                if runner is None:
                    from cangqing_product.runtime.kernel.runner.steering import SteerHub

                    runner = KernelRunner(
                        db, model=self.model, tenant_id=tenant_key,
                        steer_hub=SteerHub(),
                    )
                    self._runners[tenant_key] = runner
                # ProjectStore resolves its physical root from the same tenant.
                projects = ProjectStore(db, tenant_id=tenant_key)
                self._projects[tenant_key] = projects
        return tenant_key, runner, projects

    def _team_orchestrator(self, context: ExecutionContext):
        from cangqing_product.runtime.kernel.team import TeamOrchestrator

        tenant_key, runner, projects = self._runner(context.request.tenant_id)
        return (
            tenant_key,
            projects,
            TeamOrchestrator(runner.db, runner=runner, tenant_id=tenant_key),
        )

    async def execute_team(self, context: ExecutionContext, sink: Any) -> None:
        from cangqing_core.executor import ApprovalRequested

        from cangqing_product.runs import team_config_from_request

        config = team_config_from_request(context.request)
        tenant_key, projects, orchestrator = self._team_orchestrator(context)
        metadata = context.request.metadata
        project_id = str(metadata.get("project_id") or "")
        session_id = context.request.conversation_id or ""
        with tenant_scope(tenant_key):
            await sink.emit("run_started", {
                "agent_id": context.request.agent.id, "mode": "team",
            })
            run = await orchestrator.run(
                project_id=project_id,
                user_text=str(context.request.input.message or ""),
                supervisor_id=str(config["supervisor_id"]),
                specialist_ids=list(config["specialist_ids"]),
                user_id=context.request.actor.id,
                budget_tokens=int(config.get("budget_tokens") or 100000),
                max_parallel=int(config.get("max_parallel") or 2),
                task_specs=config.get("task_specs"),
                session_id=session_id or None,
                record_user=bool(config.get("record_user", True)),
                run_id=context.run_id,
                cancel_event=context.cancel_event,
            )
            if run["status"] == "waiting_confirmation":
                waiting = next(
                    task for task in run["tasks"]
                    if task["status"] == "waiting_confirmation"
                )
                approval_id = f"team-task:{waiting['id']}"
                context.services["team_approval_id"] = approval_id
                await sink.emit("approval_required", {
                    "approval_id": approval_id,
                    "task_id": waiting["id"],
                    "title": waiting["title"],
                    "interrupt": waiting.get("interrupt") or {},
                    "run": run,
                })
                raise ApprovalRequested(approval_id, {"task_id": waiting["id"]})
            await sink.emit("tool_result", {
                "tool_call_id": f"team:{context.run_id}",
                "tool": "team.orchestration", "team_run": run,
            })
            status = {
                "completed": "completed",
                "partial": "completed",
                "failed": "failed",
                "cancelled": "cancelled",
            }.get(str(run["status"]), "failed")
            if status == "completed":
                text = str(run.get("result") or "")
                if text:
                    await sink.emit("model_message", {"text": text})
                await sink.emit("run_finished", {
                    "status": status,
                    "summary_status": run["status"],
                    "usage": {"total_tokens": int(run.get("used_tokens") or 0)},
                    "audit_ids": orchestrator.audit_ids(context.run_id),
                })
            elif status == "cancelled":
                await sink.emit("run_finished", {
                    "status": "cancelled",
                    "audit_ids": orchestrator.audit_ids(context.run_id),
                })
            else:
                raise RuntimeError(f"团队任务{run['status']}: {run.get('result') or ''}")

    async def resume_team(self, context: ExecutionContext, sink: Any) -> None:
        from cangqing_product.runs import team_config_from_request

        config = team_config_from_request(context.request)
        tenant_key, projects, orchestrator = self._team_orchestrator(context)
        project_id = str(context.request.metadata.get("project_id") or "")
        resume = context.resume or {}
        approval_id = str(resume.get("approval_id") or "")
        if not approval_id.startswith("team-task:"):
            raise CoreError("invalid_approval", "无效的团队确认 ID", status_code=409)
        task_id = approval_id.split(":", 1)[1]
        decision = str(resume.get("decision") or "approved")
        input_data = resume.get("input") if isinstance(resume.get("input"), dict) else {}
        answer = str(input_data.get("answer") or ("确认继续" if decision == "approved" else "拒绝"))
        with tenant_scope(tenant_key):
            run = await orchestrator.resume_task(
                project_id, context.run_id, task_id, answer, context.request.actor.id,
            )
            if run["status"] == "waiting_confirmation":
                waiting = next(
                    task for task in run["tasks"]
                    if task["status"] == "waiting_confirmation"
                )
                next_approval = f"team-task:{waiting['id']}"
                context.services["team_approval_id"] = next_approval
                from cangqing_core.executor import ApprovalRequested

                raise ApprovalRequested(next_approval, {
                    "task_id": waiting["id"], "title": waiting["title"],
                    "interrupt": waiting.get("interrupt") or {}, "run": run,
                })
            await sink.emit("tool_result", {
                "tool_call_id": f"team:{context.run_id}",
                "tool": "team.orchestration", "team_run": run,
            })
            if run["status"] in {"completed", "partial"}:
                text = str(run.get("result") or "")
                if text:
                    await sink.emit("model_message", {"text": text})
                await sink.emit("run_finished", {
                    "status": "completed", "summary_status": run["status"],
                    "usage": {"total_tokens": int(run.get("used_tokens") or 0)},
                    "audit_ids": orchestrator.audit_ids(context.run_id),
                })
            elif run["status"] == "cancelled":
                await sink.emit("run_finished", {
                    "status": "cancelled",
                    "audit_ids": orchestrator.audit_ids(context.run_id),
                })
            else:
                raise RuntimeError(f"团队任务{run['status']}: {run.get('result') or ''}")

    async def cancel_team(self, context: ExecutionContext) -> dict[str, Any] | None:
        tenant_key, projects, orchestrator = self._team_orchestrator(context)
        project_id = str(context.request.metadata.get("project_id") or "")
        with tenant_scope(tenant_key):
            try:
                run = orchestrator.cancel(project_id, context.run_id)
            except TeamRunNotFound:
                # Planner 尚未落库；execute_team 会观察 Core cancel_event，
                # 在创建 team_run 后立即取消，避免丢失取消请求。
                return {"team_run": None, "pending_planner": True}
        return {"team_run": run}

    async def execute(self, context: ExecutionContext, sink: Any) -> None:
        from cangqing_product.runtime.kernel.llm.reasoning import (
            reset_reasoning_effort,
            set_reasoning_effort,
        )

        reasoning_token = set_reasoning_effort(
            context.request.metadata.get("reasoning_effort")
        )
        try:
            if context.request.metadata.get("mode") == "team":
                if context.resume:
                    await self.resume_team(context, sink)
                else:
                    await self.execute_team(context, sink)
                return
            tenant_key, runner, projects = self._runner(context.request.tenant_id)
            executor = CangqingKernelExecutor(runner, message_store=projects)
            # Keep tenant context active across await: tools may construct their
            # own Database handles without explicitly threading the tenant.
            with tenant_scope(tenant_key):
                await executor.execute(context, sink)
        finally:
            reset_reasoning_effort(reasoning_token)

    async def cancel(self, context: ExecutionContext) -> dict[str, Any] | None:
        if context.request.metadata.get("mode") == "team":
            return await self.cancel_team(context)
        return None

    async def steer(self, context: Any, message: str) -> dict[str, Any]:
        tenant_key, runner, projects = self._runner(context.request.tenant_id)
        session_id = context.request.conversation_id
        project_id = str(context.request.metadata.get("project_id") or "")
        if not session_id or not project_id:
            raise CoreError(
                "invalid_request", "steer 需要 conversation_id 和 project_id",
                status_code=422,
            )
        with tenant_scope(tenant_key):
            rows = runner.db.query(
                "SELECT project_id FROM session WHERE id=? AND tenant_id=?",
                (session_id, tenant_key),
            )
            if not rows or str(rows[0][0] or "") != project_id:
                raise CoreError("not_found", "项目会话不存在", status_code=404)
            hub = runner.steer_hub
            if hub is None or not hub.is_running(session_id):
                return {"status": "idle", "queued": 0}
            try:
                projects.append_message(session_id, "user", message)
                runner.recorder.emit(
                    employee_id=str(context.request.metadata.get("employee_id") or ""),
                    event_type="message_in",
                    actor=f"human:{context.request.actor.id}",
                    session_id=session_id,
                    channel="web",
                    payload={
                        "text_preview": message[:200], "steer": True,
                        "user_id": context.request.actor.id,
                    },
                    redactions=["text_full"],
                )
            except Exception:  # noqa: BLE001 - 留痕失败不阻断入队
                pass
            queued = hub.enqueue(session_id, message)
            return {"status": "queued", "queued": queued}

    async def aclose(self) -> None:
        for runner in self._runners.values():
            await runner.aclose()
        self._runners.clear()
        self._projects.clear()
        self._initialized_tenants.clear()


def create_service_app(
    *, kernel_model: Any = None, kernel_executor: TenantKernelExecutor | None = None
) -> FastAPI:
    secret = os.environ.get("AICORE_JWT_SECRET", "")
    if not secret:
        raise RuntimeError("AICORE_JWT_SECRET is required for Cangqing Core")
    executor = kernel_executor or TenantKernelExecutor(
        os.environ.get("CQ_DB_URL"), kernel_model
    )
    heartbeat = float(os.environ.get("AICORE_HEARTBEAT_SECONDS", "15"))
    persistence = None
    if os.environ.get("AICORE_RUN_STORE", "durable").strip().lower() != "memory":
        from cangqing_core.persistence import RunPersistence
        from cangqing_product.runtime.storage.db import default_db_url

        persistence = RunPersistence(os.environ.get("CQ_DB_URL") or default_db_url())
    core_app = create_app(
        auth_secret=secret,
        issuer=os.environ.get("AICORE_JWT_ISSUER", "cangqing-product"),
        executor=executor,
        heartbeat_seconds=heartbeat,
        persistence=persistence,
    )

    original_lifespan = core_app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from cangqing_product.runtime.connectors.manager import (
            get_connector_runtime_manager,
            prewarm_configured_connectors,
            shutdown_connector_runtime_manager,
        )

        manager = get_connector_runtime_manager()
        prewarm_task: asyncio.Task | None = None

        async def _run_prewarm() -> None:
            try:
                from cangqing_product.runtime.kernel.llm.embeddings import (
                    prewarm_embedding,
                )

                await asyncio.to_thread(prewarm_embedding, None)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - ONNX 预热失败不影响检索降级
                logger.warning("ONNX 嵌入后台预热失败", exc_info=True)
            try:
                url = getattr(executor, "database_url", None) or os.environ.get("CQ_DB_URL")
                result = await prewarm_configured_connectors(url, manager=manager)
                logger.info("连接器后台预热完成: %s", result)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 预热失败不阻断服务启动
                logger.warning("连接器后台预热失败", exc_info=True)

        async with original_lifespan(app):
            try:
                with contextlib.suppress(Exception):
                    await manager.start_maintenance()
                prewarm_task = asyncio.create_task(_run_prewarm())
            except Exception:  # noqa: BLE001
                logger.warning("连接器运行时启动初始化失败", exc_info=True)
            try:
                yield
            finally:
                if prewarm_task is not None and not prewarm_task.done():
                    prewarm_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await prewarm_task
                try:
                    await shutdown_connector_runtime_manager()
                except Exception:  # noqa: BLE001 - 关闭阶段不阻断其他清理
                    logger.warning("连接器运行时关闭失败", exc_info=True)
                try:
                    from cangqing_product.runtime.kernel.llm.openai_compatible import (
                        close_model_http_clients,
                    )

                    await close_model_http_clients()
                except Exception:  # noqa: BLE001
                    logger.warning("模型 HTTP 客户端关闭失败", exc_info=True)
                try:
                    from cangqing_product.runtime.observability.observation_writer import (
                        drain_observations,
                    )

                    await drain_observations()
                except Exception:  # noqa: BLE001
                    logger.warning("非关键观测收尾 flush 失败", exc_info=True)
                await executor.aclose()

    core_app.router.lifespan_context = lifespan
    return core_app


def selector_loop_factory():
    """Uvicorn custom loop factory.

    uvicorn 0.55 在 Windows 的 ``loop="asyncio"`` 会显式返回
    ``ProactorEventLoop``，而 psycopg 的 async 连接不支持 Proactor。
    自定义 loop 字符串会被 uvicorn 直接当作 factory 调用，因此这里必须
    返回事件循环实例，而不是类。
    """
    import asyncio

    return asyncio.SelectorEventLoop()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "cangqing_product.runtime.services.core_server:create_service_app",
        factory=True,
        host=os.environ.get("AICORE_HOST", "127.0.0.1"),
        port=int(os.environ.get("AICORE_PORT", "8100")),
        reload=False,
        loop="cangqing_product.runtime.services.core_server:selector_loop_factory",
    )


if __name__ == "__main__":
    main()
