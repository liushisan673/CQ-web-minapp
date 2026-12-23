"""动态工具发现 + 按需加载 + Active Tools（docs/88 §5.2–§5.5，P0-C2）。

职责边界：
- ``ExternalToolProvider``：整理当前员工可用的外部工具目录（内部 Tool Catalog +
  Schema Cache），按 Provider 惰性物化单个工具（调用/写确认复用现有实现）；
- ``ActiveToolSet``：按 Run/KernelContext 隔离的激活工具集合，承载元工具
  ``tool.discover`` / ``tool.load``、注入预算/字符硬上限与未注入原因记录；
- Run 结束由执行器清理，目录/Schema 缓存与常驻连接器保留跨 Run 复用。
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from cangqing_product.runtime.connectors.base import (
    ConnectorError,
    ConnectorTool,
    is_read_only_tool,
)
from cangqing_product.runtime.connectors.catalog import (
    build_catalog_and_schema,
    infer_tool_category,
)
from cangqing_product.runtime.connectors.discovery import (
    DiscoveryCandidate,
    RuleLexicalAdapter,
    default_discovery_adapter,
    discover_top_k,
)
from cangqing_product.runtime.connectors.injection import (
    ToolInjectionPolicy,
    schema_size,
)
from cangqing_product.runtime.connectors.manager import (
    ConnectorTarget,
    connector_config_fingerprint,
    get_connector_runtime_manager,
    make_mcp_target,
)
from cangqing_product.runtime.connectors.permissions import ToolPermissionPolicy
from cangqing_product.runtime.connectors.registry import (
    ToolMetadata,
    get_tool_registry,
    metadata_from_catalog_entry,
)
from cangqing_product.runtime.connectors.router import standard_error, wire_name
from cangqing_product.runtime.kernel.llm.base import ToolSpec
from cangqing_product.runtime.observability.metrics import (
    current_metrics,
    metrics_add_timing,
    metrics_inc,
    mono_now_ms,
    record_not_injected,
)

TOOL_DISCOVER_NAME = "tool.discover"
TOOL_LOAD_NAME = "tool.load"


def dynamic_discovery_enabled() -> bool:
    raw = str(os.environ.get("CQ_TOOL_DYNAMIC_DISCOVERY_ENABLED", "1") or "").strip().lower()
    return raw not in ("0", "false", "off", "no")


def tool_discover_spec() -> ToolSpec:
    return ToolSpec(
        name=TOOL_DISCOVER_NAME,
        description=(
            "从本地工具目录发现可用外部工具候选（只返回名称/ID/平台/分类/能力等轻量信息，"
            "不返回完整参数 Schema、不启动连接器、不执行工具）。"
            "当首轮自动发现的工具不足以完成任务时，可先用本工具检索，再用 tool.load 加载目标工具。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "要查找的工具用途或关键词"},
                "provider": {
                    "type": "string",
                    "description": "可选：限定平台/连接器（如 wecom / mcp server 名）",
                },
                "category": {
                    "type": "string",
                    "description": "可选：限定分类（approval/meeting/contacts/file/crm/erp 等）",
                },
            },
            "required": ["query"],
        },
    )


def tool_load_spec() -> ToolSpec:
    return ToolSpec(
        name=TOOL_LOAD_NAME,
        description=(
            "从本地 Schema Cache 加载指定外部工具的完整参数 Schema，并加入当前会话本轮可用工具集合；"
            "下一模型步即可调用该工具。优先传 tool_id（或工具名）；也可传 query 由系统匹配最相关工具。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "tool_id": {"type": "string", "description": "tool.discover 返回的 tool_id 或工具名"},
                "query": {"type": "string", "description": "可选：按用途关键词加载最相关工具"},
            },
        },
    )


class ToolMaterializeError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass
class _GenericBackend:
    server: str
    config: Any
    fingerprint: str
    target: ConnectorTarget


@dataclass
class LoadedExternalTool:
    tool_id: str
    tool_name: str
    meta: ToolMetadata
    spec: ToolSpec
    fn: Any
    chars: int
    tokens_est: int


class ExternalToolProvider:
    """按员工/租户整理外部工具目录并按需物化（每次 Run 新建，授权不跨 Run 复用）。"""

    def __init__(
        self,
        *,
        db: Any,
        tenant_id: str,
        employee_id: str,
        user_id: str | None,
        channel: str | None,
        session_id: str | None,
        allowed_tools: list[str],
        declared_connectors: list[Any],
        registry: Any,
        policy: ToolPermissionPolicy,
        acl_runtime: Any | None = None,
        manager: Any | None = None,
    ) -> None:
        self.db = db
        self.tenant_id = str(tenant_id or "default")
        self.employee_id = str(employee_id or "")
        self.user_id = user_id
        self.channel = channel
        self.session_id = session_id
        self.allowed_tools = [str(name) for name in (allowed_tools or [])]
        self.declared_connectors = list(declared_connectors or [])
        self.registry = registry
        self.policy = policy
        self.acl_runtime = acl_runtime
        self.manager = manager or get_connector_runtime_manager()

        self._prepared_meta: dict[str, ToolMetadata] = {}
        self._generic_backends: dict[str, _GenericBackend] = {}
        self._wecom_target: ConnectorTarget | None = None
        self._wecom_runtime: Any | None = None
        self._wecom_fingerprint = ""
        self._has_external_sources = False
        self._noted: set[tuple[str, str]] = set()
        self._store: Any | None = None

    # ------------------------------------------------------------ 目录准备
    @property
    def has_external_sources(self) -> bool:
        return self._has_external_sources

    @property
    def wecom_available(self) -> bool:
        return bool(self._wecom_fingerprint) or any(
            meta.provider == "wecom" for meta in self._prepared_meta.values()
        )

    def note_not_injected(self, name: str, reason: str) -> None:
        key = (str(name), str(reason))
        if key in self._noted:
            return
        self._noted.add(key)
        try:
            record_not_injected(str(name), str(reason))
        except Exception:  # noqa: BLE001 - 指标失败不影响业务
            pass

    def _connector_store(self) -> Any | None:
        if self._store is None:
            try:
                from cangqing_product.runtime.connectors.store import ConnectorStore

                self._store = ConnectorStore(self.db, tenant_id=self.tenant_id)
            except Exception:  # noqa: BLE001
                self._store = None
        return self._store

    def _current_connector_configs(self) -> dict[str, Any]:
        store = self._connector_store()
        if store is not None:
            try:
                return dict(store.runtime_configs())
            except Exception:  # noqa: BLE001 - 旧库/主密钥问题退回 env 配置
                pass
        configs: dict[str, Any] = {}
        names_fn = getattr(self.registry, "names", None)
        config_fn = getattr(self.registry, "config", None)
        if callable(names_fn) and callable(config_fn):
            for name in names_fn():
                cfg = config_fn(name)
                if cfg is not None:
                    configs[str(name)] = cfg
        return configs

    def _build_generic_descriptors(self) -> None:
        for decl in self.declared_connectors:
            server = str(getattr(decl, "server", "") or "")
            if not server:
                continue
            prefix = f"{server}."
            matching = [name for name in self.allowed_tools if name.startswith(prefix)]
            if not matching:
                continue
            if not self.registry.configured(server):
                for full_name in matching:
                    self.note_not_injected(full_name, "connector_unavailable")
                continue
            config = self.registry.config(server)
            if config is None:
                for full_name in matching:
                    self.note_not_injected(full_name, "connector_unavailable")
                continue
            self._has_external_sources = True
            target = make_mcp_target(self.tenant_id, config)
            fingerprint = target.fingerprint
            cached = self.manager.peek_catalog(
                self.tenant_id, "mcp", server, fingerprint=fingerprint,
            )
            cached_by_raw = (
                {entry.raw_name: entry for entry in cached.entries} if cached else {}
            )
            for full_name in matching:
                raw_name = full_name[len(prefix) :]
                if not is_read_only_tool(raw_name):
                    self.note_not_injected(full_name, "permission")
                    continue
                backend = _GenericBackend(
                    server=server, config=config, fingerprint=fingerprint, target=target,
                )
                self._generic_backends[full_name] = backend
                if raw_name in cached_by_raw:
                    meta = metadata_from_catalog_entry(cached_by_raw[raw_name])
                    meta.connection_status = "connected"
                else:
                    catalog, _ = build_catalog_and_schema(
                        provider="mcp",
                        connector_id=server,
                        tenant_id=self.tenant_id,
                        fingerprint=fingerprint,
                        tools=[
                            ConnectorTool(
                                name=raw_name,
                                description=f"{server} 连接器只读工具 {raw_name}",
                                input_schema={},
                            )
                        ],
                        fetched_at=time.monotonic(),
                        connection_status="configured",
                    )
                    meta = metadata_from_catalog_entry(catalog.entries[0])
                self._prepared_meta[meta.tool_name] = meta

    def _wants_wecom(self, query: str, explicit_names: set[str]) -> bool:
        for name in explicit_names:
            if str(name).lower().startswith("wecom."):
                return True
        lowered = str(query or "").lower()
        if not lowered:
            return False
        if "wecom" in lowered or "wecom." in lowered:
            return True
        adapter = RuleLexicalAdapter()
        aliases = adapter.alias_map().get("wecom", [])
        return any(alias.lower() in lowered for alias in aliases if alias)

    async def _prepare_wecom(self, query: str, explicit_names: set[str]) -> None:
        target: ConnectorTarget | None = None
        try:
            from cangqing_product.runtime.wecom.mcp_tools import build_wecom_target

            target = await build_wecom_target(self.db)
        except Exception:  # noqa: BLE001 - 未配置/工具入口缺失不影响其他工具
            target = None
        if target is not None:
            self._has_external_sources = True
            self._wecom_target = target
            self._wecom_fingerprint = target.fingerprint
        cached = self.manager.peek_catalog(
            self.tenant_id, "wecom", "wecom",
            fingerprint=target.fingerprint if target is not None else None,
        )
        if cached is None and target is not None and self._wants_wecom(query, explicit_names):
            try:
                from cangqing_product.runtime.wecom.mcp_tools import (
                    ensure_wecom_mcp_runtime,
                )

                runtime = await ensure_wecom_mcp_runtime(self.db)
            except Exception:  # noqa: BLE001 - 单个连接器不可用不影响普通对话
                runtime = None
            if runtime is not None:
                self._wecom_runtime = runtime
                cached = self.manager.peek_catalog(
                    self.tenant_id, "wecom", "wecom", fingerprint=target.fingerprint,
                )
        if target is None:
            # 凭据失效/停用：清理可能残留的常驻企微连接，不暴露旧工具
            if self.manager.peek_catalog(self.tenant_id, "wecom", "wecom") is not None:
                await self.manager.invalidate(tenant_id=self.tenant_id, provider="wecom")
            return
        if cached is None:
            return
        self._wecom_runtime = self._wecom_runtime or None
        for entry in cached.entries:
            meta = metadata_from_catalog_entry(entry)
            meta.connection_status = "connected"
            self._prepared_meta[meta.tool_name] = meta

    async def prepare(
        self, query: str = "", *, explicit_names: set[str] | None = None,
    ) -> int:
        self._prepared_meta.clear()
        self._generic_backends.clear()
        self._build_generic_descriptors()
        await self._prepare_wecom(str(query or ""), set(explicit_names or set()))
        return len(self._prepared_meta)

    # ------------------------------------------------------------ 发现过滤
    def metadata(
        self,
        *,
        refresh_acl: bool = False,
        provider: str | None = None,
        category: str | None = None,
    ) -> list[ToolMetadata]:
        if refresh_acl:
            self.policy.reload_acl()
        provider_filter = str(provider or "").strip().lower()
        category_filter = str(category or "").strip().lower()
        visible: list[ToolMetadata] = []
        for meta in self._prepared_meta.values():
            if provider_filter and provider_filter not in (
                str(meta.provider).lower(), str(meta.connector_id).lower(),
            ):
                continue
            if category_filter and str(meta.tool_category).lower() != category_filter:
                continue
            decision = self.policy.check_tool(
                meta, connector_enabled=True, connection_status="connected", include_acl=True,
            )
            if not decision.allowed:
                self.note_not_injected(meta.tool_name, decision.reason or "permission")
                continue
            visible.append(meta)
        return visible

    def get_any_meta(self, ref: str) -> ToolMetadata | None:
        ref = str(ref or "").strip()
        if not ref:
            return None
        for meta in self._prepared_meta.values():
            if meta.tool_id == ref or meta.tool_name == ref:
                return meta
        for name, meta in self._prepared_meta.items():
            if wire_name(name) == ref:
                return meta
        return None

    # ------------------------------------------------------------ 按需物化
    async def _check_connector_current(self, meta: ToolMetadata) -> tuple[bool, str]:
        if meta.provider == "mcp":
            backend = self._generic_backends.get(meta.tool_name)
            if backend is None:
                return False, "连接器未配置或未声明"
            configs = self._current_connector_configs()
            config = configs.get(meta.connector_id)
            if config is None:
                return False, "连接器已停用或删除"
            if connector_config_fingerprint(config) != backend.fingerprint:
                return False, "连接器配置已变更，请重新发起本轮请求"
            return True, ""
        if meta.provider == "wecom":
            if not self._wecom_fingerprint:
                return False, "企业微信连接器未配置"
            try:
                from cangqing_product.runtime.wecom.mcp_tools import build_wecom_target

                target = await build_wecom_target(self.db)
            except Exception:  # noqa: BLE001
                target = None
            if target is None:
                return False, "企业微信连接器未配置或已停用"
            if target.fingerprint != self._wecom_fingerprint:
                return False, "企业微信连接器配置已变更，请重新发起本轮请求"
            return True, ""
        return False, "未支持的外部工具来源"

    async def check_connector_current(self, meta: ToolMetadata) -> tuple[bool, str]:
        """供 Router 调用阶段实时检查（连接器配置/凭据/启停变化）。"""
        return await self._check_connector_current(meta)

    async def materialize(self, meta: ToolMetadata) -> LoadedExternalTool:
        decision = self.policy.check_tool(
            meta, connector_enabled=True, connection_status="connected", include_acl=True,
        )
        if not decision.allowed:
            self.note_not_injected(meta.tool_name, decision.reason or "permission")
            raise ToolMaterializeError(
                "permission" if decision.reason == "permission" else "connector_unavailable",
                decision.detail or "未获授权",
            )
        ok, detail = await self._check_connector_current(meta)
        if not ok:
            self.note_not_injected(meta.tool_name, "connector_unavailable")
            raise ToolMaterializeError("connector_unavailable", detail)

        spec: ToolSpec | None = None
        fn: Any = None
        if meta.provider == "mcp":
            backend = self._generic_backends[meta.tool_name]
            raw_name = meta.tool_name.split(".", 1)[1]
            try:
                from cangqing_product.runtime.connectors.tools import (
                    materialize_mcp_tool,
                )

                built = await materialize_mcp_tool(
                    server=backend.server,
                    tool_name=raw_name,
                    config=backend.config,
                    acl=self.acl_runtime,
                    tenant_id=self.tenant_id,
                    manager=self.manager,
                )
            except ConnectorError as exc:
                self.note_not_injected(meta.tool_name, "connector_unavailable")
                raise ToolMaterializeError("connector_unavailable", str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                self.note_not_injected(meta.tool_name, "connector_unavailable")
                raise ToolMaterializeError("connector_unavailable", str(exc)) from exc
            if built is not None:
                spec, fn = built
        elif meta.provider == "wecom":
            raw_name = meta.tool_name.split(".", 1)[1]
            runtime = self._wecom_runtime
            if runtime is None:
                try:
                    from cangqing_product.runtime.wecom.mcp_tools import (
                        ensure_wecom_mcp_runtime,
                    )

                    runtime = await ensure_wecom_mcp_runtime(self.db)
                except Exception:  # noqa: BLE001
                    runtime = None
            if runtime is None:
                self.note_not_injected(meta.tool_name, "connector_unavailable")
                raise ToolMaterializeError(
                    "connector_unavailable", "企业微信工具进程不可用",
                )
            self._wecom_runtime = runtime
            try:
                from cangqing_product.runtime.wecom.mcp_tools import (
                    materialize_wecom_tool,
                )

                built = await materialize_wecom_tool(
                    runtime, raw_name, channel=self.channel, db=self.db, user_id=self.user_id,
                )
            except Exception as exc:  # noqa: BLE001
                self.note_not_injected(meta.tool_name, "connector_unavailable")
                raise ToolMaterializeError("connector_unavailable", str(exc)) from exc
            if built is not None:
                spec, fn = built
        if spec is None or fn is None:
            self.note_not_injected(meta.tool_name, "connector_unavailable")
            raise ToolMaterializeError("connector_unavailable", "工具定义不可用")
        chars, tokens = schema_size(spec)
        return LoadedExternalTool(
            tool_id=meta.tool_id,
            tool_name=meta.tool_name,
            meta=meta,
            spec=spec,
            fn=fn,
            chars=chars,
            tokens_est=tokens,
        )


class ActiveToolSet:
    """按 Run/KernelContext 隔离的 Active Tools（内部 always + 元工具 + 外部激活）。"""

    def __init__(
        self,
        *,
        provider: ExternalToolProvider,
        policy: ToolPermissionPolicy,
        internal_specs: list[ToolSpec],
        internal_fns: dict[str, Any],
        adapter: RuleLexicalAdapter | None = None,
        injection_policy: ToolInjectionPolicy | None = None,
    ) -> None:
        self.provider = provider
        self.policy = policy
        self._internal_specs = list(internal_specs)
        self._internal_fns = dict(internal_fns)
        self.adapter = adapter or default_discovery_adapter()
        self.injection_policy = injection_policy or ToolInjectionPolicy()
        self._external: dict[str, LoadedExternalTool] = {}
        self._by_id: dict[str, LoadedExternalTool] = {}
        self.discovered_candidates_count = 0
        self._wire_cache: dict[str, str] | None = None

    # ------------------------------------------------------------ 视图
    def specs(self) -> list[ToolSpec]:
        # 工具 Schema 去重：外部同名工具覆盖内部 mock（沿用既有语义），不重复注入
        external_names = set(self._external)
        base = [spec for spec in self._internal_specs if spec.name not in external_names]
        return base + [item.spec for item in self._external.values()]

    def fns(self) -> dict[str, Any]:
        merged = dict(self._internal_fns)
        for name, item in self._external.items():
            merged[name] = item.fn
        return merged

    def get_fn(self, name: str) -> Any | None:
        item = self._external.get(name)
        if item is not None:
            return item.fn
        return self._internal_fns.get(name)

    def get_loaded(self, name: str) -> LoadedExternalTool | None:
        return self._external.get(name)

    def get_spec(self, name: str) -> ToolSpec | None:
        item = self._external.get(name)
        if item is not None:
            return item.spec
        for spec in self._internal_specs:
            if spec.name == name:
                return spec
        return None

    def get_metadata(self, name: str) -> ToolMetadata | None:
        item = self._external.get(name)
        if item is not None:
            return item.meta
        return None

    def is_external(self, name: str) -> bool:
        return name in self._external

    def resolve_name(self, raw_name: str) -> str:
        name = str(raw_name or "").strip()
        known = set(self._internal_fns) | set(self._external)
        if name in known:
            return name
        if self._wire_cache is None:
            self._wire_cache = {wire_name(item): item for item in known}
        return self._wire_cache.get(name, name)

    @property
    def external_count(self) -> int:
        return len(self._external)

    @property
    def external_chars(self) -> int:
        return sum(item.chars for item in self._external.values())

    @property
    def external_tokens(self) -> int:
        return sum(item.tokens_est for item in self._external.values())

    def tool_stats(self) -> tuple[int, int, int, int]:
        specs = self.specs()
        chars = 0
        tokens = 0
        for spec in specs:
            c, t = schema_size(spec)
            chars += c
            tokens += t
        discovered = len(self._internal_specs) + max(
            self.discovered_candidates_count, self.external_count,
        )
        return max(discovered, len(specs)), len(specs), chars, tokens

    def report_metrics(self) -> None:
        metrics = current_metrics()
        if metrics is None:
            return
        discovered, injected, chars, tokens = self.tool_stats()
        metrics.set_tool_schema_stats(
            discovered=discovered,
            injected=injected,
            chars=chars,
            tokens_est=tokens,
        )

    def clear(self) -> None:
        """Run 结束清理 Active Tools（成功/失败/取消/中断均执行）。"""
        self._external.clear()
        self._by_id.clear()
        self._wire_cache = None

    # ------------------------------------------------------------ 元工具
    def add_meta_tools(self) -> None:
        if not self.provider.has_external_sources or not dynamic_discovery_enabled():
            return
        guard_denied = False
        for spec in (tool_discover_spec(), tool_load_spec()):
            denied = False
            guard = self.policy.guard
            if guard is not None:
                try:
                    denied = bool(
                        guard.is_denied(
                            self.policy.employee_id,
                            spec.name,
                            rules=self.policy.acl_rules,
                        )
                    )
                except TypeError:
                    denied = bool(guard.is_denied(self.policy.employee_id, spec.name))
                except Exception:  # noqa: BLE001
                    denied = True
            if denied:
                self.provider.note_not_injected(spec.name, "permission")
                guard_denied = True
                continue
            if spec.name in self._internal_fns:
                continue
            self._internal_specs.append(spec)
            if spec.name == TOOL_DISCOVER_NAME:
                self._internal_fns[spec.name] = self._make_discover_fn()
            else:
                self._internal_fns[spec.name] = self._make_load_fn()
        try:
            registry = get_tool_registry()
            registry.sync_internal_specs(
                [spec for spec in self._internal_specs if spec.name in (TOOL_DISCOVER_NAME, TOOL_LOAD_NAME)]
            )
        except Exception:  # noqa: BLE001
            pass
        if guard_denied:
            self._wire_cache = None
        self._wire_cache = None

    def _make_discover_fn(self) -> Callable[..., Any]:
        async def _discover(tc: Any) -> Any:
            args = dict(getattr(tc, "args", {}) or {})
            return await self.discover_tools(
                query=str(args.get("query") or ""),
                provider=str(args.get("provider") or "") or None,
                category=str(args.get("category") or "") or None,
            )

        return _discover

    def _make_load_fn(self) -> Callable[..., Any]:
        async def _load(tc: Any) -> Any:
            args = dict(getattr(tc, "args", {}) or {})
            return await self.load_tool(
                tool_id=str(args.get("tool_id") or "").strip() or None,
                query=str(args.get("query") or "").strip() or None,
            )

        return _load

    # ------------------------------------------------------------ 自动发现
    async def auto_inject(
        self,
        query: str,
        *,
        explicit_names: set[str] | None = None,
    ) -> None:
        started = mono_now_ms()
        explicit = set(explicit_names or set())
        # 恢复中断重放时显式恢复待定工具，不经相关性排序
        for name in sorted(explicit):
            meta = self.provider.get_any_meta(name)
            if meta is None:
                continue
            if meta.tool_name in self._external:
                continue
            await self._materialize_and_add(meta, source="explicit")
        visible = self.provider.metadata(refresh_acl=False)
        if dynamic_discovery_enabled():
            candidates = self.adapter.discover(
                query=str(query or ""), tools=visible, top_k=discover_top_k(),
            )
        else:
            # 安全白名单回退：只加载用户消息中显式点名的工具（仍过权限与预算）
            text = str(query or "").lower()
            candidates = [
                DiscoveryCandidate(meta=meta, score=100, reason="explicit_query")
                for meta in visible
                if meta.tool_name.lower() in text or meta.tool_id.lower() in text
            ][:discover_top_k()]
        self.discovered_candidates_count = max(
            self.discovered_candidates_count, len(candidates),
        )
        for candidate in candidates:
            if candidate.meta.tool_name in self._external:
                continue
            await self._materialize_and_add(candidate.meta, source="auto")
        metrics_add_timing("tool_discovery_duration", mono_now_ms() - started)
        self.report_metrics()

    async def _materialize_and_add(
        self, meta: ToolMetadata, *, source: str,
    ) -> tuple[bool, str]:
        try:
            item = await self.provider.materialize(meta)
        except ToolMaterializeError as exc:
            self.provider.note_not_injected(meta.tool_name, exc.code)
            if exc.code == "permission":
                self.policy.record_acl_denied(meta)
            return False, exc.code
        ok, reason = self._try_add(item)
        return ok, reason

    def _try_add(self, item: LoadedExternalTool) -> tuple[bool, str]:
        if item.tool_name in self._external or item.tool_id in self._by_id:
            return False, "already_loaded"
        allowed, reason = self.injection_policy.check_add(
            count=self.external_count,
            chars=self.external_chars,
            tokens=self.external_tokens,
            new_chars=item.chars,
            new_tokens=item.tokens_est,
        )
        if not allowed:
            self.provider.note_not_injected(item.tool_name, reason)
            return False, reason
        self._external[item.tool_name] = item
        self._by_id[item.tool_id] = item
        self._wire_cache = None
        return True, ""

    # ------------------------------------------------------------ 元工具实现
    def _tool_public_info(self, meta: ToolMetadata, *, loaded: bool = False) -> dict[str, Any]:
        info: dict[str, Any] = {
            "tool_id": meta.tool_id,
            "tool_name": meta.tool_name,
            "provider": meta.provider,
            "connector_id": meta.connector_id,
            "category": meta.tool_category,
            "capability": meta.capability,
            "description": (meta.description or "")[:400],
            "read_only": meta.read_only,
            "requires_confirmation": meta.requires_confirmation,
        }
        if loaded:
            info["loaded"] = True
        return info

    async def discover_tools(
        self,
        *,
        query: str,
        provider: str | None = None,
        category: str | None = None,
    ) -> dict[str, Any]:
        started = mono_now_ms()
        metrics_inc("tool_discover_calls")
        visible = self.provider.metadata(
            refresh_acl=True, provider=provider, category=category,
        )
        candidates: list[DiscoveryCandidate] = self.adapter.discover(
            query=str(query or ""),
            tools=visible,
            provider=provider,
            category=category,
            top_k=discover_top_k(),
        )
        self.discovered_candidates_count = max(
            self.discovered_candidates_count, len(candidates),
        )
        loaded_names = set(self._external)
        tools = [
            self._tool_public_info(
                candidate.meta,
                loaded=candidate.meta.tool_name in loaded_names,
            )
            for candidate in candidates
        ]
        metrics_add_timing("tool_discovery_duration", mono_now_ms() - started)
        return {
            "ok": True,
            "tools": tools,
            "total": len(tools),
            "total_available": len(visible),
            "note": "轻量目录结果，不含完整参数 Schema；选定后调用 tool.load 加载",
        }

    async def load_tool(
        self,
        *,
        tool_id: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        started = mono_now_ms()
        metrics_inc("tool_load_calls")
        try:
            return await self._load_tool_inner(tool_id=tool_id, query=query)
        finally:
            metrics_add_timing("tool_injection_duration", mono_now_ms() - started)
            self.report_metrics()

    async def _load_tool_inner(
        self,
        *,
        tool_id: str | None,
        query: str | None,
    ) -> dict[str, Any]:
        if not tool_id and not query:
            return standard_error("invalid_request", "需要提供 tool_id 或 query")
        if tool_id:
            loaded = self._by_id.get(tool_id) or self._external.get(tool_id)
            if loaded is not None:
                return {
                    "ok": True,
                    "already_loaded": True,
                    "tool": self._tool_public_info(loaded.meta, loaded=True),
                }
        visible = self.provider.metadata(refresh_acl=True)
        meta: ToolMetadata | None = None
        if tool_id:
            meta = self.provider.get_any_meta(tool_id)
            if meta is None:
                return standard_error("not_found", f"工具不存在或未配置: {tool_id}")
            if meta.tool_name in self._external:
                loaded = self._external[meta.tool_name]
                return {
                    "ok": True,
                    "already_loaded": True,
                    "tool": self._tool_public_info(loaded.meta, loaded=True),
                }
            if all(item.tool_id != meta.tool_id for item in visible):
                decision = self.policy.check_tool(
                    meta, connector_enabled=True, connection_status="connected", include_acl=True,
                )
                if not decision.allowed and decision.reason == "permission":
                    self.provider.note_not_injected(meta.tool_name, "permission")
                    self.policy.record_acl_denied(meta)
                    return standard_error(
                        "permission_denied", decision.detail or "未获授权",
                    )
                if not decision.allowed:
                    self.provider.note_not_injected(
                        meta.tool_name, decision.reason or "connector_unavailable",
                    )
                    return standard_error(
                        "connector_unavailable", decision.detail or "连接器不可用",
                    )
        else:
            candidates = self.adapter.discover(
                query=str(query or ""), tools=visible, top_k=1,
            )
            if not candidates:
                return standard_error("not_found", "未找到匹配的工具候选")
            meta = candidates[0].meta
            if meta.tool_name in self._external:
                loaded = self._external[meta.tool_name]
                return {
                    "ok": True,
                    "already_loaded": True,
                    "tool": self._tool_public_info(loaded.meta, loaded=True),
                }
        if meta is None:
            return standard_error("not_found", "未找到匹配的工具")
        try:
            item = await self.provider.materialize(meta)
        except ToolMaterializeError as exc:
            self.provider.note_not_injected(meta.tool_name, exc.code)
            if exc.code == "permission":
                self.policy.record_acl_denied(meta)
                return standard_error("permission_denied", exc.detail or "未获授权")
            return standard_error("connector_unavailable", exc.detail or "连接器不可用")
        ok, reason = self._try_add(item)
        if not ok:
            if reason == "already_loaded":
                loaded = self._external.get(item.tool_name) or self._by_id.get(item.tool_id)
                return {
                    "ok": True,
                    "already_loaded": True,
                    "tool": self._tool_public_info(
                        loaded.meta if loaded else item.meta, loaded=True,
                    ),
                }
            messages = {
                "inject_max": "外部工具注入数量已达上限（CQ_TOOL_INJECT_MAX），无法继续加载",
                "budget_token": "外部工具 Schema Token 预算不足（CQ_TOOL_SCHEMA_TOKEN_BUDGET）",
                "budget_char_cap": "外部工具 Schema 累计字符超过硬上限（CQ_TOOL_SCHEMA_CHAR_HARD_CAP）",
            }
            return standard_error(reason, messages.get(reason, "当前预算无法加载该工具"))
        return {
            "ok": True,
            "tool": self._tool_public_info(item.meta, loaded=True),
        }
