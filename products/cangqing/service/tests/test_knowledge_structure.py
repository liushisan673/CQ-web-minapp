"""结构切片 + 大附件自动入库 + 读取拦截回归。"""

from __future__ import annotations

import io

import pytest

from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
from cangqing_product.runtime.kernel.knowledge.chunker import (
    ChunkConfig,
    chunk_blocks,
    chunk_blocks_ex,
    split_long_text,
)
from cangqing_product.runtime.kernel.knowledge.ingest import (
    auto_ingest_threshold_bytes,
    parse_attachment_paths,
    prepare_message,
)
from cangqing_product.runtime.kernel.knowledge.parsing import Block, parse_content, parse_file
from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.builtin_tools import _kb_search, build_builtin_tools
from cangqing_product.runtime.storage.db import Database

MD_DOC = """# 采购合同

## 付款条款

甲方应在验收后三十日内支付预付款。

### 3.2 逾期

逾期按日千分之五支付违约金。

## 付款计划

| 节点 | 比例 |
|---|---|
| 预付 | 30% |
| 验收 | 70% |
"""


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_FTS_PATH", raising=False)
    monkeypatch.setenv("CQ_KB_AUTO_INGEST_MB", "0.01")
    monkeypatch.setenv("CQ_KB_CHUNK_TARGET_CHARS", "300")
    monkeypatch.setenv("CQ_KB_CHUNK_MAX_CHARS", "500")
    monkeypatch.setenv("CQ_KB_CHUNK_MIN_CHARS", "40")
    monkeypatch.setenv("CQ_KB_CHUNK_OVERLAP_CHARS", "40")
    monkeypatch.setenv("CQ_KB_TABLE_ROWS_PER_CHUNK", "2")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_LLM_PROVIDER", "mock")
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack", "1.0.0", "active", "{}"),
    )
    return database


@pytest.fixture(autouse=True)
def _fake_embeddings(monkeypatch):
    """结构切片/入库回归使用轻量 384 维假嵌入，避免加载大模型拖慢测试。"""

    def fake_embed_texts(texts, db=None):
        out = []
        for text in texts:
            vec = [0.0] * 384
            for index, byte in enumerate(str(text).encode("utf-8")):
                vec[(index * 31 + byte) % 384] += 1.0
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            out.append([v / norm for v in vec])
        return out

    import cangqing_product.runtime.kernel.llm.embeddings as embeddings_module

    monkeypatch.setattr(embeddings_module, "embed_texts", fake_embed_texts)
    monkeypatch.setattr(
        embeddings_module,
        "embed_one",
        lambda text, db=None: fake_embed_texts([text], db=db)[0],
    )


def _seed_project(db: Database) -> tuple[ProjectStore, str]:
    store = ProjectStore(db)
    project = store.create(name="测试项目", employee_id="emp-1", owner_id="dev")
    return store, str(project["id"])


def test_markdown_chunks_follow_headings_and_tables(db):
    parsed = parse_content("合同.md", MD_DOC)
    chunks = chunk_blocks(parsed.blocks)

    assert all(chunk.kind != "heading" for chunk in chunks)
    text_chunks = [chunk for chunk in chunks if chunk.kind == "text"]
    assert any("付款条款" in chunk.heading_path for chunk in text_chunks)
    assert any("3.2 逾期" in chunk.heading_path for chunk in text_chunks)

    tables = [chunk for chunk in chunks if chunk.kind == "table"]
    assert len(tables) == 1
    assert tables[0].text.splitlines()[0] == "| 节点 | 比例 |"
    assert "付款计划" in tables[0].heading_path


def test_table_split_repeats_header(db):
    rows = "\n".join(f"| {index} | v{index} |" for index in range(6))
    parsed = parse_content("表格.md", f"| 列A | 列B |\n|---|---|\n{rows}\n")
    cfg = ChunkConfig(
        target_chars=900, max_chars=1500, min_chars=10,
        overlap_chars=20, table_rows_per_chunk=2, max_chunks=100,
    )
    chunks = chunk_blocks(parsed.blocks, cfg)

    tables = [chunk for chunk in chunks if chunk.kind == "table"]
    assert len(tables) == 3
    assert all(chunk.text.splitlines()[0] == "| 列A | 列B |" for chunk in tables)
    assert all("数据行" in chunk.locator for chunk in tables)


def test_long_paragraph_splits_on_sentence_boundary():
    cfg = ChunkConfig(
        target_chars=100, max_chars=120, min_chars=10,
        overlap_chars=20, table_rows_per_chunk=5, max_chunks=100,
    )
    pieces = split_long_text("甲方应支付预付款。" * 60, cfg)

    assert len(pieces) > 1
    assert all(len(piece) <= cfg.max_chars for piece in pieces)
    assert all(piece.endswith("。") for piece in pieces)


def test_docx_uses_heading_styles_and_tables():
    from docx import Document

    document = Document()
    document.add_heading("合同正文", level=1)
    document.add_heading("付款条款", level=2)
    document.add_paragraph("验收后三十日内支付。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "节点"
    table.cell(0, 1).text = "比例"
    table.cell(1, 0).text = "预付"
    table.cell(1, 1).text = "30%"
    buffer = io.BytesIO()
    document.save(buffer)

    parsed = parse_file("合同.docx", buffer.getvalue())

    headings = [block.text for block in parsed.blocks if block.kind == "heading"]
    assert headings == ["合同正文", "付款条款"]
    text_block = next(block for block in parsed.blocks if block.kind == "text")
    assert text_block.heading_path == "合同正文 > 付款条款"
    assert any(block.kind == "table" for block in parsed.blocks)


def test_parse_attachment_paths_from_message():
    message = "看下附件\n\n[已上传附件]\n- 合同.pdf\n- 目录/报价.xlsx\n\n其他说明"
    assert parse_attachment_paths(message) == ["合同.pdf", "目录/报价.xlsx"]
    assert parse_attachment_paths("无附件") == []


def test_threshold_reads_environment(db):
    assert auto_ingest_threshold_bytes() == int(0.01 * 1024 * 1024)


def test_large_attachment_ingested_searchable_and_deduped(db):
    store, project_id = _seed_project(db)
    body = "第一章 付款条款\n\n" + (
        "甲方应在验收后三十日内支付预付款百分之三十。\n\n" * 400
    )
    store.save_file(project_id, "付款说明.txt", body.encode("utf-8"), "text/plain")

    message = "看下这份文件\n\n[已上传附件]\n- 付款说明.txt"
    annotated, results = prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id, message=message,
    )

    assert results and results[0]["ok"] is True
    assert results[0]["chunks"] > 1
    assert "[知识库附件说明]" in annotated and "kb.search" in annotated

    knowledge = KnowledgeStore(db)
    documents = knowledge.list_documents("emp-1")
    assert len(documents) == 1
    assert documents[0]["source"] == "project_file"
    assert documents[0]["chunk_count"] == results[0]["chunks"]

    hits = knowledge.search("emp-1", "预付款", top_k=3)
    assert hits
    top = hits[0]
    assert top["file"] == "付款说明.txt"
    assert top["doc_id"] == documents[0]["id"]
    assert "付款" in top["heading_path"]
    assert top["text"]

    read = knowledge.read_chunks(
        "emp-1", doc_id=documents[0]["id"], start=0, limit=2
    )
    assert read["text"] and read["total_chunks"] == documents[0]["chunk_count"]
    assert read["next_chunk"] == 2

    annotated_again, results_again = prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id, message=message,
    )
    assert results_again and results_again[0]["reused"] is True
    assert len(knowledge.list_documents("emp-1")) == 1


def test_small_attachment_is_not_ingested(db):
    store, project_id = _seed_project(db)
    store.save_file(project_id, "note.txt", b"short note", "text/plain")

    message = "[已上传附件]\n- note.txt"
    annotated, results = prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id, message=message,
    )

    assert results == []
    assert annotated == message
    assert KnowledgeStore(db).list_documents("emp-1") == []


@pytest.mark.asyncio
async def test_ingested_attachment_blocks_read_and_mounts_kb_tools(db):
    store, project_id = _seed_project(db)
    body = "第1条 付款\n\n" + ("甲方应在验收后三十日内支付预付款。\n\n" * 400)
    store.save_file(project_id, "付款说明.txt", body.encode("utf-8"), "text/plain")

    prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id,
        message="[已上传附件]\n- 付款说明.txt",
    )
    session = store.create_session(project_id, "dev")

    specs, fns = await build_builtin_tools(
        db, "emp-1", [], session_id=session["session_id"]
    )
    names = {spec.name for spec in specs}
    assert "kb.search" in names and "kb.read" in names

    blocked = await fns["project.read_file"](
        ToolCall(id="t1", name="project.read_file", args={"path": "付款说明.txt"})
    )
    assert "知识库" in blocked["error"]
    assert blocked["doc_id"]

    listed = await fns["project.list_files"](
        ToolCall(id="t2", name="project.list_files", args={})
    )
    target = next(item for item in listed["files"] if item["path"] == "付款说明.txt")
    assert target["ingested"] is True
    assert target["chunks"] > 1

    hit = await fns["kb.search"](
        ToolCall(id="t3", name="kb.search", args={"query": "预付款", "top_k": 2})
    )
    assert hit and hit[0]["file"] == "付款说明.txt"


def test_legacy_whole_doc_gets_chunked_on_rebuild(db, monkeypatch):
    from cangqing_product.runtime.kernel import knowledge as knowledge_module

    knowledge = KnowledgeStore(db)
    doc = knowledge.add_document(
        "emp-1", "faq.md", "# 保密\n\n保密期限为三年。", source="upload"
    )
    assert "chunk_count" not in doc
    assert knowledge.list_chunks(doc["id"]) == []

    calls: list[tuple] = []

    class FakeVectorStore:
        backend = "fake"

        def delete_collection(self, collection):
            calls.append(("delete", collection))

        def upsert(self, collection, ids, vectors, payloads):
            calls.append(("upsert", ids, payloads[0]))
            return len(ids)

    monkeypatch.setattr(
        knowledge_module, "get_vector_store", lambda **kwargs: FakeVectorStore()
    )
    assert knowledge.rebuild_vectors("emp-1") == 1
    chunks = knowledge.list_chunks(doc["id"])
    assert chunks and chunks[0]["heading_path"].startswith("保密")
    assert calls[0] == ("delete", "emp-1")
    assert calls[1][1] == [chunk["id"] for chunk in chunks]
    assert calls[1][2]["chunk"] == 0
    assert calls[1][2]["doc_id"] == doc["id"]


def test_ingest_failure_records_failed_and_is_retryable(db, monkeypatch):
    import cangqing_product.runtime.kernel.llm.embeddings as embeddings_module

    store, project_id = _seed_project(db)
    body = "第一章 付款\n\n" + ("甲方应支付预付款。\n\n" * 400)
    store.save_file(project_id, "付款说明.txt", body.encode("utf-8"), "text/plain")
    original_embed = embeddings_module.embed_texts
    monkeypatch.setattr(
        embeddings_module,
        "embed_texts",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("embed down")),
    )

    annotated, results = prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id, message="[已上传附件]\n- 付款说明.txt",
    )
    assert results and results[0]["ok"] is False
    assert "自动入库失败" in annotated

    knowledge = KnowledgeStore(db)
    record = knowledge.find_project_document("emp-1", project_id, "付款说明.txt")
    assert record is not None
    assert record["ingest_status"] == "failed"
    assert record["chunk_count"] == 0
    assert knowledge.list_chunks(record["id"]) == []
    assert knowledge.list_documents("emp-1") == []
    assert knowledge.find_ingested_attachments(project_id) == {}

    monkeypatch.setattr(embeddings_module, "embed_texts", original_embed)
    _, retried = prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id, message="[已上传附件]\n- 付款说明.txt",
    )
    assert retried and retried[0]["ok"] is True
    record = knowledge.find_project_document("emp-1", project_id, "付款说明.txt")
    assert record is not None and record["ingest_status"] == "ready"
    assert record["chunk_count"] > 1
    states = knowledge.find_project_document_states(project_id)
    assert states["付款说明.txt"]["ingest_status"] == "ready"


def test_project_file_delete_and_overwrite_clear_kb(db):
    store, project_id = _seed_project(db)
    body = "第一章 付款\n\n" + ("甲方应支付预付款。\n\n" * 400)
    message = "[已上传附件]\n- 付款说明.txt"
    store.save_file(project_id, "付款说明.txt", body.encode("utf-8"), "text/plain")
    prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id, message=message,
    )
    knowledge = KnowledgeStore(db)
    assert knowledge.find_ingested_attachments(project_id).get("付款说明.txt")

    store.delete_file(project_id, "付款说明.txt")
    assert knowledge.list_documents("emp-1") == []
    assert knowledge.find_ingested_attachments(project_id) == {}

    store.save_file(project_id, "付款说明.txt", body.encode("utf-8"), "text/plain")
    prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id, message=message,
    )
    assert knowledge.list_documents("emp-1")
    # 覆盖同名文件同样清理旧切片
    store.save_file(
        project_id, "付款说明.txt", (body + "\n补充条款。").encode("utf-8"), "text/plain"
    )
    assert knowledge.list_documents("emp-1") == []


def test_oversized_table_row_split_within_limit():
    giant_row = "| " + " | ".join("值" * 20 for _ in range(30)) + " |"
    md = f"| 列A | 列B |\n|---|---|\n{giant_row}\n"
    parsed = parse_content("宽表.md", md)
    cfg = ChunkConfig(
        target_chars=120, max_chars=120, min_chars=10,
        overlap_chars=10, table_rows_per_chunk=40, max_chunks=100,
    )
    chunks = chunk_blocks(parsed.blocks, cfg)
    tables = [chunk for chunk in chunks if chunk.kind == "table"]
    assert len(tables) > 1
    assert all(len(chunk.text) <= cfg.max_chars for chunk in tables)
    assert all(chunk.text.startswith("| 列A | 列B |") for chunk in tables)


def test_chunk_limit_marks_truncated():
    blocks = [Block(kind="text", text=f"段落{index}。" * 10) for index in range(5)]
    cfg = ChunkConfig(
        target_chars=30, max_chars=40, min_chars=5,
        overlap_chars=5, table_rows_per_chunk=5, max_chunks=1,
    )
    chunks, truncated = chunk_blocks_ex(blocks, cfg)
    assert truncated is True
    assert len(chunks) == 1


@pytest.mark.asyncio
async def test_kb_search_budget_and_dedupe(db):
    store, project_id = _seed_project(db)
    body = "第一章 付款\n\n" + ("甲方应支付预付款。\n\n" * 400)
    store.save_file(project_id, "付款说明.txt", body.encode("utf-8"), "text/plain")
    prepare_message(
        db, tenant_id="default", employee_id="emp-1",
        project_id=project_id, message="[已上传附件]\n- 付款说明.txt",
    )

    state = {"budget": 100, "used": 0, "seen": set()}
    first = await _kb_search(
        db, "emp-1",
        ToolCall(id="s1", name="kb.search", args={"query": "预付款", "top_k": 2}),
        state,
    )
    assert any(item.get("text") for item in first)
    assert state["used"] <= 100
    assert any(item.get("note") for item in first)

    state2 = {"budget": 5000, "used": 0, "seen": set()}
    await _kb_search(
        db, "emp-1",
        ToolCall(id="s2", name="kb.search", args={"query": "预付款", "top_k": 2}),
        state2,
    )
    repeated = await _kb_search(
        db, "emp-1",
        ToolCall(id="s3", name="kb.search", args={"query": "预付款", "top_k": 2}),
        state2,
    )
    keyed = [
        item for item in repeated
        if item.get("doc_id") and item.get("chunk") is not None
    ]
    assert keyed and all(item.get("already_returned") for item in keyed)
