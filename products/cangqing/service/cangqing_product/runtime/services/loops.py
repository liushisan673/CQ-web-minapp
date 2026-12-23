"""Uvicorn 自定义事件循环工厂。

Windows 上 psycopg asynchronous connection 不支持 ProactorEventLoop；
PostgreSQL 部署使用 SelectorEventLoop。Linux/macOS 默认 asyncio 工厂即可。
"""

from __future__ import annotations

import asyncio
def selector_loop_factory() -> asyncio.AbstractEventLoop:
    """自定义 loop 字符串由 Uvicorn 直接交给 asyncio.Runner，必须返回实例。"""
    return asyncio.SelectorEventLoop()
