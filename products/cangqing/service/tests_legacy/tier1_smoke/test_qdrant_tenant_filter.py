from __future__ import annotations

from cangqing_product.runtime.storage.vector import QdrantVectorStore


class RecordingQdrant(QdrantVectorStore):
    def __init__(self, tenant_id: str):
        super().__init__("http://qdrant.test", tenant_id=tenant_id)
        self.calls = []

    def _ensure_collection(self, collection: str, size: int) -> None:
        return None

    def _call(self, method, path, payload=None):
        self.calls.append((method, path, payload))
        if path.endswith("/points/search"):
            return {"result": []}
        return {"result": True}


def test_qdrant_upsert_and_search_force_tenant_payload_and_filter():
    a = RecordingQdrant("tenant-a")
    b = RecordingQdrant("tenant-b")
    a.upsert("employee-shared", ["doc-1"], [[1.0, 0.0]], [{"text": "甲"}])
    b.upsert("employee-shared", ["doc-1"], [[1.0, 0.0]], [{"text": "乙"}])
    a.search("employee-shared", [1.0, 0.0], top_k=3)
    b.search("employee-shared", [1.0, 0.0], top_k=3)

    upsert_a = next(p for m, _path, p in a.calls if m == "PUT")
    upsert_b = next(p for m, _path, p in b.calls if m == "PUT")
    assert upsert_a["points"][0]["payload"]["tenant_id"] == "tenant-a"
    assert upsert_b["points"][0]["payload"]["tenant_id"] == "tenant-b"

    search_a = next(p for m, _path, p in a.calls if m == "POST")
    search_b = next(p for m, _path, p in b.calls if m == "POST")
    assert search_a["filter"] == {
        "must": [{"key": "tenant_id", "match": {"value": "tenant-a"}}]
    }
    assert search_b["filter"] == {
        "must": [{"key": "tenant_id", "match": {"value": "tenant-b"}}]
    }
