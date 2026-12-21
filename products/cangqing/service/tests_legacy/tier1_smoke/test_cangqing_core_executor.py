from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from cangqing_product.runtime.kernel.runner.audit import AuditedModel, make_audit_ctx
from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_core.executor import ApprovalRequested, ExecutionContext
from cangqing_core.schemas import CoreRequest


class FakeRunner:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def run(self, *args, **kwargs):
        self.calls.append(("run", args, kwargs))
        observer = kwargs.get("tool_observer")
        if observer is not None:
            await observer({"phase": "started", "tool": "project.write_file", "args_preview": "{...}"})
            await observer({
                "phase": "finished", "tool": "project.write_file", "args_preview": "{...}",
                "duration_ms": 3, "result": {"ok": True, "path": "交付/报告.md", "size": 12},
            })
        return self.result

    async def resume(self, *args, **kwargs):
        self.calls.append(("resume", args, kwargs))
        return self.result


class Sink:
    def __init__(self):
        self.events = []

    async def emit(self, event_type, data=None):
        self.events.append((event_type, data or {}))

    async def artifact(self, **values):
        self.events.append(("artifact_created", values))


def context(*, resume=None, message="写一份报告"):
    request = CoreRequest.model_validate({
        "tenant_id": "00000000-0000-4000-8000-000000000001",
        "actor": {"type": "user", "id": "alice"},
        "permission_context": {"roles": ["member"]},
        "agent": {
            "id": "cangqing_product.runtime.employee.e_demo",
            "version": "current",
            "prompt_ref": "cangqing://employees/demo/prompt/current",
            "tools": [],
            "capabilities": ["chat"],
        },
        "conversation_id": "session-1",
        "input": {"message": message},
        "metadata": {"employee_id": "emp-1", "project_id": "project-1"},
    })
    return ExecutionContext(
        run_id="run-1",
        request=request,
        cancel_event=asyncio.Event(),
        resume=resume,
    )


@pytest.mark.asyncio
async def test_kernel_result_maps_to_core_message_and_audit_ids():
    result = SimpleNamespace(
        session_id="session-1",
        status="completed",
        final_text="报告已完成",
        interrupts=[],
        event_ids=["evt-1", "evt-2"],
        meta={"turns": 1},
    )
    runner = FakeRunner(result)
    sink = Sink()
    await CangqingKernelExecutor(runner).execute(context(), sink)
    operation, args, kwargs = runner.calls[0]
    assert operation == "run"
    assert args == ("emp-1", "写一份报告")
    assert kwargs["session_id"] == "session-1"
    assert kwargs["project_id"] == "project-1"
    assert kwargs["user_id"] == "alice"
    assert ("model_message", {
        "text": "报告已完成",
        "session_id": "session-1",
        "employee_id": "emp-1",
    }) in sink.events
    finished = [data for kind, data in sink.events if kind == "run_finished"][0]
    assert finished["audit_ids"] == ["evt-1", "evt-2"]
    assert finished["status"] == "completed"


@pytest.mark.asyncio
async def test_tool_events_and_file_artifact_are_emitted_without_full_args():
    result = SimpleNamespace(
        session_id="session-1", status="completed", final_text="已写入",
        interrupts=[], event_ids=[], meta={},
    )

    class Files:
        def append_message(self, *args, **kwargs):
            return None

        def list_files(self, project_id):
            assert project_id == "project-1"
            return [{
                "path": "交付/报告.md", "size": 12, "sha256": "abc123",
                "content_type": "text/markdown",
            }]

    sink = Sink()
    await CangqingKernelExecutor(FakeRunner(result), message_store=Files()).execute(
        context(), sink
    )
    kinds = [kind for kind, _data in sink.events]
    assert "tool_call_started" in kinds
    assert "tool_result" in kinds
    artifact = [data for kind, data in sink.events if kind == "artifact_created"][0]
    assert artifact["path"] == "交付/报告.md"
    assert artifact["sha256"] == "abc123"
    assert "path=%E4%BA%A4%E4%BB%98/%E6%8A%A5%E5%91%8A.md" in artifact["download_url"]
    assert "content" not in artifact


@pytest.mark.asyncio
async def test_executor_cancel_event_cancels_inflight_runner():
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class BlockingRunner(FakeRunner):
        async def run(self, *args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    execution = context()
    sink = Sink()
    executor = CangqingKernelExecutor(BlockingRunner(None))
    task = asyncio.create_task(executor.execute(execution, sink))
    await asyncio.wait_for(started.wait(), timeout=2)
    execution.cancel_event.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_audited_model_cancellation_keeps_cancelled_error():
    class Recorder:
        def emit(self, **kwargs):
            return None

    class BlockingModel:
        provider = "blocking"

        async def ainvoke(self, messages, tools=None):
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    audited = AuditedModel(
        BlockingModel(), make_audit_ctx(Recorder(), "emp-1", "session-1", "web")
    )
    task = asyncio.create_task(audited.ainvoke([{"role": "user", "content": "等"}]))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)


@pytest.mark.asyncio
async def test_model_deltas_include_turn_and_do_not_replace_final_message():
    result = SimpleNamespace(
        session_id="session-1", status="completed", final_text="你好",
        interrupts=[], event_ids=[], meta={},
    )

    class StreamingRunner(FakeRunner):
        async def run(self, *args, **kwargs):
            observer = kwargs["model_observer"]
            await observer({"phase": "start", "turn": 0})
            await observer({"text": "你"})
            await observer({"text": "好"})
            return result

    sink = Sink()
    await CangqingKernelExecutor(StreamingRunner(result)).execute(context(), sink)
    deltas = [data for kind, data in sink.events if kind == "model_delta"]
    assert deltas == [
        {"text": "你", "turn": 1, "session_id": "session-1"},
        {"text": "好", "turn": 1, "session_id": "session-1"},
    ]
    assert ("model_message", {
        "text": "你好", "session_id": "session-1", "employee_id": "emp-1",
    }) in sink.events


@pytest.mark.asyncio
async def test_interrupt_becomes_approval_requested():
    result = SimpleNamespace(
        session_id="session-1",
        status="interrupted",
        final_text=None,
        interrupts=[{"approval_id": "tool-call-1", "tool": "office.write_docx"}],
        event_ids=["evt-1"],
        meta={},
    )
    sink = Sink()
    with pytest.raises(ApprovalRequested) as caught:
        await CangqingKernelExecutor(FakeRunner(result)).execute(context(), sink)
    assert caught.value.approval_id == "tool-call-1"
    assert caught.value.data["session_id"] == "session-1"


@pytest.mark.asyncio
async def test_cancel_event_interrupts_in_flight_runner_and_skips_assistant_message():
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class BlockingRunner(FakeRunner):
        async def run(self, *args, **kwargs):
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            raise AssertionError("blocking runner should not complete")

    class Messages:
        def __init__(self):
            self.rows = []

        def append_message(self, *args, **kwargs):
            self.rows.append(args)

    cancel_event = asyncio.Event()
    ctx = context()
    ctx.cancel_event = cancel_event
    messages = Messages()
    executor = CangqingKernelExecutor(BlockingRunner(None), message_store=messages)
    task = asyncio.create_task(executor.execute(ctx, Sink()))
    await asyncio.wait_for(started.wait(), timeout=2)
    cancel_event.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert cancelled.is_set()
    assert [row[2] for row in messages.rows] == ["写一份报告"]


class PendingRunner(FakeRunner):
    def __init__(self, result, pending):
        super().__init__(result)
        self.pending = pending

    async def pending_interrupts(self, session_id):
        return list(self.pending)


class RecordingMessages:
    def __init__(self):
        self.rows = []

    def append_message(self, *args, **kwargs):
        self.rows.append((args, kwargs))
        return "mid"


@pytest.mark.asyncio
async def test_workspace_reply_confirms_pending_channel_interrupt():
    result = SimpleNamespace(
        session_id="session-1", status="completed", final_text="日程已创建",
        interrupts=[], event_ids=[], meta={},
    )
    pending = [{
        "approval_id": "wecom-mcp:1",
        "tool": "wecom.app-schedule",
        "action": "schedule_create",
        "question": "是否确认执行 wecom.app-schedule（schedule_create）？",
    }]
    runner = PendingRunner(result, pending)
    messages = RecordingMessages()
    await CangqingKernelExecutor(runner, message_store=messages).execute(
        context(message="确认"), Sink(),
    )
    operation, args, kwargs = runner.calls[0]
    assert operation == "resume"
    assert args == ("session-1", "确认")
    assert kwargs["channel"] == "web"
    assert kwargs["user_id"] == "alice"


@pytest.mark.asyncio
async def test_workspace_reply_reminds_pending_confirmation_without_model_run():
    result = SimpleNamespace(
        session_id="session-1", status="completed", final_text="unused",
        interrupts=[], event_ids=[], meta={},
    )
    pending = [{
        "approval_id": "wecom-mcp:1",
        "tool": "wecom.app-schedule",
        "action": "schedule_create",
        "question": "是否确认执行 wecom.app-schedule（schedule_create）？",
    }]
    runner = PendingRunner(result, pending)
    messages = RecordingMessages()
    sink = Sink()
    await CangqingKernelExecutor(runner, message_store=messages).execute(
        context(message="改到明天"), sink,
    )
    assert runner.calls == []
    payloads = [data for kind, data in sink.events if kind == "model_message"]
    assert payloads and "请先回复「确认」" in payloads[0]["text"]
    assert messages.rows[-1][0][1] == "assistant"
    assert "请先回复「确认」" in messages.rows[-1][0][2]


@pytest.mark.asyncio
async def test_resume_maps_decision_to_existing_kernel_protocol():
    result = SimpleNamespace(
        session_id="session-1",
        status="completed",
        final_text="已继续",
        interrupts=[],
        event_ids=[],
        meta={},
    )
    runner = FakeRunner(result)
    resume = {
        "approval_id": "tool-call-1", "decision": "approved", "input": {},
        "actor_id": "bob",
    }
    await CangqingKernelExecutor(runner).execute(context(resume=resume), Sink())
    operation, args, kwargs = runner.calls[0]
    assert operation == "resume"
    assert args == ("session-1", "确认")
    assert kwargs["channel"] == "web"
    assert kwargs["user_id"] == "bob"
