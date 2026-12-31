"""WP13：标准知识与知识文档体系（标准生命周期/Agent 检索过滤、教材目录自动归类与人工调整、
章节物化树、质量规则/任务/问题处置、权限/租户场景隔离、迁移版本）专项测试。"""

from __future__ import annotations

import json
from urllib.parse import quote

import httpx
import pytest

from cangqing_product import background_jobs as jobs
from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_quality as quality
from cangqing_product import knowledge_runtime as runtime
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product import knowledge_standards as standards
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.vector import InMemoryVectorStore

TENANT = "default"
PASSWORD = "OpsPass123"

METADATA_SCHEMA = {
    "fields": [
        {"key": "stage", "label": "学段", "type": "string"},
        {"key": "grade", "label": "年级", "type": "string"},
        {"key": "subject", "label": "科目", "type": "string"},
        {"key": "textbook_version", "label": "教材版本", "type": "string"},
    ]
}

CHAPTER_MD = (
    "# 第一章 函数\n\n"
    "函数单调性与最值判断方法说明。\n\n"
    "## 第一节 概念\n\n"
    "函数的定义与表示方法。\n"
)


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
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_wp13.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge_storage"))
    monkeypatch.setenv("CQ_KB_FTS_PATH", str(tmp_path / "fts.db"))
    monkeypatch.setenv("CQ_KB_MODEL_DIR", str(tmp_path / "no-model"))
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    monkeypatch.setenv("CQ_TENANT_KEY", "default")
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES (?,?,?,?,?,?,?)",
        ("emp-wp13", "物理辅导 Agent", "phys-pack", "1.0.0", "active", json.dumps({}), TENANT),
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
    yield db, store, tmp_path
    db.close()


def _scene_base(db, key="s-wp13", name="WP13 测试场景"):
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": key, "name": name, "scene_type": "education",
    })
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "测试库"})
    return scene, base


def _upload(db, scene_id, base_id, filename="lesson.md", content=CHAPTER_MD, metadata=None):
    return docs.upload_document(
        db, TENANT, "ops-1", scene_id, base_id,
        file_name=filename, raw=content.encode("utf-8"), metadata=metadata,
    )


def _publish_document(db, scene_id, document_id):
    asset = assets.sync_document_asset(db, TENANT, scene_id, document_id)
    for action in ("submit_review", "approve", "publish"):
        assets.add_asset_review(db, TENANT, scene_id, asset["id"], "ops-1", {
            "action": action, "reason": f"文档{action}",
        })
    return asset


def _bind_agent(db, scene_id, employee_id="emp-wp13", binding_id="bind-wp13"):
    runtime.set_employee_access_mode(db, TENANT, employee_id, "scene")
    db.execute(
        "INSERT INTO knowledge_scene_agent_binding "
        "(id, tenant_id, scene_id, employee_id, access_mode, status, retrieval_profile, "
        "created_by, created_at) VALUES (?,?,?,?, 'read', 'active', '{}', 'ops-1', ?)",
        (binding_id, TENANT, scene_id, employee_id, "2026-01-01T00:00:00+00:00"),
    )


def test_wp13_migration_standard_lifecycle_and_agent_visibility(env):
    db, _store, _tmp = env
    from cangqing_product.runtime.storage import db as db_mod

    assert db_mod.CURRENT_VERSION == "093"
    for table in (
        "knowledge_standard", "knowledge_document_chapter",
        "knowledge_quality_run", "knowledge_quality_issue",
    ):
        assert table in db_mod.TABLES
    scene, base = _scene_base(db)
    up = _upload(db, scene["id"], base["id"])
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    assert outcome["status"] == "succeeded"
    _publish_document(db, scene["id"], up["document_id"])
    # 章节物化
    chapters = standards.list_document_chapters(db, TENANT, scene["id"], up["document_id"])
    assert chapters["total"] >= 2
    assert chapters["max_level"] >= 2
    titles = [c["title"] for c in chapters["flat"]]
    assert any("第一章 函数" in t for t in titles)
    assert any("第一节 概念" in t for t in titles)
    # 启用场景 + 绑定 Agent，确认未绑定标准的文档默认可检索
    scenes.activate_scene(db, TENANT, "ops-1", scene["id"])
    _bind_agent(db, scene["id"])
    hits = runtime.search_for_agent(db, TENANT, "emp-wp13", "函数单调性", top_k=5)
    assert hits and hits[0]["source"]["document_id"] == up["document_id"]

    # 创建草稿标准：绑定文档 → 草稿未发布必须从 Agent 检索中排除
    created = standards.create_standard(db, TENANT, scene["id"], "ops-1", {
        "standard_type": "curriculum_standard",
        "title": "高中数学课程标准（函数模块）",
        "summary": "函数模块教学与评价标准",
        "document_id": up["document_id"],
        "scope": {"stages": ["高中"], "grades": ["高中一年级"]},
    })
    assert created["status"] == "draft" and created["review_status"] == "none"
    created_asset_base = db.query(
        "SELECT knowledge_base_id FROM knowledge_asset WHERE id = ? AND tenant_id = ?",
        (created["asset_id"], TENANT),
    )[0][0]
    assert created_asset_base == base["id"]
    other_base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {
        "base_key": "kb-other-standard", "name": "其他标准知识库",
    })
    other_doc = _upload(db, scene["id"], other_base["id"], filename="other-standard.md")
    with pytest.raises(O5Error) as cross_base_update:
        standards.update_standard(db, TENANT, scene["id"], created["id"], "ops-1", {
            "document_id": other_doc["document_id"],
        })
    assert cross_base_update.value.code == "KNOWLEDGE_ASSET_SCOPE_MISMATCH"
    assert created["version"] == 1 and created["is_effective"] is False
    assert created["effective_status"] == "draft"
    assert created["asset_id"]
    draft_hits = runtime.search_for_agent(db, TENANT, "emp-wp13", "函数单调性", top_k=5)
    assert draft_hits == []
    read_blocked = runtime.read_agent_chunks(
        db, TENANT, "emp-wp13", doc_id=up["document_id"], start=0, limit=3,
    )
    assert read_blocked.get("code") == "KNOWLEDGE_STANDARD_UNAVAILABLE"
    # 未审核通过不可发布
    with pytest.raises(O5Error) as need_approve:
        standards.standard_action(db, TENANT, scene["id"], created["id"], "ops-1", {
            "action": "publish", "reason": "尝试直接发布",
        })
    assert need_approve.value.code == "KNOWLEDGE_STANDARD_REVIEW_REQUIRED"
    # 草稿→提交审核→通过→发布
    submitted = standards.standard_action(db, TENANT, scene["id"], created["id"], "ops-1", {
        "action": "submit_review", "reason": "提交课程标准审核",
    })
    assert submitted["status"] == "pending_review" and submitted["review_status"] == "pending"
    approved = standards.standard_action(db, TENANT, scene["id"], created["id"], "ops-1", {
        "action": "approve", "reason": "审核通过",
    })
    assert approved["status"] == "pending_review" and approved["review_status"] == "approved"
    published = standards.standard_action(db, TENANT, scene["id"], created["id"], "ops-1", {
        "action": "publish", "reason": "发布生效",
    })
    assert published["status"] == "published" and published["is_effective"] is True
    assert published["effective_status"] == "effective"
    hits_after = runtime.search_for_agent(db, TENANT, "emp-wp13", "函数单调性", top_k=5)
    assert hits_after and hits_after[0]["source"]["document_id"] == up["document_id"]
    read_ok = runtime.read_agent_chunks(
        db, TENANT, "emp-wp13", doc_id=up["document_id"], start=0, limit=3,
    )
    assert read_ok.get("chunks")
    # 已发布标准不可直接编辑
    with pytest.raises(O5Error) as immutable:
        standards.update_standard(db, TENANT, scene["id"], created["id"], "ops-1", {"title": "改名"})
    assert immutable.value.code == "KNOWLEDGE_STANDARD_IMMUTABLE"
    # 新版本：旧版本保持发布，新版本草稿；发布新版本后旧版本自动归档
    new_version = standards.standard_action(db, TENANT, scene["id"], created["id"], "ops-1", {
        "action": "new_version", "reason": "修订课程标准",
    })
    assert new_version["id"] != created["id"]
    assert new_version["version"] == 2 and new_version["status"] == "draft"
    assert new_version["lineage_id"] == created["lineage_id"]
    new_version_base = db.query(
        "SELECT knowledge_base_id FROM knowledge_asset WHERE id = ? AND tenant_id = ?",
        (new_version["asset_id"], TENANT),
    )[0][0]
    assert new_version_base == base["id"]
    # 旧版本仍生效可检索
    assert runtime.search_for_agent(db, TENANT, "emp-wp13", "函数单调性", top_k=5)
    standards.standard_action(db, TENANT, scene["id"], new_version["id"], "ops-1", {
        "action": "submit_review", "reason": "提交新版审核",
    })
    standards.standard_action(db, TENANT, scene["id"], new_version["id"], "ops-1", {
        "action": "approve", "reason": "新版审核通过",
    })
    standards.standard_action(db, TENANT, scene["id"], new_version["id"], "ops-1", {
        "action": "publish", "reason": "发布新版课程标准",
    })
    old_detail = standards.get_standard_detail(db, TENANT, scene["id"], created["id"])
    assert old_detail["status"] == "archived" and old_detail["is_effective"] is False
    detail_v2 = standards.get_standard_detail(db, TENANT, scene["id"], new_version["id"])
    assert len(detail_v2["versions"]) == 2
    assert len(detail_v2["reviews"]) >= 4
    # 未来生效时间：已发布但未生效，不得进入 Agent 检索
    up2 = _upload(
        db, scene["id"], base["id"], filename="future.md",
        content="# 导数\n\n导数几何意义与切线方程求解方法。\n",
    )
    ingestion.process_ingest_run(db, TENANT, up2["ingest_run_id"])
    future = standards.create_standard(db, TENANT, scene["id"], "ops-1", {
        "standard_type": "teaching_standard",
        "title": "未来生效教学规范",
        "document_id": up2["document_id"],
        "effective_from": "2099-01-01",
    })
    standards.standard_action(db, TENANT, scene["id"], future["id"], "ops-1", {
        "action": "submit_review", "reason": "提交",
    })
    standards.standard_action(db, TENANT, scene["id"], future["id"], "ops-1", {
        "action": "approve", "reason": "通过",
    })
    future_pub = standards.standard_action(db, TENANT, scene["id"], future["id"], "ops-1", {
        "action": "publish", "reason": "发布但未来生效",
    })
    assert future_pub["status"] == "published" and future_pub["effective_status"] == "scheduled"
    assert future_pub["is_effective"] is False
    hits_future = runtime.search_for_agent(db, TENANT, "emp-wp13", "导数几何意义", top_k=5)
    assert all(h["source"]["document_id"] != up2["document_id"] for h in hits_future)
    # scope 限定其他 Agent：当前 Agent 不可检索
    up3 = _upload(
        db, scene["id"], base["id"], filename="scope.md",
        content="# 电磁感应\n\n电磁感应定律与楞次定律判断方法。\n",
    )
    ingestion.process_ingest_run(db, TENANT, up3["ingest_run_id"])
    scoped = standards.create_standard(db, TENANT, scene["id"], "ops-1", {
        "standard_type": "agent_knowledge_pack",
        "title": "其他智能体专项知识包",
        "document_id": up3["document_id"],
        "scope": {"agents": ["emp-other"]},
    })
    standards.standard_action(db, TENANT, scene["id"], scoped["id"], "ops-1", {
        "action": "submit_review", "reason": "提交",
    })
    standards.standard_action(db, TENANT, scene["id"], scoped["id"], "ops-1", {
        "action": "approve", "reason": "通过",
    })
    standards.standard_action(db, TENANT, scene["id"], scoped["id"], "ops-1", {
        "action": "publish", "reason": "发布",
    })
    hits_scope = runtime.search_for_agent(db, TENANT, "emp-wp13", "电磁感应定律", top_k=5)
    assert all(h["source"]["document_id"] != up3["document_id"] for h in hits_scope)
    # 归档后立即不可检索
    standards.standard_action(db, TENANT, scene["id"], new_version["id"], "ops-1", {
        "action": "archive", "reason": "归档",
    })
    hits_archived = runtime.search_for_agent(db, TENANT, "emp-wp13", "函数单调性", top_k=5)
    assert all(h["source"]["document_id"] != up["document_id"] for h in hits_archived)
    # 列表状态筛选与详情来源
    items, page = standards.list_standards(db, TENANT, scene["id"], status="published")
    assert page["total"] >= 2 and all(i["status"] == "published" for i in items)
    detail = standards.get_standard_detail(db, TENANT, scene["id"], new_version["id"])
    assert detail["sources"] and detail["document"]["id"] == up["document_id"]
    # 未知类型/非法 scope/场景隔离
    with pytest.raises(O5Error) as bad_type:
        standards.create_standard(db, TENANT, scene["id"], "ops-1", {
            "standard_type": "unknown", "title": "x", "document_id": up["document_id"],
        })
    assert bad_type.value.code == "KNOWLEDGE_INVALID_INPUT"
    with pytest.raises(O5Error) as bad_scope:
        standards.create_standard(db, TENANT, scene["id"], "ops-1", {
            "standard_type": "curriculum_standard", "title": "x",
            "document_id": up["document_id"], "scope": {"unknown": ["x"]},
        })
    assert bad_scope.value.code == "KNOWLEDGE_INVALID_INPUT"
    scene2, _base2 = _scene_base(db, key="s-wp13-other", name="另一场景")
    with pytest.raises(O5Error) as cross:
        standards.get_standard_detail(db, TENANT, scene2["id"], new_version["id"])
    assert cross.value.code == "KNOWLEDGE_STANDARD_NOT_FOUND"


def test_wp13_textbook_auto_classification_manual_adjust_and_chapters(env):
    db, _store, _tmp = env
    scene, base = _scene_base(db, key="s-wp13-textbook", name="教材场景")
    scenes.put_metadata_schema(db, TENANT, "ops-1", scene["id"], METADATA_SCHEMA)

    up1 = _upload(
        db, scene["id"], base["id"], filename="math8.md", content=CHAPTER_MD,
        metadata={"stage": "初中", "grade": "初中二年级", "subject": "数学", "textbook_version": "人教版八年级数学上册"},
    )
    ingestion.process_ingest_run(db, TENANT, up1["ingest_run_id"])
    tree = standards.get_textbook_tree(db, TENANT, scene["id"])
    assert tree["items"] and tree["items"][0]["name"] == "初中"
    assert tree["items"][0]["knowledge_base_id"] == base["id"]
    grade = next(g for g in tree["items"][0]["children"] if g["name"] == "初中二年级")
    subject = next(s for s in grade["children"] if s["name"] == "数学")
    textbook = next(t for t in subject["children"] if t["name"] == "人教版八年级数学上册")
    assert textbook["asset_count"] == 1
    doc_asset = textbook["assets"][0]
    assert doc_asset["document_id"] == up1["document_id"]
    assert doc_asset["chapter_count"] >= 2
    assert tree["totals"]["documents_total"] == 1
    assert tree["totals"]["documents_classified"] == 1
    assert tree["totals"]["documents_unclassified"] == 0

    # 第二个教材（自动创建目录并归类）
    up2 = _upload(
        db, scene["id"], base["id"], filename="physics.md",
        content="# 第一章 力\n\n力的概念与牛顿第一定律说明。\n",
        metadata={"stage": "高中", "grade": "高中一年级", "subject": "物理", "textbook_version": "人教版高中物理必修一"},
    )
    ingestion.process_ingest_run(db, TENANT, up2["ingest_run_id"])
    # 无 metadata 的文档不归类
    up3 = _upload(
        db, scene["id"], base["id"], filename="plain.md", content="# 通用\n\n没有教材元数据的资料。\n",
    )
    ingestion.process_ingest_run(db, TENANT, up3["ingest_run_id"])
    tree2 = standards.get_textbook_tree(db, TENANT, scene["id"])
    assert tree2["totals"]["textbooks"] == 2
    assert tree2["totals"]["documents_classified"] == 2
    assert tree2["totals"]["documents_unclassified"] == 1
    res = standards.classify_document(db, TENANT, scene["id"], up3["document_id"], "ops-1")
    assert res["classified"] is False and res["reason"] == "missing_metadata"
    assert res["missing"] == ["grade", "subject", "textbook_version"]

    # 人工移动到另一个教材节点
    def _find_textbook(node, name):
        if node["node_type"] == "textbook" and node["name"] == name:
            return node
        for child in node.get("children") or []:
            hit = _find_textbook(child, name)
            if hit:
                return hit
        return None

    target = _find_textbook(tree2["items"][1], "人教版高中物理必修一")
    assert target is not None
    moved = standards.classify_document(
        db, TENANT, scene["id"], up1["document_id"], "ops-1",
        mode="manual", directory_id=target["id"],
    )
    assert moved["classified"] is True and moved["mode"] == "manual"
    assert moved["directory_id"] == target["id"]
    tree3 = standards.get_textbook_tree(db, TENANT, scene["id"])
    physics_node = _find_textbook(tree3["items"][1], "人教版高中物理必修一")
    assert any(a["document_id"] == up1["document_id"] for a in physics_node["assets"])
    math_node = _find_textbook(tree3["items"][0], "人教版八年级数学上册")
    assert not any(a["document_id"] == up1["document_id"] for a in (math_node.get("assets") or []))
    # 人工调整后自动归类默认不覆盖
    auto_after_manual = standards.classify_document(db, TENANT, scene["id"], up1["document_id"], "ops-1")
    assert auto_after_manual["classified"] is False and auto_after_manual["reason"] == "manual_override"
    # 显式强制自动归类恢复按 metadata 归类
    forced = standards.classify_document(
        db, TENANT, scene["id"], up1["document_id"], "ops-1", force=True,
    )
    assert forced["classified"] is True and forced["mode"] == "auto"
    assert "人教版八年级数学上册" in forced["directory_path"]
    tree4 = standards.get_textbook_tree(db, TENANT, scene["id"])
    assert _find_textbook(tree4["items"][0], "人教版八年级数学上册")["asset_count"] == 1
    # 章节查询与重建
    chapters = standards.list_document_chapters(db, TENANT, scene["id"], up1["document_id"])
    assert chapters["total"] >= 2
    rebuilt = standards.rebuild_document_chapters(
        db, TENANT, scene["id"], up1["document_id"], actor="ops-1",
    )
    assert rebuilt["chapter_count"] == chapters["total"]
    assert rebuilt["source"] in ("structured", "chunks")
    # 批量自动归类幂等
    bulk = standards.classify_scene_documents(db, TENANT, scene["id"], "ops-1")
    assert bulk["documents_total"] == 3 and bulk["classified"] >= 2
    # 跨场景隔离
    scene2, _b2 = _scene_base(db, key="s-wp13-tb-other", name="另一教材场景")
    with pytest.raises(O5Error) as cross:
        standards.classify_document(
            db, TENANT, scene2["id"], up1["document_id"], "ops-1",
        )
    assert cross.value.code == "KNOWLEDGE_DOCUMENT_NOT_FOUND"
    assert standards.get_textbook_tree(db, TENANT, scene2["id"])["totals"]["textbooks"] == 0


def test_wp13_quality_rules_run_dispose_and_scene_isolation(env):
    db, _store, _tmp = env
    scene, base = _scene_base(db, key="s-wp13-quality", name="质量场景")
    # 正常文档（有章节/标题）
    up_ok = _upload(db, scene["id"], base["id"], filename="good.md", content=CHAPTER_MD)
    ingestion.process_ingest_run(db, TENANT, up_ok["ingest_run_id"])
    # 无章节文档：正文没有标题
    up_bad = _upload(
        db, scene["id"], base["id"], filename="noheading.md",
        content="这是一段没有章节标题的正文内容，用于验证章节缺失与归属率偏低问题。\n",
    )
    ingestion.process_ingest_run(db, TENANT, up_bad["ingest_run_id"])
    # 注入解析告警与 OCR 告警（模拟解析产物告警写入版本 source_info）
    row = db.query(
        "SELECT source_info FROM knowledge_document_version WHERE id = ? AND tenant_id = ?",
        (up_bad["version_id"], TENANT),
    )[0]
    info = json.loads(row[0] or "{}")
    info["warnings"] = ["ocr_unavailable_for_pages", "custom_noise"]
    db.execute(
        "UPDATE knowledge_document_version SET source_info = ? WHERE id = ? AND tenant_id = ?",
        (json.dumps(info, ensure_ascii=False), up_bad["version_id"], TENANT),
    )
    # 规则配置读取默认值，保存自定义阈值（空切片阈值调高以触发）
    defaults = quality.get_quality_settings(db)
    assert defaults["rules"]["empty_chunk"]["min_chunk_chars"] == 1
    saved = quality.save_quality_settings(db, {
        "rules": {
            "empty_chunk": {"min_chunk_chars": 200},
            "parse_warning": {"ignore_patterns": ["custom_noise"]},
            "chapter_attribution_low": {"min_attribution_ratio": 0.5},
        },
    }, actor="ops-1", reason="测试调整阈值")
    assert saved["rules"]["empty_chunk"]["min_chunk_chars"] == 200
    assert saved["rules"]["parse_warning"]["ignore_patterns"] == ["custom_noise"]
    assert saved["meta"]["updated_by"] == "ops-1"
    # 非法配置校验
    with pytest.raises(O5Error) as bad_rule:
        quality.save_quality_settings(db, {"rules": {"empty_chunk": {"min_chunk_chars": -1}}})
    assert bad_rule.value.code == "KNOWLEDGE_QUALITY_CONFIG_INVALID"
    with pytest.raises(O5Error) as unknown_rule:
        quality.save_quality_settings(db, {"rules": {"not_exist": {"enabled": True}}})
    assert unknown_rule.value.code == "KNOWLEDGE_QUALITY_CONFIG_INVALID"
    # 触发质检任务（复用 background_job 异步执行）
    run = quality.create_quality_run(db, TENANT, scene["id"], "ops-1")
    assert run["status"] == "queued" and run["job_id"]
    summary_jobs = jobs.run_due_for_tenant(TENANT, db=db, limit=10)
    assert summary_jobs["claimed"] >= 1 and summary_jobs["succeeded"] >= 1
    run_detail = quality.get_quality_run(db, TENANT, scene["id"], run["id"])
    assert run_detail["status"] == "succeeded"
    stats = run_detail["stats"]
    assert stats["documents_checked"] == 2
    issue_types = set(stats["issues_by_type"])
    assert {"empty_chunk", "chapter_missing", "chapter_attribution_low", "parse_warning", "ocr_unavailable"} <= issue_types
    # 问题清单 + 处置/复核留痕
    issues, page = quality.list_quality_issues(
        db, TENANT, scene["id"], status="open", document_id=up_bad["document_id"],
    )
    assert page["total"] >= 4
    by_type = {item["issue_type"]: item for item in issues}
    empty_issue = by_type["empty_chunk"]
    empty_issue_id = empty_issue["id"]
    started = quality.dispose_quality_issue(
        db, TENANT, scene["id"], empty_issue_id, "ops-1",
        {"action": "start", "reason": "开始处理"},
    )
    assert started["status"] == "in_progress"
    with pytest.raises(O5Error) as note_required:
        quality.dispose_quality_issue(
            db, TENANT, scene["id"], empty_issue_id, "ops-1", {"action": "resolve"},
        )
    assert note_required.value.code == "KNOWLEDGE_QUALITY_NOTE_REQUIRED"
    resolved = quality.dispose_quality_issue(
        db, TENANT, scene["id"], empty_issue_id, "ops-1",
        {"action": "resolve", "note": "已调整切片策略"},
    )
    assert resolved["status"] == "resolved" and resolved["resolution_note"] == "已调整切片策略"
    verified = quality.dispose_quality_issue(
        db, TENANT, scene["id"], empty_issue_id, "ops-1",
        {"action": "verify", "note": "复核通过"},
    )
    assert verified["status"] == "verified"
    rejected = quality.dispose_quality_issue(
        db, TENANT, scene["id"], empty_issue_id, "ops-1",
        {"action": "reject", "note": "复核驳回重新处理"},
    )
    assert rejected["status"] == "in_progress"
    resolved_again = quality.dispose_quality_issue(
        db, TENANT, scene["id"], empty_issue_id, "ops-1",
        {"action": "resolve", "note": "重新处理完成"},
    )
    assert resolved_again["status"] == "resolved"
    reopened = quality.dispose_quality_issue(
        db, TENANT, scene["id"], empty_issue_id, "ops-1",
        {"action": "reopen", "reason": "重新打开"},
    )
    assert reopened["status"] == "open"
    with pytest.raises(O5Error) as invalid_state:
        quality.dispose_quality_issue(
            db, TENANT, scene["id"], empty_issue_id, "ops-1", {"action": "verify"},
        )
    assert invalid_state.value.code == "KNOWLEDGE_QUALITY_INVALID_STATE"
    reviews = reopened["reviews"]
    assert len(reviews) >= 6
    assert {r["action"] for r in reviews} >= {
        "quality_start", "quality_resolve", "quality_verify", "quality_reject", "quality_reopen",
    }
    assert all(r["review_type"] == "quality_issue" for r in reviews)
    # 复检：关闭 empty_chunk 规则后再次检查，旧问题自动标记已解决
    quality.save_quality_settings(db, {
        "rules": {"empty_chunk": {"enabled": False}},
    }, actor="ops-1", reason="临时关闭空切片规则")
    run2 = quality.create_quality_run(db, TENANT, scene["id"], "ops-1")
    jobs.run_due_for_tenant(TENANT, db=db, limit=10)
    run2_detail = quality.get_quality_run(db, TENANT, scene["id"], run2["id"])
    assert run2_detail["status"] == "succeeded"
    assert run2_detail["stats"]["issues_auto_resolved"] >= 1
    detail_after = quality.get_quality_issue(db, TENANT, scene["id"], empty_issue_id)
    assert detail_after["status"] == "resolved"
    assert detail_after["resolved_by"] == "system:quality_recheck"
    # 看板汇总
    summary = quality.quality_summary(db, TENANT, scene["id"])
    assert summary["has_runs"] is True and summary["run_count"] >= 2
    assert summary["documents_total"] == 2
    assert summary["latest_run"]["id"] == run2["id"]
    assert summary["issues"]["total"] >= 4
    # 场景隔离
    scene2, _b2 = _scene_base(db, key="s-wp13-q-other", name="另一质量场景")
    assert quality.quality_summary(db, TENANT, scene2["id"])["has_runs"] is False
    with pytest.raises(O5Error) as cross:
        quality.get_quality_issue(db, TENANT, scene2["id"], empty_issue_id)
    assert cross.value.code == "KNOWLEDGE_QUALITY_ISSUE_NOT_FOUND"
    assert quality.list_quality_issues(db, TENANT, scene2["id"])[1]["total"] == 0


@pytest.mark.asyncio
async def test_wp13_ops_api_permissions_reason_reauth_and_audit(env):
    db, _store, _tmp = env
    scene, base = _scene_base(db, key="s-wp13-api", name="API 规范场景")
    scenes.put_metadata_schema(db, TENANT, "ops-1", scene["id"], METADATA_SCHEMA)
    up = _upload(
        db, scene["id"], base["id"], filename="api.md", content=CHAPTER_MD,
        metadata={"stage": "初中", "grade": "初中二年级", "subject": "数学", "textbook_version": "人教版八年级数学上册"},
    )
    ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    _publish_document(db, scene["id"], up["document_id"])
    scenes.activate_scene(db, TENANT, "ops-1", scene["id"])
    # 只读角色账号
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES (?,?,?,?,0,?,?) ON CONFLICT (role_id) DO NOTHING",
        ("role-readonly", "只读", "仅知识只读", json.dumps(["ops.knowledge.read"]), now, now),
    )
    create_ops_account(
        db, username="opsread", password=PASSWORD, display_name="只读运营",
        role_id="role-readonly", must_change_password=False,
    )

    from cangqing_product.bff import create_app

    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as client:
        login = await client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD})
        assert login.status_code == 200 and OPS_SESSION_COOKIE in client.cookies
        anonymous = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local")
        async with anonymous as anon:
            denied = await anon.get(f"/api/ops/knowledge/scenes/{scene['id']}/standards")
            assert denied.status_code == 401
        # 创建标准
        created_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards",
            json={
                "standard_type": "curriculum_standard",
                "title": "API 课程标准",
                "document_id": up["document_id"],
                "scope": {"stages": ["初中"]},
            },
        )
        assert created_resp.status_code == 200, created_resp.text
        standard_id = created_resp.json()["data"]["id"]
        assert created_resp.json()["data"]["status"] == "draft"
        # 列表/详情/更新
        listed = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards", params={"standard_type": "curriculum_standard"},
        )
        assert listed.status_code == 200 and listed.json()["page"]["total"] == 1
        patched = await client.patch(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards/{standard_id}",
            json={"summary": "更新说明"},
        )
        assert patched.status_code == 200 and patched.json()["data"]["summary"] == "更新说明"
        # 动作：缺原因 400；提交审核/通过无 reauth；发布需 reauth
        no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards/{standard_id}/actions",
            json={"action": "submit_review"},
        )
        assert no_reason.status_code == 400
        assert no_reason.json()["error"]["code"] == "KNOWLEDGE_REASON_REQUIRED"
        submit = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards/{standard_id}/actions",
            json={"action": "submit_review"},
            headers={"X-Ops-Reason": quote("提交审核")},
        )
        assert submit.status_code == 200 and submit.json()["data"]["status"] == "pending_review"
        approve = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards/{standard_id}/actions",
            json={"action": "approve"},
            headers={"X-Ops-Reason": quote("审核通过")},
        )
        assert approve.status_code == 200 and approve.json()["data"]["review_status"] == "approved"
        publish_no_reauth = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards/{standard_id}/actions",
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布")},
        )
        assert publish_no_reauth.status_code == 403
        assert publish_no_reauth.json()["error"]["code"] == "KNOWLEDGE_REAUTH_REQUIRED"
        reauth_resp = await client.post("/api/ops/auth/reauth", json={"password": PASSWORD})
        token = reauth_resp.json()["token"]
        publish = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards/{standard_id}/actions",
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布"), "X-Ops-Reauth": token},
        )
        assert publish.status_code == 200, publish.text
        assert publish.json()["data"]["status"] == "published"
        # 场景文档列表 + 教材树 + 章节
        docs_resp = await client.get(f"/api/ops/knowledge/scenes/{scene['id']}/documents")
        assert docs_resp.status_code == 200 and docs_resp.json()["page"]["total"] == 1
        tree_resp = await client.get(f"/api/ops/knowledge/scenes/{scene['id']}/textbooks/tree")
        assert tree_resp.status_code == 200, tree_resp.text
        tree = tree_resp.json()["data"]
        assert tree["totals"]["documents_classified"] == 1

        def _find_node(nodes, name):
            for node in nodes:
                if node["name"] == name:
                    return node
                hit = _find_node(node.get("children") or [], name)
                if hit:
                    return hit
            return None

        textbook = _find_node(tree["items"], "人教版八年级数学上册")
        assert textbook is not None and textbook["name"] == "人教版八年级数学上册"
        chapters_resp = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/documents/{up['document_id']}/chapters",
        )
        assert chapters_resp.status_code == 200 and chapters_resp.json()["data"]["total"] >= 2
        rebuild_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/documents/{up['document_id']}/chapters/rebuild",
            headers={"X-Ops-Reason": quote("重建章节")},
        )
        assert rebuild_resp.status_code == 200 and rebuild_resp.json()["data"]["chapter_count"] >= 2
        # 质量配置：缺原因 400，有原因 200；非法阈值 422
        bad_config = await client.put(
            "/api/ops/knowledge/quality/config",
            json={"rules": {"ocr_low_confidence": {"min_confidence": 2}}},
            headers={"X-Ops-Reason": quote("调整阈值")},
        )
        assert bad_config.status_code == 422
        config_no_reason = await client.put(
            "/api/ops/knowledge/quality/config", json={"enabled": True},
        )
        assert config_no_reason.status_code == 400
        config_ok = await client.put(
            "/api/ops/knowledge/quality/config",
            json={"rules": {"empty_chunk": {"min_chunk_chars": 100}}},
            headers={"X-Ops-Reason": quote("调整质量规则")},
        )
        assert config_ok.status_code == 200
        assert config_ok.json()["data"]["rules"]["empty_chunk"]["min_chunk_chars"] == 100
        # 发起质检 → 处理任务 → 汇总/问题/处置
        check_resp = await client.post(f"/api/ops/knowledge/scenes/{scene['id']}/quality/checks")
        assert check_resp.status_code == 200, check_resp.text
        run_id = check_resp.json()["data"]["id"]
        jobs.run_due_for_tenant(TENANT, db=db, limit=10)
        run_resp = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/quality/checks/{run_id}",
        )
        assert run_resp.status_code == 200 and run_resp.json()["data"]["status"] == "succeeded"
        summary_resp = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/quality/summary",
        )
        assert summary_resp.status_code == 200
        summary_data = summary_resp.json()["data"]
        assert summary_data["has_runs"] is True
        issues_resp = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/quality/issues",
        )
        assert issues_resp.status_code == 200
        issues_payload = issues_resp.json()
        assert issues_payload["page"]["total"] >= 1
        issue_id = issues_payload["data"][0]["id"]
        dispose_no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/quality/issues/{issue_id}/dispose",
            json={"action": "start"},
        )
        assert dispose_no_reason.status_code == 400
        dispose_ok = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/quality/issues/{issue_id}/dispose",
            json={"action": "start"},
            headers={"X-Ops-Reason": quote("开始处置")},
        )
        assert dispose_ok.status_code == 200, dispose_ok.text
        assert dispose_ok.json()["data"]["status"] == "in_progress"
        # 审计记录已写入
        audit_count = int(db.query(
            "SELECT COUNT(*) FROM ops_audit_log WHERE action IN "
            "('knowledge.standard.create','knowledge.standard.submit_review',"
            "'knowledge.standard.approve','knowledge.standard.publish',"
            "'knowledge.quality.check.create','knowledge.quality.issue.dispose',"
            "'knowledge.quality.config.update','knowledge.chapter.rebuild')",
        )[0][0] or 0)
        assert audit_count >= 6
    # 只读账号：可读不可写
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as readonly:
        login = await readonly.post("/api/ops/auth/login", json={"username": "opsread", "password": PASSWORD})
        assert login.status_code == 200
        ok_list = await readonly.get(f"/api/ops/knowledge/scenes/{scene['id']}/standards")
        assert ok_list.status_code == 200
        denied_create = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/standards",
            json={"standard_type": "curriculum_standard", "title": "x", "document_id": up["document_id"]},
        )
        assert denied_create.status_code == 403
        assert denied_create.json()["error"]["code"] == "KNOWLEDGE_PERMISSION_DENIED"
        denied_check = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/quality/checks",
        )
        assert denied_check.status_code == 403


def test_wp13_textbook_auto_classification_is_base_scoped_and_education_only(env):
    db, _store, _tmp = env
    scene, base1 = _scene_base(db, key="s-wp13-multi-base", name="多知识库教育场景")
    base2 = scenes.create_base(db, TENANT, "ops-1", scene["id"], {
        "base_key": "kb-second", "name": "第二知识库",
    })
    metadata = {
        "stage": "初中", "grade": "初中二年级", "subject": "数学",
        "textbook_version": "同名教材版本",
    }
    up1 = _upload(db, scene["id"], base1["id"], filename="base-one.md", metadata=metadata)
    up2 = _upload(db, scene["id"], base2["id"], filename="base-two.md", metadata=metadata)
    ingestion.process_ingest_run(db, TENANT, up1["ingest_run_id"])
    ingestion.process_ingest_run(db, TENANT, up2["ingest_run_id"])

    tree = standards.get_textbook_tree(db, TENANT, scene["id"])
    same_name_roots = [item for item in tree["items"] if item["name"] == "初中"]
    assert len(same_name_roots) == 2
    assert {item["knowledge_base_id"] for item in same_name_roots} == {base1["id"], base2["id"]}
    assert all(item["asset_count"] == 0 for item in same_name_roots)

    general = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": "s-wp13-general-no-education-tree", "name": "通用知识场景", "scene_type": "general",
    })
    general_base = scenes.create_base(db, TENANT, "ops-1", general["id"], {
        "base_key": "kb-general", "name": "通用知识库",
    })
    general_doc = _upload(db, general["id"], general_base["id"], filename="general.md", metadata=metadata)
    ingestion.process_ingest_run(db, TENANT, general_doc["ingest_run_id"])
    general_tree = standards.get_textbook_tree(db, TENANT, general["id"])
    assert general_tree["items"] == []
    result = standards.classify_document(db, TENANT, general["id"], general_doc["document_id"], "ops-1")
    assert result["classified"] is False and result["reason"] == "scene_not_education"
