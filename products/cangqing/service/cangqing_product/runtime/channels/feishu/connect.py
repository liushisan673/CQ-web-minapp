"""飞书 / Lark 设备码扫码授权（参照 nanobot registration API）。

流程：init → begin 拿 device_code + verification_uri_complete
→ 前端展示二维码 → poll；成功后拿到 client_id/client_secret 并加密保存。
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from cangqing_product.runtime.channels.config import ChannelConfigStore

ACCOUNTS = {
    "feishu": "https://accounts.feishu.cn",
    "lark": "https://accounts.larksuite.com",
}
PATH = "/oauth/v1/app/registration"


class FeishuConnectError(Exception):
    pass


@dataclass
class FeishuSession:
    id: str
    device_code: str
    qr_url: str
    domain: str
    interval: int
    created: float
    deadline: float


class FeishuConnect:
    channel_name = "feishu"

    def __init__(self, config: ChannelConfigStore) -> None:
        self.config = config
        self.sessions: dict[str, FeishuSession] = {}

    async def close(self) -> None:
        self.sessions.clear()

    async def start(self, *, force: bool = False, domain: str = "feishu", **_: Any) -> dict[str, Any]:
        self._cleanup()
        domain = "lark" if str(domain).lower() == "lark" else "feishu"
        creds = self.config.credentials("feishu")
        if creds.get("app_id") and not force:
            return {"session_id": "", "status": "succeeded", "message": "飞书已连接。", "domain": creds.get("domain", domain)}
        base = ACCOUNTS[domain]
        init = await self._post(base, {"action": "init"})
        methods = init.get("supported_auth_methods") or []
        if "client_secret" not in methods:
            raise FeishuConnectError(f"飞书注册不支持 client_secret，支持方式: {methods}")
        data = await self._post(
            base,
            {
                "action": "begin",
                "archetype": "PersonalAgent",
                "auth_method": "client_secret",
                "request_user_info": "open_id",
            },
        )
        device_code = str(data.get("device_code") or "")
        qr_url = str(data.get("verification_uri_complete") or "")
        if not device_code or not qr_url:
            raise FeishuConnectError(f"飞书未返回授权码: {data}")
        parsed = urlsplit(qr_url)
        if parsed.scheme == "https" and parsed.path == "/page/launcher":
            qr_url = urlunsplit(parsed._replace(path="/page/cli"))
        interval = int(data.get("interval") or 5)
        expire = int(data.get("expires_in") or data.get("expire_in") or 600)
        session_id = secrets.token_urlsafe(18)
        self.sessions[session_id] = FeishuSession(
            id=session_id,
            device_code=device_code,
            qr_url=qr_url,
            domain=domain,
            interval=interval,
            created=time.time(),
            deadline=time.monotonic() + max(60, expire),
        )
        return self._pending(self.sessions[session_id], "请用飞书扫码授权。")

    async def poll(self, session_id: str, **_: Any) -> dict[str, Any]:
        self._cleanup()
        session = self.sessions.get(session_id)
        if session is None:
            return {"session_id": session_id, "status": "expired", "message": "授权已过期，请重新发起。"}
        try:
            data = await self._post(
                ACCOUNTS[session.domain],
                {"action": "poll", "device_code": session.device_code, "tp": "ob_app"},
            )
        except Exception:  # noqa: BLE001 - 网络抖动保持 pending
            return self._pending(session, "等待飞书授权…")
        domain = "lark" if (data.get("user_info") or {}).get("tenant_brand") == "lark" else session.domain
        if data.get("client_id") and data.get("client_secret"):
            creds = self.config.credentials("feishu")
            creds.update(
                {
                    "app_id": str(data["client_id"]),
                    "app_secret": str(data["client_secret"]),
                    "domain": domain,
                }
            )
            self.config.upsert("feishu", enabled=True, credentials=creds)
            self.sessions.pop(session_id, None)
            return {
                "session_id": session_id,
                "status": "succeeded",
                "message": "飞书已连接。",
                "domain": domain,
                "app_id": str(data["client_id"]),
            }
        if data.get("error") in ("access_denied", "expired_token"):
            self.sessions.pop(session_id, None)
            return {"session_id": session_id, "status": "failed", "message": "飞书授权被取消或已过期。"}
        return self._pending(session, "等待飞书授权…")

    async def cancel(self, session_id: str) -> dict[str, Any]:
        self.sessions.pop(session_id, None)
        return {"session_id": session_id, "status": "cancelled", "message": "已取消飞书连接。"}

    async def _post(self, base: str, data: dict[str, str]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{base}{PATH}",
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            try:
                parsed = resp.json()
            except ValueError:
                resp.raise_for_status()
                return {}
        return parsed if isinstance(parsed, dict) else {}

    def _cleanup(self) -> None:
        now = time.monotonic()
        for session_id, session in list(self.sessions.items()):
            if now >= session.deadline:
                self.sessions.pop(session_id, None)

    @staticmethod
    def _pending(session: FeishuSession, message: str) -> dict[str, Any]:
        return {
            "session_id": session.id,
            "status": "pending",
            "qr_url": session.qr_url,
            "domain": session.domain,
            "interval_ms": max(2000, session.interval * 1000),
            "expires_at_ms": int((session.created + 600) * 1000),
            "message": message,
        }
