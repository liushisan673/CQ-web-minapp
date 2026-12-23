"""容器内健康探针：``python -m cangqing_product.runtime.services.probe <component>``。

compose healthcheck 调用（无 HTTP 端口依赖，自检即退出）：
    status == down → exit 1；ok / degraded → exit 0（降级不停摆，§2.5 客户信任优先）
"""

from __future__ import annotations

import json
import os
import sys

from cangqing_product.runtime.services.app import component_checks
from cangqing_product.runtime.services.health import run_checks


def main(argv: list[str] | None = None) -> int:
    # 本云端沙箱的 sys 模块被裁剪（无 sys.environ），统一走 os.environ
    component = (argv or [None])[0] or os.environ.get("CQ_COMPONENT")
    if not component:
        print("用法: python -m cangqing_product.runtime.services.probe <component>", file=sys.stderr)
        return 2
    body = run_checks(component, component_checks(component))
    print(json.dumps(body, ensure_ascii=False))
    return 1 if body["status"] == "down" else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
