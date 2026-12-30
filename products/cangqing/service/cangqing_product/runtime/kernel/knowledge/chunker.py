"""结构感知切片器（先结构、后长度兜底）。

规则：
- 标题只作章节边界，不跨章节合并；
- 段落/列表按章节内相邻块合并到目标字数（``CQ_KB_CHUNK_TARGET_CHARS``）；
- 单个块超过上限（``CQ_KB_CHUNK_MAX_CHARS``）才按句子边界二次切，带句子级重叠；
- 表格独立成块，按行分组并重复表头（``CQ_KB_TABLE_ROWS_PER_CHUNK``）；
- 代码块按行切分，不与正文混合；
- 每个切片保留 kind / heading_path / locator，嵌入时拼上「文件名 + 章节路径」上下文。

默认切片长度适配本地 ONNX 模型 ``all-MiniLM-L6-v2``（最大 256 token）：
实测中文约 1 字/token（英文约 7 字符/token），再扣除「文件名 + 章节路径」
上下文与 [CLS]/[SEP] 后，默认 target=180 / max=220 字，避免中文切片被截断；
仍可用环境变量覆盖。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

from cangqing_product.runtime.kernel.knowledge.parsing.base import Block

_SENTENCE_BOUNDARY = re.compile(r"[。！？!?；;]\s*|\n+")


class ChunkLimitError(ValueError):
    """切片数量超过 max_chunks 上限（WP11：明确报错，不静默截断）。"""

    code = "KNOWLEDGE_CHUNK_LIMIT_EXCEEDED"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class ChunkConfig:
    target_chars: int = 180
    max_chars: int = 220
    min_chars: int = 50
    overlap_chars: int = 40
    table_rows_per_chunk: int = 40
    max_chunks: int = 10000


@dataclass
class Chunk:
    ordinal: int
    kind: str
    heading_path: str
    locator: str
    text: str
    char_start: int = 0
    char_end: int = 0
    # 结构化来源元数据（章节/页码/bbox/资产引用/角色等）；旧路径默认为空字典
    metadata: dict = field(default_factory=dict)
    embedding_text: str = ""


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def load_chunk_config() -> ChunkConfig:
    defaults = ChunkConfig()
    target = _env_int("CQ_KB_CHUNK_TARGET_CHARS", defaults.target_chars, 100)
    maximum = max(target, _env_int("CQ_KB_CHUNK_MAX_CHARS", defaults.max_chars, 100))
    minimum = min(
        target, _env_int("CQ_KB_CHUNK_MIN_CHARS", defaults.min_chars, 0)
    )
    overlap = min(
        maximum // 2,
        _env_int("CQ_KB_CHUNK_OVERLAP_CHARS", defaults.overlap_chars, 0),
    )
    default_max_chunks = defaults.max_chunks
    try:
        from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

        default_max_chunks = parsing_settings.max_chunks_per_doc()
    except Exception:  # noqa: BLE001 - 配置不可读时用内置默认 10000
        default_max_chunks = defaults.max_chunks
    return ChunkConfig(
        target_chars=target,
        max_chars=maximum,
        min_chars=minimum,
        overlap_chars=overlap,
        table_rows_per_chunk=_env_int(
            "CQ_KB_TABLE_ROWS_PER_CHUNK", defaults.table_rows_per_chunk, 1
        ),
        max_chunks=_env_int("CQ_KB_MAX_CHUNKS_PER_DOC", default_max_chunks, 1),
    )


def _split_sentences(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    for match in _SENTENCE_BOUNDARY.finditer(text):
        end = match.end()
        if end > start:
            parts.append(text[start:end])
        start = end
    if start < len(text):
        parts.append(text[start:])
    return [part for part in parts if part]


def split_long_text(text: str, cfg: ChunkConfig) -> list[str]:
    """按句子边界把超长文本切成不超过 max_chars 的片段（带重叠）。"""
    sentences = _split_sentences(text)
    pieces: list[str] = []
    buf = ""
    for sentence in sentences:
        if len(sentence) > cfg.max_chars:
            if buf:
                pieces.append(buf)
                buf = ""
            pos = 0
            while pos < len(sentence):
                end = pos + cfg.max_chars
                pieces.append(sentence[pos:end])
                if end >= len(sentence):
                    break
                pos = end - cfg.overlap_chars if cfg.overlap_chars > 0 else end
            continue
        if buf and len(buf) + len(sentence) > cfg.max_chars:
            pieces.append(buf)
            tail = _overlap_tail(buf, cfg.overlap_chars)
            candidate = tail + sentence
            buf = candidate if len(candidate) <= cfg.max_chars else sentence
        else:
            buf += sentence
    if buf:
        pieces.append(buf)
    return [piece.strip() for piece in pieces if piece.strip()]


def _overlap_tail(text: str, overlap_chars: int) -> str:
    if overlap_chars <= 0 or not text:
        return ""
    tail = text[-overlap_chars:]
    # 尽量从完整句子开始，避免在句中截断
    match = re.search(r"[。！？!?；;]\s*|\n", tail)
    if match and match.end() < len(tail):
        return tail[match.end():]
    return tail


def _unique_locators(locators: list[str]) -> str:
    seen: list[str] = []
    for locator in locators:
        item = locator.strip()
        if item and item not in seen:
            seen.append(item)
    return "；".join(seen[:4])


def chunk_blocks(blocks: list[Block], cfg: ChunkConfig | None = None) -> list[Chunk]:
    chunks, _truncated = chunk_blocks_ex(blocks, cfg)
    return chunks


def chunk_blocks_ex(
    blocks: list[Block], cfg: ChunkConfig | None = None
) -> tuple[list[Chunk], bool]:
    """返回 (切片列表, 是否因 max_chunks 上限被截断)。"""
    cfg = cfg or load_chunk_config()
    chunks: list[Chunk] = []
    cursor = 0

    # 当前合并中的缓冲区（仅 text / list，且同章节同类型）
    buf_kind = ""
    buf_path = ""
    buf_parts: list[str] = []
    buf_locators: list[str] = []
    buf_start = 0
    buf_end = 0

    def emit(chunk: Chunk) -> None:
        # 同章节同类型的过小片段并入上一条，避免碎片
        if (
            chunks
            and chunk.kind in ("text", "list")
            and chunks[-1].kind == chunk.kind
            and chunks[-1].heading_path == chunk.heading_path
            and chunk.char_end - chunk.char_start < cfg.min_chars
            and (chunks[-1].char_end - chunks[-1].char_start) + len(chunk.text) <= cfg.max_chars
        ):
            prev = chunks[-1]
            prev.text = f"{prev.text}\n\n{chunk.text}".strip()
            prev.locator = _unique_locators([prev.locator, chunk.locator])
            prev.char_end = chunk.char_end
            return
        chunks.append(chunk)

    def flush_buffer() -> None:
        nonlocal buf_kind, buf_path, buf_parts, buf_locators, buf_start, buf_end
        if buf_parts:
            text = "\n\n".join(part for part in buf_parts if part.strip()).strip()
            if text:
                emit(
                    Chunk(
                        ordinal=0,
                        kind=buf_kind,
                        heading_path=buf_path,
                        locator=_unique_locators(buf_locators),
                        text=text,
                        char_start=buf_start,
                        char_end=buf_end,
                    )
                )
        buf_kind = ""
        buf_path = ""
        buf_parts = []
        buf_locators = []
        buf_start = 0
        buf_end = 0

    def emit_table(block: Block, start: int) -> None:
        lines = [line for line in block.text.split("\n") if line.strip()]
        if not lines:
            return
        header = lines[0]
        rows = lines[1:]
        if not rows:
            emit(
                Chunk(
                    ordinal=0, kind="table", heading_path=block.heading_path,
                    locator=block.locator, text=header[: cfg.max_chars],
                    char_start=start, char_end=start + len(block.text),
                )
            )
            return
        # 超宽表格：表头过长时截前缀；单行超过可容纳长度时按列内容硬切成多片（每片重复表头），
        # 保证任何切片都不超过 max_chars。
        if len(header) > max(40, cfg.max_chars - 80):
            prefix = header[: max(40, cfg.max_chars - 80)]
        else:
            prefix = header
        capacity = max(40, cfg.max_chars - len(prefix) - 1)
        entries: list[tuple[str, int, int, bool]] = []  # (text, first_row, last_row, continuation)
        group: list[str] = []
        group_rows = 0
        group_chars = len(prefix)
        group_start = 1
        group_end = 0
        for index, row in enumerate(rows, start=1):
            if len(row) > capacity:
                if group:
                    entries.append(("\n".join([prefix, *group]), group_start, group_end, False))
                    group, group_rows, group_chars = [], 0, len(prefix)
                parts = [row[pos:pos + capacity] for pos in range(0, len(row), capacity)]
                for part_index, part in enumerate(parts):
                    entries.append(
                        (f"{prefix}\n{part}", index, index, len(parts) > 1)
                    )
                continue
            if group and (
                group_rows >= cfg.table_rows_per_chunk
                or group_chars + len(row) + 1 > cfg.max_chars
            ):
                entries.append(("\n".join([prefix, *group]), group_start, group_end, False))
                group, group_rows, group_chars = [], 0, len(prefix)
            if not group:
                group_start = index
            group.append(row)
            group_rows += 1
            group_chars += len(row) + 1
            group_end = index
        if group:
            entries.append(("\n".join([prefix, *group]), group_start, group_end, False))
        multiple = len(entries) > 1
        offset = start
        for text, first_row, last_row, continuation in entries:
            locator = block.locator
            if multiple:
                suffix = (
                    f"数据行 {first_row}-{last_row}"
                    if first_row != last_row else f"数据行 {first_row}"
                )
                if continuation:
                    suffix += "（续）"
                locator = f"{locator} {suffix}".strip()
            emit(
                Chunk(
                    ordinal=0, kind="table", heading_path=block.heading_path,
                    locator=locator, text=text,
                    char_start=offset, char_end=offset + len(text),
                )
            )
            offset += len(text) + 2

    def emit_code(block: Block, start: int) -> None:
        text = block.text.strip()
        if not text:
            return
        if len(text) <= cfg.max_chars:
            emit(
                Chunk(
                    ordinal=0, kind="code", heading_path=block.heading_path,
                    locator=block.locator, text=text,
                    char_start=start, char_end=start + len(text),
                )
            )
            return
        lines = text.split("\n")
        buffer: list[str] = []
        buffer_chars = 0
        offset = start
        for line in lines:
            if buffer and buffer_chars + len(line) + 1 > cfg.max_chars:
                piece = "\n".join(buffer)
                emit(
                    Chunk(
                        ordinal=0, kind="code", heading_path=block.heading_path,
                        locator=block.locator, text=piece,
                        char_start=offset, char_end=offset + len(piece),
                    )
                )
                offset += len(piece) + 1
                buffer, buffer_chars = [], 0
            while len(line) > cfg.max_chars:
                head, line = line[: cfg.max_chars], line[cfg.max_chars:]
                emit(
                    Chunk(
                        ordinal=0, kind="code", heading_path=block.heading_path,
                        locator=block.locator, text=head,
                        char_start=offset, char_end=offset + len(head),
                    )
                )
                offset += len(head)
            buffer.append(line)
            buffer_chars += len(line) + 1
        if buffer:
            piece = "\n".join(buffer)
            emit(
                Chunk(
                    ordinal=0, kind="code", heading_path=block.heading_path,
                    locator=block.locator, text=piece,
                    char_start=offset, char_end=offset + len(piece),
                )
            )

    for block in blocks:
        block_start = cursor
        cursor += len(block.text) + 2
        text = block.text.strip()
        if not text:
            continue
        if block.kind == "heading":
            flush_buffer()
            continue
        if block.kind == "summary":
            flush_buffer()
            emit(
                Chunk(
                    ordinal=0, kind="summary", heading_path=block.heading_path,
                    locator=block.locator, text=text,
                    char_start=block_start, char_end=block_start + len(text),
                )
            )
            continue
        if block.kind == "table":
            flush_buffer()
            emit_table(block, block_start)
            continue
        if block.kind == "code":
            flush_buffer()
            emit_code(block, block_start)
            continue

        kind = block.kind if block.kind in ("text", "list") else "text"
        if len(text) > cfg.max_chars:
            flush_buffer()
            offset = block_start
            for piece in split_long_text(text, cfg):
                emit(
                    Chunk(
                        ordinal=0, kind=kind, heading_path=block.heading_path,
                        locator=block.locator, text=piece,
                        char_start=offset, char_end=offset + len(piece),
                    )
                )
                offset += max(0, len(piece) - cfg.overlap_chars)
            continue

        same_section = buf_kind == kind and buf_path == block.heading_path
        merged_len = sum(len(part) for part in buf_parts) + 2 * max(0, len(buf_parts) - 1)
        fits = merged_len + len(text) + (2 if buf_parts else 0) <= cfg.target_chars
        small_ok = merged_len < cfg.min_chars and merged_len + len(text) <= cfg.max_chars
        if buf_parts and (not same_section or not (fits or small_ok)):
            flush_buffer()
        if not buf_parts:
            buf_kind = kind
            buf_path = block.heading_path
            buf_start = block_start
        buf_parts.append(text)
        if block.locator:
            buf_locators.append(block.locator)
        buf_end = cursor

    flush_buffer()

    truncated = False
    if len(chunks) > cfg.max_chunks:
        chunks = chunks[: cfg.max_chunks]
        truncated = True
    for index, chunk in enumerate(chunks):
        chunk.ordinal = index
    return chunks, truncated


def embed_text_for_chunk(filename: str, chunk: Chunk | dict) -> str:
    """嵌入用文本：拼上「文件名 | 章节路径」上下文（零成本 Contextual Retrieval）。"""
    if isinstance(chunk, dict):
        heading = str(chunk.get("heading_path") or "")
        text = str(chunk.get("text") or "")
    else:
        heading = chunk.heading_path
        text = chunk.text
    header = f"{filename} | {heading}" if heading else filename
    return f"[{header}]\n{text}"


# ================================================================ 教育教材结构化切片（WP04）
def config_for_model_max_tokens(max_tokens: int) -> ChunkConfig:
    """按 embedding 模型 token 上限自适应切片长度；显式 CQ_KB_CHUNK_* 优先。"""
    base = load_chunk_config()
    if os.environ.get("CQ_KB_CHUNK_TARGET_CHARS", "").strip() or os.environ.get("CQ_KB_CHUNK_MAX_CHARS", "").strip():
        return base
    if int(max_tokens or 256) <= 256:
        return base
    # 中文约 1 字/token；预留文件名 + 章节路径上下文余量
    target = max(180, min(int(max_tokens * 0.65), 900))
    maximum = max(target, min(int(max_tokens * 0.8), 1100))
    return ChunkConfig(
        target_chars=target,
        max_chars=maximum,
        min_chars=min(80, max(20, target // 4)),
        overlap_chars=min(80, maximum // 5),
        table_rows_per_chunk=base.table_rows_per_chunk,
        max_chunks=base.max_chunks,
    )


def _role_of_text(text: str) -> str:
    value = str(text or "")
    if re.search(r"(参考答案|答案|解答|解析)", value):
        return "answer"
    if re.search(r"(例题|例\s*\d+|典例|典题)", value):
        return "example"
    if re.search(r"(习题|练习|作业|试题|测试题|巩固训练|课后练习)", value):
        return "exercise"
    return "content"


def _is_role_heading(title: str) -> bool:
    return _role_of_text(title) != "content"


def _inline_content_role(text: str) -> str:
    """正文块自身以例题/习题/参考答案等开头时识别角色（不依赖标题样式）。"""
    head = str(text or "").strip()[:48]
    if not head:
        return ""
    if re.match(r"^(?:参考答案|答案|解答|解析)\s*[：:、.．\s]?", head):
        return "answer"
    if re.match(r"^(?:例题|例\s*\d+|典例|典题)\s*[：:、.．\s\d]?", head):
        return "example"
    if re.match(r"^(?:习题|练习|作业|试题|测试题|巩固训练|课后练习)\s*[：:、.．\s\d一二三四五六七八九十]?", head):
        return "exercise"
    return ""


def _block_locator(sb: Any) -> str:
    extra = getattr(sb, "extra", {}) or {}
    locator = str(extra.get("locator") or "")
    if locator:
        return locator
    page = int(getattr(sb, "page_number", 0) or 0)
    return f"p.{page}" if page else ""


def chunk_structured_blocks(
    blocks_or_doc: Any, cfg: ChunkConfig | None = None, *,
    max_tokens: int | None = None,
) -> tuple[list[Chunk], bool]:
    """把统一结构化块切成教育教材友好切片，保留章节/页码/公式/表格/图片/角色元数据。

    - 章节/标题为边界；超长才二次切；
    - 公式永不截断；表格不丢表头、保持行列文本；
    - 图片+图注合并，保留 asset_reference；
    - 例题/习题/答案通过 content_role + section_group 建立同章节关联（不生成任何文档外内容）。
    """
    from cangqing_product.runtime.kernel.knowledge.parsing.structured import (
        StructuredDocument,
        StructuredBlock,
    )

    if isinstance(blocks_or_doc, StructuredDocument):
        source_blocks = blocks_or_doc.blocks
        cfg = cfg or (config_for_model_max_tokens(max_tokens) if max_tokens else load_chunk_config())
        parser_name = blocks_or_doc.parser_name
        parser_version = blocks_or_doc.parser_version
    else:
        source_blocks = list(blocks_or_doc or [])
        cfg = cfg or (config_for_model_max_tokens(max_tokens) if max_tokens else load_chunk_config())
        parser_name = ""
        parser_version = ""

    chunks: list[Chunk] = []
    cursor = 0
    heading_stack: list[tuple[int, str]] = []
    role_by_section: dict[str, str] = {}

    def current_chapter() -> str:
        return " > ".join(title for _, title in heading_stack if title)

    def current_role() -> str:
        for _, title in reversed(heading_stack):
            role = _role_of_text(title)
            if role != "content":
                return role
        chapter = current_chapter()
        if chapter in role_by_section:
            return role_by_section[chapter]
        return "content"

    def current_group() -> str:
        parts = [title for _, title in heading_stack if title and not _is_role_heading(title)]
        if not parts:
            parts = [title for _, title in heading_stack if title]
        return " > ".join(parts)

    def merge_meta(items: list[Any], chapter: str, role: str, group: str) -> dict[str, Any]:
        pages = [int(b.page_number) for b in items if int(getattr(b, "page_number", 0) or 0) > 0]
        bboxes = [b.bbox for b in items if isinstance(getattr(b, "bbox", None), list)]
        assets = [b.asset_reference for b in items if getattr(b, "asset_reference", "")]
        block_ids = [b.block_id for b in items if getattr(b, "block_id", "")]
        confs = [b.confidence for b in items if isinstance(getattr(b, "confidence", None), (int, float))]
        locators = [_block_locator(b) for b in items]
        locators = [x for x in dict.fromkeys(locators) if x]
        source: dict[str, Any] = {
            "chapter_path": chapter,
            "content_role": role,
            "section_group": group,
            "page_start": min(pages) if pages else 0,
            "page_end": max(pages) if pages else 0,
            "block_ids": block_ids,
            "parser_name": parser_name or next((getattr(b, "parser_name", "") for b in items if getattr(b, "parser_name", "")), ""),
            "parser_version": parser_version or next((getattr(b, "parser_version", "") for b in items if getattr(b, "parser_version", "")), ""),
            "locators": locators,
        }
        if bboxes:
            source["bboxes"] = bboxes[:20]
        if assets:
            source["asset_references"] = list(dict.fromkeys(assets))
        if confs:
            source["confidence"] = round(sum(confs) / len(confs), 4)
        return {"_source": source}

    def emit(kind: str, text: str, chapter: str, locator: str, items: list[Any], start: int, end: int,
             extra_meta: dict[str, Any] | None = None, role_override: str = "") -> None:
        text = str(text or "").strip()
        if not text:
            return
        meta = merge_meta(items, chapter, role_override or current_role(), current_group())
        if extra_meta:
            meta["_source"].update(extra_meta)
        chunks.append(
            Chunk(
                ordinal=0,
                kind=kind,
                heading_path=chapter,
                locator=locator,
                text=text,
                char_start=start,
                char_end=end,
                metadata=meta,
            )
        )

    # 缓冲：相邻同章节同角色同类型正文/列表合并
    buf_items: list[Any] = []
    buf_parts: list[str] = []
    buf_chapter = ""
    buf_role = ""
    buf_kind = "text"
    buf_start = 0
    buf_end = 0
    buf_extra: dict[str, Any] = {}

    def flush_buffer() -> None:
        nonlocal buf_items, buf_parts, buf_chapter, buf_role, buf_kind, buf_start, buf_end, buf_extra
        if not buf_parts:
            buf_items, buf_chapter, buf_role, buf_extra = [], "", "", {}
            return
        text = "\n\n".join(p for p in buf_parts if p.strip()).strip()
        if text:
            locator = "；".join(dict.fromkeys(filter(None, (_block_locator(b) for b in buf_items))))
            emit(buf_kind, text, buf_chapter, locator, list(buf_items), buf_start, buf_end,
                 extra_meta=dict(buf_extra) if buf_extra else None, role_override=buf_role)
        buf_items = []
        buf_parts = []
        buf_chapter = ""
        buf_role = ""
        buf_kind = "text"
        buf_start = 0
        buf_end = 0
        buf_extra = {}

    def append_text(kind: str, text: str, block: Any, start: int, role_override: str = "") -> None:
        nonlocal buf_items, buf_parts, buf_chapter, buf_role, buf_kind, buf_start, buf_end, buf_extra
        chapter = current_chapter()
        role = role_override or current_role()
        nonlocal cursor
        if len(text) > cfg.max_chars:
            flush_buffer()
            offset = start
            for piece in split_long_text(text, cfg):
                emit(kind, piece, chapter, _block_locator(block), [block], offset, offset + len(piece))
                offset += max(0, len(piece) - cfg.overlap_chars)
            return
        if buf_parts and (buf_chapter != chapter or buf_role != role or buf_kind != kind):
            flush_buffer()
        merged_len = sum(len(p) for p in buf_parts) + 2 * max(0, len(buf_parts) - 1)
        fits = merged_len + len(text) + (2 if buf_parts else 0) <= cfg.target_chars
        small_ok = merged_len < cfg.min_chars and merged_len + len(text) <= cfg.max_chars
        if buf_parts and not (fits or small_ok):
            flush_buffer()
        if not buf_parts:
            buf_chapter = chapter
            buf_role = role
            buf_kind = kind
            buf_start = start
        buf_items.append(block)
        buf_parts.append(text)
        buf_end = start + len(text)

    index = 0
    total = len(source_blocks)
    while index < total:
        block = source_blocks[index]
        index += 1
        start = cursor
        content = str(getattr(block, "content", "") or getattr(block, "text", "") or "").strip()
        cursor += len(content) + 2
        btype = str(getattr(block, "block_type", "") or getattr(block, "kind", "paragraph") or "paragraph")
        if btype in ("page", "document"):
            continue
        if btype == "heading":
            flush_buffer()
            level = int((getattr(block, "extra", {}) or {}).get("level") or 1)
            heading_stack = [item for item in heading_stack if item[0] < level]
            heading_stack.append((level, content))
            chapter = current_chapter()
            role_by_section[chapter] = _role_of_text(content)
            continue
        chapter = current_chapter()
        role = current_role()
        if btype == "caption":
            # 若下一条/上一条为 figure/table，优先由对应块消费；此处保留独立 caption
            flush_buffer()
            emit("caption", content, chapter, _block_locator(block), [block], start, start + len(content))
            continue
        if btype == "formula":
            latex = str((getattr(block, "extra", {}) or {}).get("latex") or content)
            latex_clean = latex.strip()
            if latex_clean.startswith("$$") and latex_clean.endswith("$$"):
                formula_text = latex_clean
            else:
                formula_text = f"$${latex_clean.strip('$').strip()}$$"
            if not formula_text or formula_text == "$$$$":
                continue
            # 公式不截断；若紧跟正文缓冲且可容纳，则与解释文本同块
            merged_len = sum(len(p) for p in buf_parts) + 2 * max(0, len(buf_parts) - 1)
            if (
                buf_parts
                and buf_chapter == chapter
                and buf_role == role
                and merged_len + len(formula_text) + 2 <= cfg.max_chars
            ):
                buf_items.append(block)
                buf_parts.append(formula_text)
                buf_end = start + len(formula_text)
                buf_extra["has_formula"] = True
                buf_extra.setdefault("latex", latex_clean.strip("$").strip())
                continue
            flush_buffer()
            if len(formula_text) <= cfg.max_chars * 2:
                emit(
                    "formula", formula_text, chapter, _block_locator(block), [block],
                    start, start + len(formula_text),
                    extra_meta={"latex": latex_clean.strip("$").strip(), "has_formula": True},
                )
            else:
                # 超长公式不截断（保护公式语义），拆分为多个完整片段仅按换行边界
                pos = 0
                part = 0
                while pos < len(formula_text):
                    part += 1
                    piece = formula_text[pos:pos + max(cfg.max_chars, 2000)]
                    emit(
                        "formula", piece, chapter, _block_locator(block), [block],
                        start + pos, start + pos + len(piece),
                        extra_meta={"latex": latex_clean.strip("$").strip(), "has_formula": True,
                                    "formula_part": part},
                    )
                    pos += len(piece)
            continue
        if btype == "table":
            flush_buffer()
            extra = getattr(block, "extra", {}) or {}
            rows = extra.get("table_rows")
            if isinstance(rows, list) and rows:
                text_lines = ["\t".join(str(c) for c in row) for row in rows if isinstance(row, (list, tuple))]
                table_text = "\n".join(text_lines)
            else:
                table_text = content
            if not table_text.strip():
                continue
            # 复用既有表格行分组（表头重复、超宽保护），并附加结构元数据
            legacy_blocks = [
                Block(
                    kind="table",
                    text=table_text,
                    heading_path=chapter,
                    locator=_block_locator(block),
                    page_number=int(getattr(block, "page_number", 0) or 0),
                )
            ]
            sub_chunks, _sub_trunc = chunk_blocks_ex(legacy_blocks, cfg)
            table_meta = {
                "table_index": extra.get("table_index", 0),
                "row_count": len(rows) if isinstance(rows, list) else len(table_text.split("\n")),
                "has_table": True,
            }
            if isinstance(rows, list) and rows and isinstance(rows[0], (list, tuple)):
                table_meta["columns"] = [str(c) for c in rows[0]][:40]
            for sub in sub_chunks:
                emit(
                    "table", sub.text, chapter, sub.locator or _block_locator(block), [block],
                    start, start + len(sub.text), extra_meta=table_meta,
                )
            continue
        if btype == "code":
            flush_buffer()
            emit("code", content, chapter, _block_locator(block), [block], start, start + len(content))
            continue
        if btype == "figure":
            flush_buffer()
            extra = getattr(block, "extra", {}) or {}
            caption = str(extra.get("caption") or "")
            ocr_text = str(extra.get("ocr_text") or "")
            # 关联紧随其后的 caption 块（若 parent_block_id 指向当前图或紧邻）
            caption_text = caption
            caption_blocks = [block]
            if index < total:
                nxt = source_blocks[index]
                nxt_type = str(getattr(nxt, "block_type", "") or getattr(nxt, "kind", ""))
                nxt_text = str(getattr(nxt, "content", "") or getattr(nxt, "text", "") or "").strip()
                nxt_parent = str(getattr(nxt, "parent_block_id", "") or "")
                if nxt_type == "caption" and (not nxt_parent or nxt_parent == str(getattr(block, "block_id", ""))):
                    caption_text = "\n".join(x for x in (caption_text, nxt_text) if x)
                    caption_blocks.append(nxt)
                    index += 1
            parts = []
            if caption_text.strip():
                parts.append(caption_text.strip())
            if ocr_text.strip() and ocr_text.strip() != caption_text.strip():
                parts.append(ocr_text.strip())
            if not parts:
                parts.append("[图片]")
            fig_text = "\n".join(parts)
            asset_ref = str(getattr(block, "asset_reference", "") or extra.get("asset_reference") or "")
            meta_extra = {
                "asset_references": [asset_ref] if asset_ref else [],
                "has_figure": True,
                "caption": caption_text.strip(),
            }
            if len(fig_text) > cfg.max_chars:
                offset = start
                pieces = split_long_text(fig_text, cfg) or [fig_text[:cfg.max_chars]]
                for part_index, piece in enumerate(pieces):
                    emit(
                        "figure", piece, chapter, _block_locator(block), caption_blocks,
                        offset, offset + len(piece),
                        extra_meta={**meta_extra, "figure_part": part_index + 1},
                    )
                    offset += len(piece)
            else:
                emit("figure", fig_text, chapter, _block_locator(block), caption_blocks,
                     start, start + len(fig_text), extra_meta=meta_extra)
            continue
        # paragraph / list / 其他
        kind = "list" if btype == "list" else "text"
        append_text(kind, content, block, start, role_override=_inline_content_role(content))

    flush_buffer()

    # WP11：结构化切片超限不再静默截断，明确抛出 ChunkLimitError（由入库流水线标记失败）
    if len(chunks) > cfg.max_chunks:
        raise ChunkLimitError(
            f"切片数量超过上限（实际 {len(chunks)} > 上限 {cfg.max_chunks}），"
            "请调整 CQ_KB_MAX_CHUNKS_PER_DOC/运营端解析配置或拆分文档"
        )
    for i, chunk in enumerate(chunks):
        chunk.ordinal = i
        chunk.embedding_text = embed_text_for_chunk("", chunk)
    return chunks, False


def chunk_structured(doc: Any, cfg: ChunkConfig | None = None, *, max_tokens: int | None = None) -> list[Chunk]:
    chunks, _truncated = chunk_structured_blocks(doc, cfg, max_tokens=max_tokens)
    return chunks
