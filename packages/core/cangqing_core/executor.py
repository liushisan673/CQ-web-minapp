"""Executor port and deterministic mock implementation."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from cangqing_core.schemas import CoreRequest


@dataclass
class ExecutionContext:
    run_id: str
    request: CoreRequest
    cancel_event: asyncio.Event
    resume: Any = None
    services: dict[str, Any] = field(default_factory=dict)


class EventSink(Protocol):
    async def emit(self, event_type: str, data: dict[str, Any] | None = None) -> None: ...

    async def artifact(
        self,
        *,
        file_id: str,
        path: str | None = None,
        size: int | None = None,
        sha256: str | None = None,
        content_type: str | None = None,
        download_url: str | None = None,
    ) -> None: ...


class Executor(Protocol):
    async def execute(self, context: ExecutionContext, sink: EventSink) -> None:
        """Execute until completion, failure, cancellation or approval.

        Implementations signal approval by raising :class:`ApprovalRequested`.
        They should observe ``context.cancel_event`` at model/tool boundaries.
        """


class ApprovalRequested(Exception):
    def __init__(self, approval_id: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(approval_id)
        self.approval_id = approval_id
        self.data = data or {}


class MockExecutor:
    """Small deterministic executor for API and SSE contract tests."""

    def __init__(self, text: str = "Core mock execution completed") -> None:
        self.text = text

    async def execute(self, context: ExecutionContext, sink: EventSink) -> None:
        await sink.emit("run_started", {"agent_id": context.request.agent.id})
        chunks = [part for part in self.text.split(" ") if part]
        for index, chunk in enumerate(chunks):
            if context.cancel_event.is_set():
                raise asyncio.CancelledError
            await sink.emit("model_delta", {"text": chunk + (" " if index < len(chunks) - 1 else "")})
            await asyncio.sleep(0)
        await sink.emit("model_message", {"text": self.text})
        await sink.emit(
            "run_finished",
            {
                "status": "completed",
                "usage": {"total_tokens": max(1, len(self.text) // 4)},
                "audit_ids": [],
            },
        )


class ApprovalMockExecutor:
    """Emit one approval on first turn and finish after a decision."""

    def __init__(self) -> None:
        self.approval_id = "approval-1"

    async def execute(self, context: ExecutionContext, sink: EventSink) -> None:
        await sink.emit("run_started", {"agent_id": context.request.agent.id})
        if context.resume is None:
            raise ApprovalRequested(
                self.approval_id,
                {"tool": "mock.approval", "message": "需要人工确认"},
            )
        if context.resume.get("decision") == "rejected":
            await sink.emit("run_finished", {"status": "cancelled", "reason": "rejected"})
            return
        text = "approved"
        await sink.emit("model_delta", {"text": text})
        await sink.emit("model_message", {"text": text})
        await sink.emit("run_finished", {"status": "completed"})


def new_run_id() -> str:
    return str(uuid.uuid4())
