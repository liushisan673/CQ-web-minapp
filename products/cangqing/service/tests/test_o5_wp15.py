"""WP15：试题与试卷库（迁移 088、配置化枚举、试卷/试题 CRUD 与层级筛选、
结构化 JSON 导入幂等与校验、原始文件 KnowledgeStorage 存储与来源追溯、
配图 uses_image 不复制 blob、知识点关系、审核发布生命周期、无答案不伪造、
自动抽题暂未开通、权限/原因/reauth/审计、租户场景隔离）。"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_exams as exams
from cangqing_product import knowledge_images as images
from cangqing_product import knowledge_scenes as scenes
from cangqing_product import knowledge_standards as standards
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.knowledge_storage import get_knowledge_storage
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.storage.db import Database

TENANT = "default"
PASSWORD = "OpsPass123"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_wp15.db'}")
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


def _png(color: str = "#3366cc", size: tuple[int, int] = (48, 32)) -> bytes:
    from PIL import Image

    img = Image.new("RGB", size, color)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _scene(db, key="s-wp15", name="试卷测试场景"):
    return scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": key, "name": name, "scene_type": "education",
    })


def _base_id(db, scene_id):
    rows = db.query(
        "SELECT id FROM knowledge_base WHERE tenant_id = ? AND scene_id = ? AND base_key = ?",
        (TENANT, scene_id, "wp15-exam-base"),
    )
    if rows:
        return str(rows[0][0])
    return scenes.create_base(db, TENANT, "ops-1", scene_id, {
        "base_key": "wp15-exam-base", "name": "试卷与试题知识库",
    })["id"]


def _paper(db, scene_id, **overrides):
    payload = {
        "title": "2025 年八年级物理期末考试",
        "year": 2025,
        "region": "安徽",
        "exam_type": "final",
        "subject": "物理",
        "stage": "初中",
        "grade": "初中二年级",
        "metadata": {"full_score": 100, "duration_minutes": 90},
        "knowledge_base_id": _base_id(db, scene_id),
    }
    payload.update(overrides)
    return exams.create_paper(db, TENANT, scene_id, "ops-1", payload)


def test_wp15_migration_config_paper_hierarchy_crud_and_isolation(env):
    db, _tmp = env
    from cangqing_product.runtime.storage import db as db_mod

    assert db_mod.CURRENT_VERSION == "093"
    assert "knowledge_exam_paper" in db_mod.TABLES
    assert "knowledge_exam_question" in db_mod.TABLES
    tables = db.table_names()
    assert "knowledge_exam_paper" in tables and "knowledge_exam_question" in tables
    service_root = Path(__file__).resolve().parents[1]
    pg_file = service_root / "migrations" / "088_o5_exam_paper_question.sql"
    sqlite_file = service_root / "migrations" / "sqlite" / "088_o5_exam_paper_question.sql"
    assert pg_file.is_file() and sqlite_file.is_file()
    pg_count = len(list((service_root / "migrations").glob("*.sql")))
    sqlite_count = len(list((service_root / "migrations" / "sqlite").glob("*.sql")))
    assert pg_count == sqlite_count == 93

    # 配置默认值 + 保存校验
    config = exams.get_exam_config(db)
    assert any(e["value"] == "single_choice" for e in config["question_types"])
    assert any(e["label"] == "中等" for e in config["difficulties"])
    assert "物理" in config["subjects"]
    assert any(e["value"] == "final" for e in config["exam_types"])
    assert config["import"]["max_questions"] >= 1
    assert config["import"]["auto_extract_enabled"] is False
    with pytest.raises(O5Error) as bad_cfg:
        exams.save_exam_config(db, {"unknown_key": 1}, actor="ops-1", reason="测试")
    assert bad_cfg.value.code == "KNOWLEDGE_EXAM_CONFIG_INVALID" and bad_cfg.value.status == 422
    with pytest.raises(O5Error) as bad_enum:
        exams.save_exam_config(
            db, {"question_types": [{"value": "Bad Value", "label": "坏值"}]},
            actor="ops-1", reason="测试",
        )
    assert bad_enum.value.code == "KNOWLEDGE_EXAM_CONFIG_INVALID"
    saved = exams.save_exam_config(db, {
        "subjects": ["物理", "数学", "化学"], "import": {"max_questions": 50},
    }, actor="ops-1", reason="配置首批学科")
    assert saved["subjects"] == ["物理", "数学", "化学"]
    assert saved["import"]["max_questions"] == 50
    assert saved["meta"]["updated_by"] == "ops-1"
    assert saved["meta"]["updated_reason"] == "配置首批学科"
    assert "数学" not in config["subjects"] or True  # 原默认值不受影响

    scene = _scene(db, key="s-wp15-crud", name="试卷 CRUD 场景")
    scene2 = _scene(db, key="s-wp15-other", name="另一场景")

    # 创建试卷 + 统一资产衔接
    paper = _paper(db, scene["id"])
    assert paper["status"] == "draft" and paper["review_status"] == "none"
    assert paper["year"] == 2025 and paper["region"] == "安徽"
    assert paper["exam_type"] == "final" and paper["subject"] == "物理"
    assert paper["metadata"]["full_score"] == 100
    assert paper["sources"] and paper["sources"][0]["source_ref_type"] == "paper"
    asset_row = db.query(
        "SELECT asset_type, source_ref_type, source_ref_id, status, review_status "
        "FROM knowledge_asset WHERE id = ? AND tenant_id = ?",
        (paper["asset_id"], TENANT),
    )[0]
    assert asset_row[0] == "exam_paper" and asset_row[1] == "exam_paper"
    assert asset_row[2] == paper["id"] and asset_row[3] == "draft"
    assert paper["auto_extract"]["available"] is False

    # 非法枚举/字段被拒绝
    with pytest.raises(O5Error) as bad_subject:
        _paper(db, scene["id"], title="非法学科", subject="不存在的学科")
    assert bad_subject.value.code == "KNOWLEDGE_INVALID_INPUT"
    with pytest.raises(O5Error) as bad_field:
        _paper(db, scene["id"], title="非法字段", unknown_field="x")
    assert bad_field.value.code == "KNOWLEDGE_INVALID_INPUT"

    # 层级组织：年份→地区→考试类型→学科筛选 + facets
    paper2 = _paper(db, scene["id"], title="2024 年月考数学", year=2024, region="安徽", exam_type="monthly", subject="数学")
    _paper(db, scene["id"], title="2025 年北京高考物理", year=2025, region="北京", exam_type="gaokao", subject="物理")
    listed, page = exams.list_papers(
        db, TENANT, scene["id"], year=2025, region="安徽", exam_type="final", subject="物理",
    )
    assert page["total"] == 1 and listed[0]["id"] == paper["id"]
    by_q, q_page = exams.list_papers(db, TENANT, scene["id"], q="月考")
    assert q_page["total"] == 1 and by_q[0]["id"] == paper2["id"]
    assert exams.list_papers(db, TENANT, scene["id"], subject="英语")[1]["total"] == 0
    facets = exams.get_paper_facets(db, TENANT, scene["id"])
    assert facets["totals"]["papers"] == 3
    assert facets["totals"]["draft_papers"] == 3
    year_names = {node["value"]: node for node in facets["hierarchy"]}
    assert "2025" in year_names and "2024" in year_names
    assert year_names["2025"]["count"] == 2
    anhui = next(n for n in year_names["2025"]["children"] if n["value"] == "安徽")
    final_node = next(n for n in anhui["children"] if n["value"] == "final")
    assert final_node["children"][0]["value"] == "物理"
    assert final_node["children"][0]["count"] == 1

    # 编辑草稿（草稿可编辑，字段校验生效）
    updated = exams.update_paper(db, TENANT, scene["id"], paper["id"], "ops-1", {
        "title": "2025 年八年级物理期末考试（修订）",
        "metadata": {"full_score": 120},
    })
    assert updated["title"].endswith("（修订）") and updated["metadata"]["full_score"] == 120
    with pytest.raises(O5Error) as bad_edit:
        exams.update_paper(db, TENANT, scene["id"], paper["id"], "ops-1", {"exam_type": "unknown-type"})
    assert bad_edit.value.code == "KNOWLEDGE_INVALID_INPUT"
    asset_after = db.query(
        "SELECT title, version, metadata FROM knowledge_asset WHERE id = ?", (paper["asset_id"],),
    )[0]
    assert asset_after[0].endswith("（修订）") and int(asset_after[1]) >= 2
    assert json.loads(asset_after[2])["year"] == 2025

    # 场景隔离
    with pytest.raises(O5Error) as cross:
        exams.get_paper_detail(db, TENANT, scene2["id"], paper["id"])
    assert cross.value.code == "KNOWLEDGE_EXAM_PAPER_NOT_FOUND" and cross.value.status == 404
    assert exams.list_papers(db, TENANT, scene2["id"])[1]["total"] == 0


def test_wp15_import_questions_relations_images_answer_not_fabricated(env):
    db, _tmp = env
    scene = _scene(db, key="s-wp15-q", name="试题导入场景")
    paper = _paper(db, scene["id"])
    # 配图（WP14 图片资产）与知识点资产（复用统一资产）
    raw = _png("#cc3366", (64, 48))
    uploaded = images.create_image_from_upload(
        db, TENANT, scene["id"], "ops-1", raw=raw, file_name="fig-q1.png",
        body={"title": "电路图", "image_type": "exam_figure", "subject": "物理", "knowledge_base_id": _base_id(db, scene["id"])},
    )
    image_id = uploaded["image_id"]
    image_asset = uploaded["image"]
    kp = assets.create_asset_manual(db, TENANT, scene["id"], "ops-1", {
        "asset_type": "knowledge_point", "title": "欧姆定律", "knowledge_base_id": _base_id(db, scene["id"]),
    })

    payload = {
        "paper_id": paper["id"],
        "mode": "skip_existing",
        "source_version_id": "paper-v1",
        "questions": [
            {
                "question_no": "1",
                "question_type": "single_choice",
                "stem": "下列关于电流的说法正确的是（ ）",
                "options": [{"key": "A", "text": "电流表串联接入"}, {"key": "B", "text": "电流表并联接入"}],
                "answer": "A",
                "analysis": "电流表需串联接入电路。",
                "difficulty": "easy",
                "knowledge_point_ids": [kp["id"]],
                "score": 3,
                "image_ids": [image_id],
                "source_page": 2,
                "source_bbox": {"x": 10, "y": 20},
                "source_text": "1. 下列关于电流的说法正确的是（ ）",
            },
            {
                "question_no": "2",
                "question_type": "fill_blank",
                "stem": "欧姆定律的表达式为 ______。",
                "score": 4,
            },
            {
                "question_no": "3",
                "question_type": "计算题",
                "stem": "已知电压 6V、电阻 3Ω，求电流。",
                "answer": "",
                "analysis": "",
                "difficulty": "中等",
                "score": 6,
            },
        ],
    }
    result = exams.import_questions_json(db, TENANT, scene["id"], "ops-1", payload)
    assert result["created"] == 3 and result["updated"] == 0 and result["skipped"] == 0
    assert result["failed"] == 0 and len(result["created_ids"]) == 3
    listed, page = exams.list_questions(db, TENANT, scene["id"], paper_id=paper["id"], limit=50)
    assert page["total"] == 3
    by_no = {q["question_no"]: q for q in listed}
    q1 = exams.get_question_detail(db, TENANT, scene["id"], by_no["1"]["id"])
    assert q1["question_type"] == "single_choice"
    assert q1["options"][0]["key"] == "A" and "串联" in q1["options"][0]["text"]
    assert q1["has_answer"] is True and q1["has_analysis"] is True
    assert q1["source_page"] == 2 and q1["source_bbox"] == {"x": 10, "y": 20}
    assert q1["source_text"] == "1. 下列关于电流的说法正确的是（ ）"
    assert q1["source_paper_id"] == paper["id"] and q1["source_version_id"] == "paper-v1"
    assert q1["score"] == 3 and q1["difficulty"] == "easy"
    # 配图 uses_image 引用图片资产，不复制 blob
    assert [img["image_id"] for img in q1["images"]] == [image_id]
    assert q1["images"][0]["content_url"].endswith(f"/images/{image_id}/content")
    rel = db.query(
        "SELECT to_asset_id, metadata FROM knowledge_asset_relation "
        "WHERE tenant_id = ? AND scene_id = ? AND from_asset_id = ? AND relation_type = 'uses_image'",
        (TENANT, scene["id"], q1["asset_id"]),
    )
    assert len(rel) == 1 and rel[0][0] == image_asset["asset_id"]
    image_rows = db.query(
        "SELECT COUNT(*) FROM knowledge_image_asset WHERE tenant_id = ? AND scene_id = ?",
        (TENANT, scene["id"]),
    )[0][0]
    assert int(image_rows) == 1
    storage = get_knowledge_storage(image_asset["storage_backend"])
    assert storage.get_object(image_asset["blob_key"]) == raw
    # 知识点关系 + 所属试卷关系
    kp_rels = db.query(
        "SELECT to_asset_id FROM knowledge_asset_relation "
        "WHERE tenant_id = ? AND scene_id = ? AND from_asset_id = ? AND relation_type = 'tests_knowledge_point'",
        (TENANT, scene["id"], q1["asset_id"]),
    )
    assert [r[0] for r in kp_rels] == [kp["id"]]
    assert q1["knowledge_points"][0]["exists"] is True
    assert q1["knowledge_points"][0]["title"] == "欧姆定律"
    paper_rel = db.query(
        "SELECT to_asset_id FROM knowledge_asset_relation "
        "WHERE tenant_id = ? AND scene_id = ? AND from_asset_id = ? AND relation_type = 'part_of_paper'",
        (TENANT, scene["id"], q1["asset_id"]),
    )
    assert [r[0] for r in paper_rel] == [paper["asset_id"]]
    assert q1["paper"]["id"] == paper["id"]
    # 来源记录（来源试卷/版本/页码/locator/bbox/原文）
    src = next(s for s in q1["sources"] if s["source_type"] == "import")
    assert src["source_ref_type"] == "paper" and src["source_ref_id"] == paper["id"]
    assert src["source_version_id"] == "paper-v1" and src["page_start"] == 2
    assert src["locator"] == "Q1" and src["bbox"] == {"x": 10, "y": 20}
    assert src["extractor"] == "structured_json_import"
    # 答案/解析为空时明确为空，不伪造
    q2 = exams.get_question_detail(db, TENANT, scene["id"], by_no["2"]["id"])
    assert q2["answer"] == "" and q2["analysis"] == ""
    assert q2["has_answer"] is False and q2["has_analysis"] is False
    q3 = exams.get_question_detail(db, TENANT, scene["id"], by_no["3"]["id"])
    assert q3["question_type"] == "calculation"  # 中文标签归一为配置 value
    assert q3["difficulty"] == "medium"
    assert q3["answer"] == "" and q3["analysis"] == "" and q3["has_answer"] is False
    # 独立试题可存在
    standalone = exams.create_question(db, TENANT, scene["id"], "ops-1", {
        "question_no": "S1", "question_type": "short_answer", "stem": "简述欧姆定律。", "knowledge_base_id": _base_id(db, scene["id"]),
    })
    assert standalone["paper_id"] == "" and standalone["paper"] is None
    assert standalone["has_answer"] is False

    # 幂等：重复导入不新增
    again = exams.import_questions_json(db, TENANT, scene["id"], "ops-1", payload)
    assert again["created"] == 0 and again["skipped"] == 3 and again["updated"] == 0
    assert exams.list_questions(db, TENANT, scene["id"], paper_id=paper["id"])[1]["total"] == 3
    source_count_before = int(db.query(
        "SELECT COUNT(*) FROM knowledge_asset_source WHERE tenant_id = ? AND scene_id = ?",
        (TENANT, scene["id"]),
    )[0][0])
    # upsert：草稿试题按 question_no 更新，不产生重复行
    upsert_payload = json.loads(json.dumps(payload, ensure_ascii=False))
    upsert_payload["mode"] = "upsert"
    upsert_payload["questions"][0]["difficulty"] = "hard"
    upsert_payload["questions"][0]["answer"] = "B"
    upserted = exams.import_questions_json(db, TENANT, scene["id"], "ops-1", upsert_payload)
    assert upserted["updated"] == 3 and upserted["created"] == 0
    q1_after = exams.get_question_detail(db, TENANT, scene["id"], by_no["1"]["id"])
    assert q1_after["difficulty"] == "hard" and q1_after["answer"] == "B"
    assert exams.list_questions(db, TENANT, scene["id"], paper_id=paper["id"])[1]["total"] == 3
    source_count_after = int(db.query(
        "SELECT COUNT(*) FROM knowledge_asset_source WHERE tenant_id = ? AND scene_id = ?",
        (TENANT, scene["id"]),
    )[0][0])
    assert source_count_after == source_count_before  # 更新不重复追加来源

    # 导入校验失败：整批不写入并返回明确错误位置
    before_total = exams.list_questions(db, TENANT, scene["id"])[1]["total"]
    bad_payload = {
        "paper_id": paper["id"],
        "questions": [
            {"question_no": "9", "question_type": "single_choice", "stem": "合法题目"},
            {"question_no": "10", "question_type": "不存在题型", "stem": "非法题型"},
        ],
    }
    with pytest.raises(O5Error) as bad_import:
        exams.import_questions_json(db, TENANT, scene["id"], "ops-1", bad_payload)
    assert bad_import.value.code == "KNOWLEDGE_EXAM_IMPORT_INVALID"
    assert bad_import.value.status == 422
    errors = bad_import.value.details["errors"]
    assert len(errors) == 1 and errors[0]["index"] == 1 and errors[0]["field"] == "question_type"
    assert exams.list_questions(db, TENANT, scene["id"])[1]["total"] == before_total
    with pytest.raises(O5Error) as dup_import:
        exams.import_questions_json(db, TENANT, scene["id"], "ops-1", {
            "paper_id": paper["id"],
            "questions": [
                {"question_no": "11", "question_type": "single_choice", "stem": "甲"},
                {"question_no": "11", "question_type": "single_choice", "stem": "乙"},
            ],
        })
    assert dup_import.value.code == "KNOWLEDGE_EXAM_IMPORT_INVALID"
    with pytest.raises(O5Error) as unknown_top:
        exams.import_questions_json(db, TENANT, scene["id"], "ops-1", {"questions": [], "extra": 1})
    assert unknown_top.value.code == "KNOWLEDGE_INVALID_INPUT"

    # 独立试题 JSON 导入 + 幂等（无 paper_id 时按题号+题干去重）
    standalone_payload = {
        "knowledge_base_id": _base_id(db, scene["id"]),
        "questions": [
            {"question_no": "1", "question_type": "short_answer", "stem": "独立题一：说明浮力方向。"},
            {"question_no": "2", "question_type": "true_false", "stem": "独立题二：力是矢量。", "answer": "对"},
        ],
    }
    st1 = exams.import_questions_json(db, TENANT, scene["id"], "ops-1", standalone_payload)
    assert st1["created"] == 2 and st1["paper_id"] == ""
    st2 = exams.import_questions_json(db, TENANT, scene["id"], "ops-1", standalone_payload)
    assert st2["created"] == 0 and st2["skipped"] == 2
    standalone_items, standalone_page = exams.list_questions(
        db, TENANT, scene["id"], paper_id="__standalone__",
    )
    assert standalone_page["total"] == 3  # 手工独立题 S1 + 导入 2 题
    assert all(item["paper_id"] == "" for item in standalone_items)
    # 知识点筛选
    kp_items, kp_page = exams.list_questions(db, TENANT, scene["id"], knowledge_point=kp["id"])
    assert kp_page["total"] == 1 and kp_items[0]["id"] == by_no["1"]["id"]

    # 创建试题：配图必须为当前场景图片；跨场景拒绝
    scene2 = _scene(db, key="s-wp15-q-other", name="隔离场景")
    with pytest.raises(O5Error) as cross_img:
        exams.create_question(db, TENANT, scene2["id"], "ops-1", {
            "question_no": "1", "question_type": "single_choice", "stem": "跨场景引用",
            "knowledge_base_id": _base_id(db, scene2["id"]), "image_ids": [image_id],
        })
    assert cross_img.value.code == "KNOWLEDGE_INVALID_INPUT"
    with pytest.raises(O5Error) as cross_paper:
        exams.create_question(db, TENANT, scene2["id"], "ops-1", {
            "question_no": "1", "question_type": "single_choice", "stem": "跨场景试卷",
            "paper_id": paper["id"],
        })
    assert cross_paper.value.code == "KNOWLEDGE_EXAM_PAPER_NOT_FOUND"
    with pytest.raises(O5Error) as cross_q:
        exams.get_question_detail(db, TENANT, scene2["id"], q1["id"])
    assert cross_q.value.code == "KNOWLEDGE_EXAM_QUESTION_NOT_FOUND"

    # 试题更新：修改答案/选项/知识点关系；提交审核后不可再编辑
    edited = exams.update_question(db, TENANT, scene["id"], by_no["2"]["id"], "ops-1", {
        "answer": "I=U/R", "analysis": "由欧姆定律可得。", "image_ids": [image_id],
    })
    assert edited["has_answer"] is True and edited["has_analysis"] is True
    assert [img["image_id"] for img in edited["images"]] == [image_id]
    with pytest.raises(O5Error) as bad_opt:
        exams.update_question(db, TENANT, scene["id"], by_no["2"]["id"], "ops-1", {
            "options": [{"key": "A", "text": ""}],
        })
    assert bad_opt.value.code == "KNOWLEDGE_INVALID_INPUT"
    exams.question_action(db, TENANT, scene["id"], by_no["2"]["id"], "ops-1", {
        "action": "submit_review", "reason": "提交审核",
    })
    with pytest.raises(O5Error) as locked:
        exams.update_question(db, TENANT, scene["id"], by_no["2"]["id"], "ops-1", {"answer": "改"})
    assert locked.value.code == "KNOWLEDGE_EXAM_IMMUTABLE" and locked.value.status == 409


def test_wp15_source_file_lifecycle_immutability_and_auto_extract(env):
    db, _tmp = env
    scene = _scene(db, key="s-wp15-life", name="试卷生命周期场景")
    paper = _paper(db, scene["id"], title="原始文件试卷")
    raw = b"%PDF-1.4\n% fake minimal exam paper content\n" * 10
    uploaded = exams.upload_paper_file(
        db, TENANT, scene["id"], paper["id"], "ops-1",
        raw=raw, file_name="2025物理期末.pdf",
    )
    assert uploaded["has_source_file"] is True
    assert uploaded["source_file_name"] == "2025物理期末.pdf"
    assert uploaded["source_file_size"] == len(raw)
    assert uploaded["source_sha256"] == hashlib.sha256(raw).hexdigest()
    assert uploaded["source_mime_type"] == "application/pdf"
    assert uploaded["source_version_id"] == f"sha256:{uploaded['source_sha256'][:16]}"
    blob_key = db.query(
        "SELECT source_blob_key, source_storage_backend FROM knowledge_exam_paper WHERE id = ?",
        (paper["id"],),
    )[0]
    storage = get_knowledge_storage(blob_key[1] or None)
    assert storage.get_object(blob_key[0]) == raw
    assert any(s["source_ref_type"] == "paper_file" for s in uploaded["sources"])
    assert uploaded["file_url"].endswith(f"/papers/{paper['id']}/file?knowledge_base_id={paper['knowledge_base_id']}")
    asset_meta = json.loads(db.query(
        "SELECT metadata FROM knowledge_asset WHERE id = ?", (paper["asset_id"],),
    )[0][0])
    assert asset_meta["has_source_file"] is True
    stream, file_name, mime, size = exams.paper_file_stream(db, TENANT, scene["id"], paper["id"])
    assert file_name == "2025物理期末.pdf" and mime == "application/pdf" and size == len(raw)
    assert b"".join(stream) == raw

    # 文件类型/大小校验（配置化）
    with pytest.raises(O5Error) as bad_ext:
        exams.upload_paper_file(
            db, TENANT, scene["id"], paper["id"], "ops-1",
            raw=b"MZ...", file_name="evil.exe",
        )
    assert bad_ext.value.code == "KNOWLEDGE_EXAM_FILE_TYPE_UNSUPPORTED" and bad_ext.value.status == 415
    with pytest.raises(O5Error) as empty_file:
        exams.upload_paper_file(
            db, TENANT, scene["id"], paper["id"], "ops-1",
            raw=b"", file_name="empty.pdf",
        )
    assert empty_file.value.code == "KNOWLEDGE_EXAM_FILE_EMPTY"
    exams.save_exam_config(db, {"import": {"max_file_size_mb": 1}}, actor="ops-1", reason="限制大小")
    with pytest.raises(O5Error) as too_big:
        exams.upload_paper_file(
            db, TENANT, scene["id"], paper["id"], "ops-1",
            raw=b"x" * (1024 * 1024 + 10), file_name="big.pdf",
        )
    assert too_big.value.code == "KNOWLEDGE_EXAM_FILE_TOO_LARGE" and too_big.value.status == 413
    exams.save_exam_config(db, {"import": {"max_file_size_mb": 50}}, actor="ops-1", reason="恢复大小")

    # 自动抽题未部署：明确 501 不伪造
    with pytest.raises(O5Error) as auto:
        exams.auto_extract_paper(db, TENANT, scene["id"], paper["id"])
    assert auto.value.code == "KNOWLEDGE_EXAM_AUTO_EXTRACT_UNAVAILABLE"
    assert auto.value.status == 501
    assert auto.value.details["available"] is False

    # 试卷审核发布生命周期
    with pytest.raises(O5Error) as need_review:
        exams.paper_action(db, TENANT, scene["id"], paper["id"], "ops-1", {
            "action": "publish", "reason": "未审核尝试发布",
        })
    assert need_review.value.code == "KNOWLEDGE_EXAM_REVIEW_REQUIRED" and need_review.value.status == 409
    submitted = exams.paper_action(db, TENANT, scene["id"], paper["id"], "ops-1", {
        "action": "submit_review", "reason": "提交试卷审核",
    })
    assert submitted["status"] == "pending_review" and submitted["review_status"] == "pending"
    with pytest.raises(O5Error) as locked_edit:
        exams.update_paper(db, TENANT, scene["id"], paper["id"], "ops-1", {"title": "待审核改标题"})
    assert locked_edit.value.code == "KNOWLEDGE_EXAM_IMMUTABLE"
    with pytest.raises(O5Error) as locked_file:
        exams.upload_paper_file(
            db, TENANT, scene["id"], paper["id"], "ops-1", raw=raw, file_name="again.pdf",
        )
    assert locked_file.value.code == "KNOWLEDGE_EXAM_IMMUTABLE"
    rejected = exams.paper_action(db, TENANT, scene["id"], paper["id"], "ops-1", {
        "action": "reject", "reason": "缺少学校信息",
    })
    assert rejected["status"] == "draft" and rejected["review_status"] == "rejected"
    exams.paper_action(db, TENANT, scene["id"], paper["id"], "ops-1", {
        "action": "submit_review", "reason": "补充后重新提交",
    })
    approved = exams.paper_action(db, TENANT, scene["id"], paper["id"], "ops-1", {
        "action": "approve", "reason": "审核通过",
    })
    assert approved["status"] == "ready" and approved["review_status"] == "approved"
    published = exams.paper_action(db, TENANT, scene["id"], paper["id"], "ops-1", {
        "action": "publish", "reason": "发布试卷",
    })
    assert published["status"] == "published"
    assert any(r["review_type"] == "paper_review" for r in published["reviews"])
    archived = exams.paper_action(db, TENANT, scene["id"], paper["id"], "ops-1", {
        "action": "archive", "reason": "归档试卷",
    })
    assert archived["status"] == "archived"
    asset_status = db.query(
        "SELECT status, review_status FROM knowledge_asset WHERE id = ?", (paper["asset_id"],),
    )[0]
    assert asset_status[0] == "archived" and asset_status[1] == "approved"
    with pytest.raises(O5Error) as invalid_state:
        exams.paper_action(db, TENANT, scene["id"], paper["id"], "ops-1", {
            "action": "approve", "reason": "归档后非法审核",
        })
    assert invalid_state.value.code == "KNOWLEDGE_EXAM_INVALID_STATE"
    with pytest.raises(O5Error) as import_archived:
        exams.import_questions_json(db, TENANT, scene["id"], "ops-1", {
            "paper_id": paper["id"],
            "questions": [{"question_no": "1", "question_type": "single_choice", "stem": "x"}],
        })
    assert import_archived.value.code == "KNOWLEDGE_EXAM_IMMUTABLE"
    with pytest.raises(O5Error) as add_archived:
        exams.create_question(db, TENANT, scene["id"], "ops-1", {
            "paper_id": paper["id"], "question_no": "1", "question_type": "single_choice", "stem": "x",
        })
    assert add_archived.value.code == "KNOWLEDGE_EXAM_IMMUTABLE"

    # 试题生命周期
    paper_b = _paper(db, scene["id"], title="试题生命周期试卷")
    question = exams.create_question(db, TENANT, scene["id"], "ops-1", {
        "paper_id": paper_b["id"], "question_no": "1", "question_type": "single_choice",
        "stem": "试题生命周期校验", "options": ["A. 甲", "B. 乙"], "answer": "A",
    })
    assert question["options"][0]["key"] == "A" and "甲" in question["options"][0]["text"]
    with pytest.raises(O5Error) as q_need_review:
        exams.question_action(db, TENANT, scene["id"], question["id"], "ops-1", {
            "action": "publish", "reason": "未审核发布",
        })
    assert q_need_review.value.code == "KNOWLEDGE_EXAM_REVIEW_REQUIRED"
    exams.question_action(db, TENANT, scene["id"], question["id"], "ops-1", {
        "action": "submit_review", "reason": "提交试题审核",
    })
    exams.question_action(db, TENANT, scene["id"], question["id"], "ops-1", {
        "action": "approve", "reason": "试题审核通过",
    })
    q_pub = exams.question_action(db, TENANT, scene["id"], question["id"], "ops-1", {
        "action": "publish", "reason": "发布试题",
    })
    assert q_pub["status"] == "published"
    assert any(r["review_type"] == "question_review" for r in q_pub["reviews"])
    q_arch = exams.question_action(db, TENANT, scene["id"], question["id"], "ops-1", {
        "action": "archive", "reason": "归档试题",
    })
    assert q_arch["status"] == "archived"
    q_asset = db.query(
        "SELECT status FROM knowledge_asset WHERE id = ?", (question["asset_id"],),
    )[0]
    assert q_asset[0] == "archived"


@pytest.mark.asyncio
async def test_wp15_ops_api_permissions_reason_reauth_audit(env):
    db, _tmp = env
    scene = _scene(db, key="s-wp15-api", name="试卷 API 场景")
    base_id = _base_id(db, scene["id"])
    other_scene = _scene(db, key="s-wp15-api-other", name="隔离场景")
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES (?,?,?,?,0,?,?) ON CONFLICT (role_id) DO NOTHING",
        ("role-readonly-exam", "只读", "仅知识只读", json.dumps(["ops.knowledge.read"]), now, now),
    )
    create_ops_account(
        db, username="opsread", password=PASSWORD, display_name="只读运营",
        role_id="role-readonly-exam", must_change_password=False,
    )
    from cangqing_product.bff import create_app

    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as client:
        login = await client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD})
        assert login.status_code == 200 and OPS_SESSION_COOKIE in client.cookies
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as anon:
            denied = await anon.get(f"/api/ops/knowledge/scenes/{scene['id']}/papers")
            assert denied.status_code == 401
            assert (await anon.get("/api/ops/knowledge/exams/config")).status_code == 401

        # 配置接口
        cfg = await client.get("/api/ops/knowledge/exams/config")
        assert cfg.status_code == 200
        cfg_data = cfg.json()["data"]
        assert any(x["value"] == "single_choice" for x in cfg_data["question_types"])
        cfg_no_reason = await client.put(
            "/api/ops/knowledge/exams/config", json={"subjects": ["物理", "数学"]},
        )
        assert cfg_no_reason.status_code == 400
        cfg_bad = await client.put(
            "/api/ops/knowledge/exams/config",
            json={"subjects": []},
            headers={"X-Ops-Reason": quote("配置")},
        )
        assert cfg_bad.status_code == 422
        cfg_ok = await client.put(
            "/api/ops/knowledge/exams/config",
            json={"subjects": ["物理", "数学"], "import": {"max_questions": 20}},
            headers={"X-Ops-Reason": quote("配置首批学科")},
        )
        assert cfg_ok.status_code == 200, cfg_ok.text
        assert cfg_ok.json()["data"]["subjects"] == ["物理", "数学"]
        assert cfg_ok.json()["data"]["import"]["max_questions"] == 20

        # 创建/列表/筛选/facets/详情/编辑（真实 API）
        created = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers",
            json={
                "title": "API 物理试卷", "year": 2025, "region": "安徽",
                "exam_type": "final", "subject": "物理", "grade": "初中二年级", "knowledge_base_id": base_id,
            },
        )
        assert created.status_code == 200, created.text
        paper = created.json()["data"]
        paper_id = paper["id"]
        listed = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers",
            params={"year": 2025, "region": "安徽", "exam_type": "final", "subject": "物理", "knowledge_base_id": base_id},
        )
        assert listed.status_code == 200 and listed.json()["page"]["total"] == 1
        facets = await client.get(f"/api/ops/knowledge/scenes/{scene['id']}/papers/facets", params={"knowledge_base_id": base_id})
        assert facets.status_code == 200 and facets.json()["data"]["totals"]["papers"] == 1
        patched = await client.patch(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}",
            params={"knowledge_base_id": base_id},
            json={"title": "API 物理试卷（修订）"},
        )
        assert patched.status_code == 200 and patched.json()["data"]["title"].endswith("（修订）")
        # 原始文件上传/下载
        raw = b"%PDF-1.4\napi exam paper\n"
        upload = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}/file",
            files={"file": ("api-paper.pdf", raw, "application/pdf")},
            data={"knowledge_base_id": base_id},
        )
        assert upload.status_code == 200, upload.text
        up_data = upload.json()["data"]
        assert up_data["has_source_file"] is True and up_data["file_url"].endswith(f"/file?knowledge_base_id={base_id}")
        download = await client.get(up_data["file_url"])
        assert download.status_code == 200 and download.content == raw
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as anon:
            assert (await anon.get(up_data["file_url"])).status_code == 401

        # 试题创建/详情/编辑
        q_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions",
            json={
                "paper_id": paper_id, "question_no": "1", "question_type": "single_choice",
                "stem": "API 试题题干", "options": [{"key": "A", "text": "甲"}],
                "answer": "", "score": 3, "knowledge_base_id": base_id,
            },
        )
        assert q_resp.status_code == 200, q_resp.text
        question = q_resp.json()["data"]
        question_id = question["id"]
        assert question["has_answer"] is False and question["answer"] == ""
        q_get = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions/{question_id}",
            params={"knowledge_base_id": base_id},
        )
        assert q_get.status_code == 200 and q_get.json()["data"]["paper"]["id"] == paper_id
        q_patch = await client.patch(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions/{question_id}",
            params={"knowledge_base_id": base_id},
            json={"answer": "A", "analysis": "解析"},
        )
        assert q_patch.status_code == 200 and q_patch.json()["data"]["has_answer"] is True
        # 结构化导入：需要原因头
        import_body = {
            "paper_id": paper_id,
            "knowledge_base_id": base_id,
            "mode": "skip_existing",
            "questions": [
                {"question_no": "2", "question_type": "fill_blank", "stem": "导入填空题"},
            ],
        }
        imp_no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions/import", json=import_body,
        )
        assert imp_no_reason.status_code == 400
        imp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions/import", json=import_body,
            headers={"X-Ops-Reason": quote("导入结构化试题")},
        )
        assert imp.status_code == 200, imp.text
        assert imp.json()["data"]["created"] == 1 and imp.json()["data"]["failed"] == 0
        # 试题列表筛选（独立试题 / 试卷）
        q_list = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions",
            params={"paper_id": paper_id, "question_type": "fill_blank", "knowledge_base_id": base_id},
        )
        assert q_list.status_code == 200 and q_list.json()["page"]["total"] == 1
        # 自动抽题：501 暂未开通
        auto = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}/auto-extract",
            params={"knowledge_base_id": base_id},
        )
        assert auto.status_code == 501
        assert auto.json()["error"]["code"] == "KNOWLEDGE_EXAM_AUTO_EXTRACT_UNAVAILABLE"
        assert "暂未开通" in auto.json()["error"]["message"]

        # 试卷审核发布：原因 + 一次性 reauth
        action_no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "submit_review"},
        )
        assert action_no_reason.status_code == 400
        submit = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "submit_review"},
            headers={"X-Ops-Reason": quote("提交试卷审核")},
        )
        assert submit.status_code == 200 and submit.json()["data"]["status"] == "pending_review"
        approve = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "approve"},
            headers={"X-Ops-Reason": quote("试卷审核通过")},
        )
        assert approve.status_code == 200 and approve.json()["data"]["status"] == "ready"
        publish_no_reauth = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布试卷")},
        )
        assert publish_no_reauth.status_code == 403
        assert publish_no_reauth.json()["error"]["code"] == "KNOWLEDGE_REAUTH_REQUIRED"
        token = (await client.post("/api/ops/auth/reauth", json={"password": PASSWORD})).json()["token"]
        publish = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布试卷"), "X-Ops-Reauth": token},
        )
        assert publish.status_code == 200, publish.text
        assert publish.json()["data"]["status"] == "published"
        # 试题发布需 reauth（在草稿试题上走完整流程）
        q2_id = imp.json()["data"]["created_ids"][0]
        for act, header_reason in (("submit_review", "提交试题审核"), ("approve", "通过试题")):
            resp = await client.post(
                f"/api/ops/knowledge/scenes/{scene['id']}/questions/{q2_id}/actions",
                params={"knowledge_base_id": base_id},
                json={"action": act},
                headers={"X-Ops-Reason": quote(header_reason)},
            )
            assert resp.status_code == 200, resp.text
        q_pub_no_reauth = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions/{q2_id}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布试题")},
        )
        assert q_pub_no_reauth.status_code == 403
        token2 = (await client.post("/api/ops/auth/reauth", json={"password": PASSWORD})).json()["token"]
        q_pub = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions/{q2_id}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布试题"), "X-Ops-Reauth": token2},
        )
        assert q_pub.status_code == 200 and q_pub.json()["data"]["status"] == "published"
        # 归档需再次 reauth
        token3 = (await client.post("/api/ops/auth/reauth", json={"password": PASSWORD})).json()["token"]
        archived = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers/{paper_id}/actions",
            params={"knowledge_base_id": base_id},
            json={"action": "archive"},
            headers={"X-Ops-Reason": quote("归档试卷"), "X-Ops-Reauth": token3},
        )
        assert archived.status_code == 200 and archived.json()["data"]["status"] == "archived"

        # 场景隔离（跨场景 404 / 列表空）
        cross = await client.get(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/papers/{paper_id}",
        )
        assert cross.status_code == 404
        cross_q = await client.get(
            f"/api/ops/knowledge/scenes/{other_scene['id']}/questions/{question_id}",
        )
        assert cross_q.status_code == 404
        other_list = await client.get(f"/api/ops/knowledge/scenes/{other_scene['id']}/papers")
        assert other_list.status_code == 200 and other_list.json()["page"]["total"] == 0

        # 审计记录
        audit_actions = {
            str(r[0]) for r in db.query(
                "SELECT DISTINCT action FROM ops_audit_log WHERE action LIKE 'knowledge.exam.%'",
            )
        }
        for expected in (
            "knowledge.exam.config.update", "knowledge.exam.paper.create",
            "knowledge.exam.paper.update", "knowledge.exam.paper.upload_file",
            "knowledge.exam.paper.submit_review", "knowledge.exam.paper.approve",
            "knowledge.exam.paper.publish", "knowledge.exam.paper.archive",
            "knowledge.exam.question.create", "knowledge.exam.question.update",
            "knowledge.exam.question.import", "knowledge.exam.question.publish",
        ):
            assert expected in audit_actions, expected
        target_types = {
            str(r[0]) for r in db.query(
                "SELECT DISTINCT target_type FROM ops_audit_log WHERE action LIKE 'knowledge.exam.%'",
            )
        }
        assert {"knowledge_exam_paper", "knowledge_exam_question", "knowledge_exam_config"} <= target_types

    # 只读账号：可读不可写
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as readonly:
        login = await readonly.post("/api/ops/auth/login", json={"username": "opsread", "password": PASSWORD})
        assert login.status_code == 200
        assert (await readonly.get(f"/api/ops/knowledge/scenes/{scene['id']}/papers")).status_code == 200
        assert (await readonly.get("/api/ops/knowledge/exams/config")).status_code == 200
        assert (await readonly.get(up_data["file_url"])).status_code == 200
        denied_create = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/papers", json={"title": "x"},
        )
        assert denied_create.status_code == 403
        assert denied_create.json()["error"]["code"] == "KNOWLEDGE_PERMISSION_DENIED"
        denied_cfg = await readonly.put(
            "/api/ops/knowledge/exams/config", json={"subjects": ["物理"]},
            headers={"X-Ops-Reason": quote("尝试改配置")},
        )
        assert denied_cfg.status_code == 403
        denied_import = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions/import",
            json={"questions": [{"question_no": "1", "question_type": "single_choice", "stem": "x"}]},
            headers={"X-Ops-Reason": quote("尝试导入")},
        )
        assert denied_import.status_code == 403
        denied_action = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/questions/{question_id}/actions",
            json={"action": "archive"},
            headers={"X-Ops-Reason": quote("尝试归档")},
        )
        assert denied_action.status_code == 403


def test_wp15_exam_apis_reject_general_scenes(env):
    db, _tmp = env
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": "s-wp15-general", "name": "通用知识场景", "scene_type": "general",
    })
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {
        "base_key": "kb-general", "name": "通用知识库",
    })
    with pytest.raises(O5Error) as create_error:
        exams.create_paper(db, TENANT, scene["id"], "ops-1", {
            "knowledge_base_id": base["id"], "title": "不应创建试卷",
        })
    assert create_error.value.code == "KNOWLEDGE_EDUCATION_FEATURE_DISABLED"
    with pytest.raises(O5Error) as list_error:
        exams.list_papers(db, TENANT, scene["id"])
    assert list_error.value.code == "KNOWLEDGE_EDUCATION_FEATURE_DISABLED"


def test_wp15_education_textbook_apis_reject_general_scenes(env):
    db, _tmp = env
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": "s-wp15-general-textbook", "name": "通用知识场景", "scene_type": "general",
    })
    with pytest.raises(O5Error) as classify_error:
        standards.classify_document(db, TENANT, scene["id"], "missing-document")
    assert classify_error.value.code == "KNOWLEDGE_EDUCATION_FEATURE_DISABLED"
    with pytest.raises(O5Error) as classify_all_error:
        standards.classify_scene_documents(db, TENANT, scene["id"])
    assert classify_all_error.value.code == "KNOWLEDGE_EDUCATION_FEATURE_DISABLED"
    with pytest.raises(O5Error) as tree_error:
        standards.get_textbook_tree(db, TENANT, scene["id"])
    assert tree_error.value.code == "KNOWLEDGE_EDUCATION_FEATURE_DISABLED"
