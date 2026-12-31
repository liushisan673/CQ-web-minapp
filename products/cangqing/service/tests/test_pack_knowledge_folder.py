"""场景包知识自动归档到智能体专属目录。"""
from __future__ import annotations

from cangqing_product.runtime.kernel.graph.instance import _place_pack_documents_in_standard_folder
from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
from cangqing_product.runtime.storage.db import Database


def test_pack_documents_are_placed_in_idempotent_standard_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/pack-kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_FTS_PATH", raising=False)
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("agent-1", "测试智能体", "pack-1", "1.0.0", "active", "{}"),
    )
    db.execute(
        "INSERT INTO o5_knowledge_scene "
        "(scene_id,tenant_id,name,description,status,created_by,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("scene-1", "default", "测试场景", "", "draft", "tester", "now", "now"),
    )
    db.execute(
        "INSERT INTO o5_scene_agent_binding "
        "(tenant_id,scene_id,employee_id,knowledge_access_mode,status,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?)",
        ("default", "scene-1", "agent-1", "scene", "active", "now", "now"),
    )
    store = KnowledgeStore(db)
    pack_doc = store.add_chunked_document(
        "agent-1", "knowledge/library/标准.md", "# 标准\n\n输出规范",
        source="pack", ingest_status="ready",
    )
    upload_doc = store.add_chunked_document(
        "agent-1", "临时上传.md", "# 上传\n\n用户补充",
        source="upload", ingest_status="ready",
    )

    folder_id = _place_pack_documents_in_standard_folder(store, "agent-1")
    assert folder_id
    folders = store.list_folders("agent-1")
    assert len(folders) == 1
    assert folders[0]["name"] == "智能体标准知识"
    docs = {item["id"]: item for item in store.list_documents("agent-1")}
    assert docs[pack_doc["id"]]["folder_id"] == folder_id
    assert docs[upload_doc["id"]]["folder_id"] == ""
    bases = db.query(
        "SELECT knowledge_base_id, owner_employee_id FROM o5_knowledge_base "
        "WHERE tenant_id = ? AND owner_employee_id = ?",
        ("default", "agent-1"),
    )
    assert len(bases) == 1
    assert bases[0][1] == "agent-1"
    scene_bases = db.query(
        "SELECT knowledge_base_id FROM o5_scene_knowledge_base "
        "WHERE tenant_id=? AND scene_id=?",
        ("default", "scene-1"),
    )
    assert scene_bases == [(bases[0][0],)]

    second_folder_id = _place_pack_documents_in_standard_folder(store, "agent-1")
    assert second_folder_id == folder_id
    assert len(store.list_folders("agent-1")) == 1



def test_no_pack_documents_does_not_create_empty_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/empty-pack-kb.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    monkeypatch.delenv("CQ_KB_FTS_PATH", raising=False)
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("agent-empty", "空知识智能体", "pack-empty", "1.0.0", "active", "{}"),
    )
    store = KnowledgeStore(db)
    assert _place_pack_documents_in_standard_folder(store, "agent-empty") == ""
    assert store.list_folders("agent-empty") == []
