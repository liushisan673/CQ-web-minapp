"""P0-A：迁移/文件身份/版本链/ChangeService Staging/Blob/项目锁/安全门禁。"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.blobs import BlobStore
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.projects.errors import ChangeError, ProjectLockBusy, FenceMismatch
from cangqing_product.runtime.kernel.projects.locks import ProjectLock
from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
from cangqing_product.runtime.kernel.runner.office_tools import build_office_tools
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    from _pg_support import create_pg_test_database, pg_admin_url

    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    admin_url = pg_admin_url()
    drop = None
    if admin_url:
        database, drop = create_pg_test_database(admin_url, monkeypatch)
    else:
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/p0a.db")
        database = Database()
        database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack-1", "1.0.0", "active", "{}"),
    )
    yield database
    if drop is not None:
        drop()
    else:
        database.close()


def _project(store: ProjectStore) -> str:
    return store.create(name="P0A", employee_id="emp-1", owner_id="alice")["id"]


def test_migration_066_schema_and_new_tables(db):
    assert db.schema_current() is True
    tables = db.table_names()
    for name in (
        "artifact_change_set", "artifact_file_change", "artifact_review",
        "project_revision", "project_revision_item", "artifact_apply_log",
        "project_lock", "project_lock_lease", "api_idempotency",
    ):
        assert name in tables
    # 新项目创建即有 project_init 修订 seq=1
    store = ProjectStore(db)
    project_id = _project(store)
    rows = db.query(
        "SELECT seq, source, file_count FROM project_revision "
        "WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )
    assert rows == [(1, "project_init", 0)]


def test_legacy_baseline_marks_unlinked_and_builds_manifest(db, tmp_path):
    store = ProjectStore(db)
    project_id = _project(store)
    # 模拟存量：清掉新项目修订，手工插入旧文件 + 旧版本快照（无 file_id）
    db.execute(
        "DELETE FROM project_revision WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )
    db.execute(
        "DELETE FROM project_revision_item WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )
    formal = store.root / project_id / "旧文件.txt"
    formal.parent.mkdir(parents=True, exist_ok=True)
    formal.write_text("旧内容", encoding="utf-8")
    import hashlib

    sha = hashlib.sha256(formal.read_bytes()).hexdigest()
    db.execute(
        "INSERT INTO project_file (id, project_id, path, size, sha256, content_type, created_at, tenant_id) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("row-old", project_id, "旧文件.txt", len(formal.read_bytes()), sha, "text/plain",
         "2026-01-01T00:00:00+00:00", "default"),
    )
    vdir = store.root / ".versions" / project_id
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "oldver").write_text("更早内容", encoding="utf-8")
    db.execute(
        "INSERT INTO project_file_version (id, project_id, path, size, sha256, content_type, "
        "storage_rel, created_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?)",
        ("oldver", project_id, "旧文件.txt", 4, "x" * 64, "text/plain",
         f"{project_id}/oldver", "2025-01-01T00:00:00+00:00", "default"),
    )
    stats = store.ensure_baseline(project_id)
    assert stats["created"] is True and stats["linked"] == 1 and stats["unlinked"] == 1
    files = store.list_files(project_id)
    assert files[0]["file_id"] == "row-old" and files[0]["revision_no"] == 1
    chain = store.list_file_versions(project_id, file_id="row-old", include_legacy=True)
    assert [i["revision_no"] for i in chain["items"]] == [1]
    assert chain["items"][0]["legacy_unlinked"] is False
    # 遗留快照可查可下载且标 legacy_unlinked
    legacy = store.list_versions(project_id, "旧文件.txt")
    legacy_row = next(i for i in legacy if i["id"] == "oldver")
    assert legacy_row["legacy_unlinked"] is True
    assert store.version_path(project_id, "oldver").is_file()
    revisions = db.query(
        "SELECT seq, source, file_count FROM project_revision "
        "WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )
    assert revisions == [(1, "baseline", 1)]
    items = db.query(
        "SELECT file_id, path, sha256 FROM project_revision_item "
        "WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )
    assert items == [("row-old", "旧文件.txt", sha)]


def test_file_identity_and_version_chain_store(db):
    store = ProjectStore(db)
    project_id = _project(store)
    first = store.save_file(project_id, "a.md", b"v1", "text/markdown")
    assert first["revision_no"] == 1 and first["file_id"]
    fid = first["file_id"]
    second = store.save_file(project_id, "a.md", b"v2", "text/markdown")
    assert second["file_id"] == fid and second["revision_no"] == 2
    chain = store.list_file_versions(project_id, file_id=fid)["items"]
    assert [i["revision_no"] for i in chain] == [2, 1]
    assert [i["change_type"] for i in chain] == ["modified", "created"]
    assert store.read_text(project_id, "a.md")["text"] == "v2"
    # 删除产生墓碑版本且内容可下载
    assert store.delete_file(project_id, "a.md") is True
    chain = store.list_file_versions(project_id, file_id=fid)["items"]
    tomb = chain[0]
    assert tomb["revision_no"] == 3 and tomb["deleted"] is True
    assert tomb["change_type"] == "deleted"
    assert store.version_path(project_id, tomb["id"]).read_bytes() == b"v2"
    # 删除后同路径新建：新 file_id，从 V1 开始
    again = store.save_file(project_id, "a.md", b"new", "text/markdown")
    assert again["file_id"] != fid and again["revision_no"] == 1
    assert len(store.list_file_versions(project_id, file_id=fid)["items"]) == 3


def test_change_service_staging_and_read_your_writes(db):
    store = ProjectStore(db)
    project_id = _project(store)
    store.save_file(project_id, "合同.md", b"old", "text/markdown")
    service = ChangeService(db, store=store)
    ctx = ChangeContext(session_id="sess-1", employee_id="emp-1", turn_key="turn-1")
    first = service.stage_write(project_id, "合同.md", b"new-content", "text/markdown", ctx)
    assert first["ok"] and first["pending_review"] is True
    assert first["change_type"] == "modified"
    cs_id = first["change_set_id"]
    # 同轮再次写同一路径合并同一变更项，lock_version 递增
    second = service.stage_write(project_id, "合同.md", b"newer", "text/markdown", ctx)
    assert second["item_id"] == first["item_id"]
    # 正式文件完全不变
    assert store.read_text(project_id, "合同.md")["text"] == "old"
    assert (store.root / project_id / "合同.md").read_bytes() == b"old"
    # 同会话读己写返回 DB 确认的有效版本（Blob）
    effective = service.extract_text_effective(project_id, "合同.md", "sess-1")
    assert effective["text"] == "newer" and effective.get("pending") is True
    assert service.extract_text_effective(project_id, "合同.md", "other-session")["text"] == "old"
    files = service.list_files_effective(project_id, "sess-1")
    assert next(i for i in files if i["path"] == "合同.md")["sha256"]
    item = service._get_items(cs_id)[0]
    assert item["lock_version"] == 2
    blob = store.blobs.read(item["storage_rel"])
    assert blob == b"newer"
    import hashlib

    assert hashlib.sha256(blob).hexdigest() == item["new_sha"]


def test_change_service_stage_delete_rename_and_add(db):
    store = ProjectStore(db)
    project_id = _project(store)
    store.save_file(project_id, "a.txt", b"aaa", "text/plain")
    store.save_file(project_id, "b.txt", b"bbb", "text/plain")
    service = ChangeService(db, store=store)
    ctx = ChangeContext(session_id="s1", employee_id="emp-1", turn_key="t1")
    added = service.stage_write(project_id, "新目录/c.txt", b"ccc", "text/plain", ctx)
    assert added["change_type"] == "added"
    renamed = service.stage_rename(project_id, "a.txt", "a2.txt", ctx=ctx)
    assert renamed["change_type"] == "renamed" and renamed["old_path"] == "a.txt"
    deleted = service.stage_delete(project_id, "b.txt", ctx=ctx)
    assert deleted["change_type"] == "deleted"
    # 正式文件不变
    assert {p.name for p in (store.root / project_id).iterdir()} == {"a.txt", "b.txt"}
    eff = {i["path"] for i in service.list_files_effective(project_id, "s1")}
    assert eff == {"a2.txt", "新目录/c.txt"}
    # 同会话读取被删除文件报错
    with pytest.raises(Exception):
        service.extract_text_effective(project_id, "b.txt", "s1")


def test_extract_text_supports_code_and_svg_files(db):
    store = ProjectStore(db)
    project_id = _project(store)
    store.save_file(project_id, "交付/circuit.py", b"print('hi')\n", "text/plain")
    store.save_file(project_id, "交付/circuit.svg", b"<svg></svg>", "image/svg+xml")
    service = ChangeService(db, store=store)
    assert service.extract_text_effective(project_id, "交付/circuit.py", "s1")["text"] == "print('hi')"
    assert service.extract_text_effective(project_id, "交付/circuit.svg", "s1")["text"] == "<svg></svg>"


def test_review_disabled_fail_closed(db, monkeypatch):
    store = ProjectStore(db)
    project_id = _project(store)
    store.save_file(project_id, "x.txt", b"old")
    monkeypatch.setenv("CQ_FILE_REVIEW_ENABLED", "false")
    service = ChangeService(db, store=store)
    ctx = ChangeContext(session_id="s1", employee_id="emp-1", turn_key="t1")
    with pytest.raises(ChangeError) as info:
        service.stage_write(project_id, "x.txt", b"new", ctx=ctx)
    assert "审查已关闭" in str(info.value)
    assert store.read_text(project_id, "x.txt")["text"] == "old"
    # 用户直写（store.save_file）不受审查开关影响
    store.save_file(project_id, "x.txt", b"user")
    assert store.read_text(project_id, "x.txt")["text"] == "user"


def test_agent_tools_bypass_guard_and_skill_gate(db):
    store = ProjectStore(db)
    project_id = _project(store)
    store.save_file(project_id, "existing.txt", b"formal", "text/plain")
    session = store.create_session(project_id, "alice")

    async def scenario():
        specs, fns = await build_builtin_tools(
            db, "emp-1", [], session_id=session["session_id"], user_id="alice",
        )
        names = {s.name for s in specs}
        assert {"project.write_file", "project.delete_file", "project.rename_file"} <= names
        assert "skill.exec" not in names
        write = await fns["project.write_file"](ToolCall(
            id="1", name="project.write_file",
            args={"path": "existing.txt", "content": "hacked"},
        ))
        assert write["ok"] and write["pending_review"] is True
        delete = await fns["project.delete_file"](ToolCall(
            id="2", name="project.delete_file", args={"path": "existing.txt"},
        ))
        assert delete["ok"] and delete["pending_review"] is True
        # 同一轮先改后删 -> 变更项变为 deleted；正式文件仍不变
        rename = await fns["project.rename_file"](ToolCall(
            id="3", name="project.rename_file",
            args={"path": "existing.txt", "new_path": "renamed.txt"},
        ))
        assert rename["ok"] and rename["pending_review"] is True
        # office 工具同样只进入提案
        _, office_fns = build_office_tools(db, project_id)
        docx = await office_fns["office.write_docx"](ToolCall(
            id="4", name="office.write_docx",
            args={"title": "报告", "content": "内容", "path": "交付/报告.docx"},
        ))
        assert docx["ok"] and docx["pending_review"] is True
        return write, delete, rename

    asyncio.run(scenario())
    # 正式目录文件集合与内容完全不变（绕过测试）
    formal = {p.relative_to(store.root / project_id).as_posix(): p.read_bytes()
              for p in (store.root / project_id).rglob("*") if p.is_file()}
    assert formal == {"existing.txt": b"formal"}


def test_project_lock_read_write_fencing_and_takeover(db):
    store = ProjectStore(db)
    project_id = _project(store)
    lock = ProjectLock(db)
    write = lock.acquire_write(project_id, wait_seconds=0.1)
    assert write.mode == "write" and write.fence_token == 1
    # 写锁持有期间读锁不能进入
    with pytest.raises(ProjectLockBusy):
        lock.acquire_read(project_id, wait_seconds=0.05)
    # 续租成功
    assert write.renew() is True
    # 跨连接（独立 Database）互斥
    lock2 = ProjectLock(Database(db.url, tenant_id="default"))
    with pytest.raises(ProjectLockBusy):
        lock2.acquire_write(project_id, wait_seconds=0.05)
    write.release()
    # 新写租约 fence 递增
    write2 = lock2.acquire_write(project_id, wait_seconds=0.2)
    assert write2.fence_token == 2
    # 旧租约无法再通过提交事务内 fence 校验
    with pytest.raises(FenceMismatch):
        with db.transaction():
            ProjectLock.assert_fence_in_tx(
                db, tenant_id="default", project_id=project_id,
                token=write.token, fence_token=write.fence_token,
            )
    with db.transaction():
        ProjectLock.assert_fence_in_tx(
            db, tenant_id="default", project_id=project_id,
            token=write2.token, fence_token=write2.fence_token,
        )
    write2.release()
    # 读锁可并发
    read1 = lock.acquire_read(project_id, wait_seconds=0.1)
    read2 = lock2.acquire_read(project_id, wait_seconds=0.1)
    with pytest.raises(ProjectLockBusy):
        lock.acquire_write(project_id, wait_seconds=0.05)
    read1.release()
    read2.release()


def test_lease_expiry_takeover_and_old_renew_failure(db):
    store = ProjectStore(db)
    project_id = _project(store)
    lock = ProjectLock(db)
    old = lock.acquire_write(project_id, ttl=0.2)
    # 强制让旧租约过期（模拟崩溃）
    db.execute(
        "UPDATE project_lock_lease SET expires_at = ? WHERE token = ?",
        ("2000-01-01T00:00:00+00:00", old.token),
    )
    new = lock.acquire_write(project_id, wait_seconds=0.2)
    assert new.fence_token == old.fence_token + 1
    assert old.renew() is False and old.lost is True
    new.release()


def test_staging_cas_conflict_does_not_overwrite_effective_staging(db, monkeypatch):
    from cangqing_product.runtime.kernel.projects.errors import StagingConflict

    store = ProjectStore(db)
    project_id = _project(store)
    store.save_file(project_id, "a.txt", b"v1", "text/plain")
    service = ChangeService(db, store=store)
    ctx = ChangeContext(session_id="s1", employee_id="emp-1", turn_key="t1")
    first = service.stage_write(project_id, "a.txt", b"v2", "text/plain", ctx)
    item_before = service._get_items(first["change_set_id"])[0]
    # 模拟并发：预读的 lock_version 已过期（另一个写入先行生效）
    original = service._find_pending_item

    def stale_find(*args, **kwargs):
        item = original(*args, **kwargs)
        if item and item.get("id") == item_before["id"]:
            stale = dict(item)
            stale["lock_version"] = item_before["lock_version"] - 1
            return stale
        return item

    monkeypatch.setattr(service, "_find_pending_item", stale_find)
    with pytest.raises(StagingConflict):
        service.stage_write(project_id, "a.txt", b"v3-concurrent", "text/plain", ctx)
    # CAS 失败不覆盖已生效 staging / DB 有效版本，也不残留候选文件
    item_after = service._get_items(first["change_set_id"])[0]
    assert item_after["new_sha"] == item_before["new_sha"]
    assert store.blobs.read(item_after["storage_rel"]) == b"v2"
    assert service.extract_text_effective(project_id, "a.txt", "s1")["text"] == "v2"
    candidates = list((store.root / ".staging" / first["change_set_id"] / "candidates").glob("*"))
    assert candidates == []


def test_history_quota_and_orphan_report(db, monkeypatch):
    store = ProjectStore(db)
    project_id = _project(store)
    monkeypatch.setenv("CQ_PROJECT_HISTORY_QUOTA_MB", "0")
    service = ChangeService(db, store=store)
    ctx = ChangeContext(session_id="s1", employee_id="emp-1", turn_key="t1")
    with pytest.raises(ChangeError) as info:
        service.stage_write(project_id, "big.txt", b"x" * 10, ctx=ctx)
    assert "历史存储" in str(info.value)
    monkeypatch.setenv("CQ_PROJECT_HISTORY_QUOTA_MB", "500")
    # 孤儿 Blob 只报告不删除
    blobs = BlobStore(store.root)
    sha, rel = blobs.put(b"orphan-bytes")
    report = blobs.orphan_report(db, "default", project_id)
    assert any(item["storage_rel"] == rel for item in report["orphan_blobs"])
    assert blobs.exists(rel)
