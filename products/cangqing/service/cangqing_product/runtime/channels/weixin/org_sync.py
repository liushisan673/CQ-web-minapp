"""微信个人号：明确不支持企业组织同步（边界 4）。"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.channels.org_sync import (
    ExternalDepartment,
    ExternalMember,
    OrgSyncAdapter,
    OrgSyncError,
)


class WeixinOrgSyncAdapter(OrgSyncAdapter):
    channel = "weixin"

    def __init__(
        self, credentials: dict[str, Any] | None = None, *,
        http_client: Any | None = None,
    ) -> None:
        self.credentials = dict(credentials or {})
        self.http_client = http_client

    async def fetch(self) -> tuple[list[ExternalDepartment], list[ExternalMember]]:
        raise OrgSyncError(
            "unsupported", "微信个人号不支持企业组织同步（仅支持企业微信/飞书/钉钉）", 400,
        )
