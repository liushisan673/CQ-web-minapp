"""WP07：真实教材测试基准集建设（真实样本清点 + 派生样本 + 环境记录）。

用法：
  .venv/Scripts/python.exe benchmarks/o5_perf/wp07_dataset.py
"""

from __future__ import annotations

import io
import contextlib
import json
import zipfile
from pathlib import Path

from harness import (  # noqa: E402
    BGE_MODEL_DIR, DATA_DIR, MINILM_MODEL_DIR, REAL_DOCX, REAL_PDF, SAMPLES_DIR,
    ensure_dirs, env_info, sha256_file, write_json,
)


def _pdf_page_stats(path: Path) -> dict:
    import pypdf

    with contextlib.redirect_stderr(io.StringIO()):
        reader = pypdf.PdfReader(str(path))
        texts = [(pg.extract_text() or "") for pg in reader.pages]
    return {
        "pages": len(reader.pages),
        "pages_with_text": sum(1 for t in texts if len("".join(t.split())) >= 30),
        "sparse_or_empty_pages": [i + 1 for i, t in enumerate(texts) if len("".join(t.split())) < 30],
        "extracted_chars": sum(len(t) for t in texts),
    }


def build_pdf_subset(name: str, pages_1based: list[int]) -> Path:
    import pypdf

    ensure_dirs()
    target = SAMPLES_DIR / name
    with contextlib.redirect_stderr(io.StringIO()):
        reader = pypdf.PdfReader(str(REAL_PDF))
        writer = pypdf.PdfWriter()
        for page_no in pages_1based:
            writer.add_page(reader.pages[page_no - 1])
        with target.open("wb") as fh:
            writer.write(fh)
    return target


def render_pages_to_images(pdf_path: Path, pages_1based: list[int], *, scale: float = 2.0):
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(pdf_path))
    images = []
    try:
        for page_no in pages_1based:
            page = pdf[page_no - 1]
            bitmap = page.render(scale=scale)
            pil = bitmap.to_pil().convert("RGB")
            images.append(pil)
            bitmap.close()
    finally:
        pdf.close()
    return images


def build_image_pdf(name: str, pages_1based: list[int]) -> Path:
    ensure_dirs()
    target = SAMPLES_DIR / name
    images = render_pages_to_images(REAL_PDF, pages_1based, scale=2.0)
    images[0].save(
        str(target), "PDF", save_all=True, append_images=images[1:], resolution=144.0,
    )
    return target


def build_mixed_pdf(name: str, pages_1based: list[int], scan_positions: set[int]) -> Path:
    import pypdf

    ensure_dirs()
    scan_pdf = build_image_pdf(f"_{name}.scan.pdf", pages_1based)
    target = SAMPLES_DIR / name
    with contextlib.redirect_stderr(io.StringIO()):
        native_reader = pypdf.PdfReader(str(REAL_PDF))
        scan_reader = pypdf.PdfReader(str(scan_pdf))
        writer = pypdf.PdfWriter()
        for idx, page_no in enumerate(pages_1based):
            if idx in scan_positions:
                writer.add_page(scan_reader.pages[idx])
            else:
                writer.add_page(native_reader.pages[page_no - 1])
        with target.open("wb") as fh:
            writer.write(fh)
    scan_pdf.unlink(missing_ok=True)
    return target


def build_docx_table_xlsx(name: str) -> Path:
    """使用真实 DOCX 内的 2 张教材表格（熔点表、停车距离表）导出 XLSX（内容不改写）。"""
    import docx
    from openpyxl import Workbook

    ensure_dirs()
    document = docx.Document(str(REAL_DOCX))
    tables = document.tables
    # 通过表头定位：熔点表 & 停车距离表
    picked: list[tuple[str, list[list[str]]]] = []
    for table in tables:
        rows = [
            [" ".join((cell.text or "").split()) for cell in row.cells]
            for row in table.rows
        ]
        header = " ".join(rows[0]) if rows else ""
        if "熔点" in header and len(picked) == 0:
            picked.append(("熔点表", rows))
        elif ("行驶速度" in header or "停车距离" in header) and len(picked) < 2:
            picked.append(("停车距离表", rows))
        if len(picked) == 2:
            break
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in picked:
        ws = wb.create_sheet(title=title)
        for row in rows:
            ws.append(row)
    target = SAMPLES_DIR / name
    wb.save(str(target))
    return target


def main() -> None:
    ensure_dirs()
    print("== WP07 环境信息 ==")
    info = env_info()
    write_json("wp07_environment.json", info)

    print("== 真实样本清点 ==")
    pdf_stats = _pdf_page_stats(REAL_PDF)
    docx_zip = zipfile.ZipFile(str(REAL_DOCX))
    media = [
        (zi.filename, zi.file_size) for zi in docx_zip.infolist()
        if zi.filename.startswith("word/media/")
    ]
    import docx

    document = docx.Document(str(REAL_DOCX))
    non_empty_paras = [p.text.strip() for p in document.paragraphs if p.text.strip()]
    table_stats = []
    for idx, table in enumerate(document.tables):
        rows = [[cell.text.strip() for cell in row.cells] for row in table.rows]
        table_stats.append({
            "table_index": idx + 1,
            "rows": len(rows),
            "cols": max((len(r) for r in rows), default=0),
            "chars": sum(len(c) for r in rows for c in r),
        })
    import hashlib

    media_hashes = {}
    for name, _size in media:
        data = docx_zip.read(name)
        if data:
            media_hashes.setdefault(hashlib.sha256(data).hexdigest(), 0)
            media_hashes[hashlib.sha256(data).hexdigest()] += 1
    real_samples = {
        "pdf": {
            "path": str(REAL_PDF),
            "file_name": REAL_PDF.name,
            "size_bytes": REAL_PDF.stat().st_size,
            "sha256": sha256_file(REAL_PDF),
            "pages": pdf_stats["pages"],
            "pages_with_text": pdf_stats["pages_with_text"],
            "sparse_or_empty_pages": pdf_stats["sparse_or_empty_pages"][:20],
            "extracted_chars": pdf_stats["extracted_chars"],
            "publisher": "上海科学技术出版社 · 义务教育教科书 物理（沪科版）八年级全一册 + 九年级全一册合订 PDF",
            "has_text_layer": True,
            "has_formula_text_symbols": True,
            "has_table_text_pages": True,
            "notes": "548 页包含八、九两个年级全一册；4 页几乎无文字（封面/扉页等）",
        },
        "docx": {
            "path": str(REAL_DOCX),
            "file_name": REAL_DOCX.name,
            "size_bytes": REAL_DOCX.stat().st_size,
            "sha256": sha256_file(REAL_DOCX),
            "paragraphs_total": len(document.paragraphs),
            "paragraphs_non_empty": len(non_empty_paras),
            "text_chars": sum(len(t) for t in non_empty_paras),
            "tables": len(document.tables),
            "table_rows_total": sum(t["rows"] for t in table_stats),
            "inline_shapes": len(document.inline_shapes),
            "media_files": len(media),
            "media_total_bytes": sum(s for _, s in media),
            "media_unique_hashes": len(media_hashes),
            "paragraph_styles": sorted({
                str(getattr(p.style, "name", "")) for p in document.paragraphs
            }),
            "table_stats": table_stats[:10],
            "notes": "北师大版初中物理课本（多册合订）DOCX：正文样式为 Normal/Body Text，无 Heading 样式；内嵌 2434 个媒体文件，945 处内嵌图片引用，81 张表格；多张表格中列名重复（合并单元格展开导致）",
        },
    }
    print("real pdf:", real_samples["pdf"]["pages"], "pages", real_samples["pdf"]["extracted_chars"], "chars")
    print("real docx:", real_samples["docx"]["paragraphs_non_empty"], "paras",
          real_samples["docx"]["tables"], "tables", real_samples["docx"]["inline_shapes"], "images")

    print("== 生成派生样本（均来自真实教材页面/表格，不改写内容） ==")
    derived: list[dict] = []
    pdf_windows = {
        "pdf_native_p20_29.pdf": list(range(20, 30)),
        "pdf_native_p70_79.pdf": list(range(70, 80)),
        "pdf_native_p118_127.pdf": list(range(118, 128)),
        "pdf_native_p190_199.pdf": list(range(190, 200)),
        "pdf_native_p220_229.pdf": list(range(220, 230)),
    }
    for name, pages in pdf_windows.items():
        path = build_pdf_subset(name, pages)
        stats = _pdf_page_stats(path)
        derived.append({
            "name": name, "path": str(path), "kind": "derived_native_pdf",
            "source": "2.初中物理课本 沪科版.pdf", "source_pages_1based": pages,
            "size_bytes": path.stat().st_size, "sha256": sha256_file(path), **stats,
        })
        print("built", name, stats["pages"], "pages", stats["pages_with_text"], "text pages")

    scan_pages = list(range(20, 28))
    scan_path = build_image_pdf("pdf_scan_p20_27.pdf", scan_pages)
    scan_stats = _pdf_page_stats(scan_path)
    derived.append({
        "name": scan_path.name, "path": str(scan_path), "kind": "derived_scanned_pdf",
        "source": "2.初中物理课本 沪科版.pdf", "source_pages_1based": scan_pages,
        "render_dpi": 144, "size_bytes": scan_path.stat().st_size,
        "sha256": sha256_file(scan_path), **scan_stats,
        "notes": "真实教材页面渲染为无文字层图片 PDF，用于 RapidOCR 扫描页测试；原文文字层作为 OCR 对照真值",
    })
    print("built scan pdf:", scan_stats)

    mixed_pages = list(range(20, 30))
    mixed_path = build_mixed_pdf("pdf_mixed_p20_29.pdf", mixed_pages, {1, 3, 5, 7, 9})
    mixed_stats = _pdf_page_stats(mixed_path)
    derived.append({
        "name": mixed_path.name, "path": str(mixed_path), "kind": "derived_mixed_pdf",
        "source": "2.初中物理课本 沪科版.pdf", "source_pages_1based": mixed_pages,
        "scan_page_positions": [1, 3, 5, 7, 9],
        "size_bytes": mixed_path.stat().st_size, "sha256": sha256_file(mixed_path), **mixed_stats,
        "notes": "奇数位置页替换为图片（无文本层），偶数位置保留原生文字层；用于 auto 混合路由测试",
    })
    print("built mixed pdf:", mixed_stats)

    xlsx_path = build_docx_table_xlsx("real_docx_tables_derived.xlsx")
    from openpyxl import load_workbook

    wb = load_workbook(str(xlsx_path), read_only=True)
    sheets = {ws.title: [ws.max_row, ws.max_column] for ws in wb.worksheets}
    wb.close()
    derived.append({
        "name": xlsx_path.name, "path": str(xlsx_path), "kind": "derived_xlsx_from_real_tables",
        "source": "1.北师大版 初中物理课本.docx 内真实表格（熔点表、停车距离表）",
        "size_bytes": xlsx_path.stat().st_size, "sha256": sha256_file(xlsx_path),
        "sheets": sheets,
    })
    print("built xlsx:", sheets)

    coverage = {
        "电子文本 PDF": {"covered": True, "samples": ["2.初中物理课本 沪科版.pdf", "pdf_native_p*.pdf"]},
        "扫描 PDF": {"covered": True, "samples": ["pdf_scan_p20_27.pdf (真实页面派生)"],
                  "note": "原始样本集无独立扫描版教材，采用真实教材页面渲染派生并以原生文字层作真值对照"},
        "图文混排 PDF": {"covered": True, "samples": ["2.初中物理课本 沪科版.pdf (含大量插图/图注)", "pdf_mixed_p20_29.pdf (派生混合)"]},
        "数学公式 PDF": {"covered": "partial", "samples": ["2.初中物理课本 沪科版.pdf 公式页（v=s/t、G=mg、F=ρgV、I=U/R、P=UI 等）"],
                   "note": "真实物理公式页面，无独立 LaTeX 公式 PDF；未部署 MinerU，PDF 公式仅按原生文本保留"},
        "表格密集 PDF": {"covered": "partial", "samples": ["pdf_native_p118_127.pdf 等含实验记录表页", "DOCX 81 张表格"],
                    "note": "PDF 无独立结构化表格块；以 DOCX 81 张真实表格验证表格结构化"},
        "DOCX 教材": {"covered": True, "samples": ["1.北师大版 初中物理课本.docx"]},
        "XLSX 教学资料": {"covered": True, "samples": ["real_docx_tables_derived.xlsx (真实教材表格导出)"],
                    "note": "无原始 XLSX 教学资料，采用教材真实表格导出覆盖解析器链路"},
        "大型教材": {"covered": True, "samples": ["2.初中物理课本 沪科版.pdf (548 页, 21.1MB)", "1.北师大版 初中物理课本.docx (22.6MB, 945 图)"]},
    }
    missing = {
        "学科覆盖缺失": ["数学", "语文", "英语", "化学", "生物", "历史", "地理"],
        "已覆盖学科": ["物理（八、九年级）"],
        "样本类型缺失/受限": [
            "独立扫描版教材原文件（当前用真实教材页面派生）",
            "独立 LaTeX/公式字体 PDF（当前用含物理公式的真实页面）",
            "原始 XLSX 教学资料（当前用真实教材表格导出）",
        ],
        "说明": "按任务要求不生成模拟教材替代真实样本；缺失项如实记录，第一轮以现有真实样本执行。",
    }
    payload = {
        "generated_at": info["captured_at"],
        "real_samples": real_samples,
        "derived_samples": derived,
        "coverage": coverage,
        "missing": missing,
        "questions_file": str(DATA_DIR / "questions.json"),
        "anchors": {
            "pdf_chapter_count": 12,
            "pdf_second_volume_starts_page": 314,
            "docx_chapter_inventory": "第一章 物态及其变化 / 第二章 机械运动 / 第三章 声现象 / 第四章 光现象 / 第五章 透镜及其应用 / 第六章 质量和密度 / 第七章 运动和力 / 第八章 压强和浮力 / 第九章 机械和功 / 第十章 机械能、内能及其转化 / 第十一章 电路、电流和电压 / ...（含九年级电学、电磁、能源章节）",
        },
        "models_deployed": {
            "all-MiniLM-L6-v2": {"dir": str(MINILM_MODEL_DIR), "present": (MINILM_MODEL_DIR / "model.onnx").is_file()},
            "BAAI/bge-small-zh-v1.5": {"dir": str(BGE_MODEL_DIR), "present": (BGE_MODEL_DIR / "model.onnx").is_file()},
        },
    }
    out = write_json("wp07_benchmark_dataset.json", payload)
    print("WROTE", out)


if __name__ == "__main__":
    main()
