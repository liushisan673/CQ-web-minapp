"""微信 iLink API 客户端（参照 D:\\project\\weixin 的 api.ts 移植为 Python）。

职责：
- 统一构造 iLink 请求头与 ``base_info``；
- ``getupdates`` 长轮询（客户端超时返回空响应，不当作错误）；
- ``sendmessage`` / ``getuploadurl`` / ``getconfig`` / ``sendtyping``；
- HTTP/业务错误统一为 :class:`WeixinApiError`，``-14`` 表示 bot token 失效。
"""

from __future__ import annotations

import base64
import secrets
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_CDN_URL = "https://novac2c.cdn.weixin.qq.com/c2c"
APP_ID = "bot"
APP_CLIENT_VERSION = (2 << 16) | (4 << 8) | 6
CHANNEL_VERSION = "2.4.6"
DEFAULT_BOT_AGENT = "cangqing/1.0"
DEFAULT_LONG_POLL_TIMEOUT_MS = 35_000
DEFAULT_API_TIMEOUT_MS = 15_000
STALE_TOKEN_ERRCODE = -14


def _to_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _uin() -> str:
    """X-WECHAT-UIN：随机 uint32 十进制字符串的 base64（对齐 weixin 协议）。"""
    return base64.b64encode(str(secrets.randbits(32)).encode("ascii")).decode("ascii")


def build_headers(token: str | None = None) -> dict[str, str]:
    headers = {
        "X-WECHAT-UIN": _uin(),
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "iLink-App-Id": APP_ID,
        "iLink-App-ClientVersion": str(APP_CLIENT_VERSION),
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


class WeixinApiError(Exception):
    """iLink 接口错误（HTTP 失败或 ret/errcode 非 0）。"""

    def __init__(
        self,
        message: str,
        *,
        ret: int = 0,
        errcode: int = 0,
        errmsg: str = "",
    ) -> None:
        super().__init__(message)
        self.message = str(message)
        self.ret = int(ret or 0)
        self.errcode = int(errcode or 0)
        self.errmsg = str(errmsg or "")

    @property
    def is_stale_token(self) -> bool:
        return self.ret == STALE_TOKEN_ERRCODE or self.errcode == STALE_TOKEN_ERRCODE


class WeixinApiClient:
    """iLink HTTP 客户端；``http`` 同时用于 CDN 上传/下载（可注入 MockTransport）。"""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        cdn_base_url: str = DEFAULT_CDN_URL,
        token: str = "",
        bot_agent: str = DEFAULT_BOT_AGENT,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 15.0,
    ) -> None:
        self.base_url = str(base_url or DEFAULT_BASE_URL).rstrip("/")
        self.cdn_base_url = str(cdn_base_url or DEFAULT_CDN_URL).rstrip("/")
        self.token = str(token or "")
        self.bot_agent = str(bot_agent or DEFAULT_BOT_AGENT)
        self._owns_http = http_client is None
        self.http = http_client or httpx.AsyncClient(timeout=timeout_seconds)

    def _base_info(self) -> dict[str, str]:
        return {"channel_version": CHANNEL_VERSION, "bot_agent": self.bot_agent}

    def _url(self, endpoint: str) -> str:
        return f"{self.base_url}/{endpoint.lstrip('/')}"

    async def _post_json(
        self,
        endpoint: str,
        body: dict[str, Any],
        *,
        timeout: float | None = None,
        include_base_info: bool = True,
    ) -> dict[str, Any]:
        payload = dict(body)
        if include_base_info:
            payload.setdefault("base_info", self._base_info())
        resp = await self.http.post(
            self._url(endpoint),
            json=payload,
            headers=build_headers(self.token),
            **({"timeout": timeout} if timeout is not None else {}),
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, dict) else {}

    async def get_updates(
        self,
        get_updates_buf: str = "",
        *,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        """长轮询拉消息；客户端超时返回空响应（与服务端业务错误分离）。"""
        timeout = float(timeout_ms or DEFAULT_LONG_POLL_TIMEOUT_MS) / 1000.0
        try:
            return await self._post_json(
                "ilink/bot/getupdates",
                {"get_updates_buf": get_updates_buf or ""},
                timeout=timeout,
            )
        except httpx.TimeoutException:
            return {"ret": 0, "msgs": [], "get_updates_buf": get_updates_buf or ""}
        except httpx.HTTPStatusError as exc:
            raise WeixinApiError(f"getUpdates HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise WeixinApiError(f"getUpdates 请求失败: {exc}") from exc

    async def send_message(
        self, msg: dict[str, Any], *, timeout_ms: int = DEFAULT_API_TIMEOUT_MS,
    ) -> dict[str, Any]:
        try:
            data = await self._post_json(
                "ilink/bot/sendmessage",
                {"msg": msg},
                timeout=float(timeout_ms) / 1000.0,
            )
        except httpx.HTTPStatusError as exc:
            raise WeixinApiError(f"sendMessage HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise WeixinApiError(f"sendMessage 请求失败: {exc}") from exc
        ret = _to_int(data.get("ret"))
        errcode = _to_int(data.get("errcode"))
        if ret or errcode:
            raise WeixinApiError(
                f"sendMessage 错误 ret={ret} errcode={errcode} "
                f"errmsg={data.get('errmsg') or ''}",
                ret=ret, errcode=errcode, errmsg=str(data.get("errmsg") or ""),
            )
        return data

    async def get_upload_url(self, **params: Any) -> dict[str, Any]:
        body = {key: value for key, value in params.items() if value is not None}
        try:
            data = await self._post_json(
                "ilink/bot/getuploadurl",
                body,
                timeout=float(DEFAULT_API_TIMEOUT_MS) / 1000.0,
            )
        except httpx.HTTPStatusError as exc:
            raise WeixinApiError(f"getUploadUrl HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise WeixinApiError(f"getUploadUrl 请求失败: {exc}") from exc
        ret = _to_int(data.get("ret"))
        errcode = _to_int(data.get("errcode"))
        if ret or errcode:
            raise WeixinApiError(
                f"getUploadUrl 错误 ret={ret} errcode={errcode} "
                f"errmsg={data.get('errmsg') or ''}",
                ret=ret, errcode=errcode, errmsg=str(data.get("errmsg") or ""),
            )
        return data

    async def get_config(
        self, ilink_user_id: str, context_token: str = "",
    ) -> dict[str, Any]:
        return await self._post_json(
            "ilink/bot/getconfig",
            {"ilink_user_id": ilink_user_id, "context_token": context_token},
            timeout=10.0,
        )

    async def send_typing(
        self, ilink_user_id: str, typing_ticket: str, status: int = 1,
    ) -> None:
        await self._post_json(
            "ilink/bot/sendtyping",
            {
                "ilink_user_id": ilink_user_id,
                "typing_ticket": typing_ticket,
                "status": int(status),
            },
            timeout=10.0,
        )

    async def aclose(self) -> None:
        if self._owns_http:
            await self.http.aclose()
