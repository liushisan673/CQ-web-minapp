"""文本类附件的结构解析：Markdown、纯文本/日志、CSV、JSON、YAML。"""

from __future__ import annotations

import csv
import io
import json
import re

from cangqing_product.runtime.kernel.knowledge.parsing.base import (
    Block,
    ParsedDocument,
    join_heading_path,
    join_wrapped_lines,
    render_full_text,
)

_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_MD_FENCE = re.compile(r"^\s*(```+|~~~+)")
_MD_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_MD_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")

# 纯文本标题启发式：只识别明确的编号标题，避免把普通短句误判成标题。
_HEADING_PATTERNS: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"^第[一二三四五六七八九十百千零0-9]+[篇章卷]\s*[、.．:：]?\s*.*$"), 1),
    (re.compile(r"^第[一二三四五六七八九十百千零0-9]+[节条]\s*[、.．:：]?\s*.*$"), 2),
    (re.compile(r"^[一二三四五六七八九十]+[、.．]\s*\S.*$"), 2),
    (re.compile(r"^（[一二三四五六七八九十]+）\s*\S.*$"), 3),
    (re.compile(r"^\d+(?:\.\d+)*[、.．]?\s+\S.*$"), 0),  # level 由编号层数决定
]
_MAX_NUMBERED_HEADING = 40


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError("文本编码无法识别（仅支持 UTF-8 / GB18030）")


def normalize_text(raw: bytes | str) -> str:
    text = _decode_text(raw) if isinstance(raw, bytes) else str(raw)
    return text.replace("\r\n", "\n").replace("\r", "\n")


_CN_NUM_CHARS = "一二三四五六七八九十百千零两"
_CHAPTER_HEADING_RE = re.compile(rf"^第\s*[{_CN_NUM_CHARS}0-9]+\s*[章篇卷]")
_SECTION_HEADING_RE = re.compile(rf"^第\s*[{_CN_NUM_CHARS}0-9]+\s*[节条]")
_PAGE_PREFIX_RE = re.compile(r"^\d{1,4}\s+(?=第\s*[" + _CN_NUM_CHARS + r"0-9]+\s*[章篇卷节条])")
_TRAILING_PAGE_RE = re.compile(r"\s+\d{1,4}$")
_SENTENCE_PUNCT_RE = re.compile(r"[，。？！；,?!;]")
_EXERCISE_MARKERS_RE = re.compile(
    r"(如图|图\s*\d|所示|____|_{2,}|选填|为什么|下列|哪一|同学|小明|小华|小李|计算|已知|解答|"
    r"实验步骤|反思交流|请根据|请完成|判断|正确的是)"
)


def _clean_vertical_heading(text: str, *, max_len: int) -> str | None:
    """清洗教材页眉式标题：去掉页面前缀/尾随页码，拒绝正文/题干预判特征。"""
    candidate = _PAGE_PREFIX_RE.sub("", text.strip()).strip()
    candidate = _TRAILING_PAGE_RE.sub("", candidate).strip() if len(candidate) > 8 else candidate
    if not candidate or len(candidate) > max_len:
        return None
    if _SENTENCE_PUNCT_RE.search(candidate) or _EXERCISE_MARKERS_RE.search(candidate):
        return None
    return candidate


def detect_heading_line(line: str) -> tuple[int, str] | None:
    """识别标题行（WP11 收紧版），返回 (层级, 标题文本)；非标题返回 None。

    收紧原则（基于真实教材 WP09 误判证据）：
    - 只识别明确的章节/编号结构：第X章（1）、第X节（2）、中文序号（2）、（一）（3）、
      多级数字编号 1.1 / 1.2.3（2/3）；**不再把单个“1.”“3.”等习题编号当 chapter 级标题**；
    - 拒绝含句读标点/题干预判词（如图/所示/选填/为什么/同学/计算…）的行；
    - 兼容真实教材页眉形态（如 “10 第一章 运动的世界” / “第一章 运动的世界 12”），
      剥离页码后作为章节标题，避免页码行覆盖章节栈。
    """
    stripped = " ".join(str(line or "").split())
    if not stripped or len(stripped) > _MAX_NUMBERED_HEADING:
        return None
    if stripped[-1] in "。！？；.!?;，,":
        return None

    # 1) 页眉式：页码 + 第X章/节；或章节标题 + 尾随页码
    if _PAGE_PREFIX_RE.match(stripped):
        rest = _PAGE_PREFIX_RE.sub("", stripped).strip()
        if _CHAPTER_HEADING_RE.match(rest):
            cleaned = _clean_vertical_heading(rest, max_len=32)
            return (1, cleaned) if cleaned else None
        if _SECTION_HEADING_RE.match(rest):
            cleaned = _clean_vertical_heading(rest, max_len=34)
            return (2, cleaned) if cleaned else None

    if _CHAPTER_HEADING_RE.match(stripped):
        cleaned = _clean_vertical_heading(stripped, max_len=32)
        return (1, cleaned) if cleaned else None
    if _SECTION_HEADING_RE.match(stripped):
        cleaned = _clean_vertical_heading(stripped, max_len=34)
        return (2, cleaned) if cleaned else None

    # 2) 中文序号（一、）与括号序号（（一））：仅短标题，拒绝题干
    if re.match(r"^[一二三四五六七八九十]+[、.．]\s*\S", stripped):
        cleaned = _clean_vertical_heading(stripped, max_len=26)
        return (2, cleaned) if cleaned else None
    if re.match(r"^[（(][一二三四五六七八九十]+[）)]\s*\S", stripped):
        cleaned = _clean_vertical_heading(stripped, max_len=26)
        return (3, cleaned) if cleaned else None

    # 3) 多级数字标题 1.1 / 1.2.3（必须带小数点；单数字编号视为习题，不识别）
    number = re.match(r"^(\d+(?:\.\d+)+)[、.．]?\s+\S", stripped)
    if number:
        cleaned = _clean_vertical_heading(stripped, max_len=32)
        if not cleaned:
            return None
        dots = number.group(1).count(".")
        level = 2 if dots == 1 else min(4, dots + 1)
        return level, cleaned
    return None


# ----------------------------------------------------------------- markdown
def parse_markdown(text: str) -> ParsedDocument:
    lines = text.split("\n")
    blocks: list[Block] = []
    heading_stack: list[tuple[int, str]] = []
    paragraph: list[str] = []
    index = 0

    def path() -> str:
        return join_heading_path(heading_stack)

    def flush_paragraph() -> None:
        nonlocal paragraph
        body = "\n".join(paragraph).strip()
        if body:
            blocks.append(Block(kind="text", text=body, heading_path=path()))
        paragraph = []

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()

        fence = _MD_FENCE.match(line)
        if fence:
            flush_paragraph()
            marker = fence.group(1)[:3]
            body_lines: list[str] = []
            index += 1
            while index < len(lines):
                if lines[index].strip().startswith(marker):
                    index += 1
                    break
                body_lines.append(lines[index])
                index += 1
            code = "\n".join(body_lines).rstrip()
            if code.strip():
                blocks.append(Block(kind="code", text=code, heading_path=path()))
            continue

        heading = _MD_HEADING.match(stripped)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            title = heading.group(2).strip()
            heading_stack = [item for item in heading_stack if item[0] < level]
            heading_stack.append((level, title))
            blocks.append(
                Block(kind="heading", text=title, level=level, heading_path=path())
            )
            index += 1
            continue

        if stripped.startswith("|") and index + 1 < len(lines) and _MD_TABLE_SEP.match(lines[index + 1]):
            flush_paragraph()
            start = index
            table_lines: list[str] = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                # 分隔行（|---|---|）只是格式，不作为数据行
                if not _MD_TABLE_SEP.match(lines[index]):
                    table_lines.append(lines[index].strip())
                index += 1
            blocks.append(
                Block(
                    kind="table",
                    text="\n".join(table_lines),
                    heading_path=path(),
                    locator=f"行 {start + 1}-{index}",
                )
            )
            continue

        if _MD_LIST.match(line):
            flush_paragraph()
            start = index
            items: list[str] = []
            while index < len(lines):
                current = lines[index]
                if _MD_LIST.match(current):
                    items.append(current.rstrip())
                    index += 1
                    continue
                if current.startswith(("  ", "\t")) and current.strip():
                    items.append(current.rstrip())
                    index += 1
                    continue
                break
            blocks.append(
                Block(
                    kind="list",
                    text="\n".join(items),
                    heading_path=path(),
                    locator=f"行 {start + 1}-{index}",
                )
            )
            continue

        if not stripped:
            flush_paragraph()
            index += 1
            continue

        paragraph.append(line.rstrip())
        index += 1

    flush_paragraph()
    return ParsedDocument(
        blocks=blocks,
        full_text=render_full_text(blocks),
        title=next((t for lvl, t in heading_stack if lvl == 1), ""),
    )


# ---------------------------------------------------------------- plain text
def parse_plain_text(text: str) -> ParsedDocument:
    lines = text.split("\n")
    blocks: list[Block] = []
    heading_stack: list[tuple[int, str]] = []
    paragraph: list[str] = []
    para_start = 0

    def path() -> str:
        return join_heading_path(heading_stack)

    def flush_paragraph() -> None:
        nonlocal paragraph
        if not paragraph:
            return
        body = paragraph[0]
        for line in paragraph[1:]:
            body = join_wrapped_lines(body, line)
        blocks.append(
            Block(
                kind="text",
                text=body.strip(),
                heading_path=path(),
                locator=f"行 {para_start + 1}-{para_start + len(paragraph)}",
            )
        )
        paragraph = []

    index = 0
    while index < len(lines):
        line = lines[index].rstrip()
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            index += 1
            continue

        # 下划线式标题：上一行 + === / ---
        if index + 1 < len(lines) and re.match(r"^\s*(={3,}|-{3,})\s*$", lines[index + 1]):
            flush_paragraph()
            level = 1 if "=" in lines[index + 1] else 2
            title = stripped
            heading_stack = [item for item in heading_stack if item[0] < level]
            heading_stack.append((level, title))
            blocks.append(Block(kind="heading", text=title, level=level, heading_path=path()))
            index += 2
            continue

        detected = detect_heading_line(stripped)
        if detected:
            flush_paragraph()
            level, title = detected
            heading_stack = [item for item in heading_stack if item[0] < level]
            heading_stack.append((level, title))
            blocks.append(Block(kind="heading", text=title, level=level, heading_path=path()))
            index += 1
            continue

        if not paragraph:
            para_start = index
        paragraph.append(stripped)
        index += 1

    flush_paragraph()
    return ParsedDocument(blocks=blocks, full_text=render_full_text(blocks))


# ---------------------------------------------------------------------- csv
def _table_block_text(header: list[str], rows: list[list[str]]) -> str:
    lines = ["\t".join(header)]
    for row in rows:
        padded = list(row[: len(header)]) + [""] * max(0, len(header) - len(row))
        lines.append("\t".join(padded))
    return "\n".join(lines)


def parse_csv(text: str) -> ParsedDocument:
    reader = csv.reader(io.StringIO(text))
    rows = [[str(cell).strip() for cell in row] for row in reader]
    rows = [row for row in rows if any(row)]
    if not rows:
        return ParsedDocument()
    header = rows[0]
    data = rows[1:]
    columns = [name for name in header if name]
    blocks: list[Block] = [
        Block(
            kind="summary",
            text=f"表格列：{'、'.join(columns) or '（无表头）'}；数据行数：{len(data)}。",
            locator="表头",
        )
    ]
    if data:
        blocks.append(
            Block(
                kind="table",
                text=_table_block_text(header, data),
                locator=f"行 2-{len(data) + 1}",
            )
        )
    return ParsedDocument(blocks=blocks, full_text=render_full_text(blocks))


# --------------------------------------------------------------------- json
def parse_json(text: str) -> ParsedDocument:
    try:
        data = json.loads(text)
    except ValueError:
        return parse_plain_text(text)
    return _parse_structured(data)


def parse_yaml(text: str) -> ParsedDocument:
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        yaml = None  # type: ignore[assignment]
    if yaml is not None:
        try:
            data = yaml.safe_load(text)
        except Exception:  # noqa: BLE001 - YAML 语法错误退回纯文本
            data = None
        if isinstance(data, (dict, list)):
            return _parse_structured(data)
    # 无 PyYAML 或非标准结构：按顶层 key 切块
    lines = text.split("\n")
    blocks: list[Block] = []
    key_re = re.compile(r"^([A-Za-z0-9_.-]+)\s*:")
    current_key = ""
    current: list[str] = []
    start_line = 0

    def flush() -> None:
        nonlocal current, current_key
        body = "\n".join(current).strip()
        if body:
            blocks.append(
                Block(
                    kind="text",
                    text=(f"{current_key}:\n{body}" if current_key else body),
                    heading_path=current_key,
                    locator=f"行 {start_line + 1}-{start_line + len(current)}",
                )
            )
        current = []

    for index, line in enumerate(lines):
        match = key_re.match(line)
        if match and not line.startswith((" ", "\t")):
            flush()
            current_key = match.group(1)
            start_line = index
            current = [line.rstrip()]
            continue
        if not current:
            start_line = index
        current.append(line.rstrip())
    flush()
    return ParsedDocument(blocks=blocks, full_text=render_full_text(blocks))


def _parse_structured(data: object) -> ParsedDocument:
    blocks: list[Block] = []
    if isinstance(data, dict):
        for key, value in data.items():
            rendered = value if isinstance(value, str) else json.dumps(
                value, ensure_ascii=False, indent=2
            )
            body = str(rendered).strip()
            if not body:
                continue
            blocks.append(
                Block(
                    kind="code",
                    text=f"{key}:\n{body}",
                    heading_path=str(key),
                )
            )
    elif isinstance(data, list):
        buffer: list[str] = []
        buffer_chars = 0
        start_index = 0
        for index, item in enumerate(data):
            rendered = json.dumps(item, ensure_ascii=False, indent=2)
            if buffer and buffer_chars + len(rendered) > 1200:
                blocks.append(
                    Block(
                        kind="code",
                        text="\n".join(buffer),
                        heading_path=f"[{start_index}-{index - 1}]",
                    )
                )
                buffer, buffer_chars = [], 0
                start_index = index
            buffer.append(rendered)
            buffer_chars += len(rendered)
        if buffer:
            blocks.append(
                Block(
                    kind="code",
                    text="\n".join(buffer),
                    heading_path=f"[{start_index}-{len(data) - 1}]",
                )
            )
    else:
        body = json.dumps(data, ensure_ascii=False, indent=2)
        if body.strip():
            blocks.append(Block(kind="text", text=body.strip()))
    return ParsedDocument(blocks=blocks, full_text=render_full_text(blocks))
