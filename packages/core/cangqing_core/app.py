"""FastAPI application implementing the Core v1 HTTP contract."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from cangqing_core.auth import JWTVerifier, Principal
from cangqing_core.errors import CoreError
from cangqing_core.executor import Executor, MockExecutor
from cangqing_core.runtime import RunStore, TERMINAL
from cangqing_core.schemas import (
    CancelRequest,
    CoreRequest,
    ErrorDetail,
    ErrorResponse,
    ResumeRequest,
    SteerRequest,
)

DEFAULT_TENANT = "00000000-0000-4000-8000-000000000001"


def _error_response(
    code: str,
    message: str,
    status_code: int,
    *,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    payload = ErrorResponse(
        error=ErrorDetail(code=code, message=message, details=details or {})
    )
    return JSONResponse(payload.model_dump(mode="json"), status_code=status_code)


def _event_frame(event: Any) -> str:
    data = event.model_dump(mode="json")
    return (
        f"id: {event.id}\n"
        f"event: {event.type}\n"
        f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
    )


def _event_seq(value: str | None) -> int:
    if not value:
        return -1
    raw = value.rsplit("-", 1)[-1]
    try:
        seq = int(raw)
    except ValueError as exc:
        raise CoreError("invalid_request", "Last-Event-ID 无效", status_code=400) from exc
    if seq < 0:
        raise CoreError("invalid_request", "Last-Event-ID 无效", status_code=400)
    return seq


def create_app(
    *,
    executor: Executor | None = None,
    auth_secret: str | bytes | None = None,
    development_auth: bool = False,
    heartbeat_seconds: float = 15.0,
    event_buffer: int = 2000,
    issuer: str | None = None,
    persistence: Any | None = None,
    instance_id: str | None = None,
) -> FastAPI:
    verifier = JWTVerifier(
        auth_secret, development_auth=development_auth, issuer=issuer
    )
    store = RunStore(
        executor or MockExecutor(), event_buffer=event_buffer,
        persistence=persistence, instance_id=instance_id,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await store.initialize()
        try:
            yield
        finally:
            await store.close()

    app = FastAPI(
        title="Cangqing Core API",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.store = store
    app.state.verifier = verifier

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        request.state.request_id = request_id
        if request.url.path in {"/v1/health", "/docs", "/openapi.json", "/redoc"}:
            response = await call_next(request)
        else:
            try:
                principal = verifier.verify(request.headers.get("Authorization"))
                request.state.principal = principal
                response = await call_next(request)
            except CoreError as exc:
                response = _error_response(
                    exc.code, exc.message, exc.status_code, details=exc.details
                )
        response.headers["X-Request-Id"] = request_id
        return response

    @app.exception_handler(CoreError)
    async def core_error_handler(_: Request, exc: CoreError) -> JSONResponse:
        return _error_response(
            exc.code, exc.message, exc.status_code, details=exc.details
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _error_response(
            "invalid_request",
            "请求参数不符合 CoreRequest 契约",
            422,
            details={"errors": json.loads(json.dumps(exc.errors(), default=str))},
        )

    @app.get("/v1/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": "0.1.0",
            "dependencies": {"executor": type(store.executor).__name__},
        }

    def require(request: Request, scope: str) -> Principal:
        principal: Principal = request.state.principal
        if scope not in principal.scopes:
            raise CoreError("permission_denied", f"缺少 scope: {scope}", status_code=403)
        return principal

    def accepted(run: Any) -> JSONResponse:
        return JSONResponse(run.accepted(), status_code=202)

    @app.post("/v1/runs")
    async def create_run(body: CoreRequest, request: Request) -> JSONResponse:
        principal = require(request, "core.run")
        if str(body.tenant_id) != principal.tenant_id.lower():
            raise CoreError(
                "tenant_mismatch",
                "请求 tenant_id 与令牌不一致",
                status_code=403,
            )
        key = request.headers.get("Idempotency-Key")
        if key and not 8 <= len(key) <= 128:
            raise CoreError("invalid_request", "Idempotency-Key 长度必须为 8-128", status_code=400)
        run, _ = await store.create(
            body, idempotency_key=key, tenant_id=principal.tenant_id
        )
        return accepted(run)

    @app.get("/v1/runs/{run_id}")
    async def get_run(run_id: str, request: Request) -> dict[str, Any]:
        principal = require(request, "core.read")
        run = await store.get(run_id, principal.tenant_id)
        return run.status_model().model_dump(mode="json")

    @app.get("/v1/runs/{run_id}/artifacts")
    async def list_artifacts(run_id: str, request: Request) -> dict[str, Any]:
        principal = require(request, "core.read")
        items = await store.artifacts(run_id, principal.tenant_id)
        return {"items": [item.model_dump(mode="json", exclude_none=True) for item in items]}

    @app.post("/v1/runs/{run_id}/steer")
    async def steer_run(
        run_id: str, body: SteerRequest, request: Request
    ) -> dict[str, Any]:
        principal = require(request, "core.run")
        return await store.steer(run_id, principal.tenant_id, body.message)

    @app.post("/v1/runs/{run_id}/cancel")
    async def cancel_run(
        run_id: str, body: CancelRequest, request: Request
    ) -> dict[str, Any]:
        principal = require(request, "core.cancel")
        run = await store.cancel(run_id, principal.tenant_id, reason=body.reason)
        return run.status_model().model_dump(mode="json")

    @app.post("/v1/runs/{run_id}/resume")
    async def resume_run(
        run_id: str, body: ResumeRequest, request: Request
    ) -> JSONResponse:
        principal = require(request, "core.resume")
        key = request.headers.get("Idempotency-Key")
        if key and not 8 <= len(key) <= 128:
            raise CoreError("invalid_request", "Idempotency-Key 长度必须为 8-128", status_code=400)
        run = await store.resume(
            run_id,
            principal.tenant_id,
            approval_id=body.approval_id,
            decision=body.decision,
            input_data=body.input,
            idempotency_key=key,
            actor_id=principal.subject,
        )
        return accepted(run)

    @app.get("/v1/runs/{run_id}/events")
    async def stream_events(run_id: str, request: Request) -> StreamingResponse:
        principal = require(request, "core.read")
        run = await store.get(run_id, principal.tenant_id)
        after = _event_seq(request.headers.get("Last-Event-ID"))
        if run.events and after < run.events[0].seq - 1:
            raise CoreError(
                "event_history_expired", "事件重放窗口已过期", status_code=410
            )
        queue = store.subscribe(run)

        async def body():
            last_sent = after
            last_heartbeat = asyncio.get_running_loop().time()
            try:
                for event in await store.events_after(run_id, principal.tenant_id, after):
                    last_sent = event.seq
                    yield _event_frame(event)
                    if event.type == "run_finished":
                        # 初始重放已包含终态时，不能继续进入 while 等待；
                        # 此时 run 快照可能是终态提交前的旧状态，队列也不会
                        # 再收到本实例发布的事件，会永久挂起 SSE。
                        return
                while True:
                    # 非 owner 实例没有本地事件队列；即使有本地 queue，也定期
                    # 从共享库补读，保证负载均衡到另一实例时 SSE 不中断。
                    if store.persistence is not None:
                        missed = await store.events_after(
                            run_id, principal.tenant_id, last_sent
                        )
                        for event in missed:
                            last_sent = event.seq
                            yield _event_frame(event)
                            if event.type == "run_finished":
                                return
                    if run.status in TERMINAL and queue.empty():
                        # 终态 status 可能先于 run_finished 的持久化/发布可见；
                        # 退出前从同一事件源补读，避免历史流停在 model_message。
                        missed = await store.events_after(
                            run_id, principal.tenant_id, last_sent
                        )
                        for event in missed:
                            last_sent = event.seq
                            yield _event_frame(event)
                            if event.type == "run_finished":
                                return
                        if missed:
                            continue
                        if run.task is None or run.task.done():
                            # 已结束的任务仍可能有最终事件留在队列；队列非空时
                            # 不会进入此分支。DB/内存均无最终事件才视为历史不完整。
                            return
                        # _finish 先更新 status，再分配/持久化 run_finished。
                        # 不能在这个窗口把空队列误判为流结束，等待发布后继续补读。
                    try:
                        event = await asyncio.wait_for(
                            queue.get(),
                            timeout=min(heartbeat_seconds, 0.5)
                            if store.persistence is not None else heartbeat_seconds,
                        )
                    except TimeoutError:
                        now = asyncio.get_running_loop().time()
                        if now - last_heartbeat >= heartbeat_seconds:
                            yield ": heartbeat\n\n"
                            last_heartbeat = now
                        continue
                    if event.seq <= last_sent:
                        continue  # 数据库补读可能已先发送同一事件。
                    last_sent = event.seq
                    yield _event_frame(event)
                    if event.type == "run_finished":
                        return
            finally:
                store.unsubscribe(run, queue)

        return StreamingResponse(
            body(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return app


def selector_loop_factory():
    """Uvicorn custom loop factory: psycopg async needs Selector on Windows.

    uvicorn 0.55 的 ``loop="asyncio"`` 在 Windows 会显式选择 Proactor，
    而 psycopg 的 async 连接不支持 Proactor。自定义 loop 字符串会被
    uvicorn 直接当作 factory 调用，必须返回事件循环实例。
    """
    return asyncio.SelectorEventLoop()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "cangqing_core.app:create_app",
        factory=True,
        host=os.environ.get("AICORE_HOST", "0.0.0.0"),
        port=int(os.environ.get("AICORE_PORT", "18100")),
        reload=False,
        loop="cangqing_core.app:selector_loop_factory",
    )
