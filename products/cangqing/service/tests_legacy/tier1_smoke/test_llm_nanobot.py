"""M1 模型接入回归：nanobot 同源接法（配置解析 + OpenAI 协议 + 工具名映射）。

覆盖：
- 从 nanobot config.json 解析 agents.defaults → modelPresets → providers；
- apiKey 的 ``${ENV}`` 展开、环境变量覆盖、本地端点免 key、远端缺 key 报错；
- 用本地 stub HTTP 端点走完整 OpenAI SDK chat.completions 路径：
  请求模型/温度/max_tokens/tools 正确，点分工具名出站映射、入站还原；
- 不访问真实模型（真实 DeepSeek 联调见 docs/07 记录）。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.llm.base import ToolSpec
from cangqing_product.runtime.kernel.llm.nanobot import (
    NanobotChatModel,
    NanobotConfigError,
    _safe_tool_name,
    _ToolNameMap,
)


def _write_config(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _clear_llm_env(monkeypatch):
    """测试不继承宿主机的 CQ_LLM_* 配置，保证可重复。"""
    for name in (
        "CQ_NANOBOT_CONFIG",
        "CQ_NANOBOT_HOME",
        "NANOBOT_HOME",
        "CQ_LLM_MODEL",
        "CQ_LLM_BASE_URL",
        "CQ_LLM_API_KEY",
        "CQ_LLM_MAX_TOKENS",
        "CQ_LLM_TEMPERATURE",
        "CQ_LLM_REASONING_EFFORT",
        "CQ_LLM_TIMEOUT",
    ):
        monkeypatch.delenv(name, raising=False)


def _stub_config(base_url: str, **preset: object) -> dict:
    preset_payload = {
        "model": "stub-model",
        "provider": "custom",
        "maxTokens": 256,
        "temperature": 0.2,
        "reasoningEffort": "none",
    }
    preset_payload.update(preset)
    return {
        "agents": {"defaults": {"modelPreset": "stub"}},
        "modelPresets": {"stub": preset_payload},
        "providers": {"custom": {"apiBase": base_url, "apiKey": "test-key"}},
    }


class _StubHandler(BaseHTTPRequestHandler):
    """最小 OpenAI chat.completions stub（记录请求，返回一次工具调用）。"""

    last_path = ""
    last_body: dict = {}

    def do_POST(self) -> None:  # noqa: N802 - http.server 约定
        length = int(self.headers.get("content-length") or 0)
        type(self).last_path = self.path
        type(self).last_body = json.loads(self.rfile.read(length) or b"{}")
        body = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 0,
            "model": "stub-model",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "crm_customer_search",
                                    "arguments": "{\"name\": \"西安某软件\"}",
                                },
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
        }
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args: object) -> None:  # 静默
        pass


@pytest.fixture
def stub_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_resolve_from_nanobot_config(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_DS_KEY", "sk-expanded")
    monkeypatch.delenv("CQ_LLM_MODEL", raising=False)
    monkeypatch.delenv("CQ_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("CQ_LLM_API_KEY", raising=False)
    path = _write_config(
        tmp_path,
        {
            "agents": {"defaults": {"modelPreset": "deepseek-flash"}},
            "modelPresets": {
                "deepseek-flash": {
                    "model": "deepseek-flash",
                    "provider": "deepseek",
                    "maxTokens": 4096,
                    "temperature": 0.3,
                    "reasoningEffort": "low",
                }
            },
            "providers": {
                "deepseek": {
                    "apiKey": "${TEST_DS_KEY}",
                    "apiBase": "https://api.deepseek.com",
                }
            },
        },
    )
    model = NanobotChatModel(config_path=path)
    s = model.settings
    assert s.provider == "deepseek"
    assert s.model == "deepseek-flash"
    assert s.api_base == "https://api.deepseek.com"
    assert s.api_key == "sk-expanded"
    assert s.max_tokens == 4096
    assert s.temperature == 0.3
    assert s.reasoning_effort == "low"
    assert s.preset == "deepseek-flash"
    assert model.provider == "nanobot:deepseek"
    assert "sk-expanded" not in json.dumps(s.public_summary())


def test_env_overrides_config(tmp_path, monkeypatch):
    path = _write_config(tmp_path, _stub_config("http://127.0.0.1:9/v1"))
    monkeypatch.setenv("CQ_LLM_MODEL", "override-model")
    monkeypatch.setenv("CQ_LLM_BASE_URL", "http://127.0.0.1:8/v1")
    monkeypatch.setenv("CQ_LLM_API_KEY", "sk-override")
    monkeypatch.setenv("CQ_LLM_TIMEOUT", "5")
    model = NanobotChatModel(config_path=path)
    assert model.settings.model == "override-model"
    assert model.settings.api_base == "http://127.0.0.1:8/v1"
    assert model.settings.api_key == "sk-override"
    assert model.settings.timeout == 5.0


def test_remote_provider_requires_key(tmp_path, monkeypatch):
    monkeypatch.delenv("CQ_LLM_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    path = _write_config(
        tmp_path,
        {
            "agents": {"defaults": {"modelPreset": "p"}},
            "modelPresets": {"p": {"model": "deepseek-flash", "provider": "deepseek"}},
            "providers": {"deepseek": {}},
        },
    )
    with pytest.raises(NanobotConfigError, match="API key"):
        NanobotChatModel(config_path=path)


def test_local_endpoint_allows_empty_key(tmp_path):
    path = _write_config(
        tmp_path,
        {
            "agents": {"defaults": {"modelPreset": "p"}},
            "modelPresets": {"p": {"model": "llama3.2", "provider": "ollama"}},
            "providers": {"ollama": {"apiBase": "http://localhost:11434/v1"}},
        },
    )
    model = NanobotChatModel(config_path=path)
    assert model.settings.api_key == "no-key"


def test_env_only_without_nanobot_config(monkeypatch):
    """容器场景：没有 nanobot config，但 CQ_LLM_* 齐全时仍可用。"""
    monkeypatch.setattr(
        "cangqing_product.runtime.kernel.llm.nanobot.config_candidates", lambda: []
    )
    monkeypatch.delenv("CQ_NANOBOT_CONFIG", raising=False)
    monkeypatch.setenv("CQ_LLM_MODEL", "deepseek-flash")
    monkeypatch.setenv("CQ_LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("CQ_LLM_API_KEY", "sk-env-only")
    model = NanobotChatModel()
    assert model.settings.provider == "deepseek"
    assert model.settings.model == "deepseek-flash"
    assert model.settings.api_key == "sk-env-only"
    assert model.settings.config_path is None


def test_missing_config_path_raises(tmp_path):
    with pytest.raises(NanobotConfigError, match="不存在"):
        NanobotChatModel(config_path=tmp_path / "nope.json")


def test_tool_name_mapping_roundtrip():
    names = _ToolNameMap(
        [
            ToolSpec(name="crm.customer_search"),
            ToolSpec(name="kb.search"),
            ToolSpec(name="same_name"),
            ToolSpec(name="same.name"),
        ]
    )
    safe_dotted = names.outbound("crm.customer_search")
    assert safe_dotted == "crm_customer_search"
    assert names.inbound(safe_dotted) == "crm.customer_search"
    # 冲突名必须映射为不同安全名，且可还原
    assert names.outbound("same_name") != names.outbound("same.name")
    assert names.inbound(names.outbound("same.name")) == "same.name"
    # 超长名截断到 64 且仍可还原
    long_name = "tool." + "x" * 80
    safe = _safe_tool_name(long_name)
    assert len(safe) <= 64
    assert names.inbound(names.outbound(long_name)) == long_name


def test_chat_completions_request_and_tool_roundtrip(tmp_path, stub_server):
    path = _write_config(tmp_path, _stub_config(stub_server))
    model = NanobotChatModel(config_path=path)
    tools = [
        ToolSpec(
            name="crm.customer_search",
            description="按名称查询客户",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        ),
        ToolSpec(name="kb.search", description="检索知识库"),
    ]
    messages = [
        {"role": "system", "content": "你是测试员工"},
        {"role": "user", "content": "查询客户"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "prev", "name": "crm.customer_search", "args": {"name": "x"}}],
        },
        {"role": "tool", "tool_call_id": "prev", "name": "crm.customer_search", "content": "ok"},
        {"role": "user", "content": "继续"},
    ]

    import asyncio

    reply = asyncio.run(model.ainvoke(messages, tools))
    assert reply.tool_calls[0].name == "crm.customer_search"  # 入站还原
    assert reply.tool_calls[0].args == {"name": "西安某软件"}
    assert reply.usage["total_tokens"] == 18
    assert reply.model == "stub-model"

    body = _StubHandler.last_body
    assert _StubHandler.last_path == "/v1/chat/completions"
    assert body["model"] == "stub-model"
    assert body["max_tokens"] == 256
    assert body["temperature"] == 0.2
    assert body["reasoning_effort"] == "none"
    assert [t["function"]["name"] for t in body["tools"]] == [
        "crm_customer_search",
        "kb_search",
    ]
    # assistant 历史里的点分工具名也映射为安全名
    assert body["messages"][2]["tool_calls"][0]["function"]["name"] == "crm_customer_search"
    # tool 消息不携带 cangqing 内部 name 字段
    assert "name" not in body["messages"][3]
    assert body["messages"][3]["tool_call_id"] == "prev"
