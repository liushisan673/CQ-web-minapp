"""MCP 连接器（M2 / G5c，只读）。

支持三种传输：

- ``stdio``：启动外部 server 子进程，newline-delimited JSON-RPC；
- ``sse``：远程 MCP server 的 legacy HTTP+SSE 传输；
- ``http``：远程 MCP server 的 streamable HTTP 传输。

这里只实现 MCP 客户端所需的 JSON-RPC 子集，避免把 MCP SDK/其依赖
（例如新版 starlette）带进主运行时：

- ``initialize`` → ``notifications/initialized``；
- ``tools/list`` / ``tools/call``；
- 调用前只读白名单 + 每分钟调用配额；
- 30s 超时、stderr 排空、退出清理。

Windows 注意：产品服务 W9 进程内运行时使用 SelectorEventLoop（psycopg async
要求），该事件循环不支持 ``asyncio.create_subprocess_exec``。因此 stdio 提供
线程 + 阻塞 ``subprocess.Popen`` 的兜底传输，保证真实 MCP 连接器在控制台
运行的服务里也能启动，而不只是在 pytest 的 Proactor 循环里可用。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import threading
from typing import Any, Protocol

from cangqing_product.runtime.connectors import quota
from cangqing_product.runtime.connectors.base import (
    ConnectorConfig,
    ConnectorError,
    ConnectorTool,
    QuotaExceeded,
    ReadOnlyViolation,
    is_read_only_tool,
    normalize_transport,
)
from cangqing_product.runtime.connectors.http_transport import (
    SseHttpTransport,
    StreamableHttpTransport,
)

_PROTOCOL_VERSION = "2024-11-05"


class _StdioTransport(Protocol):
    """MCP stdio 传输抽象（asyncio 子进程 / 线程阻塞子进程两种实现）。"""

    async def write(self, data: bytes) -> None: ...

    async def readline(self) -> bytes: ...

    async def close(self) -> None: ...

    def stderr_tail(self) -> bytes: ...


class _AsyncSubprocessTransport:
    """asyncio 原生子进程传输（Linux/macOS 与 Windows Proactor 循环）。"""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc
        self._stderr_tail = b""
        self._eof = False
        self._stderr_task = asyncio.create_task(self._drain_stderr())

    @classmethod
    async def start(
        cls, command: str, args: list[str], cwd: str | None, env: dict[str, str]
    ) -> "_AsyncSubprocessTransport":
        proc = await asyncio.create_subprocess_exec(
            command,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
        )
        return cls(proc)

    async def write(self, data: bytes) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(data)
        await self._proc.stdin.drain()

    async def readline(self) -> bytes:
        assert self._proc.stdout is not None
        line = await self._proc.stdout.readline()
        if not line:
            self._eof = True
        return line

    async def close(self) -> None:
        try:
            self._proc.terminate()
            await asyncio.wait_for(self._proc.wait(), timeout=5)
        except Exception:  # noqa: BLE001 - 关闭失败不阻断上层
            try:
                self._proc.kill()
            except Exception:  # noqa: BLE001
                pass
        self._stderr_task.cancel()
        try:
            await self._stderr_task
        except (Exception, asyncio.CancelledError):  # noqa: BLE001 - 主动取消属预期
            pass

    def alive(self) -> bool:
        return self._proc.returncode is None and not self._eof

    def stderr_tail(self) -> bytes:
        return self._stderr_tail

    async def _drain_stderr(self) -> None:
        assert self._proc.stderr is not None
        while True:
            chunk = await self._proc.stderr.readline()
            if not chunk:
                return
            self._stderr_tail = (self._stderr_tail + chunk)[-4000:]


class _ThreadSubprocessTransport:
    """线程 + 阻塞 Popen 传输（Windows SelectorEventLoop 兜底）。"""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._proc = proc
        self._loop = asyncio.get_running_loop()
        self._stdout_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._stderr_tail = b""
        self._eof = False
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    @classmethod
    async def start(
        cls, command: str, args: list[str], cwd: str | None, env: dict[str, str]
    ) -> "_ThreadSubprocessTransport":
        def _spawn() -> subprocess.Popen[bytes]:
            return subprocess.Popen(
                [command, *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env=env,
                bufsize=0,
            )

        proc = await asyncio.to_thread(_spawn)
        return cls(proc)

    async def write(self, data: bytes) -> None:
        def _write() -> None:
            assert self._proc.stdin is not None
            self._proc.stdin.write(data)
            self._proc.stdin.flush()

        await asyncio.to_thread(_write)

    async def readline(self) -> bytes:
        if self._eof:
            return b""
        line = await self._stdout_queue.get()
        if line is None:
            self._eof = True
            return b""
        return line

    async def close(self) -> None:
        try:
            await asyncio.to_thread(self._proc.terminate)
            await asyncio.wait_for(asyncio.to_thread(self._proc.wait), timeout=5)
        except Exception:  # noqa: BLE001 - 关闭失败不阻断上层
            try:
                await asyncio.to_thread(self._proc.kill)
            except Exception:  # noqa: BLE001
                pass
        for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass

    def alive(self) -> bool:
        try:
            return self._proc.poll() is None and not self._eof
        except Exception:  # noqa: BLE001
            return False

    def stderr_tail(self) -> bytes:
        return self._stderr_tail

    def _read_stdout(self) -> None:
        assert self._proc.stdout is not None
        try:
            for line in iter(self._proc.stdout.readline, b""):
                self._put(line)
        except Exception:  # noqa: BLE001 - 管道关闭时退出读取线程
            pass
        finally:
            self._put(None)

    def _read_stderr(self) -> None:
        assert self._proc.stderr is not None
        try:
            for chunk in iter(self._proc.stderr.readline, b""):
                self._stderr_tail = (self._stderr_tail + chunk)[-4000:]
        except Exception:  # noqa: BLE001 - stderr 读取失败不影响协议
            pass

    def _put(self, value: bytes | None) -> None:
        try:
            self._loop.call_soon_threadsafe(self._stdout_queue.put_nowait, value)
        except RuntimeError:
            # 事件循环已关闭（服务退出），丢弃即可。
            pass


class McpConnector:
    def __init__(self, config: ConnectorConfig, timeout: float = 30.0) -> None:
        self.config = config
        self.name = config.name
        self.timeout = float(getattr(config, "timeout", timeout) or timeout)
        self.transport = normalize_transport(getattr(config, "transport", "stdio"))
        self.calls_per_minute = quota.normalize_limit(
            getattr(config, "calls_per_minute", None)
        )
        self._transport: _StdioTransport | None = None
        self._http: Any | None = None
        self._lock = asyncio.Lock()
        self._io_lock = asyncio.Lock()
        self._next_id = 0

    @property
    def quota_key(self) -> str:
        target = self.config.url or self.config.command or self.name
        return f"{self.name}|{target}"

    def quota_remaining(self) -> int:
        return quota.remaining(self.quota_key, self.calls_per_minute)

    def is_alive(self) -> bool:
        """连接存活判定：stdio 看进程/断流，HTTP 看客户端与 SSE 读流状态。"""
        if self._transport is not None:
            alive_fn = getattr(self._transport, "alive", None)
            return bool(alive_fn()) if callable(alive_fn) else True
        if self._http is not None:
            alive_fn = getattr(self._http, "alive", None)
            return bool(alive_fn()) if callable(alive_fn) else True
        return False

    def force_close_sync(self) -> None:
        """跨事件循环/退出兜底：不 await 直接终止子进程与释放引用。"""
        transport, self._transport = self._transport, None
        http, self._http = self._http, None
        if transport is not None:
            proc = getattr(transport, "_proc", None)
            if proc is not None:
                try:
                    if getattr(proc, "returncode", None) is None:
                        kill = getattr(proc, "kill", None)
                        if callable(kill):
                            result = kill()
                            if hasattr(result, "__await__"):
                                with contextlib.suppress(Exception):
                                    result.close()  # type: ignore[union-attr]
                except Exception:  # noqa: BLE001
                    pass
            for stream in (
                getattr(proc, "stdin", None),
                getattr(proc, "stdout", None),
                getattr(proc, "stderr", None),
            ):
                close = getattr(stream, "close", None)
                if callable(close):
                    with contextlib.suppress(Exception):
                        close()
            inner_transport = getattr(proc, "_transport", None)
            inner_close = getattr(inner_transport, "close", None)
            if callable(inner_close):
                with contextlib.suppress(Exception):
                    inner_close()
        if http is not None:
            client = getattr(http, "_client", None)
            if client is not None and not getattr(client, "is_closed", True):
                # 无法同步 await aclose；标记关闭避免后续误用，连接由 GC 回收
                with contextlib.suppress(Exception):
                    http._client = None

    async def connect(self) -> None:
        async with self._lock:
            if self._transport is not None and not self.is_alive():
                old, self._transport = self._transport, None
                with contextlib.suppress(Exception):
                    await old.close()
            if self._http is not None and not self.is_alive():
                old_http, self._http = self._http, None
                with contextlib.suppress(Exception):
                    await old_http.close()
            if self._transport is not None or self._http is not None:
                return
            if self.transport in ("sse", "http"):
                await self._connect_http()
                return
            env = dict(os.environ)
            env.update(self.config.env)
            try:
                try:
                    transport = await _AsyncSubprocessTransport.start(
                        self.config.command, self.config.args, self.config.cwd, env
                    )
                except NotImplementedError:
                    # Windows SelectorEventLoop 不支持 asyncio 子进程。
                    transport = await _ThreadSubprocessTransport.start(
                        self.config.command, self.config.args, self.config.cwd, env
                    )
            except Exception as e:  # noqa: BLE001
                raise ConnectorError(f"连接器 {self.name} 启动失败: {e}") from e
            self._transport = transport
            try:
                await self._initialize()
            except Exception:
                self._transport = None
                await transport.close()
                raise

    async def _connect_http(self) -> None:
        try:
            http = (
                SseHttpTransport(self.config)
                if self.transport == "sse"
                else StreamableHttpTransport(self.config)
            )
            await http.start()
        except ConnectorError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ConnectorError(f"连接器 {self.name} 连接失败: {e}") from e
        self._http = http
        try:
            await self._initialize()
        except Exception:
            self._http = None
            await http.close()
            raise

    async def _initialize(self) -> None:
        await self._request(
            "initialize",
            {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "cangqing-connector", "version": "0.3.0"},
            },
        )
        await self._notify("notifications/initialized", {})

    async def list_tools(self) -> list[ConnectorTool]:
        await self.connect()
        result = await self._request("tools/list", {})
        tools = []
        for tool in (result or {}).get("tools", []) or []:
            tools.append(
                ConnectorTool(
                    name=str(tool.get("name") or ""),
                    description=str(tool.get("description") or ""),
                    input_schema=dict(tool.get("inputSchema") or tool.get("input_schema") or {}),
                )
            )
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if not is_read_only_tool(name):
            raise ReadOnlyViolation(f"连接器只读白名单拒绝工具: {name}")
        allowed, retry_after = quota.consume(self.quota_key, self.calls_per_minute)
        if not allowed:
            raise QuotaExceeded(
                f"连接器 {self.name} 调用超出配额（{self.calls_per_minute} 次/分钟），"
                f"请 {retry_after} 秒后重试"
            )
        await self.connect()
        result = await self._request("tools/call", {"name": name, "arguments": arguments or {}})
        if not isinstance(result, dict):
            raise ConnectorError(f"连接器 {self.name} 工具 {name} 返回格式异常")
        texts = [str(item.get("text")) for item in result.get("content", []) or [] if "text" in item]
        joined = "\n".join(texts)
        if result.get("isError"):
            detail = joined[:800] or "unknown error"
            raise ConnectorError(f"连接器 {self.name} 工具 {name} 返回错误: {detail}")
        structured = result.get("structuredContent")
        if structured is not None:
            return _normalize_result(structured)
        try:
            return _normalize_result(json.loads(joined)) if joined else None
        except json.JSONDecodeError:
            return joined

    async def close(self) -> None:
        async with self._lock:
            transport, self._transport = self._transport, None
            http, self._http = self._http, None
            if transport is not None:
                await transport.close()
            if http is not None:
                await http.close()

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if self._http is not None:
            await self._http.notify(payload)
            return
        await self._write(payload)

    async def _request(self, method: str, params: dict[str, Any]) -> Any:
        self._next_id += 1
        req_id = self._next_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        if self._http is not None:
            try:
                return await self._http.request(payload)
            except ConnectorError:
                raise
            except Exception as e:  # noqa: BLE001
                raise ConnectorError(f"连接器 {self.name} {method} 失败: {e}") from e
        if self._transport is None:
            raise ConnectorError(f"连接器 {self.name} 未启动")
        # stdio 通道按请求串行，避免并发 Run 响应串线（docs/88 §5.6/§6.4）
        async with self._io_lock:
            if self._transport is None:
                raise ConnectorError(f"连接器 {self.name} 未启动")
            await self._write(payload)
            try:
                while True:
                    line = await asyncio.wait_for(
                        self._transport.readline(), timeout=self.timeout
                    )
                    if not line:
                        tail = self._transport.stderr_tail().decode("utf-8", "replace")[-500:]
                        raise ConnectorError(
                            f"连接器 {self.name} 进程退出（{method}）；stderr: {tail}"
                        )
                    try:
                        message = json.loads(line.decode("utf-8"))
                    except json.JSONDecodeError:
                        continue  # 日志/空行不是 JSON-RPC
                    if message.get("id") != req_id:
                        continue  # 通知或旧响应
                    if message.get("error") is not None:
                        raise ConnectorError(
                            f"连接器 {self.name} {method} 错误: {message['error']}"
                        )
                    return message.get("result")
            except asyncio.TimeoutError as e:
                raise ConnectorError(f"连接器 {self.name} {method} 超时") from e

    async def _write(self, payload: dict[str, Any]) -> None:
        if self._transport is None:
            raise ConnectorError(f"连接器 {self.name} 未启动")
        await self._transport.write(
            (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        )


def _normalize_result(value: Any) -> Any:
    """FastMCP 会把返回 JSON 包成 ``{"result": "<json string>"}``；这里展开一层。"""
    if isinstance(value, dict) and set(value) == {"result"}:
        inner = value["result"]
        if isinstance(inner, str):
            try:
                return _normalize_result(json.loads(inner))
            except json.JSONDecodeError:
                return inner
        return _normalize_result(inner)
    return value
