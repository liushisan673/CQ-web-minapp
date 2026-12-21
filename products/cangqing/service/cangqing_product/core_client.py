"""Async HTTP client for the language-neutral Core OpenAPI contract."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

import httpx


class CoreAPIError(RuntimeError):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.request_id = request_id


class CoreClient:
    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        token_provider: Callable[[], str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 900.0,
    ) -> None:
        if not token and token_provider is None:
            raise ValueError("token or token_provider is required")
        self._token = token
        self._token_provider = token_provider
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout, connect=10.0),
            transport=transport,
            trust_env=False,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "CoreClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def _headers(
        self,
        *,
        idempotency_key: str | None = None,
        request_id: str | None = None,
        last_event_id: str | None = None,
    ) -> dict[str, str]:
        token = self._token_provider() if self._token_provider else self._token
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Request-Id": request_id or uuid.uuid4().hex,
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        idempotency_key: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        response = await self._client.request(
            method,
            path,
            json=json_body,
            headers=self._headers(
                idempotency_key=idempotency_key, request_id=request_id
            ),
        )
        if response.is_success:
            if not response.content:
                return {}
            return response.json()
        raise self._error(response)

    @staticmethod
    def _error(response: httpx.Response) -> CoreAPIError:
        request_id = response.headers.get("x-request-id")
        try:
            envelope = response.json()
            detail = envelope.get("error", {})
            if isinstance(detail, dict):
                return CoreAPIError(
                    response.status_code,
                    str(detail.get("code") or "core_error"),
                    str(detail.get("message") or response.text),
                    details=detail.get("details"),
                    request_id=request_id,
                )
        except (ValueError, AttributeError):
            pass
        return CoreAPIError(
            response.status_code, "core_http_error", response.text, request_id=request_id
        )

    async def create_run(
        self,
        request: Mapping[str, Any],
        *,
        idempotency_key: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/v1/runs",
            json_body=dict(request),
            idempotency_key=idempotency_key,
            request_id=request_id,
        )

    async def get_run(self, run_id: str, *, request_id: str | None = None) -> dict[str, Any]:
        return await self._request("GET", f"/v1/runs/{run_id}", request_id=request_id)

    async def cancel_run(
        self,
        run_id: str,
        *,
        reason: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/v1/runs/{run_id}/cancel",
            json_body={"reason": reason} if reason else {},
            idempotency_key=idempotency_key,
        )

    async def resume_run(
        self,
        run_id: str,
        *,
        approval_id: str,
        decision: str,
        input_data: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        if decision not in {"approved", "rejected"}:
            raise ValueError("decision must be approved or rejected")
        body: dict[str, Any] = {"approval_id": approval_id, "decision": decision}
        if input_data is not None:
            body["input"] = dict(input_data)
        return await self._request(
            "POST",
            f"/v1/runs/{run_id}/resume",
            json_body=body,
            idempotency_key=idempotency_key,
        )

    async def steer_run(self, run_id: str, message: str) -> dict[str, Any]:
        return await self._request(
            "POST", f"/v1/runs/{run_id}/steer", json_body={"message": message}
        )

    async def artifacts(self, run_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/v1/runs/{run_id}/artifacts")

    async def stream_events(
        self, run_id: str, *, last_event_id: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield decoded ``CoreEvent`` objects from an SSE response."""

        request = self._client.build_request(
            "GET",
            f"/v1/runs/{run_id}/events",
            headers=self._headers(last_event_id=last_event_id),
        )
        response = await self._client.send(request, stream=True)
        if not response.is_success:
            await response.aread()
            error = self._error(response)
            await response.aclose()
            raise error
        try:
            data_lines: list[str] = []
            async for line in response.aiter_lines():
                if line == "":
                    if data_lines:
                        raw = "\n".join(data_lines)
                        data_lines = []
                        if raw.strip() and raw.strip() != "{}":
                            yield json.loads(raw)
                    continue
                if line.startswith(":"):
                    continue
                field, _, value = line.partition(":")
                if field == "data":
                    data_lines.append(value.lstrip(" "))
            if data_lines:
                yield json.loads("\n".join(data_lines))
        finally:
            await response.aclose()
