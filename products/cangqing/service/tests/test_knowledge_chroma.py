"""ChromaVectorStore 适配测试（docs/86 §5.1）。"""

from __future__ import annotations

import re

from cangqing_product.runtime.storage.chroma_store import (
    ChromaVectorStore,
    chroma_collection_name,
    clear_chroma_clients,
)


def test_chroma_collection_name_legal_deterministic_and_distinct() -> None:
    names = [
        chroma_collection_name("emp-1"),
        chroma_collection_name("tenant-a:emp-1"),
        chroma_collection_name("tenant-b:emp-1"),
        chroma_collection_name("中文/非法:名称" * 10),
    ]
    for name in names:
        assert 3 <= len(name) <= 512
        assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*[A-Za-z0-9]", name)
    assert chroma_collection_name("tenant-a:emp-1") == chroma_collection_name("tenant-a:emp-1")
    assert len(set(names)) == len(names)
    # 前缀相同但逻辑键不同也不碰撞
    assert chroma_collection_name("a:b") != chroma_collection_name("a_b")


def test_chroma_upsert_search_delete_and_persistence(tmp_path) -> None:
    clear_chroma_clients()
    path = tmp_path / "chroma"
    store = ChromaVectorStore(path=path)
    assert store.backend == "chroma"
    assert store.healthy()
    assert store.search("missing", [1.0, 0.0], top_k=3) == []

    collection = "tenant-a:emp-1"
    vectors = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    ids = ["d1:0", "d1:1", "d2:0"]
    payloads = [
        {"file": "a.md", "doc_id": "d1", "chunk": 0, "kind": "text", "text": "付款条款"},
        {"file": "a.md", "doc_id": "d1", "chunk": 1, "kind": "text", "text": "保密条款"},
        {"file": "b.md", "doc_id": "d2", "chunk": 0, "kind": "table", "text": "付款计划"},
    ]
    assert store.upsert(collection, ids, vectors, payloads) == 3
    assert store.upsert(collection, ["d1:0"], [vectors[0]], [payloads[0]]) == 1  # 幂等覆盖

    hits = store.search(collection, [1.0, 0.0, 0.0], top_k=2)
    assert len(hits) == 2
    assert hits[0]["id"] == "d1:0"
    assert hits[0]["score"] > 0.99
    assert hits[0]["payload"]["text"] == "付款条款"
    assert hits[0]["payload"]["file"] == "a.md"
    assert hits[0]["payload"]["doc_id"] == "d1"
    assert hits[0]["payload"]["tenant_id"] == "default"

    # 不同逻辑 collection 隔离
    other = store.search("tenant-b:emp-1", [1.0, 0.0, 0.0], top_k=2)
    assert other == []

    # 模拟重启/重开：清缓存后从磁盘恢复可读
    clear_chroma_clients()
    reopened = ChromaVectorStore(path=path)
    reopened_hits = reopened.search(collection, [0.0, 1.0, 0.0], top_k=1)
    assert reopened_hits and reopened_hits[0]["id"] == "d1:1"
    assert reopened_hits[0]["payload"]["text"] == "保密条款"

    reopened.delete_ids(collection, ["d1:1", "missing"])
    remaining_ids = [
        hit["id"] for hit in reopened.search(collection, [0.0, 1.0, 0.0], top_k=5)
    ]
    assert "d1:1" not in remaining_ids
    assert set(remaining_ids) == {"d1:0", "d2:0"}

    reopened.delete_collection(collection)
    assert reopened.search(collection, [1.0, 0.0, 0.0], top_k=3) == []
    reopened.delete_collection(collection)  # 不存在时忽略
    clear_chroma_clients()


def test_chroma_search_handles_nonexistent_and_empty_collections(tmp_path) -> None:
    clear_chroma_clients()
    store = ChromaVectorStore(path=tmp_path / "chroma-empty")
    assert store.search("nope", [1.0, 0.0], top_k=5) == []
    store.upsert("empty-ish", [], [], [])
    assert store.search("empty-ish", [1.0, 0.0], top_k=5) == []
    clear_chroma_clients()
