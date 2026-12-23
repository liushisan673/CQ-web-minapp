"""组件健康服务：FastAPI app 工厂 + 聚合逻辑（容器内探针复用同一聚合）。

/healthz 返回结构（全组件统一）：
    {"status": "ok"|"degraded"|"down", "component": ..., "checks": {...}, "ts": ...}

status 语义：
    ok       —— 全部检查通过
    degraded —— 存活但有依赖降级（SQLite 代替 PG、内存向量代替 Qdrant 等），
                服务照常运行（客户信任优先原则，同 §2.5 license 过期不停摆）
    down     —— 核心依赖失败（仅 kernel 的 database/schema 检查；其余组件不判 down）
"""

from __future__ import annotations

import datetime as _dt
from typing import Callable

from fastapi import FastAPI
from fastapi.responses import JSONResponse

CheckFn = Callable[[], tuple[bool, str]]  # (ok, detail)


def run_checks(component: str, checks: dict[str, CheckFn]) -> dict:
    """执行检查并聚合出统一 body（HTTP 层与容器探针共用）。"""
    results: dict[str, dict] = {}
    for name, fn in checks.items():
        try:
            ok, detail = fn()
        except Exception as exc:  # noqa: BLE001 — 健康检查必须吞异常
            ok, detail = False, f"check raised: {exc!r}"
        results[name] = {"ok": bool(ok), "detail": detail}
    if not results or all(r["ok"] for r in results.values()):
        status = "ok"
    elif component == "kernel" and (
        not results.get("database", {"ok": True})["ok"]
        or not results.get("schema", {"ok": True})["ok"]
    ):
        # kernel 的 DB/schema 是核心依赖（checkpointer/记忆/留痕全在其上）：失败即 down
        status = "down"
    else:
        status = "degraded"
    return {
        "status": status,
        "component": component,
        "checks": results,
        "ts": _dt.datetime.now(_dt.timezone.utc).isoformat(),
    }


def build_health_app(component: str, checks: dict[str, CheckFn], *, include_root: bool = True) -> FastAPI:
    app = FastAPI(title=f"cangqing-{component}", docs_url=None, redoc_url=None)

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        body = run_checks(component, checks)
        return JSONResponse(body, status_code=200 if body["status"] != "down" else 503)

    if include_root:
        @app.get("/")
        def root() -> dict:
            return {
                "service": f"cangqing-{component}",
                "docs": "M1 底座：业务路由由后续任务（内核贯通/渠道/控制台）挂载",
            }

    return app
