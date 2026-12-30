"""知识库本地兜底：关键词索引、混合检索 RRF、可选重排与索引同步。"""

from __future__ import annotations

import json

import pytest

from cangqing_product.runtime.kernel.knowledge import (
    KnowledgeStore,
    keyword_index,
    reranker,
    rrf_fuse,
)
from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_LLM_PROVIDER", "mock")
    monkeypatch.delenv("CQ_KB_FTS_PATH", raising=False)
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.setenv("CQ_KB_AUTO_INGEST_MB", "0.01")
    monkeypatch.setenv("CQ_KB_CHUNK_TARGET_CHARS", "300")
    monkeypatch.setenv("CQ_KB_CHUNK_MAX_CHARS", "500")
    monkeypatch.setenv("CQ_KB_CHUNK_MIN_CHARS", "40")
    monkeypatch.setenv("CQ_KB_CHUNK_OVERLAP_CHARS", "40")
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
    """测试使用轻量 384 维假嵌入，避免每个用例加载 90MB ONNX 模型；
    真实模型端到端用例见 test_local_onnx_embedding.py。"""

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


def _hit(entry_id: str, text: str) -> dict:
    return {
        "id": entry_id,
        "score": 0.5,
        "file": "a.md",
        "doc_id": entry_id.split(":")[0],
        "chunk": 0,
        "kind": "text",
        "heading_path": "",
        "locator": "",
        "text": text,
        "total_chars": len(text),
    }


def test_keyword_tokenize_chinese_bigram_and_words():
    assert (
        keyword_index.tokenize("退款政策 Hybrid Retrieval")
        == "hybrid retrieval 退款 款政 政策"
    )
    assert keyword_index.tokenize("退") == "退"


def test_keyword_index_chinese_recall_and_collection_isolation(db):
    keyword_index.index_document(
        db,
        "emp-a",
        "d1",
        [
            {
                "entry_id": "d1:0",
                "doc_id": "d1",
                "chunk_index": 0,
                "filename": "policy.md",
                "kind": "text",
                "heading_path": "退款",
                "locator": "",
                "content": "退款政策：七天无理由退款，请联系客服。",
            },
            {
                "entry_id": "d1:1",
                "doc_id": "d1",
                "chunk_index": 1,
                "filename": "policy.md",
                "kind": "text",
                "heading_path": "发货",
                "locator": "",
                "content": "发货时间：48 小时内发货。",
            },
        ],
    )
    keyword_index.index_document(
        db,
        "emp-b",
        "d9",
        [
            {
                "entry_id": "d9",
                "doc_id": "d9",
                "chunk_index": None,
                "filename": "faq.md",
                "kind": "text",
                "heading_path": "",
                "locator": "",
                "content": "退款到账需要三个工作日。",
            }
        ],
    )
    try:
        results = keyword_index.search(db, "emp-a", "退款", top_k=5)
        assert [r["entry_id"] for r in results] == ["d1:0"]
        assert results[0]["chunk_index"] == 0
        scoped = keyword_index.search(db, "emp-b", "退款", top_k=5)
        assert [r["doc_id"] for r in scoped] == ["d9"]
        assert scoped[0]["chunk_index"] is None
        assert keyword_index.search(db, "emp-a", "   ") == []
        keyword_index.delete_document(db, "emp-a", "d1")
        assert keyword_index.search(db, "emp-a", "退款") == []
    finally:
        keyword_index.delete_collection(db, "emp-a")
        keyword_index.delete_collection(db, "emp-b")


def test_rrf_fuse_prefers_both_channels():
    vector = [
        {"id": "d1:1", "text": "B", "score": 0.9},
        {"id": "d1:0", "text": "A", "score": 0.8},
    ]
    keyword = [
        {"id": "d2:0", "text": "C", "score": 1.5},
        {"id": "d1:1", "text": "B", "score": 1.0},
    ]

    fused = rrf_fuse(vector, keyword, 3)

    assert [f["text"] for f in fused] == ["B", "C", "A"]
    assert len(fused) == 3
    assert fused[0]["score"] == 0.9919
    assert fused[1]["score"] == 0.5
    assert fused[2]["score"] == 0.4919


def test_hybrid_search_fuses_vector_and_keyword(db, monkeypatch):
    store = KnowledgeStore(db)

    def fake_vector(self, store, collection, query, top_k, max_chars):
        assert top_k >= 10
        return [_hit("d1:0", "向量命中")]

    def fake_keyword(db_, collection, query, top_k, max_chars):
        assert top_k >= 10
        return [_hit("d2:0", "关键词命中")]

    monkeypatch.setattr(KnowledgeStore, "_search_vector", fake_vector)
    monkeypatch.setattr(KnowledgeStore, "_search_keyword", staticmethod(fake_keyword))

    trace: dict = {}
    results = store.search("emp-1", "退款", top_k=2, trace=trace)
    assert {r["id"] for r in results} == {"d1:0", "d2:0"}
    assert all(r["score"] == 0.5 for r in results)
    assert trace["strategy"] == "hybrid"
    assert trace["vector_hits"] == 1 and trace["keyword_hits"] == 1
    assert trace["fused_hits"] == 2 and trace["returned"] == 2
    assert trace["elapsed_ms"] >= 0


def test_hybrid_search_falls_back_to_vector_when_keyword_fails(db, monkeypatch):
    store = KnowledgeStore(db)

    def fake_vector(self, store, collection, query, top_k, max_chars):
        return [_hit("d1:0", "向量命中")]

    def broken_keyword(*args, **kwargs):
        raise RuntimeError("fts unavailable")

    monkeypatch.setattr(KnowledgeStore, "_search_vector", fake_vector)
    monkeypatch.setattr(KnowledgeStore, "_search_keyword", staticmethod(broken_keyword))

    trace: dict = {}
    results = store.search("emp-1", "问题", top_k=1, trace=trace)
    assert len(results) == 1
    assert results[0]["id"] == "d1:0"
    assert results[0]["score"] == 0.5
    assert trace["strategy"] == "vector"
    assert trace["reason"] == "keyword_error"
    assert trace["returned"] == 1


def test_hybrid_search_falls_back_to_keyword_when_vector_fails(db, monkeypatch):
    store = KnowledgeStore(db)

    def broken_vector(*args, **kwargs):
        raise RuntimeError("vector down")

    def fake_keyword(db_, collection, query, top_k, max_chars):
        return [_hit("d2:0", "关键词命中")]

    monkeypatch.setattr(KnowledgeStore, "_search_vector", broken_vector)
    monkeypatch.setattr(KnowledgeStore, "_search_keyword", staticmethod(fake_keyword))

    trace: dict = {}
    results = store.search("emp-1", "问题", top_k=2, trace=trace)
    assert [r["id"] for r in results] == ["d2:0"]
    assert trace["strategy"] == "keyword"
    assert trace["reason"] == "vector_error"


def test_hybrid_search_raises_when_both_paths_fail(db, monkeypatch):
    store = KnowledgeStore(db)

    def broken_vector(*args, **kwargs):
        raise RuntimeError("vector down")

    def broken_keyword(*args, **kwargs):
        raise RuntimeError("fts down")

    monkeypatch.setattr(KnowledgeStore, "_search_vector", broken_vector)
    monkeypatch.setattr(KnowledgeStore, "_search_keyword", staticmethod(broken_keyword))

    trace: dict = {}
    with pytest.raises(RuntimeError, match="vector down"):
        store.search("emp-1", "问题", top_k=2, trace=trace)
    assert trace["strategy"] == "error"
    assert trace["reason"] == "vector_error"


def test_hybrid_disabled_uses_vector_only(db, monkeypatch):
    RetrievalSettingsStore(db).save(hybrid_enabled=False)
    store = KnowledgeStore(db)

    def fake_vector(self, store, collection, query, top_k, max_chars):
        return [_hit("d1:0", "向量命中")]

    def unexpected_keyword(*args, **kwargs):
        raise AssertionError("混合检索关闭时不应调用关键词路")

    monkeypatch.setattr(KnowledgeStore, "_search_vector", fake_vector)
    monkeypatch.setattr(KnowledgeStore, "_search_keyword", staticmethod(unexpected_keyword))

    trace: dict = {}
    results = store.search("emp-1", "问题", top_k=1, trace=trace)
    assert [r["id"] for r in results] == ["d1:0"]
    assert trace["strategy"] == "vector"
    assert trace["reason"] == "hybrid_disabled"


def test_retrieval_settings_hybrid_and_rerank_roundtrip(db):
    store = RetrievalSettingsStore(db)
    initial = store.get()
    assert initial["hybrid"]["enabled"] is True
    assert initial["rerank"]["enabled"] is False
    assert initial["rerank"]["api_key_set"] is False

    saved = store.save(
        hybrid_enabled=False,
        rerank_enabled=True,
        rerank_api_url="https://api.example.com/v1/rerank/",
        rerank_api_key="sk-secret",
        rerank_model="bge-reranker",
        rerank_timeout=15,
    )
    assert saved["hybrid"]["enabled"] is False
    assert saved["rerank"]["enabled"] is True
    assert saved["rerank"]["api_url"] == "https://api.example.com/v1/rerank"
    assert saved["rerank"]["model"] == "bge-reranker"
    assert saved["rerank"]["timeout"] == 15
    assert saved["rerank"]["api_key_set"] is True
    assert "api_key" not in saved["rerank"]
    assert "sk-secret" not in json.dumps(saved)
    assert store.rerank_internal()["api_key"] == "sk-secret"

    # 留空 API Key 不覆盖已保存密文
    resaved = store.save(
        rerank_enabled=True,
        rerank_api_url="https://api.example.com/v1/rerank",
        rerank_api_key="",
    )
    assert resaved["rerank"]["api_key_set"] is True
    assert store.rerank_internal()["api_key"] == "sk-secret"

    with pytest.raises(ValueError, match="接口地址"):
        store.save(rerank_enabled=True, rerank_api_url="")


def _items() -> list[dict]:
    return [
        {
            "id": "d0:0",
            "text": "片段0",
            "score": 0.5,
            "file": "a.md",
            "doc_id": "d0",
            "chunk": 0,
            "kind": "text",
            "heading_path": "",
            "locator": "",
            "total_chars": 3,
        },
        {
            "id": "d1:0",
            "text": "片段1",
            "score": 0.4,
            "file": "a.md",
            "doc_id": "d1",
            "chunk": 0,
            "kind": "text",
            "heading_path": "",
            "locator": "",
            "total_chars": 3,
        },
        {
            "id": "d2:0",
            "text": "片段2",
            "score": 0.3,
            "file": "a.md",
            "doc_id": "d2",
            "chunk": 0,
            "kind": "text",
            "heading_path": "",
            "locator": "",
            "total_chars": 3,
        },
    ]


def test_reranker_disabled_keeps_order():
    trace: dict = {}
    out = reranker.rerank("退款", _items(), 2, api_url="", trace=trace)
    assert [x["id"] for x in out] == ["d0:0", "d1:0"]
    assert trace["rerank_status"] == "skipped"


def test_reranker_reorders_and_normalizes(monkeypatch):
    def fake_request(query, documents, top_n, **kwargs):
        assert top_n == 3
        return [
            {"index": 2, "relevance_score": 0.9},
            {"index": 0, "relevance_score": 0.8},
            {"index": 1, "relevance_score": 0.1},
        ]

    monkeypatch.setattr(reranker, "_request_rerank", fake_request)
    trace: dict = {}
    out = reranker.rerank(
        "退款", _items(), 3, api_url="http://mock/rerank", trace=trace
    )
    assert [x["id"] for x in out] == ["d2:0", "d0:0", "d1:0"]
    assert [x["score"] for x in out] == [0.9, 0.8, 0.1]
    assert trace["rerank_status"] == "applied"


def test_reranker_normalizes_non_unit_scores(monkeypatch):
    def fake_request(query, documents, top_n, **kwargs):
        return [
            {"index": 1, "score": 1.0},
            {"index": 0, "score": 5.0},
            {"index": 2, "score": 3.0},
        ]

    monkeypatch.setattr(reranker, "_request_rerank", fake_request)
    out = reranker.rerank("退款", _items(), 3, api_url="http://mock/rerank")
    assert [x["id"] for x in out] == ["d0:0", "d2:0", "d1:0"]
    assert [x["score"] for x in out] == [1.0, 0.5, 0.0]


def test_reranker_falls_back_on_error_or_empty(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("timeout")

    monkeypatch.setattr(reranker, "_request_rerank", boom)
    trace: dict = {}
    out = reranker.rerank("退款", _items(), 2, api_url="http://mock/rerank", trace=trace)
    assert [x["id"] for x in out] == ["d0:0", "d1:0"]
    assert trace["rerank_status"] == "fallback"

    monkeypatch.setattr(reranker, "_request_rerank", lambda *a, **k: [])
    trace2: dict = {}
    out2 = reranker.rerank("退款", _items(), 2, api_url="http://mock/rerank", trace=trace2)
    assert [x["id"] for x in out2] == ["d0:0", "d1:0"]
    assert trace2["rerank_status"] == "fallback"


def test_hybrid_search_applies_rerank(db, monkeypatch):
    RetrievalSettingsStore(db).save(
        rerank_enabled=True,
        rerank_api_url="http://mock/rerank",
    )
    store = KnowledgeStore(db)

    def fake_vector(self, store, collection, query, top_k, max_chars):
        return [_hit("d0:0", "片段0"), _hit("d1:0", "片段1")]

    def fake_keyword(*args, **kwargs):
        return []

    def fake_request(query, documents, top_n, **kwargs):
        return [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]

    monkeypatch.setattr(KnowledgeStore, "_search_vector", fake_vector)
    monkeypatch.setattr(KnowledgeStore, "_search_keyword", staticmethod(fake_keyword))
    monkeypatch.setattr(reranker, "_request_rerank", fake_request)

    trace: dict = {}
    results = store.search("emp-1", "片段", top_k=2, trace=trace)
    assert [r["id"] for r in results] == ["d1:0", "d0:0"]
    assert trace["strategy"] == "hybrid+rerank"
    assert trace["rerank_status"] == "applied"


def test_rebuild_syncs_keyword_index_and_delete_cleans(db):
    knowledge = KnowledgeStore(db)
    doc = knowledge.add_document(
        "emp-1", "faq.md", "# 保密\n\n保密期限为三年。", source="upload"
    )
    assert knowledge.rebuild_vectors("emp-1") == 1
    try:
        results = keyword_index.search(db, "emp-1", "保密期限", top_k=5)
        assert results and results[0]["doc_id"] == doc["id"]
        hits = knowledge.search("emp-1", "保密期限", top_k=3)
        assert any(hit["file"] == "faq.md" for hit in hits)
    finally:
        knowledge.delete_document(doc["id"])
    assert keyword_index.search(db, "emp-1", "保密期限") == []


def test_ensure_synced_backfills_historical_and_cleans_orphans(db):
    knowledge = KnowledgeStore(db)
    doc = knowledge.add_document(
        "emp-1", "hist.md", "历史文档：支持混合检索能力。"
    )
    keyword_index.index_document(
        db,
        "emp-1",
        "orphan",
        [
            {
                "entry_id": "orphan",
                "doc_id": "orphan",
                "chunk_index": None,
                "filename": "x.md",
                "kind": "text",
                "heading_path": "",
                "locator": "",
                "content": "孤儿内容",
            }
        ],
    )
    try:
        assert keyword_index.search(db, "emp-1", "混合检索") == []
        summary = keyword_index.ensure_synced(db)
        assert summary["rebuilt"] >= 1
        found = keyword_index.search(db, "emp-1", "混合检索")
        assert found and found[0]["doc_id"] == doc["id"]
        assert keyword_index.search(db, "emp-1", "孤儿内容") == []
    finally:
        keyword_index.delete_collection(db, "emp-1")


def test_ensure_synced_preserves_o5_scene_fts_collection(db):
    """O5 场景 FTS collection 独立维护，启动对齐不得当孤儿清理。"""
    collection = "default:scene1:base1"
    keyword_index.index_collection(
        db,
        collection,
        [
            {
                "entry_id": "c1",
                "doc_id": "v1",
                "chunk_index": 0,
                "filename": "物理教材.docx",
                "kind": "text",
                "heading_path": "第十二章 欧姆定律",
                "locator": "p1",
                "content": "欧姆定律：导体中的电流与导体两端的电压成正比。",
            }
        ],
    )
    try:
        summary = keyword_index.ensure_synced(db)
        assert summary["collections"] >= 1
        found = keyword_index.search(db, collection, "欧姆定律")
        assert found and found[0]["entry_id"] == "c1"
    finally:
        keyword_index.delete_collection(db, collection)


def test_upload_chunked_retrieval_hits_middle_section(db):
    knowledge = KnowledgeStore(db)
    content = (
        "# 总则\n\n"
        + ("总则说明内容。\n\n" * 120)
        + "## 付款条款\n\n验收后三十日内支付预付款。\n\n"
        + ("附则内容。\n\n" * 120)
    )
    doc = knowledge.add_chunked_document(
        "emp-1", "contract.md", content, source="upload", ingest_status="indexing"
    )
    chunk_count = knowledge.index_document_vectors("emp-1", doc["id"])
    knowledge.set_ingest_state(doc["id"], "ready")
    assert chunk_count >= 2

    hits = knowledge.search("emp-1", "预付款", top_k=3)
    assert hits and "预付款" in hits[0]["text"]
    assert hits[0]["doc_id"] == doc["id"]
    assert hits[0]["chunk"] is not None
    assert "付款条款" in hits[0]["heading_path"]

    read = knowledge.read_chunks(
        "emp-1", doc_id=doc["id"], start=hits[0]["chunk"], limit=1
    )
    assert read["text"] and read["total_chunks"] == chunk_count


def test_upload_incremental_index_does_not_rebuild_collection(db, monkeypatch):
    from cangqing_product.runtime.kernel import knowledge as knowledge_module

    calls: list[tuple] = []

    class FakeVectorStore:
        backend = "fake"

        def delete_collection(self, collection):
            calls.append(("delete_collection", collection))

        def delete_ids(self, collection, ids):
            calls.append(("delete_ids", ids))

        def upsert(self, collection, ids, vectors, payloads):
            calls.append(("upsert", ids))
            return len(ids)

    monkeypatch.setattr(
        knowledge_module, "get_vector_store", lambda **kwargs: FakeVectorStore()
    )
    knowledge = KnowledgeStore(db)
    first = knowledge.add_chunked_document(
        "emp-1", "a.md", "# 甲\n\n甲文档内容。", source="upload", ingest_status="indexing"
    )
    knowledge.index_document_vectors("emp-1", first["id"])
    second = knowledge.add_chunked_document(
        "emp-1", "b.md", "# 乙\n\n乙文档内容。", source="upload", ingest_status="indexing"
    )
    knowledge.index_document_vectors("emp-1", second["id"])

    assert not any(call[0] == "delete_collection" for call in calls)
    upserts = [call[1] for call in calls if call[0] == "upsert"]
    assert len(upserts) == 2
    assert upserts[0] and all(item.startswith(first["id"]) for item in upserts[0])
    assert upserts[1] and all(item.startswith(second["id"]) for item in upserts[1])


def test_ingested_project_file_indexed_in_keyword(db):
    from cangqing_product.runtime.kernel.knowledge.ingest import prepare_message
    from cangqing_product.runtime.kernel.projects import ProjectStore

    project_store = ProjectStore(db)
    project = project_store.create(name="测试项目", employee_id="emp-1", owner_id="dev")
    body = "第一章 付款条款\n\n" + (
        "甲方应在验收后三十日内支付预付款百分之三十。\n\n" * 400
    )
    project_store.save_file(
        project["id"], "付款说明.txt", body.encode("utf-8"), "text/plain"
    )
    annotated, results = prepare_message(
        db,
        tenant_id="default",
        employee_id="emp-1",
        project_id=project["id"],
        message="看下附件\n\n[已上传附件]\n- 付款说明.txt",
    )
    assert results and results[0]["ok"] is True
    assert "[知识库附件说明]" in annotated
    found = keyword_index.search(db, "emp-1", "预付款", top_k=5)
    assert found and found[0]["filename"] == "付款说明.txt"
    assert found[0]["chunk_index"] is not None
