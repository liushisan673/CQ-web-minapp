"""知识库目录：两级限制、重名校验、上传归档到指定目录。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_FTS_PATH", raising=False)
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


def test_folders_three_levels_and_unique_name(db):
    store = KnowledgeStore(db)
    first = store.create_folder("emp-1", "合同模板")
    second = store.create_folder("emp-1", "销售合同", parent_id=first["id"])
    third = store.create_folder("emp-1", "框架协议", parent_id=second["id"])
    assert first["depth"] == 1
    assert second["depth"] == 2
    assert third["depth"] == 3
    assert second["parent_id"] == first["id"]
    assert third["parent_id"] == second["id"]

    with pytest.raises(ValueError, match="同名"):
        store.create_folder("emp-1", "合同模板")
    with pytest.raises(ValueError, match="3 级"):
        store.create_folder("emp-1", "四级目录", parent_id=third["id"])
    with pytest.raises(ValueError, match="上级目录不存在"):
        store.create_folder("emp-1", "子目录", parent_id="missing")

    items = store.list_folders("emp-1")
    assert [item["name"] for item in items] == ["合同模板", "销售合同", "框架协议"]


def test_upload_placed_in_selected_folder(db):
    client = TestClient(build_component_app("kernel"))
    created = client.post(
        "/knowledge/folders",
        json={"employee_id": "emp-1", "name": "合同模板", "parent_id": ""},
    )
    assert created.status_code == 200, created.text
    folder_id = created.json()["folder"]["id"]

    uploaded = client.post(
        "/knowledge/upload",
        data={"employee_id": "emp-1", "folder_id": folder_id},
        files={
            "file": (
                "faq.md",
                "# 付款条款\n\n验收后三十日内付款。".encode("utf-8"),
                "text/markdown",
            )
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["document"]["folder_id"] == folder_id

    docs = client.get(
        "/knowledge/documents",
        params={"employee_id": "emp-1", "folder_id": folder_id},
    )
    assert docs.status_code == 200
    page = docs.json()
    assert page["total"] == 1
    assert page["page"] == 1
    assert page["page_size"] == 10
    assert page["all_total"] == 1
    placed = [item for item in page["items"] if item["filename"] == "faq.md"]
    assert placed and placed[0]["folder_id"] == folder_id

    root_docs = client.get(
        "/knowledge/documents", params={"employee_id": "emp-1", "folder_id": ""}
    ).json()
    assert root_docs["total"] == 0
    assert root_docs["all_total"] == 1

    searched = client.get(
        "/knowledge/documents",
        params={"employee_id": "emp-1", "folder_id": folder_id, "keyword": "FAQ"},
    )
    assert searched.status_code == 200
    assert searched.json()["total"] == 1
    no_match = client.get(
        "/knowledge/documents",
        params={"employee_id": "emp-1", "folder_id": folder_id, "keyword": "不存在"},
    )
    assert no_match.json()["total"] == 0

    preview = client.get(
        f"/knowledge/documents/{placed[0]['id']}",
        params={"employee_id": "emp-1"},
    )
    assert preview.status_code == 200, preview.text
    assert "验收后" in preview.json()["content"]
    wrong_employee = client.get(
        f"/knowledge/documents/{placed[0]['id']}",
        params={"employee_id": "other"},
    )
    assert wrong_employee.status_code == 404

    downloaded = client.get(
        f"/knowledge/documents/{placed[0]['id']}/download",
        params={"employee_id": "emp-1"},
    )
    assert downloaded.status_code == 200
    assert "验收后" in downloaded.content.decode("utf-8")
    assert "attachment" in downloaded.headers["content-disposition"]
    assert "faq.md" in downloaded.headers["content-disposition"]
    denied = client.get(
        f"/knowledge/documents/{placed[0]['id']}/download",
        params={"employee_id": "other"},
    )
    assert denied.status_code == 404

    folders = client.get(
        "/knowledge/folders", params={"employee_id": "emp-1"}
    )
    assert folders.status_code == 200
    assert folders.json()["total"] == 1

    missing = client.post(
        "/knowledge/upload",
        data={"employee_id": "emp-1", "folder_id": "missing"},
        files={
            "file": ("other.md", "# 标题\n\n内容".encode("utf-8"), "text/markdown")
        },
    )
    assert missing.status_code == 400
    assert "目录不存在" in missing.json()["detail"]


def test_delete_folder_removes_children_and_moves_documents(db):
    store = KnowledgeStore(db)
    first = store.create_folder("emp-1", "合同模板")
    second = store.create_folder("emp-1", "销售合同", parent_id=first["id"])
    third = store.create_folder("emp-1", "框架协议", parent_id=second["id"])
    store.add_chunked_document(
        "emp-1",
        "a.md",
        "# A\n\n内容",
        source="upload",
        ingest_status="ready",
        folder_id=second["id"],
    )
    store.add_chunked_document(
        "emp-1",
        "b.md",
        "# B\n\n内容",
        source="upload",
        ingest_status="ready",
        folder_id=third["id"],
    )

    result = store.delete_folder("emp-1", second["id"])
    assert result == {
        "id": second["id"],
        "parent_id": first["id"],
        "deleted_folders": 2,
        "moved_documents": 2,
    }
    assert [item["id"] for item in store.list_folders("emp-1")] == [first["id"]]
    docs = store.list_documents("emp-1")
    assert len(docs) == 2
    assert all(doc["folder_id"] == first["id"] for doc in docs)
    assert store.delete_folder("emp-1", second["id"]) is None


def test_delete_folder_endpoint(db):
    client = TestClient(build_component_app("kernel"))
    created = client.post(
        "/knowledge/folders",
        json={"employee_id": "emp-1", "name": "待删除目录", "parent_id": ""},
    )
    assert created.status_code == 200, created.text
    folder_id = created.json()["folder"]["id"]

    deleted = client.delete(
        f"/knowledge/folders/{folder_id}", params={"employee_id": "emp-1"}
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted_folders"] == 1
    assert deleted.json()["moved_documents"] == 0

    again = client.delete(
        f"/knowledge/folders/{folder_id}", params={"employee_id": "emp-1"}
    )
    assert again.status_code == 404


def test_move_uploaded_document_between_folders(db):
    client = TestClient(build_component_app("kernel"))
    folder_a = client.post(
        "/knowledge/folders",
        json={"employee_id": "emp-1", "name": "合同模板", "parent_id": ""},
    ).json()["folder"]["id"]
    folder_b = client.post(
        "/knowledge/folders",
        json={"employee_id": "emp-1", "name": "制度规范", "parent_id": ""},
    ).json()["folder"]["id"]

    uploaded = client.post(
        "/knowledge/upload",
        data={"employee_id": "emp-1", "folder_id": folder_a},
        files={"file": ("faq.md", "# 付款条款\n\n内容".encode("utf-8"), "text/markdown")},
    )
    assert uploaded.status_code == 200, uploaded.text
    doc_id = uploaded.json()["document"]["id"]

    moved = client.post(
        f"/knowledge/documents/{doc_id}/move",
        json={"employee_id": "emp-1", "folder_id": folder_b},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["folder_id"] == folder_b
    assert (
        client.get(
            "/knowledge/documents",
            params={"employee_id": "emp-1", "folder_id": folder_b},
        ).json()["total"]
        == 1
    )
    assert (
        client.get(
            "/knowledge/documents",
            params={"employee_id": "emp-1", "folder_id": folder_a},
        ).json()["total"]
        == 0
    )

    moved_root = client.post(
        f"/knowledge/documents/{doc_id}/move",
        json={"employee_id": "emp-1", "folder_id": ""},
    )
    assert moved_root.status_code == 200
    assert moved_root.json()["folder_id"] == ""

    missing_folder = client.post(
        f"/knowledge/documents/{doc_id}/move",
        json={"employee_id": "emp-1", "folder_id": "missing"},
    )
    assert missing_folder.status_code == 400
    missing_doc = client.post(
        "/knowledge/documents/missing/move",
        json={"employee_id": "emp-1", "folder_id": folder_b},
    )
    assert missing_doc.status_code == 404

    store = KnowledgeStore(db)
    pack_doc = store.add_chunked_document(
        "emp-1", "pack.md", "# 场景包\n\n内容", source="pack", ingest_status="ready"
    )
    pack_moved = client.post(
        f"/knowledge/documents/{pack_doc['id']}/move",
        json={"employee_id": "emp-1", "folder_id": folder_b},
    )
    assert pack_moved.status_code == 200
    assert pack_moved.json()["folder_id"] == folder_b


def test_documents_pagination_and_folder_filter(db):
    store = KnowledgeStore(db)
    folder = store.create_folder("emp-1", "合同模板")
    for index in range(12):
        store.add_chunked_document(
            "emp-1",
            f"doc-{index}.md",
            f"# 文档{index}\n\n内容",
            source="upload",
            ingest_status="ready",
            folder_id=folder["id"] if index < 7 else "",
        )

    items, total = store.query_documents(
        "emp-1", folder_id=folder["id"], page=1, page_size=5
    )
    assert total == 7
    assert len(items) == 5
    assert all(item["folder_id"] == folder["id"] for item in items)

    items_page2, total_page2 = store.query_documents(
        "emp-1", folder_id=folder["id"], page=2, page_size=5
    )
    assert total_page2 == 7
    assert len(items_page2) == 2

    root_items, root_total = store.query_documents(
        "emp-1", folder_id="", page=1, page_size=5
    )
    assert root_total == 5
    assert all(item["folder_id"] == "" for item in root_items)

    all_items, all_total = store.query_documents("emp-1", page=1, page_size=5)
    assert all_total == 12
    assert len(all_items) == 5
    assert store.count_documents("emp-1") == 12

    keyword_items, keyword_total = store.query_documents(
        "emp-1", keyword="doc-1", page=1, page_size=20
    )
    assert keyword_total == 3
    assert all("doc-1" in item["filename"] for item in keyword_items)
    in_folder_items, in_folder_total = store.query_documents(
        "emp-1", folder_id=folder["id"], keyword="doc-", page=1, page_size=20
    )
    assert in_folder_total == 7 and len(in_folder_items) == 7
