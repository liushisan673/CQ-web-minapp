"""WP17：统一智能体资产调用（迁移 090、统一检索/读取、授权与发布过滤、
不隐式回退、调用监控、带图 Word 组合导出、PDF 暂未开通、工具与运营 API 权限/审计）。"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from cangqing_product import background_jobs  # noqa: F401 - 确保任务模块可导入
from cangqing_product import knowledge_asset_hub as hub
from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_exams as exams
from cangqing_product import knowledge_graph as graph
from cangqing_product import knowledge_images as images
from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product import knowledge_standards as standards
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.vector import InMemoryVectorStore

TENANT = "default"
PASSWORD = "OpsPass123"
EMP = "emp-wp17"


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
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_wp17.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge_storage"))
    monkeypatch.setenv("CQ_KB_FTS_PATH", str(tmp_path / "fts.db"))
    monkeypatch.setenv("CQ_KB_MODEL_DIR", str(tmp_path / "no-model"))
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    monkeypatch.setenv("CQ_TENANT_KEY", "default")
    db = Database()
    db.init()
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
        max_tokens = 512
        model_version = "fake-test"
        pooling = "cls"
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
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES (?,?,?,?,?,?,?)",
        (EMP, "测试智能体", "pack-1", "1.0.0", "active",
         json.dumps({"knowledge_access_mode": "scene"}), TENANT),
    )
    yield db, store
    db.close()


def _png(color: str = "#3366cc", size: tuple[int, int] = (64, 48)) -> bytes:
    from PIL import Image

    img = Image.new("RGB", size, color)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _setup_scene(db, key="s-wp17", name="统一资产场景", activate=True):
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": key, "name": name, "scene_type": "education",
    })
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "测试库"})
    up = docs.upload_document(
        db, TENANT, "ops-1", scene["id"], base["id"],
        file_name="physics.md",
        raw="# 第一章 力学\n\n力是物体对物体的作用，浮力方向竖直向上。\n".encode("utf-8"),
    )
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    assert outcome["status"] == "succeeded"
    doc_asset = assets.sync_document_asset(db, TENANT, scene["id"], up["document_id"])
    for action in ("submit_review", "approve", "publish"):
        assets.add_asset_review(db, TENANT, scene["id"], doc_asset["id"], "ops-1", {
            "action": action, "reason": f"文档{action}",
        })
    if activate:
        scene = scenes.activate_scene(db, TENANT, "ops-1", scene["id"])
    return scene, base, up


def _bind(db, scene_id, email_id=EMP, auth=None):
    profile = {"asset_auth": auth} if auth is not None else {}
    binding_id = f"bind-{scene_id[:8]}"
    db.execute(
        "INSERT INTO knowledge_scene_agent_binding "
        "(id, tenant_id, scene_id, employee_id, access_mode, status, retrieval_profile, created_by, created_at) "
        "VALUES (?,?,?,?,'read','active',?,'ops-1',?)",
        (binding_id, TENANT, scene_id, email_id, json.dumps(profile, ensure_ascii=False),
         "2026-12-30T00:00:00+00:00"),
    )
    return binding_id


def _publish_image(db, scene_id, image_id):
    for action in ("submit_review", "approve", "publish"):
        images.image_action(db, TENANT, scene_id, image_id, "ops-1", {
            "action": action, "reason": f"图片{action}",
        })


def _publish_entity(db, scene_id, entity_id):
    for action in ("submit_review", "approve", "publish"):
        graph.entity_action(db, TENANT, scene_id, entity_id, "ops-1", {
            "action": action, "reason": f"实体{action}",
        }, _base_id(db, scene_id))


def _publish_relation(db, scene_id, relation_id):
    for action in ("submit_review", "approve", "publish"):
        graph.relation_action(db, TENANT, scene_id, relation_id, "ops-1", {
            "action": action, "reason": f"关系{action}",
        }, _base_id(db, scene_id))


def _publish_paper(db, scene_id, paper_id):
    for action in ("submit_review", "approve", "publish"):
        exams.paper_action(db, TENANT, scene_id, paper_id, "ops-1", {
            "action": action, "reason": f"试卷{action}",
        })


def _publish_question(db, scene_id, question_id):
    for action in ("submit_review", "approve", "publish"):
        exams.question_action(db, TENANT, scene_id, question_id, "ops-1", {
            "action": action, "reason": f"试题{action}",
        })


def _publish_standard(db, scene_id, standard_id):
    for action in ("submit_review", "approve", "publish"):
        standards.standard_action(db, TENANT, scene_id, standard_id, "ops-1", {
            "action": action, "reason": f"标准{action}",
        })


def _base_id(db, scene_id):
    rows = db.query(
        "SELECT id FROM knowledge_base WHERE tenant_id = ? AND scene_id = ? ORDER BY created_at ASC LIMIT 1",
        (TENANT, scene_id),
    )
    assert rows, "scene must have a knowledge base"
    return str(rows[0][0])


def _setup_assets(db, scene_id, up):
    """创建并发布各类型资产，同时保留部分草稿/未发布资产用于过滤断言。"""
    base_id = _base_id(db, scene_id)
    raw1 = _png("#3366cc", (64, 48))
    img1 = images.create_image_from_upload(
        db, TENANT, scene_id, "ops-1", raw=raw1, file_name="img1.png",
        body={"title": "物理配图 浮力示意图", "caption": "浮力示意图", "image_type": "diagram",
              "subject": "物理", "knowledge_base_id": base_id},
    )
    _publish_image(db, scene_id, img1["image_id"])
    raw2 = _png("#cc3366", (48, 48))
    img2 = images.create_image_from_upload(
        db, TENANT, scene_id, "ops-1", raw=raw2, file_name="img2.png",
        body={"title": "物理配图 压强示意图", "caption": "压强示意图", "image_type": "diagram", "knowledge_base_id": base_id},
    )
    _publish_image(db, scene_id, img2["image_id"])
    img_draft = images.create_image_from_upload(
        db, TENANT, scene_id, "ops-1", raw=_png("#66cc33", (40, 40)),
        file_name="draft.png", body={"title": "物理配图 草稿图", "knowledge_base_id": base_id},
    )
    image1_id = img1["image_id"]
    image2_id = img2["image_id"]
    draft_image_id = img_draft["image_id"]

    paper = exams.create_paper(db, TENANT, scene_id, "ops-1", {
        "title": "2025 年八年级物理期末考试", "year": 2025, "region": "安徽",
        "exam_type": "final", "subject": "物理", "knowledge_base_id": base_id,
    })
    _publish_paper(db, scene_id, paper["id"])
    q_pub = exams.create_question(db, TENANT, scene_id, "ops-1", {
        "paper_id": paper["id"], "question_no": "1", "question_type": "single_choice",
        "stem": "关于浮力的说法正确的是（ ）", "options": [{"key": "A", "text": "浮力方向竖直向上"}],
        "answer": "A", "analysis": "浮力方向竖直向上。", "difficulty": "easy",
        "score": 3, "image_ids": [image1_id, draft_image_id],
    })
    _publish_question(db, scene_id, q_pub["id"])
    q_draft = exams.create_question(db, TENANT, scene_id, "ops-1", {
        "paper_id": paper["id"], "question_no": "2", "question_type": "fill_blank",
        "stem": "浮力草稿题：尚未发布",
    })
    # 标准知识（绑定已入库文档）
    std = standards.create_standard(db, TENANT, scene_id, "ops-1", {
        "standard_type": "curriculum_standard", "title": "物理课程标准（浮力）",
        "summary": "浮力课程标准与教学要求", "document_id": up["document_id"],
    })
    _publish_standard(db, scene_id, std["id"])
    std_draft = standards.create_standard(db, TENANT, scene_id, "ops-1", {
        "standard_type": "curriculum_standard", "title": "物理课程标准草稿",
        "summary": "草稿标准", "document_id": up["document_id"],
    })
    # 图谱知识点
    kp = graph.create_entity(db, TENANT, scene_id, "ops-1", {
        "name": "浮力", "entity_type": "knowledge_point", "knowledge_base_id": base_id,
        "properties": {"subject": "物理"}, "aliases": ["浮力概念"],
    })
    _publish_entity(db, scene_id, kp["id"])
    kp2 = graph.create_entity(db, TENANT, scene_id, "ops-1", {
        "name": "压强", "entity_type": "knowledge_point", "knowledge_base_id": base_id,
    })
    _publish_entity(db, scene_id, kp2["id"])
    rel = graph.create_relation(db, TENANT, scene_id, "ops-1", {
        "source_entity_id": kp["id"], "target_entity_id": kp2["id"],
        "relation_type": "related_to", "knowledge_base_id": base_id,
    })
    _publish_relation(db, scene_id, rel["id"])
    kp_draft = graph.create_entity(db, TENANT, scene_id, "ops-1", {
        "name": "浮力草稿实体", "entity_type": "knowledge_point", "knowledge_base_id": base_id,
    })
    rel_draft = graph.create_relation(db, TENANT, scene_id, "ops-1", {
        "source_entity_id": kp["id"], "target_entity_id": kp_draft["id"],
        "relation_type": "related_to", "knowledge_base_id": base_id,
    })
    return {
        "image1": image1_id, "image2": image2_id, "draft_image": draft_image_id,
        "paper": paper["id"], "question": q_pub["id"], "draft_question": q_draft["id"],
        "standard": std["id"], "draft_standard": std_draft["id"],
        "kp": kp["id"], "kp2": kp2["id"], "rel": rel["id"],
        "draft_kp": kp_draft["id"], "draft_rel": rel_draft["id"],
    }


def test_wp17_ingestion_queues_optional_graph_extraction(env, monkeypatch):
    db, _store = env
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": "s-wp17-auto-graph", "name": "自动图谱抽取场景",
        "scene_type": "education",
    })
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {
        "base_key": "kb-auto-graph", "name": "自动图谱抽取知识库",
    })
    graph.save_graph_config(
        db, {"enabled": True}, actor="ops-1", reason="开启自动图谱抽取",
    )
    captured = []

    def _enqueue(_db, tenant_id, scene_id, actor, body):
        captured.append({
            "tenant_id": tenant_id, "scene_id": scene_id, "actor": actor, "body": body,
        })
        return {"job_id": "graph-job-test", "status": "pending"}

    monkeypatch.setattr(graph, "enqueue_graph_extract", _enqueue)
    up = docs.upload_document(
        db, TENANT, "ops-1", scene["id"], base["id"],
        file_name="graph-source.md",
        raw="# 浮力\n\n浮力方向竖直向上，浮力大小等于排开液体的重力。\n".encode("utf-8"),
    )
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    assert outcome["status"] == "succeeded"
    assert len(captured) == 1
    queued = captured[0]
    assert queued["tenant_id"] == TENANT and queued["scene_id"] == scene["id"]
    assert queued["body"]["source_asset_ids"]
    assert queued["body"]["knowledge_base_id"] == base["id"]
    assert queued["body"]["idempotency_key"] == f"ingest:{up['document_id']}:{up['version_id']}"
    asset = db.query(
        "SELECT status FROM knowledge_asset WHERE id = ? AND tenant_id = ?",
        (queued["body"]["source_asset_ids"][0], TENANT),
    )[0]
    assert asset[0] == "ready"
    detail = docs.get_document_detail(db, TENANT, scene["id"], base["id"], up["document_id"])
    assert detail["latest_ingest_run"]["parser_result"]["graph_extract_job_id"] == "graph-job-test"


def test_wp17_migration_unified_search_read_and_authorization(env):
    db, _store = env
    from cangqing_product.runtime.storage import db as db_mod

    assert db_mod.CURRENT_VERSION == "093"
    assert "knowledge_asset_call_log" in db_mod.TABLES
    assert "knowledge_asset_call_log" in db.table_names()
    service_root = Path(__file__).resolve().parents[1]
    assert (service_root / "migrations" / "090_o5_asset_call_log.sql").is_file()
    assert (service_root / "migrations" / "sqlite" / "090_o5_asset_call_log.sql").is_file()
    assert len(list((service_root / "migrations").glob("*.sql"))) == len(
        list((service_root / "migrations" / "sqlite").glob("*.sql"))
     ) == 93

    scene, _base, up = _setup_scene(db, key="s-wp17-all", name="统一资产检索场景")
    assets = _setup_assets(db, scene["id"], up)
    full_auth = {
        "types": ["document", "standard", "image", "question", "exam_paper", "knowledge_point", "graph"],
    }
    _bind(db, scene["id"], auth=full_auth)

    # 统一检索：各类型仅返回已发布资产，且来源结构一致
    image_hits = hub.search_assets(
        db, TENANT, EMP, "浮力", kind="image", top_k=5, user_id="u1", session_id="s1",
    )
    assert [h["id"] for h in image_hits] == [assets["image1"]]
    assert image_hits[0]["kind"] == "image"
    assert image_hits[0]["source"]["asset_type"] == "image"
    assert image_hits[0]["source"]["scene_id"] == scene["id"]
    assert "blob_key" not in json.dumps(image_hits)

    question_hits = hub.search_assets(db, TENANT, EMP, "浮力", kind="question", top_k=5)
    assert [h["id"] for h in question_hits] == [assets["question"]]
    assert assets["draft_question"] not in [h["id"] for h in question_hits]
    assert question_hits[0]["source"]["question_id"] == assets["question"]
    assert question_hits[0]["metadata"]["has_answer"] is True

    paper_hits = hub.search_assets(db, TENANT, EMP, "物理", kind="exam_paper", top_k=5)
    assert [h["id"] for h in paper_hits] == [assets["paper"]]
    assert paper_hits[0]["source"]["paper_id"] == assets["paper"]

    standard_hits = hub.search_assets(db, TENANT, EMP, "浮力", kind="standard", top_k=5)
    assert [h["id"] for h in standard_hits] == [assets["standard"]]
    assert standard_hits[0]["source"]["standard_id"] == assets["standard"]

    kp_hits = hub.search_assets(db, TENANT, EMP, "浮力", kind="knowledge_point", top_k=5)
    assert [h["id"] for h in kp_hits] == [assets["kp"]]
    assert kp_hits[0]["source"]["entity_id"] == assets["kp"]
    graph_hits = hub.search_assets(db, TENANT, EMP, "浮力", kind="graph", top_k=5)
    assert [h["id"] for h in graph_hits] == [assets["kp"]]

    doc_hits = hub.search_assets(db, TENANT, EMP, "浮力", kind="document", top_k=5)
    assert doc_hits and doc_hits[0]["kind"] == "document"
    assert doc_hits[0]["source"]["asset_type"] == "document"
    assert doc_hits[0]["source"]["scene_id"] == scene["id"]
    assert doc_hits[0]["source"]["document_id"] == up["document_id"]

    # 统一读取：详情与来源，过滤未发布子项，不暴露 blob_key
    image_read = hub.read_asset(db, TENANT, EMP, kind="image", asset_id=assets["image1"])
    assert image_read["kind"] == "image" and image_read["image"]["content_available"] is True
    assert "blob_key" not in json.dumps(image_read)
    question_read = hub.read_asset(db, TENANT, EMP, kind="question", asset_id=assets["question"])
    assert question_read["question"]["answer"] == "A"
    assert [img["image_id"] for img in question_read["question"]["images"]] == [assets["image1"]]
    paper_read = hub.read_asset(db, TENANT, EMP, kind="exam_paper", asset_id=assets["paper"])
    assert [q["id"] for q in paper_read["paper"]["questions"]] == [assets["question"]]
    standard_read = hub.read_asset(db, TENANT, EMP, kind="standard", asset_id=assets["standard"])
    assert standard_read["standard"]["title"].startswith("物理课程标准")
    kp_read = hub.read_asset(db, TENANT, EMP, kind="knowledge_point", asset_id=assets["kp"])
    assert [r["id"] for r in kp_read["entity"]["relations"]] == [assets["rel"]]
    doc_read = hub.read_asset(db, TENANT, EMP, kind="document", doc_id=up["document_id"])
    assert doc_read["kind"] == "document" and doc_read.get("chunks")

    # 未绑定 Agent / legacy 模式 / 未授权类型 / 未发布 / 白名单外 / 跨场景
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES (?,?,?,?,?,?,?)",
        ("emp-unbound", "未绑定", "p", "1", "active",
         json.dumps({"knowledge_access_mode": "scene"}), TENANT),
    )
    with pytest.raises(O5Error) as no_bind:
        hub.search_assets(db, TENANT, "emp-unbound", "浮力", kind="image")
    assert no_bind.value.code == "ASSET_SCENE_NOT_BOUND"

    with pytest.raises(O5Error) as unpublished:
        hub.read_asset(db, TENANT, EMP, kind="image", asset_id=assets["draft_image"])
    assert unpublished.value.code == "ASSET_NOT_PUBLISHED"
    with pytest.raises(O5Error) as draft_q:
        hub.read_asset(db, TENANT, EMP, kind="question", asset_id=assets["draft_question"])
    assert draft_q.value.code == "ASSET_NOT_PUBLISHED"
    with pytest.raises(O5Error) as draft_std:
        hub.read_asset(db, TENANT, EMP, kind="standard", asset_id=assets["draft_standard"])
    assert draft_std.value.code == "ASSET_NOT_PUBLISHED"
    with pytest.raises(O5Error) as draft_kp:
        hub.read_asset(db, TENANT, EMP, kind="knowledge_point", asset_id=assets["draft_kp"])
    assert draft_kp.value.code == "ASSET_NOT_PUBLISHED"

    # 限制授权类型与图片白名单
    restricted_auth = {"types": ["image"], "image_ids": [assets["image1"]]}
    db.execute(
        "UPDATE knowledge_scene_agent_binding SET retrieval_profile = ? "
        "WHERE tenant_id = ? AND scene_id = ? AND employee_id = ?",
        (json.dumps({"asset_auth": restricted_auth}), TENANT, scene["id"], EMP),
    )
    with pytest.raises(O5Error) as denied_kind:
        hub.search_assets(db, TENANT, EMP, "浮力", kind="question")
    assert denied_kind.value.code == "ASSET_PERMISSION_DENIED"
    allowed_images = hub.search_assets(db, TENANT, EMP, "物理配图", kind="image")
    assert [h["id"] for h in allowed_images] == [assets["image1"]]
    with pytest.raises(O5Error) as denied_allowlist:
        hub.read_asset(db, TENANT, EMP, kind="image", asset_id=assets["image2"])
    assert denied_allowlist.value.code == "ASSET_PERMISSION_DENIED"

    # 跨场景未绑定资产不可读
    scene2, _b2, _up2 = _setup_scene(db, key="s-wp17-other", name="另一场景")
    other_base = scenes.create_base(db, TENANT, "ops-1", scene2["id"], {"base_key": "other-kb", "name": "另一知识库"})
    other_img = images.create_image_from_upload(
        db, TENANT, scene2["id"], "ops-1", raw=_png("#996633", (32, 32)),
        file_name="other.png", body={"title": "另一场景图片", "knowledge_base_id": other_base["id"]},
    )
    _publish_image(db, scene2["id"], other_img["image_id"])
    with pytest.raises(O5Error) as cross:
        hub.read_asset(db, TENANT, EMP, kind="image", asset_id=other_img["image_id"])
    assert cross.value.code == "ASSET_NOT_FOUND"

    # 文档统一检索禁止隐式回退 legacy 模式
    db.execute(
        "UPDATE employee SET config = ? WHERE id = ? AND tenant_id = ?",
        (json.dumps({"knowledge_access_mode": "legacy"}), EMP, TENANT),
    )
    db.execute(
        "UPDATE knowledge_scene_agent_binding SET retrieval_profile = ? "
        "WHERE tenant_id = ? AND scene_id = ? AND employee_id = ?",
        (json.dumps({"asset_auth": full_auth}), TENANT, scene["id"], EMP),
    )
    with pytest.raises(O5Error) as legacy:
        hub.search_assets(db, TENANT, EMP, "浮力", kind="document")
    assert legacy.value.code == "ASSET_DOCUMENT_MODE_LEGACY"

    # 调用监控：成功与拒绝均有记录
    logs, page = hub.list_call_logs(db, TENANT, scene_id=scene["id"], limit=50)
    assert page["total"] >= 8
    statuses = {item["status"] for item in logs}
    assert "ok" in statuses and "denied" in statuses
    assert any(item["kind"] == "image" and item["action"] == "search" and item["employee_id"] == EMP
               for item in logs)
    assert all(item["duration_ms"] >= 0 for item in logs)


@pytest.mark.asyncio
async def test_wp17_word_export_embedded_images_auth_and_tools(env):
    db, _store = env
    scene, _base, up = _setup_scene(db, key="s-wp17-export", name="组合导出场景")
    assets = _setup_assets(db, scene["id"], up)
    full_auth = {
        "types": ["document", "standard", "image", "question", "exam_paper", "knowledge_point", "graph"],
    }
    _bind(db, scene["id"], auth=full_auth)
    project = ProjectStore(db).create(name="组合导出项目", employee_id=EMP, owner_id="u1")

    payload = {
        "title": "浮力组合讲义",
        "filename": "交付/浮力组合讲义.docx",
        "blocks": [
            {"type": "heading", "text": "学习目标", "level": 1},
            {"type": "paragraph", "text": "掌握浮力的方向与测量方法。"},
            {"type": "image", "image_id": assets["image1"], "caption": "浮力示意图"},
            {"type": "question", "question_id": assets["question"], "include_answer": True,
             "include_analysis": True, "include_images": True},
            {"type": "standard", "standard_id": assets["standard"]},
            {"type": "knowledge_point", "entity_id": assets["kp"]},
            {"type": "document_excerpt", "query": "浮力", "top_k": 1},
        ],
    }
    result = hub.export_document(
        db, TENANT, EMP, payload, user_id="u1", project_id=project["id"],
    )
    assert result["ok"] is True and result["format"] == "docx"
    assert result["path"] == "交付/浮力组合讲义.docx"
    assert result["pending_review"] is True and result["change_set_id"]
    assert result["size"] > 0 and result["sha256"]
    embedded_ids = [item["image_id"] for item in result["embedded_images"]]
    assert assets["image1"] in embedded_ids
    # 试题引用的草稿图片未发布 → 跳过并告警，不嵌入
    assert any(item["image_id"] == assets["draft_image"] for item in result["skipped_images"])
    assert any("question_image_skipped" in w for w in result["warnings"])
    source_types = {item.get("asset_type") for item in result["sources"]}
    assert {"image", "question", "standard", "knowledge_point", "document"} <= source_types
    # 待审查变更已登记到项目工作区（不直接覆盖正式文件）
    svc = ChangeService(db, store=ProjectStore(db))
    detail = svc.get_change_set_detail(project["id"], result["change_set_id"])
    items = detail.get("items") or detail.get("changes") or []
    assert any(str(item.get("new_path") or item.get("path") or "") == "交付/浮力组合讲义.docx"
               for item in items)

    # 生成字节本身包含真实内嵌媒体与文本
    data, meta = hub.build_export_docx(db, TENANT, EMP, payload, user_id="u1")
    assert meta["size"] == len(data) and meta["embedded_images"]
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        assert any(name.startswith("word/media/") for name in names)
        xml = zf.read("word/document.xml").decode("utf-8")
        assert "浮力组合讲义" in xml
        assert "关于浮力的说法正确的是" in xml
        assert "答案：A" in xml
        assert "物理课程标准" in xml

    # PDF 未开通明确 501，不伪造
    with pytest.raises(O5Error) as pdf:
        hub.export_document(db, TENANT, EMP, {**payload, "format": "pdf"}, project_id=project["id"])
    assert pdf.value.code == "ASSET_EXPORT_FORMAT_UNAVAILABLE" and pdf.value.status == 501
    with pytest.raises(O5Error) as no_project:
        hub.export_document(db, TENANT, EMP, payload)
    assert no_project.value.code == "ASSET_EXPORT_PROJECT_REQUIRED"

    # 显式未授权/未发布/不存在图片拒绝导出
    db.execute(
        "UPDATE knowledge_scene_agent_binding SET retrieval_profile = ? "
        "WHERE tenant_id = ? AND scene_id = ? AND employee_id = ?",
        (json.dumps({"asset_auth": {"types": ["image", "question", "document"],
                                    "image_ids": [assets["image1"]]}}),
         TENANT, scene["id"], EMP),
    )
    with pytest.raises(O5Error) as denied_img:
        hub.export_document(db, TENANT, EMP, {
            "title": "越权图片", "blocks": [{"type": "image", "image_id": assets["image2"]}],
        }, project_id=project["id"])
    assert denied_img.value.code == "ASSET_PERMISSION_DENIED"
    with pytest.raises(O5Error) as unpublished_img:
        hub.export_document(db, TENANT, EMP, {
            "title": "草稿图片", "blocks": [{"type": "image", "image_id": assets["draft_image"]}],
        }, project_id=project["id"])
    assert unpublished_img.value.code == "ASSET_PERMISSION_DENIED" or \
        unpublished_img.value.code == "ASSET_NOT_PUBLISHED"
    with pytest.raises(O5Error) as missing_img:
        hub.export_document(db, TENANT, EMP, {
            "title": "不存在图片", "blocks": [{"type": "image", "image_id": "not-exist"}],
        }, project_id=project["id"])
    assert missing_img.value.code == "ASSET_NOT_FOUND"

    # 将已发布教材图片 materialize 到项目工作区（生成待审查图片文件）
    materialized = hub.materialize_image(
        db, TENANT, EMP, assets["image1"], path="教材图片/浮力示意图.png",
        project_id=project["id"], user_id="u1",
    )
    assert materialized["ok"] is True
    assert materialized["path"] == "教材图片/浮力示意图.png"
    assert materialized["work_path"] == "/work/教材图片/浮力示意图.png"
    assert materialized["pending_review"] is True and materialized["change_set_id"]
    assert "blob_key" not in json.dumps(materialized)
    with pytest.raises(O5Error) as mat_draft:
        hub.materialize_image(db, TENANT, EMP, assets["draft_image"], project_id=project["id"])
    assert mat_draft.value.code == "ASSET_NOT_PUBLISHED"

    # 恢复完整授权后测试内置工具装配与调用
    db.execute(
        "UPDATE knowledge_scene_agent_binding SET retrieval_profile = ? "
        "WHERE tenant_id = ? AND scene_id = ? AND employee_id = ?",
        (json.dumps({"asset_auth": full_auth}), TENANT, scene["id"], EMP),
    )
    session = ProjectStore(db).create_session(project["id"], "u1")
    session_id = str(session.get("id") or session.get("session_id") or "")
    assert session_id
    turn_ctx = ChangeContext(
        session_id=session_id, employee_id=EMP, user_id="u1",
        origin_type="web_session", origin_id=session_id,
        turn_key=f"{session_id}:test-turn",
    )
    expected_cs_id, _ = ChangeService(
        db, store=ProjectStore(db),
    )._get_or_create_change_set(project["id"], turn_ctx)
    specs, fns = await build_builtin_tools(
        db, EMP, ["asset.search", "asset.read", "asset.export", "asset.materialize"],
        session_id=session_id, user_id="u1", change_context=turn_ctx,
    )
    assert {"asset.search", "asset.read", "asset.export", "asset.materialize"} <= {s.name for s in specs}
    mat_tool = await fns["asset.materialize"](ToolCall(
        id="t5", name="asset.materialize", args={"image_id": assets["image1"]},
    ))
    assert mat_tool.get("ok") is True and mat_tool["path"].startswith("教材图片/")
    assert mat_tool["change_set_id"] == expected_cs_id
    search_out = await fns["asset.search"](ToolCall(
        id="t1", name="asset.search", args={"query": "浮力", "kind": "question"},
    ))
    assert isinstance(search_out, list) and search_out[0]["id"] == assets["question"]
    read_out = await fns["asset.read"](ToolCall(
        id="t2", name="asset.read", args={"kind": "knowledge_point", "asset_id": assets["kp"]},
    ))
    assert read_out["kind"] == "knowledge_point" and read_out["entity"]["name"] == "浮力"
    tool_export = await fns["asset.export"](ToolCall(
        id="t3", name="asset.export", args={
            "title": "工具导出讲义",
            "blocks": [
                {"type": "paragraph", "text": "工具导出的内容"},
                {"type": "image", "image_id": assets["image1"]},
            ],
        },
    ))
    assert tool_export.get("ok") is True and tool_export.get("path", "").endswith(".docx")
    assert tool_export.get("change_set_id")
    assert assets["image1"] in [i["image_id"] for i in tool_export["embedded_images"]]

    # 工具未授权错误以结构化 error 返回（不抛异常、不隐式回退）
    db.execute(
        "UPDATE knowledge_scene_agent_binding SET retrieval_profile = ? "
        "WHERE tenant_id = ? AND scene_id = ? AND employee_id = ?",
        (json.dumps({"asset_auth": {"types": ["document"]}}), TENANT, scene["id"], EMP),
    )
    denied_tool = await fns["asset.search"](ToolCall(
        id="t4", name="asset.search", args={"query": "浮力", "kind": "image"},
    ))
    assert denied_tool["error"] == "ASSET_PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_wp17_ops_api_asset_calls_export_and_binding_auth(env):
    db, _store = env
    scene, _base, up = _setup_scene(db, key="s-wp17-api", name="统一资产 API 场景")
    assets = _setup_assets(db, scene["id"], up)
    other_scene, _b2, _u2 = _setup_scene(db, key="s-wp17-api-other", name="隔离场景")
    full_auth = {
        "types": ["document", "standard", "image", "question", "exam_paper", "knowledge_point", "graph"],
    }
    binding_id = _bind(db, scene["id"], auth={"types": ["document"]})
    project = ProjectStore(db).create(name="API 导出项目", employee_id=EMP, owner_id="u1")
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES (?,?,?,?,0,?,?) ON CONFLICT (role_id) DO NOTHING",
        ("role-readonly-hub", "只读", "仅知识只读", json.dumps(["ops.knowledge.read"]), now, now),
    )
    create_ops_account(
        db, username="opsread", password=PASSWORD, display_name="只读运营",
        role_id="role-readonly-hub", must_change_password=False,
    )
    from cangqing_product.bff import create_app

    app = create_app()

    async def _reauth(client: httpx.AsyncClient) -> str:
        resp = await client.post("/api/ops/auth/reauth", json={"password": PASSWORD})
        assert resp.status_code == 200, resp.text
        return resp.json()["token"]

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as client:
        login = await client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD})
        assert login.status_code == 200 and OPS_SESSION_COOKIE in client.cookies
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as anon:
            assert (await anon.get("/api/ops/knowledge/asset-hub/meta")).status_code == 401
            assert (await anon.get(
                f"/api/ops/knowledge/scenes/{scene['id']}/asset-calls",
            )).status_code == 401

        meta = await client.get("/api/ops/knowledge/asset-hub/meta")
        assert meta.status_code == 200
        mdata = meta.json()["data"]
        assert "image" in mdata["kinds"] and mdata["export_formats"] == ["docx"]
        assert mdata["pdf_status"] == "not_available"

        # 绑定资产授权：原因 + reauth + 审计
        auth_url = (
            f"/api/ops/knowledge/scenes/{scene['id']}/agent-bindings/{binding_id}/asset-auth"
        )
        no_reason = await client.put(auth_url, json={"asset_auth": full_auth})
        assert no_reason.status_code == 400
        no_reauth = await client.put(
            auth_url, json={"asset_auth": full_auth},
            headers={"X-Ops-Reason": quote("扩展 Agent 资产授权")},
        )
        assert no_reauth.status_code == 403
        assert no_reauth.json()["error"]["code"] == "KNOWLEDGE_REAUTH_REQUIRED"
        bad_auth = await client.put(
            auth_url, json={"asset_auth": {"types": ["unknown"]}},
            headers={"X-Ops-Reason": quote("非法授权"), "X-Ops-Reauth": await _reauth(client)},
        )
        assert bad_auth.status_code == 422
        updated = await client.put(
            auth_url, json={"asset_auth": full_auth},
            headers={"X-Ops-Reason": quote("扩展 Agent 资产授权"), "X-Ops-Reauth": await _reauth(client)},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["data"]["retrieval_profile"]["asset_auth"]["types"] == full_auth["types"]

        # 产生真实调用日志后查询监控
        hub.search_assets(db, TENANT, EMP, "浮力", kind="image", tool="asset.search")
        hub.search_assets(db, TENANT, EMP, "浮力", kind="question", tool="asset.search")
        calls = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-calls",
            params={"employee_id": EMP, "kind": "image"},
        )
        assert calls.status_code == 200
        call_items = calls.json()["data"]
        assert call_items and call_items[0]["kind"] == "image" and call_items[0]["status"] == "ok"

        # 运营端组合导出（原因 + 审计）
        export_body = {
            "employee_id": EMP,
            "project_id": project["id"],
            "title": "API 组合导出",
            "blocks": [
                {"type": "paragraph", "text": "API 导出正文"},
                {"type": "image", "image_id": assets["image1"]},
            ],
        }
        export_no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export", json=export_body,
        )
        assert export_no_reason.status_code == 400
        export_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export", json=export_body,
            headers={"X-Ops-Reason": quote("导出组合 Word 讲义")},
        )
        assert export_resp.status_code == 200, export_resp.text
        edata = export_resp.json()["data"]
        assert edata["ok"] is True and edata["path"].endswith(".docx")
        assert assets["image1"] in [i["image_id"] for i in edata["embedded_images"]]
        pdf_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export",
            json={**export_body, "format": "pdf"},
            headers={"X-Ops-Reason": quote("尝试导出 PDF")},
        )
        assert pdf_resp.status_code == 501
        assert pdf_resp.json()["error"]["code"] == "ASSET_EXPORT_FORMAT_UNAVAILABLE"

        # 场景隔离
        cross_calls = await client.get(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/asset-calls",
        )
        assert cross_calls.status_code == 200 and cross_calls.json()["page"]["total"] == 0
        cross_export = await client.post(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/asset-export",
            json=export_body, headers={"X-Ops-Reason": quote("跨场景导出")},
        )
        assert cross_export.status_code == 403
        assert cross_export.json()["error"]["code"] == "ASSET_SCENE_NOT_BOUND"

        # 审计
        actions = {
            str(r[0]) for r in db.query(
                "SELECT DISTINCT action FROM ops_audit_log WHERE action IN "
                "('knowledge.agent_binding.asset_auth.update','knowledge.asset.export')",
            )
        }
        assert {"knowledge.agent_binding.asset_auth.update", "knowledge.asset.export"} <= actions

    # 只读账号：可读不可写
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as readonly:
        login = await readonly.post("/api/ops/auth/login", json={"username": "opsread", "password": PASSWORD})
        assert login.status_code == 200
        assert (await readonly.get("/api/ops/knowledge/asset-hub/meta")).status_code == 200
        assert (await readonly.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-calls",
        )).status_code == 200
        denied_auth = await readonly.put(
            auth_url, json={"asset_auth": full_auth},
            headers={"X-Ops-Reason": quote("尝试改授权")},
        )
        assert denied_auth.status_code == 403
        denied_export = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export",
            json=export_body, headers={"X-Ops-Reason": quote("尝试导出")},
        )
        assert denied_export.status_code == 403
