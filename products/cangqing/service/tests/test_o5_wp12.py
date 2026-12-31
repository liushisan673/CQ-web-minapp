"""WP12：场景与统一资产基础（统一资产/目录树/来源/审核/关系/回填）专项测试。"""

from __future__ import annotations

import json

import httpx
import pytest

from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.storage.db import Database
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
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_wp12.db'}")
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
        ("emp-wp12", "数学辅导 Agent", "math-pack", "1.0.0", "active", json.dumps({}), TENANT),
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

        def embed_documents(self, texts): return _fake_vectors(texts)
        def embed_query(self, texts): return _fake_vectors(texts)
        def embed(self, texts): return _fake_vectors(texts)

    fake_model = _FakeModel()
    monkeypatch.setattr(emb_mod, "get_embedding_model", lambda db=None: fake_model)
    monkeypatch.setattr(emb_mod, "embed_texts", _fake_vectors)
    monkeypatch.setattr(emb_mod, "embed_one", lambda text, db=None, **k: _fake_vectors([text])[0])
    monkeypatch.setattr(vector_mod, "get_vector_store", lambda *a, **k: store)
    yield db, store, tmp_path
    db.close()


def _scene_base(db, key="s-wp12", name="资产测试场景", scene_type="education"):
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": key, "name": name, "scene_type": scene_type,
    })
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "测试库"})
    return scene, base


def _upload(db, scene_id, base_id, filename="note.md", content="# 函数\n\n函数的单调性与最值判断方法。\n"):
    return docs.upload_document(
        db, TENANT, "ops-1", scene_id, base_id,
        file_name=filename, raw=content.encode("utf-8"),
    )


def test_wp12_migration_notes_and_directories_are_operator_defined(env):
    db, _store, _tmp = env
    from cangqing_product.runtime.storage import db as db_mod

    assert db_mod.CURRENT_VERSION == "093"
    for table in (
        "knowledge_asset", "knowledge_asset_relation", "knowledge_asset_review",
        "knowledge_asset_source", "knowledge_directory", "knowledge_directory_asset",
    ):
        assert table in db_mod.TABLES
    assert "knowledge_base_id" in {row[1] for row in db.query("PRAGMA table_info(knowledge_directory)")}
    assert "knowledge_base_id" in {row[1] for row in db.query("PRAGMA table_info(knowledge_asset)")}
    scene, _base = _scene_base(db)
    assert scenes.require_scene(db, TENANT, scene["id"])["scene_type"] == "education"
    # 教育场景也不自动生成固定分类；目录由运营人员按知识库内容创建。
    with pytest.raises(O5Error) as missing_base:
        assets.list_directories(db, TENANT, scene["id"])
    assert missing_base.value.code == "KNOWLEDGE_BASE_REQUIRED"
    tree = assets.list_directories(db, TENANT, scene["id"], knowledge_base_id=base["id"])
    assert tree["total"] == 0
    assert tree["items"] == []
    general = scenes.create_scene(db, TENANT, "ops-1", {"scene_key": "s-general-wp12", "name": "通用场景", "scene_type": "general"})
    assert assets.list_directories(db, TENANT, general["id"])["total"] == 0


def test_wp12_directory_crud_custom_tree_constraints(env):
    db, _store, _tmp = env
    scene, base = _scene_base(db)
    tree = assets.list_directories(db, TENANT, scene["id"], knowledge_base_id=base["id"])
    assert tree["total"] == 0
    stage = assets.create_directory(db, TENANT, scene["id"], "ops-1", {
        "name": "初中", "node_type": "custom", "order_index": 10,
    }, knowledge_base_id=base["id"])
    grade = assets.create_directory(db, TENANT, scene["id"], "ops-1", {
        "name": "八年级", "parent_id": stage["id"], "node_type": "custom", "order_index": 10,
    }, knowledge_base_id=base["id"])
    junior = stage
    subject = assets.create_directory(db, TENANT, scene["id"], "ops-1", {
        "name": "数学", "parent_id": grade["id"], "node_type": "custom", "order_index": 10,
    }, knowledge_base_id=base["id"])
    textbook = assets.create_directory(db, TENANT, scene["id"], "ops-1", {
        "name": "人教版八年级数学", "parent_id": subject["id"], "node_type": "textbook", "order_index": 10,
    }, knowledge_base_id=base["id"])
    leaf = assets.create_directory(db, TENANT, scene["id"], "ops-1", {
        "name": "上册", "parent_id": textbook["id"], "node_type": "custom", "order_index": 10,
    }, knowledge_base_id=base["id"])
    # 同级同名冲突
    with pytest.raises(O5Error) as ei:
        assets.create_directory(db, TENANT, scene["id"], "ops-1", {
            "name": "数学", "parent_id": grade["id"], "node_type": "subject",
        }, knowledge_base_id=base["id"])
    assert ei.value.code == "KNOWLEDGE_DIRECTORY_NAME_CONFLICT"
    # 更新/移动 + 防环
    renamed = assets.update_directory(db, TENANT, scene["id"], subject["id"], "ops-1", {"name": "初中数学"}, knowledge_base_id=base["id"])
    assert renamed["name"] == "初中数学" and not renamed["is_system"]
    other_base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {
        "base_key": "kb-directory-other", "name": "其他知识库",
    })
    other_root = assets.create_directory(db, TENANT, scene["id"], "ops-1", {
        "name": "其他库目录",
    }, knowledge_base_id=other_base["id"])
    with pytest.raises(O5Error) as cross_base_move:
        assets.update_directory(
            db, TENANT, scene["id"], subject["id"], "ops-1",
            {"parent_id": other_root["id"]}, knowledge_base_id=base["id"],
        )
    assert cross_base_move.value.code == "KNOWLEDGE_DIRECTORY_NOT_FOUND"
    with pytest.raises(O5Error) as cycle:
        assets.update_directory(db, TENANT, scene["id"], subject["id"], "ops-1", {"parent_id": leaf["id"]}, knowledge_base_id=base["id"])
    assert cycle.value.code == "KNOWLEDGE_DIRECTORY_CYCLE"
    # 不再生成系统默认目录；有子目录的自定义目录同样不能删除。
    with pytest.raises(O5Error) as parent_err:
        assets.delete_directory(db, TENANT, scene["id"], junior["id"], knowledge_base_id=base["id"])
    assert parent_err.value.code == "KNOWLEDGE_DIRECTORY_NOT_EMPTY"
    with pytest.raises(O5Error) as nonempty:
        assets.delete_directory(db, TENANT, scene["id"], subject["id"], knowledge_base_id=base["id"])
    assert nonempty.value.code == "KNOWLEDGE_DIRECTORY_NOT_EMPTY"
    # 删除叶子目录
    assert assets.delete_directory(db, TENANT, scene["id"], leaf["id"], knowledge_base_id=base["id"])["deleted"] is True
    tree2 = assets.list_directories(db, TENANT, scene["id"], knowledge_base_id=base["id"])
    assert tree2["total"] == 4  # 初中、八年级、数学、教材目录；叶子目录已删除


def test_wp12_document_asset_sync_review_lifecycle_and_backfill(env):
    db, _store, _tmp = env
    scene, base = _scene_base(db)
    up = _upload(db, scene["id"], base["id"])
    # 文档资产在 upload 时已创建并绑定 asset_id
    doc_row = db.query(
        "SELECT id, asset_id, status FROM knowledge_scene_document WHERE id = ? AND tenant_id = ?",
        (up["document_id"], TENANT),
    )[0]
    assert doc_row[1], "文档应写入 asset_id"
    items, page = assets.list_assets(db, TENANT, scene["id"], knowledge_base_id=base["id"])
    assert page["total"] == 1 and len(items) == 1
    asset = items[0]
    assert asset["asset_type"] == "document" and asset["id"] == doc_row[1]
    assert asset["status"] == "draft"  # queued → draft（尚未加工）
    # 入库完成后资产状态同步为 ready
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    assert outcome["status"] == "succeeded"
    detail = assets.get_asset_detail(db, TENANT, scene["id"], asset["id"])
    assert detail["status"] == "ready"
    assert detail["document"]["status"] == "ready"
    assert detail["chunk_count"] >= 1
    assert detail["sources"] and detail["sources"][0]["source_ref_type"] == "document"
    assert detail["sources"][0]["source_version_id"] == up["version_id"]
    from cangqing_product import knowledge_runtime as runtime
    chunk_ids = [str(row[0]) for row in db.query(
        "SELECT id FROM knowledge_scene_chunk WHERE document_id = ? AND document_version_id = ?",
        (up["document_id"], up["version_id"]),
    )]
    assert chunk_ids
    scope = runtime.KnowledgeScope(TENANT, scene["id"], base["id"])
    assert runtime._load_valid_chunks(db, scope, chunk_ids) == {}
    # 加工完成不等于已发布：必须经过提交审核、审核通过、正式发布。
    with pytest.raises(O5Error) as managed:
        assets.update_asset(db, TENANT, scene["id"], asset["id"], "ops-1", {"status": "published"})
    assert managed.value.code == "KNOWLEDGE_ASSET_STATUS_MANAGED"
    assert db.query(
        "SELECT COUNT(*) FROM knowledge_asset WHERE id = ? AND status = 'published'",
        (asset["id"],),
    )[0][0] == 0
    with pytest.raises(O5Error) as managed_pub:
        assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {"action": "publish", "reason": "test"})
    assert managed_pub.value.code == "KNOWLEDGE_ASSET_REVIEW_REQUIRED"
    submitted = assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {
        "action": "submit_review", "reason": "提交审核",
    })
    assert submitted["after"] == {"status": "pending_review", "review_status": "pending"}
    approved = assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {
        "action": "approve", "reason": "内容抽检通过",
    })
    assert approved["action"] == "approve" and approved["after"]["review_status"] == "approved"
    assert approved["after"]["status"] == "ready"
    published = assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {
        "action": "publish", "reason": "正式发布",
    })
    assert published["after"]["status"] == "published"
    detail2 = assets.get_asset_detail(db, TENANT, scene["id"], asset["id"])
    assert detail2["status"] == "published" and detail2["review_status"] == "approved"
    assert len(detail2["reviews"]) == 3 and any(r["reason"] == "正式发布" for r in detail2["reviews"])
    assert set(runtime._load_valid_chunks(db, scope, chunk_ids)) == set(chunk_ids)

    # 新版本加工期间继续使用旧发布版本；新版本切换后撤销旧审核并重新走发布门槛。
    up2 = _upload(
        db, scene["id"], base["id"], filename="note.md",
        content="# 函数新版本\n\n函数单调性更新内容与示例。\n",
    )
    during = assets.get_asset_detail(db, TENANT, scene["id"], asset["id"])
    assert during["status"] == "published" and during["review_status"] == "approved"
    outcome2 = ingestion.process_ingest_run(db, TENANT, up2["ingest_run_id"])
    assert outcome2["status"] == "succeeded"
    after_reprocess = assets.get_asset_detail(db, TENANT, scene["id"], asset["id"])
    assert after_reprocess["status"] == "ready"
    assert after_reprocess["review_status"] == "none"
    chunk_ids2 = [str(row[0]) for row in db.query(
        "SELECT id FROM knowledge_scene_chunk WHERE document_id = ? AND document_version_id = ?",
        (up2["document_id"], up2["version_id"]),
    )]
    assert chunk_ids2 and runtime._load_valid_chunks(db, scope, chunk_ids2) == {}
    assert runtime._load_valid_chunks(db, scope, chunk_ids) == {}
    for action in ("submit_review", "approve", "publish"):
        assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {
            "action": action, "reason": f"新版本{action}",
        })
    assert set(runtime._load_valid_chunks(db, scope, chunk_ids2)) == set(chunk_ids2)
    assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {
        "action": "archive", "reason": "验证归档状态持久",
    })
    assert assets.get_asset_detail(db, TENANT, scene["id"], asset["id"])["status"] == "archived"

    # 回填：模拟历史文档缺少资产
    db.execute(
        "UPDATE knowledge_scene_document SET asset_id = '' WHERE id = ? AND tenant_id = ?",
        (up["document_id"], TENANT),
    )
    db.execute("DELETE FROM knowledge_asset_source WHERE asset_id = ? AND tenant_id = ?", (asset["id"], TENANT))
    db.execute("DELETE FROM knowledge_asset_review WHERE asset_id = ? AND tenant_id = ?", (asset["id"], TENANT))
    db.execute("DELETE FROM knowledge_asset WHERE id = ? AND tenant_id = ?", (asset["id"], TENANT))
    dry = assets.backfill_document_assets(db, TENANT, scene["id"], dry_run=True)
    assert dry["documents_total"] == 1 and dry["missing_assets"] == 1
    assert db.query("SELECT COUNT(*) FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ?", (TENANT, scene["id"]))[0][0] == 0
    applied = assets.backfill_document_assets(db, TENANT, scene["id"], dry_run=False)
    assert applied["created"] == 1 and applied["missing_assets"] == 1
    again = assets.backfill_document_assets(db, TENANT, scene["id"], dry_run=False)
    assert again["created"] == 0 and again["existing_assets"] == 1
    items2, _page2 = assets.list_assets(db, TENANT, scene["id"], knowledge_base_id=base["id"])
    assert items2[0]["status"] == "ready"


def test_wp12_manual_asset_lifecycle_relations_sources_and_scope(env):
    db, _store, _tmp = env
    scene, base = _scene_base(db)
    scene2, base2 = _scene_base(db, key="s-wp12-other", name="另一场景")
    standard = assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
        "asset_type": "standard", "title": "出题规范（示例）", "description": "测试资产",
        "knowledge_base_id": base["id"],
    })
    image = assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
        "asset_type": "image", "title": "受力分析示意图", "knowledge_base_id": base["id"],
    })
    # 历史 scene-level 资产和目录保留可读，但所有写操作必须拒绝。
    legacy_id = "legacy-unassigned-asset"
    now = "2026-12-31T00:00:00+00:00"
    db.execute(
        "INSERT INTO knowledge_asset "
        "(id, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id, "
        "title, description, status, review_status, version, metadata, created_by, updated_by, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (legacy_id, TENANT, scene["id"], "", "custom", "manual", "", "", "历史未归属资产", "",
         "draft", "none", 1, "{}", "ops-1", "ops-1", now, now),
    )
    legacy_dir_id = "legacy-unassigned-directory"
    db.execute(
        "INSERT INTO knowledge_directory "
        "(id, tenant_id, scene_id, knowledge_base_id, parent_id, name, node_type, order_index, is_system, "
        "metadata, created_by, updated_by, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (legacy_dir_id, TENANT, scene["id"], "", "", "历史目录", "custom", 0, 0, "{}",
         "ops-1", "ops-1", now, now),
    )
    for mutation in (
        lambda: assets.update_asset(db, TENANT, scene["id"], legacy_id, "ops-1", {"title": "不应允许修改"}),
        lambda: assets.add_asset_review(db, TENANT, scene["id"], legacy_id, "ops-1", {"action": "archive"}),
        lambda: assets.add_asset_source(db, TENANT, scene["id"], legacy_id, {"source_type": "manual"}),
        lambda: assets.create_directory(db, TENANT, scene["id"], "ops-1", {"name": "不应创建在历史范围"}),
        lambda: assets.update_directory(db, TENANT, scene["id"], legacy_dir_id, "ops-1", {"name": "不应重命名"}),
        lambda: assets.delete_directory(db, TENANT, scene["id"], legacy_dir_id),
    ):
        with pytest.raises(O5Error) as read_only:
            mutation()
        assert read_only.value.code == "KNOWLEDGE_BASE_NOT_FOUND"
    with pytest.raises(O5Error) as doc_manual:
        assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
            "asset_type": "document", "title": "不允许手工创建文档资产",
            "knowledge_base_id": base["id"],
        })
    assert doc_manual.value.code == "KNOWLEDGE_INVALID_INPUT"
    # 审核状态机
    submitted = assets.add_asset_review(db, TENANT, scene["id"], standard["id"], "ops-1", {
        "action": "submit_review", "reason": "提交审核",
    })
    assert submitted["after"] == {"status": "pending_review", "review_status": "pending"}
    with pytest.raises(O5Error) as need_review:
        assets.add_asset_review(db, TENANT, scene["id"], standard["id"], "ops-1", {"action": "publish", "reason": "x"})
    assert need_review.value.code == "KNOWLEDGE_ASSET_REVIEW_REQUIRED"
    assets.add_asset_review(db, TENANT, scene["id"], standard["id"], "ops-1", {"action": "approve"})
    published = assets.add_asset_review(db, TENANT, scene["id"], standard["id"], "ops-1", {"action": "publish"})
    assert published["status"] == "published"
    archived = assets.add_asset_review(db, TENANT, scene["id"], standard["id"], "ops-1", {"action": "archive"})
    assert archived["status"] == "archived"
    # 关系 + 来源
    rel = assets.add_asset_relation(db, TENANT, scene["id"], image["id"], "ops-1", {
        "to_asset_id": standard["id"], "relation_type": "cites_standard",
    })
    dup = assets.add_asset_relation(db, TENANT, scene["id"], image["id"], "ops-1", {
        "to_asset_id": standard["id"], "relation_type": "cites_standard",
    })
    assert dup["id"] == rel["id"]
    source_doc = _upload(
        db, scene["id"], base["id"], filename="asset-source.md",
        content="# 来源文档\n\n资产证据来源。\n",
    )
    source = assets.add_asset_source(db, TENANT, scene["id"], image["id"], {
        "source_type": "extracted", "source_ref_type": "document", "source_ref_id": source_doc["document_id"],
        "page_start": 12, "page_end": 12, "chapter_path": "第一章 > 第一节", "locator": "图1-1",
        "extractor": "docx_extract", "confidence": 0.92,
    })
    assert source["page_start"] == 12 and source["confidence"] == 0.92
    detail = assets.get_asset_detail(db, TENANT, scene["id"], image["id"])
    assert detail["relations"] and detail["relations"][0]["related_asset"]["id"] == standard["id"]
    assert detail["sources"][0]["locator"] == "图1-1"
    assert assets.delete_asset_relation(db, TENANT, scene["id"], image["id"], rel["id"])["deleted"] is True
    # 目录关联/解除 + 场景隔离
    tree = assets.list_directories(db, TENANT, scene["id"], knowledge_base_id=base["id"])
    grade = assets.create_directory(db, TENANT, scene["id"], "ops-1", {"name": "课程标准与素材"}, knowledge_base_id=base["id"])
    linked = assets.link_asset_to_directory(db, TENANT, scene["id"], grade["id"], image["id"], "ops-1", knowledge_base_id=base["id"])
    assert linked["linked"] is True
    filtered, page = assets.list_assets(db, TENANT, scene["id"], directory_id=grade["id"], knowledge_base_id=base["id"])
    assert page["total"] == 1 and filtered[0]["id"] == image["id"]
    dirs = assets.list_directories(db, TENANT, scene["id"], knowledge_base_id=base["id"])
    assert dirs["unassigned_assets"] == 1  # standard 未归类
    assert assets.unlink_asset_from_directory(db, TENANT, scene["id"], grade["id"], image["id"], knowledge_base_id=base["id"])["unlinked"] is True
    # 跨场景不可访问/关联
    with pytest.raises(O5Error) as not_found:
        assets.get_asset_detail(db, TENANT, scene2["id"], image["id"])
    assert not_found.value.code == "KNOWLEDGE_ASSET_NOT_FOUND"
    scene2_tree = assets.list_directories(db, TENANT, scene2["id"], knowledge_base_id=base2["id"])
    custom2 = assets.create_directory(db, TENANT, scene2["id"], "ops-1", {"name": "自定义目录"}, knowledge_base_id=base2["id"])
    with pytest.raises(O5Error) as cross:
        assets.link_asset_to_directory(db, TENANT, scene2["id"], custom2["id"], image["id"], "ops-1", knowledge_base_id=base2["id"])
    assert cross.value.code == "KNOWLEDGE_ASSET_NOT_FOUND"
    # 未知字段/非法关系
    with pytest.raises(O5Error) as self_rel:
        assets.add_asset_relation(db, TENANT, scene["id"], image["id"], "ops-1", {
            "to_asset_id": image["id"], "relation_type": "related_to",
        })
    assert self_rel.value.code == "KNOWLEDGE_INVALID_INPUT"
    assert scene2_tree["total"] == 0


@pytest.mark.asyncio
async def test_wp12_assets_and_directories_api(env):
    from cangqing_product.bff import create_app

    db, _store, _tmp = env
    scene, base = _scene_base(db, key="s-wp12-api", name="API 资产场景")
    up = _upload(db, scene["id"], base["id"])
    ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as client:
        login = await client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD})
        assert login.status_code == 200 and OPS_SESSION_COOKIE in client.cookies
        # 未登录拒绝
        anonymous = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local")
        async with anonymous as anon:
            denied = await anon.get(f"/api/ops/knowledge/scenes/{scene['id']}/assets")
            assert denied.status_code == 401
        tree_resp = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories",
            params={"knowledge_base_id": base["id"]},
        )
        assert tree_resp.status_code == 200, tree_resp.text
        tree = tree_resp.json()["data"]
        assert tree["total"] == 0 and tree["items"] == []
        root_dir = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories",
            json={"name": "八年级", "node_type": "custom", "knowledge_base_id": base["id"]},
        )
        assert root_dir.status_code == 200, root_dir.text
        created_dir = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories",
            json={"name": "数学", "parent_id": root_dir.json()["data"]["id"], "node_type": "custom", "knowledge_base_id": base["id"]},
        )
        assert created_dir.status_code == 200, created_dir.text
        custom_id = created_dir.json()["data"]["id"]
        updated_dir = await client.patch(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories/{custom_id}",
            params={"knowledge_base_id": base["id"]},
            json={"name": "用户自定义目录-重命名"},
        )
        assert updated_dir.status_code == 200 and updated_dir.json()["data"]["name"] == "用户自定义目录-重命名"
        assets_resp = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/assets",
            params={"knowledge_base_id": base["id"]},
        )
        assert assets_resp.status_code == 200, assets_resp.text
        payload = assets_resp.json()
        assert payload["page"]["total"] == 1
        asset_id = payload["data"][0]["id"]
        # 第二个知识库拥有独立目录树，不能挂载第一个知识库的资产。
        other_base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {
            "base_key": "kb-other", "name": "另一个知识库",
        })
        other_dir = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories",
            json={"name": "独立目录", "knowledge_base_id": other_base["id"]},
        )
        assert other_dir.status_code == 200, other_dir.text
        cross_link = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories/{other_dir.json()['data']['id']}/assets",
            params={"knowledge_base_id": other_base["id"]},
            json={"asset_id": asset_id},
        )
        assert cross_link.status_code == 409
        assert cross_link.json()["error"]["code"] == "KNOWLEDGE_DIRECTORY_SCOPE_MISMATCH"
        other_asset = assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
            "asset_type": "standard", "title": "另一个知识库的资产",
            "knowledge_base_id": other_base["id"],
        })
        with pytest.raises(O5Error) as cross_base_relation:
            assets.add_asset_relation(
                db, TENANT, scene["id"], asset_id, "ops-1",
                {"to_asset_id": other_asset["id"], "relation_type": "related_to"},
            )
        assert cross_base_relation.value.code == "KNOWLEDGE_ASSET_NOT_FOUND"
        # 关联目录 + 按目录筛选
        link = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories/{custom_id}/assets",
            params={"knowledge_base_id": base["id"]},
            json={"asset_id": asset_id},
        )
        assert link.status_code == 200
        filtered = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/assets", params={"directory_id": custom_id, "knowledge_base_id": base["id"]},
        )
        assert filtered.status_code == 200 and filtered.json()["page"]["total"] == 1
        # 资产 API 必须显式限定知识库，跨知识库 ID 不得读取。
        missing_scope = await client.get(f"/api/ops/knowledge/scenes/{scene['id']}/assets/{asset_id}")
        assert missing_scope.status_code == 422
        cross_scope = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/assets/{asset_id}",
            params={"knowledge_base_id": other_base["id"]},
        )
        assert cross_scope.status_code == 404
        # 详情 + 审核需 reason（无 header 400，有 header 200）
        detail_resp = await client.get(f"/api/ops/knowledge/scenes/{scene['id']}/assets/{asset_id}", params={"knowledge_base_id": base["id"]})
        assert detail_resp.status_code == 200 and detail_resp.json()["data"]["directories"][0]["id"] == custom_id
        review_no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/assets/{asset_id}/reviews",
            params={"knowledge_base_id": base["id"]},
            json={"action": "approve"},
        )
        assert review_no_reason.status_code == 400
        assert review_no_reason.json()["error"]["code"] in ("KNOWLEDGE_REASON_REQUIRED", "OPS_REASON_REQUIRED")
        from urllib.parse import quote

        submit_review = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/assets/{asset_id}/reviews",
            params={"knowledge_base_id": base["id"]},
            json={"action": "submit_review", "reason": "提交内容审核"},
            headers={"X-Ops-Reason": quote("提交内容审核")},
        )
        assert submit_review.status_code == 200, submit_review.text
        review_ok = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/assets/{asset_id}/reviews",
            params={"knowledge_base_id": base["id"]},
            json={"action": "approve", "reason": "抽检通过"},
            headers={"X-Ops-Reason": quote("抽检通过")},
        )
        assert review_ok.status_code == 200, review_ok.text
        # 删除目录需要 reason（系统目录 409；自定义非空 409；空自定义可删）
        empty_dir = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories",
            json={"name": "临时空目录", "node_type": "custom", "knowledge_base_id": base["id"]},
        )
        empty_id = empty_dir.json()["data"]["id"]
        del_no_reason = await client.delete(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories/{empty_id}",
            params={"knowledge_base_id": base["id"]},
        )
        assert del_no_reason.status_code == 400
        del_ok = await client.delete(
            f"/api/ops/knowledge/scenes/{scene['id']}/directories/{empty_id}",
            params={"knowledge_base_id": base["id"]},
            headers={"X-Ops-Reason": quote("清理临时目录")},
        )
        assert del_ok.status_code == 200, del_ok.text
        # 新建自定义资产 + 关联
        new_asset = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/assets",
            json={"asset_type": "standard", "title": "课程标准示例", "knowledge_base_id": base["id"]},
        )
        assert new_asset.status_code == 200, new_asset.text
        new_id = new_asset.json()["data"]["id"]
        rel = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/assets/{new_id}/relations",
            params={"knowledge_base_id": base["id"]},
            json={"to_asset_id": asset_id, "relation_type": "related_to"},
        )
        assert rel.status_code == 200, rel.text


def test_wp12_manual_asset_cannot_bypass_review_publication_state_machine(env):
    db, _store, _tmp = env
    scene, base = _scene_base(db)
    with pytest.raises(O5Error) as initial_status:
        assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
            "asset_type": "knowledge_point", "title": "未经审核知识点",
            "knowledge_base_id": base["id"], "status": "published",
        })
    assert initial_status.value.code == "KNOWLEDGE_ASSET_STATUS_MANAGED"
    asset = assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
        "asset_type": "knowledge_point", "title": "知识点",
        "knowledge_base_id": base["id"],
    })
    with pytest.raises(O5Error) as direct_approve:
        assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {"action": "approve"})
    assert direct_approve.value.code == "KNOWLEDGE_REVIEW_STATE_INVALID"
    with pytest.raises(O5Error) as direct_status:
        assets.update_asset(db, TENANT, scene["id"], asset["id"], "ops-1", {"review_status": "approved"})
    assert direct_status.value.code == "KNOWLEDGE_ASSET_REVIEW_MANAGED"
    assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {"action": "submit_review"})
    assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {"action": "approve"})
    published = assets.add_asset_review(
        db, TENANT, scene["id"], asset["id"], "ops-1",
        {"action": "publish", "reason": "完成内容核验"},
    )
    assert published["status"] == "published"
    final_asset = assets.get_asset_detail(db, TENANT, scene["id"], asset["id"])
    assert final_asset["status"] == "published"
    assert final_asset["review_status"] == "approved"
