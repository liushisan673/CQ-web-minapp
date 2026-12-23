"""按需多智能体计划器（docs/42 §13）。

职责：读取本轮文本与项目能力卡，判断是否需要多阶段协作，输出并校验
阶段计划；模型超时、JSON 解析失败、置信度不足或任一硬校验不通过，
一律回退单执行者，不重试、不猜测。

设计约束：
- 不写行业规则：分工只依据能力卡（职责/技能/工具）与阶段依赖；
- 默认单执行者：只有真正可拆成多阶段且分属不同员工职责时才协作；
- 计划即约束：校验通过的计划由 runner 注入主智能体系统提示。
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from cangqing_product.runtime.kernel.llm.base import ChatModel
from cangqing_product.runtime.observability.metrics import (
    record_planning_model_call,
    record_planning_outcome,
    record_usage,
)

#: 计划最低置信度；低于阈值直接回退单执行者。
MIN_CONFIDENCE = 0.7

#: 计划器模型超时（秒）；超时按失败处理。
PLAN_TIMEOUT_ENV = "CQ_PLAN_TIMEOUT"
DEFAULT_PLAN_TIMEOUT = 5.0

#: 阶段数上限（docs/42 §13.3）。
MAX_STAGES = 4

#: 短指令且无多阶段连接词时，跳过计划器调用（廉价先验，不决定分工）。
SHORT_INSTRUCTION_MAX = 12
MULTI_STAGE_HINTS = (
    "然后", "之后", "接着", "再", "并", "最后", "逐步", "分别", "同时", "先",
)


class PlanError(Exception):
    """计划校验失败（调用方据此退回单执行者并记录原因）。"""


def _strip_json(raw: str) -> str:
    value = (raw or "").strip()
    if value.startswith("```"):
        value = value.strip("`").removeprefix("json").strip()
    return value


def has_multi_stage_intent(text: str) -> bool:
    """轻量门控：仅明确出现多阶段/协作连接词才考虑规划模型调用。"""
    value = (text or "").strip()
    if not value:
        return False
    return any(hint in value for hint in MULTI_STAGE_HINTS)


def plan_gate(
    text: str,
    *,
    member_count: int,
    explicit: bool = False,
) -> bool:
    """轻量门控前置（P0-D §8.3）：不构建能力卡、不调模型。"""
    if explicit:
        return True
    if int(member_count or 0) < 2:
        return False
    return has_multi_stage_intent(text)


def should_plan(text: str, cards: list[dict[str, Any]], *, explicit: bool = False) -> bool:
    """触发门控：避免每轮都调计划器（docs/42 §13.3 / docs/88 §8.3）。

    - 显式触发（@/团队开关/明确协作语句）→ 必跑；
    - 可调用员工不足 2 人 → 单执行；
    - 简单问候/简单问答（无多阶段连接词）→ 单执行；
    - 其余交给计划器判断（它仍可能返回 ``needs_collaboration=false``）。
    """
    if explicit:
        return True
    if len(cards) < 2:
        return False
    return has_multi_stage_intent(text)


def _has_cycle(stages: list[dict[str, Any]]) -> bool:
    """依赖图环检测（0=未访问 / 1=访问中 / 2=已完成）。"""
    state = [0] * len(stages)

    def visit(index: int) -> bool:
        if state[index] == 1:
            return True
        if state[index] == 2:
            return False
        state[index] = 1
        for dep in stages[index].get("depends_on", []):
            if visit(dep):
                return True
        state[index] = 2
        return False

    return any(visit(i) for i in range(len(stages)))


def validate_plan(
    plan: Any, cards: list[dict[str, Any]], *, primary_id: str = ""
) -> tuple[bool, str]:
    """计划硬校验（docs/42 §13.3）；返回 (是否通过, 失败原因)。"""
    if not isinstance(plan, dict):
        return False, "计划不是 JSON 对象"
    if not plan.get("needs_collaboration"):
        return False, "模型判定无需协作"
    stages = plan.get("stages")
    if not isinstance(stages, list) or not (2 <= len(stages) <= MAX_STAGES):
        return False, f"阶段数必须在 2-{MAX_STAGES} 之间"
    by_id = {str(c["employee_id"]): c for c in cards}
    used: set[str] = set()
    for index, stage in enumerate(stages):
        if not isinstance(stage, dict):
            return False, f"阶段 {index} 不是对象"
        goal = str(stage.get("goal") or "").strip()
        if not goal:
            return False, f"阶段 {index} 缺少目标描述"
        emp_id = str(stage.get("employee_id") or "")
        if emp_id not in by_id:
            return False, f"阶段 {index} 使用了不在名单内的员工: {emp_id or '空'}"
        used.add(emp_id)
        depends_on = stage.get("depends_on") or []
        if not isinstance(depends_on, list):
            return False, f"阶段 {index} 的 depends_on 必须是数组"
        for dep in depends_on:
            if isinstance(dep, bool) or not isinstance(dep, int):
                return False, f"阶段 {index} 的依赖必须是整数下标"
            if dep < 0 or dep >= len(stages):
                return False, f"阶段 {index} 的依赖越界: {dep}"
            if dep == index:
                return False, f"阶段 {index} 不能依赖自己"
        required = stage.get("required_tools") or []
        if not isinstance(required, list):
            return False, f"阶段 {index} 的 required_tools 必须是数组"
        available = set(str(t) for t in (by_id[emp_id].get("tools") or []))
        missing = [str(t) for t in required if str(t) not in available]
        if missing:
            return False, f"阶段 {index} 所需工具不在 {emp_id} 白名单: {', '.join(missing)}"
    if len(used) < 2:
        return False, "协作计划至少需要 2 名不同员工"
    if primary_id and not any(emp_id != primary_id for emp_id in used):
        return False, "协作计划至少需要 1 名非主员工参与"
    if _has_cycle(stages):
        return False, "阶段依赖存在环"
    return True, ""


def render_plan_prompt(plan: dict[str, Any], *, primary_id: str = "") -> str:
    """把校验通过的计划转成本轮系统提示硬约束（docs/42 §13.4）。"""
    lines = ["【本轮任务计划（必须遵循）】"]
    stages = plan.get("stages") or []
    for index, stage in enumerate(stages, 1):
        goal = str(stage.get("goal") or "").strip()
        emp_id = str(stage.get("employee_id") or "")
        deps = stage.get("depends_on") or []
        dep_hint = ""
        if deps:
            names = "、".join(f"阶段{d + 1}" for d in deps)
            dep_hint = f"（输入使用{names}的结论）"
        if primary_id and emp_id == primary_id:
            lines.append(f"{index}. 阶段{index}：{goal} → 由你自己完成{dep_hint}。")
        else:
            lines.append(
                f"{index}. 阶段{index}：{goal} → 必须调用 spawn_subagent({emp_id}) 完成，"
                f"禁止自己替代{dep_hint}。"
            )
    lines.append("如果某阶段委派失败或缺工具，才允许降级自己处理，并在回复中说明原因。")
    return "\n".join(lines)


def _build_prompt(text: str, cards: list[dict[str, Any]], primary_id: str) -> str:
    lines = []
    for card in cards:
        skills = "、".join(str(s) for s in (card.get("skills") or [])[:6]) or "无"
        tools = "、".join(str(t) for t in (card.get("tools") or [])[:12]) or "无"
        marker = "（主员工）" if card.get("is_primary") else ""
        lines.append(
            f"- {card['employee_id']}{marker}｜{card.get('name', '')}"
            f"｜职责：{card.get('responsibilities') or '未填写'}"
            f"｜技能：{skills}｜工具：{tools}"
        )
    return (
        "你是多智能体任务计划器。判断本轮任务是否需要多名员工分阶段完成。\n"
        "可调用员工能力卡：\n" + "\n".join(lines) + "\n\n"
        "规则：\n"
        "1. 只有任务能拆成多个阶段、阶段之间存在依赖或分属不同员工职责时才协作；\n"
        "2. 单目标、单交付物、一名员工即可完成的请求，needs_collaboration=false；\n"
        "3. employee_id 必须从上面的名单中选择，不能编造；\n"
        "4. 每个阶段的 required_tools 必须是该员工工具清单的子集；\n"
        f"5. 阶段数 1-{MAX_STAGES}；needs_collaboration=true 时至少 2 个阶段、"
        "至少 2 名不同员工；depends_on 使用阶段下标，禁止自依赖和成环。\n"
        f"主员工：{primary_id or '未指定'}\n"
        f"任务：{text}\n"
        '只输出 JSON：{"needs_collaboration":true/false,"confidence":0-1,'
        '"stages":[{"goal":"...","employee_id":"...","depends_on":[],'
        '"required_tools":[]}],"reason":"..."}'
    )


class Planner:
    """按需计划器：模型可注入，默认使用 ``get_model()``。"""

    def __init__(
        self,
        model: ChatModel | None = None,
        *,
        min_confidence: float = MIN_CONFIDENCE,
        timeout: float | None = None,
    ) -> None:
        self.model = model
        self.min_confidence = min_confidence
        self.timeout = timeout

    def _timeout(self) -> float:
        if self.timeout is not None:
            return max(0.05, float(self.timeout))
        try:
            return max(0.05, float(os.environ.get(PLAN_TIMEOUT_ENV, DEFAULT_PLAN_TIMEOUT)))
        except (TypeError, ValueError):
            return DEFAULT_PLAN_TIMEOUT

    async def plan(
        self,
        text: str,
        cards: list[dict[str, Any]],
        *,
        primary_id: str = "",
    ) -> dict[str, Any] | None:
        """返回校验通过的计划；任何失败返回 ``None``（单执行者）。"""
        model = self.model
        if model is None:
            try:
                from cangqing_product.runtime.kernel.llm import get_model

                model = get_model()
            except Exception:  # noqa: BLE001 - 模型不可用按计划失败处理
                record_planning_outcome("degraded")
                return None
        prompt = _build_prompt(text, cards, primary_id)
        record_planning_model_call()
        try:
            reply = await asyncio.wait_for(
                model.ainvoke([{"role": "user", "content": prompt}]),
                timeout=self._timeout(),
            )
        except asyncio.TimeoutError:
            record_planning_outcome("timeout")
            return None
        except Exception:  # noqa: BLE001 - 超时/调用失败回退单执行
            record_planning_outcome("degraded")
            return None
        record_usage(getattr(reply, "usage", None))
        try:
            data = json.loads(_strip_json(reply.text or ""))
        except ValueError:
            record_planning_outcome("degraded")
            return None
        if not isinstance(data, dict) or not data.get("needs_collaboration"):
            record_planning_outcome("declined")
            return None
        try:
            confidence = float(data.get("confidence", 0))
        except (TypeError, ValueError):
            record_planning_outcome("degraded")
            return None
        if confidence < self.min_confidence:
            record_planning_outcome("degraded")
            return None
        ok, _reason = validate_plan(data, cards, primary_id=primary_id)
        if not ok:
            record_planning_outcome("degraded")
            return None
        record_planning_outcome("success")
        return {
            "needs_collaboration": True,
            "confidence": confidence,
            "stages": [
                {
                    "goal": str(stage.get("goal") or "").strip(),
                    "employee_id": str(stage.get("employee_id") or ""),
                    "depends_on": [int(d) for d in (stage.get("depends_on") or [])],
                    "required_tools": [str(t) for t in (stage.get("required_tools") or [])],
                }
                for stage in data["stages"]
            ],
            "reason": str(data.get("reason") or ""),
        }
