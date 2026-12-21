"""流式 chunk 聚合：文本/tool_calls/usage 的拼装规则。

对应 nanobot ``chat_stream`` 的 accumulator 行为：工具名清洗后需要还原，
tool_calls 的 id/name/arguments 会分散在多个 chunk 里。
"""

from __future__ import annotations

import asyncio

import pytest

from cangqing_product.runtime.kernel.llm.openai_compatible import (
    OpenAICompatibleModel,
    _StreamAccumulator,
    _text_of,
)


@pytest.mark.asyncio
async def test_ainvoke_passes_observer_as_keyword(monkeypatch):
    model = OpenAICompatibleModel(
        base_url="http://127.0.0.1:1/v1", api_key="test", model="fake",
    )
    calls = []

    async def fake_stream_once(payload, headers, reverse, **kwargs):
        calls.append(kwargs)
        from cangqing_product.runtime.kernel.llm import ModelReply
        return ModelReply(text="ok", model="fake")

    monkeypatch.setattr(model, "_stream_once", fake_stream_once)
    observer = object()
    assert (await model.ainvoke_with_observer([{"role": "user", "content": "hi"}], [], observer)).text == "ok"
    assert calls == [{"observer": observer}]


def test_stream_accumulates_text_and_usage():
    acc = _StreamAccumulator({})
    acc.add({"choices": [{"delta": {"content": "你"}, "finish_reason": None}]})
    acc.add({"choices": [{"delta": {"content": "好"}, "finish_reason": "stop"}]})
    # 最后一个 chunk 通常 choices 为空、只带 usage
    acc.add(
        {
            "choices": [],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        }
    )
    assert acc.completed is True
    reply = acc.finish("deepseek-chat")
    assert reply.text == "你好"
    assert reply.tool_calls == []
    assert reply.usage["total_tokens"] == 12
    assert reply.model == "deepseek-chat"


def test_stream_accumulates_tool_call_arguments_across_chunks():
    acc = _StreamAccumulator({"erpnext_search": "erpnext.search"})
    acc.add(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call-1",
                                "function": {
                                    "name": "erpnext_search",
                                    "arguments": '{"doc',
                                },
                            }
                        ]
                    }
                }
            ]
        }
    )
    acc.add(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": 'type":"Customer"}'}}
                        ]
                    }
                }
            ]
        }
    )
    acc.add({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
    assert acc.completed is True

    reply = acc.finish("m")
    assert len(reply.tool_calls) == 1
    call = reply.tool_calls[0]
    assert call.id == "call-1"
    assert call.name == "erpnext.search"
    assert call.args == {"doctype": "Customer"}


def test_stream_missing_tool_id_gets_generated():
    acc = _StreamAccumulator({})
    acc.add(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "function": {"name": "kb.search", "arguments": "{}"},
                            }
                        ]
                    }
                }
            ]
        }
    )
    reply = acc.finish("m")
    assert reply.tool_calls[0].id


def test_text_of_skips_thinking_blocks():
    assert _text_of([{"type": "text", "text": "正文"}, {"type": "thinking", "text": "思考"}]) == "正文"
    assert _text_of("纯文本") == "纯文本"
    assert _text_of(None) == ""


class _StreamResponse:
    headers = {"content-type": "text/event-stream"}

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def aiter_lines(self):
        for line in self._lines:
            yield line


@pytest.mark.asyncio
async def test_stream_observer_receives_ordered_deltas_and_preserves_reply():
    model = OpenAICompatibleModel(base_url="http://model.test/v1", model="test")
    response = _StreamResponse([
        'data: {"choices":[{"delta":{"content":"你"},"finish_reason":null}]}',
        'data: {"choices":[{"delta":{"content":"好"},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ])
    deltas: list[str] = []

    async def observer(event):
        deltas.append(event["text"])

    reply = await model._consume_stream(response, {}, observer)
    assert deltas == ["你", "好"]
    assert reply.text == "你好"


@pytest.mark.asyncio
async def test_stream_observer_failure_does_not_break_model_stream():
    model = OpenAICompatibleModel(base_url="http://model.test/v1", model="test")
    response = _StreamResponse([
        'data: {"choices":[{"delta":{"content":"完整"},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ])

    async def observer(_event):
        raise RuntimeError("sink unavailable")

    reply = await model._consume_stream(response, {}, observer)
    assert reply.text == "完整"


@pytest.mark.asyncio
async def test_cancelling_stream_closes_http_connection():
    """取消模型任务必须退出 httpx 上下文并断开到供应商的请求。"""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    disconnected = threading.Event()
    started = threading.Event()
    closing = threading.Event()

    class SlowStreamHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("content-length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"start"}}]}\n\n')
            self.wfile.flush()
            started.set()
            try:
                while not closing.is_set():
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    threading.Event().wait(0.05)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                disconnected.set()
                self.close_connection = True

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowStreamHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    model = OpenAICompatibleModel(
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        model="test", timeout=5,
    )
    task = asyncio.create_task(model.ainvoke([{"role": "user", "content": "hi"}]))
    try:
        assert await asyncio.to_thread(started.wait, 5), "测试模型未开始响应"
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(disconnected.wait, 5), "取消后模型 HTTP 连接未断开"
    finally:
        closing.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
