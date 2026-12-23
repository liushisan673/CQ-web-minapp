"""渠道回调接入规范（docs/85 §17）。

各平台回调协议差异大（企微 XML+AES 验签、飞书 JSON+签名等），但控制台与
网关侧只需要统一的四件事：

1. **URL 验证**：平台配置回调地址时的校验请求（企微 GET echostr、飞书 POST challenge）；
2. **事件验签/解析**：原始请求 → 结构化事件（失败抛 :class:`CallbackError`）；
3. **异步处理**：幂等去重、构造 ``ChannelEnvelope``、调用员工、回复渠道；
4. **回执应答**：立即返回平台要求的确认体（企微要求 ``success``，避免 5 秒超时重投）。

新增渠道只需实现 :class:`ChannelCallbackHandler` 并登记构建函数：

    register_callback_factory("wecom", factory)   # factory(tenant) -> handler | None

路由层 :func:`register_callback_routes` 提供通用入口
``GET/POST /channels/{channel_name}/callback``；产品门面转发
``/api/channels/{channel_name}/callback``；网关对该路径放行匿名访问，
安全由渠道自身签名校验兜底。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

logger = logging.getLogger("cangqing_product.runtime.channels.callback")

#: 渠道名 → handler 构建函数（参数 tenant；返回 None 表示该租户未配置）
CallbackFactory = Callable[[str], "ChannelCallbackHandler | None"]

_CALLBACK_FACTORIES: dict[str, CallbackFactory] = {}
_BACKGROUND_TASKS: set[asyncio.Task] = set()


class CallbackError(Exception):
    """回调处理错误（验签失败/未配置/方法不支持等），带 HTTP 状态码与安全摘要。"""

    def __init__(self, message: str, status: int = 403) -> None:
        text = str(message or "callback error")
        self.message = text
        self.status = int(status)
        super().__init__(text)


@dataclass
class CallbackResponse:
    """渠道回调的 HTTP 应答。

    - ``body`` / ``status`` / ``media_type`` 直接回给平台；
    - ``background``：需要在应答之后异步执行的任务（如入站事件转员工），
      路由层会 ``create_task`` 并记录异常；``None`` 表示同步处理完成。
    """

    body: str = ""
    status: int = 200
    media_type: str = "text/plain"
    background: Awaitable[Any] | None = None


class ChannelCallbackHandler:
    """渠道回调处理器协议：一个渠道一个适配器实现。"""

    channel: str = ""

    async def handle_request(
        self,
        method: str,
        params: Mapping[str, Any],
        raw_body: str = "",
        headers: Mapping[str, str] | None = None,
    ) -> CallbackResponse:
        raise NotImplementedError


def register_callback_factory(channel: str, factory: CallbackFactory) -> None:
    """登记某渠道的回调处理器构建函数。"""
    _CALLBACK_FACTORIES[str(channel or "").strip().lower()] = factory


def registered_callback_channels() -> list[str]:
    """已登记回调接入的渠道名（健康检查/文档用）。"""
    return sorted(_CALLBACK_FACTORIES)


def get_callback_handler(
    channel: str, tenant: str,
) -> ChannelCallbackHandler | None:
    """按渠道 + 租户取处理器；渠道未接入或该租户未配置时返回 None。"""
    factory = _CALLBACK_FACTORIES.get(str(channel or "").strip().lower())
    if factory is None:
        return None
    return factory(tenant)


def _consume_task(task: asyncio.Task) -> None:
    _BACKGROUND_TASKS.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except Exception:  # noqa: BLE001 - 任务状态竞态
        return
    if exc is not None:
        logger.error(
            "渠道回调后台处理失败: %s", exc,
            exc_info=(type(exc), exc, exc.__traceback__),
        )


def register_callback_routes(
    app: FastAPI,
    *,
    tenant_resolver: Callable[[Request], str] | None = None,
) -> None:
    """注册通用渠道回调入口：``GET/POST /channels/{channel_name}/callback``。"""

    def _tenant(request: Request) -> str:
        if tenant_resolver is not None:
            return tenant_resolver(request)
        return str(getattr(request.state, "tenant_id", "") or "default")

    async def _dispatch(channel_name: str, request: Request) -> Any:
        channel = str(channel_name or "").strip().lower()
        if channel not in _CALLBACK_FACTORIES:
            return JSONResponse(
                {"detail": f"渠道未接入回调: {channel_name!r}"}, status_code=404
            )
        handler = get_callback_handler(channel, _tenant(request))
        if handler is None:
            return PlainTextResponse(
                f"{channel} callback not configured", status_code=503
            )
        raw_body = ""
        if request.method.upper() != "GET":
            content = await request.body()
            raw_body = content.decode("utf-8", errors="replace")
        try:
            response = await handler.handle_request(
                request.method.upper(),
                dict(request.query_params),
                raw_body,
                {key.lower(): value for key, value in request.headers.items()},
            )
        except CallbackError as exc:
            return PlainTextResponse(exc.message, status_code=exc.status)
        if response.background is not None:
            task = asyncio.create_task(response.background)
            _BACKGROUND_TASKS.add(task)
            task.add_done_callback(_consume_task)
        return PlainTextResponse(
            response.body, status_code=response.status, media_type=response.media_type
        )

    @app.get("/channels/{channel_name}/callback")
    async def channel_callback_verify(channel_name: str, request: Request) -> Any:
        return await _dispatch(channel_name, request)

    @app.post("/channels/{channel_name}/callback")
    async def channel_callback_event(channel_name: str, request: Request) -> Any:
        return await _dispatch(channel_name, request)
