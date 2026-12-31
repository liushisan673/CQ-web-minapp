"""WP14：图片素材库（上传/DOCX 抽图登记、sha256 去重与多来源、元数据编辑、
审核发布生命周期、检索/目录派生、OCR/描述可配置不伪造、权限/场景隔离、迁移版本）。"""

from __future__ import annotations

import hashlib
import io
import json
from urllib.parse import quote

import httpx
import pytest

from cangqing_product import background_jobs as jobs
from cangqing_product import knowledge_images as images
from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.knowledge_storage import get_knowledge_storage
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
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_wp14.db'}")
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
    yield db, store, tmp_path
    db.close()


def _png(color: str = "#3366cc", size: tuple[int, int] = (64, 48)) -> bytes:
    from PIL import Image

    img = Image.new("RGB", size, color)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _scene_base(db, key="s-wp14", name="图片测试场景"):
    scene = scenes.create_scene(db, TENANT, "ops-1", {
        "scene_key": key, "name": name, "scene_type": "education",
    })
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "测试库"})
    return scene, base


def test_wp14_migration_upload_dedupe_metadata_lifecycle_and_isolation(env):
    db, _store, _tmp = env
    from cangqing_product.runtime.storage import db as db_mod

    assert db_mod.CURRENT_VERSION == "093"
    assert "knowledge_image_asset" in db_mod.TABLES
    scene, _base = _scene_base(db, key="s-wp14-up", name="上传场景")
    raw = _png("#3366cc", (64, 48))
    created = images.create_image_from_upload(
        db, TENANT, scene["id"], "ops-1",
        raw=raw, file_name="fig1.png",
        body={
            "knowledge_base_id": _base["id"],
            "title": "受力分析示意图",
            "description": "物体受力分析图",
            "image_type": "diagram",
            "stage": "初中",
            "grade": "初中二年级",
            "subject": "物理",
            "textbook_version": "人教版八年级物理",
            "knowledge_points": ["力的合成", "受力分析"],
            "tags": ["力学", "示意图"],
            "license_type": "内部教材",
            "source_note": "扫描自教材",
        },
    )
    assert created["deduplicated"] is False
    image = created["image"]
    image_id = created["image_id"]
    assert image["sha256"] == hashlib.sha256(raw).hexdigest()
    assert image["width"] == 64 and image["height"] == 48
    assert image["mime_type"] == "image/png" and image["file_size"] == len(raw)
    assert image["status"] == "draft" and image["review_status"] == "none"
    assert image["stage"] == "初中" and image["grade"] == "初中二年级"
    assert image["subject"] == "物理" and image["textbook_version"] == "人教版八年级物理"
    assert image["knowledge_points"] == ["力的合成", "受力分析"]
    assert image["tags"] == ["力学", "示意图"]
    assert len(image["sources"]) == 1
    assert image["sources"][0]["source_type"] == "manual_upload"
    # 二进制存 KnowledgeStorage，DB 只存 blob 引用
    assert image["blob_key"]
    storage = get_knowledge_storage(image["storage_backend"])
    stored = storage.get_object(image["blob_key"])
    assert stored == raw
    # 统一资产登记
    asset_row = db.query(
        "SELECT asset_type, source_ref_type, source_ref_id, status, review_status "
        "FROM knowledge_asset WHERE id = ? AND tenant_id = ?",
        (image["asset_id"], TENANT),
    )[0]
    assert asset_row[0] == "image" and asset_row[1] == "image" and asset_row[2] == image_id
    assert asset_row[3] == "draft"

    # 相同 sha256 再次上传：去重复用同一图片资产与 blob，追加多条来源记录
    dup = images.create_image_from_upload(
        db, TENANT, scene["id"], "ops-1",
        raw=raw, file_name="fig-copy.png", body={"title": "重复上传", "knowledge_base_id": _base["id"]},
    )
    assert dup["deduplicated"] is True
    assert dup["image_id"] == image_id
    assert dup["source_added"] is True
    detail = images.get_image_detail(db, TENANT, scene["id"], image_id)
    assert len(detail["sources"]) == 2
    assert detail["title"] == "受力分析示意图"  # 不被重复上传覆盖
    items, page = images.list_images(db, TENANT, scene["id"], limit=20)
    assert page["total"] == 1 and len(items) == 1

    # 非法图片拒绝
    with pytest.raises(O5Error) as bad_file:
        images.create_image_from_upload(
            db, TENANT, scene["id"], "ops-1",
            raw=b"not an image content", file_name="evil.png", body={},
        )
    assert bad_file.value.code == "KNOWLEDGE_IMAGE_TYPE_UNSUPPORTED"

    # 元数据编辑 + 资产同步
    updated = images.update_image(db, TENANT, scene["id"], image_id, "ops-1", {
        "description": "更新后的图片描述（含浮力关键词）",
        "image_type": "textbook_figure",
        "tags": ["力学", "浮力"],
        "ocr_text": "受力分析 浮力F=ρgV",
    })
    assert updated["description"].startswith("更新后的") and updated["image_type"] == "textbook_figure"
    assert updated["tags"] == ["力学", "浮力"]
    asset_after = db.query(
        "SELECT title, description, version, metadata FROM knowledge_asset WHERE id = ?",
        (image["asset_id"],),
    )[0]
    assert asset_after[1].startswith("更新后的") and int(asset_after[2]) >= 2
    assert json.loads(asset_after[3])["image_type"] == "textbook_figure"

    # 检索/筛选/目录派生
    by_query, _p = images.list_images(db, TENANT, scene["id"], q="浮力")
    assert len(by_query) == 1 and by_query[0]["id"] == image_id
    by_filter, _p = images.list_images(
        db, TENANT, scene["id"], image_type="textbook_figure", stage="初中",
        grade="初中二年级", subject="物理", textbook_version="人教版八年级物理",
    )
    assert len(by_filter) == 1
    none_items, _p = images.list_images(db, TENANT, scene["id"], subject="数学")
    assert none_items == []
    facets = images.get_image_facets(db, TENANT, scene["id"])
    assert facets["totals"]["images"] == 1 and facets["totals"]["manual_uploads"] == 1
    assert facets["hierarchy"][0]["name"] == "初中"
    assert facets["hierarchy"][0]["children"][0]["name"] == "初中二年级"
    assert facets["image_types"][0]["name"] == "textbook_figure"

    # 生命周期：草稿→提交审核→驳回→重新提交→通过→发布→归档
    with pytest.raises(O5Error) as need_review:
        images.image_action(db, TENANT, scene["id"], image_id, "ops-1", {
            "action": "publish", "reason": "未审核尝试发布",
        })
    assert need_review.value.code == "KNOWLEDGE_IMAGE_REVIEW_REQUIRED"
    submitted = images.image_action(db, TENANT, scene["id"], image_id, "ops-1", {
        "action": "submit_review", "reason": "提交审核",
    })
    assert submitted["status"] == "pending_review" and submitted["review_status"] == "pending"
    rejected = images.image_action(db, TENANT, scene["id"], image_id, "ops-1", {
        "action": "reject", "reason": "图片说明需补充",
    })
    assert rejected["status"] == "draft" and rejected["review_status"] == "rejected"
    images.image_action(db, TENANT, scene["id"], image_id, "ops-1", {
        "action": "submit_review", "reason": "重新提交",
    })
    approved = images.image_action(db, TENANT, scene["id"], image_id, "ops-1", {
        "action": "approve", "reason": "审核通过",
    })
    assert approved["status"] == "ready" and approved["review_status"] == "approved"
    published = images.image_action(db, TENANT, scene["id"], image_id, "ops-1", {
        "action": "publish", "reason": "发布图库",
    })
    assert published["status"] == "published"
    assert len(published["reviews"]) >= 5
    assert any(r["review_type"] == "image_review" for r in published["reviews"])
    archived = images.image_action(db, TENANT, scene["id"], image_id, "ops-1", {
        "action": "archive", "reason": "归档",
    })
    assert archived["status"] == "archived"
    with pytest.raises(O5Error) as invalid_state:
        images.image_action(db, TENANT, scene["id"], image_id, "ops-1", {
            "action": "approve", "reason": "状态非法",
        })
    assert invalid_state.value.code == "KNOWLEDGE_IMAGE_INVALID_STATE"

    # 场景隔离 + 内容读取
    scene2, _b2 = _scene_base(db, key="s-wp14-other", name="另一图片场景")
    with pytest.raises(O5Error) as cross:
        images.get_image_detail(db, TENANT, scene2["id"], image_id)
    assert cross.value.code == "KNOWLEDGE_IMAGE_NOT_FOUND"
    assert images.list_images(db, TENANT, scene2["id"])[1]["total"] == 0
    stream, file_name, mime, _size = images.image_content_stream(db, TENANT, scene["id"], image_id)
    assert mime == "image/png" and file_name == "fig1.png"
    assert b"".join(chunk for chunk in stream) == raw


def test_wp14_docx_image_extraction_register_and_dedupe(env, monkeypatch):
    db, _store, _tmp = env
    monkeypatch.setenv("CQ_KB_OCR_IMAGES", "0")
    monkeypatch.setenv("CQ_KB_OCR_SUSPECTED_FILTER", "0")
    scene, base = _scene_base(db, key="s-wp14-docx", name="教材图片场景")
    scenes.put_metadata_schema(db, TENANT, "ops-1", scene["id"], {
        "fields": [
            {"key": "stage", "label": "学段", "type": "string"},
            {"key": "grade", "label": "年级", "type": "string"},
            {"key": "subject", "label": "科目", "type": "string"},
            {"key": "textbook_version", "label": "教材版本", "type": "string"},
        ],
    })
    from docx import Document
    from docx.shared import Inches, Pt

    png1 = _png("#cc3366", (120, 80))
    png2 = _png("#33aa66", (90, 60))
    document = Document()
    p = document.add_paragraph()
    r = p.add_run("第一章 力学")
    r.bold = True
    r.font.size = Pt(18)
    for _ in range(3):
        hp = document.add_paragraph()
        hr = hp.add_run("物理 八年级")
        hr.bold = True
        hr.font.size = Pt(10)
    sp = document.add_paragraph()
    sr = sp.add_run("第一节 力的概念")
    sr.bold = True
    sr.font.size = Pt(14)
    bp = document.add_paragraph()
    bp.add_run("力是物体对物体的作用。").font.size = Pt(10.5)
    pic1 = document.add_paragraph()
    pic1.add_run().add_picture(io.BytesIO(png1), width=Inches(1))
    document.add_paragraph("图1-1 受力分析示意图")
    pic2 = document.add_paragraph()
    pic2.add_run().add_picture(io.BytesIO(png2), width=Inches(1))
    document.add_paragraph("图1-2 力的作用效果示意图")
    out = io.BytesIO()
    document.save(out)
    docx_bytes = out.getvalue()

    up = docs.upload_document(
        db, TENANT, "ops-1", scene["id"], base["id"],
        file_name="physics.docx", raw=docx_bytes,
        metadata={
            "stage": "初中", "grade": "初中二年级",
            "subject": "物理", "textbook_version": "人教版八年级物理",
        },
    )
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    assert outcome["status"] == "succeeded"
    # 入库后应入队图片抽取任务（复用统一 background_job）
    job_rows = db.query(
        "SELECT job_id, status FROM background_job WHERE tenant_id = ? AND job_type = 'knowledge_image_extract'",
        (TENANT,),
    )
    assert job_rows
    jobs.run_due_for_tenant(TENANT, db=db, limit=20)
    items, page = images.list_images(db, TENANT, scene["id"], document_id=up["document_id"], limit=50)
    assert page["total"] == 2, [i["file_name"] for i in items]
    by_caption = {i["caption"]: i for i in items}
    assert any("图1-1" in c for c in by_caption)
    first = next(i for i in items if "图1-1" in i["caption"])
    assert first["source_type"] == "docx_extract"
    assert first["source_document_id"] == up["document_id"]
    assert first["source_version_id"] == up["version_id"]
    assert first["stage"] == "初中" and first["grade"] == "初中二年级"
    assert first["subject"] == "物理" and first["textbook_version"] == "人教版八年级物理"
    assert first["chapter_path"]
    assert first["width"] > 0 and first["height"] > 0
    detail = images.get_image_detail(db, TENANT, scene["id"], first["id"])
    assert len(detail["sources"]) == 1
    src = detail["sources"][0]
    assert src["source_ref_type"] == "document" and src["source_ref_id"] == up["document_id"]
    assert src["source_type"] == "docx_extract" and "力" in src["chapter_path"]
    assert detail["sources"][0]["extractor"]
    storage = get_knowledge_storage(first["storage_backend"])
    assert len(storage.get_object(first["blob_key"])) == first["file_size"]
    assert all(i["sha256"] for i in items)
    # 重复执行抽取幂等：不新增图片、不重复追加同来源记录
    redo = images.extract_images_from_document(db, TENANT, scene["id"], up["document_id"], up["version_id"])
    assert redo["images_found"] == 2
    assert redo["created"] == 0 and redo["deduplicated"] == 2
    after_items, after_page = images.list_images(db, TENANT, scene["id"], document_id=up["document_id"])
    assert after_page["total"] == 2
    after_detail = images.get_image_detail(db, TENANT, scene["id"], first["id"])
    assert len(after_detail["sources"]) == len(detail["sources"])
    # 同一 sha 再经人工上传：复用同一图片资产，仅追加来源
    dup = images.create_image_from_upload(
        db, TENANT, scene["id"], "ops-1",
        raw=png1, file_name="manual-copy.png", body={"title": "重复图片", "knowledge_base_id": base["id"]},
    )
    assert dup["deduplicated"] is True and dup["image_id"] == first["id"]
    final_detail = images.get_image_detail(db, TENANT, scene["id"], first["id"])
    assert len(final_detail["sources"]) == len(detail["sources"]) + 1


@pytest.mark.asyncio
async def test_wp14_ops_api_upload_content_review_process_permissions(env):
    db, _store, _tmp = env
    scene, base = _scene_base(db, key="s-wp14-api", name="图片 API 场景")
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
    raw = _png("#9933cc", (80, 50))
    from cangqing_product.bff import create_app

    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as client:
        login = await client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD})
        assert login.status_code == 200 and OPS_SESSION_COOKIE in client.cookies
        anonymous = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local")
        async with anonymous as anon:
            denied = await anon.get(f"/api/ops/knowledge/scenes/{scene['id']}/images")
            assert denied.status_code == 401
        # 上传图片（multipart）
        upload = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images",
            files={"file": ("cover.png", raw, "image/png")},
            data={
                "title": "API 上传图片", "description": "用于智能体出题配图",
                "image_type": "diagram", "stage": "高中", "grade": "高中一年级",
                "subject": "数学", "textbook_version": "人教A版必修一",
                "knowledge_points": "函数,单调性", "tags": "函数,示意图",
                "license_type": "内部", "source_note": "运营上传", "knowledge_base_id": base["id"],
            },
        )
        assert upload.status_code == 200, upload.text
        data = upload.json()["data"]
        image_id = data["image_id"]
        assert data["deduplicated"] is False and data["width"] == 80
        assert data["content_url"].endswith(f"/images/{image_id}/content?knowledge_base_id={base['id']}")
        # 列表 / facets / 内容读取（授权接口）
        listed = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/images", params={"subject": "数学", "q": "配图", "knowledge_base_id": base["id"]},
        )
        assert listed.status_code == 200 and listed.json()["page"]["total"] == 1
        assert listed.json()["data"][0]["content_url"]
        facets = await client.get(f"/api/ops/knowledge/scenes/{scene['id']}/images/facets", params={"knowledge_base_id": base["id"]})
        assert facets.status_code == 200 and facets.json()["data"]["totals"]["images"] == 1
        # 图片必须归属唯一知识库；跨库列表不可见，详情不能借 scene_id 横向读取。
        other_base = scenes.create_base(
            db, TENANT, "ops-1", scene["id"],
            {"base_key": "kb-other", "name": "另一个知识库"},
        )
        hidden_list = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/images",
            params={"knowledge_base_id": other_base["id"]},
        )
        assert hidden_list.status_code == 200 and hidden_list.json()["page"]["total"] == 0
        cross_base_detail = await client.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}",
            params={"knowledge_base_id": other_base["id"]},
        )
        assert cross_base_detail.status_code == 404
        content = await client.get(data["content_url"])
        assert content.status_code == 200, content.text
        assert content.headers["content-type"].startswith("image/png")
        assert content.content == raw
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as anon:
            anon_content = await anon.get(data["content_url"])
            assert anon_content.status_code == 401
        # 编辑元数据
        patch = await client.patch(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}",
            params={"knowledge_base_id": base["id"]},
            json={"description": "更新描述", "image_type": "textbook_figure", "tags": ["函数", "更新"]},
        )
        assert patch.status_code == 200, patch.text
        assert patch.json()["data"]["image_type"] == "textbook_figure"
        # 审核/发布：原因、reauth 校验
        action_no_reason = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}/actions",
            params={"knowledge_base_id": base["id"]},
            json={"action": "submit_review"},
        )
        assert action_no_reason.status_code == 400
        submit = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}/actions",
            params={"knowledge_base_id": base["id"]},
            json={"action": "submit_review"},
            headers={"X-Ops-Reason": quote("提交图片审核")},
        )
        assert submit.status_code == 200 and submit.json()["data"]["status"] == "pending_review"
        approve = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}/actions",
            params={"knowledge_base_id": base["id"]},
            json={"action": "approve"},
            headers={"X-Ops-Reason": quote("图片审核通过")},
        )
        assert approve.status_code == 200 and approve.json()["data"]["status"] == "ready"
        publish_no_reauth = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}/actions",
            params={"knowledge_base_id": base["id"]},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布图片")},
        )
        assert publish_no_reauth.status_code == 403
        assert publish_no_reauth.json()["error"]["code"] == "KNOWLEDGE_REAUTH_REQUIRED"
        token = (await client.post("/api/ops/auth/reauth", json={"password": PASSWORD})).json()["token"]
        publish = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}/actions",
            params={"knowledge_base_id": base["id"]},
            json={"action": "publish"},
            headers={"X-Ops-Reason": quote("发布图片"), "X-Ops-Reauth": token},
        )
        assert publish.status_code == 200, publish.text
        assert publish.json()["data"]["status"] == "published"
        # 批量审核（一张合法 + 一张不存在）
        second = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images",
            files={"file": ("second.png", _png("#2266aa", (40, 40)), "image/png")},
            data={"title": "第二张图片", "knowledge_base_id": base["id"]},
        )
        second_id = second.json()["data"]["image_id"]
        batch = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/review",
            json={"image_ids": [second_id, "not-exist-id"], "action": "submit_review", "knowledge_base_id": base["id"]},
            headers={"X-Ops-Reason": quote("批量提交审核")},
        )
        assert batch.status_code == 200, batch.text
        payload = batch.json()["data"]
        assert payload["succeeded"] == 1 and payload["failed"] == 1
        # 质量处理配置：默认关闭，保存需原因，非法值 422
        cfg = await client.get("/api/ops/knowledge/images/config")
        assert cfg.status_code == 200 and cfg.json()["data"]["ocr_enabled"] is False
        bad_cfg = await client.put(
            "/api/ops/knowledge/images/config",
            json={"ocr_enabled": "yes"},
            headers={"X-Ops-Reason": quote("配置")},
        )
        assert bad_cfg.status_code == 422
        cfg_no_reason = await client.put(
            "/api/ops/knowledge/images/config", json={"description_enabled": True},
        )
        assert cfg_no_reason.status_code == 400
        cfg_ok = await client.put(
            "/api/ops/knowledge/images/config",
            json={"description_enabled": True, "classify_enabled": True},
            headers={"X-Ops-Reason": quote("启用描述/分类检查")},
        )
        assert cfg_ok.status_code == 200
        assert cfg_ok.json()["data"]["description_enabled"] is True
        # 发起处理任务：未配置外部能力 → not_configured，不伪造描述/分类
        process_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}/process", params={"knowledge_base_id": base["id"]},
        )
        assert process_resp.status_code == 200 and process_resp.json()["data"]["job_id"]
        jobs.run_due_for_tenant(TENANT, db=db, limit=10)
        processed = await client.get(f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}", params={"knowledge_base_id": base["id"]})
        assert processed.status_code == 200
        pdata = processed.json()["data"]
        proc = (pdata["metadata"] or {}).get("processing") or {}
        assert proc["ocr"]["status"] in ("disabled", "unavailable", "done", "failed")
        assert proc["description"]["status"] == "not_configured"
        assert proc["classify"]["status"] == "not_configured"
        assert pdata["description"] == "更新描述"  # 未伪造描述内容
        # 文档图片抽取任务接口
        up = docs.upload_document(
            db, TENANT, "ops-1", scene["id"], base["id"],
            file_name="plain.md", raw="# 章节\n\n正文内容。\n".encode("utf-8"),
        )
        extract_resp = await client.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/documents/{up['document_id']}/images/extract",
        )
        assert extract_resp.status_code == 200 and extract_resp.json()["data"]["job_id"]
        # 审计记录
        audit_count = int(db.query(
            "SELECT COUNT(*) FROM ops_audit_log WHERE action LIKE 'knowledge.image.%'",
        )[0][0] or 0)
        assert audit_count >= 6
    # 只读账号：可读不可上传/编辑/审核
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as readonly:
        login = await readonly.post("/api/ops/auth/login", json={"username": "opsread", "password": PASSWORD})
        assert login.status_code == 200
        ok_list = await readonly.get(f"/api/ops/knowledge/scenes/{scene['id']}/images")
        assert ok_list.status_code == 200
        ok_content = await readonly.get(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}/content",
        )
        assert ok_content.status_code == 200
        denied_upload = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images",
            files={"file": ("x.png", raw, "image/png")},
            data={"title": "x"},
        )
        assert denied_upload.status_code == 403
        assert denied_upload.json()["error"]["code"] == "KNOWLEDGE_PERMISSION_DENIED"
        denied_action = await readonly.post(
            f"/api/ops/knowledge/scenes/{scene['id']}/images/{image_id}/actions",
            params={"knowledge_base_id": base["id"]},
            json={"action": "archive"},
            headers={"X-Ops-Reason": quote("尝试归档")},
        )
        assert denied_action.status_code == 403
