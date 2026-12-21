"""M1 任务 2：存储兼容层冒烟（SQLite 降级路径）。

覆盖：
- §7 表清单 13 张全部建成（schema 与档位无关，一档即终态结构）
- migration 幂等（重复 init 不报错不重复）
- audit_event append-only 触发器（UPDATE/DEVELTE 均拒绝，§2.3）
- 记忆三区物理隔离（三张独立表）
- PG 分支：仅校验 URL 解析（真实 PG 环境不可用，路径标记待验证）
"""

from __future__ import annotations

import sqlite3
import uuid

import pytest

from cangqing_product.runtime.storage.db import Database, TABLES


@pytest.fixture()
def db(tmp_path, monkeypatch) -> Database:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/cangqing_product.runtime.db")
    database = Database()
    database.init()
    yield database
    database.close()


def test_init_creates_all_doc7_tables(db: Database) -> None:
    names = db.table_names()
    missing = set(TABLES) - names
    assert not missing, f"§7 表缺失: {missing}"
    assert "schema_migrations" in names


def test_migration_idempotent(db: Database) -> None:
    assert db.init() == []  # 第二次无待应用版本
    assert db.schema_current()


def test_036_moves_existing_settings_to_default_tenant(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database(f"sqlite:///{tmp_path}/before-036.db")
    database.init()
    # 构造 035 的全局单行设置；036 重建时必须保留到 default。
    database.execute("DELETE FROM schema_migrations WHERE version = '036'")
    # 不能直接 DROP 已按 036 重建的表；构造旧形态后再验证迁移 SQL。
    database.execute("DROP TABLE system_setting")
    database.execute(
        "CREATE TABLE system_setting (key TEXT PRIMARY KEY, value TEXT NOT NULL, "
        "updated_at TEXT NOT NULL)"
    )
    database.execute(
        "INSERT INTO system_setting (key, value, updated_at) "
        "VALUES ('legacy', '{\"ok\": true}', '2026-01-01')"
    )
    assert database.init() == ["036"]
    assert database.query(
        "SELECT tenant_id, key, value FROM system_setting WHERE key = 'legacy'"
    ) == [("default", "legacy", '{"ok": true}')]
    assert database.query("PRAGMA table_info(system_setting)") != []
    indexes = database.query("PRAGMA index_list(system_setting)")
    assert any(row[2] for row in indexes)  # 主键唯一索引


def test_failed_execute_rolls_back_and_allows_follow_up_write(db: Database) -> None:
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at) VALUES ('default', 'alice', 'hash', 'member', 'active', 'now', 'now')"
    )
    with pytest.raises(Exception):
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at) VALUES ('default', 'alice', 'hash-2', 'member', 'active', 'now', 'now')"
        )
    # 若约束失败后未 rollback，这里会因滞留写事务/锁而失败。
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at) VALUES ('default', 'bob', 'hash', 'member', 'active', 'now', 'now')"
    )
    assert db.query("SELECT username FROM auth_user ORDER BY username") == [("alice",), ("bob",)]


def test_039_adds_login_attempts_without_touching_users(tmp_path) -> None:
    url = f"sqlite:///{tmp_path}/before-039.db"
    database = Database(url)
    database.init()
    database.execute("DELETE FROM schema_migrations WHERE version = '039'")
    database.execute("DROP TABLE auth_login_attempt")
    database.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at) VALUES ('default', 'existing', 'hash', 'admin', 'active', 'now', 'now')"
    )
    assert database.init() == ["039"]
    assert database.query(
        "SELECT username, role, status FROM auth_user WHERE username='existing'"
    ) == [("existing", "admin", "active")]
    database.execute(
        "INSERT INTO auth_login_attempt (tenant_id, username, source_key, attempted_at) "
        "VALUES ('default', 'existing', 'source-hash', '2026-12-07T00:00:00+00:00')"
    )
    assert database.query(
        "SELECT COUNT(*) FROM auth_login_attempt WHERE source_key='source-hash'"
    ) == [(1,)]
    assert database.init() == []


def test_040_adds_core_run_leases_without_touching_users(tmp_path) -> None:
    database = Database(f"sqlite:///{tmp_path / 'before-040.db'}")
    database.init()
    database.execute("DELETE FROM schema_migrations WHERE version = '040'")
    database.execute("DROP TABLE core_run_lease")
    assert database.init() == ["040"]
    database.execute(
        "INSERT INTO core_run_lease (tenant_id, run_id, owner_instance, heartbeat_at, "
        "cancel_requested) VALUES ('default', 'run-1', 'instance-a', '2026-12-07T00:00:00Z', 1)"
    )
    assert database.query(
        "SELECT owner_instance, cancel_requested FROM core_run_lease WHERE run_id='run-1'"
    ) == [("instance-a", 1)]
    assert database.init() == []


def test_transaction_commits_or_rolls_back_atomically(db: Database) -> None:
    def insert(username: str) -> None:
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at) VALUES ('default', ?, 'hash', 'member', 'active', 'now', 'now')",
            (username,),
        )

    with db.transaction():
        insert("tx-commit")
    assert db.query(
        "SELECT username FROM auth_user WHERE username = 'tx-commit'"
    ) == [("tx-commit",)]

    with pytest.raises(RuntimeError, match="boom"):
        with db.transaction():
            insert("tx-rollback")
            assert db.query(
                "SELECT username FROM auth_user WHERE username = 'tx-rollback'"
            ) == [("tx-rollback",)]
            raise RuntimeError("boom")
    assert db.query(
        "SELECT username FROM auth_user WHERE username = 'tx-rollback'"
    ) == []
    # 回滚后句柄已退出事务，后续写入仍自动提交。
    insert("tx-after")
    assert db.query(
        "SELECT username FROM auth_user WHERE username IN ('tx-after', 'tx-rollback') ORDER BY username"
    ) == [("tx-after",)]


def test_postgres_transaction_reuses_connection_and_rolls_back(monkeypatch) -> None:
    database = Database("postgresql://u:p@localhost:5432/cangqing")
    calls: list[str] = []

    class FakeCursor:
        def execute(self, sql, params=None):
            calls.append(sql)

        def fetchall(self):
            return [("ok",)]

    class FakeConnection:
        def cursor(self):
            return self

        def execute(self, sql, params=None):
            calls.append(sql)
            return FakeCursor()

        def fetchall(self):
            return [("ok",)]

        def commit(self):
            calls.append("commit")

        def rollback(self):
            calls.append("rollback")

        def close(self):
            calls.append("close")

    conn = FakeConnection()
    monkeypatch.setattr(database, "_pg_conn", lambda: conn)
    with pytest.raises(RuntimeError, match="abort"):
        with database.transaction():
            database.execute("INSERT INTO auth_user (username) VALUES (?)", ("a",))
            assert database.query("SELECT 1") == [("ok",)]
            raise RuntimeError("abort")
    assert calls[:2] == [
        "INSERT INTO auth_user (username) VALUES (%s)",
        "SELECT 1",
    ]
    assert calls[-2:] == ["rollback", "close"]
    assert database._in_transaction is False


def test_postgres_migrations_use_database_advisory_lock(monkeypatch) -> None:
    """拿锁后必须重读版本；无论迁移成功与否都释放锁和连接。"""
    database = Database("postgresql://u:p@localhost:5432/cangqing")
    calls: list[str] = []

    class FakeConnection:
        autocommit = False

        def execute(self, sql: str) -> None:
            calls.append(sql)

        def close(self) -> None:
            calls.append("close")

    monkeypatch.setattr(database, "_pg_conn", lambda: FakeConnection())
    reads = iter([set(), {"001"}])
    monkeypatch.setattr(database, "applied_versions", lambda: next(reads))
    monkeypatch.setattr(database, "_apply_migrations", lambda applied, todo, script_dir: ["001"])
    assert database.init() == ["001"]
    assert calls[0].startswith("SELECT pg_advisory_lock")
    assert calls[-2].startswith("SELECT pg_advisory_unlock")
    assert calls[-1] == "close"


def test_audit_event_append_only(db: Database) -> None:
    eid = str(uuid.uuid4())
    db.execute(
        "INSERT INTO audit_event (event_id, tenant_id, employee_id, actor, event_type,"
        " payload_schema_ver) VALUES (?, ?, ?, ?, ?, ?)",
        (eid, "t1", "emp-1", "system", "message_in", "1"),
    )
    assert db.query("SELECT COUNT(*) FROM audit_event WHERE event_id = ?", (eid,)) == [(1,)]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("UPDATE audit_event SET actor = 'x' WHERE event_id = ?", (eid,))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        db.execute("DELETE FROM audit_event WHERE event_id = ?", (eid,))


def test_memory_three_zones_are_separate_tables(db: Database) -> None:
    for zone in ("memory_official", "memory_learned", "memory_user"):
        db.execute(
            f"INSERT INTO {zone} (employee_id, key, value) VALUES (?, ?, ?)",
            ("emp-1", "greeting", '{"text": "你好"}'),
        )
    counts = [
        db.query(f"SELECT COUNT(*) FROM {zone}")[0][0]
        for zone in ("memory_official", "memory_learned", "memory_user")
    ]
    assert counts == [1, 1, 1]  # 三区物理隔离（§3.2）


def test_entity_tables_allowed_empty(db: Database) -> None:
    # 【待定】只建不冻：一档可空
    assert db.query("SELECT COUNT(*) FROM entity_ref") == [(0,)]
    assert db.query("SELECT COUNT(*) FROM entity_link") == [(0,)]


def test_invalid_url_scheme_rejected() -> None:
    with pytest.raises(ValueError, match="scheme"):
        Database("mysql://nope")


def test_postgres_backend_detected_without_connection() -> None:
    # PG 分支 URL 解析正确；真实连接/建表待有 PG 环境验证（见 docs/03）
    db = Database("postgresql://u:p@localhost:5432/cangqing")
    assert db.backend == "postgresql"
    assert not db.healthy()  # 本环境无 PG：连接失败不抛异常，健康检查返回 False
