from __future__ import annotations

import json

import httpx
import pytest

from cangqing_product.bff import create_app

CORE_RUN = {
    "run_id": "run-1",
    "status": "queued",
    "conversation_id": "session-1",
    "created_at": "2026-12-06T00:00:00Z",
}


def _transports(
    *, kernel_status=200, owner="project-1", project_role="member", project_status="active",
    core_calls=None, kernel_calls=None,
):
    async def kernel_handler(request: httpx.Request) -> httpx.Response:
        if kernel_calls is not None:
            kernel_calls.append(request)
        if kernel_status != 200:
            return httpx.Response(kernel_status, json={"detail": "denied"})
        if request.url.path == "/projects/project-1":
            return httpx.Response(
                200, json={"project": {"id": owner, "status": project_status}, "role": project_role},
            )
        return httpx.Response(
            200, json={"session_id": "session-1", "project_id": owner, "items": []}
        )

    async def core_handler(request: httpx.Request) -> httpx.Response:
        if core_calls is not None:
            core_calls.append(request)
        if request.method == "POST" and request.url.path == "/v1/runs":
            body = json.loads(request.content)
            assert body["metadata"]["project_id"] == "project-1"
            return httpx.Response(202, json=CORE_RUN)
        if request.method == "GET" and request.url.path == "/v1/runs/run-1":
            return httpx.Response(200, json=CORE_RUN)
        if request.method == "POST" and request.url.path == "/v1/runs/run-1/steer":
            return httpx.Response(200, json={"status": "queued", "queued": 1})
        if request.method == "POST" and request.url.path == "/v1/runs/run-1/cancel":
            return httpx.Response(200, json={**CORE_RUN, "status": "cancelled"})
        if request.method == "POST" and request.url.path == "/v1/runs/run-1/resume":
            return httpx.Response(202, json={**CORE_RUN, "status": "queued"})
        if request.method == "GET" and request.url.path == "/v1/runs/run-1/artifacts":
            return httpx.Response(200, json={"items": [{
                "file_id": "file-1", "path": "交付/报告.md", "size": 12,
            }]})
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})

    return (
        httpx.MockTransport(core_handler),
        httpx.MockTransport(kernel_handler),
    )


@pytest.fixture
def gateway_identity(monkeypatch):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("AICORE_JWT_SECRET", "test-secret")


@pytest.mark.asyncio
async def test_create_run_checks_session_and_forwards_core(gateway_identity):
    calls = []
    core, kernel = _transports(core_calls=calls)
    app = create_app(
        jwt_secret="test-secret", core_transport=core, kernel_transport=kernel
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1",
                "session_id": "session-1",
                "employee_id": "emp-1",
                "message": "你好",
                "reasoning_effort": "high",
            },
        )
        invalid = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1", "session_id": "session-1",
                "employee_id": "emp-1", "message": "你好",
                "reasoning_effort": "drop-all-tables",
            },
        )
    assert response.status_code == 202
    assert response.json()["run_id"] == "run-1"
    assert invalid.status_code == 422
    assert len(calls) == 1
    core_request = json.loads(calls[0].content)
    assert core_request["metadata"]["reasoning_effort"] == "high"
    assert calls[0].headers["authorization"].startswith("Bearer ")


@pytest.mark.asyncio
async def test_single_mention_overrides_run_employee(gateway_identity):
    calls = []
    core, kernel = _transports(core_calls=calls)
    app = create_app(
        jwt_secret="test-secret", core_transport=core, kernel_transport=kernel
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1",
                "session_id": "session-1",
                "employee_id": "emp-1",
                "message": "@组稿助手 帮我出一套题",
                "mentions": ["emp-2"],
            },
        )
    assert response.status_code == 202, response.text
    core_request = json.loads(calls[0].content)
    assert core_request["metadata"]["employee_id"] == "emp-2"
    assert core_request["agent"]["prompt_ref"].endswith("/employees/emp-2/prompt/current")
    assert core_request["metadata"]["mentions"] == ["emp-2"]


@pytest.mark.asyncio
async def test_team_metadata_is_forwarded_to_core(gateway_identity):
    from cangqing_product.runs import core_event_to_web

    calls = []
    core, kernel = _transports(core_calls=calls)
    app = create_app(jwt_secret="test-secret", core_transport=core, kernel_transport=kernel)
    team = {
        "supervisor_id": "emp-1", "specialist_ids": ["emp-2"],
        "task_specs": [{"title": "审查", "employee_id": "emp-2", "depends_on": []}],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1", "session_id": "session-1",
                "employee_id": "emp-1", "message": "团队任务", "team": team,
            },
        )
    assert response.status_code == 202, response.text
    body = json.loads(calls[0].content)
    assert body["metadata"]["mode"] == "team"
    assert body["metadata"]["team"] == team
    mapped = core_event_to_web({
        "type": "tool_result", "run_id": "run-1", "seq": 4,
        "data": {"tool": "team.orchestration", "team_run": {"id": "team-1", "status": "completed"}},
    })
    assert mapped["type"] == "team_run"
    assert mapped["run"]["id"] == "team-1"


@pytest.mark.asyncio
async def test_team_cancel_and_resume_forward_core(gateway_identity):
    calls = []
    core, kernel = _transports(core_calls=calls)
    app = create_app(jwt_secret="test-secret", core_transport=core, kernel_transport=kernel)
    headers = {"x-cq-user": "alice", "x-cq-role": "member"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        cancelled = await client.post("/api/runs/run-1/cancel", headers=headers, json={"reason": "stop"})
        resumed = await client.post("/api/runs/run-1/resume", headers=headers, json={
            "approval_id": "team-task:task-1", "decision": "approved",
            "input": {"answer": "继续"},
        })
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert resumed.status_code == 200, resumed.text
    assert json.loads(calls[-1].content)["approval_id"] == "team-task:task-1"
    assert all(c.headers["authorization"].startswith("Bearer ") for c in calls)


@pytest.mark.asyncio
async def test_tenant_header_is_forwarded_to_kernel_and_core_jwt(gateway_identity):
    import base64

    from cangqing_product.identity import tenant_uuid

    calls = []
    kernel_calls = []
    core, kernel = _transports(core_calls=calls, kernel_calls=kernel_calls)
    app = create_app(jwt_secret="test-secret", core_transport=core, kernel_transport=kernel)
    headers = {
        "x-cq-user": "alice", "x-cq-role": "member", "x-cq-tenant-id": "tenant-a",
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs", headers=headers,
            json={
                "project_id": "project-1", "session_id": "session-1",
                "employee_id": "emp-1", "message": "你好",
            },
        )
    assert response.status_code == 202, response.text
    assert kernel_calls
    assert all(c.headers["x-cq-tenant-id"] == "tenant-a" for c in kernel_calls)
    token = calls[0].headers["authorization"].removeprefix("Bearer ")
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["tenant_id"] == tenant_uuid("tenant-a")


@pytest.mark.asyncio
@pytest.mark.parametrize("kernel_status", [403, 404])
async def test_create_run_denied_without_kernel_access(gateway_identity, kernel_status):
    calls = []
    core, kernel = _transports(kernel_status=kernel_status, core_calls=calls)
    app = create_app(core_transport=core, kernel_transport=kernel)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1",
                "session_id": "session-1",
                "employee_id": "emp-1",
                "message": "你好",
            },
        )
    assert response.status_code in {403, 404}
    assert calls == []


@pytest.mark.asyncio
async def test_session_must_belong_to_requested_project(gateway_identity):
    core, kernel = _transports(owner="other-project")
    app = create_app(core_transport=core, kernel_transport=kernel)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1",
                "session_id": "session-1",
                "employee_id": "emp-1",
                "message": "你好",
            },
        )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_viewer_cannot_create_run(gateway_identity):
    calls = []
    core, kernel = _transports(project_role="viewer", core_calls=calls)
    app = create_app(core_transport=core, kernel_transport=kernel)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1",
                "session_id": "session-1",
                "employee_id": "emp-1",
                "message": "你好",
            },
        )
    assert response.status_code == 403
    assert calls == []


@pytest.mark.asyncio
async def test_run_steer_checks_session_and_forwards(gateway_identity):
    calls = []
    core, kernel = _transports(core_calls=calls)
    app = create_app(core_transport=core, kernel_transport=kernel)
    headers = {"x-cq-user": "alice", "x-cq-role": "member"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs/run-1/steer", json={"message": "补充要求"}, headers=headers,
        )
        assert calls[-1].url.path == "/v1/runs/run-1/steer"
        assert json.loads(calls[-1].content) == {"message": "补充要求"}
        empty = await client.post(
            "/api/runs/run-1/steer", json={"message": "  "}, headers=headers,
        )
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "queued", "queued": 1}
    assert empty.status_code == 422


@pytest.mark.asyncio
async def test_viewer_cannot_steer_run(gateway_identity):
    calls = []
    core, kernel = _transports(project_role="viewer", core_calls=calls)
    app = create_app(core_transport=core, kernel_transport=kernel)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.post(
            "/api/runs/run-1/steer",
            headers={"x-cq-user": "carol", "x-cq-role": "member"},
            json={"message": "越权补充"},
        )
    assert response.status_code == 403
    assert not any(c.url.path.endswith("/steer") for c in calls)


@pytest.mark.asyncio
async def test_archived_project_blocks_new_work_but_allows_cancel(gateway_identity):
    calls = []
    core, kernel = _transports(project_status="archived", core_calls=calls)
    app = create_app(core_transport=core, kernel_transport=kernel)
    headers = {"x-cq-user": "alice", "x-cq-role": "member"}
    payload = {
        "project_id": "project-1", "session_id": "session-1",
        "employee_id": "emp-1", "message": "继续执行",
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        created = await client.post("/api/runs", headers=headers, json=payload)
        steered = await client.post(
            "/api/runs/run-1/steer", headers=headers, json={"message": "继续"},
        )
        resumed = await client.post(
            "/api/runs/run-1/resume", headers=headers,
            json={"approval_id": "approval-1", "decision": "approved"},
        )
        cancelled = await client.post(
            "/api/runs/run-1/cancel", headers=headers, json={"reason": "stop"},
        )
    assert created.status_code == steered.status_code == resumed.status_code == 409
    assert cancelled.status_code == 200, cancelled.text
    assert not any(c.url.path.endswith(("/steer", "/resume")) for c in calls)
    assert not any(c.method == "POST" and c.url.path == "/v1/runs" for c in calls)
    assert sum(c.url.path == "/v1/runs/run-1/cancel" for c in calls) == 1


@pytest.mark.asyncio
async def test_run_artifacts_checks_session_and_forwards(gateway_identity):
    calls = []
    core, kernel = _transports(core_calls=calls)
    app = create_app(core_transport=core, kernel_transport=kernel)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.get(
            "/api/runs/run-1/artifacts",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["path"] == "交付/报告.md"
    assert calls[-1].url.path == "/v1/runs/run-1/artifacts"


@pytest.mark.asyncio
async def test_gateway_identity_is_required(monkeypatch):
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    app = create_app(jwt_secret="test-secret")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff"
    ) as client:
        response = await client.get("/api/runs/run-1")
    assert response.status_code == 503
