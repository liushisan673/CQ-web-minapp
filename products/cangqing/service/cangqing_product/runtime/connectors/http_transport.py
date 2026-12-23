"""MCP 远程传输：legacy SSE 与 streamable HTTP（G5c）。

两种传输都只做 JSON-RPC 子集（``initialize`` / ``tools/list`` / ``tools/call``）：

- **streamable HTTP**：POST 到 ``url``，响应可能是 ``application/json`` 或
  ``text/event-stream``；服务端在 ``initialize`` 响应头返回 ``Mcp-Session-Id`` 时
  后续请求自动回传。
- **legacy SSE**：先 GET ``url`` 建立事件流，服务端下发
  ``event: endpoint``（消息 POST 地址）后，请求通过 POST 发送，响应从 SSE
  ``event: message`` 回到对应请求 id。

实现依赖 ``httpx``，不引入 MCP SDK，避免把其依赖带进主运行时。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator
from urllib.parse import urljoin

import httpx

from cangqing_product.runtime.connectors.base import ConnectorConfig, ConnectorError

_PROTOCOL_VERSION = "2024-11-05"


async def _iter_sse(response: httpx.Response) -> AsyncIterator[tuple[str, str]]:
    """解析 SSE 事件流，产出 ``(event, data)``。"""
    event = "message"
    data_lines: list[str] = []
    async for raw in response.aiter_lines():
        line = raw.rstrip("\r")
        if not line:
            if data_lines:
                yield event, "\n".join(data_lines)
            event = "message"
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[len("event:") :].strip() or "message"
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].lstrip())
        elif line.startswith("retry:"):
            continue
    if data_lines:
        yield event, "\n".join(data_lines)


def _decode_message(name: str, message: dict[str, Any]) -> Any:
    if message.get("error") is not None:
        raise ConnectorError(f"连接器 {name} 返回错误: {message['error']}")
    return message.get("result")


def _select_response(name: str, payload: Any, req_id: Any) -> Any:
    """从单条/批量 JSON-RPC 响应里挑出当前请求的响应。"""
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict) and item.get("id") == req_id:
                return _decode_message(name, item)
        raise ConnectorError(f"连接器 {name} 未返回请求 {req_id} 的响应")
    if not isinstance(payload, dict):
        raise ConnectorError(f"连接器 {name} 返回格式异常")
    return _decode_message(name, payload)


class _HttpTransportBase:
    """远程传输公共部分：客户端、超时与请求头。"""

    def __init__(self, config: ConnectorConfig) -> None:
        self.config = config
        self.name = config.name
        self.url = (config.url or "").strip()
        if not self.url:
            raise ConnectorError(f"连接器 {self.name} 缺少远程 url")
        if not self.url.lower().startswith(("http://", "https://")):
            raise ConnectorError(f"连接器 {self.name} 的 url 必须是 http(s) 地址")
        self.timeout = float(config.timeout or 30)
        self.headers = {str(k): str(v) for k, v in (config.headers or {}).items()}
        self._client: httpx.AsyncClient | None = None

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                follow_redirects=True,
            )
        return self._client

    async def start(self) -> None:
        self._ensure_client()

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    def alive(self) -> bool:
        if self._client is None:
            return False
        is_closed = getattr(self._client, "is_closed", None)
        return True if is_closed is None else not bool(is_closed)

    async def request(self, payload: dict[str, Any]) -> Any:  # pragma: no cover - 抽象
        raise NotImplementedError

    async def notify(self, payload: dict[str, Any]) -> None:  # pragma: no cover - 抽象
        raise NotImplementedError


class StreamableHttpTransport(_HttpTransportBase):
    """MCP streamable HTTP 传输。"""

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        self.session_id: str | None = None

    def _request_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": _PROTOCOL_VERSION,
            **self.headers,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    async def request(self, payload: dict[str, Any]) -> Any:
        client = self._ensure_client()
        try:
            async with client.stream(
                "POST", self.url, json=payload, headers=self._request_headers()
            ) as response:
                sid = response.headers.get("mcp-session-id")
                if sid:
                    self.session_id = sid
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")[:500]
                    raise ConnectorError(
                        f"连接器 {self.name} HTTP {response.status_code}: {body}"
                    )
                content_type = (response.headers.get("content-type") or "").lower()
                req_id = payload.get("id")
                if "text/event-stream" in content_type:
                    async for _event, data in _iter_sse(response):
                        try:
                            message = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(message, dict) and message.get("id") != req_id:
                            continue
                        return _select_response(self.name, message, req_id)
                    raise ConnectorError(f"连接器 {self.name} 未收到 JSON-RPC 响应")
                body = await response.aread()
                if not body:
                    raise ConnectorError(f"连接器 {self.name} 返回空响应")
                try:
                    message = json.loads(body.decode("utf-8"))
                except json.JSONDecodeError as e:
                    raise ConnectorError(f"连接器 {self.name} 返回非 JSON 响应") from e
                return _select_response(self.name, message, req_id)
        except httpx.TimeoutException as e:
            raise ConnectorError(f"连接器 {self.name} 请求超时") from e
        except httpx.ConnectError as e:
            raise ConnectorError(
                f"连接器 {self.name} 无法连接 {self.url}（请检查地址、端口与防火墙）: {e}"
            ) from e
        except httpx.HTTPError as e:
            raise ConnectorError(f"连接器 {self.name} 请求失败: {e}") from e

    async def notify(self, payload: dict[str, Any]) -> None:
        client = self._ensure_client()
        try:
            response = await client.post(
                self.url, json=payload, headers=self._request_headers()
            )
        except httpx.TimeoutException as e:
            raise ConnectorError(f"连接器 {self.name} 通知超时") from e
        except httpx.ConnectError as e:
            raise ConnectorError(
                f"连接器 {self.name} 无法连接 {self.url}（请检查地址、端口与防火墙）: {e}"
            ) from e
        except httpx.HTTPError as e:
            raise ConnectorError(f"连接器 {self.name} 通知失败: {e}") from e
        sid = response.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        if response.status_code >= 400:
            raise ConnectorError(
                f"连接器 {self.name} 通知失败 HTTP {response.status_code}"
            )


class SseHttpTransport(_HttpTransportBase):
    """MCP legacy HTTP+SSE 传输。"""

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        self._post_url: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._endpoint: asyncio.Future[str] | None = None
        self._pending: dict[Any, asyncio.Future[Any]] = {}
        self._reader: asyncio.Task[None] | None = None
        self._stream_client: httpx.AsyncClient | None = None
        self._error: Exception | None = None

    def alive(self) -> bool:
        if not super().alive():
            return False
        if self._error is not None:
            return False
        reader = self._reader
        return reader is not None and not reader.done()

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._endpoint = self._loop.create_future()
        # SSE 是长连接：读超时交给请求级 wait_for，连接阶段仍受 timeout 约束。
        self._stream_client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout, read=None),
            follow_redirects=True,
        )
        self._reader = asyncio.create_task(self._read_stream())
        try:
            self._post_url = await asyncio.wait_for(self._endpoint, self.timeout)
        except asyncio.TimeoutError as e:
            await self.close()
            raise ConnectorError(f"连接器 {self.name} SSE 握手超时（未收到 endpoint）") from e
        except ConnectorError:
            await self.close()
            raise

    async def _read_stream(self) -> None:
        assert self._stream_client is not None
        try:
            headers = {"Accept": "text/event-stream", **self.headers}
            async with self._stream_client.stream("GET", self.url, headers=headers) as response:
                if response.status_code >= 400:
                    raise ConnectorError(
                        f"连接器 {self.name} SSE 连接失败 HTTP {response.status_code}"
                    )
                async for event, data in _iter_sse(response):
                    if event == "endpoint":
                        endpoint = urljoin(self.url, data.strip())
                        if self._endpoint is not None and not self._endpoint.done():
                            self._endpoint.set_result(endpoint)
                    elif event in ("message", ""):
                        self._dispatch(data)
        except asyncio.CancelledError:
            raise
        except httpx.ConnectError as e:
            self._fail(
                ConnectorError(
                    f"连接器 {self.name} 无法连接 {self.url}（请检查地址、端口与防火墙）: {e}"
                )
            )
        except Exception as e:  # noqa: BLE001 - 统一转成连接器错误
            self._fail(ConnectorError(f"连接器 {self.name} SSE 连接中断: {e}"))

    def _dispatch(self, data: str) -> None:
        try:
            message = json.loads(data)
        except json.JSONDecodeError:
            return
        items = message if isinstance(message, list) else [message]
        for item in items:
            if not isinstance(item, dict):
                continue
            future = self._pending.get(item.get("id"))
            if future is None or future.done():
                continue
            if item.get("error") is not None:
                future.set_exception(
                    ConnectorError(f"连接器 {self.name} 返回错误: {item['error']}")
                )
            else:
                future.set_result(item.get("result"))

    def _fail(self, error: Exception) -> None:
        self._error = error
        if self._endpoint is not None and not self._endpoint.done():
            self._endpoint.set_exception(error)
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(error)
        self._pending.clear()

    async def _post(self, payload: dict[str, Any]) -> None:
        if self._error is not None:
            raise self._error
        if not self._post_url:
            raise ConnectorError(f"连接器 {self.name} 尚未完成 SSE 握手")
        client = self._ensure_client()
        headers = {"Content-Type": "application/json", **self.headers}
        try:
            response = await client.post(self._post_url, json=payload, headers=headers)
        except httpx.TimeoutException as e:
            raise ConnectorError(f"连接器 {self.name} 请求超时") from e
        except httpx.ConnectError as e:
            raise ConnectorError(
                f"连接器 {self.name} 无法连接 {self._post_url}（请检查地址、端口与防火墙）: {e}"
            ) from e
        except httpx.HTTPError as e:
            raise ConnectorError(f"连接器 {self.name} 请求失败: {e}") from e
        if response.status_code >= 400:
            body = response.text[:500]
            raise ConnectorError(
                f"连接器 {self.name} HTTP {response.status_code}: {body}"
            )

    async def request(self, payload: dict[str, Any]) -> Any:
        if self._error is not None:
            raise self._error
        loop = self._loop or asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        req_id = payload.get("id")
        self._pending[req_id] = future
        try:
            await self._post(payload)
            return await asyncio.wait_for(future, self.timeout)
        except asyncio.TimeoutError as e:
            raise ConnectorError(f"连接器 {self.name} 请求超时") from e
        finally:
            self._pending.pop(req_id, None)

    async def notify(self, payload: dict[str, Any]) -> None:
        await self._post(payload)

    async def close(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None:
            reader.cancel()
            try:
                await reader
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - 关闭阶段忽略读取任务异常
                pass
        stream_client, self._stream_client = self._stream_client, None
        if stream_client is not None:
            await stream_client.aclose()
        await super().close()
