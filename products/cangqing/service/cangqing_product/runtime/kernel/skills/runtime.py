"""本地技能运行时：技能目录、manifest 与场景包安装。

技能目录默认落在 ``runtime/skills/<employee_id>/<skill_name>/``，
每个目录包含原始技能文件（SKILL.md、scripts、assets）和生成的 ``skill.json``。
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path, PurePosixPath
from typing import Any

from cangqing_product.runtime.storage.paths import repo_root

MAX_SKILL_FILES = 500
MAX_SKILL_BYTES = 50 * 1024 * 1024

#: 常见场景包的推荐入口（按文件存在性自动匹配）。
_PREFERRED_ENTRYPOINTS = (
    "scripts/build_exam_docx.py",
    "scripts/render_circuit.py",
    "scripts/main.py",
)

#: 给模型的使用提示（容器内路径固定为 /skill 与 /work）。
_USAGE_HINTS = {
    "exam-word": (
        "先用 project.write_file 把组稿 JSON 写到 交付/exam-content.json，再调用："
        'name="exam-word", args=["--input","/work/交付/exam-content.json",'
        '"--output","/work/交付/初中物理_组稿.docx",'
        '"--template","/skill/assets/templates/初中物理试题标准格式.docx"]。'
        "不要用 office.write_docx 代替，否则公式不是 OMML。"
    ),
    "rlc-circuit-drawing-generator": (
        "先用 project.write_file 把 Schemdraw 代码写到 交付/circuit.py，再调用："
        'name="rlc-circuit-drawing-generator", entrypoint="scripts/render_circuit.py", '
        'args=["/work/交付/circuit.py","/work/交付/circuit.png"]。'
        "输出 PNG 可直接用于 Word 配图。"
    ),
}


def skills_root() -> Path:
    raw = os.environ.get("CQ_SKILLS_DIR", "").strip()
    return Path(raw) if raw else repo_root() / "runtime" / "skills"


def employee_skills_root(employee_id: str, tenant_id: str | None = None) -> Path:
    from cangqing_product.runtime.storage.tenant import DEFAULT_TENANT_ID, normalize_tenant_id

    tenant = normalize_tenant_id(tenant_id)
    safe_employee = _safe_name(employee_id)
    if tenant == DEFAULT_TENANT_ID:
        return skills_root() / safe_employee
    return skills_root() / "tenants" / tenant / "skills" / safe_employee


def skill_dir(
    employee_id: str, name: str, tenant_id: str | None = None
) -> Path:
    return employee_skills_root(employee_id, tenant_id) / _safe_name(name)


def _safe_name(value: str) -> str:
    name = str(value or "").strip().replace("\\", "/").strip("/")
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "/" in name:
        raise ValueError(f"非法技能名: {value!r}")
    return name


def _pick_entrypoint(root: Path) -> str:
    for rel in _PREFERRED_ENTRYPOINTS:
        if (root / rel).is_file():
            return rel
    scripts = root / "scripts"
    if scripts.is_dir():
        candidates = sorted(p for p in scripts.glob("*.py") if p.is_file())
        if candidates:
            return candidates[0].relative_to(root).as_posix()
    return ""


def _entrypoints(root: Path) -> list[str]:
    items: list[str] = []
    for rel in _PREFERRED_ENTRYPOINTS:
        if (root / rel).is_file():
            items.append(rel)
    scripts = root / "scripts"
    if scripts.is_dir():
        for path in sorted(scripts.glob("*.py")):
            rel = path.relative_to(root).as_posix()
            if rel not in items:
                items.append(rel)
    return items


def file_hashes(root: Path) -> dict[str, str]:
    """技能目录内每个源文件的 sha256（相对路径 → 摘要），用于导入留痕。"""
    import hashlib

    result: dict[str, str] = {}
    for path in sorted(Path(root).rglob("*")):
        if not path.is_file() or path.name == "skill.json":
            continue
        rel = path.relative_to(root).as_posix()
        result[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _manifest(root: Path, *, name: str, source: str) -> dict[str, Any]:
    entrypoints = _entrypoints(root)
    requirements = "requirements.txt" if (root / "requirements.txt").is_file() else ""
    return {
        "name": name,
        "entrypoint": _pick_entrypoint(root),
        "entrypoints": entrypoints,
        "requirements": requirements,
        "trust_level": "local-trusted",
        "writes_files": True,
        "source": source,
        "usage": _USAGE_HINTS.get(name, ""),
        "files": file_hashes(root),
        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def install_skill(
    employee_id: str, name: str, source_dir: Path, *,
    extra_assets: Path | None = None, source: str = "",
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """把技能目录完整复制到运行时目录，并写入 manifest。"""
    source_dir = Path(source_dir)
    if not source_dir.is_dir():
        raise FileNotFoundError(f"技能目录不存在: {source_dir}")
    dest = skill_dir(employee_id, name, tenant_id)
    files = [p for p in source_dir.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    if len(files) > MAX_SKILL_FILES:
        raise ValueError(f"技能文件数超过 {MAX_SKILL_FILES}")
    if total > MAX_SKILL_BYTES:
        raise ValueError("技能目录超过 50MB")

    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source_dir, dest)

    if extra_assets is not None and Path(extra_assets).is_dir():
        target = dest / "assets"
        shutil.copytree(extra_assets, target, dirs_exist_ok=True)

    manifest = _manifest(dest, name=name, source=source or str(source_dir))
    (dest / "skill.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"name": name, "dir": str(dest), **manifest}


def install_pack_skills(
    pack_dir: Path, employee_id: str, tenant_id: str | None = None
) -> list[dict[str, Any]]:
    """安装场景包内所有含 SKILL.md 的技能目录。"""
    pack_dir = Path(pack_dir)
    root = pack_dir / "skills"
    if not root.is_dir():
        return []
    assets = pack_dir / "assets"
    installed: list[dict[str, Any]] = []
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / "SKILL.md").is_file():
            installed.append(
                install_skill(
                    employee_id, child.name, child,
                    extra_assets=assets if assets.is_dir() else None,
                    source=f"pack:{pack_dir.name}", tenant_id=tenant_id,
                )
            )
    return installed


def read_manifest(root: Path) -> dict[str, Any]:
    """读取技能目录的 ``skill.json``；缺失/损坏返回空字典。"""
    manifest = Path(root) / "skill.json"
    if not manifest.is_file():
        return {}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def update_manifest(root: Path, **fields: Any) -> dict[str, Any]:
    """合并更新 ``skill.json``（依赖安装状态、venv 路径等），返回新内容。"""
    data = read_manifest(root)
    data.update(fields)
    (Path(root) / "skill.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return data


def _read_manifest(path: Path) -> dict[str, Any] | None:
    data = read_manifest(path)
    if not data.get("entrypoint"):
        return None
    # 兼容本地可信模式上线前安装的技能目录（skill.json 无 requirements 字段）。
    if not data.get("requirements") and (path / "requirements.txt").is_file():
        data["requirements"] = "requirements.txt"
    if not data.get("trust_level"):
        data["trust_level"] = "local-trusted"
    # 未声明写能力按写能力处理（fail-closed）
    data.setdefault("writes_files", True)
    return data



def list_runnable(
    employee_id: str, tenant_id: str | None = None
) -> list[dict[str, Any]]:
    base = employee_skills_root(employee_id, tenant_id)
    if not base.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        data = _read_manifest(child)
        if data is None:
            continue
        entrypoint = str(data.get("entrypoint") or "")
        if not (child / entrypoint).is_file():
            continue
        items.append({**data, "dir": str(child)})
    return items


def get_runnable(
    employee_id: str, name: str, tenant_id: str | None = None
) -> dict[str, Any] | None:
    return next(
        (s for s in list_runnable(employee_id, tenant_id) if s["name"] == name), None
    )
