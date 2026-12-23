"""钉钉组织同步适配器（边界 4）。

使用自建应用凭据（client_id / client_secret，即 appkey / appsecret）换取
access_token，调用通讯录 v2 接口：

- ``POST /topapi/v2/department/listsub``
- ``POST /topapi/v2/user/list``（cursor 分页）
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from cangqing_product.runtime.channels.org_sync import (
    ExternalDepartment,
    ExternalMember,
    OrgSyncAdapter,
    OrgSyncError,
)

logger = logging.getLogger("cangqing_product.runtime.channels.dingtalk.org_sync")

_DEFAULT_BASE_URL = "https://oapi.dingtalk.com"
_ROOT_DEPT_ID = "1"
_PERMISSION_CODES = {88, 89, 60011}
_CREDENTIAL_ERRCODES = {40001, 40013, 40089}


class DingTalkOrgSyncAdapter(OrgSyncAdapter):
    channel = "dingtalk"

    def __init__(
        self, credentials: dict[str, Any] | None, *,
        http_client: Any | None = None,
    ) -> None:
        creds = dict(credentials or {})
        self.client_id = str(
            creds.get("client_id") or creds.get("app_key") or ""
        ).strip()
        self.client_secret = str(
            creds.get("client_secret") or creds.get("app_secret") or ""
        ).strip()
        if not self.client_id or not self.client_secret:
            raise OrgSyncError(
                "credentials_missing",
                "钉钉缺少公司级应用凭据：client_id / client_secret（请配置公司级自建应用账号）",
                400,
            )
        self.base_url = str(
            creds.get("base_url") or _DEFAULT_BASE_URL
        ).strip().rstrip("/")
        try:
            timeout = float(creds.get("timeout") or 15.0)
        except (TypeError, ValueError):
            timeout = 15.0
        self._owns_http = http_client is None
        self._http = http_client or httpx.AsyncClient(
            timeout=timeout, trust_env=False,
        )
        self._token = ""

    async def aclose(self) -> None:
        if self._owns_http:
            try:
                await self._http.aclose()
            except Exception:  # noqa: BLE001
                pass

    async def _request_json(
        self, method: str, path: str, *, action: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        token_request: bool = False,
    ) -> dict[str, Any]:
        query = dict(params or {})
        if not token_request:
            query["access_token"] = await self._ensure_token()
        try:
            response = await self._http.request(
                method, f"{self.base_url}{path}", params=query, json=body,
            )
        except httpx.HTTPError as exc:
            raise OrgSyncError(
                "upstream_error", f"钉钉接口请求失败（{action}）：{exc}", 502,
            ) from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise OrgSyncError(
                "upstream_error",
                f"钉钉接口返回非 JSON 响应（{action}）：HTTP {response.status_code}",
                502,
            ) from exc
        if not isinstance(payload, dict):
            raise OrgSyncError(
                "upstream_error", f"钉钉接口返回结构异常（{action}）", 502,
            )
        errcode = _int_code(payload.get("errcode"))
        if errcode != 0:
            raise _map_error(
                errcode, str(payload.get("errmsg") or ""), action, token_request,
            )
        if response.status_code >= 400:
            raise OrgSyncError(
                "upstream_error",
                f"钉钉接口失败（{action}）：HTTP {response.status_code}",
                502,
            )
        return payload

    async def _ensure_token(self) -> str:
        if self._token:
            return self._token
        payload = await self._request_json(
            "GET", "/gettoken", action="获取 access_token",
            params={"appkey": self.client_id, "appsecret": self.client_secret},
            token_request=True,
        )
        token = str(payload.get("access_token") or "").strip()
        if not token:
            raise OrgSyncError("upstream_error", "钉钉未返回 access_token", 502)
        self._token = token
        return token

    async def fetch(self) -> tuple[list[ExternalDepartment], list[ExternalMember]]:
        out_depts: list[ExternalDepartment] = []
        dept_ids: list[str] = []
        seen_depts: set[str] = set()
        processed_parents: set[str] = set()
        queue = [_ROOT_DEPT_ID]
        while queue:
            parent = queue.pop(0)
            if parent in processed_parents:
                continue
            processed_parents.add(parent)
            payload = await self._request_json(
                "POST", "/topapi/v2/department/listsub",
                action="获取部门列表",
                body={"dept_id": _dept_int(parent)},
            )
            rows = payload.get("result")
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict):
                    continue
                dept_id = str(row.get("dept_id") or "").strip()
                if not dept_id:
                    continue
                if dept_id not in seen_depts:
                    seen_depts.add(dept_id)
                    out_depts.append(
                        ExternalDepartment(
                            external_dept_id=dept_id,
                            external_parent_id=str(
                                row.get("parent_id") or parent
                            ).strip(),
                            name=str(row.get("name") or ""),
                            sort_order=_int_code(row.get("order")),
                        )
                    )
                    dept_ids.append(dept_id)
                if dept_id not in processed_parents and dept_id not in queue:
                    queue.append(dept_id)

        members: dict[str, dict[str, Any]] = {}
        for dept_id in dept_ids:
            cursor = 0
            pages = 0
            while True:
                pages += 1
                if pages > 1000:
                    break
                payload = await self._request_json(
                    "POST", "/topapi/v2/user/list",
                    action="获取成员列表",
                    body={
                        "dept_id": _dept_int(dept_id),
                        "cursor": cursor,
                        "size": 100,
                    },
                )
                result = payload.get("result") or {}
                rows = result.get("list")
                for item in rows if isinstance(rows, list) else []:
                    if not isinstance(item, dict):
                        continue
                    userid = str(item.get("userid") or "").strip()
                    if not userid:
                        continue
                    bucket = members.setdefault(userid, {
                        "external_user_id": userid,
                        "name": str(item.get("name") or ""),
                        "external_union_id": str(item.get("unionid") or "").strip(),
                        "dept_ids": [],
                        "primary_dept_id": "",
                    })
                    if item.get("name"):
                        bucket["name"] = str(item["name"])
                    if item.get("unionid") and not bucket["external_union_id"]:
                        bucket["external_union_id"] = str(item["unionid"]).strip()
                    item_depts = [
                        str(value).strip()
                        for value in (item.get("dept_id_list") or [])
                        if str(value).strip()
                    ] or [dept_id]
                    for value in item_depts:
                        if value not in bucket["dept_ids"]:
                            bucket["dept_ids"].append(value)
                    primary = str(
                        item.get("primary_dept_id") or item_depts[0] or ""
                    ).strip()
                    if primary and not bucket["primary_dept_id"]:
                        bucket["primary_dept_id"] = primary
                has_more = bool(result.get("has_more"))
                next_cursor = result.get("next_cursor")
                if not has_more or next_cursor is None:
                    break
                next_cursor_int = _int_code(next_cursor)
                if next_cursor_int == cursor:
                    break
                cursor = next_cursor_int

        out_members: list[ExternalMember] = []
        for bucket in members.values():
            if not bucket["primary_dept_id"] and bucket["dept_ids"]:
                bucket["primary_dept_id"] = bucket["dept_ids"][0]
            out_members.append(ExternalMember(**bucket))
        return out_depts, out_members


def _int_code(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _dept_int(value: str) -> Any:
    text = str(value or "").strip()
    return int(text) if text.isdigit() else text


def _map_error(
    errcode: int, msg: str, action: str, token_request: bool,
) -> OrgSyncError:
    text = msg.lower()
    if (
        errcode in _PERMISSION_CODES
        or "permission" in text
        or "权限" in msg
        or "not allow" in text
    ):
        return OrgSyncError(
            "permission_denied",
            f"钉钉通讯录权限不足（{action}）：{errcode} {msg}".strip(),
            403,
        )
    if errcode in _CREDENTIAL_ERRCODES and (
        token_request
        or "appkey" in text or "appsecret" in text
        or "corpid" in text or "corpsecret" in text
    ):
        return OrgSyncError(
            "credentials_invalid",
            f"钉钉应用凭据无效：{errcode} {msg}".strip(),
            400,
        )
    if token_request and errcode in _CREDENTIAL_ERRCODES:
        return OrgSyncError(
            "credentials_invalid",
            f"钉钉应用凭据无效：{errcode} {msg}".strip(),
            400,
        )
    return OrgSyncError(
        "upstream_error",
        f"钉钉接口失败（{action}）：{errcode} {msg}".strip(),
        502,
    )
