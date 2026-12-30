"""PDF 结构解析（尽力而为）：页边界 + 编号标题 + 页眉页脚剔除 + 段落还原。

PDF 没有 DOCX 那样可直接读取的样式树，这里只用文本信号做启发式结构，
不引入版面模型重依赖（docling / mineru 需 torch）。
"""

from __future__ import annotations

import math
import os
import re
from io import BytesIO

from cangqing_product.runtime.kernel.knowledge.parsing.base import (
    Block,
    ParsedDocument,
    join_heading_path,
    join_wrapped_lines,
    render_full_text,
)
from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import (
    detect_heading_line,
)

_DEFAULT_MAX_PDF_PAGES = 1000
_DIGITS = re.compile(r"\d+")


def max_pdf_pages() -> int:
    """PDF 解析页数上限：默认 1000，支持运营端系统设置与环境变量覆盖（WP11）。"""
    from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

    legacy = os.environ.get("CQ_KB_MAX_PDF_PAGES", "").strip()
    if legacy and not os.environ.get("CQ_O5_KNOWLEDGE_MAX_PDF_PAGES", "").strip():
        try:
            return max(1, min(int(legacy), 10000))
        except ValueError:
            pass
    return parsing_settings.max_pdf_pages()


def _normalize_margin(line: str) -> str:
    return _DIGITS.sub("#", " ".join(line.split())).strip().lower()


def _repeated_margins(page_lines: list[list[str]]) -> set[str]:
    """跨页重复出现在页首/页尾的行（页眉、页脚、页码）视为版式噪声。"""
    if len(page_lines) < 3:
        return set()
    counts: dict[str, int] = {}
    for lines in page_lines:
        non_empty = [line for line in lines if line.strip()]
        if not non_empty:
            continue
        edge = non_empty[:2] + non_empty[-2:]
        for key in {_normalize_margin(line) for line in edge}:
            if key:
                counts[key] = counts.get(key, 0) + 1
    threshold = max(2, math.ceil(len(page_lines) * 0.5))
    return {key for key, count in counts.items() if count >= threshold}


def _strip_margins(lines: list[str], repeated: set[str]) -> list[str]:
    if not repeated:
        return lines
    non_empty_indexes = [idx for idx, line in enumerate(lines) if line.strip()]
    edge_indexes = set(non_empty_indexes[:2] + non_empty_indexes[-2:])
    cleaned: list[str] = []
    for idx, line in enumerate(lines):
        if idx in edge_indexes and _normalize_margin(line) in repeated:
            continue
        cleaned.append(line)
    return cleaned


def parse_pdf(raw: bytes) -> ParsedDocument:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - 依赖缺失
        raise ValueError("缺少 pypdf，无法解析 PDF") from exc
    if not raw:
        raise ValueError("PDF 文件为空")
    try:
        reader = PdfReader(BytesIO(raw))
    except Exception as exc:  # noqa: BLE001 - 损坏/非 PDF
        raise ValueError(f"PDF 解析失败：{exc}") from exc
    if getattr(reader, "is_encrypted", False):
        raise ValueError("PDF 已加密，无法解析")
    total_pages = len(reader.pages)
    page_limit = max_pdf_pages()
    pages = list(reader.pages[:page_limit])
    page_lines: list[list[str]] = []
    for page in pages:
        text = page.extract_text() or ""
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        page_lines.append([line.rstrip() for line in normalized.split("\n")])

    repeated = _repeated_margins(page_lines)
    blocks: list[Block] = []
    heading_stack: list[tuple[int, str]] = []

    def path() -> str:
        return join_heading_path(heading_stack)

    for page_no, raw_lines in enumerate(page_lines, start=1):
        lines = _strip_margins(raw_lines, repeated)
        paragraph: list[str] = []

        def flush() -> None:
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
                    locator=f"p.{page_no}",
                )
            )
            paragraph = []

        for line in lines:
            stripped = line.strip()
            if not stripped:
                flush()
                continue
            detected = detect_heading_line(stripped)
            if detected:
                flush()
                level, title = detected
                heading_stack = [item for item in heading_stack if item[0] < level]
                heading_stack.append((level, title))
                blocks.append(
                    Block(
                        kind="heading",
                        text=title,
                        level=level,
                        heading_path=path(),
                        locator=f"p.{page_no}",
                    )
                )
                continue
            paragraph.append(stripped)
        flush()

    return ParsedDocument(
        blocks=blocks,
        full_text=render_full_text(blocks),
        truncated=total_pages > page_limit,
    )
