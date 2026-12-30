"""Convert a black-and-white textbook figure SVG to a JPG for Word.

Prefer resvg-py（自带渲染器，不依赖系统 cairo，Windows/Linux 均可用）；
未安装时再回退 cairosvg。

Usage:
    python scripts/svg_to_jpg.py --input output/figure.svg --output output/figure.jpg
"""

from __future__ import annotations

import argparse
import re
from io import BytesIO
from pathlib import Path

from PIL import Image


def _normalize_svg(text: str) -> str:
    """兼容 Schemdraw 输出：pt 尺寸转像素、去掉无效占位 dasharray。"""
    def repl(match: re.Match[str]) -> str:
        height = float(match.group(1)) * 96.0 / 72.0
        width = float(match.group(2)) * 96.0 / 72.0
        view_box = match.group(3)
        return f'height="{height:.2f}" width="{width:.2f}" viewBox="{view_box}"'

    text = re.sub(
        r'height="([0-9.]+)pt"\s+width="([0-9.]+)pt"\s+viewBox="([^"]+)"',
        repl,
        text,
        count=1,
    )
    return text.replace("stroke-dasharray:-;", "").replace('stroke-dasharray="-"', "")


def _render_png(source: Path, width: int) -> bytes:
    text = _normalize_svg(source.read_text(encoding="utf-8"))
    errors: list[str] = []
    try:
        import resvg_py

        return resvg_py.svg_to_bytes(
            svg_string=text,
            background="#ffffff",
            width=width,
        )
    except Exception as exc:  # noqa: BLE001 - 回退 cairosvg
        errors.append(f"resvg-py: {exc}")
    try:
        import cairosvg

        return cairosvg.svg2png(
            bytestring=text.encode("utf-8"),
            output_width=width,
            background_color="#ffffff",
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cairosvg: {exc}")
    raise RuntimeError("SVG 转 PNG 失败：" + "; ".join(errors))


def convert(source: Path, target: Path, width: int, quality: int) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"SVG not found: {source}")
    if target.suffix.lower() not in {".jpg", ".jpeg"}:
        raise ValueError("target must be .jpg or .jpeg")

    target.parent.mkdir(parents=True, exist_ok=True)
    png_bytes = _render_png(source, width)
    with Image.open(BytesIO(png_bytes)) as image:
        rgb = Image.new("RGB", image.size, "white")
        if image.mode in {"RGBA", "LA"}:
            rgb.paste(image, mask=image.getchannel("A"))
        else:
            rgb.paste(image.convert("RGB"))
        rgb.save(target, "JPEG", quality=quality, optimize=True)
    print(target.resolve())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--width", type=int, default=1600)
    parser.add_argument("--quality", type=int, default=95)
    args = parser.parse_args()
    convert(args.input, args.output, args.width, args.quality)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
