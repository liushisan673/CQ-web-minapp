"""G6 联网搜索：SSRF/DNS/重定向校验与 Jina Reader 接入。"""

from __future__ import annotations

import asyncio
import importlib
import ipaddress

import httpx
import pytest

from cangqing_product.runtime.kernel.web import WebToolError, fetch
from cangqing_product.runtime.kernel.web.settings import WebSettingsStore
from cangqing_product.runtime.storage.db import Database

web_search = importlib.import_module("cangqing_product.runtime.kernel.web.search")
PUBLIC_IP = ipaddress.ip_address("93.184.216.34")


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/web-g6.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    database = Database()
    database.init()
    return database


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    async def fake_resolve(host, port, timeout=None):
        return [PUBLIC_IP]

    monkeypatch.setattr(web_search, "_resolve_host_ips", fake_resolve)


class _Response:
    def __init__(self, *, status_code=200, headers=None, content=b"", json_payload=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = content
        self.text = content.decode("utf-8", "ignore")
        self._json_payload = json_payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"status {self.status_code}", request=None, response=None,
            )

    def json(self):
        return self._json_payload


class _Client:
    responses: list = []
    calls: list[tuple[str, dict]] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kwargs):
        _Client.calls.append((url, kwargs))
        if not _Client.responses:
            raise AssertionError(f"unexpected request: {url}")
        item = _Client.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture(autouse=True)
def fake_http(monkeypatch):
    _Client.responses = []
    _Client.calls = []
    monkeypatch.setattr(httpx, "AsyncClient", _Client)


def _enable(db, **kwargs):
    kwargs.setdefault("provider", "duckduckgo")
    WebSettingsStore(db).save(enabled=True, timeout=5, **kwargs)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/file",
        "file:///etc/passwd",
        "http://localhost/",
        "http://foo.localhost/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
        "http://[::ffff:127.0.0.1]/",
        "http://user:pass@example.com/",
    ],
)
def test_safe_url_rejects_internal_targets(url):
    with pytest.raises(WebToolError):
        asyncio.run(web_search._safe_url(url))


def test_safe_url_rejects_dns_resolving_to_private(monkeypatch):
    asyncio.run(web_search._safe_url("https://example.com/page"))

    async def private_resolve(host, port, timeout=None):
        return [ipaddress.ip_address("192.168.1.10")]

    monkeypatch.setattr(web_search, "_resolve_host_ips", private_resolve)
    with pytest.raises(WebToolError):
        asyncio.run(web_search._safe_url("https://evil.example/"))


def test_fetch_blocks_redirect_to_private(db):
    _enable(db)
    _Client.responses = [
        _Response(status_code=302, headers={"location": "http://127.0.0.1/secret"}),
    ]
    with pytest.raises(WebToolError):
        asyncio.run(fetch(db, "https://a.example/start"))
    assert [call[0] for call in _Client.calls] == ["https://a.example/start"]


def test_fetch_blocks_redirect_to_domain_resolving_private(db, monkeypatch):
    _enable(db)

    async def mixed_resolve(host, port, timeout=None):
        if host == "internal.example":
            return [ipaddress.ip_address("10.0.0.8")]
        return [PUBLIC_IP]

    monkeypatch.setattr(web_search, "_resolve_host_ips", mixed_resolve)
    _Client.responses = [
        _Response(status_code=302, headers={"location": "http://internal.example/admin"}),
    ]
    with pytest.raises(WebToolError):
        asyncio.run(fetch(db, "https://a.example/start"))
    assert [call[0] for call in _Client.calls] == ["https://a.example/start"]


def test_fetch_follows_public_redirect(db):
    _enable(db)
    _Client.responses = [
        _Response(status_code=302, headers={"location": "https://b.example/final"}),
        _Response(
            status_code=200,
            headers={"content-type": "text/html; charset=utf-8"},
            content="<html><head><title>标题</title></head><body>正文内容</body></html>".encode("utf-8"),
        ),
    ]
    result = asyncio.run(fetch(db, "https://a.example/start"))
    assert [call[0] for call in _Client.calls] == [
        "https://a.example/start", "https://b.example/final",
    ]
    assert result["title"] == "标题"
    assert "正文内容" in result["content"]


def test_fetch_redirect_limit(db):
    _enable(db)
    _Client.responses = [
        _Response(status_code=302, headers={"location": f"https://a.example/{i}"})
        for i in range(web_search._MAX_REDIRECTS + 2)
    ]
    with pytest.raises(WebToolError):
        asyncio.run(fetch(db, "https://a.example/0"))
    assert len(_Client.calls) == web_search._MAX_REDIRECTS + 1


def test_fetch_jina_reader_uses_isolated_key(db):
    _enable(
        db, provider="brave", api_key="search-secret",
        use_jina_reader=True, jina_api_key="jina-secret",
    )
    _Client.responses = [
        _Response(
            status_code=200,
            headers={"content-type": "application/json"},
            json_payload={"data": {"title": "文章标题", "content": "# 标题\n\n正文内容"}},
        ),
    ]
    result = asyncio.run(fetch(db, "https://a.example/page?x=1"))
    assert result == {
        "url": "https://a.example/page?x=1",
        "title": "文章标题",
        "content": "# 标题\n\n正文内容",
        "length": len("# 标题\n\n正文内容"),
    }
    url, kwargs = _Client.calls[0]
    assert url == "https://r.jina.ai/https://a.example/page?x=1"
    assert kwargs["headers"]["Authorization"] == "Bearer jina-secret"
    assert "search-secret" not in str(kwargs)


def test_fetch_jina_without_key_has_no_authorization(db):
    _enable(db, use_jina_reader=True)
    _Client.responses = [
        _Response(
            status_code=200,
            headers={"content-type": "text/plain"},
            content="纯文本正文".encode("utf-8"),
        ),
    ]
    result = asyncio.run(fetch(db, "https://a.example/plain"))
    assert result["title"] == ""
    assert result["content"] == "纯文本正文"
    assert "Authorization" not in _Client.calls[0][1]["headers"]


def test_fetch_jina_failure_falls_back_to_direct(db):
    _enable(
        db, provider="brave", api_key="search-secret",
        use_jina_reader=True, jina_api_key="jina-secret",
    )
    _Client.responses = [
        httpx.ConnectTimeout("jina timeout"),
        _Response(
            status_code=200,
            headers={"content-type": "text/html"},
            content="<html><body>直连正文</body></html>".encode("utf-8"),
        ),
    ]
    result = asyncio.run(fetch(db, "https://a.example/page"))
    assert [call[0] for call in _Client.calls] == [
        "https://r.jina.ai/https://a.example/page", "https://a.example/page",
    ]
    assert "直连正文" in result["content"]


def test_fetch_jina_empty_content_falls_back_to_direct(db):
    _enable(db, use_jina_reader=True)
    _Client.responses = [
        _Response(
            status_code=200,
            headers={"content-type": "application/json"},
            json_payload={"data": {"title": "标题", "content": "   "}},
        ),
        _Response(
            status_code=200,
            headers={"content-type": "text/html"},
            content=b"<html><body>fallback body</body></html>",
        ),
    ]
    result = asyncio.run(fetch(db, "https://a.example/page"))
    assert len(_Client.calls) == 2
    assert "fallback body" in result["content"]


def test_settings_jina_roundtrip_and_backward_compat(db):
    store = WebSettingsStore(db)
    assert store.get()["use_jina_reader"] is False
    assert store.get()["jina_api_key_set"] is False

    store.save(
        enabled=True, provider="brave", api_key="search-secret",
        use_jina_reader=True, jina_api_key="jina-secret", timeout=5,
    )
    public = store.get()
    assert public["use_jina_reader"] is True
    assert public["jina_api_key_set"] is True
    assert "jina_api_key" not in public
    assert store.internal()["jina_api_key"] == "jina-secret"

    store.save(
        enabled=True, provider="brave", api_key=None,
        use_jina_reader=False, jina_api_key=None, timeout=5,
    )
    assert store.get()["use_jina_reader"] is False
    assert store.internal()["jina_api_key"] == "jina-secret"
