from __future__ import annotations

import pytest

from cangqing_product.identity import DEFAULT_GLOBAL_TENANT
from cangqing_product.runs import ChatRunRequest, core_event_to_web


def test_chat_request_maps_project_employee_and_permissions():
    request = ChatRunRequest(
        employee_id="emp-1",
        message="你好",
        actor_id="alice",
        display_name="Alice",
        project_id="proj-1",
        session_id="sess-1",
        tenant_key="tenant-a",
        roles=("admin",),
        reasoning_effort="high",
    ).to_core()
    assert request["tenant_id"] != DEFAULT_GLOBAL_TENANT
    assert request["agent"]["id"].startswith("cangqing.employee.e_emp_1_")
    assert request["agent"]["tools"] == []
    assert request["conversation_id"] == "sess-1"
    assert request["metadata"]["project_id"] == "proj-1"
    assert request["metadata"]["reasoning_effort"] == "high"
    assert request["permission_context"]["roles"] == ["admin"]
    assert request["permission_context"]["data_scope"]["project_ids"] == ["proj-1"]


def test_default_tenant_uses_fixed_uuid():
    request = ChatRunRequest(
        employee_id="e", message="m", actor_id="u", project_id="p"
    ).to_core()
    assert request["tenant_id"] == DEFAULT_GLOBAL_TENANT
    assert "conversation_id" not in request
    assert "reasoning_effort" not in request["metadata"]


@pytest.mark.parametrize("message", ["", "   "])
def test_empty_message_rejected(message):
    with pytest.raises(ValueError):
        ChatRunRequest(
            employee_id="e", message=message, actor_id="u", project_id="p"
        ).to_core()


def test_event_mapping_preserves_envelope_and_payload():
    core = {
        "id": "evt-1",
        "type": "approval_required",
        "run_id": "run-1",
        "seq": 4,
        "ts": "2026-12-06T00:00:00Z",
        "data": {"approval_id": "tool-1", "tool": "office.write_docx"},
    }
    mapped = core_event_to_web(core)
    assert mapped["approval_id"] == "tool-1"
    assert mapped["status"] == "waiting_approval"
    assert mapped["core_event"] == core
    assert mapped["seq"] == 4


def test_delta_and_finish_mapping():
    delta = core_event_to_web({
        "id": "2", "type": "model_delta", "run_id": "r", "seq": 2,
        "ts": "t", "data": {"text": "你好"},
    })
    assert delta["text_delta"] == "你好"
    finished = core_event_to_web({
        "id": "3", "type": "run_finished", "run_id": "r", "seq": 3,
        "ts": "t", "data": {"status": "cancelled"},
    })
    assert finished["status"] == "cancelled"
