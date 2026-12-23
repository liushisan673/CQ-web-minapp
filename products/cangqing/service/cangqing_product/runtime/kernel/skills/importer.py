"""技能导入：单个 Markdown，或 zip（含完整技能目录）。

zip 导入按 ``docs/43`` 保留完整目录：SKILL.md、脚本、模板、资源与
``requirements.txt`` 全部落盘到运行时技能目录，并在 ``skill.json`` 里记录
每个源文件的 sha256；单文件 ``.md`` 仍按说明型技能导入。
"""

from __future__ import annotations

import io
import re
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from cangqing_product.runtime.kernel.skills import runtime
from cangqing_product.runtime.kernel.skills.store import SkillError, SkillStore

MAX_ZIP_BYTES = 10 * 1024 * 1024
MAX_FILES = runtime.MAX_SKILL_FILES
MAX_TEXT = 2 * 1024 * 1024
MAX_SINGLE_FILE = 20 * 1024 * 1024
MAX_TOTAL = runtime.MAX_SKILL_BYTES
_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.S)


def parse_markdown(name: str, text: str) -> dict[str, str]:
    title = PurePosixPath(name).stem
    description = ""
    body = text
    match = _FRONTMATTER.match(text.lstrip("\ufeff"))
    if match:
        front, body = match.group(1), match.group(2)
        for line in front.splitlines():
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            value = value.strip().strip("\"'")
            if key.strip().lower() == "name" and value:
                title = value
            elif key.strip().lower() == "description" and value:
                description = value
    body = body.strip()
    if not title or not body:
        raise SkillError(f"技能文件为空或缺少正文: {name}")
    return {"name": title[:80], "description": description[:500], "instruction": body[:MAX_TEXT]}


def _safe_zip_name(raw: str) -> str:
    name = raw.replace("\\", "/").lstrip("/")
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts:
        raise SkillError(f"压缩包包含非法路径: {raw}")
    return path.as_posix()


def _extract_zip(raw: bytes, dest: Path) -> None:
    """校验路径/数量/大小后完整解压；符号链接条目按普通文件落盘。"""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_FILES:
                raise SkillError(f"zip 文件数超过 {MAX_FILES}")
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                safe = _safe_zip_name(info.filename)
                if info.file_size > MAX_SINGLE_FILE:
                    raise SkillError(f"单个文件超过 20MB: {safe}")
                data = archive.read(info)
                total += len(data)
                if total > MAX_TOTAL:
                    raise SkillError("技能目录超过 50MB")
                target = dest / safe
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
    except zipfile.BadZipFile as e:
        raise SkillError("zip 文件损坏") from e


def _skill_dirs(root: Path) -> list[Path]:
    """含 SKILL.md 的技能目录；嵌套在其它技能目录内的子目录不重复计。"""
    found = [
        path.parent
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name.lower() == "skill.md"
    ]
    return [
        item for item in found
        if not any(item != parent and parent in item.parents for parent in found)
    ]


def _skill_markdown(directory: Path) -> Path | None:
    for name in ("SKILL.md", "skill.md"):
        path = directory / name
        if path.is_file():
            return path
    return None


def _import_skill_dir(
    store: SkillStore, employee_id: str, directory: Path, *,
    archive_name: str, display: str, actor: str,
) -> dict[str, Any]:
    markdown = _skill_markdown(directory)
    assert markdown is not None
    text = markdown.read_text(encoding="utf-8-sig", errors="replace")[:MAX_TEXT]
    name = display
    description = ""
    instruction = ""
    try:
        parsed = parse_markdown(f"{display}/SKILL.md", text)
        name, description, instruction = parsed["name"], parsed["description"], parsed["instruction"]
    except SkillError:
        # 代码技能允许 SKILL.md 只有说明/标题；入口脚本才是执行主体。
        pass

    if any(item["name"] == name for item in store.list(employee_id)):
        raise SkillError(f"技能已存在: {name}")

    installed = runtime.install_skill(
        employee_id, name, directory, source=f"import:{archive_name}",
        tenant_id=store.tenant_id,
    )
    relative_dir = Path(installed["dir"]).relative_to(runtime.skills_root()).as_posix()
    return store.create(
        employee_id, name=name, description=description,
        instruction=instruction or description or f"技能 {name}",
        scope="custom", source=f"import:{archive_name}", actor=actor,
        execution_type="code" if installed.get("entrypoint") else "instruction",
        skill_dir=relative_dir,
        entrypoint=installed.get("entrypoint") or "",
        requirements=installed.get("requirements") or "",
    )


def import_skills(
    store: SkillStore, employee_id: str, filename: str, raw: bytes, actor: str = "admin"
) -> dict[str, Any]:
    lower = filename.lower()
    created: list[dict[str, Any]] = []
    skipped: list[str] = []
    errors: list[str] = []

    if lower.endswith(".md"):
        try:
            parsed = parse_markdown(filename, raw.decode("utf-8-sig", errors="replace"))
            skill = store.create(
                employee_id, name=parsed["name"], description=parsed["description"],
                instruction=parsed["instruction"], scope="custom",
                source=f"import:{filename}", actor=actor,
            )
            created.append(skill)
        except SkillError as e:
            (skipped if "已存在" in str(e) else errors).append(filename)
        return {"created": created, "skipped": skipped, "errors": errors}

    if not lower.endswith(".zip"):
        raise SkillError("只支持 .md 或 .zip")
    if len(raw) > MAX_ZIP_BYTES:
        raise SkillError("zip 超过 10MB")

    with tempfile.TemporaryDirectory(prefix="cq-skill-import-") as tmp:
        root = Path(tmp)
        _extract_zip(raw, root)
        directories = _skill_dirs(root)
        handled = set(directories)
        for directory in directories:
            display = (
                PurePosixPath(filename).stem if directory == root else directory.name
            )
            try:
                created.append(
                    _import_skill_dir(
                        store, employee_id, directory,
                        archive_name=filename, display=display, actor=actor,
                    )
                )
            except SkillError as e:
                if "已存在" in str(e):
                    skipped.append(display)
                else:
                    errors.append(f"{display}: {e}")
            except Exception as e:  # noqa: BLE001 - 单个技能失败不阻断其余技能
                errors.append(f"{display}: {e}")

        # 技能目录之外的顶层 Markdown 仍按说明型技能导入。
        for markdown in sorted(root.glob("*.md")):
            if markdown.parent in handled or markdown.name.lower() == "skill.md":
                continue
            try:
                parsed = parse_markdown(markdown.name, markdown.read_text(
                    encoding="utf-8-sig", errors="replace")[:MAX_TEXT])
                created.append(store.create(
                    employee_id, name=parsed["name"], description=parsed["description"],
                    instruction=parsed["instruction"], scope="custom",
                    source=f"import:{filename}", actor=actor,
                ))
            except SkillError as e:
                (skipped if "已存在" in str(e) else errors).append(markdown.name)

    if not created and not skipped and not errors:
        raise SkillError("没有找到可导入的 Markdown 技能")
    return {"created": created, "skipped": skipped, "errors": errors}
