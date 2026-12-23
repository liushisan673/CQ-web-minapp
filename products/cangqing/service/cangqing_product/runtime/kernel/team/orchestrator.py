"""M3 团队智能体：1 supervisor + 2–6 specialists，通用 DAG/预算/并发/确认。

docs/40：把固定「1 主管 + 2 专员」升级为：
- P1 通用 DAG：2–6 个专员任务，任意无环依赖，按 max_parallel 波次并发；
- P2 动态任务池：专员可在运行中经 ``team.spawn_task`` 派生有界子任务；
- P3 并行只读工具在 graph 层（见 ``kernel/graph/nodes.py``）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.kernel.llm.base import ToolSpec
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

logger = logging.getLogger("cangqing_product.runtime.kernel.team")

#: 单个团队任务的专员上限（docs/40 §2）
MAX_SPECIALISTS = 6
#: 每次 run 运行中派生的动态任务上限（docs/40 §5.1）
MAX_DYNAMIC_TASKS = 12
#: 动态子任务深度上限（0 = 规划器任务，1/2 = 派生）
MAX_TASK_DEPTH = 2

TERMINAL_RUN_STATUS = ("completed", "partial", "failed", "cancelled")

# 同一 kernel 进程内，API 每请求都会新建 Orchestrator；按租户+run 共享活动任务。
# 这不是跨进程/多副本的分布式取消机制。
_ACTIVE_RUN_TASKS: dict[tuple[str, str], asyncio.Task[Any]] = {}

#: 团队任务落库到会话时的状态文案
RUN_STATUS_LABELS = {
    "completed": "已完成",
    "partial": "部分完成",
    "failed": "失败",
    "cancelled": "已取消",
    "waiting_confirmation": "等待人工确认",
}


class TeamError(Exception):
    pass


class TeamRunNotFound(TeamError):
    """run 不存在或不属于当前租户/项目；对外统一 404。"""


class TeamOrchestrator:
    def __init__(
        self, db: Database, runner: KernelRunner | None = None, *,
        enable_planner: bool = True, tenant_id: str | None = None,
    ) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        self.project_store = ProjectStore(db, tenant_id=self.tenant_id)
        self.runner = runner or KernelRunner(db, tenant_id=self.tenant_id)
        self.enable_planner = enable_planner

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    # ------------------------------------------------------------------ run
    def create_run(
        self, *, project_id: str, user_text: str, supervisor_id: str,
        specialist_ids: list[str], user_id: str,
        task_specs: list[dict[str, Any]] | None = None,
        budget_tokens: int = 100000, max_parallel: int = 2,
        session_id: str | None = None, record_user: bool = True,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """创建一次团队任务。

        ``session_id`` 非空时把任务绑定到项目会话，并把用户需求与最终结果
        回写为会话消息，保证刷新页面或重新打开会话后仍能看到任务状态。
        """
        if self.project_store.get(project_id) is None:
            raise TeamError("项目不存在")

        specialists = list(dict.fromkeys(str(s) for s in specialist_ids if s))
        if not 2 <= len(specialists) <= MAX_SPECIALISTS:
            raise TeamError(f"团队任务需要 2–{MAX_SPECIALISTS} 个不同的 specialist")
        if supervisor_id in specialists:
            raise TeamError("supervisor 不能同时作为 specialist")

        placeholders = ",".join("?" for _ in specialists)
        rows = self.db.query(
            f"SELECT id, status FROM employee WHERE tenant_id = ? AND id IN ({placeholders})",
            (self.tenant_id, *specialists),
        )
        found = {str(r[0]): str(r[1]) for r in rows}
        if len(found) != len(specialists):
            raise TeamError("specialist 不存在")
        if any(found[s] != "active" for s in specialists):
            raise TeamError("specialist 必须处于上岗状态")
        if not self.db.query(
            "SELECT id FROM employee WHERE id = ? AND tenant_id = ?",
            (supervisor_id, self.tenant_id),
        ):
            raise TeamError("supervisor 不存在")

        specs = task_specs if task_specs else self._default_task_specs(specialists)
        normalized = self._normalize_specs(specs, specialists)
        if len(normalized) < 2:
            raise TeamError("团队任务至少需要 2 个子任务")

        summary_deps = ",".join(str(i) for i in range(len(normalized)))
        normalized.append({
            "title": "汇总", "role": "supervisor 汇总", "employee_id": supervisor_id,
            "depends_on": summary_deps, "created_by": "planner",
        })

        # Core 适配层可复用 Core run_id，避免维护第二套易失的进程内映射。
        run_id = str(run_id or uuid.uuid4().hex)
        now = self._now()
        self.db.execute(
            "INSERT INTO team_run (id, project_id, session_id, user_text, supervisor_id, specialist_ids, "
            "status, result, created_at, updated_at, budget_tokens, used_tokens, max_parallel, tenant_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, project_id, session_id, user_text, supervisor_id,
             json.dumps(specialists, ensure_ascii=False),
             "running", "", now, now, max(1, budget_tokens), 0,
             max(1, min(int(max_parallel), len(specialists), MAX_SPECIALISTS)), self.tenant_id),
        )
        for position, item in enumerate(normalized):
            self.db.execute(
                "INSERT INTO team_task (id, run_id, title, role, employee_id, depends_on, status, "
                "result, position, created_at, updated_at, parent_task_id, depth, created_by, tenant_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex, run_id, item["title"], item["role"], item["employee_id"],
                 item["depends_on"], "pending", "", position, now, now,
                 None, 0, item.get("created_by", "planner"), self.tenant_id),
            )
        if session_id and record_user:
            self._append_session_message(session_id, "user", user_text)
        self.project_store.touch(project_id)
        return self.get_run(project_id, run_id)

    def _default_task_specs(self, specialists: list[str]) -> list[dict[str, Any]]:
        titles = ["主分析", "复核与补充"]
        specs = []
        for index, employee_id in enumerate(specialists):
            title = titles[index] if index < len(titles) else f"专项分析 {index + 1}"
            specs.append({
                "title": title, "role": f"{title} specialist",
                "employee_id": employee_id, "depends_on": [],
            })
        return specs

    def _normalize_specs(
        self, specs: list[dict[str, Any]], specialists: list[str]
    ) -> list[dict[str, Any]]:
        """校验并归一化任务声明：专员池、依赖索引范围、无环。"""
        if not isinstance(specs, list) or not 2 <= len(specs) <= MAX_SPECIALISTS:
            raise TeamError(f"子任务数量必须为 2–{MAX_SPECIALISTS}")
        normalized: list[dict[str, Any]] = []
        deps_map: dict[int, list[int]] = {}
        for index, item in enumerate(specs):
            if not isinstance(item, dict):
                raise TeamError(f"子任务 {index + 1} 必须是对象")
            employee_id = str(
                item.get("employee_id") or item.get("specialist_id") or specialists[index % len(specialists)]
            )
            if employee_id not in specialists:
                raise TeamError(f"子任务 {index + 1} 的专员不在本次团队内: {employee_id}")
            raw_deps = item.get("depends_on") or []
            if isinstance(raw_deps, str):
                raw_deps = [x for x in raw_deps.split(",") if x.strip()]
            if not isinstance(raw_deps, (list, tuple)):
                raise TeamError(f"子任务 {index + 1} 的 depends_on 必须是索引数组")
            deps: list[int] = []
            for value in raw_deps:
                text = str(value).strip()
                if not text.isdigit():
                    raise TeamError(f"子任务 {index + 1} 含非法依赖索引: {text!r}")
                dep = int(text)
                if dep == index:
                    raise TeamError(f"子任务 {index + 1} 不能依赖自身")
                if dep >= len(specs):
                    raise TeamError(
                        f"子任务 {index + 1} 的依赖索引越界: {dep}（共 {len(specs)} 个任务）"
                    )
                deps.append(dep)
            deps = sorted(set(deps))
            deps_map[index] = deps
            normalized.append({
                "title": str(item.get("title") or f"子任务 {index + 1}")[:80],
                "role": str(item.get("role") or "specialist")[:200],
                "employee_id": employee_id,
                "depends_on": ",".join(str(x) for x in deps),
                "created_by": str(item.get("created_by") or "planner"),
            })
        if self._has_cycle(len(normalized), deps_map):
            raise TeamError("子任务依赖存在环")
        return normalized

    @staticmethod
    def _has_cycle(count: int, deps_map: dict[int, list[int]]) -> bool:
        state = [0] * count

        def dfs(node: int) -> bool:
            if state[node] == 1:
                return True
            if state[node] == 2:
                return False
            state[node] = 1
            for nxt in deps_map.get(node, []):
                if dfs(nxt):
                    return True
            state[node] = 2
            return False

        return any(dfs(i) for i in range(count))

    async def start_run(
        self, *, project_id: str, user_text: str, supervisor_id: str,
        specialist_ids: list[str], user_id: str,
        budget_tokens: int = 100000, max_parallel: int = 2,
        task_specs: list[dict[str, Any]] | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """立即创建 run 并返回；显式任务直接执行，否则后台规划后再执行。"""
        run = self.create_run(
            project_id=project_id, user_text=user_text, supervisor_id=supervisor_id,
            specialist_ids=specialist_ids, user_id=user_id, task_specs=task_specs,
            budget_tokens=budget_tokens, max_parallel=max_parallel, session_id=session_id,
        )
        if task_specs:
            asyncio.create_task(self._background_execute(project_id, run["id"], user_id))
        else:
            asyncio.create_task(self._background_plan_execute(
                project_id, run["id"], user_id, user_text, supervisor_id, specialist_ids,
            ))
        return run

    async def _background_plan_execute(
        self, project_id: str, run_id: str, user_id: str, user_text: str,
        supervisor_id: str, specialist_ids: list[str],
    ) -> None:
        try:
            plan, planner_tokens = await self._plan(user_text, supervisor_id, specialist_ids)
            if planner_tokens:
                self.db.execute(
                    "UPDATE team_run SET used_tokens = used_tokens + ? WHERE id = ? AND tenant_id = ?",
                    (planner_tokens, run_id, self.tenant_id),
                )
            if plan:
                tasks = self.get_run(project_id, run_id)["tasks"]
                workers = [t for t in tasks if t.get("created_by", "planner") == "planner"][:-1]
                if len(workers) == len(plan):
                    for item, spec in zip(workers, plan):
                        self.db.execute(
                            "UPDATE team_task SET title = ?, role = ?, employee_id = ?, depends_on = ?, "
                            "updated_at = ? WHERE id = ? AND tenant_id = ?",
                            (spec["title"], spec["role"], spec["employee_id"],
                             ",".join(str(x) for x in spec.get("depends_on", [])), self._now(),
                             item["id"], self.tenant_id),
                        )
            await self._execute(project_id, self.get_run(project_id, run_id), user_id)
        except asyncio.CancelledError:
            self._ignore_cancelled_background(run_id)
        except Exception:  # noqa: BLE001 - 后台失败必须落库，不能静默
            self._mark_background_failed(run_id)

    async def _background_execute(self, project_id: str, run_id: str, user_id: str) -> None:
        try:
            await self._execute(project_id, self.get_run(project_id, run_id), user_id)
        except asyncio.CancelledError:
            self._ignore_cancelled_background(run_id)
        except Exception:  # noqa: BLE001 - 后台失败必须落库，不能静默
            self._mark_background_failed(run_id)

    def _ignore_cancelled_background(self, run_id: str) -> None:
        current = self.db.query(
            "SELECT status FROM team_run WHERE id = ? AND tenant_id = ?",
            (run_id, self.tenant_id),
        )
        if not current or current[0][0] != "cancelled":
            logger.warning("团队后台任务在非取消状态下被撤销: %s", run_id)

    def _mark_background_failed(self, run_id: str) -> None:
        logger.exception("团队后台执行失败: %s", run_id)
        self.db.execute(
            "UPDATE team_run SET status = 'failed', result = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND status != 'cancelled'",
            ("团队执行异常，请重试", self._now(), run_id, self.tenant_id),
        )
        self._persist_run_notice(run_id, "failed", "团队执行异常，请重试")

    async def run(
        self, *, project_id: str, user_text: str, supervisor_id: str,
        specialist_ids: list[str], user_id: str,
        budget_tokens: int = 100000, max_parallel: int = 2,
        task_specs: list[dict[str, Any]] | None = None,
        session_id: str | None = None, record_user: bool = True,
        run_id: str | None = None, cancel_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        if task_specs:
            plan, planner_tokens = task_specs, 0
        else:
            plan, planner_tokens = await self._plan(user_text, supervisor_id, specialist_ids)
        run = self.create_run(
            project_id=project_id, user_text=user_text, supervisor_id=supervisor_id,
            specialist_ids=specialist_ids, user_id=user_id, task_specs=plan,
            budget_tokens=budget_tokens, max_parallel=max_parallel,
            session_id=session_id, record_user=record_user, run_id=run_id,
        )
        if cancel_event is not None and cancel_event.is_set():
            # Core 可能在 planner 尚未创建 team_run 时收到取消；记录创建后立即
            # 收敛为 cancelled，避免取消后仍启动专员。
            return self.cancel(project_id, run["id"])
        if planner_tokens:
            self.db.execute(
                "UPDATE team_run SET used_tokens = ? WHERE id = ? AND tenant_id = ?",
                (planner_tokens, run["id"], self.tenant_id),
            )
            run["used_tokens"] = planner_tokens
        return await self._execute(project_id, run, user_id)

    # -------------------------------------------------------------- execute
    async def _execute(self, project_id: str, run: dict[str, Any], user_id: str) -> dict[str, Any]:
        run_id = run["id"]
        task = asyncio.current_task()
        key = (self.tenant_id, run_id)
        if task is not None:
            _ACTIVE_RUN_TASKS[key] = task
        try:
            return await self._execute_active(project_id, run, user_id)
        finally:
            if task is not None and _ACTIVE_RUN_TASKS.get(key) is task:
                _ACTIVE_RUN_TASKS.pop(key, None)

    async def _execute_active(
        self, project_id: str, run: dict[str, Any], user_id: str
    ) -> dict[str, Any]:
        run_id = run["id"]
        context = self._project_context(project_id)
        used_tokens = int(run.get("used_tokens", 0))
        budget = int(run.get("budget_tokens", 100000))
        max_parallel = max(1, int(run.get("max_parallel", 2)))

        # 每轮重新查询：把 P2 运行中派生的子任务自然纳入调度。
        while True:
            current = self.get_run(project_id, run_id)
            if current["status"] in TERMINAL_RUN_STATUS:
                return current
            tasks = current["tasks"]
            summary = self._summary_task(tasks)
            workers = [t for t in tasks if summary is None or t["id"] != summary["id"]]
            by_id = {t["id"]: t for t in tasks}
            id_by_pos = {t["position"]: t["id"] for t in tasks}
            pending = [t for t in workers if t["status"] == "pending"]
            if not pending:
                break

            completed_ids = {t["id"] for t in workers if t["status"] == "completed"}
            failed_ids = {t["id"] for t in workers if t["status"] == "failed"}
            waiting_ids = {t["id"] for t in workers if t["status"] == "waiting_confirmation"}

            ready: list[dict[str, Any]] = []
            stalled = False
            for task in pending:
                deps = self._resolve_deps(task, by_id, id_by_pos)
                if any(d in failed_ids or d in waiting_ids for d in deps):
                    self._update_task(task["id"], "failed", "依赖任务未完成")
                    failed_ids.add(task["id"])
                    stalled = True
                elif all(d in completed_ids for d in deps):
                    ready.append(task)

            if waiting_ids:
                break
            if not ready:
                if not stalled:
                    # 依赖成环或依赖缺失：全部置失败，避免死循环。
                    for task in pending:
                        self._update_task(task["id"], "failed", "依赖无法满足")
                continue
            if used_tokens >= budget:
                for task in ready:
                    self._update_task(task["id"], "failed", "token 预算已用尽")
                continue

            wave = ready[:max_parallel]
            results = await asyncio.gather(*[
                self._execute_task(task, run_id, project_id, user_id, context, current["user_text"])
                for task in wave
            ])

            state = self.db.query(
                "SELECT status FROM team_run WHERE id = ? AND tenant_id = ?",
                (run_id, self.tenant_id),
            )
            if state and str(state[0][0]) == "cancelled":
                return self.get_run(project_id, run_id)

            for task, text, error, interrupt, session_id, tokens in results:
                used_tokens += tokens
                if session_id:
                    self.db.execute(
                        "UPDATE team_task SET session_id = ?, interrupt_json = ? "
                        "WHERE id = ? AND tenant_id = ?",
                        (session_id, json.dumps(interrupt or {}, ensure_ascii=False),
                         task["id"], self.tenant_id),
                    )
                if text:
                    self._update_task(task["id"], "completed", text)
                elif interrupt:
                    self._update_task(task["id"], "waiting_confirmation", "需要人工确认后才能继续")
                else:
                    self._update_task(task["id"], "failed", error or "未返回结果")
            self.db.execute(
                "UPDATE team_run SET used_tokens = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
                (used_tokens, self._now(), run_id, self.tenant_id),
            )

        current = self.get_run(project_id, run_id)
        if current["status"] in TERMINAL_RUN_STATUS:
            return current
        tasks = current["tasks"]
        summary = self._summary_task(tasks)
        workers = [t for t in tasks if summary is None or t["id"] != summary["id"]]

        if any(t["status"] == "waiting_confirmation" for t in workers):
            waiting_titles = "、".join(
                t["title"] for t in workers if t["status"] == "waiting_confirmation"
            )
            self._persist_run_notice(
                run_id, "waiting_confirmation",
                f"子任务需要人工确认后才会继续：{waiting_titles}",
            )
            self.db.execute(
                "UPDATE team_run SET status = 'waiting_confirmation', updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (self._now(), run_id, self.tenant_id),
            )
            return self.get_run(project_id, run_id)

        failed = [t for t in workers if t["status"] == "failed"]
        if workers and len(failed) == len(workers):
            detail = "\n\n".join(
                f"### {t['title']}\n{t.get('result') or '子任务未完成'}" for t in failed
            )
            if summary is not None and summary["status"] not in TERMINAL_RUN_STATUS:
                self._update_task(summary["id"], "failed", "全部执行子任务失败，无法汇总")
            self._persist_run_notice(run_id, "failed", detail)
            self.db.execute(
                "UPDATE team_run SET status = 'failed', result = ?, used_tokens = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (detail, used_tokens, self._now(), run_id, self.tenant_id),
            )
            self.project_store.touch(project_id)
            return self.get_run(project_id, run_id)
        # 主管汇总：动态流程里 summary 任务已完成则直接用其结果；
        # 否则由主管 LLM 基于各专员产出合成最终报告，避免把子任务原文塞进主消息。
        if summary and summary["status"] == "completed" and (summary.get("result") or "").strip():
            summary_text = summary["result"]
            synth_tokens = 0
        else:
            summary_text, synth_tokens = await self._synthesize(
                current["user_text"], workers, current["supervisor_id"]
            )
            used_tokens += synth_tokens
            if summary and summary["status"] != "completed":
                for task in workers:
                    self.db.execute(
                        "INSERT INTO team_handoff (id, run_id, from_task_id, to_task_id, from_employee_id, "
                        "to_employee_id, content, created_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?)",
                        (uuid.uuid4().hex, run_id, task["id"], summary["id"], task["employee_id"],
                         current["supervisor_id"], task["result"], self._now(), self.tenant_id),
                    )
                self._update_task(summary["id"], "completed", summary_text)

        final_status = "partial" if failed else "completed"
        self._persist_run_notice(run_id, final_status, summary_text)
        self.db.execute(
            "UPDATE team_run SET status = ?, result = ?, used_tokens = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (final_status, summary_text, used_tokens, self._now(), run_id, self.tenant_id),
        )
        self.project_store.touch(project_id)
        return self.get_run(project_id, run_id)

    async def _synthesize(self, user_text: str, workers: list[dict[str, Any]],
                          supervisor_id: str) -> tuple[str, int]:
        """主管基于各专员产出合成最终交付报告，返回 (文本, 消耗 token)。"""
        if not workers:
            return self._build_summary(user_text, workers), 0
        try:
            from cangqing_product.runtime.kernel.llm import get_model

            blocks = []
            for t in workers:
                body = (t.get("result") or "（未完成）").strip()
                if t["status"] == "failed":
                    body = f"（失败）{body}"
                blocks.append(f"【{t.get('title', '')}】{body}")
            prompt = (
                "你是团队主管。下面是各专员子任务的产出，请汇总成一份结构清晰的最终交付报告："
                "保留关键结论、数据和可执行项，去掉重复，不要逐段罗列每个子任务的原始输出。"
                "如有专员生成了文件，在报告末尾用「交付文件」小节列出相对路径。\n\n"
                f"用户需求：{user_text}\n\n各子任务产出：\n" + "\n\n".join(blocks)
            )
            reply = await asyncio.wait_for(
                get_model(db=self.db, tenant_id=self.tenant_id).ainvoke(
                    [{"role": "user", "content": prompt}],
                ), timeout=60
            )
            tokens = int((reply.usage or {}).get("total_tokens") or 0)
            text = (reply.text or "").strip()
            if text:
                return text, tokens
        except Exception:  # noqa: BLE001
            pass
        return self._build_summary(user_text, workers), 0

    @staticmethod
    def _build_summary(user_text: str, workers: list[dict[str, Any]]) -> str:
        parts = ["## 团队任务结果", f"**需求**：{user_text}"]
        for task in workers:
            body = task["result"] or "（未完成）"
            if task["status"] == "failed":
                body = f"（失败）{body}"
            parts.extend([f"### {task['title']}", body])
        return "\n\n".join(parts)

    @staticmethod
    def _summary_task(tasks: list[dict[str, Any]]) -> dict[str, Any] | None:
        planner = [t for t in tasks if t.get("created_by", "planner") == "planner"]
        if not planner:
            return tasks[-1] if tasks else None
        return max(planner, key=lambda t: int(t.get("position", 0)))

    @staticmethod
    def _resolve_deps(
        task: dict[str, Any], by_id: dict[str, dict[str, Any]], id_by_pos: dict[int, str]
    ) -> list[str]:
        deps: list[str] = []
        for token in str(task.get("depends_on") or "").split(","):
            token = token.strip()
            if not token:
                continue
            if token in by_id:
                deps.append(token)
            elif token.isdigit():
                target = id_by_pos.get(int(token))
                if target:
                    deps.append(target)
        return list(dict.fromkeys(deps))

    async def _execute_task(self, task: dict[str, Any], run_id: str, project_id: str,
                            user_id: str, context: str, user_text: str
                            ) -> tuple[dict[str, Any], str | None, str | None, dict | None, str | None, int]:
        self._update_task(task["id"], "running", "")
        try:
            material = f"\n\n项目工作区材料：\n{context}" if context else ""
            prompt = str(task.get("prompt") or "").strip()
            is_summary = "汇总" in str(task.get("role") or "")
            if is_summary:
                instruction = (
                    "子任务：汇总交付\n\n"
                    "你是团队主管，下面是各专员已完成的子任务产出。请把它们汇总成一份"
                    "结构清晰、面向用户的最终交付报告：保留关键结论、数据和可执行项，"
                    "去掉重复，不要逐段复制粘贴各专员的原始输出。"
                    "如有专员生成了文件，在报告末尾用「交付文件」小节列出相对路径。"
                )
                tail = ""
            else:
                instruction = (
                    f"子任务：{task.get('title', '')}\n\n完整执行指令：\n{prompt}"
                    if prompt else f"子任务：{task.get('title', '')}"
                )
                tail = (
                    "只输出你负责部分的专业结果，不要重复用户原文。"
                    "如需产出文件，请使用 project.write_file / project.rename_file / "
                    "project.delete_file / office.write_docx 等工具生成待审查的文件变更，"
                    "接受后才成为正式文件，并在结果中说明提交了哪些文件变更。"
                    "如果确实需要另一名专员补做一小块工作，可调用 team.spawn_task 派生有界子任务。"
                )
            result = await self.runner.run(
                task["employee_id"],
                f"你是团队中的 {task['role']}。{instruction}\n\n"
                f"用户原始需求：\n{user_text}{material}\n\n{tail}".rstrip(),
                channel="team", chat_id=f"team:{run_id}:{task['position']}", user_id=user_id,
                extra_tools=self._spawn_tools(project_id, run_id, task),
                project_id=project_id,
                origin_type="team_task", origin_id=str(task.get("id") or ""),
                origin_meta={
                    "team_run_id": str(run_id),
                    "team_task_id": str(task.get("id") or ""),
                    "specialist_id": str(task.get("employee_id") or ""),
                },
            )
            tokens = 0
            for event in getattr(result, "events", []) or []:
                try:
                    tokens += int((event.get("payload") or {}).get("usage", {}).get("total_tokens") or 0)
                except Exception:  # noqa: BLE001
                    pass
            if getattr(result, "status", "") == "interrupted":
                return task, None, None, (result.interrupts or [{}])[0], getattr(result, "session_id", None), tokens
            text = (result.final_text or "").strip()
            return task, text or None, None if text else "未返回结果", None, getattr(result, "session_id", None), tokens
        except Exception as e:  # noqa: BLE001
            detail = str(e).strip()
            error = f"{type(e).__name__}: {detail}" if detail else type(e).__name__
            return task, None, error, None, None, 0

    # ------------------------------------------------------------ 动态派生
    def _spawn_tools(self, project_id: str, run_id: str, parent: dict[str, Any]
                     ) -> tuple[list[ToolSpec], dict[str, Any]]:
        spec = ToolSpec(
            name="team.spawn_task",
            description=(
                "在当前团队任务中派生一个子任务，交给本次团队里的专员执行。"
                "工具立即返回 task_id，不阻塞当前任务；子任务默认在你完成后执行。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "子任务标题"},
                    "role": {"type": "string", "description": "子任务角色说明"},
                    "employee_id": {"type": "string", "description": "执行专员 id，缺省为自己"},
                    "prompt": {"type": "string", "description": "交给该专员的完整指令"},
                    "depends_on": {
                        "type": "array", "items": {"type": "string"},
                        "description": "可选依赖任务 id；缺省依赖当前任务",
                    },
                },
                "required": ["title"],
            },
        )

        async def _spawn(tool_call: Any) -> Any:
            return self._spawn_task(run_id, parent, dict(tool_call.args or {}))

        return [spec], {"team.spawn_task": _spawn}

    def _spawn_task(self, run_id: str, parent: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
        title = str(args.get("title") or "").strip()
        if not title:
            return {"ok": False, "error": "title 必填"}
        depth = int(parent.get("depth", 0)) + 1
        if depth > MAX_TASK_DEPTH:
            return {"ok": False, "error": f"子任务深度超过上限 {MAX_TASK_DEPTH}"}
        count = self.db.query(
            "SELECT COUNT(*) FROM team_task WHERE run_id = ? AND created_by = 'agent' "
            "AND tenant_id = ?", (run_id, self.tenant_id)
        )
        if count and int(count[0][0]) >= MAX_DYNAMIC_TASKS:
            return {"ok": False, "error": f"动态子任务数量超过上限 {MAX_DYNAMIC_TASKS}"}
        run_rows = self.db.query(
            "SELECT specialist_ids FROM team_run WHERE id = ? AND tenant_id = ?",
            (run_id, self.tenant_id),
        )
        if not run_rows:
            return {"ok": False, "error": "团队任务不存在"}
        specialists = json.loads(run_rows[0][0] or "[]")
        employee_id = str(args.get("employee_id") or parent.get("employee_id") or "")
        if employee_id not in specialists:
            return {"ok": False, "error": f"专员不在本次团队内: {employee_id}"}

        raw_deps = args.get("depends_on") or [parent["id"]]
        if isinstance(raw_deps, str):
            raw_deps = [x for x in raw_deps.split(",") if x.strip()]
        deps: list[str] = []
        for value in raw_deps:
            token = str(value).strip()
            if not token:
                continue
            rows = self.db.query(
                "SELECT id FROM team_task WHERE id = ? AND run_id = ? AND tenant_id = ?",
                (token, run_id, self.tenant_id),
            )
            if rows:
                deps.append(token)
        if not deps:
            deps = [str(parent["id"])]

        rows = self.db.query(
            "SELECT COALESCE(MAX(position), -1) FROM team_task "
            "WHERE run_id = ? AND tenant_id = ?",
            (run_id, self.tenant_id),
        )
        position = int(rows[0][0]) + 1 if rows else 0
        task_id = uuid.uuid4().hex
        now = self._now()
        prompt = str(args.get("prompt") or args.get("role") or title)
        role = str(args.get("role") or "specialist")[:200]
        self.db.execute(
            "INSERT INTO team_task (id, run_id, title, role, employee_id, depends_on, status, "
            "result, position, created_at, updated_at, parent_task_id, depth, created_by, prompt, tenant_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, run_id, title[:80], role, employee_id, ",".join(deps),
             "pending", "", position, now, now, parent["id"], depth, "agent", prompt, self.tenant_id),
        )
        self.db.execute(
            "UPDATE team_run SET updated_at = ? WHERE id = ? AND tenant_id = ?",
            (now, run_id, self.tenant_id),
        )
        return {"ok": True, "task_id": task_id, "depth": depth,
                "note": "子任务已加入队列，会在依赖完成后自动执行"}

    async def resume_task(self, project_id: str, run_id: str, task_id: str, answer: str,
                          user_id: str) -> dict[str, Any]:
        run = self.get_run(project_id, run_id)
        task = next((t for t in run["tasks"] if t["id"] == task_id), None)
        if task is None:
            raise TeamError("团队子任务不存在")
        if task.get("status") != "waiting_confirmation" or not task.get("session_id"):
            raise TeamError("该子任务不在待确认状态")
        result = await self.runner.resume(task["session_id"], answer, user_id=user_id)
        if getattr(result, "status", "") == "interrupted":
            self._update_task(task_id, "waiting_confirmation", "仍需人工确认")
        elif result.final_text:
            self._update_task(task_id, "completed", result.final_text)
        else:
            self._update_task(task_id, "failed", "确认后未返回结果")
        return await self._execute(project_id, self.get_run(project_id, run_id), user_id)

    # ---------------------------------------------------------------- cancel
    def cancel(self, project_id: str, run_id: str) -> dict[str, Any]:
        run = self.get_run(project_id, run_id)
        if run["status"] in TERMINAL_RUN_STATUS:
            return run
        now = self._now()
        self.db.execute(
            "UPDATE team_task SET status = 'cancelled', updated_at = ? "
            "WHERE run_id = ? AND tenant_id = ? "
            "AND status IN ('pending', 'running', 'waiting_confirmation')",
            (now, run_id, self.tenant_id),
        )
        self.db.execute(
            "UPDATE team_run SET status = 'cancelled', updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (now, run_id, self.tenant_id),
        )
        active = _ACTIVE_RUN_TASKS.get((self.tenant_id, run_id))
        if active is not None and not active.done():
            # 取消当前波次的 gather；CancelledError 不应被后台 Exception 处理器
            # 改写成 failed，也不会继续执行后续依赖波次。
            active.cancel()
        self._persist_run_notice(run_id, "cancelled", "任务已取消，未完成的子任务已停止。")
        return self.get_run(project_id, run_id)

    # ------------------------------------------------------------------ util
    def _append_session_message(self, session_id: str, role: str, content: str) -> None:
        """把团队任务用户需求/结果回写到会话消息（失败不阻断任务本身）。"""
        try:
            self.project_store.append_message(session_id, role, content)
        except Exception:  # noqa: BLE001 - 会话回写失败仅记录
            logger.exception("团队任务会话消息回写失败 session=%s", session_id)

    def _persist_run_notice(self, run_id: str, status: str, summary: str) -> None:
        """把团队任务最终状态作为 assistant 消息回写到绑定的会话。"""
        rows = self.db.query(
            "SELECT session_id, user_text, result FROM team_run "
            "WHERE id = ? AND tenant_id = ?",
            (run_id, self.tenant_id),
        )
        if not rows or not rows[0][0]:
            return
        label = RUN_STATUS_LABELS.get(status, status)
        user_text = str(rows[0][1] or "").strip()
        body = (summary or str(rows[0][2] or "")).strip()
        lines = [f"**团队任务{label}**"]
        if user_text:
            lines.append(f"需求：{user_text}")
        if body:
            lines.append(body)
        self._append_session_message(str(rows[0][0]), "assistant", "\n\n".join(lines))

    def _update_task(self, task_id: str, status: str, result: str) -> None:
        self.db.execute(
            "UPDATE team_task SET status = ?, result = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (status, result, self._now(), task_id, self.tenant_id),
        )

    def _project_context(self, project_id: str, max_chars: int = 8000) -> str:
        try:
            files = self.project_store.list_files(project_id)
        except Exception:  # noqa: BLE001
            return ""
        from cangqing_product.runtime.kernel.knowledge.ingest import (
            auto_ingest_threshold_bytes,
        )

        threshold = auto_ingest_threshold_bytes()
        try:
            from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

            ingested = KnowledgeStore(self.db, tenant_id=self.tenant_id).find_ingested_attachments(
                project_id
            )
        except Exception:  # noqa: BLE001 - 知识库异常不影响项目上下文
            ingested = {}
        parts: list[str] = []
        used = 0
        for item in files[:6]:
            path = str(item["path"])
            size = int(item.get("size") or 0)
            info = ingested.get(path)
            if info:
                parts.append(
                    f"- {path}（{size} bytes，已切片存入知识库共 {info.get('chunk_count', 0)} 段，"
                    "请用 kb.search 检索相关片段）"
                )
                continue
            if threshold > 0 and size > threshold:
                # 大附件不自动注入正文，避免团队任务上下文被撑爆。
                parts.append(
                    f"- {path}（{size} bytes，文件较大，正文未自动注入）"
                )
                continue
            parts.append(f"- {path}（{item['size']} bytes）")
            try:
                extracted = self.project_store.extract_text(project_id, path)["text"]
            except Exception:  # noqa: BLE001
                continue
            chunk = extracted[:4000]
            parts.append(f"【{path}】\n{chunk}")
            used += len(chunk)
            if used >= max_chars:
                break
        return "\n".join(parts)[:max_chars]

    async def _plan(self, user_text: str, supervisor_id: str, specialist_ids: list[str]
                    ) -> tuple[list[dict[str, Any]] | None, int]:
        """返回 (任务规划, 规划阶段消耗 token)。规划失败时任务为 None。"""
        if not self.enable_planner:
            return None, 0
        try:
            from cangqing_product.runtime.kernel.llm import get_model

            placeholders = ",".join("?" for _ in specialist_ids)
            rows = self.db.query(
                f"SELECT id, name FROM employee WHERE tenant_id = ? AND id IN ({placeholders})",
                (self.tenant_id, *specialist_ids),
            )
            names = {str(r[0]): str(r[1]) for r in rows}
            count = len(specialist_ids)
            roster = "\n".join(
                f"专员 {index}：{emp_id} / {names.get(emp_id, '')}"
                for index, emp_id in enumerate(specialist_ids)
            )
            prompt = (
                f"你是团队主管。把需求拆成恰好 {count} 个可分配给专员的子任务，"
                f"depends_on 用任务索引（0-{count - 1}）表示依赖，可以是空数组。\n"
                f"需求：{user_text}\n{roster}\n"
                '只输出 JSON：{"tasks":[{"title":"...","role":"...","specialist_id":"...","depends_on":[]}]}\n'
                f"specialist_id 必须来自上面的专员 id；depends_on 只能引用其他任务索引，且不能成环。"
            )
            reply = await asyncio.wait_for(
                get_model(db=self.db, tenant_id=self.tenant_id).ainvoke(
                    [{"role": "user", "content": prompt}],
                ), timeout=30,
            )
            planner_tokens = int((reply.usage or {}).get("total_tokens") or 0)
            raw = (reply.text or "").strip()
            if raw.startswith("```"):
                raw = raw.strip("`").removeprefix("json").strip()
            data = json.loads(raw)
            tasks = data.get("tasks") if isinstance(data, dict) else None
            if not isinstance(tasks, list) or len(tasks) != count:
                return None, planner_tokens
            out: list[dict[str, Any]] = []
            deps_map: dict[int, list[int]] = {}
            for index, task in enumerate(tasks):
                sid = str(task.get("specialist_id") or "")
                if sid not in specialist_ids:
                    return None, planner_tokens
                deps = sorted({
                    int(x) for x in task.get("depends_on", [])
                    if str(x).isdigit() and 0 <= int(x) < count and int(x) != index
                })
                deps_map[index] = deps
                out.append({"title": str(task.get("title") or f"子任务 {index + 1}")[:80],
                            "role": str(task.get("role") or "specialist")[:200],
                            "employee_id": sid, "depends_on": deps})
            if self._has_cycle(count, deps_map):
                return None, planner_tokens
            return out, planner_tokens
        except Exception:  # noqa: BLE001
            return None, 0

    def audit_ids(self, run_id: str) -> list[str]:
        """返回本团队各执行会话的审计事件 ID，供 Core run_finished 关联。"""
        sessions = self.db.query(
            "SELECT DISTINCT session_id FROM team_task "
            "WHERE run_id = ? AND tenant_id = ? AND session_id IS NOT NULL AND session_id <> ''",
            (run_id, self.tenant_id),
        )
        session_ids = [str(row[0]) for row in sessions if row and row[0]]
        if not session_ids:
            return []
        placeholders = ",".join("?" for _ in session_ids)
        rows = self.db.query(
            f"SELECT event_id FROM audit_event WHERE tenant_id = ? "
            f"AND session_id IN ({placeholders}) ORDER BY ts",
            (self.tenant_id, *session_ids),
        )
        return [str(row[0]) for row in rows if row and row[0]]

    def get_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT id, project_id, session_id, user_text, supervisor_id, specialist_ids, status, result, "
            "created_at, updated_at, budget_tokens, used_tokens, max_parallel FROM team_run "
            "WHERE id = ? AND project_id = ? AND tenant_id = ?",
            (run_id, project_id, self.tenant_id))
        if not rows:
            raise TeamRunNotFound("团队任务不存在")
        r = rows[0]
        tasks = self.db.query(
            "SELECT id, title, role, employee_id, depends_on, status, result, position, "
            "created_at, updated_at, session_id, interrupt_json, parent_task_id, depth, created_by, prompt "
            "FROM team_task WHERE run_id = ? AND tenant_id = ? ORDER BY position",
            (run_id, self.tenant_id))
        handoffs = self.db.query(
            "SELECT id, from_task_id, to_task_id, from_employee_id, to_employee_id, content, created_at "
            "FROM team_handoff WHERE run_id = ? AND tenant_id = ? ORDER BY created_at",
            (run_id, self.tenant_id))
        return {
            "id": r[0], "project_id": r[1], "session_id": r[2], "user_text": r[3],
            "supervisor_id": r[4], "specialist_ids": json.loads(r[5] or "[]"),
            "status": r[6], "result": r[7], "created_at": str(r[8]), "updated_at": str(r[9]),
            "budget_tokens": int(r[10]), "used_tokens": int(r[11]), "max_parallel": int(r[12]),
            "tasks": [
                {"id": t[0], "title": t[1], "role": t[2], "employee_id": t[3], "depends_on": t[4],
                 "status": t[5], "result": t[6], "position": int(t[7]),
                 "created_at": str(t[8]), "updated_at": str(t[9]),
                 "session_id": t[10], "interrupt": json.loads(t[11] or "{}"),
                 "parent_task_id": t[12], "depth": int(t[13] or 0),
                 "created_by": t[14] or "planner", "prompt": t[15] or ""}
                for t in tasks
            ],
            "handoffs": [
                {"id": h[0], "from_task_id": h[1], "to_task_id": h[2], "from_employee_id": h[3],
                 "to_employee_id": h[4], "content": h[5], "created_at": str(h[6])}
                for h in handoffs
            ],
        }

    def list_runs(
        self, project_id: str, limit: int = 20, session_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if session_id:
            rows = self.db.query(
                "SELECT id FROM team_run WHERE project_id = ? AND session_id = ? AND tenant_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (project_id, session_id, self.tenant_id, limit),
            )
        else:
            rows = self.db.query(
                "SELECT id FROM team_run WHERE project_id = ? AND tenant_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (project_id, self.tenant_id, limit),
            )
        return [self.get_run(project_id, str(r[0])) for r in rows]
