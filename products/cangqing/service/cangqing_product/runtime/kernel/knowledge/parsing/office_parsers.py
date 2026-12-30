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


_DOCX_CN_NUM = "一二三四五六七八九十百千零两"
_DOCX_CHAPTER_RE = re.compile(rf"^第\s*([{_DOCX_CN_NUM}0-9]+)\s*[章篇卷]\s*[0-9]*\s*[|｜]?\s*(.*)$")
_DOCX_SECTION_RE = re.compile(rf"^第\s*([{_DOCX_CN_NUM}0-9]+)\s*[节条]\s*[0-9]*\s*[|｜]?\s*(.*)$")
_DOCX_SENTENCE_RE = re.compile(r"[，。？！；,?!;]")
_DOCX_EXERCISE_RE = re.compile(
    r"(如图|图\s*\d|所示|____|_{2,}|选填|为什么|下列|哪一|同学|小明|小华|小李|计算|已知|解答|"
    r"请根据|请完成|判断|正确的是|实验步骤|反思交流)"
)


def normalize_docx_heading(text: str) -> str:
    """规范化教材页眉式标题（去多余空白/页码/竖线），并返回标准章/节标题。"""
    raw = " ".join(str(text or "").split())
    match = _DOCX_CHAPTER_RE.match(raw)
    if match:
        rest = str(match.group(2) or "").strip().lstrip("|｜").strip()
        return f"第{match.group(1)}章" + (f" {rest}" if rest else "")
    match = _DOCX_SECTION_RE.match(raw)
    if match:
        rest = str(match.group(2) or "").strip().lstrip("|｜").strip()
        return f"第{match.group(1)}节" + (f" {rest}" if rest else "")
    return raw


def docx_heading_level_heuristic(
    paragraph, text: str, *, body_font_size: float = 10.5,
) -> int:  # noqa: ANN001
    """WP11：无 Heading 样式教材的标题候选启发式（可配置开关）。

    仅识别：
    - 明确“第X章/篇/卷”（1）、“第X节/条”（2）的短标题；
    - 或明显排版标题（字号显著大于正文/加粗且字号大于正文/居中加粗），且长度/标点/
      题干特征校验通过；页眉/习题类文本返回 0。
    """
    raw = " ".join(str(text or "").split())
    if not raw or len(raw) > 36:
        return 0
    if _DOCX_SENTENCE_RE.search(raw) or _DOCX_EXERCISE_RE.search(raw):
        return 0
    # 目录页条目（末尾带 /页码，例如 “第一节 物态变化 温度/7”）不作为正文标题
    if re.search(r"/\s*\d+\s*$", raw):
        return 0
    # 明显是编号习题（如 "1. xxx"）不作为章节标题
    if re.match(r"^\d+\s*[.．、]\s+\S", raw):
        return 0
    chapter = _DOCX_CHAPTER_RE.match(raw)
    if chapter:
        rest = str(chapter.group(2) or "").strip()
        if len(raw) <= 34:
            return 1
    section = _DOCX_SECTION_RE.match(raw)
    if section:
        if len(raw) <= 34:
            return 2
    # 排版启发式：收集该段落 run 字号/加粗/对齐
    sizes: list[float] = []
    bold_flags: list[bool] = []
    try:
        runs = list(getattr(paragraph, "runs", []) or [])
        for run in runs:
            txt = str(getattr(run, "text", "") or "").strip()
            if not txt:
                continue
            size = getattr(getattr(run, "font", None), "size", None)
            if size is not None and getattr(size, "pt", None):
                sizes.append(float(size.pt))
            bold_flags.append(bool(getattr(getattr(run, "font", None), "bold", False)))
    except Exception:  # noqa: BLE001
        sizes, bold_flags = [], []
    max_size = max(sizes) if sizes else 0.0
    all_bold = bool(bold_flags) and all(bold_flags)
    centered = False
    try:
        align = getattr(getattr(paragraph, "alignment", None), "name", "") or str(getattr(paragraph, "alignment", "") or "")
        centered = "CENTER" in str(align).upper()
    except Exception:  # noqa: BLE001
        centered = False
    if len(raw) <= 24:
        if max_size and max_size >= body_font_size + 1.5 and (all_bold or centered or max_size >= body_font_size + 2.5):
            return 2 if len(raw) <= 18 else 3
        if all_bold and centered and max_size >= body_font_size + 0.5:
            return 2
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
