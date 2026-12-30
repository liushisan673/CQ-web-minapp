"""O5 结构化解析引擎编排（WP01/WP02/WP03）。

按文档类型与 PDF 页面文字层情况选择解析路径：
- 原生 PDF 文字层完整 → pypdf（保留原有实现，快速、无模型依赖）
- 扫描/图片页 → OCR（本地 RapidOCR 或独立 OCR 服务）
- 复杂教材/混合版面 → MinerU（已配置独立解析服务/命令时优先；未配置时回退 pypdf+OCR）
- DOCX → python-docx + 内嵌图片提取/OCR/资产保存
- XLSX / 文本类 → 现有解析器转统一结构化输出

输出统一为 ``StructuredDocument``；原始文件不被修改，解析结果由上层作为派生
产物写入 KnowledgeStorage。
"""

from __future__ import annotations

import io
import logging
import os
import re
from pathlib import Path
from typing import Any, Callable

from cangqing_product.runtime.kernel.knowledge.parsing.base import Block
from cangqing_product.runtime.kernel.knowledge.parsing.structured import (
    StructuredBlock,
    StructuredDocument,
    structured_from_legacy_blocks,
)

logger = logging.getLogger("cangqing_product.knowledge.parsing.engine")

ProgressCallback = Callable[[str, int, int], None]
AssetSaver = Callable[[bytes, str, str], dict[str, Any]]

_CAPTION_RE = re.compile(r"^(?:图|表|Figure|Fig\.?|Table)\s*[\d一二三四五六七八九十]+(?:[-.]\d+)?(?:[：:.\s、]|$)", re.IGNORECASE)
_HEADING_LINE_RE = re.compile(r"^(第[一二三四五六七八九十百]+[章节部分]|[一二三四五六七八九十]+、|\d+(?:\.\d+){0,3}\s*[^\d\s])")


class StructuredParseError(ValueError):
    """带稳定错误码的结构化解析错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _env_int(name: str, default: int, minimum: int = 1, maximum: int = 100000) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, min(int(raw), maximum))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "off", "no")


def pdf_engine_mode() -> str:
    mode = os.environ.get("CQ_KB_PDF_ENGINE", "auto").strip().lower()
    return mode if mode in ("auto", "pypdf", "mineru", "ocr") else "auto"


def pdf_native_min_chars() -> int:
    try:
        from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

        cfg = parsing_settings.get_parsing_settings()
        return int(cfg.get("ocr_page_min_chars") or 30)
    except Exception:  # noqa: BLE001
        return _env_int("CQ_KB_PDF_NATIVE_MIN_CHARS", 30, 0, 10000)


def ocr_images_enabled() -> bool:
    from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

    cfg = parsing_settings.get_parsing_settings()
    # 环境变量 CQ_KB_OCR_IMAGES 优先（settings 已合并），无环境变量时读取运营端配置
    return bool(cfg.get("ocr_images_enabled", False))


def _progress(cb: ProgressCallback | None, stage: str, processed: int, total: int) -> None:
    if cb is None:
        return
    try:
        cb(stage, int(processed), int(total))
    except Exception:  # noqa: BLE001
        logger.debug("parse progress callback 失败", exc_info=True)


def _save_asset(
    saver: AssetSaver | None, assets: dict[str, dict[str, Any]],
    data: bytes, file_name: str, mime: str,
) -> str:
    if not data:
        return ""
    if saver is None:
        return ""
    try:
        record = saver(data, file_name, mime)
    except Exception:  # noqa: BLE001
        logger.warning("解析资产保存失败 file=%s", file_name, exc_info=True)
        return ""
    if not isinstance(record, dict):
        return ""
    asset_id = str(record.get("asset_id") or "").strip()
    if not asset_id:
        import hashlib

        asset_id = hashlib.sha256(data).hexdigest()[:16]
        record["asset_id"] = asset_id
    assets[asset_id] = record
    return f"asset://{asset_id}"


# ================================================================ DOCX（含图片）
def _extract_docx_images(
    document: Any, paragraph: Any,
) -> list[tuple[bytes, str, str]]:
    images: list[tuple[bytes, str, str]] = []
    part = document.part
    seen: set[str] = set()
    element = getattr(paragraph, "_p", None)
    if element is None:
        return images
    for node in element.iter():
        tag = node.tag.rsplit("}", 1)[-1] if isinstance(node.tag, str) else ""
        if tag not in ("blip", "imagedata"):
            continue
        rid = ""
        for key, value in node.attrib.items():
            if key.rsplit("}", 1)[-1] in ("embed", "id"):
                rid = str(value)
                break
        if not rid or rid in seen:
            continue
        seen.add(rid)
        try:
            related = part.related_parts.get(rid)
        except Exception:  # noqa: BLE001
            related = None
        blob = getattr(related, "blob", None)
        if not blob:
            continue
        content_type = str(getattr(related, "content_type", "") or "")
        ext = {
            "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
            "image/bmp": ".bmp", "image/webp": ".webp", "image/tiff": ".tiff",
        }.get(content_type, ".png")
        partname = str(getattr(related, "partname", "") or f"image{len(images) + 1}{ext}")
        file_name = Path(partname).name or f"image{len(images) + 1}{ext}"
        if "." not in file_name:
            file_name += ext
        images.append((bytes(blob), file_name, content_type or "image/png"))
    return images


def parse_docx_structured(
    raw: bytes,
    *,
    asset_saver: AssetSaver | None = None,
    progress_cb: ProgressCallback | None = None,
) -> StructuredDocument:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(io.BytesIO(raw))
    blocks: list[StructuredBlock] = []
    assets: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    heading_stack: list[tuple[int, str]] = []
    counter = 0
    table_index = 0
    paragraph_index = 0
    total_images = 0
    ocr_warned = False
    ocr_filtered_skipped = 0
    ocr_filter_reasons: dict[str, int] = {}
    ocr_filtered_passed = 0

    def path() -> str:
        return " > ".join(title for _, title in heading_stack if title)

    def next_id(prefix: str = "b") -> str:
        nonlocal counter
        counter += 1
        return f"{prefix}{counter}"

    from cangqing_product.runtime.kernel.knowledge.parsing import office_parsers as op
    from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings
    from collections import Counter

    parsing_cfg = parsing_settings.get_parsing_settings()
    docx_heading_heuristic_enabled = bool(parsing_cfg.get("docx_heading_heuristic", True))
    ocr_filter_enabled = bool(parsing_cfg.get("ocr_suspected_filter", True))

    # 统计全文字段出现频次（识别重复页眉/页脚，避免被误判成章节标题）
    paragraph_counts: Counter[str] = Counter()
    font_counter: Counter[float] = Counter()
    for para in document.paragraphs:
        text_i = " ".join((para.text or "").split())
        if text_i:
            normalized_i = op.normalize_docx_heading(text_i)
            if len(normalized_i) <= 40:
                paragraph_counts[normalized_i] += 1
            if len(font_counter) < 400:
                for run in list(para.runs or [])[:4]:
                    size = getattr(getattr(run, "font", None), "size", None)
                    if size is not None and getattr(size, "pt", None):
                        font_counter[round(float(size.pt) * 2) / 2] += 1
    body_font_size = float(font_counter.most_common(1)[0][0]) if font_counter else 10.5
    seen_repeated_headings: set[str] = set()

    body_children = list(document.element.body.iterchildren())
    for child in body_children:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            paragraph_index += 1
            text = (paragraph.text or "").strip()
            level = op._docx_heading_level(paragraph)
            heading_text = text
            if not level and text and docx_heading_heuristic_enabled:
                level = op.docx_heading_level_heuristic(
                    paragraph, text, body_font_size=body_font_size,
                )
                if level:
                    heading_text = op.normalize_docx_heading(text)
                    # 重复出现的页眉标题只保留首次作为 heading，后续出现不再覆盖章节栈
                    count = paragraph_counts.get(heading_text, 0)
                    if count >= 3:
                        if heading_text in seen_repeated_headings:
                            level = 0
                        else:
                            seen_repeated_headings.add(heading_text)
            elif level and text:
                heading_text = op.normalize_docx_heading(text)
            if level and heading_text:
                heading_stack = [item for item in heading_stack if item[0] < level]
                heading_stack.append((level, heading_text))
                blocks.append(
                    StructuredBlock(
                        block_id=next_id("h"),
                        block_type="heading",
                        content=heading_text,
                        chapter_path=path(),
                        reading_order=paragraph_index,
                        parser_name="python-docx",
                        parser_version="docx",
                        extra={"level": level, "locator": f"段落 {paragraph_index}",
                               "heading_heuristic": bool(not op._docx_heading_level(paragraph))},
                    )
                )
            elif text:
                kind = "list" if op._is_list_paragraph(paragraph) else "paragraph"
                blocks.append(
                    StructuredBlock(
                        block_id=next_id("p"),
                        block_type=kind,
                        content=text,
                        chapter_path=path(),
                        reading_order=paragraph_index,
                        parser_name="python-docx",
                        parser_version="docx",
                        extra={"locator": f"段落 {paragraph_index}"},
                    )
                )
            # 图片：提取 + 资产保存 + OCR（WP11：先做疑似文字图片筛选，减少无效 OCR）
            images = _extract_docx_images(document, paragraph)
            for blob, file_name, mime in images:
                total_images += 1
                asset_ref = _save_asset(asset_saver, assets, blob, file_name, mime)
                ocr_text = ""
                if bool(parsing_cfg.get("ocr_images_enabled", False)):
                    try:
                        from cangqing_product.runtime.kernel.knowledge.parsing import ocr as ocr_mod

                        should_ocr = True
                        if ocr_filter_enabled:
                            verdict = ocr_mod.classify_image_for_ocr(blob, mime=mime, settings=parsing_cfg)
                            if not verdict.get("suspected"):
                                should_ocr = False
                                ocr_filtered_skipped += 1
                                reason = str(verdict.get("reason") or "unsuspected")
                                ocr_filter_reasons[reason] = ocr_filter_reasons.get(reason, 0) + 1
                            else:
                                ocr_filtered_passed += 1
                        if should_ocr and ocr_mod.ocr_available():
                            result = ocr_mod.recognize_image(blob, mime=mime)
                            ocr_text = result.text.strip()
                        elif should_ocr and not ocr_warned:
                            warnings.append("ocr_unavailable_for_docx_images")
                            ocr_warned = True
                    except Exception as exc:  # noqa: BLE001
                        if not ocr_warned:
                            warnings.append(f"docx_image_ocr_failed:{type(exc).__name__}")
                            ocr_warned = True
                content = ocr_text or "[图片]"
                blocks.append(
                    StructuredBlock(
                        block_id=next_id("f"),
                        block_type="figure",
                        content=content,
                        chapter_path=path(),
                        reading_order=paragraph_index,
                        asset_reference=asset_ref,
                        parser_name="python-docx",
                        parser_version="docx",
                        extra={
                            "ocr_text": ocr_text,
                            "image_name": file_name,
                            "mime_type": mime,
                            "locator": f"段落 {paragraph_index} 图片 {file_name}",
                        },
                    )
                )
            if images:
                _progress(progress_cb, "parsing_docx", paragraph_index, max(1, len(body_children)))
        elif tag == "tbl":
            table = Table(child, document)
            table_index += 1
            rows: list[list[str]] = []
            for row in table.rows:
                cells = [" ".join((cell.text or "").split()).strip() for cell in row.cells]
                if any(cells):
                    rows.append(cells)
            if rows:
                lines = ["\t".join(row) for row in rows]
                blocks.append(
                    StructuredBlock(
                        block_id=next_id("t"),
                        block_type="table",
                        content="\n".join(lines),
                        chapter_path=path(),
                        reading_order=paragraph_index + table_index,
                        parser_name="python-docx",
                        parser_version="docx",
                        extra={
                            "table_index": table_index,
                            "table_rows": rows,
                            "header": rows[0] if rows else [],
                            "locator": f"表格 {table_index}",
                        },
                    )
                )
        _progress(progress_cb, "parsing_docx", min(paragraph_index + table_index, len(body_children)), max(1, len(body_children)))

    # 图注/表注关联：紧邻 figure/table 的短段落标记为 caption
    for index, block in enumerate(blocks):
        text = block.content.strip()
        if block.block_type in ("paragraph", "list") and len(text) <= 120 and _CAPTION_RE.match(text):
            prev = blocks[index - 1] if index > 0 else None
            if prev is not None and prev.block_type in ("figure", "table"):
                block.block_type = "caption"
                block.parent_block_id = prev.block_id
                block.extra["parent_block_id"] = prev.block_id
                block.extra["caption_for"] = prev.block_type

    title = heading_stack[0][1] if heading_stack else Path("").name
    _progress(progress_cb, "structuring", len(body_children), max(1, len(body_children)))
    return StructuredDocument(
        title=title,
        parser_name="python-docx",
        parser_version="docx",
        page_count=0,
        blocks=blocks,
        warnings=warnings,
        metadata={
            "image_count": total_images,
            "ocr_images_filter_enabled": ocr_filter_enabled,
            "ocr_images_passed": ocr_filtered_passed,
            "ocr_images_skipped": ocr_filtered_skipped,
            "ocr_images_skip_reasons": ocr_filter_reasons,
            "docx_heading_heuristic": docx_heading_heuristic_enabled,
        },
        assets=assets,
    )


# ================================================================ PDF
def _split_ocr_text_to_blocks(
    page_no: int, lines: list[Any], chapter_path: str,
    parser_name: str, parser_version: str, start_order: int,
) -> list[StructuredBlock]:
    """把 OCR 行按纵向间距聚为段落；明显标题行单独成 heading。"""
    out: list[StructuredBlock] = []
    if not lines:
        return out
    from cangqing_product.runtime.kernel.knowledge.parsing.markdown_parser import detect_heading_line

    groups: list[list[Any]] = []
    current: list[Any] = []
    last_bottom: float | None = None
    for line in lines:
        bbox = line.bbox if len(line.bbox) == 4 else []
        height = (bbox[3] - bbox[1]) if len(bbox) == 4 else 16.0
        if current and last_bottom is not None and bbox and bbox[1] - last_bottom > max(12.0, height * 1.1):
            groups.append(current)
            current = []
        current.append(line)
        if bbox:
            last_bottom = bbox[3]
    if current:
        groups.append(current)
    order = start_order
    for group in groups:
        content = "\n".join(line.text for line in group if line.text).strip()
        if not content:
            continue
        order += 1
        confs = [line.confidence for line in group if line.confidence]
        boxes = [line.bbox for line in group if len(line.bbox) == 4]
        bbox = None
        if boxes:
            bbox = [
                min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes),
            ]
        detected = detect_heading_line(content) if len(group) == 1 and len(content) <= 60 else None
        if detected:
            level, title = detected
            out.append(
                StructuredBlock(
                    block_id=f"ocr-p{page_no}-{order}",
                    block_type="heading",
                    content=title,
                    page_number=page_no,
                    chapter_path=chapter_path,
                    bbox=bbox,
                    reading_order=order,
                    confidence=sum(confs) / len(confs) if confs else None,
                    parser_name=parser_name,
                    parser_version=parser_version,
                    extra={"level": level, "locator": f"p.{page_no}", "ocr": True},
                )
            )
        else:
            out.append(
                StructuredBlock(
                    block_id=f"ocr-p{page_no}-{order}",
                    block_type="paragraph",
                    content=content,
                    page_number=page_no,
                    chapter_path=chapter_path,
                    bbox=bbox,
                    reading_order=order,
                    confidence=sum(confs) / len(confs) if confs else None,
                    parser_name=parser_name,
                    parser_version=parser_version,
                    extra={"locator": f"p.{page_no}", "ocr": True},
                )
            )
    return out


def _parse_pdf_native_blocks(raw: bytes) -> tuple[list[StructuredBlock], int, list[str], list[int]]:
    """用 pypdf 做页面检测并生成原生文本块；返回 (blocks, total_pages, page_texts, scanned_pages)。"""
    from pypdf import PdfReader
    from cangqing_product.runtime.kernel.knowledge.parsing import pdf_parser

    if not raw:
        raise StructuredParseError("KNOWLEDGE_PARSE_FAILED", "PDF 文件为空")
    try:
        reader = PdfReader(io.BytesIO(raw))
    except Exception as exc:  # noqa: BLE001
        raise StructuredParseError("KNOWLEDGE_PARSE_FAILED", f"PDF 解析失败：{exc}") from exc
    if getattr(reader, "is_encrypted", False):
        raise StructuredParseError("KNOWLEDGE_PARSE_FAILED", "PDF 已加密，无法解析")
    total_pages = len(reader.pages)
    page_limit = pdf_parser.max_pdf_pages()
    min_chars = pdf_native_min_chars()
    page_texts: list[str] = []
    scanned_pages: list[int] = []
    pages = list(reader.pages[:page_limit])
    for index, page in enumerate(pages):
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001
            text = ""
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        page_texts.append(normalized)
        body_len = len("".join(normalized.split()))
        if body_len < min_chars:
            scanned_pages.append(index)
    # 原生解析（复用既有 pypdf 结构启发式）
    parsed = pdf_parser.parse_pdf(raw)
    page_map: dict[int, list[StructuredBlock]] = {}
    for index, block in enumerate(parsed.blocks):
        locator = str(block.locator or "")
        match = re.search(r"p\.(\d+)", locator)
        page_no = int(match.group(1)) if match else 1
        page_map.setdefault(page_no, []).append(
            StructuredBlock(
                block_id=f"pdf-p{page_no}-{index}",
                block_type="heading" if block.kind == "heading" else "paragraph",
                content=str(block.text or ""),
                page_number=page_no,
                chapter_path=str(block.heading_path or ""),
                reading_order=index,
                parser_name="pypdf",
                parser_version="pypdf",
                extra={
                    "level": int(block.level or 1) if block.kind == "heading" else 0,
                    "locator": locator or f"p.{page_no}",
                },
            )
        )
    return_blocks: list[StructuredBlock] = []
    for page_no, page_blocks in sorted(page_map.items()):
        # 被选为 OCR 路径的页面丢弃原生稀疏文本（OCR 失败时由调用方回退保留）
        if (page_no - 1) in scanned_pages:
            continue
        return_blocks.extend(page_blocks)
    return return_blocks, total_pages, page_texts, scanned_pages


def _parse_pdf_structured(
    raw: bytes,
    filename: str,
    *,
    progress_cb: ProgressCallback | None = None,
) -> StructuredDocument:
    from cangqing_product.runtime.kernel.knowledge.parsing import mineru_adapter
    from cangqing_product.runtime.kernel.knowledge.parsing import ocr as ocr_mod

    from cangqing_product.runtime.kernel.knowledge.parsing import pdf_parser
    mode = pdf_engine_mode()
    _progress(progress_cb, "page_detect", 0, 0)
    native_blocks, total_pages, page_texts, scanned_pages = _parse_pdf_native_blocks(raw)
    page_limit = pdf_parser.max_pdf_pages()
    warnings: list[str] = []
    if total_pages > page_limit:
        warnings.append("pdf_pages_truncated")

    # MinerU：显式指定，或 auto 且已配置且存在扫描/图片页
    use_mineru = mode == "mineru" or (mode == "auto" and mineru_adapter.mineru_configured() and bool(scanned_pages))
    if use_mineru:
        try:
            doc = mineru_adapter.parse_with_mineru(filename, raw, progress_cb=progress_cb)
            if not doc.page_count:
                doc.page_count = total_pages
            doc.warnings = list(dict.fromkeys([*doc.warnings, *warnings]))
            doc.metadata.setdefault("pdf_engine", "mineru")
            doc.metadata.setdefault("page_count_total", total_pages)
            doc.metadata.setdefault("scanned_page_count", len(scanned_pages))
            _progress(progress_cb, "structuring", total_pages, total_pages)
            return doc
        except Exception as exc:  # noqa: BLE001
            if mode == "mineru":
                raise StructuredParseError(
                    "KNOWLEDGE_MINERU_UNAVAILABLE",
                    f"MinerU 解析失败：{type(exc).__name__}: {exc}",
                ) from exc
            warnings.append(f"mineru_fallback:{type(exc).__name__}")

    # pypdf 模式：仅原生文本，不做 OCR
    if mode == "pypdf":
        if not native_blocks:
            raise StructuredParseError(
                "KNOWLEDGE_EMPTY_TEXT",
                "PDF 未抽取到有效文本（原生引擎未启用 OCR；如为扫描件请使用 auto/ocr 或配置 MinerU）",
            )
        doc = StructuredDocument(
            title="",
            parser_name="pypdf",
            parser_version="pypdf",
            page_count=total_pages,
            blocks=native_blocks,
            warnings=warnings,
            metadata={
                "pdf_engine": "pypdf",
                "page_count_total": total_pages,
                "scanned_page_count": len(scanned_pages),
            },
        )
        _finalize_pdf_reading_order(doc)
        _progress(progress_cb, "structuring", total_pages, total_pages)
        return doc

    # auto/ocr：原生文本 + 对扫描页/整本 OCR
    ocr_pages = list(range(len(page_texts))) if mode == "ocr" else list(scanned_pages)
    blocks: list[StructuredBlock] = list(native_blocks)
    ocr_succeeded_pages = 0
    ocr_failed_pages: list[int] = []
    ocr_total = len(ocr_pages)
    if mode == "ocr":
        blocks = []
    if ocr_pages:
        if not ocr_mod.ocr_available():
            if blocks:
                warnings.append("ocr_unavailable_for_pages")
            else:
                raise StructuredParseError(
                    "KNOWLEDGE_OCR_UNAVAILABLE",
                    "PDF 为扫描版/图片页，但 OCR 不可用（请安装 rapidocr-onnxruntime 或配置 OCR 服务）",
                )
        else:
            _progress(progress_cb, "ocr", 0, ocr_total)
            rendered = ocr_mod.render_pdf_pages(raw, ocr_pages)
            processed = 0
            for page_index in ocr_pages:
                page_no = page_index + 1
                processed += 1
                image_bytes = rendered.get(page_index)
                if not image_bytes:
                    ocr_failed_pages.append(page_no)
                    _progress(progress_cb, "ocr", processed, ocr_total)
                    continue
                try:
                    result = ocr_mod.recognize_image(image_bytes, mime="image/png")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("PDF 第 %s 页 OCR 失败: %s", page_no, exc)
                    ocr_failed_pages.append(page_no)
                    _progress(progress_cb, "ocr", processed, ocr_total)
                    continue
                if result.has_text:
                    ocr_succeeded_pages += 1
                    page_blocks = _split_ocr_text_to_blocks(
                        page_no, result.lines, "", "rapidocr", "onnxruntime", page_no * 10000,
                    )
                    blocks.extend(page_blocks)
                else:
                    ocr_failed_pages.append(page_no)
                _progress(progress_cb, "ocr", processed, ocr_total)
            if ocr_failed_pages:
                warnings.append(f"ocr_failed_pages:{len(ocr_failed_pages)}")
            # OCR 失败页若原生有少量文本，回退使用（避免丢内容）
            if ocr_failed_pages and mode != "ocr":
                failed_set = set(ocr_failed_pages)
                fallback_blocks: list[StructuredBlock] = []
                # 原生块此前已过滤 OCR 页；重新简单按页提取回退
                for page_no in sorted(failed_set):
                    if 1 <= page_no <= len(page_texts):
                        text = page_texts[page_no - 1].strip()
                        if text:
                            fallback_blocks.append(
                                StructuredBlock(
                                    block_id=f"pdf-fallback-p{page_no}",
                                    block_type="paragraph",
                                    content=text,
                                    page_number=page_no,
                                    chapter_path="",
                                    reading_order=page_no * 10000,
                                    parser_name="pypdf",
                                    parser_version="pypdf",
                                    extra={"locator": f"p.{page_no}", "fallback": True},
                                )
                            )
                blocks.extend(fallback_blocks)
    # 保留部分成功页的原生块（pypdf 解析已过滤 OCR 页；若某 OCR 页失败且无回退则失去，可接受并告警）
    if not any(b.block_type not in ("heading", "caption") and b.content.strip() for b in blocks):
        if ocr_pages and not ocr_succeeded_pages and not native_blocks:
            raise StructuredParseError(
                "KNOWLEDGE_EMPTY_TEXT",
                "PDF 页面未抽取到有效文本（OCR 未识别出文字或图片空白）",
            )
        if not blocks:
            raise StructuredParseError("KNOWLEDGE_EMPTY_TEXT", "未抽取到有效文本")
    doc = StructuredDocument(
        title="",
        parser_name="rapidocr" if ocr_pages and not native_blocks else ("pypdf+rapidocr" if ocr_pages else "pypdf"),
        parser_version="1",
        page_count=total_pages,
        blocks=blocks,
        warnings=warnings,
        metadata={
            "pdf_engine": mode,
            "page_count_total": total_pages,
            "scanned_page_count": len(scanned_pages),
            "ocr_pages": len(ocr_pages),
            "ocr_succeeded_pages": ocr_succeeded_pages,
        },
    )
    _finalize_pdf_reading_order(doc)
    _progress(progress_cb, "structuring", total_pages, total_pages)
    return doc


def _finalize_pdf_reading_order(doc: StructuredDocument) -> None:
    # 展开章节路径（简化：基于 heading 块按阅读顺序维护栈）
    heading_stack: list[tuple[int, str]] = []
    for index, block in enumerate(doc.blocks):
        block.reading_order = int(block.reading_order or index)
        if block.block_type == "heading":
            level = int(block.extra.get("level") or 1)
            heading_stack = [item for item in heading_stack if item[0] < level]
            heading_stack.append((level, block.content.strip()))
            block.chapter_path = " > ".join(item[1] for item in heading_stack if item[1])
        elif not block.chapter_path:
            block.chapter_path = " > ".join(item[1] for item in heading_stack if item[1])
    doc.blocks.sort(key=lambda b: (int(b.page_number or 0), int(b.reading_order or 0)))


# ================================================================ 入口
def parse_structured(
    filename: str,
    raw: bytes,
    *,
    asset_saver: AssetSaver | None = None,
    progress_cb: ProgressCallback | None = None,
) -> StructuredDocument:
    suffix = Path(filename or "").suffix.lower()
    _progress(progress_cb, "parsing", 0, 0)
    if suffix == ".pdf":
        return _parse_pdf_structured(raw, filename, progress_cb=progress_cb)
    if suffix == ".docx":
        return parse_docx_structured(raw, asset_saver=asset_saver, progress_cb=progress_cb)
    if suffix == ".xlsx":
        from cangqing_product.runtime.kernel.knowledge.parsing import office_parsers

        parsed = office_parsers.parse_xlsx(raw)
        doc = structured_from_legacy_blocks(
            parsed.blocks, parser_name="openpyxl", parser_version="openpyxl", title=parsed.title,
        )
        _progress(progress_cb, "structuring", 1, 1)
        return doc
    # 文本类 / Markdown / CSV / JSON / YAML / log：复用现有解析器
    from cangqing_product.runtime.kernel.knowledge.parsing import parse_file

    parsed = parse_file(filename, raw)
    doc = structured_from_legacy_blocks(
        parsed.blocks,
        parser_name=f"text:{suffix.lstrip('.') or 'txt'}",
        parser_version="1",
        title=parsed.title,
        page_count=0,
        warnings=["truncated"] if parsed.truncated else None,
    )
    _progress(progress_cb, "structuring", 1, 1)
    return doc


__all__ = [
    "AssetSaver",
    "ProgressCallback",
    "StructuredParseError",
    "ocr_images_enabled",
    "parse_docx_structured",
    "parse_structured",
    "pdf_engine_mode",
    "pdf_native_min_chars",
]
