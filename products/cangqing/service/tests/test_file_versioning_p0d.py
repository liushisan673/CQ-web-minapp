"""P0-D：Skill 安全隔离、差异扫描登记、来源上下文透传。"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.changes import ChangeService
from cangqing_product.runtime.kernel.skills import runtime as skill_runtime
from cangqing_product.runtime.kernel.skills import isolation as skill_isolation
from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    from _pg_support import create_pg_test_database, pg_admin_url

    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.delenv("CQ_SKILL_IMAGE", raising=False)
    admin_url = pg_admin_url()
    drop = None
    if admin_url:
        database, drop = create_pg_test_database(admin_url, monkeypatch)
    else:
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/p0d.db")
        database = Database()
        database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack-1", "1.0.0", "active", "{}"),
    )
    yield database
    if drop is not None:
        drop()
    else:
        database.close()


def _install_skill(tmp_path, name="demo-skill", writes_files=True, script="print('ok')"):
    source = tmp_path / "src" / name
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text(f"---\nname: {name}\n---\n说明", encoding="utf-8")
    (source / "scripts" / "main.py").write_text(script, encoding="utf-8")
    manifest = {
        "name": name,
        "entrypoint": "scripts/main.py",
        "entrypoints": ["scripts/main.py"],
        "requirements": "",
        "trust_level": "local-trusted",
        "writes_files": writes_files,
        "source": "test",
        "usage": "",
        "files": {},
        "installed_at": "2026-01-01T00:00:00+0800",
    }
    dest = skill_runtime.skill_dir("emp-1", name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        import shutil
        shutil.rmtree(dest)
    import shutil
    shutil.copytree(source, dest)
    (dest / "skill.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return str(dest)


def _session(store: ProjectStore) -> tuple[str, str]:
    project = store.create(name="P0D", employee_id="emp-1", owner_id="alice")
    session = store.create_session(project["id"], "alice")
    return project["id"], session["session_id"]


def test_skill_exec_fail_closed_without_isolation(db, tmp_path, monkeypatch):
    store = ProjectStore(db)
    project_id, session_id = _session(store)
    _install_skill(tmp_path, writes_files=True)
    _install_skill(tmp_path, name="readonly-skill", writes_files=False)
    monkeypatch.setattr(skill_isolation, "select_backend", lambda: "")
    monkeypatch.setattr(skill_isolation, "isolation_available", lambda: False)
    formal_before = store.list_files(project_id)

    async def scenario():
        _specs, fns = await build_builtin_tools(
            db, "emp-1", [], session_id=session_id, user_id="alice",
        )
        assert "skill.exec" in fns
        write = await fns["skill.exec"](ToolCall(
            id="1", name="skill.exec", args={"name": "demo-skill"},
        ))
        assert write["ok"] is False and "安全技能隔离" in write["error"]
        readonly = await fns["skill.exec"](ToolCall(
            id="2", name="skill.exec", args={"name": "readonly-skill"},
        ))
        assert readonly["ok"] is False and "只读技能同样需要沙箱" in readonly["error"]
        return write, readonly

    asyncio.run(scenario())
    assert store.list_files(project_id) == formal_before
    # 拒绝审计记录
    rows = db.query(
        "SELECT payload FROM audit_event WHERE tenant_id = ? "
        "AND event_type = ? ORDER BY ts DESC LIMIT 20",
        ("default", "admin_action"),
    )
    assert any(
        "agent_file_write_denied" in (
            row[0] if isinstance(row[0], str) else json.dumps(row[0], ensure_ascii=False)
        )
        for row in rows
    )


def test_skill_exec_isolated_diff_registered_as_pending_proposal(db, tmp_path, monkeypatch):
    store = ProjectStore(db)
    project_id, session_id = _session(store)
    store.save_file(project_id, "a.txt", b"old-a", "text/plain")
    skill_dir = _install_skill(tmp_path, writes_files=True)
    # 先在同轮 staging 了 a.txt 的新内容，验证工作副本来自 DB 有效版本
    service = ChangeService(db, store=store)
    from cangqing_product.runtime.kernel.projects.changes import ChangeContext

    ctx = ChangeContext(session_id=session_id, employee_id="emp-1", turn_key="run-turn-1")
    staged = service.stage_write(project_id, "a.txt", b"pending-a", "text/plain", ctx)

    monkeypatch.setattr(skill_isolation, "isolation_available", lambda: True)
    monkeypatch.setattr(skill_isolation, "select_backend", lambda: "fake")

    def fake_run(*, skill_dir, entrypoint, args, work_dir, timeout_seconds,
                 input_text, session_id, writes_files=True):
        # 只应看到 staging 工作副本（DB 有效版本），不是正式文件
        assert (Path(work_dir) / "a.txt").read_text(encoding="utf-8") == "pending-a"
        # 正式目录未被挂载，模拟脚本只写工作副本
        assert Path(work_dir).resolve() != (store.root / project_id).resolve()
        (Path(work_dir) / "交付").mkdir(parents=True, exist_ok=True)
        (Path(work_dir) / "交付" / "out.txt").write_text("generated", encoding="utf-8")
        (Path(work_dir) / "a.txt").write_text("pending-a-updated", encoding="utf-8")
        (Path(work_dir) / "b.txt").write_text("renamed-target", encoding="utf-8")
        from cangqing_product.runtime.kernel.sandbox.runner import SandboxResult

        return SandboxResult(ok=True, stdout="ok", exit_code=0, executor="fake")

    monkeypatch.setattr(skill_isolation, "run_skill_isolated", fake_run)
    # 为验证重命名检测：工作副本新增与删除同 sha
    def fake_run_with_rename(*, skill_dir, entrypoint, args, work_dir, timeout_seconds,
                             input_text, session_id, writes_files=True):
        work = Path(work_dir)
        assert (work / "a.txt").read_text(encoding="utf-8") == "pending-a"
        (work / "交付").mkdir(parents=True, exist_ok=True)
        (work / "交付" / "out.txt").write_text("generated", encoding="utf-8")
        (work / "a.txt").write_text("pending-a-updated", encoding="utf-8")
        # 删除原文件并新增同内容路径 -> 判定为重命名
        payload = (work / "rest.txt").read_bytes()
        (work / "rest.txt").unlink()
        (work / "交付" / "rest-renamed.txt").write_bytes(payload)
        from cangqing_product.runtime.kernel.sandbox.runner import SandboxResult

        return SandboxResult(ok=True, stdout="ok", exit_code=0, executor="fake")

    monkeypatch.setattr(skill_isolation, "run_skill_isolated", fake_run_with_rename)
    store.save_file(project_id, "rest.txt", b"rest-content", "text/plain")

    async def scenario():
        # 使用与 staging 相同的 turn_key，确保落入同一提案
        _specs, fns = await build_builtin_tools(
            db, "emp-1", [], session_id=session_id, user_id="alice",
            change_context=ctx,
        )
        return await fns["skill.exec"](ToolCall(
            id="3", name="skill.exec", args={"name": "demo-skill"},
        ))

    result = asyncio.run(scenario())
    assert result["ok"] is True and result["pending_review"] is True
    assert result["change_set_id"] == staged["change_set_id"]
    assert {f["change_type"] for f in result["files"]} >= {"added", "modified", "renamed"}
    # 正式文件完全不变
    assert store.read_text(project_id, "a.txt")["text"] == "old-a"
    assert not (store.root / project_id / "交付" / "out.txt").exists()
    detail = service.get_change_set_detail(project_id, result["change_set_id"])
    paths = {(i["change_type"], i.get("new_path")) for i in detail["items"]}
    assert ("added", "交付/out.txt") in paths
    assert ("modified", "a.txt") in paths
    assert ("renamed", "交付/rest-renamed.txt") in paths
    # 接受后正式落盘
    service.accept_change_set(project_id, result["change_set_id"], actor="alice")
    assert store.read_text(project_id, "a.txt")["text"] == "pending-a-updated"
    assert store.read_text(project_id, "交付/out.txt")["text"] == "generated"
    assert store.read_text(project_id, "交付/rest-renamed.txt")["text"] == "rest-content"


def test_skill_scan_rejects_symlink_and_hardlink_escape(db, tmp_path, monkeypatch):
    store = ProjectStore(db)
    project_id, session_id = _session(store)
    _install_skill(tmp_path, writes_files=True)
    monkeypatch.setattr(skill_isolation, "isolation_available", lambda: True)
    monkeypatch.setattr(skill_isolation, "select_backend", lambda: "fake")

    outside = tmp_path / "outside-secret.txt"
    outside.write_text("secret", encoding="utf-8")

    def fake_symlink(*, work_dir, **kwargs):
        from cangqing_product.runtime.kernel.sandbox.runner import SandboxResult
        try:
            os.symlink(outside, Path(work_dir) / "link.txt")
        except (OSError, NotImplementedError) as exc:
            pytest.skip(f"symlink unsupported: {exc}")
        return SandboxResult(ok=True, stdout="ok", exit_code=0, executor="fake")

    monkeypatch.setattr(skill_isolation, "run_skill_isolated", fake_symlink)

    async def scenario():
        _specs, fns = await build_builtin_tools(
            db, "emp-1", [], session_id=session_id, user_id="alice",
        )
        return await fns["skill.exec"](ToolCall(
            id="4", name="skill.exec", args={"name": "demo-skill"},
        ))

    result = asyncio.run(scenario())
    assert result["ok"] is False and "符号链接" in result["error"]
    assert store.list_files(project_id) == []

    # 硬链接 / 特殊文件扫描拒绝
    work = tmp_path / "work-hard"
    work.mkdir()
    original = tmp_path / "hard-src.txt"
    original.write_bytes(b"x")
    hard = work / "hard.txt"
    try:
        os.link(original, hard)
    except (OSError, NotImplementedError):
        pytest.skip("hardlink unsupported")
    with pytest.raises(skill_isolation.IsolationError) as info:
        skill_isolation.scan_workcopy(work)
    assert "硬链接" in str(info.value)


def test_skill_exec_real_docker_sandbox_registers_diff(db, tmp_path, monkeypatch):
    """真实 Docker 镜像 cangqing-skill-runtime 执行技能：只写 /work 副本，差异登记提案。"""
    if not skill_isolation.docker_available():
        pytest.skip("docker skill image unavailable")
    monkeypatch.setenv("CQ_SKILL_EXECUTOR", "docker")
    store = ProjectStore(db)
    project_id, session_id = _session(store)
    store.save_file(project_id, "a.txt", b"formal-old", "text/plain")
    script = (
        "from pathlib import Path\n"
        "work = Path('/work')\n"
        "(work / '交付').mkdir(parents=True, exist_ok=True)\n"
        "(work / '交付' / 'docker-out.txt').write_text('docker-generated', encoding='utf-8')\n"
        "(work / 'a.txt').write_text('docker-updated', encoding='utf-8')\n"
        "print('docker-skill-ok')\n"
    )
    _install_skill(tmp_path, name="docker-skill", writes_files=True, script=script)
    service = ChangeService(db, store=store)

    async def scenario():
        _specs, fns = await build_builtin_tools(
            db, "emp-1", [], session_id=session_id, user_id="alice",
        )
        return await fns["skill.exec"](ToolCall(
            id="docker-1", name="skill.exec", args={"name": "docker-skill"},
        ))

    result = asyncio.run(scenario())
    assert result["ok"] is True, result
    assert "docker-skill-ok" in result.get("stdout", "")
    assert result["pending_review"] is True
    assert result["change_set_id"]
    assert result["executor"] == "docker"
    assert {f["change_type"] for f in result["files"]} >= {"added", "modified"}
    # 正式文件保持不变（容器只挂载 staging 工作副本）
    assert store.read_text(project_id, "a.txt")["text"] == "formal-old"
    assert not (store.root / project_id / "交付" / "docker-out.txt").exists()
    detail = service.get_change_set_detail(project_id, result["change_set_id"])
    paths = {(i["change_type"], i.get("new_path")) for i in detail["items"]}
    assert ("added", "交付/docker-out.txt") in paths
    assert ("modified", "a.txt") in paths
    # 接受后正式落盘
    service.accept_change_set(project_id, result["change_set_id"], actor="alice")
    assert store.read_text(project_id, "a.txt")["text"] == "docker-updated"
    assert store.read_text(project_id, "交付/docker-out.txt")["text"] == "docker-generated"


def test_change_context_propagation_scheduler_and_team(db, tmp_path, monkeypatch):
    store = ProjectStore(db)
    project_id, session_id = _session(store)
    _install_skill(tmp_path, writes_files=True)

    # 定时任务：_deliver 构造 schedule 来源上下文并透传 RunnerInbox
    captured: dict = {}

    class FakeRunner:
        db = Database()
        tenant_id = "default"

        async def run(self, employee_id, text, **kwargs):
            captured["kwargs"] = kwargs
            sid = session_id

            class R:
                status = "completed"
                final_text = "done"
                session_id = sid
                interrupts = []
                event_ids = []

            return R()

    from cangqing_product.runtime.services.scheduler_runtime import SchedulerService

    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "0")
    service = SchedulerService(Database(), runner=FakeRunner())
    item = {
        "id": "sched-1", "project_id": project_id, "employee_id": "emp-1",
        "prompt": "定时任务", "tenant_id": "default", "mode": "web",
        "_schedule_run_id": "sched-run-1",
    }
    asyncio.run(service._deliver(item, "emp-1", session_id))
    ctx = captured["kwargs"].get("change_context")
    assert ctx is not None
    assert ctx.origin_type == "schedule" and ctx.origin_id == "sched-1"
    assert ctx.origin_meta.get("schedule_run_id") == "sched-run-1"
    assert ctx.turn_key == "schedule:sched-1:sched-run-1"

    # 团队任务：_execute_task 显式传 team_task 来源
    from cangqing_product.runtime.kernel.team.orchestrator import TeamOrchestrator

    team_captured: dict = {}

    class FakeTeamRunner:
        async def run(self, employee_id, text, **kwargs):
            team_captured.update(kwargs)
            sid = session_id

            class R:
                status = "completed"
                final_text = "team-done"
                interrupts = []
                session_id = sid

            return R()

    orch = TeamOrchestrator(db, runner=FakeTeamRunner(), enable_planner=False, tenant_id="default")
    orch._update_task = lambda *a, **k: None
    task = {
        "id": "task-1", "title": "子任务", "role": "专员", "prompt": "做事",
        "position": 0, "employee_id": "emp-2",
    }
    asyncio.run(orch._execute_task(task, "team-run-1", project_id, "alice", "", "需求"))
    assert team_captured.get("origin_type") == "team_task"
    assert team_captured.get("origin_id") == "task-1"
    assert team_captured.get("origin_meta", {}).get("team_run_id") == "team-run-1"
    assert team_captured.get("origin_meta", {}).get("team_task_id") == "task-1"
    # 团队工具提示词不再引导直接写正式文件
    src = Path("cangqing_product/runtime/kernel/team/orchestrator.py").read_text(encoding="utf-8")
    assert "待审查的文件变更" in src
