"""Build a Word exam paper with native, editable OMML formulas.

Input JSON:
{
  "title": "初中物理组稿",
  "questions": [
    {
      "type": "choice",
      "difficulty": 0.85,
      "stem": "... $\\frac{m}{V}$ ...",
      "options": ["...", "...", "...", "..."],
      "answer": "B",
      "solution": "... $\\rho=\\frac{m}{V}$ ..."
    }
  ]
}

Formula syntax is a deliberately small LaTeX subset: \\frac, \\sqrt,
^{...}, _{...}, \\text{...}, common Greek letters and symbols.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt

M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "Delta": "Δ",
    "epsilon": "ε", "theta": "θ", "lambda": "λ", "mu": "μ", "pi": "π",
    "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "φ", "omega": "ω",
    "Omega": "Ω", "eta": "η", "nu": "ν", "xi": "ξ", "zeta": "ζ",
}
SYMBOLS = {
    "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓",
    "approx": "≈", "le": "≤", "ge": "≥", "ne": "≠", "infty": "∞",
    "degree": "°", "circ": "°", "rightarrow": "→", "leftarrow": "←",
}
SECTION_TITLES = {
    "choice": "一、选择题",
    "fill": "二、填空题",
    "calculation": "三、计算题",
    "experiment": "四、实验题",
    "comprehensive": "综合题",
}


def _run(text: str, *, normal: bool = False) -> str:
    text = html.escape(text, quote=False)
    rpr = '<m:rPr><m:nor/></m:rPr>' if normal else ""
    return f'<m:r>{rpr}<m:t xml:space="preserve">{text}</m:t></m:r>'


class FormulaParser:
    def __init__(self, source: str) -> None:
        self.source = source
        self.pos = 0

    def parse(self) -> str:
        parts = self._sequence(None)
        return "".join(parts)

    def _peek(self) -> str:
        return self.source[self.pos] if self.pos < len(self.source) else ""

    def _read_group(self) -> list[str]:
        if self._peek() != "{":
            ch = self._peek()
            if not ch:
                raise ValueError("formula ended while reading group")
            self.pos += 1
            return [_run(ch)]
        self.pos += 1
        parts = self._sequence("}")
        if self._peek() != "}":
            raise ValueError("missing closing brace in formula")
        self.pos += 1
        return parts

    def _sequence(self, stop: str | None) -> list[str]:
        parts: list[str] = []
        while self.pos < len(self.source):
            ch = self._peek()
            if stop is not None and ch == stop:
                break
            if ch == "\\":
                self.pos += 1
                name = ""
                while self._peek().isalpha():
                    name += self._peek()
                    self.pos += 1
                if name == "frac":
                    num = self._read_group()
                    den = self._read_group()
                    parts.append(
                        "<m:f><m:num>" + "".join(num) + "</m:num><m:den>"
                        + "".join(den) + "</m:den></m:f>"
                    )
                elif name == "sqrt":
                    body = self._read_group()
                    parts.append(
                        '<m:rad><m:radPr><m:degHide m:val="1"/></m:radPr><m:deg/>'
                        "<m:e>" + "".join(body) + "</m:e></m:rad>"
                    )
                elif name == "text":
                    body = self._read_group()
                    parts.append(_run(_join_raw(self.source, body), normal=True))
                elif name == "":
                    if self._peek() == " ":
                        self.pos += 1
                        parts.append(_run(" "))
                    else:
                        parts.append(_run("\\"))
                elif name in {"quad", "qquad"}:
                    parts.append(_run(" "))
                elif name in GREEK:
                    parts.append(_run(GREEK[name]))
                elif name in SYMBOLS:
                    parts.append(_run(SYMBOLS[name]))
                elif name in {"left", "right"}:
                    continue
                else:
                    parts.append(_run("\\" + name))
            elif ch == "{":
                parts.extend(self._read_group())
            elif ch in "^_":
                self.pos += 1
                body = self._read_group()
                base = parts.pop() if parts else _run("")
                tag = "sSup" if ch == "^" else "sSub"
                slot = "sup" if ch == "^" else "sub"
                parts.append(
                    f"<m:{tag}><m:e>{base}</m:e><m:{slot}>"
                    + "".join(body) + f"</m:{slot}></m:{tag}>"
                )
            else:
                start = self.pos
                while self.pos < len(self.source) and self.source[self.pos] not in "\\{}^_$":
                    self.pos += 1
                if self.pos == start:
                    self.pos += 1
                parts.append(_run(self.source[start:self.pos]))
        return parts


def _join_raw(source: str, parts: list[str]) -> str:
    # Formula text groups are expected to be literal text; joining is enough
    # for the small text fragments used in physics equations.
    return "".join(re.findall(r"<m:t[^>]*>(.*?)</m:t>", "".join(parts)))


def formula_xml(formula: str) -> str:
    body = FormulaParser(formula).parse()
    return f'<m:oMath {nsdecls("m", "w")}>{body}</m:oMath>'


def add_rich_text(paragraph, text: str) -> None:
    pattern = re.compile(r"\$(.+?)\$", re.DOTALL)
    cursor = 0
    for match in pattern.finditer(text):
        if match.start() > cursor:
            paragraph.add_run(text[cursor:match.start()])
        paragraph._p.append(parse_xml(formula_xml(match.group(1).strip())))
        cursor = match.end()
    if cursor < len(text):
        paragraph.add_run(text[cursor:])


def set_run_font(run, *, size: float = 10.5, bold: bool = False) -> None:
    run.font.name = "宋体"
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    run.font.size = Pt(size)
    run.bold = bold


def _clear_body(doc: Document) -> None:
    body = doc.element.body
    for child in list(body):
        if child.tag == qn("w:sectPr"):
            continue
        body.remove(child)


def _paragraph(doc: Document, text: str = "", *, bold: bool = False, indent: bool = False):
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(2)
    if indent:
        paragraph.paragraph_format.first_line_indent = Pt(21)
    add_rich_text(paragraph, text)
    for run in paragraph.runs:
        set_run_font(run, bold=bold)
    return paragraph


def _label_paragraph(doc: Document, label: str, text: str) -> None:
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(2)
    run = paragraph.add_run(label)
    set_run_font(run, bold=True)
    add_rich_text(paragraph, text)
    for run in paragraph.runs[1:]:
        set_run_font(run)


def _add_figure(doc: Document, image_path: Path, width_cm: float = 13.0) -> None:
    if not image_path.is_file():
        raise FileNotFoundError(f"figure not found: {image_path}")
    if image_path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        raise ValueError(f"unsupported figure format: {image_path.suffix}")
    paragraph = doc.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.space_before = Pt(4)
    paragraph.paragraph_format.space_after = Pt(6)
    run = paragraph.add_run()
    run.add_picture(str(image_path), width=Cm(max(5.0, min(float(width_cm), 15.0))))


def _session_output_path(output: Path) -> Path:
    session_id = os.environ.get("NANOBOT_SESSION_ID", "").strip()
    if session_id and output.parent.name == "output":
        return output.parent / session_id / output.name
    return output


def _resolve_figure_path(value: Any, base_dir: Path | None) -> Path:
    raw_figure = str(value).replace("\\", "/")
    if raw_figure.startswith("/work/"):
        image_path = Path.cwd() / raw_figure[len("/work/"):]
    else:
        image_path = Path(str(value)).expanduser()
    if not image_path.is_absolute():
        roots = [Path.cwd()]
        if base_dir is not None:
            roots.append(base_dir)
        image_path = next(
            (root / image_path for root in roots if (root / image_path).is_file()),
            roots[0] / image_path,
        )
    return image_path


def _question_figures(question: dict[str, Any]) -> list[tuple[str, float]]:
    """支持单图 ``figure`` 与多图 ``figures``（如课本插图 + 电路简笔图同题）。"""
    entries: list[Any] = []
    figure = question.get("figure")
    if isinstance(figure, (list, tuple)):
        entries.extend(figure)
    elif figure:
        entries.append(figure)
    figures = question.get("figures")
    if isinstance(figures, (list, tuple)):
        entries.extend(figures)
    elif figures:
        entries.append(figures)
    default_width = float(question.get("figureWidth") or 13.0)
    result: list[tuple[str, float]] = []
    for entry in entries:
        if isinstance(entry, dict):
            raw_path = str(entry.get("path") or entry.get("figure") or "").strip()
            try:
                width = float(entry.get("width") or entry.get("figureWidth") or default_width)
            except (TypeError, ValueError):
                width = default_width
        else:
            raw_path = str(entry or "").strip()
            width = default_width
        if raw_path:
            result.append((raw_path, width))
    return result[:6]


def build(data: dict[str, Any], output: Path, template: Path | None, base_dir: Path | None = None) -> None:
    doc = Document(template) if template and template.exists() else Document()
    _clear_body(doc)
    if doc.paragraphs:
        # Clear any placeholder paragraph left by the template body cleanup.
        for paragraph in list(doc.paragraphs):
            paragraph._element.getparent().remove(paragraph._element)

    title = str(data.get("title") or "").strip()
    if title:
        paragraph = doc.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = paragraph.add_run(title)
        set_run_font(run, size=15, bold=True)

    questions = data.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ValueError("questions must be a non-empty list")

    current_type: str | None = None
    for question in questions:
        if not isinstance(question, dict):
            raise ValueError("each question must be an object")
        qtype = str(question.get("type") or "choice")
        if qtype not in SECTION_TITLES:
            raise ValueError(f"unsupported question type: {qtype}")
        if qtype != current_type:
            if current_type is not None:
                doc.add_paragraph()
            heading = doc.add_paragraph()
            run = heading.add_run(SECTION_TITLES[qtype])
            set_run_font(run, size=12, bold=True)
            current_type = qtype

        number = question.get("number")
        difficulty = question.get("difficulty")
        prefix = f"{number}." if number is not None else ""
        if difficulty is not None:
            prefix += f"（难度系数：{float(difficulty):.2f}）"
        stem = prefix + str(question.get("stem") or "")
        _paragraph(doc, stem)

        for figure_value, figure_width in _question_figures(question):
            _add_figure(doc, _resolve_figure_path(figure_value, base_dir), figure_width)

        options = question.get("options")
        if qtype == "choice":
            if not isinstance(options, list) or len(options) != 4:
                raise ValueError("choice questions require exactly four options")
            for index, option in enumerate(options):
                _paragraph(doc, f"{'ABCD'[index]}．{option}")

        _label_paragraph(doc, "【答案】", str(question.get("answer") or ""))
        _label_paragraph(doc, "【解答】解：", str(question.get("solution") or ""))

    output.parent.mkdir(parents=True, exist_ok=True)
    doc.save(output)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--template", type=Path, default=None)
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8-sig"))
    output = _session_output_path(args.output)
    build(data, output, args.template, base_dir=args.input.parent)
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
