"""知识库检索配置：本地 ONNX + Chroma 默认、Ollama/Qdrant 切换与兼容映射。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
from cangqing_product.runtime.kernel.llm.embeddings import (
    EmbeddingError,
    OllamaEmbedding,
    embed_texts,
)
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.vector import DatabaseVectorStore, get_vector_store

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/retrieval.db")
    monkeypatch.delenv("CQ_QDRANT_URL", raising=False)
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.setenv("CQ_LLM_PROVIDER", "mock")
    database = Database()
    database.init()
    return database


@pytest.fixture
def kernel(db):
    return TestClient(build_component_app("kernel"))


def _pack_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path in FIXTURE.rglob("*"):
            if path.is_file():
                zf.write(path, "contract-reviewer/" + path.relative_to(FIXTURE).as_posix())
    return buf.getvalue()


class _Resp:
    def __init__(self, payload, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_retrieval_settings_defaults_and_roundtrip(db):
    store = RetrievalSettingsStore(db)
    initial = store.get()
    assert initial["embedding"]["provider"] == "local_onnx"
    assert initial["embedding"]["model"] == "BAAI/bge-small-zh-v1.5"
    assert initial["embedding"]["max_tokens"] == 512
    assert initial["vector"]["backend"] == "chroma"

    saved = store.save(
        embedding_provider="ollama",
        embedding_model="nomic-embed-text",
        embedding_base_url="http://127.0.0.1:11434/",
        vector_backend="qdrant",
        vector_url="http://127.0.0.1:6333/",
    )
    assert saved["embedding"]["model"] == "nomic-embed-text"
    assert saved["embedding"]["base_url"] == "http://127.0.0.1:11434"
    assert saved["vector"]["url"] == "http://127.0.0.1:6333"
    assert RetrievalSettingsStore(db).vector()["backend"] == "qdrant"


def test_retrieval_settings_legacy_hash_local_mapping(db):
    import json

    db.execute(
        "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?)",
        (
            "default",
            "retrieval",
            json.dumps(
                {
                    "embedding": {"provider": "hash", "model": ""},
                    "vector": {"backend": "local", "url": ""},
                }
            ),
            "2026-12-16T00:00:00+00:00",
        ),
    )
    store = RetrievalSettingsStore(db)
    assert store.embedding()["provider"] == "local_onnx"
    assert store.embedding()["model"] == "BAAI/bge-small-zh-v1.5"
    assert store.vector()["backend"] == "chroma"

    # 旧值保存也兼容归一化到新默认
    saved = store.save(embedding_provider="hash", vector_backend="local")
    assert saved["embedding"]["provider"] == "local_onnx"
    assert saved["embedding"]["model"] == "BAAI/bge-small-zh-v1.5"
    assert saved["vector"]["backend"] == "chroma"


def test_retrieval_settings_tenant_isolation(db):
    store_a = RetrievalSettingsStore(Database(db.url, tenant_id="tenant-a"))
    store_b = RetrievalSettingsStore(Database(db.url, tenant_id="tenant-b"))
    store_a.save(vector_backend="qdrant", vector_url="http://a-qdrant:6333")
    assert store_b.vector()["backend"] == "chroma"
    store_b.save(embedding_provider="ollama", embedding_model="b-model")
    assert store_a.vector()["url"] == "http://a-qdrant:6333"
    assert store_a.embedding()["provider"] == "local_onnx"
    assert store_b.embedding()["model"] == "b-model"
    rows = db.query(
        "SELECT tenant_id, key FROM system_setting WHERE key = 'retrieval' ORDER BY tenant_id"
    )
    assert rows == [("tenant-a", "retrieval"), ("tenant-b", "retrieval")]


def test_settings_reject_incomplete_config(db):
    store = RetrievalSettingsStore(db)
    with pytest.raises(ValueError, match="模型名"):
        store.save(embedding_provider="ollama")
    with pytest.raises(ValueError, match="服务地址"):
        store.save(vector_backend="qdrant")


def test_local_vector_store_persists_across_instances(db):
    first = DatabaseVectorStore(db)
    first.upsert(
        "kb",
        ids=["a", "b"],
        vectors=[[1.0, 0.0], [0.0, 1.0]],
        payloads=[{"file": "a.md"}, {"file": "b.md"}],
    )
    reopened = DatabaseVectorStore(Database())  # 同一 CQ_DB_URL 的新连接
    hits = reopened.search("kb", [0.9, 0.1], top_k=1)
    assert hits and hits[0]["id"] == "a"
    assert hits[0]["payload"]["file"] == "a.md"
    assert reopened.healthy()
    reopened.delete_collection("kb")
    assert reopened.search("kb", [1.0, 0.0]) == []


def test_default_factory_uses_chroma_backend(db):
    store = get_vector_store(db=db)
    assert store.backend == "chroma"
    assert store.healthy()


def test_ollama_embedding_uses_new_endpoint(monkeypatch):
    calls: list[str] = []

    def fake_post(url, **kwargs):
        calls.append(url)
        return _Resp({"embeddings": [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]})

    monkeypatch.setattr(httpx, "post", fake_post)
    model = OllamaEmbedding("http://localhost:11434", "nomic-embed-text")
    vectors = model.embed(["甲", "乙"])
    assert len(vectors) == 2
    assert model.dim == 3
    assert calls == ["http://localhost:11434/api/embed"]


def test_ollama_falls_back_to_legacy_endpoint(monkeypatch):
    def fake_post(url, **kwargs):
        if url.endswith("/api/embed"):
            return _Resp({}, status_code=404)
        return _Resp({"embedding": [0.2, 0.8]})

    monkeypatch.setattr(httpx, "post", fake_post)
    vectors = OllamaEmbedding("http://localhost:11434", "old-model").embed(["甲"])
    assert vectors == [[0.2, 0.8]]


def test_embedding_failure_raises_instead_of_hash_fallback(db, monkeypatch):
    RetrievalSettingsStore(db).save(
        embedding_provider="ollama", embedding_model="nomic-embed-text"
    )

    def boom(url, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "post", boom)
    with pytest.raises(EmbeddingError, match="嵌入模型调用失败"):
        embed_texts(["付款条款"], db=db)


def test_rebuild_upload_docs_clears_stale_collection_first(db, monkeypatch):
    store = KnowledgeStore(db)
    doc_id = store.add_document("employee-1", "faq.md", "保密期限为三年。")["id"]
    calls: list[tuple] = []

    class FakeVectorStore:
        backend = "fake"

        def delete_collection(self, collection):
            calls.append(("delete", collection))

        def upsert(self, collection, ids, vectors, payloads):
            calls.append(("upsert", collection, ids, len(vectors)))
            return len(ids)

    monkeypatch.setattr(
        "cangqing_product.runtime.kernel.knowledge.get_vector_store",
        lambda **kwargs: FakeVectorStore(),
    )
    assert store.rebuild_vectors("employee-1") == 1
    assert calls == [
        ("delete", "employee-1"),
        ("upsert", "employee-1", [f"{doc_id}:0"], 1),
    ]

    calls.clear()
    db.execute("DELETE FROM knowledge_document WHERE id = ?", (doc_id,))
    assert store.rebuild_vectors("employee-1") == 0
    assert calls == []


def test_failed_embedding_keeps_existing_collection(db, monkeypatch):
    store = KnowledgeStore(db)
    store.add_document("employee-1", "faq.md", "保密期限为三年。")
    calls: list[str] = []

    class FakeVectorStore:
        backend = "fake"

        def delete_collection(self, collection):
            calls.append("delete")

    monkeypatch.setattr(
        "cangqing_product.runtime.kernel.knowledge.get_vector_store",
        lambda **kwargs: FakeVectorStore(),
    )
    monkeypatch.setattr(
        "cangqing_product.runtime.kernel.llm.embeddings.embed_texts",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("ollama unavailable")),
    )
    with pytest.raises(RuntimeError, match="ollama unavailable"):
        store.rebuild_vectors("employee-1")
    assert calls == []


def test_api_settings_and_rebuild_all(kernel, db):
    imported = kernel.post(
        "/employees/import",
        files={"file": ("pack.zip", _pack_zip(), "application/zip")},
    )
    assert imported.status_code == 200, imported.text

    current = kernel.get("/knowledge/retrieval")
    assert current.status_code == 200, current.text
    assert current.json()["embedding"]["active"] == "local_onnx:BAAI/bge-small-zh-v1.5"
    assert current.json()["embedding"]["provider"] == "local_onnx"
    assert current.json()["vector"]["active_backend"] == "chroma"
    assert current.json()["vector"]["healthy"] is True
    assert current.json()["hybrid"]["enabled"] is True
    assert current.json()["rerank"]["enabled"] is False
    assert current.json()["keyword"]["healthy"] is True

    saved = kernel.put(
        "/knowledge/retrieval",
        json={
            "embedding_provider": "local_onnx",
            "embedding_model": "BAAI/bge-small-zh-v1.5",
            "embedding_base_url": "",
            "embedding_timeout": 20,
            "vector_backend": "chroma",
            "vector_url": "",
            "vector_timeout": 30,
            "hybrid_enabled": True,
            "rerank_enabled": True,
            "rerank_api_url": "https://api.example.com/v1/rerank",
            "rerank_api_key": "sk-test-secret",
            "rerank_model": "bge-reranker",
            "rerank_timeout": 10,
        },
    )
    assert saved.status_code == 200, saved.text
    saved_body = saved.json()
    assert saved_body["embedding"]["active"] == "local_onnx:BAAI/bge-small-zh-v1.5"
    assert saved_body["vector"]["active_backend"] == "chroma"
    assert saved_body["needs_rebuild"] is True
    assert saved_body["rerank"]["enabled"] is True
    assert saved_body["rerank"]["api_key_set"] is True
    assert "sk-test-secret" not in saved.text
    assert saved_body["reindex"] is not None

    tested = kernel.post("/knowledge/retrieval/test", json={})
    assert tested.status_code == 200, tested.text
    assert tested.json()["embedding"]["active"] == "local_onnx:BAAI/bge-small-zh-v1.5"
    assert tested.json()["embedding"]["dim"] == 512
    assert tested.json()["vector"]["backend"] == "chroma"
    assert tested.json()["vector"]["healthy"] is True
    assert tested.json()["keyword"]["healthy"] is True
    assert tested.json()["rerank"]["enabled"] is True
    assert tested.json()["rerank"]["configured"] is True

    rebuilt = kernel.post("/knowledge/rebuild-all")
    assert rebuilt.status_code == 200, rebuilt.text
    body = rebuilt.json()
    assert body["employees"] >= 1
    assert body["indexed"] >= 1
    assert body["keyword_entries"] >= 1
    assert KnowledgeStore(db).list_documents("contract-reviewer")
