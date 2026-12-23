"""组件进程入口：``python -m cangqing_product.runtime.services <component>``。

四组件（§1.1 容器拓扑，docker 与直连进程共用入口）：
    gateway    8000  控制台 Web 入口 + 渠道回调路由（企微等，M2 启用转发）
    kernel     8001  LangGraph 内核（本任务底座：DB + 向量检索健康；图编译后续任务挂载）
    channel    8002  渠道适配层（M1 Web 渠道后续任务挂载）
    connector  8003  连接器运行时（M2 挂载 MCP 客户端池）

环境变量：
    CQ_DB_URL        postgresql://... | sqlite:///...（缺省 SQLite 降级）
    CQ_QDRANT_URL    设置且客户端可用 → Qdrant；否则内存向量降级
    CQ_BIND_HOST     默认 0.0.0.0（容器）/ 127.0.0.1 本地可用 CQ_LOCAL=1
"""

from __future__ import annotations

import asyncio
import os
import sys

import uvicorn

from cangqing_product.runtime.services.app import build_component_app

# Windows 默认 ProactorEventLoop 与 psycopg async（PG checkpointer）不兼容；
# 生产 Linux 默认 Selector。这里在 Windows 显式切到 Selector 以便本地连 PG。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

#: 组件 → 默认端口（compose 内外部映射见 deploy/docker-compose.yml）
COMPONENT_PORTS = {
    "gateway": 8000,
    "kernel": 8001,
    "channel": 8002,
    "connector": 8003,
    "scheduler": 8004,
}


def main(argv: list[str] | None = None) -> int:
    component = (argv or [None])[0] or os.environ.get("CQ_COMPONENT")
    if component not in COMPONENT_PORTS:
        print(f"用法: python -m cangqing_product.runtime.services [{'|'.join(COMPONENT_PORTS)}]", file=sys.stderr)
        return 2

    app = build_component_app(component)
    port = int(os.environ.get("CQ_PORT", COMPONENT_PORTS[component]))
    host = "127.0.0.1" if os.environ.get("CQ_LOCAL") else "0.0.0.0"
    # Uvicorn >=0.36 的 loop_factory 会在 Windows 强制返回 ProactorEventLoop，
    # 仅 set_event_loop_policy 无法覆盖；PG 异步检查点需要 Selector。
    loop = "asyncio"
    if sys.platform == "win32" and os.environ.get("CQ_DB_URL", "").startswith("postgresql"):
        loop = "cangqing_product.runtime.services.loops:selector_loop_factory"
    uvicorn.run(app, host=host, port=port, log_level="info", loop=loop)
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
