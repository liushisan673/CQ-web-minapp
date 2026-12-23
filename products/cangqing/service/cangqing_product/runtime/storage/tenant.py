"""租户上下文与跨存储键规范（docs/50、docs/57）。

默认租户固定为 ``default``，用于兼容迁移前的单租户数据：
- 会话 checkpoint thread_id 不变；
- 项目/版本目录不变；
- 向量 collection 名不变。

非默认租户才增加命名空间，避免旧测试、旧会话和旧文件发生迁移。
"""

from __future__ import annotations

import contextvars
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Protocol, runtime_checkable

DEFAULT_TENANT_ID = "default"
_TENANT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_current_tenant: contextvars.ContextVar[str] = contextvars.ContextVar(
    "cq_tenant_id", default=DEFAULT_TENANT_ID
)


def normalize_tenant_id(tenant_id: str | None) -> str:
    """校验并规范化租户标识。

    租户 ID 会进入文件路径、thread 和 collection，因此只允许安全的 ASCII
    标识；外部系统（如 Core UUID）可在产品层映射成该形式。
    """
    if tenant_id is None:
        return DEFAULT_TENANT_ID
    value = str(tenant_id).strip()
    if not value:
        return DEFAULT_TENANT_ID
    if value in (".", "..") or not _TENANT_RE.fullmatch(value):
        raise ValueError("tenant_id 只能包含字母、数字、点、下划线和短横线，长度 1-80")
    return value


def resolve_tenant_id(
    tenant_id: str | None = None,
    db: object | None = None,
) -> str:
    """显式参数 > 数据库句柄 > 当前上下文 > 默认租户。"""
    if tenant_id is not None and str(tenant_id).strip():
        return normalize_tenant_id(tenant_id)
    db_tenant = getattr(db, "tenant_id", None) if db is not None else None
    if db_tenant:
        return normalize_tenant_id(str(db_tenant))
    return current_tenant_id()


def current_tenant_id() -> str:
    return normalize_tenant_id(_current_tenant.get())


@contextmanager
def tenant_scope(tenant_id: str | None) -> Iterator[str]:
    """在同步/异步调用链内设置租户上下文（ContextVar 可跨 await 隔离）。"""
    value = normalize_tenant_id(tenant_id)
    token = _current_tenant.set(value)
    try:
        yield value
    finally:
        _current_tenant.reset(token)


#: 语义更短的别名。
use_tenant = tenant_scope


def tenant_thread_id(tenant_id: str | None, session_id: str) -> str:
    """LangGraph checkpoint thread：default 保持原 session id。"""
    tenant = normalize_tenant_id(tenant_id)
    return str(session_id) if tenant == DEFAULT_TENANT_ID else f"tenant:{tenant}:{session_id}"


def tenant_collection(tenant_id: str | None, employee_id: str) -> str:
    """向量 collection：default 保持原 employee id。"""
    tenant = normalize_tenant_id(tenant_id)
    return str(employee_id) if tenant == DEFAULT_TENANT_ID else f"{tenant}:{employee_id}"


def tenant_cache_key(tenant_id: str | None, *parts: object) -> str:
    """构造无歧义的租户缓存键；默认租户不加前缀以兼容旧缓存。

    每个组成部分先记录长度，避免 ``("a:b", "c")`` 与 ``("a", "b:c")``
    拼成同一个键。空段也会保留长度，防止键碰撞。
    """
    tenant = normalize_tenant_id(tenant_id)
    suffix = "".join(f"{len(str(part))}:{part}" for part in parts)
    return suffix if tenant == DEFAULT_TENANT_ID else f"t:{tenant}:{suffix}"


def tenant_projects_root(data_root, tenant_id: str | None) -> Path:
    """项目根目录；``data_root`` 通常是 CQ_DATA_DIR。"""
    root = Path(data_root)
    tenant = normalize_tenant_id(tenant_id)
    if tenant == DEFAULT_TENANT_ID:
        return root / "projects"
    return root / "tenants" / tenant / "projects"


def tenant_object_key(tenant_id: str | None, object_type: str, object_id: str) -> str:
    """对象存储/工作区相对键；default 保持 ``projects/<id>`` 形式。"""
    tenant = normalize_tenant_id(tenant_id)
    if tenant == DEFAULT_TENANT_ID:
        return f"{object_type}/{object_id}"
    return f"tenants/{tenant}/{object_type}/{object_id}"


@runtime_checkable
class TenantDataSource(Protocol):
    """租户数据源抽象；未来可替换为独立 schema/数据库。"""

    tenant_id: str

    def for_tenant(self, tenant_id: str) -> "TenantDataSource":
        ...


class SharedTenantDataSource:
    """所有租户共享同一数据库，通过 tenant_id 列隔离。

    ``for_tenant`` 返回同 URL 的 ``Database`` 轻量句柄；Database 自身也满足
    本协议，可继续向 Store/Runner 传递。这里不维护“当前租户”全局状态，
    异步请求之间不会互相覆盖。
    """

    def __init__(self, url: str | None = None, tenant_id: str | None = None) -> None:
        from cangqing_product.runtime.storage.db import Database

        self.tenant_id = normalize_tenant_id(tenant_id)
        self._database = Database(url, tenant_id=self.tenant_id)
        self.url = self._database.url

    def for_tenant(self, tenant_id: str):
        from cangqing_product.runtime.storage.db import Database

        return Database(self.url, tenant_id=tenant_id)

    def init(self) -> list[str]:
        """应用共享 schema migration；版本记录不属于任何租户。"""
        return self._database.init()
