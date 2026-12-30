"""Map Cangqing web chat onto the generic Core run contract."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from cangqing_product.identity import DEFAULT_GLOBAL_TENANT, tenant_uuid


def _default_chat_max_turns() -> int:
    """Web 会话默认模型调用轮次上限；与 ``CQ_MAX_TURNS`` 硬上限保持一致。"""
    raw = str(os.environ.get("CQ_MAX_TURNS", "") or "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return 30


@dataclass(frozen=True)
class ChatRunRequest:
    employee_id: str
    message: str
    actor_id: str
    project_id: str
    session_id: str | None = None
    tenant_key: str = "default"
    display_name: str | None = None
    roles: tuple[str, ...] = ("member",)
    data_scope: dict[str, Any] = field(default_factory=dict)
    client_type: str = "web"
    max_turns: int = field(default_factory=_default_chat_max_turns)
    reasoning_effort: str | None = None
    team: dict[str, Any] | None = None
    mentions: list[str] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)

    @property
    def agent_id(self) -> str:
        """Return an OpenAPI-safe, collision-resistant AgentSpec ID."""

        slug = re.sub(r"[^a-z0-9_]+", "_", self.employee_id.lower()).strip("_")
        slug = re.sub(r"_+", "_", slug)[:48] or "employee"
        digest = hashlib.sha256(self.employee_id.encode("utf-8")).hexdigest()[:12]
        return f"cangqing.employee.e_{slug}_{digest}"

    def to_core(self) -> dict[str, Any]:
        if not self.employee_id or not self.message.strip():
            raise ValueError("employee_id and message are required")
        tenant_id = (
            self.tenant_key
            if self.tenant_key == DEFAULT_GLOBAL_TENANT
            else tenant_uuid(self.tenant_key)
        )
        scope = dict(self.data_scope)
        if self.project_id:
            scope.setdefault("project_ids", [self.project_id])
        return {
            "tenant_id": tenant_id,
            "actor": {
                "type": "user",
                "id": self.actor_id,
                **({"display_name": self.display_name} if self.display_name else {}),
            },
            "permission_context": {
                "roles": list(self.roles),
                "data_scope": scope,
            },
            "agent": {
                "id": self.agent_id,
                "version": "current",
                "prompt_ref": f"cangqing://employees/{self.employee_id}/prompt/current",
                "model_policy": {"tier": "standard", "max_turns": self.max_turns},
                "tools": [],
                "capabilities": ["cangqing.web.chat"],
            },
            **({"conversation_id": self.session_id} if self.session_id else {}),
            "input": {"message": self.message},
            "metadata": {
                "product": "cangqing",
                "source": "web.chat",
                "client_type": self.client_type,
                **({"project_id": self.project_id} if self.project_id else {}),
                "employee_id": self.employee_id,
                "session_id": self.session_id,
                **({"mentions": list(self.mentions)} if self.mentions else {}),
                **({"attachments": list(self.attachments)} if self.attachments else {}),
                **({"reasoning_effort": self.reasoning_effort} if self.reasoning_effort else {}),
                **({"mode": "team", "team": self.team} if self.team else {}),
            },
        }


def team_config_from_request(request: Any) -> dict[str, Any]:
    """Validate and return the team plan carried in Core run metadata."""

    from cangqing_core.errors import CoreError

    metadata = request.metadata if isinstance(request.metadata, dict) else {}
    raw = metadata.get("team")
    if not isinstance(raw, dict):
        raise CoreError("invalid_team", "缺少团队配置", status_code=422)
    supervisor = str(
        raw.get("supervisor_id") or metadata.get("employee_id") or ""
    ).strip()
    specialists = raw.get("specialist_ids") or []
    if not supervisor or not isinstance(specialists, list) or not specialists:
        raise CoreError(
            "invalid_team", "团队需要 supervisor_id 和至少一个 specialist_id",
            status_code=422,
        )
    task_specs = raw.get("task_specs")
    if task_specs is not None and not isinstance(task_specs, list):
        raise CoreError("invalid_team", "task_specs 必须是数组", status_code=422)
    return {
        **raw,
        "supervisor_id": supervisor,
        "specialist_ids": [str(item) for item in specialists],
        "task_specs": task_specs,
    }


def core_event_to_web(event: Mapping[str, Any]) -> dict[str, Any]:
    """Convert a Core event into a stable product event envelope.

    ``type`` stays the Core type and ``data`` is merged at the top level for
    the legacy web event consumer.  The original event is retained under
    ``core_event`` so the UI can migrate incrementally without losing seq or
    replay information.
    """

    event_type = str(event.get("type") or "error")
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    mapped: dict[str, Any] = {
        "type": event_type,
        "run_id": event.get("run_id"),
        "event_id": event.get("id"),
        "seq": event.get("seq"),
        "ts": event.get("ts"),
        "core_event": dict(event),
        **data,
    }
    if event_type == "tool_result" and isinstance(data.get("team_run"), dict):
        # 团队快照复用通用 tool_result 事件，对旧控制台保持 team_run 语义。
        event_type = "team_run"
        mapped["type"] = event_type
        mapped["run"] = data["team_run"]
    if event_type == "model_delta":
        mapped.setdefault("text_delta", data.get("text", ""))
    elif event_type == "model_message":
        mapped.setdefault("text", data.get("text") or data.get("content") or "")
    elif event_type == "approval_required":
        mapped.setdefault("approval_id", data.get("approval_id") or data.get("interrupt_id"))
        mapped.setdefault("status", "waiting_approval")
    elif event_type == "artifact_created":
        mapped.setdefault("file", data)
    elif event_type == "run_finished":
        mapped.setdefault("status", data.get("status", "completed"))
    elif event_type == "error":
        mapped.setdefault("message", data.get("message") or "运行失败")
    return mapped


def terminal_status(event: Mapping[str, Any]) -> str | None:
    if event.get("type") != "run_finished":
        return None
    data = event.get("data") or {}
    return str(data.get("status") or "completed")
