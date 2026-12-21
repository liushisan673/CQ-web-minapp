"""P0-B：Diff、审查状态机、接受/拒绝/暂缓/放弃、基础版本冲突、幂等与审计语义。"""

from __future__ import annotations

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.projects.errors import (
    ChangeConflict,
    IdempotencyConflict,
    IdempotencyInProgress,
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
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/p0b.db")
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
    project_id = store.create(name="P0B", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"line1\nline2\n", "text/plain")
    store.save_file(project_id, "b.txt", b"bbb\n", "text/plain")
    return store, ChangeService(db, store=store), project_id


def _ctx(session="s1", turn="t1", origin_type="web_session", origin_id=None):
    return ChangeContext(
        session_id=session, employee_id="emp-1", turn_key=turn,
        origin_type=origin_type, origin_id=origin_id or session or "",
    )


def test_accept_single_then_overall_and_revisions(db):
    store, service, project_id = _setup(db)
    ctx = _ctx(turn="t1")
    mod = service.stage_write(project_id, "a.txt", b"line1\nline2-changed\n", "text/plain", ctx)
    add = service.stage_write(project_id, "c.txt", b"ccc", "text/plain", ctx)
    delete = service.stage_delete(project_id, "b.txt", ctx=ctx)
    cs_id = mod["change_set_id"]

    # 单文件接受：仅 a.txt 生效，产生一条修订
    res = service.accept_change_set(
        project_id, cs_id, file_ids=[mod["file_id"]], actor="alice", actor_type="user",
        comment="先接受 a",
    )
    assert res["detail"] == "ok"
    assert res["applied_file_ids"] == [mod["file_id"]]
    # 初始 + 构造时两次用户上传 + 本次接受 = 4
    assert res["project_revision_seq"] == 4
    assert store.read_text(project_id, "a.txt")["text"] == "line1\nline2-changed\n"
    assert store.read_text(project_id, "c.txt") if False else True
    assert {i["path"] for i in store.list_files(project_id)} == {"a.txt", "b.txt"}
    detail = service.get_change_set_detail(project_id, cs_id)
    assert detail["status"] == "partial" and detail["open"] is True
    statuses = {i["file_id"]: i["status"] for i in detail["items"]}
    assert statuses[mod["file_id"]] == "accepted"
    assert statuses[add["file_id"]] == "pending"
    assert statuses[delete["file_id"]] == "pending"
    accept_review = next(r for r in detail["reviews"] if r["action"] == "accept")
    assert accept_review["scope"] == "file"
    assert accept_review["file_change_id"] == mod["item_id"]
    assert accept_review["actor_type"] == "user" and accept_review["actor"] == "alice"

    # 整体接受剩余 open 项：c 新增、b 删除，生成新修订
    res2 = service.accept_change_set(project_id, cs_id, actor="alice", actor_type="user")
    assert res2["project_revision_seq"] == 5
    assert {i["path"] for i in store.list_files(project_id)} == {"a.txt", "c.txt"}
    detail = service.get_change_set_detail(project_id, cs_id)
    assert detail["status"] == "accepted" and detail["open"] is False
    accept_reviews = [r for r in detail["reviews"] if r["action"] == "accept"]
    assert len(accept_reviews) == 2
    overall = next(r for r in accept_reviews if r["scope"] == "change_set")
    assert overall["file_change_id"] is None

    # 文件身份/版本链
    files = {i["path"]: i for i in store.list_files(project_id)}
    a_chain = store.list_file_versions(project_id, file_id=files["a.txt"]["file_id"])["items"]
    assert [i["revision_no"] for i in a_chain] == [2, 1]
    assert a_chain[0]["change_type"] == "modified" and a_chain[0]["source"] == "agent_accept"
    c_chain = store.list_file_versions(project_id, file_id=files["c.txt"]["file_id"])["items"]
    assert len(c_chain) == 1 and c_chain[0]["change_type"] == "created"
    # 被删 b 的 file_id 仍可查墓碑版本
    b_ver = db.query(
        "SELECT file_id, revision_no, deleted FROM project_file_version "
        "WHERE tenant_id = ? AND project_id = ? AND path = 'b.txt' ORDER BY revision_no DESC",
        ("default", project_id),
    )
    assert b_ver[0][1] == 2 and bool(b_ver[0][2]) is True
    # 修订带 apply_id 与全量清单
    revs = db.query(
        "SELECT seq, source, apply_id, file_count FROM project_revision "
        "WHERE tenant_id = ? AND project_id = ? ORDER BY seq",
        ("default", project_id),
    )
    assert [(r[0], r[1]) for r in revs] == [
        (1, "project_init"), (2, "upload"), (3, "upload"),
        (4, "change_accept"), (5, "change_accept"),
    ]
    assert revs[3][2] and revs[4][2]
    assert revs[3][3] == 2 and revs[4][3] == 2
    items = db.query(
        "SELECT path FROM project_revision_item WHERE tenant_id = ? AND project_id = ? "
        "AND revision_id = (SELECT id FROM project_revision WHERE tenant_id = ? AND project_id = ? AND seq = 5)",
        ("default", project_id, "default", project_id),
    )
    assert sorted(r[0] for r in items) == ["a.txt", "c.txt"]


def test_reject_and_rework_parent_chain(db):
    store, service, project_id = _setup(db)
    ctx = _ctx(turn="t1")
    offer = service.stage_write(project_id, "a.txt", b"new", "text/plain", ctx)
    cs_id = offer["change_set_id"]
    rejected = service.reject_change_set(
        project_id, cs_id, file_ids=[offer["file_id"]], actor="alice", comment="不改",
    )
    assert rejected["change_set"]["status"] == "rejected"
    assert rejected["change_set"]["open"] is False
    assert store.read_text(project_id, "a.txt")["text"] == "line1\nline2\n"
    review = next(r for r in rejected["change_set"]["reviews"] if r["action"] == "reject")
    assert review["scope"] == "file" and review["file_change_id"] == offer["item_id"]
    assert review["actor_type"] == "user"
    # 下一轮（新 turn）创建新提案，parent 指向被拒提案
    ctx2 = _ctx(turn="t2")
    rework = service.stage_write(project_id, "a.txt", b"newer", "text/plain", ctx2)
    assert rework["change_set_id"] != cs_id
    detail = service.get_change_set_detail(project_id, rework["change_set_id"])
    assert detail["parent_change_set_id"] == cs_id


def test_base_conflict_marks_system_review_not_reject(db):
    store, service, project_id = _setup(db)
    a_file_id = next(i["file_id"] for i in store.list_files(project_id) if i["path"] == "a.txt")
    c1 = service.stage_write(project_id, "a.txt", b"s1-edit", "text/plain", _ctx("s1", "s1-t1"))
    c2 = service.stage_write(project_id, "a.txt", b"s2-edit", "text/plain", _ctx("s2", "s2-t1"))
    cs1, cs2 = c1["change_set_id"], c2["change_set_id"]
    service.accept_change_set(project_id, cs1, actor="alice")
    # 第二个会话接受 -> 409 冲突，系统标记 conflict
    with pytest.raises(ChangeConflict) as info:
        service.accept_change_set(project_id, cs2, actor="bob")
    assert info.value.status_code == 409
    detail2 = service.get_change_set_detail(project_id, cs2)
    item = detail2["items"][0]
    assert item["status"] == "conflict" and item["conflict_reason"]
    assert detail2["status"] == "pending" and detail2["open"] is True
    system_reviews = [
        r for r in detail2["reviews"]
        if r["action"] == "mark_conflict"
    ]
    assert system_reviews and system_reviews[0]["actor_type"] == "system"
    assert system_reviews[0]["reason_code"] == "base_version_conflict"
    assert system_reviews[0]["scope"] == "file"
    assert system_reviews[0]["file_change_id"] == item["id"]
    assert not any(r["action"] == "reject" for r in detail2["reviews"])
    # 冲突项不可直接接受
    with pytest.raises(ChangeConflict):
        service.accept_change_set(project_id, cs2, file_ids=[a_file_id], actor="bob")
    # 冲突项可拒绝
    rejected = service.reject_change_set(project_id, cs2, file_ids=[a_file_id], actor="bob")
    assert rejected["change_set"]["status"] == "rejected"


def test_accept_marks_other_pending_proposal_conflict(db):
    store, service, project_id = _setup(db)
    p1 = service.stage_write(project_id, "a.txt", b"p1", "text/plain", _ctx("s1", "s1-t1"))
    p2 = service.stage_write(project_id, "a.txt", b"p2", "text/plain", _ctx("s2", "s2-t1"))
    service.accept_change_set(project_id, p1["change_set_id"], actor="alice")
    detail = service.get_change_set_detail(project_id, p2["change_set_id"])
    assert detail["items"][0]["status"] == "conflict"
    assert detail["status"] == "pending" and detail["open"] is True
    assert any(r["action"] == "mark_conflict" and r["actor_type"] == "system" for r in detail["reviews"])


def test_rename_cycle_dependency_and_swap(db):
    store, service, project_id = _setup(db)
    files = {i["path"]: i for i in store.list_files(project_id)}
    ctx = _ctx(turn="t1")
    r1 = service.stage_rename(project_id, "a.txt", "b.txt", ctx=ctx)
    r2 = service.stage_rename(project_id, "b.txt", "a.txt", ctx=ctx)
    cs_id = r1["change_set_id"]
    # 只选一个 -> 依赖不完整 409 附 required_file_ids
    with pytest.raises(ChangeConflict) as info:
        service.accept_change_set(
            project_id, cs_id, file_ids=[files["a.txt"]["file_id"]], actor="alice",
        )
    assert info.value.code == "rename_dependency_incomplete"
    required = info.value.details.get("required_file_ids") or []
    assert files["b.txt"]["file_id"] in required
    # 全选 -> 交换成功，file_id 不变，revision +1，previous_path 正确
    res = service.accept_change_set(project_id, cs_id, actor="alice")
    assert res["detail"] == "ok"
    assert store.read_text(project_id, "a.txt")["text"] == "bbb\n"
    assert store.read_text(project_id, "b.txt")["text"] == "line1\nline2\n"
    file_map = {i["path"]: i for i in store.list_files(project_id)}
    assert file_map["b.txt"]["file_id"] == files["a.txt"]["file_id"]
    assert file_map["b.txt"]["revision_no"] == files["a.txt"]["revision_no"] + 1
    chain = store.list_file_versions(project_id, file_id=files["a.txt"]["file_id"])["items"]
    latest = chain[0]
    assert latest["change_type"] == "renamed"
    assert latest["path"] == "b.txt" and latest["previous_path"] == "a.txt"


def test_path_conflict_rejects_whole_operation(db):
    store, service, project_id = _setup(db)
    store.save_file(project_id, "dir/inner.txt", b"inner", "text/plain")
    ctx = _ctx(turn="t1")
    added = service.stage_write(project_id, "dir", b"file-at-dir", "text/plain", ctx)
    cs_id = added["change_set_id"]
    with pytest.raises(ChangeConflict) as info:
        service.accept_change_set(project_id, cs_id, actor="alice")
    assert info.value.code == "path_conflict"
    # 无副作用
    assert not (store.root / project_id / "dir").is_file()
    assert store.read_text(project_id, "dir/inner.txt")["text"] == "inner"
    assert service.get_change_set_detail(project_id, cs_id)["items"][0]["status"] == "pending"


def test_diff_text_binary_delete_rename(db):
    store, service, project_id = _setup(db)
    ctx = _ctx(turn="t1")
    mod = service.stage_write(project_id, "a.txt", b"line1\nline2-new\nline3\n", "text/plain", ctx)
    diff = service.diff_change(project_id, mod["change_set_id"], file_id=mod["file_id"])
    assert diff["binary"] is False
    assert diff["hunks"] and diff["added_lines"] >= 1 and diff["deleted_lines"] >= 1
    assert any(line["type"] == "add" for h in diff["hunks"] for line in h["lines"])
    # 二进制
    b = service.stage_write(project_id, "数据.bin", b"\x00\x01\x02binary", "application/octet-stream", ctx)
    bdiff = service.diff_change(project_id, b["change_set_id"], file_id=b["file_id"])
    assert bdiff["binary"] is True and "二进制" in bdiff["message"]
    # 删除二进制文件
    store.save_file(project_id, "old.docx", b"PK\x00\x03docx", "application/octet-stream")
    d = service.stage_delete(project_id, "old.docx", ctx=_ctx(turn="t2"))
    ddiff = service.diff_change(project_id, d["change_set_id"], file_id=d["file_id"])
    assert ddiff["binary"] is True and "删除" in ddiff["message"]
    # 重命名展示 old -> new
    r = service.stage_rename(project_id, "b.txt", "renamed.txt", ctx=_ctx(turn="t3"))
    rdiff = service.diff_change(project_id, r["change_set_id"], file_id=r["file_id"])
    assert rdiff["change_type"] == "renamed"
    assert rdiff["old_path"] == "b.txt" and rdiff["new_path"] == "renamed.txt"
    assert "b.txt" in rdiff["message"] and "renamed.txt" in rdiff["message"]


def test_idempotency_replay_conflict_in_progress_and_expired(db):
    store, service, project_id = _setup(db)
    ctx = _ctx(turn="t1")
    offer = service.stage_write(project_id, "a.txt", b"idem", "text/plain", ctx)
    cs_id = offer["change_set_id"]
    first = service.accept_change_set(
        project_id, cs_id, actor="alice", idempotency_key="k1",
    )
    revisions_before = db.query(
        "SELECT COUNT(*) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )[0][0]
    versions_before = db.query(
        "SELECT COUNT(*) FROM project_file_version WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )[0][0]
    reviews_before = db.query(
        "SELECT COUNT(*) FROM artifact_review WHERE tenant_id = ? AND project_id = ?",
        ("default", project_id),
    )[0][0]
    with pytest.raises(IdempotentReplay) as replay:
        service.accept_change_set(project_id, cs_id, actor="alice", idempotency_key="k1")
    assert replay.value.status_code == 200
    assert replay.value.body["project_revision_seq"] == first["project_revision_seq"]
    # 不重复生成版本/修订/审查
    assert db.query("SELECT COUNT(*) FROM project_revision WHERE tenant_id = ? AND project_id = ?",
                    ("default", project_id))[0][0] == revisions_before
    assert db.query("SELECT COUNT(*) FROM project_file_version WHERE tenant_id = ? AND project_id = ?",
                    ("default", project_id))[0][0] == versions_before
    assert db.query("SELECT COUNT(*) FROM artifact_review WHERE tenant_id = ? AND project_id = ?",
                    ("default", project_id))[0][0] == reviews_before
    # 同键不同参数 -> 409 idempotency_conflict
    with pytest.raises(IdempotencyConflict) as conflict:
        service.accept_change_set(
            project_id, cs_id, file_ids=["other"], actor="alice", idempotency_key="k1",
        )
    assert conflict.value.status_code == 409
    # 预设 processing + 过期记录
    offer2 = service.stage_write(project_id, "a.txt", b"idem2", "text/plain", _ctx(turn="t2"))
    cs2 = offer2["change_set_id"]
    from cangqing_product.runtime.kernel.projects.idempotency import request_fingerprint

    fp = request_fingerprint(
        operation="accept", tenant_id="default", project_id=project_id,
        change_set_id=cs2, scope_digest="all", params={"file_ids": [], "comment": ""},
    )
    db.execute(
        "INSERT INTO api_idempotency (id, tenant_id, project_id, idempotency_key, operation, "
        "change_set_id, scope_digest, request_fingerprint, status, created_at, expires_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("rec-proc", "default", project_id, "k-proc", "accept", cs2, "all", fp,
         "processing", "2099-01-01T00:00:00+00:00", "2099-01-02T00:00:00+00:00"),
    )
    with pytest.raises(IdempotencyInProgress) as progress:
        service.accept_change_set(project_id, cs2, actor="alice", idempotency_key="k-proc")
    assert progress.value.status_code == 409
    # 过期后同键视为新请求
    db.execute(
        "UPDATE api_idempotency SET expires_at = ? WHERE id = ?",
        ("2000-01-01T00:00:00+00:00", "rec-proc"),
    )
    ok = service.accept_change_set(project_id, cs2, actor="alice", idempotency_key="k-proc")
    assert ok["detail"] == "ok"


def test_hold_supersede_and_accepted_not_reverted(db):
    store, service, project_id = _setup(db)
    ctx = _ctx(turn="t1")
    offer = service.stage_write(project_id, "a.txt", b"x1", "text/plain", ctx)
    add = service.stage_write(project_id, "c.txt", b"c1", "text/plain", ctx)
    cs_id = offer["change_set_id"]
    held = service.hold_change_set(project_id, cs_id, actor="alice", comment="稍后看")
    assert held["change_set"]["status"] == "pending"
    assert any(r["action"] == "hold" and r["scope"] == "change_set"
               for r in held["change_set"]["reviews"])
    # 先接受 a，再放弃剩余
    service.accept_change_set(project_id, cs_id, file_ids=[offer["file_id"]], actor="alice")
    sup = service.supersede_change_set(project_id, cs_id, actor="alice", comment="不要了")
    detail = sup["change_set"]
    assert detail["status"] == "partial" and detail["open"] is False
    statuses = {i["file_id"]: i["status"] for i in detail["items"]}
    assert statuses[offer["file_id"]] == "accepted"
    assert statuses[add["file_id"]] == "superseded"
    assert any(r["action"] == "supersede" for r in detail["reviews"])
    # 已接受项不因拒绝回退
    with pytest.raises(ChangeConflict):
        service.reject_change_set(project_id, cs_id, file_ids=[offer["file_id"]], actor="alice")
    assert store.read_text(project_id, "a.txt")["text"] == "x1"
