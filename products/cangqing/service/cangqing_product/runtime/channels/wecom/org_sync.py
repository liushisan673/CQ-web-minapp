"""企业微信组织同步适配器（边界 4）。

复用 ``runtime/wecom/contacts.py`` 的部门树 / 成员接口，凭据来自
``channel_account(mode=app, scope=company)`` 的加密凭据（corp_id + app_secret）。
"""

from __future__ import annotations

import logging
from typing import Any

from cangqing_product.runtime.channels.org_sync import (
    ExternalDepartment,
    ExternalMember,
    OrgSyncAdapter,
    OrgSyncError,
)
from cangqing_product.runtime.wecom.client import (
    DEFAULT_BASE_URL,
    DEFAULT_TIMEOUT_SECONDS,
    WecomClient,
)
from cangqing_product.runtime.wecom.contacts import WecomContacts
from cangqing_product.runtime.wecom.errors import WecomError

logger = logging.getLogger("cangqing_product.runtime.channels.wecom.org_sync")

_PERMISSION_ERRCODES = ("48002", "60011")
_CREDENTIAL_ERRCODES = ("40001", "40013", "40014")


class WecomOrgSyncAdapter(OrgSyncAdapter):
    channel = "wecom"

    def __init__(
        self, credentials: dict[str, Any] | None, *,
        http_client: Any | None = None,
    ) -> None:
        creds = dict(credentials or {})
        corp_id = str(creds.get("corp_id") or "").strip()
        app_secret = str(creds.get("app_secret") or "").strip()
        if not corp_id or not app_secret:
            raise OrgSyncError(
                "credentials_missing",
                "企业微信缺少公司级应用凭据：corp_id / app_secret（请配置公司级自建应用账号）",
                400,
            )
        try:
            agent_id = int(creds.get("agent_id") or 0)
        except (TypeError, ValueError):
            agent_id = 0
        try:
            timeout = float(creds.get("timeout") or DEFAULT_TIMEOUT_SECONDS)
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT_SECONDS
        trust_env_raw = creds.get("trust_env")
        trust_env = (
            None
            if trust_env_raw is None
            else str(trust_env_raw).strip().lower() in ("1", "true", "yes", "on")
        )
        self._client = WecomClient(
            corp_id,
            app_secret,
            agent_id=agent_id,
            base_url=str(creds.get("base_url") or DEFAULT_BASE_URL),
            timeout=timeout,
            http_client=http_client,
            trust_env=trust_env,
        )

    async def aclose(self) -> None:
        try:
            await self._client.aclose()
        except Exception:  # noqa: BLE001
            pass

    async def fetch(self) -> tuple[list[ExternalDepartment], list[ExternalMember]]:
        contacts = WecomContacts(self._client, cache_ttl_seconds=0)
        try:
            departments = await contacts.list_departments()
            out_depts: list[ExternalDepartment] = []
            for row in departments:
                dept_id = str(row.get("id") or "").strip()
                if not dept_id:
                    continue
                out_depts.append(
                    ExternalDepartment(
                        external_dept_id=dept_id,
                        external_parent_id=(
                            str(row["parent_id"]).strip()
                            if row.get("parent_id") is not None else ""
                        ),
                        name=str(row.get("name") or ""),
                        sort_order=int(row.get("order") or 0),
                    )
                )

            members: dict[str, dict[str, Any]] = {}
            for dept in out_depts:
                try:
                    dept_num = int(dept.external_dept_id)
                except (TypeError, ValueError):
                    continue
                detail = await contacts.list_detail_users(dept_num, fetch_child=False)
                for row in detail:
                    userid = str(row.get("userid") or "").strip()
                    if not userid:
                        continue
                    bucket = members.setdefault(userid, {
                        "external_user_id": userid,
                        "name": str(row.get("name") or ""),
                        "external_union_id": str(row.get("unionid") or ""),
                        "dept_ids": [],
                        "primary_dept_id": "",
                    })
                    if row.get("name"):
                        bucket["name"] = str(row["name"])
                    if row.get("unionid") and not bucket["external_union_id"]:
                        bucket["external_union_id"] = str(row["unionid"])
                    for dept_id in row.get("department_ids") or []:
                        key = str(dept_id)
                        if key and key not in bucket["dept_ids"]:
                            bucket["dept_ids"].append(key)
                    main = row.get("main_department")
                    if main and not bucket["primary_dept_id"]:
                        bucket["primary_dept_id"] = str(main)
            out_members = []
            for bucket in members.values():
                if not bucket["primary_dept_id"] and bucket["dept_ids"]:
                    bucket["primary_dept_id"] = bucket["dept_ids"][0]
                out_members.append(ExternalMember(**bucket))
            return out_depts, out_members
        except WecomError as exc:
            raise _map_wecom_error(exc) from exc


def _map_wecom_error(exc: WecomError) -> OrgSyncError:
    message = str(exc.message or "")
    if exc.code == "RATE_LIMITED":
        return OrgSyncError("rate_limited", f"企业微信通讯录接口限流：{message}", 429)
    if any(code in message for code in _PERMISSION_ERRCODES) or "permission" in message.lower():
        return OrgSyncError(
            "permission_denied", f"企业微信通讯录权限不足：{message}", 403,
        )
    if any(code in message for code in _CREDENTIAL_ERRCODES) or "corpsecret" in message.lower():
        return OrgSyncError(
            "credentials_invalid", f"企业微信应用凭据无效：{message}", 400,
        )
    return OrgSyncError("upstream_error", f"企业微信通讯录拉取失败：{message}", 502)
