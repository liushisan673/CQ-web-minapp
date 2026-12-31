"""WP18：运营端调用质量评估与导出预览（评估配置/聚合指标/阈值评估状态、
结构化预览块与图片授权、未发布跳过、PDF 501、监控留痕、运营 API 权限/审计）。"""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx
import pytest

from cangqing_product import knowledge_asset_hub as hub
from cangqing_product import knowledge_exams as exams
from cangqing_product import knowledge_graph as graph
from cangqing_product import knowledge_images as images
from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product import knowledge_standards as standards
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.vector import InMemoryVectorStore

TENANT = "default"
PASSWORD = "OpsPass123"
EMP = "emp-wp18"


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
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_wp18.db'}")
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


def _publish_document(db, scene_id, document_id):
    asset = assets.sync_document_asset(db, TENANT, scene_id, document_id)
    for action in ("submit_review", "approve", "publish"):
        assets.add_asset_review(db, TENANT, scene_id, asset["id"], "ops-1", {
            "action": action, "reason": f"文档{action}",
        })
    return asset


def _setup_scene(db, key="s-wp18", name="调用质量场景"):
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": key, "name": name, "scene_type": "education",
    })
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "测试库"})
    up = docs.upload_document(
        db, TENANT, "ops-1", scene["id"], base["id"], file_name="physics.md",
        raw="# 第一章 力学\n\n力是物体对物体的作用，浮力方向竖直向上。\n".encode("utf-8"),
    )
    assert ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])["status"] == "succeeded"
    _publish_document(db, scene["id"], up["document_id"])
    scene = scenes.activate_scene(db, TENANT, "ops-1", scene["id"])
    return scene, base, up


def _bind(db, scene_id, auth=None):
    profile = {"asset_auth": auth} if auth is not None else {}
    db.execute(
        "INSERT INTO knowledge_scene_agent_binding "
        "(id, tenant_id, scene_id, employee_id, access_mode, status, retrieval_profile, created_by, created_at) "
        "VALUES (?,?,?,?,'read','active',?,'ops-1',?)",
        (f"bind18-{scene_id[:8]}", TENANT, scene_id, EMP,
         json.dumps(profile, ensure_ascii=False), "2026-12-30T00:00:00+00:00"),
    )


def _publish(entity_kind, db, scene_id, item_id):
    publisher = {
        "image": images.image_action,
        "entity": graph.entity_action,
        "relation": graph.relation_action,
        "paper": exams.paper_action,
        "question": exams.question_action,
        "standard": standards.standard_action,
    }[entity_kind]
    for action in ("submit_review", "approve", "publish"):
        publisher(db, TENANT, scene_id, item_id, "ops-1", {
            "action": action, "reason": f"{entity_kind}:{action}",
        })


def _setup_export_assets(db, scene_id, up):
    base_rows = db.query(
        "SELECT id FROM knowledge_base WHERE tenant_id = ? AND scene_id = ? ORDER BY created_at ASC LIMIT 1",
        (TENANT, scene_id),
    )
    base_id = str(base_rows[0][0])
    img1 = images.create_image_from_upload(
        db, TENANT, scene_id, "ops-1", raw=_png("#3366cc", (64, 48)),
        file_name="img1.png",
        body={"title": "浮力示意图", "caption": "浮力方向", "image_type": "diagram", "knowledge_base_id": base_id},
    )
    _publish("image", db, scene_id, img1["image_id"])
    img2 = images.create_image_from_upload(
        db, TENANT, scene_id, "ops-1", raw=_png("#cc3366", (48, 48)),
        file_name="img2.png", body={"title": "压强示意图", "knowledge_base_id": base_id},
    )
    _publish("image", db, scene_id, img2["image_id"])
    img_draft = images.create_image_from_upload(
        db, TENANT, scene_id, "ops-1", raw=_png("#66cc33", (40, 40)),
        file_name="draft.png", body={"title": "草稿图", "knowledge_base_id": base_id},
    )
    paper = exams.create_paper(db, TENANT, scene_id, "ops-1", {
        "title": "2025 物理期末试卷", "year": 2025, "region": "安徽",
        "exam_type": "final", "subject": "物理", "knowledge_base_id": base_id,
    })
    _publish("paper", db, scene_id, paper["id"])
    question = exams.create_question(db, TENANT, scene_id, "ops-1", {
        "paper_id": paper["id"], "question_no": "1", "question_type": "single_choice",
        "stem": "关于浮力的说法正确的是（ ）",
        "options": [{"key": "A", "text": "浮力方向竖直向上"}],
        "answer": "A", "analysis": "浮力方向竖直向上。", "score": 3,
        "image_ids": [img1["image_id"], img_draft["image_id"]],
    })
    _publish("question", db, scene_id, question["id"])
    std = standards.create_standard(db, TENANT, scene_id, "ops-1", {
        "standard_type": "curriculum_standard", "title": "物理课程标准（浮力）",
        "summary": "浮力课程标准与要求", "document_id": up["document_id"],
    })
    _publish("standard", db, scene_id, std["id"])
    kp = graph.create_entity(db, TENANT, scene_id, "ops-1", {
        "name": "浮力", "entity_type": "knowledge_point", "knowledge_base_id": base_id, "properties": {"subject": "物理"},
    })
    _publish("entity", db, scene_id, kp["id"])
    return {
        "image1": img1["image_id"], "image2": img2["image_id"],
        "draft_image": img_draft["image_id"], "paper": paper["id"],
        "question": question["id"], "standard": std["id"], "kp": kp["id"],
    }


def _insert_log(
    db, scene_id, *, employee_id="emp-a", status="ok", kind="image", tool="asset.search",
    action="search", error_code="", hit_count=1, denied_count=0, duration_ms=100,
    created_at=None,
):
    moment = created_at or datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO knowledge_asset_call_log "
        "(id, tenant_id, scene_id, employee_id, user_id, session_id, tool, action, kind, "
        "asset_id, query, status, error_code, hit_count, denied_count, duration_ms, sources, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            f"log-{datetime.now(timezone.utc).timestamp()}-{id(object())}", TENANT, scene_id,
            employee_id, "u1", "s1", tool, action, kind, "", "浮力", status, error_code,
            hit_count, denied_count, duration_ms, "[]", moment,
        ),
    )


def test_wp18_eval_config_and_call_quality_aggregation(env):
    db, _store = env
    from cangqing_product.runtime.storage import db as db_mod

    # WP18 评估/预览复用既有表与 system_setting，无需新增迁移（当前版本随仓库迁移推进）
    assert db_mod.CURRENT_VERSION == "093"
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": "s-wp18-quality", "name": "质量评估场景", "scene_type": "education",
    })

    # 评估配置默认值 + 校验 + 保存
    config = hub.get_eval_config(db)
    assert config["window_days"] == 7 and config["min_calls_for_eval"] == 5
    assert config["denial_rate_warning"] == 0.2 and config["error_rate_warning"] == 0.05
    assert config["avg_duration_warning_ms"] == 2000 and config["p95_duration_warning_ms"] == 5000
    assert "不伪造" in config["note"]
    with pytest.raises(O5Error) as bad_key:
        hub.save_eval_config(db, {"unknown": 1}, actor="ops-1", reason="x")
    assert bad_key.value.code == "ASSET_EVAL_CONFIG_INVALID"
    with pytest.raises(O5Error) as bad_range:
        hub.save_eval_config(db, {"window_days": 0}, actor="ops-1", reason="x")
    assert bad_range.value.code == "ASSET_EVAL_CONFIG_INVALID"
    with pytest.raises(O5Error) as bad_rate:
        hub.save_eval_config(db, {"denial_rate_warning": 1.5}, actor="ops-1", reason="x")
    assert bad_rate.value.code == "ASSET_EVAL_CONFIG_INVALID"

    empty = hub.get_call_quality(db, TENANT, scene["id"])
    assert empty["has_data"] is False
    assert empty["totals"]["calls"] == 0
    assert empty["evaluation"]["status"] == "empty"
    assert empty["by_kind"] == [] and empty["trend"] == []

    saved = hub.save_eval_config(db, {
        "window_days": 14, "min_calls_for_eval": 3,
        "denial_rate_warning": 0.1, "error_rate_warning": 0.05,
        "avg_duration_warning_ms": 500, "p95_duration_warning_ms": 5000,
    }, actor="ops-1", reason="调整评估阈值")
    assert saved["window_days"] == 14 and saved["denial_rate_warning"] == 0.1
    assert saved["meta"]["updated_by"] == "ops-1" and saved["meta"]["updated_reason"] == "调整评估阈值"

    now = datetime.now(timezone.utc)
    day1 = now - timedelta(days=1)
    day2 = now
    _insert_log(db, scene["id"], employee_id="emp-a", status="ok", kind="image",
                hit_count=2, duration_ms=100, created_at=day1.isoformat())
    _insert_log(db, scene["id"], employee_id="emp-a", status="ok", kind="question",
                tool="asset.read", action="read", hit_count=1, duration_ms=300,
                created_at=day1.isoformat())
    _insert_log(db, scene["id"], employee_id="emp-b", status="denied", kind="question",
                hit_count=0, denied_count=1, duration_ms=50,
                error_code="ASSET_PERMISSION_DENIED", created_at=day1.isoformat())
    _insert_log(db, scene["id"], employee_id="emp-b", status="ok", kind="image",
                hit_count=1, duration_ms=800, created_at=day2.isoformat())
    _insert_log(db, scene["id"], employee_id="emp-a", status="error", kind="image",
                tool="asset.read", action="read", hit_count=0, duration_ms=1000,
                error_code="ASSET_IMAGE_INVALID", created_at=day2.isoformat())
    # 窗口外日志（30 天前）不计入默认 14 天窗口
    _insert_log(db, scene["id"], employee_id="emp-a", status="ok", kind="image",
                hit_count=5, duration_ms=9999,
                created_at=(now - timedelta(days=30)).isoformat())

    quality = hub.get_call_quality(db, TENANT, scene["id"])
    assert quality["has_data"] is True
    totals = quality["totals"]
    assert totals["calls"] == 5 and totals["ok"] == 3 and totals["denied"] == 1 and totals["error"] == 1
    assert totals["hit_count"] == 4 and totals["denied_count"] == 1
    assert totals["success_rate"] == 0.6 and totals["denial_rate"] == 0.2 and totals["error_rate"] == 0.2
    assert totals["avg_duration_ms"] == 450.0
    assert totals["p50_duration_ms"] == 300.0 and totals["p95_duration_ms"] == 1000.0
    assert totals["max_duration_ms"] == 1000
    assert quality["window"]["days"] == 14

    kinds = {item["name"]: item for item in quality["by_kind"]}
    assert kinds["image"]["calls"] == 3 and kinds["image"]["ok"] == 2
    assert kinds["image"]["error"] == 1 and kinds["image"]["hit_count"] == 3
    assert kinds["question"]["calls"] == 2 and kinds["question"]["denied"] == 1
    employees = {item["employee_id"]: item for item in quality["by_employee"]}
    assert employees["emp-a"]["calls"] == 3 and employees["emp-b"]["denied"] == 1
    tools = {item["name"]: item for item in quality["by_tool"]}
    assert "asset.search/search" in tools and "asset.read/read" in tools
    assert tools["asset.read/read"]["tool"] == "asset.read"
    assert len(quality["trend"]) == 2
    reasons = {item["error_code"]: item["count"] for item in quality["denial_reasons"]}
    assert reasons == {"ASSET_IMAGE_INVALID": 1, "ASSET_PERMISSION_DENIED": 1}

    # 评估状态：拒绝率 0.2 > 0.1、错误率 0.2 > 0.05、平均耗时 450 <= 500 → attention
    evaluation = quality["evaluation"]
    assert evaluation["status"] == "attention"
    codes = {item["code"] for item in evaluation["reasons"]}
    assert codes == {"denial_rate_high", "error_rate_high"}
    assert evaluation["thresholds"]["denial_rate_warning"] == 0.1
    assert evaluation["note"]

    # 调整阈值后恢复 healthy
    hub.save_eval_config(db, {
        "denial_rate_warning": 0.5, "error_rate_warning": 0.5, "avg_duration_warning_ms": 500,
    }, actor="ops-1", reason="放宽阈值")
    healthy = hub.get_call_quality(db, TENANT, scene["id"])
    assert healthy["evaluation"]["status"] == "healthy"
    assert healthy["evaluation"]["reasons"] == []

    # 样本不足 → insufficient_data（不伪造结论）
    hub.save_eval_config(db, {"min_calls_for_eval": 10}, actor="ops-1", reason="提高最小样本")
    insufficient = hub.get_call_quality(db, TENANT, scene["id"])
    assert insufficient["evaluation"]["status"] == "insufficient_data"
    assert insufficient["evaluation"]["reasons"][0]["code"] == "insufficient_samples"

    # 维度筛选
    by_emp = hub.get_call_quality(db, TENANT, scene["id"], employee_id="emp-b")
    assert by_emp["totals"]["calls"] == 2 and by_emp["totals"]["denied"] == 1
    by_kind = hub.get_call_quality(db, TENANT, scene["id"], kind="image")
    assert by_kind["totals"]["calls"] == 3
    by_action = hub.get_call_quality(db, TENANT, scene["id"], tool="asset.search", action="search")
    assert by_action["totals"]["calls"] == 3


def test_wp18_export_preview_structure_and_monitoring(env):
    db, _store = env
    scene, _base, up = _setup_scene(db, key="s-wp18-preview", name="导出预览场景")
    assets = _setup_export_assets(db, scene["id"], up)
    full_auth = {"types": ["document", "standard", "image", "question", "exam_paper", "knowledge_point", "graph"]}
    _bind(db, scene["id"], auth=full_auth)

    payload = {
        "title": "浮力讲义预览",
        "filename": "交付/浮力讲义预览.docx",
        "blocks": [
            {"type": "heading", "text": "学习目标", "level": 1},
            {"type": "paragraph", "text": "掌握浮力方向与测量方法。"},
            {"type": "image", "image_id": assets["image1"], "caption": "浮力示意图"},
            {"type": "question", "question_id": assets["question"], "include_answer": True,
             "include_analysis": True, "include_images": True},
            {"type": "standard", "standard_id": assets["standard"]},
            {"type": "knowledge_point", "entity_id": assets["kp"]},
            {"type": "exam_paper", "paper_id": assets["paper"], "include_answer": True},
            {"type": "document_excerpt", "query": "浮力", "top_k": 1},
        ],
    }
    preview = hub.preview_export(db, TENANT, EMP, payload, scene_id=scene["id"], user_id="u1")
    assert preview["ok"] is True and preview["preview"] is True
    assert preview["format"] == "docx" and preview["title"] == "浮力讲义预览"
    assert preview["filename"] == "交付/浮力讲义预览.docx"
    assert preview["size"] > 0 and preview["sha256"]
    assert preview["pdf_status"] == "not_available" and "暂未开通" in preview["pdf_note"]
    assert "change_set_id" not in preview  # 预览不写项目文件

    blocks = preview["preview_blocks"]
    types = [item["type"] for item in blocks]
    assert types[:3] == ["heading", "paragraph", "image"]
    assert "question" in types and "standard" in types and "knowledge_point" in types
    assert "exam_paper" in types and "document_excerpt" in types
    image_block = blocks[2]
    assert image_block["image_id"] == assets["image1"] and image_block["caption"] == "浮力示意图"
    assert image_block["sha256"] and image_block["size"] > 0 and image_block["mime_type"]
    question_block = next(item for item in blocks if item["type"] == "question" and item["question_id"] == assets["question"])
    assert question_block["stem"].startswith("关于浮力")
    assert question_block["answer"] == "A" and question_block["analysis"]
    assert question_block["include_answer"] is True and question_block["include_analysis"] is True
    q_images = {item["image_id"]: item for item in question_block["images"]}
    assert q_images[assets["image1"]]["embedded"] is True
    assert q_images[assets["draft_image"]]["embedded"] is False
    assert q_images[assets["draft_image"]]["reason"] == "unpublished"
    standard_block = next(item for item in blocks if item["type"] == "standard")
    assert standard_block["title"].startswith("物理课程标准") and standard_block["summary"]
    kp_block = next(item for item in blocks if item["type"] == "knowledge_point")
    assert kp_block["name"] == "浮力" and kp_block["properties"]["subject"] == "物理"
    excerpt_block = next(item for item in blocks if item["type"] == "document_excerpt")
    assert "浮力" in excerpt_block["text"] and "来源" in excerpt_block["citation"]
    paper_block = next(item for item in blocks if item["type"] == "exam_paper")
    assert paper_block["paper_id"] == assets["paper"] and paper_block["question_count"] >= 1

    assert [item["image_id"] for item in preview["embedded_images"]].count(assets["image1"]) >= 1
    assert any(item["image_id"] == assets["draft_image"] for item in preview["skipped_images"])
    assert any("question_image_skipped" in w for w in preview["warnings"])
    source_types = {item.get("asset_type") for item in preview["sources"]}
    assert {"image", "question", "standard", "knowledge_point", "exam_paper", "document"} <= source_types

    # 预览调用写入监控
    logs, _page = hub.list_call_logs(
        db, TENANT, scene_id=scene["id"], action="export_preview", tool="ops.asset.export_preview",
    )
    assert logs and logs[0]["status"] == "ok" and logs[0]["kind"] == "export_preview"

    with pytest.raises(O5Error) as pdf:
        hub.preview_export(db, TENANT, EMP, {**payload, "format": "pdf"}, scene_id=scene["id"])
    assert pdf.value.code == "ASSET_EXPORT_FORMAT_UNAVAILABLE" and pdf.value.status == 501
    with pytest.raises(O5Error) as empty_blocks:
        hub.preview_export(db, TENANT, EMP, {"title": "空", "blocks": []}, scene_id=scene["id"])
    assert empty_blocks.value.code == "KNOWLEDGE_INVALID_INPUT"

    # 限制图片白名单后，预览显式越权图片 → 403
    db.execute(
        "UPDATE knowledge_scene_agent_binding SET retrieval_profile = ? "
        "WHERE tenant_id = ? AND scene_id = ? AND employee_id = ?",
        (json.dumps({"asset_auth": {"types": ["document", "image"], "image_ids": [assets["image1"]]}}),
         TENANT, scene["id"], EMP),
    )
    with pytest.raises(O5Error) as denied:
        hub.preview_export(db, TENANT, EMP, {
            "title": "越权预览", "blocks": [{"type": "image", "image_id": assets["image2"]}],
        }, scene_id=scene["id"])
    assert denied.value.code == "ASSET_PERMISSION_DENIED"

    # 跨场景 scene 约束
    other_scene, _b2, _u2 = _setup_scene(db, key="s-wp18-preview-other", name="另一场景")
    with pytest.raises(O5Error) as cross:
        hub.preview_export(db, TENANT, EMP, payload, scene_id=other_scene["id"])
    assert cross.value.code == "ASSET_SCENE_NOT_BOUND"

    # 质量聚合能观察到监控日志（成功 + 拒绝）
    quality = hub.get_call_quality(db, TENANT, scene["id"], employee_id=EMP)
    assert quality["totals"]["calls"] >= 4
    actions = {item["action"] for item in quality["by_tool"]}
    assert "export_preview" in actions


@pytest.mark.asyncio
async def test_wp18_ops_api_quality_preview_and_eval_config(env):
    db, _store = env
    scene, _base, up = _setup_scene(db, key="s-wp18-api", name="质量评估 API 场景")
    assets = _setup_export_assets(db, scene["id"], up)
    other_scene, _b2, _u2 = _setup_scene(db, key="s-wp18-api-other", name="隔离场景")
    full_auth = {"types": ["document", "standard", "image", "question", "exam_paper", "knowledge_point", "graph"]}
    _bind(db, scene["id"], auth=full_auth)
    _insert_log(db, scene["id"], employee_id=EMP, status="ok", kind="image", hit_count=1, duration_ms=120)
    _insert_log(db, scene["id"], employee_id=EMP, status="denied", kind="question", duration_ms=30,
                error_code="ASSET_PERMISSION_DENIED")
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES (?,?,?,?,0,?,?) ON CONFLICT (role_id) DO NOTHING",
        ("role-readonly-wp18", "只读", "仅知识只读", json.dumps(["ops.knowledge.read"]), now, now),
    )
    create_ops_account(
        db, username="opsread", password=PASSWORD, display_name="只读运营",
        role_id="role-readonly-wp18", must_change_password=False,
    )
    from cangqing_product.bff import create_app

    app = create_app()
    preview_body = {
        "employee_id": EMP,
        "title": "API 预览讲义",
        "blocks": [
            {"type": "paragraph", "text": "API 预览正文"},
            {"type": "image", "image_id": assets["image1"]},
        ],
    }

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as client:
        login = await client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD})
        assert login.status_code == 200 and OPS_SESSION_COOKIE in client.cookies
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as anon:
            assert (await anon.get("/api/ops/knowledge/asset-hub/eval-config")).status_code == 401
            assert (await anon.get(
                f"/api/ops/knowledge/scenes/{scene['id']}/asset-calls/quality",
            )).status_code == 401
            assert (await anon.post(
                f"/api/ops/knowledge/scenes/{scene['id']}/asset-export/preview", json=preview_body,
            )).status_code == 401

        # 评估配置 GET/PUT
        cfg = await client.get("/api/ops/knowledge/asset-hub/eval-config")
        assert cfg.status_code == 200 and cfg.json()["data"]["window_days"] == 7
        no_reason = await client.put(
            "/api/ops/knowledge/asset-hub/eval-config", json={"window_days": 14},
        )
        assert no_reason.status_code == 400
        bad_cfg = await client.put(
            "/api/ops/knowledge/asset-hub/eval-config", json={"window_days": 0},
            headers={"X-Ops-Reason": quote("非法配置")},
        )
        assert bad_cfg.status_code == 422
        cfg_saved = await client.put(
            "/api/ops/knowledge/asset-hub/eval-config",
            json={"window_days": 14, "min_calls_for_eval": 2,
                  "denial_rate_warning": 0.1, "avg_duration_warning_ms": 500},
            headers={"X-Ops-Reason": quote("调整调用质量评估阈值")},
        )
        assert cfg_saved.status_code == 200, cfg_saved.text
        assert cfg_saved.json()["data"]["window_days"] == 14

        # 调用质量评估
        quality = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-calls/quality",
        )
        assert quality.status_code == 200, quality.text
        qdata = quality.json()["data"]
        assert qdata["totals"]["calls"] == 2
        assert qdata["totals"]["denied"] == 1 and qdata["totals"]["ok"] == 1
        # min_calls_for_eval=2 时 2 条达到阈值，denial_rate=0.5>0.1 → attention
        assert qdata["evaluation"]["status"] == "attention"
        assert any(item["code"] == "denial_rate_high"
                   for item in qdata["evaluation"]["reasons"])
        filtered = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-calls/quality",
            params={"kind": "image"},
        )
        assert filtered.status_code == 200 and filtered.json()["data"]["totals"]["calls"] == 1
        other_quality = await client.get(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/asset-calls/quality",
        )
        assert other_quality.status_code == 200 and other_quality.json()["data"]["has_data"] is False
        missing_scene = await client.get(
            "/api/ops/knowledge/scenes/not-exist/asset-calls/quality",
        )
        assert missing_scene.status_code == 404

        # 导出预览
        no_emp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export/preview",
            json={"title": "x", "blocks": [{"type": "paragraph", "text": "x"}]},
        )
        assert no_emp.status_code == 422
        preview = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export/preview",
            json=preview_body,
        )
        assert preview.status_code == 200, preview.text
        pdata = preview.json()["data"]
        assert pdata["preview"] is True and pdata["title"] == "API 预览讲义"
        assert [b["type"] for b in pdata["preview_blocks"]] == ["paragraph", "image"]
        assert pdata["preview_blocks"][1]["image_id"] == assets["image1"]
        assert assets["image1"] in [i["image_id"] for i in pdata["embedded_images"]]
        assert pdata["pdf_status"] == "not_available"
        pdf_preview = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export/preview",
            json={**preview_body, "format": "pdf"},
        )
        assert pdf_preview.status_code == 501
        assert pdf_preview.json()["error"]["code"] == "ASSET_EXPORT_FORMAT_UNAVAILABLE"
        cross_preview = await client.post(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/asset-export/preview",
            json=preview_body,
        )
        assert cross_preview.status_code == 403
        assert cross_preview.json()["error"]["code"] == "ASSET_SCENE_NOT_BOUND"

        # 审计
        actions = {
            str(r[0]) for r in db.query(
                "SELECT DISTINCT action FROM ops_audit_log WHERE action IN "
                "('knowledge.asset.eval_config.update','knowledge.asset.export_preview')",
            )
        }
        assert {"knowledge.asset.eval_config.update", "knowledge.asset.export_preview"} <= actions
        target_types = {
            str(r[0]) for r in db.query(
                "SELECT DISTINCT target_type FROM ops_audit_log WHERE action = 'knowledge.asset.eval_config.update'",
            )
        }
        assert "knowledge_asset_eval_config" in target_types

    # 只读账号：可读/可预览，不可改评估配置/导出到项目
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as readonly:
        login = await readonly.post("/api/ops/auth/login", json={"username": "opsread", "password": PASSWORD})
        assert login.status_code == 200
        assert (await readonly.get("/api/ops/knowledge/asset-hub/eval-config")).status_code == 200
        assert (await readonly.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-calls/quality",
        )).status_code == 200
        assert (await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export/preview", json=preview_body,
        )).status_code == 200
        denied_cfg = await readonly.put(
            "/api/ops/knowledge/asset-hub/eval-config", json={"window_days": 30},
            headers={"X-Ops-Reason": quote("尝试改配置")},
        )
        assert denied_cfg.status_code == 403
        denied_export = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/asset-export",
            json={**preview_body, "project_id": "p"},
            headers={"X-Ops-Reason": quote("尝试导出")},
        )
        assert denied_export.status_code == 403
