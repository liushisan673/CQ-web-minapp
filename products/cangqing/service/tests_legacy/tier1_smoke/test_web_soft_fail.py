"""联网工具降级：网络不可达时回传工具错误，而不是中断整轮对话。"""

from __future__ import annotations

import asyncio
import importlib
import ipaddress
import types

import httpx
import pypdf
import pytest

from cangqing_product.runtime.kernel.web import WebToolError, fetch, search
from cangqing_product.runtime.kernel.web.settings import PROVIDERS, WebSettingsStore
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/web.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database()
    database.init()
    return database


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    """测试不依赖真实 DNS：域名默认解析为公网地址。"""
    web_search_module = importlib.import_module("cangqing_product.runtime.kernel.web.search")

    async def fake_resolve(host, port, timeout=None):
        return [ipaddress.ip_address("93.184.216.34")]

    monkeypatch.setattr(web_search_module, "_resolve_host_ips", fake_resolve)


class _FakeResponse:
    def __init__(self, payload, headers=None, content=b"", status_code=200):
        self._payload = payload
        self.headers = headers or {}
        self.content = content
        self.text = content.decode("utf-8", "ignore")
        self.status_code = status_code

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _FakeClient:
    calls: list[tuple[str, dict]] = []
    payload: dict = {}
    headers: dict = {}
    content: bytes = b""

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kwargs):
        _FakeClient.calls.append((url, kwargs))
        return _FakeResponse(_FakeClient.payload, _FakeClient.headers, _FakeClient.content)

    async def post(self, url, **kwargs):
        _FakeClient.calls.append((url, kwargs))
        return _FakeResponse(_FakeClient.payload)


def test_web_settings_tenant_isolation(db):
    store_a = WebSettingsStore(Database(db.url, tenant_id="tenant-a"))
    store_b = WebSettingsStore(Database(db.url, tenant_id="tenant-b"))
    store_a.save(enabled=True, provider="brave", api_key="a-secret", max_results=3)
    assert store_b.get()["enabled"] is False
    assert store_b.internal()["api_key"] == ""
    store_b.save(enabled=False, provider="tavily", api_key="b-secret", max_results=7)
    assert store_a.internal()["provider"] == "brave"
    assert store_a.internal()["api_key"] == "a-secret"
    assert store_b.internal()["api_key"] == "b-secret"
    rows = db.query("SELECT tenant_id, key FROM system_setting WHERE key = 'web' ORDER BY tenant_id")
    assert rows == [("tenant-a", "web"), ("tenant-b", "web")]


def test_search_network_failure_returns_tool_error(db, monkeypatch):
    """ConnectTimeout 等异常不应直接抛出，模型应能继续用其他资料。"""
    WebSettingsStore(db).save(enabled=True, provider="duckduckgo", timeout=5)

    async def boom(settings, query, limit):
        raise TimeoutError()  # str(e) 为空，模拟 httpx.ConnectTimeout

    web_search_module = importlib.import_module("cangqing_product.runtime.kernel.web.search")
    monkeypatch.setitem(web_search_module._PROVIDER_HANDLERS, "duckduckgo", boom)

    result = asyncio.run(search(db, "天津中考物理真题"))

    assert result["count"] == 0
    assert result["results"] == []
    assert "联网搜索失败" in result["error"]


class _FakePage:
    def __init__(self, text: str) -> None:
        self._text = text

    def extract_text(self) -> str:
        return self._text


class _FakePdfReader:
    def __init__(self, *args, **kwargs) -> None:
        self.metadata = types.SimpleNamespace(title="2025 天津中考物理真题")
        self.pages = [_FakePage("第一页 题干"), _FakePage("第二页 解析")]


def test_fetch_pdf_extracts_text(db, monkeypatch):
    """PDF 直链不应报不支持的内容类型，应抽取文本返回给模型。"""
    WebSettingsStore(db).save(enabled=True, provider="duckduckgo", timeout=5)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    monkeypatch.setattr(pypdf, "PdfReader", _FakePdfReader)
    _FakeClient.headers = {"content-type": "application/pdf"}
    _FakeClient.content = b"%PDF-1.4 fake"

    result = asyncio.run(fetch(db, "https://a.example/paper.pdf"))

    assert "error" not in result
    assert result["title"] == "2025 天津中考物理真题"
    assert "第一页 题干" in result["content"]
    assert "第二页 解析" in result["content"]
    assert result["length"] == len(result["content"])


def test_fetch_unsupported_content_type_soft_fails(db, monkeypatch):
    """未知类型（压缩包/图片等）作为工具结果回传，不抛异常中断整轮对话。"""
    WebSettingsStore(db).save(enabled=True, provider="duckduckgo", timeout=5)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    _FakeClient.headers = {"content-type": "application/zip"}
    _FakeClient.content = b"PK\x03\x04"

    result = asyncio.run(fetch(db, "https://a.example/pack.zip"))

    assert "content" not in result
    assert result["content_type"] == "application/zip"
    assert "不支持的内容类型" in result["error"]


def test_provider_list_matches_handlers():
    web_search_module = importlib.import_module("cangqing_product.runtime.kernel.web.search")
    assert {p["id"] for p in PROVIDERS} == set(web_search_module._PROVIDER_HANDLERS)


def test_brave_parses_results(db, monkeypatch):
    WebSettingsStore(db).save(enabled=True, provider="brave", api_key="k-1", timeout=5)
    _FakeClient.calls = []
    _FakeClient.payload = {
        "web": {"results": [{"title": "标题", "url": "https://a.example", "description": "摘要"}]}
    }
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    result = asyncio.run(search(db, "中考真题"))

    assert result["count"] == 1
    assert result["results"][0] == {
        "title": "标题", "url": "https://a.example", "snippet": "摘要",
    }
    url, kwargs = _FakeClient.calls[-1]
    assert url == "https://api.search.brave.com/res/v1/web/search"
    assert kwargs["headers"]["X-Subscription-Token"] == "k-1"


def test_api_key_required(db):
    WebSettingsStore(db).save(enabled=True, provider="exa", timeout=5)
    with pytest.raises(WebToolError):
        asyncio.run(search(db, "中考真题"))
