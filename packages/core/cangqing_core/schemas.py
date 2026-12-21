"""Request and response models matching contracts/openapi/core.yaml."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from uuid import UUID

RunStatus = Literal[
    "queued", "running", "waiting_approval", "completed", "failed", "cancelled"
]
EventType = Literal[
    "run_started",
    "model_delta",
    "model_message",
    "tool_call_started",
    "tool_result",
    "approval_required",
    "artifact_created",
    "run_finished",
    "error",
    "heartbeat",
]


class Actor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["user", "employee", "system", "service"]
    id: str = Field(min_length=1)
    display_name: str | None = None


class ModelPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: Literal["economy", "standard", "premium"] | None = None
    model: str | None = None
    max_turns: int | None = Field(default=None, ge=1)


class AgentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(
        pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
    )
    version: str = Field(min_length=1)
    prompt_ref: str = Field(min_length=1)
    model_policy: ModelPolicy | None = None
    tools: list[str]
    skills: list[str] = Field(default_factory=list)
    knowledge: list[str] = Field(default_factory=list)
    capabilities: list[str]
    handoff_schema: str | None = None


class ToolSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tokens: int | None = Field(default=None, ge=1)
    max_tool_calls: int | None = Field(default=None, ge=1)
    max_seconds: int | None = Field(default=None, ge=1)


class CoreInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str | None = None
    task: dict[str, Any] | None = None

    @model_validator(mode="after")
    def exactly_one_input(self) -> "CoreInput":
        if (self.message is None) == (self.task is None):
            raise ValueError("message or task is required")
        if self.message is not None and not self.message.strip():
            raise ValueError("message must not be blank")
        return self


class CoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: UUID
    actor: Actor
    permission_context: dict[str, Any]
    agent: AgentSpec
    conversation_id: str | None = None
    input: CoreInput
    tools: ToolSelection | None = None
    budget: Budget | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: str = Field(min_length=1)
    decision: Literal["approved", "rejected"]
    input: dict[str, Any] | None = None


class SteerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=32768)


class SteerResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["queued", "idle"]
    queued: int = Field(ge=0)


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = None


class ErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorResponse(BaseModel):
    error: ErrorDetail


class RunAccepted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: RunStatus
    created_at: datetime
    events_url: str | None = None


class RunStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    status: RunStatus
    created_at: datetime
    conversation_id: str | None = None
    approval_id: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    audit_ids: list[str] = Field(default_factory=list)
    error: ErrorDetail | None = None


class CoreEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    type: EventType
    run_id: str
    seq: int = Field(ge=0)
    ts: datetime
    data: dict[str, Any]


class Artifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_id: str
    path: str | None = None
    size: int | None = Field(default=None, ge=0)
    sha256: str | None = None
    content_type: str | None = None
    download_url: str | None = None
