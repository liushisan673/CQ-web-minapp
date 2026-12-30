"""本地离线 ONNX 嵌入（仅 BAAI/bge-small-zh-v1.5，512 维）测试。"""

from __future__ import annotations

import math

import pytest

from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
from cangqing_product.runtime.kernel.llm import embeddings as embeddings_module
from cangqing_product.runtime.kernel.llm.embeddings import (
    EmbeddingError,
    LocalOnnxEmbedding,
    clear_onnx_cache,
    default_model_dir,
    resolve_model_dir,
    embed_texts,
)
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.vector import get_vector_store


def test_default_model_assets_present() -> None:
    model_dir = default_model_dir()
    assert (model_dir / "model.onnx").is_file()
    assert (model_dir / "tokenizer.json").is_file()


def test_local_onnx_embedding_dim_normalized_and_batch_consistent() -> None:
    clear_onnx_cache()
    model = LocalOnnxEmbedding()
    vectors = model.embed(["付款条款", "验收后三十日内支付预付款"])
    assert len(vectors) == 2
    assert len(vectors[0]) == 512
    assert model.dim == 512
    for vec in vectors:
        norm = math.sqrt(sum(v * v for v in vec))
        assert abs(norm - 1.0) < 1e-3
    single = model.embed(["付款条款"])[0]
    assert max(abs(a - b) for a, b in zip(single, vectors[0])) < 1e-5


def test_onnx_session_is_cached_per_process() -> None:
    clear_onnx_cache()
    model = LocalOnnxEmbedding()
    assert embeddings_module._ONNX_CACHE == {}
    model.embed(["甲"])
    first_bundle = model._load()
    again = LocalOnnxEmbedding()
    again.embed(["乙"])
    assert again._load()[1] is first_bundle[1]
    assert len(embeddings_module._ONNX_CACHE) == 1
    clear_onnx_cache()


def test_obsolete_minilm_environment_path_is_ignored(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CQ_KB_MODEL_DIR", str(tmp_path / "all-MiniLM-L6-v2" / "onnx"))
    assert resolve_model_dir() == default_model_dir()


def test_local_onnx_rejects_non_bge_model() -> None:
    with pytest.raises(EmbeddingError, match="仅支持 BAAI/bge-small-zh-v1.5"):
        LocalOnnxEmbedding(model="all-MiniLM-L6-v2")


def test_local_onnx_embedding_raises_when_model_missing(tmp_path) -> None:
    model = LocalOnnxEmbedding(tmp_path)
    with pytest.raises(EmbeddingError, match="模型文件缺失"):
        model.embed(["你好"])


def test_local_onnx_respects_max_tokens_option() -> None:
    model = LocalOnnxEmbedding(None, max_tokens=32)
    vec = model.embed(["这是一段很长的中文内容" * 40])[0]
    assert len(vec) == 512


def test_embed_texts_uses_real_local_model_offline(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_MODEL_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_EMBED_MAX_TOKENS", raising=False)
    db = Database()
    db.init()
    vectors = embed_texts(["验收后支付预付款"], db=db)
    assert len(vectors) == 1 and len(vectors[0]) == 512


def test_real_model_end_to_end_search_with_chroma(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_FTS_PATH", raising=False)
    monkeypatch.delenv("CQ_KB_MODEL_DIR", raising=False)
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack", "1.0.0", "active", "{}"),
    )
    knowledge = KnowledgeStore(db)
    doc = knowledge.add_chunked_document(
        "emp-1",
        "合同.md",
        "# 付款条款\n\n甲方应在验收后三十日内支付预付款。\n\n# 保密\n\n保密期限为三年。",
        source="upload",
        ingest_status="indexing",
    )
    assert knowledge.index_document_vectors("emp-1", doc["id"]) >= 2
    knowledge.set_ingest_state(doc["id"], "ready")

    store = get_vector_store(db=db, tenant_id="default")
    assert store.backend == "chroma" and store.healthy()
    trace: dict = {}
    hits = knowledge.search("emp-1", "预付款", top_k=3, trace=trace)
    assert hits and hits[0]["file"] == "合同.md"
    assert "预付款" in hits[0]["text"]
    assert trace["strategy"] == "hybrid"
    assert trace["vector_hits"] >= 1
    assert hits[0]["id"].startswith(doc["id"])
