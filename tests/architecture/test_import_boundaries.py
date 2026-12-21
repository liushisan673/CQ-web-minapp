"""架构边界测试：苍擎智能体平台的 Python import 与前端 import 规则。"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_STDLIB_MODULES = set(sys.stdlib_module_names)

# 目录 -> 禁止 import 的顶层前缀
RULES: dict[str, tuple[str, ...]] = {
    # AI Core 只提供契约运行时，不依赖任何产品层
    "packages/core": ("cangqing", "cangqing_product", "products"),
    # 产品层不得重新引入旧 legacy `cangqing` 包（`cangqing_product`/`cangqing_core` 合法）
    "products": ("cangqing",),
    "products/cangqing": ("cangqing",),
}


def _imported_modules(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module


# 第三方源码副本、依赖环境与运行期生成目录不参与边界检查
_SKIP_PARTS = {"__pycache__", ".venv", "venv", "node_modules", "site-packages", "vendor", "dist"}
_SKIP_SUBPATHS = {
    # 技能本地可信执行生成的子环境/运行数据（.gitignore 已忽略）
    ("products", "cangqing", "service", "runtime"),
}


def _should_skip(path: Path) -> bool:
    parts = path.relative_to(ROOT).parts
    if any(part in _SKIP_PARTS for part in parts):
        return True
    return any(parts[: len(prefix)] == prefix for prefix in _SKIP_SUBPATHS)


def _violations(rel_dir: str, forbidden: tuple[str, ...]) -> list[str]:
    base = ROOT / rel_dir
    if not base.exists():
        return []
    out: list[str] = []
    for path in base.rglob("*.py"):
        if _should_skip(path):
            continue
        for lineno, module in _imported_modules(path):
            if module.split(".", 1)[0] in _STDLIB_MODULES:
                continue
            if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden):
                out.append(f"{path.relative_to(ROOT)}:{lineno}: imports {module}")
    return out


@pytest.mark.parametrize("rel_dir,forbidden", list(RULES.items()))
def test_import_boundaries(rel_dir: str, forbidden: tuple[str, ...]) -> None:
    violations = _violations(rel_dir, forbidden)
    assert not violations, "跨边界 import：\n" + "\n".join(violations)


# 前端工程（消费端 Web / 小程序 / 平台运营后台）：只允许引用自身源码与 packages/ui-core，
# 不跨入管理控制台或其他前端工程
_CLIENT_PROJECTS = (
    "products/cangqing-web",
    "products/cangqing-miniapp",
    "products/cangqing-ops",
)
_JS_IMPORT_RE = re.compile(r"""(?:from\s+|import\s*\(\s*|import\s+)['"]([^'"]+)['"]""")
_JS_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs"}


def _relative_js_target(path: Path, spec: str) -> Path | None:
    if spec.startswith("."):
        return (path.parent / spec).resolve()
    return None


@pytest.mark.parametrize("rel_dir", _CLIENT_PROJECTS)
def test_client_import_boundaries(rel_dir: str) -> None:
    base = ROOT / rel_dir
    if not base.exists():
        return
    allowed_roots = (base.resolve(), (ROOT / "packages" / "ui-core").resolve())
    violations: list[str] = []
    for path in base.rglob("*"):
        if not path.is_file() or path.suffix not in _JS_SUFFIXES or _should_skip(path):
            continue
        text = path.read_text(encoding="utf-8")
        for spec in _JS_IMPORT_RE.findall(text):
            target = _relative_js_target(path, spec)
            if target is None:
                continue
            if not any(target == root or target.is_relative_to(root) for root in allowed_roots):
                violations.append(f"{path.relative_to(ROOT)}: imports {spec}")
    assert not violations, "前端跨边界 import：\n" + "\n".join(violations)
