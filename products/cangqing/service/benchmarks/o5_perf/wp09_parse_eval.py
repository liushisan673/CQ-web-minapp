"""WP09：复杂教材解析能力验证（PDF 原生/扫描/混合 + DOCX + XLSX + 表格/公式/图片）。

全部使用真实教材与真实解析引擎（pypdf / RapidOCR / python-docx / openpyxl），不 mock。

用法：
  .venv/Scripts/python.exe -u benchmarks/o5_perf/wp09_parse_eval.py
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import zipfile
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from harness import (  # noqa: E402
    DATA_DIR, REAL_DOCX, REAL_PDF, SAMPLES_DIR, ProcessSampler, ensure_dirs,
    env_info, current_rss_mb, normalize_text, reset_workdir, setup_env, write_json,
)

DOCX_SOURCE_PDF = REAL_PDF
_CAPTION_RE = re.compile(
    r"^(?:图|表|Figure|Fig\.?|Table)\s*[\d一二三四五六七八九十]+(?:[-.—.]\d+)?(?:[：:.\s、]|$)",
    re.IGNORECASE,
)


def _chars(text: str) -> str:
    """仅保留中英文数字，用于 OCR/文本完整性对比。"""
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", str(text or ""))


def _raw_pdf_pages() -> list[str]:
    import pypdf
    import warnings

    warnings.filterwarnings("ignore")
    reader = pypdf.PdfReader(str(REAL_PDF))
    return [pg.extract_text() or "" for pg in reader.pages]


def _n_grams_containment(needle_source: str, haystack: str, *, n: int = 18, samples: int = 120) -> float:
    """从原文随机取 n-gram，检查是否全部出现在解析产物中（文本完整性代理指标）。"""
    src = _chars(needle_source)
    hay = _chars(haystack)
    if len(src) <= n:
        return 1.0 if src and src in hay else 0.0
    step = max(1, (len(src) - n) // samples)
    probes = [src[i:i + n] for i in range(0, len(src) - n, step)][:samples]
    hit = sum(1 for p in probes if p in hay)
    return round(hit / max(1, len(probes)), 4)


def eval_native_pdf() -> dict[str, Any]:
    from cangqing_product.runtime.kernel.knowledge.parsing.engine import parse_structured

    raw = REAL_PDF.read_bytes()
    sampler = ProcessSampler(interval=0.2)
    sampler.start()
    t0 = time.perf_counter()
    progress_events: list[tuple[str, int, int]] = []

    def progress(stage: str, processed: int, total: int) -> None:
        progress_events.append((stage, processed, total))

    doc = parse_structured(REAL_PDF.name, raw, progress_cb=progress)
    parse_s = time.perf_counter() - t0
    resources = sampler.stop()

    pages = _raw_pdf_pages()
    raw_text = "\n".join(pages)
    parsed_text = doc.full_text()

    kinds: dict[str, int] = {}
    for b in doc.blocks:
        kinds[b.block_type] = kinds.get(b.block_type, 0) + 1

    headings = [b for b in doc.blocks if b.block_type == "heading"]
    raw_chapters: list[str] = []
    for page in pages:
        for line in page.splitlines():
            norm = "".join(line.split())
            if re.match(r"^第[一二三四五六七八九十百]+章", norm) and len(norm) <= 22:
                if norm not in raw_chapters:
                    raw_chapters.append(norm)
    heading_texts = [normalize_text(b.content) for b in headings]
    detected_chapters = []
    for ch in raw_chapters:
        # 章节标题去掉章节号后的核心词（如 运动的世界）
        core = re.sub(r"^第[一二三四五六七八九十百]+章", "", ch)
        hit = any(ch in h or (core and core in h) for h in heading_texts)
        detected_chapters.append({"chapter": ch, "detected_as_heading": hit})

    suspicious_headings = []
    for b in headings:
        text = re.sub(r"\s+", " ", b.content or "").strip()
        if (
            len(text) > 28
            or text.endswith(("。", "？", "！", ";", "；"))
            or re.match(r"^[（(]?[A-D][.、]", text)
            or ("____" in text)
            or ("图 " in text and " " in text and len(text) > 12)
        ):
            suspicious_headings.append({"page": b.page_number, "text": text[:60]})
    suspicious_headings = suspicious_headings[:20]

    # 章节路径归属有效性：首段应为 第X章 或空
    valid_attr = 0
    empty_attr = 0
    invalid_examples: list[dict[str, Any]] = []
    non_heading_blocks = [b for b in doc.blocks if b.block_type != "heading"]
    for b in non_heading_blocks:
        first = (b.chapter_path or "").split(" > ")[0].strip()
        if not first:
            empty_attr += 1
        elif re.match(r"^第[一二三四五六七八九十百]+章", normalize_text(first)):
            valid_attr += 1
        else:
            if len(invalid_examples) < 12:
                invalid_examples.append({
                    "page": b.page_number, "block_id": b.block_id,
                    "chapter_path": (b.chapter_path or "")[:80],
                })

    # 页码归属：抽样 200 个正文块，检查块内容是否出现在其 page_number 对应原文页
    text_blocks = [b for b in non_heading_blocks if len(_chars(b.content)) >= 12]
    step = max(1, len(text_blocks) // 200)
    sampled = text_blocks[::step][:200]
    page_hit = 0
    page_misses = []
    for b in sampled:
        page_no = int(b.page_number or 0)
        if 1 <= page_no <= len(pages):
            needle = _chars(b.content)[:20]
            if needle and needle in _chars(pages[page_no - 1]):
                page_hit += 1
            elif len(page_misses) < 8:
                page_misses.append({"page": page_no, "text": b.content[:60]})
    page_attr_rate = round(page_hit / max(1, len(sampled)), 4)

    # 阅读顺序：抽样页首个块是否处于原文页前 40% 字符位置
    first_block_ok = 0
    first_block_total = 0
    sample_pages = sorted({int(b.page_number) for b in text_blocks if b.page_number})[:]
    sample_pages = sample_pages[::max(1, len(sample_pages) // 30)][:30]
    for pg in sample_pages:
        page_blocks = sorted(
            [b for b in doc.blocks if int(b.page_number or 0) == pg and _chars(b.content)],
            key=lambda b: int(b.reading_order or 0),
        )
        if not page_blocks:
            continue
        raw_norm = _chars(pages[pg - 1])
        needle = _chars(page_blocks[0].content)[:12]
        if not raw_norm or not needle:
            continue
        first_block_total += 1
        pos = raw_norm.find(needle)
        if pos >= 0 and pos <= max(30, int(len(raw_norm) * 0.4)):
            first_block_ok += 1

    # 公式保留检查（教材原生文本抽取形态）
    formula_checks = []
    for label, snippet, semantic_note in [
        ("密度公式", "ρ=Vm", "分式版面被抽取为 ρ = V m（分子 V/分母 m 顺序在纯文本中未保留为 m/V）"),
        ("重力公式", "G=mg", "保留"),
        ("压强公式", "p=SF", "分式版面被抽取为 p = S F（应为 F/S）"),
        ("阿基米德原理", "F浮=G排=ρ液V排g", "下标连写，基本保留"),
        ("功率公式", "P=tW", "分式版面被抽取为 P = t W（应为 W/t）"),
        ("杠杆平衡条件", "F1l1=F2l2", "保留"),
        ("欧姆定律公式", "I=UR", "分式版面被抽取为 I = U R（应为 U/R）"),
        ("电功率公式", "P=UI", "保留"),
    ]:
        formula_checks.append({
            "label": label,
            "snippet": snippet,
            "preserved": snippet in normalize_text(parsed_text),
            "note": semantic_note,
        })

    # PDF 表格/图片证据是否保留在正文
    table_quotes = [
        ("表2-1 正常说话分贝", "正常说话 40"),
        ("表5-2 纯水密度", "纯水（液体） 1.0×10 3"),
        ("表10-1 马功率", "马长时间拉车的功率约为 750 W"),
    ]
    table_text_preserved = [
        {"label": label, "preserved": normalize_text(q) in normalize_text(parsed_text)}
        for label, q in table_quotes
    ]

    completeness = _n_grams_containment(raw_text, parsed_text)

    return {
        "parser": {"name": doc.parser_name, "version": doc.parser_version},
        "page_count": doc.page_count,
        "parse_seconds": round(parse_s, 2),
        "ms_per_page": round(parse_s * 1000 / max(1, doc.page_count), 1),
        "resources": resources,
        "blocks_total": len(doc.blocks),
        "blocks_by_type": kinds,
        "warnings": doc.warnings[:20],
        "metadata": doc.metadata,
        "text": {
            "raw_extracted_chars": len(raw_text),
            "parsed_chars": len(parsed_text),
            "parsed_to_raw_ratio": round(len(parsed_text) / max(1, len(raw_text)), 4),
            "ngram_containment": completeness,
        },
        "headings": {
            "heading_blocks": len(headings),
            "raw_chapter_titles": len(raw_chapters),
            "chapters_detected": detected_chapters,
            "suspicious_heading_count": len(suspicious_headings),
            "suspicious_heading_samples": suspicious_headings[:10],
        },
        "chapter_attribution": {
            "non_heading_blocks": len(non_heading_blocks),
            "valid_chapter_prefix": valid_attr,
            "empty_chapter_prefix": empty_attr,
            "invalid_chapter_prefix": len(non_heading_blocks) - valid_attr - empty_attr,
            "valid_rate": round(valid_attr / max(1, len(non_heading_blocks)), 4),
            "invalid_samples": invalid_examples,
        },
        "page_attribution": {
            "sampled_blocks": len(sampled),
            "matched": page_hit,
            "rate": page_attr_rate,
            "miss_samples": page_misses,
        },
        "reading_order": {
            "sampled_pages": first_block_total,
            "first_block_near_page_start": first_block_ok,
            "rate": round(first_block_ok / max(1, first_block_total), 4),
        },
        "formula": {
            "formula_typed_blocks": kinds.get("formula", 0),
            "checks": formula_checks,
            "preserved_count": sum(1 for c in formula_checks if c["preserved"]),
            "note": "pypdf 仅做纯文本抽取，所有公式以 paragraph 文本块保存，未生成 formula/LaTeX 块；分式上下结构被拉平为同行顺序，存在语义顺序丢失风险。",
        },
        "table": {
            "table_typed_blocks": kinds.get("table", 0),
            "text_preserved": table_text_preserved,
            "note": "pypdf 路径不识别表格结构，表格文本以普通段落保留；表头/数据行未形成 table 块，列结构无法保证。",
        },
        "figure": {
            "figure_typed_blocks": kinds.get("figure", 0),
            "note": "PDF 路径未抽取内嵌图片资产与图注关联（图片资产/图注在 DOCX 路径验证）。",
        },
    }


def _compare_ocr_to_truth(parsed_text: str, truth_text: str) -> dict[str, Any]:
    a = _chars(truth_text)
    b = _chars(parsed_text)
    if not a and not b:
        return {"similarity": 1.0, "cer": 0.0, "truth_chars": 0, "ocr_chars": 0, "char_recall": 1.0}
    ratio = SequenceMatcher(None, a, b, autojunk=False).ratio()
    truth_set = set(a)
    recall = len(truth_set & set(b)) / max(1, len(truth_set))
    return {
        "similarity": round(ratio, 4),
        "cer_approx": round(1 - ratio, 4),
        "truth_chars": len(a),
        "ocr_chars": len(b),
        "char_recall": round(recall, 4),
    }


def eval_scanned_pdf() -> dict[str, Any]:
    from cangqing_product.runtime.kernel.knowledge.parsing.engine import parse_structured
    from cangqing_product.runtime.kernel.knowledge.parsing import ocr as ocr_mod

    scan_path = SAMPLES_DIR / "pdf_scan_p20_27.pdf"
    raw = scan_path.read_bytes()
    source_pages = list(range(20, 28))
    truth_pages = [p for i, p in enumerate(_raw_pdf_pages()) if i + 1 in source_pages]

    ocr_available = ocr_mod.ocr_available()
    sampler = ProcessSampler(interval=0.2)
    sampler.start()
    t0 = time.perf_counter()
    doc = parse_structured(scan_path.name, raw)
    parse_s = time.perf_counter() - t0
    resources = sampler.stop()

    pages_out = []
    per_page_sim = []
    per_page_cer = []
    per_page_recall = []
    for idx, truth in enumerate(truth_pages, start=1):
        blocks = [b for b in doc.blocks if int(b.page_number or 0) == idx]
        text = "\n".join(b.content for b in blocks)
        confs = [b.confidence for b in blocks if isinstance(b.confidence, (int, float))]
        cmp_result = _compare_ocr_to_truth(text, truth)
        per_page_sim.append(cmp_result["similarity"])
        per_page_cer.append(cmp_result["cer_approx"])
        per_page_recall.append(cmp_result["char_recall"])
        pages_out.append({
            "page": idx,
            "source_page": idx + 19,
            "blocks": len(blocks),
            "confidence_avg": round(sum(confs) / len(confs), 4) if confs else None,
            "ocr_chars": cmp_result["ocr_chars"],
            "truth_chars": cmp_result["truth_chars"],
            **cmp_result,
            "ocr_text_preview": re.sub(r"\s+", " ", text)[:120],
            "truth_text_preview": re.sub(r"\s+", " ", truth)[:120],
        })

    blocks = [b for b in doc.blocks if b.page_number]
    return {
        "ocr_available": ocr_available,
        "sample": scan_path.name,
        "source_pages_1based": source_pages,
        "parser": doc.parser_name,
        "page_count": doc.page_count,
        "blocks": len(doc.blocks),
        "block_types": _count_types(doc.blocks),
        "pages_with_text": sum(1 for p in pages_out if p["ocr_chars"] > 0),
        "parse_seconds": round(parse_s, 2),
        "seconds_per_page": round(parse_s / max(1, len(truth_pages)), 2),
        "resources": resources,
        "avg_similarity": round(sum(per_page_sim) / max(1, len(per_page_sim)), 4),
        "avg_cer_approx": round(sum(per_page_cer) / max(1, len(per_page_cer)), 4),
        "avg_char_recall": round(sum(per_page_recall) / max(1, len(per_page_recall)), 4),
        "confidence_avg": round(
            sum(b.confidence for b in blocks if isinstance(b.confidence, (int, float)))
            / max(1, sum(1 for b in blocks if isinstance(b.confidence, (int, float)))), 4,
        ) if blocks else 0.0,
        "page_numbers_ok": all(int(b.page_number or 0) in set(range(1, len(truth_pages) + 1)) for b in blocks),
        "pages": pages_out,
        "warnings": doc.warnings[:10],
        "note": "扫描 PDF 由真实教材页渲染为无文字层图片 PDF（144 DPI），以原生文字层为对照真值；CER 为 1 - SequenceMatcher 相似度（近似字符错误率）。",
    }


def eval_mixed_pdf() -> dict[str, Any]:
    from cangqing_product.runtime.kernel.knowledge.parsing.engine import parse_structured

    path = SAMPLES_DIR / "pdf_mixed_p20_29.pdf"
    raw = path.read_bytes()
    truth_pages = [p for i, p in enumerate(_raw_pdf_pages()) if 20 <= i + 1 <= 29]
    t0 = time.perf_counter()
    doc = parse_structured(path.name, raw)
    parse_s = time.perf_counter() - t0
    pages = []
    for idx, truth in enumerate(truth_pages, start=1):
        blocks = [b for b in doc.blocks if int(b.page_number or 0) == idx]
        text = "\n".join(b.content for b in blocks)
        cmp_result = _compare_ocr_to_truth(text, truth)
        confs = [b.confidence for b in blocks if isinstance(b.confidence, (int, float))]
        pages.append({
            "page": idx,
            "source_page": idx + 19,
            "expected_path": "ocr" if idx % 2 == 0 else "pypdf",
            "blocks": len(blocks),
            "parser_names": sorted({b.parser_name for b in blocks}),
            "confidence_avg": round(sum(confs) / len(confs), 4) if confs else None,
            **cmp_result,
        })
    return {
        "sample": path.name,
        "parser": doc.parser_name,
        "page_count": doc.page_count,
        "parse_seconds": round(parse_s, 2),
        "blocks": len(doc.blocks),
        "block_types": _count_types(doc.blocks),
        "pages_with_text": sum(1 for p in pages if p["ocr_chars"] > 0),
        "pages": pages,
        "warnings": doc.warnings[:10],
        "note": "混合 PDF：奇数位置页为真实教材原生文字页，偶数位置页为同页渲染图片（无文字层）。",
    }


def _count_types(blocks) -> dict[str, int]:
    out: dict[str, int] = {}
    for b in blocks:
        out[b.block_type] = out.get(b.block_type, 0) + 1
    return out


def eval_docx() -> dict[str, Any]:
    from cangqing_product.knowledge_storage import get_knowledge_storage
    from cangqing_product.runtime.kernel.knowledge.chunker import chunk_structured_blocks
    from cangqing_product.runtime.kernel.knowledge.parsing.engine import parse_docx_structured
    from cangqing_product.runtime.kernel.knowledge.parsing import ocr as ocr_mod

    workdir = reset_workdir("wp09_docx_assets")
    os.environ["CQ_KB_OCR_IMAGES"] = "0"
    os.environ["CQ_KB_CHUNK_TARGET_CHARS"] = "260"
    os.environ["CQ_KB_CHUNK_MAX_CHARS"] = "330"
    os.environ["CQ_KB_MAX_CHUNKS_PER_DOC"] = "20000"
    setup_env(workdir)
    storage = get_knowledge_storage()

    def saver(data: bytes, file_name: str, mime: str) -> dict[str, Any]:
        nonlocal asset_save_s
        t_save = time.perf_counter()
        sha = hashlib.sha256(data).hexdigest()
        asset_id = sha[:16]
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(file_name or "image"))[-80:] or "image"
        if "." not in safe:
            safe += ".png"
        key = f"wp09/assets/{asset_id}-{safe}"
        ref = storage.put_object(
            io.BytesIO(data),
            metadata={"kind": "asset", "file_name": file_name, "mime_type": mime},
            object_key=key,
        )
        asset_save_s += time.perf_counter() - t_save
        return {
            "asset_id": asset_id, "storage_backend": ref.storage_backend, "blob_key": ref.blob_key,
            "file_name": str(file_name or safe), "mime_type": str(mime or ""),
            "size": len(data), "sha256": sha,
        }

    asset_save_s = 0.0
    raw = REAL_DOCX.read_bytes()
    sampler = ProcessSampler(interval=0.2)
    sampler.start()
    t0 = time.perf_counter()
    doc = parse_docx_structured(raw, asset_saver=saver)
    parse_s = time.perf_counter() - t0
    resources = sampler.stop()

    import docx

    document = docx.Document(str(REAL_DOCX))
    raw_paras = [p.text.strip() for p in document.paragraphs if p.text.strip()]
    caption_like = [t for t in raw_paras if _CAPTION_RE.match(t) and len(t) <= 120]

    types = _count_types(doc.blocks)
    headings = [b for b in doc.blocks if b.block_type == "heading"]
    figures = [b for b in doc.blocks if b.block_type == "figure"]
    captions = [b for b in doc.blocks if b.block_type == "caption"]
    tables = [b for b in doc.blocks if b.block_type == "table"]
    chapter_paths: dict[str, int] = {}
    for b in doc.blocks:
        first = (b.chapter_path or "").split(" > ")[0]
        chapter_paths[first] = chapter_paths.get(first, 0) + 1

    # 表格结构完整性：与 python-docx 源表格对比
    source_tables = []
    for table in document.tables:
        rows = [
            [" ".join((cell.text or "").split()).strip() for cell in row.cells]
            for row in table.rows
        ]
        rows = [r for r in rows if any(rows_cell for rows_cell in r)]
        source_tables.append(rows)
    table_match = 0
    table_mismatches = []
    for idx, src_rows in enumerate(source_tables):
        if idx >= len(tables):
            break
        parsed_rows = tables[idx].extra.get("table_rows") or []
        norm_src = [[normalize_text(c) for c in r] for r in src_rows]
        norm_parsed = [[normalize_text(c) for c in r] for r in parsed_rows]
        if norm_src == norm_parsed:
            table_match += 1
        elif len(table_mismatches) < 6:
            table_mismatches.append({
                "table_index": idx + 1, "source_rows": len(src_rows), "parsed_rows": len(parsed_rows),
                "source_first": src_rows[0][:4] if src_rows else [],
                "parsed_first": parsed_rows[0][:4] if parsed_rows else [],
            })

    # 资产回读校验（抽 12 个资产）
    asset_items = list((doc.assets or {}).items())
    readback_ok = 0
    readback_checked = 0
    for _aid, record in asset_items[::max(1, len(asset_items) // 12)][:12]:
        blob_key = record.get("blob_key") or ""
        if not blob_key:
            continue
        readback_checked += 1
        try:
            data = storage.get_bytes(blob_key) if hasattr(storage, "get_bytes") else None
            if data is None:
                from cangqing_product.knowledge_storage import ObjectRef

                data = storage.get_object(ObjectRef(storage_backend=record.get("storage_backend") or "local", blob_key=blob_key))
            if len(data) == int(record.get("size") or 0) and len(data) > 0:
                readback_ok += 1
        except Exception:  # noqa: BLE001
            pass

    # Chunker 结果（真实切片）
    t_chunk = time.perf_counter()
    chunks, truncated = chunk_structured_blocks(doc, max_tokens=512)
    chunk_s = time.perf_counter() - t_chunk
    chunk_kinds: dict[str, int] = {}
    roles: dict[str, int] = {}
    for c in chunks:
        chunk_kinds[c.kind] = chunk_kinds.get(c.kind, 0) + 1
        role = str(((c.metadata or {}).get("_source") or {}).get("content_role") or "")
        roles[role] = roles.get(role, 0) + 1
    table_chunks = [c for c in chunks if c.kind == "table"]
    table_header_preserved = 0
    for c in table_chunks:
        meta = ((c.metadata or {}).get("_source") or {})
        if meta.get("has_table") and (meta.get("row_count") or 0) >= 1:
            table_header_preserved += 1

    # DOCX 图片 OCR 抽样（真实 RapidOCR，前 12 张不同图片，平均大小）
    ocr_samples = _docx_ocr_sample(REAL_DOCX, limit=12)

    return {
        "parser": {"name": doc.parser_name, "version": doc.parser_version},
        "image_count_parsed": int((doc.metadata or {}).get("image_count") or 0),
        "blocks_total": len(doc.blocks),
        "blocks_by_type": types,
        "parse_seconds": round(parse_s, 2),
        "asset_save_seconds": round(asset_save_s, 2),
        "resources": resources,
        "chunking": {
            "chunk_seconds": round(chunk_s, 3),
            "chunks": len(chunks),
            "truncated": truncated,
            "chunks_by_kind": chunk_kinds,
            "roles": roles,
            "table_chunks": len(table_chunks),
            "table_chunks_with_metadata": table_header_preserved,
        },
        "headings": {
            "heading_blocks": len(headings),
            "heading_samples": [b.content[:50] for b in headings[:20]],
            "chapter_path_distinct": len(chapter_paths),
            "chapter_path_first_segment_counts": dict(sorted(chapter_paths.items(), key=lambda kv: -kv[1])[:10]),
            "raw_paragraph_styles": sorted({str(getattr(p.style, "name", "")) for p in document.paragraphs}),
            "chapter_path_empty_blocks": sum(1 for b in doc.blocks if not (b.chapter_path or "")),
            "chapter_path_empty_rate": round(
                sum(1 for b in doc.blocks if not (b.chapter_path or "")) / max(1, len(doc.blocks)), 4
            ),
            "note": "教材 DOCX 正文样式为 Normal/Body Text；仅 17 个段落因 outlineLvl 被识别为 heading（其中多为“第一章”“第 一 章 1 物态及其变化”等零散页眉样式文本及 1 条习题误判），全书 8586/8642 块的 chapter_path 首段均为“第一章”，章节归属实际不可用。",
        },
        "tables": {
            "source_tables": len(source_tables),
            "parsed_table_blocks": len(tables),
            "structure_exact_match": table_match,
            "structure_match_rate": round(table_match / max(1, len(source_tables)), 4),
            "mismatch_samples": table_mismatches,
            "note": "81 张表格均保留行列文本；合并单元格在 python-docx 中展开为重复列名（如“物理量|物理量|单位|单位”）。",
        },
        "figures": {
            "figure_blocks": len(figures),
            "assets_saved": len(doc.assets or {}),
            "raw_inline_shapes": len(document.inline_shapes),
            "caption_blocks": len(captions),
            "caption_like_paragraphs": len(caption_like),
            "caption_detection_rate": round(len(captions) / max(1, len(caption_like)), 4),
            "caption_samples": [b.content[:50] for b in captions[:5]],
            "asset_readback_checked": readback_checked,
            "asset_readback_ok": readback_ok,
            "note": "图片按出现顺序提取并保存资产；图注仅在紧邻图片块且以“图/表+编号”开头时绑定，教材中大量图注位于图片段落内部或非紧邻位置，识别率低。",
        },
        "image_ocr_sampling": ocr_samples,
        "full_ocr_note": "全量 945+ 图片 OCR 未执行（按抽样平均单张耗时线性外推）；全量 OCR 需按估计时间单独安排。",
    }


def _docx_ocr_sample(path: Path, *, limit: int = 12) -> dict[str, Any]:
    from cangqing_product.runtime.kernel.knowledge.parsing import ocr as ocr_mod

    if not ocr_mod.ocr_available():
        return {"available": False}
    zf = zipfile.ZipFile(str(path))
    media = []
    seen_hashes: set[str] = set()
    for info in zf.infolist():
        if not info.filename.startswith("word/media/") or info.file_size <= 0:
            continue
        data = zf.read(info.filename)
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        media.append((info.filename, info.file_size, data))
    media.sort(key=lambda item: item[1])
    # 抽样正文插图/照片（>=15KB），按大小分位均匀抽取，排除 95B~9KB 的装饰性小图/图标
    candidates = [m for m in media if m[1] >= 15000]
    if len(candidates) >= limit:
        step = max(1, len(candidates) // limit)
        picked = candidates[len(candidates) // 10::step][:limit]
    elif candidates:
        picked = candidates[:limit]
    else:
        picked = media[-limit:]
    # 预热一次
    try:
        ocr_mod.recognize_image(picked[0][2], mime="image/png")
    except Exception:  # noqa: BLE001
        pass
    rows = []
    times = []
    for name, size, data in picked:
        mime = "image/png" if name.lower().endswith(".png") else "image/jpeg"
        t0 = time.perf_counter()
        try:
            result = ocr_mod.recognize_image(data, mime=mime)
            elapsed = time.perf_counter() - t0
            times.append(elapsed)
            text = re.sub(r"\s+", " ", result.text or "").strip()
            rows.append({
                "file_name": Path(name).name,
                "size_bytes": size,
                "seconds": round(elapsed, 2),
                "lines": len(result.lines or []),
                "confidence": round(float(result.confidence or 0.0), 4),
                "text_chars": len(text),
                "text_preview": text[:80],
            })
        except Exception as exc:  # noqa: BLE001
            rows.append({"file_name": Path(name).name, "size_bytes": size, "error": f"{type(exc).__name__}: {exc}"})
    avg_s = round(sum(times) / max(1, len(times)), 2)
    return {
        "available": True,
        "sampled": len(rows),
        "unique_media_total": len(media),
        "candidate_images_ge_15kb": len(candidates),
        "avg_seconds_per_image": avg_s,
        "estimated_full_ocr_seconds_for_945_images": round(avg_s * 945, 1),
        "estimated_full_ocr_seconds_for_2482_occurrences": round(avg_s * 2482, 1),
        "non_empty_rate": round(sum(1 for r in rows if r.get("text_chars", 0) > 0) / max(1, len(rows)), 4),
        "samples": rows,
        "note": "抽样为 >=15KB 的不同图片按大小均匀抽取，覆盖教材插图/照片/实验图；OCR 直接识别原始图片字节。",
    }


def eval_xlsx() -> dict[str, Any]:
    from cangqing_product.runtime.kernel.knowledge.parsing.engine import parse_structured
    from cangqing_product.runtime.kernel.knowledge.chunker import chunk_structured_blocks

    path = SAMPLES_DIR / "real_docx_tables_derived.xlsx"
    raw = path.read_bytes()
    t0 = time.perf_counter()
    doc = parse_structured(path.name, raw)
    parse_s = time.perf_counter() - t0
    text = doc.full_text()
    checks = {
        "熔点表标题": "熔点表" in text,
        "铁熔点1538": "铁" in text and "1538" in text,
        "停车距离表标题": "停车距离表" in text,
        "行驶速度45": "45" in text,
        "停车距离23": "23" in text,
    }
    chunks, truncated = chunk_structured_blocks(doc, max_tokens=512)
    return {
        "sample": path.name,
        "parser": {"name": doc.parser_name, "version": doc.parser_version},
        "page_count": doc.page_count,
        "blocks": len(doc.blocks),
        "blocks_by_type": _count_types(doc.blocks),
        "parse_seconds": round(parse_s, 3),
        "text_preview": re.sub(r"\s+", " ", text)[:220],
        "content_checks": checks,
        "all_checks_passed": all(checks.values()),
        "chunks": len(chunks),
        "truncated": truncated,
        "chunk_kinds": _chunk_kinds(chunks),
    }


def _chunk_kinds(chunks) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in chunks:
        out[c.kind] = out.get(c.kind, 0) + 1
    return out


def eval_mineru_adapter_contract() -> dict[str, Any]:
    """不部署 MinerU，仅确认适配器契约与当前环境状态（不下载/不集成）。"""
    from cangqing_product.runtime.kernel.knowledge.parsing import mineru_adapter

    return {
        "configured": mineru_adapter.mineru_configured(),
        "deployed": False,
        "note": "MinerU 未下载/未部署；仅保留 HTTP 服务/命令模板适配器契约（单测覆盖），附加条款待法务审查。",
    }


def main() -> None:
    ensure_dirs()
    info = env_info()
    out: dict[str, Any] = {"env": info, "mineru": eval_mineru_adapter_contract()}

    print("== WP09-1 PDF 原生解析（548 页真实教材） ==", flush=True)
    out["pdf_native"] = eval_native_pdf()
    print("  parser=%s blocks=%s types=%s parse_s=%s" % (
        out["pdf_native"]["parser"], out["pdf_native"]["blocks_total"],
        out["pdf_native"]["blocks_by_type"], out["pdf_native"]["parse_seconds"],
    ), flush=True)

    print("== WP09-2 扫描 PDF（8 页真实教材渲染，RapidOCR） ==", flush=True)
    out["pdf_scanned_ocr"] = eval_scanned_pdf()
    print("  parser=%s seconds=%.2f avg_sim=%s avg_cer=%s" % (
        out["pdf_scanned_ocr"]["parser"], out["pdf_scanned_ocr"]["parse_seconds"],
        out["pdf_scanned_ocr"]["avg_similarity"], out["pdf_scanned_ocr"]["avg_cer_approx"],
    ), flush=True)

    print("== WP09-3 混合 PDF（5 原生 + 5 OCR） ==", flush=True)
    out["pdf_mixed"] = eval_mixed_pdf()
    print("  parser=%s seconds=%.2f pages_with_text=%s/%s" % (
        out["pdf_mixed"]["parser"], out["pdf_mixed"]["parse_seconds"],
        out["pdf_mixed"]["pages_with_text"], out["pdf_mixed"]["page_count"],
    ), flush=True)

    print("== WP09-4 DOCX 真实教材（22.6MB, 945 图, 81 表） ==", flush=True)
    out["docx"] = eval_docx()
    print("  blocks=%s parse_s=%s chunks=%s tables=%s figures=%s captions=%s" % (
        out["docx"]["blocks_total"], out["docx"]["parse_seconds"], out["docx"]["chunking"]["chunks"],
        out["docx"]["tables"]["parsed_table_blocks"], out["docx"]["figures"]["figure_blocks"],
        out["docx"]["figures"]["caption_blocks"],
    ), flush=True)
    ocr = out["docx"]["image_ocr_sampling"]
    if ocr.get("available"):
        print("  OCR sample: n=%s avg_s=%s est_full_s=%s non_empty=%s" % (
            ocr["sampled"], ocr["avg_seconds_per_image"],
            ocr["estimated_full_ocr_seconds_for_945_images"], ocr["non_empty_rate"],
        ), flush=True)

    print("== WP09-5 XLSX（真实教材表格导出） ==", flush=True)
    out["xlsx"] = eval_xlsx()
    print("  parser=%s checks=%s chunks=%s" % (
        out["xlsx"]["parser"], out["xlsx"]["all_checks_passed"], out["xlsx"]["chunks"],
    ), flush=True)

    # 失败样本清单
    failures: list[dict[str, Any]] = []
    nat = out["pdf_native"]
    if nat["chapter_attribution"]["invalid_chapter_prefix"] > 0:
        failures.append({
            "id": "F-PDF-HEADING",
            "type": "章节标题误判 / 章节路径污染",
            "file": REAL_PDF.name,
            "evidence": {
                "invalid_chapter_prefix": nat["chapter_attribution"]["invalid_chapter_prefix"],
                "valid_rate": nat["chapter_attribution"]["valid_rate"],
                "samples": nat["chapter_attribution"]["invalid_samples"][:5],
            },
            "reason": "pdf_parser 的 detect_heading_line 将课内问题/诗句等短行识别为 heading（level 1），覆盖章节栈，导致后续块 chapter_path 归属错误。",
            "engine": "pypdf heuristic",
            "needs_mineru": False,
            "suggestion": "收紧标题启发式（白名单 第X章/第X节/数字编号 + 行长度/标点 + 与 OCR/版式配合）；或接入版面模型。",
        })
    for fcheck in nat["formula"]["checks"]:
        if not fcheck["preserved"] or "分式" in fcheck["note"]:
            failures.append({
                "id": f"F-PDF-FORM-{fcheck['label']}",
                "type": "公式版面/顺序丢失",
                "file": REAL_PDF.name,
                "evidence": fcheck,
                "reason": "PDF 纯文本抽取把分式拉平为同行字符序列（如 ρ = V m），上下标/分数线丢失；未生成 formula/LaTeX 块。",
                "engine": "pypdf",
                "needs_mineru": True,
            })
    failures.append({
        "id": "F-PDF-TABLE",
        "type": "PDF 表格结构未识别",
        "file": REAL_PDF.name,
        "evidence": {
            "table_typed_blocks": nat["table"]["table_typed_blocks"],
            "text_preserved": nat["table"]["text_preserved"],
        },
        "reason": "pypdf 路径无表格版面识别，表头/数据行仅作为段落文本；跨页表格无法合并。",
        "engine": "pypdf",
        "needs_mineru": True,
    })
    failures.append({
        "id": "F-PDF-FIGURE",
        "type": "PDF 图片/图注未结构化",
        "file": REAL_PDF.name,
        "evidence": {"figure_typed_blocks": nat["figure"]["figure_typed_blocks"]},
        "reason": "pypdf 路径不抽取 PDF 内嵌图片，图注与图片无关联。",
        "engine": "pypdf",
        "needs_mineru": True,
    })
    if out["pdf_scanned_ocr"]["avg_cer_approx"] > 0.05:
        failures.append({
            "id": "F-PDF-OCR",
            "type": "扫描页 OCR 字符误差",
            "file": "pdf_scan_p20_27.pdf",
            "evidence": {
                "avg_cer_approx": out["pdf_scanned_ocr"]["avg_cer_approx"],
                "avg_similarity": out["pdf_scanned_ocr"]["avg_similarity"],
                "pages": [
                    {"page": p["page"], "source_page": p["source_page"], "cer": p["cer_approx"], "preview": p["ocr_text_preview"][:80]}
                    for p in out["pdf_scanned_ocr"]["pages"]
                ],
            },
            "reason": "RapidOCR 对中文教材整页渲染图（公式/上下标/图注混排）存在识别误差；具体以逐页 CER 与预览为准。",
            "engine": "RapidOCR",
            "needs_mineru": "视误差类型（版面/公式）",
        })
    if out["docx"]["headings"]["chapter_path_distinct"] <= 1 or out["docx"]["headings"]["heading_blocks"] < 50:
        failures.append({
            "id": "F-DOCX-HEADING",
            "type": "DOCX 多级标题/章节归属不可用",
            "file": REAL_DOCX.name,
            "evidence": out["docx"]["headings"],
            "reason": "教材 Word 正文样式为 Normal/Body Text；仅 17 个段落因 outlineLvl 被识别为 heading（含页眉碎片“第一章”“第 一 章 1 物态及其变化”与 1 条习题误判），全书 8586/8642 块 chapter_path 首段固定为“第一章”，真实章节树（约 16 章）未被识别。",
            "engine": "python-docx",
            "needs_mineru": False,
            "suggestion": "对无样式教材可增加基于字号/加粗/编号正则的标题候选识别（需评审避免误判）。",
        })
    fig = out["docx"]["figures"]
    if fig["caption_blocks"] / max(1, fig["figure_blocks"]) < 0.3 or fig["caption_detection_rate"] < 0.8:
        failures.append({
            "id": "F-DOCX-CAPTION",
            "type": "DOCX 图注关联率不足",
            "file": REAL_DOCX.name,
            "evidence": {
                "figure_blocks": fig["figure_blocks"],
                "caption_blocks": fig["caption_blocks"],
                "figure_caption_binding_rate": round(fig["caption_blocks"] / max(1, fig["figure_blocks"]), 4),
                "caption_like_paragraphs": fig["caption_like_paragraphs"],
                "caption_like_detection_rate": fig["caption_detection_rate"],
            },
            "reason": "2482 个图片块仅绑定 421 个图注（约 17%）；730 个图注样段落中 57.7% 被识别为 caption，其余因图注位于图片段落内部/非紧邻/编号格式（如 8.2-2、图1.1-2）或与正文合并段落而未绑定。",
            "engine": "python-docx + regex",
            "needs_mineru": False,
        })
    if out["docx"]["tables"]["structure_match_rate"] < 1.0:
        failures.append({
            "id": "F-DOCX-TABLE",
            "type": "DOCX 表格结构不完全一致",
            "file": REAL_DOCX.name,
            "evidence": out["docx"]["tables"],
            "reason": "解析表与源表结构差异见 mismatch_samples（合并单元格/空行清理导致）。",
            "engine": "python-docx",
            "needs_mineru": False,
        })
    failures.append({
        "id": "F-DOCX-OCR-FULL",
        "type": "大型 DOCX 全量图片 OCR 未执行",
        "file": REAL_DOCX.name,
        "evidence": {
            "sampled": out["docx"]["image_ocr_sampling"].get("sampled"),
            "avg_seconds_per_image": out["docx"]["image_ocr_sampling"].get("avg_seconds_per_image"),
            "estimated_full_seconds_945": out["docx"]["image_ocr_sampling"].get("estimated_full_ocr_seconds_for_945_images"),
        },
        "reason": "945 张图片逐张 OCR 在 CPU 上耗时较长（按抽样估算），本轮执行了全量结构解析（OCR 关闭）+ 图片 OCR 抽样实测。",
        "engine": "RapidOCR",
        "needs_mineru": False,
    })
    failures.append({
        "id": "F-DOCX-CHUNK-CAP",
        "type": "默认切片上限导致大图文教材截断",
        "file": REAL_DOCX.name,
        "evidence": {
            "default_max_chunks": 2000,
            "full_chunks_with_cap_off": out["docx"]["chunking"]["chunks"],
            "observed_cut_at_paragraph": 5811,
        },
        "reason": "默认 CQ_KB_MAX_CHUNKS_PER_DOC=2000 时，含 945+ 图片的 DOCX 在约 40% 内容处被截断（WP08 首轮实测：DOCX 仅 2000 chunks，最大段落 5811）；显式放宽到 20000 后完整 4787 chunks。",
        "engine": "chunker",
        "needs_mineru": False,
    })
    failures.append({
        "id": "F-MINERU",
        "type": "MinerU 未部署",
        "file": "N/A",
        "evidence": out["mineru"],
        "reason": "未下载/部署 MinerU；复杂公式、跨页表格、PDF 图片/版面解析仍需 MinerU 或等价版面模型验证。",
        "engine": "N/A",
        "needs_mineru": True,
    })
    out["failures"] = failures

    path = write_json("wp09_parse_quality.json", out)
    print("WROTE", path)


if __name__ == "__main__":
    main()
