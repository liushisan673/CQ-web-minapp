"""Cross-package contract test; exercises real Core JWT and HTTP schemas."""

from __future__ import annotations

import httpx
import pytest

from cangqing_core.app import create_app
from cangqing_product.core_client import CoreClient
from cangqing_product.identity import CoreTokenIssuer
from cangqing_product.runs import ChatRunRequest

pytest.importorskip("cangqing_core")


@pytest.mark.asyncio
async def test_product_client_runs_against_real_core():
    app = create_app(auth_secret="integration-secret", heartbeat_seconds=0.02)
    transport = httpx.ASGITransport(app=app)
    token = CoreTokenIssuer("integration-secret").issue(
        product_tenant_key="default", actor_id="alice"
    )
    async with CoreClient("http://core", token=token, transport=transport) as client:
        request = ChatRunRequest(
            employee_id="research-assistant",
            message="你好，Core",
            actor_id="alice",
            project_id="project-1",
            session_id="session-1",
        ).to_core()
        run = await client.create_run(request, idempotency_key="integration-key-1")
        assert run["status"] == "queued"
        events = [event async for event in client.stream_events(run["run_id"])]
        assert events[0]["type"] == "run_started"
        assert events[-1]["type"] == "run_finished"
        final = await client.get_run(run["run_id"])
        assert final["status"] == "completed"
        artifacts = await client.artifacts(run["run_id"])
        assert artifacts == {"items": []}
    await app.state.store.close()
