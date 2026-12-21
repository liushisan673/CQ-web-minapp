"""租户 Wave1/2：同外部键不串数据，default 保持旧路径/thread。"""

from __future__ import annotations

from pathlib import Path

import pytest

from cangqing_product.runtime.audit import AuditQuery
from cangqing_product.runtime.audit.event_types import AuditEventType
from cangqing_product.runtime.channels.identity import UserIdentityStore
from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
from cangqing_product.runtime.kernel.runner.audit import AuditRecorder
from cangqing_product.runtime.kernel.runner.sessions import get_or_create_session, get_session
from cangqing_product.runtime.kernel.skills import SkillGenerator, SkillStore
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import (
    DEFAULT_TENANT_ID,
    SharedTenantDataSource,
    TenantDataSource,
    tenant_cache_key,
    tenant_collection,
    tenant_object_key,
    tenant_projects_root,
    tenant_thread_id,
)


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Database:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/tenant.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database()
    database.init()
    for tenant in (DEFAULT_TENANT_ID, "tenant-a", "tenant-b"):
        database.execute(
            "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
            "VALUES ('emp-same', ?, 'pack', '1', 'active', '{}', ?)",
            (tenant, tenant),
        )
    return database


def test_session_same_chat_user_employee_is_tenant_scoped(db: Database) -> None:
    ids = {}
    for tenant in (DEFAULT_TENANT_ID, "tenant-a", "tenant-b"):
        ids[tenant] = get_or_create_session(
            db, "emp-same", "web", "same-chat", "same-user", tenant_id=tenant
        )

    assert len(set(ids.values())) == 3
    for tenant, session_id in ids.items():
        assert get_session(db, session_id, tenant_id=tenant) is not None
        other = "tenant-b" if tenant != "tenant-b" else "tenant-a"
        assert get_session(db, session_id, tenant_id=other) is None

    # 同一租户重复调用仍复用原会话。
    again = get_or_create_session(
        db, "emp-same", "web", "same-chat", "same-user", tenant_id="tenant-a"
    )
    assert again == ids["tenant-a"]


def test_projects_same_name_and_files_are_logically_and_physically_isolated(
    db: Database, tmp_path: Path
) -> None:
    root = tmp_path / "data"
    stores = {
        tenant: ProjectStore(db, data_root=root, tenant_id=tenant)
        for tenant in (DEFAULT_TENANT_ID, "tenant-a", "tenant-b")
    }
    projects = {
        tenant: stores[tenant].create(
            name="同名项目", employee_id="emp-same", owner_id="owner"
        )
        for tenant in stores
    }

    assert len({p["id"] for p in projects.values()}) == 3
    for tenant, project in projects.items():
        store = stores[tenant]
        assert store.get(project["id"])["name"] == "同名项目"
        store.save_file(project["id"], "shared.txt", f"secret-{tenant}".encode())
        session = store.create_session(project["id"], "owner")
        store.append_message(session["session_id"], "user", f"message-{tenant}")
        assert store.messages(session["session_id"])[0]["content"] == f"message-{tenant}"

        other = "tenant-b" if tenant != "tenant-b" else "tenant-a"
        assert stores[other].get(project["id"]) is None
        assert stores[other].list_files(project["id"]) == []
        assert stores[other].messages(session["session_id"]) == []
        assert stores[other].delete_session(session["session_id"]) is False

        expected_root = tenant_projects_root(root, tenant)
        physical = expected_root / project["id"] / "shared.txt"
        assert physical.is_file()
        assert physical.read_text(encoding="utf-8") == f"secret-{tenant}"

    assert projects[DEFAULT_TENANT_ID]["workspace_dir"].startswith("projects/")
    assert projects["tenant-a"]["workspace_dir"].startswith("tenants/tenant-a/projects/")
    assert tenant_object_key("tenant-a", "projects", "p1") == "tenants/tenant-a/projects/p1"


def test_cross_tenant_member_role_and_mutation_blocked(db: Database) -> None:
    store_a = ProjectStore(db, tenant_id="tenant-a")
    store_b = ProjectStore(db, tenant_id="tenant-b")
    project = store_a.create(name="A", employee_id="emp-same", owner_id="owner")

    assert store_b.role(project["id"], "owner") is None
    with pytest.raises(ProjectError):
        store_b.add_member(project["id"], "x", "member")
    with pytest.raises(ProjectError):
        store_b.update(project["id"], name="hacked")
    assert store_b.delete(project["id"]) is False
    assert store_a.get(project["id"]) is not None


def test_pack_overwrite_and_skill_reviews_reject_cross_tenant_ids(db: Database) -> None:
    from cangqing_product.runtime.kernel.graph import PackImportError, import_pack
    from cangqing_product.runtime.kernel.skills import SkillError, SkillGenerator, SkillStore

    generation_id = "generation-shared-id"
    now = "2026-12-06T00:00:00+00:00"
    db.execute(
        "INSERT INTO skill_generation (id, employee_id, source_text, name, description, "
        "instruction, status, error, created_by, created_at, tenant_id) "
        "VALUES (?, 'emp-same', 'source', '待审技能', '', 'do work', 'draft', '', 'alice', ?, 'tenant-a')",
        (generation_id, now),
    )
    with pytest.raises(SkillError, match="生成记录不存在"):
        SkillGenerator(db.for_tenant("tenant-b")).approve(generation_id, "bob")
    with pytest.raises(SkillError, match="生成记录不存在"):
        SkillGenerator(db.for_tenant("tenant-b")).reject(generation_id, "bob")
    assert SkillGenerator(db.for_tenant("tenant-a")).get(generation_id)["status"] == "draft"
    with pytest.raises(SkillError, match="生成记录不存在"):
        SkillGenerator(db.for_tenant("tenant-a")).approve(
            generation_id, "alice", employee_id="another-employee"
        )
    with pytest.raises(SkillError, match="生成记录不存在"):
        SkillGenerator(db.for_tenant("tenant-a")).reject(
            generation_id, "alice", employee_id="another-employee"
        )
    assert SkillGenerator(db.for_tenant("tenant-a")).get(generation_id)["status"] == "draft"

    market_id = "market-cross-tenant-id"
    db.execute(
        "INSERT INTO skill_market (id, name, description, instruction, category, version, publisher, "
        "status, checksum, source_employee, created_at, updated_at, review_status, tenant_id) "
        "VALUES (?, '市场技能', '', 'work', 'office', '1', 'alice', 'published', '', 'emp-same', ?, ?, "
        "'pending', 'tenant-a')",
        (market_id, now, now),
    )
    with pytest.raises(SkillError, match="市场技能不存在"):
        SkillStore(db.for_tenant("tenant-b")).approve_market(market_id, "bob")
    assert SkillStore(db.for_tenant("tenant-a")).market_item(market_id)["review_status"] == "pending"

    from cangqing_product.runtime.kernel.graph import parse_pack_file

    pack_path = Path(__file__).parents[1] / "fixtures" / "contract-reviewer" / "pack.yaml"
    pack = parse_pack_file(pack_path)
    before_b = db.query(
        "SELECT name, config FROM employee WHERE id = 'emp-same' AND tenant_id = 'tenant-b'"
    )[0]
    with pytest.raises(PackImportError, match="员工已存在"):
        import_pack(pack, db.for_tenant("tenant-b"), employee_id="emp-same")
    # 失败发生在任何 pack_instance 写入之前，不留半条导入台账。
    assert db.query(
        "SELECT COUNT(*) FROM pack_instance WHERE tenant_id = 'tenant-b' AND id = 'contract-reviewer'"
    )[0][0] == 0

    imported_c = import_pack(pack, db.for_tenant("tenant-c"), employee_id="emp-same")
    assert imported_c.employee_id == "emp-same"
    after_b = db.query(
        "SELECT name, config FROM employee WHERE id = 'emp-same' AND tenant_id = 'tenant-b'"
    )[0]
    assert after_b == before_b
    assert db.query(
        "SELECT COUNT(*) FROM employee WHERE id = 'emp-same' AND tenant_id IN ('tenant-b', 'tenant-c')"
    )[0][0] == 2


def test_audit_query_and_recorder_force_tenant_filter(db: Database) -> None:
    for tenant in ("tenant-a", "tenant-b"):
        AuditRecorder(db, tenant).emit(
            employee_id="emp-same",
            event_type=AuditEventType.MESSAGE_IN.value,
            actor="human:same-user",
            session_id="same-session",
            payload={"tenant": tenant},
        )

    page_a = AuditQuery(db, tenant_id="tenant-a").search(session_id="same-session")
    page_b = AuditQuery(db, tenant_id="tenant-b").search(session_id="same-session")
    assert page_a.total == page_b.total == 1
    assert page_a.items[0]["tenant_id"] == "tenant-a"
    assert page_b.items[0]["tenant_id"] == "tenant-b"
    assert AuditRecorder(db, "tenant-a").query_events(session_id="same-session")[0][
        "payload"
    ] == {"tenant": "tenant-a"}

    # 管理审计/运行记录只接收 Database 句柄时，必须继承句柄租户。
    from cangqing_product.runtime.audit.admin import record_admin_action

    record_admin_action(
        db.for_tenant("tenant-b"), actor="admin", action="test", target="system"
    )
    assert db.query(
        "SELECT DISTINCT tenant_id FROM audit_event WHERE event_type = 'admin_action'"
    ) == [("tenant-b",)]


def test_usage_and_acl_rules_do_not_cross_tenants(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.auth.guard import AclGuard
    from cangqing_product.runtime.services.app import build_component_app

    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    for tenant, total in (("tenant-a", 15), ("tenant-b", 30)):
        AuditRecorder(db, tenant).emit(
            employee_id="emp-same", event_type="model_call", actor="employee:emp-same",
            payload={"usage": {
                "prompt_tokens": total - 5, "completion_tokens": 5, "total_tokens": total,
            }},
        )
        db.execute(
            "INSERT INTO permission_acl (tenant_id, subject, resource, rows, fields, effect) "
            "VALUES (?, 'emp-same', 'tool:secret', NULL, NULL, 'deny')",
            (tenant,),
        )
    db.execute(
        "INSERT INTO permission_acl (tenant_id, subject, resource, rows, fields, effect) "
        "VALUES ('tenant-b', '*', 'tool:secret', NULL, NULL, 'allow')"
    )
    assert [rule.effect for rule in AclGuard(db.for_tenant("tenant-a")).rules_for("emp-same")] == ["deny"]
    assert [rule.effect for rule in AclGuard(db.for_tenant("tenant-b")).rules_for("emp-same")] == [
        "deny", "allow",
    ]

    client = TestClient(build_component_app("kernel"))
    response = client.get("/usage/summary", headers={"X-CQ-Tenant-ID": "tenant-a"})
    assert response.status_code == 200, response.text
    usage = response.json()
    assert usage["token_usage"] == {
        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "model_calls": 1,
    }
    assert usage["counts"]["employees"] == 1
    assert client.get(
        "/usage/summary", headers={"X-CQ-Tenant-ID": "tenant-b"}
    ).json()["token_usage"]["total_tokens"] == 30


def test_knowledge_documents_and_vectors_are_tenant_scoped(db: Database) -> None:
    doc_ids = {}
    for tenant in ("tenant-a", "tenant-b"):
        store = KnowledgeStore(db, tenant_id=tenant)
        doc = store.add_document("emp-same", "secret.txt", f"knowledge-{tenant}")
        doc_ids[tenant] = doc["id"]
        assert len(store.list_documents("emp-same")) == 1

    store_a = KnowledgeStore(db, tenant_id="tenant-a")
    assert store_a.get_document(doc_ids["tenant-b"]) is None
    assert store_a.delete_document(doc_ids["tenant-b"]) is None

    # 直接写两条同 collection/id 的向量，验证 (tenant,collection,id) 不冲突，
    # 且 DatabaseVectorStore 检索强制 tenant_id。
    from cangqing_product.runtime.storage.vector import get_vector_store

    for tenant in ("tenant-a", "tenant-b"):
        vector_store = get_vector_store(db=db, tenant_id=tenant)
        assert get_vector_store(db=db, tenant_id=tenant) is vector_store
        other = "tenant-b" if tenant == "tenant-a" else "tenant-a"
        assert get_vector_store(db=db, tenant_id=other) is not vector_store
        collection = tenant_collection(tenant, "emp-same")
        vector_store.upsert(collection, ["doc-1"], [[1.0, 0.0]], [{"text": tenant}])
        hits = vector_store.search(collection, [1.0, 0.0], top_k=5)
        assert len(hits) == 1
        assert hits[0]["payload"]["tenant_id"] == tenant


def test_skill_and_identity_same_employee_external_id_are_isolated(db: Database) -> None:
    skills = {}
    identities = {}
    for tenant in ("tenant-a", "tenant-b"):
        store = SkillStore(db, tenant_id=tenant)
        skills[tenant] = store.create(
            "emp-same", name="same-skill", instruction=f"instruction-{tenant}"
        )
        identity = UserIdentityStore(db, tenant_id=tenant)
        identities[tenant] = identity.resolve_external("web", "same-external")
        identity.bind("web", "same-external", f"user-{tenant}")

    assert skills["tenant-a"]["id"] != skills["tenant-b"]["id"]
    assert SkillStore(db, tenant_id="tenant-a").get(
        "emp-same", skills["tenant-b"]["id"]
    ) is None
    assert SkillStore(db, tenant_id="tenant-a").list("emp-same")[0][
        "instruction"
    ] == "instruction-tenant-a"
    assert UserIdentityStore(db, tenant_id="tenant-a").resolve_external(
        "web", "same-external"
    ) == "user-tenant-a"
    assert UserIdentityStore(db, tenant_id="tenant-b").resolve_external(
        "web", "same-external"
    ) == "user-tenant-b"

    market_ids = {}
    for tenant in ("tenant-a", "tenant-b"):
        store = SkillStore(db, tenant_id=tenant)
        market_ids[tenant] = store.publish_market(
            "emp-same", skills[tenant]["id"]
        )["id"]
    assert len(set(market_ids.values())) == 2
    assert [item["id"] for item in SkillStore(db, "tenant-a").market()] == [
        market_ids["tenant-a"]
    ]
    assert SkillStore(db, "tenant-a").market_item(market_ids["tenant-b"]) is None
    with pytest.raises(Exception, match="市场技能不存在"):
        SkillStore(db, "tenant-a").approve_market(market_ids["tenant-b"])
    assert SkillStore(db, "tenant-b").market_item(market_ids["tenant-a"]) is None


def test_employee_status_and_create_capability_only_update_requested_tenant(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.services.app import build_component_app

    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    client = TestClient(build_component_app("kernel"))
    headers_a = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "tenant-a"}
    headers_b = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "tenant-b"}
    from cangqing_product.runtime.kernel.license import LicenseFacade

    monkeypatch.setattr(LicenseFacade, "max_employees", lambda self: 100)

    response = client.post(
        "/employees/emp-same/status", headers=headers_a, json={"status": "suspended"}
    )
    assert response.status_code == 200, response.text
    assert db.query(
        "SELECT tenant_id, status FROM employee WHERE id = 'emp-same' ORDER BY tenant_id"
    ) == [("default", "active"), ("tenant-a", "suspended"), ("tenant-b", "active")]

    created = client.post("/employees", headers=headers_a, json={
        "employee_id": "emp-new-a", "name": "A 新建", "capability": "only-a-capability",
        "system_prompt": "你是 A 租户员工", "onboarding": "A 上岗知识",
    })
    assert created.status_code == 200, created.text
    assert db.query(
        "SELECT tenant_id, capability FROM employee WHERE id = 'emp-new-a'"
    ) == [("tenant-a", "only-a-capability")]
    # 同 ID 在 B 创建时，不能把 A 的 capability 或状态带走。
    created_b = client.post("/employees", headers=headers_b, json={
        "employee_id": "emp-new-a", "name": "B 新建", "capability": "only-b-capability",
        "system_prompt": "你是 B 租户员工", "onboarding": "B 上岗知识",
    })
    assert created_b.status_code == 200, created_b.text
    assert db.query(
        "SELECT tenant_id, capability FROM employee WHERE id = 'emp-new-a' ORDER BY tenant_id"
    ) == [("tenant-a", "only-a-capability"), ("tenant-b", "only-b-capability")]


def test_employee_router_skill_profiles_are_tenant_scoped(db: Database) -> None:
    from cangqing_product.runtime.kernel.team.router import TeamRouter

    for tenant, marker in (("tenant-a", "secret-a-skill"), ("tenant-b", "secret-b-skill")):
        db.execute(
            "INSERT INTO skill (id, employee_id, name, description, instruction, enabled, "
            "scope, version, created_at, updated_at, tenant_id) "
            "VALUES (?, 'emp-same', ?, ?, '', 1, 'custom', 1, ?, ?, ?)",
            (f"skill-{tenant}", marker, marker, "2026-12-06T00:00:00+00:00",
             "2026-12-06T00:00:00+00:00", tenant),
        )
    router_a = TeamRouter(db.for_tenant("tenant-a"))
    router_b = TeamRouter(db.for_tenant("tenant-b"))
    assert router_a._skill_profiles("emp-same") == ["secret-a-skill secret-a-skill"]
    assert router_b._skill_profiles("emp-same") == ["secret-b-skill secret-b-skill"]


def test_channel_runtime_and_web_routes_are_tenant_scoped(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.services.app import build_component_app, reset_channel_runtime

    monkeypatch.setenv("CQ_MASTER_KEY", "9f" * 32)
    monkeypatch.delenv("CQ_TRUST_TENANT_HEADER", raising=False)
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    reset_channel_runtime()
    app = build_component_app("channel")
    headers_a = {"X-CQ-Tenant-ID": "tenant-a", "X-CQ-User": "admin", "X-CQ-Role": "admin"}
    headers_b = {"X-CQ-Tenant-ID": "tenant-b", "X-CQ-User": "admin", "X-CQ-Role": "admin"}
    try:
        with TestClient(app) as client:
            # 列表/配置读写使用各自的数据库句柄，不共享 default 单例。
            assert client.get("/channels", headers=headers_a).status_code == 200
            assert client.get("/channels", headers=headers_b).status_code == 200
            assert client.get("/channels").status_code == 200
            resp = client.put(
                "/channels/web/config", headers=headers_a,
                json={"enabled": False, "credentials": {}},
            )
            assert resp.status_code == 200, resp.text
            channels_a = client.get("/channels", headers=headers_a).json()["channels"]
            channels_b = client.get("/channels", headers=headers_b).json()["channels"]
            assert next(c for c in channels_a if c["name"] == "web")["enabled"] is False
            assert next(c for c in channels_b if c["name"] == "web")["enabled"] is True

            session_a = get_or_create_session(
                db, "emp-same", "web", "same-chat", "same-user", tenant_id="tenant-a"
            )
            body = {
                "session_id": session_a,
                "employee_id": "emp-same",
                "chat_id": "same-chat",
                "user_id": "same-user",
            }
            # 跨租户只能得到自己 Hub 的空闲状态，不能停止/插入 A 的会话。
            denied = client.get(
                "/channels/web/state", params={"session_id": session_a}, headers=headers_b
            )
            assert denied.status_code == 200
            assert denied.json()["running"] is False
            stopped = client.post("/channels/web/stop", headers=headers_b, json=body)
            assert stopped.status_code == 200
            assert stopped.json()["cancelled"] is False
            assert client.post("/channels/web/stop", headers=headers_a, json=body).status_code == 200
            cross_message = client.post("/channels/web/message", headers=headers_b, json={
                **body, "text": "cross-tenant message",
            })
            assert cross_message.status_code == 404
            assert client.post("/channels/web/resume", headers=headers_b, json={
                "session_id": session_a, "resume_value": {"approved": True},
            }).status_code == 404
            cross = client.post("/channels/web/steer", headers=headers_b, json={
                **body, "text": "cross-tenant", "client_msg_id": "cross-msg",
            })
            assert cross.status_code == 200
            assert cross.json()["status"] == "idle"
            assert db.query(
                "SELECT COUNT(*) FROM session_message WHERE session_id = ? AND tenant_id = 'tenant-b'",
                (session_a,),
            ) == [(0,)]
    finally:
        reset_channel_runtime()


def test_channel_startup_enumerates_configured_tenants(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.channels.manager import ChannelManager
    from cangqing_product.runtime.services.app import build_component_app, reset_channel_runtime

    db.execute(
        "INSERT INTO channel_config (tenant_id, channel_name, enabled, credentials, updated_at) "
        "VALUES ('tenant-a', 'weixin', 1, NULL, '2026-12-06T00:00:00+00:00')"
    )
    started: list[str] = []

    async def recording_start_all(self) -> None:
        started.append(self.db.tenant_id)

    monkeypatch.setattr(ChannelManager, "start_all", recording_start_all)
    reset_channel_runtime()
    try:
        with TestClient(build_component_app("channel")):
            pass
        assert "default" in started and "tenant-a" in started
    finally:
        reset_channel_runtime()


def test_langgraph_threads_do_not_share_history_for_same_session_id(db: Database) -> None:
    import asyncio

    from langgraph.checkpoint.memory import MemorySaver

    from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
    from cangqing_product.runtime.kernel.llm.base import ModelReply
    from cangqing_product.runtime.kernel.runner.executor import KernelRunner

    pack_path = Path(__file__).parents[1] / "fixtures" / "contract-reviewer" / "pack.yaml"
    pack = parse_pack_file(pack_path)
    for tenant in ("tenant-a", "tenant-b"):
        import_pack(pack, db.for_tenant(tenant), employee_id="emp-thread")

    class RecordingModel:
        provider = "mock"

        def __init__(self, text: str) -> None:
            self.text = text
            self.calls: list[list[dict]] = []

        async def ainvoke(self, messages, tools=None):
            self.calls.append([dict(message) for message in messages])
            return ModelReply(text=self.text, model="tenant-thread-test")

    model_a = RecordingModel("answer-from-a-secret")
    model_b = RecordingModel("answer-from-b")
    session_ids = {
        tenant: get_or_create_session(
            db, "emp-thread", "web", "same-chat", "same-user", tenant_id=tenant
        )
        for tenant in ("tenant-a", "tenant-b")
    }
    assert session_ids["tenant-a"] != session_ids["tenant-b"]
    checkpointer = MemorySaver()
    runner_a = KernelRunner(
        db.for_tenant("tenant-a"), model=model_a, checkpointer=checkpointer,
        tenant_id="tenant-a",
    )
    runner_b = KernelRunner(
        db.for_tenant("tenant-b"), model=model_b, checkpointer=checkpointer,
        tenant_id="tenant-b",
    )

    async def scenario() -> None:
        await runner_a.run(
            "emp-thread", "question-a", chat_id="same-chat", user_id="same-user",
            session_id=session_ids["tenant-a"],
        )
        await runner_b.run(
            "emp-thread", "question-b", chat_id="same-chat", user_id="same-user",
            session_id=session_ids["tenant-b"],
        )
        await runner_a.run(
            "emp-thread", "question-a-again", chat_id="same-chat", user_id="same-user",
            session_id=session_ids["tenant-a"],
        )

    asyncio.run(scenario())
    assert len(model_a.calls) == 2 and len(model_b.calls) == 1
    assert not any(
        "answer-from-a-secret" in str(message.get("content"))
        for message in model_b.calls[0]
    )
    assert any(
        "answer-from-a-secret" in str(message.get("content"))
        for message in model_a.calls[1]
    )


def test_team_run_tasks_handoffs_and_dynamic_spawn_keep_tenant(db: Database) -> None:
    import asyncio
    from types import SimpleNamespace

    from cangqing_product.runtime.kernel.team import TeamOrchestrator, TeamRunNotFound

    for tenant in ("tenant-a", "tenant-b"):
        for employee_id in ("emp-super", "emp-worker-2", "emp-worker-3"):
            db.execute(
                "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
                "VALUES (?, ?, 'pack', '1', 'active', '{}', ?)",
                (employee_id, employee_id, tenant),
            )

    class Runner:
        async def run(self, employee_id, text, **kwargs):
            return SimpleNamespace(final_text=f"result:{employee_id}")

    runs = {}
    for tenant in ("tenant-a", "tenant-b"):
        store = ProjectStore(db, tenant_id=tenant)
        project = store.create(name=f"team-{tenant}", employee_id="emp-same", owner_id="owner")
        team = TeamOrchestrator(db, Runner(), enable_planner=False, tenant_id=tenant)
        run = asyncio.run(team.run(
            project_id=project["id"], user_text="same request",
            supervisor_id="emp-super",
            specialist_ids=["emp-worker-2", "emp-worker-3"], user_id="owner",
            task_specs=[
                {"title": "分析", "employee_id": "emp-worker-2", "depends_on": []},
                {"title": "复核", "employee_id": "emp-worker-3", "depends_on": []},
            ],
        ))
        assert run["status"] == "completed"
        runs[tenant] = (project["id"], run)

    project_a, run_a = runs["tenant-a"]
    project_b, run_b = runs["tenant-b"]
    team_a = TeamOrchestrator(db, Runner(), enable_planner=False, tenant_id="tenant-a")
    team_b = TeamOrchestrator(db, Runner(), enable_planner=False, tenant_id="tenant-b")
    with pytest.raises(TeamRunNotFound):
        team_b.get_run(project_a, run_a["id"])
    assert team_b.get_run(project_b, run_b["id"])["status"] == "completed"

    assert db.query(
        "SELECT tenant_id FROM team_run WHERE id = ?", (run_a["id"],)
    ) == [("tenant-a",)]
    for table in ("team_task", "team_handoff"):
        tenants = db.query(
            f"SELECT DISTINCT tenant_id FROM {table} WHERE run_id = ?", (run_a["id"],)
        )
        assert tenants == [("tenant-a",)], table
    assert db.query(
        "SELECT COUNT(*) FROM team_handoff WHERE run_id = ? AND tenant_id = 'tenant-a'",
        (run_a["id"],),
    )[0][0] == 2

    parent = next(task for task in run_a["tasks"] if task["employee_id"] == "emp-worker-2")
    assert team_b._spawn_task(run_a["id"], parent, {
        "title": "cross-tenant", "employee_id": "emp-worker-3",
    })["ok"] is False
    spawned = team_a._spawn_task(run_a["id"], parent, {
        "title": "dynamic", "employee_id": "emp-worker-3",
    })
    assert spawned["ok"] is True
    assert db.query(
        "SELECT tenant_id FROM team_task WHERE id = ?", (spawned["task_id"],)
    ) == [("tenant-a",)]

    expected_audit = {}
    for tenant, (_, run) in runs.items():
        db.execute(
            "UPDATE team_task SET session_id = 'shared-team-session' "
            "WHERE run_id = ? AND tenant_id = ?",
            (run["id"], tenant),
        )
        event = AuditRecorder(db, tenant).emit(
            employee_id="emp-super", event_type="message_in", actor="human:owner",
            session_id="shared-team-session", payload={"tenant": tenant},
        )
        expected_audit[tenant] = str(event.event_id)
    assert team_a.audit_ids(run_a["id"]) == [expected_audit["tenant-a"]]
    assert team_b.audit_ids(run_b["id"]) == [expected_audit["tenant-b"]]
    assert team_a.audit_ids(run_b["id"]) == []


def test_web_project_routes_enforce_acl_archive_and_login_actor(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from cangqing_product.runtime.services.app import _channel_runtime, build_component_app, reset_channel_runtime

    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "0")
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    projects = ProjectStore(db, data_root=tmp_path / "web-acl")
    project = projects.create(name="Web ACL", employee_id="emp-same", owner_id="alice")
    projects.add_member(project["id"], "bob", "member")
    projects.add_member(project["id"], "carol", "viewer")
    session = projects.create_session(project["id"], "alice")["session_id"]
    projects.append_message(session, "user", "已有首条消息，避免测试进入路由模型")

    class FakeWeb:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        async def console_chat(self, *args, **kwargs):
            self.calls.append({"args": args, **kwargs})
            return SimpleNamespace(
                employee_id="emp-same", session_id=kwargs.get("session_id") or "plain-session",
                status="completed", final_text="ok", interrupts=[], event_ids=[], meta={},
            )

    reset_channel_runtime()
    app = build_component_app("channel")
    fake = FakeWeb()
    _channel_runtime("default")["web"] = fake

    def headers(user: str, role: str = "member") -> dict[str, str]:
        return {"X-CQ-User": user, "X-CQ-Role": role, "X-CQ-Tenant-ID": "default"}

    body = {
        "employee_id": "emp-same", "chat_id": session, "session_id": session,
        "user_id": "alice", "text": "hello",
    }
    try:
        with TestClient(app) as client:
            assert client.post(
                "/channels/web/message", headers=headers("outsider"), json=body
            ).status_code == 404
            for path, payload in (
                ("/channels/web/message", body),
                ("/channels/web/resume", {"session_id": session, "resume_value": "确认"}),
                ("/channels/web/branch", {"session_id": session, "user_id": "alice"}),
                ("/channels/web/steer", {"session_id": session, "text": "stop"}),
                ("/channels/web/stop", {"session_id": session}),
            ):
                assert client.post(path, headers=headers("carol"), json=payload).status_code == 403, path
            assert client.get(
                "/channels/web/state", headers=headers("carol"),
                params={"session_id": session},
            ).status_code == 200

            response = client.post("/channels/web/message", headers=headers("bob"), json=body)
            assert response.status_code == 200, response.text
            assert fake.calls[-1]["args"][2] == "bob"

            plain_session = get_or_create_session(
                db, "emp-same", "web", "plain-chat", "alice", tenant_id="default",
            )
            plain_body = {**body, "chat_id": "plain-chat", "session_id": plain_session}
            assert client.post(
                "/channels/web/message", headers=headers("bob"), json=plain_body
            ).status_code == 404
            assert client.post(
                "/channels/web/message", headers=headers("alice"), json=plain_body
            ).status_code == 200

            assert client.get(
                "/channels/web/state", headers=headers("outsider"),
                params={"session_id": session},
            ).status_code == 404

            db.execute(
                "UPDATE project SET status = 'archived' WHERE id = ? AND tenant_id = 'default'",
                (project["id"],),
            )
            for path, payload in (
                ("/channels/web/message", body),
                ("/channels/web/resume", {"session_id": session, "resume_value": "确认"}),
                ("/channels/web/branch", {"session_id": session}),
                ("/channels/web/steer", {"session_id": session, "text": "stop"}),
            ):
                assert client.post(path, headers=headers("alice"), json=payload).status_code == 409, path
            assert client.post(
                "/channels/web/stop", headers=headers("alice"), json={"session_id": session}
            ).status_code == 200
            assert client.get(
                "/channels/web/state", headers=headers("alice"),
                params={"session_id": session},
            ).status_code == 200

        audit_app = build_component_app("kernel")
        audit_recorder = AuditRecorder(db)
        for label, session_id, actor in (
            ("project-secret", session, "human:bob"),
            ("other-project-secret", "other-session", "human:alice"),
        ):
            if session_id == "other-session":
                other = projects.create(name="Other project", employee_id="emp-same", owner_id="alice")
                other_session = projects.create_session(other["id"], "alice")["session_id"]
                session_id = other_session
            audit_recorder.emit(
                employee_id="emp-same", event_type="message_in", actor=actor,
                session_id=session_id, payload={"text_preview": label},
            )
        with TestClient(audit_app) as kernel:
            visible = kernel.get("/audit/events", headers=headers("bob")).json()
            assert [item["payload"]["text_preview"] for item in visible["items"]] == ["project-secret"]
            all_events = kernel.get("/audit/events", headers=headers("alice", "admin")).json()
            assert {item["payload"]["text_preview"] for item in all_events["items"]} == {
                "project-secret", "other-project-secret",
            }
            projects.remove_member(project["id"], "bob")
            revoked = kernel.get("/audit/events", headers=headers("bob")).json()
            assert revoked["total"] == 0
            # 创建者即使是 session.user_id，也不能在项目成员关系失效后走
            # “本人会话”分支继续读取项目审计。
            db.execute(
                "UPDATE project SET owner_id = 'someone-else' WHERE id = ?",
                (project["id"],),
            )
            db.execute(
                "DELETE FROM project_member WHERE project_id = ? AND user_id = 'alice'",
                (project["id"],),
            )
            assert projects.role(project["id"], "alice") is None
            # alice 仍是请求头中的普通 member；不能走管理员全量分支。
            owner_revoked = kernel.get(
                "/audit/events", headers=headers("alice"), params={"session_id": session},
            ).json()
            assert owner_revoked["total"] == 0
    finally:
        reset_channel_runtime()


def test_shared_data_source_routes_each_handle_without_mutating_parent(db: Database) -> None:
    source = SharedTenantDataSource(db.url)
    assert isinstance(source, TenantDataSource)
    assert source.tenant_id == DEFAULT_TENANT_ID
    db_a = source.for_tenant("tenant-a")
    db_b = source.for_tenant("tenant-b")
    assert isinstance(db_a, Database)
    assert db_a.tenant_id == "tenant-a"
    assert db_b.tenant_id == "tenant-b"
    assert source.tenant_id == DEFAULT_TENANT_ID
    assert db_a.url == db_b.url == source.url == db.url

    # Store/Runner 可继续接收 Database 句柄；两个句柄只读写自己的租户行。
    assert ProjectStore(db_a).get("missing") is None
    db_a.execute(
        "INSERT INTO system_setting (key, value, updated_at, tenant_id) "
        "VALUES ('route-check', 'a', '2026-12-06T00:00:00+00:00', 'tenant-a')"
    )
    # Database 不会给手写 SQL 自动追加谓词；Store 必须使用句柄的 tenant_id。
    assert db_b.query(
        "SELECT value FROM system_setting WHERE key = 'route-check' AND tenant_id = ?",
        (db_b.tenant_id,),
    ) == []
    assert db_a.query(
        "SELECT value FROM system_setting WHERE key = 'route-check' AND tenant_id = ?",
        (db_a.tenant_id,),
    ) == [("a",)]


def test_cache_namespaces_are_tenant_specific_and_unambiguous() -> None:
    assert tenant_cache_key(DEFAULT_TENANT_ID, "model", "same") == "5:model4:same"
    assert tenant_cache_key("tenant-a", "model", "same") == "t:tenant-a:5:model4:same"
    assert tenant_cache_key("tenant-a", "a:b", "c") != tenant_cache_key(
        "tenant-a", "a", "b:c"
    )
    assert tenant_cache_key("tenant-a", "x") != tenant_cache_key("tenant-b", "x")


def test_kb_search_uses_runtime_tenant_collection(db: Database, monkeypatch) -> None:
    import asyncio

    from cangqing_product.runtime.kernel.runner.builtin_tools import _kb_search
    from cangqing_product.runtime.kernel.llm.base import ToolCall
    import cangqing_product.runtime.kernel.knowledge as knowledge_module
    import cangqing_product.runtime.kernel.llm.embeddings as embeddings_module

    captured = []

    class RecordingStore:
        backend = "local"

        def search(self, collection, vector, top_k=5):
            captured.append((collection, top_k))
            return [{"payload": {"file": "secret.md", "text": f"hit-{collection}"}, "score": 1.0}]

    monkeypatch.setattr(embeddings_module, "embed_one", lambda query, db: [1.0, 0.0])
    monkeypatch.setattr(
        knowledge_module, "get_vector_store", lambda **kwargs: RecordingStore()
    )
    result = asyncio.run(_kb_search(
        db.for_tenant("tenant-a"), "emp-same",
        ToolCall(id="call-1", name="kb.search", args={"query": "secret", "top_k": 2}),
    ))
    # 混合检索先按候选数（max(top_k*2, 10)）多召回再 RRF 融合
    assert captured and captured[0][0] == "tenant-a:emp-same"
    assert captured[0][1] >= 2
    assert result[0]["text"] == "hit-tenant-a:emp-same"


def test_default_thread_and_path_compatibility() -> None:
    assert tenant_thread_id(DEFAULT_TENANT_ID, "session-1") == "session-1"
    assert tenant_thread_id("tenant-a", "session-1") == "tenant:tenant-a:session-1"
    assert tenant_collection(DEFAULT_TENANT_ID, "emp-1") == "emp-1"
    assert tenant_collection("tenant-a", "emp-1") == "tenant-a:emp-1"
    assert tenant_object_key(DEFAULT_TENANT_ID, "projects", "p1") == "projects/p1"
    assert tenant_object_key("tenant-b", "projects", "p1") == "tenants/tenant-b/projects/p1"
