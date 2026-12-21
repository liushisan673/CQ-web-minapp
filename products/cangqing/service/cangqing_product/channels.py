"""W5：渠道、渠道账号与连接器门面（docs/73 §4 W5）。

渠道插件、凭据（AES-GCM 加密落库）、外部身份映射、多实例账号仍由 legacy
**channel 组件**（8002）持有，MCP 连接器由 legacy kernel（8001）持有；产品
服务只搬入口，状态码与错误体保持与旧入口一致：

- 渠道：``GET /channels``（清单 + 账号）、``PUT /channels/{name}/config``、
  ``POST /channels/{name}/connect/{start|poll|cancel}``；
- 身份映射：``GET /channel-identities``、``PUT /channel-identities/bind``；
- 多实例账号：``POST /channel-accounts``、``PATCH|DELETE /channel-accounts/{id}``；
- 连接器：``/connectors`` 增删改查与 ``POST /connectors/{name}/test``。

同时注册旧控制台路径（``/api/kernel/*``）作为兼容别名，W6 迁移控制台时可
直接切换上游。管理写操作的角色闸门由产品服务 ``identity_guard`` 复刻网关
行为，审计留痕仍由 legacy 组件完成。
"""

from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, Request, Response

from cangqing_product.identity import identity_guard
from cangqing_product.legacy_proxy import forward_request


def create_channels_router(
    *,
    channel_base_url: str | None = None,
    channel_transport: httpx.AsyncBaseTransport | None = None,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    channel_url = channel_base_url or os.environ.get(
        "CQ_CHANNEL_URL", "http://127.0.0.1:8002"
    )
    kernel_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    router = APIRouter()

    async def _channel(request: Request, path: str) -> Response:
        headers, error = identity_guard(request)
        if error is not None:
            return error
        return await forward_request(
            request,
            base_url=channel_url,
            path=path,
            transport=channel_transport,
            headers=headers,
        )

    async def _kernel(request: Request, path: str) -> Response:
        headers, error = identity_guard(request)
        if error is not None:
            return error
        return await forward_request(
            request,
            base_url=kernel_url,
            path=path,
            transport=kernel_transport,
            headers=headers,
        )

    async def _public_channel(request: Request, path: str) -> Response:
        """企微平台回调等公开入口：不走控制台身份闸门，由签名校验兜底。"""
        return await forward_request(
            request,
            base_url=channel_url,
            path=path,
            transport=channel_transport,
            headers={},
        )

    # --------------------------------------------------------------- 渠道清单
    @router.get("/api/channels")
    @router.get("/api/kernel/channels", include_in_schema=False)
    async def list_channels(request: Request) -> Response:
        return await _channel(request, "/channels")

    @router.put("/api/channels/{name}/config")
    @router.put(
        "/api/kernel/channels/{name}/config", include_in_schema=False
    )
    async def upsert_channel_config(request: Request, name: str) -> Response:
        return await _channel(request, f"/channels/{name}/config")

    # ------------------------------------------- 渠道回调（通用，docs/85 §17）
    @router.get("/api/channels/{channel_name}/callback")
    @router.post("/api/channels/{channel_name}/callback")
    async def channel_callback(request: Request, channel_name: str) -> Response:
        return await _public_channel(
            request, f"/channels/{channel_name}/callback"
        )

    # --------------------------------------------------------------- 主动出站
    @router.post("/api/channels/{name}/messages")
    @router.post(
        "/api/kernel/channels/{name}/messages", include_in_schema=False
    )
    async def send_channel_message(request: Request, name: str) -> Response:
        return await _channel(request, f"/channels/{name}/messages")

    @router.get("/api/channel-messages")
    @router.get("/api/kernel/channel-messages", include_in_schema=False)
    async def list_channel_messages(request: Request) -> Response:
        return await _channel(request, "/channel-messages")

    @router.post("/api/channel-messages/{message_id}/retry")
    @router.post(
        "/api/kernel/channel-messages/{message_id}/retry",
        include_in_schema=False,
    )
    async def retry_channel_message(request: Request, message_id: str) -> Response:
        return await _channel(request, f"/channel-messages/{message_id}/retry")

    # ----------------------------------------------------------- 扫码/授权连接
    @router.post("/api/channels/{name}/connect/start")
    @router.post(
        "/api/kernel/channels/{name}/connect/start", include_in_schema=False
    )
    async def channel_connect_start(request: Request, name: str) -> Response:
        return await _channel(request, f"/channels/{name}/connect/start")

    @router.post("/api/channels/{name}/connect/poll")
    @router.post(
        "/api/kernel/channels/{name}/connect/poll", include_in_schema=False
    )
    async def channel_connect_poll(request: Request, name: str) -> Response:
        return await _channel(request, f"/channels/{name}/connect/poll")

    @router.post("/api/channels/{name}/connect/cancel")
    @router.post(
        "/api/kernel/channels/{name}/connect/cancel", include_in_schema=False
    )
    async def channel_connect_cancel(request: Request, name: str) -> Response:
        return await _channel(request, f"/channels/{name}/connect/cancel")

    # ------------------------------------------------------ 外部平台部门映射（P3）
    @router.get("/api/channel-departments")
    @router.get("/api/kernel/channel-departments", include_in_schema=False)
    async def list_channel_departments(request: Request) -> Response:
        return await _channel(request, "/channel-departments")

    @router.put("/api/channel-departments/bind")
    @router.put(
        "/api/kernel/channel-departments/bind", include_in_schema=False
    )
    async def bind_channel_department(request: Request) -> Response:
        return await _channel(request, "/channel-departments/bind")

    @router.delete("/api/channel-departments/{channel}/{external_dept_id}")
    @router.delete(
        "/api/kernel/channel-departments/{channel}/{external_dept_id}",
        include_in_schema=False,
    )
    async def remove_channel_department(
        request: Request, channel: str, external_dept_id: str,
    ) -> Response:
        return await _channel(
            request, f"/channel-departments/{channel}/{external_dept_id}"
        )

    # ---------------------------------------------- 外部平台部门树同步（边界 4）
    @router.post("/api/channel-org/sync/{channel}")
    @router.post(
        "/api/kernel/channel-org/sync/{channel}", include_in_schema=False,
    )
    async def sync_channel_org(request: Request, channel: str) -> Response:
        return await _channel(request, f"/channel-org/sync/{channel}")

    # ------------------------------------------------------------ 外部身份映射
    @router.get("/api/channel-identities")
    @router.get("/api/kernel/channel-identities", include_in_schema=False)
    async def list_channel_identities(request: Request) -> Response:
        return await _channel(request, "/channel-identities")

    @router.put("/api/channel-identities/bind")
    @router.put(
        "/api/kernel/channel-identities/bind", include_in_schema=False
    )
    async def bind_channel_identity(request: Request) -> Response:
        return await _channel(request, "/channel-identities/bind")

    # ------------------------------------------------------------ 多实例账号
    @router.post("/api/channel-accounts")
    @router.post("/api/kernel/channel-accounts", include_in_schema=False)
    async def create_channel_account(request: Request) -> Response:
        return await _channel(request, "/channel-accounts")

    @router.patch("/api/channel-accounts/{account_id}")
    @router.patch(
        "/api/kernel/channel-accounts/{account_id}", include_in_schema=False
    )
    async def update_channel_account(request: Request, account_id: str) -> Response:
        return await _channel(request, f"/channel-accounts/{account_id}")

    @router.delete("/api/channel-accounts/{account_id}")
    @router.delete(
        "/api/kernel/channel-accounts/{account_id}", include_in_schema=False
    )
    async def delete_channel_account(request: Request, account_id: str) -> Response:
        return await _channel(request, f"/channel-accounts/{account_id}")

    # ---------------------------------------------------- 账号成员授权（P2）
    @router.get("/api/channel-accounts/{account_id}/members")
    @router.get(
        "/api/kernel/channel-accounts/{account_id}/members",
        include_in_schema=False,
    )
    async def list_account_members(request: Request, account_id: str) -> Response:
        return await _channel(request, f"/channel-accounts/{account_id}/members")

    @router.post("/api/channel-accounts/{account_id}/members")
    @router.post(
        "/api/kernel/channel-accounts/{account_id}/members",
        include_in_schema=False,
    )
    async def add_account_member(request: Request, account_id: str) -> Response:
        return await _channel(request, f"/channel-accounts/{account_id}/members")

    @router.delete("/api/channel-accounts/{account_id}/members/{user_id}")
    @router.delete(
        "/api/kernel/channel-accounts/{account_id}/members/{user_id}",
        include_in_schema=False,
    )
    async def remove_account_member(
        request: Request, account_id: str, user_id: str,
    ) -> Response:
        return await _channel(
            request, f"/channel-accounts/{account_id}/members/{user_id}"
        )

    # ------------------------------------------------ 账号统一授权（user/department）
    @router.get("/api/channel-accounts/{account_id}/grants")
    @router.get(
        "/api/kernel/channel-accounts/{account_id}/grants",
        include_in_schema=False,
    )
    async def list_account_grants(request: Request, account_id: str) -> Response:
        return await _channel(request, f"/channel-accounts/{account_id}/grants")

    @router.put("/api/channel-accounts/{account_id}/grants")
    @router.put(
        "/api/kernel/channel-accounts/{account_id}/grants",
        include_in_schema=False,
    )
    async def update_account_grants(request: Request, account_id: str) -> Response:
        return await _channel(request, f"/channel-accounts/{account_id}/grants")

    @router.delete("/api/channel-accounts/{account_id}/grants")
    @router.delete(
        "/api/kernel/channel-accounts/{account_id}/grants",
        include_in_schema=False,
    )
    async def delete_account_grant(request: Request, account_id: str) -> Response:
        return await _channel(request, f"/channel-accounts/{account_id}/grants")

    @router.delete(
        "/api/channel-accounts/{account_id}/grants/{principal_type}/{principal_id}"
    )
    async def delete_account_grant_path(
        request: Request, account_id: str, principal_type: str, principal_id: str,
    ) -> Response:
        return await _channel(
            request,
            f"/channel-accounts/{account_id}/grants/{principal_type}/{principal_id}",
        )

    # ------------------------------------------------ 账号级扫码/授权连接
    @router.post("/api/channel-accounts/{account_id}/connect/start")
    @router.post(
        "/api/kernel/channel-accounts/{account_id}/connect/start",
        include_in_schema=False,
    )
    async def account_connect_start(request: Request, account_id: str) -> Response:
        return await _channel(
            request, f"/channel-accounts/{account_id}/connect/start"
        )

    @router.post("/api/channel-accounts/{account_id}/connect/poll")
    @router.post(
        "/api/kernel/channel-accounts/{account_id}/connect/poll",
        include_in_schema=False,
    )
    async def account_connect_poll(request: Request, account_id: str) -> Response:
        return await _channel(
            request, f"/channel-accounts/{account_id}/connect/poll"
        )

    @router.post("/api/channel-accounts/{account_id}/connect/cancel")
    @router.post(
        "/api/kernel/channel-accounts/{account_id}/connect/cancel",
        include_in_schema=False,
    )
    async def account_connect_cancel(request: Request, account_id: str) -> Response:
        return await _channel(
            request, f"/channel-accounts/{account_id}/connect/cancel"
        )

    # ---------------------------------------------------------------- 连接器
    @router.get("/api/connectors")
    @router.get("/api/kernel/connectors", include_in_schema=False)
    async def list_connectors(request: Request) -> Response:
        return await _kernel(request, "/connectors")

    @router.post("/api/connectors")
    @router.post("/api/kernel/connectors", include_in_schema=False)
    async def create_connector(request: Request) -> Response:
        return await _kernel(request, "/connectors")

    @router.put("/api/connectors/{name}")
    @router.put("/api/kernel/connectors/{name}", include_in_schema=False)
    async def update_connector(request: Request, name: str) -> Response:
        return await _kernel(request, f"/connectors/{name}")

    @router.delete("/api/connectors/{name}")
    @router.delete("/api/kernel/connectors/{name}", include_in_schema=False)
    async def delete_connector(request: Request, name: str) -> Response:
        return await _kernel(request, f"/connectors/{name}")

    @router.post("/api/connectors/{name}/test")
    @router.post(
        "/api/kernel/connectors/{name}/test", include_in_schema=False
    )
    async def test_connector(request: Request, name: str) -> Response:
        return await _kernel(request, f"/connectors/{name}/test")

    return router
