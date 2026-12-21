from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/skill-binding.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database()
    db.init()
    for employee_id in ("emp-a", "emp-b"):
        db.execute(
            "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
            "VALUES (?, ?, 'pack', '1', 'active', '{}', 'default')",
            (employee_id, employee_id),
        )
    headers = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "default"}
    with TestClient(build_component_app("kernel")) as http:
        yield http, db, headers
    db.close()


def _generation(db: Database, generation_id: str, employee_id: str) -> None:
    db.execute(
        "INSERT INTO skill_generation (id, employee_id, source_text, name, description, "
        "instruction, status, error, created_by, created_at, tenant_id) "
        "VALUES (?, ?, 'source', ?, '', 'do work', 'draft', '', 'admin', "
        "'2026-12-06T00:00:00+00:00', 'default')",
        (generation_id, employee_id, generation_id),
    )


def test_generation_review_must_match_path_employee(client):
    http, db, headers = client
    _generation(db, "gen-a", "emp-a")
    _generation(db, "gen-b", "emp-b")

    denied = http.post(
        "/employees/emp-a/skills/generations/gen-b/approve", headers=headers
    )
    assert denied.status_code == 404
    denied = http.post(
        "/employees/emp-a/skills/generations/gen-b/reject", headers=headers
    )
    assert denied.status_code == 404
    assert db.query(
        "SELECT status FROM skill_generation WHERE id = 'gen-b'"
    )[0][0] == "draft"

    approved = http.post(
        "/employees/emp-b/skills/generations/gen-b/approve", headers=headers
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["generation"]["employee_id"] == "emp-b"
    assert approved.json()["generation"]["status"] == "approved"


def test_generation_routes_reject_unknown_employee(client):
    http, _db, headers = client
    listing = http.get("/employees/missing/skills/generations", headers=headers)
    assert listing.status_code == 404
    generated = http.post(
        "/employees/missing/skills/generate",
        headers=headers,
        json={"source_text": "资料"},
    )
    assert generated.status_code == 404


def test_skill_test_runs_require_employee_skill_binding(client):
    http, db, headers = client
    skill = http.post(
        "/employees/emp-a/skills",
        headers=headers,
        json={"name": "A skill", "description": "", "instruction": "do A"},
    )
    assert skill.status_code == 200, skill.text
    skill_id = skill.json()["skill"]["id"]
    db.execute(
        "INSERT INTO skill_test_run (id, employee_id, skill_id, input, output, status, error, "
        "duration_ms, created_by, created_at, tenant_id) VALUES "
        "('run-a', 'emp-a', ?, 'secret input', 'secret output', 'completed', '', 1, "
        "'admin', '2026-12-06T00:00:00+00:00', 'default')",
        (skill_id,),
    )

    mismatch = http.get(f"/employees/emp-b/skills/{skill_id}/test-runs", headers=headers)
    assert mismatch.status_code == 404
    same = http.get(f"/employees/emp-a/skills/{skill_id}/test-runs", headers=headers)
    assert same.status_code == 200
    assert [item["id"] for item in same.json()["items"]] == ["run-a"]


def test_skill_delete_clears_child_rows(client):
    """旧控制台删除技能 500：子表无级联，删主表触发外键错误。"""
    http, db, headers = client
    skill = http.post(
        "/employees/emp-a/skills",
        headers=headers,
        json={"name": "To delete", "description": "", "instruction": "do A"},
    )
    assert skill.status_code == 200, skill.text
    skill_id = skill.json()["skill"]["id"]
    other = http.post(
        "/employees/emp-a/skills",
        headers=headers,
        json={"name": "Dep target", "description": "", "instruction": "do B"},
    )
    assert other.status_code == 200, other.text
    other_id = other.json()["skill"]["id"]
    db.execute(
        "INSERT INTO skill_test_run (id, employee_id, skill_id, input, output, status, error, "
        "duration_ms, created_by, created_at, tenant_id) VALUES "
        "('run-del', 'emp-a', ?, '', '', 'completed', '', 1, 'admin', "
        "'2026-12-06T00:00:00+00:00', 'default')",
        (skill_id,),
    )
    db.execute(
        "INSERT INTO skill_user_override (employee_id, skill_id, user_id, enabled, instruction, "
        "updated_by, updated_at, tenant_id) VALUES "
        "('emp-a', ?, 'dev', 1, '', 'admin', '2026-12-06T00:00:00+00:00', 'default')",
        (skill_id,),
    )
    db.execute(
        "INSERT INTO skill_dependency (employee_id, skill_id, depends_on_skill_id, tenant_id) "
        "VALUES ('emp-a', ?, ?, 'default')",
        (skill_id, other_id),
    )

    removed = http.delete(f"/employees/emp-a/skills/{skill_id}", headers=headers)

    assert removed.status_code == 200, removed.text
    for table, column in (
        ("skill", "id"),
        ("skill_revision", "skill_id"),
        ("skill_test_run", "skill_id"),
        ("skill_user_override", "skill_id"),
        ("skill_dependency", "skill_id"),
    ):
        assert db.query(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (skill_id,))[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM skill WHERE id = ?", (other_id,))[0][0] == 1


@pytest.mark.asyncio
async def test_skill_test_uses_tenant_model_and_records_audit(tmp_path, monkeypatch):
    from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore
    from cangqing_product.runtime.kernel.llm.openai_compatible import OpenAICompatibleModel
    from cangqing_product.runtime.kernel.skills import SkillStore

    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/skill-model.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_LLM_PROVIDER", "db")
    db = Database()
    db.init()
    calls: list[tuple[str, str]] = []

    async def fake_ainvoke(self, messages, tools=None):
        calls.append((self.model, self.base_url))
        return SimpleNamespace(
            text=f"reply:{self.model}", tool_calls=[], model=self.model,
            usage={"prompt_tokens": 3, "completion_tokens": 2}, reasoning=None,
        )

    monkeypatch.setattr(OpenAICompatibleModel, "ainvoke", fake_ainvoke)
    for tenant_id, employee_id, model_name, port in (
        ("tenant-a", "emp-a", "model-a", 9101),
        ("tenant-b", "emp-b", "model-b", 9102),
    ):
        tenant_db = db.for_tenant(tenant_id)
        tenant_db.execute(
            "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
            "VALUES (?, ?, 'pack', '1', 'active', '{}', ?)",
            (employee_id, employee_id, tenant_id),
        )
        ModelConfigStore(tenant_db).create(
            name=f"{tenant_id} provider", template_id="custom",
            base_url=f"http://127.0.0.1:{port}/v1", api_key="sk-test",
            models=[model_name], default_model=model_name,
        )
        skill = SkillStore(tenant_db).create(
            employee_id, name=f"{tenant_id} skill", instruction="follow tenant instruction",
        )
        result = await SkillStore(tenant_db).test_skill(
            employee_id, skill["id"], "test input", actor="tester",
        )
        assert result["status"] == "completed", result["error"]
        assert result["output"] == f"reply:{model_name}"

        rows = tenant_db.query(
            "SELECT event_type, employee_id, session_id, channel, payload FROM audit_event "
            "WHERE tenant_id = ? AND channel = 'skill_test'",
            (tenant_id,),
        )
        assert len(rows) == 1
        event_type, audit_employee, session_id, channel, raw_payload = rows[0]
        assert session_id is None
        assert event_type == "model_call"
        assert audit_employee == employee_id
        assert channel == "skill_test"
        payload = json.loads(raw_payload)
        assert payload["skill_test_run_id"] == result["id"]
        assert payload["reply_model"] == model_name
        assert payload["usage"]["prompt_tokens"] == 3
        assert "test input" not in raw_payload

    assert calls == [
        ("model-a", "http://127.0.0.1:9101/v1"),
        ("model-b", "http://127.0.0.1:9102/v1"),
    ]
    db.close()
