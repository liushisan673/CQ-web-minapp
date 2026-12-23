"""路径解析：定位 migrations，与运行 cwd、部署形态解耦。

W8 起运行时位于 products/cangqing/service/cangqing_product/runtime/storage/，
migration 在 products/cangqing/service/migrations/（PG）与其 sqlite/ 子目录。
"""

from __future__ import annotations

import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]  # storage → runtime → cangqing_product → service


def repo_root() -> Path:
    return Path(os.environ.get("CQ_REPO_ROOT", _ROOT))


def migrations_dir() -> Path:
    """PG migration 在 migrations/，SQLite 降级版在其下 sqlite/ 子目录。"""
    return repo_root() / "migrations"
