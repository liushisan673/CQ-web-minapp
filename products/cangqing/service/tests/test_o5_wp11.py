"""WP11：知识加工核心质量修复专项测试。"""

from __future__ import annotations

import io
import json
import sqlite3

import httpx
import pytest

from cangqing_product import knowledge_assets as assets
from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_runtime as runtime
from cangqing_product import knowledge_scenes as scenes
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.kernel.knowledge import keyword_index
from cangqing_product.runtime.kernel.knowledge.parsing.engine import parse_docx_structured
from cangqing_product.runtime.kernel.knowledge.parsing import ocr as ocr_mod
from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import detect_heading_line
from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings
from cangqing_product.runtime.kernel.knowledge.chunker import ChunkConfig, ChunkLimitError, chunk_structured_blocks
from cangqing_product.runtime.kernel.knowledge.parsing.structured import StructuredBlock, StructuredDocument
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
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_KNOWLEDGE_STORAGE_DIR", str(tmp_path / "knowledge_storage"))
    monkeypatch.setenv("CQ_KB_FTS_PATH", str(tmp_path / "fts.db"))
    monkeypatch.setenv("CQ_KB_MODEL_DIR", str(tmp_path / "no-model"))
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    monkeypatch.setenv("CQ_TENANT_KEY", "default")
    for key in (
        "CQ_O5_KNOWLEDGE_MAX_PDF_PAGES", "CQ_KB_MAX_CHUNKS_PER_DOC", "CQ_KB_PARSE_CONCURRENCY",
        "CQ_KB_OCR_CONCURRENCY", "CQ_KB_OCR_IMAGES", "CQ_KB_OCR_SUSPECTED_FILTER",
        "CQ_KB_PARSE_MEMORY_PERCENT", "CQ_KB_PARSE_MAX_QUEUE", "CQ_KB_OCR_IMAGE_MIN_WIDTH",
        "CQ_KB_OCR_IMAGE_MIN_HEIGHT", "CQ_KB_OCR_IMAGE_MIN_EDGE_RATIO", "CQ_KB_DOCX_HEADING_HEURISTIC",
        "CQ_KB_MAX_PDF_PAGES",
    ):
        monkeypatch.delenv(key, raising=False)
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES (?,?,?,?,?,?,?)",
        ("emp-wp11", "数学辅导 Agent", "math-pack", "1.0.0", "active", json.dumps({}), TENANT),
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


def _scene_base(db):
    scene = scenes.create_scene(db, TENANT, "ops-1", {"scene_key": "s-wp11", "name": "测试场景"})
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "测试库"})
    return scene, base


def _upload(db, scene_id, base_id, filename="note.md", content="# 函数\n\n函数单调性判断方法。"):
    return docs.upload_document(
        db, TENANT, "ops-1", scene_id, base_id,
        file_name=filename, raw=content.encode("utf-8"),
    )


def test_wp11_default_parsing_and_embedding_settings(env):
    db, _store, _tmp = env
    cfg = parsing_settings.get_parsing_settings(db)
    assert cfg["max_pdf_pages"] == 1000
    assert cfg["max_chunks_per_doc"] == 10000
    assert cfg["parse_concurrency"] == 2
    assert cfg["ocr_suspected_filter"] is True
    assert cfg["ocr_images_enabled"] is False
    assert cfg["ocr_page_min_chars"] == 30
    assert cfg["ocr_dpi"] == 160
    assert cfg["ocr_max_image_side"] == 2000
    assert cfg["memory_high_watermark_percent"] == 85
    from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore

    emb = RetrievalSettingsStore(db).embedding()
    assert emb["model"] == "BAAI/bge-small-zh-v1.5"
    assert emb["max_tokens"] == 512
    assert documents_max_pages() == 1000


def documents_max_pages() -> int:
    return docs.max_pdf_pages()


def test_wp11_chunk_limit_raises_not_silently_truncated(env, monkeypatch):
    db, _store, _tmp = env
    scene, base = _scene_base(db)
    # 单元：ChunkLimitError
    doc = StructuredDocument(
        parser_name="test", parser_version="1",
        blocks=[StructuredBlock(block_id=f"p{i}", block_type="paragraph", content=f"段落{i} 内容 " + "文字" * 80)
                for i in range(5)],
    )
    cfg = ChunkConfig(target_chars=80, max_chars=100, min_chars=10, overlap_chars=10,
                      table_rows_per_chunk=10, max_chunks=1)
    with pytest.raises(ChunkLimitError) as ei:
        chunk_structured_blocks(doc, cfg=cfg)
    assert ei.value.code == "KNOWLEDGE_CHUNK_LIMIT_EXCEEDED"
    # 流水线：超限明确失败，不发布截断索引
    monkeypatch.setenv("CQ_KB_MAX_CHUNKS_PER_DOC", "1")
    up = _upload(db, scene["id"], base["id"], content="# 函数\n\n" + "\n\n".join(f"## 小节{i}\n\n内容{i} " + "文字" * 120 for i in range(4)))
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    assert outcome["status"] == "failed"
    assert outcome["error_code"] == "KNOWLEDGE_CHUNK_LIMIT_EXCEEDED"
    run = docs.get_ingest_run(db, TENANT, up["ingest_run_id"])
    assert run and run["status"] == "failed" and run["error_code"] == "KNOWLEDGE_CHUNK_LIMIT_EXCEEDED"
    assert not run.get("chunk_count")
    assert int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
        (TENANT, up["version_id"]),
    )[0][0] or 0) == 0


def test_wp11_fts_outbox_repair_sql_fixed(env, monkeypatch):
    db, _store, tmp = env
    scene, base = _scene_base(db)
    bad_dir = tmp / "bad_fts_dir"
    bad_dir.mkdir(parents=True, exist_ok=True)
    good_path = str(tmp / "fts.db")
    monkeypatch.setenv("CQ_KB_FTS_PATH", str(bad_dir))
    up = _upload(db, scene["id"], base["id"])
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    assert outcome["status"] == "succeeded"
    assert outcome["retrieval_health"] == "degraded"
    outbox_rows = db.query(
        "SELECT id, status FROM knowledge_index_outbox WHERE tenant_id=? AND knowledge_base_id=? ORDER BY created_at DESC",
        (TENANT, base["id"]),
    )
    assert outbox_rows and outbox_rows[0][1] == "pending"
    # 恢复 FTS 路径后执行 outbox 修复（WP11：不再报 ambiguous column name: id）
    monkeypatch.setenv("CQ_KB_FTS_PATH", good_path)
    repaired = ingestion.process_outbox(db, TENANT, str(outbox_rows[0][0]))
    assert repaired["status"] == "succeeded"
    conn = sqlite3.connect(good_path)
    try:
        fts_count = int(conn.execute(
            "SELECT COUNT(*) FROM knowledge_chunks WHERE collection=?",
            (f"{TENANT}:{scene['id']}:{base['id']}",),
        ).fetchone()[0])
    finally:
        conn.close()
    chunks = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
        (TENANT, up["version_id"]),
    )[0][0] or 0)
    assert chunks >= 1 and fts_count == chunks
    health = runtime.compute_base_health(db, TENANT, scene["id"], base["id"])
    assert health["retrieval_health"] == "healthy"
    out = runtime.search_kb(db, TENANT, scene["id"], base["id"], "函数单调性")
    assert out["retrieval_health"] == "healthy" and out["retrieval_mode"] == "hybrid"


def test_wp11_heading_detection_tightened_and_page_header_normalized():
    assert detect_heading_line("3. “朝辞白帝彩云间，千里江陵一日还。两岸猿声啼不住，轻舟已过万重") is None
    assert detect_heading_line("4. 如图 1-13 所示，装载着卫星的火箭腾空而起时，以地面为参照物，火") is None
    assert detect_heading_line("5. 小明在窗前做作业，抬头看见小狗花花正蹲在树下；不一会儿，小明") is None
    assert detect_heading_line("第二章 声的世界") == (1, "第二章 声的世界")
    assert detect_heading_line("第一节 动与静") == (2, "第一节 动与静")
    assert detect_heading_line("10 第一章 运动的世界") == (1, "第一章 运动的世界")
    assert detect_heading_line("第一章 运动的世界 12") == (1, "第一章 运动的世界")
    assert detect_heading_line("1.2 长度和时间的测量") == (2, "1.2 长度和时间的测量")
    assert detect_heading_line("1.2.3 小节标题") == (3, "1.2.3 小节标题")


def test_wp11_docx_heading_heuristic_and_image_suspected_filter(env):
    from docx import Document
    from docx.shared import Pt
    from PIL import Image, ImageDraw, ImageFont

    document = Document()
    p = document.add_paragraph()
    r = p.add_run("第一章 物态变化")
    r.bold = True
    r.font.size = Pt(18)
    for _ in range(4):
        hp = document.add_paragraph()
        hr = hp.add_run("物理 八年级")
        hr.bold = True
        hr.font.size = Pt(10)
    sp = document.add_paragraph()
    sr = sp.add_run("第一节 温度")
    sr.bold = True
    sr.font.size = Pt(14)
    bp = document.add_paragraph()
    br = bp.add_run("温度是表示物体冷热程度的物理量。")
    br.font.size = Pt(10.5)
    ex = document.add_paragraph()
    er = ex.add_run("3. “朝辞白帝彩云间，千里江陵一日还。两岸猿声啼不住，轻舟已过万重")
    er.font.size = Pt(10.5)
    buf = io.BytesIO()
    document.save(buf)
    parsed = parse_docx_structured(buf.getvalue())
    headings = [b.content for b in parsed.blocks if b.block_type == "heading"]
    assert any(h.startswith("第一章") for h in headings)
    assert any(h.startswith("第一节") for h in headings)
    assert not any("朝辞白帝" in h for h in headings)
    body = [b for b in parsed.blocks if "温度是表示" in b.content][0]
    assert body.chapter_path.startswith("第一章 物态变化")
    assert "第一节 温度" in body.chapter_path
    assert parsed.metadata.get("docx_heading_heuristic") is True

    # 疑似文字图片筛选：空白/小图跳过，带文字图通过
    def png_bytes(img):
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()

    blank = Image.new("RGB", (240, 120), "white")
    v_blank = ocr_mod.classify_image_for_ocr(png_bytes(blank))
    assert v_blank["suspected"] is False
    tiny = Image.new("RGB", (20, 20), "white")
    assert ocr_mod.classify_image_for_ocr(png_bytes(tiny))["reason"] == "too_small"
    text_img = Image.new("RGB", (640, 220), "white")
    draw = ImageDraw.Draw(text_img)
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 40)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    for i, line in enumerate(["第一章 物态变化 温度", "第一节 温度 温度计的使用方法"]):
        draw.text((20, 30 + i * 70), line, fill="black", font=font)
    verdict = ocr_mod.classify_image_for_ocr(png_bytes(text_img))
    assert verdict["suspected"] is True


@pytest.mark.asyncio
async def test_wp11_embedding_config_api_exposes_and_saves_parsing(env):
    from cangqing_product.bff import create_app

    db, _store, _tmp = env
    app = create_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ops.local") as client:
        login = await client.post("/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD})
        assert login.status_code == 200 and OPS_SESSION_COOKIE in client.cookies
        got = await client.get("/api/ops/knowledge/embedding-config")
        assert got.status_code == 200, got.text
        data = got.json()["data"]
        assert data["parsing"]["max_pdf_pages"] == 1000
        assert data["parsing"]["max_chunks_per_doc"] == 10000
        assert data["parsing"]["parse_concurrency"] == 2
        assert data["parser"]["ocr_images_enabled"] is False
        assert data["parsing"]["ocr_page_min_chars"] == 30
        assert data["parsing"]["ocr_dpi"] == 160
        assert data["parsing"]["ocr_max_image_side"] == 2000
        assert data["parser"]["ocr"]["engine"] == "rapidocr_onnxruntime"
        put = await client.put(
            "/api/ops/knowledge/embedding-config",
            json={
                "embedding_provider": "local_onnx",
                "embedding_model": "BAAI/bge-small-zh-v1.5",
                "embedding_max_tokens": 512,
                "embedding_dimension": 512,
                "parsing": {
                    "max_pdf_pages": 1200,
                    "max_chunks_per_doc": 15000,
                    "parse_concurrency": 3,
                    "ocr_suspected_filter": False,
                },
            },
        )
        assert put.status_code == 200, put.text
        updated = put.json()["data"]["parsing"]
        assert updated["max_pdf_pages"] == 1200
        assert updated["max_chunks_per_doc"] == 15000
        assert updated["parse_concurrency"] == 3
        assert updated["ocr_suspected_filter"] is False
        # 持久化到 system_setting，删除环境变量后仍生效
        cfg = parsing_settings.get_parsing_settings(db)
        assert cfg["max_pdf_pages"] == 1200 and cfg["parse_concurrency"] == 3


def test_wp11_rebuild_reports_vector_only_and_queues_fts_repair(env, monkeypatch):
    db, _store, _tmp = env
    scene, base = _scene_base(db)
    uploaded = _upload(db, scene["id"], base["id"])
    ingestion.process_ingest_run(db, TENANT, uploaded["ingest_run_id"])
    asset = assets.sync_document_asset(db, TENANT, scene["id"], uploaded["document_id"])
    for action in ("submit_review", "approve", "publish"):
        assets.add_asset_review(db, TENANT, scene["id"], asset["id"], "ops-1", {
            "action": action, "reason": f"测试 {action}",
        })

    monkeypatch.setattr(keyword_index, "index_collection", lambda *args, **kwargs: False)
    monkeypatch.setattr(keyword_index, "status", lambda _db: {"healthy": False})
    result = ingestion.rebuild_base_index(db, TENANT, scene["id"], base["id"])

    assert result["retrieval_health"] == "degraded"
    assert result["retrieval_mode"] == "vector_only"
    repair_rows = db.query(
        "SELECT status, payload FROM knowledge_index_outbox "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
        "AND operation_key LIKE 'rebuild-fts:%'",
        (TENANT, scene["id"], base["id"]),
    )
    assert repair_rows and repair_rows[0][0] == "pending"
    assert json.loads(repair_rows[0][1])["target"] == "fts"
