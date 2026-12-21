"""P0-B Runtime 与数据库优化回归：连接池 / init 缓存 / 预检单次化 / 技能与 Prompt 复用。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from cangqing_core.executor import ExecutionContext
from cangqing_core.schemas import CoreRequest
from cangqing_product.runtime.kernel.graph import import_pack, load_employee, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall
from cangqing_product.runtime.kernel.llm.mock import MockChatModel
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.kernel.runner.prompt_assembler import PromptAssembler
from cangqing_product.runtime.kernel.runner import executor as executor_mod
from cangqing_product.runtime.kernel.skills import SkillStore
from cangqing_product.runtime.kernel.skills import runtime as skills_runtime
from cangqing_product.runtime.observability.metrics import (
    RunMetrics,
    reset_current_metrics,
    set_current_metrics,
)
from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_product.runtime.services.core_server import TenantKernelExecutor
from cangqing_product.runtime.storage import db as db_module
from cangqing_product.runtime.storage.db import (
    Database,
    close_db_pools,
    reset_db_init_cache,
)

FIXTURE = Path(__file__).resolve().parents[1] / "tests_legacy" / "fixtures" / "contract-reviewer"


def test_sqlite_init_cache_hit_and_reset(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_INIT_CACHE_ENABLED", "1")
    reset_db_init_cache()
    url = f"sqlite:///{tmp_path}/init-cache.db"
    db = Database(url)
    assert db.init(), "首次应执行迁移"
    calls: list[int] = []
    original = Database.applied_versions

    def counting(self):
        calls.append(1)
        return original(self)

    monkeypatch.setattr(Database, "applied_versions", counting)
    assert db.init() == []
    assert calls == [], "缓存命中不应再查 schema_migrations"
    reset_db_init_cache()
    assert Database(url).init() == []
    assert len(calls) == 1, "清空缓存后应重新校验一次"


def test_sqlite_init_cache_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_INIT_CACHE_ENABLED", "0")
    reset_db_init_cache()
    url = f"sqlite:///{tmp_path}/init-no-cache.db"
    db = Database(url)
    db.init()
    calls: list[int] = []
    original = Database.applied_versions

    def counting(self):
        calls.append(1)
        return original(self)

    monkeypatch.setattr(Database, "applied_versions", counting)
    assert db.init() == []
    assert len(calls) == 1
    db.init()
    assert len(calls) == 2


def _setup_kernel(tmp_path, monkeypatch, model=None):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    db = Database(f"sqlite:///{tmp_path}/kernel.db")
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    projects = ProjectStore(db, data_root=tmp_path / "data")
    project = projects.create(
        name="P0B 项目", employee_id="contract-reviewer", owner_id="alice",
    )
    session = projects.create_session(project["id"], "alice")
    runner = KernelRunner(db, model=model or MockChatModel(), tenant_id="default")
    return db, projects, project, session, runner


def _core_request(*, project_id: str, session_id: str, message: str) -> CoreRequest:
    return CoreRequest.model_validate({
        "tenant_id": "00000000-0000-4000-8000-000000000001",
        "actor": {"type": "user", "id": "alice"},
        "permission_context": {"roles": ["member"]},
        "agent": {
            "id": "cangqing.employee.e_contract_reviewer_x",
            "version": "current",
            "prompt_ref": "cangqing://employees/contract-reviewer/prompt/current",
            "tools": [],
            "capabilities": ["cangqing.web.chat"],
        },
        "conversation_id": session_id,
        "input": {"message": message},
        "metadata": {
            "product": "cangqing",
            "employee_id": "contract-reviewer",
            "project_id": project_id,
            "session_id": session_id,
        },
    })


class _Sink:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def emit(self, event_type: str, data: dict | None = None) -> None:
        self.events.append({"type": event_type, **dict(data or {})})

    async def artifact(self, **kwargs) -> None:
        self.events.append({"type": "artifact_created", **kwargs})


@pytest.mark.asyncio
async def test_executor_uses_single_preflight_and_single_skill_prompt_assembly(
    tmp_path, monkeypatch,
):
    db, projects, project, session, runner = _setup_kernel(
        tmp_path, monkeypatch,
        model=MockChatModel(script=[ModelReply(text="你好，已收到。")]),
    )
    loads: list[str] = []
    original_load = executor_mod._load_employee_tenant

    def counting_load(*args, **kwargs):
        loads.append(args[1])
        return original_load(*args, **kwargs)

    compiles: list[int] = []
    original_compile = executor_mod.compile

    def counting_compile(*args, **kwargs):
        compiles.append(1)
        return original_compile(*args, **kwargs)

    effective_calls: list[int] = []
    original_effective = SkillStore.effective_skills

    def counting_effective(self, *args, **kwargs):
        effective_calls.append(1)
        return original_effective(self, *args, **kwargs)

    runnable_calls: list[int] = []
    original_runnable = skills_runtime.list_runnable

    def counting_runnable(*args, **kwargs):
        runnable_calls.append(1)
        return original_runnable(*args, **kwargs)

    prompt_calls: list[int] = []
    original_prompt = PromptAssembler.assemble

    def counting_prompt(self, *args, **kwargs):
        prompt_calls.append(1)
        return original_prompt(self, *args, **kwargs)

    monkeypatch.setattr(executor_mod, "_load_employee_tenant", counting_load)
    monkeypatch.setattr(executor_mod, "compile", counting_compile)
    monkeypatch.setattr(SkillStore, "effective_skills", counting_effective)
    monkeypatch.setattr(skills_runtime, "list_runnable", counting_runnable)
    monkeypatch.setattr(PromptAssembler, "assemble", counting_prompt)

    request = _core_request(
        project_id=project["id"], session_id=session["session_id"], message="你好",
    )
    context = ExecutionContext(
        run_id="run-p0b-1", request=request, cancel_event=asyncio.Event(),
    )
    sink = _Sink()
    try:
        await CangqingKernelExecutor(runner, message_store=projects).execute(context, sink)
        assert sink.events[-1]["type"] == "run_finished"
        assert sink.events[-1]["status"] == "completed"
        assert loads == ["contract-reviewer"], "preflight + run 只应加载员工一次"
        assert len(compiles) == 1, "preflight + run 只应编译图一次"
        assert len(effective_calls) == 1, "技能有效集只应装配一次"
        assert len(runnable_calls) == 1, "技能目录只应扫描一次"
        assert len(prompt_calls) == 1, "Prompt 同轮只应构建一次"
        assert projects.messages(session["session_id"])[-1]["role"] == "assistant"
    finally:
        await runner.aclose()
        db.close()


@pytest.mark.asyncio
async def test_executor_preflight_reused_for_pending_confirmation_resume(
    tmp_path, monkeypatch,
):
    model = MockChatModel(script=[
        ModelReply(tool_calls=[ToolCall(
            id="confirm-p0b", name="contract.confirm",
            args={"risk_summary": "需确认"},
        )]),
        ModelReply(text="已确认完成"),
    ])
    db, projects, project, session, runner = _setup_kernel(tmp_path, monkeypatch, model=model)
    loads: list[str] = []
    original_load = executor_mod._load_employee_tenant

    def counting_load(*args, **kwargs):
        loads.append(args[1])
        return original_load(*args, **kwargs)

    compiles: list[int] = []
    original_compile = executor_mod.compile

    def counting_compile(*args, **kwargs):
        compiles.append(1)
        return original_compile(*args, **kwargs)

    monkeypatch.setattr(executor_mod, "_load_employee_tenant", counting_load)
    monkeypatch.setattr(executor_mod, "compile", counting_compile)
    executor = CangqingKernelExecutor(runner, message_store=projects)
    try:
        first_sink = _Sink()
        first = ExecutionContext(
            run_id="run-p0b-i1",
            request=_core_request(
                project_id=project["id"], session_id=session["session_id"], message="审查合同",
            ),
            cancel_event=asyncio.Event(),
        )
        with pytest.raises(Exception) as interrupted:
            await executor.execute(first, first_sink)
        assert interrupted.value.__class__.__name__ == "ApprovalRequested"
        assert loads == ["contract-reviewer"]
        assert len(compiles) == 1
        pending = await runner.pending_interrupts(session["session_id"])
        assert pending and pending[0]["tool"] == "contract.confirm"

        loads.clear()
        compiles.clear()
        second_sink = _Sink()
        second = ExecutionContext(
            run_id="run-p0b-i2",
            request=_core_request(
                project_id=project["id"], session_id=session["session_id"], message="确认",
            ),
            cancel_event=asyncio.Event(),
        )
        await executor.execute(second, second_sink)
        assert second_sink.events[-1]["type"] == "run_finished"
        assert second_sink.events[-1]["status"] == "completed"
        # preflight 一次 + resume 复用 preflight（不再重复 load/compile）
        assert loads == ["contract-reviewer"]
        assert len(compiles) == 1
        assert projects.messages(session["session_id"])[-1]["content"] == "已确认完成"
    finally:
        await runner.aclose()
        db.close()


def test_prompt_assembler_reads_employee_zones_once(tmp_path, monkeypatch):
    db, _projects, _project, _session, _runner = _setup_kernel(tmp_path, monkeypatch)
    try:
        instance = load_employee(db, "contract-reviewer")
        metrics = RunMetrics(run_id="run-prompt")
        token = set_current_metrics(metrics)
        try:
            assembly = PromptAssembler(db).assemble(instance, user_id="alice")
        finally:
            reset_current_metrics(token)
        assert assembly.text
        # official 区合并为 1 次 + user 记忆 1 次 = 2 次查询（原为 3 次）
        assert metrics.db["queries"] == 2
    finally:
        db.close()


@pytest.mark.asyncio
async def test_tenant_kernel_executor_initializes_tenant_once(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/tenant-init.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DB_INIT_CACHE_ENABLED", "1")
    reset_db_init_cache()
    init_calls: list[int] = []
    original_init = Database.init

    def counting_init(self):
        init_calls.append(1)
        return original_init(self)

    monkeypatch.setattr(Database, "init", counting_init)
    executor = TenantKernelExecutor()
    default_tenant = "00000000-0000-4000-8000-000000000001"
    try:
        tenant_a, runner_a, projects_a = executor._runner(default_tenant)
        tenant_b, runner_b, projects_b = executor._runner(default_tenant)
        assert tenant_a == tenant_b == "default"
        assert runner_a is runner_b
        assert projects_a is projects_b
        assert len(init_calls) == 1, "同一 executor 租户初始化/migration 只应一次"
    finally:
        await executor.aclose()


@pytest.mark.skipif(
    not __import__("os").environ.get("CQ_TEST_PG_ADMIN_URL"),
    reason="需要 CQ_TEST_PG_ADMIN_URL 运行 PG 专项测试",
)
def test_pg_pool_reuse_transaction_and_init_cache(tmp_path, monkeypatch):
    from _pg_support import create_pg_test_database, pg_admin_url

    monkeypatch.setenv("CQ_DB_POOL_ENABLED", "1")
    monkeypatch.setenv("CQ_DB_POOL_MIN_SIZE", "1")
    monkeypatch.setenv("CQ_DB_POOL_MAX_SIZE", "1")
    monkeypatch.setenv("CQ_DB_POOL_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("CQ_DB_INIT_CACHE_ENABLED", "1")
    reset_db_init_cache()
    close_db_pools()
    db, drop = create_pg_test_database(pg_admin_url(), monkeypatch)
    try:
        pid1 = db.query("SELECT pg_backend_pid()")[0][0]
        pid2 = db.for_tenant("other").query("SELECT pg_backend_pid()")[0][0]
        assert pid1 == pid2, "顺序查询应复用同一池连接"

        db.execute("CREATE TABLE IF NOT EXISTS p0b_pool_t (id INTEGER PRIMARY KEY, v TEXT)")
        db.execute("DELETE FROM p0b_pool_t")
        with db.transaction():
            db.execute("INSERT INTO p0b_pool_t (id, v) VALUES (?, ?)", (1, "ok"))
        with pytest.raises(RuntimeError):
            with db.transaction():
                db.execute("INSERT INTO p0b_pool_t (id, v) VALUES (?, ?)", (2, "rolled-back"))
                raise RuntimeError("rollback")
        assert db.query("SELECT id, v FROM p0b_pool_t ORDER BY id") == [(1, "ok")]
        assert db.query("SELECT COUNT(*) FROM p0b_pool_t")[0][0] == 1

        reset_db_init_cache()
        calls: list[int] = []
        original = Database.applied_versions

        def counting_applied(self):
            calls.append(1)
            return original(self)

        monkeypatch.setattr(Database, "applied_versions", counting_applied)
        assert db.init() == []
        assert len(calls) == 1, "PG init 拿锁后只应校验一次 applied_versions"
        assert db.init() == [] and len(calls) == 1, "缓存命中不应再次校验"
        monkeypatch.setattr(Database, "applied_versions", original)
        assert db.pool_stats()["pools"] >= 1
    finally:
        drop()


@pytest.mark.skipif(
    not __import__("os").environ.get("CQ_TEST_PG_ADMIN_URL"),
    reason="需要 CQ_TEST_PG_ADMIN_URL 运行 PG 专项测试",
)
def test_pg_kernel_run_with_pool_and_to_thread(tmp_path, monkeypatch):
    import os
    import sys

    from _pg_support import create_pg_test_database, pg_admin_url

    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DB_POOL_ENABLED", "1")
    monkeypatch.setenv("CQ_DB_POOL_MIN_SIZE", "1")
    monkeypatch.setenv("CQ_DB_POOL_MAX_SIZE", "4")
    monkeypatch.setenv("CQ_DB_TO_THREAD_ENABLED", "1")
    reset_db_init_cache()
    close_db_pools()
    db, drop = create_pg_test_database(pg_admin_url(), monkeypatch)

    async def _run() -> tuple[str, str | None]:
        runner = None
        try:
            data = parse_pack_file(FIXTURE / "pack.yaml")
            import_pack(
                data, db, content_root=FIXTURE,
                license_facade=LicenseFacade.load_dev(), ingest_knowledge=False,
            )
            runner = KernelRunner(
                db, model=MockChatModel(script=[ModelReply(text="PG 运行完成。")]),
                tenant_id="default",
            )
            result = await runner.run(
                "contract-reviewer", "你好", chat_id="pg-chat-1", user_id="u-1",
            )
            return result.status, result.final_text
        finally:
            if runner is not None:
                await runner.aclose()

    old_policy = asyncio.get_event_loop_policy()
    try:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        status, final_text = asyncio.run(_run())
        assert status == "completed"
        assert final_text == "PG 运行完成。"
    finally:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(old_policy)
        drop()


@pytest.mark.skipif(
    not __import__("os").environ.get("CQ_TEST_PG_ADMIN_URL"),
    reason="需要 CQ_TEST_PG_ADMIN_URL 运行 PG 专项测试",
)
def test_pg_pool_disabled_falls_back_to_short_connections(tmp_path, monkeypatch):
    from _pg_support import create_pg_test_database, pg_admin_url

    monkeypatch.setenv("CQ_DB_POOL_ENABLED", "0")
    reset_db_init_cache()
    close_db_pools()
    db, drop = create_pg_test_database(pg_admin_url(), monkeypatch)
    try:
        assert db.query("SELECT 1")[0][0] == 1
        with db.transaction():
            db.execute("CREATE TABLE IF NOT EXISTS p0b_short_t (id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO p0b_short_t (id) VALUES (?)", (1,))
        assert db.query("SELECT COUNT(*) FROM p0b_short_t")[0][0] >= 1
    finally:
        drop()
