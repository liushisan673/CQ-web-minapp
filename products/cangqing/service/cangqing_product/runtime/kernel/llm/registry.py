"""模型注册表：控制台自研模型配置优先，环境变量仅作启动兜底。

- 默认（``CQ_LLM_PROVIDER`` 为空 / ``db`` / ``auto``）：读 ``llm_provider``
  表的默认供应商与默认模型（控制台「模型管理」维护）。
- ``mock``：开发自测。
- ``openai_compatible``：纯环境变量兜底（不读数据库）。
- ``nanobot``：旧环境变量名，不再读取 nanobot config；按数据库/环境变量兜底，
  仅用于兼容旧启动脚本，后续废弃。

模型配置不写入代码；API Key 加密在 llm_provider 表，运行时按需解密。
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable

from cangqing_product.runtime.kernel.llm.base import ChatModel

#: provider 名 → 工厂（返回 ChatModel 协议实现）
_FACTORIES: dict[str, Callable[[], ChatModel]] = {}

#: 默认模型配置进程内缓存（按 db URL + 租户；配置变更主动失效 + TTL 兜底）
_MODEL_CONFIG_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}
MODEL_CONFIG_CACHE_TTL_ENV = "CQ_MODEL_CONFIG_CACHE_TTL_SECONDS"
DEFAULT_MODEL_CONFIG_CACHE_TTL = 60.0
MODEL_CONFIG_CACHE_ENABLED_ENV = "CQ_MODEL_CONFIG_CACHE_ENABLED"


def _model_config_cache_enabled() -> bool:
    raw = str(os.environ.get(MODEL_CONFIG_CACHE_ENABLED_ENV, "1") or "").strip().lower()
    return raw not in ("0", "false", "off", "no")


def _model_config_cache_ttl() -> float:
    raw = str(os.environ.get(MODEL_CONFIG_CACHE_TTL_ENV, "") or "").strip()
    if not raw:
        return DEFAULT_MODEL_CONFIG_CACHE_TTL
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_MODEL_CONFIG_CACHE_TTL


def invalidate_model_config_cache(
    tenant_id: str | None = None, *, db_url: str | None = None,
) -> None:
    """配置变更/删除/切换默认后主动失效；不传参数清空全部。"""
    if tenant_id is None and db_url is None:
        _MODEL_CONFIG_CACHE.clear()
        return
    for key in list(_MODEL_CONFIG_CACHE):
        if db_url is not None and key[0] != str(db_url):
            continue
        if tenant_id is not None and key[1] != str(tenant_id):
            continue
        _MODEL_CONFIG_CACHE.pop(key, None)


def reset_model_config_cache() -> None:
    _MODEL_CONFIG_CACHE.clear()


class ModelNotConfigured(RuntimeError):
    """没有可用的默认模型（控制台未配置，环境变量也未兜底）。"""


def register_model_factory(provider: str, factory: Callable[[], ChatModel]) -> None:
    """登记模型工厂（渠道/扩展用；同名覆盖，后注册者生效）。"""
    _FACTORIES[provider] = factory


def _register_builtin() -> None:
    from cangqing_product.runtime.kernel.llm.mock import MockChatModel

    _FACTORIES.setdefault("mock", MockChatModel)

    def _openai_compatible() -> "ChatModel":
        from cangqing_product.runtime.kernel.llm.openai_compatible import OpenAICompatibleModel

        return OpenAICompatibleModel()

    _FACTORIES.setdefault("openai_compatible", _openai_compatible)


def current_provider() -> str:
    """当前 provider 标识（状态/留痕用；DB 模式返回 database）。"""
    value = os.environ.get("CQ_LLM_PROVIDER", "").strip().lower()
    if value in ("", "db", "auto"):
        return "database"
    return value


def _from_env() -> ChatModel | None:
    if not (os.environ.get("CQ_LLM_BASE_URL") and os.environ.get("CQ_LLM_MODEL")):
        return None
    from cangqing_product.runtime.kernel.llm.openai_compatible import OpenAICompatibleModel

    return OpenAICompatibleModel(provider_label="env:openai_compatible")


def _load_database_model_config(db: Any, tenant_id: str) -> dict[str, Any] | None:
    from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

    try:
        store = ModelConfigStore(db, tenant_id=tenant_id)
        provider = store.default_provider()
        if provider is None or not provider.default_model:
            return None
        key = store.decrypt_key(provider.id)
    except ModelProviderError:
        raise
    except Exception:  # noqa: BLE001 - 库未初始化/不可用时走环境变量兜底
        return None
    extra = provider.extra or {}
    return {
        "base_url": provider.base_url,
        "api_key": key or "EMPTY",
        "model": provider.default_model,
        "provider_label": provider.name,
        "temperature": float(extra["temperature"]) if extra.get("temperature") is not None else None,
        "max_tokens": int(extra["max_tokens"]) if extra.get("max_tokens") is not None else None,
    }


def _resolve_database_model_config(
    db: Any | None = None, tenant_id: str | None = None,
) -> dict[str, Any] | None:
    from cangqing_product.runtime.storage.db import Database
    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    handle = db if db is not None else Database()
    tenant = normalize_tenant_id(
        tenant_id if tenant_id is not None else getattr(handle, "tenant_id", None)
    )
    url = str(getattr(handle, "url", "") or "")
    key = (url, tenant)
    enabled = _model_config_cache_enabled()
    ttl = _model_config_cache_ttl()
    now = time.monotonic()
    if enabled:
        cached = _MODEL_CONFIG_CACHE.get(key)
        if cached is not None and ttl > 0 and (now - cached[0]) < ttl:
            value = cached[1]
            return dict(value) if value is not None else None
    config = _load_database_model_config(handle, tenant)
    if enabled and ttl > 0:
        _MODEL_CONFIG_CACHE[key] = (now, dict(config) if config is not None else None)
    return dict(config) if config is not None else None


def _from_database(db: Any | None = None, tenant_id: str | None = None) -> ChatModel | None:
    from cangqing_product.runtime.kernel.llm.model_store import ModelProviderError

    try:
        config = _resolve_database_model_config(db=db, tenant_id=tenant_id)
    except ModelProviderError:
        raise
    except Exception:  # noqa: BLE001 - 库未初始化/不可用时走环境变量兜底
        return None
    if config is None:
        return None
    from cangqing_product.runtime.kernel.llm.openai_compatible import OpenAICompatibleModel

    return OpenAICompatibleModel(**config)


def get_model(db: Any | None = None, tenant_id: str | None = None) -> ChatModel:
    """按“当前租户控制台默认模型 → 环境变量兜底 → 报错”的顺序装配。

    W4/B5-2：主链路已绑定计费上下文时统一包 ``MeteredModel``（幂等包装），
    ``off`` 或系统内部调用不包装；不改变 ``ChatModel`` 公共协议。
    """
    from cangqing_product.billing_metering import meter_model

    return meter_model(_get_model_raw(db=db, tenant_id=tenant_id))


def _get_model_raw(db: Any | None = None, tenant_id: str | None = None) -> ChatModel:
    """按“当前租户控制台默认模型 → 环境变量兜底 → 报错”的顺序装配。"""
    _register_builtin()
    provider = current_provider()

    if provider == "mock":
        return _FACTORIES["mock"]()
    if provider == "openai_compatible":
        model = _from_env()
        if model is None:
            raise ModelNotConfigured(
                "CQ_LLM_PROVIDER=openai_compatible 时需要 CQ_LLM_BASE_URL/CQ_LLM_MODEL"
            )
        return model
    if provider in ("database", "nanobot"):
        model = _from_database(db=db, tenant_id=tenant_id)
        if model is not None:
            return model
        model = _from_env()
        if model is not None:
            return model
        raise ModelNotConfigured(
            "未配置默认模型：请到控制台「模型管理」添加厂商/私有端点并设为默认"
        )

    factory = _FACTORIES.get(provider)
    if factory is None:
        raise ValueError(
            f"未知 CQ_LLM_PROVIDER: {provider!r}（已注册: {sorted(_FACTORIES)}）"
        )
    return factory()
