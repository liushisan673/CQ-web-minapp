"""W2：会话与聊天主链路门面（docs/73 §4 W2）。

会话元数据与消息仍由 legacy kernel 的 ``ProjectStore`` 持有，Agent 执行走
Core（见 ``bff.py`` 的 ``/api/runs*``）。本模块只搬入口：

- 会话创建/列表/消息/改名/删除 → legacy kernel；
- 一轮对话、停止、steer、branch、resume、运行态 → legacy channel。

响应结构、状态码与错误体保持与旧入口一致。同时注册旧控制台路径
（``/api/kernel/*``、``/api/channel/*``）作为兼容别名，W6 迁移控制台时可
直接切换上游，前端调用代码不用改。
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from cangqing_product.identity import gateway_actor, identity_guard
from cangqing_product.legacy_proxy import forward_request


def _message_meta(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def create_sessions_router(
    *,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
    channel_base_url: str | None = None,
    channel_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    kernel_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    channel_url = channel_base_url or os.environ.get(
        "CQ_CHANNEL_URL", "http://127.0.0.1:8002"
    )
    router = APIRouter()

    def _identity_headers(request: Request) -> dict[str, str]:
        actor, role, tenant = gateway_actor(request)
        return {
            "x-cq-user": actor,
            "x-cq-role": role,
            "x-cq-tenant-id": tenant,
        }

    async def _kernel(request: Request, path: str) -> Response:
        return await forward_request(
            request,
            base_url=kernel_url,
            path=path,
            transport=kernel_transport,
            headers=_identity_headers(request),
        )

    async def _channel(request: Request, path: str) -> Response:
        return await forward_request(
            request,
            base_url=channel_url,
            path=path,
            transport=channel_transport,
            headers=_identity_headers(request),
        )

    # ---------------------------------------------------------- 会话（kernel）
    @router.get("/api/projects/{project_id}/sessions")
    @router.get(
        "/api/kernel/projects/{project_id}/sessions", include_in_schema=False
    )
    async def list_project_sessions(request: Request, project_id: str) -> Response:
        return await _kernel(request, f"/projects/{project_id}/sessions")

    @router.post("/api/projects/{project_id}/sessions")
    @router.post(
        "/api/kernel/projects/{project_id}/sessions", include_in_schema=False
    )
    async def create_project_session(request: Request, project_id: str) -> Response:
        return await _kernel(request, f"/projects/{project_id}/sessions")

    @router.get("/api/sessions/{session_id}/meta")
    @router.get("/api/kernel/sessions/{session_id}/meta", include_in_schema=False)
    async def session_meta(request: Request, session_id: str) -> Response:
        return await _kernel(request, f"/sessions/{session_id}/meta")

    @router.get("/api/sessions/{session_id}/messages")
    @router.get(
        "/api/kernel/sessions/{session_id}/messages", include_in_schema=False
    )
    async def session_messages(request: Request, session_id: str) -> Response:
        return await _kernel(request, f"/sessions/{session_id}/messages")

    @router.post("/api/sessions/{session_id}/rewind")
    @router.post(
        "/api/kernel/sessions/{session_id}/rewind", include_in_schema=False
    )
    async def session_rewind(request: Request, session_id: str) -> Response:
        return await _kernel(request, f"/sessions/{session_id}/rewind")

    @router.get("/api/my/sessions")
    @router.get("/api/kernel/my/sessions", include_in_schema=False)
    async def my_channel_sessions(request: Request) -> Response:
        return await _kernel(request, "/my/sessions")

    @router.get("/api/sessions/{session_id}/stream")
    async def session_stream(
        request: Request,
        session_id: str,
        after: str = "",
        interval: float = 1.0,
        once: bool = False,
    ) -> Response:
        """会话消息实时订阅（SSE，docs/85 P2.5）。

        与 ``/api/audit/stream`` 同一模式：产品层直接流式输出，避免 BFF
        转发缓冲。每秒轮询 ``session_message`` 增量，断线重连用
        ``Last-Event-ID``（最后一条消息 id）续传，不重复、不丢。
        """
        headers, error = identity_guard(request)
        if error is not None:
            return error
        assert headers is not None
        from cangqing_product.runtime.kernel import channel_sessions
        from cangqing_product.runtime.storage.db import Database

        tenant = headers["x-cq-tenant-id"]
        role = headers["x-cq-role"]
        actor = headers["x-cq-user"]
        db = Database(tenant_id=tenant)
        rows = db.query(
            "SELECT project_id, channel FROM session WHERE id = ? AND tenant_id = ?",
            (session_id, db.tenant_id),
        )
        project_id = str(rows[0][0] or "") if rows else ""
        channel = str(rows[0][1] or "") if rows else ""
        internal = channel in ("subagent", "team")
        allowed = False
        if rows and project_id and not internal:
            from cangqing_product.runtime.kernel.projects import ProjectStore

            allowed = role == "admin" or ProjectStore(db).role(project_id, actor) is not None
        elif rows and not internal:
            allowed = channel_sessions.session_visible(
                db, db.tenant_id, session_id, actor, is_admin=(role == "admin"),
            ) is not None
        if not allowed:
            db.close()
            return JSONResponse(
                {"detail": "会话不存在或无权查看"}, status_code=403
            )

        # 续传起点：after（消息 created_at）优先，其次 Last-Event-ID 消息的
        # created_at；都没有则从连接时刻开始，只推新消息。
        last_ts = str(after or "").strip()
        last_id = (
            request.headers.get("last-event-id")
            or request.query_params.get("last_event_id")
            or ""
        )
        if not last_ts and last_id:
            rows = db.query(
                "SELECT created_at FROM session_message "
                "WHERE id = ? AND session_id = ? AND tenant_id = ?",
                (last_id, session_id, db.tenant_id),
            )
            if rows:
                last_ts = str(rows[0][0])
        if not last_ts:
            last_ts = datetime.now(timezone.utc).isoformat()
        # 已推送消息快照：id → 内容+meta 摘要。流式增量会更新同一条消息的
        # 正文（created_at 不变），内容变化时按同一 id 再推一次，前端就地刷新。
        sent_state: dict[str, str] = {}
        skip_id = last_id  # Last-Event-ID 指向的消息已送达，续传时跳过首次回放
        interval = max(0.2, min(float(interval), 5.0))

        def _norm_ts(value: Any) -> str:
            # PG 返回 datetime 对象、SQLite 返回原文；统一成 ISO 字符串便于续传。
            if isinstance(value, datetime):
                return value.astimezone(timezone.utc).isoformat()
            return str(value)

        def _snapshot(item: dict[str, Any]) -> str:
            return item["content"] + "\x00" + json.dumps(
                item["meta"], sort_keys=True, ensure_ascii=False, default=str,
            )

        def _fetch() -> list[dict[str, Any]]:
            rows = db.query(
                "SELECT id, role, content, created_at, COALESCE(meta, '{}') "
                "FROM session_message "
                "WHERE session_id = ? AND tenant_id = ? AND created_at >= ? "
                "ORDER BY created_at ASC, id ASC LIMIT 200",
                (session_id, db.tenant_id, last_ts),
            )
            return [
                {"id": str(r[0]), "role": str(r[1]),
                 "content": str(r[2]), "created_at": _norm_ts(r[3]),
                 "meta": _message_meta(r[4])}
                for r in rows
            ]

        async def events():
            nonlocal last_ts, skip_id
            try:
                yield "retry: 3000\n\n"
                while True:
                    fresh = _fetch()
                    for item in fresh:
                        mid = item["id"]
                        snapshot = _snapshot(item)
                        if mid == skip_id and mid not in sent_state:
                            sent_state[mid] = snapshot
                            skip_id = ""
                            continue
                        if sent_state.get(mid) == snapshot:
                            continue
                        sent_state[mid] = snapshot
                        last_ts = max(last_ts, item["created_at"])
                        payload = json.dumps(item, ensure_ascii=False)
                        # 带 id 才能让浏览器 EventSource 重连时回传 Last-Event-ID 续传。
                        yield f"id: {item['id']}\nevent: message\ndata: {payload}\n\n"
                    if once or await request.is_disconnected():
                        break
                    await asyncio.sleep(interval)
            finally:
                db.close()

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.patch("/api/sessions/{session_id}")
    @router.patch("/api/kernel/sessions/{session_id}", include_in_schema=False)
    async def update_session(request: Request, session_id: str) -> Response:
        return await _kernel(request, f"/sessions/{session_id}")

    @router.delete("/api/sessions/{session_id}")
    @router.delete("/api/kernel/sessions/{session_id}", include_in_schema=False)
    async def delete_session(request: Request, session_id: str) -> Response:
        return await _kernel(request, f"/sessions/{session_id}")

    # ------------------------------------------------------ 聊天主链路（channel）
    @router.post("/api/chat/message")
    @router.post("/api/channel/channels/web/message", include_in_schema=False)
    async def chat_message(request: Request) -> Response:
        return await _channel(request, "/channels/web/message")

    @router.post("/api/chat/steer")
    @router.post("/api/channel/channels/web/steer", include_in_schema=False)
    async def chat_steer(request: Request) -> Response:
        return await _channel(request, "/channels/web/steer")

    @router.post("/api/chat/stop")
    @router.post("/api/channel/channels/web/stop", include_in_schema=False)
    async def chat_stop(request: Request) -> Response:
        return await _channel(request, "/channels/web/stop")

    @router.post("/api/chat/resume")
    @router.post("/api/channel/channels/web/resume", include_in_schema=False)
    async def chat_resume(request: Request) -> Response:
        return await _channel(request, "/channels/web/resume")

    @router.post("/api/chat/branch")
    @router.post("/api/channel/channels/web/branch", include_in_schema=False)
    async def chat_branch(request: Request) -> Response:
        return await _channel(request, "/channels/web/branch")

    @router.get("/api/chat/state")
    @router.get("/api/channel/channels/web/state", include_in_schema=False)
    async def chat_state(request: Request) -> Response:
        return await _channel(request, "/channels/web/state")

    return router
