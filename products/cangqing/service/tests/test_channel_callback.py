"""渠道回调通用接入规范：验签/解析 → 回执 → 后台处理（docs/85 §17）。"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping

import httpx
import pytest
from fastapi import FastAPI

from cangqing_product.runtime.channels import callback as cb


class _DemoHandler(cb.ChannelCallbackHandler):
    channel = "demo"

    def __init__(self, *, fail_status: int | None = None) -> None:
        self.fail_status = fail_status
        self.processed: list[dict[str, Any]] = []

    async def handle_request(
        self,
        method: str,
        params: Mapping[str, Any],
        raw_body: str = "",
        headers: Mapping[str, str] | None = None,
    ) -> cb.CallbackResponse:
        if self.fail_status is not None:
            raise cb.CallbackError("bad signature", self.fail_status)
        if method == "GET":
            return cb.CallbackResponse(body=f"echo:{params.get('echostr', '')}")
        parsed = {"text": raw_body, "query": dict(params)}

        async def process() -> dict[str, Any]:
            self.processed.append(parsed)
            return {"accepted": True}

        return cb.CallbackResponse(body="success", background=process())


@pytest.fixture
def demo_handler(monkeypatch):
    handler = _DemoHandler()
    app = FastAPI()
    cb.register_callback_routes(app)
    monkeypatch.setitem(cb._CALLBACK_FACTORIES, "demo", lambda tenant: handler)
    return app, handler


@pytest.mark.asyncio
async def test_generic_callback_verify_event_and_background(demo_handler):
    app, handler = demo_handler
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://cb") as client:
        verified = await client.get(
            "/channels/demo/callback", params={"echostr": "abc"}
        )
        assert verified.status_code == 200
        assert verified.text == "echo:abc"

        ack = await client.post("/channels/demo/callback?k=v", content=b"hello")
        assert ack.status_code == 200
        assert ack.text == "success"
        for _ in range(50):
            if handler.processed:
                break
            await asyncio.sleep(0.01)
        assert handler.processed == [{"text": "hello", "query": {"k": "v"}}]


@pytest.mark.asyncio
async def test_generic_callback_unknown_unconfigured_and_error(demo_handler, monkeypatch):
    app, handler = demo_handler
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://cb") as client:
        unknown = await client.post("/channels/unknown/callback", content=b"x")
        assert unknown.status_code == 404

        monkeypatch.setitem(cb._CALLBACK_FACTORIES, "off", lambda tenant: None)
        unconfigured = await client.get("/channels/off/callback")
        assert unconfigured.status_code == 503

        handler.fail_status = 403
        denied = await client.post("/channels/demo/callback", content=b"x")
        assert denied.status_code == 403
        assert denied.text == "bad signature"
