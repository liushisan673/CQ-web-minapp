"""技能资源限制与容器安全（docs/43 §4.4、docs/66 B3）。"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.skills import deps, limits
from cangqing_product.runtime.kernel.skills.executor import LocalSkillExecutor
from cangqing_product.runtime.kernel.skills.store import SkillStore
from cangqing_product.runtime.storage.db import Database


def _runnable_skill(root: Path, script: str, *, name: str = "demo") -> Path:
    target = root / name
    (target / "scripts").mkdir(parents=True)
    (target / "SKILL.md").write_text(f"---\nname: {name}\n---\n说明", encoding="utf-8")
    (target / "scripts" / "main.py").write_text(script, encoding="utf-8")
    return target


def _db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Database:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/runtime.db")
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES ('emp-1', 'same', 'pack', '1', 'active', '{}', 'default')"
    )
    return db


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        output = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True,
        ).stdout
        return str(pid) in output
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_limits_read_from_env_and_clamped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CQ_SKILL_MAX_MEMORY_MB", "256")
    monkeypatch.setenv("CQ_SKILL_MAX_CPU_SECONDS", "30")
    monkeypatch.setenv("CQ_SKILL_MAX_PROCESSES", "8")
    monkeypatch.setenv("CQ_SKILL_LOCAL_NETWORK", "deny")

    snapshot = limits.snapshot("local")
    assert snapshot == {
        "memory_mb": 256, "cpu_seconds": 30, "processes": 8, "network": "deny",
    }
    assert limits.snapshot("docker")["network"] == "none"

    monkeypatch.setenv("CQ_SKILL_MAX_MEMORY_MB", "999999")
    monkeypatch.setenv("CQ_SKILL_MAX_PROCESSES", "0")
    assert limits.snapshot("local")["memory_mb"] == 8192
    assert limits.snapshot("local")["processes"] == 1


@pytest.mark.skipif(
    os.name == "posix" and shutil.which("unshare") is not None,
    reason="该平台支持本地断网，按策略会真实执行",
)
def test_local_network_deny_rejected_without_platform_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CQ_SKILL_LOCAL_NETWORK", "deny")
    skill = _runnable_skill(tmp_path / "skills", "print('ok')\n")
    project = tmp_path / "project"
    project.mkdir()

    result = LocalSkillExecutor().run(
        skill_dir=skill, entrypoint="scripts/main.py", args=[], project_dir=project,
    )

    assert result.ok is False
    assert result.limit_reason == "network_denied"
    assert "不支持本地断网执行" in result.error


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object 内存上限用例")
def test_local_executor_memory_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CQ_SKILL_MAX_MEMORY_MB", "128")
    skill = _runnable_skill(
        tmp_path / "skills",
        "data = []\nwhile True:\n    data.append(bytearray(1024 * 1024))\n",
    )
    project = tmp_path / "project"
    project.mkdir()

    result = LocalSkillExecutor().run(
        skill_dir=skill, entrypoint="scripts/main.py", args=[],
        project_dir=project, timeout_seconds=60,
    )

    assert result.ok is False
    assert result.limit_reason == "oom"
    assert result.limits["enforced"] is True


def test_local_executor_process_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CQ_SKILL_MAX_PROCESSES", "8")
    skill = _runnable_skill(
        tmp_path / "skills",
        "import os, subprocess, sys, time\n"
        "out = sys.argv[1]\n"
        "os.makedirs(out, exist_ok=True)\n"
        "for index in range(20):\n"
        "    try:\n"
        "        subprocess.Popen([\n"
        "            sys.executable, '-c',\n"
        "            f\"open(r'{out}/child_{index}.txt', 'w').write('1')\",\n"
        "        ])\n"
        "    except OSError:\n"
        "        pass\n"
        "time.sleep(2)\n",
    )
    project = tmp_path / "project"
    project.mkdir()

    result = LocalSkillExecutor().run(
        skill_dir=skill, entrypoint="scripts/main.py",
        args=["/work/children"], project_dir=project, timeout_seconds=60,
    )

    assert result.ok is True
    children = list((project / "children").glob("child_*.txt"))
    assert len(children) <= 7
    if os.name == "nt":
        assert result.limit_reason == "processes"


def test_local_executor_timeout_kills_process_tree(tmp_path: Path) -> None:
    skill = _runnable_skill(
        tmp_path / "skills",
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "open(sys.argv[1], 'w', encoding='utf-8').write(str(child.pid))\n"
        "time.sleep(60)\n",
    )
    project = tmp_path / "project"
    project.mkdir()

    result = LocalSkillExecutor().run(
        skill_dir=skill, entrypoint="scripts/main.py",
        args=["/work/child.pid"], project_dir=project, timeout_seconds=2,
    )

    assert result.ok is False
    assert result.limit_reason == "timeout"
    child_pid = int((project / "child.pid").read_text(encoding="utf-8"))
    time.sleep(1)
    assert _pid_alive(child_pid) is False


def test_requirements_validation_blocks_unsafe_sources(tmp_path: Path) -> None:
    target = tmp_path / "requirements.txt"
    cases = {
        "-i https://evil.example/simple\n": "不允许 pip 选项",
        "--extra-index-url https://evil.example/simple\n": "不允许 pip 选项",
        "git+https://github.com/x/y.git\n": "不允许直接引用",
        "demo @ https://evil.example/demo.whl\n": "不允许直接引用",
        "C:\\skills\\demo.whl\n": "不允许直接引用",
        "numpy==2.0\n": "",
        "requests[socks]>=2.0 ; python_version > '3.8'\n": "",
    }
    for content, expected in cases.items():
        target.write_text(content, encoding="utf-8")
        error = deps.validate_requirements(target, allowed=set())
        if expected:
            assert expected in error, content
        else:
            assert error == "", content


def test_requirements_whitelist(tmp_path: Path) -> None:
    target = tmp_path / "requirements.txt"
    target.write_text("numpy==2.0\n", encoding="utf-8")
    assert "白名单" in deps.validate_requirements(target, allowed={"requests"})

    target.write_text("requests[socks]>=2.0\n", encoding="utf-8")
    assert deps.validate_requirements(target, allowed={"requests"}) == ""


def test_ensure_venv_rejects_unsafe_requirements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CQ_SKILL_ENVS_DIR", str(tmp_path / "envs"))
    skill = _runnable_skill(tmp_path / "skills", "print('ok')")
    (skill / "requirements.txt").write_text(
        "-i https://evil.example/simple\n", encoding="utf-8"
    )

    result = deps.ensure_venv(
        skill_dir=skill, requirements="requirements.txt",
        employee_id="emp-1", skill_name="demo",
    )

    assert result["status"] == "failed"
    assert result["rejected"] is True
    assert result["venv"] == ""
    assert "依赖校验未通过" in result["log"]
    assert not (tmp_path / "envs").exists()


def test_skill_run_log_records_executor_and_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db(tmp_path, monkeypatch)
    try:
        store = SkillStore(db)
        skill = store.create(
            "emp-1", name="demo", instruction="说明", execution_type="code",
            entrypoint="scripts/main.py",
        )
        store.record_run(
            "emp-1", skill["id"], entrypoint="scripts/main.py", args=[],
            exit_code=-1, duration_ms=10, stdout="", stderr="boom",
            output_files=[], status="failed", error="内存超限",
            executor="local", limit_reason="oom",
            limits={"memory_mb": 128, "cpu_seconds": 30, "processes": 8, "network": "allow"},
        )
        runs = store.runs("emp-1", skill["id"])
        assert runs[0]["executor"] == "local"
        assert runs[0]["limit_reason"] == "oom"
        assert runs[0]["limits"]["memory_mb"] == 128
    finally:
        db.close()


def test_docker_sandbox_network_is_blocked(tmp_path: Path) -> None:
    from cangqing_product.runtime.kernel.sandbox.runner import DockerSandbox

    sandbox = DockerSandbox()
    if not sandbox.available():
        pytest.skip("Docker 或沙箱镜像不可用")

    result = sandbox.run(
        "import socket\nsocket.create_connection(('1.1.1.1', 80), timeout=2)\n",
        timeout_seconds=10,
    )

    assert result.ok is False
    assert result.executor == "docker"
    assert result.limits["network"] == "none"
