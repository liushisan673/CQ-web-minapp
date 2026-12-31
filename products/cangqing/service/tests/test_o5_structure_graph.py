"""教材结构规则图谱：无需外部 LLM，从章节结构生成图谱候选（幂等/不覆盖人工锁定/
审核发布/批量发布/API 权限/原因/reauth/审计）。"""

from __future__ import annotations

import json
from urllib.parse import quote

import httpx
import pytest

from cangqing_product import knowledge_graph as graph
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.storage.db import Database

TENANT = "default"
PASSWORD = "OpsPass123"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_structure_graph.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge_storage"))
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    monkeypatch.setenv("CQ_TENANT_KEY", "default")
    db = Database()
    db.init()
    create_ops_account(
        db, username="opsadmin", password=PASSWORD, display_name="运营管理员",
        must_change_password=False,
    )
    yield db
    db.close()


def _seed_document_with_chapters(db, key="s-struct", doc_file="physics.md"):
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": key, "name": "教材结构图谱场景", "scene_type": "education",
    })
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "物理库"})
    up = docs.upload_document(
        db, TENANT, "ops-1", scene["id"], base["id"], file_name=doc_file,
        raw=b"# demo\n\n## chapter\n", idempotency_key=f"idem-{key}-0001",
    )
    doc_id, version_id = up["document_id"], up["version_id"]
    db.execute(
        "UPDATE knowledge_scene_document SET status = 'ready' WHERE id = ? AND tenant_id = ?",
        (doc_id, TENANT),
    )
    now = "2026-12-30T00:00:00+00:00"
    chapters = [
        ("c1", "", "第一章 运动的世界", 1, 1, 8, 0),
        ("c2", "c1", "第一节 动与静", 2, 1, 3, 1),
        ("c3", "c1", "第二节 快与慢", 2, 4, 6, 2),
        ("c4", "", "义务教育教科书", 1, 0, 0, 3),
        ("c5", "", "第二章", 1, 9, 12, 4),
        ("c6", "", "第一章 运动的世界", 1, 1, 8, 5),  # 重复章节（去重）
    ]
    for cid, parent_id, title, level, p_start, p_end, order in chapters:
        chapter_path = (
            f"第一章 运动的世界 > {title}" if parent_id == "c1" else title
        )
        db.execute(
            "INSERT INTO knowledge_document_chapter "
            "(id, tenant_id, scene_id, document_id, document_version_id, parent_id, chapter_path, "
            "level, title, page_start, page_end, order_index, block_count, metadata, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"{key}-{cid}", TENANT, scene["id"], doc_id, version_id, f"{key}-{parent_id}" if parent_id else "",
                chapter_path, level, title, p_start, p_end, order, 1, "{}", now, now,
            ),
        )
    return scene, base, doc_id, version_id


def test_structure_graph_generation_idempotent_lock_and_batch_publish(env):
    db = env
    scene, base, doc_id, _version_id = _seed_document_with_chapters(db)
    scene_id = scene["id"]
    base_id = base["id"]

    result = graph.build_structure_graph(db, TENANT, scene_id, "ops-1", {"knowledge_base_id": base_id})
    assert result["documents"] == 1
    assert result["chapters_created"] == 1
    assert result["knowledge_points_created"] == 2
    assert result["entities_created"] == 3
    assert result["relations_created"] == 4  # 2 sections * (part_of + has_knowledge_point)
    assert result["evidence_created"] == 7  # 3 entities + 4 relations (重复章节/噪声不重复证据)
    assert result["skipped_documents"] == []

    entities, page = graph.list_entities(db, TENANT, scene_id, source_kind="import", limit=50)
    assert page["total"] == 3
    by_name = {item["name"]: item for item in entities}
    assert set(by_name) == {"第一章 运动的世界", "第一节 动与静", "第二节 快与慢"}
    chapter = by_name["第一章 运动的世界"]
    section = by_name["第一节 动与静"]
    assert chapter["entity_type"] == "chapter" and section["entity_type"] == "knowledge_point"
    assert all(item["status"] == "draft" and item["manual_locked"] is False for item in entities)
    detail = graph.get_entity_detail(db, TENANT, scene_id, section["id"])
    assert detail["evidence"] and detail["evidence"][0]["extractor"] == "structure_rule"
    assert detail["evidence"][0]["source_asset_id"]
    assert detail["evidence"][0]["page_start"] == 1
    assert {rel["relation_type"] for rel in detail["relations"]} == {"part_of", "has_knowledge_point"}
    assert all(rel["status"] == "draft" and rel["source_kind"] == "import" for rel in detail["relations"])

    # 重复执行幂等：不新增实体/关系/证据
    rerun = graph.build_structure_graph(db, TENANT, scene_id, "ops-1", {"knowledge_base_id": base_id})
    assert rerun["entities_created"] == 0 and rerun["relations_created"] == 0
    assert rerun["evidence_created"] == 0
    assert rerun["entities_skipped"] == 3 and rerun["relations_skipped"] == 4

    # 人工编辑自动锁定，并命名不被结构规则重新生成覆盖
    edited = graph.update_entity(db, TENANT, scene_id, section["id"], "ops-1", {
        "properties": {"manual_note": "人工确认"}, "reason": "人工校对",
    })
    assert edited["manual_locked"] is True
    rerun2 = graph.build_structure_graph(db, TENANT, scene_id, "ops-1", {"knowledge_base_id": base_id})
    assert rerun2["entities_created"] == 0
    after = graph.get_entity_detail(db, TENANT, scene_id, section["id"])
    assert after["properties"] == {"manual_note": "人工确认"}

    # 批量审核发布（kind=all，filter=import）：逐条写审核留痕并发布
    batch = graph.batch_graph_action(db, TENANT, scene_id, "ops-1", {
        "kind": "all", "action": "approve_publish", "filter": {"source_kind": "import"}, "knowledge_base_id": base_id,
        "reason": "批量审核导入候选",
    })
    assert batch["total"] == 7 and batch["succeeded"] == 7 and batch["failed"] == 0
    assert all(item["status"] == "published" for item in batch["results"])
    published_entities = graph.list_entities(
        db, TENANT, scene_id, source_kind="import", status="published", limit=50,
    )
    assert published_entities[1]["total"] == 3
    published_rels = graph.list_relations(
        db, TENANT, scene_id, source_kind="import", status="published", limit=50,
    )
    assert published_rels[1]["total"] == 4
    detail = graph.get_entity_detail(db, TENANT, scene_id, section["id"])
    actions = [review["action"] for review in detail["reviews"]]
    assert "submit_review" in actions and "approve" in actions and "publish" in actions
    query = graph.query_graph(db, TENANT, scene_id, q="运动", only_published=True)
    assert query["total_entities"] >= 1
    assert all(item["status"] == "published" for item in query["entities"])

    # 再批量发布：全部跳过
    again = graph.batch_graph_action(db, TENANT, scene_id, "ops-1", {
        "kind": "all", "action": "approve_publish", "filter": {"source_kind": "import"}, "knowledge_base_id": base_id,
        "reason": "重复发布",
    })
    assert again["succeeded"] == 0 and again["skipped"] == 7

    with pytest.raises(O5Error) as no_filter:
        graph.batch_graph_action(db, TENANT, scene_id, "ops-1", {
            "kind": "all", "action": "approve_publish", "reason": "无范围", "knowledge_base_id": base_id,
        })
    assert no_filter.value.code == "KNOWLEDGE_INVALID_INPUT"
    with pytest.raises(O5Error) as bad_filter:
        graph.batch_graph_action(db, TENANT, scene_id, "ops-1", {
            "kind": "entity", "action": "publish", "filter": {"unknown": 1}, "knowledge_base_id": base_id,
        })
    assert bad_filter.value.code == "KNOWLEDGE_INVALID_INPUT"

    # 无章节文档跳过（不影响）
    empty = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": "s-struct-empty", "name": "无章节场景", "scene_type": "education",
    })
    empty_base = scenes.create_base(db, TENANT, "ops-1", empty["id"], {"base_key": "kb-empty", "name": "空知识库"})
    empty_result = graph.build_structure_graph(db, TENANT, empty["id"], "ops-1", {"knowledge_base_id": empty_base["id"]})
    assert empty_result["documents"] == 0 and empty_result["entities_created"] == 0
    assert empty_result["skipped_documents"] == []


@pytest.mark.asyncio
async def test_structure_graph_ops_api_permissions_reason_reauth_audit(env):
    db = env
    scene, base, doc_id, _version_id = _seed_document_with_chapters(db, key="s-struct-api")
    base_id = base["id"]
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES (?,?,?,?,0,?,?) ON CONFLICT (role_id) DO NOTHING",
        ("role-readonly-struct", "只读", "仅知识只读", json.dumps(["ops.knowledge.read"]), now, now),
    )
    create_ops_account(
        db, username="opsread", password=PASSWORD, display_name="只读运营",
        role_id="role-readonly-struct", must_change_password=False,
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
            assert (await anon.post(
                f"/api/ops/knowledge/scenes/{scene['id']}/graph/build-structure",
            )).status_code == 401
            assert (await anon.post(
                f"/api/ops/knowledge/scenes/{scene['id']}/graph/batch-action",
                json={"kind": "all", "action": "approve_publish", "filter": {"source_kind": "import"}, "knowledge_base_id": base_id},
            )).status_code == 401

        built = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/build-structure", json={"knowledge_base_id": base_id},
        )
        assert built.status_code == 200, built.text
        bdata = built.json()["data"]
        assert bdata["entities_created"] == 3 and bdata["relations_created"] == 4

        batch_url = f"/api/ops/knowledge/scenes/{scene['id']}/graph/batch-action"
        no_reason = await client.post(batch_url, json={
            "kind": "all", "action": "approve_publish", "filter": {"source_kind": "import"}, "knowledge_base_id": base_id,
        })
        assert no_reason.status_code == 400
        no_reauth = await client.post(
            batch_url, json={
                "kind": "all", "action": "approve_publish", "filter": {"source_kind": "import"}, "knowledge_base_id": base_id,
            },
            headers={"X-Ops-Reason": quote("批量审核发布候选")},
        )
        assert no_reauth.status_code == 403
        assert no_reauth.json()["error"]["code"] == "KNOWLEDGE_REAUTH_REQUIRED"
        published = await client.post(
            batch_url, json={
                "kind": "all", "action": "approve_publish", "filter": {"source_kind": "import"}, "knowledge_base_id": base_id,
            },
            headers={"X-Ops-Reason": quote("批量审核发布候选"), "X-Ops-Reauth": await _reauth(client)},
        )
        assert published.status_code == 200, published.text
        pdata = published.json()["data"]
        assert pdata["total"] == 7 and pdata["succeeded"] == 7

        actions = {
            str(r[0]) for r in db.query(
                "SELECT DISTINCT action FROM ops_audit_log WHERE action IN "
                "('knowledge.graph.build_structure','knowledge.graph.batch_action')",
            )
        }
        assert {"knowledge.graph.build_structure", "knowledge.graph.batch_action"} <= actions

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as readonly:
        login = await readonly.post("/api/ops/auth/login", json={"username": "opsread", "password": PASSWORD})
        assert login.status_code == 200
        denied_build = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/build-structure", json={"knowledge_base_id": base_id},
        )
        assert denied_build.status_code == 403
        denied_batch = await readonly.post(
            batch_url, json={"kind": "all", "action": "approve_publish", "filter": {"source_kind": "import"}, "knowledge_base_id": base_id},
            headers={"X-Ops-Reason": quote("尝试批量发布")},
        )
        assert denied_batch.status_code == 403
