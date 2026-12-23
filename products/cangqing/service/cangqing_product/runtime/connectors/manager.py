"""ConnectorRuntimeManager（docs/88 §6，P0-C1）。

进程内统一管理外部连接器（通用 MCP / 企微 Node MCP）的常驻生命周期：
启动单飞、健康检查、异常退出检测、退避重连/失败冷却、配置指纹变化重建、
资源治理（启动并发上限、每租户常驻上限、引用计数与 last_used_at、闲置 TTL 回收、
关闭统一释放）与 Tool Catalog / Schema Cache 刷新。

边界：
- 不引入独立宿主 / Redis / IPC，不跨进程共享；
- 缓存不是权限权威，权限校验仍在发现/加载/调用阶段实时执行；
- 资源治理参数全部可用环境变量覆盖，不硬编码魔法数字。
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from cangqing_product.runtime.connectors.base import (
    ConnectorBusyError,
    ConnectorCapacityError,
    ConnectorConfig,
    ConnectorUnavailableError,
)
from cangqing_product.runtime.connectors.catalog import (
    SchemaCache,
    ToolCatalog,
    build_catalog_and_schema,
    tools_fingerprint,
)
from cangqing_product.runtime.connectors.registry import get_tool_registry
from cangqing_product.runtime.observability.metrics import (
    mono_now_ms,
    record_connector_resident,
    record_connector_start,
    record_tool_schema_fetch,
)

logger = logging.getLogger("cangqing_product.runtime.connectors.manager")

# ---------------------------------------------------------------- 配置默认值
DEFAULT_START_CONCURRENCY = 2
DEFAULT_MAX_RESIDENT_PER_TENANT = 8
DEFAULT_IDLE_TTL_SECONDS = 600.0
DEFAULT_CATALOG_TTL_SECONDS = 300.0
DEFAULT_START_TIMEOUT_SECONDS = 60.0
DEFAULT_START_WAIT_SECONDS = 10.0
DEFAULT_RETRY_BACKOFF_SECONDS = 5.0
DEFAULT_RETRY_BACKOFF_MAX_SECONDS = 60.0
DEFAULT_MAINTENANCE_INTERVAL_SECONDS = 30.0
DEFAULT_SHUTDOWN_TIMEOUT_SECONDS = 5.0
DEFAULT_CLOSE_TIMEOUT_SECONDS = 5.0


def _env_float(name: str, default: float, *, minimum: float | None = None) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        value = default
    else:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = default
    if minimum is not None and value < minimum:
        value = minimum
    return value


def _env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        value = default
    else:
        try:
            value = int(float(raw))
        except (TypeError, ValueError):
            value = default
    if minimum is not None and value < minimum:
        value = minimum
    return value


def resident_enabled() -> bool:
    raw = str(os.environ.get("CQ_CONNECTOR_RESIDENT_ENABLED", "1") or "").strip().lower()
    return raw not in ("0", "false", "off", "no")


def connector_config_fingerprint(config: ConnectorConfig) -> str:
    """配置/凭据指纹；只输出哈希，不落盘、不写日志。"""
    payload = {
        "name": config.name,
        "transport": str(config.transport or "stdio"),
        "command": config.command,
        "args": list(config.args or []),
        "env": dict(config.env or {}),
        "cwd": config.cwd,
        "timeout": float(config.timeout or 30),
        "url": config.url,
        "headers": dict(config.headers or {}),
        "calls_per_minute": int(config.calls_per_minute or 60),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class ConnectorTarget:
    tenant_id: str
    provider: str
    connector_id: str
    fingerprint: str
    factory: Callable[[], Any]
    read_only_resolver: Callable[[Any], bool] | None = None
    requires_confirmation_resolver: Callable[[Any], bool] | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.tenant_id, self.provider, self.connector_id)


def make_mcp_target(tenant_id: str, config: ConnectorConfig) -> ConnectorTarget:
    from cangqing_product.runtime.connectors.mcp import McpConnector

    tenant = str(tenant_id or "default")

    def _factory() -> Any:
        return McpConnector(config)

    return ConnectorTarget(
        tenant_id=tenant,
        provider="mcp",
        connector_id=config.name,
        fingerprint=connector_config_fingerprint(config),
        factory=_factory,
    )


@dataclass(eq=False)
class ConnectorEntry:
    key: tuple[str, str, str]
    tenant_id: str
    provider: str
    connector_id: str
    fingerprint: str
    connector: Any = None
    catalog: ToolCatalog | None = None
    schemas: SchemaCache | None = None
    tools_hash: str = ""
    status: str = "disconnected"  # disconnected/starting/connected/degraded/retired
    active_refs: int = 0
    last_used_at: float = 0.0
    created_at: float = 0.0
    fetched_at: float = 0.0
    failure_count: int = 0
    cooldown_until: float = 0.0
    last_error: str = ""
    loop: Any = None
    start_task: asyncio.Task | None = None
    refresh_task: asyncio.Task | None = None
    retired: bool = False
    retire_reason: str = ""
    read_only_resolver: Callable[[Any], bool] | None = None
    requires_confirmation_resolver: Callable[[Any], bool] | None = None

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.connector_id}"


@dataclass
class ConnectorLease:
    entry: ConnectorEntry
    manager: "ConnectorRuntimeManager"
    released: bool = False

    @property
    def connector(self) -> Any:
        return self.entry.connector

    async def release(self, *, failed: bool = False) -> None:
        await self.manager.release(self, failed=failed)


class ConnectorRuntimeManager:
    """进程内连接器运行时管理器（每个进程一个实例）。"""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str, str], ConnectorEntry] = {}
        self._retired: set[ConnectorEntry] = set()
        self._semaphores: dict[tuple[int, int], asyncio.Semaphore] = {}
        self._loop_locks: dict[int, asyncio.Lock] = {}
        self._maintenance_task: asyncio.Task | None = None
        self._maintenance_loop: Any = None
        self._stats: dict[str, int] = {
            "starts": 0,
            "start_failures": 0,
            "idle_reclaims": 0,
            "budget_evictions": 0,
            "evictions": 0,
            "schema_refreshes": 0,
            "schema_changes": 0,
        }

    # ------------------------------------------------------------ 环境参数
    @staticmethod
    def _start_concurrency() -> int:
        return _env_int(
            "CQ_CONNECTOR_START_CONCURRENCY", DEFAULT_START_CONCURRENCY, minimum=1,
        )

    @staticmethod
    def _max_resident_per_tenant() -> int:
        return _env_int(
            "CQ_CONNECTOR_MAX_RESIDENT_PER_TENANT",
            DEFAULT_MAX_RESIDENT_PER_TENANT,
            minimum=1,
        )

    @staticmethod
    def _idle_ttl_seconds() -> float:
        return _env_float(
            "CQ_CONNECTOR_IDLE_TTL_SECONDS", DEFAULT_IDLE_TTL_SECONDS, minimum=0.0,
        )

    @staticmethod
    def _catalog_ttl_seconds() -> float:
        return _env_float(
            "CQ_CONNECTOR_CATALOG_TTL_SECONDS",
            DEFAULT_CATALOG_TTL_SECONDS,
            minimum=0.0,
        )

    @staticmethod
    def _start_timeout_seconds() -> float:
        return _env_float(
            "CQ_CONNECTOR_START_TIMEOUT_SECONDS",
            DEFAULT_START_TIMEOUT_SECONDS,
            minimum=1.0,
        )

    @staticmethod
    def _start_wait_seconds() -> float:
        return _env_float(
            "CQ_CONNECTOR_START_WAIT_SECONDS", DEFAULT_START_WAIT_SECONDS, minimum=0.0,
        )

    @staticmethod
    def _retry_backoff_seconds(failure_count: int) -> float:
        base = _env_float(
            "CQ_CONNECTOR_RETRY_BACKOFF_SECONDS",
            DEFAULT_RETRY_BACKOFF_SECONDS,
            minimum=0.0,
        )
        cap = _env_float(
            "CQ_CONNECTOR_RETRY_BACKOFF_MAX_SECONDS",
            DEFAULT_RETRY_BACKOFF_MAX_SECONDS,
            minimum=0.0,
        )
        if base <= 0:
            return 0.0
        exponent = max(0, int(failure_count) - 1)
        return min(cap, base * (2 ** min(exponent, 16)))

    @staticmethod
    def _maintenance_interval_seconds() -> float:
        return _env_float(
            "CQ_CONNECTOR_MAINTENANCE_INTERVAL_SECONDS",
            DEFAULT_MAINTENANCE_INTERVAL_SECONDS,
            minimum=0.05,
        )

    @staticmethod
    def _shutdown_timeout_seconds() -> float:
        return _env_float(
            "CQ_CONNECTOR_SHUTDOWN_TIMEOUT_SECONDS",
            DEFAULT_SHUTDOWN_TIMEOUT_SECONDS,
            minimum=0.1,
        )

    # ------------------------------------------------------------ 内部工具
    def _semaphore(self, loop: Any, limit: int) -> asyncio.Semaphore:
        key = (id(loop), limit)
        sem = self._semaphores.get(key)
        if sem is None:
            sem = asyncio.Semaphore(limit)
            self._semaphores[key] = sem
        return sem

    def _budget_lock(self, loop: Any) -> asyncio.Lock:
        key = id(loop)
        lock = self._loop_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._loop_locks[key] = lock
        return lock

    @staticmethod
    def _log_event(event: str, **fields: Any) -> None:
        payload = {"event": event}
        for key, value in fields.items():
            if key in ("env", "headers", "config", "factory", "connector"):
                continue
            payload[key] = value
        try:
            logger.info(
                "cq.connector.event %s",
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            )
        except Exception:  # noqa: BLE001 - 日志失败不影响业务
            pass

    def _touch(self, entry: ConnectorEntry, now: float | None = None) -> None:
        entry.last_used_at = now if now is not None else time.monotonic()

    def _clear_caches(self, entry: ConnectorEntry) -> None:
        entry.catalog = None
        entry.schemas = None
        entry.tools_hash = ""
        entry.fetched_at = 0.0
        try:
            get_tool_registry().remove_connector_tools(
                entry.tenant_id, entry.provider, entry.connector_id,
            )
        except Exception:  # noqa: BLE001 - 注册中心同步失败不阻断回收
            pass

    @staticmethod
    def _force_close_sync(connector: Any) -> None:
        if connector is None:
            return
        fn = getattr(connector, "force_close_sync", None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
            return
        client = getattr(connector, "client", None)
        if client is not None:
            ConnectorRuntimeManager._force_close_sync(client)

    async def _close_connector(self, connector: Any) -> None:
        if connector is None:
            return
        timeout = _env_float(
            "CQ_CONNECTOR_CLOSE_TIMEOUT_SECONDS",
            DEFAULT_CLOSE_TIMEOUT_SECONDS,
            minimum=0.1,
        )
        try:
            await asyncio.wait_for(connector.close(), timeout=timeout)
        except Exception:  # noqa: BLE001 - 关闭失败兜底强制清理子进程
            self._force_close_sync(connector)

    def _mark_retired(self, entry: ConnectorEntry, reason: str) -> None:
        entry.retired = True
        entry.retire_reason = reason
        entry.status = "retired"
        self._retired.add(entry)

    # ------------------------------------------------------------ 获取/释放
    async def acquire(self, target: ConnectorTarget) -> ConnectorLease:
        loop = asyncio.get_running_loop()
        key = target.key
        now = time.monotonic()

        entry = self._entries.get(key)
        if entry is not None and entry.loop is not loop:
            await self._drop_entry_force(entry, reason="loop_changed")
            entry = None
        if entry is not None and entry.fingerprint != target.fingerprint:
            await self._evict(entry, reason="fingerprint_changed")
            entry = None
        if entry is None:
            entry = ConnectorEntry(
                key=key,
                tenant_id=target.tenant_id,
                provider=target.provider,
                connector_id=target.connector_id,
                fingerprint=target.fingerprint,
                created_at=now,
                last_used_at=now,
                loop=loop,
                read_only_resolver=target.read_only_resolver,
                requires_confirmation_resolver=target.requires_confirmation_resolver,
            )
            self._entries[key] = entry

        if entry.start_task is not None and entry.start_task.done():
            entry.start_task = None

        if entry.status == "connected" and entry.connector is not None:
            alive_fn = getattr(entry.connector, "is_alive", None)
            alive = bool(alive_fn()) if callable(alive_fn) else True
            if alive:
                self._touch(entry, now)
                entry.active_refs += 1
                return ConnectorLease(entry=entry, manager=self)
            await self._handle_dead(entry, "health_check_failed")

        if entry.start_task is not None and not entry.start_task.done():
            task = entry.start_task
            try:
                await asyncio.shield(task)
            except Exception:
                # 启动失败已写入 entry 状态与冷却，统一转标准错误
                raise ConnectorUnavailableError(
                    f"连接器 {entry.connector_id} 暂不可用: {entry.last_error or '启动失败'}"
                ) from None
        else:
            if entry.cooldown_until > now:
                remaining = max(0.0, entry.cooldown_until - now)
                raise ConnectorUnavailableError(
                    f"连接器 {entry.connector_id} 暂不可用（冷却中，"
                    f"{remaining:.1f}s 后可重试）: {entry.last_error or '启动失败'}"
                )
            task = asyncio.create_task(self._start_entry(entry, target))
            self._attach_task_consumer(task)
            entry.start_task = task
            try:
                await asyncio.shield(task)
            except (ConnectorUnavailableError, ConnectorBusyError, ConnectorCapacityError):
                raise
            except Exception as exc:  # noqa: BLE001 - 启动失败统一转标准错误
                raise ConnectorUnavailableError(
                    f"连接器 {entry.connector_id} 暂不可用: {exc}"
                ) from exc

        if entry.status != "connected" or entry.connector is None:
            raise ConnectorUnavailableError(
                f"连接器 {entry.connector_id} 暂不可用: {entry.last_error or '启动失败'}"
            )
        self._touch(entry)
        entry.active_refs += 1
        return ConnectorLease(entry=entry, manager=self)

    @staticmethod
    def _attach_task_consumer(task: asyncio.Task) -> None:
        def _consume(done: asyncio.Task) -> None:
            if done.cancelled():
                return
            try:
                done.exception()
            except Exception:  # noqa: BLE001
                pass

        task.add_done_callback(_consume)

    async def _start_entry(self, entry: ConnectorEntry, target: ConnectorTarget) -> None:
        loop = asyncio.get_running_loop()
        connector: Any = None
        started = mono_now_ms()
        sem = self._semaphore(loop, self._start_concurrency())
        wait_seconds = self._start_wait_seconds()
        acquired_sem = False
        try:
            try:
                await asyncio.wait_for(sem.acquire(), timeout=wait_seconds)
                acquired_sem = True
            except asyncio.TimeoutError as exc:
                if self._entries.get(entry.key) is entry and entry.connector is None:
                    if entry.failure_count == 0 and entry.status == "disconnected":
                        self._entries.pop(entry.key, None)
                raise ConnectorBusyError(
                    f"连接器 {target.connector_id} 启动繁忙，请稍后重试"
                ) from exc

            if self._entries.get(entry.key) is not entry:
                raise ConnectorUnavailableError(
                    f"连接器 {target.connector_id} 已失效，请重试"
                )

            async with self._budget_lock(loop):
                await self._ensure_capacity(entry)

            entry.status = "starting"
            entry.loop = loop
            entry.read_only_resolver = target.read_only_resolver
            entry.requires_confirmation_resolver = target.requires_confirmation_resolver
            connector = target.factory()
            entry.connector = connector

            schema_started = mono_now_ms()
            timeout = self._start_timeout_seconds()
            connector_timeout = float(getattr(connector, "timeout", 0) or 0)
            if connector_timeout > 0:
                timeout = max(timeout, connector_timeout + 5.0)
            try:
                tools = await asyncio.wait_for(connector.list_tools(), timeout=timeout)
            except asyncio.TimeoutError as exc:
                raise ConnectorUnavailableError(
                    f"连接器 {target.connector_id} 启动超时（>{timeout:.1f}s）"
                ) from exc
            record_tool_schema_fetch(mono_now_ms() - schema_started)

            catalog, schemas = build_catalog_and_schema(
                provider=entry.provider,
                connector_id=entry.connector_id,
                tenant_id=entry.tenant_id,
                fingerprint=entry.fingerprint,
                tools=list(tools or []),
                fetched_at=time.monotonic(),
                connection_status="connected",
                read_only_resolver=target.read_only_resolver,
                requires_confirmation_resolver=target.requires_confirmation_resolver,
            )
            entry.catalog = catalog
            entry.schemas = schemas
            entry.tools_hash = catalog.tools_hash
            entry.fetched_at = time.monotonic()
            entry.status = "connected"
            entry.failure_count = 0
            entry.cooldown_until = 0.0
            entry.last_error = ""
            self._touch(entry, entry.fetched_at)
            try:
                get_tool_registry().replace_connector_tools(entry.tenant_id, catalog)
            except Exception:  # noqa: BLE001 - 元数据同步失败不影响连接
                logger.debug("Tool Registry 同步失败", exc_info=True)

            self._stats["starts"] += 1
            duration = mono_now_ms() - started
            record_connector_start(duration, success=True)
            record_connector_resident(self.resident_count())
            self._log_event(
                "connector_started",
                tenant_id=entry.tenant_id,
                provider=entry.provider,
                connector_id=entry.connector_id,
                status="connected",
                duration_ms=round(duration, 3),
                tools=len(tools or []),
            )
        except asyncio.CancelledError:
            if connector is not None:
                self._force_close_sync(connector)
            entry.connector = None
            if not entry.retired and entry.status == "starting":
                entry.status = "disconnected"
            self._clear_caches(entry)
            raise
        except Exception as exc:
            if connector is not None:
                await self._close_connector(connector)
            entry.connector = None
            if not entry.retired:
                entry.status = "disconnected"
                entry.failure_count += 1
                entry.cooldown_until = time.monotonic() + self._retry_backoff_seconds(
                    entry.failure_count
                )
                entry.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            self._clear_caches(entry)
            if isinstance(exc, (ConnectorBusyError, ConnectorCapacityError)):
                # 繁忙/容量不足不算连接器自身故障，不累计启动失败计数
                entry.failure_count = max(0, entry.failure_count - 1)
                entry.cooldown_until = 0.0
                if entry.connector is None and entry.status == "disconnected":
                    self._entries.pop(entry.key, None)
                raise
            self._stats["start_failures"] += 1
            duration = mono_now_ms() - started
            record_connector_start(duration, success=False)
            record_connector_resident(self.resident_count())
            self._log_event(
                "connector_start_failed",
                tenant_id=entry.tenant_id,
                provider=entry.provider,
                connector_id=entry.connector_id,
                status=entry.status,
                duration_ms=round(duration, 3),
                error=f"{type(exc).__name__}: {str(exc)[:160]}",
            )
            if isinstance(exc, ConnectorUnavailableError):
                raise
            raise ConnectorUnavailableError(
                f"连接器 {entry.connector_id} 启动失败: {exc}"
            ) from exc
        finally:
            if acquired_sem:
                with contextlib.suppress(Exception):
                    sem.release()

    async def _ensure_capacity(self, entry: ConnectorEntry) -> None:
        limit = self._max_resident_per_tenant()
        residents = [
            item for item in self._entries.values()
            if item is not entry
            and item.tenant_id == entry.tenant_id
            and item.connector is not None
            and item.status in ("connected", "starting", "degraded")
        ]
        if len(residents) < limit:
            return
        candidates = sorted(
            [
                item for item in residents
                if item.active_refs == 0 and item.status != "starting"
            ],
            key=lambda item: item.last_used_at,
        )
        for candidate in candidates:
            if len(residents) < limit:
                break
            if candidate.key not in self._entries:
                continue
            await self._evict(candidate, reason="budget")
            residents = [item for item in residents if item is not candidate]
        if len(residents) >= limit:
            raise ConnectorCapacityError(
                f"租户 {entry.tenant_id} 常驻连接器数量已达上限（{limit}），"
                "请等待闲置回收或关闭部分连接器"
            )

    async def release(self, lease: ConnectorLease, *, failed: bool = False) -> None:
        if lease.released:
            return
        lease.released = True
        entry = lease.entry
        entry.active_refs = max(0, entry.active_refs - 1)
        self._touch(entry)
        if failed and entry.connector is not None and entry.status == "connected":
            alive_fn = getattr(entry.connector, "is_alive", None)
            alive = bool(alive_fn()) if callable(alive_fn) else True
            if not alive:
                await self._handle_dead(entry, "call_failed_process_exit")
        if entry.retired and entry.active_refs == 0:
            await self._finish_retired(entry)
        record_connector_resident(self.resident_count())

    # ------------------------------------------------------------ 目录缓存
    async def catalog_tools(
        self, target: ConnectorTarget, *, refresh: bool = False,
    ) -> list[Any]:
        """确保连接器常驻且目录有效，返回 Schema Cache 中的工具定义副本。"""
        started = time.monotonic()
        lease = await self.acquire(target)
        try:
            entry = lease.entry
            # 若 acquire 过程中刚启动/重建了目录（fetched_at >= started），本次直接复用；
            # 否则按 TTL/显式 refresh 决定是否刷新（避免 TTL=0 时首次调用重复 tools/list）。
            if refresh or entry.fetched_at < started:
                await self._ensure_catalog(entry, force=refresh)
            schemas = entry.schemas
            if schemas is None:
                return []
            from cangqing_product.runtime.connectors.base import ConnectorTool

            return [
                ConnectorTool(
                    name=item.tool.name,
                    description=item.tool.description,
                    input_schema=dict(item.tool.input_schema or {}),
                )
                for item in schemas.values()
            ]
        finally:
            await self.release(lease)

    async def _ensure_catalog(self, entry: ConnectorEntry, *, force: bool = False) -> None:
        now = time.monotonic()
        ttl = self._catalog_ttl_seconds()
        if (
            not force
            and entry.catalog is not None
            and entry.schemas is not None
            and (now - entry.fetched_at) < ttl
        ):
            return
        task = entry.refresh_task
        if task is None or task.done():
            task = asyncio.create_task(self._do_refresh(entry))
            self._attach_task_consumer(task)
            entry.refresh_task = task
        try:
            await asyncio.shield(task)
        finally:
            if entry.refresh_task is task and task.done():
                entry.refresh_task = None

    async def _do_refresh(self, entry: ConnectorEntry) -> None:
        connector = entry.connector
        if connector is None:
            raise ConnectorUnavailableError(f"连接器 {entry.connector_id} 未连接")
        started = mono_now_ms()
        try:
            tools = await connector.list_tools()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            alive_fn = getattr(connector, "is_alive", None)
            alive = bool(alive_fn()) if callable(alive_fn) else True
            if not alive:
                await self._handle_dead(entry, "catalog_refresh_connector_exit")
            raise ConnectorUnavailableError(
                f"连接器 {entry.connector_id} 刷新工具目录失败: {exc}"
            ) from exc
        record_tool_schema_fetch(mono_now_ms() - started)
        self._stats["schema_refreshes"] += 1
        new_hash = tools_fingerprint(list(tools or []))
        changed = entry.catalog is None or new_hash != entry.tools_hash
        if changed:
            catalog, schemas = build_catalog_and_schema(
                provider=entry.provider,
                connector_id=entry.connector_id,
                tenant_id=entry.tenant_id,
                fingerprint=entry.fingerprint,
                tools=list(tools or []),
                fetched_at=time.monotonic(),
                connection_status=entry.status,
                read_only_resolver=entry.read_only_resolver,
                requires_confirmation_resolver=entry.requires_confirmation_resolver,
            )
            entry.catalog = catalog
            entry.schemas = schemas
            entry.tools_hash = new_hash
            self._stats["schema_changes"] += 1
            try:
                get_tool_registry().replace_connector_tools(entry.tenant_id, catalog)
            except Exception:  # noqa: BLE001
                logger.debug("Tool Registry 同步失败", exc_info=True)
            self._log_event(
                "connector_catalog_refreshed",
                tenant_id=entry.tenant_id,
                provider=entry.provider,
                connector_id=entry.connector_id,
                tools=len(tools or []),
                tools_hash=new_hash[:12],
                changed=True,
            )
        entry.fetched_at = time.monotonic()
        if entry.catalog is not None:
            entry.catalog.fetched_at = entry.fetched_at

    # ------------------------------------------------------------ 异常/回收
    async def _handle_dead(self, entry: ConnectorEntry, reason: str) -> None:
        connector, entry.connector = entry.connector, None
        # 先切换状态并设置冷却，避免关闭旧连接期间并发获取再次拉起
        if not entry.retired:
            entry.status = "disconnected"
            entry.failure_count += 1
            entry.cooldown_until = time.monotonic() + self._retry_backoff_seconds(
                entry.failure_count
            )
            entry.last_error = reason
        if connector is not None:
            await self._close_connector(connector)
        if entry.retired:
            self._clear_caches(entry)
            self._retired.discard(entry)
            return
        self._clear_caches(entry)
        record_connector_resident(self.resident_count())
        self._log_event(
            "connector_unhealthy",
            tenant_id=entry.tenant_id,
            provider=entry.provider,
            connector_id=entry.connector_id,
            status=entry.status,
            reason=reason,
            failure_count=entry.failure_count,
        )

    async def _drop_entry_force(self, entry: ConnectorEntry, *, reason: str) -> None:
        """事件循环切换/关闭等场景：同步强制清理子进程后移除条目。"""
        if self._entries.get(entry.key) is entry:
            self._entries.pop(entry.key, None)
        self._retired.discard(entry)
        connector, entry.connector = entry.connector, None
        self._clear_caches(entry)
        if connector is not None:
            self._force_close_sync(connector)
        entry.status = "disconnected"
        entry.retired = True
        entry.retire_reason = reason
        self._stats["evictions"] += 1
        self._log_event(
            "connector_dropped",
            tenant_id=entry.tenant_id,
            provider=entry.provider,
            connector_id=entry.connector_id,
            reason=reason,
        )

    async def _evict(self, entry: ConnectorEntry, *, reason: str) -> None:
        if self._entries.get(entry.key) is entry:
            self._entries.pop(entry.key, None)
        self._clear_caches(entry)
        self._stats["evictions"] += 1
        if reason == "idle":
            self._stats["idle_reclaims"] += 1
        elif reason == "budget":
            self._stats["budget_evictions"] += 1
        if entry.connector is not None and entry.active_refs > 0:
            # 仍被在途调用/其他 Run 使用：标记退役，引用归零后再关闭
            self._mark_retired(entry, reason)
            self._log_event(
                "connector_retiring",
                tenant_id=entry.tenant_id,
                provider=entry.provider,
                connector_id=entry.connector_id,
                reason=reason,
                active_refs=entry.active_refs,
            )
            return
        connector, entry.connector = entry.connector, None
        if connector is not None:
            await self._close_connector(connector)
        entry.status = "disconnected"
        if entry.active_refs == 0:
            self._retired.discard(entry)
        record_connector_resident(self.resident_count())
        self._log_event(
            "connector_evicted",
            tenant_id=entry.tenant_id,
            provider=entry.provider,
            connector_id=entry.connector_id,
            reason=reason,
        )

    async def _finish_retired(self, entry: ConnectorEntry) -> None:
        connector, entry.connector = entry.connector, None
        self._retired.discard(entry)
        if connector is not None:
            await self._close_connector(connector)
        entry.status = "disconnected"
        self._log_event(
            "connector_closed",
            tenant_id=entry.tenant_id,
            provider=entry.provider,
            connector_id=entry.connector_id,
            reason=entry.retire_reason or "retired",
        )

    async def reclaim_idle(self) -> list[tuple[str, str, str]]:
        """回收超过闲置 TTL 且无活跃引用的常驻连接器，并清理其目录缓存。"""
        ttl = self._idle_ttl_seconds()
        now = time.monotonic()
        reclaimed: list[tuple[str, str, str]] = []
        candidates = sorted(
            [
                entry for entry in list(self._entries.values())
                if entry.connector is not None
                and entry.status != "starting"
                and entry.active_refs == 0
                and not entry.retired
                and (now - entry.last_used_at) >= ttl
            ],
            key=lambda entry: entry.last_used_at,
        )
        for entry in candidates:
            if self._entries.get(entry.key) is not entry:
                continue
            await self._evict(entry, reason="idle")
            reclaimed.append(entry.key)
        for entry in list(self._retired):
            if entry.active_refs == 0 and entry.connector is not None:
                await self._finish_retired(entry)
        return reclaimed

    async def health_check_all(self) -> list[tuple[str, str, str]]:
        """检查常驻连接器存活（进程退出/断流识别）并标记不可用。"""
        unhealthy: list[tuple[str, str, str]] = []
        loop = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        for entry in list(self._entries.values()):
            if loop is not None and entry.loop is not None and entry.loop is not loop:
                await self._drop_entry_force(entry, reason="loop_closed")
                continue
            connector = entry.connector
            if connector is None or entry.status != "connected":
                continue
            alive_fn = getattr(connector, "is_alive", None)
            if callable(alive_fn) and not bool(alive_fn()):
                await self._handle_dead(entry, "health_check_failed")
                unhealthy.append(entry.key)
        for entry in list(self._retired):
            if entry.active_refs == 0 and entry.connector is not None:
                await self._finish_retired(entry)
        return unhealthy

    # ------------------------------------------------------------ 缓存失效
    async def invalidate(
        self,
        *,
        tenant_id: str | None = None,
        provider: str | None = None,
        connector_id: str | None = None,
    ) -> int:
        """主动失效（配置/凭据/启停/工具列表哈希变化）：清理目录并回收连接。"""
        count = 0
        registry = get_tool_registry()
        for entry in list(self._entries.values()):
            if tenant_id is not None and entry.tenant_id != str(tenant_id):
                continue
            if provider is not None and entry.provider != str(provider):
                continue
            if connector_id is not None and entry.connector_id != str(connector_id):
                continue
            await self._evict(entry, reason="invalidated")
            count += 1
        if provider is not None and connector_id is not None:
            if tenant_id is None:
                registry.clear_external()
            else:
                registry.remove_connector_tools(str(tenant_id), str(provider), str(connector_id))
        return count

    # ------------------------------------------------------------ 统计/巡检
    def resident_count(
        self,
        *,
        provider: str | None = None,
        tenant_id: str | None = None,
    ) -> int:
        count = 0
        for entry in self._entries.values():
            if entry.status != "connected" or entry.connector is None:
                continue
            if provider is not None and entry.provider != provider:
                continue
            if tenant_id is not None and entry.tenant_id != str(tenant_id):
                continue
            count += 1
        return count

    def connected_connector(
        self, tenant_id: str, provider: str, connector_id: str,
    ) -> Any | None:
        entry = self._entries.get((str(tenant_id), str(provider), str(connector_id)))
        if entry is None or entry.status != "connected":
            return None
        return entry.connector

    def peek_catalog(
        self,
        tenant_id: str,
        provider: str,
        connector_id: str,
        *,
        fingerprint: str | None = None,
    ) -> ToolCatalog | None:
        """只读取已缓存的工具目录（不启动连接器/不请求 tools/list）。"""
        entry = self._entries.get((str(tenant_id), str(provider), str(connector_id)))
        if entry is None or entry.connector is None:
            return None
        if entry.status != "connected" or entry.catalog is None:
            return None
        if fingerprint is not None and entry.fingerprint != str(fingerprint):
            return None
        return entry.catalog

    def active_refs_total(self) -> int:
        return sum(entry.active_refs for entry in self._entries.values()) + sum(
            entry.active_refs for entry in self._retired
        )

    def stats(self) -> dict[str, Any]:
        per_status: dict[str, int] = {}
        per_tenant: dict[str, int] = {}
        entries: list[dict[str, Any]] = []
        for entry in self._entries.values():
            per_status[entry.status] = per_status.get(entry.status, 0) + 1
            if entry.connector is not None and entry.status == "connected":
                per_tenant[entry.tenant_id] = per_tenant.get(entry.tenant_id, 0) + 1
            entries.append(
                {
                    "tenant_id": entry.tenant_id,
                    "provider": entry.provider,
                    "connector_id": entry.connector_id,
                    "status": entry.status,
                    "active_refs": entry.active_refs,
                    "failure_count": entry.failure_count,
                    "tools": len(entry.schemas) if entry.schemas is not None else 0,
                    "tools_hash": entry.tools_hash[:12],
                }
            )
        return {
            "resident_count": self.resident_count(),
            "active_refs": self.active_refs_total(),
            "retired_count": len(self._retired),
            "per_status": per_status,
            "per_tenant_resident": per_tenant,
            "counters": dict(self._stats),
            "entries": entries,
        }

    async def start_maintenance(self) -> None:
        loop = asyncio.get_running_loop()
        task = self._maintenance_task
        if task is not None and not task.done() and self._maintenance_loop is loop:
            return
        if task is not None and not task.done() and self._maintenance_loop is not loop:
            self._maintenance_task = None
        self._maintenance_loop = loop
        self._maintenance_task = asyncio.create_task(self._maintenance_loop_run())

    async def stop_maintenance(self) -> None:
        task = self._maintenance_task
        self._maintenance_task = None
        self._maintenance_loop = None
        if task is None or task.done():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

    async def _maintenance_loop_run(self) -> None:
        while True:
            await asyncio.sleep(self._maintenance_interval_seconds())
            try:
                await self.reclaim_idle()
                await self.health_check_all()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 巡检失败不影响业务
                logger.warning("连接器运行时巡检失败", exc_info=True)

    async def prewarm_targets(self, targets: list[ConnectorTarget]) -> list[dict[str, Any]]:
        """后台预热已配置且凭据有效的连接器（失败只记录，不阻塞启动）。"""

        async def _one(target: ConnectorTarget) -> dict[str, Any]:
            base = {
                "tenant_id": target.tenant_id,
                "provider": target.provider,
                "connector_id": target.connector_id,
            }
            try:
                await self.catalog_tools(target)
                return {**base, "ok": True}
            except Exception as exc:  # noqa: BLE001 - 预热失败不阻断服务
                return {**base, "ok": False, "error": f"{type(exc).__name__}: {str(exc)[:160]}"}

        if not targets:
            return []
        return list(await asyncio.gather(*[_one(target) for target in targets]))

    async def shutdown(self) -> None:
        """进程关闭/测试清理：停止巡检并统一关闭本进程全部连接器。"""
        await self.stop_maintenance()
        items = list(self._entries.values()) + list(self._retired)
        self._entries.clear()
        self._retired.clear()
        # 取消仍在进行的启动任务（仅当前事件循环）
        loop = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        pending_tasks: list[asyncio.Task] = []
        for entry in items:
            task = entry.start_task
            entry.start_task = None
            if task is not None and not task.done() and entry.loop is loop:
                task.cancel()
                pending_tasks.append(task)
            refresh = entry.refresh_task
            entry.refresh_task = None
            if refresh is not None and not refresh.done() and entry.loop is loop:
                refresh.cancel()
                pending_tasks.append(refresh)
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        connectors = []
        for entry in items:
            connector, entry.connector = entry.connector, None
            self._clear_caches(entry)
            entry.status = "disconnected"
            if connector is not None:
                connectors.append(connector)
        timeout = self._shutdown_timeout_seconds()

        async def _close_one(connector: Any) -> None:
            try:
                await asyncio.wait_for(connector.close(), timeout=timeout)
            except Exception:  # noqa: BLE001 - 关闭兜底
                self._force_close_sync(connector)

        if connectors:
            await asyncio.gather(*[_close_one(item) for item in connectors], return_exceptions=True)
        record_connector_resident(0)
        self._log_event("manager_shutdown", closed=len(connectors))

    def force_close_all_sync(self) -> None:
        items = list(self._entries.values()) + list(self._retired)
        self._entries.clear()
        self._retired.clear()
        for entry in items:
            connector, entry.connector = entry.connector, None
            self._clear_caches(entry)
            self._force_close_sync(connector)


_MANAGER: ConnectorRuntimeManager | None = None


def get_connector_runtime_manager() -> ConnectorRuntimeManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = ConnectorRuntimeManager()
    return _MANAGER


def reset_connector_runtime_manager() -> ConnectorRuntimeManager:
    """同步丢弃进程单例（仅测试/进程退出兜底；优先用 shutdown())."""
    global _MANAGER
    old = _MANAGER
    if old is not None:
        old.force_close_all_sync()
    _MANAGER = ConnectorRuntimeManager()
    return _MANAGER


async def shutdown_connector_runtime_manager() -> None:
    manager = _MANAGER
    if manager is not None:
        await manager.shutdown()


def _atexit_force_close() -> None:
    manager = _MANAGER
    if manager is not None:
        manager.force_close_all_sync()


atexit.register(_atexit_force_close)


async def prewarm_configured_connectors(
    database_url: str | None = None,
    *,
    manager: ConnectorRuntimeManager | None = None,
) -> dict[str, Any]:
    """Core 启动后台预热：仅预热已配置且凭据有效的连接器（失败不阻塞）。"""
    raw_flag = str(os.environ.get("CQ_CONNECTOR_WARMUP_ENABLED", "1") or "").strip().lower()
    if raw_flag in ("0", "false", "off", "no"):
        return {"skipped": True, "reason": "warmup_disabled", "results": []}
    manager = manager or get_connector_runtime_manager()
    from cangqing_product.runtime.storage.db import Database

    probe = Database(database_url)
    tenants: set[str] = set()
    for table in ("mcp_connector", "channel_account"):
        try:
            rows = probe.query(f"SELECT DISTINCT tenant_id FROM {table}")
            tenants.update(str(row[0]) for row in rows if row and row[0])
        except Exception:  # noqa: BLE001 - 旧库/未迁移表跳过
            continue
    if not tenants:
        tenants.add("default")

    targets: list[ConnectorTarget] = []
    for tenant in sorted(tenants):
        try:
            db_t = Database(database_url, tenant_id=tenant)
            from cangqing_product.runtime.connectors.store import ConnectorStore

            configs = ConnectorStore(db_t).runtime_configs()
            for config in configs.values():
                targets.append(make_mcp_target(tenant, config))
        except Exception:  # noqa: BLE001 - 单租户配置读取失败不影响预热
            logger.debug("预热读取 mcp 连接器配置失败: tenant=%s", tenant, exc_info=True)
        try:
            db_t = Database(database_url, tenant_id=tenant)
            from cangqing_product.runtime.wecom.mcp_tools import build_wecom_target

            target = await build_wecom_target(db_t)
            if target is not None:
                targets.append(target)
        except Exception:  # noqa: BLE001
            logger.debug("预热读取企微连接器配置失败: tenant=%s", tenant, exc_info=True)
    results = await manager.prewarm_targets(targets)
    return {"skipped": False, "results": results}
