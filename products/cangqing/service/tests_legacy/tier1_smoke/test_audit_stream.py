"""G3.4a 审计实时订阅（SSE）回归。"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from cangqing_product.runtime.audit import AuditQuery
from cangqing_product.runtime.kernel.runner.audit import AuditRecorder
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


def _emit(db: Database, *, session_id: str, tenant_id: str | None = None) -> None:
    recorder = AuditRecorder(db, tenant_id=tenant_id)
    for event_type in ("message_in", "model_call", "message_out"):
        recorder.emit(
            employee_id="emp-1",
            event_type=event_type,
            actor="employee:emp-1",
            session_id=session_id,
            channel="web",
            payload={"session_id": session_id},
        )


def _sse_items(text: str) -> list[dict]:
    return [
        json.loads(line[len("data: "):])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


def test_audit_query_after_cursor_and_tenant_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/audit.db")
    db = Database()
    db.init()
    _emit(db, session_id="s1")
    _emit(db, session_id="s2", tenant_id="tenant-b")

    default_items = AuditQuery(db, tenant_id="default").after(
        ts="1970-01-01T00:00:00+00:00", session_id="s1"
    )
    assert [item["event_type"] for item in default_items] == [
        "message_in", "model_call", "message_out",
    ]
    assert all(item["tenant_id"] == "default" for item in default_items)

    other_items = AuditQuery(db, tenant_id="tenant-b").after(
        ts="1970-01-01T00:00:00+00:00"
    )
    assert [item["session_id"] for item in other_items] == ["s2", "s2", "s2"]

    cursor = default_items[1]
    rest = AuditQuery(db, tenant_id="default").after(
        ts=cursor["ts"], event_id=cursor["event_id"], session_id="s1"
    )
    assert [item["event_type"] for item in rest] == ["message_out"]


def test_audit_stream_replays_and_resumes(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/audit.db")
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    monkeypatch.delenv("CQ_REQUIRE_PROXY_AUTH", raising=False)
    monkeypatch.delenv("CQ_AUTH_ENABLED", raising=False)
    db = Database()
    db.init()
    _emit(db, session_id="s1")

    client = TestClient(build_component_app("kernel"))
    response = client.get(
        "/audit/stream",
        params={"session_id": "s1", "replay": 10, "once": 1},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    items = _sse_items(response.text)
    assert [item["event_type"] for item in items] == [
        "message_in", "model_call", "message_out",
    ]
    assert "event: error" not in response.text

    first_id = items[0]["event_id"]
    resumed = client.get(
        "/audit/stream",
        params={"session_id": "s1", "replay": 10, "once": 1},
        headers={"Last-Event-ID": first_id},
    )
    resumed_items = _sse_items(resumed.text)
    assert [item["event_type"] for item in resumed_items] == ["model_call", "message_out"]
