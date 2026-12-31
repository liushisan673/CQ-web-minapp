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

