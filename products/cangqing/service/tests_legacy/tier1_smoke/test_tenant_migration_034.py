from __future__ import annotations

import sqlite3
from pathlib import Path

from cangqing_product.runtime.storage.db import CURRENT_VERSION, Database


def _migrate_to_033(path: Path) -> None:
    db = Database(f"sqlite:///{path}")
    script_dir = Path(__file__).resolve().parents[2] / "migrations" / "sqlite"
    conn = db._sqlite_conn()
    for script in sorted(script_dir.glob("*.sql")):
        version = script.name.split("_", 1)[0]
        if int(version) > 33:
            continue
        conn.executescript(script.read_text(encoding="utf-8"))
    conn.commit()
    assert db.applied_versions() >= {f"{n:03d}" for n in range(1, 34)}


def test_sqlite_033_to_034_backfills_and_preserves_rows(tmp_path):
    path = tmp_path / "old-033.db"
    _migrate_to_033(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO project (id, name, description, employee_id, owner_id, status, "
        "workspace_dir, created_at, updated_at) "
        "VALUES ('project-old', '旧项目', '', 'emp-old', 'admin', 'active', "
        "'projects/project-old', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO session (id, employee_id, channel, chat_id, user_id, project_id, created_at, updated_at) "
        "VALUES ('session-old', 'emp-old', 'web', 'chat-old', 'admin', 'project-old', "
        "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO session_message (id, session_id, role, content, created_at) "
        "VALUES ('message-old', 'session-old', 'user', '保留我', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO knowledge_vector (collection, id, vector, payload, updated_at) "
        "VALUES ('emp-old', 'vec-old', '[1.0]', '{}', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO skill_market (id, name, instruction) "
        "VALUES ('market-old', '旧市场技能', '保留指令')"
    )
    conn.commit()
    conn.close()

    db = Database(f"sqlite:///{path}")
    applied = db.init()
    assert "034" in applied
    assert "034" in db.applied_versions()
    assert db.query("SELECT tenant_id, name FROM project WHERE id = 'project-old'") == [
        ("default", "旧项目")
    ]
    assert db.query(
        "SELECT tenant_id, content FROM session_message WHERE id = 'message-old'"
    ) == [("default", "保留我")]
    assert db.query(
        "SELECT tenant_id FROM knowledge_vector WHERE id = 'vec-old'"
    ) == [("default",)]
    assert db.query(
        "SELECT tenant_id, instruction FROM skill_market WHERE id = 'market-old'"
    ) == [("default", "保留指令")]
    assert "035" in applied
    # New composite conflict targets are usable after upgrading an old DB.
    db.execute(
        "INSERT INTO project_file (id, project_id, path, size, sha256, content_type, created_at, tenant_id) "
        "VALUES ('file-old', 'project-old', 'a.txt', 1, 'x', 'text/plain', 'now', 'default') "
        "ON CONFLICT(tenant_id, project_id, path) DO UPDATE SET size=excluded.size"
    )
    assert db.query("SELECT size FROM project_file WHERE id = 'file-old'") == [(1,)]
    db.close()


def test_sqlite_034_can_be_applied_to_fresh_database(tmp_path):
    db = Database(f"sqlite:///{tmp_path}/fresh.db")
    applied = db.init()
    assert len(applied) == int(CURRENT_VERSION)
    assert applied[-1] == CURRENT_VERSION
    assert db.healthy() is True
    columns = {
        row[1]
        for row in db.query("PRAGMA table_info(project)")
    }
    assert "tenant_id" in columns
    assert db.query("SELECT version FROM schema_migrations WHERE version='034'")
    db.close()
