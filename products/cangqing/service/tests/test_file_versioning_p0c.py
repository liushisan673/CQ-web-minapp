"""P0-C：Apply Journal/恢复、用户上传删除、回退/项目恢复、读锁与流式锁、路由与删除保护。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects import apply as apply_module
from cangqing_product.runtime.kernel.projects.apply import ApplyEngine, recover_all_pending
from cangqing_product.runtime.kernel.projects.blobs import blob_rel
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.projects.errors import (
    ApplyError,
    ChangeConflict,
    ChangeError,
    ManualRecoveryRequired,
    ProjectLockTimeout,
)
from cangqing_product.runtime.kernel.projects.locks import ProjectLock
from cangqing_product.runtime.kernel.projects.revisions import latest_revision
from cangqing_product.runtime.kernel.projects.store import ProjectError
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    from _pg_support import create_pg_test_database, pg_admin_url

    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_PROJECT_LOCK_WAIT_SECONDS", "0.2")
    admin_url = pg_admin_url()
    drop = None
    if admin_url:
        database, drop = create_pg_test_database(admin_url, monkeypatch)
    else:
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/p0c.db")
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


def _setup(db):
    store = ProjectStore(db)
    project_id = store.create(name="P0C", employee_id="emp-1", owner_id="alice")["id"]
    return store, ChangeService(db, store=store), ApplyEngine(db, store=store), project_id


def _ctx(session="s1", turn="t1"):
    return ChangeContext(session_id=session, employee_id="emp-1", turn_key=turn)


def test_user_upload_delete_and_conflict_marking(db):
    store, service, engine, project_id = _setup(db)
    up = engine.user_upload(
        project_id, "合同.md", b"v1", "text/markdown", actor="alice",
    )
    assert up["file_id"] and up["revision_no"] == 1
    assert up["project_revision_seq"] == 2  # init + upload
    fid = up["file_id"]
    up2 = engine.user_upload(project_id, "合同.md", b"v2", "text/markdown", actor="alice")
    assert up2["file_id"] == fid and up2["revision_no"] == 2
    chain = store.list_file_versions(project_id, file_id=fid)["items"]
    assert [i["revision_no"] for i in chain] == [2, 1]
    assert store.version_path(project_id, chain[1]["id"]).read_bytes() == b"v1"
    # 待审查提案修改合同；用户上传覆盖 -> 提案项标 conflict + 系统审查记录
    offer = service.stage_write(project_id, "合同.md", b"agent-v3", "text/markdown", _ctx())
    up3 = engine.user_upload(project_id, "合同.md", b"user-v3", "text/markdown", actor="alice")
    assert up3["revision_no"] == 3
    detail = service.get_change_set_detail(project_id, offer["change_set_id"])
    assert detail["items"][0]["status"] == "conflict"
    assert any(
        r["action"] == "mark_conflict" and r["actor_type"] == "system"
        and r["reason_code"] == "base_version_conflict"
        for r in detail["reviews"]
    )
    # 用户删除：墓碑版本 + 正式移除 + 修订
    res = engine.user_delete(project_id, path="合同.md", actor="bob", actor_type="member")
    assert res["file_id"] == fid and res["revision_no"] == 4
    assert store.list_files(project_id) == []
    chain = store.list_file_versions(project_id, file_id=fid)["items"]
    assert chain[0]["deleted"] is True and chain[0]["revision_no"] == 4
    revision = latest_revision(db, "default", project_id)
    assert revision["source"] == "delete"


def test_apply_failure_rolls_back_files_and_db(db, monkeypatch):
    store, service, engine, project_id = _setup(db)
    store.save_file(project_id, "a.txt", b"old-a", "text/plain")
    store.save_file(project_id, "b.txt", b"old-b", "text/plain")
    offer_a = service.stage_write(project_id, "a.txt", b"new-a", "text/plain", _ctx())
    offer_b = service.stage_write(project_id, "b.txt", b"new-b", "text/plain", _ctx())
    cs_id = offer_a["change_set_id"]
    # 注入提交阶段失败（DB 约束/内部异常）
    def boom(*args, **kwargs):
        raise RuntimeError("simulated commit failure")

    monkeypatch.setattr(apply_module, "create_project_revision", boom)
    with pytest.raises(ApplyError):
        service.accept_change_set(project_id, cs_id, actor="alice")
    monkeypatch.undo()
    # 正式文件全部保持旧状态，无新版本/修订，提案仍 pending
    assert store.read_text(project_id, "a.txt")["text"] == "old-a"
    assert store.read_text(project_id, "b.txt")["text"] == "old-b"
    detail = service.get_change_set_detail(project_id, cs_id)
    assert all(i["status"] == "pending" for i in detail["items"])
    logs = db.query(
        "SELECT apply_status, cleanup_status, error FROM artifact_apply_log "
        "WHERE tenant_id = ? AND project_id = ? ORDER BY created_at DESC",
        ("default", project_id),
    )
    assert logs and logs[0][0] == "aborted" and logs[0][1] == "completed"


def test_apply_phase_io_failure_rolls_back(db, monkeypatch):
    store, service, engine, project_id = _setup(db)
    store.save_file(project_id, "a.txt", b"old-a", "text/plain")
    offer = service.stage_write(project_id, "a.txt", b"new-a", "text/plain", _ctx())
    original_replace = apply_module.os.replace

    def failing_replace(src, dst):
        if str(dst).endswith("a.txt") and "temps" in str(src):
            raise OSError("disk full")
        return original_replace(src, dst)

    monkeypatch.setattr(apply_module.os, "replace", failing_replace)
    with pytest.raises(ApplyError):
        service.accept_change_set(project_id, offer["change_set_id"], actor="alice")
    monkeypatch.setattr(apply_module.os, "replace", original_replace)
    assert store.read_text(project_id, "a.txt")["text"] == "old-a"
    assert service.get_change_set_detail(project_id, offer["change_set_id"])["items"][0]["status"] == "pending"


def test_startup_recovery_rolls_back_uncommitted_and_retries_cleanup(db, monkeypatch):
    store, service, engine, project_id = _setup(db)
    store.save_file(project_id, "a.txt", b"old-a", "text/plain")
    live = store.list_files(project_id)[0]
    new_bytes = b"applied-new-a"
    new_sha, new_rel = store.blobs.put(new_bytes)
    apply_id = "apply-crash-1"
    # 制造“已替换正式文件但未提交”的崩溃现场
    formal = store.root / project_id / "a.txt"
    formal.write_bytes(new_bytes)
    backup_rel, _ = store.blobs.backup_file(apply_id, 0, formal)  # 内容已是新值，需替换为真正旧备份
    (store.root / backup_rel).write_bytes(b"old-a")
    plan = {
        "files": [{
            "op": "modify", "file_id": live["file_id"],
            "old_path": "a.txt", "new_path": "a.txt",
            "old_sha": live["sha256"], "new_sha": new_sha,
            "new_blob_rel": new_rel, "backup_rel": backup_rel,
            "old_size": 5, "new_size": len(new_bytes),
            "old_revision_no": 1, "new_revision_no": 2,
            "change_type": "modified", "source": "agent_accept",
        }]
    }
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO artifact_apply_log (id, tenant_id, project_id, scope, apply_status, "
        "cleanup_status, recovery_state, plan, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (apply_id, "default", project_id, "change_set", "applying", "pending",
         "none", json.dumps(plan), now, now),
    )
    summary = recover_all_pending()
    assert summary["recovered"] >= 1
    assert formal.read_bytes() == b"old-a"
    row = db.query(
        "SELECT apply_status, cleanup_status, recovery_state FROM artifact_apply_log WHERE id = ?",
        (apply_id,),
    )[0]
    assert row == ("recovered", "completed", "none")
    # 重复扫描结果一致（幂等）
    again = recover_all_pending()
    assert again["recovered"] == 0


def test_recovery_committed_cleanup_retry_and_manual_required(db):
    store, service, engine, project_id = _setup(db)
    store.save_file(project_id, "a.txt", b"old", "text/plain")
    live = store.list_files(project_id)[0]
    new_bytes = b"new"
    new_sha, new_rel = store.blobs.put(new_bytes)
    (store.root / project_id / "a.txt").write_bytes(new_bytes)
    # committed + cleanup failed：应保持 committed 并补清理成功
    apply_id = "apply-committed-1"
    store.blobs.backup_dir(apply_id).joinpath("dummy").write_bytes(b"x")
    plan = {
        "files": [{
            "op": "modify", "file_id": live["file_id"],
            "old_path": "a.txt", "new_path": "a.txt",
            "old_sha": live["sha256"], "new_sha": new_sha, "new_blob_rel": new_rel,
            "old_revision_no": 1, "new_revision_no": 2,
        }]
    }
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO artifact_apply_log (id, tenant_id, project_id, scope, apply_status, "
        "cleanup_status, recovery_state, plan, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (apply_id, "default", project_id, "change_set", "committed", "failed",
         "none", json.dumps(plan), now, now),
    )
    engine.recover_project(project_id)
    row = db.query(
        "SELECT apply_status, cleanup_status FROM artifact_apply_log WHERE id = ?",
        (apply_id,),
    )[0]
    assert row == ("committed", "completed")
    assert (store.root / project_id / "a.txt").read_bytes() == b"new"

    # manual_required：备份缺失 -> 停写阻断
    apply_bad = "apply-bad-1"
    plan_bad = {
        "files": [{
            "op": "modify", "file_id": live["file_id"],
            "old_path": "a.txt", "new_path": "a.txt",
            "old_sha": live["sha256"], "new_sha": new_sha,
            "backup_rel": f".backups/apply/{apply_bad}/missing.bak",
        }]
    }
    db.execute(
        "INSERT INTO artifact_apply_log (id, tenant_id, project_id, scope, apply_status, "
        "cleanup_status, recovery_state, plan, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (apply_bad, "default", project_id, "change_set", "applying", "pending",
         "none", json.dumps(plan_bad), now, now),
    )
    engine.recover_project(project_id)
    row = db.query(
        "SELECT recovery_state FROM artifact_apply_log WHERE id = ?", (apply_bad,),
    )[0]
    assert row[0] == "manual_required"
    with pytest.raises(ManualRecoveryRequired):
        engine.user_upload(project_id, "x.txt", b"x", "text/plain", actor="alice")


def test_old_lease_cannot_commit_and_new_holder_recovers(db):
    store, service, engine, project_id = _setup(db)
    store.save_file(project_id, "a.txt", b"old", "text/plain")
    offer = service.stage_write(project_id, "a.txt", b"new", "text/plain", _ctx())
    cs_id = offer["change_set_id"]
    # 准备一份 plan（通过伪造旧租约调用 _execute_apply）
    lock = ProjectLock(db)
    stale = lock.acquire_write(project_id)
    # 让另一持有者接管：过期旧租约并授予新租约使 fence 递增
    db.execute(
        "UPDATE project_lock_lease SET expires_at = ? WHERE token = ?",
        ("2000-01-01T00:00:00+00:00", stale.token),
    )
    new_lease = lock.acquire_write(project_id, wait_seconds=0.2)
    new_lease.release()
    stale.lost = False

    class FakeLease:
        token = stale.token
        fence_token = stale.fence_token
        lost = False

        def renew(self, **kwargs):
            return True

        def release(self):
            pass

    plan = {
        "files": [{
            "op": "modify", "file_id": offer["file_id"],
            "old_path": "a.txt", "new_path": "a.txt",
            "old_sha": hashlib.sha256(b"old").hexdigest(),
            "new_sha": offer["sha256"], "new_blob_rel": blob_rel(offer["sha256"]),
            "old_revision_no": 1, "new_revision_no": 2,
            "change_type": "modified", "source": "agent_accept",
        }]
    }
    with pytest.raises(Exception):
        engine._execute_apply(
            project_id, plan, scope="change_set", change_set_id=cs_id,
            lease=FakeLease(), commit_fn=lambda *a, **k: {},
        )
    # fence 校验拒绝提交：DB 未产生版本/修订
    assert store.list_files(project_id)[0]["revision_no"] == 1
    # 新持有者恢复扫描将未提交文件回滚为旧状态
    summary = engine.recover_project(project_id)
    assert summary["recovered"] >= 1
    assert store.read_text(project_id, "a.txt")["text"] == "old"


def test_file_rollback_preview_and_execute_including_deleted(db):
    store, service, engine, project_id = _setup(db)
    up1 = engine.user_upload(project_id, "a.txt", b"v1", "text/plain", actor="alice")
    up2 = engine.user_upload(project_id, "a.txt", b"v2", "text/plain", actor="alice")
    fid = up1["file_id"]
    chain = store.list_file_versions(project_id, file_id=fid)["items"]
    v1 = next(i for i in chain if i["revision_no"] == 1)
    preview = engine.rollback_preview(project_id, file_id=fid, version_id=v1["id"])
    assert preview["current"]["revision_no"] == 2
    assert preview["target"]["sha256"] == hashlib.sha256(b"v1").hexdigest()
    assert preview["is_deleted"] is False and preview["action"] == "overwrite"
    with pytest.raises(ChangeError):
        engine.rollback_file(
            project_id, file_id=fid, version_id=v1["id"], confirm=False,
            expected_revision_no=2, actor="alice",
        )
    with pytest.raises(ChangeConflict):
        engine.rollback_file(
            project_id, file_id=fid, version_id=v1["id"], confirm=True,
            expected_revision_no=1, actor="alice",
        )
    res = engine.rollback_file(
        project_id, file_id=fid, version_id=v1["id"], confirm=True,
        expected_revision_no=2, actor="alice", comment="回到 v1",
    )
    assert res["revision_no"] == 3
    assert store.read_text(project_id, "a.txt")["text"] == "v1"
    chain = store.list_file_versions(project_id, file_id=fid)["items"]
    assert [i["revision_no"] for i in chain] == [3, 2, 1]
    assert chain[0]["change_type"] == "restored" and chain[0]["source"] == "file_rollback"
    rev = latest_revision(db, "default", project_id)
    assert rev["source"] == "file_rollback"
    review = db.query(
        "SELECT scope, action, reason_code FROM artifact_review "
        "WHERE tenant_id = ? AND project_id = ? AND action = 'restore' "
        "ORDER BY created_at DESC LIMIT 1",
        ("default", project_id),
    )
    assert review and review[0][0] == "project" and review[0][2] == "version_rollback"

    # 删除后回退恢复：延续原 file_id 与版本链
    deleted = engine.user_delete(project_id, file_id=fid, actor="alice")
    assert deleted["revision_no"] == 4
    assert store.list_files(project_id) == []
    prev = engine.rollback_preview(project_id, file_id=fid, version_id=v1["id"])
    assert prev["is_deleted"] is True and prev["action"] == "restore_deleted"
    assert prev["expected_revision_no"] == 4
    res2 = engine.rollback_file(
        project_id, file_id=fid, version_id=v1["id"], confirm=True,
        expected_revision_no=4, actor="alice",
    )
    assert res2["revision_no"] == 5
    files = store.list_files(project_id)
    assert files[0]["path"] == "a.txt" and files[0]["file_id"] == fid
    assert files[0]["revision_no"] == 5
    assert store.read_text(project_id, "a.txt")["text"] == "v1"


def test_project_revision_restore_preview_execute_and_history_unchanged(db):
    store, service, engine, project_id = _setup(db)
    engine.user_upload(project_id, "a.txt", b"a-old", "text/plain", actor="alice")
    engine.user_upload(project_id, "b.txt", b"b-old", "text/plain", actor="alice")
    revs = db.query(
        "SELECT seq, id, source FROM project_revision WHERE tenant_id = ? AND project_id = ? "
        "ORDER BY seq",
        ("default", project_id),
    )
    target_seq, target_id, _ = revs[-1]
    target_items_before = db.query(
        "SELECT file_id, path, sha256, file_revision_no FROM project_revision_item "
        "WHERE tenant_id = ? AND project_id = ? AND revision_id = ? ORDER BY path",
        ("default", project_id, target_id),
    )
    a_fid = store.list_files(project_id)[0]["file_id"]
    b_fid = next(i["file_id"] for i in store.list_files(project_id) if i["path"] == "b.txt")
    engine.user_upload(project_id, "a.txt", b"a-new", "text/plain", actor="alice")
    engine.user_upload(project_id, "c.txt", b"c-new", "text/plain", actor="alice")
    engine.user_delete(project_id, path="b.txt", actor="alice")
    preview = engine.restore_preview(project_id, target_id)
    assert preview["counts"] == {"add": 1, "overwrite": 1, "delete": 1, "unchanged": 0}
    assert preview["target_revision"]["seq"] == target_seq
    current_seq = preview["current_project_revision_seq"]
    items = engine.restore_preview_items(project_id, target_id, action="delete")
    assert items["items"][0]["path"] == "c.txt"
    with pytest.raises(ChangeConflict):
        engine.restore_revision(
            project_id, target_id, confirm=True, expected_project_revision_seq=current_seq - 1,
            actor="alice",
        )
    with pytest.raises(ChangeError):
        engine.restore_revision(
            project_id, target_id, confirm=False, expected_project_revision_seq=current_seq,
            actor="alice",
        )
    res = engine.restore_revision(
        project_id, target_id, confirm=True, expected_project_revision_seq=current_seq,
        actor="alice", comment="恢复到旧修订",
    )
    assert res["parent_revision_id"] == target_id
    files = {i["path"]: i for i in store.list_files(project_id)}
    assert set(files) == {"a.txt", "b.txt"}
    assert store.read_text(project_id, "a.txt")["text"] == "a-old"
    assert store.read_text(project_id, "b.txt")["text"] == "b-old"
    assert files["b.txt"]["file_id"] == b_fid  # 恢复原 file_id 并延续版本链
    assert files["b.txt"]["revision_no"] >= 2
    assert files["a.txt"]["file_id"] == a_fid and files["a.txt"]["revision_no"] == 3
    # 历史修订不被修改
    target_items_after = db.query(
        "SELECT file_id, path, sha256, file_revision_no FROM project_revision_item "
        "WHERE tenant_id = ? AND project_id = ? AND revision_id = ? ORDER BY path",
        ("default", project_id, target_id),
    )
    assert target_items_after == target_items_before
    new_rev = latest_revision(db, "default", project_id)
    assert new_rev["source"] == "project_restore" and new_rev["parent_revision_id"] == target_id


def test_route_permissions_dev_and_login_modes(db, monkeypatch):
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    alice = {"x-cq-user": "alice", "x-cq-role": "member"}
    bob = {"x-cq-user": "bob", "x-cq-role": "member"}
    carol = {"x-cq-user": "carol", "x-cq-role": "member"}
    admin = {"x-cq-user": "root", "x-cq-role": "admin"}
    created = client.post(
        "/projects", json={"name": "权限项目", "employee_id": "emp-1"}, headers=alice,
    )
    project_id = created.json()["project"]["id"]
    for user, role in (("bob", "viewer"), ("carol", "member")):
        assert client.post(
            f"/projects/{project_id}/members", json={"user_id": user, "role": role}, headers=alice,
        ).status_code == 200
    up = client.post(
        f"/projects/{project_id}/files", data={"path": "x.txt"},
        files={"file": ("x.txt", b"hello", "text/plain")}, headers=carol,
    )
    assert up.status_code == 200, up.text
    fid = up.json()["file"]["file_id"]
    assert up.json()["file"]["revision_no"] == 1
    # viewer 不能上传/删除/审查动作
    assert client.post(
        f"/projects/{project_id}/files", data={"path": "v.txt"},
        files={"file": ("v.txt", b"no", "text/plain")}, headers=bob,
    ).status_code == 403
    assert client.delete(
        f"/projects/{project_id}/files", params={"path": "x.txt"}, headers=bob,
    ).status_code == 403
    # 准备一个待审查提案（直接经由 ChangeService，同库同租户）
    store = ProjectStore(db)
    service = ChangeService(db, store=store)
    p1 = service.stage_write(project_id, "x.txt", b"agent-change", "text/plain",
                             ChangeContext(session_id="s1", employee_id="emp-1", turn_key="t1"))
    cs_id = p1["change_set_id"]
    detail = client.get(f"/projects/{project_id}/changes/{cs_id}", headers=bob)
    assert detail.status_code == 200
    assert detail.json()["open"] is True
    # 路由列表/Detail/Diff
    listing = client.get(f"/projects/{project_id}/changes", headers=bob)
    assert listing.status_code == 200 and listing.json()["items"][0]["id"] == cs_id
    diff = client.get(
        f"/projects/{project_id}/changes/{cs_id}/diff",
        params={"file_id": p1["file_id"]}, headers=bob,
    )
    assert diff.status_code == 200 and diff.json()["binary"] is False
    # viewer 接受/拒绝/暂缓/放弃被拒绝
    for action in ("accept", "reject", "hold", "supersede"):
        resp = client.post(
            f"/projects/{project_id}/changes/{cs_id}/{action}", json={}, headers=bob,
        )
        assert resp.status_code == 403, (action, resp.text)
    # 普通成员 carol 可接受 + 审计显式 actor（不触发 require_proxy_admin）
    accepted = client.post(
        f"/projects/{project_id}/changes/{cs_id}/accept",
        json={"file_ids": [p1["file_id"]], "idempotency_key": "http-k1"}, headers=carol,
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["project_revision_seq"] >= 3
    assert client.get(
        f"/projects/{project_id}/files/text", params={"path": "x.txt"}, headers=bob,
    ).json()["text"] == "agent-change"
    audit_rows = db.query(
        "SELECT actor, payload FROM audit_event WHERE tenant_id = ? "
        "AND event_type = ? ORDER BY ts DESC LIMIT 20",
        ("default", "admin_action"),
    )
    audit = next(
        (
            row for row in audit_rows
            if "file_change_accept" in (
                row[1] if isinstance(row[1], str) else json.dumps(row[1], ensure_ascii=False)
            )
        ),
        None,
    )
    assert audit and "carol" in str(audit[0])
    assert "file_change_accept" in (
        audit[1] if isinstance(audit[1], str) else json.dumps(audit[1], ensure_ascii=False)
    )
    # 重复幂等键经 HTTP 回放首次结果
    replay = client.post(
        f"/projects/{project_id}/changes/{cs_id}/accept",
        json={"file_ids": [p1["file_id"]], "idempotency_key": "http-k1"}, headers=carol,
    )
    assert replay.status_code == 200
    assert replay.json()["project_revision_seq"] == accepted.json()["project_revision_seq"]
    # 列表/预览接口
    files_resp = client.get(f"/projects/{project_id}/files", headers=bob).json()["items"]
    assert files_resp[0]["file_id"] == fid and "pending_changes" in files_resp[0]
    versions = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": fid}, headers=bob,
    )
    assert versions.status_code == 200 and len(versions.json()["items"]) == 2
    revs = client.get(f"/projects/{project_id}/revisions", headers=bob)
    assert revs.status_code == 200 and revs.json()["items"][0]["source"] == "change_accept"
    prev = client.get(
        f"/projects/{project_id}/files/rollback-preview",
        params={"file_id": fid, "version_id": versions.json()["items"][-1]["id"]}, headers=bob,
    )
    assert prev.status_code == 200 and prev.json()["action"] == "overwrite"
    # 成员可回退（写权限），viewer 不行
    rollback_body = {
        "file_id": fid, "version_id": versions.json()["items"][-1]["id"],
        "confirm": True, "expected_revision_no": 2,
    }
    assert client.post(
        f"/projects/{project_id}/files/rollback", json=rollback_body, headers=bob,
    ).status_code == 403
    rolled = client.post(
        f"/projects/{project_id}/files/rollback", json=rollback_body, headers=carol,
    )
    assert rolled.status_code == 200, rolled.text

    # 开发模式（关闭代理鉴权）：任意用户视为 owner
    monkeypatch.delenv("CQ_REQUIRE_PROXY_AUTH", raising=False)
    dev_client = TestClient(build_component_app("kernel"))
    proj2 = dev_client.post(
        "/projects", json={"name": "开发模式项目", "employee_id": "emp-1"},
    ).json()["project"]["id"]
    offer2 = service.stage_write(
        proj2, "dev.txt", b"dev", "text/plain",
        ChangeContext(session_id="dev-s", employee_id="emp-1", turn_key="dev-t1"),
    )
    dev_ok = dev_client.post(
        f"/projects/{proj2}/changes/{offer2['change_set_id']}/accept", json={},
    )
    assert dev_ok.status_code == 200, dev_ok.text


def test_workspace_forwarding_dual_prefixes(db, monkeypatch):
    monkeypatch.delenv("CQ_REQUIRE_PROXY_AUTH", raising=False)
    from cangqing_product.bff import create_app

    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    kernel_app = build_component_app("kernel")
    bff = create_app(
        kernel_transport=httpx.ASGITransport(app=kernel_app),
        jwt_secret="test-secret-test-secret",
    )
    store = ProjectStore(db)
    project_id = store.create(name="路由项目", employee_id="emp-1", owner_id="dev")["id"]
    headers = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=bff), base_url="http://bff",
        ) as client:
            for prefix in ("/api/projects", "/api/kernel/projects"):
                resp = await client.get(f"{prefix}/{project_id}/changes", headers=headers)
                assert resp.status_code == 200, (prefix, resp.status_code, resp.text)
                revs = await client.get(f"{prefix}/{project_id}/revisions", headers=headers)
                assert revs.status_code == 200, (prefix, revs.status_code, revs.text)

    asyncio.run(scenario())


def test_read_lock_blocks_write_and_agent_read_tools_and_stream_release(db, monkeypatch):
    store, service, engine, project_id = _setup(db)
    engine.user_upload(project_id, "a.txt", b"hello", "text/plain", actor="alice")
    lock = ProjectLock(db)
    from cangqing_product.runtime.kernel.llm.base import ToolCall
    from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools

    # 读锁持有期间写操作等待超时
    read = lock.acquire_read(project_id, wait_seconds=0.2)
    try:
        with pytest.raises(ProjectLockTimeout):
            engine.user_upload(project_id, "b.txt", b"blocked", "text/plain", actor="alice")
    finally:
        read.release()
    # 写锁持有期间 HTTP 文件列表等待超时返回 503/409，Agent 读工具返回明确错误
    lease_w = lock.acquire_write(project_id, wait_seconds=0.2)
    try:
        client = TestClient(build_component_app("kernel"))
        resp = client.get(f"/projects/{project_id}/files")
        assert resp.status_code in (409, 503)
        session = store.create_session(project_id, "alice")

        async def call_tool_locked():
            _specs, fns = await build_builtin_tools(
                db, "emp-1", [], session_id=session["session_id"], user_id="alice",
            )
            return await fns["project.read_file"](ToolCall(
                id="2", name="project.read_file", args={"path": "a.txt"},
            ))

        result = asyncio.run(call_tool_locked())
        assert result.get("error")
    finally:
        lease_w.release()
    # 下载/预览流式响应结束后读租约释放（后台任务执行完，可立即获取写锁）
    client = TestClient(build_component_app("kernel"))
    dl = client.get(f"/projects/{project_id}/download")
    assert dl.status_code == 200 and dl.content
    write = lock.acquire_write(project_id, wait_seconds=0.2)
    write.release()
    preview = client.get(f"/projects/{project_id}/file", params={"path": "a.txt"})
    assert preview.status_code == 200 and preview.content == b"hello"
    write = lock.acquire_write(project_id, wait_seconds=0.2)
    write.release()


def test_kb_cleanup_on_commit_not_on_staging(db, monkeypatch):
    store, service, engine, project_id = _setup(db)
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

    calls: list[tuple[str, str | None]] = []
    original = KnowledgeStore.delete_project_documents

    def spy(self, project_id_arg, rel_path=None):
        calls.append((project_id_arg, rel_path))
        return original(self, project_id_arg, rel_path)

    monkeypatch.setattr(KnowledgeStore, "delete_project_documents", spy)
    offer = service.stage_write(project_id, "kb.md", b"content", "text/markdown", _ctx())
    assert calls == []  # staging 阶段不触发知识库清理/入库
    service.accept_change_set(project_id, offer["change_set_id"], actor="alice")
    assert any(path == "kb.md" for _pid, path in calls)
    calls.clear()
    engine.user_upload(project_id, "kb.md", b"updated", "text/markdown", actor="alice")
    assert any(path == "kb.md" for _pid, path in calls)
    calls.clear()
    engine.user_delete(project_id, path="kb.md", actor="alice")
    assert any(path == "kb.md" for _pid, path in calls)


def test_non_default_tenant_storage_root_and_permissions(db):
    from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
    from cangqing_product.runtime.storage.tenant import tenant_projects_root
    from pathlib import Path

    data_root = Path(db.query("SELECT 1") and os.environ["CQ_DATA_DIR"])
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES ('emp-t', '租户员工', 'pack', '1', 'active', '{}', 'tenant-x')"
    )
    store = ProjectStore(db, data_root=data_root, tenant_id="tenant-x")
    project = store.create(name="租户项目", employee_id="emp-t", owner_id="alice")
    service = ChangeService(db, tenant_id="tenant-x", store=store)
    result = service.stage_write(
        project["id"], "tenant.txt", b"tenant-data", "text/plain",
        ChangeContext(session_id="s-t", employee_id="emp-t", turn_key="t-1"),
    )
    expected_root = tenant_projects_root(data_root, "tenant-x")
    assert (expected_root / ".staging" / result["change_set_id"]).is_dir()
    assert (expected_root / ".blobs").is_dir()
    # 默认租户根下不出现该租户数据
    default_root = tenant_projects_root(data_root, "default")
    assert not (default_root / ".staging" / result["change_set_id"]).exists()


def test_large_project_revision_manifest_and_pagination_performance(db):
    import time as _time
    from cangqing_product.runtime.kernel.projects.revisions import (
        create_project_revision, list_revision_items, list_revisions,
    )

    store, service, engine, project_id = _setup(db)
    # 直接写入 300 个正式文件（模拟大项目存量），生成基线修订并验证规模与分页
    now = "2026-01-01T00:00:00+00:00"
    rows = []
    for index in range(300):
        path = f"bulk/file-{index:04d}.txt"
        content = f"content-{index}".encode()
        sha, rel = store.blobs.put(content)
        rows.append((f"row-{index}", project_id, path, len(content), sha, "text/plain", now, "default"))
    with db.transaction():
        db.executemany(
            "INSERT INTO project_file (id, project_id, path, size, sha256, content_type, "
            "created_at, tenant_id) VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
    db.execute("DELETE FROM project_revision WHERE tenant_id = 'default' AND project_id = ?", (project_id,))
    started = _time.monotonic()
    store.ensure_baseline(project_id)
    db.execute(
        "UPDATE project_file SET file_id = id, revision_no = 1 WHERE tenant_id = 'default' AND project_id = ?",
        (project_id,),
    )
    with db.transaction():
        rev = create_project_revision(
            db, tenant_id="default", project_id=project_id, source="baseline",
        )
    elapsed = _time.monotonic() - started
    assert rev["file_count"] == 300 and elapsed < 10.0
    page = list_revision_items(db, "default", project_id, rev["id"], limit=50)
    assert len(page["items"]) == 50 and page["has_more"] and page["next_cursor"]
    page2 = list_revision_items(
        db, "default", project_id, rev["id"], limit=50, cursor=page["next_cursor"],
    )
    assert len(page2["items"]) == 50 and page2["items"][0]["path"] > page["items"][-1]["path"]
    revs = list_revisions(db, "default", project_id, limit=10)
    assert revs["items"] and revs["items"][0]["file_count"] == 300
    preview = engine.restore_preview(project_id, rev["id"])
    assert preview["counts"]["unchanged"] == 300


def test_project_delete_protection_and_cleanup(db):
    store, service, engine, project_id = _setup(db)
    engine.user_upload(project_id, "a.txt", b"x", "text/plain", actor="alice")
    offer = service.stage_write(project_id, "a.txt", b"y", "text/plain", _ctx())
    # 有效锁租约 -> 拒绝删除
    lease = ProjectLock(db).acquire_write(project_id)
    try:
        with pytest.raises(ProjectError):
            store.delete(project_id)
    finally:
        lease.release()
    # 未终结 Apply -> 拒绝删除
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO artifact_apply_log (id, tenant_id, project_id, scope, apply_status, "
        "cleanup_status, recovery_state, plan, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("apply-unsettled", "default", project_id, "change_set", "prepared",
         "pending", "none", "{}", now, now),
    )
    with pytest.raises(ProjectError):
        store.delete(project_id)
    db.execute("DELETE FROM artifact_apply_log WHERE id = 'apply-unsettled'")
    # 清理后允许删除，并清理新表/目录/锁/幂等
    db.execute(
        "INSERT INTO api_idempotency (id, tenant_id, project_id, idempotency_key, operation, "
        "request_fingerprint, status, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
        ("idem-1", "default", project_id, "k", "accept", "fp", "completed", now, now),
    )
    assert store.delete(project_id) is True
    for table in (
        "artifact_change_set", "artifact_file_change", "artifact_review",
        "project_revision", "project_revision_item", "artifact_apply_log",
        "api_idempotency", "project_lock", "project_lock_lease",
    ):
        rows = db.query(
            f"SELECT COUNT(*) FROM {table} WHERE tenant_id = 'default' AND project_id = ?",
            (project_id,),
        )
        assert rows[0][0] == 0, table
    assert not (store.root / ".staging" / offer["change_set_id"]).exists()
    assert not (store.root / project_id).exists()
