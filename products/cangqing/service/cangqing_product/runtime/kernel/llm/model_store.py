"""苍擎自研模型配置（厂商模板 / 动态模型 / 通用协议 / 私有端点）。

设计原则（对用户 2026-11-30 纠正的落地）：
- **不读取、不依赖 nanobot 的 config.json**；nanobot 只作为交互参考。
- 厂商模板只是“新建表单的默认值”，不是硬编码白名单；可改 base_url / 模型。
- OpenAI 兼容协议是通用主路径：DeepSeek / OpenAI / Moonshot / 智谱 / 百炼 /
  硅基流动 / Ollama / vLLM / 私有网关都走同一套 ``/chat/completions``。
- API Key 用 ``CredentialCipher`` AES-GCM 加密落库，接口只回 ``api_key_set``。
- 模型列表优先动态拉取厂商 ``/models``；拉不到时可手工维护。
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load

DEFAULT_PROTOCOL = "openai_compatible"


class ModelProviderError(Exception):
    """模型配置/连接错误（API 转 400 给控制台，不把密钥写进日志）。"""


#: 厂商模板：只用于“新建供应商”表单的默认值；用户可改。
PROVIDER_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://api.deepseek.com",
        "models": ["deepseek-chat", "deepseek-reasoner", "deepseek-flash"],
        "description": "DeepSeek 官方 API；OpenAI 兼容协议。",
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-4o-mini", "gpt-4o"],
        "description": "OpenAI 官方 API。",
    },
    {
        "id": "moonshot",
        "name": "Moonshot / Kimi",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://api.moonshot.cn/v1",
        "models": ["moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0711-preview"],
        "description": "月之暗面 Kimi，OpenAI 兼容协议。",
    },
    {
        "id": "zhipu",
        "name": "智谱 GLM",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-4-flash", "glm-4-plus"],
        "description": "智谱开放平台，OpenAI 兼容协议。",
    },
    {
        "id": "dashscope",
        "name": "阿里云百炼 / 通义千问",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-plus", "qwen-max", "qwen-turbo"],
        "description": "阿里云百炼 OpenAI 兼容模式。",
    },
    {
        "id": "siliconflow",
        "name": "硅基流动",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://api.siliconflow.cn/v1",
        "models": ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct"],
        "description": "硅基流动模型广场，OpenAI 兼容协议。",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://openrouter.ai/api/v1",
        "models": ["openai/gpt-4o-mini", "anthropic/claude-3.5-sonnet", "deepseek/deepseek-chat"],
        "description": "OpenRouter 聚合网关，一个 Key 调多家模型。",
    },
    {
        "id": "xai",
        "name": "xAI Grok",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://api.x.ai/v1",
        "models": ["grok-2-latest", "grok-beta"],
        "description": "xAI Grok，OpenAI 兼容协议。",
    },
    {
        "id": "groq",
        "name": "Groq",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://api.groq.com/openai/v1",
        "models": ["llama-3.3-70b-versatile", "mixtral-8x7b-32768"],
        "description": "Groq 高速推理，OpenAI 兼容协议。",
    },
    {
        "id": "mistral",
        "name": "Mistral",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "https://api.mistral.ai/v1",
        "models": ["mistral-large-latest", "mistral-small-latest"],
        "description": "Mistral 官方 API，OpenAI 兼容协议。",
    },
    {
        "id": "ollama",
        "name": "Ollama（私有）",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "http://localhost:11434/v1",
        "models": ["qwen2.5:14b", "llama3.1:8b"],
        "description": "内网 Ollama；模型列表可走 /api/tags 动态拉取。",
    },
    {
        "id": "vllm",
        "name": "vLLM / 私有 OpenAI 兼容",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "http://localhost:8000/v1",
        "models": [],
        "description": "客户内网 vLLM、SGLang、LM Studio 等 OpenAI 兼容端点。",
    },
    {
        "id": "lmstudio",
        "name": "LM Studio（私有）",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "http://localhost:1234/v1",
        "models": [],
        "description": "LM Studio 本地 OpenAI 兼容服务。",
    },
    {
        "id": "custom",
        "name": "自定义 / 私有模型",
        "protocol": DEFAULT_PROTOCOL,
        "base_url": "",
        "models": [],
        "description": "任意 OpenAI 兼容网关；base_url 由客户填写。",
    },
]

# 兼容旧模板：未标 category 的默认归入云厂商；私有端点单独分组。
for _template in PROVIDER_TEMPLATES:
    if _template["id"] in ("ollama", "vllm", "lmstudio"):
        _template.setdefault("category", "private")
    elif _template["id"] == "custom":
        _template.setdefault("category", "custom")
    else:
        _template.setdefault("category", "cloud")


def template_by_id(template_id: str) -> dict[str, Any] | None:
    return next((t for t in PROVIDER_TEMPLATES if t["id"] == template_id), None)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        name = str(item).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


@dataclass
class ModelProvider:
    id: str
    name: str
    template_id: str
    protocol: str
    base_url: str
    api_key: str | None = None
    models: list[str] = field(default_factory=list)
    default_model: str | None = None
    enabled: bool = True
    is_default: bool = False
    extra: dict[str, Any] = field(default_factory=dict)
    created_at: Any = None
    updated_at: Any = None

    def public(self) -> dict[str, Any]:
        disabled = self.extra.get("disabled_models") if isinstance(self.extra, dict) else None
        return {
            "id": self.id,
            "name": self.name,
            "template_id": self.template_id,
            "protocol": self.protocol,
            "base_url": self.base_url,
            "api_key_set": bool(self.api_key),
            "models": self.models,
            "disabled_models": [str(x) for x in disabled] if isinstance(disabled, list) else [],
            "default_model": self.default_model,
            "enabled": self.enabled,
            "is_default": self.is_default,
            "created_at": str(self.created_at) if self.created_at is not None else None,
            "updated_at": str(self.updated_at) if self.updated_at is not None else None,
        }


class ModelConfigStore:
    """llm_provider 表的读写 + 连接测试 + 动态模型缓存。"""

    def __init__(self, db: Database, cipher=None, tenant_id: str | None = None) -> None:
        from cangqing_product.runtime.storage.tenant import normalize_tenant_id

        self.db = db
        self.tenant_id = normalize_tenant_id(
            tenant_id if tenant_id is not None else db.tenant_id
        )
        self._cipher = cipher

    @property
    def cipher(self):
        if self._cipher is None:
            from cangqing_product.runtime.channels.config import CredentialCipher

            self._cipher = CredentialCipher()
        return self._cipher

    def _invalidate_model_cache(self) -> None:
        try:
            from cangqing_product.runtime.kernel.llm.registry import (
                invalidate_model_config_cache,
            )

            invalidate_model_config_cache(
                self.tenant_id, db_url=str(getattr(self.db, "url", "") or ""),
            )
        except Exception:  # noqa: BLE001 - 缓存失效失败由 TTL 兜底
            pass

    # ------------------------------------------------------------------ rows
    @staticmethod
    def _row(r: tuple) -> ModelProvider:
        return ModelProvider(
            id=str(r[0]),
            name=str(r[1]),
            template_id=str(r[2]),
            protocol=str(r[3]),
            base_url=str(r[4]),
            api_key=None,  # 这里只做展示/选择；解密走 decrypt_key
            models=[str(x) for x in (json_load(r[6], []) or [])],
            default_model=r[7],
            enabled=bool(r[8]),
            is_default=bool(r[9]),
            extra=json_load(r[10], {}) or {},
            created_at=r[11],
            updated_at=r[12],
        )

    def list(self) -> list[ModelProvider]:
        rows = self.db.query(
            "SELECT id, name, template_id, protocol, base_url, api_key_cipher, "
            "models_json, default_model, enabled, is_default, extra_json, "
            "created_at, updated_at FROM llm_provider WHERE tenant_id = ? "
            "ORDER BY is_default DESC, created_at ASC, id ASC",
            (self.tenant_id,),
        )
        providers = [self._row(r) for r in rows]
        # 解密只用于 api_key_set，不回明文
        for p in providers:
            p.api_key = self.decrypt_key(p.id)
        return providers

    def get(self, provider_id: str) -> ModelProvider | None:
        rows = self.db.query(
            "SELECT id, name, template_id, protocol, base_url, api_key_cipher, "
            "models_json, default_model, enabled, is_default, extra_json, "
            "created_at, updated_at FROM llm_provider WHERE id = ? AND tenant_id = ?",
            (provider_id, self.tenant_id),
        )
        if not rows:
            return None
        p = self._row(rows[0])
        p.api_key = self.decrypt_key(p.id)
        return p

    def default_provider(self) -> ModelProvider | None:
        rows = self.db.query(
            "SELECT id, name, template_id, protocol, base_url, api_key_cipher, "
            "models_json, default_model, enabled, is_default, extra_json, "
            "created_at, updated_at FROM llm_provider "
            "WHERE tenant_id = ? AND enabled = ? "
            "ORDER BY is_default DESC, created_at ASC, id ASC LIMIT 1",
            (self.tenant_id, True),
        )
        if not rows:
            return None
        p = self._row(rows[0])
        p.api_key = self.decrypt_key(p.id)
        return p

    def decrypt_key(self, provider_id: str) -> str | None:
        rows = self.db.query(
            "SELECT api_key_cipher FROM llm_provider WHERE id = ? AND tenant_id = ?",
            (provider_id, self.tenant_id),
        )
        if not rows or not rows[0][0]:
            return None
        try:
            payload = self.cipher.unseal(str(rows[0][0]))
        except Exception:
            raise ModelProviderError("API Key 解密失败（主密钥变更或密文损坏）")
        key = payload.get("api_key")
        return str(key) if key else None

    # --------------------------------------------------------------- mutation
    def create(
        self,
        *,
        name: str,
        template_id: str,
        base_url: str,
        api_key: str | None = None,
        models: list[str] | None = None,
        default_model: str | None = None,
        protocol: str = DEFAULT_PROTOCOL,
        enabled: bool = True,
    ) -> ModelProvider:
        name = name.strip()
        base_url = base_url.strip().rstrip("/")
        if not name:
            raise ModelProviderError("供应商名称不能为空")
        if not base_url.startswith(("http://", "https://")):
            raise ModelProviderError("Base URL 必须以 http:// 或 https:// 开头")
        if protocol != DEFAULT_PROTOCOL:
            raise ModelProviderError(f"暂只支持 {DEFAULT_PROTOCOL} 协议")
        template = template_by_id(template_id)
        template_models = list((template or {}).get("models") or [])
        model_list = _dedupe(list(models or template_models))
        if default_model and default_model not in model_list:
            model_list.insert(0, default_model)
        provider_id = uuid.uuid4().hex[:12]
        is_default = self.db.query(
            "SELECT COUNT(*) FROM llm_provider WHERE tenant_id = ?",
            (self.tenant_id,),
        )[0][0] == 0
        cipher_text = (
            self.cipher.seal({"api_key": api_key})
            if api_key is not None and api_key != ""
            else None
        )
        now = _now()
        self.db.execute(
            "INSERT INTO llm_provider (id, name, template_id, protocol, base_url, "
            "api_key_cipher, models_json, default_model, enabled, is_default, "
            "extra_json, created_at, updated_at, tenant_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                provider_id,
                name,
                template_id,
                protocol,
                base_url,
                cipher_text,
                json.dumps(model_list, ensure_ascii=False),
                default_model or (model_list[0] if model_list else None),
                bool(enabled),
                bool(is_default),
                "{}",
                now,
                now,
                self.tenant_id,
            ),
        )
        result = self.get(provider_id)
        assert result is not None
        self._invalidate_model_cache()
        return result

    def update(
        self,
        provider_id: str,
        *,
        name: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        models: list[str] | None = None,
        default_model: str | None = None,
        enabled: bool | None = None,
    ) -> ModelProvider:
        current = self.get(provider_id)
        if current is None:
            raise ModelProviderError("模型供应商不存在")
        fields: dict[str, Any] = {}
        if name is not None:
            if not name.strip():
                raise ModelProviderError("供应商名称不能为空")
            fields["name"] = name.strip()
        if base_url is not None:
            base = base_url.strip().rstrip("/")
            if not base.startswith(("http://", "https://")):
                raise ModelProviderError("Base URL 必须以 http:// 或 https:// 开头")
            fields["base_url"] = base
        if models is not None:
            fields["models_json"] = json.dumps(_dedupe(models), ensure_ascii=False)
        if default_model is not None:
            fields["default_model"] = default_model
        if enabled is not None:
            fields["enabled"] = bool(enabled)
            if not enabled and current.is_default:
                fields["is_default"] = False
        if api_key is not None:
            fields["api_key_cipher"] = (
                self.cipher.seal({"api_key": api_key}) if api_key != "" else None
            )
        if not fields:
            return current
        fields["updated_at"] = _now()
        sets = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(
            f"UPDATE llm_provider SET {sets} WHERE id = ? AND tenant_id = ?",
            (*fields.values(), provider_id, self.tenant_id),
        )
        result = self.get(provider_id)
        assert result is not None
        self._invalidate_model_cache()
        return result

    def delete(self, provider_id: str) -> None:
        current = self.get(provider_id)
        if current is None:
            raise ModelProviderError("模型供应商不存在")
        self.db.execute(
            "DELETE FROM llm_provider WHERE id = ? AND tenant_id = ?",
            (provider_id, self.tenant_id),
        )
        if current.is_default:
            # 不调用 list()（会解密每个 Key）；只取 id 选下一个默认
            rows = self.db.query(
                "SELECT id FROM llm_provider WHERE tenant_id = ? AND enabled = ? "
                "ORDER BY created_at ASC, id ASC LIMIT 1",
                (self.tenant_id, True),
            )
            if rows:
                self.set_default(str(rows[0][0]))
        self._invalidate_model_cache()

    def disabled_models(self, provider_id: str) -> list[str]:
        provider = self.get(provider_id)
        if provider is None:
            return []
        extra = provider.extra if isinstance(provider.extra, dict) else {}
        raw = extra.get("disabled_models")
        return [str(x) for x in raw] if isinstance(raw, list) else []

    def set_model_enabled(self, provider_id: str, model: str, enabled: bool) -> ModelProvider:
        """模型启停（复用 llm_provider.extra_json.disabled_models，不新建模型表）。"""
        current = self.get(provider_id)
        if current is None:
            raise ModelProviderError("模型供应商不存在")
        name = str(model or "").strip()
        if not name or name not in current.models:
            raise ModelProviderError("模型不在该供应商列表中")
        disabled = self.disabled_models(provider_id)
        if not enabled and name == (current.default_model or ""):
            raise ModelProviderError("当前默认模型不可停用，请先切换默认模型")
        if enabled:
            disabled = [item for item in disabled if item != name]
        elif name not in disabled:
            disabled.append(name)
        extra = dict(current.extra) if isinstance(current.extra, dict) else {}
        extra["disabled_models"] = disabled
        self.db.execute(
            "UPDATE llm_provider SET extra_json = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (json.dumps(extra, ensure_ascii=False), _now(), provider_id, self.tenant_id),
        )
        result = self.get(provider_id)
        assert result is not None
        self._invalidate_model_cache()
        return result

    def set_default(self, provider_id: str, model: str | None = None) -> ModelProvider:
        current = self.get(provider_id)
        if current is None:
            raise ModelProviderError("模型供应商不存在")
        if not current.enabled:
            raise ModelProviderError("停用的供应商不能设为默认")
        chosen = model or current.default_model or (current.models[0] if current.models else None)
        if not chosen:
            raise ModelProviderError("请先选择/填写默认模型")
        if chosen not in current.models:
            self.update(provider_id, models=[chosen, *current.models], default_model=chosen)
        else:
            self.update(provider_id, default_model=chosen)
        self.db.execute(
            "UPDATE llm_provider SET is_default = ? "
            "WHERE tenant_id = ? AND id <> ?",
            (False, self.tenant_id, provider_id),
        )
        self.db.execute(
            "UPDATE llm_provider SET is_default = ?, enabled = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (True, True, _now(), provider_id, self.tenant_id),
        )
        result = self.get(provider_id)
        assert result is not None
        self._invalidate_model_cache()
        return result

    def cache_models(self, provider_id: str, models: list[str], default_model: str | None = None) -> ModelProvider:
        current = self.get(provider_id)
        if current is None:
            raise ModelProviderError("模型供应商不存在")
        clean = _dedupe(models)
        chosen = default_model or current.default_model
        if not chosen or chosen not in clean:
            chosen = clean[0] if clean else chosen
        return self.update(provider_id, models=clean, default_model=chosen)

    # ---------------------------------------------------------------- network
    @staticmethod
    def _headers_for_key(api_key: str | None) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _headers(self, provider: ModelProvider) -> dict[str, str]:
        return self._headers_for_key(self.decrypt_key(provider.id))

    @staticmethod
    def _parse_models(data: Any) -> list[str]:
        if isinstance(data, dict):
            items = data.get("data") or data.get("models") or []
        elif isinstance(data, list):
            items = data
        else:
            items = []
        names: list[str] = []
        for item in items:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                value = item.get("id") or item.get("name") or item.get("model")
                if value:
                    names.append(str(value))
        return _dedupe(names)

    @classmethod
    def _fetch_model_names(
        cls, base_url: str, api_key: str | None, timeout: float = 20.0
    ) -> list[str]:
        import httpx

        base = base_url.strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise ModelProviderError("Base URL 必须以 http:// 或 https:// 开头")
        headers = cls._headers_for_key(api_key)
        errors: list[str] = []
        # 1) OpenAI 兼容 /models
        try:
            resp = httpx.get(f"{base}/models", headers=headers, timeout=timeout)
            if resp.status_code < 400:
                models = cls._parse_models(resp.json())
                if models:
                    return models
                errors.append(f"/models 返回空列表（HTTP {resp.status_code}）")
            else:
                errors.append(f"/models HTTP {resp.status_code}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"/models 连接失败: {type(e).__name__}")
        # 2) Ollama 原生 /api/tags
        try:
            root = base[:-3] if base.endswith("/v1") else base
            resp = httpx.get(f"{root}/api/tags", headers=headers, timeout=timeout)
            if resp.status_code < 400:
                models = cls._parse_models(resp.json())
                if models:
                    return models
                errors.append("/api/tags 返回空列表")
            else:
                errors.append(f"/api/tags HTTP {resp.status_code}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"/api/tags 连接失败: {type(e).__name__}")
        raise ModelProviderError("；".join(errors) or "无法拉取模型列表")

    def discover_models(
        self, base_url: str, api_key: str | None = None, timeout: float = 20.0
    ) -> list[str]:
        """不落库的实时发现（新建/编辑表单“获取模型”用）。"""
        return self._fetch_model_names(base_url, api_key, timeout=timeout)

    def fetch_models(self, provider_id: str, timeout: float = 20.0) -> list[str]:
        provider = self.get(provider_id)
        if provider is None:
            raise ModelProviderError("模型供应商不存在")
        models = self._fetch_model_names(
            provider.base_url,
            self.decrypt_key(provider.id),
            timeout=timeout,
        )
        self.cache_models(provider.id, models)
        return models

    def test_connection(self, provider_id: str, timeout: float = 20.0) -> dict[str, Any]:
        """先拉模型列表；端点不支持 /models 时用 1-token chat 兜底。"""
        provider = self.get(provider_id)
        if provider is None:
            raise ModelProviderError("模型供应商不存在")
        try:
            models = self.fetch_models(provider_id, timeout=timeout)
            return {"ok": True, "models": models, "message": f"连接成功，拉取 {len(models)} 个模型"}
        except ModelProviderError as model_error:
            if not provider.default_model:
                raise model_error
            import httpx

            payload = {
                "model": provider.default_model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
                "stream": False,
            }
            try:
                resp = httpx.post(
                    f"{provider.base_url.rstrip('/')}/chat/completions",
                    headers=self._headers(provider),
                    json=payload,
                    timeout=timeout,
                )
                if resp.status_code < 400:
                    return {"ok": True, "models": provider.models, "message": "连接成功（chat 探测）"}
                raise ModelProviderError(f"chat 探测 HTTP {resp.status_code}: {resp.text[:200]}")
            except ModelProviderError:
                raise
            except Exception as e:  # noqa: BLE001
                raise ModelProviderError(f"连接失败: {type(e).__name__}: {e}") from e
