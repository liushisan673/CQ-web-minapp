"""storage CLI：``python -m cangqing_product.runtime.storage.cli init|status``。

init   —— 建库 + 执行全部未应用 migration（幂等）。
status —— 输出后端/健康/schema 版本（运维巡检用）。
"""

from __future__ import annotations

import argparse
import json

from cangqing_product.runtime.storage.db import Database, TABLES
from cangqing_product.runtime.storage.vector import get_vector_store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cangqing_product.runtime.storage", description="存储层初始化/巡检")
    parser.add_argument("command", choices=["init", "status"])
    args = parser.parse_args(argv)

    db = Database()
    if args.command == "init":
        applied = db.init()
        ok = db.schema_current()
        print(
            json.dumps(
                {
                    "backend": db.backend,
                    "url": db.url,
                    "applied_now": applied,
                    "schema_current": ok,
                    "tables_expected": len(TABLES),
                },
                ensure_ascii=False,
            )
        )
        return 0 if ok else 1

    vector = get_vector_store()
    print(
        json.dumps(
            {
                "backend": db.backend,
                "healthy": db.healthy(),
                "schema_current": db.schema_current(),
                "vector_backend": vector.backend,
                "vector_healthy": vector.healthy(),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
