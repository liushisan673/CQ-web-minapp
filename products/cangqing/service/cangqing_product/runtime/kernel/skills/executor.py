"""本地可信技能执行器（docs/43 §4.3、docs/66 B3）。

- 技能目录由管理员导入，视为可信代码；
- 入口脚本必须在技能目录内（拒绝 ``..``/绝对路径/符号链接逃逸）；
- 工作目录为项目工作区，参数中的 ``/work``、``/skill`` 映射到真实路径，
  兼容既有技能提示词；
- 环境变量走白名单，不注入模型 Key、数据库凭据；
- 资源限制：内存 / CPU 时间 / 进程数 / 超时，命中上限时终止整棵进程树；
  Windows 用 Job Object，POSIX 用 rlimit；
- 网络：默认允许；``CQ_SKILL_LOCAL_NETWORK=deny`` 时在 POSIX 用
  ``unshare -n`` 断网，平台不支持则拒绝执行（不静默放开）。
"""

from __future__ import annotations

import ctypes
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.sandbox.runner import SandboxResult
from cangqing_product.runtime.kernel.skills import limits as skill_limits
from cangqing_product.runtime.kernel.skills import runtime as skill_runtime

#: 环境变量白名单：只放行进程运行必需项，其余（Key/DSN/Token）一律不继承。
_SAFE_ENV_KEYS = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "LC_ALL", "LC_CTYPE",
    "PYTHONIOENCODING", "PYTHONUTF8", "NUMBER_OF_PROCESSORS",
})

# Windows Job Object 常量与结构（仅 os.name == "nt" 时使用）。
_JOB_OBJECT_LIMIT_JOB_TIME = 0x00000004
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1

_KERNEL32 = None


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", ctypes.c_uint32),
        ("TotalProcesses", ctypes.c_uint32),
        ("ActiveProcesses", ctypes.c_uint32),
        ("TotalTerminatedProcesses", ctypes.c_uint32),
    ]


def _kernel32() -> Any:
    global _KERNEL32
    if _KERNEL32 is None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
        ]
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.QueryInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
        ]
        kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        _KERNEL32 = kernel32
    return _KERNEL32


def _win_job_create(limits: dict[str, Any]) -> int | None:
    if os.name != "nt":
        return None
    try:
        kernel32 = _kernel32()
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | _JOB_OBJECT_LIMIT_JOB_TIME
            | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        info.BasicLimitInformation.PerJobUserTimeLimit = int(limits["cpu_seconds"]) * 10_000_000
        info.BasicLimitInformation.ActiveProcessLimit = int(limits["processes"])
        info.ProcessMemoryLimit = int(limits["memory_mb"]) * 1024 * 1024
        ok = kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info),
        )
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return job
    except Exception:  # noqa: BLE001 - 限制装配失败时降级为仅超时控制
        return None


def _win_job_assign(job: int, proc: subprocess.Popen) -> bool:
    try:
        handle = getattr(proc, "_handle", None)
        if not handle:
            return False
        return bool(_kernel32().AssignProcessToJobObject(job, ctypes.c_void_p(int(handle))))
    except Exception:  # noqa: BLE001
        return False


def _win_job_peak_mb(job: int) -> int:
    try:
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        ok = _kernel32().QueryInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info), None,
        )
        return int(info.PeakProcessMemoryUsed) // (1024 * 1024) if ok else 0
    except Exception:  # noqa: BLE001
        return 0


def _win_job_cpu_seconds(job: int) -> float:
    try:
        info = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
        ok = _kernel32().QueryInformationJobObject(
            job, _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(info), ctypes.sizeof(info), None,
        )
        return max(int(info.TotalUserTime), 0) / 10_000_000 if ok else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _win_job_terminate(job: int) -> None:
    try:
        _kernel32().TerminateJobObject(job, 1)
    except Exception:  # noqa: BLE001
        pass


def _win_job_close(job: int) -> None:
    try:
        _kernel32().CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass


def _posix_preexec(limits: dict[str, Any]) -> Any:
    def _apply() -> None:
        import resource

        memory = int(limits["memory_mb"]) * 1024 * 1024
        cpu = int(limits["cpu_seconds"])
        processes = int(limits["processes"])
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
        try:
            resource.setrlimit(resource.RLIMIT_NPROC, (processes, processes))
        except (ValueError, OSError):
            pass

    return _apply


def _venv_python(venv: str) -> str:
    root = Path(venv)
    candidates = (root / "Scripts" / "python.exe", root / "bin" / "python")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ""


def interpreter_for(skill_dir: Path) -> str:
    """优先用技能独立 venv 的解释器；未安装依赖时回落到当前运行时。"""
    manifest = skill_runtime.read_manifest(skill_dir)
    python = _venv_python(str(manifest.get("venv") or ""))
    return python or sys.executable


def _map_path(value: str, skill_dir: Path, workspace: Path) -> str:
    """把技能提示词里的容器路径映射到宿主真实路径。"""
    if value == "/work":
        return str(workspace)
    if value.startswith("/work/"):
        return str(workspace / value[len("/work/"):])
    if value == "/skill":
        return str(skill_dir)
    if value.startswith("/skill/"):
        return str(skill_dir / value[len("/skill/"):])
    return value


def _limit_reason(
    returncode: int | None, job: int | None, limits: dict[str, Any], stderr: str = ""
) -> str:
    """根据退出码、作业统计与 stderr 判断是否命中资源上限。"""
    if os.name == "nt" and job is not None and "Unable to create process using" in (stderr or ""):
        # Job 的 ActiveProcessLimit 命中时，Python 的 Popen 不一定抛异常，
        # 子进程会以启动失败信息落到 stderr。
        return "processes"
    if not returncode:
        return ""
    if os.name == "nt" and job is not None:
        peak_mb = _win_job_peak_mb(job)
        if peak_mb and peak_mb >= int(limits["memory_mb"]) * 0.9:
            return "oom"
        if _win_job_cpu_seconds(job) >= int(limits["cpu_seconds"]) * 0.95:
            return "cpu"
        return ""
    # POSIX：SIGXCPU/SIGKILL 由 rlimit 或超时触发
    if returncode in (-signal.SIGXCPU, -signal.SIGKILL, 128 + signal.SIGXCPU, 128 + signal.SIGKILL):
        return "cpu"
    return ""


def _kill_tree(proc: subprocess.Popen, job: int | None) -> None:
    try:
        if os.name == "nt":
            if job is not None:
                _win_job_terminate(job)
            else:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True, timeout=10,
                )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:  # noqa: BLE001 - 终止失败仍继续回收进程
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


class LocalSkillExecutor:
    """本地子进程执行技能入口脚本。"""

    def __init__(self, python: str | None = None) -> None:
        self.python = python or ""

    def run(
        self, *, skill_dir: Path, entrypoint: str, args: list[str] | None = None,
        project_dir: Path, timeout_seconds: int = 120, input_text: str = "",
    ) -> SandboxResult:
        root = Path(skill_dir).resolve()
        if not root.is_dir():
            return SandboxResult(ok=False, error=f"技能目录不存在: {root}", executor="local")
        target = (root / str(entrypoint or "")).resolve()
        if target != root and root not in target.parents:
            return SandboxResult(ok=False, error=f"入口脚本越界: {entrypoint}", executor="local")
        if not target.is_file():
            return SandboxResult(ok=False, error=f"入口脚本不存在: {entrypoint}", executor="local")
        project = Path(project_dir).resolve()
        if not project.is_dir():
            return SandboxResult(ok=False, error="项目工作区不存在", executor="local")
        if timeout_seconds < 1 or timeout_seconds > 300:
            return SandboxResult(ok=False, error="超时必须在 1~300 秒", executor="local")
        args = [str(item) for item in (args or [])]
        if len(args) > 50 or any(len(item) > 2000 for item in args):
            return SandboxResult(ok=False, error="参数过多或过长", executor="local")
        if len(input_text) > 200_000:
            return SandboxResult(ok=False, error="标准输入超过 200000 字符上限", executor="local")

        limits = skill_limits.snapshot("local")
        command = [self.python or interpreter_for(root), str(target), *(
            _map_path(item, root, project) for item in args
        )]
        if limits["network"] == "deny":
            if os.name != "posix" or not shutil.which("unshare"):
                return SandboxResult(
                    ok=False,
                    error="当前平台不支持本地断网执行：请改用 Docker 执行器，"
                          "或设置 CQ_SKILL_LOCAL_NETWORK=allow",
                    executor="local", limit_reason="network_denied", limits=limits,
                )
            command = ["unshare", "-n", "--", *command]

        started = time.monotonic()
        job: int | None = None
        proc: subprocess.Popen | None = None
        with tempfile.TemporaryDirectory(prefix="cq-skill-tmp-") as tmp:
            env = {
                key: value for key, value in os.environ.items()
                if key.upper() in _SAFE_ENV_KEYS
            }
            env.update({
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUTF8": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOME": tmp,
                "TEMP": tmp,
                "TMP": tmp,
                "CQ_SKILL_DIR": str(root),
                "CQ_WORK_DIR": str(project),
            })
            popen_kwargs: dict[str, Any] = {
                "cwd": str(project), "env": env,
                "stdin": subprocess.PIPE, "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE, "text": True,
                "encoding": "utf-8", "errors": "replace",
            }
            try:
                if os.name == "nt":
                    job = _win_job_create(limits)
                    proc = subprocess.Popen(command, **popen_kwargs)
                    if job is not None and not _win_job_assign(job, proc):
                        _win_job_close(job)
                        job = None
                else:
                    proc = subprocess.Popen(
                        command, start_new_session=True,
                        preexec_fn=_posix_preexec(limits), **popen_kwargs,
                    )
                limits["enforced"] = job is not None or os.name != "nt"
                try:
                    stdout, stderr = proc.communicate(input=input_text, timeout=timeout_seconds)
                except subprocess.TimeoutExpired:
                    _kill_tree(proc, job)
                    try:
                        stdout, stderr = proc.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        stdout, stderr = "", ""
                    return SandboxResult(
                        ok=False, stdout=(stdout or "")[-50000:],
                        stderr=(stderr or "")[-50000:], exit_code=proc.returncode,
                        error=f"执行超时（>{timeout_seconds}s）",
                        duration_ms=int((time.monotonic() - started) * 1000),
                        executor="local", limit_reason="timeout", limits=limits,
                    )
                reason = _limit_reason(proc.returncode, job, limits, stderr or "")
                return SandboxResult(
                    ok=proc.returncode == 0,
                    stdout=(stdout or "")[-50000:],
                    stderr=(stderr or "")[-50000:],
                    exit_code=proc.returncode,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    executor="local", limit_reason=reason, limits=limits,
                )
            except Exception as e:  # noqa: BLE001 - 执行失败不泄露内部异常细节
                return SandboxResult(
                    ok=False, error=str(e), executor="local",
                    duration_ms=int((time.monotonic() - started) * 1000),
                    limits=limits,
                )
            finally:
                if job is not None:
                    _win_job_close(job)
