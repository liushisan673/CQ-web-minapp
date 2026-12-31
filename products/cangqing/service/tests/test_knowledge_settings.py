"""检索配置兼容/失败显式化/检索降级测试（docs/86 §4.2、§5.1）。"""

from __future__ import annotations

import json

import pytest

from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
from cangqing_product.runtime.kernel.llm import embeddings as embeddings_module
from cangqing_product.runtime.kernel.llm.embeddings import (
    EmbeddingError,
    embed_one,
    embed_texts,
    embedding_backend,
    get_embedding_model,
)
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.vector import get_vector_store


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_FTS_PATH", raising=False)
    monkeypatch.delenv("CQ_QDRANT_URL", raising=False)
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack", "1.0.0", "active", "{}"),
    )
    return database


def test_default_settings_are_local_onnx_and_chroma(db) -> None:
    store = RetrievalSettingsStore(db)
    data = store.get()
    assert data["embedding"]["provider"] == "local_onnx"
    assert data["embedding"]["model"] == "BAAI/bge-small-zh-v1.5"
    assert data["embedding"]["model_dir"] == ""
    assert data["embedding"]["max_tokens"] == 512
    assert data["vector"]["backend"] == "chroma"
    assert {item["id"] for item in data["embedding"]["providers"]} == {"local_onnx"}
    assert {item["id"] for item in data["vector"]["backends"]} == {"chroma", "qdrant"}
    model = get_embedding_model(db)
    assert type(model).__name__ == "LocalOnnxEmbedding"
    assert embedding_backend(db) == "local_onnx:BAAI/bge-small-zh-v1.5"
    assert get_vector_store(db=db).backend == "chroma"


def test_legacy_local_model_config_is_forced_to_bge_profile(db) -> None:
    db.execute(
        "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?)",
        (
            "default",
            "retrieval",
            json.dumps({
                "embedding": {
                    "provider": "local_onnx",
                    "model": "legacy-local-embedding-v0",
                    "model_dir": "/old/models/legacy-local-embedding-v0/onnx",
                    "max_tokens": 256,
                    "dimension": 384,
                    "pooling": "mean",
                    "query_prefix": "",
                },
                "vector": {"backend": "chroma"},
            }),
            "now",
        ),
    )
    store = RetrievalSettingsStore(db)
    config = store.embedding()
    assert config["model"] == "BAAI/bge-small-zh-v1.5"
    assert config["model_dir"] == ""
    assert config["max_tokens"] == 512
    assert config["dimension"] == 512
    assert config["pooling"] == "cls"
    assert config["query_prefix"]
    assert [item["id"] for item in store.get()["embedding"]["model_presets"]] == ["BAAI/bge-small-zh-v1.5"]


def test_legacy_hash_local_config_mapped(db) -> None:
    db.execute(
        "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?)",
        (
            "default",
            "retrieval",
            json.dumps(
                {
                    "embedding": {"provider": "hash", "model": "", "timeout": 20},
                    "vector": {"backend": "local", "url": ""},
                }
            ),
            "now",
        ),
    )
    store = RetrievalSettingsStore(db)
    emb = store.embedding()
    assert emb["provider"] == "local_onnx"
    assert emb["model"] == "BAAI/bge-small-zh-v1.5"
    assert store.vector()["backend"] == "chroma"


def test_alternate_embedding_provider_is_rejected(db) -> None:
    with pytest.raises(ValueError, match="不支持的嵌入服务"):
        RetrievalSettingsStore(db).save(
            embedding_provider="ollama", embedding_model="legacy-embedding-model"
        )
    # 旧配置即使残留其他 provider，也只能归一到唯一 BGE profile。
    db.execute(
        "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?)",
        ("default", "retrieval", json.dumps({
            "embedding": {"provider": "ollama", "model": "legacy-embedding-model"},
            "vector": {"backend": "chroma"},
        }), "now"),
    )
    config = RetrievalSettingsStore(db).embedding()
    assert config["provider"] == "local_onnx"
    assert config["model"] == "BAAI/bge-small-zh-v1.5"
    assert embedding_backend(db) == "local_onnx:BAAI/bge-small-zh-v1.5"


def test_local_model_missing_is_explicit(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/missing.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_KB_MODEL_DIR", str(tmp_path / "no-model"))
    db = Database()
    db.init()
    with pytest.raises(EmbeddingError, match="模型文件缺失"):
        embed_texts(["付款条款"], db=db)


def test_search_falls_back_to_keyword_when_embedding_fails(db, monkeypatch) -> None:
    knowledge = KnowledgeStore(db)
    doc = knowledge.add_chunked_document(
        "emp-1",
        "policy.md",
        "# 退款\n\n退款政策：七天无理由退款。",
        source="upload",
        ingest_status="indexing",
    )
    knowledge.set_ingest_state(doc["id"], "ready")
    keyword_entries = knowledge.sync_keyword("emp-1")
    assert keyword_entries >= 1

    def broken_embed_one(text, db=None):
        raise EmbeddingError("模型不可用")

    monkeypatch.setattr(embeddings_module, "embed_one", broken_embed_one)
    trace: dict = {}
    hits = knowledge.search("emp-1", "退款政策", top_k=3, trace=trace)
    assert hits and "七天无理由退款" in hits[0]["text"]
    assert trace["strategy"] == "keyword"
    assert trace["reason"] == "vector_error"
    assert "模型不可用" in trace["vector_error"]
