"""调度组件运行时（docs/39）：租约互斥 → 领取到期任务 → 发起对话 → 记录结果。

放在 services 层（而非 kernel）：执行一轮需要渠道 inbox，kernel 不反向依赖渠道层。
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.channels.base import ChannelEnvelope
from cangqing_product.runtime.channels.inbox import RunnerInbox
from cangqing_product.runtime.kernel.scheduler.cron import next_run
from cangqing_product.runtime.kernel.scheduler.store import ScheduleStore
from cangqing_product.runtime.storage.db import Database

logger = logging.getLogger("cangqing_product.runtime.scheduler")


class SchedulerService:
    """单实例调度循环（租约保证同一时刻只有一个进程执行）。"""

    def __init__(
        self,
        db: Database,
        *,
        runner: Any | None = None,
        tick_seconds: float | None = None,
        lease_seconds: int | None = None,
        owner: str | None = None,
    ) -> None:
        self.db = db
        self.store = ScheduleStore(db)
        self.runner = runner
        self._tenant_runners: dict[str, Any] = {}
        self.tick_seconds = float(
            tick_seconds
            if tick_seconds is not None
            else os.environ.get("CQ_SCHEDULER_TICK_SECONDS", 20)
        )
        self.lease_seconds = int(
            lease_seconds
            if lease_seconds is not None
            else os.environ.get("CQ_SCHEDULER_LEASE_SECONDS", 60)
        )
        self.owner = owner or f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self._stopped = False

    # ---------------------------------------------------------------- 循环
    async def run_forever(self) -> None:
        logger.info("调度循环启动 owner=%s tick=%ss", self.owner, self.tick_seconds)
        while not self._stopped:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单次 tick 失败不终止循环
                logger.exception("调度 tick 失败")
            await asyncio.sleep(max(1.0, self.tick_seconds))

    async def stop(self) -> None:
        self._stopped = True
        self.store.release_lease(self.owner)
        runners = list(self._tenant_runners.values())
        if self.runner is not None:
            runners.append(self.runner)
        for runner in runners:
            if hasattr(runner, "aclose"):
                await runner.aclose()

    # ------------------------------------------------------------------ tick
    async def tick(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """扫描并执行到期任务；返回本次实际执行的摘要列表。"""
        if not self.store.acquire_lease(self.owner, self.lease_seconds):
            return []
        moment = now or datetime.now(timezone.utc)
        executed: list[dict[str, Any]] = []
        for item in self.store.due(moment.isoformat(), all_tenants=True):
            upcoming = next_run(item["cron"], moment, item["timezone"])
            tenant = str(item["tenant_id"])
            store = self.store.for_tenant(tenant)
            if not store.claim(
                item["id"], str(item["next_run_at"]),
                upcoming.astimezone(timezone.utc).isoformat() if upcoming else None,
                moment.isoformat(),
            ):
                continue  # 其他实例已领取或已被修改
            result = await self._execute(item, store)
            executed.append(result)
        try:
            await asyncio.to_thread(self.run_background_jobs)
        except Exception:  # noqa: BLE001 - 统一后台任务扫描失败不影响定时任务心跳
            logger.warning("统一后台任务扫描失败", exc_info=True)
        return executed

    def run_background_jobs(self, *, limit: int = 20) -> dict[str, int]:
        """统一后台任务维护扫描（复用 background_job；含 O5 知识加工/索引补偿）。

        缺少常驻 worker 时在原 Scheduler 心跳内补齐触发与恢复能力，不另建任务系统。
        """
        from cangqing_product import background_jobs as jobs

        total: dict[str, int] = {}
        for tenant in jobs.due_tenants(self.db, limit=50):
            database = self.db if tenant == self.db.tenant_id else self.db.for_tenant(tenant)
            try:
                summary = jobs.run_due_for_tenant(tenant, db=database, limit=limit)
            finally:
                if database is not self.db:
                    try:
                        database.close()
                    except Exception:  # noqa: BLE001
                        pass
            for key, value in summary.items():
                total[key] = total.get(key, 0) + int(value or 0)
        return total

    # --------------------------------------------------------------- 结果推送
    def _push_result(
        self, item: dict[str, Any], text: str, run_id: str, store: ScheduleStore,
    ) -> None:
        """任务成功且有推送目标时写入 channel_outbox（跨进程由渠道宿主投递）。

        推送失败不影响定时任务本身的状态；幂等键按 run_id 生成，避免同一
        次执行重试时重复发消息。
        """
        channel = str(item.get("target_channel") or "").strip()
        chat_id = str(item.get("target_chat_id") or "").strip()
        if not channel or not chat_id:
            return
        try:
            from cangqing_product.runtime.channels.outbox import ChannelOutboxStore

            ChannelOutboxStore(store.db).enqueue(
                channel_name=channel,
                chat_id=chat_id,
                content=text,
                account_id=str(item.get("target_account_id") or "") or None,
                idempotency_key=f"schedule:{run_id}",
                source="schedule",
                source_id=str(item["id"]),
                created_by="scheduler",
            )
        except Exception:  # noqa: BLE001 - 推送入队失败不改变任务结果
            logger.exception("定时任务结果入队失败 schedule=%s", item.get("id"))

    # --------------------------------------------------------------- 执行一轮
    async def _execute(self, item: dict[str, Any], store: ScheduleStore) -> dict[str, Any]:
        schedule_id = str(item["id"])
        projects = store.projects
        missing = projects.get(str(item["project_id"]), include_archived=True) is None
        archived = not missing and projects.get(str(item["project_id"])) is None
        if missing or archived:
            error = "项目不存在" if missing else "项目已归档"
            run_id = store.start_run(schedule_id, None)
            store.finish(schedule_id, "error", error)
            store.finish_run(run_id, "error", error)
            store.db.execute(
                "UPDATE schedule SET enabled = 0 WHERE id = ? AND tenant_id = ?",
                (schedule_id, store.db.tenant_id),
            )
            return {"schedule_id": schedule_id, "status": "error", "error": error}
        session_id = self._ensure_session(item, store)
        run_id = store.start_run(schedule_id, session_id)
        project = projects.get(str(item["project_id"])) or {}
        employee_id = str(item["employee_id"] or project.get("employee_id") or "")
        prompt = str(item["prompt"])
        try:
            projects.append_message(session_id, "user", prompt)
            result = await self._deliver(
                {**item, "_schedule_run_id": run_id}, employee_id, session_id,
            )
            status = str(getattr(result, "status", "completed") or "completed")
            if status == "interrupted":
                raise RuntimeError("执行等待人工确认，定时任务不会自动恢复")
            if status != "completed":
                raise RuntimeError(f"执行状态异常: {status}")
            final_text = str(getattr(result, "final_text", "") or "").strip()
            if not final_text:
                raise RuntimeError("执行完成但未返回文本")
            try:
                turn_key = f"schedule:{schedule_id}:{run_id}"
                rows = store.db.query(
                    "SELECT COUNT(*) FROM artifact_change_set cs WHERE cs.tenant_id = ? "
                    "AND cs.project_id = ? AND cs.origin_type = 'schedule' "
                    "AND cs.origin_id = ? AND cs.turn_key = ? "
                    "AND EXISTS (SELECT 1 FROM artifact_file_change i WHERE i.change_set_id = cs.id "
                    "AND i.tenant_id = cs.tenant_id AND i.status IN ('pending', 'conflict'))",
                    (store.db.tenant_id, str(item["project_id"]), schedule_id, turn_key),
                )
                pending_changes = int(rows[0][0] or 0) if rows else 0
                if pending_changes > 0:
                    final_text = f"{final_text}\n\n（有 {pending_changes} 个待审查文件变更）"
            except Exception:  # noqa: BLE001 - 统计失败不影响定时任务结果
                logger.debug("定时任务待审查变更统计失败 schedule=%s", schedule_id, exc_info=True)
            projects.append_message(session_id, "assistant", final_text)
            self._push_result(item, final_text, run_id, store)
            store.finish(schedule_id, "ok")
            store.finish_run(run_id, "ok")
            logger.info(
                "定时任务完成 schedule=%s session=%s employee=%s",
                schedule_id, session_id, employee_id,
            )
            return {"schedule_id": schedule_id, "session_id": session_id,
                    "status": "ok"}
        except Exception as exc:  # noqa: BLE001 - 单任务失败不影响后续周期
            logger.exception("定时任务失败 schedule=%s", schedule_id)
            store.finish(schedule_id, "error", str(exc))
            store.finish_run(run_id, "error", str(exc))
            return {"schedule_id": schedule_id, "session_id": session_id,
                    "status": "error", "error": str(exc)}

    async def _deliver(self, item: dict[str, Any], employee_id: str,
                       session_id: str) -> Any:
        if not employee_id:
            raise RuntimeError("没有可用的执行者")
        if self.runner is None:
            from cangqing_product.runtime.kernel.runner.executor import KernelRunner

            self.runner = KernelRunner(self.db)
        envelope = ChannelEnvelope(
            channel="scheduler",
            chat_id=f"schedule:{item['id']}",
            sender="scheduler",
            msg_type="text",
            content=str(item["prompt"]),
            raw={"schedule_id": item["id"]},
        )
        tenant = str(item["tenant_id"])
        runner = self.runner
        injected_tenant = getattr(runner, "tenant_id", None)
        if runner is not None and injected_tenant not in (None, tenant):
            runner = None
        if runner is None:
            runner = self._tenant_runners.get(tenant)
        if runner is None:
            from cangqing_product.runtime.kernel.runner.executor import KernelRunner

            runner = KernelRunner(self.db, tenant_id=tenant)
            self._tenant_runners[tenant] = runner
        from cangqing_product.runtime.kernel.projects.changes import ChangeContext

        schedule_id = str(item.get("id") or "")
        schedule_run_id = str(item.get("_schedule_run_id") or "")
        change_context = ChangeContext(
            session_id=session_id, employee_id=employee_id, user_id="scheduler",
            origin_type="schedule", origin_id=schedule_id,
            origin_meta={
                "schedule_run_id": schedule_run_id,
                "session_id": session_id,
            },
            turn_key=f"schedule:{schedule_id}:{schedule_run_id or uuid.uuid4().hex}",
        )
        return await RunnerInbox(runner)(
            employee_id, envelope, session_id=session_id,
            change_context=change_context,
        )

    # --------------------------------------------------------------- 专属会话
    def _ensure_session(self, item: dict[str, Any], store: ScheduleStore) -> str:
        schedule_id = str(item["id"])
        session_id = item.get("session_id")
        if session_id:
            rows = store.db.query(
                "SELECT id FROM session WHERE id = ? AND project_id = ? AND tenant_id = ?",
                (session_id, item["project_id"], store.tenant_id),
            )
            if rows:
                return str(session_id)
        project_id = str(item["project_id"])
        session = store.projects.create_session(project_id, "scheduler")
        session_id = str(session["session_id"])
        employee_id = item.get("employee_id")
        if employee_id:
            store.db.execute(
                "UPDATE session SET employee_id = ? WHERE id = ? AND tenant_id = ?",
                (employee_id, session_id, store.tenant_id),
            )
        store.set_session(schedule_id, session_id)
        logger.info("定时任务创建专属会话 schedule=%s session=%s",
                    schedule_id, session_id)
        return session_id
