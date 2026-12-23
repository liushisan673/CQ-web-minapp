"""项目会话内的办公文件工具：docx / xlsx / pptx（经 ChangeService 进入待审查变更）。"""

from __future__ import annotations

from io import BytesIO
from typing import Any

from cangqing_product.runtime.kernel.llm.base import ToolCall, ToolSpec
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.storage.db import Database

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _path(value: Any, default: str, suffix: str) -> str:
    path = str(value or default).replace("\\", "/").strip("/")
    if not path.lower().endswith(suffix):
        path += suffix
    return path


async def _write_docx(
    service: ChangeService, project_id: str, tc: ToolCall, ctx: ChangeContext,
) -> dict[str, Any]:
    from docx import Document
    from docx.shared import Pt

    title = str(tc.args.get("title") or "交付文档")
    content = str(tc.args.get("content") or "")
    doc = Document()
    doc.add_heading(title, 0)
    for raw in content.splitlines():
        line = raw.rstrip()
        if not line:
            continue
        if line.startswith("### "):
            doc.add_heading(line[4:], level=3)
        elif line.startswith("## "):
            doc.add_heading(line[3:], level=2)
        elif line.startswith("# "):
            doc.add_heading(line[2:], level=1)
        elif line.startswith("- "):
            doc.add_paragraph(line[2:], style="List Bullet")
        else:
            para = doc.add_paragraph(line)
            para.paragraph_format.space_after = Pt(4)
    buf = BytesIO()
    doc.save(buf)
    path = _path(tc.args.get("path"), "交付/文档.docx", ".docx")
    return service.stage_write(project_id, path, buf.getvalue(), DOCX_MIME, ctx)


async def _write_xlsx(
    service: ChangeService, project_id: str, tc: ToolCall, ctx: ChangeContext,
) -> dict[str, Any]:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    title = str(tc.args.get("title") or "Sheet1")
    rows = tc.args.get("rows") or []
    if not isinstance(rows, list) or not rows:
        return {"ok": False, "error": "rows 必须是非空二维数组"}
    wb = Workbook()
    ws = wb.active
    ws.title = title[:31] or "Sheet1"
    for row in rows:
        if not isinstance(row, list):
            row = [row]
        ws.append(row)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for column in ws.columns:
        width = max(len(str(cell.value or "")) for cell in column)
        ws.column_dimensions[column[0].column_letter].width = min(max(10, width + 2), 50)
    buf = BytesIO()
    wb.save(buf)
    path = _path(tc.args.get("path"), "交付/表格.xlsx", ".xlsx")
    return service.stage_write(project_id, path, buf.getvalue(), XLSX_MIME, ctx)


async def _write_pptx(
    service: ChangeService, project_id: str, tc: ToolCall, ctx: ChangeContext,
) -> dict[str, Any]:
    from pptx import Presentation

    title = str(tc.args.get("title") or "汇报")
    slides = tc.args.get("slides") or []
    if not isinstance(slides, list):
        return {"ok": False, "error": "slides 必须是数组"}
    prs = Presentation()
    cover = prs.slides.add_slide(prs.slide_layouts[0])
    cover.shapes.title.text = title
    cover.placeholders[1].text = str(tc.args.get("subtitle") or "")
    for item in slides:
        if not isinstance(item, dict):
            continue
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = str(item.get("title") or "")
        body = slide.placeholders[1]
        bullets = item.get("bullets") or []
        if not isinstance(bullets, list):
            bullets = [bullets]
        body.text = "\n".join(str(x) for x in bullets)
    buf = BytesIO()
    prs.save(buf)
    path = _path(tc.args.get("path"), "交付/汇报.pptx", ".pptx")
    return service.stage_write(project_id, path, buf.getvalue(), PPTX_MIME, ctx)


def build_office_tools(
    db: Database, project_id: str, *, change_context: Any | None = None,
) -> tuple[list[ToolSpec], dict[str, Any]]:
    store = ProjectStore(db)
    service = ChangeService(db, store=store)
    ctx = change_context or ChangeContext()
    specs = [
        ToolSpec(
            name="office.write_docx",
            description=(
                "在当前项目生成 Word 文档的待审查变更（接受后才写入正式文件）。"
                "path 为相对路径，content 支持 #/##/### 标题、- 列表和普通段落。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "如 交付/合同审查报告.docx"},
                    "title": {"type": "string", "description": "文档标题"},
                    "content": {"type": "string", "description": "Markdown 风格正文"},
                },
                "required": ["title", "content"],
            },
        ),
        ToolSpec(
            name="office.write_xlsx",
            description="在当前项目生成 Excel 表格的待审查变更（接受后才写入正式文件）。rows 为二维数组，第一行作为表头。",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "如 交付/清单.xlsx"},
                    "title": {"type": "string", "description": "工作表名"},
                    "rows": {"type": "array", "items": {"type": "array", "items": {}}},
                },
                "required": ["rows"],
            },
        ),
        ToolSpec(
            name="office.write_pptx",
            description="在当前项目生成 PPT 的待审查变更（接受后才写入正式文件）。slides 为 [{title,bullets}] 数组。",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "如 交付/汇报.pptx"},
                    "title": {"type": "string", "description": "封面标题"},
                    "subtitle": {"type": "string"},
                    "slides": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["title", "slides"],
            },
        ),
    ]

    async def _guard(coro) -> Any:
        try:
            return await coro
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ in ("ChangeError", "ProjectError"):
                return {"ok": False, "error": str(exc)}
            raise

    async def docx(tc: ToolCall) -> Any:
        return await _guard(_write_docx(service, project_id, tc, ctx))

    async def xlsx(tc: ToolCall) -> Any:
        return await _guard(_write_xlsx(service, project_id, tc, ctx))

    async def pptx(tc: ToolCall) -> Any:
        return await _guard(_write_pptx(service, project_id, tc, ctx))

    return specs, {"office.write_docx": docx, "office.write_xlsx": xlsx, "office.write_pptx": pptx}
