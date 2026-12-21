"""Convert a black-and-white textbook figure SVG to a JPG for Word.

Cloud/Word workflow does not depend on a browser or CDN. The SVG must contain
all geometry and labels; Chinese labels render with an installed CJK font.

Usage:
    python scripts/svg_to_jpg.py --input output/figure.svg --output output/figure.jpg
"""

from __future__ import annotations

import argparse
from pathlib import Path

import cairosvg
from PIL import Image


def convert(source: Path, target: Path, width: int, quality: int) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"SVG not found: {source}")
    if target.suffix.lower() not in {".jpg", ".jpeg"}:
        raise ValueError("target must be .jpg or .jpeg")

    target.parent.mkdir(parents=True, exist_ok=True)
    png_path = target.with_suffix(".png")
    cairosvg.svg2png(
        url=str(source),
        write_to=str(png_path),
        output_width=width,
        background_color="#ffffff",
    )
    with Image.open(png_path) as image:
        rgb = Image.new("RGB", image.size, "white")
        if image.mode in {"RGBA", "LA"}:
            rgb.paste(image, mask=image.getchannel("A"))
        else:
            rgb.paste(image.convert("RGB"))
        rgb.save(target, "JPEG", quality=quality, optimize=True)
    png_path.unlink(missing_ok=True)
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
