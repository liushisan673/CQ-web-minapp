"""企微通讯录只读客户端与工具（P0）。

只读接口：

- ``GET /cgi-bin/department/list``
- ``GET /cgi-bin/user/get``
- ``GET /cgi-bin/user/simplelist``
- ``GET /cgi-bin/user/list``
- ``GET /cgi-bin/tag/list``

企微没有全局成员搜索接口，``search_users`` 按部门枚举 ``simplelist`` 建本地索引，
索引与部门列表按 TTL 缓存（默认 300 秒）。手机号/邮箱按 Node 版本同样脱敏。
"""

from __future__ import annotations

import time
from typing import Any

from cangqing_product.runtime.wecom.client import WecomClient
from cangqing_product.runtime.wecom.errors import WecomError

DEFAULT_CACHE_TTL_SECONDS = 300.0
MAX_SEARCH_LIMIT = 50


def _mask_mobile(value: str) -> str:
    text = str(value or "")
    if len(text) < 7:
        return "***" if text else ""
    return f"{text[:3]}****{text[-4:]}"


def _mask_email(value: str) -> str:
    text = str(value or "")
    if "@" not in text:
        return "***" if text else ""
    local, domain = text.split("@", 1)
    head = local[:1] if local else ""
    return f"{head}***@{domain}"


def _numbers(values: Any) -> list[int]:
    if not isinstance(values, list):
        return []
    out: list[int] = []
    for item in values:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


class WecomContacts:
    """通讯录只读客户端（复用 ``WecomClient`` 的 token 与 HTTP 连接）。"""

    def __init__(
        self,
        client: WecomClient,
        *,
        cache_ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        now: Callable[[], float] | None = None,
    ) -> None:
        self.client = client
        self.cache_ttl_seconds = max(0.0, float(cache_ttl_seconds))
        self._now = now or time.monotonic
        self._departments_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._users_cache: tuple[float, list[dict[str, Any]]] | None = None

    # ------------------------------------------------------------------ 部门
    async def list_departments(self) -> list[dict[str, Any]]:
        cached = self._departments_cache
        if cached and self._now() - cached[0] < self.cache_ttl_seconds:
            return cached[1]
        payload = await self.client.get_json("/cgi-bin/department/list")
        rows = payload.get("department")
        items: list[dict[str, Any]] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            try:
                department_id = int(row.get("id") or 0)
            except (TypeError, ValueError):
                continue
            items.append(
                {
                    "id": department_id,
                    "name": str(row.get("name") or ""),
                    "parent_id": int(row.get("parentid") or 0),
                    **({"order": int(row["order"])} if row.get("order") is not None else {}),
                }
            )
        self._departments_cache = (self._now(), items)
        return items

    async def list_tags(self) -> list[dict[str, Any]]:
        payload = await self.client.get_json("/cgi-bin/tag/list")
        rows = payload.get("taglist")
        items: list[dict[str, Any]] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            try:
                tag_id = int(row.get("tagid") or 0)
            except (TypeError, ValueError):
                continue
            items.append({"id": tag_id, "name": str(row.get("tagname") or "")})
        return items

    # ------------------------------------------------------------------ 成员
    async def get_user(self, userid: str) -> dict[str, Any]:
        value = str(userid or "").strip()
        if not value:
            raise WecomError("INVALID_REQUEST", "userid 不能为空")
        payload = await self.client.get_json("/cgi-bin/user/get", {"userid": value})
        return {
            "userid": str(payload.get("userid") or value),
            "name": str(payload.get("name") or ""),
            "department_ids": _numbers(payload.get("department")),
            **({"mobile": _mask_mobile(str(payload["mobile"]))} if payload.get("mobile") else {}),
            **({"email": _mask_email(str(payload["email"]))} if payload.get("email") else {}),
            **({"position": str(payload["position"])} if payload.get("position") else {}),
            **({"status": int(payload["status"])} if payload.get("status") is not None else {}),
            **({"alias": str(payload["alias"])} if payload.get("alias") else {}),
        }

    async def list_simple_users(
        self, department_id: int, *, fetch_child: bool = False,
    ) -> list[dict[str, Any]]:
        payload = await self.client.get_json(
            "/cgi-bin/user/simplelist",
            {
                "department_id": int(department_id),
                "fetch_child": 1 if fetch_child else 0,
            },
        )
        rows = payload.get("userlist")
        items: list[dict[str, Any]] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            userid = str(row.get("userid") or "")
            if not userid:
                continue
            items.append(
                {
                    "userid": userid,
                    "name": str(row.get("name") or ""),
                    "department_ids": _numbers(row.get("department")),
                }
            )
        return items

    async def list_detail_users(
        self, department_id: int, *, fetch_child: bool = False,
    ) -> list[dict[str, Any]]:
        payload = await self.client.get_json(
            "/cgi-bin/user/list",
            {
                "department_id": int(department_id),
                "fetch_child": 1 if fetch_child else 0,
            },
        )
        rows = payload.get("userlist")
        items: list[dict[str, Any]] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            userid = str(row.get("userid") or "")
            if not userid:
                continue
            item: dict[str, Any] = {
                "userid": userid,
                "name": str(row.get("name") or ""),
                "department_ids": _numbers(row.get("department")),
                **({"mobile": _mask_mobile(str(row["mobile"]))} if row.get("mobile") else {}),
                **({"email": _mask_email(str(row["email"]))} if row.get("email") else {}),
                **({"position": str(row["position"])} if row.get("position") else {}),
            }
            if row.get("main_department") is not None:
                main = _numbers([row.get("main_department")])
                if main and main[0] > 0:
                    item["main_department"] = main[0]
            if row.get("unionid"):
                item["unionid"] = str(row["unionid"])
            items.append(item)
        return items

    # ------------------------------------------------------------------ 搜索
    async def search_users(
        self, query: str, *, limit: int = 20, department_id: int | None = None,
    ) -> list[dict[str, Any]]:
        keyword = str(query or "").strip()
        size = min(max(int(limit or 20), 1), MAX_SEARCH_LIMIT)
        if department_id is not None:
            users = await self.list_simple_users(int(department_id), fetch_child=True)
        else:
            users = await self._user_index()
        return _rank_users(users, keyword)[:size]

    async def _user_index(self) -> list[dict[str, Any]]:
        cached = self._users_cache
        if cached and self._now() - cached[0] < self.cache_ttl_seconds:
            return cached[1]
        departments = await self.list_departments()
        targets = [item["id"] for item in departments if int(item.get("id") or 0) > 0] or [1]
        merged: dict[str, dict[str, Any]] = {}
        for department_id in targets:
            for user in await self.list_simple_users(department_id, fetch_child=False):
                existing = merged.get(user["userid"])
                if existing is None:
                    merged[user["userid"]] = dict(user)
                else:
                    existing["department_ids"] = sorted(
                        set(existing.get("department_ids", [])) | set(user.get("department_ids", []))
                    )
        users = list(merged.values())
        self._users_cache = (self._now(), users)
        return users


def _rank_users(users: list[dict[str, Any]], keyword: str) -> list[dict[str, Any]]:
    if not keyword:
        return list(users)
    lowered = keyword.lower()

    def score(user: dict[str, Any]) -> tuple[int, str]:
        userid = str(user.get("userid") or "").lower()
        name = str(user.get("name") or "").lower()
        if userid == lowered or name == lowered:
            return (0, userid)
        if userid.startswith(lowered) or name.startswith(lowered):
            return (1, userid)
        if lowered in userid or lowered in name:
            return (2, userid)
        return (3, userid)

    ranked = [item for item in users if score(item)[0] < 3]
    ranked.sort(key=score)
    return ranked
