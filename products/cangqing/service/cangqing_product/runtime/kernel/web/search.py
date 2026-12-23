"""联网搜索与网页正文提取（参考 nanobot web tools 的 provider 语义）。"""

from __future__ import annotations

import asyncio
import html as html_lib
import ipaddress
import logging
import re
import socket
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlparse

from cangqing_product.runtime.kernel.web.settings import WebSettingsStore

logger = logging.getLogger("cangqing_product.runtime.kernel.web")


class WebToolError(Exception):
    pass


def _clean(value: str) -> str:
    return html_lib.unescape(re.sub(r"<[^>]+>", "", value or "")).strip()


async def _tavily(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "Tavily")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(
            "https://api.tavily.com/search",
            json={"api_key": key, "query": query,
                  "max_results": limit, "search_depth": "basic"},
        )
        response.raise_for_status()
        data = response.json()
    return [
        {"title": str(x.get("title") or ""), "url": str(x.get("url") or ""),
         "snippet": str(x.get("content") or "")[:1200]}
        for x in data.get("results", [])
    ][:limit]


async def _searxng(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    base = settings["base_url"].rstrip("/")
    if not base:
        raise WebToolError("SearXNG 需要配置 base_url")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.get(f"{base}/search", params={"q": query, "format": "json"})
        response.raise_for_status()
        data = response.json()
    return [
        {"title": str(x.get("title") or ""), "url": str(x.get("url") or ""),
         "snippet": str(x.get("content") or "")[:1200]}
        for x in data.get("results", [])
    ][:limit]


async def _serper(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "Serper")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": key},
            json={"q": query, "num": limit},
        )
        response.raise_for_status()
        data = response.json()
    return [
        {"title": str(x.get("title") or ""), "url": str(x.get("link") or ""),
         "snippet": str(x.get("snippet") or "")[:1200]}
        for x in data.get("organic", [])
    ][:limit]


async def _bocha(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "博查 Bocha")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(
            "https://api.bochaai.com/v1/web-search",
            headers={"Authorization": f"Bearer {key}"},
            json={"query": query, "count": limit, "summary": True},
        )
        response.raise_for_status()
        data = response.json()
    rows = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
    return [
        {"title": str(x.get("name") or ""), "url": str(x.get("url") or ""),
         "snippet": str(x.get("snippet") or x.get("summary") or "")[:1200]}
        for x in rows
    ][:limit]


def _row(title: Any, url: Any, snippet: Any, limit: int = 1200) -> dict[str, str]:
    return {
        "title": _clean(str(title or "")),
        "url": str(url or "").strip(),
        "snippet": _clean(str(snippet or ""))[:limit],
    }


def _require_key(settings: dict[str, Any], label: str) -> str:
    key = str(settings.get("api_key") or "").strip()
    if not key:
        raise WebToolError(f"{label} 需要配置 API Key（能力配置 → 联网搜索）")
    return key


async def _brave(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "Brave Search")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": limit},
            headers={"Accept": "application/json", "X-Subscription-Token": key},
        )
        response.raise_for_status()
        data = response.json()
    return [
        _row(x.get("title"), x.get("url"), x.get("description"))
        for x in (data.get("web") or {}).get("results", [])
    ][:limit]


async def _exa(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "Exa")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(
            "https://api.exa.ai/search",
            headers={"x-api-key": key},
            json={"query": query, "numResults": limit, "contents": {"highlights": True}},
        )
        response.raise_for_status()
        data = response.json()
    rows = []
    for x in data.get("results", []):
        highlights = x.get("highlights") or []
        snippet = "\n".join(str(h) for h in highlights if h) if isinstance(highlights, list) else str(highlights)
        if not snippet:
            snippet = str(x.get("summary") or x.get("text") or "")
        rows.append(_row(x.get("title"), x.get("url"), snippet))
    return rows[:limit]


async def _jina(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "Jina")
    encoded = quote(query, safe="")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.get(
            f"https://s.jina.ai/{encoded}",
            headers={"Accept": "application/json", "Authorization": f"Bearer {key}"},
        )
        response.raise_for_status()
        data = response.json()
    return [_row(x.get("title"), x.get("url"), x.get("content")) for x in data.get("data", [])][:limit]


async def _kagi(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "Kagi")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(
            "https://kagi.com/api/v1/search",
            headers={"Authorization": f"Bearer {key}"},
            json={"query": query, "limit": limit},
        )
        response.raise_for_status()
        data = response.json()
    rows = (data.get("data") or {}).get("search") or []
    return [_row(x.get("title"), x.get("url"), x.get("snippet")) for x in rows][:limit]


async def _deepseek(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "DeepSeek 搜索")
    body = {"query": query.strip()[:128], "count": min(limit, 50), "need_content": False}
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(
            "https://api.deepseek.com/v1/tools/search",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=body,
        )
        response.raise_for_status()
        data = response.json()
    rows = []
    for x in data.get("results", []):
        snippet = str(x.get("summary") or x.get("snippet") or "")[:1000]
        date = str(x.get("date") or "")
        if date:
            snippet = f"{date}\n{snippet}" if snippet else date
        rows.append(_row(x.get("title"), x.get("url"), snippet))
    return rows[:limit]


async def _volcengine(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = _require_key(settings, "火山引擎搜索")
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(
            "https://open.feedcoopapi.com/search_api/web_search",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"Query": query, "SearchType": "web", "Count": limit, "NeedSummary": True},
        )
        response.raise_for_status()
        data = response.json()
    result = data.get("Result") or data
    rows = []
    for x in result.get("WebResults") or result.get("webResults") or result.get("results") or []:
        meta = " | ".join(
            str(part)
            for part in (x.get("SiteName") or x.get("siteName"),
                         x.get("PublishTime") or x.get("publishTime"))
            if part
        )
        summary = str(x.get("Summary") or x.get("summary") or x.get("Snippet")
                      or x.get("snippet") or "")
        rows.append(_row(x.get("Title") or x.get("title"),
                         x.get("Url") or x.get("url"),
                         "\n".join(p for p in (meta, summary) if p)))
    return rows[:limit]


async def _keenable(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = str(settings.get("api_key") or "").strip()
    url = "https://api.keenable.ai/v1/search"
    headers = {"Content-Type": "application/json", "X-Keenable-Title": "cangqing"}
    if key:
        headers["X-API-Key"] = key
    else:
        url += "/public"
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(url, headers=headers, json={"query": query})
        response.raise_for_status()
        data = response.json()
    return [
        _row(x.get("title"), x.get("url"), x.get("snippet") or x.get("description"))
        for x in data.get("results", [])
    ][:limit]


async def _anysearch(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    key = str(settings.get("api_key") or "").strip()
    headers = {"Content-Type": "application/json", "X-Anysearch-Client": "cangqing/1.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    async with httpx.AsyncClient(timeout=settings["timeout"]) as client:
        response = await client.post(
            "https://api.anysearch.com/v1/search",
            headers=headers,
            json={"query": query, "max_results": limit},
        )
        response.raise_for_status()
        data = response.json()
    rows = (data.get("data") or {}).get("results") or []
    return [
        _row(x.get("title"), x.get("url"), x.get("content") or x.get("snippet"))
        for x in rows
    ][:limit]


async def _duckduckgo(settings: dict[str, Any], query: str, limit: int) -> list[dict[str, str]]:
    import httpx

    async with httpx.AsyncClient(timeout=settings["timeout"], follow_redirects=True) as client:
        response = await client.get(
            "https://html.duckduckgo.com/html/", params={"q": query},
            headers={"User-Agent": "Mozilla/5.0 Cangqing/1.0"},
        )
        response.raise_for_status()
    text = response.text
    out: list[dict[str, str]] = []
    pattern = re.compile(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S,
    )
    for match in pattern.finditer(text):
        url = html_lib.unescape(match.group(1))
        if "uddg=" in url:
            url = parse_qs(urlparse(url).query).get("uddg", [url])[0]
        title = _clean(match.group(2))
        if title and url.startswith(("http://", "https://")):
            out.append({"title": title, "url": url, "snippet": ""})
        if len(out) >= limit:
            break
    return out


_PROVIDER_HANDLERS = {
    "duckduckgo": _duckduckgo,
    "tavily": _tavily,
    "searxng": _searxng,
    "serper": _serper,
    "bocha": _bocha,
    "brave": _brave,
    "exa": _exa,
    "jina": _jina,
    "kagi": _kagi,
    "deepseek": _deepseek,
    "volcengine": _volcengine,
    "keenable": _keenable,
    "anysearch": _anysearch,
}


async def search(db: Any, query: str, limit: int | None = None) -> dict[str, Any]:
    settings = WebSettingsStore(db).internal()
    if not settings["enabled"]:
        raise WebToolError("联网搜索未开启，请到后台「能力配置」开启")
    count = max(1, min(int(limit or settings["max_results"]), 10))
    provider = settings["provider"] or "duckduckgo"
    handler = _PROVIDER_HANDLERS.get(provider)
    try:
        if handler is None:
            raise WebToolError(f"不支持的搜索服务商: {provider}")
        rows = await handler(settings, query, count)
    except WebToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - 网络不可达/超时降级为工具错误
        logger.warning("联网搜索失败 provider=%s: %s", provider, exc)
        return {
            "query": query,
            "provider": provider,
            "results": [],
            "count": 0,
            "error": (
                f"联网搜索失败（{type(exc).__name__}）：当前网络无法访问搜索服务或请求超时。"
                "请改用知识库、项目文件或已有信息继续。"
            ),
        }
    return {"query": query, "provider": provider, "results": rows, "count": len(rows)}


_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


def _ensure_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise WebToolError("不允许访问内网地址")


async def _resolve_host_ips(
    host: str, port: int, timeout: float | None = None,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    loop = asyncio.get_running_loop()
    lookup = loop.getaddrinfo(host, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
    try:
        infos = await (asyncio.wait_for(lookup, timeout) if timeout else lookup)
    except asyncio.TimeoutError as exc:
        raise WebToolError(f"域名解析超时：{host}") from exc
    except OSError as exc:
        raise WebToolError(f"无法解析域名：{host}") from exc
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for *_prefix, sockaddr in infos:
        try:
            ip = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
        except ValueError:
            continue
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise WebToolError(f"无法解析域名：{host}")
    return ips


async def _safe_url(url: str, timeout: float | None = None) -> None:
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
    except ValueError as exc:
        raise WebToolError("URL 无效") from exc
    if parsed.scheme not in ("http", "https") or not hostname:
        raise WebToolError("只允许 http/https URL")
    if parsed.username is not None or parsed.password is not None:
        raise WebToolError("URL 不允许包含用户名或密码")
    host = hostname.lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise WebToolError("不允许访问本机地址")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise WebToolError("URL 端口无效") from exc
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        _ensure_public_ip(literal)
        return
    for resolved in await _resolve_host_ips(host, port, timeout):
        _ensure_public_ip(resolved)


async def _fetch_direct(settings: dict[str, Any], url: str) -> Any:
    import httpx

    timeout = settings["timeout"]
    headers = {"User-Agent": "Mozilla/5.0 Cangqing/1.0"}
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        current = url
        for _ in range(_MAX_REDIRECTS + 1):
            await _safe_url(current, timeout=timeout)
            response = await client.get(current, headers=headers)
            if response.status_code in _REDIRECT_STATUSES:
                location = response.headers.get("location")
                if not location:
                    raise WebToolError("重定向缺少 Location")
                current = urljoin(current, location)
                continue
            response.raise_for_status()
            return response
    raise WebToolError(f"重定向次数超过上限（{_MAX_REDIRECTS}）")


async def _fetch_jina(settings: dict[str, Any], url: str) -> dict[str, Any] | None:
    import httpx

    headers = {
        "Accept": "application/json",
        "X-Return-Format": "markdown",
        "User-Agent": "Mozilla/5.0 Cangqing/1.0",
    }
    key = str(settings.get("jina_api_key") or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    target = quote(url, safe=":/?&=+%@!$'()*,;~[]-._")
    async with httpx.AsyncClient(timeout=settings["timeout"], follow_redirects=False) as client:
        response = await client.get(f"https://r.jina.ai/{target}", headers=headers)
        response.raise_for_status()
        content_type = str((response.headers or {}).get("content-type", "")).lower()
        payload: Any = response.json() if "json" in content_type else None
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            title = str(payload["data"].get("title") or "").strip()
            content = str(payload["data"].get("content") or "")
        else:
            title = ""
            content = str(getattr(response, "text", "") or "")
    content = content.strip()[:20000]
    if not content:
        return None
    return {"url": url, "title": title, "content": content, "length": len(content)}


def _pdf_text(raw: bytes) -> tuple[str, str]:
    """抽取 PDF 文本与标题；解析异常由调用方降级处理。"""
    from io import BytesIO

    from pypdf import PdfReader

    reader = PdfReader(BytesIO(raw))
    title = ""
    try:
        meta_title = getattr(reader.metadata, "title", None)
        if meta_title:
            title = re.sub(r"\s+", " ", str(meta_title)).strip()
    except Exception:  # noqa: BLE001 - 元数据缺失不影响正文抽取
        title = ""
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 - 单页失败跳过，保留其余页
            continue
    return title, "\n".join(pages)


async def fetch(db: Any, url: str) -> dict[str, Any]:
    settings = WebSettingsStore(db).internal()
    if not settings["enabled"]:
        raise WebToolError("联网访问未开启，请到后台「能力配置」开启")
    await _safe_url(url, timeout=settings["timeout"])
    if settings.get("use_jina_reader"):
        try:
            via_jina = await _fetch_jina(settings, url)
            if via_jina is not None:
                return via_jina
            logger.warning("Jina Reader 返回空正文，回退直连抓取 url=%s", url)
        except Exception as exc:  # noqa: BLE001 - Jina 失败回退直连，不影响抓取
            logger.warning("Jina Reader 失败，回退直连抓取 url=%s: %s", url, exc)
    try:
        response = await _fetch_direct(settings, url)
    except WebToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - 网络不可达/超时降级为工具错误
        logger.warning("网页访问失败 url=%s: %s", url, exc)
        return {
            "url": url,
            "error": (
                f"网页访问失败（{type(exc).__name__}）：目标站点不可达或请求超时。"
                "请改用其他来源继续。"
            ),
        }
    content_type = response.headers.get("content-type", "")
    if "pdf" in content_type.lower():
        # 中考真题等资料多为 PDF 直链：抽取文本继续，而不是中断整轮对话。
        try:
            title, pdf_text = _pdf_text(response.content)
        except Exception as exc:  # noqa: BLE001 - 解析失败降级为工具错误
            logger.warning("PDF 解析失败 url=%s: %s", url, exc)
            return {
                "url": url,
                "error": (
                    f"PDF 解析失败（{type(exc).__name__}）：目标文件可能已损坏或加密。"
                    "请改用其他来源继续。"
                ),
            }
        text = re.sub(r"\s+", " ", _clean(pdf_text)).strip()[:20000]
        return {"url": url, "title": title, "content": text, "length": len(text)}
    if "html" not in content_type and "text" not in content_type:
        # 与 nanobot 对齐：未知类型不抛给上层（否则旧版执行器会让整轮对话失败），
        # 作为工具结果回传给模型，让它换来源或换工具继续。
        logger.warning("网页访问内容类型不支持 url=%s content_type=%s", url, content_type)
        return {
            "url": url,
            "content_type": content_type,
            "error": (
                f"不支持的内容类型: {content_type}（当前仅支持 html/text/PDF）。"
                "请改用其他来源继续。"
            ),
        }
    text = response.text[:2_000_000]
    title = ""
    title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    if title_match:
        title = _clean(title_match.group(1))
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.I | re.S)
    text = _clean(text)
    text = re.sub(r"\s+", " ", text).strip()[:20000]
    return {"url": url, "title": title, "content": text, "length": len(text)}
