"""内置办公文件输出技能。"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.kernel.skills.store import SkillError, SkillStore

OFFICE_SKILL_NAME = "办公文件输出（Word/Excel/PPT）"

OFFICE_SKILL_INSTRUCTION = """# 办公文件输出

## 适用

用户需要 Word、Excel、PPT、报告、清单、汇报材料等可交付文件时。

## 工具

- `office.write_docx`：生成 `.docx`，path 如 `交付/报告.docx`，content 支持 `#/##/###` 标题、`-` 列表。
- `office.write_xlsx`：生成 `.xlsx`，rows 为二维数组，第一行是表头。
- `office.write_pptx`：生成 `.pptx`，slides 为 `[{title, bullets}]`。

## 规则

1. 优先直接生成文件到项目工作区 `交付/` 目录，不要把大段正文只贴在聊天里。
2. 生成后返回文件相对路径和大小，并提示用户到「项目文件」下载。
3. 内容必须来自用户材料或可核实信息；无法核实的标注“待核实”。
4. Word 默认用 `office.write_docx`；表格用 `office.write_xlsx`；汇报用 `office.write_pptx`。
5. 文件名包含业务含义，不覆盖用户已有文件。
"""


def install_office_skill(store: SkillStore, employee_id: str, actor: str = "admin") -> dict[str, Any]:
    existing = next((s for s in store.list(employee_id) if s["name"] == OFFICE_SKILL_NAME), None)
    if existing:
        return existing
    return store.create(
        employee_id, name=OFFICE_SKILL_NAME, description="生成 Word / Excel / PPT 项目文件",
        instruction=OFFICE_SKILL_INSTRUCTION, scope="custom",
        source="builtin:office", actor=actor,
    )
