"""In-process run state, event replay and idempotency.

This is the M0/M1 executable baseline.  It is intentionally not presented as
durable production storage: process restart loses runs and event history.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import logging
import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from cangqing_core.errors import CoreError
from cangqing_core.persistence import LeaseFenced
from cangqing_core.executor import (
    ApprovalRequested,
    ExecutionContext,
    Executor,
    EventSink,
    new_run_id,
)
logger = logging.getLogger(__name__)

from cangqing_core.schemas import (
    Artifact,
    CoreEvent,
    CoreRequest,
    ErrorDetail,
    RunStatusResponse,
)

TERMINAL = {"completed", "failed", "cancelled"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


@dataclass
class RunRecord:
    run_id: str
    tenant_id: str
    request: CoreRequest
    status: str = "queued"
    created_at: datetime = field(default_factory=utcnow)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    conversation_id: str | None = None
    events: list[CoreEvent] = field(default_factory=list)
    artifacts: list[Artifact] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    audit_ids: list[str] = field(default_factory=list)
    error: ErrorDetail | None = None
    approval_id: str | None = None
    processed_approvals: set[str] = field(default_factory=set)
    resume: dict[str, Any] | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    subscribers: set[asyncio.Queue] = field(default_factory=set)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    last_seq: int = -1
    restored: bool = False
    owner_instance: str | None = None
    heartbeat_task: asyncio.Task | None = None
    lease_lost: bool = False
    cancel_hook_called: bool = False

    def status_model(self) -> RunStatusResponse:
        return RunStatusResponse(
            run_id=self.run_id,
            status=self.status,  # type: ignore[arg-type]
            created_at=self.created_at,
            conversation_id=self.conversation_id,
            approval_id=self.approval_id,
            started_at=self.started_at,
            ended_at=self.ended_at,
            usage=self.usage,
            audit_ids=self.audit_ids,
            error=self.error,
        )

    def accepted(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "created_at": _iso(self.created_at),
            "events_url": f"/v1/runs/{self.run_id}/events",
        }


class RunStore:
    def __init__(
        self, executor: Executor, *, event_buffer: int = 2000,
        persistence: Any | None = None,
        instance_id: str | None = None,
        lease_seconds: float | None = None,
        recovery_interval: float | None = None,
    ) -> None:
        self.executor = executor
        self.event_buffer = event_buffer
        self.persistence = persistence
        self.instance_id = instance_id or os.environ.get("AICORE_INSTANCE_ID") or uuid.uuid4().hex
        self.lease_seconds = lease_seconds or float(os.environ.get("AICORE_RUN_LEASE_SECONDS", "30"))
        self.recovery_interval = recovery_interval or float(
            os.environ.get("AICORE_RUN_RECOVERY_INTERVAL", "5")
        )
        self._runs: dict[str, RunRecord] = {}
        self._idempotency: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
        self._lock = asyncio.Lock()
        self._persist_lock = asyncio.Lock()
        self._maintenance_task: asyncio.Task | None = None
        self._closed = False
        self._started = False

    async def initialize(self) -> None:
        if self._started:
            return
        if self.persistence is not None:
            await self._call_persistence(self.persistence.initialize)
            # 只回收租约已过期或 040 之前没有 lease 的历史 run；不能在每个
            # 新实例启动时杀死其他健康实例正在执行的 queued/running。
            await self.recover_expired_runs()
        self._started = True
        self._maintenance_task = asyncio.create_task(
            self._maintenance_loop(), name="core-run-lease-maintenance"
        )

    async def _maintenance_loop(self) -> None:
        while not self._closed:
            try:
                await asyncio.sleep(self.recovery_interval)
                await self.recover_expired_runs()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 后台维护任务不能静默退出
                logger.exception("Core run lease maintenance failed")

    async def recover_expired_runs(self) -> int:
        if self.persistence is None:
            return 0
        cutoff = _iso(utcnow() - timedelta(seconds=self.lease_seconds))
        candidates = await self._call_persistence(self.persistence.expired_runs, cutoff)
        recovered = 0
        for item in candidates:
            tenant_id, run_id = item["tenant_id"], item["run_id"]
            timed_out_cancel = bool(item.get("cancel_requested"))
            local = self._runs.get(run_id)
            if local is not None and local.owner_instance == self.instance_id:
                # 本实例正在运行且心跳由 _run_heartbeat 维护；数据库查询与
                # 状态读取之间可能刚完成续租，再次确认避免误杀。
                fresh = await self._call_persistence(
                    self.persistence.heartbeat_lease,
                    tenant_id, run_id, self.instance_id, _iso(utcnow()),
                )
                if fresh:
                    continue
            claimed = await self._call_persistence(
                self.persistence.claim_lease,
                tenant_id, run_id, self.instance_id, _iso(utcnow()),
                expired_before=cutoff,
            )
            if not claimed:
                continue
            run = await self._restore(run_id, tenant_id, force_refresh=True)
            run.owner_instance = self.instance_id
            run.lease_lost = False
            if timed_out_cancel:
                await self._finish(run, "cancelled", "run cancelled")
            else:
                error = ErrorDetail(
                    code="run_interrupted",
                    message="Core 执行实例心跳超时，未完成的运行已中断；请重新发起或重试",
                )
                run.error = error
                await self.append(run, "error", error.model_dump())
                await self._finish(run, "failed", error.message, error=error)
            await self._release_lease(run)
            recovered += 1
        return recovered

    async def _call_persistence(self, method: Any, *args: Any, **kwargs: Any) -> Any:
        if inspect.iscoroutinefunction(method):
            return await method(*args, **kwargs)
        # sqlite3/psycopg 驱动是同步的；不要让 fsync/网络往返堵住事件循环。
        return await asyncio.to_thread(method, *args, **kwargs)

    def _snapshot(self, run: RunRecord) -> dict[str, Any]:
        return {
            "tenant_id": run.tenant_id,
            "run_id": run.run_id,
            "request": run.request.model_dump(mode="json"),
            "status": run.status,
            "created_at": _iso(run.created_at),
            "started_at": _iso(run.started_at),
            "ended_at": _iso(run.ended_at),
            "conversation_id": run.conversation_id,
            "usage": run.usage,
            "audit_ids": run.audit_ids,
            "error": run.error.model_dump(mode="json") if run.error else None,
            "approval_id": run.approval_id,
            "processed_approvals": list(run.processed_approvals),
            "resume": run.resume,
            "artifacts": [item.model_dump(mode="json") for item in run.artifacts],
            "last_seq": run.last_seq,
            "owner_instance": run.owner_instance,
            "heartbeat_at": _iso(utcnow()),
        }

    async def _persist_run(self, run: RunRecord) -> None:
        if self.persistence is None:
            return
        async with self._persist_lock:
            await self._call_persistence(self.persistence.save_run, self._snapshot(run))

    async def _restore(
        self, run_id: str, tenant_id: str, *, force_refresh: bool = False,
    ) -> RunRecord:
        if not force_refresh and run_id in self._runs:
            return self._runs[run_id]
        if self.persistence is None:
            raise CoreError("run_not_found", "运行不存在", status_code=404)
        row = await self._call_persistence(
            self.persistence.get_run, tenant_id, run_id
        )
        if not row:
            raise CoreError("run_not_found", "运行不存在", status_code=404)
        created_at = row["created_at"]
        started_at = row["started_at"]
        ended_at = row["ended_at"]
        if isinstance(created_at, str):
            created_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if isinstance(started_at, str):
            started_at = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        if isinstance(ended_at, str):
            ended_at = datetime.fromisoformat(ended_at.replace("Z", "+00:00"))
        error = row.get("error_json")
        run = RunRecord(
            run_id=run_id,
            tenant_id=tenant_id,
            request=CoreRequest.model_validate(row["request_json"]),
            status=row["status"],
            created_at=created_at,
            started_at=started_at,
            ended_at=ended_at,
            conversation_id=row.get("conversation_id"),
            usage=row.get("usage_json") or {},
            audit_ids=row.get("audit_ids_json") or [],
            error=ErrorDetail.model_validate(error) if error else None,
            approval_id=row.get("approval_id"),
            processed_approvals=set(row.get("processed_approvals_json") or []),
            resume=row.get("resume_json"),
            artifacts=[Artifact.model_validate(item) for item in row.get("artifacts_json") or []],
            last_seq=max(
                int(row.get("last_seq", -1)),
                await self._call_persistence(
                    self.persistence.max_event_seq, tenant_id, run_id
                ),
            ),
            restored=True,
            owner_instance=row.get("owner_instance"),
        )
        self._runs[run_id] = run
        return run

    async def close(self) -> None:
        self._closed = True
        if self._maintenance_task is not None:
            self._maintenance_task.cancel()
            await asyncio.gather(self._maintenance_task, return_exceptions=True)
        heartbeats = [
            run.heartbeat_task for run in self._runs.values()
            if run.heartbeat_task and not run.heartbeat_task.done()
        ]
        for task in heartbeats:
            task.cancel()
        if heartbeats:
            await asyncio.gather(*heartbeats, return_exceptions=True)
        tasks = [run.task for run in self._runs.values() if run.task and not run.task.done()]
        if tasks:
            # 已发布 run_finished 的任务可能仍在退出最后一个 await；先给它一个
            # 短暂正常收尾窗口，避免重启时把 completed 误判为 running 孤儿。
            _, pending = await asyncio.wait(tasks, timeout=1.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        # 优雅关闭时释放仍在排队/运行的 lease，让其他实例无需等待完整超时；
        # 被强制杀死的进程只能依赖心跳过期。终态 lease 已在 _finish 后释放。
        if self.persistence is not None:
            for run in list(self._runs.values()):
                local_active = run.task is not None and not run.task.done()
                if (
                    run.status in {"queued", "running"} and local_active
                    and run.owner_instance == self.instance_id
                ):
                    try:
                        await self._release_lease(run)
                    except Exception:  # noqa: BLE001 - 关闭路径不覆盖原异常
                        logger.exception("Failed to release run lease: %s", run.run_id)

    async def create(
        self,
        request: CoreRequest,
        *,
        idempotency_key: str | None = None,
        tenant_id: str,
    ) -> tuple[RunRecord, bool]:
        body = request.model_dump(mode="json")
        fingerprint = self._fingerprint(body)
        async with self._lock:
            if idempotency_key:
                key = (tenant_id, idempotency_key)
                existing = self._idempotency.get(key)
                if existing is None and self.persistence is not None:
                    existing = await self._call_persistence(
                        self.persistence.get_idempotency, tenant_id, idempotency_key
                    )
                    if existing:
                        self._idempotency[key] = existing
                if existing:
                    if existing[0] != fingerprint:
                        raise CoreError(
                            "idempotency_conflict",
                            "同一 Idempotency-Key 的请求体不一致",
                            status_code=409,
                        )
                    return await self.get(existing[1]["run_id"], tenant_id), True
            run_id = new_run_id()
            run = RunRecord(
                run_id=run_id,
                tenant_id=tenant_id,
                request=request,
                conversation_id=request.conversation_id,
            )
            self._runs[run_id] = run
            idempotency = None
            if idempotency_key:
                idempotency = {
                    "tenant_id": tenant_id, "key": idempotency_key,
                    "fingerprint": fingerprint, "run_id": run_id,
                    "approval_id": None, "created_at": _iso(run.created_at),
                }
            run.owner_instance = self.instance_id
            if self.persistence is not None:
                existing_row, created = await self._call_persistence(
                    self.persistence.create_run, self._snapshot(run), idempotency,
                )
                if not created:
                    assert existing_row is not None
                    if existing_row["fingerprint"] != fingerprint:
                        raise CoreError(
                            "idempotency_conflict",
                            "同一 Idempotency-Key 的请求体不一致",
                            status_code=409,
                        )
                    existing = (existing_row["fingerprint"], {
                        "run_id": existing_row["run_id"],
                        "approval_id": existing_row.get("approval_id"),
                    })
                    self._idempotency[key] = existing
                    self._runs.pop(run_id, None)
                    return await self.get(existing_row["run_id"], tenant_id), True
            if idempotency_key:
                self._idempotency[(tenant_id, idempotency_key)] = (
                    fingerprint, {"run_id": run_id},
                )
            run.heartbeat_task = asyncio.create_task(
                self._run_heartbeat(run), name=f"core-run-lease-{run_id}"
            )
            run.task = asyncio.create_task(self._execute(run), name=f"core-run-{run_id}")
            return run, False

    async def get(self, run_id: str, tenant_id: str) -> RunRecord:
        run = self._runs.get(run_id)
        if run is not None and run.tenant_id != tenant_id:
            raise CoreError("run_not_found", "运行不存在", status_code=404)
        if (
            run is not None and run.status in TERMINAL and run.task is None
            and any(event.type == "run_finished" for event in run.events)
        ):
            return run
        if run is not None and self.persistence is not None:
            # 其他实例可能已取消/恢复/回收该 run。非本实例执行时总刷新；
            # 本地终态只有在数据库也已有最终事件时才替换，避免 _finish
            # 分配事件后、提交前的窗口被旧快照覆盖。
            if run.lease_lost or run.owner_instance != self.instance_id or run.status in TERMINAL:
                row = await self._call_persistence(
                    self.persistence.get_run, tenant_id, run_id
                )
                if not row:
                    raise CoreError("run_not_found", "运行不存在", status_code=404)
                replace = row.get("owner_instance") != self.instance_id
                if row.get("status") in TERMINAL:
                    max_seq = await self._call_persistence(
                        self.persistence.max_event_seq, tenant_id, run_id
                    )
                    replace = replace or max_seq >= run.last_seq
                if replace:
                    return await self._restore(run_id, tenant_id, force_refresh=True)
        if run is not None:
            return run
        return await self._restore(run_id, tenant_id)

    async def cancel(
        self, run_id: str, tenant_id: str, *, reason: str | None = None
    ) -> RunRecord:
        run = await self.get(run_id, tenant_id)
        if run.status in TERMINAL:
            return run
        if self.persistence is not None:
            await self._call_persistence(
                self.persistence.request_cancel, tenant_id, run_id, reason or "cancelled"
            )
        if run.owner_instance != self.instance_id and not (
            run.status == "waiting_approval" and run.owner_instance is None
        ):
            # 其他健康实例持有执行权；由其心跳轮询读取取消意图。本实例不能
            # 直接修改内存状态或调用别人的 executor。
            return run
        run.cancel_event.set()
        if run.status == "waiting_approval" and run.owner_instance is None:
            # 等待审批期间没有在途执行器，不需要调用另一实例的 cancel hook；
            # 状态条件更新会保证只有一个请求完成取消。
            run.cancel_hook_called = True
        else:
            await self._invoke_cancel_hook(run)
        if run.status == "waiting_approval":
            if self.persistence is not None:
                adopted = await self._call_persistence(
                    self.persistence.adopt_waiting_run,
                    tenant_id, run_id, self.instance_id, _iso(utcnow()), "cancelling",
                )
                if not adopted:
                    fresh = await self.get(run_id, tenant_id)
                    return fresh
            run.owner_instance = self.instance_id
            await self._finish(run, "cancelled", reason or "cancelled")
            await self._release_lease(run)
        # Running/queued executor observes cancellation; _execute finalizes.
        return run

    async def _invoke_cancel_hook(self, run: RunRecord) -> None:
        if run.cancel_hook_called:
            return
        run.cancel_hook_called = True
        cancel_hook = getattr(self.executor, "cancel", None)
        if cancel_hook is None:
            return
        context = ExecutionContext(
            run_id=run.run_id,
            request=run.request,
            cancel_event=run.cancel_event,
            resume=run.resume,
        )
        try:
            await cancel_hook(context)
        except Exception:  # noqa: BLE001 - 取消请求仍须让 Core 进入终态
            logger.exception("Core executor cancel hook failed: %s", run.run_id)

    async def resume(
        self,
        run_id: str,
        tenant_id: str,
        *,
        approval_id: str,
        decision: str,
        input_data: dict[str, Any] | None,
        idempotency_key: str | None = None,
        actor_id: str | None = None,
    ) -> RunRecord:
        run = await self.get(run_id, tenant_id)
        # actor_id 是本次执行者的上下文，不参与请求内容指纹；也保证旧版本
        # 已持久化的恢复幂等记录在升级后仍可重放。
        fingerprint = self._fingerprint({
            "approval_id": approval_id, "decision": decision,
            "input": input_data or {},
        })
        key = (tenant_id, idempotency_key) if idempotency_key else None
        if key:
            existing = self._idempotency.get(key)
            if existing is None and self.persistence is not None:
                existing = await self._call_persistence(
                    self.persistence.get_idempotency, tenant_id, idempotency_key
                )
                if existing:
                    self._idempotency[key] = existing
            if existing and existing[0] != fingerprint:
                raise CoreError(
                    "idempotency_conflict",
                    "同一 Idempotency-Key 的恢复请求不一致",
                    status_code=409,
                )
            if existing and existing[1].get("run_id") != run_id:
                raise CoreError(
                    "idempotency_conflict", "幂等键已用于其他运行", status_code=409
                )
            if existing and existing[1].get("approval_id") == approval_id:
                # The first accepted resume may already be running/terminal.
                # Replaying the same operation returns the current run and
                # must not launch a second executor on a terminal snapshot.
                return run
        if run.status != "waiting_approval":
            raise CoreError("conflict", "只有等待审批的运行可以恢复", status_code=409)
        if approval_id in run.processed_approvals or approval_id != run.approval_id:
            raise CoreError("conflict", "approval_id 无效或已处理", status_code=409)
        run.processed_approvals.add(approval_id)
        run.resume = {
            "approval_id": approval_id,
            "decision": decision,
            "input": input_data or {},
            "actor_id": actor_id,
        }
        run.approval_id = None
        run.status = "queued"
        run.owner_instance = self.instance_id
        run.lease_lost = False
        if self.persistence is None and key:
            self._idempotency[key] = (
                fingerprint, {"run_id": run_id, "approval_id": approval_id},
            )
        idempotency = None
        if key:
            idempotency = {
                "tenant_id": tenant_id, "key": idempotency_key,
                "fingerprint": fingerprint, "run_id": run_id,
                "approval_id": approval_id, "created_at": _iso(utcnow()),
            }
        if self.persistence is not None:
            adopted = await self._call_persistence(
                self.persistence.resume_waiting_run, self._snapshot(run), idempotency,
            )
            if not adopted:
                fresh = await self._restore_fresh(run_id, tenant_id)
                if key:
                    committed = await self._call_persistence(
                        self.persistence.get_idempotency, tenant_id, idempotency_key
                    )
                    if committed and committed[0] == fingerprint and committed[1].get(
                        "approval_id"
                    ) == approval_id and committed[1].get("run_id") == run_id:
                        self._idempotency[key] = committed
                        return fresh
                raise CoreError("conflict", "运行已被其他实例恢复或取消", status_code=409)
            if key:
                self._idempotency[key] = (
                    fingerprint, {"run_id": run_id, "approval_id": approval_id},
                )
        run.heartbeat_task = asyncio.create_task(
            self._run_heartbeat(run), name=f"core-run-lease-{run_id}"
        )
        run.task = asyncio.create_task(self._execute(run), name=f"core-resume-{run_id}")
        return run

    async def _restore_fresh(self, run_id: str, tenant_id: str) -> RunRecord:
        return await self._restore(run_id, tenant_id, force_refresh=True)

    async def steer(
        self, run_id: str, tenant_id: str, message: str
    ) -> dict[str, Any]:
        run = await self.get(run_id, tenant_id)
        if run.status in TERMINAL or run.status in {"waiting_approval", "cancelling"}:
            return {"status": "idle", "queued": 0}
        steer = getattr(self.executor, "steer", None)
        if steer is None:
            raise CoreError(
                "steer_unsupported", "当前执行器不支持运行中注入", status_code=409
            )
        result = await steer(ExecutionContext(
            run_id=run.run_id,
            request=run.request,
            cancel_event=run.cancel_event,
            resume=run.resume,
            services={"approval_id": run.approval_id},
        ), message)
        return result

    async def artifacts(self, run_id: str, tenant_id: str) -> list[Artifact]:
        run = await self.get(run_id, tenant_id)
        return copy.deepcopy(run.artifacts)

    async def events_after(
        self, run_id: str, tenant_id: str, after: int = -1
    ) -> list[CoreEvent]:
        run = await self.get(run_id, tenant_id)
        if self.persistence is not None:
            rows = await self._call_persistence(
                self.persistence.list_events, tenant_id, run_id, after
            )
            return [CoreEvent.model_validate(row) for row in rows]
        return [event for event in run.events if event.seq > after]

    def subscribe(self, run: RunRecord) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=256)
        run.subscribers.add(queue)
        return queue

    def unsubscribe(self, run: RunRecord, queue: asyncio.Queue) -> None:
        run.subscribers.discard(queue)

    async def wait_terminal(self, run: RunRecord) -> None:
        if self.persistence is None and run.status in TERMINAL and any(
            event.type == "run_finished" for event in run.events
        ):
            return
        current = asyncio.current_task()
        if self.persistence is not None:
            # 终态只能以共享库中的 run_finished 为准。旧 owner 失租后，其本地
            # task 可能已经结束，但新 owner/回收者尚未写入终态；此时不能退出
            # 轮询并等待旧内存 condition，否则可能永远收不到 notify。
            while True:
                # 直接读取权威行，不经过本地 last_seq 新旧判断：被 fencing 的
                # 旧 owner 可能已经在内存分配了未提交的事件序号。
                row = await self._call_persistence(
                    self.persistence.get_run, run.tenant_id, run.run_id
                )
                if row is None:
                    raise CoreError("run_not_found", "运行不存在", status_code=404)
                if row["status"] in TERMINAL:
                    rows = await self._call_persistence(
                        self.persistence.list_events, run.tenant_id, run.run_id, -1
                    )
                    events = [CoreEvent.model_validate(item) for item in rows]
                    if any(event.type == "run_finished" for event in events):
                        fresh = await self._restore(
                            run.run_id, run.tenant_id, force_refresh=True,
                        )
                        run.status = fresh.status
                        run.error = fresh.error
                        run.owner_instance = fresh.owner_instance
                        run.ended_at = fresh.ended_at
                        run.usage = fresh.usage
                        run.audit_ids = fresh.audit_ids
                        run.events = events
                        # 保留仍在退出最后一个 await 的本地任务句柄，close()
                        # 才能等待或取消它；不能把它当成另一个实例的无 task 快照。
                        fresh.task = run.task
                        fresh.heartbeat_task = run.heartbeat_task
                        fresh.cancel_event = run.cancel_event
                        fresh.lease_lost = run.lease_lost
                        return
                # 即使本地 task 已结束或 condition 永远不再 notify，也继续
                # 轮询共享库，直到新 owner/回收者提交最终事件。
                await asyncio.sleep(0.1)
        if run.task and run.task is not current and not run.task.done():
            if run.owner_instance == self.instance_id:
                # 不能只检查 status：_finish 在最终事件分配后、数据库提交前就会
                # 更新 status。等待执行任务结束，才能保证最终快照/事件已落盘。
                await asyncio.shield(run.task)
        async with run.condition:
            await run.condition.wait_for(
                lambda: run.status in TERMINAL
                and any(event.type == "run_finished" for event in run.events)
            )

    # ------------------------------------------------------------- execution
    async def _run_heartbeat(self, run: RunRecord) -> None:
        interval = max(0.2, min(self.lease_seconds / 3, 1.0))
        while run.status not in TERMINAL and not self._closed:
            try:
                await asyncio.sleep(interval)
                if run.status in TERMINAL:
                    return
                alive = await self._call_persistence(
                    self.persistence.heartbeat_lease,
                    run.tenant_id, run.run_id, self.instance_id, _iso(utcnow()),
                )
                if not alive:
                    run.lease_lost = True
                    run.cancel_event.set()
                    logger.error("Core run lease lost; stopping local execution: %s", run.run_id)
                    return
                requested, reason = await self._call_persistence(
                    self.persistence.cancel_request, run.tenant_id, run.run_id
                )
                if requested:
                    run.cancel_event.set()
                    await self._invoke_cancel_hook(run)
                    if run.status == "waiting_approval":
                        adopted = await self._call_persistence(
                            self.persistence.adopt_waiting_run,
                            run.tenant_id, run.run_id, self.instance_id,
                            _iso(utcnow()), "cancelling",
                        )
                        if adopted:
                            await self._finish(run, "cancelled", reason or "cancelled")
                            await self._release_lease(run)
                            return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 临时 DB 故障不应直接杀死模型任务
                logger.exception("Core run heartbeat failed: %s", run.run_id)

    async def _release_lease(
        self, run: RunRecord, *, expected_status: str | None = None,
    ) -> None:
        if self.persistence is None:
            return
        if run.heartbeat_task is not None and run.heartbeat_task is not asyncio.current_task():
            run.heartbeat_task.cancel()
            await asyncio.gather(run.heartbeat_task, return_exceptions=True)
        await self._call_persistence(
            self.persistence.release_lease,
            run.tenant_id, run.run_id, self.instance_id,
            expected_status=expected_status,
        )

    async def _execute(self, run: RunRecord) -> None:
        try:
            await self._execute_inner(run)
        except LeaseFenced:
            # 包括 except ApprovalRequested / Exception 内再次抛出的 fencing；
            # 不能让旧 owner 的延迟任务变成 unhandled task exception。
            run.lease_lost = True
            logger.warning("Ignoring fenced execution write for run %s", run.run_id)

    async def _execute_inner(self, run: RunRecord) -> None:
        if self.persistence is not None:
            claimed = await self._call_persistence(
                self.persistence.claim_lease,
                run.tenant_id, run.run_id, self.instance_id, _iso(utcnow()),
            )
            if not claimed:
                raise CoreError("run_lease_held", "运行由其他实例持有", status_code=409)
        run.status = "running"
        run.started_at = run.started_at or utcnow()
        try:
            await self._persist_run(run)
        except LeaseFenced:
            run.lease_lost = True
            return
        sink = _RunSink(self, run)
        context = ExecutionContext(
            run_id=run.run_id,
            request=run.request,
            cancel_event=run.cancel_event,
            resume=run.resume,
        )
        try:
            await self.executor.execute(context, sink)
            if run.cancel_event.is_set() and run.status not in TERMINAL:
                await self._finish(run, "cancelled", "run cancelled")
            elif run.status not in TERMINAL:
                await self._finish(run, "completed")
        except ApprovalRequested as exc:
            run.status = "waiting_approval"
            run.approval_id = exc.approval_id
            await self._persist_run(run)
            await sink.emit(
                "approval_required",
                {"approval_id": exc.approval_id, **exc.data},
            )
            # 取消可能恰好发生在 running→waiting 的提交窗口。释放空闲 lease
            # 前再读一次持久化取消意图，避免请求随 heartbeat 停止而丢失。
            if not run.cancel_event.is_set() and self.persistence is not None:
                requested, cancel_reason = await self._call_persistence(
                    self.persistence.cancel_request, run.tenant_id, run.run_id
                )
                if requested:
                    run.cancel_event.set()
                    await self._invoke_cancel_hook(run)
                    await self._finish(run, "cancelled", cancel_reason or "cancelled")
                    return
            if run.cancel_event.is_set():
                await self._finish(run, "cancelled", "run cancelled")
                return
            # 等待人工审批时没有在途执行器，释放 lease；恢复/取消可由任一
            # 实例通过 waiting_approval 条件更新原子接管。expected_status
            # 防止同一实例的旧释放延迟到恢复之后，误删新 lease。
            if not run.lease_lost:
                await self._release_lease(run, expected_status="waiting_approval")
        except asyncio.CancelledError:
            if not run.lease_lost:
                await self._finish(run, "cancelled", "run cancelled")
        except LeaseFenced:
            run.lease_lost = True
            logger.warning("Ignoring fenced executor write for run %s", run.run_id)
        except Exception as exc:  # noqa: BLE001 - boundary converts to Core error event
            self._log_execution_exception(run, exc)
            error = ErrorDetail(code="execution_failed", message=f"{type(exc).__name__}: {exc}")
            run.error = error
            await sink.emit("error", error.model_dump())
            await self._finish(run, "failed", error.message, error=error)
        finally:
            if run.status in TERMINAL and not run.lease_lost:
                try:
                    await self._release_lease(run)
                except LeaseFenced:
                    run.lease_lost = True

    def _log_execution_exception(self, run: RunRecord, exc: Exception) -> None:
        logger.exception("Core run %s failed", run.run_id, exc_info=exc)

    async def _finish(
        self,
        run: RunRecord,
        status: str,
        message: str | None = None,
        *,
        error: ErrorDetail | None = None,
        summary_status: str | None = None,
        usage: dict[str, Any] | None = None,
        audit_ids: list[str] | None = None,
    ) -> None:
        if run.status in TERMINAL:
            return
        previous = (run.status, run.ended_at, run.error, run.usage, run.audit_ids)
        run.status = status
        run.ended_at = utcnow()
        if error:
            run.error = error
        if isinstance(usage, dict):
            run.usage = usage
        if isinstance(audit_ids, list):
            run.audit_ids = audit_ids
        data: dict[str, Any] = {"status": status, "usage": run.usage, "audit_ids": run.audit_ids}
        if summary_status:
            # 产品聚合状态（例如团队 partial）不改变 Core 终态，但必须随
            # run_finished 保留给 BFF/控制台，否则只能看到笼统 completed。
            data["summary_status"] = summary_status
        if message:
            data["message"] = message
        if error:
            data["error"] = error.model_dump()
        try:
            await self.append(run, "run_finished", data)
        except LeaseFenced:
            # 实例已失去执行权，数据库中的最终状态由回收者/新 owner 决定。
            # 不能保留未提交的终态，否则 GET/wait_terminal 会把它当成权威结果。
            run.status, run.ended_at, run.error, run.usage, run.audit_ids = previous
            run.lease_lost = True
            return
        except BaseException:
            # 任何未提交的终态都不能留在内存里：DB 断连、磁盘满、锁超时等
            # 异常后若保留 completed，调用方会看到假终态；wait_terminal 还会
            # 因为数据库没有 run_finished 而一直轮询。恢复后交给调用方/回收者
            # 收敛为 failed，不能把“未提交”当成“已完成”。
            run.status, run.ended_at, run.error, run.usage, run.audit_ids = previous
            raise
        if self.persistence is not None and run.owner_instance == self.instance_id:
            # 最终事件和快照已在同一事务提交，之后才能允许清理 lease。
            await self._call_persistence(
                self.persistence.release_lease,
                run.tenant_id, run.run_id, self.instance_id,
            )
        async with run.condition:
            run.condition.notify_all()

    async def append(self, run: RunRecord, event_type: str, data: dict[str, Any]) -> CoreEvent:
        if self.persistence is not None:
            async with self._persist_lock:
                previous_seq = run.last_seq
                event = self._allocate_event(run, event_type, data)
                try:
                    await self._call_persistence(
                        self.persistence.save_event_and_run,
                        event={
                            "tenant_id": run.tenant_id, "run_id": run.run_id,
                            "seq": event.seq, "id": event.id, "type": event.type,
                            "ts": _iso(event.ts), "data": event.data,
                        },
                        run=self._snapshot(run),
                    )
                except Exception as exc:
                    # 事务回滚后，未提交事件不能占用内存序号或伪装成已发布事件；
                    # 否则后续成功写入会产生 seq 空洞，终态判断也会被误导。
                    run.last_seq = previous_seq
                    if run.events and run.events[-1].id == event.id:
                        run.events.pop()
                    if isinstance(exc, LeaseFenced):
                        run.lease_lost = True
                    raise
            await self._publish_event(run)
            return event
        event = self._allocate_event(run, event_type, data)
        await self._publish_event(run)
        return event

    def _allocate_event(
        self, run: RunRecord, event_type: str, data: dict[str, Any]
    ) -> CoreEvent:
        run.last_seq += 1
        event = CoreEvent(
            id=f"evt-{run.run_id}-{run.last_seq}",
            type=event_type,  # type: ignore[arg-type]
            run_id=run.run_id,
            seq=run.last_seq,
            ts=utcnow(),
            data=data,
        )
        run.events.append(event)
        if len(run.events) > self.event_buffer:
            del run.events[: max(1, len(run.events) - self.event_buffer)]
        return event

    async def _publish_event(self, run: RunRecord) -> None:
        async with run.condition:
            for queue in list(run.subscribers):
                try:
                    queue.put_nowait(run.events[-1])
                except asyncio.QueueFull:
                    # Slow subscriber is disconnected; replay remains available.
                    run.subscribers.discard(queue)
            run.condition.notify_all()

    @staticmethod
    def _fingerprint(body: dict[str, Any]) -> str:
        raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class _RunSink:
    def __init__(self, store: RunStore, run: RunRecord) -> None:
        self.store = store
        self.run = run

    async def emit(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        payload = dict(data or {})
        if event_type == "run_started":
            self.run.started_at = self.run.started_at or utcnow()
        if event_type == "run_finished":
            if isinstance(payload.get("usage"), dict):
                self.run.usage = payload["usage"]
            if isinstance(payload.get("audit_ids"), list):
                self.run.audit_ids = payload["audit_ids"]
            status = str(payload.get("status") or "completed")
            if status in TERMINAL:
                summary_status = payload.get("summary_status")
                await self.store._finish(
                    self.run, status, payload.get("reason"),
                    usage=payload.get("usage"), audit_ids=payload.get("audit_ids"),
                    summary_status=str(summary_status) if summary_status else None,
                )
                return
        await self.store.append(self.run, event_type, payload)

    async def artifact(self, **values: Any) -> None:
        artifact = Artifact(**values)
        self.run.artifacts.append(artifact)
        await self.store.append(self.run, "artifact_created", artifact.model_dump(exclude_none=True))
