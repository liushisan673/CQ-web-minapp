"""企微 HTTP 客户端：access_token 缓存、JSON/multipart/下载、错误码映射。

P0 只提供基础能力，供通讯录与媒体复用；消息发送在 P1 按同一模式追加。

- token 按 ``(base_url, corp_id, app_secret)`` 进程内缓存，提前 60 秒过期；
- ``40014 / 42001 / 42007`` 强制刷新并重试一次；
- 其余错误不自动重试，避免重复写操作。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote, urlparse

import httpx

from cangqing_product.runtime.wecom.errors import (
    TOKEN_INVALID_CODES,
    WecomError,
    map_api_error,
)

logger = logging.getLogger("cangqing_product.runtime.wecom.client")

DEFAULT_BASE_URL = "https://qyapi.weixin.qq.com"
DEFAULT_TIMEOUT_SECONDS = 15.0
_TOKEN_REFRESH_BUFFER_SECONDS = 60.0

#: token 缓存与刷新锁（同一进程内按凭据共享；测试可调用 reset_token_cache 清理）
_TOKEN_CACHE: dict[tuple[str, str, str], tuple[str, float]] = {}
_TOKEN_LOCKS: dict[tuple[str, str, str], asyncio.Lock] = {}


def reset_token_cache() -> None:
    """清空进程内 token 缓存（测试隔离用）。"""
    _TOKEN_CACHE.clear()
    _TOKEN_LOCKS.clear()


def trust_env_from_env() -> bool:
    """是否让 httpx 读取系统/环境代理（默认关闭，避免本机代理劫持企微请求）。

    需要经企业代理访问企微时设置 ``CQ_WECOM_TRUST_ENV=1``。
    """
    raw = os.environ.get("CQ_WECOM_TRUST_ENV", "").strip().lower()
    return raw in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class DownloadResult:
    data: bytes
    content_type: str
    filename: str | None = None


def _parse_filename(content_disposition: str | None) -> str | None:
    if not content_disposition:
        return None
    import re

    encoded = re.search(r"filename\*=UTF-8''([^;]+)", content_disposition, re.IGNORECASE)
    if encoded:
        try:
            return unquote(encoded.group(1))
        except ValueError:
            return encoded.group(1)
    plain = re.search(r'filename="?([^";]+)"?', content_disposition, re.IGNORECASE)
    return plain.group(1).strip() if plain else None


class WecomClient:
    """企微应用凭据客户端（corp_id + app_secret）。"""

    def __init__(
        self,
        corp_id: str,
        app_secret: str,
        *,
        agent_id: int = 0,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        http_client: httpx.AsyncClient | None = None,
        trust_env: bool | None = None,
    ) -> None:
        self.corp_id = str(corp_id or "").strip()
        self.app_secret = str(app_secret or "").strip()
        if not self.corp_id or not self.app_secret:
            raise WecomError(
                "INVALID_REQUEST", "企微应用凭据缺少 corp_id 或 app_secret"
            )
        self.agent_id = int(agent_id or 0)
        self.base_url = str(base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = float(timeout)
        if http_client is not None:
            self._http = http_client
        else:
            use_env_proxy = trust_env_from_env() if trust_env is None else bool(trust_env)
            self._http = httpx.AsyncClient(
                timeout=self.timeout, trust_env=use_env_proxy,
            )
        self._owns_http = http_client is None
        self._cache_key = (self.base_url, self.corp_id, self.app_secret)

    # ------------------------------------------------------------- 生命周期
    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "WecomClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    # --------------------------------------------------------------- token
    def _locked(self) -> asyncio.Lock:
        lock = _TOKEN_LOCKS.get(self._cache_key)
        if lock is None:
            lock = asyncio.Lock()
            _TOKEN_LOCKS[self._cache_key] = lock
        return lock

    def _invalidate_token(self) -> None:
        _TOKEN_CACHE.pop(self._cache_key, None)

    async def get_access_token(self, force_refresh: bool = False) -> str:
        if force_refresh:
            self._invalidate_token()
        cached = _TOKEN_CACHE.get(self._cache_key)
        now = time.monotonic()
        if cached and cached[1] > now + _TOKEN_REFRESH_BUFFER_SECONDS:
            return cached[0]

        async with self._locked():
            # 等锁期间可能已被其他协程刷新
            cached = _TOKEN_CACHE.get(self._cache_key)
            now = time.monotonic()
            if cached and cached[1] > now + _TOKEN_REFRESH_BUFFER_SECONDS:
                return cached[0]
            data = await self._request(
                "GET",
                "/cgi-bin/gettoken",
                params={"corpid": self.corp_id, "corpsecret": self.app_secret},
                with_token=False,
            )
            token = str(data.get("access_token") or "")
            if not token:
                raise WecomError(
                    "WECOM_TOKEN_FAILED",
                    f"获取 access_token 失败：{data.get('errcode', 'unknown')} "
                    f"{data.get('errmsg', '')}".strip(),
                )
            try:
                expires_in = float(data.get("expires_in") or 7200)
            except (TypeError, ValueError):
                expires_in = 7200.0
            _TOKEN_CACHE[self._cache_key] = (token, now + expires_in)
            return token

    # --------------------------------------------------------------- HTTP
    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any | None = None,
        files: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        with_token: bool = True,
        retried: bool = False,
    ) -> dict[str, Any]:
        query = dict(params or {})
        if with_token:
            query["access_token"] = await self.get_access_token()
        try:
            response = await self._http.request(
                method,
                self._url(path),
                params=query,
                json=body,
                files=files,
                data=data,
            )
        except httpx.HTTPError as exc:
            detail = str(exc).strip() or type(exc).__name__
            raise WecomError(
                "WECOM_API_ERROR", f"请求企微接口失败：{detail}"
            ) from exc
        if response.status_code >= 400:
            raise WecomError(
                "WECOM_API_ERROR", f"企微接口返回 HTTP {response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise WecomError("WECOM_API_ERROR", "企微接口返回非 JSON 响应") from exc
        if not isinstance(payload, dict):
            raise WecomError("WECOM_API_ERROR", "企微接口返回结构异常")

        errcode = int(payload.get("errcode") or 0)
        if errcode == 0:
            return payload
        if errcode in TOKEN_INVALID_CODES and not retried:
            self._invalidate_token()
            return await self._request(
                method, path, params=params, body=body, files=files, data=data,
                with_token=with_token, retried=True,
            )
        raise map_api_error(errcode, str(payload.get("errmsg") or ""))

    async def get_json(
        self, path: str, params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self._request("GET", path, params=params)

    async def post_json(
        self, path: str, body: Any, *, params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self._request("POST", path, params=params, body=body)

    async def post_form(
        self,
        path: str,
        *,
        files: dict[str, Any],
        data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST", path, params=params, files=files, data=data
        )

    async def download(
        self, path: str, params: dict[str, Any] | None = None, *, _retried: bool = False,
    ) -> DownloadResult:
        """下载二进制；若返回 JSON 错误体则按 ``errcode`` 抛错并重试一次 token。"""
        query = dict(params or {})
        query["access_token"] = await self.get_access_token(_retried)
        try:
            response = await self._http.get(self._url(path), params=query)
        except httpx.HTTPError as exc:
            raise WecomError("WECOM_API_ERROR", f"下载企微媒体失败：{exc}") from exc
        if response.status_code >= 400:
            raise WecomError(
                "WECOM_API_ERROR", f"下载企微媒体失败：HTTP {response.status_code}"
            )
        content_type = response.headers.get("content-type", "application/octet-stream")
        if "application/json" in content_type or "text/plain" in content_type:
            try:
                payload = response.json()
            except ValueError as exc:
                raise WecomError(
                    "WECOM_API_ERROR", "下载媒体返回非 JSON 错误响应"
                ) from exc
            errcode = int((payload or {}).get("errcode") or 0)
            if errcode in TOKEN_INVALID_CODES and not _retried:
                self._invalidate_token()
                return await self.download(path, params, _retried=True)
            if errcode == 0:
                raise WecomError("WECOM_API_ERROR", "下载媒体返回 JSON 但没有内容")
            raise map_api_error(errcode, str((payload or {}).get("errmsg") or ""))
        content = response.content
        if not content:
            raise WecomError("WECOM_API_ERROR", "下载媒体内容为空")
        return DownloadResult(
            data=content,
            content_type=content_type,
            filename=_parse_filename(response.headers.get("content-disposition")),
        )

    # --------------------------------------------------------------- 工具
    def mask(self, value: str) -> str:
        """日志脱敏辅助（凭据不落日志）。"""
        text = str(value or "")
        if len(text) <= 4:
            return "***"
        return f"{text[:2]}***{text[-2:]}"

    def describe(self) -> dict[str, Any]:
        parsed = urlparse(self.base_url)
        return {
            "corp_id": self.mask(self.corp_id),
            "agent_id": self.agent_id,
            "base_url": f"{parsed.scheme}://{parsed.netloc}",
        }


def quote_query(value: Any) -> str:
    """URL 查询参数编码（供上层拼接官方文档中的特殊路径使用）。"""
    return quote(str(value), safe="")
