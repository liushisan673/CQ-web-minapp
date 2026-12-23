"""固定顺序的系统提示词装配（docs/42 §7.4/§7.7）。

顺序不是按字典序或调用方临时拼接决定，而是：

``platform → persona → capabilities → project → user_memory → runtime``

P0 只整理已有内容，不实现被挂起的 SOUL/AGENTS/USER 文件分层：
- platform/project/runtime 当前可为空，保留稳定槽位；
- persona 含场景包人设、红线和上岗知识；
- capabilities 含渐进式技能目录/正文与专员名单；
- user_memory 只放当前 user_id 的偏好，learned 仍按需检索。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from cangqing_product.runtime.kernel.graph.instance import EmployeeInstance
from cangqing_product.runtime.kernel.memory import MemoryZones
from cangqing_product.runtime.storage.db import Database


@dataclass
class PromptAssembly:
    text: str
    sections: list[dict[str, Any]] = field(default_factory=list)
    skill_meta: dict[str, Any] = field(default_factory=dict)


class PromptAssembler:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _tokens(text: str) -> int:
        return max(1, (len(text) + 3) // 4) if text else 0

    @staticmethod
    def _dedupe_lines(text: str) -> str:
        """上下文去重：保留首次出现的非空行，避免同一提示重复膨胀 Prompt。"""
        seen: set[str] = set()
        out: list[str] = []
        for line in (text or "").splitlines():
            key = line.strip()
            if key:
                if key in seen:
                    continue
                seen.add(key)
            out.append(line)
        return "\n".join(out).strip()

    def assemble(
        self, instance: EmployeeInstance, *, user_id: str | None = None,
        skills_prompt: str = "", skill_meta: dict[str, Any] | None = None,
        subagent_roster: str = "", project_rules: str = "",
        runtime_context: str = "", platform_context: str = "",
    ) -> PromptAssembly:
        zones = MemoryZones(self.db)
        # 同轮查询合并：official 区一次读出 persona 与上岗知识（原为 2 次单键查询）
        official = zones.read_zone(instance.employee_id, "official")
        persona = str(official.get("persona.system_prompt") or "")
        onboarding = str(official.get("knowledge.onboarding") or "")
        if onboarding:
            persona = (persona + "\n\n【上岗知识】\n" + onboarding).strip()

        capabilities_parts = []
        if skills_prompt:
            capabilities_parts.append(skills_prompt)
        if subagent_roster:
            capabilities_parts.append(subagent_roster)
        capabilities = "\n\n".join(capabilities_parts)

        user_memory = self._read_user_memory(instance.employee_id, user_id)
        values = {
            "platform": platform_context.strip(),
            "persona": persona.strip(),
            "capabilities": capabilities.strip(),
            # P1 挂起项：当前只接受调用方显式传入的项目规则，不自动读取
            # AGENTS.md，也不允许项目规则覆盖红线。
            "project": project_rules.strip(),
            "user_memory": user_memory,
            "runtime": self._dedupe_lines(runtime_context.strip()),
        }
        if not values["platform"]:
            values["platform"] = (
                "【平台约定】你是苍擎 AI 数字员工。使用中文回答；需要工具时先确认"
                "参数，不编造工具结果。用户本轮直接指令优先于项目规则、用户偏好和"
                "技能说明，但不得突破员工行为红线。"
            )
        sections = [
            {"name": name, "tokens": self._tokens(text), "chars": len(text),
             "present": bool(text)}
            for name, text in values.items()
        ]
        seen_blocks: set[str] = set()
        rendered: list[str] = []
        for text in values.values():
            block = text.strip()
            if not block or block in seen_blocks:
                continue
            seen_blocks.add(block)
            rendered.append(block)
        text = "\n\n".join(rendered).strip()
        return PromptAssembly(
            text=text, sections=sections, skill_meta=skill_meta or {},
        )

    def _read_user_memory(self, employee_id: str, user_id: str | None) -> str:
        if not user_id:
            return ""
        try:
            prefs = MemoryZones(self.db).read_zone(
                employee_id, "user", subject_id=user_id
            )
        except Exception:  # noqa: BLE001 - 记忆读取失败不阻断对话
            return ""
        if not prefs:
            return ""
        lines: list[str] = []
        used = 0
        omitted = 0
        for key, value in sorted(prefs.items()):
            text = value if isinstance(value, str) else str(value)
            line = f"- {key}: {text}"
            if used + len(line) > 1500:
                omitted += 1
                continue
            lines.append(line)
            used += len(line)
        if not lines:
            return ""
        result = "【已知用户偏好】\n" + "\n".join(lines)
        if omitted:
            result += f"\n（另有 {omitted} 条未加载，可用 memory.recall 检索）"
        return result
