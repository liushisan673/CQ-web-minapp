"""OpenAI 兼容模型接入（苍擎自研模型管理的运行时实现）。

支持任意 OpenAI 兼容端点：DeepSeek / OpenAI / Moonshot / 智谱 / 百炼 /
硅基流动 / Ollama / vLLM / 私有网关。配置由 ``ModelConfigStore`` 从
``llm_provider`` 表读取，不再读取 nanobot config。

工具名出站前按 ``^[a-zA-Z0-9_-]+$`` 清洗（DeepSeek 等厂商要求），
入站再还原为场景包里的点分工具名。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from typing import Any

import httpx

from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall, ToolSpec
from cangqing_product.runtime.observability.metrics import (
    metrics_mark_model_first_delta,
    metrics_mark_model_request_sent,
)

_RETRY = "抱歉，刚才处理出错了，请稍后重试。"
_TOOL_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")

#: 进程内按 (事件循环, base_url, timeout 配置) 复用 httpx.AsyncClient
#: API Key 仍随每次请求头携带；不同超时/端点的连接配置互不混用。
_MODEL_HTTP_CLIENTS: dict[tuple[Any, ...], tuple[Any, httpx.AsyncClient]] = {}


def _timeout_key(timeout: httpx.Timeout) -> tuple[Any, ...]:
    return (
        timeout.connect,
        timeout.read,
        timeout.write,
        timeout.pool,
    )


def get_model_http_client(base_url: str, timeout: httpx.Timeout) -> httpx.AsyncClient:
    """获取进程内共享模型 HTTP 客户端（供多轮模型调用复用连接）。"""
    loop = asyncio.get_running_loop()
    key = (id(loop), str(base_url or ""), *_timeout_key(timeout))
    cached = _MODEL_HTTP_CLIENTS.get(key)
    if cached is not None and cached[0] is loop and not cached[1].is_closed:
        return cached[1]
    client = httpx.AsyncClient(timeout=timeout)
    _MODEL_HTTP_CLIENTS[key] = (loop, client)
    # 清理已关闭事件循环遗留的缓存引用（无法再 await 关闭，交给 GC）
    for old_key, (old_loop, _old_client) in list(_MODEL_HTTP_CLIENTS.items()):
        if old_key == key:
            continue
        if old_loop is not loop and getattr(old_loop, "is_closed", lambda: False)():
            _MODEL_HTTP_CLIENTS.pop(old_key, None)
    return client


async def close_model_http_clients() -> None:
    """服务关闭/测试清理：统一释放本进程缓存的模型 HTTP 客户端。"""
    entries = list(_MODEL_HTTP_CLIENTS.values())
    _MODEL_HTTP_CLIENTS.clear()
    for _loop, client in entries:
        try:
            await client.aclose()
        except Exception:  # noqa: BLE001 - 关闭失败不阻断服务退出
            pass


def reset_model_http_clients() -> None:
    """测试辅助：丢弃共享客户端缓存（不 await 关闭）。"""
    _MODEL_HTTP_CLIENTS.clear()

#: 流式响应两个 chunk 之间的最大空闲秒数（对齐 nanobot 默认 90s）。
#: 与“整包超时”不同：只要模型还在持续吐 token，长回答不会被打断。
STREAM_IDLE_TIMEOUT_ENV = "CQ_LLM_STREAM_IDLE_TIMEOUT"
DEFAULT_STREAM_IDLE_TIMEOUT = 90.0
MAX_STREAM_IDLE_TIMEOUT = 3600.0
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def _float_env(name: str, default: float, maximum: float | None = None) -> float:
    """读取正数环境变量；非法值回退默认，超过上限时截断。"""
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    return min(value, maximum) if maximum is not None else value


class _StreamStalled(Exception):
    """流式响应长时间没有新 chunk（空闲超时）。"""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"stream idle for {seconds:g}s")
        self.seconds = seconds


class _StreamInterrupted(Exception):
    """连接结束但没有收到 finish_reason / [DONE]。"""

    def __init__(self, partial: bool) -> None:
        super().__init__("stream interrupted")
        self.partial = partial


class _RetryableStatus(Exception):
    """可重试的 HTTP 状态（429/5xx）。"""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"http {status}")
        self.status = status
        self.detail = detail


def _text_of(value: Any) -> str:
    """提取 delta.content；部分厂商（Mistral 等）返回内容块数组。"""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for block in value:
            if not isinstance(block, dict):
                continue
            if block.get("type") not in (None, "text"):
                continue  # 跳过 thinking 等内容块，只取正文
            if isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return ""


def _wire_name(name: str) -> str:
    """把 crm.customer_search 转成 crm_customer_search（厂商函数名约束）。"""
    cleaned = _TOOL_NAME_RE.sub("_", name).strip("_")
    return cleaned or "tool"


def _messages_payload(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把内核 LangGraph 内部消息格式转成 OpenAI chat 格式。

    内部 assistant 记录的是 ``{"id","name","args"}``；OpenAI 要求
    ``tool_calls[].function.name/arguments``。不转换时，第一次工具调用后
    第二次请求会被厂商以 422/400 拒绝。
    """
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")
        if role == "assistant" and msg.get("tool_calls"):
            calls = []
            for tc in msg["tool_calls"]:
                fn = tc.get("function") or {}
                name = str(fn.get("name") or tc.get("name") or "tool")
                args = fn.get("arguments", tc.get("args", {}))
                if not isinstance(args, str):
                    args = json.dumps(args, ensure_ascii=False)
                calls.append(
                    {
                        "id": str(tc.get("id") or ""),
                        "type": "function",
                        "function": {"name": _wire_name(name), "arguments": args},
                    }
                )
            out.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": calls,
                }
            )
        elif role == "tool":
            out.append(
                {
                    **msg,
                    "name": _wire_name(str(msg.get("name") or "tool")),
                    "content": str(msg.get("content") or ""),
                }
            )
        else:
            out.append(msg)
    return out


class OpenAICompatibleModel:  # pragma: no cover - 真实端点由控制台模型管理测试
    """httpx 直调 OpenAI 兼容 chat completions（异步）。"""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        *,
        provider_label: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("CQ_LLM_BASE_URL", "")).rstrip("/")
        if not self.base_url:
            raise ValueError("openai_compatible 需要 CQ_LLM_BASE_URL")
        self.api_key = api_key if api_key is not None else os.environ.get("CQ_LLM_API_KEY", "EMPTY")
        self.model = model or os.environ.get("CQ_LLM_MODEL", "")
        self.timeout = float(timeout or os.environ.get("CQ_LLM_TIMEOUT", "120"))
        self.stream_idle_timeout = _float_env(
            STREAM_IDLE_TIMEOUT_ENV, DEFAULT_STREAM_IDLE_TIMEOUT, MAX_STREAM_IDLE_TIMEOUT
        )
        #: 端点是否支持 stream_options.include_usage（400 时自动降级一次）
        self._stream_usage = True
        self.provider = provider_label or "openai_compatible"
        self.temperature = temperature
        self.max_tokens = max_tokens
        if not self.model:
            raise ValueError("openai_compatible 需要 CQ_LLM_MODEL")

    def _tools_payload(
        self, tools: list[ToolSpec] | None
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        payload: list[dict[str, Any]] = []
        reverse: dict[str, str] = {}
        seen_names: set[str] = set()
        for t in tools or []:
            # 工具 Schema 去重：同一工具名只发送一次（Active Tools 已保证唯一，双保险）
            if t.name in seen_names:
                continue
            seen_names.add(t.name)
            wire = _wire_name(t.name)
            # 极少数情况下两个工具会清洗成同名；保持确定性后缀。
            if wire in reverse:
                wire = f"{wire}_{len(reverse)}"
            reverse[wire] = t.name
            payload.append(
                {
                    "type": "function",
                    "function": {
                        "name": wire,
                        "description": t.description,
                        "parameters": t.parameters or {"type": "object", "properties": {}},
                    },
                }
            )
        return payload, reverse

    def _build_payload(
        self, messages: list[dict[str, Any]], tools: list[ToolSpec] | None
    ) -> tuple[dict[str, Any], dict[str, str]]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _messages_payload(messages),
        }
        tool_payload, reverse = self._tools_payload(tools)
        if tool_payload:
            payload["tools"] = tool_payload
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        from cangqing_product.runtime.kernel.llm.reasoning import current_reasoning_effort

        effort = current_reasoning_effort()
        if effort:
            payload["reasoning_effort"] = effort
        return payload, reverse

    async def ainvoke(
        self, messages: list[dict[str, Any]], tools: list[ToolSpec] | None = None
    ) -> ModelReply:
        return await self.ainvoke_with_observer(messages, tools, None)

    async def ainvoke_with_observer(
        self, messages: list[dict[str, Any]], tools: list[ToolSpec] | None,
        observer: Any | None,
    ) -> ModelReply:
        """流式调用 chat completions，聚合成一次完整回复。

        与 nanobot 一致：``stream=True`` 逐 chunk 接收，``stream_idle_timeout``
        只约束两个 chunk 之间的空闲时间，因此长回答不会被整包超时打断；
        连接中断/429/5xx 且尚未产出内容时重试，最多 3 次。
        """
        payload, reverse = self._build_payload(messages, tools)
        headers = {"Authorization": f"Bearer {self.api_key or 'EMPTY'}"}
        last_error = ""
        for attempt in range(3):
            try:
                return await self._stream_once(payload, headers, reverse, observer=observer)
            except _StreamStalled as exc:
                # 空闲超时不重试：重试只会让用户再等一轮
                raise RuntimeError(
                    f"模型流式响应超过 {exc.seconds:.0f}s 没有新内容，已中断；"
                    "可能是上下文过大或服务繁忙，请重试"
                ) from exc
            except _StreamInterrupted as exc:
                if exc.partial:
                    raise RuntimeError("模型流式响应中断（已收到部分内容），请重试") from exc
                last_error = "流式响应提前结束"
            except httpx.TimeoutException as exc:
                last_error = f"连接超时：{type(exc).__name__}"
            except httpx.TransportError as exc:
                last_error = f"连接失败：{type(exc).__name__} {exc}".strip()
            except _RetryableStatus as exc:
                last_error = f"接口返回 {exc.status}：{exc.detail or '无错误详情'}"
            if attempt < 2:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            break
        raise RuntimeError(f"模型请求失败：{last_error or '未知错误'}")

    async def _stream_once(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
        reverse: dict[str, str],
        *,
        allow_usage_fallback: bool = True,
        observer: Any | None = None,
    ) -> ModelReply:
        body = dict(payload)
        body["stream"] = True
        if self._stream_usage:
            body["stream_options"] = {"include_usage": True}
        # read 略大于空闲上限；真正的空闲判定由逐行 wait_for 完成
        timeout = httpx.Timeout(
            self.timeout,
            connect=min(30.0, self.timeout),
            read=self.stream_idle_timeout + 5.0,
            write=min(30.0, self.timeout),
            pool=min(30.0, self.timeout),
        )
        client = get_model_http_client(self.base_url, timeout)
        metrics_mark_model_request_sent()
        async with client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            json=body,
            headers={**headers, "Accept": "text/event-stream"},
        ) as resp:
            if resp.status_code >= 400:
                detail = (
                    (await resp.aread())
                    .decode("utf-8", "replace")
                    .strip()
                    .replace("\n", " ")[:300]
                )
                if (
                    resp.status_code == 400
                    and allow_usage_fallback
                    and self._stream_usage
                    and "stream_options" in detail
                ):
                    # 少数私有网关不认 stream_options：去掉后重试一次
                    self._stream_usage = False
                    return await self._stream_once(
                        payload, headers, reverse, allow_usage_fallback=False,
                        observer=observer,
                    )
                if resp.status_code in _RETRYABLE_STATUS:
                    raise _RetryableStatus(resp.status_code, detail)
                raise RuntimeError(
                    f"模型接口返回 {resp.status_code}：{detail or '无错误详情'}"
                )
            return await self._consume_stream(resp, reverse, observer)

    async def _consume_stream(
        self, resp: Any, reverse: dict[str, str], observer: Any | None = None
    ) -> ModelReply:
        content_type = (resp.headers.get("content-type") or "").lower()
        if "text/event-stream" not in content_type:
            # 端点忽略了 stream=True（少数代理），按整包 JSON 解析
            raw = await resp.aread()
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except ValueError as exc:
                raise RuntimeError("模型接口返回了非流式响应（无法解析为 JSON）") from exc
            reply = self._reply_from_json(data, reverse)
            metrics_mark_model_first_delta(
                "content" if (reply.text or not reply.tool_calls) else "tool_call"
            )
            return reply

        acc = _StreamAccumulator(reverse, observer)
        first_delta_reported = False
        lines = resp.aiter_lines()
        while True:
            try:
                line = await asyncio.wait_for(
                    lines.__anext__(), timeout=self.stream_idle_timeout
                )
            except StopAsyncIteration:
                break
            except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
                raise _StreamStalled(self.stream_idle_timeout) from exc
            line = line.strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                continue
            data_text = line[5:].strip()
            if data_text == "[DONE]":
                acc.completed = True
                break
            try:
                chunk = json.loads(data_text)
            except ValueError as exc:
                raise RuntimeError(f"模型流式响应解析失败：{data_text[:80]}") from exc
            if isinstance(chunk, dict):
                before = len(acc.text_deltas)
                acc.add(chunk)
                if not first_delta_reported and acc.last_delta_kinds:
                    # First Model Delta：模型请求发出 → 首个模型 delta（含隐藏思考）
                    metrics_mark_model_first_delta(acc.last_delta_kinds[0])
                    first_delta_reported = True
                if observer is not None:
                    for delta_text in acc.text_deltas[before:]:
                        try:
                            observed = observer({"text": delta_text})
                            if asyncio.iscoroutine(observed):
                                await observed
                        except Exception:  # noqa: BLE001 - 观测失败不影响模型流
                            pass
        if not acc.completed:
            raise _StreamInterrupted(partial=acc.has_output())
        return acc.finish(self.model)

    def _reply_from_json(
        self, data: dict[str, Any], reverse: dict[str, str]
    ) -> ModelReply:
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("模型接口返回缺少 choices")
        message = choices[0].get("message") or {}
        raw_calls = message.get("tool_calls") or []
        tool_calls = []
        for index, tc in enumerate(raw_calls):
            fn = tc.get("function") or {}
            wire = str(fn.get("name") or "tool")
            tool_calls.append(
                ToolCall(
                    id=str(tc.get("id") or f"call_{index}"),
                    name=reverse.get(wire, wire),
                    args=_parse_args(fn.get("arguments")),
                )
            )
        usage = {k: v for k, v in (data.get("usage") or {}).items() if isinstance(v, int)}
        reasoning = (
            message.get("reasoning_content")
            or message.get("reasoning")
            or message.get("thinking")
        )
        return ModelReply(
            text=message.get("content"),
            tool_calls=tool_calls,
            model=self.model,
            usage=usage,
            reasoning=reasoning if isinstance(reasoning, str) else None,
        )


class _StreamAccumulator:
    """把 OpenAI 流式 chunk 聚合成一次完整 ModelReply（含 tool_calls 拼接）。"""

    def __init__(self, reverse: dict[str, str], observer: Any | None = None) -> None:
        self._reverse = reverse
        self._observer = observer
        self._text: list[str] = []
        self._reasoning: list[str] = []
        self._calls: dict[int, dict[str, str]] = {}
        self._usage: dict[str, int] = {}
        self.text_deltas: list[str] = []
        self.last_delta_kinds: list[str] = []
        self.completed = False

    def _call(self, index: int) -> dict[str, str]:
        return self._calls.setdefault(index, {"id": "", "name": "", "arguments": ""})

    def add(self, chunk: dict[str, Any]) -> None:
        self.last_delta_kinds = []
        usage = chunk.get("usage")
        if isinstance(usage, dict):
            self._usage = {k: v for k, v in usage.items() if isinstance(v, int)}
        choices = chunk.get("choices") or []
        if not choices:
            return
        choice = choices[0] or {}
        if choice.get("finish_reason"):
            self.completed = True
        delta = choice.get("delta") or {}
        text = _text_of(delta.get("content"))
        if text:
            self._text.append(text)
            self.text_deltas.append(text)
            self.last_delta_kinds.append("content")
        # DeepSeek-R1/V3.2 思考字段；部分厂商用 reasoning / thinking。
        reasoning = (
            delta.get("reasoning_content")
            or delta.get("reasoning")
            or delta.get("thinking")
        )
        if isinstance(reasoning, str) and reasoning:
            self._reasoning.append(reasoning)
            self.last_delta_kinds.append("reasoning")
        for idx, tc in enumerate(delta.get("tool_calls") or []):
            if not isinstance(tc, dict):
                continue
            index = tc.get("index")
            buf = self._call(index if isinstance(index, int) else idx)
            if tc.get("id"):
                buf["id"] = str(tc["id"])
            fn = tc.get("function") or {}
            if isinstance(fn, dict):
                if fn.get("name"):
                    buf["name"] = str(fn["name"])
                if fn.get("arguments"):
                    buf["arguments"] += str(fn["arguments"])
            self.last_delta_kinds.append("tool_call")
        # 旧版 function_call 字段（非 tool_calls）
        legacy = delta.get("function_call")
        if isinstance(legacy, dict):
            buf = self._call(0)
            if legacy.get("name"):
                buf["name"] = str(legacy["name"])
            if legacy.get("arguments"):
                buf["arguments"] += str(legacy["arguments"])
            self.last_delta_kinds.append("tool_call")

    def has_output(self) -> bool:
        return bool(self._text or self._calls)

    def finish(self, model_name: str) -> ModelReply:
        tool_calls = []
        for index in sorted(self._calls):
            buf = self._calls[index]
            wire = buf["name"] or "tool"
            tool_calls.append(
                ToolCall(
                    id=buf["id"] or f"call_{index}_{uuid.uuid4().hex[:6]}",
                    name=self._reverse.get(wire, wire),
                    args=_parse_args(buf["arguments"]),
                )
            )
        return ModelReply(
            text="".join(self._text) or None,
            tool_calls=tool_calls,
            model=model_name,
            usage=dict(self._usage),
            reasoning="".join(self._reasoning) or None,
        )


def _parse_args(raw: Any) -> dict[str, Any]:
    import json

    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return {"_raw": str(raw)}
