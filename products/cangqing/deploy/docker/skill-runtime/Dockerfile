FROM python:3.11-slim

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MPLBACKEND=Agg

# 系统依赖：SVG→JPG 转换（cairosvg）需要 cairo，中文标签需要 CJK 字体
RUN apt-get update \
    && apt-get install -y --no-install-recommends libcairo2 fontconfig fonts-wqy-zenhei \
    && rm -rf /var/lib/apt/lists/*

# 文档生成与绘图依赖（电路图使用 schemdraw，配图用 cairosvg 转 JPG）
RUN pip install -i https://mirrors.aliyun.com/pypi/simple \
        python-docx \
        python-pptx \
        openpyxl \
        pillow \
        schemdraw \
        matplotlib \
        cairosvg \
        lxml

# 让 matplotlib/schemdraw 使用 CJK 字体，避免中文标签变成方框
RUN printf 'font.family: sans-serif\nfont.sans-serif: WenQuanYi Zen Hei, DejaVu Sans\naxes.unicode_minus: False\n' \
        >> "$(python -c 'import os, matplotlib; print(os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "matplotlibrc"))')"

WORKDIR /skill
