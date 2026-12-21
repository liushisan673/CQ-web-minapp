"""P3：版本标签（migration 067）与项目内操作记录时间线。"""

from __future__ import annotations

import json

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.projects.errors import ChangeError
from cangqing_product.runtime.kernel.projects.timeline import project_timeline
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
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/p3.db")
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


def test_migration_067_schema_registered(db):
    assert db.schema_current() is True
    assert "artifact_version_tag" in db.table_names()
    assert db.applied_versions() and "067" in db.applied_versions()


def test_version_tags_api_permissions_and_tenant_isolation(db, monkeypatch):
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.services.app import build_component_app

    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    alice = {"x-cq-user": "alice", "x-cq-role": "member"}
    bob = {"x-cq-user": "bob", "x-cq-role": "member"}
    carol = {"x-cq-user": "carol", "x-cq-role": "member"}
    project_id = client.post(
        "/projects", json={"name": "P3标签", "employee_id": "emp-1"}, headers=alice,
    ).json()["project"]["id"]
    for user, role in (("bob", "viewer"), ("carol", "member")):
        assert client.post(
            f"/projects/{project_id}/members", json={"user_id": user, "role": role},
            headers=alice,
        ).status_code == 200
    up = client.post(
        f"/projects/{project_id}/files", data={"path": "a.txt"},
        files={"file": ("a.txt", b"v1\n", "text/plain")}, headers=carol,
    )
    assert up.status_code == 200, up.text
    fid = up.json()["file"]["file_id"]
    # 第二个版本（经 ChangeService 接受）
    store = ProjectStore(db)
    service = ChangeService(db, store=store)
    staged = service.stage_write(project_id, "a.txt", b"v2\n", "text/plain", _ctx(turn="t1"))
    service.accept_change_set(project_id, staged["change_set_id"], actor="alice")
    versions = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": fid}, headers=bob,
    ).json()["items"]
    assert len(versions) == 2
    v2, v1 = versions[0]["id"], versions[1]["id"]
    assert versions[0].get("tags") == [] and versions[1].get("tags") == []

    # viewer 不能打标
    assert client.post(
        f"/projects/{project_id}/files/versions/{v1}/tags",
        json={"tag_name": "v1.0"}, headers=bob,
    ).status_code == 403
    # 成员打标 + 幂等重复
    added = client.post(
        f"/projects/{project_id}/files/versions/{v1}/tags",
        json={"tag_name": "v1.0"}, headers=carol,
    )
    assert added.status_code == 200, added.text
    assert added.json()["created"] is True
    dup = client.post(
        f"/projects/{project_id}/files/versions/{v1}/tags",
        json={"tag_name": "v1.0"}, headers=carol,
    )
    assert dup.status_code == 200 and dup.json()["created"] is False
    # 同文件其他版本同名标签冲突 409
    conflict = client.post(
        f"/projects/{project_id}/files/versions/{v2}/tags",
        json={"tag_name": "v1.0"}, headers=carol,
    )
    assert conflict.status_code == 409
    # 版本时间线返回 tags
    versions_after = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": fid}, headers=bob,
    ).json()["items"]
    by_id = {v["id"]: v for v in versions_after}
    assert by_id[v1]["tags"] == ["v1.0"] and by_id[v2]["tags"] == []
    # 审计
    audit_rows = db.query(
        "SELECT actor, payload FROM audit_event WHERE tenant_id = ? AND event_type = ? "
        "ORDER BY ts DESC LIMIT 20",
        ("default", "admin_action"),
    )
    assert any(
        "file_version_tag_add" in (
            row[1] if isinstance(row[1], str) else json.dumps(row[1], ensure_ascii=False)
        )
        for row in audit_rows
    )
    # 租户隔离：其它租户数据不出现在默认租户版本时间线
    db.execute(
        "INSERT INTO artifact_version_tag "
        "(id, tenant_id, project_id, file_id, version_id, tag_name, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        ("other-tag", "tenant-x", project_id, fid, v2, "外租户标签", "x", "2026-01-01T00:00:00+00:00"),
    )
    versions_iso = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": fid}, headers=bob,
    ).json()["items"]
    assert all("外租户标签" not in (v.get("tags") or []) for v in versions_iso)
    other_headers = {"x-cq-user": "alice", "x-cq-role": "member", "x-cq-tenant-id": "tenant-x"}
    other = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": fid}, headers=other_headers,
    )
    assert other.status_code in (403, 404)
    # legacy_unlinked 版本不支持标签
    db.execute(
        "INSERT INTO project_file_version "
        "(id, tenant_id, project_id, file_id, path, size, sha256, content_type, storage_rel, "
        "created_at, legacy_unlinked) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy-v", "default", project_id, None, "a.txt", 1, "x", "text/plain",
         ".versions/a.txt/legacy-v", "2020-01-01T00:00:00+00:00", 1),
    )
    with pytest.raises(ChangeError) as legacy:
        store.add_file_version_tag(project_id, "legacy-v", "old", "alice")
    assert legacy.value.status_code == 400
    # 删除标签：viewer 403；成员删除成功；不存在 404
    assert client.delete(
        f"/projects/{project_id}/files/versions/{v1}/tags/v1.0", headers=bob,
    ).status_code == 403
    deleted = client.delete(
        f"/projects/{project_id}/files/versions/{v1}/tags/v1.0", headers=carol,
    )
    assert deleted.status_code == 200 and deleted.json()["removed"] == 1
    missing = client.delete(
        f"/projects/{project_id}/files/versions/{v1}/tags/v1.0", headers=carol,
    )
    assert missing.status_code == 404
    versions_final = client.get(
        f"/projects/{project_id}/files/versions", params={"file_id": fid}, headers=bob,
    ).json()["items"]
    assert all(v.get("tags") == [] for v in versions_final)


def test_project_file_history_grouped_paginated(db):
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.kernel.projects.timeline import project_file_history
    from cangqing_product.runtime.services.app import build_component_app

    store = ProjectStore(db)
    service = ChangeService(db, store=store)
    project_id = store.create(name="P3文件历史", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"a1\n", "text/plain")
    store.save_file(project_id, "b.txt", b"b1\n", "text/plain")
    files = {i["path"]: i for i in store.list_files(project_id)}
    fid_a, fid_b = files["a.txt"]["file_id"], files["b.txt"]["file_id"]
    for turn, content in (("t1", b"a2\n"), ("t2", b"a3\n")):
        st = service.stage_write(project_id, "a.txt", content, "text/plain", _ctx(turn=turn))
        service.accept_change_set(project_id, st["change_set_id"], actor="alice")
    # b.txt 删除产生墓碑版本（仍保留在按文件历史中）
    dst = service.stage_delete(project_id, "b.txt", ctx=_ctx(turn="t3"))
    service.accept_change_set(project_id, dst["change_set_id"], actor="alice")
    full = project_file_history(db, "default", project_id, page=1, page_size=10)
    assert full["total"] == 2
    by_id = {item["file_id"]: item for item in full["items"]}
    assert by_id[fid_a]["version_count"] == 3 and by_id[fid_a]["revision_no"] == 3
    assert by_id[fid_a]["live"] is True and by_id[fid_a]["deleted"] is False
    assert by_id[fid_b]["version_count"] == 2
    assert by_id[fid_b]["live"] is False and by_id[fid_b]["deleted"] is True
    # 分页：每页 1 条，互不重复，最新更新在前
    p1 = project_file_history(db, "default", project_id, page=1, page_size=1)
    p2 = project_file_history(db, "default", project_id, page=2, page_size=1)
    assert p1["total"] == 2 and p1["has_more"] is True and len(p1["items"]) == 1
    assert p2["has_more"] is False and len(p2["items"]) == 1
    assert p1["items"][0]["file_id"] != p2["items"][0]["file_id"]
    assert p1["items"][0]["latest_at"] >= p2["items"][0]["latest_at"]
    # 搜索
    filtered = project_file_history(db, "default", project_id, query="a.txt")
    assert filtered["total"] == 1 and filtered["items"][0]["file_id"] == fid_a
    # HTTP 路由
    client = TestClient(build_component_app("kernel"))
    resp = client.get(
        f"/projects/{project_id}/files/history", params={"page": 1, "page_size": 1},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 2 and len(body["items"]) == 1
    # 租户隔离
    assert project_file_history(db, "other-tenant", project_id, page=1, page_size=10)["total"] == 0


def test_project_timeline_events_permissions_and_pagination(db, monkeypatch):
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.services.app import build_component_app

    store = ProjectStore(db)
    service = ChangeService(db, store=store)
    project_id = store.create(name="P3时间线", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"line1\nline2\n", "text/plain")
    # 用户拒绝
    rej = service.stage_write(project_id, "a.txt", b"rejected-edit\n", "text/plain", _ctx(turn="t1"))
    service.reject_change_set(project_id, rej["change_set_id"], file_ids=[rej["file_id"]], actor="alice", comment="不改")
    # 接受修改
    acc = service.stage_write(project_id, "a.txt", b"line1\nline2-accepted\n", "text/plain", _ctx(turn="t2"))
    service.accept_change_set(project_id, acc["change_set_id"], actor="alice", comment="接受")
    # 系统冲突标记（两个会话同基础版本，先接受者胜，后到者标 conflict）
    c1 = service.stage_write(project_id, "a.txt", b"line1\nc1\n", "text/plain", _ctx(turn="s1-t1", session="s1"))
    c2 = service.stage_write(project_id, "a.txt", b"line1\nc2\n", "text/plain", _ctx(turn="s2-t1", session="s2"))
    service.accept_change_set(project_id, c1["change_set_id"], actor="alice")
    from cangqing_product.runtime.kernel.projects.errors import ChangeConflict

    with pytest.raises(ChangeConflict):
        service.accept_change_set(project_id, c2["change_set_id"], actor="bob")

    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    client = TestClient(build_component_app("kernel"))
    owner_headers = {"x-cq-user": "alice", "x-cq-role": "member"}
    viewer_headers = {"x-cq-user": "viewer", "x-cq-role": "member"}
    assert client.post(
        f"/projects/{project_id}/members", json={"user_id": "viewer", "role": "viewer"},
        headers=owner_headers,
    ).status_code == 200
    resp = client.get(f"/projects/{project_id}/timeline", params={"limit": 100}, headers=viewer_headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    items = data["items"]
    kinds = {item["kind"] for item in items}
    assert {"review", "revision", "version", "apply"} <= kinds, kinds
    # 倒序
    times = [item["created_at"] for item in items]
    assert times == sorted(times, reverse=True)
    # 用户拒绝与系统冲突标记区分
    reviews = [item for item in items if item["kind"] == "review"]
    assert any(r["action"] == "reject" and r["actor_type"] == "user" and r["actor"] == "alice" for r in reviews)
    assert any(r["action"] == "mark_conflict" and r["actor_type"] == "system" for r in reviews)
    assert any(r["action"] == "accept_hunks" for r in reviews) is False
    # 每条记录带关键上下文
    assert any(item["kind"] == "revision" and item.get("revision_id") for item in items)
    assert any(item["kind"] == "version" and item.get("file_id") for item in items)
    assert any(item["kind"] == "apply" and item.get("apply_id") for item in items)
    # 分页不重不漏
    page1 = client.get(f"/projects/{project_id}/timeline", params={"limit": 2}, headers=viewer_headers).json()
    assert len(page1["items"]) == 2 and page1["has_more"] is True and page1["next_cursor"]
    page2 = client.get(
        f"/projects/{project_id}/timeline",
        params={"limit": 2, "cursor": page1["next_cursor"]}, headers=viewer_headers,
    ).json()
    ids1 = {(i["kind"], i["id"]) for i in page1["items"]}
    ids2 = {(i["kind"], i["id"]) for i in page2["items"]}
    assert ids1.isdisjoint(ids2)
    # 租户隔离：其它租户查询为空
    other = project_timeline(db, "other-tenant", project_id, limit=20)
    assert other["items"] == []
    # 非项目成员不可读
    stranger = {"x-cq-user": "stranger", "x-cq-role": "member"}
    assert client.get(
        f"/projects/{project_id}/timeline", headers=stranger,
    ).status_code in (403, 404)


def test_project_timeline_include_rollback_and_admin_actions(db):
    store = ProjectStore(db)
    service = ChangeService(db, store=store)
    project_id = store.create(name="P3回退", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"v1\n", "text/plain")
    fid = next(i["file_id"] for i in store.list_files(project_id) if i["path"] == "a.txt")
    versions = {int(v["revision_no"]): v["id"] for v in store.list_file_versions(project_id, file_id=fid)["items"]}
    up = service.stage_write(project_id, "a.txt", b"v2\n", "text/plain", _ctx(turn="t1"))
    service.accept_change_set(project_id, up["change_set_id"], actor="alice")
    from cangqing_product.runtime.kernel.projects.apply import ApplyEngine

    engine = ApplyEngine(db, store=store)
    engine.rollback_file(
        project_id, file_id=fid, version_id=versions[1], confirm=True,
        expected_revision_no=2, actor="alice", actor_type="user",
    )
    tl = project_timeline(db, "default", project_id, limit=100)
    revisions = [i for i in tl["items"] if i["kind"] == "revision"]
    assert any(r["action"] == "file_rollback" for r in revisions)
    reviews = [i for i in tl["items"] if i["kind"] == "review"]
    assert any(r["action"] == "restore" and r["reason_code"] == "version_rollback" for r in reviews)
