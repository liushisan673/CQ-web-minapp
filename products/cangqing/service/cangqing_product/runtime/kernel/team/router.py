"""项目内智能路由：单员工 / 预置团队 / 候选人建议 / 会话执行者调度。"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.skills import SkillStore
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

#: 低置信度时才调模型的调度超时（秒）；规则能判定时不会走模型。
DISPATCH_TIMEOUT_ENV = "CQ_DISPATCH_TIMEOUT"
DEFAULT_DISPATCH_TIMEOUT = 4.0

# 领域词只用于“是否值得找外援”的轻量判断；最终仍由用户确认。
DOMAIN_HINTS = {
    "真题": ["真题", "中考", "高考", "试题", "试卷", "题目", "考点", "题型"],
    "组稿": ["组稿", "约稿", "稿件", "出版", "校对", "三校三审", "印前", "编校"],
    "合同": ["合同", "条款", "违约", "付款", "法律", "审查"],
    "财务": ["财务", "金额", "发票", "税", "成本", "预算"],
    "风险": ["风险", "合规", "复核", "审核"],
}


class RouterError(Exception):
    pass


def capability_from_skills(
    db: Database, employee_id: str, limit: int = 3, tenant_id: str | None = None,
) -> str:
    """技能摘要：名称 + 描述首句，截断 120 字（能力卡兜底，docs/42 §1.4）。"""
    tenant = resolve_tenant_id(tenant_id, db)
    try:
        rows = db.query(
            "SELECT name, description FROM skill "
            "WHERE employee_id = ? AND enabled = ? AND tenant_id = ? "
            "ORDER BY updated_at DESC LIMIT ?",
            (employee_id, True, tenant, limit),
        )
    except Exception:  # noqa: BLE001 - 表缺失/查询失败时由名称兜底
        return ""
    parts = []
    for name, description in rows:
        detail = str(description or "").strip()
        parts.append(f"{name}（{detail}）" if detail else str(name))
    text = "、".join(parts)
    return text[:120]


def resolve_capability(
    db: Database,
    employee_id: str,
    *,
    name: str = "",
    project_capability: str = "",
    employee_capability: str = "",
    tenant_id: str | None = None,
) -> tuple[str, str]:
    """有效能力描述与来源：project > employee > skills > name（docs/42 §1.4）。"""
    project_capability = str(project_capability or "").strip()
    if project_capability:
        return project_capability, "project"
    employee_capability = str(employee_capability or "").strip()
    if employee_capability:
        return employee_capability, "employee"
    skills = capability_from_skills(db, employee_id, tenant_id=tenant_id)
    if skills:
        return skills, "skills"
    return f"{name or employee_id}（场景包未提供能力描述）", "fallback"


class TeamRouter:
    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        self.projects = ProjectStore(db, tenant_id=self.tenant_id)
        self.skills = SkillStore(db, tenant_id=self.tenant_id)

    def team(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT pt.employee_id, pt.role, e.name, pt.capability, e.capability "
            "FROM project_team pt "
            "LEFT JOIN employee e ON e.id = pt.employee_id AND e.tenant_id = pt.tenant_id "
            "WHERE pt.project_id = ? AND pt.tenant_id = ? ORDER BY pt.created_at",
            (project_id, self.tenant_id),
        )
        items = []
        for r in rows:
            emp_id, role, name, project_cap, employee_cap = r
            effective, source = resolve_capability(
                self.db, str(emp_id), name=str(name or emp_id),
                project_capability=str(project_cap or ""),
                employee_capability=str(employee_cap or ""),
                tenant_id=self.tenant_id,
            )
            items.append({
                "employee_id": emp_id,
                "role": role,
                "name": name or emp_id,
                # capability = 项目覆盖原值（空表示继承）；effective_* 为最终注入值
                "capability": project_cap or "",
                "employee_capability": employee_cap or "",
                "effective_capability": effective,
                "capability_source": source,
            })
        return items

    def planning_member_count(self, project_id: str) -> int:
        """轻量查询：项目主员工 + 团队专员人数（不组装能力卡/技能/工具）。"""
        try:
            rows = self.db.query(
                "SELECT p.employee_id, "
                "(SELECT COUNT(*) FROM project_team pt "
                " WHERE pt.project_id = p.id AND pt.tenant_id = p.tenant_id "
                " AND pt.employee_id <> p.employee_id) "
                "FROM project p WHERE p.id = ? AND p.tenant_id = ? AND p.status = 'active'",
                (project_id, self.tenant_id),
            )
        except Exception:  # noqa: BLE001 - 旧库/字段差异按单执行者处理
            return 0
        if not rows:
            return 0
        primary = str(rows[0][0] or "")
        team_count = int(rows[0][1] or 0)
        return (1 if primary else 0) + team_count

    def build_agent_cards(self, project_id: str) -> list[dict[str, Any]]:
        """构建项目可调用员工能力卡（docs/42 §13.2）。

        主员工排在首位（``is_primary=True``），其后是预置团队专员。
        能力描述沿用项目覆盖 > 员工定义 > 技能描述 > 名称兜底；
        客户不填能力描述也能工作，想更准只需在员工页补一句职责。
        """
        project = self.projects.get(project_id)
        if project is None:
            return []
        primary_id = str(project["employee_id"])
        cards: list[dict[str, Any]] = []
        primary = self.db.query(
            "SELECT name, capability FROM employee WHERE id = ? AND tenant_id = ?",
            (primary_id, self.tenant_id),
        )
        if primary:
            name, capability = primary[0]
            effective, source = resolve_capability(
                self.db, primary_id, name=str(name or primary_id),
                employee_capability=str(capability or ""),
                tenant_id=self.tenant_id,
            )
            cards.append(
                self._agent_card(primary_id, str(name or primary_id),
                                 effective, source, is_primary=True)
            )
        rows = self.db.query(
            "SELECT pt.employee_id, e.name, pt.capability, e.capability "
            "FROM project_team pt LEFT JOIN employee e "
            "ON e.id = pt.employee_id AND e.tenant_id = pt.tenant_id "
            "WHERE pt.project_id = ? AND pt.tenant_id = ? ORDER BY pt.created_at",
            (project_id, self.tenant_id),
        )
        for emp_id, name, project_cap, employee_cap in rows:
            specialist_id = str(emp_id)
            if specialist_id == primary_id:
                continue
            effective, source = resolve_capability(
                self.db, specialist_id, name=str(name or specialist_id),
                project_capability=str(project_cap or ""),
                employee_capability=str(employee_cap or ""),
                tenant_id=self.tenant_id,
            )
            cards.append(
                self._agent_card(specialist_id, str(name or specialist_id),
                                 effective, source, is_primary=False)
            )
        return cards

    def _agent_card(
        self, employee_id: str, name: str, responsibilities: str, source: str,
        *, is_primary: bool,
    ) -> dict[str, Any]:
        try:
            rows = self.db.query(
                "SELECT name FROM skill WHERE employee_id = ? AND enabled = ? AND tenant_id = ? "
                "ORDER BY updated_at DESC",
                (employee_id, True, self.tenant_id),
            )
            skills = [str(r[0]) for r in rows]
        except Exception:  # noqa: BLE001 - 技能表异常不阻断计划
            skills = []
        try:
            from cangqing_product.runtime.kernel.graph.instance import load_employee

            tools = list(load_employee(self.db, employee_id).allowed_tools())
        except Exception:  # noqa: BLE001 - 场景包缺失时工具为空
            tools = []
        return {
            "employee_id": employee_id,
            "name": name,
            "responsibilities": responsibilities,
            "skills": skills,
            "tools": tools,
            "source": source,
            "is_primary": is_primary,
        }

    def set_team(self, project_id: str, employee_ids: list[str],
                 capabilities: dict[str, str] | None = None) -> list[dict[str, Any]]:
        project = self.projects.get(project_id)
        if project is None:
            raise RouterError("项目不存在")
        ids = [str(x) for x in employee_ids if str(x)]
        if len(set(ids)) != len(ids):
            raise RouterError("团队成员不能重复")
        if project["employee_id"] in ids:
            raise RouterError("主员工不能放进 specialist 团队")
        if len(ids) > 2:
            raise RouterError("当前单项目团队最多 2 个 specialist")
        caps = capabilities or {}
        for emp_id in ids:
            rows = self.db.query(
                "SELECT status FROM employee WHERE id = ? AND tenant_id = ?",
                (emp_id, self.tenant_id),
            )
            if not rows or str(rows[0][0]) != "active":
                raise RouterError(f"员工不存在或未上岗: {emp_id}")
        now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
        self.db.execute(
            "DELETE FROM project_team WHERE project_id = ? AND tenant_id = ?",
            (project_id, self.tenant_id),
        )
        for emp_id in ids:
            self.db.execute(
                "INSERT INTO project_team "
                "(project_id, employee_id, role, created_at, capability, tenant_id) "
                "VALUES (?,?,?,?,?,?)",
                (project_id, emp_id, "specialist", now,
                 str(caps.get(emp_id, "")).strip(), self.tenant_id),
            )
        return self.team(project_id)

    def route(self, project_id: str, text: str, mentions: list[str] | None = None,
              team_enabled: bool = True) -> dict[str, Any]:
        project = self.projects.get(project_id)
        if project is None:
            raise RouterError("项目不存在")
        primary = project["employee_id"]
        if not team_enabled:
            return self._single(primary, "团队协作已关闭")

        active = self._employees()
        by_id = {e["employee_id"]: e for e in active}
        mentioned = [m for m in (mentions or []) if m and m != primary]
        if mentioned:
            specs = [by_id[m] for m in mentioned if m in by_id]
            if len(specs) >= 2:
                return self._team(primary, specs[:2], "用户 @ 指定")
            if len(specs) == 1:
                partner = self._best_partner(text, primary, [specs[0]["employee_id"]], active)
                if partner:
                    return self._team(primary, [specs[0], partner], "用户 @ 指定并补齐一名专员")
                return self._single(primary, "只 @ 到一名专员，无法组成两人团队")

        preset = self.team(project_id)
        preset_specs = [by_id[x["employee_id"]] for x in preset if x["employee_id"] in by_id]
        if len(preset_specs) == 1:
            partner = self._best_outsider(
                text, primary, [x["employee_id"] for x in preset_specs], active
            )
            if partner:
                return {
                    "mode": "ask", "primary": primary, "specialists": preset_specs[:1],
                    "suggested": [partner],
                    "reason": "预置团队只有一名 specialist，建议补入一名",
                    "requires_confirmation": True, "fallback": "single",
                }
            return self._single(primary, "预置团队只有一名，且没有可补入的候选")
        if len(preset_specs) >= 2:
            # 预置团队不再自动触发 team run：普通消息由主智能体直接处理，
            # 需要专业能力时主智能体通过 spawn_subagent 工具按需派生专员。
            # 显式团队协作（多人并行/DAG）由用户主动发起。
            return self._single(primary, "预置团队作为主智能体可调用的专员，不自动组队")

        candidates = self._rank(text, primary, active)
        if len(candidates) >= 2 and self._is_multi_domain(text):
            return {
                "mode": "ask", "primary": primary, "specialists": [],
                "suggested": candidates[:2], "reason": "任务涉及多个领域，建议拉入专家",
                "requires_confirmation": True, "fallback": "single",
            }
        if candidates:
            return {
                "mode": "ask", "primary": primary, "specialists": [],
                "suggested": candidates[:1], "reason": "员工矩阵中有更匹配的专家",
                "requires_confirmation": True, "fallback": "single",
            }
        return self._single(primary, "没有匹配到需要组队的专家")

    async def smart_route(self, project_id: str, text: str, mentions: list[str] | None = None,
                          team_enabled: bool = True) -> dict[str, Any]:
        """规则路由 + 模型语义补强；模型失败时保留规则结果。"""
        rule = self.route(project_id, text, mentions, team_enabled)
        if not team_enabled or rule["mode"] != "single":
            return rule
        try:
            active = self._employees()
            primary = rule["primary"]
            candidates = [e for e in active if e["employee_id"] != primary]
            if not candidates:
                return rule
            from cangqing_product.runtime.kernel.llm import get_model

            registry = "\n".join(
                f"- {e['employee_id']} / {e['name']} / {e['industry']} / {'; '.join(e['skills'][:4])}"
                for e in candidates
            )
            prompt = (
                "判断这个任务是否需要两名不同专员协作。只能在给定员工中选择，且不能选择主员工。\n"
                f"主员工：{primary}\n候选员工：\n{registry}\n任务：{text}\n"
                '只输出 JSON：{"team":true/false,"specialists":["id1","id2"],"reason":"..."}'
            )
            reply = await __import__("asyncio").wait_for(
                get_model(db=self.db, tenant_id=self.tenant_id).ainvoke(
                    [{"role": "user", "content": prompt}],
                ), timeout=8
            )
            raw = (reply.text or "").strip()
            if raw.startswith("```"):
                raw = raw.strip("`").removeprefix("json").strip()
            data = json.loads(raw)
            ids = [str(x) for x in data.get("specialists", [])][:2]
            if data.get("team") and len(ids) == 2 and len(set(ids)) == 2:
                chosen = [next((e for e in candidates if e["employee_id"] == x), None) for x in ids]
                if all(chosen):
                    return {
                        "mode": "ask", "primary": primary, "specialists": [],
                        "suggested": chosen,
                        "reason": str(data.get("reason") or "模型判断需要多专业协作"),
                        "requires_confirmation": True, "fallback": "single",
                    }
        except Exception:  # noqa: BLE001 - 语义路由失败回退规则
            pass
        return rule

    # ---------------------------------------------------- 会话执行者调度（混合）
    async def dispatch(
        self, project_id: str, text: str, mentions: list[str] | None = None
    ) -> dict[str, Any]:
        """决定这一轮由谁执行：@ 指定 > 规则匹配 > 模型调度 > 默认智能体。

        只在会话首条消息时调用；后续轮次沿用会话当前执行者，
        避免同一会话中途切换员工导致人设/技能上下文不一致。
        """
        project = self.projects.get(project_id)
        if project is None:
            raise RouterError("项目不存在")
        default_id = str(project["employee_id"])
        active = self._employees()
        by_id = {e["employee_id"]: e for e in active}

        # 1) 显式 @：文本里出现 @姓名/@id，或前端传了 mentions
        explicit: list[dict[str, Any]] = []
        for emp in active:
            if f"@{emp['name']}" in text or f"@{emp['employee_id']}" in text:
                explicit.append(emp)
        for emp_id in mentions or []:
            emp = by_id.get(emp_id)
            if emp is not None and all(x["employee_id"] != emp_id for x in explicit):
                explicit.append(emp)
        if explicit:
            chosen = explicit[0]
            return {
                "employee_id": chosen["employee_id"], "source": "mention",
                "reason": f"用户指定 {chosen['name']}",
            }

        # 2) 候选池：默认智能体 + 项目预置团队；没有预置团队时用整个矩阵
        preset_ids = [x["employee_id"] for x in self.team(project_id)]
        pool_ids = list(dict.fromkeys([default_id, *preset_ids]))
        if len(pool_ids) <= 1:
            pool_ids = [e["employee_id"] for e in active] or [default_id]
        pool = [by_id[x] for x in pool_ids if x in by_id]
        if not pool:
            return {"employee_id": default_id, "source": "default",
                    "reason": "没有可用员工，由默认智能体处理"}
        if len(pool) == 1:
            return {"employee_id": pool[0]["employee_id"], "source": "only",
                    "reason": f"仅 {pool[0]['name']} 可用"}

        # 3) 规则：技能/职责关键词匹配，分数够高且领先才直接采用
        scored = sorted(
            ((self._match_score(text, emp), emp) for emp in pool),
            key=lambda item: item[0], reverse=True,
        )
        top_score, top = scored[0]
        second_score = scored[1][0]
        if top_score >= 2 and top_score > second_score:
            return {
                "employee_id": top["employee_id"], "source": "rule",
                "reason": f"技能匹配（{top_score} 个关键词）：{top['name']}",
            }

        # 4) 低置信度：让模型从候选里选（超时/失败回退默认智能体）
        picked = await self._model_dispatch(text, pool, default_id)
        if picked:
            return {"employee_id": picked["employee_id"], "source": "model",
                    "reason": picked["reason"] or "模型调度"}
        return {"employee_id": default_id, "source": "default",
                "reason": "未匹配到更合适的执行者，由默认智能体处理"}

    def _match_score(self, text: str, emp: dict[str, Any]) -> int:
        haystack = " ".join(
            [emp["name"], emp["industry"], emp["description"], *emp["skills"],
             *self._skill_profiles(emp["employee_id"])]
        )
        return sum(
            1 for words in DOMAIN_HINTS.values()
            for word in words if word in text and word in haystack
        )

    def _skill_profiles(self, employee_id: str) -> list[str]:
        """技能名 + 描述；描述为空时取 SKILL.md 的 description 或正文开头。"""
        rows = self.db.query(
            "SELECT name, description, instruction FROM skill "
            "WHERE employee_id = ? AND enabled = ? AND tenant_id = ?",
            (employee_id, True, resolve_tenant_id(db=self.db)),
        )
        out: list[str] = []
        for name, description, instruction in rows:
            detail = str(description or "").strip()
            raw = str(instruction or "")
            if not detail and raw.startswith("---"):
                parts = raw.split("---", 2)
                if len(parts) >= 2:
                    for line in parts[1].splitlines():
                        if line.strip().lower().startswith("description:"):
                            detail = line.split(":", 1)[1].strip()
                            break
            if not detail:
                detail = raw[:160]
            out.append(f"{name} {detail}".strip())
        return out

    async def _model_dispatch(
        self, text: str, pool: list[dict[str, Any]], default_id: str
    ) -> dict[str, Any] | None:
        lines = []
        for emp in pool:
            skills = "；".join(self._skill_profiles(emp["employee_id"])[:4])
            lines.append(
                f"- {emp['employee_id']} / {emp['name']} / {emp['industry']}：{skills}"
            )
        prompt = (
            "你是任务调度器，为这一轮任务选择最合适的一位员工执行。\n"
            "规则：\n"
            "1. 出题、命题、画电路图、组稿、排版、生成 Word 试题 → 优先组稿/编辑类员工；\n"
            "2. 分析真题、拆试卷、考点整理、校对、出版检查 → 优先分析/校对类员工；\n"
            "3. 必须从候选里选，不能编造 id；不确定就选默认智能体。\n"
            f"默认智能体：{default_id}\n"
            "候选员工：\n" + "\n".join(lines) + "\n"
            f"任务：{text}\n"
            '只输出 JSON：{"employee_id":"...","reason":"..."}'
        )
        try:
            timeout = float(os.environ.get(DISPATCH_TIMEOUT_ENV, DEFAULT_DISPATCH_TIMEOUT))
        except (TypeError, ValueError):
            timeout = DEFAULT_DISPATCH_TIMEOUT
        try:
            from cangqing_product.runtime.kernel.llm import get_model

            reply = await asyncio.wait_for(
                get_model(db=self.db, tenant_id=self.tenant_id).ainvoke(
                    [{"role": "user", "content": prompt}],
                ),
                timeout=max(1.0, timeout),
            )
        except Exception:  # noqa: BLE001 - 调度失败回退默认智能体
            return None
        raw = (reply.text or "").strip()
        if raw.startswith("```"):
            raw = raw.strip("`").removeprefix("json").strip()
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        emp_id = str(data.get("employee_id") or "")
        if all(emp["employee_id"] != emp_id for emp in pool):
            return None
        return {"employee_id": emp_id, "reason": str(data.get("reason") or "")}

    def _single(self, primary: str, reason: str) -> dict[str, Any]:
        return {"mode": "single", "primary": primary, "specialists": [],
                "suggested": [], "reason": reason, "requires_confirmation": False}

    def _team(self, primary: str, specs: list[dict[str, Any]], reason: str) -> dict[str, Any]:
        return {"mode": "team", "primary": primary, "specialists": specs,
                "suggested": [], "reason": reason, "requires_confirmation": False}

    def _employees(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, name, config, capability FROM employee "
            "WHERE status = 'active' AND tenant_id = ?",
            (self.tenant_id,),
        )
        out = []
        for r in rows:
            config = {}
            try:
                from cangqing_product.runtime.storage.jsonutil import json_load

                config = json_load(r[2], {})
            except Exception:  # noqa: BLE001
                pass
            pack = config.get("pack") if isinstance(config, dict) else {}
            desc = str((pack or {}).get("pack", {}).get("description") or "") if isinstance(pack, dict) else ""
            industry = str((pack or {}).get("pack", {}).get("industry") or "") if isinstance(pack, dict) else ""
            skills = []
            try:
                skills = [s["name"] + " " + s.get("description", "") for s in self.skills.list(str(r[0]))]
            except Exception:  # noqa: BLE001
                pass
            capability = str(r[3] or "").strip() if len(r) > 3 else ""
            out.append({
                "employee_id": str(r[0]), "name": str(r[1]), "industry": industry,
                "description": " ".join(x for x in (desc, capability) if x),
                "capability": capability, "skills": skills,
            })
        return out

    def _rank(self, text: str, primary: str, active: list[dict[str, Any]]) -> list[dict[str, Any]]:
        scored = []
        for emp in active:
            if emp["employee_id"] == primary:
                continue
            haystack = " ".join([emp["name"], emp["industry"], emp["description"], *emp["skills"]])
            score = sum(1 for words in DOMAIN_HINTS.values() for word in words if word in text and word in haystack)
            if score:
                scored.append({**emp, "score": score})
        return sorted(scored, key=lambda x: x["score"], reverse=True)

    def _best_partner(self, text: str, primary: str, exclude: list[str],
                      active: list[dict[str, Any]]) -> dict[str, Any] | None:
        ranked = [x for x in self._rank(text, primary, active) if x["employee_id"] not in exclude]
        return ranked[0] if ranked else None

    def _best_outsider(self, text: str, primary: str, preset_ids: list[str],
                       active: list[dict[str, Any]]) -> dict[str, Any] | None:
        ranked = [x for x in self._rank(text, primary, active) if x["employee_id"] not in preset_ids]
        return ranked[0] if ranked else None

    def _is_multi_domain(self, text: str) -> bool:
        hits = 0
        for words in DOMAIN_HINTS.values():
            if any(word in text for word in words):
                hits += 1
        return hits >= 2
