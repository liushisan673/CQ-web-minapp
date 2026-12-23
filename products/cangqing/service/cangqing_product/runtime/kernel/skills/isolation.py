"""SkillIsolation：技能安全隔离、staging 工作副本与差异扫描登记（P0-D）。"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.projects import config
from cangqing_product.runtime.kernel.sandbox.runner import (
    SKILL_IMAGE,
    SandboxResult,
    DockerSandbox,
)

#: 与 LocalSkillExecutor 一致的环境变量白名单
_SAFE_ENV_KEYS = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
    "TEMP", "TMP", "HOME", "USERPROFILE", "LANG", "LC_ALL", "LC_CTYPE",
    "PYTHONIOENCODING", "PYTHONUTF8", "NUMBER_OF_PROCESSORS",
})

_SAFE_BWRAP_ENV = {
    "PATH": "/usr/bin:/bin",
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "HOME": "/tmp",
    "TMPDIR": "/tmp",
    "MPLBACKEND": "Agg",
}


class IsolationError(Exception):
    """技能隔离/工作副本/产物扫描错误（fail-closed）。"""


# ------------------------------------------------------------------ 后端探测
def skill_exec_tool_enabled() -> bool:
    """技能执行工具是否装配（P0-D 按配置开放；无隔离环境时执行仍 fail-closed）。"""
    return config.skill_exec_enabled()


def _docker_image() -> str:
    return os.environ.get("CQ_SKILL_IMAGE", "").strip() or SKILL_IMAGE


def docker_available() -> bool:
    try:
        return DockerSandbox(image=_docker_image()).available(_docker_image())
    except Exception:  # noqa: BLE001
        return False


def bwrap_available() -> bool:
    return os.name == "posix" and bool(shutil.which("bwrap"))


def select_backend() -> str:
    mode = config.skill_executor_mode()
    if mode in ("off", "none", "disabled"):
        return ""
    if mode == "docker":
        return "docker" if docker_available() else ""
    if mode == "local":
        return "bwrap" if bwrap_available() else ""
    if docker_available():
        return "docker"
    if bwrap_available():
        return "bwrap"
    return ""


def isolation_available() -> bool:
    return bool(select_backend())


def isolation_unavailable_message(writes_files: bool) -> str:
    if writes_files:
        return "当前环境不支持安全技能隔离，已拒绝写入型技能"
    return "当前环境不支持安全技能隔离，只读技能同样需要沙箱，已拒绝执行"


# -------------------------------------------------------- 工作副本与差异扫描
def _work_target(work_dir: Path, rel: str) -> Path:
    clean = str(rel or "").replace("\\", "/").strip("/")
    if not clean or ".." in Path(clean).parts:
        raise IsolationError(f"非法工作副本路径: {rel!r}")
    target = (Path(work_dir).resolve() / clean).resolve()
    if Path(work_dir).resolve() != target and Path(work_dir).resolve() not in target.parents:
        raise IsolationError(f"工作副本路径越界: {rel!r}")
    return target


def materialize_workcopy(
    store: Any, blobs: Any, project_id: str, change_set_id: str,
    items: list[dict[str, Any]],
) -> Path:
    """从正式文件 + DB 有效变更版本物化 staging 工作副本（拒绝符号链接）。"""
    work_dir = blobs.staging_files_dir(change_set_id)
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    base = (store.root / project_id).resolve()
    if base.is_dir():
        for root, dirs, files in os.walk(base, followlinks=False):
            root_path = Path(root)
            dirs[:] = [
                d for d in dirs
                if not (root_path / d).is_symlink()
            ]
            for name in files:
                src = root_path / name
                try:
                    st = os.lstat(src)
                except OSError:
                    continue
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    continue
                rel = src.relative_to(base).as_posix()
                try:
                    target = _work_target(work_dir, rel)
                except IsolationError:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(src.read_bytes())
    pending_items = [
        item for item in items
        if item.get("status") in ("pending", "conflict")
    ]
    pending_items.sort(key=lambda x: (x.get("updated_at") or "", x.get("id") or ""))
    for item in pending_items:
        ct = item.get("change_type")
        old_path = item.get("old_path")
        new_path = item.get("new_path")
        if ct == "deleted":
            if old_path:
                try:
                    _work_target(work_dir, str(old_path)).unlink(missing_ok=True)
                except (OSError, IsolationError):
                    pass
            continue
        if ct in ("modified", "deleted", "renamed") and old_path and old_path != new_path:
            try:
                _work_target(work_dir, str(old_path)).unlink(missing_ok=True)
            except (OSError, IsolationError):
                pass
        if not new_path:
            continue
        storage_rel = item.get("storage_rel") or (
            f".blobs/{str(item.get('new_sha'))[:2]}/{item.get('new_sha')}"
            if item.get("new_sha") else ""
        )
        if not storage_rel:
            continue
        try:
            payload = blobs.read(str(storage_rel))
        except Exception:  # noqa: BLE001
            continue
        target = _work_target(work_dir, str(new_path))
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f".tmp-{os.getpid()}-{time.time_ns()}"
        try:
            tmp.write_bytes(payload)
            os.replace(tmp, target)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    return work_dir


def scan_workcopy(work_dir: Path) -> dict[str, dict[str, Any]]:
    """扫描工作副本：拒绝符号链接/特殊文件/硬链接/越界/超大文件，返回快照。"""
    work = Path(work_dir).resolve()
    snapshot: dict[str, dict[str, Any]] = {}
    if not work.is_dir():
        return snapshot
    for root, dirs, files in os.walk(work, followlinks=False):
        root_path = Path(root)
        for name in list(dirs):
            path = root_path / name
            st = os.lstat(path)
            rel = path.relative_to(work).as_posix()
            if stat.S_ISLNK(st.st_mode):
                raise IsolationError(f"检测到符号链接，已拒绝登记: {rel}")
        for name in files:
            path = root_path / name
            st = os.lstat(path)
            rel = path.relative_to(work).as_posix()
            if stat.S_ISLNK(st.st_mode):
                raise IsolationError(f"检测到符号链接，已拒绝登记: {rel}")
            if not stat.S_ISREG(st.st_mode):
                raise IsolationError(f"检测到特殊文件，已拒绝登记: {rel}")
            if getattr(st, "st_nlink", 1) > 1:
                raise IsolationError(f"检测到硬链接文件，已拒绝登记: {rel}")
            resolved = path.resolve()
            if work not in resolved.parents and resolved != work:
                raise IsolationError(f"产出路径越界: {rel}")
            if st.st_size > 20 * 1024 * 1024:
                raise IsolationError(f"产出文件超过 20MB: {rel}")
            payload = path.read_bytes()
            snapshot[rel] = {
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size": len(payload),
            }
    return snapshot


def diff_snapshots(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    removed = sorted(p for p in before if p not in after)
    added_paths = sorted(p for p in after if p not in before)
    modified = sorted(
        p for p in after
        if p in before and after[p].get("sha256") != before[p].get("sha256")
    )
    removed_by_sha: dict[str, list[str]] = {}
    added_by_sha: dict[str, list[str]] = {}
    for path in removed:
        removed_by_sha.setdefault(str(before[path].get("sha256")), []).append(path)
    for path in added_paths:
        added_by_sha.setdefault(str(after[path].get("sha256")), []).append(path)
    renamed: list[tuple[str, str]] = []
    paired_removed: set[str] = set()
    paired_added: set[str] = set()
    for sha in sorted(set(removed_by_sha) & set(added_by_sha)):
        olds = removed_by_sha[sha]
        news = added_by_sha[sha]
        for old, new in zip(olds, news):
            renamed.append((old, new))
            paired_removed.add(old)
            paired_added.add(new)
    return {
        "renamed": renamed,
        "added": [p for p in added_paths if p not in paired_added],
        "modified": modified,
        "deleted": [p for p in removed if p not in paired_removed],
    }


def register_workcopy_diff(
    service: Any, project_id: str, work_dir: Path, ctx: Any,
    diff: dict[str, Any],
) -> dict[str, Any]:
    """把工作副本差异经 ChangeService 候选→Blob→CAS 登记为待审查提案。"""
    files: list[dict[str, Any]] = []
    counts = {"added": 0, "modified": 0, "deleted": 0, "renamed": 0}
    for old, new in diff.get("renamed") or []:
        service.stage_rename(project_id, old, new, ctx=ctx)
        target = _work_target(work_dir, new)
        size = target.stat().st_size if target.is_file() else 0
        files.append({"path": new, "old_path": old, "size": size, "change_type": "renamed"})
        counts["renamed"] += 1
    for path in diff.get("modified") or []:
        target = _work_target(work_dir, path)
        data = target.read_bytes()
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        service.stage_write(project_id, path, data, ctype, ctx)
        files.append({"path": path, "size": len(data), "change_type": "modified"})
        counts["modified"] += 1
    for path in diff.get("added") or []:
        target = _work_target(work_dir, path)
        data = target.read_bytes()
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        service.stage_write(project_id, path, data, ctype, ctx)
        files.append({"path": path, "size": len(data), "change_type": "added"})
        counts["added"] += 1
    for path in diff.get("deleted") or []:
        service.stage_delete(project_id, path, ctx=ctx)
        files.append({"path": path, "size": 0, "change_type": "deleted"})
        counts["deleted"] += 1
    return {"files": files, "counts": counts}


# ------------------------------------------------------------------- 沙箱执行
def _run_bwrap(
    *, skill_dir: Path, entrypoint: str, args: list[str], work_dir: Path,
    timeout_seconds: int, input_text: str, session_id: str,
) -> SandboxResult:
    from cangqing_product.runtime.kernel.skills.executor import interpreter_for

    root = Path(skill_dir).resolve()
    target = (root / str(entrypoint or "")).resolve()
    if target != root and root not in target.parents:
        return SandboxResult(ok=False, error=f"入口脚本越界: {entrypoint}", executor="bwrap")
    if not target.is_file():
        return SandboxResult(ok=False, error=f"入口脚本不存在: {entrypoint}", executor="bwrap")
    python = interpreter_for(root)
    py_prefix = Path(sys.prefix).resolve()
    work = Path(work_dir).resolve()
    cmd: list[str] = [
        "bwrap", "--die-with-parent", "--unshare-all", "--new-session", "--clearenv",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--ro-bind", str(root), "/skill",
        "--bind", str(work), "/work",
        "--chdir", "/work",
    ]
    for path in (
        "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64",
        "/etc/alternatives", "/etc/ld.so.cache", "/etc/localtime",
        "/etc/fonts", "/etc/mime.types", "/etc/ssl/certs",
    ):
        if os.path.exists(path):
            cmd.extend(["--ro-bind", path, path])
    if not str(py_prefix).startswith("/usr") and py_prefix.exists():
        cmd.extend(["--ro-bind", str(py_prefix), str(py_prefix)])
    for key, value in _SAFE_BWRAP_ENV.items():
        cmd.extend(["--setenv", key, value])
    cmd.append("--setenv")
    cmd.extend(["CQ_SESSION_ID", str(session_id or "")])
    cmd.extend([
        python, f"/skill/{target.relative_to(root).as_posix()}", *args,
    ])
    started = time.monotonic()
    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            cmd, cwd="/", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(input=input_text, timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.kill()
            except OSError:
                pass
            return SandboxResult(
                ok=False, error=f"执行超时（>{timeout_seconds}s）",
                duration_ms=int((time.monotonic() - started) * 1000),
                executor="bwrap", limit_reason="timeout",
            )
        return SandboxResult(
            ok=proc.returncode == 0,
            stdout=(stdout or "")[-50000:], stderr=(stderr or "")[-50000:],
            exit_code=proc.returncode,
            duration_ms=int((time.monotonic() - started) * 1000),
            executor="bwrap",
        )
    except Exception as exc:  # noqa: BLE001
        return SandboxResult(
            ok=False, error=f"本地受限沙箱执行失败: {exc}", executor="bwrap",
            duration_ms=int((time.monotonic() - started) * 1000),
        )
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass


def run_skill_isolated(
    *, skill_dir: Path, entrypoint: str, args: list[str], work_dir: Path,
    timeout_seconds: int, input_text: str, session_id: str,
    writes_files: bool = True,
) -> SandboxResult:
    backend = select_backend()
    if not backend:
        return SandboxResult(
            ok=False, error=isolation_unavailable_message(writes_files),
            executor="none", limit_reason="isolation_unavailable",
        )
    if backend == "docker":
        return DockerSandbox(image=_docker_image()).run_skill(
            skill_dir=Path(skill_dir), entrypoint=entrypoint, args=args,
            project_dir=Path(work_dir), timeout_seconds=timeout_seconds,
            input_text=input_text, session_id=session_id,
        )
    return _run_bwrap(
        skill_dir=Path(skill_dir), entrypoint=entrypoint, args=args,
        work_dir=Path(work_dir), timeout_seconds=timeout_seconds,
        input_text=input_text, session_id=session_id,
    )
