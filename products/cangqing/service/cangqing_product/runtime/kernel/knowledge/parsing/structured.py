"""统一结构化文档模型（WP03）。

所有解析器（pypdf / MinerU / OCR / python-docx / openpyxl / 文本）统一输出
``StructuredDocument``；O5 业务层与 Chunker 不直接依赖任何第三方专有结构。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from cangqing_product.runtime.kernel.knowledge.parsing.base import Block, render_full_text

STRUCTURED_BLOCK_TYPES = (
    "document", "page", "heading", "paragraph", "formula", "table",
    "figure", "caption", "list", "code",
)


@dataclass
class StructuredBlock:
    block_id: str = ""
    block_type: str = "paragraph"
    content: str = ""
    page_number: int = 0
    chapter_path: str = ""
    bbox: list[float] | None = None
    reading_order: int = 0
    confidence: float | None = None
    asset_reference: str = ""
    parent_block_id: str = ""
    parser_name: str = ""
    parser_version: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StructuredBlock":
        if not isinstance(data, dict):
            return cls()
        bbox = data.get("bbox")
        if not (isinstance(bbox, list) and len(bbox) == 4):
            bbox = None
        confidence = data.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            confidence = None
        return cls(
            block_id=str(data.get("block_id") or ""),
            block_type=str(data.get("block_type") or data.get("type") or "paragraph"),
            content=str(data.get("content") if data.get("content") is not None else (data.get("text") or "")),
            page_number=int(data.get("page_number") or data.get("page") or 0),
            chapter_path=str(data.get("chapter_path") or ""),
            bbox=bbox,
            reading_order=int(data.get("reading_order") or 0),
            confidence=float(confidence) if confidence is not None else None,
            asset_reference=str(data.get("asset_reference") or ""),
            parent_block_id=str(data.get("parent_block_id") or ""),
            parser_name=str(data.get("parser_name") or ""),
            parser_version=str(data.get("parser_version") or ""),
            extra=data.get("extra") if isinstance(data.get("extra"), dict) else {},
        )


@dataclass
class StructuredDocument:
    title: str = ""
    parser_name: str = ""
    parser_version: str = "1"
    page_count: int = 0
    blocks: list[StructuredBlock] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    assets: dict[str, dict[str, Any]] = field(default_factory=dict)

    def has_content(self) -> bool:
        return any(
            b.block_type not in ("heading", "page", "document", "caption")
            and str(b.content or "").strip()
            for b in self.blocks
        )

    def full_text(self) -> str:
        return render_full_text(structured_to_legacy_blocks(self))

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": 1,
            "title": self.title,
            "parser_name": self.parser_name,
            "parser_version": self.parser_version,
            "page_count": int(self.page_count or 0),
            "blocks": [b.to_dict() for b in self.blocks],
            "warnings": list(self.warnings),
            "metadata": self.metadata,
            "assets": self.assets,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StructuredDocument":
        data = data if isinstance(data, dict) else {}
        blocks = [
            StructuredBlock.from_dict(item)
            for item in (data.get("blocks") or [])
            if isinstance(item, dict)
        ]
        if any(b.block_type not in STRUCTURED_BLOCK_TYPES for b in blocks):
            for b in blocks:
                if b.block_type not in STRUCTURED_BLOCK_TYPES:
                    b.block_type = "paragraph"
        return cls(
            title=str(data.get("title") or ""),
            parser_name=str(data.get("parser_name") or ""),
            parser_version=str(data.get("parser_version") or "1"),
            page_count=int(data.get("page_count") or 0),
            blocks=blocks,
            warnings=[str(w) for w in (data.get("warnings") or [])],
            metadata=data.get("metadata") if isinstance(data.get("metadata"), dict) else {},
            assets=data.get("assets") if isinstance(data.get("assets"), dict) else {},
        )


_LEGACY_KIND_MAP = {
    "heading": "heading",
    "paragraph": "text",
    "text": "text",
    "list": "list",
    "table": "table",
    "code": "code",
    "formula": "formula",
    "figure": "figure",
    "caption": "caption",
}

_STRUCTURED_TYPE_MAP = {
    "heading": "heading",
    "text": "paragraph",
    "paragraph": "paragraph",
    "list": "list",
    "table": "table",
    "code": "code",
    "formula": "formula",
    "figure": "figure",
    "caption": "caption",
    "summary": "paragraph",
}


def structured_to_legacy_blocks(doc: StructuredDocument) -> list[Block]:
    out: list[Block] = []
    for index, sb in enumerate(doc.blocks):
        if sb.block_type in ("page", "document"):
            continue
        kind = _LEGACY_KIND_MAP.get(sb.block_type, "text")
        level = 0
        if sb.block_type == "heading":
            level = int(sb.extra.get("level") or 1)
        locator = str(sb.extra.get("locator") or "")
        if not locator and sb.page_number:
            locator = f"p.{sb.page_number}"
        out.append(
            Block(
                kind=kind,
                text=str(sb.content or ""),
                heading_path=str(sb.chapter_path or ""),
                level=level,
                locator=locator,
                block_id=sb.block_id or f"b{index}",
                page_number=int(sb.page_number or 0),
                chapter_path=str(sb.chapter_path or ""),
                bbox=sb.bbox,
                reading_order=int(sb.reading_order if sb.reading_order else index),
                confidence=sb.confidence,
                asset_reference=sb.asset_reference,
                parent_block_id=sb.parent_block_id,
                parser_name=sb.parser_name or doc.parser_name,
                parser_version=sb.parser_version or doc.parser_version,
                extra=dict(sb.extra or {}),
            )
        )
    return out


def structured_from_legacy_blocks(
    blocks: list[Block],
    *,
    parser_name: str,
    parser_version: str = "1",
    title: str = "",
    page_count: int = 0,
    warnings: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> StructuredDocument:
    out_blocks: list[StructuredBlock] = []
    counter = 0
    for block in blocks:
        counter += 1
        btype = _STRUCTURED_TYPE_MAP.get(str(block.kind or "text"), "paragraph")
        extra: dict[str, Any] = dict(block.extra or {})
        if block.kind == "heading":
            extra.setdefault("level", int(block.level or 1))
        if block.locator:
            extra.setdefault("locator", block.locator)
        if btype == "formula":
            extra.setdefault("latex", _strip_formula_delimiters(block.text))
        out_blocks.append(
            StructuredBlock(
                block_id=block.block_id or f"b{counter}",
                block_type=btype,
                content=str(block.text or ""),
                page_number=int(block.page_number or 0),
                chapter_path=str(block.chapter_path or block.heading_path or ""),
                bbox=block.bbox,
                reading_order=int(block.reading_order or counter),
                confidence=block.confidence,
                asset_reference=str(block.asset_reference or ""),
                parent_block_id=str(block.parent_block_id or ""),
                parser_name=block.parser_name or parser_name,
                parser_version=block.parser_version or parser_version,
                extra=extra,
            )
        )
    return StructuredDocument(
        title=title,
        parser_name=parser_name,
        parser_version=parser_version,
        page_count=page_count,
        blocks=out_blocks,
        warnings=list(warnings or []),
        metadata=dict(metadata or {}),
    )


def _strip_formula_delimiters(text: str) -> str:
    value = str(text or "").strip()
    for left, right in (("$$", "$$"), ("$", "$"), ("\\[", "\\]"), ("\\(", "\\)")):
        if value.startswith(left) and value.endswith(right) and len(value) > len(left) + len(right):
            return value[len(left):-len(right)].strip()
    return value


def normalize_block_type(value: str) -> str:
    raw = str(value or "").strip().lower()
    mapping = {
        "title": "heading",
        "header": "heading",
        "text": "paragraph",
        "body": "paragraph",
        "equation": "formula",
        "interline_equation": "formula",
        "inline_equation": "formula",
        "image": "figure",
        "img": "figure",
        "figure_caption": "caption",
        "table_caption": "caption",
        "table_footnote": "caption",
        "table_body": "table",
        "list_item": "list",
        "list-item": "list",
    }
    raw = mapping.get(raw, raw)
    return raw if raw in STRUCTURED_BLOCK_TYPES else "paragraph"


__all__ = [
    "STRUCTURED_BLOCK_TYPES",
    "StructuredBlock",
    "StructuredDocument",
    "normalize_block_type",
    "structured_from_legacy_blocks",
    "structured_to_legacy_blocks",
]
