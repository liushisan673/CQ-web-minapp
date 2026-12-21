"""长期记忆工具：用户隔离、员工经验共享、更新/删除（docs/42 §6）。"""

from __future__ import annotations

import asyncio

import pytest

from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.memory.zones import MemoryZones
from cangqing_product.runtime.kernel.runner.builtin_tools import (
    _memory_forget,
    _memory_recall,
    _memory_remember,
)
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/memory.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES ('e1', '助手', 'p', '1', 'active', '{}')"
    )
    return database


def test_upgrade_029_to_032_preserves_legacy_memory(tmp_path):
    """模拟老库：029 主键是 (employee_id,key)，030 重建后旧行不能丢。"""
    db = Database(f"sqlite:///{tmp_path}/legacy.db")
    # 只跑到 029，再插入旧结构记忆；随后 init() 顺序执行 030–032。
    from cangqing_product.runtime.storage.db import migrations_dir

    script_dir = migrations_dir() / "sqlite"
    for path in sorted(script_dir.glob("*.sql")):
        version = path.name.split("_", 1)[0]
        if version > "029":
            break
        db._sqlite_conn().executescript(path.read_text(encoding="utf-8"))
    db._sqlite_conn().commit()
    db.execute(
        "INSERT INTO memory_user (employee_id, key, value, updated_at) "
        "VALUES ('e-old', 'style', '\"简洁\"', '2026-01-01')"
    )
    db.execute(
        "INSERT INTO memory_learned (employee_id, key, value, updated_at) "
        "VALUES ('e-old', 'lesson', '\"先验证\"', '2026-01-01')"
    )

    applied = db.init()
    assert {"030", "031", "032"} <= set(applied)
    user_rows = db.query(
        "SELECT employee_id, subject_id, key, value FROM memory_user"
    )
    assert user_rows == [("e-old", "e-old", "style", '"简洁"')]
    learned = MemoryZones(db).read("e-old", "learned", "lesson")
    assert learned == "先验证"
    # 新主键允许同一员工下不同主体拥有同名 key。
    MemoryZones(db).write("e-old", "user", "style", "详细", subject_id="u2")
    assert MemoryZones(db).read("e-old", "user", "style", subject_id="u2") == "详细"
    assert MemoryZones(db).read("e-old", "user", "style", subject_id="e-old") == "简洁"
    # 再启动一次应幂等，不重复重建/回填。
    assert db.init() == []


def _call(name: str, **args) -> ToolCall:
    return ToolCall(id="c1", name=name, args=args)


def test_user_memory_isolated_between_users(db):
    async def scenario():
        remembered = await _memory_remember(
            db, "e1", "u1",
            _call("memory.remember", scope="user", key="reply_style", value="简洁，不用表格"),
        )
        assert remembered["ok"] is True
        assert remembered["action"] == "created"

        mine = await _memory_recall(
            db, "e1", "u1", _call("memory.recall", scope="user", key="reply_style")
        )
        assert mine["found"] is True
        assert mine["value"] == "简洁，不用表格"

        other = await _memory_recall(
            db, "e1", "u2", _call("memory.recall", scope="user", key="reply_style")
        )
        assert other["found"] is False

    asyncio.run(scenario())


def test_learned_memory_shared_across_users(db):
    async def scenario():
        result = await _memory_remember(
            db, "e1", "u1",
            _call("memory.remember", scope="learned", key="docx_tip", value="公式用 OMML"),
        )
        assert result["ok"] is True
        for uid in ("u1", "u2"):
            found = await _memory_recall(
                db, "e1", uid, _call("memory.recall", scope="learned", query="OMML")
            )
            assert found["count"] == 1
            assert found["items"][0]["key"] == "docx_tip"

    asyncio.run(scenario())


def test_upsert_and_forget(db):
    async def scenario():
        await _memory_remember(
            db, "e1", "u1", _call("memory.remember", scope="user", key="lang", value="中文")
        )
        updated = await _memory_remember(
            db, "e1", "u1", _call("memory.remember", scope="user", key="lang", value="中英混排")
        )
        assert updated["action"] == "updated"
        assert updated["previous"] == "中文"

        removed = await _memory_forget(
            db, "e1", "u1", _call("memory.forget", scope="user", key="lang")
        )
        assert removed["ok"] is True
        assert MemoryZones(db).read("e1", "user", "lang", subject_id="u1") is None

    asyncio.run(scenario())


def test_invalid_scope_and_oversize_rejected(db):
    async def scenario():
        bad_scope = await _memory_remember(
            db, "e1", "u1", _call("memory.remember", scope="official", key="x", value="y")
        )
        assert bad_scope["ok"] is False
        too_long = await _memory_remember(
            db, "e1", "u1",
            _call("memory.remember", scope="user", key="x", value="字" * 2001),
        )
        assert too_long["ok"] is False

    asyncio.run(scenario())
