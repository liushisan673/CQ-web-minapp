"""Office / PDF 结构化差异适配层（P2）：复用本地解析依赖，解析失败回退二进制提示。"""

from __future__ import annotations

import re
from io import BytesIO
from typing import Any

_MAX_BYTES = 20 * 1024 * 1024
_MAX_CHANGES = 2000
_MAX_PDF_PAGES = 200
_FORMATS = {
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".pptx": "pptx",
    ".pdf": "pdf",
}
_DOCX_HEADING = re.compile(r"^(?:Heading|标题)\s*(\d+)$", re.IGNORECASE)


def detect_format(path: str | None) -> str | None:
    lower = str(path or "").lower()
    for suffix, fmt in _FORMATS.items():
        if lower.endswith(suffix):
            return fmt
    return None


def _limit(changes: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    if len(changes) <= _MAX_CHANGES:
        return changes, False
    return changes[:_MAX_CHANGES], True


# ------------------------------------------------------------------- docx
def _docx_parts(document: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按 body 顺序提取非空段落与非空表格及其 XML 元素（供差异与块级合并共用）。"""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    paragraphs: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = (paragraph.text or "").strip()
            if not text:
                continue
            style_name = str(getattr(getattr(paragraph, "style", None), "name", "") or "").strip()
            is_heading = bool(_DOCX_HEADING.match(style_name)) or style_name.lower() in ("title",) or style_name == "标题"
            paragraphs.append({
                "kind": "heading" if is_heading else "paragraph",
                "text": text,
                "element": child,
            })
        elif tag == "tbl":
            table = Table(child, document)
            rows: list[list[str]] = []
            row_elements: list[Any] = []
            cell_elements: list[list[Any]] = []
            for row in table.rows:
                cells = [" ".join((cell.text or "").split()).strip() for cell in row.cells]
                if any(cells):
                    rows.append(cells)
                    row_elements.append(row._tr)
                    cell_elements.append([cell._tc for cell in row.cells])
            if rows:
                tables.append({
                    "rows": rows,
                    "element": child,
                    "row_elements": row_elements,
                    "cell_elements": cell_elements,
                })
    return paragraphs, tables


def _docx_content(raw: bytes) -> tuple[list[dict[str, str]], list[list[list[str]]]]:
    from docx import Document

    if not raw:
        return [], []
    document = Document(BytesIO(raw))
    paragraphs, tables = _docx_parts(document)
    return (
        [{"kind": p["kind"], "text": p["text"]} for p in paragraphs],
        [t["rows"] for t in tables],
    )


def _docx_plan(
    old_paras: list[dict[str, Any]], old_tables: list[dict[str, Any]],
    new_paras: list[dict[str, Any]], new_tables: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """生成带稳定 id 与内部定位元数据的 DOCX 差异计划。"""
    import difflib

    changes: list[dict[str, Any]] = []
    matcher = difflib.SequenceMatcher(
        None, [p["text"] for p in old_paras], [p["text"] for p in new_paras], autojunk=False,
    )
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            for idx in range(i1, i2):
                changes.append({
                    "id": f"p:del:{idx + 1}",
                    "type": "paragraph_removed", "kind": old_paras[idx]["kind"],
                    "old_index": idx + 1, "old": old_paras[idx]["text"],
                    "_op": "p_del", "_old_idx": idx,
                })
        elif tag == "insert":
            for idx in range(j1, j2):
                changes.append({
                    "id": f"p:add:{idx + 1}",
                    "type": "paragraph_added", "kind": new_paras[idx]["kind"],
                    "new_index": idx + 1, "new": new_paras[idx]["text"],
                    "_op": "p_add", "_new_idx": idx, "_anchor_idx": i1,
                })
        else:  # replace
            old_len, new_len = i2 - i1, j2 - j1
            for k in range(max(old_len, new_len)):
                if k < old_len and k < new_len:
                    changes.append({
                        "id": f"p:chg:{i1 + k + 1}:{j1 + k + 1}",
                        "type": "paragraph_changed", "kind": new_paras[j1 + k]["kind"],
                        "old_index": i1 + k + 1, "new_index": j1 + k + 1,
                        "old": old_paras[i1 + k]["text"], "new": new_paras[j1 + k]["text"],
                        "_op": "p_chg", "_old_idx": i1 + k, "_new_idx": j1 + k,
                    })
                elif k < old_len:
                    changes.append({
                        "id": f"p:del:{i1 + k + 1}",
                        "type": "paragraph_removed", "kind": old_paras[i1 + k]["kind"],
                        "old_index": i1 + k + 1, "old": old_paras[i1 + k]["text"],
                        "_op": "p_del", "_old_idx": i1 + k,
                    })
                else:
                    changes.append({
                        "id": f"p:add:{j1 + k + 1}",
                        "type": "paragraph_added", "kind": new_paras[j1 + k]["kind"],
                        "new_index": j1 + k + 1, "new": new_paras[j1 + k]["text"],
                        "_op": "p_add", "_new_idx": j1 + k, "_anchor_idx": i2,
                    })
    for table_idx in range(max(len(old_tables), len(new_tables))):
        old_table = old_tables[table_idx] if table_idx < len(old_tables) else None
        new_table = new_tables[table_idx] if table_idx < len(new_tables) else None
        if old_table is None and new_table is not None:
            changes.append({
                "id": f"t:add:{table_idx + 1}",
                "type": "table_added", "table": table_idx + 1, "rows": len(new_table["rows"]),
                "_op": "t_add", "_table_idx": table_idx,
            })
            continue
        if new_table is None and old_table is not None:
            changes.append({
                "id": f"t:del:{table_idx + 1}",
                "type": "table_removed", "table": table_idx + 1, "rows": len(old_table["rows"]),
                "_op": "t_del", "_table_idx": table_idx,
            })
            continue
        assert old_table is not None and new_table is not None
        old_rows, new_rows = old_table["rows"], new_table["rows"]
        for row_idx in range(max(len(old_rows), len(new_rows))):
            old_row = old_rows[row_idx] if row_idx < len(old_rows) else None
            new_row = new_rows[row_idx] if row_idx < len(new_rows) else None
            if old_row is None and new_row is not None:
                changes.append({
                    "id": f"tr:add:{table_idx + 1}:{row_idx + 1}",
                    "type": "table_row_added", "table": table_idx + 1, "row": row_idx + 1,
                    "cells": new_row,
                    "_op": "tr_add", "_table_idx": table_idx, "_row_idx": row_idx,
                })
                continue
            if new_row is None and old_row is not None:
                changes.append({
                    "id": f"tr:del:{table_idx + 1}:{row_idx + 1}",
                    "type": "table_row_removed", "table": table_idx + 1, "row": row_idx + 1,
                    "cells": old_row,
                    "_op": "tr_del", "_table_idx": table_idx, "_row_idx": row_idx,
                })
                continue
            assert old_row is not None and new_row is not None
            for col_idx in range(max(len(old_row), len(new_row))):
                old_val = old_row[col_idx] if col_idx < len(old_row) else ""
                new_val = new_row[col_idx] if col_idx < len(new_row) else ""
                if old_val != new_val:
                    changes.append({
                        "id": f"tc:chg:{table_idx + 1}:{row_idx + 1}:{col_idx + 1}",
                        "type": "table_cell_changed", "table": table_idx + 1,
                        "row": row_idx + 1, "col": col_idx + 1,
                        "old": old_val, "new": new_val,
                        "_op": "tc_chg", "_table_idx": table_idx,
                        "_row_idx": row_idx, "_col_idx": col_idx,
                    })
    return _limit(changes)


def _public_docx_changes(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {key: value for key, value in change.items() if not key.startswith("_")}
        for change in changes
    ]


def _diff_docx(old_raw: bytes, new_raw: bytes) -> dict[str, Any]:
    from docx import Document

    old_doc = Document(BytesIO(old_raw)) if old_raw else None
    new_doc = Document(BytesIO(new_raw)) if new_raw else None
    old_paras, old_tables = _docx_parts(old_doc) if old_doc is not None else ([], [])
    new_paras, new_tables = _docx_parts(new_doc) if new_doc is not None else ([], [])
    planned, truncated = _docx_plan(old_paras, old_tables, new_paras, new_tables)
    changes = _public_docx_changes(planned)
    para_count = sum(1 for c in changes if str(c["type"]).startswith("paragraph_"))
    table_count = sum(1 for c in changes if str(c["type"]).startswith("table_"))
    result: dict[str, Any] = {
        "format": "docx",
        "summary": f"段落变更 {para_count} 处，表格变更 {table_count} 处",
        "changes": changes,
        "fallback": False,
    }
    if truncated:
        result["truncated"] = True
    return result


def _append_docx_element(document: Any, element: Any) -> None:
    """插入到文档末尾（sectPr 之前）。"""
    body = document.element.body
    sect_pr = None
    for child in body.iterchildren():
        if child.tag.rsplit("}", 1)[-1] == "sectPr":
            sect_pr = child
            break
    if sect_pr is not None:
        sect_pr.addprevious(element)
    else:
        body.append(element)


def _insert_docx_paragraph(
    document: Any, old_paras: list[dict[str, Any]], anchor_idx: int, element: Any,
) -> None:
    if 0 <= anchor_idx < len(old_paras):
        anchor = old_paras[anchor_idx]["element"]
        if anchor.getparent() is not None:
            anchor.addprevious(element)
            return
    _append_docx_element(document, element)


def _insert_docx_table(
    document: Any, old_tables: list[dict[str, Any]], anchor_idx: int, element: Any,
) -> None:
    if 0 <= anchor_idx < len(old_tables):
        anchor = old_tables[anchor_idx]["element"]
        if anchor.getparent() is not None:
            anchor.addprevious(element)
            return
    _append_docx_element(document, element)


def docx_change_ids(old_raw: bytes, new_raw: bytes) -> list[str]:
    from docx import Document

    old_doc = Document(BytesIO(old_raw)) if old_raw else None
    new_doc = Document(BytesIO(new_raw)) if new_raw else None
    old_paras, old_tables = _docx_parts(old_doc) if old_doc is not None else ([], [])
    new_paras, new_tables = _docx_parts(new_doc) if new_doc is not None else ([], [])
    planned, _ = _docx_plan(old_paras, old_tables, new_paras, new_tables)
    return [str(c["id"]) for c in planned]


def merge_docx_selection(
    old_raw: bytes, new_raw: bytes, *, keep_ids: set[str],
) -> bytes:
    """按保留集合合并 DOCX：keep_ids 对应变更取新版，其余保持旧版；返回合并后的 docx 字节。"""
    import copy

    from docx import Document

    new_doc = Document(BytesIO(new_raw)) if new_raw else None
    old_doc = Document(BytesIO(old_raw)) if old_raw else None
    if new_doc is None:
        return old_raw
    old_paras, old_tables = _docx_parts(old_doc) if old_doc is not None else ([], [])
    new_paras, new_tables = _docx_parts(new_doc)
    planned, _ = _docx_plan(old_paras, old_tables, new_paras, new_tables)

    if old_doc is None:
        # 新增文件：以新文档为基准，删除未保留的块
        for change in planned:
            if change["id"] in keep_ids:
                continue
            op = change.get("_op")
            if op == "p_add":
                elem = new_paras[int(change["_new_idx"])]["element"]
                if elem.getparent() is not None:
                    elem.getparent().remove(elem)
            elif op == "t_add":
                elem = new_tables[int(change["_table_idx"])]["element"]
                if elem.getparent() is not None:
                    elem.getparent().remove(elem)
        buf = BytesIO()
        new_doc.save(buf)
        return buf.getvalue()

    # 1) 插入新增段落（先插入，保持原元素引用仍有效）
    for change in planned:
        if change["id"] not in keep_ids or change.get("_op") != "p_add":
            continue
        new_elem = new_paras[int(change["_new_idx"])]["element"]
        _insert_docx_paragraph(
            old_doc, old_paras, int(change.get("_anchor_idx", len(old_paras))),
            copy.deepcopy(new_elem),
        )
    # 2) 替换/删除段落
    for change in planned:
        if change["id"] not in keep_ids:
            continue
        op = change.get("_op")
        if op == "p_chg":
            old_elem = old_paras[int(change["_old_idx"])]["element"]
            if old_elem.getparent() is not None:
                new_elem = copy.deepcopy(new_paras[int(change["_new_idx"])]["element"])
                old_elem.getparent().replace(old_elem, new_elem)
        elif op == "p_del":
            old_elem = old_paras[int(change["_old_idx"])]["element"]
            if old_elem.getparent() is not None:
                old_elem.getparent().remove(old_elem)
    # 3) 表格新增/删除
    for change in planned:
        if change["id"] not in keep_ids:
            continue
        op = change.get("_op")
        if op == "t_add":
            new_elem = new_tables[int(change["_table_idx"])]["element"]
            _insert_docx_table(
                old_doc, old_tables, int(change["_table_idx"]), copy.deepcopy(new_elem),
            )
        elif op == "t_del":
            old_elem = old_tables[int(change["_table_idx"])]["element"]
            if old_elem.getparent() is not None:
                old_elem.getparent().remove(old_elem)
    # 4) 表格行/单元格变更
    for change in planned:
        if change["id"] not in keep_ids:
            continue
        op = change.get("_op")
        table_idx = int(change.get("_table_idx", -1))
        row_idx = int(change.get("_row_idx", -1))
        if op == "tr_add":
            if table_idx < len(old_tables) and row_idx < len(new_tables[table_idx]["row_elements"]):
                new_row = new_tables[table_idx]["row_elements"][row_idx]
                old_table_elem = old_tables[table_idx]["element"]
                old_table_elem.append(copy.deepcopy(new_row))
        elif op == "tr_del":
            if table_idx < len(old_tables) and row_idx < len(old_tables[table_idx]["row_elements"]):
                old_row = old_tables[table_idx]["row_elements"][row_idx]
                if old_row.getparent() is not None:
                    old_row.getparent().remove(old_row)
        elif op == "tc_chg":
            col_idx = int(change.get("_col_idx", -1))
            if table_idx >= len(old_tables) or table_idx >= len(new_tables):
                continue
            old_cells = old_tables[table_idx]["cell_elements"]
            new_cells = new_tables[table_idx]["cell_elements"]
            if row_idx >= len(old_cells) or row_idx >= len(new_cells):
                continue
            if col_idx >= len(old_cells[row_idx]) or col_idx >= len(new_cells[row_idx]):
                continue
            old_cell = old_cells[row_idx][col_idx]
            new_cell = new_cells[row_idx][col_idx]
            if old_cell is None or new_cell is None or old_cell.getparent() is None:
                continue
            old_cell.getparent().replace(old_cell, copy.deepcopy(new_cell))

    buf = BytesIO()
    old_doc.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------- xlsx
def _xlsx_sheets(raw: bytes) -> dict[str, dict[tuple[int, int], str]]:
    from openpyxl import load_workbook

    if not raw:
        return {}
    workbook = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    sheets: dict[str, dict[tuple[int, int], str]] = {}
    try:
        for sheet in workbook.worksheets:
            cells: dict[tuple[int, int], str] = {}
            for r_idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                for c_idx, value in enumerate(row, start=1):
                    if value is None:
                        continue
                    text = str(value)
                    if not text.strip():
                        continue
                    cells[(r_idx, c_idx)] = text
            sheets[str(sheet.title or "Sheet")] = cells
    finally:
        workbook.close()
    return sheets


def _col_letter(index: int) -> str:
    try:
        from openpyxl.utils import get_column_letter

        return get_column_letter(index)
    except Exception:  # noqa: BLE001
        letters = ""
        while index > 0:
            index, rem = divmod(index - 1, 26)
            letters = chr(65 + rem) + letters
        return letters or "A"


def _diff_xlsx(old_raw: bytes, new_raw: bytes) -> dict[str, Any]:
    old_sheets = _xlsx_sheets(old_raw)
    new_sheets = _xlsx_sheets(new_raw)
    changes: list[dict[str, Any]] = []
    for name in sorted(set(old_sheets) | set(new_sheets)):
        if name not in old_sheets:
            changes.append({"type": "sheet_added", "sheet": name, "cells": len(new_sheets[name])})
            continue
        if name not in new_sheets:
            changes.append({"type": "sheet_removed", "sheet": name, "cells": len(old_sheets[name])})
            continue
        old_cells = old_sheets[name]
        new_cells = new_sheets[name]
        for coord in sorted(set(old_cells) | set(new_cells)):
            old_val = old_cells.get(coord)
            new_val = new_cells.get(coord)
            if old_val == new_val:
                continue
            cell = f"{_col_letter(coord[1])}{coord[0]}"
            if old_val is None:
                changes.append({
                    "type": "cell_added", "sheet": name, "cell": cell,
                    "row": coord[0], "col": coord[1], "new": new_val,
                })
            elif new_val is None:
                changes.append({
                    "type": "cell_removed", "sheet": name, "cell": cell,
                    "row": coord[0], "col": coord[1], "old": old_val,
                })
            else:
                changes.append({
                    "type": "cell_changed", "sheet": name, "cell": cell,
                    "row": coord[0], "col": coord[1], "old": old_val, "new": new_val,
                })
    changes, truncated = _limit(changes)
    cell_count = sum(1 for c in changes if str(c["type"]).startswith("cell_"))
    result: dict[str, Any] = {
        "format": "xlsx",
        "summary": f"{len(new_sheets)} 个工作表，{cell_count} 处单元格变更",
        "changes": changes,
        "fallback": False,
    }
    if truncated:
        result["truncated"] = True
    return result


# ------------------------------------------------------------------- pptx
def _pptx_slides(raw: bytes) -> list[dict[str, str]]:
    from pptx import Presentation

    if not raw:
        return []
    presentation = Presentation(BytesIO(raw))
    slides: list[dict[str, str]] = []
    for slide in presentation.slides:
        title = ""
        try:
            title_shape = slide.shapes.title
            if title_shape is not None and title_shape.has_text_frame:
                title = (title_shape.text_frame.text or "").strip()
        except Exception:  # noqa: BLE001
            title = ""
        lines: list[str] = []
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False):
                continue
            text = str(shape.text_frame.text or "")
            for line in text.splitlines():
                cleaned = line.strip()
                if cleaned and cleaned != title:
                    lines.append(cleaned)
        slides.append({"title": title, "text": "\n".join(lines)})
    return slides


def _diff_pptx(old_raw: bytes, new_raw: bytes) -> dict[str, Any]:
    old_slides = _pptx_slides(old_raw)
    new_slides = _pptx_slides(new_raw)
    changes: list[dict[str, Any]] = []
    for idx in range(max(len(old_slides), len(new_slides))):
        old_slide = old_slides[idx] if idx < len(old_slides) else None
        new_slide = new_slides[idx] if idx < len(new_slides) else None
        if old_slide is None and new_slide is not None:
            changes.append({
                "type": "slide_added", "slide": idx + 1,
                "new_title": new_slide["title"], "new_text": new_slide["text"],
            })
        elif new_slide is None and old_slide is not None:
            changes.append({
                "type": "slide_removed", "slide": idx + 1,
                "old_title": old_slide["title"], "old_text": old_slide["text"],
            })
        elif old_slide is not None and new_slide is not None and old_slide != new_slide:
            changes.append({
                "type": "slide_changed", "slide": idx + 1,
                "old_title": old_slide["title"], "new_title": new_slide["title"],
                "old_text": old_slide["text"], "new_text": new_slide["text"],
            })
    changes, truncated = _limit(changes)
    result: dict[str, Any] = {
        "format": "pptx",
        "summary": f"幻灯片变更 {len(changes)} 页（共 {len(new_slides)} 页）",
        "changes": changes,
        "fallback": False,
    }
    if truncated:
        result["truncated"] = True
    return result


# -------------------------------------------------------------------- pdf
def _pdf_pages(raw: bytes) -> list[str]:
    from pypdf import PdfReader

    if not raw:
        return []
    reader = PdfReader(BytesIO(raw))
    if getattr(reader, "is_encrypted", False):
        raise ValueError("PDF 已加密")
    pages: list[str] = []
    for page in list(reader.pages[: _MAX_PDF_PAGES]):
        text = page.extract_text() or ""
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        pages.append("\n".join(line.rstrip() for line in normalized.split("\n")).strip())
    if pages and not any(page.strip() for page in pages):
        raise ValueError("PDF 无文本层")
    return pages


def _diff_pdf(old_raw: bytes, new_raw: bytes) -> dict[str, Any]:
    old_pages = _pdf_pages(old_raw)
    new_pages = _pdf_pages(new_raw)
    changes: list[dict[str, Any]] = []
    for idx in range(max(len(old_pages), len(new_pages))):
        old_text = old_pages[idx] if idx < len(old_pages) else None
        new_text = new_pages[idx] if idx < len(new_pages) else None
        if old_text == new_text:
            continue
        if old_text is None:
            changes.append({"type": "page_added", "page": idx + 1, "new": new_text or ""})
        elif new_text is None:
            changes.append({"type": "page_removed", "page": idx + 1, "old": old_text})
        else:
            changes.append({
                "type": "page_changed", "page": idx + 1, "old": old_text, "new": new_text,
            })
    changes, truncated = _limit(changes)
    result: dict[str, Any] = {
        "format": "pdf",
        "summary": f"PDF 文本变更 {len(changes)} 页（共 {len(new_pages)} 页）",
        "changes": changes,
        "fallback": False,
    }
    if truncated:
        result["truncated"] = True
    return result


def structured_diff(old_bytes: bytes | None, new_bytes: bytes | None, *, path: str | None) -> dict[str, Any] | None:
    """返回结构化差异；非 Office/PDF 返回 None；解析失败/超大文件返回 fallback 提示。"""
    fmt = detect_format(path)
    if fmt is None:
        return None
    if old_bytes is None:
        old_bytes = b""
    if new_bytes is None:
        new_bytes = b""
    size = max(len(old_bytes), len(new_bytes))
    if size > _MAX_BYTES:
        return {
            "format": fmt, "summary": "文件超过结构化解析上限，回退二进制提示",
            "changes": [], "fallback": True,
        }
    try:
        if fmt == "docx":
            return _diff_docx(old_bytes, new_bytes)
        if fmt == "xlsx":
            return _diff_xlsx(old_bytes, new_bytes)
        if fmt == "pptx":
            return _diff_pptx(old_bytes, new_bytes)
        if fmt == "pdf":
            return _diff_pdf(old_bytes, new_bytes)
    except Exception as exc:  # noqa: BLE001 - 解析失败统一回退二进制提示
        return {
            "format": fmt, "summary": f"解析失败，回退二进制提示（{exc}）",
            "changes": [], "fallback": True,
        }
    return None
