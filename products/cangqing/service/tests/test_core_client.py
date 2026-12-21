from __future__ import annotations

import base64
import json

import httpx
import pytest

from cangqing_product.core_client import CoreAPIError, CoreClient
from cangqing_product.identity import CoreTokenIssuer, tenant_uuid


def _jwt_payload(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def test_tenant_mapping_is_stable_and_valid_uuid():
    assert tenant_uuid("default") == "00000000-0000-4000-8000-000000000001"
    assert tenant_uuid("tenant-a") == tenant_uuid("tenant-a")
    assert tenant_uuid("tenant-a") != tenant_uuid("tenant-b")


def test_token_contains_required_claims():
    token = CoreTokenIssuer("test-secret").issue(
        product_tenant_key="tenant-a", actor_id="alice"
    )
    payload = _jwt_payload(token)
    assert payload["aud"] == "cangqing-core"
    assert payload["tenant_id"] == tenant_uuid("tenant-a")
    assert payload["sub"] == "alice"
    assert "core.run" in payload["scopes"]
    assert payload["exp"] > payload["iat"]


@pytest.mark.asyncio
async def test_create_run_headers_and_error_envelope():
    seen: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/runs":
            return httpx.Response(
                202,
                json={
                    "run_id": "00000000-0000-4000-8000-000000000099",
                    "status": "queued",
                    "created_at": "2026-12-06T00:00:00Z",
                },
            )
        return httpx.Response(
            409,
            headers={"X-Request-Id": "req-1"},
            json={"error": {"code": "idempotency_conflict", "message": "body changed"}},
        )

    transport = httpx.MockTransport(handler)
    async with CoreClient("http://core", token="token", transport=transport) as client:
        result = await client.create_run(
            {"tenant_id": tenant_uuid("default")}, idempotency_key="run-key-1"
        )
        assert result["status"] == "queued"
        assert seen[0].headers["Idempotency-Key"] == "run-key-1"
        assert seen[0].headers["Authorization"] == "Bearer token"
        with pytest.raises(CoreAPIError) as caught:
            await client.resume_run(
                "run-1", approval_id="a1", decision="approved"
            )
    assert caught.value.status_code == 409
    assert caught.value.code == "idempotency_conflict"
    assert caught.value.request_id == "req-1"


@pytest.mark.asyncio
async def test_sse_decodes_events_and_last_event_id():
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Last-Event-ID"] == "7"
        body = (
            "id: 8\nevent: model_delta\ndata: "
            '{"id":"8","type":"model_delta","run_id":"r1","seq":8,'
            '"ts":"2026-12-06T00:00:00Z","data":{"text":"ok"}}\n\n'
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, text=body
        )

    async with CoreClient(
        "http://core", token="token", transport=httpx.MockTransport(handler)
    ) as client:
        events = [event async for event in client.stream_events("r1", last_event_id="7")]
    assert len(events) == 1
    assert events[0]["seq"] == 8
    assert events[0]["data"]["text"] == "ok"
