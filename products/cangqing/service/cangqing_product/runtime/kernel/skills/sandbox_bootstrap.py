"""Windows 受限技能执行引导脚本（由 SkillIsolation 调用，不直接面向模型）。

在子进程内安装不可移除的 Python 审计钩子，强制：
- 只写工作副本与临时目录，禁止写入技能目录/宿主其他路径；
- 只读技能目录、工作副本、临时目录、Python 运行时与系统目录；
- 禁止网络访问、子进程/执行命令、符号链接/硬链接、ctypes 动态加载。

脚本本身只使用标准库，随后以 __main__ 运行目标入口脚本。
"""

from __future__ import annotations

import json
import os
import runpy
import sys
from pathlib import Path


def _norm(path: str) -> str:
    try:
        real = os.path.realpath(os.path.abspath(str(path)))
    except (OSError, ValueError):
        real = os.path.abspath(str(path))
    return os.path.normcase(real)


def _is_under(path: str, roots: tuple[str, ...]) -> bool:
    target = _norm(path)
    for root in roots:
        try:
            if os.path.commonpath([target, root]) == root:
                return True
        except ValueError:
            continue
    return False


def main() -> None:
    if len(sys.argv) < 2:
        print("win_guard: missing config", file=sys.stderr)
        raise SystemExit(2)
    config = json.loads(sys.argv[1])
    target = str(config["target"])
    work_dir = str(config["work_dir"])
    skill_dir = str(config["skill_dir"])
    temp_dir = str(config["temp_dir"])
    target_args = [str(item) for item in config.get("args") or []]

    bootstrap_root = _norm(str(Path(__file__).resolve().parent))
    write_roots = tuple(dict.fromkeys([_norm(work_dir), _norm(temp_dir)]))
    raw_read_roots = [
        work_dir, temp_dir, skill_dir, bootstrap_root,
        sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix,
        os.environ.get("SystemRoot", ""), os.environ.get("WINDIR", ""),
    ]
    read_roots = tuple(dict.fromkeys(
        _norm(item) for item in raw_read_roots if str(item or "").strip()
    ))

    busy = [False]

    def _guard(event: str, args: tuple) -> None:
        if busy[0]:
            return
        busy[0] = True
        try:
            if event == "open":
                path = args[0] if args else None
                if isinstance(path, int):
                    return
                try:
                    text = os.fspath(path)
                except TypeError:
                    return
                mode = args[1] if len(args) > 1 else ""
                flags = args[2] if len(args) > 2 else 0
                mode_text = str(mode or "")
                flags_int = int(flags or 0)
                writing = any(ch in mode_text for ch in ("w", "a", "x", "+")) or bool(
                    flags_int & (
                        os.O_WRONLY | os.O_RDWR | os.O_CREAT
                        | os.O_TRUNC | os.O_APPEND
                    )
                )
                if writing:
                    if str(text).lower() in ("nul", "/dev/null"):
                        return
                    if not _is_under(text, write_roots):
                        raise PermissionError(f"win_guard: 禁止写入工作区之外: {text}")
                    return
                if str(text).lower() in ("nul", "/dev/null"):
                    return
                if not _is_under(text, read_roots):
                    raise PermissionError(f"win_guard: 禁止读取受限路径: {text}")
                return

            write_path_events = {
                "os.mkdir", "os.rmdir", "os.remove", "os.chmod", "os.chown",
                "os.lchmod", "os.lchown", "os.chflags", "os.lchflags",
                "os.truncate", "os.utime",
            }
            if event in write_path_events:
                if args and not isinstance(args[0], int):
                    if not _is_under(os.fspath(args[0]), write_roots):
                        raise PermissionError(
                            f"win_guard: 禁止修改工作区之外: {os.fspath(args[0])}"
                        )
                return
            if event == "os.rename":
                for raw in args[:2]:
                    if isinstance(raw, int):
                        continue
                    if not _is_under(os.fspath(raw), write_roots):
                        raise PermissionError(
                            f"win_guard: 禁止重命名工作区之外: {os.fspath(raw)}"
                        )
                return
            if event in ("os.link", "os.symlink"):
                raise PermissionError("win_guard: 禁止创建链接")
            if event == "os.chdir":
                if args and not isinstance(args[0], int):
                    if not _is_under(os.fspath(args[0]), write_roots):
                        raise PermissionError("win_guard: 禁止切换工作区之外目录")
                return
            if event in ("os.listdir", "os.scandir"):
                if args and not isinstance(args[0], int):
                    raw = os.fspath(args[0])
                    if raw not in ("", ".") and not _is_under(raw, read_roots):
                        raise PermissionError(f"win_guard: 禁止列目录: {raw}")
                return
            if event in (
                "subprocess.Popen", "os.system", "os.exec", "os.spawn",
                "os.posix_spawn", "os.fork", "pty.spawn", "os.startfile",
            ):
                raise PermissionError("win_guard: 禁止启动子进程/执行命令")
            if event in (
                "socket.connect", "socket.bind", "socket.getaddrinfo",
                "socket.gethostbyname", "socket.gethostbyaddr", "socket.getnameinfo",
                "urllib.Request",
            ):
                raise PermissionError("win_guard: 禁止网络访问")
            if event == "ctypes.dlopen":
                raise PermissionError("win_guard: 禁止动态加载本地库")
        finally:
            busy[0] = False

    sys.addaudithook(_guard)
    sys.argv = [target, *target_args]
    for extra in (skill_dir, str(Path(target).resolve().parent)):
        if extra not in sys.path:
            sys.path.insert(0, extra)
    runpy.run_path(target, run_name="__main__")


if __name__ == "__main__":
    main()
