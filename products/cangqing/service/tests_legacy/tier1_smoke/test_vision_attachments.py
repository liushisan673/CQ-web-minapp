"""G5a 图片附件 → 多模态消息内容（视觉模型）回归。"""

from __future__ import annotations

from types import SimpleNamespace

from cangqing_product.runtime.kernel.runner.executor import (
    _image_content_parts,
    _supports_vision,
)


def test_supports_vision_by_model_name():
    assert _supports_vision(SimpleNamespace(model="glm-4v-flash"))
    assert _supports_vision(SimpleNamespace(model="glm-4.5v"))
    assert _supports_vision(SimpleNamespace(model="qwen-vl-max"))
    assert not _supports_vision(SimpleNamespace(model="glm-4.5"))
    assert not _supports_vision(SimpleNamespace(model="glm-4.6"))
    assert not _supports_vision(SimpleNamespace(model="deepseek-flash"))


def test_vision_env_override(monkeypatch):
    monkeypatch.setenv("CQ_VISION_MODELS", "my-vision-model")
    assert _supports_vision(SimpleNamespace(model="my-vision-model"))
    assert not _supports_vision(SimpleNamespace(model="glm-4v-flash"))


def test_image_content_parts_encodes_local_image(tmp_path):
    image = tmp_path / "a.png"
    image.write_bytes(b"PNG-BYTES")
    parts = _image_content_parts(
        [{"name": "a.png", "mime_type": "image/png", "size": 9, "ref": str(image)}]
    )
    assert len(parts) == 1
    assert parts[0]["type"] == "image_url"
    assert parts[0]["image_url"]["url"].startswith("data:image/png;base64,")


def test_image_content_parts_skips_non_image_and_missing_file(tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"PDF")
    parts = _image_content_parts(
        [
            {"name": "a.pdf", "mime_type": "application/pdf", "ref": str(pdf)},
            {"name": "missing.png", "mime_type": "image/png", "ref": str(tmp_path / "no.png")},
        ]
    )
    assert parts == []
