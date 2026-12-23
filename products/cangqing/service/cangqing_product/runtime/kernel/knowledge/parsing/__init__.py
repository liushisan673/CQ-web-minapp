"""附件结构解析入口：按后缀选择解析器，输出结构块（Block）。

支持：Markdown / 纯文本 / 日志 / CSV / JSON / YAML / DOCX / XLSX / PDF。
"""

from __future__ import annotations

from pathlib import Path

from cangqing_product.runtime.kernel.knowledge.parsing.base import (
    Block,
    ParsedDocument,
    blocks_from_json,
    render_full_text,
)

SUPPORTED_EXTS = (
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".log",
    ".pdf",
    ".docx",
    ".xlsx",
)


def parse_file(filename: str, raw: bytes) -> ParsedDocument:
    """按文件后缀解析附件字节流为结构块。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix in (".md", ".markdown"):
        from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import (
            normalize_text,
            parse_markdown,
        )

        return parse_markdown(normalize_text(raw))
    if suffix in (".txt", ".log"):
        from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import (
            normalize_text,
            parse_plain_text,
        )

        return parse_plain_text(normalize_text(raw))
    if suffix == ".csv":
        from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import (
            normalize_text,
            parse_csv,
        )

        return parse_csv(normalize_text(raw))
    if suffix == ".json":
        from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import (
            normalize_text,
            parse_json,
        )

        return parse_json(normalize_text(raw))
    if suffix in (".yaml", ".yml"):
        from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import (
            normalize_text,
            parse_yaml,
        )

        return parse_yaml(normalize_text(raw))
    if suffix == ".docx":
        from cangqing_product.runtime.kernel.knowledge.parsing.office_parsers import (
            parse_docx,
        )

        return parse_docx(raw)
    if suffix == ".xlsx":
        from cangqing_product.runtime.kernel.knowledge.parsing.office_parsers import (
            parse_xlsx,
        )

        return parse_xlsx(raw)
    if suffix == ".pdf":
        from cangqing_product.runtime.kernel.knowledge.parsing.pdf_parser import parse_pdf

        return parse_pdf(raw)
    raise ValueError(f"暂不支持解析 {suffix or '该格式'}")


def parse_content(filename: str, content: str) -> ParsedDocument:
    """已落库的文本内容（上传文档 / 场景包 / 旧数据）→ 结构块。"""
    suffix = Path(filename or "").suffix.lower()
    from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import (
        parse_csv,
        parse_json,
        parse_markdown,
        parse_plain_text,
        parse_yaml,
    )

    if suffix in (".md", ".markdown"):
        return parse_markdown(content)
    if suffix == ".csv":
        return parse_csv(content)
    if suffix == ".json":
        return parse_json(content)
    if suffix in (".yaml", ".yml"):
        return parse_yaml(content)
    return parse_plain_text(content)


__all__ = [
    "Block",
    "ParsedDocument",
    "SUPPORTED_EXTS",
    "blocks_from_json",
    "parse_content",
    "parse_file",
    "render_full_text",
]
