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
from dataclasses import dataclass

from cangqing_product.runtime.kernel.knowledge.parsing.base import Block

_SENTENCE_BOUNDARY = re.compile(r"[。！？!?；;]\s*|\n+")


@dataclass(frozen=True)
class ChunkConfig:
    target_chars: int = 180
    max_chars: int = 220
    min_chars: int = 50
    overlap_chars: int = 40
    table_rows_per_chunk: int = 40
    max_chunks: int = 2000


@dataclass
class Chunk:
    ordinal: int
    kind: str
    heading_path: str
    locator: str
    text: str
    char_start: int = 0
    char_end: int = 0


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
    return ChunkConfig(
        target_chars=target,
        max_chars=maximum,
        min_chars=minimum,
        overlap_chars=overlap,
        table_rows_per_chunk=_env_int(
            "CQ_KB_TABLE_ROWS_PER_CHUNK", defaults.table_rows_per_chunk, 1
        ),
        max_chunks=_env_int("CQ_KB_MAX_CHUNKS_PER_DOC", defaults.max_chunks, 1),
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
