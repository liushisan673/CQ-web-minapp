"""旧知识库迁移/重建到 Chroma + FTS 测试（docs/86 §4.6、§5.1）。"""

from __future__ import annotations

import json

import pytest

from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
from cangqing_product.runtime.kernel.knowledge.migrate import (
    get_reindex_state,
    migrate_to_chroma,
)
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_FTS_PATH", raising=False)
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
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
    import cangqing_product.runtime.kernel.llm.embeddings as embeddings_module

    def fake_embed_texts(texts, db=None):
        out = []
        for text in texts:
            vec = [0.0] * 384
            for index, byte in enumerate(str(text).encode("utf-8")):
                vec[(index * 31 + byte) % 384] += 1.0
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            out.append([v / norm for v in vec])
        return out

    monkeypatch.setattr(embeddings_module, "embed_texts", fake_embed_texts)
    monkeypatch.setattr(
        embeddings_module,
        "embed_one",
        lambda text, db=None: fake_embed_texts([text], db=db)[0],
    )


def test_legacy_data_migrated_to_chroma_and_fts(db) -> None:
    db.execute(
        "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?)",
        (
            "default",
            "retrieval",
            json.dumps({"embedding": {"provider": "hash"}, "vector": {"backend": "local"}}),
            "now",
        ),
    )
    knowledge = KnowledgeStore(db)
    doc = knowledge.add_document(
        "emp-1", "legacy.md", "# 保密\n\n保密期限为三年；付款条款约定验收后支付。"
    )
    db.execute(
        "INSERT INTO knowledge_vector (collection, id, vector, payload, updated_at, tenant_id) "
        "VALUES ('emp-1', 'old-vec', '[1.0, 0.0]', '{}', 'now', 'default')"
    )

    summary = migrate_to_chroma(db)
    assert summary["tenants"] == 1
    assert summary["collections"] == 1
    assert summary["processed"] == 1
    assert summary["failed"] == []
    assert summary["documents"] >= 1
    assert summary["chunks"] >= 1

    states = get_reindex_state(db, tenant_id="default")
    assert len(states) == 1
    state = states[0]
    assert state["collection"] == "emp-1"
    assert state["backend"] == "chroma"
    assert state["embedding_model"] == "BAAI/bge-small-zh-v1.5"
    assert state["status"] == "ready"
    assert state["indexed_docs"] >= 1
    assert state["indexed_chunks"] >= 1

    # 旧表不删除、数据不破坏
    assert db.query(
        "SELECT id FROM knowledge_vector WHERE tenant_id='default' AND id='old-vec'"
    ) == [("old-vec",)]

    # Chroma + FTS 都可检索（真实检索走混合检索）
    hits = knowledge.search("emp-1", "保密期限", top_k=5)
    assert hits and hits[0]["doc_id"] == doc["id"]
    from cangqing_product.runtime.kernel.knowledge import keyword_index

    found = keyword_index.search(db, "emp-1", "保密期限", top_k=5)
    assert found and found[0]["doc_id"] == doc["id"]

    # 幂等：再次调用跳过
    second = migrate_to_chroma(db)
    assert second["processed"] == 0
    assert second["skipped"] == 1
    assert second["failed"] == []

    # force 重建
    forced = migrate_to_chroma(db, force=True)
    assert forced["processed"] == 1


def test_single_collection_failure_does_not_block_others(db, monkeypatch) -> None:
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-2", "测试员工2", "pack", "1.0.0", "active", "{}"),
    )
    knowledge = KnowledgeStore(db)
    knowledge.add_document("emp-1", "a.md", "甲文档：支持混合检索。")
    knowledge.add_document("emp-2", "b.md", "乙文档：支持百万保障。")

    original = KnowledgeStore.rebuild_vectors

    def flaky(self, employee_id, *, rechunk=False):
        if employee_id == "emp-2":
            raise RuntimeError("embed crashed")
        return original(self, employee_id, rechunk=rechunk)

    monkeypatch.setattr(KnowledgeStore, "rebuild_vectors", flaky)
    summary = migrate_to_chroma(db)

    assert summary["processed"] == 1
    assert len(summary["failed"]) == 1
    assert summary["failed"][0]["collection"] == "emp-2"
    assert "embed crashed" in summary["failed"][0]["error"]
    states = {item["collection"]: item for item in get_reindex_state(db)}
    assert states["emp-1"]["status"] == "ready"
    assert states["emp-2"]["status"] == "failed"
    assert "embed crashed" in states["emp-2"]["error"]

    # 修复后重试：失败 collection 被补齐
    monkeypatch.setattr(KnowledgeStore, "rebuild_vectors", original)
    retry = migrate_to_chroma(db)
    assert retry["processed"] == 1
    assert retry["skipped"] == 1
    assert retry["failed"] == []
