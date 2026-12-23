"""Office 附件的结构解析：DOCX（样式标题）与 XLSX（工作表/表头）。"""

from __future__ import annotations

import re
from io import BytesIO

from cangqing_product.runtime.kernel.knowledge.parsing.base import (
    Block,
    ParsedDocument,
    join_heading_path,
    render_full_text,
)

_DOCX_HEADING = re.compile(r"^(?:Heading|标题)\s*(\d+)$", re.IGNORECASE)


def _docx_heading_level(paragraph) -> int:  # noqa: ANN001 - python-docx 对象
    style = getattr(paragraph, "style", None)
    name = str(getattr(style, "name", "") or "").strip()
    if name.lower() == "title" or name == "标题":
        return 1
    match = _DOCX_HEADING.match(name)
    if match:
        return min(6, max(1, int(match.group(1))))
    # 没有样式名时退回大纲级别（w:outlineLvl，从 0 开始）
    try:
        p_pr = paragraph._p.pPr
        if p_pr is not None and p_pr.outlineLvl is not None:
            return min(6, int(p_pr.outlineLvl.val) + 1)
    except Exception:  # noqa: BLE001 - 样式解析失败按正文处理
        pass
    return 0


def _is_list_paragraph(paragraph) -> bool:  # noqa: ANN001
    style = getattr(paragraph, "style", None)
    name = str(getattr(style, "name", "") or "")
    if "List" in name or "列表" in name:
        return True
    try:
        p_pr = paragraph._p.pPr
        return p_pr is not None and p_pr.numPr is not None
    except Exception:  # noqa: BLE001
        return False


def parse_docx(raw: bytes) -> ParsedDocument:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(BytesIO(raw))
    blocks: list[Block] = []
    heading_stack: list[tuple[int, str]] = []
    table_index = 0

    def path() -> str:
        return join_heading_path(heading_stack)

    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = (paragraph.text or "").strip()
            if not text:
                continue
            level = _docx_heading_level(paragraph)
            if level:
                heading_stack = [item for item in heading_stack if item[0] < level]
                heading_stack.append((level, text))
                blocks.append(
                    Block(kind="heading", text=text, level=level, heading_path=path())
                )
                continue
            kind = "list" if _is_list_paragraph(paragraph) else "text"
            blocks.append(Block(kind=kind, text=text, heading_path=path()))
        elif tag == "tbl":
            table = Table(child, document)
            table_index += 1
            rows: list[str] = []
            for row in table.rows:
                cells = [
                    " ".join((cell.text or "").split()).strip()
                    for cell in row.cells
                ]
                if any(cells):
                    rows.append("\t".join(cells))
            if rows:
                blocks.append(
                    Block(
                        kind="table",
                        text="\n".join(rows),
                        heading_path=path(),
                        locator=f"表格 {table_index}",
                    )
                )
    return ParsedDocument(
        blocks=blocks,
        full_text=render_full_text(blocks),
        title=heading_stack[0][1] if heading_stack else "",
    )


def parse_xlsx(raw: bytes) -> ParsedDocument:
    from openpyxl import load_workbook

    workbook = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    blocks: list[Block] = []
    first_title = ""
    try:
        for sheet in workbook.worksheets:
            if not first_title:
                first_title = str(sheet.title or "")
            title = str(sheet.title or "Sheet")
            rows: list[list[str]] = []
            for row in sheet.iter_rows(values_only=True):
                values = ["" if value is None else str(value) for value in row]
                if any(cell.strip() for cell in values):
                    rows.append(values)
            if not rows:
                continue
            width = max(len(row) for row in rows)
            rows = [row + [""] * (width - len(row)) for row in rows]
            # 去掉全空的尾列
            while width > 0 and all(not row[width - 1].strip() for row in rows):
                width -= 1
                rows = [row[:width] for row in rows]
            if width == 0:
                continue
            header = rows[0]
            data = rows[1:]
            heading_stack = [(1, title)]
            columns = [name for name in header if name.strip()]
            blocks.append(
                Block(
                    kind="summary",
                    text=(
                        f"工作表「{title}」：列 {'、'.join(columns) or '（无表头）'}；"
                        f"数据行数 {len(data)}。"
                    ),
                    heading_path=title,
                    locator=f"工作表 {title}",
                )
            )
            if data:
                lines = ["\t".join(header)]
                lines.extend("\t".join(row) for row in data)
                blocks.append(
                    Block(
                        kind="table",
                        text="\n".join(lines),
                        heading_path=join_heading_path(heading_stack),
                        locator=f"工作表 {title}",
                    )
                )
    finally:
        workbook.close()
    return ParsedDocument(
        blocks=blocks,
        full_text=render_full_text(blocks),
        title=first_title,
    )
