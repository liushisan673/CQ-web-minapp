"""nanobot 同源模型接入（配置与接法对齐本地 nanobot，2026-11-29）。

背景
----
用户已有本地 nanobot（desktop/CLI）并在其中配置好模型。本模块**直接读取
nanobot 的 ``config.json``**，按 nanobot 的 ``agents.defaults`` /
``modelPresets`` / ``providers`` 结构解析连接参数，并使用与 nanobot 相同的
OpenAI SDK（``openai.AsyncOpenAI``）调用 chat completions。这样切换模型只需
在 nanobot 设置里改一次，cangqing 无需另建一套模型配置。

配置查找顺序（第一个存在的生效）
--------------------------------
1. ``CQ_NANOBOT_CONFIG`` 指定的文件；
2. ``CQ_NANOBOT_HOME`` / ``NANOBOT_HOME`` 下的 ``config.json``；
3. Windows：``%LOCALAPPDATA%\\com.nanobot.desktop\\config.json``；
4. ``~/.nanobot/config.json``（nanobot CLI 默认）；
5. ``~/.config/nanobot/config.json``、macOS Application Support。

解析规则（与 nanobot 的 Settings → Models 对齐）
------------------------------------------------
- 预设：``agents.defaults.modelPreset`` → ``modelPresets[name]``；
- 模型/供应商：预设的 ``model`` / ``provider``，缺省回落到 ``agents.defaults``；
- 供应商连接：``providers.<provider>.apiKey / apiBase / extraHeaders /
  extraBody / extraQuery``；``apiBase`` 缺省时用内置默认端点（deepseek 等）；
- 生成参数：``maxTokens`` / ``temperature`` / ``reasoningEffort``；
- 环境变量覆盖（容器/无 nanobot 配置时）：
  ``CQ_LLM_MODEL`` / ``CQ_LLM_BASE_URL`` / ``CQ_LLM_API_KEY`` /
  ``CQ_LLM_MAX_TOKENS`` / ``CQ_LLM_TEMPERATURE`` / ``CQ_LLM_REASONING_EFFORT`` /
  ``CQ_LLM_TIMEOUT``。

工具名映射（协议差异，内核无感知）
----------------------------------
DeepSeek 等 OpenAI 兼容端点要求 function name 匹配 ``^[a-zA-Z0-9_-]+$``，
而 cangqing 场景包工具名是点分形式（``crm.customer_search``）。本层出站
时映射为安全名（``crm_customer_search``），入站时还原；内核/留痕/ACL 仍
使用原点分名。

与 nanobot 的已知差异（M1 有意收敛）
------------------------------------
- nanobot 对 DeepSeek 官方端点默认走 Responses API；本层固定
  Chat Completions（工具调用兼容、实现简单）。配置/密钥/模型解析一致，
  未来按 ``preset.api`` 接入 Responses 不影响调用方。
- 不实现 nanobot 的 OAuth / 转录 / 图像生成等非 chat 能力。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall, ToolSpec

#: 供应商名归一化（nanobot 配置里 camelCase / 别名 → 规范名）
_PROVIDER_ALIASES = {
    "deepseek": "deepseek",
    "openai": "openai",
    "openrouter": "openrouter",
    "orcarouter": "orcarouter",
    "ollama": "ollama",
    "lmstudio": "lm_studio",
    "lm-studio": "lm_studio",
    "lm_studio": "lm_studio",
    "vllm": "vllm",
    "custom": "custom",
    "zhipu": "zhipu",
    "dashscope": "dashscope",
    "moonshot": "moonshot",
    "kimi": "moonshot",
    "siliconflow": "siliconflow",
    "groq": "groq",
    "mistral": "mistral",
    "gemini": "gemini",
    "azureopenai": "azure_openai",
    "azure-openai": "azure_openai",
    "azure_openai": "azure_openai",
    "minimax": "minimax",
    "stepfun": "stepfun",
    "volcengine": "volcengine",
    "qianfan": "qianfan",
}

#: 内置供应商默认端点（仅列 chat completions 常用的；apiBase 显式配置优先）
_DEFAULT_BASE_URLS = {
    "deepseek": "https://api.deepseek.com",
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "ollama": "http://localhost:11434/v1",
    "lm_studio": "http://localhost:1234/v1",
    "vllm": "http://localhost:8000/v1",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
    "dashscope": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "moonshot": "https://api.moonshot.cn/v1",
    "siliconflow": "https://api.siliconflow.cn/v1",
    "groq": "https://api.groq.com/openai/v1",
    "mistral": "https://api.mistral.ai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}

#: 供应商 API key 环境变量（nanobot registry 的 env_key 对应项）
_PROVIDER_ENV_KEYS = {
    "deepseek": "DEEPSEEK_API_KEY",
    "openai": "OPENAI_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "zhipu": "ZHIPU_API_KEY",
    "dashscope": "DASHSCOPE_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "siliconflow": "SILICONFLOW_API_KEY",
    "groq": "GROQ_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "minimax": "MINIMAX_API_KEY",
    "stepfun": "STEPFUN_API_KEY",
}

_ENV_REF_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_INVALID_TOOL_CHARS = re.compile(r"[^a-zA-Z0-9_-]")
_MAX_TOOL_NAME = 64


class NanobotConfigError(RuntimeError):
    """nanobot 配置缺失/无法解析（含搜过的路径，便于排查）。"""


class NanobotModelError(RuntimeError):
    """模型调用失败（配置正确但端点/网络/协议错误）。"""


@dataclass(frozen=True)
class NanobotSettings:
    """一次模型调用所需的连接参数（不含密钥明文输出）。"""

    model: str
    provider: str
    api_base: str
    api_key: str = field(repr=False)
    max_tokens: int = 8192
    temperature: float = 0.1
    reasoning_effort: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    extra_body: dict[str, Any] = field(default_factory=dict)
    extra_query: dict[str, str] = field(default_factory=dict)
    timeout: float = 120.0
    preset: str | None = None
    config_path: str | None = None

    def public_summary(self) -> dict[str, Any]:
        """可安全记录/展示的摘要（密钥只报是否已配置）。"""
        return {
            "provider": self.provider,
            "model": self.model,
            "api_base": self.api_base,
            "api_key_set": bool(self.api_key and self.api_key != "no-key"),
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "reasoning_effort": self.reasoning_effort,
            "preset": self.preset,
            "config_path": self.config_path,
        }


# ---------------------------------------------------------------- config path
def config_candidates() -> list[Path]:
    """按优先级返回候选 config.json（去重，不检查存在性）。"""
    raw: list[Path] = []
    explicit = os.environ.get("CQ_NANOBOT_CONFIG")
    if explicit:
        raw.append(Path(explicit).expanduser())
    for env_name in ("CQ_NANOBOT_HOME", "NANOBOT_HOME"):
        home = os.environ.get(env_name)
        if home:
            raw.append(Path(home).expanduser() / "config.json")
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        raw.append(Path(local_appdata) / "com.nanobot.desktop" / "config.json")
    appdata = os.environ.get("APPDATA")
    if appdata:
        raw.append(Path(appdata) / "nanobot" / "config.json")
    home_dir = Path.home()
    raw.append(home_dir / ".nanobot" / "config.json")
    raw.append(home_dir / ".config" / "nanobot" / "config.json")
    raw.append(
        home_dir / "Library" / "Application Support" / "com.nanobot.desktop" / "config.json"
    )
    seen: set[str] = set()
    out: list[Path] = []
    for p in raw:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def find_config_path(config_path: str | Path | None = None) -> Path:
    """定位 nanobot config.json；显式路径必须存在，自动查找取第一个存在的。"""
    if config_path is not None:
        p = Path(config_path).expanduser()
        if not p.is_file():
            raise NanobotConfigError(f"nanobot 配置不存在: {p}")
        return p
    for p in config_candidates():
        if p.is_file():
            return p
    searched = "\n  ".join(str(p) for p in config_candidates())
    raise NanobotConfigError(
        "未找到 nanobot config.json（可设 CQ_NANOBOT_CONFIG 指定路径）。已查找:\n  " + searched
    )


def load_nanobot_config(
    config_path: str | Path | None = None,
) -> tuple[dict[str, Any], Path]:
    """读取 nanobot config.json → (dict, 路径)。"""
    path = find_config_path(config_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise NanobotConfigError(f"读取 nanobot 配置失败: {path}: {e}") from e
    except json.JSONDecodeError as e:
        raise NanobotConfigError(f"nanobot 配置不是合法 JSON: {path}: {e}") from e
    if not isinstance(data, dict):
        raise NanobotConfigError(f"nanobot 配置顶层必须是对象: {path}")
    return data, path


# ------------------------------------------------------------------ settings
def _expand_env_refs(value: Any) -> Any:
    """展开 ``${VAR}``（nanobot 支持的环境变量引用）；缺失按空串处理。"""
    if isinstance(value, str):
        return _ENV_REF_PATTERN.sub(lambda m: os.environ.get(m.group(1), ""), value)
    return value


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _as_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _normalise_provider(name: str) -> str:
    key = (name or "").strip()
    return _PROVIDER_ALIASES.get(key.lower(), key)


def _provider_config(providers: dict[str, Any], provider: str) -> dict[str, Any]:
    """取 providers.<name>（兼容 camelCase 键名）。"""
    if provider in providers:
        return _as_dict(providers[provider])
    lowered = provider.lower()
    for key, value in providers.items():
        if key.lower() == lowered:
            return _as_dict(value)
    camel = {
        "lm_studio": "lmStudio",
        "azure_openai": "azureOpenai",
    }.get(provider)
    if camel and camel in providers:
        return _as_dict(providers[camel])
    return {}


def _infer_provider(model: str, providers: dict[str, Any]) -> str:
    """``provider=auto`` 时的推断（对齐 nanobot 的模型前缀/关键字思路）。"""
    low = model.lower()
    if "/" in low:
        prefix = _normalise_provider(low.split("/", 1)[0])
        if prefix in providers or prefix in _DEFAULT_BASE_URLS:
            return prefix
    if low.startswith(("deepseek",)):
        return "deepseek"
    if low.startswith(("gpt", "o1", "o3", "o4", "chatgpt")):
        return "openai"
    if "claude" in low:
        return "anthropic"
    for key, cfg in providers.items():
        if isinstance(cfg, dict) and _as_str(cfg.get("apiKey") or cfg.get("api_key")):
            return _normalise_provider(key)
    if "ollama" in providers:
        return "ollama"
    raise NanobotConfigError(
        f"无法从 model={model!r} 推断 provider（可在 nanobot 预设里显式指定 provider）"
    )


def _strip_provider_prefix(model: str, provider: str) -> str:
    prefix = f"{provider}/"
    if model.lower().startswith(prefix.lower()):
        return model[len(prefix):]
    return model


def resolve_settings(
    config: dict[str, Any],
    *,
    config_path: str | Path | None = None,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    reasoning_effort: str | None = None,
    timeout: float | None = None,
) -> NanobotSettings:
    """把 nanobot 配置解析为一次调用的连接参数（显式参数 > 环境变量 > 配置）。"""
    agents = _as_dict(config.get("agents"))
    defaults = _as_dict(agents.get("defaults"))
    presets = _as_dict(config.get("modelPresets") or config.get("model_presets"))
    preset_name = _as_str(defaults.get("modelPreset") or defaults.get("model_preset")) or None
    preset = _as_dict(presets.get(preset_name)) if preset_name else {}

    model_name = _as_str(
        model
        or os.environ.get("CQ_LLM_MODEL")
        or preset.get("model")
        or defaults.get("model")
    )
    if not model_name:
        raise NanobotConfigError("nanobot 配置未指定模型（agents.defaults.model / modelPreset）")

    provider = _as_str(
        preset.get("provider") or defaults.get("provider") or "auto"
    )
    provider = _normalise_provider(provider)
    if provider in ("", "auto"):
        provider = _infer_provider(model_name, _as_dict(config.get("providers")))
    model_name = _strip_provider_prefix(model_name, provider)

    providers = _as_dict(config.get("providers"))
    provider_cfg = _provider_config(providers, provider)

    api_base = _as_str(
        base_url
        or os.environ.get("CQ_LLM_BASE_URL")
        or provider_cfg.get("apiBase")
        or provider_cfg.get("api_base")
        or _DEFAULT_BASE_URLS.get(provider)
    )
    api_base = _as_str(_expand_env_refs(api_base))
    if not api_base:
        raise NanobotConfigError(
            f"provider={provider!r} 未配置 apiBase（nanobot 配置 providers.{provider}.apiBase）"
        )

    key = _as_str(
        api_key
        or os.environ.get("CQ_LLM_API_KEY")
        or provider_cfg.get("apiKey")
        or provider_cfg.get("api_key")
        or os.environ.get(_PROVIDER_ENV_KEYS.get(provider, ""), "")
    )
    key = _as_str(_expand_env_refs(key))
    local = _is_local_base(api_base)
    if not key:
        if local:
            key = "no-key"
        else:
            raise NanobotConfigError(
                f"provider={provider!r} 未配置 API key"
                f"（nanobot 配置 providers.{provider}.apiKey 或 {_PROVIDER_ENV_KEYS.get(provider, '环境变量')}）"
            )

    merged_headers = _as_dict(provider_cfg.get("extraHeaders") or provider_cfg.get("extra_headers"))
    merged_body = _as_dict(provider_cfg.get("extraBody") or provider_cfg.get("extra_body"))
    merged_query = _as_dict(provider_cfg.get("extraQuery") or provider_cfg.get("extra_query"))
    for target, keys in (
        (merged_headers, ("extraHeaders", "extra_headers")),
        (merged_body, ("extraBody", "extra_body")),
        (merged_query, ("extraQuery", "extra_query")),
    ):
        for k in keys:
            if isinstance(preset.get(k), dict):
                target.update(preset[k])
                break

    effort = reasoning_effort
    if effort is None:
        effort = os.environ.get("CQ_LLM_REASONING_EFFORT")
    if effort is None:
        effort = preset.get("reasoningEffort", preset.get("reasoning_effort"))
    if effort is None:
        effort = defaults.get("reasoningEffort", defaults.get("reasoning_effort"))
    effort = _as_str(effort) or None
    if effort and effort.lower() in ("auto", "default", "null"):
        effort = None

    return NanobotSettings(
        model=model_name,
        provider=provider,
        api_base=api_base,
        api_key=key,
        max_tokens=max_tokens
        or _as_int(os.environ.get("CQ_LLM_MAX_TOKENS"), 0)
        or _as_int(preset.get("maxTokens") or preset.get("max_tokens"), 0)
        or _as_int(defaults.get("maxTokens") or defaults.get("max_tokens"), 8192),
        temperature=temperature
        if temperature is not None
        else _as_float(
            os.environ.get("CQ_LLM_TEMPERATURE"),
            _as_float(
                preset.get("temperature"),
                _as_float(defaults.get("temperature"), 0.1),
            ),
        ),
        reasoning_effort=effort,
        extra_headers={str(k): str(v) for k, v in merged_headers.items()},
        extra_body=merged_body,
        extra_query={str(k): str(v) for k, v in merged_query.items()},
        timeout=timeout
        or _as_float(os.environ.get("CQ_LLM_TIMEOUT"), 120.0),
        preset=preset_name,
        config_path=str(config_path) if config_path is not None else None,
    )


def _is_local_base(api_base: str) -> bool:
    low = (api_base or "").lower()
    return any(
        token in low
        for token in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal")
    )


# --------------------------------------------------------------- tool names
def _safe_tool_name(name: str) -> str:
    """OpenAI/DeepSeek 允许的 function name：仅 [a-zA-Z0-9_-]，最长 64。"""
    safe = _INVALID_TOOL_CHARS.sub("_", name or "").strip("_") or "tool"
    if len(safe) > _MAX_TOOL_NAME:
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
        safe = f"{safe[: _MAX_TOOL_NAME - 9]}_{digest}"
    return safe


class _ToolNameMap:
    """cangqing 点分工具名 ⇄ 供应商安全名（出站映射/入站还原）。"""

    def __init__(self, tools: list[ToolSpec] | None = None) -> None:
        self._out: dict[str, str] = {}
        self._in: dict[str, str] = {}
        for spec in tools or []:
            self.register(spec.name)

    def register(self, name: str) -> str:
        if name in self._out:
            return self._out[name]
        base = _safe_tool_name(name)
        safe = base
        index = 2
        while safe in self._in and self._in[safe] != name:
            suffix = f"_{index}"
            safe = f"{base[: _MAX_TOOL_NAME - len(suffix)]}{suffix}"
            index += 1
        self._out[name] = safe
        self._in[safe] = name
        return safe

    def outbound(self, name: str) -> str:
        return self._out.get(name) or self.register(name)

    def inbound(self, name: str) -> str:
        return self._in.get(name, name)


# ------------------------------------------------------------------- messages
def _convert_tool_calls(tool_calls: list[dict[str, Any]], names: _ToolNameMap) -> list[dict]:
    out: list[dict[str, Any]] = []
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        name = str(tc.get("name") or "")
        out.append(
            {
                "id": str(tc.get("id") or ""),
                "type": "function",
                "function": {
                    "name": names.outbound(name),
                    "arguments": json.dumps(tc.get("args") or {}, ensure_ascii=False),
                },
            }
        )
    return out


def _to_openai_messages(
    messages: list[dict[str, Any]],
    names: _ToolNameMap,
    *,
    backfill_reasoning: bool,
) -> list[dict[str, Any]]:
    """cangqing 消息（OpenAI 风格 dict）→ OpenAI SDK 请求消息。

    - assistant 的 ``tool_calls`` 由 ``{id,name,args}`` 转为 function 信封；
    - tool 消息去掉 cangqing 的内部 ``name`` 字段；
    - DeepSeek thinking 模式要求 assistant 历史带 ``reasoning_content``，
      缺失时补空串（对齐 nanobot 的行为，不改内核状态）。
    """
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or "")
        if role == "assistant":
            item: dict[str, Any] = {
                "role": "assistant",
                "content": msg.get("content"),
            }
            raw_calls = msg.get("tool_calls") or []
            if raw_calls:
                item["tool_calls"] = _convert_tool_calls(raw_calls, names)
            if backfill_reasoning and "reasoning_content" not in item:
                item["reasoning_content"] = ""
            out.append(item)
        elif role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": str(msg.get("tool_call_id") or ""),
                    "content": str(msg.get("content") or ""),
                }
            )
        else:
            out.append({"role": role, "content": msg.get("content") or ""})
    return out


def _openai_tools(tools: list[ToolSpec] | None, names: _ToolNameMap) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": names.outbound(spec.name),
                "description": spec.description,
                "parameters": spec.parameters or {"type": "object", "properties": {}},
            },
        }
        for spec in (tools or [])
    ]


def _parse_args(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {"_raw": str(raw)}
    return parsed if isinstance(parsed, dict) else {"_value": parsed}


def _usage_dict(usage: Any) -> dict[str, int]:
    if usage is None:
        return {}
    dump = usage.model_dump() if hasattr(usage, "model_dump") else dict(usage)
    return {str(k): v for k, v in dump.items() if isinstance(v, int)}


def _supports_temperature(model: str) -> bool:
    low = model.lower()
    return not low.startswith(("o1", "o3", "o4")) and "gpt-5" not in low


def _requires_max_completion_tokens(model: str) -> bool:
    low = model.lower()
    return low.startswith(("o1", "o3", "o4")) or "gpt-5" in low


def _needs_reasoning_backfill(settings: NanobotSettings) -> bool:
    """DeepSeek thinking 模式（reasoningEffort 非 none/minimal）需补空 reasoning_content。"""
    if settings.provider != "deepseek":
        return False
    effort = (settings.reasoning_effort or "").lower()
    if effort in ("none", "minimal", "minimum"):
        return False
    model = settings.model.lower()
    return model.startswith("deepseek-flash") or "deepseek-v4" in model or "reasoner" in model


# -------------------------------------------------------------------- model
class NanobotChatModel:
    """按 nanobot config.json 连接真实模型（Chat Completions）。

    实例化即解析配置（读文件、校验 key/base）；HTTP 客户端延迟到首次调用，
    与 nanobot 的 lazy-init 一致（Windows 上客户端构造约 700ms）。
    """

    def __init__(
        self,
        *,
        config_path: str | Path | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        reasoning_effort: str | None = None,
        timeout: float | None = None,
    ) -> None:
        config, path = self._load_config_or_env(config_path)
        self.settings = resolve_settings(
            config,
            config_path=path,
            model=model,
            base_url=base_url,
            api_key=api_key,
            max_tokens=max_tokens,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            timeout=timeout,
        )
        self.provider = f"nanobot:{self.settings.provider}"
        self._client: Any | None = None

    @staticmethod
    def _load_config_or_env(
        config_path: str | Path | None,
    ) -> tuple[dict[str, Any], Path | None]:
        """读 nanobot 配置；无配置文件但显式给了 CQ_LLM_* 时允许纯环境变量模式。"""
        try:
            config, path = load_nanobot_config(config_path)
            return config, path
        except NanobotConfigError:
            env_ready = bool(
                os.environ.get("CQ_LLM_MODEL")
                and os.environ.get("CQ_LLM_BASE_URL")
                and (
                    os.environ.get("CQ_LLM_API_KEY")
                    or _is_local_base(os.environ.get("CQ_LLM_BASE_URL", ""))
                )
            )
            if config_path is None and env_ready:
                return {}, None
            raise

    # ------------------------------------------------------------------ client
    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        try:
            from openai import AsyncOpenAI
        except ImportError as e:  # pragma: no cover - 依赖缺失时给出可操作提示
            raise NanobotConfigError(
                "nanobot 模型接入需要 openai 包：pip install 'openai>=2.8'"
            ) from e
        kwargs: dict[str, Any] = {
            "api_key": self.settings.api_key,
            "base_url": self.settings.api_base,
            "max_retries": 0,
            "timeout": self.settings.timeout,
        }
        if self.settings.extra_headers:
            kwargs["default_headers"] = self.settings.extra_headers
        if self.settings.extra_query:
            kwargs["default_query"] = self.settings.extra_query
        self._client = AsyncOpenAI(**kwargs)
        return self._client

    async def aclose(self) -> None:
        """释放 HTTP 客户端（长生命周期进程优雅退出用）。

        客户端绑定创建时的事件循环；若在另一个已关闭的循环里收尾，
        SDK/httpx 可能抛 ``Event loop is closed``——此时连接已随循环销毁，
        直接丢弃客户端即可（不掩盖真正的业务异常）。
        """
        client = self._client
        self._client = None
        if client is not None and hasattr(client, "close"):
            try:
                await client.close()
            except RuntimeError:
                pass

    # -------------------------------------------------------------------- call
    async def ainvoke(
        self, messages: list[dict[str, Any]], tools: list[ToolSpec] | None = None
    ) -> ModelReply:
        """执行一次 chat completions（工具名自动映射，错误上抛由 runner 留痕）。"""
        names = _ToolNameMap(tools)
        request_messages = _to_openai_messages(
            messages, names, backfill_reasoning=_needs_reasoning_backfill(self.settings)
        )
        kwargs: dict[str, Any] = {
            "model": self.settings.model,
            "messages": request_messages,
        }
        token_key = (
            "max_completion_tokens"
            if _requires_max_completion_tokens(self.settings.model)
            else "max_tokens"
        )
        kwargs[token_key] = max(1, self.settings.max_tokens)
        if _supports_temperature(self.settings.model):
            kwargs["temperature"] = self.settings.temperature
        if self.settings.reasoning_effort:
            effort = self.settings.reasoning_effort
            if effort.lower() == "minimal" and self.settings.provider == "deepseek":
                effort = "low"  # 对齐 nanobot：DeepSeek 的 minimal 别名落到 low
            kwargs["reasoning_effort"] = effort
        if tools:
            kwargs["tools"] = _openai_tools(tools, names)
            kwargs["tool_choice"] = "auto"
        if self.settings.extra_body:
            kwargs["extra_body"] = dict(self.settings.extra_body)

        client = self._ensure_client()
        try:
            response = await client.chat.completions.create(**kwargs)
        except Exception as e:  # noqa: BLE001 - 统一为业务异常，保留原因
            raise NanobotModelError(
                f"模型调用失败（{self.settings.provider}/{self.settings.model}）: "
                f"{type(e).__name__}: {e}"
            ) from e

        choices = getattr(response, "choices", None) or []
        if not choices:
            raise NanobotModelError(
                f"模型响应没有 choices（{self.settings.provider}/{self.settings.model}）"
            )
        message = choices[0].message
        raw_calls = getattr(message, "tool_calls", None) or []
        tool_calls = [
            ToolCall(
                id=str(tc.id),
                name=names.inbound(str(tc.function.name)),
                args=_parse_args(tc.function.arguments),
            )
            for tc in raw_calls
        ]
        return ModelReply(
            text=getattr(message, "content", None),
            tool_calls=tool_calls,
            model=str(getattr(response, "model", None) or self.settings.model),
            usage=_usage_dict(getattr(response, "usage", None)),
        )
