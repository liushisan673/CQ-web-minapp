"""O5 解析/切片运行时配置（默认值 + 系统设置 + 环境变量覆盖）。

- 运营端可通过 ``system_setting['knowledge_parsing']`` 持久化配置；
- 环境变量优先级高于 DB 配置（便于测试/单机临时覆盖），三者都不写死在调用方；
- 所有配置项统一在此校验范围，读取失败按默认值降级，不影响入库；

参数默认值（WP11 确认基线）：
- max_pdf_pages: 1000
- max_chunks_per_doc: 10000（超限由 chunker 明确报错，不静默截断）
- parse_concurrency: 2（解析并发槽位）
- ocr_concurrency: 1（本地 RapidOCR 单例串行；与解析并发分离）
- ocr_images_enabled: False（DOCX 内嵌图片 OCR 默认关闭，按需开启，避免大量图片无效 OCR）
- ocr_page_min_chars: 30（PDF 页面文本层字符数低于该值才按低文本/扫描页触发 OCR）
- ocr_dpi: 160（PDF 页面渲染 DPI，CPU 资源受限默认值）
- ocr_max_image_side: 2000（OCR 前图片最长边限制，超出等比缩放以控制内存/耗时）
- ocr_suspected_filter: True（疑似文字图片筛选）
- memory_high_watermark_percent: 85（系统内存使用率高于该值时解析排队等待）
- max_queue: 20（等待资源槽位的队列上限，超过返回 KNOWLEDGE_RESOURCE_BUSY）
- docx_heading_heuristic: True（无 Heading 样式的 DOCX 标题候选启发式）
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import Any

SETTING_KEY = "knowledge_parsing"

DEFAULTS: dict[str, Any] = {
    "max_pdf_pages": 1000,
    "max_chunks_per_doc": 10000,
    "parse_concurrency": 2,
    "ocr_concurrency": 1,
    "ocr_images_enabled": False,
    "ocr_page_min_chars": 30,
    "ocr_dpi": 160,
    "ocr_max_image_side": 2000,
    "ocr_suspected_filter": True,
    "ocr_image_min_width": 80,
    "ocr_image_min_height": 40,
    "ocr_image_min_edge_ratio": 0.0035,
    "memory_high_watermark_percent": 85,
    "max_queue": 20,
    "docx_heading_heuristic": True,
}

ENV_KEYS: dict[str, str] = {
    "max_pdf_pages": "CQ_O5_KNOWLEDGE_MAX_PDF_PAGES",
    "max_chunks_per_doc": "CQ_KB_MAX_CHUNKS_PER_DOC",
    "parse_concurrency": "CQ_KB_PARSE_CONCURRENCY",
    "ocr_concurrency": "CQ_KB_OCR_CONCURRENCY",
    "ocr_images_enabled": "CQ_KB_OCR_IMAGES",
    "ocr_page_min_chars": "CQ_KB_PDF_NATIVE_MIN_CHARS",
    "ocr_dpi": "CQ_KB_OCR_DPI",
    "ocr_max_image_side": "CQ_KB_OCR_MAX_IMAGE_SIDE",
    "ocr_suspected_filter": "CQ_KB_OCR_SUSPECTED_FILTER",
    "ocr_image_min_width": "CQ_KB_OCR_IMAGE_MIN_WIDTH",
    "ocr_image_min_height": "CQ_KB_OCR_IMAGE_MIN_HEIGHT",
    "ocr_image_min_edge_ratio": "CQ_KB_OCR_IMAGE_MIN_EDGE_RATIO",
    "memory_high_watermark_percent": "CQ_KB_PARSE_MEMORY_PERCENT",
    "max_queue": "CQ_KB_PARSE_MAX_QUEUE",
    "docx_heading_heuristic": "CQ_KB_DOCX_HEADING_HEURISTIC",
}

INT_RANGES: dict[str, tuple[int, int]] = {
    "max_pdf_pages": (1, 10000),
    "max_chunks_per_doc": (1, 100000),
    "parse_concurrency": (1, 16),
    "ocr_concurrency": (1, 16),
    "ocr_page_min_chars": (1, 10000),
    "ocr_dpi": (72, 300),
    "ocr_max_image_side": (512, 6000),
    "ocr_image_min_width": (16, 4096),
    "ocr_image_min_height": (16, 4096),
    "memory_high_watermark_percent": (30, 99),
    "max_queue": (1, 1000),
}

FLOAT_RANGES: dict[str, tuple[float, float]] = {
    "ocr_image_min_edge_ratio": (0.0, 1.0),
}

BOOL_KEYS = ("ocr_images_enabled", "ocr_suspected_filter", "docx_heading_heuristic")

_lock = threading.Lock()


def _to_bool(raw: Any, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


def _coerce(key: str, value: Any, default: Any) -> Any:
    if key in BOOL_KEYS:
        return _to_bool(value, bool(default))
    try:
        if key in FLOAT_RANGES:
            low, high = FLOAT_RANGES[key]
            return round(max(low, min(float(value), high)), 6)
        low, high = INT_RANGES.get(key, (0, 10**9))
        return max(low, min(int(value), high))
    except (TypeError, ValueError):
        return default


def _tenant_id(db: Any = None) -> str:
    tenant = getattr(db, "tenant_id", None) if db is not None else None
    return str(tenant or os.environ.get("CQ_PRODUCT_TENANT") or "default")


def _read_db(db: Any = None) -> dict[str, Any]:
    stored: dict[str, Any] = {}
    owned = False
    try:
        if db is None:
            from cangqing_product.runtime.storage.db import Database

            db = Database()
            owned = True
        rows = db.query(
            "SELECT value FROM system_setting WHERE tenant_id = ? AND key = ?",
            (_tenant_id(db), SETTING_KEY),
        )
        if rows and rows[0] and rows[0][0]:
            parsed = json.loads(rows[0][0])
            if isinstance(parsed, dict):
                stored = parsed
    except Exception:  # noqa: BLE001 - 表未初始化/DB 不可用时按默认值降级
        stored = {}
    finally:
        if owned and db is not None:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass
    return stored


def get_parsing_settings(db: Any = None) -> dict[str, Any]:
    """返回合并后的解析运行时配置（默认 < DB < 环境变量）。"""
    stored = _read_db(db)
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        if key in stored:
            out[key] = _coerce(key, stored.get(key), default)
    for key, env_name in ENV_KEYS.items():
        raw = os.environ.get(env_name, "").strip()
        if raw:
            out[key] = _coerce(key, raw, out.get(key, DEFAULTS[key]))
    return out


def save_parsing_settings(db: Any, patch: dict[str, Any], *, actor: str = "", reason: str = "") -> dict[str, Any]:
    """合并保存解析运行时配置到 system_setting；返回最新合并配置。"""
    if not isinstance(patch, dict):
        raise ValueError("解析配置必须为对象")
    current_raw = _read_db(db)
    allowed = set(DEFAULTS)
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError(f"未知解析配置字段: {', '.join(unknown)}")
    merged = dict(current_raw)
    for key, value in patch.items():
        if value is None:
            continue
        merged[key] = _coerce(key, value, DEFAULTS[key])
    # 记录最近修改人/原因，便于审计溯源（不参与配置合并）
    meta = merged.get("_meta") if isinstance(merged.get("_meta"), dict) else {}
    meta.update({
        "updated_by": actor,
        "updated_reason": str(reason or ""),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })
    merged["_meta"] = meta
    with _lock:
        db.execute(
            "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(tenant_id, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (
                _tenant_id(db),
                SETTING_KEY,
                json.dumps(merged, ensure_ascii=False),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
    return get_parsing_settings(db)


def max_pdf_pages(db: Any = None) -> int:
    return int(get_parsing_settings(db).get("max_pdf_pages") or DEFAULTS["max_pdf_pages"])


def max_chunks_per_doc(db: Any = None) -> int:
    return int(get_parsing_settings(db).get("max_chunks_per_doc") or DEFAULTS["max_chunks_per_doc"])


def parse_concurrency(db: Any = None) -> int:
    return int(get_parsing_settings(db).get("parse_concurrency") or DEFAULTS["parse_concurrency"])


def ocr_concurrency(db: Any = None) -> int:
    return int(get_parsing_settings(db).get("ocr_concurrency") or DEFAULTS["ocr_concurrency"])


def memory_high_watermark_percent(db: Any = None) -> int:
    return int(
        get_parsing_settings(db).get("memory_high_watermark_percent")
        or DEFAULTS["memory_high_watermark_percent"]
    )


def max_parse_queue(db: Any = None) -> int:
    return int(get_parsing_settings(db).get("max_queue") or DEFAULTS["max_queue"])


__all__ = [
    "DEFAULTS",
    "SETTING_KEY",
    "get_parsing_settings",
    "save_parsing_settings",
    "max_pdf_pages",
    "max_chunks_per_doc",
    "parse_concurrency",
    "ocr_concurrency",
    "memory_high_watermark_percent",
    "max_parse_queue",
]
