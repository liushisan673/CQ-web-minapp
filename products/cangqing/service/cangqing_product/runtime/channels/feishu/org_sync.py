"""飞书 / Lark 组织同步适配器（边界 4）。

使用应用凭据获取 ``tenant_access_token``，调用通讯录 v3 接口（需要
``contact:department.base:readonly``、``contact:user.base:readonly``）：

- ``GET /open-apis/contact/v3/departments``
- ``GET /open-apis/contact/v3/users``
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

logger = logging.getLogger("cangqing_product.runtime.channels.feishu.org_sync")

_DOMAIN = {
    "feishu": "https://open.feishu.cn",
    "lark": "https://open.larksuite.com",
}
_PERMISSION_CODES = {
    99991672, 99991679, 99991668, 41050, 41051, 41052, 41054, 41055, 41056,
}
_CREDENTIAL_CODES = {10002, 10003, 10014, 10015}


class FeishuOrgSyncAdapter(OrgSyncAdapter):
    channel = "feishu"

    def __init__(
        self, credentials: dict[str, Any] | None, *,
        http_client: Any | None = None,
    ) -> None:
        creds = dict(credentials or {})
        self.app_id = str(creds.get("app_id") or "").strip()
        self.app_secret = str(creds.get("app_secret") or "").strip()
        if not self.app_id or not self.app_secret:
            raise OrgSyncError(
                "credentials_missing",
                "飞书缺少公司级应用凭据：app_id / app_secret（请配置公司级自建应用账号）",
                400,
            )
        domain = str(creds.get("domain") or "feishu").strip().rstrip("/")
        base_url = str(creds.get("base_url") or "").strip().rstrip("/")
        if not base_url:
            base_url = (
                domain
                if domain.startswith("http://") or domain.startswith("https://")
                else _DOMAIN.get(domain, _DOMAIN["feishu"])
            )
        self.base_url = base_url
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
        headers: dict[str, str] | None = None,
        token_request: bool = False,
    ) -> dict[str, Any]:
        try:
            response = await self._http.request(
                method,
                f"{self.base_url}{path}",
                params=params,
                json=body,
                headers=headers or {},
            )
        except httpx.HTTPError as exc:
            raise OrgSyncError(
                "upstream_error", f"飞书接口请求失败（{action}）：{exc}", 502,
            ) from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise OrgSyncError(
                "upstream_error",
                f"飞书接口返回非 JSON 响应（{action}）：HTTP {response.status_code}",
                502,
            ) from exc
        if not isinstance(payload, dict):
            raise OrgSyncError(
                "upstream_error", f"飞书接口返回结构异常（{action}）", 502,
            )
        code = _int_code(payload.get("code"))
        if code != 0:
            raise _map_error(code, str(payload.get("msg") or payload.get("message") or ""), action, token_request)
        if response.status_code >= 400:
            raise OrgSyncError(
                "upstream_error",
                f"飞书接口失败（{action}）：HTTP {response.status_code}",
                502,
            )
        return payload

    async def _ensure_token(self) -> str:
        if self._token:
            return self._token
        payload = await self._request_json(
            "POST",
            "/open-apis/auth/v3/tenant_access_token/internal",
            action="获取 tenant_access_token",
            body={"app_id": self.app_id, "app_secret": self.app_secret},
            token_request=True,
        )
        token = str(payload.get("tenant_access_token") or "").strip()
        if not token:
            raise OrgSyncError(
                "upstream_error", "飞书未返回 tenant_access_token", 502,
            )
        self._token = token
        return token

    async def _get(
        self, path: str, params: dict[str, Any], *, action: str,
    ) -> dict[str, Any]:
        token = await self._ensure_token()
        return await self._request_json(
            "GET", path, action=action, params=params,
            headers={"Authorization": f"Bearer {token}"},
        )

    async def fetch(self) -> tuple[list[ExternalDepartment], list[ExternalMember]]:
        out_depts: list[ExternalDepartment] = []
        seen_depts: set[str] = set()
        queue = ["0"]
        while queue:
            parent = queue.pop(0)
            page_token = ""
            while True:
                params: dict[str, Any] = {
                    "parent_department_id": parent,
                    "department_id_type": "open_department_id",
                    "page_size": 50,
                }
                if page_token:
                    params["page_token"] = page_token
                payload = await self._get(
                    "/open-apis/contact/v3/departments", params,
                    action="获取部门列表",
                )
                data = payload.get("data") or {}
                for item in data.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    dept_id = str(
                        item.get("open_department_id")
                        or item.get("department_id")
                        or ""
                    ).strip()
                    if not dept_id or dept_id in seen_depts:
                        continue
                    seen_depts.add(dept_id)
                    out_depts.append(
                        ExternalDepartment(
                            external_dept_id=dept_id,
                            external_parent_id=str(
                                item.get("parent_department_id") or parent
                            ).strip(),
                            name=str(item.get("name") or ""),
                            sort_order=_int_code(item.get("order")),
                        )
                    )
                    queue.append(dept_id)
                if not data.get("has_more"):
                    break
                page_token = str(data.get("page_token") or "").strip()
                if not page_token:
                    break

        members: dict[str, dict[str, Any]] = {}
        for dept in out_depts:
            page_token = ""
            while True:
                params = {
                    "department_id": dept.external_dept_id,
                    "department_id_type": "open_department_id",
                    "user_id_type": "open_id",
                    "page_size": 50,
                }
                if page_token:
                    params["page_token"] = page_token
                payload = await self._get(
                    "/open-apis/contact/v3/users", params,
                    action="获取成员列表",
                )
                data = payload.get("data") or {}
                for item in data.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    open_id = str(
                        item.get("open_id") or item.get("user_id") or ""
                    ).strip()
                    if not open_id:
                        continue
                    bucket = members.setdefault(open_id, {
                        "external_user_id": open_id,
                        "name": str(item.get("name") or ""),
                        "external_union_id": str(item.get("union_id") or "").strip(),
                        "dept_ids": [],
                        "primary_dept_id": "",
                    })
                    if item.get("name"):
                        bucket["name"] = str(item["name"])
                    if item.get("union_id") and not bucket["external_union_id"]:
                        bucket["external_union_id"] = str(item["union_id"]).strip()
                    dept_ids = [
                        str(value).strip()
                        for value in (item.get("department_ids") or [])
                        if str(value).strip()
                    ] or [dept.external_dept_id]
                    for dept_id in dept_ids:
                        if dept_id not in bucket["dept_ids"]:
                            bucket["dept_ids"].append(dept_id)
                    primary = str(item.get("primary_department_id") or "").strip()
                    if primary and not bucket["primary_dept_id"]:
                        bucket["primary_dept_id"] = primary
                if not data.get("has_more"):
                    break
                page_token = str(data.get("page_token") or "").strip()
                if not page_token:
                    break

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


def _map_error(code: int, msg: str, action: str, token_request: bool) -> OrgSyncError:
    text = msg.lower()
    if code in _PERMISSION_CODES or "permission" in text or "权限" in msg:
        return OrgSyncError(
            "permission_denied",
            f"飞书通讯录权限不足（{action}）：{code} {msg}".strip(),
            403,
        )
    if token_request and (
        code in _CREDENTIAL_CODES
        or "app_id" in text or "app_secret" in text
        or "appid" in text or "secret" in text
    ):
        return OrgSyncError(
            "credentials_invalid",
            f"飞书应用凭据无效：{code} {msg}".strip(),
            400,
        )
    return OrgSyncError(
        "upstream_error",
        f"飞书接口失败（{action}）：{code} {msg}".strip(),
        502,
    )
