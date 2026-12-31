"""WP16：知识图谱（迁移 089、配置化抽取、实体/关系/证据 CRUD 与审计来源、
人工锁定、审核发布生命周期、合并/拆分、邻域查询与发布过滤、
Agent 抽取任务不伪造与人工锁定保护、权限/原因/reauth/审计、场景隔离）。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest

from cangqing_product import background_jobs as jobs
from cangqing_product import knowledge_exams as exams
from cangqing_product import knowledge_graph as graph
from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_scenes as scenes
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.storage.db import Database

TENANT = "default"
PASSWORD = "OpsPass123"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_wp16.db'}")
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
    yield db, tmp_path
    db.close()


def _scene(db, key="s-wp16", name="知识图谱测试场景"):
    return scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": key, "name": name, "scene_type": "education",
    })


def _base_id(db, scene_id):
    rows = db.query(
        "SELECT id FROM knowledge_base WHERE tenant_id = ? AND scene_id = ? AND base_key = ?",
        (TENANT, scene_id, "wp16-graph-base"),
    )
    if rows:
        return str(rows[0][0])
    return scenes.create_base(db, TENANT, "ops-1", scene_id, {
        "base_key": "wp16-graph-base", "name": "知识图谱知识库",
    })["id"]
def _update_entity(db, tenant_id, scene_id, entity_id, actor, body):
    return graph.update_entity(db, tenant_id, scene_id, entity_id, actor, body, _base_id(db, scene_id))


def _entity_action(db, tenant_id, scene_id, entity_id, actor, body):
    return graph.entity_action(db, tenant_id, scene_id, entity_id, actor, body, _base_id(db, scene_id))


def _update_relation(db, tenant_id, scene_id, relation_id, actor, body):
    return graph.update_relation(db, tenant_id, scene_id, relation_id, actor, body, _base_id(db, scene_id))


def _relation_action(db, tenant_id, scene_id, relation_id, actor, body):
    return graph.relation_action(db, tenant_id, scene_id, relation_id, actor, body, _base_id(db, scene_id))


def _merge_entities(db, tenant_id, scene_id, actor, body):
    return graph.merge_entities(db, tenant_id, scene_id, actor, {**body, "knowledge_base_id": _base_id(db, scene_id)})


def _split_entity(db, tenant_id, scene_id, actor, body):
    return graph.split_entity(db, tenant_id, scene_id, actor, {**body, "knowledge_base_id": _base_id(db, scene_id)})



def _entity(db, scene_id, name, **overrides):
    payload = {"name": name, "entity_type": "knowledge_point", "knowledge_base_id": _base_id(db, scene_id)}
    payload.update(overrides)
    return graph.create_entity(db, TENANT, scene_id, "ops-1", payload)


def _relation(db, scene_id, source_id, target_id, relation_type="related_to", **overrides):
    payload = {
        "source_entity_id": source_id,
        "target_entity_id": target_id,
        "relation_type": relation_type,
        "knowledge_base_id": _base_id(db, scene_id),
    }
    payload.update(overrides)
    return graph.create_relation(db, TENANT, scene_id, "ops-1", payload)


def test_wp16_migration_config_entity_relation_crud_and_isolation(env):
    db, _tmp = env
    from cangqing_product.runtime.storage import db as db_mod

    assert db_mod.CURRENT_VERSION == "093"
    for table in ("kg_entity", "kg_relation", "kg_evidence"):
        assert table in db_mod.TABLES
    tables = db.table_names()
    assert {"kg_entity", "kg_relation", "kg_evidence"} <= tables
    service_root = Path(__file__).resolve().parents[1]
    assert (service_root / "migrations" / "089_o5_kg_graph.sql").is_file()
    assert (service_root / "migrations" / "sqlite" / "089_o5_kg_graph.sql").is_file()
    pg_count = len(list((service_root / "migrations").glob("*.sql")))
    sqlite_count = len(list((service_root / "migrations" / "sqlite").glob("*.sql")))
    assert pg_count == sqlite_count == 93

    # 配置默认值 + 校验 + 保存
    config = graph.get_graph_config(db)
    assert config["enabled"] is False and config["provider"] == "" and config["model"] == ""
    assert any(e["value"] == "knowledge_point" for e in config["entity_types"])
    assert any(e["value"] == "prerequisite_of" for e in config["relation_types"])
    assert config["max_entities"] >= 1 and config["min_confidence"] == 0.0
    with pytest.raises(O5Error) as bad_cfg:
        graph.save_graph_config(db, {"unknown": 1}, actor="ops-1", reason="测试")
    assert bad_cfg.value.code == "KG_CONFIG_INVALID"
    with pytest.raises(O5Error) as bad_enum:
        graph.save_graph_config(
            db, {"entity_types": [{"value": "Bad Value", "label": "坏"}]},
            actor="ops-1", reason="测试",
        )
    assert bad_enum.value.code == "KG_CONFIG_INVALID"
    with pytest.raises(O5Error) as bad_range:
        graph.save_graph_config(db, {"max_entities": 0}, actor="ops-1", reason="测试")
    assert bad_range.value.code == "KG_CONFIG_INVALID"
    saved = graph.save_graph_config(
        db, {"enabled": True, "provider": "p1", "model": "m1", "max_entities": 20},
        actor="ops-1", reason="启用抽取配置",
    )
    assert saved["enabled"] is True and saved["provider"] == "p1" and saved["max_entities"] == 20
    assert saved["meta"]["updated_by"] == "ops-1" and saved["meta"]["updated_reason"] == "启用抽取配置"

    scene = _scene(db, key="s-wp16-crud", name="图谱 CRUD 场景")
    scene2 = _scene(db, key="s-wp16-other", name="另一场景")

    # 实体创建 + 统一资产/来源/证据
    created = _entity(
        db, scene["id"], " 浮力 ",
        aliases=["浮力公式", "浮力 "], properties={"subject": "物理"},
        confidence=0.9,
        evidence=[{"source_type": "manual", "quote": "浮力方向竖直向上", "page_start": 3}],
    )
    entity_id = created["id"]
    assert created["name"] == "浮力" and created["canonical_key"] == "浮力"
    assert created["aliases"] == ["浮力公式"]
    assert created["entity_type"] == "knowledge_point"
    assert created["source_kind"] == "manual" and created["manual_locked"] is False
    assert created["status"] == "draft" and created["review_status"] == "none"
    assert created["properties"] == {"subject": "物理"} and created["confidence"] == 0.9
    assert len(created["evidence"]) == 1 and created["evidence"][0]["quote"] == "浮力方向竖直向上"
    asset_row = db.query(
        "SELECT asset_type, source_ref_type, source_ref_id, status, review_status "
        "FROM knowledge_asset WHERE id = ? AND tenant_id = ?",
        (created["asset_id"], TENANT),
    )[0]
    assert asset_row[0] == "knowledge_point" and asset_row[1] == "kg_entity"
    assert asset_row[2] == entity_id and asset_row[3] == "draft"
    source_row = db.query(
        "SELECT source_type, locator FROM knowledge_asset_source "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ?",
        (TENANT, scene["id"], created["asset_id"]),
    )[0]
    assert source_row[0] == "manual" and source_row[1] == "浮力"

    # 同场景同类型同归一化键重复 → 409 并返回既有 ID
    with pytest.raises(O5Error) as dup:
        _entity(db, scene["id"], "浮力 ", entity_type="knowledge_point")
    assert dup.value.code == "KG_ENTITY_DUPLICATE" and dup.value.status == 409
    assert dup.value.details["entity_id"] == entity_id
    # 不同实体类型可使用相同名称
    concept = _entity(db, scene["id"], "浮力", entity_type="concept")
    assert concept["entity_type"] == "concept" and concept["asset_id"]

    # 列表筛选
    listed, page = graph.list_entities(
        db, TENANT, scene["id"], q="浮力", entity_type="knowledge_point", status="draft",
        source_kind="manual", manual_locked="0",
    )
    assert page["total"] == 1 and listed[0]["id"] == entity_id
    assert listed[0]["relation_count"] == 0
    assert graph.list_entities(db, TENANT, scene["id"], entity_type="chapter")[1]["total"] == 0

    # 实体编辑：人工编辑自动锁定；重复归一化键拒绝
    updated = _update_entity(db, TENANT, scene["id"], entity_id, "ops-1", {
        "properties": {"subject": "物理", "grade": "初中二年级"},
        "aliases": ["浮力公式", "阿基米德原理"],
        "reason": "人工补充属性",
    })
    assert updated["manual_locked"] is True and updated["version"] >= 2
    assert updated["properties"]["grade"] == "初中二年级"
    assert any(r["action"] == "edit" for r in updated["reviews"])
    other = _entity(db, scene["id"], "压强")
    with pytest.raises(O5Error) as dup_edit:
        _update_entity(db, TENANT, scene["id"], other["id"], "ops-1", {
            "canonical_key": "浮力",
        })
    assert dup_edit.value.code == "KG_ENTITY_DUPLICATE"
    with pytest.raises(O5Error) as bad_field:
        _update_entity(db, TENANT, scene["id"], entity_id, "ops-1", {"unknown": 1})
    assert bad_field.value.code == "KNOWLEDGE_INVALID_INPUT"

    # 关系创建（校验/去重/来源证据/统一关系）
    relation = _relation(
        db, scene["id"], entity_id, other["id"], "prerequisite_of",
        properties={"weight": 0.8}, confidence=0.7,
        evidence=[{"quote": "学习压强前需了解浮力", "page_start": 1, "locator": "p2"}],
    )
    relation_id = relation["id"]
    assert relation["status"] == "draft" and relation["review_status"] == "none"
    assert relation["source_entity"]["id"] == entity_id
    assert relation["target_entity"]["id"] == other["id"]
    assert len(relation["evidence"]) == 1
    assert relation["evidence"][0]["locator"] == "p2"
    with pytest.raises(O5Error) as self_rel:
        _relation(db, scene["id"], entity_id, entity_id)
    assert self_rel.value.code == "KNOWLEDGE_INVALID_INPUT"
    with pytest.raises(O5Error) as bad_type:
        _relation(db, scene["id"], entity_id, other["id"], "not-a-relation")
    assert bad_type.value.code == "KNOWLEDGE_INVALID_INPUT"
    with pytest.raises(O5Error) as dup_rel:
        _relation(db, scene["id"], entity_id, other["id"], "prerequisite_of")
    assert dup_rel.value.code == "KG_RELATION_DUPLICATE" and dup_rel.value.status == 409
    assert dup_rel.value.details["relation_id"] == relation_id
    listed_entities, _p = graph.list_entities(db, TENANT, scene["id"], entity_type="knowledge_point")
    degrees = {item["id"]: item["relation_count"] for item in listed_entities}
    assert degrees[entity_id] == 1 and degrees[other["id"]] == 1
    listed_rels, rel_page = graph.list_relations(
        db, TENANT, scene["id"], relation_type="prerequisite_of", entity_id=entity_id,
    )
    assert rel_page["total"] == 1 and listed_rels[0]["id"] == relation_id
    assert listed_rels[0]["evidence_count"] == 1

    # 关系编辑自动锁定
    rel_updated = _update_relation(db, TENANT, scene["id"], relation_id, "ops-1", {
        "confidence": 0.65, "properties": {"weight": 0.9},
    })
    assert rel_updated["manual_locked"] is True and rel_updated["confidence"] == 0.65
    assert rel_updated["version"] >= 2

    # 追加证据（实体/关系），只增不改
    source_asset = assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
        "asset_type": "document", "title": "来源教材", "knowledge_base_id": _base_id(db, scene["id"]),
    })
    ev_entity = graph.add_evidence(db, TENANT, scene["id"], "ops-1", {
        "entity_id": entity_id, "source_asset_id": source_asset["id"], "source_type": "document", "knowledge_base_id": _base_id(db, scene["id"]),
        "page_start": 5, "chapter_path": "第一章/浮力", "quote": "浮力来源证据",
        "extractor": "manual",
    })
    ev_relation = graph.add_evidence(db, TENANT, scene["id"], "ops-1", {
        "relation_id": relation_id, "quote": "关系补充证据",
        "bbox": {"x": 1, "y": 2},
    })
    assert ev_entity["entity_id"] == entity_id and ev_relation["relation_id"] == relation_id
    assert ev_entity["bbox"] == {} and ev_relation["bbox"] == {"x": 1, "y": 2}
    entity_detail = graph.get_entity_detail(db, TENANT, scene["id"], entity_id)
    assert len(entity_detail["evidence"]) == 2
    relation_detail = graph.get_relation_detail(db, TENANT, scene["id"], relation_id)
    assert len(relation_detail["evidence"]) == 2
    with pytest.raises(O5Error) as no_target:
        graph.add_evidence(db, TENANT, scene["id"], "ops-1", {"quote": "无目标"})
    assert no_target.value.code == "KNOWLEDGE_INVALID_INPUT"
    with pytest.raises(O5Error) as bad_entity_ev:
        graph.add_evidence(db, TENANT, scene["id"], "ops-1", {
            "entity_id": "not-exist", "quote": "x",
        })
    assert bad_entity_ev.value.code == "KG_ENTITY_NOT_FOUND"

    # 实体/关系审核发布生命周期
    with pytest.raises(O5Error) as need_review:
        _entity_action(db, TENANT, scene["id"], entity_id, "ops-1", {
            "action": "publish", "reason": "未审核尝试发布",
        })
    assert need_review.value.code == "KG_REVIEW_REQUIRED" and need_review.value.status == 409
    e_sub = _entity_action(db, TENANT, scene["id"], entity_id, "ops-1", {
        "action": "submit_review", "reason": "提交实体审核",
    })
    assert e_sub["status"] == "pending_review" and e_sub["review_status"] == "pending"
    e_approve = _entity_action(db, TENANT, scene["id"], entity_id, "ops-1", {
        "action": "approve", "reason": "实体审核通过",
    })
    assert e_approve["status"] == "ready" and e_approve["review_status"] == "approved"
    e_pub = _entity_action(db, TENANT, scene["id"], entity_id, "ops-1", {
        "action": "publish", "reason": "发布实体",
    })
    assert e_pub["status"] == "published"
    asset_status = db.query(
        "SELECT status, review_status FROM knowledge_asset WHERE id = ?", (entity_id,),
    )[0]
    assert asset_status[0] == "published" and asset_status[1] == "approved"
    assert any(r["review_type"] == "kg_entity_review" and r["action"] == "publish"
               for r in e_pub["reviews"])
    e_arch = _entity_action(db, TENANT, scene["id"], entity_id, "ops-1", {
        "action": "archive", "reason": "归档实体",
    })
    assert e_arch["status"] == "archived"
    with pytest.raises(O5Error) as invalid_state:
        _entity_action(db, TENANT, scene["id"], entity_id, "ops-1", {
            "action": "approve", "reason": "非法流转",
        })
    assert invalid_state.value.code == "KG_INVALID_STATE"
    with pytest.raises(O5Error) as locked_entity:
        _update_entity(db, TENANT, scene["id"], entity_id, "ops-1", {"name": "改名"})
    assert locked_entity.value.code == "KG_ENTITY_IMMUTABLE"

    with pytest.raises(O5Error) as rel_need_review:
        _relation_action(db, TENANT, scene["id"], relation_id, "ops-1", {
            "action": "publish", "reason": "未审核发布",
        })
    assert rel_need_review.value.code == "KG_REVIEW_REQUIRED"
    _relation_action(db, TENANT, scene["id"], relation_id, "ops-1", {
        "action": "submit_review", "reason": "提交关系审核",
    })
    _relation_action(db, TENANT, scene["id"], relation_id, "ops-1", {
        "action": "approve", "reason": "关系审核通过",
    })
    r_pub = _relation_action(db, TENANT, scene["id"], relation_id, "ops-1", {
        "action": "publish", "reason": "发布关系",
    })
    assert r_pub["status"] == "published"
    assert any(r["review_type"] == "kg_relation_review" for r in r_pub["reviews"])
    r_arch = _relation_action(db, TENANT, scene["id"], relation_id, "ops-1", {
        "action": "archive", "reason": "归档关系",
    })
    assert r_arch["status"] == "archived"
    with pytest.raises(O5Error) as locked_rel:
        _update_relation(db, TENANT, scene["id"], relation_id, "ops-1", {"confidence": 0.5})
    assert locked_rel.value.code == "KG_RELATION_IMMUTABLE"

    # 场景隔离
    with pytest.raises(O5Error) as cross:
        graph.get_entity_detail(db, TENANT, scene2["id"], other["id"])
    assert cross.value.code == "KG_ENTITY_NOT_FOUND" and cross.value.status == 404
    assert graph.list_entities(db, TENANT, scene2["id"])[1]["total"] == 0
    assert graph.list_relations(db, TENANT, scene2["id"])[1]["total"] == 0
    with pytest.raises(O5Error) as cross_rel:
        _relation(db, scene2["id"], entity_id, other["id"])
    assert cross_rel.value.code == "KG_ENTITY_NOT_FOUND"


def test_wp16_merge_split_neighborhood_query_and_published_filter(env):
    db, _tmp = env
    scene = _scene(db, key="s-wp16-merge", name="合并拆分场景")
    a = _entity(db, scene["id"], "力")
    b = _entity(db, scene["id"], "受力分析")
    c = _entity(db, scene["id"], "牛顿第一定律")
    d = _entity(db, scene["id"], "惯性", entity_type="concept")
    e = _entity(db, scene["id"], "受力分析（旧）", entity_type="concept", aliases=["受力分析别名"])
    rel_a_b = _relation(db, scene["id"], a["id"], b["id"], "part_of")
    rel_b_c = _relation(db, scene["id"], b["id"], c["id"], "prerequisite_of")
    rel_c_d = _relation(db, scene["id"], c["id"], d["id"], "related_to")
    rel_e_c = _relation(db, scene["id"], e["id"], c["id"], "prerequisite_of")
    # WP15 集成：试题知识点引用 E，并生成 tests_knowledge_point 统一资产关系
    paper = exams.create_paper(db, TENANT, scene["id"], "ops-1", {
        "title": "图谱集成测试卷", "year": 2025, "region": "安徽",
        "exam_type": "final", "subject": "物理",
    })
    question = exams.create_question(db, TENANT, scene["id"], "ops-1", {
        "paper_id": paper["id"], "question_no": "1", "question_type": "single_choice",
        "stem": "关于受力分析的说法正确的是（ ）", "answer": "A", "knowledge_point_ids": [e["id"]],
    })
    assert question["knowledge_point_ids"] == [e["id"]]
    ar_row = db.query(
        "SELECT to_asset_id FROM knowledge_asset_relation WHERE tenant_id = ? AND scene_id = ? "
        "AND from_asset_id = ? AND relation_type = 'tests_knowledge_point'",
        (TENANT, scene["id"], question["asset_id"]),
    )[0]
    assert ar_row[0] == e["asset_id"]

    # 合并 E -> B：
    #  - E->C prerequisite_of 与 B->C prerequisite_of 重复 → 归档去重
    #  - 试题知识点 ID 与统一资产关系迁移到 B
    #  - 源实体标记 merged 并保留 merged_into/审核留痕
    merged = _merge_entities(db, TENANT, scene["id"], "ops-1", {
        "target_entity_id": b["id"],
        "source_entity_ids": [e["id"]],
        "reason": "同义实体合并",
    })
    assert merged["id"] == b["id"]
    assert merged["manual_locked"] is True
    assert "受力分析别名" in merged["aliases"]
    assert any(r["action"] == "merge" for r in merged["reviews"])
    assert merged["merge_summary"]["relations_archived"] == 1
    assert merged["merge_summary"]["questions_updated"] == 1
    assert merged["merge_summary"]["asset_relations_updated"] == 1
    source_detail = graph.get_entity_detail(db, TENANT, scene["id"], e["id"])
    assert source_detail["status"] == "merged"
    assert source_detail["merged_into"] == b["id"]
    assert source_detail["manual_locked"] is True
    assert any(r["action"] == "merge" for r in source_detail["reviews"])
    archived_rel = graph.get_relation_detail(db, TENANT, scene["id"], rel_e_c["id"])
    assert archived_rel["status"] == "archived"
    q_after = exams.get_question_detail(db, TENANT, scene["id"], question["id"])
    assert q_after["knowledge_point_ids"] == [b["id"]]
    ar_after = db.query(
        "SELECT to_asset_id FROM knowledge_asset_relation WHERE tenant_id = ? AND scene_id = ? "
        "AND from_asset_id = ? AND relation_type = 'tests_knowledge_point'",
        (TENANT, scene["id"], question["asset_id"]),
    )
    assert [r[0] for r in ar_after] == [b["asset_id"]]
    # 已合并实体不可再作为关系端点或合并源/目标
    with pytest.raises(O5Error) as merged_entity:
        _relation(db, scene["id"], e["id"], a["id"])
    assert merged_entity.value.code == "KG_ENTITY_UNAVAILABLE"
    with pytest.raises(O5Error) as merged_source:
        _merge_entities(db, TENANT, scene["id"], "ops-1", {
            "target_entity_id": a["id"], "source_entity_ids": [e["id"]],
        })
    assert merged_source.value.code == "KG_ENTITY_IMMUTABLE"
    with pytest.raises(O5Error) as merged_action:
        _entity_action(db, TENANT, scene["id"], e["id"], "ops-1", {
            "action": "submit_review", "reason": "x",
        })
    assert merged_action.value.code == "KG_INVALID_STATE"

    # 合并 F -> B：F->A 关系迁移到 B->A
    f = _entity(db, scene["id"], "压力")
    rel_f_a = _relation(db, scene["id"], f["id"], a["id"], "prerequisite_of")
    merged2 = _merge_entities(db, TENANT, scene["id"], "ops-1", {
        "target_entity_id": b["id"], "source_entity_ids": [f["id"]],
        "reason": "并入受力分析",
    })
    assert merged2["merge_summary"]["relations_moved"] == 1
    moved = graph.get_relation_detail(db, TENANT, scene["id"], rel_f_a["id"])
    assert moved["source_entity_id"] == b["id"] and moved["target_entity_id"] == a["id"]
    assert "压力" in merged2["aliases"]

    # 拆分 B：新建实体并迁移指定关系
    g = _entity(db, scene["id"], "惯性定律")
    rel_b_g = _relation(db, scene["id"], b["id"], g["id"], "related_to")
    split = _split_entity(db, TENANT, scene["id"], "ops-1", {
        "entity_id": b["id"],
        "name": "受力分析方法",
        "entity_type": "knowledge_point",
        "aliases": ["受力分析方法别名"],
        "properties": {"kind": "method"},
        "relation_ids": [rel_b_g["id"]],
        "reason": "拆分方法类知识",
    })
    new_entity = split["entity"]
    assert new_entity["name"] == "受力分析方法"
    assert new_entity["manual_locked"] is True and new_entity["status"] == "draft"
    assert split["migrated_relation_ids"] == [rel_b_g["id"]]
    assert split["source"]["manual_locked"] is True
    assert any(r["action"] == "split" for r in split["source"]["reviews"])
    assert any(r["action"] == "split" for r in new_entity["reviews"])
    moved_rel = graph.get_relation_detail(db, TENANT, scene["id"], rel_b_g["id"])
    assert moved_rel["source_entity_id"] == new_entity["id"]
    assert moved_rel["target_entity_id"] == g["id"]
    with pytest.raises(O5Error) as dup_split:
        _split_entity(db, TENANT, scene["id"], "ops-1", {
            "entity_id": b["id"], "name": "受力分析",
        })
    assert dup_split.value.code == "KG_ENTITY_DUPLICATE"

    # 发布 A、B、C 与 A->B、B->C 关系，保留 D 与 C->D 草稿
    for ent in (a, b, c):
        for action, reason in (("submit_review", "提交"), ("approve", "通过"), ("publish", "发布")):
            _entity_action(db, TENANT, scene["id"], ent["id"], "ops-1", {
                "action": action, "reason": reason,
            })
    for rel in (rel_a_b, rel_b_c):
        for action, reason in (("submit_review", "提交"), ("approve", "通过"), ("publish", "发布")):
            _relation_action(db, TENANT, scene["id"], rel["id"], "ops-1", {
                "action": action, "reason": reason,
            })
    # 邻域查询：管理员全量 vs 仅已发布
    full_neighborhood = graph.get_neighborhood(
        db, TENANT, scene["id"], a["id"], depth=2, only_published=False,
    )
    node_ids = {node["id"] for node in full_neighborhood["nodes"]}
    assert {a["id"], b["id"], c["id"]} <= node_ids
    assert full_neighborhood["edge_count"] >= 2
    published = graph.get_neighborhood(
        db, TENANT, scene["id"], a["id"], depth=2, only_published=True,
    )
    pub_node_ids = {node["id"] for node in published["nodes"]}
    assert pub_node_ids == {a["id"], b["id"], c["id"]}
    assert d["id"] not in pub_node_ids
    pub_edge_types = {(e["source_entity_id"], e["target_entity_id"], e["relation_type"])
                      for e in published["edges"]}
    assert (a["id"], b["id"], "part_of") in pub_edge_types
    assert (b["id"], c["id"], "prerequisite_of") in pub_edge_types
    assert all(e["status"] == "published" for e in published["edges"])
    # 未发布起点在 only_published 下返回空
    empty = graph.get_neighborhood(
        db, TENANT, scene["id"], d["id"], depth=1, only_published=True,
    )
    assert empty["nodes"] == [] and empty["edges"] == []
    # 关系类型过滤
    by_type = graph.get_neighborhood(
        db, TENANT, scene["id"], b["id"], depth=1, relation_types="prerequisite_of",
        only_published=True,
    )
    assert all(e["relation_type"] == "prerequisite_of" for e in by_type["edges"])

    # 图谱查询（关键词/类型/关系类型/发布过滤）
    query_all = graph.query_graph(db, TENANT, scene["id"], q="力")
    assert query_all["total_entities"] >= 1
    query_pub = graph.query_graph(
        db, TENANT, scene["id"], q="", only_published=True, limit=50,
    )
    assert {e["id"] for e in query_pub["entities"]} >= {a["id"], b["id"], c["id"]}
    assert all(e["status"] == "published" for e in query_pub["entities"])
    assert all(r["status"] == "published" for r in query_pub["relations"])
    query_rel = graph.query_graph(
        db, TENANT, scene["id"], relation_type="part_of", only_published=True,
    )
    assert {e["id"] for e in query_rel["entities"]} >= {a["id"], b["id"]}
    assert all(r["relation_type"] == "part_of" for r in query_rel["relations"])
    query_none = graph.query_graph(db, TENANT, scene["id"], relation_type="cites")
    assert query_none["entities"] == [] and query_none["relations"] == []


def test_wp16_extraction_no_fake_and_manual_lock_protection(env):
    db, _tmp = env
    scene = _scene(db, key="s-wp16-extract", name="图谱抽取场景")

    # 默认关闭 → 明确拒绝
    with pytest.raises(O5Error) as disabled:
        graph.enqueue_graph_extract(db, TENANT, scene["id"], "ops-1", {})
    assert disabled.value.code == "KG_EXTRACT_DISABLED" and disabled.value.status == 409
    # 已开启但模型管理没有默认模型 → 明确不可用，不创建任务/实体
    graph.save_graph_config(
        db, {"enabled": True, "provider": "", "model": ""}, actor="ops-1", reason="启用但未配置",
    )
    with pytest.raises(O5Error) as not_configured:
        graph.enqueue_graph_extract(db, TENANT, scene["id"], "ops-1", {})
    assert not_configured.value.code == "KG_EXTRACT_MODEL_UNAVAILABLE"
    assert not_configured.value.status == 409
    assert not_configured.value.details["status"] == "model_unavailable"
    assert int(db.query("SELECT COUNT(*) FROM background_job")[0][0] or 0) == 0
    assert int(db.query("SELECT COUNT(*) FROM kg_entity")[0][0] or 0) == 0

    # 已配置供应商但未注册适配器 → 任务失败记录 not_integrated，不伪造数据
    source_asset = assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
        "asset_type": "document", "title": "图谱抽取来源",
        "knowledge_base_id": _base_id(db, scene["id"]),
    })
    graph.save_graph_config(
        db, {"enabled": True, "provider": "test-graph-provider", "model": "test-model"},
        actor="ops-1", reason="配置测试供应商",
    )
    first = graph.enqueue_graph_extract(db, TENANT, scene["id"], "ops-1", {
        "idempotency_key": "run-1", "instructions": "提取物理知识点",
        "knowledge_base_id": _base_id(db, scene["id"]),
        "source_asset_ids": [source_asset["id"]],
    })
    assert first["job_id"] and first["status"] == "pending"
    # 相同幂等键重复入队返回同一任务
    replay = graph.enqueue_graph_extract(db, TENANT, scene["id"], "ops-1", {
        "idempotency_key": "run-1", "knowledge_base_id": _base_id(db, scene["id"]),
    })
    assert replay["job_id"] == first["job_id"]
    jobs.run_due_for_tenant(TENANT, db=db, limit=10)
    job = jobs.get_job(db, TENANT, first["job_id"])
    assert job is not None
    assert job["status"] in ("pending", "dead_letter")
    assert "graph_extract_not_integrated:test-graph-provider" in str(job.get("last_error") or "")
    assert int(db.query("SELECT COUNT(*) FROM kg_entity")[0][0] or 0) == 0
    assert int(db.query("SELECT COUNT(*) FROM kg_relation")[0][0] or 0) == 0

    # 注册受控测试抽取器 → 生成候选（draft / ai_extracted / 未锁定）+ 证据
    def _fake_extractor(context):
        assert context["provider"] == "test-graph-provider"
        assert context["payload"]["instructions"] == "提取物理知识点"
        return {
            "entities": [
                {
                    "name": "加速度", "entity_type": "knowledge_point",
                    "aliases": ["a"], "properties": {"unit": "m/s2"}, "confidence": 0.9,
                    "evidence": {
                        "source_asset_id": "doc-1",
                        "quote": "加速度描述速度变化快慢",
                        "page_start": 2, "locator": "p3",
                    },
                },
                {
                    "name": "速度", "entity_type": "knowledge_point", "confidence": 0.8,
                },
                {
                    "name": "低置信实体", "entity_type": "concept", "confidence": 0.1,
                },
            ],
            "relations": [
                {
                    "source_name": "加速度", "target_name": "速度",
                    "relation_type": "related_to", "confidence": 0.8,
                    "quote": "加速度描述速度变化快慢",
                    "evidence": {"page_start": 2, "locator": "p3", "source_asset_id": "doc-1"},
                },
                {
                    "source_name": "加速度", "target_name": "不存在实体",
                    "relation_type": "related_to",
                },
            ],
        }

    graph.register_graph_extractor("test-graph-provider", _fake_extractor)
    try:
        # 设置最低置信度 0.5 → 低置信候选跳过
        graph.save_graph_config(
            db, {"min_confidence": 0.5}, actor="ops-1", reason="过滤低置信候选",
        )
        second = graph.enqueue_graph_extract(db, TENANT, scene["id"], "ops-1", {
            "idempotency_key": "run-2", "instructions": "提取物理知识点",
            "knowledge_base_id": _base_id(db, scene["id"]),
            "source_asset_ids": ["doc-1"],
        })
        jobs.run_due_for_tenant(TENANT, db=db, limit=10)
        job2 = jobs.get_job(db, TENANT, second["job_id"])
        assert job2 is not None and job2["status"] == "succeeded", job2
        entities, page = graph.list_entities(
            db, TENANT, scene["id"], source_kind="ai_extracted", limit=50,
        )
        assert page["total"] == 2
        by_name = {e["name"]: e for e in entities}
        assert set(by_name) == {"加速度", "速度"}
        assert by_name["加速度"]["status"] == "draft"
        assert by_name["加速度"]["manual_locked"] is False
        assert by_name["加速度"]["properties"] == {"unit": "m/s2"}
        assert "a" in by_name["加速度"]["aliases"]
        entity_detail = graph.get_entity_detail(db, TENANT, scene["id"], by_name["加速度"]["id"])
        assert len(entity_detail["evidence"]) == 1
        assert entity_detail["evidence"][0]["quote"] == "加速度描述速度变化快慢"
        rels, rel_page = graph.list_relations(
            db, TENANT, scene["id"], source_kind="ai_extracted", limit=50,
        )
        assert rel_page["total"] == 1
        rel = rels[0]
        assert rel["source_entity"]["name"] == "加速度"
        assert rel["target_entity"]["name"] == "速度"
        assert rel["relation_type"] == "related_to"
        rel_detail = graph.get_relation_detail(db, TENANT, scene["id"], rel["id"])
        assert len(rel_detail["evidence"]) == 1
        ev = rel_detail["evidence"][0]
        assert ev["quote"] == "加速度描述速度变化快慢"
        assert ev["source_asset_id"] == "doc-1" and ev["page_start"] == 2
        assert ev["extractor"] == "test-graph-provider"
        assert ev["source_type"] == "ai_extracted"

        # 人工编辑锁定 加速度（并修改属性）
        acc_id = by_name["加速度"]["id"]
        _update_entity(db, TENANT, scene["id"], acc_id, "ops-1", {
            "properties": {"unit": "m/s^2", "manual": True},
            "aliases": ["a", "加速度（人工确认）"],
        })
        locked_detail = graph.get_entity_detail(db, TENANT, scene["id"], acc_id)
        assert locked_detail["manual_locked"] is True

        # 重跑：候选尝试覆盖锁定实体与重复关系 → 不覆盖、不重复
        def _fake_extractor_v2(context):
            return {
                "entities": [
                    {
                        "name": "加速度", "entity_type": "knowledge_point",
                        "aliases": ["不应覆盖别名"], "properties": {"unit": "WRONG"},
                        "confidence": 0.95,
                    },
                    {
                        "name": "速度", "entity_type": "knowledge_point", "confidence": 0.85,
                    },
                ],
                "relations": [
                    {
                        "source_name": "加速度", "target_name": "速度",
                        "relation_type": "related_to", "confidence": 0.9, "quote": "重复关系",
                    },
                ],
            }

        graph.register_graph_extractor("test-graph-provider", _fake_extractor_v2)
        third = graph.enqueue_graph_extract(db, TENANT, scene["id"], "ops-1", {
            "idempotency_key": "run-3", "knowledge_base_id": _base_id(db, scene["id"]),
        })
        jobs.run_due_for_tenant(TENANT, db=db, limit=10)
        job3 = jobs.get_job(db, TENANT, third["job_id"])
        assert job3 is not None and job3["status"] == "succeeded", job3
        after = graph.get_entity_detail(db, TENANT, scene["id"], acc_id)
        assert after["name"] == "加速度"
        assert after["properties"] == {"unit": "m/s^2", "manual": True}
        assert "不应覆盖别名" not in after["aliases"]
        assert after["manual_locked"] is True
        assert graph.list_entities(db, TENANT, scene["id"], limit=50)[1]["total"] == 2
        assert graph.list_relations(db, TENANT, scene["id"], limit=50)[1]["total"] == 1

        # 发布锁定实体后重跑仍不被自动抽取覆盖
        for action, reason in (("submit_review", "提交"), ("approve", "通过"), ("publish", "发布")):
            _entity_action(db, TENANT, scene["id"], acc_id, "ops-1", {
                "action": action, "reason": reason,
            })
        fourth = graph.enqueue_graph_extract(db, TENANT, scene["id"], "ops-1", {
            "idempotency_key": "run-4", "knowledge_base_id": _base_id(db, scene["id"]),
        })
        jobs.run_due_for_tenant(TENANT, db=db, limit=10)
        job4 = jobs.get_job(db, TENANT, fourth["job_id"])
        assert job4 is not None and job4["status"] == "succeeded"
        published_after = graph.get_entity_detail(db, TENANT, scene["id"], acc_id)
        assert published_after["status"] == "published"
        assert published_after["properties"] == {"unit": "m/s^2", "manual": True}

        extract_jobs = graph.list_graph_extract_jobs(db, TENANT, scene["id"], limit=20)
        job_ids = {item["job_id"] for item in extract_jobs}
        assert {first["job_id"], second["job_id"], third["job_id"], fourth["job_id"]} <= job_ids
    finally:
        graph.unregister_graph_extractor("test-graph-provider")


def test_wp16_default_model_graph_extractor_requires_verifiable_evidence(monkeypatch):
    class _SourceDb:
        def query(self, sql, params=()):
            if "SELECT id, asset_type, status FROM knowledge_asset" in sql:
                return [("asset-1", "document", "ready")]
            if "SELECT d.id, d.file_name, d.current_version_id" in sql:
                return [(
                    "doc-1", "physics.md", "version-1", 0, "第一章 浮力", "p1",
                    "浮力方向竖直向上。浮力大小等于排开液体的重力。",
                )]
            raise AssertionError(f"unexpected SQL: {sql}")

    class _FakeModel:
        provider = "unit-provider"
        model = "unit-model"

        async def ainvoke(self, messages, tools=None):
            payload = json.loads(messages[1]["content"])
            source = payload["sources"][0]
            result = {
                "entities": [{
                    "name": "浮力", "entity_type": "knowledge_point",
                    "canonical_key": "浮力", "confidence": 0.96,
                    "evidence": {
                        "source_asset_id": source["source_asset_id"],
                        "source_version_id": source["source_version_id"],
                        "quote": "浮力方向竖直向上",
                        "chapter_path": "第一章 浮力", "locator": "p1",
                    },
                }],
                "relations": [],
            }
            return SimpleNamespace(text=json.dumps(result, ensure_ascii=False))

    from cangqing_product.runtime.kernel.llm import registry as llm_registry
    monkeypatch.setattr(llm_registry, "get_model", lambda db=None, tenant_id="default": _FakeModel())
    config = {
        "provider": "", "model": "", "prompt_template": "",
        "max_entities": 20, "max_relations": 30,
        "entity_types": [{"value": "knowledge_point", "label": "知识点"}],
        "relation_types": [{"value": "prerequisite_of", "label": "前置关系"}],
    }
    result = graph._default_graph_extractor({
        "db": _SourceDb(), "tenant_id": TENANT, "scene_id": "scene-1",
        "config": config, "payload": {"source_asset_ids": ["asset-1"]},
    })
    assert result["_model_provider"] == "unit-provider"
    assert result["_model_name"] == "unit-model"
    assert len(result["entities"]) == 1
    evidence = graph._validated_candidate_evidence(result["entities"][0], result["_source_documents"])
    assert evidence is not None
    assert evidence["source_asset_id"] == "asset-1"
    assert evidence["source_version_id"] == "version-1"
    assert evidence["quote"] == "浮力方向竖直向上"
    # 引文无法在原文中核对时，不允许作为 AI 知识候选入图。
    bad = {"evidence": {**evidence, "quote": "不存在的虚构证据"}}
    assert graph._validated_candidate_evidence(bad, result["_source_documents"]) is None


@pytest.mark.asyncio
async def test_wp16_ops_api_permissions_reason_reauth_audit(env):
    db, _tmp = env
    scene = _scene(db, key="s-wp16-api", name="图谱 API 场景")
    other_scene = _scene(db, key="s-wp16-api-other", name="隔离场景")
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES (?,?,?,?,0,?,?) ON CONFLICT (role_id) DO NOTHING",
        ("role-readonly-graph", "只读", "仅知识只读", json.dumps(["ops.knowledge.read"]), now, now),
    )
    create_ops_account(
        db, username="opsread", password=PASSWORD, display_name="只读运营",
        role_id="role-readonly-graph", must_change_password=False,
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
            assert (await anon.get("/api/ops/knowledge/graph/config")).status_code == 401
            assert (await anon.get(
                f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities",
            )).status_code == 401

        # 配置 GET/PUT
        cfg = await client.get("/api/ops/knowledge/graph/config")
        assert cfg.status_code == 200 and cfg.json()["data"]["enabled"] is False
        cfg_no_reason = await client.put(
            "/api/ops/knowledge/graph/config", json={"enabled": True},
        )
        assert cfg_no_reason.status_code == 400
        cfg_bad = await client.put(
            "/api/ops/knowledge/graph/config",
            json={"max_entities": 0},
            headers={"X-Ops-Reason": quote("配置")},
        )
        assert cfg_bad.status_code == 422
        cfg_ok = await client.put(
            "/api/ops/knowledge/graph/config",
            json={"enabled": True, "provider": "api-provider", "model": "api-model"},
            headers={"X-Ops-Reason": quote("启用图谱抽取配置")},
        )
        assert cfg_ok.status_code == 200, cfg_ok.text
        assert cfg_ok.json()["data"]["enabled"] is True

        # 实体创建/列表/详情/编辑
        created_a = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities",
            json={
                "name": "力", "entity_type": "knowledge_point",
                "aliases": ["力的作用"], "properties": {"subject": "物理"}, "knowledge_base_id": base_id,
                "evidence": [{"quote": "力是物体对物体的作用", "page_start": 1}],
            },
        )
        assert created_a.status_code == 200, created_a.text
        entity_a = created_a.json()["data"]
        created_b = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities",
            json={"name": "加速度", "entity_type": "knowledge_point", "knowledge_base_id": base_id},
        )
        assert created_b.status_code == 200
        entity_b = created_b.json()["data"]
        listed = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities",
            params={"q": "力", "entity_type": "knowledge_point", "knowledge_base_id": base_id},
        )
        assert listed.status_code == 200 and listed.json()["page"]["total"] == 1
        detail = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities/{entity_a['id']}",
            params={"knowledge_base_id": base_id},
        )
        assert detail.status_code == 200 and len(detail.json()["data"]["evidence"]) == 1
        patched = await client.patch(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities/{entity_a['id']}",
            params={"knowledge_base_id": base_id},
            json={"properties": {"subject": "物理", "grade": "高中"}},
        )
        assert patched.status_code == 200 and patched.json()["data"]["manual_locked"] is True

        # 关系创建/列表/详情/编辑
        rel_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/relations",
            json={
                "source_entity_id": entity_b["id"],
                "target_entity_id": entity_a["id"],
                "relation_type": "related_to",
                "knowledge_base_id": base_id,
                "confidence": 0.8,
                "evidence": [{"quote": "加速度与力相关", "page_start": 2}],
            },
        )
        assert rel_resp.status_code == 200, rel_resp.text
        relation = rel_resp.json()["data"]
        rel_list = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/relations",
            params={"entity_id": entity_b["id"], "knowledge_base_id": base_id},
        )
        assert rel_list.status_code == 200 and rel_list.json()["page"]["total"] == 1
        rel_get = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/relations/{relation['id']}",
            params={"knowledge_base_id": base_id},
        )
        assert rel_get.status_code == 200 and rel_get.json()["data"]["source_entity"]["id"] == entity_b["id"]
        rel_patch = await client.patch(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/relations/{relation['id']}",
            params={"knowledge_base_id": base_id},
            json={"confidence": 0.7},
        )
        assert rel_patch.status_code == 200 and rel_patch.json()["data"]["manual_locked"] is True

        # 追加证据
        ev_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/evidence",
            json={"entity_id": entity_a["id"], "quote": "API 证据", "page_start": 3, "knowledge_base_id": base_id},
        )
        assert ev_resp.status_code == 200, ev_resp.text
        assert ev_resp.json()["data"]["entity_id"] == entity_a["id"]

        # 实体审核发布：原因 + 一次性 reauth + 归档
        action_no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities/{entity_a['id']}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "submit_review"},
        )
        assert action_no_reason.status_code == 400
        for action, label in (("submit_review", "提交实体审核"), ("approve", "实体审核通过")):
            resp = await client.post(
                f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities/{entity_a['id']}/actions",
                params={"knowledge_base_id": base_id},
                json={"action": action},
                headers={"X-Ops-Reason": quote(label)},
            )
            assert resp.status_code == 200, resp.text
        pub_no_reauth = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities/{entity_a['id']}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布实体")},
        )
        assert pub_no_reauth.status_code == 403
        assert pub_no_reauth.json()["error"]["code"] == "KNOWLEDGE_REAUTH_REQUIRED"
        pub = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities/{entity_a['id']}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布实体"), "X-Ops-Reauth": await _reauth(client)},
        )
        assert pub.status_code == 200 and pub.json()["data"]["status"] == "published"

        # 关系审核发布
        for action, label in (("submit_review", "提交关系审核"), ("approve", "关系审核通过")):
            resp = await client.post(
                f"/api/ops/knowledge/scenes/{scene['id']}/graph/relations/{relation['id']}/actions",
                params={"knowledge_base_id": base_id},
                json={"action": action},
                headers={"X-Ops-Reason": quote(label)},
            )
            assert resp.status_code == 200, resp.text
        rel_pub_no = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/relations/{relation['id']}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布关系")},
        )
        assert rel_pub_no.status_code == 403
        rel_pub = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/relations/{relation['id']}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布关系"), "X-Ops-Reauth": await _reauth(client)},
        )
        assert rel_pub.status_code == 200 and rel_pub.json()["data"]["status"] == "published"

        # 合并/拆分：需要原因 + reauth
        created_c = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities",
            json={"name": "力（别名实体）", "entity_type": "concept", "aliases": ["力别名"], "knowledge_base_id": base_id},
        )
        entity_c = created_c.json()["data"]
        merge_no_reauth = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/merge",
            json={"target_entity_id": entity_a["id"], "source_entity_ids": [entity_c["id"]], "knowledge_base_id": base_id},
            headers={"X-Ops-Reason": quote("合并实体")},
        )
        assert merge_no_reauth.status_code == 403
        assert merge_no_reauth.json()["error"]["code"] == "KNOWLEDGE_REAUTH_REQUIRED"
        merge_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/merge",
            json={"target_entity_id": entity_a["id"], "source_entity_ids": [entity_c["id"]]},
            headers={"X-Ops-Reason": quote("合并实体"), "X-Ops-Reauth": await _reauth(client)},
        )
        assert merge_resp.status_code == 200, merge_resp.text
        assert merge_resp.json()["data"]["merge_summary"]["source_entity_ids"] == [entity_c["id"]]
        split_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/split",
            json={"entity_id": entity_a["id"], "name": "力的分解", "entity_type": "concept", "knowledge_base_id": base_id},
            headers={"X-Ops-Reason": quote("拆分实体"), "X-Ops-Reauth": await _reauth(client)},
        )
        assert split_resp.status_code == 200, split_resp.text
        assert split_resp.json()["data"]["entity"]["name"] == "力的分解"

        # 邻域/图谱查询
        hood = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/neighborhood/{entity_a['id']}",
            params={"depth": 1, "only_published": "1", "knowledge_base_id": base_id},
        )
        assert hood.status_code == 200
        assert hood.json()["data"]["entity_id"] == entity_a["id"]
        q_resp = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/query",
            params={"q": "力", "only_published": "1"},
        )
        assert q_resp.status_code == 200 and q_resp.json()["data"]["total_entities"] >= 1

        # 抽取任务（未注册适配器仅入队，不伪造；任务列表可查）
        extract = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/extract",
            json={"idempotency_key": "api-run-1", "instructions": "API 测试", "knowledge_base_id": base_id},
        )
        assert extract.status_code == 200, extract.text
        assert extract.json()["data"]["job_id"]
        extracts = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/extracts",
            params={"knowledge_base_id": base_id},
        )
        assert extracts.status_code == 200
        assert any(item["job_id"] == extract.json()["data"]["job_id"] for item in extracts.json()["data"])

        # 场景隔离
        cross = await client.get(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/graph/entities/{entity_a['id']}",
        )
        assert cross.status_code == 404
        cross_rel = await client.get(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/graph/relations/{relation['id']}",
        )
        assert cross_rel.status_code == 404
        other_list = await client.get(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/graph/entities",
        )
        assert other_list.status_code == 200 and other_list.json()["page"]["total"] == 0

        # 审计动作与目标类型
        audit_actions = {
            str(r[0]) for r in db.query(
                "SELECT DISTINCT action FROM ops_audit_log WHERE action LIKE 'knowledge.graph.%'",
            )
        }
        for expected in (
            "knowledge.graph.config.update", "knowledge.graph.entity.create",
            "knowledge.graph.entity.update", "knowledge.graph.relation.create",
            "knowledge.graph.relation.update", "knowledge.graph.evidence.add",
            "knowledge.graph.entity.submit_review", "knowledge.graph.entity.approve",
            "knowledge.graph.entity.publish", "knowledge.graph.relation.submit_review",
            "knowledge.graph.relation.approve", "knowledge.graph.relation.publish",
            "knowledge.graph.entity.merge", "knowledge.graph.entity.split",
            "knowledge.graph.extract",
        ):
            assert expected in audit_actions, expected
        target_types = {
            str(r[0]) for r in db.query(
                "SELECT DISTINCT target_type FROM ops_audit_log WHERE action LIKE 'knowledge.graph.%'",
            )
        }
        assert {"kg_entity", "kg_relation", "kg_evidence", "knowledge_graph_config",
                "knowledge_scene"} <= target_types

    # 只读账号：可读不可写
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as readonly:
        login = await readonly.post("/api/ops/auth/login", json={"username": "opsread", "password": PASSWORD})
        assert login.status_code == 200
        assert (await readonly.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities",
        )).status_code == 200
        assert (await readonly.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/relations",
        )).status_code == 200
        assert (await readonly.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/query",
            params={"knowledge_base_id": base_id},
        )).status_code == 200
        denied_create = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/entities",
            json={"name": "x", "entity_type": "concept"},
        )
        assert denied_create.status_code == 403
        assert denied_create.json()["error"]["code"] == "KNOWLEDGE_PERMISSION_DENIED"
        denied_cfg = await readonly.put(
            "/api/ops/knowledge/graph/config", json={"enabled": False},
            headers={"X-Ops-Reason": quote("尝试改配置")},
        )
        assert denied_cfg.status_code == 403
        denied_merge = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/merge",
            json={"target_entity_id": entity_a["id"], "source_entity_ids": [entity_b["id"]]},
            headers={"X-Ops-Reason": quote("尝试合并")},
        )
        assert denied_merge.status_code == 403
        denied_extract = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/graph/extract", json={},
        )
        assert denied_extract.status_code == 403
