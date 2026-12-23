"""每技能独立 venv 依赖安装（docs/43 §4.2）。

- 目录：``runtime/skill-envs/<employee>/<skill>-<requirements_hash>/``
  （非默认租户镜像到 ``runtime/skill-envs/tenants/<tenant>/...``）；
- ``requirements.txt`` 内容哈希不变则复用，变了重建；
- pip 源只允许通过 ``CQ_SKILL_PIP_INDEX_URL`` 配置，不接受技能自带
  ``--index-url``；
- 安装日志取尾部，失败保留 venv 便于排查，但不写入 manifest 的可用 venv。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.skills import runtime as skill_runtime
from cangqing_product.runtime.storage.paths import repo_root
from cangqing_product.runtime.storage.tenant import DEFAULT_TENANT_ID, normalize_tenant_id

#: 默认安装超时（秒）；离线环境可通过 CQ_SKILL_PIP_TIMEOUT 调整。
DEFAULT_TIMEOUT = 600

_REQ_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def allowed_packages() -> set[str]:
    """可选包名白名单；未配置时只做形式校验。"""
    raw = os.environ.get("CQ_SKILL_ALLOWED_PACKAGES", "")
    return {_normalize(item) for item in raw.split(",") if item.strip()}


def validate_requirements(path: Path, allowed: set[str] | None = None) -> str:
    """校验 requirements 文本；返回错误信息，空串表示通过。

    拒绝 pip 选项（``-i``/``--index-url``/``--hash``）、直接引用（``git+``、
    URL、``pkg @ url``）与本地路径；配置白名单后只允许名单内的包。
    """
    allowed = allowed_packages() if allowed is None else allowed
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return f"依赖文件读取失败: {e}"
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        lowered = line.lower()
        if line.startswith("-"):
            return f"第 {lineno} 行不允许 pip 选项: {line}"
        if (
            "://" in line or lowered.startswith(("git+", "file:", "http:", "https:"))
            or " @ " in line or "/" in line or "\\" in line
        ):
            return f"第 {lineno} 行不允许直接引用或本地路径: {line}"
        match = _REQ_NAME.match(line)
        if not match:
            return f"第 {lineno} 行无法解析依赖名: {line}"
        name = match.group(0)
        if allowed and _normalize(name) not in allowed:
            return f"第 {lineno} 行依赖不在白名单: {name}"
    return ""


def envs_root() -> Path:
    raw = os.environ.get("CQ_SKILL_ENVS_DIR", "").strip()
    return Path(raw) if raw else repo_root() / "runtime" / "skill-envs"


def requirements_hash(requirements: Path | None) -> str:
    if requirements is None or not requirements.is_file():
        return "none"
    return hashlib.sha256(requirements.read_bytes()).hexdigest()


def venv_dir(
    employee_id: str, skill_name: str, digest: str, tenant_id: str | None = None
) -> Path:
    tenant = normalize_tenant_id(tenant_id)
    base = envs_root()
    if tenant != DEFAULT_TENANT_ID:
        base = base / "tenants" / tenant
    return base / skill_runtime._safe_name(employee_id) / (
        f"{skill_runtime._safe_name(skill_name)}-{digest[:16]}"
    )


def _venv_python(venv: Path) -> str:
    for candidate in (venv / "Scripts" / "python.exe", venv / "bin" / "python"):
        if candidate.is_file():
            return str(candidate)
    return ""


def _pip_env() -> dict[str, str]:
    """依赖安装环境：剔除密钥/凭据，保留 pip 需要的路径与证书变量。"""
    blocked = ("KEY", "SECRET", "TOKEN", "PASSWORD", "DSN", "MASTER")
    return {
        key: value for key, value in os.environ.items()
        if not any(word in key.upper() for word in blocked)
    }


def _tail(text: str, limit: int = 4000) -> str:
    return (text or "")[-limit:]


def _read_marker(venv: Path) -> dict[str, Any]:
    marker = venv / ".cq-skill-venv.json"
    if not marker.is_file():
        return {}
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def ensure_venv(
    *, skill_dir: Path, requirements: str, employee_id: str, skill_name: str,
    tenant_id: str | None = None, timeout_seconds: int | None = None,
) -> dict[str, Any]:
    """构建/复用技能 venv；返回状态、venv 路径与安装日志尾部。"""
    skill_dir = Path(skill_dir)
    requirements_path = (skill_dir / requirements) if requirements else None
    if requirements_path is not None and not requirements_path.is_file():
        raise ValueError(f"依赖文件不存在: {requirements}")
    digest = requirements_hash(requirements_path)
    if requirements_path is not None:
        error = validate_requirements(requirements_path)
        if error:
            return {
                "status": "failed", "reused": False, "venv": "",
                "requirements_hash": digest, "rejected": True,
                "log": f"依赖校验未通过：{error}", "duration_ms": 0,
            }
    target = venv_dir(employee_id, skill_name, digest, tenant_id)
    python = _venv_python(target)
    marker = _read_marker(target)
    if python and marker.get("requirements_hash") == digest:
        skill_runtime.update_manifest(
            skill_dir, venv=str(target), requirements_hash=digest,
            deps_installed_at=marker.get("installed_at", ""),
        )
        return {
            "status": "installed", "reused": True, "venv": str(target),
            "requirements_hash": digest, "log": "依赖未变化，复用已有 venv",
            "duration_ms": 0,
        }

    started = time.monotonic()
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        created = subprocess.run(
            [sys.executable, "-m", "venv", str(target)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=_pip_env(), timeout=120,
        )
        if created.returncode != 0:
            return {
                "status": "failed", "reused": False, "venv": "",
                "requirements_hash": digest,
                "log": _tail(created.stderr or created.stdout),
                "duration_ms": int((time.monotonic() - started) * 1000),
            }
        python = _venv_python(target)
        if not python:
            raise RuntimeError("venv 创建后找不到 Python 解释器")
        installed_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        log = "未声明 requirements，已创建独立 venv"
        if requirements_path is not None:
            command = [
                python, "-m", "pip", "install",
                "--disable-pip-version-check", "--no-input",
            ]
            index_url = os.environ.get("CQ_SKILL_PIP_INDEX_URL", "").strip()
            if index_url:
                command.extend(["--index-url", index_url])
            command.extend(["-r", str(requirements_path)])
            timeout = timeout_seconds or int(
                os.environ.get("CQ_SKILL_PIP_TIMEOUT", DEFAULT_TIMEOUT)
            )
            installed = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                env=_pip_env(), timeout=timeout,
            )
            log = _tail((installed.stdout or "") + (installed.stderr or ""))
            if installed.returncode != 0:
                return {
                    "status": "failed", "reused": False, "venv": "",
                    "requirements_hash": digest, "log": log,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
        (target / ".cq-skill-venv.json").write_text(
            json.dumps(
                {"requirements_hash": digest, "installed_at": installed_at},
                ensure_ascii=False, indent=2,
            ),
            encoding="utf-8",
        )
        skill_runtime.update_manifest(
            skill_dir, venv=str(target), requirements_hash=digest,
            deps_installed_at=installed_at,
        )
        return {
            "status": "installed", "reused": False, "venv": str(target),
            "requirements_hash": digest, "log": log,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    except subprocess.TimeoutExpired:
        return {
            "status": "failed", "reused": False, "venv": "",
            "requirements_hash": digest, "log": "依赖安装超时",
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as e:  # noqa: BLE001 - 安装失败转业务结果
        return {
            "status": "failed", "reused": False, "venv": "",
            "requirements_hash": digest, "log": str(e),
            "duration_ms": int((time.monotonic() - started) * 1000),
        }
