"""P2：DOCX / XLSX / PPTX / PDF 结构化差异与解析失败回退二进制提示。"""

from __future__ import annotations

from io import BytesIO

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.apply import ApplyEngine
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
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
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/p2.db")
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


# ---------------------------------------------------------------- samples
def _docx_bytes(paragraph: str, cell: str, extra: str | None = None) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading("项目文档", level=1)
    doc.add_paragraph(paragraph)
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "字段"
    table.cell(0, 1).text = cell
    if extra:
        doc.add_paragraph(extra)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _xlsx_bytes(amount: int, extra_row: bool = False) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "预算"
    ws["A1"] = "项目"
    ws["B1"] = "金额"
    ws["A2"] = "服务器"
    ws["B2"] = amount
    if extra_row:
        ws["A3"] = "支持服务"
        ws["B3"] = 50
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _pptx_bytes(title: str, body: str) -> bytes:
    from pptx import Presentation

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = title
    slide.placeholders[1].text = body
    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _pdf_bytes(lines: list[str]) -> bytes:
    content = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(lines):
        if idx:
            content.append("0 -20 Td")
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content.append(f"({escaped}) Tj")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")
    objects = [
        (1, b"<< /Type /Catalog /Pages 2 0 R >>"),
        (2, b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"),
        (
            3,
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
        ),
        (
            4,
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
            + stream + b"\nendstream",
        ),
        (5, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for number, body in objects:
        offsets[number] = len(out)
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for number in range(1, len(objects) + 1):
        out += f"{offsets[number]:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    return bytes(out)


def _prepare(db):
    store = ProjectStore(db)
    project_id = store.create(name="P2", employee_id="emp-1", owner_id="alice")["id"]
    service = ChangeService(db, store=store)
    return store, service, ApplyEngine(db, store=store), project_id


def test_docx_xlsx_pptx_pdf_structured_diff(db):
    store, service, engine, project_id = _prepare(db)
    cases = [
        ("a.docx", _docx_bytes("旧段落内容", "旧值"), _docx_bytes("新段落内容", "新值", "新增段落")),
        ("a.xlsx", _xlsx_bytes(100), _xlsx_bytes(150, extra_row=True)),
        ("a.pptx", _pptx_bytes("旧标题", "旧正文"), _pptx_bytes("新标题", "新正文")),
        ("a.pdf", _pdf_bytes(["Hello old world"]), _pdf_bytes(["Hello new world"])),
    ]
    formats = []
    for idx, (path, old_bytes, new_bytes) in enumerate(cases):
        store.save_file(project_id, path, old_bytes, "application/octet-stream")
        staged = service.stage_write(
            project_id, path, new_bytes, "application/octet-stream", _ctx(turn=f"t{idx}"),
        )
        diff = service.diff_change(project_id, staged["change_set_id"], file_id=staged["file_id"])
        assert diff["binary"] is True  # P0 二进制提示保留（向后兼容）
        structured = diff.get("structured")
        assert structured, (path, diff)
        assert structured["fallback"] is False, (path, structured)
        assert structured["summary"]
        assert structured["changes"], path
        formats.append(structured["format"])
    assert formats == ["docx", "xlsx", "pptx", "pdf"]


def test_structured_change_details_docx_xlsx_pptx_pdf(db):
    store, service, engine, project_id = _prepare(db)
    # DOCX：段落 + 表格单元格
    store.save_file(project_id, "doc.docx", _docx_bytes("旧段落", "单元格A"), "application/octet-stream")
    st = service.stage_write(project_id, "doc.docx", _docx_bytes("新段落", "单元格B"), "application/octet-stream", _ctx(turn="d1"))
    sdoc = service.diff_change(project_id, st["change_set_id"], file_id=st["file_id"])["structured"]
    types = {c["type"] for c in sdoc["changes"]}
    assert "paragraph_changed" in types and "table_cell_changed" in types
    para = next(c for c in sdoc["changes"] if c["type"] == "paragraph_changed")
    assert para["old"] == "旧段落" and para["new"] == "新段落"
    cell = next(c for c in sdoc["changes"] if c["type"] == "table_cell_changed")
    assert cell["old"] == "单元格A" and cell["new"] == "单元格B"

    # XLSX：工作表 + 单元格坐标
    store.save_file(project_id, "sheet.xlsx", _xlsx_bytes(100), "application/octet-stream")
    st = service.stage_write(project_id, "sheet.xlsx", _xlsx_bytes(150, extra_row=True), "application/octet-stream", _ctx(turn="x1"))
    sxl = service.diff_change(project_id, st["change_set_id"], file_id=st["file_id"])["structured"]
    changed = [c for c in sxl["changes"] if c["type"] == "cell_changed"]
    assert any(c["sheet"] == "预算" and c["cell"] == "B2" and c["old"] == "100" and c["new"] == "150" for c in changed)
    assert any(c["type"] == "cell_added" and c["cell"] == "A3" for c in sxl["changes"])

    # PPTX：幻灯片序号 + 标题/正文
    store.save_file(project_id, "deck.pptx", _pptx_bytes("旧标题", "旧正文"), "application/octet-stream")
    st = service.stage_write(project_id, "deck.pptx", _pptx_bytes("新标题", "新正文"), "application/octet-stream", _ctx(turn="p1"))
    spt = service.diff_change(project_id, st["change_set_id"], file_id=st["file_id"])["structured"]
    slide = next(c for c in spt["changes"] if c["type"] == "slide_changed")
    assert slide["slide"] == 1 and slide["old_title"] == "旧标题" and slide["new_title"] == "新标题"
    assert "旧正文" in slide["old_text"] and "新正文" in slide["new_text"]

    # PDF：页码 + 文本
    store.save_file(project_id, "paper.pdf", _pdf_bytes(["Alpha old"]), "application/octet-stream")
    st = service.stage_write(project_id, "paper.pdf", _pdf_bytes(["Alpha new"]), "application/octet-stream", _ctx(turn="f1"))
    spdf = service.diff_change(project_id, st["change_set_id"], file_id=st["file_id"])["structured"]
    page = next(c for c in spdf["changes"] if c["type"] == "page_changed")
    assert page["page"] == 1 and "Alpha old" in page["old"] and "Alpha new" in page["new"]


def test_structured_fallback_and_backward_compat(db):
    store, service, engine, project_id = _prepare(db)
    # 损坏的 docx / pdf -> fallback=True，原 binary 提示保留
    store.save_file(project_id, "broken.docx", b"PK\x03\x04-not-a-docx", "application/octet-stream")
    st = service.stage_write(project_id, "broken.docx", b"PK\x03\x04-still-broken", "application/octet-stream", _ctx(turn="b1"))
    diff = service.diff_change(project_id, st["change_set_id"], file_id=st["file_id"])
    assert diff["binary"] is True and "二进制" in diff["message"]
    assert diff["structured"]["fallback"] is True and diff["structured"]["changes"] == []

    # 无文本层 PDF（空白页）-> fallback
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = BytesIO()
    writer.write(buf)
    blank_pdf = buf.getvalue()
    store.save_file(project_id, "blank.pdf", blank_pdf, "application/pdf")
    st = service.stage_write(project_id, "blank.pdf", _pdf_bytes(["Now has text"]), "application/octet-stream", _ctx(turn="b2"))
    diff = service.diff_change(project_id, st["change_set_id"], file_id=st["file_id"])
    assert diff["structured"]["fallback"] is True
    assert diff["binary"] is True

    # 普通文本不出现 structured 字段
    store.save_file(project_id, "note.txt", b"old\n", "text/plain")
    st = service.stage_write(project_id, "note.txt", b"new\n", "text/plain", _ctx(turn="b3"))
    diff = service.diff_change(project_id, st["change_set_id"], file_id=st["file_id"])
    assert diff["binary"] is False and "structured" not in diff

    # 删除类 Office 文件不生成 structured，保持二进制删除提示
    d = service.stage_delete(project_id, "broken.docx", ctx=_ctx(turn="b4"))
    ddiff = service.diff_change(project_id, d["change_set_id"], file_id=d["file_id"])
    assert ddiff["binary"] is True and "删除" in ddiff["message"]
    assert "structured" not in ddiff


def test_structured_diff_for_versions(db):
    store, service, engine, project_id = _prepare(db)
    store.save_file(project_id, "doc.docx", _docx_bytes("旧段落", "旧值"), "application/octet-stream")
    fid = next(i["file_id"] for i in store.list_files(project_id) if i["path"] == "doc.docx")
    staged = service.stage_write(project_id, "doc.docx", _docx_bytes("新段落", "新值"), "application/octet-stream", _ctx(turn="d1"))
    service.accept_change_set(project_id, staged["change_set_id"], actor="alice")
    versions = {int(v["revision_no"]): v["id"] for v in store.list_file_versions(project_id, file_id=fid)["items"]}
    diff = engine.diff_versions(project_id, file_id=fid, from_id=versions[1], to_id=versions[2])
    assert diff["binary"] is True
    assert diff["structured"]["format"] == "docx" and diff["structured"]["fallback"] is False
    assert any(c["type"] == "paragraph_changed" for c in diff["structured"]["changes"])
