"""运营端内部智能体模块：独立会话/权限校验 + 复用 kernel 员工/技能能力转发。"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI, Request

from cangqing_product.bff import create_app
from cangqing_product.ops import create_ops_account
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def ops_db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'ops_agents.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    db = Database()
    db.init()
    create_ops_account(
        db,
        username="opsadmin",
        password="OpsPass123",
        display_name="运营管理员",
        must_change_password=False,
    )
    now = "2026-12-28T00:00:00+00:00"
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('agent_reader', '智能体只读', '', ?, 0, ?, ?)",
        (json.dumps(["ops.agent.read"]), now, now),
    )
    create_ops_account(
        db,
        username="reader",
        password="ReaderPass123",
        role_id="agent_reader",
        must_change_password=False,
    )
    yield db
    db.close()


def _kernel_app() -> tuple[FastAPI, list[dict]]:
    calls: list[dict] = []
    app = FastAPI()

    @app.get("/employees")
    async def list_employees(request: Request):
        calls.append({"method": "GET", "path": "/employees", "headers": dict(request.headers)})
        return {"items": [{"employee_id": "e1", "name": "学科助手", "status": "active"}], "total": 1}

    @app.post("/employees/import")
    async def import_employee(request: Request):
        body = await request.body()
        calls.append(
            {
                "method": "POST",
                "path": "/employees/import",
                "headers": dict(request.headers),
                "body_len": len(body),
            }
        )
        return {
            "employee": {"employee_id": "uploaded-agent", "name": "上传的智能体", "status": "active"},
            "official_keys": ["persona.system_prompt"],
        }

    @app.put("/employees/{employee_id}/prompt")
    async def update_prompt(employee_id: str, request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append(
            {
                "method": "PUT",
                "path": f"/employees/{employee_id}/prompt",
                "headers": dict(request.headers),
                "payload": payload,
            }
        )
        return {
            "employee": {"employee_id": employee_id, "name": "更新后的智能体", "status": "active"},
            "official": {"persona.system_prompt": payload.get("system_prompt")},
        }

    @app.get("/knowledge/documents")
    async def list_knowledge_documents(employee_id: str, page: int = 1, page_size: int = 100):
        calls.append({"method": "GET", "path": "/knowledge/documents", "employee_id": employee_id})
        return {"items": [{"id": "doc1", "filename": "课程标准.md", "source": "pack", "folder_id": "", "ingest_status": "ready"}], "total": 1}

    @app.get("/knowledge/documents/{doc_id}")
    async def get_knowledge_document(doc_id: str, employee_id: str):
        calls.append({"method": "GET", "path": f"/knowledge/documents/{doc_id}", "employee_id": employee_id})
        return {
            "id": doc_id,
            "employee_id": employee_id,
            "filename": "课程标准.md",
            "content": "# 课程标准\\n\\n教学目标与评价要求。",
        }

    @app.get("/knowledge/folders")
    async def list_knowledge_folders(employee_id: str):
        calls.append({"method": "GET", "path": "/knowledge/folders", "employee_id": employee_id})
        return {"items": [], "total": 0}

    @app.post("/knowledge/documents/{doc_id}/move")
    async def move_knowledge_document(doc_id: str, request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append({"method": "POST", "path": f"/knowledge/documents/{doc_id}/move", "payload": payload})
        return {"detail": "ok"}

    @app.post("/knowledge/folders")
    async def create_knowledge_folder(request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append({"method": "POST", "path": "/knowledge/folders", "payload": payload})
        return {"folder": {"id": "folder1", "name": payload["name"]}, "items": []}

    @app.post("/knowledge/rebuild")
    async def rebuild_knowledge(request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append({"method": "POST", "path": "/knowledge/rebuild", "payload": payload})
        return {"indexed": 1}

    @app.get("/knowledge/retrieval")
    async def get_knowledge_retrieval():
        calls.append({"method": "GET", "path": "/knowledge/retrieval"})
        return {"embedding": {"active": "bge"}}

    @app.post("/knowledge/retrieval/test")
    async def test_knowledge_retrieval(request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append({"method": "POST", "path": "/knowledge/retrieval/test", "payload": payload})
        return {"embedding": {"dim": 384}}

    @app.get("/employees/{employee_id}/skills")
    async def list_skills(employee_id: str):
        calls.append({"method": "GET", "path": f"/employees/{employee_id}/skills"})
        return {"items": [{"id": "s1", "name": "组题规范", "instruction": "x", "enabled": True}], "total": 1}

    return app, calls


async def _client():
    kernel_app, calls = _kernel_app()
    app = create_app(
        kernel_base_url="http://kernel.internal",
        kernel_transport=httpx.ASGITransport(app=kernel_app),
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops.local"
    )
    return client, calls


async def test_agents_requires_ops_session(ops_db):
    client, calls = await _client()
    async with client:
        response = await client.get("/api/ops/agents")
    assert response.status_code == 401
    assert calls == []


async def test_agents_forward_with_ops_identity_and_audit(ops_db):
    client, calls = await _client()
    async with client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"username": "opsadmin", "password": "OpsPass123"},
        )
        assert login.status_code == 200

        listed = await client.get("/api/ops/agents")
        assert listed.status_code == 200
        assert listed.json()["items"][0]["employee_id"] == "e1"
        headers = calls[-1]["headers"]
        assert headers["x-cq-user"] == "opsadmin"
        assert headers["x-cq-role"] == "admin"
        assert headers["x-cq-tenant-id"] == "default"

        uploaded = await client.post(
            "/api/ops/agents/import",
            files={"file": ("pack.zip", b"PK-test-zip-bytes", "application/zip")},
            data={"employee_id": "uploaded-agent"},
        )
        assert uploaded.status_code == 200
        assert uploaded.json()["employee"]["employee_id"] == "uploaded-agent"
        import_call = next(c for c in calls if c["path"] == "/employees/import")
        assert import_call["body_len"] > 0
        assert "multipart/form-data" in import_call["headers"]["content-type"]

        prompt = await client.put(
            "/api/ops/agents/uploaded-agent/prompt",
            json={"system_prompt": "你是学科助手", "onboarding": "上岗知识"},
            headers={"X-Ops-Reason": "%E8%B0%83%E6%95%B4%E6%8F%90%E7%A4%BA%E8%AF%8D"},
        )
        assert prompt.status_code == 200
        prompt_call = next(c for c in calls if c["path"].endswith("/prompt"))
        assert prompt_call["payload"]["system_prompt"] == "你是学科助手"

        skills = await client.get("/api/ops/agents/uploaded-agent/skills")
        assert skills.status_code == 200
        assert skills.json()["items"][0]["name"] == "组题规范"

    audit_rows = ops_db.query(
        "SELECT action, target_id, reason, result FROM ops_audit_log "
        "WHERE action IN ('ops.agent.import_pack', 'ops.agent.prompt_update') ORDER BY created_at"
    )
    actions = {str(row[0]) for row in audit_rows}
    assert "ops.agent.import_pack" in actions
    assert "ops.agent.prompt_update" in actions
    prompt_audit = next(row for row in audit_rows if row[0] == "ops.agent.prompt_update")
    assert prompt_audit[2] == "调整提示词"
    assert prompt_audit[3] == "success"


def test_ops_agents_reuses_real_kernel_employee_and_skill_flow(ops_db):
    """端到端（ASGI 进程内）：创建智能体 → 改提示词 → 上下岗 → 技能 CRUD。"""
    import asyncio

    from cangqing_product.runtime.services.app import build_component_app

    kernel_app = build_component_app("kernel")
    app = create_app(
        kernel_base_url="http://kernel.internal",
        kernel_transport=httpx.ASGITransport(app=kernel_app),
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://ops.local"
        ) as client:
            login = await client.post(
                "/api/ops/auth/login",
                json={"username": "opsadmin", "password": "OpsPass123"},
            )
            assert login.status_code == 200

            created = await client.post(
                "/api/ops/agents",
                json={
                    "employee_id": "smoke-agent",
                    "name": "冒烟测试智能体",
                    "industry": "通用",
                    "capability": "用于验证运营端智能体管理链路",
                    "system_prompt": "你是冒烟测试智能体",
                    "onboarding": "初始上岗知识",
                    "taboos": ["不得编造"],
                },
            )
            assert created.status_code == 200, created.text
            assert created.json()["employee"]["employee_id"] == "smoke-agent"

            detail = await client.get("/api/ops/agents/smoke-agent")
            assert detail.status_code == 200
            assert "persona.system_prompt" in detail.json()["official"]

            prompt = await client.put(
                "/api/ops/agents/smoke-agent/prompt",
                json={"system_prompt": "更新后的提示词", "onboarding": "更新后的上岗知识"},
            )
            assert prompt.status_code == 200

            offboarded = await client.post(
                "/api/ops/agents/smoke-agent/status", json={"status": "offboarded"}
            )
            assert offboarded.status_code == 200
            assert offboarded.json()["employee"]["status"] == "offboarded"

            skill = await client.post(
                "/api/ops/agents/smoke-agent/skills",
                json={
                    "name": "组题规范",
                    "description": "测试技能",
                    "instruction": "按学段与题型组织题目",
                    "scope": "custom",
                    "execution_type": "instruction",
                },
            )
            assert skill.status_code == 200, skill.text
            skill_id = skill.json()["skill"]["id"]

            listed = await client.get("/api/ops/agents/smoke-agent/skills")
            assert listed.status_code == 200
            assert any(item["id"] == skill_id for item in listed.json()["items"])

            updated = await client.put(
                f"/api/ops/agents/smoke-agent/skills/{skill_id}",
                json={"name": "组题规范 V2", "instruction": "更新后的技能指令"},
            )
            assert updated.status_code == 200

            disabled = await client.post(
                f"/api/ops/agents/smoke-agent/skills/{skill_id}/disable"
            )
            assert disabled.status_code == 200

            revisions = await client.get(
                f"/api/ops/agents/smoke-agent/skills/{skill_id}/revisions"
            )
            assert revisions.status_code == 200
            assert len(revisions.json()["items"]) >= 1

            deleted = await client.delete(
                f"/api/ops/agents/smoke-agent/skills/{skill_id}"
            )
            assert deleted.status_code == 200

    asyncio.run(run())


def test_ops_agents_real_upload_import_pack(ops_db):
    """端到端（ASGI 进程内）：上传 zip 场景包并进入详情/提示词修改。"""
    import asyncio
    import base64
    import io
    import zipfile
    from pathlib import Path

    from cangqing_product.runtime.services.app import build_component_app

    pack_dir = Path(__file__).resolve().parents[4] / "examples" / "packs" / "general-assistant"
    assert (pack_dir / "pack.yaml").is_file()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_path in sorted(pack_dir.rglob("*")):
            if file_path.is_file():
                archive.write(file_path, file_path.relative_to(pack_dir).as_posix())
        # Kernel 的 legacy library 只摄取 md/txt；O5 产品层必须额外保存场景包图片附件。
        archive.writestr(
            "knowledge/library/pack-reference.png",
            base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADUlEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"),
        )
    zip_bytes = buffer.getvalue()

    kernel_app = build_component_app("kernel")
    app = create_app(
        kernel_base_url="http://kernel.internal",
        kernel_transport=httpx.ASGITransport(app=kernel_app),
    )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://ops.local"
        ) as client:
            login = await client.post(
                "/api/ops/auth/login",
                json={"username": "opsadmin", "password": "OpsPass123"},
            )
            assert login.status_code == 200

            uploaded = await client.post(
                "/api/ops/agents/import",
                files={"file": ("general-assistant.zip", zip_bytes, "application/zip")},
            )
            assert uploaded.status_code == 200, uploaded.text
            employee_id = uploaded.json()["employee"]["employee_id"]
            assert employee_id
            assert uploaded.json()["knowledge_import"]["images"] == 1
            assert uploaded.json()["knowledge_import"]["documents"] >= 1

            native_scene = ops_db.query(
                "SELECT id,status FROM knowledge_scene WHERE tenant_id='default' AND scene_key='agent-knowledge'"
            )
            assert len(native_scene) == 1 and native_scene[0][1] == "active"
            native_base = ops_db.query(
                "SELECT id,name FROM knowledge_base WHERE tenant_id='default' AND scene_id=?",
                (native_scene[0][0],),
            )
            assert len(native_base) == 1
            native_binding = ops_db.query(
                "SELECT retrieval_profile FROM knowledge_scene_agent_binding WHERE tenant_id='default' AND scene_id=? AND employee_id=? AND status='active'",
                (native_scene[0][0], employee_id),
            )
            assert len(native_binding) == 1
            binding_profile = json.loads(native_binding[0][0])
            assert binding_profile["knowledge_base_ids"] == [native_base[0][0]]
            assert "standard" in binding_profile["asset_auth"]["types"]
            assert "image" in binding_profile["asset_auth"]["types"]
            image_count = ops_db.query(
                "SELECT COUNT(*) FROM knowledge_image_asset WHERE tenant_id='default' AND scene_id=?",
                (native_scene[0][0],),
            )[0][0]
            image_directory = ops_db.query(
                "SELECT id FROM knowledge_directory WHERE tenant_id='default' AND scene_id=? AND knowledge_base_id=? AND name='智能体标准知识'",
                (native_scene[0][0], native_base[0][0]),
            )
            image_links = ops_db.query(
                "SELECT COUNT(*) FROM knowledge_directory_asset WHERE tenant_id='default' AND scene_id=? AND directory_id=?",
                (native_scene[0][0], image_directory[0][0]),
            )[0][0]
            assert image_count == 1
            assert len(image_directory) == 1 and image_links == 1
            employee_config = ops_db.query(
                "SELECT config FROM employee WHERE tenant_id='default' AND id=?",
                (employee_id,),
            )
            expected_mode = "scene" if binding_profile.get("pack_import_complete") else "hybrid"
            assert json.loads(employee_config[0][0])["knowledge_access_mode"] == expected_mode
            pack_document_ids = binding_profile.get("pack_import_document_ids", [])
            assert pack_document_ids
            for pack_document_id in pack_document_ids:
                ops_db.execute(
                    "UPDATE knowledge_scene_document SET status='ready' WHERE tenant_id='default' AND id=?",
                    (pack_document_id,),
                )
            from cangqing_product import knowledge_ingestion
            knowledge_ingestion._finalize_agent_pack_import(
                ops_db, "default", native_scene[0][0], native_base[0][0],
            )
            completed_config = ops_db.query(
                "SELECT config FROM employee WHERE tenant_id='default' AND id=?",
                (employee_id,),
            )
            assert json.loads(completed_config[0][0])["knowledge_access_mode"] == "scene"

            legacy_overview = await client.get(f"/api/ops/agents/{employee_id}/knowledge-overview")
            assert legacy_overview.status_code == 200
            legacy_payload = legacy_overview.json()
            assert any(
                folder.get("name") == "智能体标准知识"
                for folder in legacy_payload.get("folders", {}).get("items", [])
            )

            detail = await client.get(f"/api/ops/agents/{employee_id}")
            assert detail.status_code == 200
            assert "persona.system_prompt" in detail.json()["official"]

            prompt = await client.put(
                f"/api/ops/agents/{employee_id}/prompt",
                json={"system_prompt": "上传后修改的提示词", "onboarding": "上传后修改的上岗知识"},
            )
            assert prompt.status_code == 200

            skills = await client.get(f"/api/ops/agents/{employee_id}/skills")
            assert skills.status_code == 200
            assert isinstance(skills.json()["items"], list)

    asyncio.run(run())


async def test_read_only_ops_role_cannot_write_agents(ops_db):
    client, calls = await _client()
    async with client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"username": "reader", "password": "ReaderPass123"},
        )
        assert login.status_code == 200

        listed = await client.get("/api/ops/agents")
        assert listed.status_code == 200

        denied = await client.post(
            "/api/ops/agents/import",
            files={"file": ("pack.zip", b"PK-test", "application/zip")},
        )
        assert denied.status_code == 403
        assert "ops.agent.manage" in denied.json()["detail"]
        assert not any(c["path"] == "/employees/import" for c in calls)

        denied_prompt = await client.put(
            "/api/ops/agents/e1/prompt",
            json={"system_prompt": "x", "onboarding": ""},
        )
        assert denied_prompt.status_code == 403
        assert not any(c["path"].endswith("/prompt") for c in calls)


async def test_ops_agent_knowledge_routes_forward_scoped_payloads_and_permissions(ops_db):
    client, calls = await _client()
    async with client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"username": "opsadmin", "password": "OpsPass123"},
        )
        assert login.status_code == 200

        imported = await client.post(
            "/api/ops/agents/import",
            files={"file": ("pack.zip", b"PK-test", "application/zip")},
        )
        assert imported.status_code == 200
        native_scenes = ops_db.query(
            "SELECT id,name,status FROM knowledge_scene WHERE tenant_id='default' AND scene_key='agent-knowledge'"
        )
        native_bases = ops_db.query(
            "SELECT id,name,base_key,status FROM knowledge_base WHERE tenant_id='default' AND scene_id=?",
            (native_scenes[0][0],),
        )
        native_bindings = ops_db.query(
            "SELECT employee_id,status,retrieval_profile FROM knowledge_scene_agent_binding WHERE tenant_id='default' AND scene_id=?",
            (native_scenes[0][0],),
        )
        assert len(native_scenes) == 1
        assert native_scenes[0][1:] == ("智能体场景", "active")
        assert len(native_bases) == 1
        assert native_bases[0][1] == "上传的智能体"
        assert native_bases[0][3] == "active"
        assert native_bindings[0][0:2] == ("uploaded-agent", "active")
        assert json.loads(native_bindings[0][2])["knowledge_base_ids"] == [native_bases[0][0]]
        assert json.loads(native_bindings[0][2])["asset_auth"]["types"] == ["document", "standard", "image", "question", "exam_paper", "knowledge_point", "graph"]

        manual_base = await client.post(
            f"/api/ops/knowledge/scenes/{native_scenes[0][0]}/bases",
            json={"base_key": "manual-extra", "name": "手动额外知识库", "base_type": "document"},
        )
        assert manual_base.status_code == 409
        manual_binding = await client.post(
            f"/api/ops/knowledge/scenes/{native_scenes[0][0]}/agent-bindings",
            json={"employee_id": "uploaded-agent", "access_mode": "read", "retrieval_profile": {}},
        )
        assert manual_binding.status_code == 409

        assert any(call["path"] == "/knowledge/folders" and call["method"] == "POST" for call in calls)
        assert any(call["path"] == "/knowledge/documents/doc1/move" for call in calls)
        migrated_docs = ops_db.query(
            "SELECT id,status FROM knowledge_scene_document WHERE tenant_id='default' AND scene_id=? AND knowledge_base_id=?",
            (native_scenes[0][0], native_bases[0][0]),
        )
        assert len(migrated_docs) == 1
        assert migrated_docs[0][1] in {"queued", "processing", "ready"}

        knowledge_agents = await client.get("/api/ops/knowledge/agents")
        assert knowledge_agents.status_code == 200

        listed = await client.get("/api/ops/agents/e1/knowledge/documents?page=1&page_size=100")
        assert listed.status_code == 200
        assert listed.json()["items"][0]["filename"] == "课程标准.md"
        assert calls[-1]["employee_id"] == "e1"

        created = await client.post(
            "/api/ops/agents/e1/knowledge/folders",
            json={"employee_id": "e1", "name": "智能体标准知识", "parent_id": None},
        )
        assert created.status_code == 200
        assert calls[-1]["payload"]["employee_id"] == "e1"

        rebuilt = await client.post(
            "/api/ops/agents/e1/knowledge/rebuild",
            json={"employee_id": "e1"},
        )
        assert rebuilt.status_code == 200
        assert calls[-1]["payload"]["employee_id"] == "e1"

        retrieval = await client.get("/api/ops/agents/e1/knowledge/retrieval")
        assert retrieval.status_code == 200
        tested = await client.post(
            "/api/ops/agents/e1/knowledge/retrieval/test",
            json={"text": "课程标准是什么"},
        )
        assert tested.status_code == 200
        assert calls[-1]["payload"]["text"] == "课程标准是什么"

    actions = {
        str(row[0]) for row in ops_db.query(
            "SELECT action FROM ops_audit_log WHERE action LIKE 'ops.knowledge.%'"
        )
    }
    assert "ops.knowledge.documents_list" in actions
    assert "ops.knowledge.folder_create" in actions
