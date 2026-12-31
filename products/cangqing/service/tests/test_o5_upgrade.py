"""O5 知识库解析/结构化/Chunker/Embedding/进度升级测试（WP01–WP06）。"""

from __future__ import annotations

import io
import json

import httpx
import pytest

from cangqing_product import knowledge_ingestion as ingestion
from cangqing_product import knowledge_runtime as runtime
from cangqing_product import knowledge_scene_documents as docs
from cangqing_product import knowledge_scenes as scenes
from cangqing_product.knowledge_scenes import O5Error
from cangqing_product.ops import OPS_SESSION_COOKIE, create_ops_account
from cangqing_product.runtime.kernel.knowledge.chunker import chunk_structured_blocks
from cangqing_product.runtime.kernel.knowledge.parsing.engine import parse_docx_structured, parse_structured
from cangqing_product.runtime.kernel.knowledge.parsing.mineru_adapter import (
    normalize_mineru_payload,
    parse_with_mineru,
)
from cangqing_product.runtime.kernel.knowledge.parsing.ocr import OCRLine, OCRResult
from cangqing_product.runtime.kernel.knowledge.parsing.structured import (
    StructuredBlock,
    StructuredDocument,
    structured_from_legacy_blocks,
    structured_to_legacy_blocks,
)
from cangqing_product.runtime.kernel.knowledge.parsing.base import Block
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
    monkeypatch.delenv("CQ_RUNTIME_INPROCESS", raising=False)
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    monkeypatch.delenv("CQ_KB_PDF_ENGINE", raising=False)
    monkeypatch.delenv("CQ_MINERU_SERVICE_URL", raising=False)
    monkeypatch.delenv("CQ_MINERU_COMMAND", raising=False)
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
        model = "legacy-local-embedding-v0"
        dim = 64
        max_tokens = 512
        model_version = "fake-test"
        pooling = "mean"
        query_prefix = ""
        fail_times = 0

        def embed_documents(self, texts):
            if self.fail_times > 0:
                self.fail_times -= 1
                raise RuntimeError("simulated embedding failure")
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
    yield db, store, fake_model
    db.close()


def _scene_base(db):
    scene = scenes.create_scene(db, TENANT, "ops-1", {"scene_key": "s-math", "name": "数学场景"})
    base = scenes.create_base(db, TENANT, "ops-1", scene["id"], {"base_key": "kb", "name": "教材库"})
    return scene, base


def _upload(db, scene_id, base_id, filename="note.md", content="# 函数\n\n函数单调性判断方法。\n", **kwargs):
    return docs.upload_document(
        db, TENANT, "ops-1", scene_id, base_id,
        file_name=filename, raw=content.encode("utf-8"), **kwargs,
    )


# ---------------------------------------------------------------- WP03 统一结构化模型
def test_structured_document_roundtrip_and_legacy_adapter():
    legacy = [
        Block(kind="heading", text="第一章 函数", level=1, heading_path="第一章 函数"),
        Block(kind="text", text="函数单调性的定义。", heading_path="第一章 函数"),
        Block(kind="formula", text="$$f'(x) > 0$$", heading_path="第一章 函数"),
        Block(kind="table", text="x\ty\n1\t2", heading_path="第一章 函数"),
        Block(kind="figure", text="图1 函数图像", asset_reference="asset://abc", heading_path="第一章 函数"),
        Block(kind="caption", text="图1 函数图像", parent_block_id="b5", heading_path="第一章 函数"),
    ]
    doc = structured_from_legacy_blocks(
        legacy, parser_name="pypdf", parser_version="1", title="数学", page_count=3,
    )
    assert any(b.block_type == "formula" for b in doc.blocks)
    payload = doc.to_dict()
    restored = StructuredDocument.from_dict(json.loads(json.dumps(payload, ensure_ascii=False)))
    assert len(restored.blocks) == len(doc.blocks)
    restored_legacy = structured_to_legacy_blocks(restored)
    assert restored_legacy[0].kind == "heading"
    assert restored_legacy[2].kind == "formula"
    assert restored_legacy[4].asset_reference == "asset://abc"
    assert restored.has_content()


# ---------------------------------------------------------------- WP04 教育 Chunker
def test_education_chunker_formula_table_figure_and_roles():
    doc = StructuredDocument(
        parser_name="mineru",
        parser_version="test",
        page_count=5,
        blocks=[
            StructuredBlock(block_id="h1", block_type="heading", content="第一章 函数", chapter_path="第一章 函数", page_number=1, extra={"level": 1}),
            StructuredBlock(block_id="p1", block_type="paragraph", content="函数单调递增的定义：" + "在区间内任取两点。" * 6, chapter_path="第一章 函数", page_number=1),
            StructuredBlock(block_id="f1", block_type="formula", content="$$f'(x)>0$$", chapter_path="第一章 函数", page_number=1, extra={"latex": "f'(x)>0"}),
            StructuredBlock(block_id="t1", block_type="table", content="x\ty\n1\t2\n3\t4", chapter_path="第一章 函数", page_number=2, extra={"table_rows": [["x", "y"], ["1", "2"], ["3", "4"]], "table_index": 1}),
            StructuredBlock(block_id="img1", block_type="figure", content="图内文字", chapter_path="第一章 函数", page_number=2, asset_reference="asset://img1", extra={"ocr_text": "图内文字"}),
            StructuredBlock(block_id="cap1", block_type="caption", content="图1 函数图像", chapter_path="第一章 函数", page_number=2, parent_block_id="img1"),
            StructuredBlock(block_id="h2", block_type="heading", content="例题 1", chapter_path="第一章 函数 > 例题 1", page_number=3, extra={"level": 2}),
            StructuredBlock(block_id="p2", block_type="paragraph", content="求函数 f(x)=x² 的单调区间。", chapter_path="第一章 函数 > 例题 1", page_number=3),
            StructuredBlock(block_id="h3", block_type="heading", content="参考答案", chapter_path="第一章 函数 > 参考答案", page_number=4, extra={"level": 2}),
            StructuredBlock(block_id="p3", block_type="paragraph", content="在 (0,+∞) 上单调递增。", chapter_path="第一章 函数 > 参考答案", page_number=4),
        ],
    )
    chunks, truncated = chunk_structured_blocks(doc)
    assert not truncated and chunks
    formula_chunks = [
        c for c in chunks
        if "$$f'(x)>0$$" in c.text or (c.metadata.get("_source") or {}).get("latex") == "f'(x)>0"
    ]
    assert formula_chunks
    assert formula_chunks[0].metadata["_source"]["has_formula"] is True
    # 公式不截断（与被合并到解释文本一起或独立 formula 块；内容完整保留）
    assert "$$f'(x)>0$$" in formula_chunks[0].text
    tables = [c for c in chunks if c.kind == "table"]
    assert tables and "x\ty" in tables[0].text and tables[0].metadata["_source"]["has_table"] is True
    assert tables[0].metadata["_source"]["row_count"] == 3
    figures = [c for c in chunks if c.kind == "figure"]
    assert figures and "asset://img1" in figures[0].metadata["_source"]["asset_references"]
    assert "图1 函数图像" in figures[0].text
    roles = {c.metadata["_source"]["content_role"] for c in chunks if c.kind == "text"}
    assert "example" in roles and "answer" in roles
    # 例题与答案同属第一章 section_group，便于关联
    example_chunks = [c for c in chunks if c.metadata["_source"]["content_role"] == "example"]
    answer_chunks = [c for c in chunks if c.metadata["_source"]["content_role"] == "answer"]
    assert example_chunks and answer_chunks
    assert example_chunks[0].metadata["_source"]["section_group"].startswith("第一章 函数")
    assert answer_chunks[0].metadata["_source"]["section_group"].startswith("第一章 函数")
    # 页码/章节定位保留
    assert any(c.metadata["_source"].get("page_start") == 1 for c in chunks)


def test_inline_example_answer_roles_without_headings_and_retrieval_page_source():
    """无标题样式的例题/参考答案段落也应识别角色，且不合并同一块。"""
    doc = StructuredDocument(
        parser_name="python-docx",
        blocks=[
            StructuredBlock(block_id="h1", block_type="heading", content="第一章 函数", extra={"level": 1}),
            StructuredBlock(block_id="p0", block_type="paragraph", content="函数单调性的定义。"),
            StructuredBlock(block_id="p1", block_type="paragraph", content="例题 1：求 f(x)=x² 的单调区间。"),
            StructuredBlock(block_id="p2", block_type="paragraph", content="参考答案：在 (0,+∞) 上单调递增。"),
        ],
    )
    chunks, _ = chunk_structured_blocks(doc)
    roles = [c.metadata["_source"]["content_role"] for c in chunks]
    assert "example" in roles and "answer" in roles
    for chunk in chunks:
        role = chunk.metadata["_source"]["content_role"]
        if role == "example":
            assert "参考答案" not in chunk.text
        if role == "answer":
            assert "例题" not in chunk.text


# ---------------------------------------------------------------- WP02 DOCX 图片与 OCR
def test_docx_structured_extracts_images_ocr_and_caption(monkeypatch):
    from docx import Document
    from PIL import Image
    import cangqing_product.runtime.kernel.knowledge.parsing.ocr as ocr_mod

    from PIL import ImageDraw

    png = io.BytesIO()
    img = Image.new("RGB", (240, 120), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    # WP11：DOCX 图片先做疑似文字筛选（空白图会被跳过），此处构造含文字/线条的图片
    for y in range(12, 112, 14):
        draw.line((8, y, 232, y), fill=(20, 20, 20), width=2)
    draw.text((16, 40), "F = ma", fill=(0, 0, 0))
    img.save(png, format="PNG")
    png.seek(0)
    document = Document()
    document.add_heading("第一章 力学", level=1)
    document.add_paragraph("牛顿第一定律说明物体保持匀速直线运动。")
    document.add_picture(png)
    document.add_paragraph("图1 小车受力示意图")
    buf = io.BytesIO()
    document.save(buf)
    raw = buf.getvalue()

    monkeypatch.setenv("CQ_KB_OCR_IMAGES", "1")  # DOCX 内嵌图片 OCR 默认关闭，显式开启验证
    monkeypatch.setattr(ocr_mod, "ocr_available", lambda: True)
    monkeypatch.setattr(
        ocr_mod, "recognize_image",
        lambda data, mime="image/png": OCRResult(
            text="F = ma", lines=[OCRLine(text="F = ma", confidence=0.9, bbox=[1, 2, 3, 4])], confidence=0.9,
        ),
    )
    saved: list[dict] = []

    def saver(data: bytes, file_name: str, mime: str) -> dict:
        record = {
            "asset_id": f"a{len(saved) + 1}", "file_name": file_name, "mime_type": mime,
            "size": len(data), "sha256": "x" * 64, "storage_backend": "local", "blob_key": f"k{len(saved) + 1}",
        }
        saved.append(record)
        return record

    doc = parse_docx_structured(raw, asset_saver=saver)
    figures = [b for b in doc.blocks if b.block_type == "figure"]
    assert figures and len(saved) == 1
    assert figures[0].asset_reference.startswith("asset://")
    assert "F = ma" in figures[0].content
    assert figures[0].extra.get("ocr_text") == "F = ma"
    captions = [b for b in doc.blocks if b.block_type == "caption"]
    assert captions and captions[0].parent_block_id == figures[0].block_id
    assert "asset://" in doc.assets[figures[0].asset_reference.split("asset://", 1)[1]]["blob_key"] or doc.assets
    chunks, _ = chunk_structured_blocks(doc)
    fig_chunks = [c for c in chunks if c.kind == "figure"]
    assert fig_chunks and "图1 小车受力示意图" in fig_chunks[0].text
    assert fig_chunks[0].metadata["_source"]["asset_references"]


# ---------------------------------------------------------------- WP01 MinerU 适配器
def test_mineru_adapter_normalization_and_http_service(monkeypatch):
    payload = {
        "title": "化学教材",
        "parser_version": "mineru-test",
        "page_count": 2,
        "blocks": [
            {"type": "title", "text": "第一章 物质", "page_idx": 0, "bbox": [1, 2, 30, 40], "level": 1},
            {"type": "text", "text": "物质由分子构成。", "page_idx": 0},
            {"type": "interline_equation", "latex": "H_2O", "page_idx": 1},
            {"type": "table", "table_rows": [["元素", "符号"], ["氢", "H"]], "page_idx": 1},
        ],
        "warnings": ["demo"],
    }
    doc = normalize_mineru_payload(payload, filename="chem.pdf")
    types = [b.block_type for b in doc.blocks]
    assert types == ["heading", "paragraph", "formula", "table"]
    assert doc.blocks[0].page_number == 1 and doc.blocks[2].page_number == 2
    assert doc.blocks[2].extra.get("latex") == "H_2O"
    assert doc.blocks[3].extra.get("table_rows")

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    monkeypatch.setenv("CQ_MINERU_SERVICE_URL", "http://mineru.local")
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Resp())
    parsed = parse_with_mineru("chem.pdf", b"%PDF-1.4 demo")
    assert parsed.parser_name == "mineru"
    assert len(parsed.blocks) == 4


# ---------------------------------------------------------------- WP01 扫描 PDF 真实 OCR
def test_scanned_pdf_real_ocr_extracts_text(tmp_path, monkeypatch):
    from PIL import Image, ImageDraw
    import cangqing_product.runtime.kernel.knowledge.parsing.ocr as ocr_mod

    if not ocr_mod.ocr_available():
        pytest.skip("OCR 引擎不可用")
    img = Image.new("RGB", (760, 240), "white")
    draw = ImageDraw.Draw(img)
    try:
        from PIL import ImageFont

        font = ImageFont.truetype(r"C:\Windows\Fonts\msyh.ttc", 44)
    except Exception:
        pytest.skip("缺少中文字体，跳过真实扫描 OCR 集成测试")
    draw.text((30, 50), "第一章 函数单调性", fill="black", font=font)
    draw.text((30, 140), "单调递增与单调递减", fill="black", font=font)
    pdf = io.BytesIO()
    img.save(pdf, format="PDF")
    monkeypatch.setenv("CQ_KB_PDF_ENGINE", "auto")
    doc = parse_structured("scan.pdf", pdf.getvalue())
    assert doc.parser_name in ("rapidocr", "pypdf+rapidocr")
    assert doc.page_count == 1
    text = doc.full_text()
    assert "函数" in text or "单调" in text
    assert any(b.confidence is not None for b in doc.blocks)


# ---------------------------------------------------------------- WP05 Embedding 预设与 query 前缀
def test_embedding_presets_and_query_prefix(monkeypatch, tmp_path):
    import cangqing_product.runtime.kernel.llm.embeddings as emb_mod

    preset = emb_mod.get_model_preset("BAAI/bge-small-zh-v1.5")
    assert preset["dimension"] == 512 and preset["pooling"] == "cls"
    model = emb_mod.LocalOnnxEmbedding(
        tmp_path / "model", model="BAAI/bge-small-zh-v1.5",
    )
    assert model.dim == 512 and model.pooling == "cls"
    captured: list[str] = []

    def fake_raw(texts):
        captured.extend(texts)
        return [[0.1] * 512 for _ in texts]

    model._embed_raw = fake_raw  # type: ignore[method-assign]
    model.embed_documents(["正文"])
    model.embed_query(["问题"])
    assert captured[0] == "正文"
    assert captured[1].startswith("为这个句子生成表示以用于检索相关文章：")


def test_retrieval_settings_new_embedding_fields_preserved(env):
    db, _store, _model = env
    from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore

    store = RetrievalSettingsStore(db)
    saved = store.save(
        embedding_provider="local_onnx",
        embedding_model="BAAI/bge-small-zh-v1.5",
        embedding_max_tokens=512,
        embedding_dimension=512,
        embedding_pooling="cls",
        embedding_query_prefix="为这个句子生成表示以用于检索相关文章：",
        embedding_model_version="bge-small-zh-v1.5",
    )
    emb = saved["embedding"]
    assert emb["model"] == "BAAI/bge-small-zh-v1.5"
    assert emb["dimension"] == 512 and emb["pooling"] == "cls"
    assert emb["model_version"] == "bge-small-zh-v1.5"
    assert any(p["id"] == "BAAI/bge-small-zh-v1.5" for p in emb["model_presets"])
    # 兼容旧调用（未传新字段）不丢失默认值
    saved2 = store.save(embedding_provider="local_onnx", embedding_model="legacy-local-embedding-v0")
    assert saved2["embedding"]["max_tokens"] == 512


# ---------------------------------------------------------------- WP06 进度、断点恢复与模型一致性
def test_pipeline_progress_and_resume_skips_completed_stages(env, monkeypatch):
    db, _store, fake_model = env
    from cangqing_product.runtime.kernel.knowledge.parsing import engine as parse_engine

    scene, base = _scene_base(db)
    calls = {"parse": 0}

    def fake_parse(filename, raw, *, asset_saver=None, progress_cb=None):
        calls["parse"] += 1
        if progress_cb:
            progress_cb("page_detect", 0, 5)
            progress_cb("ocr", 2, 5)
            progress_cb("structuring", 5, 5)
        return StructuredDocument(
            title="数学",
            parser_name="fake",
            parser_version="test",
            page_count=5,
            blocks=[
                StructuredBlock(block_id="h1", block_type="heading", content="第一章 函数", chapter_path="第一章 函数", page_number=1, extra={"level": 1}),
                StructuredBlock(block_id="p1", block_type="paragraph", content="函数单调性的定义与判断方法。", chapter_path="第一章 函数", page_number=1),
            ],
        )

    monkeypatch.setattr(parse_engine, "parse_structured", fake_parse)
    up = _upload(db, scene["id"], base["id"])
    fake_model.fail_times = 1
    with pytest.raises(RuntimeError):
        ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    run1 = docs.get_ingest_run(db, TENANT, up["ingest_run_id"])
    assert run1 and run1["status"] == "failed" and run1["error_code"] in (
        "KNOWLEDGE_INDEX_UNAVAILABLE", "KNOWLEDGE_EMBEDDING_FAILED",
    )
    assert run1["total_pages"] == 5 and run1["processed_pages"] >= 2
    assert run1["structured_ref"]
    # 断点重试：新 run 复用结构化产物与分片，不再执行解析
    retry = docs.retry_document(
        db, TENANT, "ops-1", scene["id"], base["id"], up["document_id"],
        idempotency_key="retry-key-0001",
    )
    outcome = ingestion.process_ingest_run(db, TENANT, retry["ingest_run_id"])
    assert outcome["status"] == "succeeded"
    assert calls["parse"] == 1
    run2 = docs.get_ingest_run(db, TENANT, retry["ingest_run_id"])
    assert run2 and run2["status"] == "succeeded"
    assert run2["chunk_count"] > 0 and run2["embedding_count"] == run2["chunk_count"]
    assert run2["vector_indexed_count"] == run2["chunk_count"]
    assert run2["embedding_profile"]
    assert run2["structured_ref"]
    # 切片未重复
    count = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
        (TENANT, up["version_id"]),
    )[0][0])
    assert count == run2["chunk_count"]
    # 结构化元数据进入 chunk metadata 与切片 API
    meta_row = db.query(
        "SELECT metadata FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=? LIMIT 1",
        (TENANT, up["version_id"]),
    )[0][0]
    meta = json.loads(meta_row)
    assert "_source" in meta and meta["_source"]["page_start"] == 1


def test_embedding_mismatch_guard_and_rebuild_cleans_old_index(env, monkeypatch):
    db, store, _fake = env
    scene, base = _scene_base(db)
    up = _upload(db, scene["id"], base["id"])
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    assert outcome["status"] == "succeeded"
    base_row = scenes.require_base(db, TENANT, scene["id"], base["id"])
    original_profile = base_row["index_embedding_profile"]
    original_collection = base_row["index_collection"] or base["id"]
    assert original_profile
    # 模拟切换模型后：未重建前禁止混入新向量，且检索/健康给出明确原因
    db.execute(
        "UPDATE knowledge_base SET index_embedding_profile = 'legacy:old-model:384' "
        "WHERE id = ? AND tenant_id = ?",
        (base["id"], TENANT),
    )
    up2 = _upload(db, scene["id"], base["id"], filename="note2.md", content="# 导数\n\n导数的几何意义。\n")
    outcome2 = ingestion.process_ingest_run(db, TENANT, up2["ingest_run_id"])
    assert outcome2["status"] == "failed"
    run2 = docs.get_ingest_run(db, TENANT, up2["ingest_run_id"])
    assert run2 and run2["error_code"] == "KNOWLEDGE_EMBEDDING_MISMATCH"
    with pytest.raises(O5Error) as ei:
        runtime.search_kb(db, TENANT, scene["id"], base["id"], "函数")
    assert ei.value.code == "KNOWLEDGE_EMBEDDING_MISMATCH"
    health = runtime.compute_base_health(db, TENANT, scene["id"], base["id"])
    assert health["retrieval_health"] == "unavailable"
    assert health["reason"] == "embedding_profile_mismatch"
    # 临时集合无法读取验证时，必须保留旧索引且不能切换。
    original_search = store.search
    monkeypatch.setattr(store, "search", lambda *args, **kwargs: [])
    with pytest.raises(O5Error) as validation_error:
        ingestion.rebuild_base_index(db, TENANT, scene["id"], base["id"])
    assert validation_error.value.code == "KNOWLEDGE_INDEX_VALIDATION_FAILED"
    unchanged = scenes.require_base(db, TENANT, scene["id"], base["id"])
    assert unchanged["index_collection"] == original_collection
    assert unchanged["index_embedding_profile"] == "legacy:old-model:384"
    assert original_collection in store._collections
    monkeypatch.setattr(store, "search", original_search)
    # WP11：新集合读取验证成功后切换，并立即清理旧 collection 与 previous 指针。
    rebuilt = ingestion.rebuild_base_index(db, TENANT, scene["id"], base["id"])
    assert rebuilt["chunk_count"] >= 1
    assert rebuilt["embedding_profile"] == original_profile
    assert rebuilt["old_index_cleaned"] is True
    assert rebuilt["old_collection"] == original_collection
    after = scenes.require_base(db, TENANT, scene["id"], base["id"])
    assert after["previous_index_collection"] == ""
    assert after["previous_embedding_profile"] == ""
    assert after["index_embedding_profile"] == original_profile
    assert after["index_collection"] != original_collection
    assert original_collection not in store._collections or not store._collections.get(original_collection)
    # 旧索引已清理：不再支持回退
    with pytest.raises(O5Error) as rb:
        ingestion.rollback_base_index(db, TENANT, scene["id"], base["id"])
    assert rb.value.code == "KNOWLEDGE_INDEX_ROLLBACK_UNAVAILABLE"


@pytest.mark.asyncio
async def test_embedding_config_api_and_parser_status(env):
    from cangqing_product.bff import create_app

    db, _store, _fake = env
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops.local"
    ) as client:
        login = await client.post(
            "/api/ops/auth/login", json={"username": "opsadmin", "password": PASSWORD},
        )
        assert login.status_code == 200 and OPS_SESSION_COOKIE in client.cookies
        got = await client.get("/api/ops/knowledge/embedding-config")
        assert got.status_code == 200, got.text
        data = got.json()["data"]
        assert "embedding" in data and "current_profile" in data
        assert any(p["id"] == "BAAI/bge-small-zh-v1.5" for p in data["embedding"]["model_presets"])
        assert data["parser"]["ocr"]["available"] is True
        assert "mineru" in data["parser"] and "pdf_engine" in data["parser"]
        put = await client.put(
            "/api/ops/knowledge/embedding-config",
            json={
                "embedding_provider": "local_onnx",
                "embedding_model": "BAAI/bge-small-zh-v1.5",
                "embedding_max_tokens": 512,
                "embedding_dimension": 512,
                "embedding_pooling": "cls",
                "embedding_query_prefix": "为这个句子生成表示以用于检索相关文章：",
                "embedding_model_version": "bge-small-zh-v1.5",
            },
        )
        assert put.status_code == 200, put.text
        emb = put.json()["data"]["embedding"]
        assert emb["model"] == "BAAI/bge-small-zh-v1.5"
        assert emb["dimension"] == 512
