"""Core 审批恢复：同一 run 多次中断必须生成不同的 approval_id。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_core.executor import ApprovalRequested, ExecutionContext
from cangqing_core.schemas import CoreRequest


class _Runner:
    def __init__(self, interrupts: list[dict]) -> None:
        self.interrupts = interrupts

    async def run(self, *args, **kwargs):
        return SimpleNamespace(
            session_id="session-1",
            status="interrupted",
            final_text=None,
            interrupts=self.interrupts,
            event_ids=[],
            meta={},
        )


class _Sink:
    async def emit(self, event_type, data=None):
        return None

    async def artifact(self, **values):
        return None


def _context() -> ExecutionContext:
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
        "input": {"message": "创建日程"},
        "metadata": {"employee_id": "emp-1", "project_id": "project-1"},
    })
    return ExecutionContext(
        run_id="run-1",
        request=request,
        cancel_event=asyncio.Event(),
        resume=None,
    )


async def test_missing_approval_id_gets_unique_value_per_interrupt():
    executor = CangqingKernelExecutor(
        _Runner([{"tool": "wecom.app-schedule", "action": "schedule_create"}])
    )
    ids: list[str] = []
    for _ in range(2):
        with pytest.raises(ApprovalRequested) as exc:
            await executor.execute(_context(), _Sink())
        ids.append(exc.value.approval_id)
    assert ids[0] != ids[1]
    assert all(item.startswith("session-1:") for item in ids)
    assert all(not item.endswith(":pending") for item in ids)


async def test_tool_supplied_approval_id_is_preserved():
    executor = CangqingKernelExecutor(
        _Runner([{"approval_id": "wecom-mcp:abc123", "tool": "wecom.app-oa"}])
    )
    with pytest.raises(ApprovalRequested) as exc:
        await executor.execute(_context(), _Sink())
    assert exc.value.approval_id == "wecom-mcp:abc123"
