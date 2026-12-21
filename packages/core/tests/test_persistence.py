from __future__ import annotations

import asyncio

import pytest

from cangqing_core.errors import CoreError
from cangqing_core.executor import ExecutionContext, EventSink
from cangqing_core.persistence import LeaseFenced
from cangqing_core.executor import ApprovalMockExecutor, MockExecutor
from cangqing_core.persistence import RunPersistence
from cangqing_core.runtime import RunRecord, RunStore
from cangqing_core.schemas import CoreRequest

from test_core_api import TENANT_A, TENANT_B, request_body


@pytest.mark.asyncio
async def test_completed_run_and_idempotency_survive_restart(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-runs.db').as_posix()}"
    first = RunStore(MockExecutor(), persistence=RunPersistence(url))
    await first.initialize()
    run, created = await first.create(
        CoreRequest.model_validate(request_body()),
        tenant_id=TENANT_A,
        idempotency_key="create-key-1",
    )
    assert created is False
    await first.wait_terminal(run)
    events = await first.events_after(run.run_id, TENANT_A, -1)
    stored = first.persistence.get_run(TENANT_A, run.run_id)
    assert events[-1].type == "run_finished", {
        "status": run.status,
        "memory": [(event.seq, event.type) for event in run.events],
        "database": [(event.seq, event.type) for event in events],
        "stored_status": stored["status"],
        "stored_seq": stored["last_seq"],
        "task_done": run.task.done() if run.task else None,
    }
    await first.close()

    # 模拟旧版本在事件提交后、快照 last_seq 更新前退出的崩溃窗口。
    first.persistence.execute(
        "UPDATE core_run SET last_seq = -1 WHERE tenant_id = ? AND run_id = ?",
        (TENANT_A, run.run_id),
    )
    second = RunStore(MockExecutor(), persistence=RunPersistence(url))
    await second.initialize()
    restored = await second.get(run.run_id, TENANT_A)
    await second.wait_terminal(restored)
    assert restored.last_seq == events[-1].seq
    assert restored.status == "completed"
    assert restored.request.input.message == "hello"
    assert restored.usage["total_tokens"] > 0
    replayed = await second.events_after(run.run_id, TENANT_A, -1)
    assert [event.seq for event in replayed] == [event.seq for event in events]
    assert replayed[-1].data["status"] == "completed"
    with pytest.raises(CoreError) as denied:
        await second.get(run.run_id, TENANT_B)
    assert denied.value.status_code == 404

    duplicate, created = await second.create(
        CoreRequest.model_validate(request_body()),
        tenant_id=TENANT_A,
        idempotency_key="create-key-1",
    )
    assert created is True
    assert duplicate.run_id == run.run_id
    await second.close()


@pytest.mark.asyncio
async def test_waiting_approval_can_resume_after_restart(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-approval.db').as_posix()}"
    request = CoreRequest.model_validate(request_body())
    first = RunStore(ApprovalMockExecutor(), persistence=RunPersistence(url))
    await first.initialize()
    run, _ = await first.create(request, tenant_id=TENANT_A)
    for _ in range(100):
        if run.status == "waiting_approval":
            break
        await asyncio.sleep(0.01)
    assert run.approval_id == "approval-1"
    await first.close()

    second = RunStore(ApprovalMockExecutor(), persistence=RunPersistence(url))
    await second.initialize()
    restored = await second.get(run.run_id, TENANT_A)
    assert restored.status == "waiting_approval"
    assert restored.approval_id == "approval-1"
    resumed = await second.resume(
        run.run_id, TENANT_A, approval_id="approval-1",
        decision="approved", input_data=None, idempotency_key="resume-1",
        actor_id="approver-bob",
    )
    assert resumed.resume["actor_id"] == "approver-bob"
    await second.wait_terminal(resumed)
    assert resumed.status == "completed"
    assert second.persistence.get_run(TENANT_A, run.run_id)["resume_json"]["actor_id"] == "approver-bob"

    third = RunStore(ApprovalMockExecutor(), persistence=RunPersistence(url))
    await third.initialize()
    again = await third.resume(
        run.run_id, TENANT_A, approval_id="approval-1",
        decision="approved", input_data=None, idempotency_key="resume-1",
        actor_id=None,
    )
    assert again.status == "completed"
    await third.close()


@pytest.mark.asyncio
async def test_concurrent_append_persists_contiguous_ordered_events(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-concurrent.db').as_posix()}"
    store = RunStore(MockExecutor(), persistence=RunPersistence(url))
    await store.initialize()
    run, _ = await store.create(CoreRequest.model_validate(request_body()), tenant_id=TENANT_A)
    await asyncio.gather(*[
        store.append(run, "heartbeat", {"n": index}) for index in range(20)
    ])
    rows = await store.events_after(run.run_id, TENANT_A, -1)
    usage = [event.data["n"] for event in rows if event.type == "heartbeat"]
    assert len(usage) == 20
    assert sorted(usage) == list(range(20))
    seqs = [event.seq for event in rows]
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
    await store.close()


@pytest.mark.asyncio
async def test_orphan_running_run_is_failed_on_startup(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-orphan.db').as_posix()}"
    persistence = RunPersistence(url)
    persistence.initialize()
    request = CoreRequest.model_validate(request_body())
    from cangqing_core.runtime import RunRecord, utcnow

    run = RunRecord(run_id="orphan-run", tenant_id=TENANT_A, request=request, status="running")
    persistence.save_run({
        "tenant_id": TENANT_A, "run_id": run.run_id,
        "request": request.model_dump(mode="json"), "status": "running",
        "created_at": utcnow().isoformat(), "started_at": utcnow().isoformat(),
        "ended_at": None, "last_seq": -1,
    })

    store = RunStore(MockExecutor(), persistence=RunPersistence(url))
    await store.initialize()
    restored = await store.get("orphan-run", TENANT_A)
    assert restored.status == "failed"
    assert restored.error and restored.error.code == "run_interrupted"
    events = await store.events_after("orphan-run", TENANT_A, -1)
    assert [event.type for event in events] == ["error", "run_finished"]
    await store.close()


class GatedExecutor:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()
        self.cancel_calls = 0

    async def execute(self, context: ExecutionContext, sink: EventSink) -> None:
        await sink.emit("run_started", {"agent_id": "demo"})
        self.started.set()
        while not context.cancel_event.is_set() and not self.release.is_set():
            await asyncio.sleep(0.01)
        if context.cancel_event.is_set():
            self.cancelled.set()
            raise asyncio.CancelledError
        await sink.emit("run_finished", {"status": "completed"})

    async def cancel(self, context: ExecutionContext) -> None:
        self.cancel_calls += 1
        self.cancelled.set()


@pytest.mark.asyncio
async def test_two_instances_do_not_recover_healthy_run_and_cancel_cross_instance(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-two-instances.db').as_posix()}"
    gated = GatedExecutor()
    first = RunStore(
        gated, persistence=RunPersistence(url), instance_id="instance-a",
        lease_seconds=30, recovery_interval=60,
    )
    second = RunStore(
        MockExecutor(), persistence=RunPersistence(url), instance_id="instance-b",
        lease_seconds=30, recovery_interval=60,
    )
    await first.initialize()
    await second.initialize()
    run, _ = await first.create(CoreRequest.model_validate(request_body()), tenant_id=TENANT_A)
    await asyncio.wait_for(gated.started.wait(), timeout=2)

    # B 启动和主动回收都不能把 A 的健康 running run 当孤儿。
    assert await second.recover_expired_runs() == 0
    viewed_by_b = await second.get(run.run_id, TENANT_A)
    assert viewed_by_b.status == "running"
    assert viewed_by_b.owner_instance == "instance-a"

    cancelled = await second.cancel(run.run_id, TENANT_A, reason="from-b")
    assert cancelled.owner_instance == "instance-a"
    await asyncio.wait_for(first.wait_terminal(run), timeout=3)
    assert gated.cancelled.is_set()
    assert gated.cancel_calls == 1
    assert run.status == "cancelled"
    assert second.persistence.get_run(TENANT_A, run.run_id)["status"] == "cancelled"
    await first.close()
    await second.close()


@pytest.mark.asyncio
async def test_expired_lease_recovered_once_and_old_owner_is_fenced(tmp_path):
    from datetime import datetime, timedelta, timezone

    url = f"sqlite:///{(tmp_path / 'core-lease-fence.db').as_posix()}"
    gated = GatedExecutor()
    first = RunStore(
        gated, persistence=RunPersistence(url), instance_id="instance-a",
        lease_seconds=1, recovery_interval=60,
    )
    second = RunStore(
        MockExecutor(), persistence=RunPersistence(url), instance_id="instance-b",
        lease_seconds=1, recovery_interval=60,
    )
    await first.initialize()
    await second.initialize()
    run, _ = await first.create(CoreRequest.model_validate(request_body()), tenant_id=TENANT_A)
    await asyncio.wait_for(gated.started.wait(), timeout=2)

    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    second.persistence.execute(
        "UPDATE core_run_lease SET heartbeat_at = ? WHERE tenant_id = ? AND run_id = ?",
        (old, TENANT_A, run.run_id),
    )
    assert await second.recover_expired_runs() == 1
    # 第二个回收者看不到 queued/running，不会重复追加 error/finished。
    assert await second.recover_expired_runs() == 0
    recovered = await second.get(run.run_id, TENANT_A)
    assert recovered.status == "failed"
    assert recovered.error and recovered.error.code == "run_interrupted"
    events = await second.events_after(run.run_id, TENANT_A, -1)
    assert [event.type for event in events] == ["run_started", "error", "run_finished"]

    # 模拟旧执行者在 lease 被抢后才发出延迟事件；事务必须整体拒绝。
    with pytest.raises(LeaseFenced):
        await first.append(run, "model_message", {"text": "late"})
    assert await second.events_after(run.run_id, TENANT_A, -1) == events

    # 释放旧持有者的本地任务，不能覆盖 B 的 failed 终态。即使旧 task 已结束，
    # wait_terminal 也必须继续读取共享库，而不是等待永远不会到来的本地 notify。
    run.cancel_event.set()
    await asyncio.sleep(0.05)
    assert run.task.done()
    await asyncio.wait_for(first.wait_terminal(run), timeout=3)
    assert run.status == "failed"
    assert run.events[-1].type == "run_finished"
    assert second.persistence.get_run(TENANT_A, run.run_id)["status"] == "failed"
    await first.close()
    await second.close()


@pytest.mark.asyncio
async def test_wait_terminal_polls_until_new_owner_commits(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-wait-new-owner.db').as_posix()}"
    gated = GatedExecutor()
    first = RunStore(
        gated, persistence=RunPersistence(url), instance_id="instance-a",
        lease_seconds=30, recovery_interval=60,
    )
    second = RunStore(
        MockExecutor(), persistence=RunPersistence(url), instance_id="instance-b",
        lease_seconds=30, recovery_interval=60,
    )
    await first.initialize()
    await second.initialize()
    run, _ = await first.create(CoreRequest.model_validate(request_body()), tenant_id=TENANT_A)
    await asyncio.wait_for(gated.started.wait(), timeout=2)

    # 模拟 A 失租后执行任务已结束，B 已取得租约但尚未发布终态。
    assert second.persistence.claim_lease(
        TENANT_A, run.run_id, "instance-b", "2026-12-07T00:00:00+00:00",
    ) is False
    second.persistence.execute(
        "UPDATE core_run_lease SET owner_instance='instance-b' "
        "WHERE tenant_id=? AND run_id=?",
        (TENANT_A, run.run_id),
    )
    run.lease_lost = True
    run.task.cancel()
    await asyncio.gather(run.task, return_exceptions=True)
    assert run.task.done() and run.status == "running"

    waiting = asyncio.create_task(first.wait_terminal(run))
    await asyncio.sleep(0.2)
    assert not waiting.done()
    second_run = await second.get(run.run_id, TENANT_A)
    await second._finish(second_run, "failed", "recovered by test")
    await asyncio.wait_for(waiting, timeout=3)
    assert run.status == "failed"
    assert run.events[-1].type == "run_finished"
    await first.close()
    await second.close()


@pytest.mark.asyncio
async def test_waiting_approval_can_be_resumed_by_another_instance(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-resume-owner.db').as_posix()}"
    first = RunStore(
        ApprovalMockExecutor(), persistence=RunPersistence(url), instance_id="instance-a",
        recovery_interval=60,
    )
    second = RunStore(
        ApprovalMockExecutor(), persistence=RunPersistence(url), instance_id="instance-b",
        recovery_interval=60,
    )
    await first.initialize()
    await second.initialize()
    run, _ = await first.create(CoreRequest.model_validate(request_body()), tenant_id=TENANT_A)
    # 不能只看内存状态：_execute_inner 先改内存再提交 waiting_approval，
    # 另一实例必须等数据库状态和 lease 释放都完成后再恢复。
    for _ in range(100):
        row = second.persistence.get_run(TENANT_A, run.run_id)
        lease = second.persistence.query(
            "SELECT COUNT(*) FROM core_run_lease WHERE tenant_id=? AND run_id=?",
            (TENANT_A, run.run_id),
        )
        if row["status"] == "waiting_approval" and lease == [(0,)]:
            break
        await asyncio.sleep(0.01)
    assert row["status"] == "waiting_approval" and lease == [(0,)]

    resumed = await second.resume(
        run.run_id, TENANT_A, approval_id="approval-1", decision="approved",
        input_data=None, idempotency_key="resume-from-b", actor_id="approver-b",
    )
    assert resumed.owner_instance == "instance-b"
    await second.wait_terminal(resumed)
    assert resumed.status == "completed"
    assert second.persistence.get_run(TENANT_A, run.run_id)["status"] == "completed"
    await first.close()
    await second.close()


@pytest.mark.asyncio
async def test_concurrent_idempotent_create_across_instances_returns_one_run(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-idem-two.db').as_posix()}"
    stores = [
        RunStore(MockExecutor(), persistence=RunPersistence(url), instance_id=f"instance-{i}",
                 recovery_interval=60)
        for i in range(2)
    ]
    for store in stores:
        await store.initialize()
    request = CoreRequest.model_validate(request_body())
    results = await asyncio.gather(*[
        store.create(request, tenant_id=TENANT_A, idempotency_key="shared-create-key")
        for store in stores
    ])
    assert {run.run_id for run, _ in results} == {results[0][0].run_id}
    stored = stores[0].persistence.query("SELECT COUNT(*) FROM core_run")
    assert stored == [(1,)]
    run_id = results[0][0].run_id
    terminal = await stores[0].get(run_id, TENANT_A)
    await asyncio.wait_for(stores[0].wait_terminal(terminal), timeout=3)
    assert terminal.status == "completed"
    for store in stores:
        await store.close()


@pytest.mark.asyncio
async def test_cancel_waiting_approval_through_second_instance(tmp_path):
    url = f"sqlite:///{(tmp_path / 'core-cancel-waiting.db').as_posix()}"
    first = RunStore(
        ApprovalMockExecutor(), persistence=RunPersistence(url), instance_id="instance-a",
        recovery_interval=60,
    )
    second = RunStore(
        MockExecutor(), persistence=RunPersistence(url), instance_id="instance-b",
        recovery_interval=60,
    )
    await first.initialize()
    await second.initialize()
    run, _ = await first.create(CoreRequest.model_validate(request_body()), tenant_id=TENANT_A)
    for _ in range(100):
        row = second.persistence.get_run(TENANT_A, run.run_id)
        lease = second.persistence.query(
            "SELECT COUNT(*) FROM core_run_lease WHERE tenant_id=? AND run_id=?",
            (TENANT_A, run.run_id),
        )
        if row["status"] == "waiting_approval" and lease == [(0,)]:
            break
        await asyncio.sleep(0.01)
    assert row["status"] == "waiting_approval" and lease == [(0,)]

    cancelled = await second.cancel(run.run_id, TENANT_A, reason="rejected-by-b")
    # 终态提交后 lease 立即释放；关键是 B 的取消操作成功写入了
    # cancelled/run_finished，而不是仅修改另一个实例的内存。
    assert cancelled.status == "cancelled"
    assert second.persistence.get_run(TENANT_A, run.run_id)["status"] == "cancelled"
    assert second.persistence.query(
        "SELECT COUNT(*) FROM core_run_lease WHERE tenant_id=? AND run_id=?",
        (TENANT_A, run.run_id),
    ) == [(0,)]
    events = await second.events_after(run.run_id, TENANT_A, -1)
    assert events[-1].type == "run_finished"
    assert events[-1].data["status"] == "cancelled"
    await first.close()
    await second.close()


class _FailingFinalEventPersistence:
    """Delegate to RunPersistence but fail the final event transaction."""

    def __init__(self, inner: RunPersistence) -> None:
        self.inner = inner

    def __getattr__(self, name: str):
        return getattr(self.inner, name)

    def save_event_and_run(self, *, event: dict, run: dict) -> None:
        if event["type"] == "run_finished":
            raise RuntimeError("simulated final event write failure")
        self.inner.save_event_and_run(event=event, run=run)


@pytest.mark.asyncio
async def test_finish_restores_state_when_final_event_write_fails(tmp_path):
    """终态写入失败时不能留下内存 completed / 数据库无 run_finished 的假终态。"""
    url = f"sqlite:///{(tmp_path / 'core-final-write-failure.db').as_posix()}"
    inner = RunPersistence(url)
    store = RunStore(
        MockExecutor(),
        persistence=_FailingFinalEventPersistence(inner),
        instance_id="instance-a",
        recovery_interval=60,
    )
    await store.initialize()
    run = RunRecord(
        run_id="run-final-write-failure",
        tenant_id=TENANT_A,
        request=CoreRequest.model_validate(request_body()),
    )
    run.owner_instance = store.instance_id
    store._runs[run.run_id] = run
    inner.create_run(store._snapshot(run), None)

    previous_status = run.status
    with pytest.raises(RuntimeError, match="simulated final event write failure"):
        await store._finish(run, "completed")

    assert run.status == previous_status
    assert inner.get_run(TENANT_A, run.run_id)["status"] == previous_status
    assert inner.list_events(TENANT_A, run.run_id, -1) == []
    await store.close()


@pytest.mark.asyncio
async def test_release_lease_respects_expected_status(tmp_path):
    """旧 owner 的审批释放不能删掉同实例刚恢复的 lease。"""
    url = f"sqlite:///{(tmp_path / 'core-release-status.db').as_posix()}"
    inner = RunPersistence(url)
    store = RunStore(
        MockExecutor(), persistence=inner, instance_id="instance-a",
        recovery_interval=60,
    )
    await store.initialize()
    run = RunRecord(
        run_id="run-release-status",
        tenant_id=TENANT_A,
        request=CoreRequest.model_validate(request_body()),
    )
    run.owner_instance = store.instance_id
    store._runs[run.run_id] = run
    inner.create_run(store._snapshot(run), None)

    def lease_count() -> int:
        return int(inner.query(
            "SELECT COUNT(*) FROM core_run_lease WHERE tenant_id = ? AND run_id = ?",
            (TENANT_A, run.run_id),
        )[0][0])

    inner.release_lease(
        TENANT_A, run.run_id, store.instance_id, expected_status="waiting_approval",
    )
    assert lease_count() == 1

    inner.execute(
        "UPDATE core_run SET status = 'waiting_approval' WHERE tenant_id = ? AND run_id = ?",
        (TENANT_A, run.run_id),
    )
    inner.release_lease(
        TENANT_A, run.run_id, store.instance_id, expected_status="waiting_approval",
    )
    assert lease_count() == 0
    await store.close()
