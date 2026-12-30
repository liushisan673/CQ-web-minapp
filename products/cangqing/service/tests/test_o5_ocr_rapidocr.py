"""O5 RapidOCR（ONNXRuntime CPU）集成补全测试：
- 配置默认值/环境变量覆盖（PDF 低文本页阈值、OCR DPI、最长边限制、DOCX 图片 OCR 默认关闭）
- 输入图片最长边缩放（控制内存/耗时）与 OCR 开关
- PDF 仅低文本/扫描页触发 OCR（原生文本页不 OCR）
- DOCX 内嵌图片默认不 OCR，显式开启后按疑似文字筛选/OCR 并写入 figure 内容
"""

from __future__ import annotations

import io

import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image, ImageDraw

from cangqing_product.runtime.kernel.knowledge.parsing import engine as engine_mod
from cangqing_product.runtime.kernel.knowledge.parsing import ocr as ocr_mod
from cangqing_product.runtime.kernel.knowledge.parsing import settings as parsing_settings
from cangqing_product.runtime.kernel.knowledge.parsing.structured import StructuredBlock
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'o5_ocr.db'}")
    monkeypatch.setenv("CQ_PRODUCT_TENANT", "default")
    for key in (
        "CQ_KB_OCR_ENABLED", "CQ_KB_OCR_IMAGES", "CQ_KB_OCR_SUSPECTED_FILTER",
        "CQ_KB_PDF_ENGINE", "CQ_KB_PDF_NATIVE_MIN_CHARS", "CQ_KB_OCR_DPI",
        "CQ_KB_OCR_MAX_IMAGE_SIDE", "CQ_MINERU_SERVICE_URL", "CQ_MINERU_CMD",
    ):
        monkeypatch.delenv(key, raising=False)
    db = Database()
    db.init()
    yield db
    db.close()


def _png(size=(800, 600)) -> bytes:
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    for i in range(0, size[0], 20):
        draw.line([(i, 0), (i, size[1])], fill="black", width=2)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def test_ocr_defaults_env_override_and_status(env, monkeypatch):
    cfg = parsing_settings.get_parsing_settings(env)
    assert cfg["ocr_images_enabled"] is False
    assert cfg["ocr_page_min_chars"] == 30
    assert cfg["ocr_dpi"] == 160
    assert cfg["ocr_max_image_side"] == 2000
    assert engine_mod.ocr_images_enabled() is False
    assert engine_mod.pdf_native_min_chars() == 30

    monkeypatch.setenv("CQ_KB_OCR_IMAGES", "1")
    monkeypatch.setenv("CQ_KB_PDF_NATIVE_MIN_CHARS", "45")
    monkeypatch.setenv("CQ_KB_OCR_DPI", "200")
    monkeypatch.setenv("CQ_KB_OCR_MAX_IMAGE_SIDE", "900")
    cfg2 = parsing_settings.get_parsing_settings(env)
    assert cfg2["ocr_images_enabled"] is True
    assert cfg2["ocr_page_min_chars"] == 45
    assert cfg2["ocr_dpi"] == 200
    assert cfg2["ocr_max_image_side"] == 900
    assert ocr_mod.ocr_dpi() == 200
    assert ocr_mod.ocr_max_image_side() == 900
    status = ocr_mod.ocr_status()
    assert status["engine"] == "rapidocr_onnxruntime"
    assert status["enabled"] is True
    assert status["max_image_side"] == 900
    assert status["available"] is True  # 测试环境已安装 rapidocr-onnxruntime


def test_ocr_disabled_and_image_side_resize(env, monkeypatch):
    monkeypatch.setenv("CQ_KB_OCR_ENABLED", "0")
    assert ocr_mod.ocr_enabled() is False
    with pytest.raises(ocr_mod.OCRUnavailableError):
        ocr_mod.recognize_image(_png((120, 80)))
    monkeypatch.setenv("CQ_KB_OCR_ENABLED", "1")
    assert ocr_mod.ocr_enabled() is True

    seen: dict[str, tuple[int, ...]] = {}

    class _FakeRapid:
        def __call__(self, array):
            seen["shape"] = tuple(array.shape)
            return (
                [[[[0, 0], [10, 0], [10, 10], [0, 10]], "测试文字", 0.93]],
                0.01,
            )

    monkeypatch.setenv("CQ_KB_OCR_MAX_IMAGE_SIDE", "512")
    monkeypatch.setattr(ocr_mod, "_ENGINE", _FakeRapid())
    result = ocr_mod.recognize_image(_png((1200, 800)))
    assert result.text == "测试文字"
    assert result.lines and result.lines[0].confidence == 0.93
    height, width = seen["shape"][0], seen["shape"][1]
    assert max(width, height) <= 512


def test_pdf_only_low_text_pages_trigger_ocr(env, monkeypatch):
    from cangqing_product.runtime.kernel.knowledge.parsing.ocr import OCRLine, OCRResult

    monkeypatch.setenv("CQ_KB_PDF_ENGINE", "auto")
    native_block = StructuredBlock(
        block_id="p1", block_type="paragraph", content="第一页原生文本内容",
        page_number=1, chapter_path="", reading_order=1, parser_name="pypdf",
        parser_version="pypdf", extra={"locator": "p.1"},
    )
    monkeypatch.setattr(
        engine_mod, "_parse_pdf_native_blocks",
        lambda raw: ([native_block], 2, ["第一页原生文本内容" * 8, ""], [1]),
    )
    rendered_pages: list[list[int]] = []
    monkeypatch.setattr(
        ocr_mod, "render_pdf_pages",
        lambda raw, pages, dpi=None: (rendered_pages.append(list(pages)) or {1: b"png"}),
    )
    recognize_calls: list[bytes] = []

    def _fake_recognize(image_bytes, mime="image/png"):
        recognize_calls.append(image_bytes)
        return OCRResult(
            text="第二页扫描OCR文本",
            lines=[OCRLine(text="第二页扫描OCR文本", confidence=0.9, bbox=[0, 0, 100, 20])],
            confidence=0.9,
        )

    monkeypatch.setattr(ocr_mod, "recognize_image", _fake_recognize)
    monkeypatch.setattr(ocr_mod, "ocr_available", lambda: True)

    doc = engine_mod.parse_structured("scan.pdf", b"%PDF-1.4 demo")
    assert rendered_pages == [[1]]
    assert len(recognize_calls) == 1
    contents = "\n".join(b.content for b in doc.blocks)
    assert "第一页原生文本内容" in contents
    assert "第二页扫描OCR文本" in contents
    assert doc.parser_name == "pypdf+rapidocr"
    assert doc.metadata["ocr_pages"] == 1
    assert doc.metadata["ocr_succeeded_pages"] == 1


def test_docx_embedded_image_ocr_default_off_and_opt_in(env, monkeypatch):
    from cangqing_product.runtime.kernel.knowledge.parsing.ocr import OCRResult

    document = Document()
    document.add_paragraph("正文段落")
    document.add_picture(io.BytesIO(_png((320, 160))), width=Inches(1.2))
    buf = io.BytesIO()
    document.save(buf)
    raw = buf.getvalue()

    calls: list[bytes] = []
    monkeypatch.setattr(ocr_mod, "ocr_available", lambda: True)
    monkeypatch.setattr(
        ocr_mod, "recognize_image",
        lambda image_bytes, mime="image/png": (
            calls.append(image_bytes) or OCRResult(text="图片内文字", confidence=0.88)
        ),
    )
    doc_default = engine_mod.parse_structured("book.docx", raw)
    assert calls == []
    assert any(b.block_type == "figure" for b in doc_default.blocks)

    monkeypatch.setenv("CQ_KB_OCR_IMAGES", "1")
    monkeypatch.setenv("CQ_KB_OCR_SUSPECTED_FILTER", "0")
    doc_optin = engine_mod.parse_structured("book.docx", raw)
    assert len(calls) >= 1
    assert any("图片内文字" in b.content for b in doc_optin.blocks)
