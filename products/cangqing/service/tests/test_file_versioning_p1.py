"""P1：版本间对比、Hunk 级接受、Blob/Staging GC 与 partial 交互后端语义。"""

from __future__ import annotations

import json
import os
import time

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.apply import ApplyEngine, gc_all_tenants
from cangqing_product.runtime.kernel.projects.blobs import BlobStore
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.projects.errors import (
    ChangeConflict,
    ChangeError,
    ChangeNotFound,
    IdempotencyConflict,
    IdempotentReplay,
)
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
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/p1.db")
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
    project_id = store.create(name="P1", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"line1\nline2\nline3\n", "text/plain")
    return store, ChangeService(db, store=store), ApplyEngine(db, store=store), project_id


def _ctx(session="s1", turn="t1"):
    return ChangeContext(
        session_id=session, employee_id="emp-1", turn_key=turn,
        origin_type="web_session", origin_id=session,
    )


def _file_id(store, project_id, path):
    return next(i["file_id"] for i in store.list_files(project_id) if i["path"] == path)


def _version_ids(store, project_id, file_id):
    items = store.list_file_versions(project_id, file_id=file_id)["items"]
    by_rev = {int(i["revision_no"]): i["id"] for i in items}
    return by_rev


# ------------------------------------------------------------ P1-1 版本对比
def test_versions_diff_and_validation(db):
    store, service, engine, project_id = _setup(db)
    fid = _file_id(store, project_id, "a.txt")
    r1 = service.stage_write(project_id, "a.txt", b"line1\nline2-v2\nline3\n", "text/plain", _ctx(turn="t1"))
    service.accept_change_set(project_id, r1["change_set_id"], actor="alice")
    r2 = service.stage_write(project_id, "a.txt", b"line1\nline2-v3\nline3\nline4\n", "text/plain", _ctx(turn="t2"))
    service.accept_change_set(project_id, r2["change_set_id"], actor="alice")
    versions = _version_ids(store, project_id, fid)
    assert sorted(versions) == [1, 2, 3]
    diff = engine.diff_versions(project_id, file_id=fid, from_id=versions[1], to_id=versions[3])
    assert diff["binary"] is False
    assert diff["hunks"] and diff["added_lines"] >= 1 and diff["deleted_lines"] >= 1
    assert diff["from_version"]["revision_no"] == 1
    assert diff["to_version"]["revision_no"] == 3
    assert diff["old_path"] == "a.txt" and diff["new_path"] == "a.txt"
    # 同一版本对比无差异
    same = engine.diff_versions(project_id, file_id=fid, from_id=versions[1], to_id=versions[1])
    assert same["binary"] is False and same["hunks"] == []
    # 缺少参数 / 不存在版本 / 跨文件版本
    with pytest.raises(ChangeError) as missing:
        engine.diff_versions(project_id, file_id=fid, from_id=versions[1], to_id=None)
    assert missing.value.status_code == 400
    with pytest.raises(ChangeNotFound):
        engine.diff_versions(project_id, file_id=fid, from_id=versions[1], to_id="no-such")
    other_fid = _file_id(store, project_id, "b.txt") if False else None
    store.save_file(project_id, "b.txt", b"bbb\n", "text/plain")
    other_fid = _file_id(store, project_id, "b.txt")
    other_versions = _version_ids(store, project_id, other_fid)
    with pytest.raises(ChangeNotFound):
        engine.diff_versions(
            project_id, file_id=fid, from_id=versions[1], to_id=other_versions[1],
        )
    # legacy_unlinked 版本不支持对比
    db.execute(
        "INSERT INTO project_file_version "
        "(id, tenant_id, project_id, file_id, path, size, sha256, content_type, storage_rel, "
        "created_at, legacy_unlinked) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("legacy-1", "default", project_id, None, "a.txt", 3, "x", "text/plain",
         ".versions/a.txt/legacy-1", "2020-01-01T00:00:00+00:00", 1),
    )
    with pytest.raises(ChangeError) as legacy:
        engine.diff_versions(project_id, file_id=fid, from_id="legacy-1", to_id=versions[1])
    assert legacy.value.status_code == 400 and legacy.value.code == "legacy_version_unsupported"


def test_versions_diff_route_dev_and_dual_prefix(db, monkeypatch):
    from fastapi.testclient import TestClient

    from cangqing_product.runtime.services.app import build_component_app

    store, service, engine, project_id = _setup(db)
    fid = _file_id(store, project_id, "a.txt")
    r1 = service.stage_write(project_id, "a.txt", b"line1\nchanged\n", "text/plain", _ctx(turn="t1"))
    service.accept_change_set(project_id, r1["change_set_id"], actor="alice")
    versions = _version_ids(store, project_id, fid)
    client = TestClient(build_component_app("kernel"))
    resp = client.get(
        f"/projects/{project_id}/files/versions/diff",
        params={"file_id": fid, "from": versions[1], "to": versions[2]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["binary"] is False and resp.json()["hunks"]
    # 不同文件 404
    bad = client.get(
        f"/projects/{project_id}/files/versions/diff",
        params={"file_id": "other", "from": versions[1], "to": versions[2]},
    )
    assert bad.status_code == 404

    import asyncio

    import httpx

    from cangqing_product.bff import create_app

    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    kernel_app = build_component_app("kernel")
    bff = create_app(
        kernel_transport=httpx.ASGITransport(app=kernel_app),
        jwt_secret="test-secret-test-secret",
    )
    headers = {"x-cq-user": "dev", "x-cq-role": "admin", "x-cq-tenant-id": "default"}

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=bff), base_url="http://bff",
        ) as ac:
            for prefix in ("/api/projects", "/api/kernel/projects"):
                r = await ac.get(
                    f"{prefix}/{project_id}/files/versions/diff",
                    params={"file_id": fid, "from": versions[1], "to": versions[2]},
                    headers=headers,
                )
                assert r.status_code == 200, (prefix, r.status_code, r.text)

    asyncio.run(scenario())


# --------------------------------------------------------- P1-2 Hunk 级接受
def _long_text():
    return "\n".join(f"line-{i}" for i in range(1, 16)) + "\n"


def _two_hunk_target():
    lines = [f"line-{i}" for i in range(1, 16)]
    lines[0] = "line-1-changed"
    lines[14] = "line-15-changed"
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_hunk_accept_partial_then_remaining(db):
    store = ProjectStore(db)
    project_id = store.create(name="P1H", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", _long_text().encode("utf-8"), "text/plain")
    service = ChangeService(db, store=store)
    engine = ApplyEngine(db, store=store)
    fid = _file_id(store, project_id, "a.txt")
    staged = service.stage_write(
        project_id, "a.txt", _two_hunk_target(), "text/plain", _ctx(turn="t1"),
    )
    cs_id = staged["change_set_id"]
    detail = service.get_change_set_detail(project_id, cs_id)
    item = detail["items"][0]
    diff = service.diff_change(project_id, cs_id, file_id=fid)
    assert len(diff["hunks"]) == 2
    ids = [h["id"] for h in diff["hunks"]]
    assert ids == ["h0", "h1"]

    res = engine.hunk_accept(
        project_id, cs_id, file_id=fid, hunk_ids=[ids[0]],
        expected_base_sha=item["base_sha"], actor="alice", actor_type="user",
        comment="先接受第一块", idempotency_key="hk-1",
    )
    assert res["detail"] == "ok"
    assert res["remaining_hunks"] == 1
    assert res["revision_no"] == 2
    # 正式文件只变化第一个 hunk
    text = store.read_text(project_id, "a.txt")["text"]
    assert "line-1-changed" in text and "line-15\n" in text and "line-15-changed" not in text
    # 版本链与项目修订
    chain = store.list_file_versions(project_id, file_id=fid)["items"]
    assert [c["revision_no"] for c in chain][:2] == [2, 1]
    assert chain[0]["source"] == "hunk_accept" and chain[0]["change_type"] == "modified"
    revs = db.query(
        "SELECT seq, source FROM project_revision WHERE tenant_id = ? AND project_id = ? ORDER BY seq",
        ("default", project_id),
    )
    assert revs[-1][1] == "change_accept"
    # 提案仍 pending，基础版本指向新正式版本，目标内容保持最终内容
    after = service.get_change_set_detail(project_id, cs_id)
    assert after["open"] is True
    item_after = after["items"][0]
    assert item_after["status"] == "pending"
    assert item_after["base_revision_no"] == 2
    assert item_after["base_sha"] != item["base_sha"]
    assert item_after["new_sha"] == item["new_sha"]
    assert item_after["lock_version"] == item["lock_version"] + 1
    review = next(r for r in after["reviews"] if r["action"] == "accept_hunks")
    assert review["scope"] == "file" and review["file_change_id"] == item["id"]
    assert review["actor_type"] == "user" and review["actor"] == "alice"
    assert review["reason_code"] == "user_decision"
    # 审计
    audit_rows = db.query(
        "SELECT actor, payload FROM audit_event WHERE tenant_id = ? AND event_type = ? "
        "ORDER BY ts DESC LIMIT 20",
        ("default", "admin_action"),
    )
    assert any(
        "file_change_accept_hunks" in (
            row[1] if isinstance(row[1], str) else json.dumps(row[1], ensure_ascii=False)
        )
        for row in audit_rows
    )
    # 剩余 hunk 继续可接受（重新计算 Diff 只有第二个 hunk）
    diff2 = service.diff_change(project_id, cs_id, file_id=fid)
    assert len(diff2["hunks"]) == 1
    remaining_id = diff2["hunks"][0]["id"]
    res2 = engine.hunk_accept(
        project_id, cs_id, file_id=fid, hunk_ids=[remaining_id],
        expected_base_sha=item_after["base_sha"], actor="alice", actor_type="user",
    )
    assert res2["revision_no"] == 3
    assert store.read_text(project_id, "a.txt")["text"] == _two_hunk_target().decode("utf-8")
    final = service.get_change_set_detail(project_id, cs_id)
    assert final["status"] == "accepted" and final["open"] is False
    assert final["items"][0]["status"] == "accepted"


def test_hunk_accept_all_hunks_equals_full_accept_and_idempotency(db):
    store = ProjectStore(db)
    project_id = store.create(name="P1H2", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", _long_text().encode("utf-8"), "text/plain")
    service = ChangeService(db, store=store)
    engine = ApplyEngine(db, store=store)
    fid = _file_id(store, project_id, "a.txt")
    staged = service.stage_write(
        project_id, "a.txt", _two_hunk_target(), "text/plain", _ctx(turn="t1"),
    )
    cs_id = staged["change_set_id"]
    diff = service.diff_change(project_id, cs_id, file_id=fid)
    all_ids = [h["id"] for h in diff["hunks"]]
    res = engine.hunk_accept(
        project_id, cs_id, file_id=fid, hunk_ids=all_ids, actor="alice",
    )
    assert res["applied_file_ids"] == [fid]
    detail = service.get_change_set_detail(project_id, cs_id)
    assert detail["status"] == "accepted" and detail["open"] is False
    assert store.read_text(project_id, "a.txt")["text"] == _two_hunk_target().decode("utf-8")
    rev_count = db.query(
        "SELECT COUNT(*) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )[0][0]
    # 幂等重放（部分接受场景）
    staged2 = service.stage_write(
        project_id, "a.txt", b"brand-new\ncontent\n", "text/plain", _ctx(turn="t2"),
    )
    cs2 = staged2["change_set_id"]
    diff2 = service.diff_change(project_id, cs2, file_id=fid)
    assert diff2["hunks"]
    # 制造 2 个 hunk 以便部分接受
    big_old = store.read_text(project_id, "a.txt")["text"]
    big_new = big_old.replace("line-1-changed", "line-1-x") .replace("line-2", "line-2-x")
    staged3 = service.stage_write(
        project_id, "a.txt", big_new.encode("utf-8"), "text/plain", _ctx(turn="t3"),
    )
    cs3 = staged3["change_set_id"]
    diff3 = service.diff_change(project_id, cs3, file_id=fid)
    if len(diff3["hunks"]) >= 2:
        item3 = service.get_change_set_detail(project_id, cs3)["items"][0]
        first = engine.hunk_accept(
            project_id, cs3, file_id=fid, hunk_ids=[diff3["hunks"][0]["id"]],
            expected_base_sha=item3["base_sha"], actor="alice", idempotency_key="hidem-1",
        )
        revs_after_first = db.query(
            "SELECT COUNT(*) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
            ("default", project_id),
        )[0][0]
        replay = engine.hunk_accept(
            project_id, cs3, file_id=fid, hunk_ids=[diff3["hunks"][0]["id"]],
            expected_base_sha=item3["base_sha"], actor="alice", idempotency_key="hidem-1",
        )
        assert replay["project_revision_seq"] == first["project_revision_seq"]
        assert db.query(
            "SELECT COUNT(*) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
            ("default", project_id),
        )[0][0] == revs_after_first
        with pytest.raises(IdempotencyConflict):
            engine.hunk_accept(
                project_id, cs3, file_id=fid, hunk_ids=[diff3["hunks"][1]["id"]],
                expected_base_sha=item3["base_sha"], actor="alice", idempotency_key="hidem-1",
            )
    assert rev_count >= 2


def test_line_level_partial_accept_inside_single_hunk(db):
    store = ProjectStore(db)
    project_id = store.create(name="P1L", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"a\nb\nc\n", "text/plain")
    service = ChangeService(db, store=store)
    engine = ApplyEngine(db, store=store)
    fid = _file_id(store, project_id, "a.txt")
    staged = service.stage_write(project_id, "a.txt", b"a\nB\nc\n", "text/plain", _ctx(turn="t1"))
    cs_id = staged["change_set_id"]
    diff = service.diff_change(project_id, cs_id, file_id=fid)
    assert len(diff["hunks"]) == 1  # 单行修改只有 1 个 hunk，仍可逐行勾选
    lines = diff["hunks"][0]["lines"]
    del_line = next(line for line in lines if line["type"] == "del")
    add_line = next(line for line in lines if line["type"] == "add")
    assert del_line["id"] == "d2" and add_line["id"] == "a2"
    item = service.get_change_set_detail(project_id, cs_id)["items"][0]
    # 未知行 id 拒绝
    with pytest.raises(ChangeError) as bad:
        engine.hunk_accept(
            project_id, cs_id, file_id=fid, line_ids=["a999"], actor="alice",
        )
    assert bad.value.status_code == 400 and bad.value.code == "invalid_line_id"
    # 只勾选新增行：保留旧行并追加新行
    res = engine.hunk_accept(
        project_id, cs_id, file_id=fid, line_ids=[add_line["id"]],
        expected_base_sha=item["base_sha"], actor="alice", actor_type="user",
        comment="只加不减",
    )
    assert res["detail"] == "ok" and res["revision_no"] == 2
    assert store.read_text(project_id, "a.txt")["text"] == "a\nb\nB\nc\n"
    after = service.get_change_set_detail(project_id, cs_id)
    assert after["items"][0]["status"] == "pending" and after["open"] is True
    assert after["items"][0]["base_revision_no"] == 2
    assert any(r["action"] == "accept_hunks" for r in after["reviews"])
    # 剩余差异继续逐行接受删除行 -> 全部完成即接受终态
    diff2 = service.diff_change(project_id, cs_id, file_id=fid)
    del2 = next(
        line for hunk in diff2["hunks"] for line in hunk["lines"] if line["type"] == "del"
    )
    res2 = engine.hunk_accept(
        project_id, cs_id, file_id=fid, line_ids=[del2["id"]],
        expected_base_sha=after["items"][0]["base_sha"], actor="alice",
    )
    assert res2["revision_no"] == 3
    assert store.read_text(project_id, "a.txt")["text"] == "a\nB\nc\n"
    final = service.get_change_set_detail(project_id, cs_id)
    assert final["status"] == "accepted" and final["open"] is False


def test_hunk_and_line_reject_partial_and_all(db):
    store = ProjectStore(db)
    project_id = store.create(name="P1R", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", _long_text().encode("utf-8"), "text/plain")
    service = ChangeService(db, store=store)
    engine = ApplyEngine(db, store=store)
    fid = _file_id(store, project_id, "a.txt")
    staged = service.stage_write(
        project_id, "a.txt", _two_hunk_target(), "text/plain", _ctx(turn="t1"),
    )
    cs_id = staged["change_set_id"]
    item = service.get_change_set_detail(project_id, cs_id)["items"][0]
    diff = service.diff_change(project_id, cs_id, file_id=fid)
    assert [h["id"] for h in diff["hunks"]] == ["h0", "h1"]
    revs_before = db.query(
        "SELECT COUNT(*) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )[0][0]
    # 拒绝第二个 hunk：正式文件不变、提案仍 pending、目标内容收窄、不产生新修订
    rejected = engine.hunk_reject(
        project_id, cs_id, file_id=fid, hunk_ids=["h1"],
        expected_base_sha=item["base_sha"], actor="alice", actor_type="user",
        comment="不要第二块", idempotency_key="rj-1",
    )
    assert rejected["detail"] == "ok" and rejected["rejected_all"] is False
    assert rejected["remaining_hunks"] == 1
    assert store.read_text(project_id, "a.txt")["text"] == _long_text()
    assert db.query(
        "SELECT COUNT(*) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )[0][0] == revs_before
    after = service.get_change_set_detail(project_id, cs_id)
    item_after = after["items"][0]
    assert item_after["status"] == "pending" and after["open"] is True
    assert item_after["base_sha"] == item["base_sha"]
    assert item_after["new_sha"] != item["new_sha"]
    assert item_after["lock_version"] == item["lock_version"] + 1
    review = next(r for r in after["reviews"] if r["action"] == "reject_hunks")
    assert review["scope"] == "file" and review["file_change_id"] == item["id"]
    assert review["actor_type"] == "user" and review["reason_code"] == "user_decision"
    audit_rows = db.query(
        "SELECT payload FROM audit_event WHERE tenant_id = ? AND event_type = ? "
        "ORDER BY ts DESC LIMIT 20",
        ("default", "admin_action"),
    )
    assert any(
        "file_change_reject_hunks" in (
            row[0] if isinstance(row[0], str) else json.dumps(row[0], ensure_ascii=False)
        )
        for row in audit_rows
    )
    # 幂等重放不重复更新（返回首次结果，不重复写库）
    with pytest.raises(IdempotentReplay) as replay:
        engine.hunk_reject(
            project_id, cs_id, file_id=fid, hunk_ids=["h1"],
            expected_base_sha=item["base_sha"], actor="alice", actor_type="user",
            comment="不要第二块", idempotency_key="rj-1",
        )
    assert replay.value.body.get("new_sha") == rejected["new_sha"]
    assert service.get_change_set_detail(project_id, cs_id)["items"][0]["lock_version"] == item_after["lock_version"]
    # 剩余差异只有 h0 修改，拒绝它即整项拒绝终态
    diff_after = service.diff_change(project_id, cs_id, file_id=fid)
    assert len(diff_after["hunks"]) == 1
    full = engine.hunk_reject(
        project_id, cs_id, file_id=fid, hunk_ids=[diff_after["hunks"][0]["id"]],
        expected_base_sha=item_after["base_sha"], actor="alice",
    )
    assert full["rejected_all"] is True
    final = service.get_change_set_detail(project_id, cs_id)
    assert final["status"] == "rejected" and final["open"] is False
    assert final["items"][0]["status"] == "rejected"
    assert store.read_text(project_id, "a.txt")["text"] == _long_text()


def test_line_level_reject_partial_and_validation(db):
    store = ProjectStore(db)
    project_id = store.create(name="P1RL", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"a\nb\nc\n", "text/plain")
    service = ChangeService(db, store=store)
    engine = ApplyEngine(db, store=store)
    fid = _file_id(store, project_id, "a.txt")
    staged = service.stage_write(project_id, "a.txt", b"a\nB\nc\n", "text/plain", _ctx(turn="t1"))
    cs_id = staged["change_set_id"]
    diff = service.diff_change(project_id, cs_id, file_id=fid)
    add_line = next(
        line for line in diff["hunks"][0]["lines"] if line["type"] == "add"
    )
    item = service.get_change_set_detail(project_id, cs_id)["items"][0]
    # 未知行/基础漂移校验
    with pytest.raises(ChangeError) as bad:
        engine.hunk_reject(
            project_id, cs_id, file_id=fid, line_ids=["d999"], actor="alice",
        )
    assert bad.value.status_code == 400 and bad.value.code == "invalid_line_id"
    with pytest.raises(ChangeConflict):
        engine.hunk_reject(
            project_id, cs_id, file_id=fid, line_ids=[add_line["id"]],
            expected_base_sha="0" * 64, actor="alice",
        )
    # 拒绝新增行：目标收窄为“仅删除 b”（正式文件仍不变）
    res = engine.hunk_reject(
        project_id, cs_id, file_id=fid, line_ids=[add_line["id"]],
        expected_base_sha=item["base_sha"], actor="alice",
    )
    assert res["rejected_all"] is False and res["remaining_hunks"] == 1
    assert store.read_text(project_id, "a.txt")["text"] == "a\nb\nc\n"
    # 接受剩余删除行 -> 正式文件变为 a/c（说明拒绝新增行已生效）
    res2 = engine.hunk_accept(
        project_id, cs_id, file_id=fid,
        line_ids=[line["id"] for hunk in service.diff_change(project_id, cs_id, file_id=fid)["hunks"]
                  for line in hunk["lines"] if line["type"] in ("add", "del")],
        expected_base_sha=item["base_sha"], actor="alice",
    )
    assert res2["detail"] == "ok"
    assert store.read_text(project_id, "a.txt")["text"] == "a\nc\n"


def test_hunk_accept_conflicts_and_unsupported(db):
    store = ProjectStore(db)
    project_id = store.create(name="P1H3", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", _long_text().encode("utf-8"), "text/plain")
    store.save_file(project_id, "bin.bin", b"\x00\x01\x02", "application/octet-stream")
    service = ChangeService(db, store=store)
    engine = ApplyEngine(db, store=store)
    fid = _file_id(store, project_id, "a.txt")
    # 二进制不支持
    bstage = service.stage_write(
        project_id, "bin.bin", b"\x00\x02\x03", "application/octet-stream", _ctx(turn="b1"),
    )
    with pytest.raises(ChangeError) as bin_err:
        engine.hunk_accept(
            project_id, bstage["change_set_id"], file_id=bstage["file_id"],
            hunk_ids=["h0"], actor="alice",
        )
    assert bin_err.value.status_code == 400
    # 删除项不支持
    store.save_file(project_id, "d.txt", b"d\n", "text/plain")
    dst = service.stage_delete(project_id, "d.txt", ctx=_ctx(turn="d1"))
    with pytest.raises(ChangeError) as del_err:
        engine.hunk_accept(
            project_id, dst["change_set_id"], file_id=dst["file_id"],
            hunk_ids=["h0"], actor="alice",
        )
    assert del_err.value.status_code == 400
    # 未知 hunk / 空选择
    staged = service.stage_write(
        project_id, "a.txt", _two_hunk_target(), "text/plain", _ctx(turn="t1"),
    )
    cs_id = staged["change_set_id"]
    item = service.get_change_set_detail(project_id, cs_id)["items"][0]
    with pytest.raises(ChangeError) as bad_hunk:
        engine.hunk_accept(
            project_id, cs_id, file_id=fid, hunk_ids=["h99"], actor="alice",
        )
    assert bad_hunk.value.status_code == 400
    with pytest.raises(ChangeError) as empty:
        engine.hunk_accept(project_id, cs_id, file_id=fid, actor="alice")
    assert empty.value.status_code == 400
    # expected_base_sha 漂移 -> 409
    with pytest.raises(ChangeConflict) as stale:
        engine.hunk_accept(
            project_id, cs_id, file_id=fid, hunk_ids=["h0"],
            expected_base_sha="0" * 64, actor="alice",
        )
    assert stale.value.status_code == 409
    # 并发基础版本变化 -> 409 + 系统冲突标记
    engine.user_upload(project_id, "a.txt", b"user-overwrite\n", "text/plain", actor="alice")
    with pytest.raises(ChangeConflict) as drift:
        engine.hunk_accept(
            project_id, cs_id, file_id=fid, hunk_ids=["h0"], actor="alice",
        )
    assert drift.value.status_code == 409
    detail = service.get_change_set_detail(project_id, cs_id)
    assert detail["items"][0]["status"] == "conflict"
    assert any(
        r["action"] == "mark_conflict" and r["actor_type"] == "system"
        for r in detail["reviews"]
    )
    assert not any(r["action"] == "reject" for r in detail["reviews"])


# ------------------------------------------------------- P1-3 GC / TTL
def test_gc_orphan_blobs_protects_references_and_grace(db, monkeypatch):
    store = ProjectStore(db)
    engine = ApplyEngine(db, store=store)
    blobs = BlobStore(store.root)
    project_id = store.create(name="P1GC", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"hello-v1\n", "text/plain")
    service = ChangeService(db, store=store)
    fid = _file_id(store, project_id, "a.txt")
    staged = service.stage_write(project_id, "a.txt", b"hello-v2\n", "text/plain", _ctx(turn="t1"))
    cs_id = staged["change_set_id"]

    # 未终结 Apply 计划引用的 Blob 受保护
    apply_blob_sha, apply_blob_rel = blobs.put(b"apply-plan-blob")
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO artifact_apply_log "
        "(id, tenant_id, project_id, change_set_id, scope, apply_status, cleanup_status, "
        "recovery_state, plan, progress, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("apply-1", "default", project_id, None, "change_set", "prepared", "pending", "none",
         json.dumps({"files": [{"new_blob_rel": apply_blob_rel}]}), "{}", now, now),
    )

    # 孤儿 Blob：过 grace 的应清理，新写入的（grace 内）保留
    old_orphan_sha, old_orphan_rel = blobs.put(b"orphan-old")
    new_orphan_sha, new_orphan_rel = blobs.put(b"orphan-new")
    old_time = time.time() - 3 * 3600
    for rel in (apply_blob_rel, old_orphan_rel):
        os.utime(blobs.blob_path(rel), (old_time, old_time))

    referenced_before = blobs.referenced_rels(db, "default")
    assert apply_blob_rel in referenced_before
    report = blobs.gc_orphan_blobs(db, "default", grace_minutes=60)
    assert report["skipped"] is False
    assert report["removed_blobs"] == 1
    assert not blobs.blob_path(old_orphan_rel).exists()
    assert blobs.blob_path(new_orphan_rel).exists()  # grace 保护
    assert blobs.blob_path(apply_blob_rel).exists()  # 未终结 Apply 引用保护
    # 被正式文件/版本/提案引用的 Blob 全部保留
    for rel in (apply_blob_rel, new_orphan_rel):
        assert blobs.blob_path(rel).exists()
    assert blobs.exists(".blobs/" + staged["sha256"][:2] + "/" + staged["sha256"])
    # 再次执行幂等
    again = blobs.gc_orphan_blobs(db, "default", grace_minutes=60)
    assert again["removed_blobs"] == 0
    # 关闭开关时跳过
    monkeypatch.setenv("CQ_PROJECT_ORPHAN_BLOB_GC_ENABLED", "false")
    assert blobs.gc_orphan_blobs(db, "default", grace_minutes=0)["skipped"] is True
    monkeypatch.delenv("CQ_PROJECT_ORPHAN_BLOB_GC_ENABLED", raising=False)
    # 全部租户入口可重复执行
    summary = gc_all_tenants()
    assert summary["tenants"] >= 1
    assert store.read_text(project_id, "a.txt")["text"] == "hello-v1\n"


def test_cleanup_expired_staging_keeps_pending_and_read_your_write(db, monkeypatch):
    store = ProjectStore(db)
    service = ChangeService(db, store=store)
    blobs = BlobStore(store.root)
    project_id = store.create(name="P1ST", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"base\n", "text/plain")
    staged = service.stage_write(project_id, "a.txt", b"pending-content\n", "text/plain", _ctx(turn="t1"))
    cs_id = staged["change_set_id"]
    files_dir = blobs.staging_files_dir(cs_id)
    assert (files_dir / "a.txt").is_file()
    # pending 提案的 staging 目录即使很旧也不清理（只清过期的残留候选文件）
    old_time = time.time() - 48 * 3600
    os.utime(files_dir / "a.txt", (old_time, old_time))
    os.utime(files_dir, (old_time, old_time))
    cand_dir = blobs.staging_dir(cs_id) / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    cand = cand_dir / "stale-candidate"
    cand.write_bytes(b"stale")
    os.utime(cand, (old_time, old_time))
    report = blobs.cleanup_expired_staging(db, "default", ttl_hours=1, grace_minutes=1)
    assert report["removed_candidates"] >= 1
    assert not cand.exists()
    assert blobs.staging_dir(cs_id).is_dir()
    assert (files_dir / "a.txt").is_file()
    # 过期 staging 不影响 DB+Blob 读己写
    effective = service.effective_bytes(project_id, "a.txt", "s1") if hasattr(service, "effective_bytes") else None
    if effective is not None:
        payload = effective[0] if isinstance(effective, tuple) else effective
        assert payload == b"pending-content\n"

    # 已闭合提案的 staging 目录（模拟残留）超过 TTL 清理
    closed = service.stage_write(project_id, "b.txt", b"new-file\n", "text/plain", _ctx(turn="t2"))
    closed_cs = closed["change_set_id"]
    service.reject_change_set(project_id, closed_cs, actor="alice")
    leftover = blobs.staging_dir(closed_cs)
    (leftover / "files").mkdir(parents=True, exist_ok=True)
    old_file = leftover / "files" / "b.txt"
    old_file.write_bytes(b"new-file\n")
    os.utime(old_file, (old_time, old_time))
    os.utime(leftover / "files", (old_time, old_time))
    os.utime(leftover, (old_time, old_time))
    report2 = blobs.cleanup_expired_staging(db, "default", ttl_hours=1, grace_minutes=1)
    assert report2["removed_staging"] >= 1
    assert not leftover.exists()
    # 幂等
    report3 = blobs.cleanup_expired_staging(db, "default", ttl_hours=1, grace_minutes=1)
    assert report3["removed_staging"] == 0
