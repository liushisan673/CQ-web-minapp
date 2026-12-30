"""OCR 能力抽象（WP01/WP02）。

- 默认本地 RapidOCR（onnxruntime CPU，进程内单例，信号量控制并发）；
- 可选独立 OCR 服务（``CQ_KB_OCR_SERVICE_URL``，POST /ocr JSON base64 图片）；
- 可用性/并发/分辨率/启用开关全部配置化，不把 GPU 当依赖；
- 不覆盖原始 PDF；OCR 结果作为派生结构化产物进入切片。
"""

from __future__ import annotations

import base64
import io
import logging
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Iterable

logger = logging.getLogger("cangqing_product.knowledge.ocr")


class OCRUnavailableError(RuntimeError):
    """OCR 引擎未启用/未安装/未配置。"""


class OCRError(RuntimeError):
    """OCR 识别失败。"""


@dataclass
class OCRLine:
    text: str
    confidence: float = 0.0
    bbox: list[float] = field(default_factory=list)


@dataclass
class OCRResult:
    text: str = ""
    lines: list[OCRLine] = field(default_factory=list)
    confidence: float = 0.0

    @property
    def has_text(self) -> bool:
        return bool(self.text.strip())


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "off", "no")


def _env_int(name: str, default: int, minimum: int = 1, maximum: int = 100000) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, min(int(raw), maximum))
    except ValueError:
        return default


def ocr_enabled() -> bool:
    return _env_bool("CQ_KB_OCR_ENABLED", True)


def ocr_concurrency() -> int:
    try:
        from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

        return int(parsing_settings.ocr_concurrency())
    except Exception:  # noqa: BLE001
        return _env_int("CQ_KB_OCR_CONCURRENCY", 1, 1, 16)


def ocr_dpi() -> int:
    try:
        from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

        return int(parsing_settings.get_parsing_settings().get("ocr_dpi") or 160)
    except Exception:  # noqa: BLE001
        return _env_int("CQ_KB_OCR_DPI", 160, 72, 300)


def ocr_max_image_side() -> int:
    try:
        from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

        return int(parsing_settings.get_parsing_settings().get("ocr_max_image_side") or 2000)
    except Exception:  # noqa: BLE001
        return _env_int("CQ_KB_OCR_MAX_IMAGE_SIDE", 2000, 512, 6000)


def _resize_for_ocr(image: Any) -> Any:
    """控制 OCR 输入最长边，避免高分辨率大图造成内存峰值与耗时放大。"""
    try:
        from PIL import Image

        max_side = ocr_max_image_side()
        width, height = image.size
        longest = max(width, height)
        if longest > max_side > 0:
            scale = max_side / float(longest)
            image = image.resize(
                (max(1, int(width * scale)), max(1, int(height * scale))),
                Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS,
            )
        return image
    except Exception:  # noqa: BLE001 - 缩放失败不阻断识别
        return image


def ocr_service_url() -> str:
    return os.environ.get("CQ_KB_OCR_SERVICE_URL", "").strip().rstrip("/")


def ocr_service_token() -> str:
    return os.environ.get("CQ_KB_OCR_SERVICE_TOKEN", "").strip()


_ENGINE_LOCK = threading.Lock()
_ENGINE: Any = None
_ENGINE_ERROR: str = ""
_SEMAPHORES: dict[int, threading.BoundedSemaphore] = {}


def _semaphore() -> threading.BoundedSemaphore:
    concurrency = ocr_concurrency()
    with _ENGINE_LOCK:
        sem = _SEMAPHORES.get(concurrency)
        if sem is None:
            sem = threading.BoundedSemaphore(concurrency)
            _SEMAPHORES[concurrency] = sem
        return sem


def ocr_available() -> bool:
    if not ocr_enabled():
        return False
    if ocr_service_url():
        return True
    try:
        import rapidocr_onnxruntime  # noqa: F401
        from PIL import Image  # noqa: F401
        import numpy  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def ocr_status() -> dict[str, Any]:
    return {
        "enabled": ocr_enabled(),
        "available": ocr_available(),
        "engine": "http_service" if ocr_service_url() else "rapidocr_onnxruntime",
        "service_url_set": bool(ocr_service_url()),
        "concurrency": ocr_concurrency(),
        "dpi": ocr_dpi(),
        "max_image_side": ocr_max_image_side(),
        "error": _ENGINE_ERROR,
    }


def _get_engine() -> Any:
    global _ENGINE, _ENGINE_ERROR
    if _ENGINE is not None:
        return _ENGINE
    with _ENGINE_LOCK:
        if _ENGINE is not None:
            return _ENGINE
        if not ocr_enabled():
            raise OCRUnavailableError("OCR 已通过 CQ_KB_OCR_ENABLED 关闭")
        try:
            from rapidocr_onnxruntime import RapidOCR

            kwargs: dict[str, Any] = {}
            threads = os.environ.get("CQ_KB_ONNX_THREADS", "").strip()
            if threads:
                try:
                    kwargs["intra_op_num_threads"] = max(1, min(int(threads), 16))
                except ValueError:
                    pass
            try:
                _ENGINE = RapidOCR(**kwargs)
            except TypeError:
                _ENGINE = RapidOCR()
            _ENGINE_ERROR = ""
            return _ENGINE
        except Exception as exc:  # noqa: BLE001
            _ENGINE_ERROR = f"{type(exc).__name__}: {exc}"
            raise OCRUnavailableError(
                "OCR 引擎不可用（请安装 rapidocr-onnxruntime 或配置 CQ_KB_OCR_SERVICE_URL）"
            ) from exc


def _bbox_from_box(box: Any) -> list[float]:
    try:
        xs = [float(point[0]) for point in box]
        ys = [float(point[1]) for point in box]
        return [min(xs), min(ys), max(xs), max(ys)]
    except Exception:  # noqa: BLE001
        return []


def _normalize_lines(raw_lines: Iterable[Any]) -> list[OCRLine]:
    lines: list[OCRLine] = []
    for item in raw_lines:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            conf = float(item.get("confidence") or item.get("score") or 0.0)
            bbox = item.get("bbox") if isinstance(item.get("bbox"), list) else []
            lines.append(OCRLine(text=text, confidence=conf, bbox=[float(x) for x in bbox] if bbox else []))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            box = item[0]
            text = str(item[1] or "").strip()
            if not text:
                continue
            conf = float(item[2]) if len(item) > 2 and item[2] is not None else 0.0
            lines.append(OCRLine(text=text, confidence=conf, bbox=_bbox_from_box(box)))
    lines.sort(key=lambda line: (
        (line.bbox[1] if len(line.bbox) == 4 else 0.0),
        (line.bbox[0] if len(line.bbox) == 4 else 0.0),
    ))
    return lines


def _ocr_via_service(image_bytes: bytes, *, mime: str = "image/png") -> OCRResult:
    import httpx

    url = ocr_service_url()
    if not url:
        raise OCRUnavailableError("未配置 OCR 服务")
    headers = {"Content-Type": "application/json"}
    token = ocr_service_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {"image_base64": base64.b64encode(image_bytes).decode("ascii"), "mime_type": mime}
    timeout = _env_int("CQ_KB_OCR_TIMEOUT_SECONDS", 120, 1, 1800)
    try:
        response = httpx.post(f"{url}/ocr", json=payload, headers=headers, timeout=timeout, trust_env=False)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        raise OCRError(f"OCR 服务调用失败: {type(exc).__name__}: {exc}") from exc
    lines = _normalize_lines(data.get("lines") or [])
    text = str(data.get("text") or "\n".join(line.text for line in lines)).strip()
    confidence = float(data.get("confidence") or (sum(l.confidence for l in lines) / len(lines) if lines else 0.0))
    return OCRResult(text=text, lines=lines, confidence=confidence)


def _ocr_local(image_bytes: bytes) -> OCRResult:
    engine = _get_engine()
    try:
        from PIL import Image
        import numpy as np

        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        image = _resize_for_ocr(image)
        array = np.array(image)
        output = engine(array)
        raw_lines: Any = output[0] if isinstance(output, tuple) and len(output) == 2 else output
        if raw_lines is None:
            raw_lines = []
        lines = _normalize_lines(raw_lines)
        text = "\n".join(line.text for line in lines).strip()
        confidence = sum(line.confidence for line in lines) / len(lines) if lines else 0.0
        return OCRResult(text=text, lines=lines, confidence=confidence)
    except OCRUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise OCRError(f"OCR 识别失败: {type(exc).__name__}: {exc}") from exc


def recognize_image(image_bytes: bytes, *, mime: str = "image/png") -> OCRResult:
    """识别图片中的文字（默认本地 RapidOCR；可配独立 OCR 服务）。"""
    if not ocr_enabled():
        raise OCRUnavailableError("OCR 已通过 CQ_KB_OCR_ENABLED 关闭")
    if not image_bytes:
        return OCRResult()
    sem = _semaphore()
    with sem:
        if ocr_service_url():
            return _ocr_via_service(image_bytes, mime=mime)
        return _ocr_local(image_bytes)


def render_pdf_pages(
    pdf_bytes: bytes, pages: Iterable[int], *, dpi: int | None = None
) -> dict[int, bytes]:
    """把 PDF 指定页（0-based）渲染为 PNG 字节，供 OCR 使用；不修改原始 PDF。"""
    try:
        import pypdfium2 as pdfium
    except Exception as exc:  # noqa: BLE001
        raise OCRUnavailableError(
            "PDF 页面渲染不可用（请安装 pypdfium2）"
        ) from exc
    scale = float(dpi or ocr_dpi()) / 72.0
    out: dict[int, bytes] = {}
    document = pdfium.PdfDocument(pdf_bytes)
    try:
        for page_index in pages:
            if page_index < 0 or page_index >= len(document):
                continue
            page = document[page_index]
            bitmap = None
            try:
                bitmap = page.render(scale=scale)
                image = bitmap.to_pil()
                buffer = io.BytesIO()
                image.save(buffer, format="PNG")
                out[int(page_index)] = buffer.getvalue()
            finally:
                try:
                    if bitmap is not None:
                        bitmap.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    page.close()
                except Exception:  # noqa: BLE001
                    pass
    finally:
        try:
            document.close()
        except Exception:  # noqa: BLE001
            pass
    return out


def reset_ocr_engine() -> None:
    """测试/运维重置（释放本地 OCR 引擎单例）。"""
    global _ENGINE, _ENGINE_ERROR
    with _ENGINE_LOCK:
        _ENGINE = None
        _ENGINE_ERROR = ""


def classify_image_for_ocr(
    image_bytes: bytes,
    *,
    mime: str = "image/png",
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """WP11：DOCX 图片“疑似文字图片”筛选（低成本启发式，不调用 OCR）。

    返回 ``suspected``（是否值得 OCR）及指标/原因：
    - 尺寸过小（小于 min_width/min_height）→ 跳过；
    - 近似纯色/低对比（灰度标准差过低）→ 跳过；
    - 边缘密度过低（无明显笔画/线条）→ 跳过；
    - 其余视为疑似文字图片，允许 OCR。

    阈值来自解析运行时配置（``ocr_image_min_width`` 等，均可在系统设置/环境变量调整）。
    """
    from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings

    cfg = settings or parsing_settings.get_parsing_settings()
    min_w = int(cfg.get("ocr_image_min_width") or 80)
    min_h = int(cfg.get("ocr_image_min_height") or 40)
    min_edge_raw = cfg.get("ocr_image_min_edge_ratio", 0.0035)
    min_edge = float(0.0035 if min_edge_raw is None else min_edge_raw)
    try:
        from PIL import Image
        import numpy as np
        import io as _io

        img = Image.open(_io.BytesIO(image_bytes))
        width, height = img.size
        gray = np.asarray(img.convert("L"), dtype=np.float32)
    except Exception as exc:  # noqa: BLE001 - 图片损坏/无法解析时交给 OCR 侧记录失败或跳过
        return {
            "suspected": False, "reason": f"unreadable_image:{type(exc).__name__}",
            "width": 0, "height": 0, "std": 0.0, "edge_ratio": 0.0,
        }
    if width < min_w or height < min_h:
        return {
            "suspected": False, "reason": "too_small", "width": width, "height": height,
            "std": round(float(gray.std()), 2) if gray.size else 0.0, "edge_ratio": 0.0,
        }
    std = float(gray.std()) if gray.size else 0.0
    # 梯度近似：相邻像素差 > 25 视为边缘点（文字/线条通常带来较多局部高对比跳变）
    dx = np.abs(np.diff(gray, axis=1)) if gray.shape[1] > 1 else np.zeros((gray.shape[0], 0))
    dy = np.abs(np.diff(gray, axis=0)) if gray.shape[0] > 1 else np.zeros((0, gray.shape[1]))
    edge_count = int((dx > 25).sum() + (dy > 25).sum())
    total = max(1, dx.size + dy.size)
    edge_ratio = edge_count / total
    if std < 8.0:
        return {
            "suspected": False, "reason": "low_contrast", "width": width, "height": height,
            "std": round(std, 2), "edge_ratio": round(edge_ratio, 4),
        }
    if edge_ratio < min_edge:
        return {
            "suspected": False, "reason": "low_edge_density", "width": width, "height": height,
            "std": round(std, 2), "edge_ratio": round(edge_ratio, 4),
        }
    return {
        "suspected": True, "reason": "ok", "width": width, "height": height,
        "std": round(std, 2), "edge_ratio": round(edge_ratio, 4),
    }


__all__ = [
    "OCRError",
    "OCRLine",
    "OCRResult",
    "OCRUnavailableError",
    "classify_image_for_ocr",
    "ocr_available",
    "ocr_concurrency",
    "ocr_dpi",
    "ocr_enabled",
    "ocr_max_image_side",
    "ocr_status",
    "recognize_image",
    "render_pdf_pages",
    "reset_ocr_engine",
]
