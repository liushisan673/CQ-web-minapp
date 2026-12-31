"""Stateless Cangqing web BFF for Core runs.

The BFF deliberately has no database and no user/project store.  Existing
Cangqing kernel APIs remain the source of project membership and session
ownership.  The service must only be reachable through the console gateway;
``CQ_TRUST_GATEWAY_HEADERS=1`` is therefore explicit and should be enabled only
on a private loopback/internal network.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from cangqing_product.admin import create_admin_router
from cangqing_product.channels import create_channels_router
from cangqing_product.consumer import create_consumer_router
from cangqing_product.core_client import CoreAPIError, CoreClient
from cangqing_product.governance import create_governance_router
from cangqing_product.identity import CoreTokenIssuer, create_auth_router, gateway_actor
from cangqing_product.knowledge import create_knowledge_router
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import create_ops_router
from cangqing_product.ops_agents import create_ops_agents_router
from cangqing_product.ops_center import create_ops_center_router
from cangqing_product.ops_assets import create_ops_assets_router
from cangqing_product.ops_images import create_ops_images_router
from cangqing_product.ops_exams import create_ops_exams_router
from cangqing_product.ops_graph import create_ops_graph_router
from cangqing_product.ops_hub import create_ops_hub_router
from cangqing_product.ops_quality import create_ops_quality_router
from cangqing_product.ops_standards import create_ops_standards_router
from cangqing_product.ops_knowledge import create_ops_knowledge_router
from cangqing_product.ops_models import create_ops_models_router
from cangqing_product.auto_routing import create_auto_routing_router
from cangqing_product.ops_mcp import create_mcp_consumer_router, create_ops_mcp_router
from cangqing_product.ops_files import create_ops_files_router
from cangqing_product.wechat_channel import create_wechat_channel_router
from cangqing_product.packs import create_packs_router
from cangqing_product.projects import create_projects_router
from cangqing_product.runs import ChatRunRequest, core_event_to_web
from cangqing_product.scheduler import create_scheduler_router
from cangqing_product.sessions import create_sessions_router
from cangqing_product.skills import create_skills_router
from cangqing_product.workspace import create_workspace_router
from cangqing_product.runtime.observability.metrics import (
    log_enabled,
    metrics_enabled,
    wall_now_ms,
)

logger = logging.getLogger("cangqing_product.bff")


class RunCreateIn(BaseModel):
    # 外部渠道会话可未绑定项目（P3a），由 session 鉴权返回其 project_id。
    project_id: str = Field(default="", max_length=128)
    session_id: str = Field(min_length=1, max_length=128)
    # 消费端不再选择智能体：缺省时由后端按项目默认员工/内置助手解析。
    employee_id: str = Field(default="", max_length=128)
    message: str = Field(min_length=1)
    display_name: str | None = None
    mentions: list[str] = Field(default_factory=list)
    attachments: list[str] = Field(default_factory=list)
    reasoning_effort: Literal["auto", "off", "none", "minimal", "low", "medium", "high", "max"] | None = None
    team: dict[str, Any] | None = None


class ResumeIn(BaseModel):
    approval_id: str = Field(min_length=1)
    decision: str
    input: dict[str, Any] | None = None


class CancelIn(BaseModel):
    reason: str | None = None


def create_app(
    *,
    core_base_url: str | None = None,
    kernel_base_url: str | None = None,
    channel_base_url: str | None = None,
    gateway_base_url: str | None = None,
    jwt_secret: str | None = None,
    core_transport: httpx.AsyncBaseTransport | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
    channel_transport: httpx.AsyncBaseTransport | None = None,
    gateway_transport: httpx.AsyncBaseTransport | None = None,
    tenant_key: str | None = None,
) -> FastAPI:
    app = FastAPI(title="Cangqing product BFF", version="0.1.0")

    @app.exception_handler(O5Error)
    async def _o5_error_handler(_request: Request, exc: O5Error) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
            status_code=int(exc.status or 400),
        )
    core_url = core_base_url or os.environ.get("AICORE_URL", "http://127.0.0.1:8100")
    kernel_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    secret = jwt_secret or os.environ.get("AICORE_JWT_SECRET", "")
    issuer = CoreTokenIssuer(secret) if secret else None
    default_tenant = tenant_key or os.environ.get("CQ_TENANT_KEY", "default")

    # W9：默认走进程内运行时（kernel/channel/gateway 认证），不再依赖 8001/8002
    # 的 HTTP 多一跳。设置 CQ_RUNTIME_INPROCESS=0 可回退到旧的多进程门面。
    inprocess = os.environ.get("CQ_RUNTIME_INPROCESS", "").strip().lower() in (
        "1", "true", "yes", "on",
    )
    runtime_apps: list[FastAPI] = []
    if inprocess:
        from cangqing_product.runtime.services.app import build_component_app

        if kernel_transport is None:
            kernel_app = build_component_app("kernel")
            kernel_transport = httpx.ASGITransport(app=kernel_app)
            runtime_apps.append(kernel_app)
        if channel_transport is None:
            channel_app = build_component_app("channel")
            channel_transport = httpx.ASGITransport(app=channel_app)
            runtime_apps.append(channel_app)
        if gateway_transport is None:
            gateway_app = build_component_app("gateway")
            gateway_transport = httpx.ASGITransport(app=gateway_app)
            runtime_apps.append(gateway_app)

    if runtime_apps:
        runtime_lifespans: list[Any] = []

        @app.on_event("startup")
        async def _start_runtime_apps() -> None:
            # 子应用的生命周期（channel 运行时、gateway 认证校验）随产品服务启停。
            for sub_app in runtime_apps:
                ctx = sub_app.router.lifespan_context(sub_app)
                await ctx.__aenter__()
                runtime_lifespans.append(ctx)

        @app.on_event("shutdown")
        async def _stop_runtime_apps() -> None:
            for ctx in reversed(runtime_lifespans):
                await ctx.__aexit__(None, None, None)
            runtime_lifespans.clear()

    def core_for(actor: str, role: str, tenant: str) -> CoreClient:
        if issuer is None:
            raise HTTPException(status_code=503, detail="Core 服务鉴权尚未配置")
        token = issuer.issue(
            product_tenant_key=tenant,
            actor_id=actor,
            actor_type="user",
            scopes=("core.run", "core.resume", "core.cancel", "core.read"),
        )
        return CoreClient(core_url, token=token, transport=core_transport)

    # P1：Run 归属会话短缓存（/events 等复用创建/首查结果；仍有 authorize_session 鉴权）
    _run_sessions: dict[str, tuple[float, str]] = {}

    def _run_cache_ttl() -> float:
        raw = str(os.environ.get("CQ_RUN_SESSION_CACHE_TTL_SECONDS", "60") or "").strip()
        try:
            return max(0.0, float(raw))
        except ValueError:
            return 60.0

    def _remember_run_session(run_id: str, conversation_id: str) -> None:
        key = str(run_id or "").strip()
        value = str(conversation_id or "").strip()
        if not key or not value:
            return
        ttl = _run_cache_ttl()
        if ttl <= 0:
            return
        _run_sessions[key] = (time.monotonic(), value)
        if len(_run_sessions) > 2048:
            now = time.monotonic()
            for item_key in [k for k, (ts, _v) in _run_sessions.items() if now - ts > ttl]:
                _run_sessions.pop(item_key, None)

    def _cached_run_session(run_id: str) -> str:
        item = _run_sessions.get(str(run_id or ""))
        if item is None:
            return ""
        ts, value = item
        if time.monotonic() - ts > _run_cache_ttl():
            _run_sessions.pop(str(run_id), None)
            return ""
        return value

    async def resolve_run_employee(
        employee_id: str,
        project_id: str,
        *,
        actor: str,
        role: str,
        tenant: str,
    ) -> str:
        """解析本轮执行者：显式值优先，其次项目默认员工，最后内置通用助手。"""
        explicit = str(employee_id or "").strip()
        if explicit:
            return explicit
        if project_id:
            detail = await kernel_request(
                "GET", f"/projects/{project_id}", actor=actor, role=role, tenant=tenant,
            )
            if detail.is_success:
                try:
                    payload = detail.json() or {}
                    project = payload.get("project") or {}
                    value = str(project.get("employee_id") or "").strip()
                    if value:
                        return value
                except Exception:  # noqa: BLE001 - 解析失败走兜底
                    pass
        return os.environ.get("CQ_DEFAULT_EMPLOYEE_ID", "general-assistant")

    async def kernel_request(
        method: str,
        path: str,
        *,
        actor: str,
        role: str,
        tenant: str,
    ) -> httpx.Response:
        async with httpx.AsyncClient(
            base_url=kernel_url.rstrip("/"),
            transport=kernel_transport,
            timeout=20.0,
            trust_env=False,
        ) as client:
            response = await client.request(
                method, path, headers={
                    "x-cq-user": actor, "x-cq-role": role, "x-cq-tenant-id": tenant,
                }
            )
        return response

    async def authorize_session(
        session_id: str,
        *,
        actor: str,
        role: str,
        tenant: str,
        project_id: str | None = None,
        write: bool = False,
        allow_archived: bool = False,
        perf: dict[str, Any] | None = None,
    ) -> str:
        # P1：轻量会话元数据/权限接口（不返回消息列表）；旧 kernel 无 /meta
        # 时回退到原 /messages 鉴权路径，保持兼容。
        session_started = time.perf_counter()
        response = await kernel_request(
            "GET", f"/sessions/{session_id}/meta", actor=actor, role=role,
            tenant=tenant,
        )
        if response.status_code == 404:
            response = await kernel_request(
                "GET", f"/sessions/{session_id}/messages", actor=actor, role=role,
                tenant=tenant,
            )
        if perf is not None:
            perf["session_load_duration_ms"] = perf.get(
                "session_load_duration_ms", 0.0
            ) + (time.perf_counter() - session_started) * 1000.0
        if response.status_code == 404:
            raise HTTPException(status_code=404, detail="会话不存在")
        if response.status_code in {401, 403}:
            raise HTTPException(status_code=403, detail="无权访问该项目会话")
        if not response.is_success:
            raise HTTPException(status_code=502, detail="项目权限校验暂不可用")
        payload = response.json()
        owner = str(payload.get("project_id") or "")
        channel = str(payload.get("channel") or "")
        if owner and channel not in ("", "web"):
            # 外部渠道会话绑定工作区后与苍擎会话共用工作区：统一按项目成员权限校验。
            if channel in ("subagent", "team"):
                raise HTTPException(status_code=404, detail="会话不存在")
            if project_id is not None and project_id and owner != project_id:
                raise HTTPException(status_code=404, detail="会话不属于该项目")
            owner = str(owner)
        elif not owner and channel not in ("", "web"):
            # 未绑定工作区的历史外部会话仅按渠道账号可见性执行（无工作区）。
            return ""
        if not owner or (project_id is not None and project_id and owner != project_id):
            raise HTTPException(status_code=404, detail="会话不属于该项目")
        if write:
            project_started = time.perf_counter()
            detail = await kernel_request(
                "GET", f"/projects/{owner}", actor=actor, role=role, tenant=tenant
            )
            if perf is not None:
                perf["session_load_duration_ms"] = perf.get(
                    "session_load_duration_ms", 0.0
                ) + (time.perf_counter() - project_started) * 1000.0
            if detail.status_code in {401, 403, 404}:
                raise HTTPException(status_code=403, detail="无权在该项目中运行")
            if not detail.is_success:
                raise HTTPException(status_code=502, detail="项目角色校验暂不可用")
            payload = detail.json()
            project = payload.get("project") or {}
            if project.get("status") == "archived" and not allow_archived:
                raise HTTPException(status_code=409, detail="项目已归档，请先恢复后再执行")
            project_role = str(payload.get("role") or "viewer")
            if project_role not in {"owner", "member"}:
                raise HTTPException(status_code=403, detail="只读成员不能发起或控制运行")
        return owner

    async def run_conversation(
        run_id: str, *, actor: str, role: str, tenant: str, write: bool = False,
        allow_archived: bool = False, perf: dict[str, Any] | None = None,
    ) -> str:
        conversation = _cached_run_session(run_id)
        if not conversation:
            async with core_for(actor, role, tenant) as core:
                started = time.perf_counter()
                try:
                    run = await core.get_run(run_id)
                except CoreAPIError as exc:
                    raise HTTPException(
                        status_code=exc.status_code, detail=exc.message
                    ) from exc
                if perf is not None:
                    perf["session_load_duration_ms"] = perf.get(
                        "session_load_duration_ms", 0.0
                    ) + (time.perf_counter() - started) * 1000.0
            conversation = str(run.get("conversation_id") or "")
            _remember_run_session(run_id, conversation)
        if not conversation:
            raise HTTPException(status_code=409, detail="该运行未绑定项目会话")
        auth_started = time.perf_counter()
        await authorize_session(
            conversation, actor=actor, role=role, tenant=tenant, write=write,
            allow_archived=allow_archived, perf=perf,
        )
        if perf is not None:
            perf["auth_duration_ms"] = perf.get("auth_duration_ms", 0.0) + (
                time.perf_counter() - auth_started
            ) * 1000.0
        return conversation

    # W1：身份与项目/团队读取入口（门面先行，响应结构与 legacy 一致）
    app.include_router(
        create_auth_router(
            gateway_base_url=gateway_base_url,
            gateway_transport=gateway_transport,
        )
    )
    app.include_router(
        create_projects_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    # W6：项目写、项目文件、团队运行、license 与用量（含旧控制台路径别名）
    app.include_router(
        create_workspace_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    # W2：会话 CRUD + 聊天主链路（含旧控制台路径别名）
    app.include_router(
        create_sessions_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
            channel_base_url=channel_base_url,
            channel_transport=channel_transport,
        )
    )
    # W3：技能与知识（含旧控制台路径别名、技能执行走 legacy 沙箱）
    app.include_router(
        create_skills_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    app.include_router(
        create_knowledge_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    # G4：治理中心（观测/审核队列/评测/外部技能源）
    app.include_router(
        create_governance_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    # W4：模型、能力目录与员工包（含旧控制台路径别名）
    app.include_router(
        create_packs_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    # W5：用户/审计、渠道/连接器、调度（含旧控制台路径别名）
    # 消费端个人资料（年级绑定；见 migration 069）
    app.include_router(create_consumer_router())
    # 消费端手机号/微信登录（migration 071）
    from cangqing_product.consumer_auth import create_consumer_auth_router

    app.include_router(create_consumer_auth_router())
    # 消费端隐私协议与设备管理（B9-1 · migration 075；含运营端协议版本管理接口）
    from cangqing_product.consumer_privacy import create_consumer_privacy_router  # pyright: ignore[reportImplicitRelativeImport]

    app.include_router(create_consumer_privacy_router())
    # W3/B4 通知公告统一服务 + B3-2 端配置/内部智能体治理 + B7-2 任务治理（migration 076）
    from cangqing_product.notifications import create_notification_router

    app.include_router(create_notification_router())
    # 消费端个人工作区（B2 · migration 072：owner 隔离/默认项目/回收站/两阶段删除）
    from cangqing_product.consumer_workspace import create_consumer_workspace_router

    app.include_router(
        create_consumer_workspace_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    # W4/B5-1 个人账户账务底座（migration 077；须在 ops_center 计费占位兜底路由之前注册）
    from cangqing_product.billing import create_billing_router

    app.include_router(create_billing_router())
    # W4/B5-3 交易闭环（migration 079：套餐/订单/支付/退款/对账/渠道/会员/签到）
    from cangqing_product.billing_commerce import create_billing_commerce_router

    app.include_router(create_billing_commerce_router())
    # W5/B9-2 活跃事件采集、经营日聚合与 O1 指标接口 + O2 运营用户管理（migration 080）
    from cangqing_product.user_analytics import create_user_analytics_router
    from cangqing_product.ops_users import create_ops_users_router
    # W5/B6 收尾：用户反馈/补偿联动 + 未成年人模式配置结构占位（migration 081）
    from cangqing_product.ops_feedback import create_ops_feedback_router
    from cangqing_product.minor_mode import create_minor_mode_router

    app.include_router(create_user_analytics_router())
    app.include_router(create_ops_users_router())
    app.include_router(create_ops_feedback_router())
    app.include_router(create_minor_mode_router())
    # 运营端独立身份/会话/权限（B3-1 最小闭环；见 migration 070）
    app.include_router(create_ops_router())
    # 运营端 O9 操作审计与运营账号/角色管理（复用 migration 070 ops_* 表）
    app.include_router(create_ops_center_router())
    # 运营端 O5 知识场景平台（独立领域表 + KnowledgeStorage + RBAC 五权限）
    # 必须先于 ops_agents 注册：ops_agents 内存在同名路径 /api/ops/knowledge/scenes（兼容旧场景接口），
    # 按 FastAPI 先注册优先原则，O5 独立知识场景平台的路由优先命中。
    app.include_router(create_ops_knowledge_router())
    # 运营端内部智能体模块（复用 kernel 员工/技能实现；只接受运营会话）
    app.include_router(
        create_ops_agents_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
            tenant_key=default_tenant,
        )
    )
    # 运营端模型管理（受控复用 kernel 模型配置实现；只接受运营会话）
    app.include_router(
        create_ops_models_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
            tenant_key=default_tenant,
        )
    )
    app.include_router(create_ops_assets_router())
    app.include_router(create_ops_images_router())
    app.include_router(create_ops_exams_router())
    app.include_router(create_ops_graph_router())
    app.include_router(create_ops_hub_router())
    app.include_router(create_ops_standards_router())
    app.include_router(create_ops_quality_router())
    # W6/B8-1 自动路由策略运营接口（复用既有智能体/版本表，不向消费端暴露内部细节）
    app.include_router(create_auto_routing_router())
    # W6/B8-2 平台 MCP（运营配置；消费端不展示配置，仅最小授权接口）
    app.include_router(create_ops_mcp_router())
    app.include_router(create_mcp_consumer_router())
    # W6/O8 文件管理（水印策略版本化/文件策略/导出任务/存储概览）
    app.include_router(create_ops_files_router())

    async def _dispatch_wechat_run(
        tenant: str, *, user_id: str, username: str, session_id: str,
        employee_id: str, agent_version_id: str = "", route_decision_id: str = "",
        route_mode: str = "single_agent", message: str = "",
        channel_type: str = "wechat_official_account",
    ) -> dict[str, Any]:
        """微信渠道入站：以绑定用户身份经自动路由创建 Core Run（计费归该用户）。"""
        from cangqing_product import billing_metering as metering
        from cangqing_product.auto_routing import attach_decision_run
        from cangqing_product.consumer_workspace import record_run_binding
        from cangqing_product.runs import ChatRunRequest
        from cangqing_product.runtime.storage.db import Database

        actor = username or user_id
        role = "member"
        db = Database(tenant_id=tenant)
        logical = f"wechat:{session_id}:{uuid.uuid4().hex}"
        core_request = ChatRunRequest(
            employee_id=employee_id,
            message=message,
            actor_id=actor,
            project_id="",
            session_id=session_id,
            tenant_key=tenant,
            roles=(role,),
            client_type="wechat_channel",
        ).to_core()
        billing = metering.open_run_billing(
            db, user_id=user_id, client_type="wechat_channel",
            idempotency_key=logical, input_text=message, session_id=session_id,
        )
        if billing.get("status") == "quota_exhausted":
            raise RuntimeError("quota_exhausted")
        if billing.get("context_id"):
            core_request.setdefault("metadata", {})["billing_context_id"] = billing["context_id"]
        async with core_for(actor, role, tenant) as core:
            try:
                result = await core.create_run(core_request, idempotency_key=logical)
            except CoreAPIError as exc:
                try:
                    metering.on_core_create_failed(
                        db, str(billing.get("context_id") or ""), exc.message,
                    )
                except Exception:  # noqa: BLE001
                    pass
                raise
        run_id = str(result.get("run_id") or result.get("id") or "") if isinstance(result, dict) else ""
        if run_id:
            try:
                metering.bind_run_id(db, str(billing.get("context_id") or ""), run_id)
            except Exception:  # noqa: BLE001
                pass
            if route_decision_id:
                try:
                    attach_decision_run(
                        db, route_decision_id, run_id=run_id,
                        root_billing_context_id=str(billing.get("context_id") or ""),
                    )
                except Exception:  # noqa: BLE001
                    pass
            try:
                record_run_binding(
                    tenant, run_id=run_id, user_id=user_id, session_id=session_id,
                    project_id="", employee_id=employee_id, client_type="wechat_channel",
                    agent_version_id=agent_version_id, route_decision_id=route_decision_id,
                    route_mode=route_mode, logical_request_id=logical,
                    root_billing_context_id=str(billing.get("context_id") or ""),
                )
            except Exception:  # noqa: BLE001
                pass
        return {"run_id": run_id, "billing_context_id": str(billing.get("context_id") or "")}

    # W6/B8-3 微信 AI 渠道（配置/绑定/回调验签/入站幂等/出站 outbox；与登录/支付分离）
    app.include_router(create_wechat_channel_router(run_dispatcher=_dispatch_wechat_run))
    app.include_router(
        create_admin_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    app.include_router(
        create_channels_router(
            channel_base_url=channel_base_url,
            channel_transport=channel_transport,
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )
    app.include_router(
        create_scheduler_router(
            kernel_base_url=kernel_url,
            kernel_transport=kernel_transport,
        )
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/runs", status_code=202)
    async def create_run(body: RunCreateIn, request: Request, response: Response) -> Any:
        request_received_ms = wall_now_ms()
        perf: dict[str, Any] = {"request_received_ms": request_received_ms}
        actor, role, tenant = gateway_actor(request)
        auth_started = time.perf_counter()
        allowed_project = await authorize_session(
            body.session_id,
            actor=actor,
            role=role,
            tenant=tenant,
            project_id=body.project_id or None,
            write=True,
            perf=perf,
        )
        perf["auth_duration_ms"] = (time.perf_counter() - auth_started) * 1000.0
        mentions = [m for m in dict.fromkeys(body.mentions) if m]
        target_project = body.project_id or allowed_project
        client_type = str(request.headers.get("x-cq-client", "web") or "web").strip().lower() or "web"
        tenant_name = tenant or default_tenant
        logical_request_id = str(request.headers.get("Idempotency-Key") or f"run:{uuid.uuid4().hex}")
        from cangqing_product.consumer import profile_user_id
        from cangqing_product.runtime.storage.db import Database
        from cangqing_product.security_baseline import detect_prompt_injection, redact_error_message

        billing_db = Database(tenant_id=tenant_name)
        actor_user_id = profile_user_id(tenant_name, actor)
        risk = detect_prompt_injection(body.message)
        route_result: dict[str, Any] | None = None
        route_ready = False
        try:
            if "083" in {str(v) for v in billing_db.applied_versions()}:
                employee_count = billing_db.query(
                    "SELECT COUNT(*) FROM employee WHERE tenant_id = ?", (tenant_name,)
                )[0][0]
                policy_count = billing_db.query(
                    "SELECT COUNT(*) FROM agent_route_policy WHERE tenant_id = ?", (tenant_name,)
                )[0][0]
                route_ready = bool(int(employee_count or 0) or int(policy_count or 0))
        except Exception:  # noqa: BLE001 - 未迁移/无库时回退既有解析
            route_ready = False
        if route_ready:
            try:
                from cangqing_product.auto_routing import decide_route

                route_result = decide_route(
                    billing_db, tenant_name,
                    message=body.message,
                    session_id=body.session_id,
                    client_type=client_type,
                    user_id=actor_user_id,
                    explicit_employee_id=(mentions[0] if len(mentions) == 1 else body.employee_id),
                    attachments=body.attachments,
                    logical_request_id=logical_request_id,
                    risk=risk,
                )
            except Exception:  # noqa: BLE001 - 路由记录/查询异常时回退既有解析，不阻断对话
                logger.exception("auto routing failed; fallback to legacy employee resolution")
                route_result = None
        if route_result is not None and route_result.get("status") in ("clarify", "no_match"):
            return JSONResponse(
                {
                    "run_id": "",
                    "status": route_result.get("status"),
                    "code": route_result.get("code") or ("route_clarify" if route_result.get("status") == "clarify" else "route_no_match"),
                    "reply": route_result.get("reply") or "",
                    "session_id": body.session_id,
                    "idempotency_key": logical_request_id,
                },
                status_code=200,
            )
        if route_result is not None and route_result.get("employee_id"):
            resolved_employee = str(route_result["employee_id"])
            selected_version_id = str(route_result.get("agent_version_id") or "")
            route_decision_id = str(route_result.get("decision_id") or "")
            route_mode = str(route_result.get("route_mode") or "single_agent")
        else:
            selected_version_id = ""
            route_decision_id = ""
            route_mode = ""
            resolved_employee = (
                mentions[0] if len(mentions) == 1 else body.employee_id
            )
            if not str(resolved_employee or "").strip():
                resolved_employee = await resolve_run_employee(
                    "", target_project, actor=actor, role=role, tenant=tenant,
                )
        effective_team = body.team
        if effective_team is None and route_result is not None and isinstance(route_result.get("team"), dict):
            effective_team = route_result.get("team")
        core_request = ChatRunRequest(
            employee_id=resolved_employee,
            message=body.message,
            actor_id=actor,
            display_name=body.display_name,
            project_id=target_project,
            session_id=body.session_id,
            tenant_key=tenant_name,
            roles=(role,),
            client_type=client_type or "web",
            reasoning_effort=body.reasoning_effort,
            team=effective_team,
            mentions=mentions,
            attachments=[item for item in body.attachments if item],
        ).to_core()
        if metrics_enabled():
            metadata = core_request.setdefault("metadata", {})
            metadata["_perf"] = perf
        idempotency_key = request.headers.get("Idempotency-Key")
        # W4/B5-2：幂等检查 → Run 准入（authorize_session）→ Session 租约 → 计费预检/预扣 → Core 创建。
        # off 不写计费表；shadow 只建上下文；enforce 才真实冻结，额度不足不创建 Core Run。
        from cangqing_product import billing_metering as metering

        billing_state = metering.open_run_billing(
            billing_db,
            user_id=actor_user_id,
            client_type=client_type,
            idempotency_key=str(idempotency_key or logical_request_id),
            input_text=body.message,
            session_id=body.session_id or "",
        )
        if billing_state.get("status") == "quota_exhausted":
            raise HTTPException(
                status_code=409,
                detail={"code": "quota_exhausted", "message": "可用积分不足，请充值后重试"},
            )
        if billing_state.get("context_id"):
            core_request.setdefault("metadata", {})["billing_context_id"] = billing_state["context_id"]
        async with core_for(actor, role, tenant) as core:
            try:
                result = await core.create_run(
                    core_request, idempotency_key=idempotency_key
                )
            except CoreAPIError as exc:
                # Core 创建明确失败：释放预授权（不确定失败不在此释放）
                try:
                    metering.on_core_create_failed(
                        billing_db, str(billing_state.get("context_id") or ""), exc.message,
                    )
                except Exception:  # noqa: BLE001 - 账务补偿失败由 outbox 恢复
                    logger.exception("billing release after core failure failed")
                raise HTTPException(
                    status_code=exc.status_code, detail=redact_error_message(exc.message)
                ) from exc
        if isinstance(result, dict):
            run_id = str(result.get("run_id") or result.get("id") or "")
            _remember_run_session(
                run_id,
                str(core_request.get("conversation_id") or body.session_id),
            )
            # 拿到 run_id 后幂等绑定 Root Context（同一请求重放不重复预扣）
            try:
                metering.bind_run_id(
                    billing_db, str(billing_state.get("context_id") or ""), run_id,
                )
            except Exception:  # noqa: BLE001
                logger.exception("bind_run_id failed")
            # 路由决策记录补充 run_id / 根计费上下文（不含消息正文）
            if route_decision_id:
                try:
                    from cangqing_product.auto_routing import attach_decision_run

                    attach_decision_run(
                        billing_db, route_decision_id, run_id=run_id,
                        root_billing_context_id=str(billing_state.get("context_id") or ""),
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("attach_decision_run failed")
            # B2/T-09：Run 版本绑定与执行快照（幂等；失败不阻断主链路）
            try:
                from cangqing_product.consumer_workspace import record_run_binding

                record_run_binding(
                    tenant_name,
                    run_id=run_id,
                    user_id=actor_user_id,
                    session_id=body.session_id,
                    project_id=target_project,
                    employee_id=resolved_employee,
                    client_type=client_type,
                    agent_version_id=selected_version_id,
                    route_decision_id=route_decision_id,
                    route_mode=route_mode,
                    logical_request_id=logical_request_id,
                    root_billing_context_id=str(billing_state.get("context_id") or ""),
                )
            except Exception:  # noqa: BLE001
                logger.exception("record_run_binding failed")
        response.status_code = 202
        response.headers["X-CQ-Request-Received-Ms"] = f"{request_received_ms:.3f}"
        return result

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str, request: Request) -> Any:
        actor, role, tenant = gateway_actor(request)
        await run_conversation(run_id, actor=actor, role=role, tenant=tenant)
        async with core_for(actor, role, tenant) as core:
            try:
                return await core.get_run(run_id)
            except CoreAPIError as exc:
                raise HTTPException(
                    status_code=exc.status_code, detail=exc.message
                ) from exc

    @app.post("/api/runs/{run_id}/steer")
    async def steer_run(run_id: str, request: Request) -> Any:
        actor, role, tenant = gateway_actor(request)
        await run_conversation(run_id, actor=actor, role=role, tenant=tenant, write=True)
        try:
            body = await request.json()
            message = str(body.get("message") or "")
        except (ValueError, AttributeError):
            message = ""
        if not message.strip():
            raise HTTPException(status_code=422, detail="message 不能为空")
        async with core_for(actor, role, tenant) as core:
            try:
                return await core.steer_run(run_id, message[:32768])
            except CoreAPIError as exc:
                raise HTTPException(
                    status_code=exc.status_code, detail=exc.message
                ) from exc

    @app.get("/api/runs/{run_id}/artifacts")
    async def list_artifacts(run_id: str, request: Request) -> Any:
        actor, role, tenant = gateway_actor(request)
        await run_conversation(run_id, actor=actor, role=role, tenant=tenant)
        async with core_for(actor, role, tenant) as core:
            try:
                return await core.artifacts(run_id)
            except CoreAPIError as exc:
                raise HTTPException(
                    status_code=exc.status_code, detail=exc.message
                ) from exc

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel_run(run_id: str, body: CancelIn, request: Request) -> Any:
        actor, role, tenant = gateway_actor(request)
        await run_conversation(
            run_id, actor=actor, role=role, tenant=tenant, write=True, allow_archived=True,
        )
        async with core_for(actor, role, tenant) as core:
            try:
                return await core.cancel_run(
                    run_id,
                    reason=body.reason,
                    idempotency_key=request.headers.get("Idempotency-Key"),
                )
            except CoreAPIError as exc:
                raise HTTPException(
                    status_code=exc.status_code, detail=exc.message
                ) from exc

    @app.post("/api/runs/{run_id}/resume")
    async def resume_run(run_id: str, body: ResumeIn, request: Request) -> Any:
        actor, role, tenant = gateway_actor(request)
        await run_conversation(run_id, actor=actor, role=role, tenant=tenant, write=True)
        async with core_for(actor, role, tenant) as core:
            try:
                return await core.resume_run(
                    run_id,
                    approval_id=body.approval_id,
                    decision=body.decision,
                    input_data=body.input,
                    idempotency_key=request.headers.get("Idempotency-Key"),
                )
            except CoreAPIError as exc:
                raise HTTPException(
                    status_code=exc.status_code, detail=exc.message
                ) from exc

    @app.get("/api/runs/{run_id}/events")
    async def stream_run(run_id: str, request: Request) -> StreamingResponse:
        events_request_received_ms = wall_now_ms()
        actor, role, tenant = gateway_actor(request)
        await run_conversation(run_id, actor=actor, role=role, tenant=tenant)
        last_event_id = request.headers.get("Last-Event-ID")

        async def events():
            first_visible_ms: float | None = None
            async with core_for(actor, role, tenant) as core:
                try:
                    async for event in core.stream_events(
                        run_id, last_event_id=last_event_id
                    ):
                        mapped = core_event_to_web(event)
                        from cangqing_product.security_baseline import filter_sse_event_data

                        mapped = filter_sse_event_data(mapped)
                        event_type = str(event.get("type") or "")
                        data = event.get("data") if isinstance(event.get("data"), dict) else {}
                        if (
                            first_visible_ms is None
                            and event_type == "model_delta"
                            and str(data.get("text") or "")
                        ):
                            first_visible_ms = wall_now_ms()
                            if log_enabled():
                                logger.info(
                                    "cq.perf.stream %s",
                                    json.dumps({
                                        "kind": "first_visible_delta",
                                        "run_id": run_id,
                                        "delay_ms": round(
                                            first_visible_ms - events_request_received_ms, 3
                                        ),
                                    }, ensure_ascii=False, separators=(",", ":")),
                                )
                        elif event_type == "run_finished" and log_enabled():
                            logger.info(
                                "cq.perf.stream %s",
                                json.dumps({
                                    "kind": "run_finished",
                                    "run_id": run_id,
                                    "delay_ms": round(
                                        wall_now_ms() - events_request_received_ms, 3
                                    ),
                                }, ensure_ascii=False, separators=(",", ":")),
                            )
                        yield (
                            f"id: {event.get('id', '')}\n"
                            f"event: {event.get('type', 'message')}\n"
                            f"data: {json.dumps(mapped, ensure_ascii=False)}\n\n"
                        )
                except CoreAPIError as exc:
                    yield (
                        "event: error\n"
                        f"data: {json.dumps({'message': exc.message, 'code': exc.code}, ensure_ascii=False)}\n\n"
                    )

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


app = create_app()


def main() -> None:
    import asyncio
    import sys

    import uvicorn

    loop = "asyncio"
    if sys.platform == "win32" and os.environ.get("CQ_DB_URL", "").startswith("postgresql"):
        # 进程内运行时（W9）的 psycopg async 检查点要求 SelectorEventLoop。
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        loop = "cangqing_product.runtime.services.loops:selector_loop_factory"
    uvicorn.run(
        "cangqing_product.bff:app",
        host=os.environ.get("CANGQING_PRODUCT_HOST", "127.0.0.1"),
        port=int(os.environ.get("CANGQING_PRODUCT_PORT", "8101")),
        reload=False,
        loop=loop,
    )


if __name__ == "__main__":
    main()
