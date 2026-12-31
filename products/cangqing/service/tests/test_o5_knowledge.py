"""O5 独立知识场景平台：迁移、隔离、加工、检索、权限与 Agent 访问模式。"""

from __future__ import annotations

import io
import json
from urllib.parse import quote

import httpx
import pytest

from cangqing_product import background_jobs as jobs
from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_runtime as runtime
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product.bff import create_app
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.kernel.knowledge import keyword_index
from cangqing_product.runtime.storage.db import CURRENT_VERSION, Database
from cangqing_product.runtime.storage.vector import InMemoryVectorStore

TENANT = "default"
PASSWORD = "OpsPass123"


def _fake_vectors(texts, db=None):
    out = []
    for text in texts:
        vec = [0.0] * 64
        for index, byte in enumerate(str(text).encode("utf-8")):
            vec[(index * 13 + byte) % 64] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        out.append([v / norm for v in vec])
    return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge_storage"))
    monkeypatch.setenv("CQ_KB_FTS_PATH", str(tmp_path / "fts.db"))
    monkeypatch.setenv("CQ_KB_MODEL_DIR", str(tmp_path / "no-model"))
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    monkeypatch.setenv("CQ_TENANT_KEY", "default")
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    monkeypatch.delenv("CQ_RUNTIME_INPROCESS", raising=False)
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES (?,?,?,?,?,?,?)",
        ("emp-o5", "数学辅导 Agent", "math-pack", "1.0.0", "active", json.dumps({}), TENANT),
    )
    create_ops_account(
        db, username="opsadmin", password=PASSWORD, display_name="运营管理员",
        must_change_password=False,
    )
    store = InMemoryVectorStore()

    import cangqing_product.runtime.kernel.llm.embeddings as emb_mod
    import cangqing_product.runtime.storage.vector as vector_mod

    class _FakeModel:
        model = "BAAI/bge-small-zh-v1.5"
        dim = 64
        max_tokens = 256
        model_version = "fake-test"
        pooling = "mean"
        query_prefix = ""

        def embed_documents(self, texts):
            return _fake_vectors(texts)

        def embed_query(self, texts):
            return _fake_vectors(texts)

        def embed(self, texts):
            return _fake_vectors(texts)

    fake_model = _FakeModel()
    monkeypatch.setattr(emb_mod, "get_embedding_model", lambda db=None: fake_model)
    monkeypatch.setattr(emb_mod, "embed_texts", _fake_vectors)
    monkeypatch.setattr(emb_mod, "embed_one", lambda text, db=None, **k: _fake_vectors([text])[0])
    monkeypatch.setattr(vector_mod, "get_vector_store", lambda *a, **k: store)
    yield db, store
    db.close()


def _upload(db, scene_id, base_id, filename="lesson.md", content="# 函数\n\n函数单调性判断方法：求导或定义法。\n", **kwargs):
    return docs.upload_document(
        db, TENANT, "ops-1", scene_id, base_id,
        file_name=filename, raw=content.encode("utf-8"), **kwargs,
    )


def _publish_document(db, scene_id, document_id):
    asset = assets.sync_document_asset(db, TENANT, scene_id, document_id)
    for action in ("submit_review", "approve", "publish"):
        assets.add_asset_review(db, TENANT, scene_id, asset["id"], "ops-1", {
            "action": action, "reason": f"文档{action}",
        })
    return asset


def test_migration_082_creates_independent_tables_and_keeps_legacy(env):
    db, _store = env
    assert CURRENT_VERSION == "096"
    tables = db.table_names()
    for name in (
        "knowledge_scene", "knowledge_base", "knowledge_scene_document",
        "knowledge_document_version", "knowledge_scene_chunk",
        "knowledge_scene_agent_binding", "knowledge_ingest_run",
        "knowledge_index_outbox", "knowledge_config_version",
    ):
        assert name in tables
    # 旧表不被扩展 scene 字段
    doc_cols = {r[1] for r in db.query("PRAGMA table_info(knowledge_document)")}
    assert "scene_id" not in doc_cols and "knowledge_base_id" not in doc_cols
    chunk_cols = {r[1] for r in db.query("PRAGMA table_info(knowledge_chunk)")}
    assert "document_version_id" not in chunk_cols
    # 083 增量列
    base_cols = {r[1] for r in db.query("PRAGMA table_info(knowledge_base)")}
    assert {"index_embedding_profile", "previous_index_collection", "previous_embedding_profile"} <= base_cols
    run_cols = {r[1] for r in db.query("PRAGMA table_info(knowledge_ingest_run)")}
    assert {"total_pages", "processed_pages", "structured_ref", "embedding_profile"} <= run_cols


def test_scene_base_document_ingest_and_retrieval(env):
    db, store = env
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": "high-school-math",
        "name": "高中数学",
        "metadata_schema": {"fields": [
            {"key": "subject", "label": "学科", "type": "enum", "options": ["数学"], "required": True},
            {"key": "grade", "label": "年级", "type": "string"},
        ]},
    })
    assert scene["status"] == "draft"
    assert scene["metadata_schema_version"] == 1
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {
        "base_key": "textbooks", "name": "教材库",
    })
    # 元数据校验
    with pytest.raises(O5Error) as ei:
        _upload(db, scene["id"], base["id"], metadata={"unknown": "x"})
    assert ei.value.code == "KNOWLEDGE_METADATA_INVALID"
    result = _upload(
        db, scene["id"], base["id"], metadata={"subject": "数学", "grade": "高一"},
    )
    run_id = result["ingest_run_id"]
    outcome = ingestion.process_ingest_run(db, TENANT, run_id)
    assert outcome["status"] == "succeeded", outcome
    assert outcome["retrieval_health"] == "unavailable"  # 加工完成但尚未审核发布，不可检索
    _publish_document(db, scene["id"], result["document_id"])
    doc = docs.get_document_detail(db, TENANT, scene["id"], base["id"], result["document_id"])
    assert doc["status"] == "ready" and doc["current_version_id"] == result["version_id"]
    # O5 切片写入独立表，旧表不受影响
    assert int(db.query("SELECT COUNT(*) FROM knowledge_scene_chunk")[0][0]) > 0
    assert int(db.query("SELECT COUNT(*) FROM knowledge_chunk")[0][0]) == 0
    assert int(db.query("SELECT COUNT(*) FROM knowledge_document")[0][0]) == 0
    # 同名校验：新版本保留旧版本
    v2 = _upload(
        db, scene["id"], base["id"], content="# 函数\n\n更新后的函数单调性内容。\n",
        metadata={"subject": "数学"},
    )
    assert v2["document_id"] == result["document_id"]
    versions = docs.list_versions(db, TENANT, scene["id"], base["id"], result["document_id"])
    assert [v["version_no"] for v in versions] == [2, 1]
    # 新版本解析失败：旧版本继续可检索
    bad = _upload(
        db, scene["id"], base["id"], content="# 只有标题\n",
        metadata={"subject": "数学"},
    )
    outcome_bad = ingestion.process_ingest_run(db, TENANT, bad["ingest_run_id"])
    assert outcome_bad["status"] == "failed"
    doc_after = docs.get_document_detail(db, TENANT, scene["id"], base["id"], result["document_id"])
    assert doc_after["status"] == "ready"
    assert doc_after["current_version_id"] == result["version_id"]
    # 检索测试
    out = runtime.test_retrieval(
        db, TENANT, scene["id"], "函数单调性", knowledge_base_ids=[base["id"]],
        filters={"grade": "高一"},
    )
    assert out["retrieval_health"] == "healthy"
    assert out["results"], out
    assert out["results"][0]["source"]["knowledge_base_id"] == base["id"]
    with pytest.raises(O5Error) as ei2:
        runtime.test_retrieval(db, TENANT, scene["id"], "函数", filters={"nope": "x"})
    assert ei2.value.code == "KNOWLEDGE_FILTER_INVALID"
    # 激活场景（服务层）
    activated = scenes.activate_scene(db, TENANT, "ops-1", scene["id"])
    assert activated["status"] == "active"
    assert activated["retrieval_health"] == "healthy"


def test_soft_delete_outbox_and_cleanup(env):
    db, store = env
    scene = scenes.create_scene(db, TENANT, "ops-1", {"scene_key": "s-del", "name": "删除测试"})
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb1", "name": "KB1"})
    result = _upload(db, scene["id"], base["id"])
    ingestion.process_ingest_run(db, TENANT, result["ingest_run_id"])
    deleted = docs.soft_delete_document(
        db, TENANT, "ops-1", scene["id"], base["id"], result["document_id"], reason="test",
    )
    outbox_id = deleted["cleanup"]["outbox_id"]
    items, _page = docs.list_documents(db, TENANT, scene["id"], base["id"])
    assert items == []
    processed = ingestion.process_outbox(db, TENANT, outbox_id)
    assert processed["status"] == "succeeded"
    assert int(db.query("SELECT COUNT(*) FROM knowledge_scene_chunk")[0][0]) == 0
    assert int(db.query("SELECT COUNT(*) FROM knowledge_index_outbox WHERE status='succeeded'")[0][0]) >= 1
    delete_ops = int(db.query(
        "SELECT COUNT(*) FROM knowledge_index_outbox WHERE operation='delete' AND status='succeeded'"
    )[0][0])
    assert delete_ops == 1


def test_config_versioning_and_rollback(env):
    db, _store = env
    scene = scenes.create_scene(db, TENANT, "ops-1", {"scene_key": "s-cfg", "name": "配置测试"})
    schema_v2 = {"fields": [{"key": "subject", "label": "学科", "type": "string"}]}
    updated = scenes.put_metadata_schema(db, TENANT, "ops-1", scene["id"], schema_v2, reason="add")
    assert updated["version"] == 2
    rolled = scenes.rollback_metadata_schema(db, TENANT, "ops-1", scene["id"], 1, reason="rollback")
    assert rolled["version"] == 3 and rolled["schema"] == {"fields": []}
    cfg = scenes.put_retrieval_config(
        db, TENANT, "ops-1", scene["id"], None, {"top_k": 5, "candidate_k": 20}, reason="tune",
    )
    assert cfg["version"] == 2 and cfg["effective"]["top_k"] == 5
    with pytest.raises(O5Error) as ei:
        scenes.put_retrieval_config(db, TENANT, "ops-1", scene["id"], None, {"unknown": 1})
    assert ei.value.code == "KNOWLEDGE_RETRIEVAL_CONFIG_INVALID"


def test_agent_binding_and_access_modes(env):
    db, _store = env
    scene = scenes.create_scene(db, TENANT, "ops-1", {"scene_key": "s-agent", "name": "Agent 场景"})
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "KB"})
    up = _upload(db, scene["id"], base["id"])
    ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    _publish_document(db, scene["id"], up["document_id"])
    scenes.activate_scene(db, TENANT, "ops-1", scene["id"])
    # 默认 legacy 模式不查 O5
    assert runtime.get_employee_access_mode(db, TENANT, "emp-o5") == "legacy"
    runtime.set_employee_access_mode(db, TENANT, "emp-o5", "scene")
    trace: dict = {}
    # 未绑定：空结果 + KNOWLEDGE_SCENE_NOT_BOUND，不回退 legacy
    hits = runtime.search_for_agent(db, TENANT, "emp-o5", "函数", top_k=5, trace=trace)
    assert hits == []
    assert trace.get("code") == "KNOWLEDGE_SCENE_NOT_BOUND"
    # 绑定身份后检索命中 O5
    db.execute(
        "INSERT INTO knowledge_scene_agent_binding "
        "(id, tenant_id, scene_id, employee_id, access_mode, status, retrieval_profile, "
        "created_by, created_at) VALUES (?,?,?,?, 'read', 'active', '{}', 'ops-1', ?)",
        ("bind-1", TENANT, scene["id"], "emp-o5", scenes.iso_value(None) or "2026-01-01T00:00:00+00:00"),
    )
    hits = runtime.search_for_agent(db, TENANT, "emp-o5", "函数单调性", top_k=5)
    assert hits and hits[0]["source"]["scene_id"] == scene["id"]
    read = runtime.read_agent_chunks(
        db, TENANT, "emp-o5", doc_id=up["document_id"], start=0, limit=3,
    )
    assert read["chunks"] and read["source"]["scene_id"] == scene["id"]
    # 撤销绑定立即失效
    db.execute(
        "UPDATE knowledge_scene_agent_binding SET status='revoked' WHERE id='bind-1'"
    )
    trace2: dict = {}
    assert runtime.search_for_agent(db, TENANT, "emp-o5", "函数", top_k=5, trace=trace2) == []
    assert trace2.get("code") == "KNOWLEDGE_SCENE_NOT_BOUND"


@pytest.mark.asyncio
async def test_builtin_kb_tools_dispatch_by_access_mode(env):
    db, _store = env
    scene = scenes.create_scene(db, TENANT, "ops-1", {"scene_key": "s-tool", "name": "工具场景"})
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "KB"})
    up = _upload(db, scene["id"], base["id"])
    ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    scenes.activate_scene(db, TENANT, "ops-1", scene["id"])
    runtime.set_employee_access_mode(db, TENANT, "emp-o5", "scene")
    db.execute(
        "INSERT INTO knowledge_scene_agent_binding "
        "(id, tenant_id, scene_id, employee_id, access_mode, status, retrieval_profile, "
        "created_by, created_at) VALUES (?,?,?,?, 'read', 'active', '{}', 'ops-1', ?)",
        ("bind-tool", TENANT, scene["id"], "emp-o5", "2026-01-01T00:00:00+00:00"),
    )
    from cangqing_product.runtime.kernel.llm.base import ToolCall
    from cangqing_product.runtime.kernel.runner.builtin_tools import _kb_read, _kb_search

    hits = await _kb_search(
        db, "emp-o5", ToolCall(id="t1", name="kb.search", args={"query": "函数单调性", "top_k": 3}),
        state={},
    )
    assert isinstance(hits, list) and hits, hits
    assert hits[0]["source"]["scene_id"] == scene["id"]
    read = await _kb_read(
        db, "emp-o5",
        ToolCall(id="t2", name="kb.read", args={"doc_id": up["document_id"], "start": 0, "count": 2}),
        state={},
    )
    assert read["chunks"] and read["source"]["scene_id"] == scene["id"]
    # 撤销授权后 scene 模式返回空，不回退 legacy
    db.execute("UPDATE knowledge_scene_agent_binding SET status='revoked' WHERE id='bind-tool'")
    empty = await _kb_search(
        db, "emp-o5", ToolCall(id="t3", name="kb.search", args={"query": "函数", "top_k": 3}),
        state={},
    )
    assert empty == []


@pytest.mark.asyncio
async def test_old_knowledge_facade_rejects_member_writes(env, monkeypatch):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://bff.local"
    ) as client:
        response = await client.post(
            "/api/knowledge/folders",
            headers={"x-cq-user": "member-1", "x-cq-role": "member", "x-cq-tenant-id": "default"},
            json={"employee_id": "emp-o5", "name": "x"},
        )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_ops_api_permissions_reauth_and_response_envelope(env):
    db, _store = env
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops.local"
    ) as client:
        login = await client.post(
            "/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD},
        )
        assert login.status_code == 200
        assert OPS_SESSION_COOKIE in client.cookies

        created = await client.post(
            "/api/ops/knowledge/scenes",
            json={"scene_key": "api-math", "name": "API 数学", "retrieval_config": {"top_k": 6}},
        )
        assert created.status_code == 409, created.text
        scene = scenes.create_scene(
            db, TENANT, "opsadmin",
            {"scene_key": "api-math", "name": "API 数学", "retrieval_config": {"top_k": 6}},
        )
        assert scene["status"] == "draft"
        scene_id = scene["id"]

        base_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene_id}/bases",
            json={"base_key": "kb-api", "name": "API 知识库"},
        )
        assert base_resp.status_code == 200, base_resp.text
        base_id = base_resp.json()["data"]["id"]

        upload = await client.post(
            f"/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents",
            files={"file": ("lesson.md", b"# \xe5\x87\xbd\xe6\x95\xb0\n\n\xe5\x87\xbd\xe6\x95\xb0\xe5\x8d\x95\xe8\xb0\x83\xe6\x80\xa7\xe5\x88\xa4\xe6\x96\xad\xe3\x80\x82\n", "text/markdown")},
            data={"source": "upload", "metadata": "{}"},
        )
        assert upload.status_code == 202, upload.text
        upload_data = upload.json()["data"]
        assert upload_data["status"] == "queued"

        # 未提供 reauth：激活必须 403 KNOWLEDGE_REAUTH_REQUIRED
        no_reauth = await client.post(
            f"/api/ops/knowledge/scenes/{scene_id}/activate",
            headers={"X-Ops-Reason": quote("启用测试")},
        )
        assert no_reauth.status_code == 403
        assert no_reauth.json()["error"]["code"] in (
            "KNOWLEDGE_REAUTH_REQUIRED", "KNOWLEDGE_SCENE_NOT_READY",
        )
        reauth = await client.post("/api/ops/auth/reauth", json={"password": PASSWORD})
        token = reauth.json()["token"]
        # 缺少原因：400
        no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene_id}/activate",
            headers={"X-Ops-Reauth": token},
        )
        # 未提供原因必须 400（上面不带原因）
        assert no_reason.status_code == 400
        assert no_reason.json()["error"]["code"] == "KNOWLEDGE_REASON_REQUIRED"

        # 触发后台任务处理上传（复用统一 background_job）
        summary = jobs.run_due_for_tenant(TENANT, db=db, limit=10)
        assert summary["claimed"] >= 1
        detail = await client.get(
            f"/api/ops/knowledge/scenes/{scene_id}/bases/{base_id}/documents/{upload_data['document_id']}"
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["data"]["status"] == "ready"

        # 再次 reauth 后启用成功
        token2 = (await client.post("/api/ops/auth/reauth", json={"password": PASSWORD})).json()["token"]
        activated = await client.post(
            f"/api/ops/knowledge/scenes/{scene_id}/activate",
            headers={"X-Ops-Reauth": token2, "X-Ops-Reason": quote("启用场景")},
        )
        assert activated.status_code == 200, activated.text
        assert activated.json()["data"]["status"] == "active"

        # 检索测试（read 权限即可）
        tested = await client.post(
            f"/api/ops/knowledge/scenes/{scene_id}/retrieval-test",
            json={"query": "函数单调性", "knowledge_base_ids": [base_id], "top_k": 3},
        )
        assert tested.status_code == 200, tested.text
        body = tested.json()["data"]
        assert body["results"] and body["results"][0]["source"]["scene_id"] == scene_id

        # 知识列表响应包
        listed = await client.get("/api/ops/knowledge/scenes")
        assert listed.status_code == 200
        payload = listed.json()
        assert payload["data"] and "page" in payload and payload["page"]["limit"] == 20

        # 未知过滤字段 422
        bad_filter = await client.post(
            f"/api/ops/knowledge/scenes/{scene_id}/retrieval-test",
            json={"query": "x", "filters": {"unknown": "y"}},
        )
        assert bad_filter.status_code == 422
