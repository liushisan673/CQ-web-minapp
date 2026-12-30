"""知识库结构解析的基础模型。

解析器把附件转成有序的结构块（标题 / 段落 / 列表 / 表格 / 代码 / 摘要），
切片器据此按结构切分，而不是按字符数硬切（参考 Docling HybridChunker /
RAGFlow DeepDoc 的先结构后长度思路）。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

#: 块类型：heading 只作章节边界；summary 为表格/工作表摘要，独立成块。
BLOCK_KINDS = (
    "heading", "text", "list", "table", "code", "summary",
    "formula", "figure", "caption",
)


@dataclass
class Block:
    kind: str
    text: str
    heading_path: str = ""
    level: int = 0
    locator: str = ""
    # 统一结构化扩展字段（向后兼容；旧解析器可不填）
    block_id: str = ""
    page_number: int = 0
    chapter_path: str = ""
    bbox: list[float] | None = None
    reading_order: int = 0
    confidence: float | None = None
    asset_reference: str = ""
    parent_block_id: str = ""
    parser_name: str = ""
    parser_version: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class ParsedDocument:
    blocks: list[Block] = field(default_factory=list)
    full_text: str = ""
    title: str = ""
    #: 解析阶段是否截断（如 PDF 超过 80 页）
    truncated: bool = False

    def has_content(self) -> bool:
        return any(b.kind != "heading" and b.text.strip() for b in self.blocks)

    def structure_json(self) -> str:
        return json.dumps([asdict(b) for b in self.blocks], ensure_ascii=False)


def blocks_from_json(raw: str) -> list[Block]:
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(items, list):
        return []
    blocks: list[Block] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        blocks.append(
            Block(
                kind=str(item.get("kind") or "text"),
                text=str(item.get("text") or ""),
                heading_path=str(item.get("heading_path") or ""),
                level=int(item.get("level") or 0),
                locator=str(item.get("locator") or ""),
                block_id=str(item.get("block_id") or ""),
                page_number=int(item.get("page_number") or 0),
                chapter_path=str(item.get("chapter_path") or ""),
                bbox=item.get("bbox") if isinstance(item.get("bbox"), list) else None,
                reading_order=int(item.get("reading_order") or 0),
                confidence=float(item["confidence"]) if isinstance(item.get("confidence"), (int, float)) else None,
                asset_reference=str(item.get("asset_reference") or ""),
                parent_block_id=str(item.get("parent_block_id") or ""),
                parser_name=str(item.get("parser_name") or ""),
                parser_version=str(item.get("parser_version") or ""),
                extra=item.get("extra") if isinstance(item.get("extra"), dict) else {},
            )
        )
    return blocks


def join_heading_path(parts: list[tuple[int, str]]) -> str:
    return " > ".join(title for _, title in parts if title)


def join_wrapped_lines(prev: str, line: str) -> str:
    """还原被硬换行的段落：中日韩文字直接拼接，其他用空格连接。"""
    if not prev:
        return line
    last = prev[-1]
    first = line[:1]
    if _is_cjk(last) or _is_cjk(first):
        return prev + line
    return prev + " " + line


def _is_cjk(ch: str) -> bool:
    if not ch:
        return False
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
    )


def render_full_text(blocks: list[Block]) -> str:
    """块列表 → 用于 knowledge_document.content 的可读全文。"""
    parts: list[str] = []
    for block in blocks:
        text = block.text.strip()
        if not text:
            continue
        if block.kind == "heading":
            prefix = "#" * max(1, min(6, block.level or 1))
            parts.append(f"{prefix} {text}")
        else:
            parts.append(text)
    return "\n\n".join(parts)
