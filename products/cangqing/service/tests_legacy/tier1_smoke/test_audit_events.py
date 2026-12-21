"""tier1 冒烟：AuditEvent 留痕事件模型与 event_type 枚举机制（§2.3）。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from cangqing_product.runtime.audit.event_types import (
    AuditEventType,
    EventTier,
    all_event_types,
    event_type_tier,
    is_known_event_type,
    register_event_type,
)
from cangqing_product.runtime.audit.events import AuditEvent


def _base_event(**overrides) -> dict:
    event = {
        "event_id": uuid.uuid4(),
        "ts": datetime.now(timezone.utc),
        "tenant_id": "tenant-001",
        "employee_id": "emp-001",
        "session_id": "sess-001",
        "channel": "console",
        "actor": "human:user-001",
        "event_type": "message_in",
        "payload_schema_ver": "1",
        "payload": {"text": "hello"},
        "redactions": ["payload.phone"],
    }
    event.update(overrides)
    return event


class TestModelFields:
    def test_full_event_roundtrip(self):
        ev = AuditEvent.model_validate(_base_event())
        assert ev.tenant_id == "tenant-001"
        assert ev.employee_id == "emp-001"
        assert ev.channel == "console"
        assert ev.event_type == "message_in"
        assert ev.payload_schema_ver == "1"
        assert ev.redactions == ["payload.phone"]
        ev2 = AuditEvent.model_validate_json(ev.model_dump_json())
        assert ev2 == ev

    def test_optional_fields_default_none_or_empty(self):
        ev = AuditEvent.model_validate(
            _base_event(session_id=None, channel=None, redactions=[])
        )
        assert ev.session_id is None
        assert ev.channel is None
        assert ev.redactions == []

    def test_extra_field_rejected(self):
        with pytest.raises(ValidationError):
            AuditEvent.model_validate(_base_event(tamper="x"))


class TestActorShape:
    @pytest.mark.parametrize("actor", ["human:user-001", "employee:emp-001", "system"])
    def test_valid_actors(self, actor: str):
        ev = AuditEvent.model_validate(_base_event(actor=actor))
        assert ev.actor == actor

    @pytest.mark.parametrize("actor", ["user-001", "human:", "channel:feishu", ""])
    def test_invalid_actors(self, actor: str):
        with pytest.raises(ValidationError):
            AuditEvent.model_validate(_base_event(actor=actor))


class TestEventTypeMechanism:
    def test_baseline_values_registered(self):
        for name in (
            "message_in", "message_out", "model_call",
            "tool_call", "permission_denied",
        ):
            assert is_known_event_type(name)
            assert event_type_tier(name) is EventTier.AGENT

    def test_matrix_and_platform_enum_slots_reserved(self):
        """§2.3：矩阵交接/中台审批事件一档就把枚举位留好（值可后补）。"""
        assert AuditEventType.HANDOFF.value == "handoff"
        assert event_type_tier("handoff") is EventTier.MATRIX
        assert AuditEventType.APPROVAL.value == "approval"
        assert event_type_tier("approval") is EventTier.PLATFORM

    def test_unknown_event_type_rejected(self):
        with pytest.raises(ValidationError, match="未注册"):
            AuditEvent.model_validate(_base_event(event_type="something_new"))

    def test_dynamic_registration_extends_enum(self):
        """枚举机制：扩展值先登记后可用，不改基线枚举（三档不开分支）。"""
        register_event_type("handoff.schema_check", EventTier.MATRIX)
        register_event_type("factory.pack_published", EventTier.PLATFORM)
        ev = AuditEvent.model_validate(_base_event(event_type="factory.pack_published"))
        assert ev.event_type == "factory.pack_published"
        assert ev.tier() is EventTier.PLATFORM
        assert "factory.pack_published" in all_event_types()
        assert "handoff.schema_check" in all_event_types()

    def test_duplicate_registration_rejected(self):
        register_event_type("handoff.assign", EventTier.MATRIX)
        with pytest.raises(ValueError, match="已注册"):
            register_event_type("handoff.assign", EventTier.MATRIX)
        with pytest.raises(ValueError, match="已注册"):
            register_event_type("message_in", EventTier.AGENT)  # 基线名不可抢注
