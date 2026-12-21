"""Word（.docx）结构化块级保留/拒绝测试。"""

from __future__ import annotations

from io import BytesIO

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.apply import ApplyEngine
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.projects.errors import ChangeError
from cangqing_product.runtime.kernel.projects.structured_diff import (
    _docx_content,
    merge_docx_selection,
    structured_diff,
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
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/docx_partial.db")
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


def _ctx(turn="t1"):
    return ChangeContext(
        session_id="s1", employee_id="emp-1", turn_key=turn,
        origin_type="web_session", origin_id="s1",
    )


def _docx_bytes(paragraph: str, cell: str, extra: str | None = None, table_last: bool = False) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading("项目文档", level=1)
    doc.add_paragraph(paragraph)
    if table_last and extra:
        doc.add_paragraph(extra)
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "字段"
    table.cell(0, 1).text = cell
    if extra and not table_last:
        doc.add_paragraph(extra)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _setup(db):
    store = ProjectStore(db)
    project_id = store.create(name="DOCX", employee_id="emp-1", owner_id="alice")["id"]
    service = ChangeService(db, store=store)
    engine = ApplyEngine(db, store=store)
    return store, service, engine, project_id


def _read_formal(store, project_id, path):
    return store._formal_path(project_id, path).read_bytes()


def test_docx_structured_ids_and_partial_accept_then_rest(db):
    store, service, engine, project_id = _setup(db)
    old = _docx_bytes("旧段落", "旧值")
    new = _docx_bytes("新段落", "新值", "新增段落")
    store.save_file(project_id, "a.docx", old, "application/octet-stream")
    fid = next(i["file_id"] for i in store.list_files(project_id) if i["path"] == "a.docx")
    staged = service.stage_write(project_id, "a.docx", new, "application/octet-stream", _ctx(turn="t1"))
    cs_id = staged["change_set_id"]
    diff = service.diff_change(project_id, cs_id, file_id=fid)
    changes = diff["structured"]["changes"]
    assert all(c.get("id") for c in changes)
    by_type = {c["type"]: c for c in changes}
    p_id = by_type["paragraph_changed"]["id"]
    cell_id = by_type["table_cell_changed"]["id"]
    add_id = by_type["paragraph_added"]["id"]

    # 只保留段落修改：正式文件只有段落变化，表格/新增段落仍待审查
    res = engine.hunk_accept(
        project_id, cs_id, file_id=fid, structured_ids=[p_id], actor="alice",
    )
    assert res["remaining_hunks"] == 2
    assert res["accepted_structured_ids"] == [p_id]
    formal = _docx_content(_read_formal(store, project_id, "a.docx"))
    assert formal[0][1]["text"] == "新段落"
    assert formal[1][0][0][1] == "旧值"
    assert len(formal[0]) == 2  # 标题 + 段落，未包含新增段落
    detail = service.get_change_set_detail(project_id, cs_id)
    assert detail["items"][0]["status"] == "pending"
    assert any(r["action"] == "accept_hunks" for r in detail["reviews"])

    # 剩余结构化变更继续可见，且可继续保留全部剩余块
    diff2 = service.diff_change(project_id, cs_id, file_id=fid)
    remaining_ids = [c["id"] for c in diff2["structured"]["changes"]]
    assert set(remaining_ids) == {cell_id, add_id}
    res2 = engine.hunk_accept(
        project_id, cs_id, file_id=fid, structured_ids=remaining_ids, actor="alice",
    )
    assert res2["remaining_hunks"] == 0
    final = _docx_content(_read_formal(store, project_id, "a.docx"))
    assert final[0][1]["text"] == "新段落"
    assert final[0][2]["text"] == "新增段落"
    assert final[1][0][0][1] == "新值"
    assert service.get_change_set_detail(project_id, cs_id)["items"][0]["status"] == "accepted"


def test_docx_partial_reject_narrows_target_then_accept_rest(db):
    store, service, engine, project_id = _setup(db)
    old = _docx_bytes("旧段落", "旧值")
    new = _docx_bytes("新段落", "新值", "新增段落")
    store.save_file(project_id, "a.docx", old, "application/octet-stream")
    fid = next(i["file_id"] for i in store.list_files(project_id) if i["path"] == "a.docx")
    staged = service.stage_write(project_id, "a.docx", new, "application/octet-stream", _ctx(turn="t1"))
    cs_id = staged["change_set_id"]
    diff = service.diff_change(project_id, cs_id, file_id=fid)
    changes = diff["structured"]["changes"]
    cell_id = next(c["id"] for c in changes if c["type"] == "table_cell_changed")
    p_id = next(c["id"] for c in changes if c["type"] == "paragraph_changed")
    add_id = next(c["id"] for c in changes if c["type"] == "paragraph_added")

    # 拒绝表格单元格修改：正式文件不变，提案目标收窄为不含该单元格修改
    rej = engine.hunk_reject(
        project_id, cs_id, file_id=fid, structured_ids=[cell_id], actor="alice",
    )
    assert rej["rejected_all"] is False
    assert rej["remaining_hunks"] == 2
    assert rej["rejected_structured_ids"] == [cell_id]
    formal_after_reject = _docx_content(_read_formal(store, project_id, "a.docx"))
    assert formal_after_reject == _docx_content(old)
    detail = service.get_change_set_detail(project_id, cs_id)
    assert detail["items"][0]["status"] == "pending"
    assert any(r["action"] == "reject_hunks" for r in detail["reviews"])

    diff2 = service.diff_change(project_id, cs_id, file_id=fid)
    remaining_ids = [c["id"] for c in diff2["structured"]["changes"]]
    assert set(remaining_ids) == {p_id, add_id}
    engine.hunk_accept(project_id, cs_id, file_id=fid, structured_ids=remaining_ids, actor="alice")
    final = _docx_content(_read_formal(store, project_id, "a.docx"))
    assert final[0][1]["text"] == "新段落"
    assert final[0][2]["text"] == "新增段落"
    assert final[1][0][0][1] == "旧值"


def test_docx_added_file_partial_accept(db):
    store, service, engine, project_id = _setup(db)
    new = _docx_bytes("第一段", "值A", "第二段")
    staged = service.stage_write(project_id, "new.docx", new, "application/octet-stream", _ctx(turn="t1"))
    cs_id = staged["change_set_id"]
    fid = staged["file_id"]
    diff = service.diff_change(project_id, cs_id, file_id=fid)
    changes = diff["structured"]["changes"]
    first_id = next(c["id"] for c in changes if c["type"] == "paragraph_added" and c["new"] == "第一段")
    res = engine.hunk_accept(
        project_id, cs_id, file_id=fid, structured_ids=[first_id], actor="alice",
    )
    assert res["remaining_hunks"] > 0
    formal = _docx_content(_read_formal(store, project_id, "new.docx"))
    assert [p["text"] for p in formal[0]] == ["第一段"]
    assert formal[1] == []
    # 新增文件部分接受后：详情切为 modified、Diff 只剩余未保留块，可继续保留而不冲突
    detail = service.get_change_set_detail(project_id, cs_id)
    item = detail["items"][0]
    assert item["change_type"] == "modified"
    assert item["old_path"] == "new.docx"
    assert item["base_sha"]
    diff2 = service.diff_change(project_id, cs_id, file_id=fid)
    remaining = diff2["structured"]["changes"]
    assert len(remaining) == len(changes) - 1
    second_id = remaining[0]["id"]
    res2 = engine.hunk_accept(
        project_id, cs_id, file_id=fid, structured_ids=[second_id],
        expected_base_sha=item["base_sha"], actor="alice",
    )
    assert res2["remaining_hunks"] == len(changes) - 2
    formal2 = _docx_content(_read_formal(store, project_id, "new.docx"))
    assert len(formal2[0]) >= 2
    # 剩余全部整体接受
    engine.accept(project_id, cs_id, actor="alice")
    final = _docx_content(_read_formal(store, project_id, "new.docx"))
    assert [p["text"] for p in final[0]] == ["项目文档", "第一段", "第二段"]
    assert final[1] == [[["字段", "值A"]]]


def test_docx_partial_reject_unsupported_and_invalid(db):
    store, service, engine, project_id = _setup(db)
    old = _docx_bytes("旧段落", "旧值")
    new = _docx_bytes("新段落", "新值")
    store.save_file(project_id, "a.docx", old, "application/octet-stream")
    fid = next(i["file_id"] for i in store.list_files(project_id) if i["path"] == "a.docx")
    staged = service.stage_write(project_id, "a.docx", new, "application/octet-stream", _ctx(turn="t1"))
    cs_id = staged["change_set_id"]
    with pytest.raises(ChangeError) as bad:
        engine.hunk_accept(
            project_id, cs_id, file_id=fid, structured_ids=["no-such-block"], actor="alice",
        )
    assert bad.value.status_code == 400 and bad.value.code == "invalid_structured_id"
    with pytest.raises(ChangeError) as mixed:
        engine.hunk_accept(
            project_id, cs_id, file_id=fid, structured_ids=["p:chg:2:2"], hunk_ids=["h0"], actor="alice",
        )
    assert mixed.value.status_code == 400
    # 非 docx 结构化格式（xlsx）暂不支持块级操作
    from openpyxl import Workbook

    def _xlsx(value: int) -> bytes:
        wb = Workbook()
        ws = wb.active
        ws["A1"] = value
        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()

    store.save_file(project_id, "a.xlsx", _xlsx(1), "application/octet-stream")
    xfid = next(i["file_id"] for i in store.list_files(project_id) if i["path"] == "a.xlsx")
    xst = service.stage_write(project_id, "a.xlsx", _xlsx(2), "application/octet-stream", _ctx(turn="x1"))
    xdiff = service.diff_change(project_id, xst["change_set_id"], file_id=xfid)
    xid = xdiff["structured"]["changes"][0].get("id") or "x:0"
    with pytest.raises(ChangeError) as unsupported:
        engine.hunk_accept(
            project_id, xst["change_set_id"], file_id=xfid, structured_ids=[xid], actor="alice",
        )
    assert unsupported.value.status_code == 400 and unsupported.value.code == "hunk_unsupported"


def test_docx_merge_preserves_unselected_blocks():
    old = _docx_bytes("旧段落", "旧值", "尾部旧")
    new = _docx_bytes("新段落", "新值", "尾部新")
    changes = structured_diff(old, new, path="a.docx")["changes"]
    changed_id = next(
        c["id"] for c in changes
        if c["type"] == "paragraph_changed" and c.get("old") == "旧段落" and c.get("new") == "新段落"
    )
    merged = merge_docx_selection(old, new, keep_ids={changed_id})
    paras, tables = _docx_content(merged)
    assert [p["text"] for p in paras] == ["项目文档", "新段落", "尾部旧"]
    assert tables[0][0][1] == "旧值"
