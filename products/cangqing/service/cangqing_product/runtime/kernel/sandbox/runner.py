"""L2 代码沙箱：Docker 临时容器、无网络、只读根、只读脚本、资源配额。"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.skills import limits as skill_limits

IMAGE = "python:3.11-slim"
SKILL_IMAGE = "cangqing-skill-runtime:latest"


def _memory_mb(text: str) -> int:
    """把 docker 的 128m/1g 写法换算成 MB，用于运行记录。"""
    raw = str(text or "").strip().lower()
    try:
        if raw.endswith("g"):
            return int(float(raw[:-1]) * 1024)
        if raw.endswith("m"):
            return int(float(raw[:-1]))
        return int(float(raw))
    except ValueError:
        return 0


@dataclass
class SandboxResult:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    duration_ms: int = 0
    error: str = ""
    executor: str = ""
    limit_reason: str = ""
    limits: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "stdout": self.stdout, "stderr": self.stderr,
            "exit_code": self.exit_code, "duration_ms": self.duration_ms, "error": self.error,
            "executor": self.executor, "limit_reason": self.limit_reason,
            "limits": self.limits,
        }


class DockerSandbox:
    """只执行 Python 代码；不挂载宿主目录，不暴露密钥，不联网。"""

    def __init__(self, image: str = IMAGE) -> None:
        self.image = image

    def available(self, image: str | None = None) -> bool:
        image = image or self.image
        if shutil.which("docker") is None:
            return False
        try:
            result = subprocess.run(
                ["docker", "image", "inspect", image],
                capture_output=True, text=True, timeout=10,
            )
            return result.returncode == 0
        except Exception:  # noqa: BLE001
            return False

    def run(
        self, code: str, timeout_seconds: int = 10, memory: str = "128m",
        input_text: str = "",
    ) -> SandboxResult:
        if not code.strip():
            return SandboxResult(ok=False, error="代码为空")
        if timeout_seconds < 1 or timeout_seconds > 30:
            return SandboxResult(ok=False, error="超时必须在 1~30 秒")
        if len(input_text) > 100_000:
            return SandboxResult(ok=False, error="标准输入超过 100000 字符上限")
        if not self.available():
            return SandboxResult(ok=False, error=f"沙箱镜像不可用: {self.image}")
        limits = {
            **skill_limits.snapshot("docker"),
            "memory_mb": _memory_mb(memory),
            "cpus": "0.5",
        }
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="cq-sandbox-") as tmp:
            root = Path(tmp)
            (root / "main.py").write_text(code, encoding="utf-8")
            name = f"cq-sandbox-{int(time.time() * 1000)}"
            cmd = [
                "docker", "run", "--rm", "--name", name,
                "--network", "none",
                "--memory", memory, "--memory-swap", memory,
                "--cpus", "0.5", "--pids-limit", "64",
                "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
                "-e", "PYTHONDONTWRITEBYTECODE=1",
                "-v", f"{root}:/work:ro", "-w", "/work",
                self.image, "python", "/work/main.py",
            ]
            try:
                result = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=timeout_seconds,
                    input=input_text,
                )
                duration = int((time.monotonic() - started) * 1000)
                return SandboxResult(
                    ok=result.returncode == 0,
                    stdout=result.stdout[-20000:],
                    stderr=result.stderr[-20000:],
                    exit_code=result.returncode,
                    duration_ms=duration,
                    executor="docker",
                    limits=limits,
                )
            except subprocess.TimeoutExpired:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
                return SandboxResult(
                    ok=False, error=f"执行超时（>{timeout_seconds}s）",
                    duration_ms=int((time.monotonic() - started) * 1000),
                    executor="docker", limit_reason="timeout", limits=limits,
                )
            except Exception as e:  # noqa: BLE001 - 沙箱失败不泄露内部异常细节
                return SandboxResult(ok=False, error=str(e), executor="docker", limits=limits)

    def run_skill(
        self, *, skill_dir: Path, entrypoint: str, args: list[str], project_dir: Path,
        timeout_seconds: int = 120, memory: str = "1g", input_text: str = "",
        session_id: str = "",
    ) -> SandboxResult:
        """在技能镜像中执行技能目录内的脚本。

        - 技能目录只读挂载到 ``/skill``；
        - 项目工作区读写挂载到 ``/work``，产出文件直接落在项目目录；
        - 无网络、只读根文件系统、限制内存/CPU/进程数。
        """
        image = os.environ.get("CQ_SKILL_IMAGE", "").strip() or SKILL_IMAGE
        root = Path(skill_dir).resolve()
        target = (root / str(entrypoint or "")).resolve()
        if root not in target.parents:
            return SandboxResult(ok=False, error=f"入口脚本越界: {entrypoint}")
        if not target.is_file():
            return SandboxResult(ok=False, error=f"入口脚本不存在: {entrypoint}")
        project = Path(project_dir).resolve()
        if not project.is_dir():
            return SandboxResult(ok=False, error="项目工作区不存在")
        if timeout_seconds < 1 or timeout_seconds > 300:
            return SandboxResult(ok=False, error="超时必须在 1~300 秒")
        if len(args) > 50 or any(len(str(item)) > 2000 for item in args):
            return SandboxResult(ok=False, error="参数过多或过长")
        if len(input_text) > 200_000:
            return SandboxResult(ok=False, error="标准输入超过 200000 字符上限")
        if not self.available(image):
            return SandboxResult(ok=False, error=f"技能镜像不可用: {image}")

        limits = {
            **skill_limits.snapshot("docker"),
            "memory_mb": _memory_mb(memory),
            "cpus": "1.0",
        }
        started = time.monotonic()
        name = f"cq-skill-{int(time.time() * 1000)}"
        cmd = [
            "docker", "run", "--rm", "--name", name,
            "--network", "none",
            "--memory", memory, "--memory-swap", memory,
            "--cpus", "1.0", "--pids-limit", "128",
            "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,size=256m",
            "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "MPLBACKEND=Agg",
            "-e", "HOME=/tmp",
            "-e", f"CQ_SESSION_ID={session_id}",
            "-e", f"NANOBOT_SESSION_ID={session_id}",
            "-v", f"{root}:/skill:ro",
            "-v", f"{project}:/work:rw",
            "-w", "/skill",
        ]
        if os.name == "posix" and hasattr(os, "getuid"):
            cmd.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
        cmd.extend([image, "python", f"/skill/{target.relative_to(root).as_posix()}", *args])
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout_seconds + 10, input=input_text,
            )
            return SandboxResult(
                ok=result.returncode == 0,
                stdout=result.stdout[-50000:],
                stderr=result.stderr[-50000:],
                exit_code=result.returncode,
                duration_ms=int((time.monotonic() - started) * 1000),
                executor="docker",
                limits=limits,
            )
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
            return SandboxResult(
                ok=False, error=f"执行超时（>{timeout_seconds}s）",
                duration_ms=int((time.monotonic() - started) * 1000),
                executor="docker", limit_reason="timeout", limits=limits,
            )
        except Exception as e:  # noqa: BLE001
            return SandboxResult(ok=False, error=str(e), executor="docker", limits=limits)
