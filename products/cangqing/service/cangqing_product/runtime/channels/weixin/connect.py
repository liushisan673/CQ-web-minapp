"""微信扫码连接（iLink AI 协议，参照 nanobot）。

流程：get_bot_qrcode → 前端展示二维码 → get_qrcode_status 轮询
→ need_verifycode 时提交微信里显示的数字 → confirmed 后保存 bot_token。
"""

from __future__ import annotations

import base64
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from cangqing_product.runtime.channels.config import ChannelConfigStore

DEFAULT_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_CDN_URL = "https://novac2c.cdn.weixin.qq.com/c2c"
APP_ID = "bot"
APP_CLIENT_VERSION = (2 << 16) | (4 << 8) | 6
BASE_INFO = {"channel_version": "2.4.6", "bot_agent": "cangqing/1.0"}
MAX_REFRESH = 3


class WeixinConnectError(Exception):
    pass


def _uin() -> str:
    return base64.b64encode(str(secrets.randbits(32)).encode()).decode()


def _headers(token: str | None = None) -> dict[str, str]:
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


@dataclass
class WeixinSession:
    id: str
    qrcode_id: str
    qr_url: str
    base_url: str
    poll_base_url: str
    force: bool
    created: float
    deadline: float
    refresh_count: int = 0
    client: httpx.AsyncClient = field(default_factory=lambda: httpx.AsyncClient(timeout=60.0))


class WeixinConnect:
    """微信扫码会话（由 channel 服务持有）。"""

    channel_name = "weixin"

    def __init__(self, config: ChannelConfigStore) -> None:
        self.config = config
        self.sessions: dict[str, WeixinSession] = {}

    async def close(self) -> None:
        for session in list(self.sessions.values()):
            await session.client.aclose()
        self.sessions.clear()

    async def start(self, *, force: bool = False, **_: Any) -> dict[str, Any]:
        await self._cleanup()
        creds = self.config.credentials("weixin")
        base_url = str(creds.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        if creds.get("token") and not force:
            return {
                "session_id": "",
                "status": "succeeded",
                "message": "微信已连接。",
                "account": creds.get("ilink_user_id", ""),
            }
        data = await self._post(
            f"{base_url}/ilink/bot/get_bot_qrcode?bot_type=3",
            {"local_token_list": []},
            token=None,
        )
        qrcode_id = str(data.get("qrcode") or "")
        qr_url = str(data.get("qrcode_img_content") or qrcode_id)
        if not qrcode_id:
            raise WeixinConnectError(f"微信未返回二维码: {data}")
        session_id = secrets.token_urlsafe(18)
        now = time.monotonic()
        self.sessions[session_id] = WeixinSession(
            id=session_id,
            qrcode_id=qrcode_id,
            qr_url=qr_url,
            base_url=base_url,
            poll_base_url=base_url,
            force=force,
            created=time.time(),
            deadline=now + 600,
        )
        return self._pending(self.sessions[session_id], "请用微信扫码登录。")

    async def poll(self, session_id: str, *, verify_code: str = "") -> dict[str, Any]:
        await self._cleanup()
        session = self.sessions.get(session_id)
        if session is None:
            return {"session_id": session_id, "status": "expired", "message": "二维码已过期，请重新扫码。"}
        try:
            data = await self._get(
                f"{session.poll_base_url}/ilink/bot/get_qrcode_status",
                {"qrcode": session.qrcode_id, **({"verify_code": verify_code} if verify_code else {})},
            )
        except Exception as exc:  # noqa: BLE001 - 网络抖动保持 pending
            return self._pending(session, f"等待扫码中（{type(exc).__name__}）")

        status = str(data.get("status") or "")
        if status == "confirmed":
            token = str(data.get("bot_token") or "")
            if not token:
                await self._close_session(session_id)
                return {"session_id": session_id, "status": "failed", "message": "微信确认成功但未返回 token。"}
            base_url = str(data.get("baseurl") or session.base_url)
            creds = self.config.credentials("weixin")
            creds.update(
                {
                    "token": token,
                    "base_url": base_url,
                    "ilink_user_id": str(data.get("ilink_user_id") or ""),
                    "ilink_bot_id": str(data.get("ilink_bot_id") or ""),
                }
            )
            self.config.upsert("weixin", enabled=True, credentials=creds)
            await self._close_session(session_id)
            return {
                "session_id": session_id,
                "status": "succeeded",
                "message": "微信已连接。",
                "account": creds.get("ilink_user_id", ""),
            }
        if status == "scaned_but_redirect":
            host = str(data.get("redirect_host") or "").strip()
            if host:
                session.poll_base_url = host if host.startswith(("http://", "https://")) else f"https://{host}"
            return self._pending(session, "已扫码，正在切换登录节点…")
        if status == "need_verifycode":
            return self._pending(
                session,
                "请输入微信里显示的数字验证码。",
                challenge="verify_code",
                verification_failed=bool(verify_code),
            )
        if status == "verify_code_blocked":
            session.refresh_count += 1
            if session.refresh_count > MAX_REFRESH:
                await self._close_session(session_id)
                return {"session_id": session_id, "status": "failed", "message": "验证码错误次数过多，请稍后重试。"}
            await self._refresh_qr(session)
            return self._pending(session, "验证码被拦截，已刷新二维码，请重新扫描。")
        if status == "expired":
            session.refresh_count += 1
            if session.refresh_count > MAX_REFRESH:
                await self._close_session(session_id)
                return {"session_id": session_id, "status": "expired", "message": "二维码多次过期，请重新开始。"}
            await self._refresh_qr(session)
            return self._pending(session, "二维码已刷新，请重新扫描。")
        if status == "binded_redirect":
            creds = self.config.credentials("weixin")
            if creds.get("token"):
                await self._close_session(session_id)
                return {"session_id": session_id, "status": "succeeded", "message": "微信已绑定。"}
            await self._close_session(session_id)
            return {"session_id": session_id, "status": "failed", "message": "微信提示已绑定，但本地没有凭据。"}
        return self._pending(session, "等待微信确认…")

    async def cancel(self, session_id: str) -> dict[str, Any]:
        await self._close_session(session_id)
        return {"session_id": session_id, "status": "cancelled", "message": "已取消微信连接。"}

    async def _refresh_qr(self, session: WeixinSession) -> None:
        data = await self._post(
            f"{session.base_url}/ilink/bot/get_bot_qrcode?bot_type=3",
            {"local_token_list": []},
            token=None,
            client=session.client,
        )
        session.qrcode_id = str(data.get("qrcode") or "")
        session.qr_url = str(data.get("qrcode_img_content") or session.qrcode_id)
        session.poll_base_url = session.base_url

    async def _post(
        self,
        url: str,
        body: dict[str, Any],
        *,
        token: str | None,
        client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        own = client is None
        client = client or httpx.AsyncClient(timeout=30.0)
        try:
            resp = await client.post(url, json=body, headers=_headers(token))
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict):
                raise WeixinConnectError("微信返回非对象 JSON")
            if int(data.get("ret") or 0) != 0 or int(data.get("errcode") or 0) != 0:
                raise WeixinConnectError(f"微信接口错误: {data.get('errmsg') or data}")
            return data
        finally:
            if own:
                await client.aclose()

    async def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.get(url, params=params, headers=_headers())
            resp.raise_for_status()
            data = resp.json()
            return data if isinstance(data, dict) else {}

    async def _cleanup(self) -> None:
        now = time.monotonic()
        for session_id, session in list(self.sessions.items()):
            if now >= session.deadline:
                await self._close_session(session_id)

    async def _close_session(self, session_id: str) -> None:
        session = self.sessions.pop(session_id, None)
        if session:
            await session.client.aclose()

    @staticmethod
    def _pending(
        session: WeixinSession,
        message: str,
        *,
        challenge: str = "",
        verification_failed: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "session_id": session.id,
            "status": "pending",
            "qr_url": session.qr_url,
            "interval_ms": 2000,
            "expires_at_ms": int((session.created + 600) * 1000),
            "message": message,
        }
        if challenge:
            payload["challenge"] = challenge
            payload["verification_failed"] = verification_failed
        return payload
