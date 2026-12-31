"""O5 知识场景元数据迁移兼容 SQLite。"""
from __future__ import annotations

import pytest

from cangqing_product.runtime.kernel.runner.builtin_tools import _kb_scope_employee_ids
from cangqing_product.runtime.storage.db import Database


def test_o5_scene_schema_supports_scene_base_and_agent_bindings(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/o5-scenes.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    db = Database()
    try:
        db.init()
        db.execute(
            "INSERT INTO o5_knowledge_scene "
            "(scene_id,tenant_id,name,description,status,created_by,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("scene-1", "tenant-a", "初中数学", "", "draft", "tester", "now", "now"),
        )
        db.execute(
            "INSERT INTO o5_knowledge_base "
            "(knowledge_base_id,tenant_id,name,description,storage_scope,owner_employee_id,status,created_by,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("kb-1", "tenant-a", "数学标准知识", "", "employee_legacy", "agent-owner", "active", "tester", "now", "now"),
        )
        db.execute(
            "INSERT INTO o5_scene_knowledge_base(tenant_id,scene_id,knowledge_base_id,created_at) "
            "VALUES (?,?,?,?)",
            ("tenant-a", "scene-1", "kb-1", "now"),
        )
        db.execute(
            "INSERT INTO o5_scene_agent_binding "
            "(tenant_id,scene_id,employee_id,knowledge_access_mode,status,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("tenant-a", "scene-1", "agent-1", "scene", "active", "now", "now"),
        )
        rows = db.query(
            "SELECT s.name,k.name,a.knowledge_access_mode "
            "FROM o5_knowledge_scene s "
            "JOIN o5_scene_knowledge_base x ON x.tenant_id=s.tenant_id AND x.scene_id=s.scene_id "
            "JOIN o5_knowledge_base k ON k.tenant_id=x.tenant_id AND k.knowledge_base_id=x.knowledge_base_id "
            "JOIN o5_scene_agent_binding a ON a.tenant_id=s.tenant_id AND a.scene_id=s.scene_id "
            "WHERE s.tenant_id=? AND s.scene_id=?",
            ("tenant-a", "scene-1"),
        )
        assert rows == [("初中数学", "数学标准知识", "scene")]
        tenant_db = db.for_tenant("tenant-a")
        try:
            # 草稿场景不授权检索，scene 模式不会静默回退到 agent 自身知识库。
            assert _kb_scope_employee_ids(tenant_db, "agent-1") == []
            tenant_db.execute(
                "UPDATE o5_knowledge_scene SET status='active' WHERE tenant_id=? AND scene_id=?",
                ("tenant-a", "scene-1"),
            )
            assert _kb_scope_employee_ids(tenant_db, "agent-1") == ["agent-owner"]
            tenant_db.execute(
                "UPDATE o5_scene_agent_binding SET knowledge_access_mode='hybrid' "
                "WHERE tenant_id=? AND scene_id=? AND employee_id=?",
                ("tenant-a", "scene-1", "agent-1"),
            )
            assert _kb_scope_employee_ids(tenant_db, "agent-1") == ["agent-1", "agent-owner"]
        finally:
            tenant_db.close()
        with pytest.raises(Exception):
            db.execute(
                "INSERT INTO o5_knowledge_base "
                "(knowledge_base_id,tenant_id,name,description,storage_scope,owner_employee_id,status,created_by,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("kb-duplicate", "tenant-a", "重复知识库", "", "employee_legacy", "agent-owner", "active", "tester", "now", "now"),
            )
    finally:
        db.close()
