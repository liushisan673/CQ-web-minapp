#!/usr/bin/env python3
"""
Render a Schemdraw circuit script to an image file.

Usage:
    python render_circuit.py input.py output.svg
    python render_circuit.py input.py output.jpg
    python render_circuit.py input.py output.png

The script executes the input Python file which should contain Schemdraw code.
If the input file doesn't explicitly save the drawing, this script will
capture and save it to the specified output path. 输出 JPG/PNG 时先用 Schemdraw
SVG 后端绘制（避免沙箱内 matplotlib/ctypes 动态库限制），再转成 1600px 宽位图。
"""

import sys
import os
import re
import importlib.util
from pathlib import Path

# Set non-interactive backend before importing matplotlib
os.environ['MPLBACKEND'] = 'Agg'


def _load_sibling(module_name: str, filename: str):
    script_dir = Path(__file__).resolve().parent
    target = script_dir / filename
    spec = importlib.util.spec_from_file_location(module_name, target)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载同目录脚本: {target}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _convert_svg(svg_path: Path, output_path: Path) -> None:
    converter = _load_sibling("svg_to_jpg_runtime", "svg_to_jpg.py")
    suffix = output_path.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        converter.convert(svg_path, output_path, 1600, 95)
        return
    if suffix == ".png":
        from io import BytesIO

        from PIL import Image

        png_bytes = converter._render_png(svg_path, 1600)
        with Image.open(BytesIO(png_bytes)) as image:
            image.save(output_path, "PNG", optimize=True)
        print(output_path.resolve())
        return
    raise ValueError(f"不支持的输出格式: {suffix}")


def render_circuit(input_path: str, output_path: str) -> None:
    """
    Execute a Schemdraw script and save the output to the specified path.

    Args:
        input_path: Path to the Python file containing Schemdraw code
        output_path: Path where the rendered image should be saved
    """
    input_path = Path(input_path)
    output_path = Path(output_path)
    if not input_path.exists():
        print(f"Error: Input file not found: {input_path}")
        sys.exit(1)

    raw_suffix = output_path.suffix.lower()
    output_format = raw_suffix.lstrip('.')
    if output_format not in ('svg', 'png', 'pdf', 'jpg', 'jpeg'):
        print(f"Warning: Unknown format '{output_format}', defaulting to SVG")
        output_format = 'svg'
        output_path = output_path.with_suffix('.svg')

    raster = output_format in ('png', 'jpg', 'jpeg')
    # Schemdraw SVG 后端先保存 SVG；位图再经 svg_to_jpg 以 1600px 转换。
    svg_target = (
        output_path.with_name(f".{output_path.stem}.render.svg")
        if raster else output_path
    )
    # Windows 路径含反斜杠（如 \U），写入 exec 源码前必须转成正斜杠并加引号，
    # 否则 .save('C:\Users\...') 会被 Python 当成 unicode 转义而报错。
    save_literal = repr(str(svg_target).replace("\\", "/"))

    script_content = input_path.read_text(encoding="utf-8")
    has_save = '.save(' in script_content

    if has_save:
        # 用函数替换避免 Windows 路径反斜杠被当作正则转义（bad escape \p）。
        script_content = re.sub(
            r'\.save\([\'"][^\'"]+[\'"]\)',
            lambda _match: f".save({save_literal})",
            script_content,
        )
    else:
        lines = script_content.split('\n')
        modified_lines = []
        indent_level = None
        var_name = ""

        for line in lines:
            modified_lines.append(line)
            if 'schemdraw.Drawing()' in line and 'with' in line:
                match = re.search(r'as\s+(\w+)', line)
                if match:
                    var_name = match.group(1)
                    indent_level = len(line) - len(line.lstrip()) + 4

        if indent_level is not None:
            indent = ' ' * indent_level
            modified_lines.append(f"{indent}{var_name}.save({save_literal})")

        script_content = '\n'.join(modified_lines)

    spec = importlib.util.spec_from_loader("circuit_script", loader=None)
    module = importlib.util.module_from_spec(spec)

    original_dir = os.getcwd()
    os.chdir(input_path.parent)
    try:
        # 无界面渲染：Schemdraw 默认 show=True，退出 with 时会调用 fig.show()
        # 尝试 os.startfile 打开图，在隔离沙箱中会被拒绝；这里统一关闭自动展示。
        try:
            import schemdraw

            _OrigDrawing = schemdraw.Drawing

            class _RenderDrawing(_OrigDrawing):
                def __init__(self, *args, **kwargs):
                    kwargs.setdefault("show", False)
                    super().__init__(*args, **kwargs)

            schemdraw.Drawing = _RenderDrawing
        except Exception:  # noqa: BLE001 - 非 schemdraw 脚本（如 Pillow 自绘）照常执行
            pass
        exec(script_content, module.__dict__)
        if raster:
            if svg_target.is_file():
                _convert_svg(svg_target, output_path)
                try:
                    svg_target.unlink()
                except OSError:
                    pass
            elif not output_path.is_file():
                raise FileNotFoundError(f"未生成电路图: {output_path}")
        print(f"Circuit rendered successfully: {output_path}")
    except Exception as e:
        print(f"Error rendering circuit: {e}")
        sys.exit(1)
    finally:
        os.chdir(original_dir)
        if raster and svg_target.is_file():
            try:
                svg_target.unlink()
            except OSError:
                pass


def main():
    if len(sys.argv) < 3:
        print("Usage: python render_circuit.py input.py output.svg")
        print("")
        print("Arguments:")
        print("  input.py   - Python file containing Schemdraw code")
        print("  output.svg - Output image file (svg, png, jpg supported)")
        sys.exit(1)

    input_path = sys.argv[1]
    output_path = sys.argv[2]

    render_circuit(input_path, output_path)


if __name__ == "__main__":
    main()
