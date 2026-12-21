"""历史版本保留期清理（默认 15 天）与手动删除版本。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.blobs import BlobStore
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.projects.errors import ChangeError
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    from _pg_support import create_pg_test_database, pg_admin_url

    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.delenv("CQ_PROJECT_VERSION_RETENTION_DAYS", raising=False)
    admin_url = pg_admin_url()
    drop = None
    if admin_url:
        database, drop = create_pg_test_database(admin_url, monkeypatch)
    else:
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/retention.db")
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


def _ctx(turn="t1", session="s1"):
    return ChangeContext(
        session_id=session, employee_id="emp-1", turn_key=turn,
        origin_type="web_session", origin_id=session,
    )


def _seed_three_versions(db):
    store = ProjectStore(db)
    project = store.create(name="版本保留", employee_id="emp-1", owner_id="alice")
    project_id = project["id"]
    service = ChangeService(db, store=store)
    for idx in range(1, 4):
        staged = service.stage_write(
            project_id, "a.txt", f"v{idx}\n".encode(), "text/plain", _ctx(turn=f"t{idx}"),
        )
        service.accept_change_set(project_id, staged["change_set_id"], actor="alice")
    files = store.list_files(project_id)
    assert len(files) == 1
    return store, project_id, files[0]["file_id"]


def test_cleanup_expired_versions_keeps_latest(db):
    store, project_id, file_id = _seed_three_versions(db)
    versions = store.list_file_versions(project_id, file_id=file_id)["items"]
    assert len(versions) == 3
    old_cutoff = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    for version in versions[1:]:
        db.execute(
            "UPDATE project_file_version SET created_at = ? WHERE tenant_id = ? AND id = ?",
            (old_cutoff, db.tenant_id, version["id"]),
        )
    blobs = BlobStore(store.root)
    report = blobs.cleanup_expired_versions(db, db.tenant_id)
    assert report["removed_versions"] == 2
    remain = store.list_file_versions(project_id, file_id=file_id)["items"]
    # 过期版本行保留用于前端展示，但标记 cleaned；最新一版始终未清理
    assert len(remain) == 3
    by_id = {item["id"]: item for item in remain}
    assert by_id[versions[0]["id"]]["cleaned"] is False
    assert by_id[versions[0]["id"]]["is_current"] is True
    assert by_id[versions[1]["id"]]["cleaned"] is True
    assert by_id[versions[2]["id"]]["cleaned"] is True
    # 清理后预览/读取返回“版本文件已被清理”
    from cangqing_product.runtime.kernel.projects import ProjectError

    with pytest.raises(ProjectError) as cleaned:
        store.version_path(project_id, versions[1]["id"])
    assert "版本文件已被清理" in str(cleaned.value)

    # 幂等重复执行不再清理
    again = blobs.cleanup_expired_versions(db, db.tenant_id)
    assert again["removed_versions"] == 0


def test_cleanup_respects_disabled_and_recent(db, monkeypatch):
    store, _project_id, _file_id = _seed_three_versions(db)
    blobs = BlobStore(store.root)
    report = blobs.cleanup_expired_versions(db, db.tenant_id)
    assert report["removed_versions"] == 0
    monkeypatch.setenv("CQ_PROJECT_VERSION_RETENTION_DAYS", "0")
    skipped = blobs.cleanup_expired_versions(db, db.tenant_id)
    assert skipped["skipped"] is True


def test_delete_version_api_permission_and_latest_protection(db, monkeypatch):
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.services.app import build_component_app

    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    alice = {"x-cq-user": "alice", "x-cq-role": "member"}
    bob = {"x-cq-user": "bob", "x-cq-role": "member"}
    project_id = client.post(
        "/projects", json={"name": "删除版本", "employee_id": "emp-1"}, headers=alice,
    ).json()["project"]["id"]
    assert client.post(
        f"/projects/{project_id}/members", json={"user_id": "bob", "role": "viewer"},
        headers=alice,
    ).status_code == 200
    up = client.post(
        f"/projects/{project_id}/files", data={"path": "a.txt"},
        files={"file": ("a.txt", b"v1\n", "text/plain")}, headers=alice,
    )
    assert up.status_code == 200, up.text
    file_id = up.json()["file"]["file_id"]
    store = ProjectStore(db)
    service = ChangeService(db, store=store)
    staged = service.stage_write(project_id, "a.txt", b"v2\n", "text/plain", _ctx())
    service.accept_change_set(project_id, staged["change_set_id"], actor="alice")
    versions = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": file_id}, headers=alice,
    ).json()["items"]
    assert len(versions) == 2
    latest, old = versions[0]["id"], versions[1]["id"]

    # viewer 不能删除
    assert client.delete(
        f"/projects/{project_id}/files/versions/{old}", headers=bob,
    ).status_code == 403
    # 最新一版不可删除
    protected = client.delete(
        f"/projects/{project_id}/files/versions/{latest}", headers=alice,
    )
    assert protected.status_code == 409
    # 删除旧版本成功并从列表消失
    deleted = client.delete(
        f"/projects/{project_id}/files/versions/{old}", headers=alice,
    )
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] == 1
    remain = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": file_id}, headers=alice,
    ).json()["items"]
    assert [v["id"] for v in remain] == [latest]
    # 重复删除返回 404（前端据此提示版本文件已被清理）
    missing = client.delete(
        f"/projects/{project_id}/files/versions/{old}", headers=alice,
    )
    assert missing.status_code == 404


def test_cleaned_version_api_returns_cleaned_message(db, monkeypatch):
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.services.app import build_component_app

    store, project_id, file_id = _seed_three_versions(db)
    versions = store.list_file_versions(project_id, file_id=file_id)["items"]
    old_cutoff = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    for version in versions[1:]:
        db.execute(
            "UPDATE project_file_version SET created_at = ? WHERE tenant_id = ? AND id = ?",
            (old_cutoff, db.tenant_id, version["id"]),
        )
    BlobStore(store.root).cleanup_expired_versions(db, db.tenant_id)
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    alice = {"x-cq-user": "alice", "x-cq-role": "member"}
    cleaned_id = versions[1]["id"]
    listed = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": file_id}, headers=alice,
    ).json()["items"]
    target = next(item for item in listed if item["id"] == cleaned_id)
    assert target["cleaned"] is True
    text = client.get(
        f"/projects/{project_id}/files/text",
        params={"version_id": cleaned_id}, headers=alice,
    )
    assert text.status_code == 404
    assert "版本文件已被清理" in text.text
    download = client.get(
        f"/projects/{project_id}/files/version",
        params={"version_id": cleaned_id, "inline": 1}, headers=alice,
    )
    assert download.status_code == 404
    assert "版本文件已被清理" in download.text


def test_restore_revision_blocked_when_referenced_version_deleted_or_cleaned(db):
    from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

    store, project_id, file_id = _seed_three_versions(db)
    engine = ApplyEngine(db, store=store)
    versions = store.list_file_versions(project_id, file_id=file_id)["items"]
    # 找到引用 V1 的历史修订
    row = db.query(
        "SELECT r.id FROM project_revision r "
        "JOIN project_revision_item i ON i.revision_id = r.id AND i.tenant_id = r.tenant_id "
        "WHERE r.tenant_id = ? AND r.project_id = ? AND i.file_id = ? "
        "AND i.file_revision_no = 1 ORDER BY r.seq ASC LIMIT 1",
        (db.tenant_id, project_id, file_id),
    )
    assert row
    target_rev = str(row[0][0])
    # 手动删除 V1 后：预览标记阻断，执行恢复报版本不可用
    store.delete_file_version(project_id, versions[-1]["id"])
    preview = engine.restore_preview(project_id, target_rev)
    assert preview["can_restore"] is False
    assert preview["blocked"][0]["file_revision_no"] == 1
    assert preview["blocked"][0]["reason"] == "deleted"
    latest_seq = int(db.query(
        "SELECT MAX(seq) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
        (db.tenant_id, project_id),
    )[0][0])
    with pytest.raises(ChangeError) as blocked:
        engine.restore_revision(
            project_id, target_rev, confirm=True,
            expected_project_revision_seq=latest_seq, actor="alice",
        )
    assert blocked.value.code == "revision_version_unavailable"

    # 到期清理（cleaned=1）同样阻断
    row2 = db.query(
        "SELECT r.id FROM project_revision r "
        "JOIN project_revision_item i ON i.revision_id = r.id AND i.tenant_id = r.tenant_id "
        "WHERE r.tenant_id = ? AND r.project_id = ? AND i.file_id = ? "
        "AND i.file_revision_no = 2 ORDER BY r.seq ASC LIMIT 1",
        (db.tenant_id, project_id, file_id),
    )
    assert row2
    db.execute(
        "UPDATE project_file_version SET cleaned = 1 WHERE tenant_id = ? AND id = ?",
        (db.tenant_id, versions[1]["id"]),
    )
    preview2 = engine.restore_preview(project_id, str(row2[0][0]))
    assert preview2["can_restore"] is False
    assert preview2["blocked"][0]["reason"] == "cleaned"


def test_multi_file_partial_restore_skips_deleted_version_and_keeps_current(db):
    from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

    store = ProjectStore(db)
    project = store.create(name="多文件恢复", employee_id="emp-1", owner_id="alice")
    project_id = project["id"]
    engine = ApplyEngine(db, store=store)
    engine.user_upload(project_id, "a.txt", b"a-old", "text/plain", actor="alice")
    engine.user_upload(project_id, "b.txt", b"b-old", "text/plain", actor="alice")
    target = db.query(
        "SELECT id, seq FROM project_revision WHERE tenant_id = ? AND project_id = ? "
        "ORDER BY seq DESC LIMIT 1",
        (db.tenant_id, project_id),
    )[0]
    target_rev, target_seq = str(target[0]), int(target[1])
    # 两个文件都更新，然后把 b.txt 的旧版本（target 引用）删除
    engine.user_upload(project_id, "a.txt", b"a-new", "text/plain", actor="alice")
    engine.user_upload(project_id, "b.txt", b"b-new", "text/plain", actor="alice")
    files = {item["path"]: item for item in store.list_files(project_id)}
    b_versions = store.list_file_versions(
        project_id, file_id=files["b.txt"]["file_id"],
    )["items"]
    store.delete_file_version(project_id, b_versions[-1]["id"])

    preview = engine.restore_preview(project_id, target_rev)
    assert preview["can_restore"] is False
    assert preview["usable_files"] == 1
    assert [b["path"] for b in preview["blocked"]] == ["b.txt"]
    assert preview["counts"]["overwrite"] == 1
    current_seq = int(db.query(
        "SELECT MAX(seq) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
        (db.tenant_id, project_id),
    )[0][0])
    # 默认整修订恢复被阻断
    with pytest.raises(ChangeError) as blocked:
        engine.restore_revision(
            project_id, target_rev, confirm=True,
            expected_project_revision_seq=current_seq, actor="alice",
        )
    assert blocked.value.code == "revision_version_unavailable"
    # 部分恢复：a 恢复到旧版，b 保持当前新版
    res = engine.restore_revision(
        project_id, target_rev, confirm=True,
        expected_project_revision_seq=current_seq, actor="alice",
        allow_partial=True,
    )
    assert res["partial"] is True
    assert [b["path"] for b in res["skipped"]] == ["b.txt"]
    assert store.read_text(project_id, "a.txt")["text"] == "a-old"
    assert store.read_text(project_id, "b.txt")["text"] == "b-new"


def test_delete_version_store_guard(db):
    store, project_id, file_id = _seed_three_versions(db)
    versions = store.list_file_versions(project_id, file_id=file_id)["items"]
    with pytest.raises(ChangeError) as latest:
        store.delete_file_version(project_id, versions[0]["id"])
    assert latest.value.code == "latest_version_protected"
    result = store.delete_file_version(project_id, versions[2]["id"])
    assert result["deleted"] == 1
    with pytest.raises(ChangeError) as missing:
        store.delete_file_version(project_id, versions[2]["id"])
    assert missing.value.status_code == 404
