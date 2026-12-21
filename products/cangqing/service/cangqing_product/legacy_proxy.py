"""Legacy 上游 HTTP 转发（W1 门面先行，docs/73 §3.2）。

W1 按域把入口搬到产品服务，但实现暂不重写：新路由把请求转发给 legacy
gateway/kernel，保持响应结构、状态码和错误体一致。W7 切换前再逐域替换为
本地实现（docs/73 §3.1「先搬后改」）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse

#: 允许透传给浏览器的上游响应头（逐跳头/编码头由 Starlette 重新计算）
_PASS_RESPONSE_HEADERS = (
    "content-type",
    "content-disposition",
    "cache-control",
    "retry-after",
    "www-authenticate",
)


async def forward_request(
    request: Request,
    *,
    base_url: str,
    path: str,
    transport: httpx.AsyncBaseTransport | None = None,
    forward_cookies: bool = False,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """把当前请求原样转发到 legacy 上游，并回传其状态码与响应体。"""

    outgoing = dict(headers or {})
    if forward_cookies:
        cookie = request.headers.get("cookie")
        if cookie:
            outgoing["cookie"] = cookie
    has_body = request.method not in ("GET", "HEAD", "OPTIONS")
    if has_body:
        content_type = request.headers.get("content-type")
        if content_type:
            outgoing["content-type"] = content_type
    body = await request.body() if has_body else None
    try:
        async with httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            transport=transport,
            timeout=20.0,
            trust_env=False,
        ) as client:
            upstream = await client.request(
                request.method,
                path,
                params=request.query_params,
                headers=outgoing,
                content=body,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="legacy 上游服务不可用") from exc

    response = Response(content=upstream.content, status_code=upstream.status_code)
    for name in _PASS_RESPONSE_HEADERS:
        value = upstream.headers.get(name)
        if value:
            response.headers[name] = value
    # 登录成功会返回多条 Set-Cookie，必须逐条保留。
    for cookie in upstream.headers.get_list("set-cookie"):
        response.headers.append("set-cookie", cookie)
    return response


async def forward_stream(
    request: Request,
    *,
    base_url: str,
    path: str,
    transport: httpx.AsyncBaseTransport | None = None,
    headers: Mapping[str, str] | None = None,
) -> Response:
    """转发 SSE/长连接响应，逐块回传而不做缓冲（团队运行 stream）。

    上游返回非 2xx 时按普通响应一次性回传，保持错误体与状态码不变。
    """

    outgoing = dict(headers or {})
    has_body = request.method not in ("GET", "HEAD", "OPTIONS")
    if has_body:
        content_type = request.headers.get("content-type")
        if content_type:
            outgoing["content-type"] = content_type
    body = await request.body() if has_body else None
    client = httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        transport=transport,
        timeout=20.0,
        trust_env=False,
    )
    upstream_request = client.build_request(
        request.method,
        path,
        params=request.query_params,
        headers=outgoing,
        content=body,
    )
    try:
        upstream = await client.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail="legacy 上游服务不可用") from exc

    response_headers = {
        name: value
        for name in _PASS_RESPONSE_HEADERS
        if (value := upstream.headers.get(name))
    }
    if upstream.status_code >= 400:
        content = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        return Response(
            content=content,
            status_code=upstream.status_code,
            headers=response_headers,
        )

    async def chunks() -> AsyncIterator[bytes]:
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        chunks(),
        status_code=upstream.status_code,
        headers=response_headers,
    )
