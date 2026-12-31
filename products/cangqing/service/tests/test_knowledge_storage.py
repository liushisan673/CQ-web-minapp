"""KnowledgeStorage adapters: safe local persistence and key validation."""
from __future__ import annotations

import pytest

from cangqing_product.runtime.storage.knowledge_storage import LocalKnowledgeStorage


def test_local_knowledge_storage_roundtrip_and_delete(tmp_path):
    storage = LocalKnowledgeStorage(tmp_path / "objects")
    key = "tenant-a/agent-1/doc-1.txt"
    assert storage.put(key, "课程标准正文".encode("utf-8"), "text/plain") == key
    assert storage.exists(key)
    assert storage.get(key).decode("utf-8") == "课程标准正文"
    storage.delete(key)
    assert not storage.exists(key)


@pytest.mark.parametrize("key", ["", "../escape.txt", "/absolute.txt", "a/../../b", r"a\..\b"])
def test_local_knowledge_storage_rejects_unsafe_keys(tmp_path, key):
    storage = LocalKnowledgeStorage(tmp_path / "objects")
    with pytest.raises(ValueError):
        storage.put(key, b"unsafe")



def test_knowledge_store_writes_and_deletes_original_object(tmp_path, monkeypatch):
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
    from cangqing_product.runtime.storage.db import Database
    from cangqing_product.runtime.storage.knowledge_storage import get_knowledge_storage

    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/knowledge-objects.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_KNOWLEDGE_STORAGE_BACKEND", "local")
    db = Database()
    try:
        db.init()
        db.execute(
            "INSERT INTO employee (id,name,pack_id,pack_version,status,config) VALUES (?,?,?,?,?,?)",
            ("agent-storage", "对象存储测试", "pack-storage", "1.0.0", "active", "{}"),
        )
        store = KnowledgeStore(db)
        document = store.add_chunked_document(
            "agent-storage", "标准.txt", "这是需要持久化的知识原文。",
            source="upload", ingest_status="ready",
        )
        record = store.get_document(document["id"])
        assert record is not None and record["storage_key"]
        storage = get_knowledge_storage()
        assert storage.exists(record["storage_key"])
        assert storage.get(record["storage_key"]).decode("utf-8") == "这是需要持久化的知识原文。"
        store.delete_document(document["id"])
        assert not storage.exists(record["storage_key"])
    finally:
        db.close()
