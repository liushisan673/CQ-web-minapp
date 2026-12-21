"""P0-A 性能观测与基准测试：埋点、计数、导出与开关回归。"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from cangqing_product.bff import create_app
from cangqing_product.core_client import CoreClient
from cangqing_product.identity import CoreTokenIssuer
from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply
from cangqing_product.runtime.kernel.llm.openai_compatible import OpenAICompatibleModel
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.observability.metrics import (
    RunMetrics,
    current_metrics,
    metrics_add_timing,
    metrics_inc,
    reset_current_metrics,
    set_current_metrics,
    wall_now_ms,
)
from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_product.runtime.storage.db import Database
from cangqing_core.app import create_app as create_core_app

FIXTURE = Path(__file__).resolve().parents[1] / "tests_legacy" / "fixtures" / "contract-reviewer"


class _StreamResponse:
    headers = {"content-type": "text/event-stream"}

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class StreamingTestModel:
    provider = "perf-stream-test"

    async def ainvoke(self, messages, tools=None):
        return await self.ainvoke_with_observer(messages, tools, None)

    async def ainvoke_with_observer(self, messages, tools=None, observer=None):
        from cangqing_product.runtime.observability.metrics import (
            metrics_mark_model_first_delta,
            metrics_mark_model_request_sent,
        )

        metrics_mark_model_request_sent()
        await asyncio.sleep(0.003)
        # 隐藏思考先到：First Model Delta 应记 reasoning，且不推送给前端正文
        metrics_mark_model_first_delta("reasoning")
        await asyncio.sleep(0.003)
        metrics_mark_model_first_delta("content")
        if observer is not None:
            for piece in ("你", "好"):
                observed = observer({"text": piece})
                if inspect.isawaitable(observed):
                    await observed
        return ModelReply(
            text="你好",
            model=self.provider,
            usage={"prompt_tokens": 12, "completion_tokens": 2},
        )


@pytest.fixture(autouse=True)
def _reset_metrics_context():
    token = set_current_metrics(None)
    yield
    reset_current_metrics(token)


def test_metrics_can_be_disabled(monkeypatch):
    monkeypatch.setenv("CQ_PERF_METRICS_ENABLED", "0")
    metrics = RunMetrics.from_request(SimpleNamespace(
        run_id="r1",
        request=SimpleNamespace(metadata={"_perf": {"request_received_ms": 1}}, conversation_id="s1"),
    ))
    assert metrics is None
    # 关闭时所有模块级埋点均为空操作
    metrics_inc("x")
    metrics_add_timing("y", 3.0)
    assert current_metrics() is None


def test_db_query_and_transaction_counters(tmp_path):
    db = Database(f"sqlite:///{tmp_path}/metrics-db.db")
    db.init()
    metrics = RunMetrics(run_id="run-db", tenant_id="default")
    token = set_current_metrics(metrics)
    try:
        db.query("SELECT 1")
        db.execute("CREATE TABLE t_metrics (id INTEGER PRIMARY KEY, v TEXT)")
        with db.transaction():
            db.execute("INSERT INTO t_metrics (v) VALUES (?)", ("a",))
        with pytest.raises(RuntimeError):
            with db.transaction():
                db.execute("INSERT INTO t_metrics (v) VALUES (?)", ("b",))
                raise RuntimeError("rollback")
        db.query("SELECT v FROM t_metrics")
    finally:
        reset_current_metrics(token)
    assert metrics.db["queries"] >= 2
    assert metrics.db["executes"] >= 3
    assert metrics.db["transactions"] == 2
    assert metrics.db["duration_ms"] >= 0
    rows = db.query("SELECT v FROM t_metrics")
    assert rows == [("a",)]
    db.close()


@pytest.mark.asyncio
async def test_first_model_delta_counts_hidden_reasoning_chunk():
    metrics = RunMetrics(run_id="run-delta")
    token = set_current_metrics(metrics)
    try:
        metrics.begin_model_call()
        model = OpenAICompatibleModel(base_url="http://model.test/v1", model="test")
        response = _StreamResponse([
            'data: {"choices":[{"delta":{"reasoning_content":"思考"},"finish_reason":null}]}',
            'data: {"choices":[{"delta":{"content":"正文"},"finish_reason":"stop"}]}',
            "data: [DONE]",
        ])
        from cangqing_product.runtime.observability.metrics import (
            metrics_mark_model_request_sent,
        )

        metrics_mark_model_request_sent()
        reply = await model._consume_stream(response, {}, None)
        snapshot = metrics.snapshot(outcome="completed")
    finally:
        reset_current_metrics(token)
    assert reply.text == "正文"
    assert metrics.model["first_delta_kind"] == "reasoning"
    assert metrics.model["first_delta_ms"] is not None
    assert snapshot["timings_ms"]["first_model_delta"] >= 0


@pytest.mark.asyncio
async def test_executor_metrics_written_to_trace_meta_and_structured_log(
    tmp_path, monkeypatch, caplog,
):
    monkeypatch.setenv("CQ_PERF_METRICS_ENABLED", "1")
    monkeypatch.setenv("CQ_PERF_METRICS_TRACE_META", "1")
    monkeypatch.setenv("CQ_PERF_METRICS_LOG", "1")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database(f"sqlite:///{tmp_path}/metrics-e2e.db")
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db, data_root=tmp_path / "data")
    project = projects.create(
        name="P0A 指标项目", employee_id="contract-reviewer", owner_id="alice",
    )
    session = projects.create_session(project["id"], "alice")
    runner = KernelRunner(db, model=StreamingTestModel(), tenant_id="default")
    app = create_core_app(
        auth_secret="metrics-secret",
        executor=CangqingKernelExecutor(runner, message_store=projects),
        heartbeat_seconds=0.05,
    )
    token = CoreTokenIssuer("metrics-secret").issue(
        product_tenant_key="default", actor_id="alice",
    )
    caplog.set_level(logging.INFO, logger="cangqing_product.runtime.observability.metrics")
    try:
        transport = httpx.ASGITransport(app=app)
        async with CoreClient("http://core", token=token, transport=transport) as client:
            request = {
                "tenant_id": "00000000-0000-4000-8000-000000000001",
                "actor": {"type": "user", "id": "alice"},
                "permission_context": {"roles": ["member"]},
                "agent": {
                    "id": "cangqing.employee.e_contract_reviewer_x",
                    "version": "current",
                    "prompt_ref": "cangqing://employees/contract-reviewer/prompt/current",
                    "tools": [],
                    "capabilities": ["cangqing.web.chat"],
                },
                "conversation_id": session["session_id"],
                "input": {"message": "你好，这是一条机密正文"},
                "metadata": {
                    "product": "cangqing",
                    "employee_id": "contract-reviewer",
                    "project_id": project["id"],
                    "session_id": session["session_id"],
                    "_perf": {
                        "request_received_ms": wall_now_ms() - 15,
                        "auth_duration_ms": 2.5,
                        "session_load_duration_ms": 3.5,
                    },
                },
            }
            run = await client.create_run(request, idempotency_key="metrics-e2e-key")
            events = [event async for event in client.stream_events(run["run_id"])]
            assert events[-1]["type"] == "run_finished"
            assert any(
                event["type"] == "model_delta" and event["data"].get("text")
                for event in events
            )
            # 终态返回后指标汇总异步完成于同一收尾函数，短暂轮询等待 meta 落库
            rows = []
            for _ in range(50):
                rows = db.query(
                    "SELECT meta, status FROM run_trace WHERE run_id = ?",
                    (run["run_id"],),
                )
                if rows and json.loads(rows[0][0]).get("perf"):
                    break
                await asyncio.sleep(0.02)
            assert rows, "run_trace 未落库"
            meta = json.loads(rows[0][0])
            perf = meta.get("perf")
            assert perf and perf["outcome"] == "completed"
            timings = perf["timings_ms"]
            for key in (
                "auth_duration", "session_load_duration", "runtime_prepare_duration",
                "tool_discovery_duration", "tool_injection_duration",
                "planning_duration", "prompt_build_duration",
                "model_request_duration", "first_model_delta", "user_visible_ttft",
                "generation_duration", "persistence_duration", "total_latency",
            ):
                assert key in timings, f"缺少阶段指标 {key}: {timings}"
            assert perf["model"]["calls"] == 1
            assert perf["model"]["first_delta_kind"] == "reasoning"
            assert perf["model"]["prompt_tokens"] == 12
            assert perf["model"]["output_tokens"] == 2
            assert perf["db"]["queries"] > 0
            assert perf["tools"]["injected"] >= 1
            assert perf["tools"]["schema_chars"] > 0
            assert perf["tools"]["schema_tokens_est"] > 0
            assert perf["anchors"]["request_received_source"] == "bff"
            assert perf["counters"]["tool_calls"] == 0
            # 不泄露正文/凭据
            dumped = json.dumps(perf, ensure_ascii=False)
            assert "机密正文" not in dumped
            assert "api_key" not in dumped.lower()
        log_lines = [
            record.getMessage() for record in caplog.records
            if record.getMessage().startswith("cq.perf.run ")
        ]
        assert log_lines
        logged = json.loads(log_lines[-1].split(" ", 1)[1])
        assert logged["run_id"] == run["run_id"]
        assert "机密正文" not in log_lines[-1]
    finally:
        await app.state.store.close()
        await runner.aclose()
        db.close()


@pytest.mark.asyncio
async def test_bff_passes_request_timing_metadata_and_hides_when_disabled(
    monkeypatch,
):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_PERF_METRICS_ENABLED", "1")
    captured: list[dict] = []

    async def kernel_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/projects/project-1":
            return httpx.Response(200, json={
                "project": {"id": "project-1", "status": "active"}, "role": "member",
            })
        return httpx.Response(200, json={
            "session_id": "session-1", "project_id": "project-1", "items": [],
        })

    async def core_handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(202, json={
            "run_id": "run-1", "status": "queued",
            "conversation_id": "session-1", "created_at": "2026-12-06T00:00:00Z",
        })

    app = create_app(
        jwt_secret="test-secret",
        core_transport=httpx.MockTransport(core_handler),
        kernel_transport=httpx.MockTransport(kernel_handler),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff",
    ) as client:
        response = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1", "session_id": "session-1",
                "employee_id": "emp-1", "message": "你好",
            },
        )
        assert response.status_code == 202
        assert response.headers.get("X-CQ-Request-Received-Ms")
        perf = captured[0]["metadata"]["_perf"]
        assert perf["request_received_ms"] > 0
        assert perf["auth_duration_ms"] >= 0
        assert perf["session_load_duration_ms"] >= 0

        monkeypatch.setenv("CQ_PERF_METRICS_ENABLED", "0")
        response2 = await client.post(
            "/api/runs",
            headers={"x-cq-user": "alice", "x-cq-role": "member"},
            json={
                "project_id": "project-1", "session_id": "session-1",
                "employee_id": "emp-1", "message": "你好",
            },
        )
        assert response2.status_code == 202
        assert "_perf" not in captured[1]["metadata"]
