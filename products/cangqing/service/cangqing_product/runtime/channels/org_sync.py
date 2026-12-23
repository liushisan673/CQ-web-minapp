"""外部平台部门树同步（边界 4）。

适配器：``runtime/channels/<channel>/org_sync.py``，负责从企业微信/飞书/钉钉
拉取部门树与成员；微信个人号明确不支持。同步流程：

1. 拉取外部部门/成员（不依赖本地运行实例，直接使用公司级自建应用凭据）；
2. 写外部部门快照 ``channel_external_department``（仅 apply 时写）；
3. 生成映射计划：``channel_department_binding`` → ``department.external_id``
   → 可选自动建本地部门（默认关闭）→ 未映射；
4. 成员匹配：``channel_identity``（external_user_id / union_id）→ ``auth_user``；
   未匹配成员进入待绑定列表（默认不自动建账号）；
5. apply 时只替换 ``user_department.source = channel:{channel}`` 的关系，
   手工/其他来源关系不动；外部删除/移出默认保留并标记 ``stale_at``，
   显式 ``remove_stale=True`` 才删除；
6. 单用户/单部门异常不阻断整体并记录到 ``errors``。
"""

from __future__ import annotations

import hashlib
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.storage.tenant import resolve_tenant_id

logger = logging.getLogger("cangqing_product.runtime.channels.org_sync")

SYNC_STATUS_ACTIVE = "active"
SYNC_STATUS_STALE = "stale"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class OrgSyncError(Exception):
    """组织同步业务/上游错误（带 HTTP 状态与稳定 code）。"""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        self.code = str(code or "org_sync_error")
        self.message = str(message or self.code)
        self.status_code = int(status_code)
        super().__init__(self.message)


@dataclass
class ExternalDepartment:
    external_dept_id: str
    external_parent_id: str = ""
    name: str = ""
    sort_order: int = 0


@dataclass
class ExternalMember:
    external_user_id: str
    name: str = ""
    external_union_id: str = ""
    dept_ids: list[str] = field(default_factory=list)
    primary_dept_id: str = ""


class OrgSyncAdapter(ABC):
    channel: str = ""

    @abstractmethod
    async def fetch(self) -> tuple[list[ExternalDepartment], list[ExternalMember]]:
        """拉取外部部门树与成员（只读）。"""

    async def aclose(self) -> None:
        return None


def build_org_sync_adapter(
    channel: str, credentials: dict[str, Any] | None, *,
    http_client: Any | None = None,
) -> OrgSyncAdapter:
    """按渠道构建适配器（测试可 monkeypatch 本函数注入替身）。"""
    name = str(channel or "").strip().lower()
    creds = dict(credentials or {})
    if name == "wecom":
        from cangqing_product.runtime.channels.wecom.org_sync import WecomOrgSyncAdapter

        return WecomOrgSyncAdapter(creds, http_client=http_client)
    if name == "feishu":
        from cangqing_product.runtime.channels.feishu.org_sync import FeishuOrgSyncAdapter

        return FeishuOrgSyncAdapter(creds, http_client=http_client)
    if name == "dingtalk":
        from cangqing_product.runtime.channels.dingtalk.org_sync import (
            DingTalkOrgSyncAdapter,
        )

        return DingTalkOrgSyncAdapter(creds, http_client=http_client)
    if name == "weixin":
        from cangqing_product.runtime.channels.weixin.org_sync import (
            WeixinOrgSyncAdapter,
        )

        return WeixinOrgSyncAdapter(creds, http_client=http_client)
    raise OrgSyncError("unsupported_channel", f"未注册或不支持同步的渠道: {name!r}", 400)


# ------------------------------------------------------------------ 辅助函数
def _topo_departments(items: list[ExternalDepartment]) -> list[ExternalDepartment]:
    """按父子关系拓扑排序；无法确定父级的节点作为根，环也能终止。"""
    by_id = {item.external_dept_id: item for item in items}
    children: dict[str, list[ExternalDepartment]] = {}
    roots: list[ExternalDepartment] = []
    for item in items:
        parent = item.external_parent_id
        if parent and parent in by_id and parent != item.external_dept_id:
            children.setdefault(parent, []).append(item)
        else:
            roots.append(item)
    ordered: list[ExternalDepartment] = []
    visited: set[str] = set()

    def visit(node: ExternalDepartment) -> None:
        if node.external_dept_id in visited:
            return
        visited.add(node.external_dept_id)
        ordered.append(node)
        for child in children.get(node.external_dept_id, []):
            visit(child)

    for root in roots:
        visit(root)
    for item in items:
        if item.external_dept_id not in visited:
            visit(item)
    return ordered


def _subtree_departments(
    items: list[ExternalDepartment], root_external_dept_id: str,
) -> list[ExternalDepartment]:
    by_id = {item.external_dept_id: item for item in items}
    if root_external_dept_id not in by_id:
        raise OrgSyncError(
            "invalid_root", f"外部根部门不存在: {root_external_dept_id}", 400,
        )
    children: dict[str, list[str]] = {}
    for item in items:
        children.setdefault(item.external_parent_id, []).append(item.external_dept_id)
    keep: set[str] = set()
    stack = [root_external_dept_id]
    while stack:
        current = stack.pop()
        if current in keep:
            continue
        keep.add(current)
        stack.extend(children.get(current, []))
    return [item for item in items if item.external_dept_id in keep]


def _auto_dept_id(channel: str, external_dept_id: str, used_ids: set[str]) -> str:
    raw = f"{channel}_{external_dept_id}"
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", raw) or f"{channel}_dept"
    if len(safe) > 64:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]
        safe = f"{channel}_{digest}"
    candidate = safe
    index = 2
    while candidate in used_ids:
        suffix = f"_{index}"
        candidate = safe[: 64 - len(suffix)] + suffix
        index += 1
    used_ids.add(candidate)
    return candidate


class ChannelOrgSyncService:
    """部门树同步服务（不依赖渠道运行实例，只读写数据库）。"""

    def __init__(self, db: Any, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    # ------------------------------------------------------------------ 读取
    def _local_departments(self) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        rows = self.db.query(
            "SELECT dept_id, COALESCE(parent_id, ''), name, COALESCE(sort_order, 0), "
            "COALESCE(status, 'active'), COALESCE(external_id, '') "
            "FROM department WHERE tenant_id = ? ORDER BY dept_id",
            (self.tenant_id,),
        )
        by_id: dict[str, dict[str, Any]] = {}
        for row in rows:
            by_id[str(row[0])] = {
                "dept_id": str(row[0]),
                "parent_id": str(row[1] or ""),
                "name": str(row[2] or row[0]),
                "sort_order": int(row[3] or 0),
                "status": str(row[4] or "active"),
                "external_id": str(row[5] or ""),
            }
        return by_id, self._build_external_id_map(by_id)

    @staticmethod
    def _build_external_id_map(
        by_id: dict[str, dict[str, Any]],
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for dept in by_id.values():
            external_id = str(dept.get("external_id") or "").strip()
            if not external_id:
                continue
            current = mapping.get(external_id)
            if current is None:
                mapping[external_id] = dept["dept_id"]
            elif (
                dept["status"] == "active"
                and by_id.get(current, {}).get("status") != "active"
            ):
                mapping[external_id] = dept["dept_id"]
        return mapping

    def _bindings(self, channel: str) -> dict[str, str]:
        try:
            rows = self.db.query(
                "SELECT external_dept_id, department_id FROM channel_department_binding "
                "WHERE tenant_id = ? AND channel = ?",
                (self.tenant_id, channel),
            )
        except Exception:  # noqa: BLE001 - 旧库未升级
            return {}
        return {str(row[0]): str(row[1]) for row in rows}

    def _snapshot_rows(self, channel: str) -> dict[str, dict[str, Any]]:
        try:
            rows = self.db.query(
                "SELECT external_dept_id, COALESCE(external_parent_id, ''), "
                "COALESCE(name, ''), COALESCE(status, 'active'), last_synced_at "
                "FROM channel_external_department "
                "WHERE tenant_id = ? AND channel = ?",
                (self.tenant_id, channel),
            )
        except Exception:  # noqa: BLE001 - 旧库未迁移 058
            return {}
        return {
            str(row[0]): {
                "external_dept_id": str(row[0]),
                "external_parent_id": str(row[1] or ""),
                "name": str(row[2] or ""),
                "status": str(row[3] or "active"),
                "last_synced_at": row[4],
            }
            for row in rows
        }

    def _directory(self) -> dict[str, dict[str, Any]]:
        users: dict[str, dict[str, Any]] = {}
        try:
            rows = self.db.query(
                "SELECT username, COALESCE(user_id, ''), "
                "COALESCE(display_name, ''), COALESCE(status, 'active') "
                "FROM auth_user WHERE tenant_id = ?",
                (self.tenant_id,),
            )
        except Exception:  # noqa: BLE001
            rows = []
        for row in rows:
            username = str(row[0] or "")
            user_id = str(row[1] or "").strip() or username
            if not username or not user_id:
                continue
            item = {
                "user_id": user_id,
                "username": username,
                "display_name": str(row[2] or username),
                "status": str(row[3] or "active"),
            }
            users[username] = item
            users[user_id] = item
        try:
            from cangqing_product.runtime.services.auth import _load_users
            from cangqing_product.runtime.storage import org

            static = _load_users()
            for username, raw in static.items():
                item = raw if isinstance(raw, dict) else {}
                if str(item.get("tenant_id") or "default") != self.tenant_id:
                    continue
                user_id = org.stable_user_id(self.tenant_id, str(username))
                entry = {
                    "user_id": user_id,
                    "username": str(username),
                    "display_name": str(
                        item.get("display_name") or item.get("name") or username
                    ),
                    "status": str(item.get("status") or "active"),
                }
                users.setdefault(str(username), entry)
                users.setdefault(user_id, entry)
        except Exception:  # noqa: BLE001 - 静态账号不可用时只用数据库目录
            pass
        return users

    def _identities(self, channel: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        try:
            rows = self.db.query(
                "SELECT external_user_id, COALESCE(user_id, ''), "
                "COALESCE(display_name, ''), COALESCE(external_union_id, '') "
                "FROM channel_identity WHERE tenant_id = ? AND channel = ?",
                (self.tenant_id, channel),
            )
        except Exception:  # noqa: BLE001
            rows = []
        by_external: dict[str, dict[str, Any]] = {}
        by_union: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = {
                "external_user_id": str(row[0]),
                "user_id": str(row[1] or "").strip(),
                "display_name": str(row[2] or ""),
                "external_union_id": str(row[3] or "").strip(),
            }
            by_external[item["external_user_id"]] = item
            if item["external_union_id"] and item["external_union_id"] not in by_union:
                by_union[item["external_union_id"]] = item
        return by_external, by_union

    # ------------------------------------------------------------------ 同步
    async def sync(
        self,
        channel: str,
        *,
        credentials: dict[str, Any] | None = None,
        adapter: OrgSyncAdapter | None = None,
        dry_run: bool = False,
        auto_create: bool = False,
        root_external_dept_id: str = "",
        default_department_id: str = "",
        remove_stale: bool = False,
    ) -> dict[str, Any]:
        channel = str(channel or "").strip().lower()
        root_external_dept_id = str(root_external_dept_id or "").strip()
        default_department_id = str(default_department_id or "").strip()
        sync_source = f"channel:{channel}"
        now = _now()

        own_adapter = adapter is None
        if adapter is None:
            adapter = build_org_sync_adapter(channel, credentials or {})
        try:
            fetched_depts, fetched_members = await adapter.fetch()
        finally:
            if own_adapter:
                try:
                    await adapter.aclose()
                except Exception:  # noqa: BLE001
                    pass

        scope_filtered = bool(root_external_dept_id)
        if scope_filtered:
            depts = _subtree_departments(fetched_depts, root_external_dept_id)
        else:
            depts = list(fetched_depts)
        depts = _topo_departments(depts)
        scope_ids = {item.external_dept_id for item in depts}

        members: list[ExternalMember] = []
        for member in fetched_members:
            if scope_filtered:
                member_depts = [d for d in member.dept_ids if d in scope_ids]
                if not member_depts:
                    continue
                members.append(
                    ExternalMember(
                        external_user_id=member.external_user_id,
                        name=member.name,
                        external_union_id=member.external_union_id,
                        dept_ids=member_depts,
                        primary_dept_id=(
                            member.primary_dept_id
                            if member.primary_dept_id in scope_ids
                            else ""
                        ),
                    )
                )
            else:
                members.append(member)

        local_by_id, ext_id_map = self._local_departments()
        if default_department_id:
            default_dept = local_by_id.get(default_department_id)
            if default_dept is None:
                raise OrgSyncError(
                    "invalid_default_department",
                    f"默认归属部门不存在: {default_department_id}",
                    400,
                )
            if default_dept["status"] != "active":
                raise OrgSyncError(
                    "invalid_default_department",
                    f"默认归属部门已停用: {default_department_id}",
                    400,
                )

        bindings = self._bindings(channel)
        snapshot = self._snapshot_rows(channel)

        # ---------------- 部门映射计划
        plan: list[dict[str, Any]] = []
        plan_by_external: dict[str, dict[str, Any]] = {}
        used_ids = set(local_by_id)
        for item in depts:
            external_id = item.external_dept_id
            entry: dict[str, Any] = {
                "external_dept_id": external_id,
                "external_parent_id": item.external_parent_id,
                "name": item.name or external_id,
                "sort_order": item.sort_order,
                "action": "unmapped",
                "mapping_source": "",
                "department_id": "",
                "department_name": "",
                "parent_department_id": "",
                "reason": "",
            }
            if external_id in bindings:
                dept_id = bindings[external_id]
                local = local_by_id.get(dept_id)
                if local is None:
                    entry["reason"] = "bound_department_missing"
                elif local["status"] != "active":
                    entry["reason"] = "bound_department_disabled"
                else:
                    entry.update(
                        action="matched",
                        mapping_source="binding",
                        department_id=dept_id,
                        department_name=local["name"],
                    )
            elif external_id in ext_id_map or f"{channel}:{external_id}" in ext_id_map:
                matched_key = (
                    external_id
                    if external_id in ext_id_map
                    else f"{channel}:{external_id}"
                )
                dept_id = ext_id_map[matched_key]
                local = local_by_id.get(dept_id)
                if local is None:
                    entry["reason"] = "mapped_department_missing"
                elif local["status"] != "active":
                    entry["reason"] = "mapped_department_disabled"
                else:
                    entry.update(
                        action="bind",
                        mapping_source="external_id",
                        department_id=dept_id,
                        department_name=local["name"],
                    )
            elif auto_create:
                parent_external = item.external_parent_id
                parent_local = ""
                blocked_reason = ""
                if parent_external and parent_external in scope_ids:
                    parent_plan = plan_by_external.get(parent_external)
                    if (
                        parent_plan is None
                        or parent_plan["action"] == "unmapped"
                        or not parent_plan["department_id"]
                    ):
                        blocked_reason = "parent_unmapped"
                    else:
                        parent_local = parent_plan["department_id"]
                if blocked_reason:
                    entry["reason"] = blocked_reason
                else:
                    planned_id = _auto_dept_id(channel, external_id, used_ids)
                    entry.update(
                        action="create",
                        mapping_source="auto_create",
                        department_id=planned_id,
                        department_name=item.name or external_id,
                        parent_department_id=parent_local,
                    )
            else:
                entry["reason"] = "no_mapping"
            plan.append(entry)
            plan_by_external[external_id] = entry

        fetched_ids = {item.external_dept_id for item in depts}
        stale_departments: list[dict[str, Any]] = []
        if not scope_filtered:
            for external_id, row in sorted(snapshot.items()):
                if external_id not in fetched_ids:
                    stale_departments.append({
                        "external_dept_id": external_id,
                        "external_parent_id": row["external_parent_id"],
                        "name": row["name"],
                        "status": SYNC_STATUS_STALE,
                        "last_synced_at": row["last_synced_at"],
                    })
        moved_departments: list[dict[str, Any]] = []
        for item in depts:
            previous = snapshot.get(item.external_dept_id)
            if previous is not None and (
                previous["external_parent_id"] != item.external_parent_id
            ):
                moved_departments.append({
                    "external_dept_id": item.external_dept_id,
                    "name": item.name,
                    "old_parent_id": previous["external_parent_id"],
                    "new_parent_id": item.external_parent_id,
                })

        # ---------------- 成员匹配
        directory = self._directory()
        identity_by_external, identity_by_union = self._identities(channel)

        unmatched: list[dict[str, Any]] = []
        matched_users: dict[str, dict[str, Any]] = {}
        matched_external_count = 0
        for member in members:
            identity = identity_by_external.get(member.external_user_id)
            if identity is None or not identity.get("user_id"):
                union_identity = (
                    identity_by_union.get(member.external_union_id)
                    if member.external_union_id else None
                )
                if union_identity is not None and union_identity.get("user_id"):
                    identity = union_identity
            stored_id = str((identity or {}).get("user_id") or "").strip()
            user = directory.get(stored_id) if stored_id else None
            if identity is None or not stored_id:
                unmatched.append({
                    "external_user_id": member.external_user_id,
                    "name": member.name,
                    "external_union_id": member.external_union_id,
                    "dept_ids": list(member.dept_ids),
                    "reason": "identity_missing",
                })
                continue
            if user is None:
                unmatched.append({
                    "external_user_id": member.external_user_id,
                    "name": member.name,
                    "external_union_id": member.external_union_id,
                    "dept_ids": list(member.dept_ids),
                    "reason": "user_not_found",
                })
                continue
            matched_external_count += 1
            user_id = str(user["user_id"])
            bucket = matched_users.setdefault(user_id, {
                "user_id": user_id,
                "username": str(user["username"]),
                "display_name": str(user.get("display_name") or user["username"]),
                "dept_ids": [],
                "primary_external_dept_id": "",
                "external_user_ids": [],
            })
            for dept_id in member.dept_ids:
                if dept_id not in bucket["dept_ids"]:
                    bucket["dept_ids"].append(dept_id)
            if member.primary_dept_id and not bucket["primary_external_dept_id"]:
                bucket["primary_external_dept_id"] = member.primary_dept_id
            if member.external_user_id not in bucket["external_user_ids"]:
                bucket["external_user_ids"].append(member.external_user_id)

        # ---------------- 解析本地目标部门
        resolved_members: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        for bucket in matched_users.values():
            mapped_depts: list[str] = []
            for external_dept_id in bucket["dept_ids"]:
                entry = plan_by_external.get(external_dept_id)
                if not entry or entry["action"] == "unmapped":
                    continue
                dept_id = entry["department_id"]
                if dept_id and dept_id not in mapped_depts:
                    mapped_depts.append(dept_id)
            primary_local = ""
            primary_external = bucket["primary_external_dept_id"]
            if primary_external:
                primary_entry = plan_by_external.get(primary_external)
                if primary_entry and primary_entry["department_id"] in mapped_depts:
                    primary_local = primary_entry["department_id"]
            if not mapped_depts and default_department_id:
                mapped_depts = [default_department_id]
                primary_local = default_department_id
            if not mapped_depts:
                unresolved.append({
                    "user_id": bucket["user_id"],
                    "username": bucket["username"],
                    "display_name": bucket["display_name"],
                    "external_user_ids": list(bucket["external_user_ids"]),
                    "dept_ids": list(bucket["dept_ids"]),
                    "reason": "no_mapped_department",
                })
                continue
            resolved_members.append({
                **bucket,
                "local_dept_ids": mapped_depts,
                "primary_dept_id": primary_local,
            })

        # ---------------- 写库（apply）/ 统计（dry-run）
        errors: list[dict[str, Any]] = []
        counts: dict[str, int] = {
            "departments_fetched": len(depts),
            "departments_matched": 0,
            "departments_bound": 0,
            "departments_created": 0,
            "departments_unmapped": 0,
            "departments_stale": len(stale_departments),
            "departments_moved": len(moved_departments),
            "members_fetched": len(members),
            "members_matched": matched_external_count,
            "members_unmatched": len(unmatched),
            "members_unresolved": len(unresolved),
            "memberships_created": 0,
            "memberships_updated": 0,
            "memberships_removed": 0,
            "memberships_stale_marked": 0,
        }

        if dry_run:
            for entry in plan:
                action = entry["action"]
                if action == "matched":
                    counts["departments_matched"] += 1
                elif action == "bind":
                    counts["departments_bound"] += 1
                elif action == "create":
                    counts["departments_created"] += 1
                else:
                    counts["departments_unmapped"] += 1
        else:
            # 1) 外部部门快照
            try:
                with self.db.transaction():
                    for item in depts:
                        self.db.execute(
                            "INSERT INTO channel_external_department "
                            "(tenant_id, channel, external_dept_id, external_parent_id, "
                            "name, status, last_synced_at) "
                            "VALUES (?,?,?,?,?,?,?) "
                            "ON CONFLICT(tenant_id, channel, external_dept_id) DO UPDATE SET "
                            "external_parent_id = excluded.external_parent_id, "
                            "name = excluded.name, status = 'active', "
                            "last_synced_at = excluded.last_synced_at",
                            (
                                self.tenant_id, channel, item.external_dept_id,
                                item.external_parent_id, item.name or item.external_dept_id,
                                SYNC_STATUS_ACTIVE, now,
                            ),
                        )
                    for row in stale_departments:
                        self.db.execute(
                            "UPDATE channel_external_department SET status = ? "
                            "WHERE tenant_id = ? AND channel = ? AND external_dept_id = ?",
                            (
                                SYNC_STATUS_STALE, self.tenant_id, channel,
                                row["external_dept_id"],
                            ),
                        )
            except Exception as exc:  # noqa: BLE001
                errors.append({
                    "scope": "department_snapshot", "message": str(exc),
                })

            # 2) 部门映射/自动创建（单部门隔离，失败不阻断）
            for entry in plan:
                action = entry["action"]
                external_id = entry["external_dept_id"]
                if action == "matched":
                    counts["departments_matched"] += 1
                    continue
                if action == "unmapped":
                    counts["departments_unmapped"] += 1
                    continue
                try:
                    if action == "bind":
                        with self.db.transaction():
                            self.db.execute(
                                "INSERT INTO channel_department_binding "
                                "(tenant_id, channel, external_dept_id, department_id, "
                                "created_at, updated_at) VALUES (?,?,?,?,?,?) "
                                "ON CONFLICT(tenant_id, channel, external_dept_id) DO UPDATE SET "
                                "department_id = excluded.department_id, "
                                "updated_at = excluded.updated_at",
                                (
                                    self.tenant_id, channel, external_id,
                                    entry["department_id"], now, now,
                                ),
                            )
                        counts["departments_bound"] += 1
                    elif action == "create":
                        dept_id = entry["department_id"]
                        parent_id = entry.get("parent_department_id") or ""
                        with self.db.transaction():
                            if dept_id in local_by_id:
                                raise ValueError(f"本地部门已存在: {dept_id}")
                            if parent_id and parent_id not in local_by_id:
                                raise ValueError(f"上级部门不存在: {parent_id}")
                            self.db.execute(
                                "INSERT INTO department "
                                "(tenant_id, dept_id, parent_id, name, sort_order, "
                                "status, external_id, manager_user_id, created_at, updated_at) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (
                                    self.tenant_id, dept_id, parent_id, entry["name"],
                                    int(entry.get("sort_order") or 0), "active",
                                    f"{channel}:{external_id}", "", now, now,
                                ),
                            )
                            self.db.execute(
                                "INSERT INTO channel_department_binding "
                                "(tenant_id, channel, external_dept_id, department_id, "
                                "created_at, updated_at) VALUES (?,?,?,?,?,?) "
                                "ON CONFLICT(tenant_id, channel, external_dept_id) DO UPDATE SET "
                                "department_id = excluded.department_id, "
                                "updated_at = excluded.updated_at",
                                (
                                    self.tenant_id, channel, external_id,
                                    dept_id, now, now,
                                ),
                            )
                        local_by_id[dept_id] = {
                            "dept_id": dept_id,
                            "parent_id": parent_id,
                            "name": entry["name"],
                            "sort_order": int(entry.get("sort_order") or 0),
                            "status": "active",
                            "external_id": f"{channel}:{external_id}",
                        }
                        counts["departments_created"] += 1
                except Exception as exc:  # noqa: BLE001
                    errors.append({
                        "scope": "department",
                        "external_dept_id": external_id,
                        "message": str(exc),
                    })
                    if action == "create":
                        entry["action"] = "unmapped"
                        entry["reason"] = "create_failed"
                        entry["department_id"] = ""
                        entry["department_name"] = ""
                        counts["departments_unmapped"] += 1
                    else:
                        entry["action"] = "unmapped"
                        entry["reason"] = "bind_failed"
                        entry["department_id"] = ""
                        entry["department_name"] = ""
                        counts["departments_unmapped"] += 1

            # 3) 未匹配成员写入观察态 channel_identity（待绑定列表）
            for item in unmatched:
                if item["reason"] == "user_not_found":
                    continue
                try:
                    self.db.execute(
                        "INSERT INTO channel_identity "
                        "(channel, external_user_id, user_id, display_name, "
                        "external_union_id, created_at, updated_at, tenant_id) "
                        "VALUES (?, ?, '', ?, ?, ?, ?, ?) "
                        "ON CONFLICT(tenant_id, channel, external_user_id) DO UPDATE SET "
                        "display_name = CASE WHEN excluded.display_name != '' "
                        "THEN excluded.display_name ELSE channel_identity.display_name END, "
                        "external_union_id = CASE WHEN excluded.external_union_id != '' "
                        "THEN excluded.external_union_id ELSE channel_identity.external_union_id END, "
                        "updated_at = excluded.updated_at",
                        (
                            channel, item["external_user_id"], item.get("name") or "",
                            item.get("external_union_id") or "", now, now,
                            self.tenant_id,
                        ),
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append({
                        "scope": "identity",
                        "external_user_id": item["external_user_id"],
                        "message": str(exc),
                    })

        # 重新构建可用映射（apply 中自动创建失败会回退为 unmapped）
        usable_mapping = {
            external_id: entry["department_id"]
            for external_id, entry in plan_by_external.items()
            if entry["action"] != "unmapped" and entry.get("department_id")
        }

        stale_memberships: list[dict[str, Any]] = []
        for member in resolved_members:
            # apply 阶段自动创建失败可能使目标部门失效，重新解析一次
            desired_depts: list[str] = []
            for external_dept_id in member["dept_ids"]:
                mapped = usable_mapping.get(external_dept_id)
                if mapped and mapped not in desired_depts:
                    desired_depts.append(mapped)
            primary_dept = member.get("primary_dept_id") or ""
            primary_external = member.get("primary_external_dept_id") or ""
            if primary_external:
                mapped_primary = usable_mapping.get(primary_external) or ""
                if mapped_primary in desired_depts:
                    primary_dept = mapped_primary
            if not desired_depts and default_department_id:
                desired_depts = [default_department_id]
                primary_dept = default_department_id
            if not desired_depts:
                unresolved.append({
                    "user_id": member["user_id"],
                    "username": member["username"],
                    "display_name": member["display_name"],
                    "external_user_ids": list(member["external_user_ids"]),
                    "dept_ids": list(member["dept_ids"]),
                    "reason": "no_mapped_department",
                })
                continue
            try:
                result = self._apply_user_memberships(
                    user_id=member["user_id"],
                    username=member["username"],
                    desired_dept_ids=desired_depts,
                    desired_primary_dept_id=primary_dept,
                    sync_source=sync_source,
                    remove_stale=remove_stale,
                    now=now,
                    dry_run=dry_run,
                )
            except Exception as exc:  # noqa: BLE001 - 单用户异常不阻断整体
                errors.append({
                    "scope": "member",
                    "user_id": member["user_id"],
                    "username": member["username"],
                    "message": str(exc),
                })
                continue
            counts["memberships_created"] += result["created"]
            counts["memberships_updated"] += result["updated"]
            counts["memberships_removed"] += result["removed"]
            counts["memberships_stale_marked"] += result["stale_marked"]
            for stale in result["stale"]:
                stale_memberships.append({
                    "user_id": member["user_id"],
                    "username": member["username"],
                    "dept_id": stale["dept_id"],
                    "removed": stale["removed"],
                })

        # apply 后可能新增了 unresolved（理论上前一步已解析，这里同步计数）
        counts["members_unresolved"] = len(unresolved)

        return {
            "channel": channel,
            "dry_run": bool(dry_run),
            "auto_create": bool(auto_create),
            "synced_at": now,
            "source": sync_source,
            "options": {
                "root_external_dept_id": root_external_dept_id,
                "default_department_id": default_department_id,
                "remove_stale": bool(remove_stale),
            },
            "counts": counts,
            "department_plan": plan,
            "unmatched_members": unmatched,
            "unresolved_members": unresolved,
            "stale_departments": stale_departments,
            "moved_departments": moved_departments,
            "stale_memberships": stale_memberships,
            "errors": errors,
        }

    # ------------------------------------------------------ 单用户成员关系写入
    def _apply_user_memberships(
        self,
        *,
        user_id: str,
        username: str,
        desired_dept_ids: list[str],
        desired_primary_dept_id: str,
        sync_source: str,
        remove_stale: bool,
        now: str,
        dry_run: bool,
    ) -> dict[str, Any]:
        desired = [d for d in desired_dept_ids if d]
        desired_set = set(desired)

        def _run() -> dict[str, Any]:
            rows = self.db.query(
                "SELECT dept_id, is_primary, COALESCE(position, ''), "
                "COALESCE(source, 'manual'), stale_at "
                "FROM user_department WHERE tenant_id = ? AND user_id = ?",
                (self.tenant_id, user_id),
            )
            existing: dict[str, dict[str, Any]] = {}
            for row in rows:
                existing[str(row[0])] = {
                    "is_primary": bool(row[1]),
                    "position": str(row[2] or ""),
                    "source": str(row[3] or "manual"),
                    "stale_at": row[4],
                }
            foreign = {
                dept: row for dept, row in existing.items()
                if row["source"] != sync_source
            }
            sync_rows = {
                dept: row for dept, row in existing.items()
                if row["source"] == sync_source
            }

            foreign_primary = next(
                (dept for dept, row in foreign.items() if row["is_primary"]), "",
            )
            existing_sync_primary = next(
                (
                    dept for dept, row in sync_rows.items()
                    if row["is_primary"] and row["stale_at"] is None
                ),
                "",
            )
            if foreign_primary:
                target_primary = foreign_primary
            elif desired_primary_dept_id and desired_primary_dept_id in desired_set:
                target_primary = desired_primary_dept_id
            elif existing_sync_primary in desired_set:
                target_primary = existing_sync_primary
            elif desired:
                target_primary = desired[0]
            else:
                target_primary = ""

            created = updated = removed = stale_marked = 0
            stale: list[dict[str, Any]] = []
            operations: list[tuple[str, tuple[Any, ...]]] = []

            for dept in desired:
                row = existing.get(dept)
                want_primary = dept == target_primary
                if row is None:
                    operations.append((
                        "insert",
                        (
                            self.tenant_id, user_id, dept, 1 if want_primary else 0,
                            "", 0, sync_source, now, now,
                        ),
                    ))
                    created += 1
                    existing[dept] = {
                        "is_primary": want_primary,
                        "position": "",
                        "source": sync_source,
                        "stale_at": None,
                    }
                    continue
                if row["source"] == sync_source:
                    if row["stale_at"] is not None or row["is_primary"] != want_primary:
                        operations.append((
                            "update_sync",
                            (
                                1 if want_primary else 0, now, self.tenant_id,
                                user_id, dept,
                            ),
                        ))
                        updated += 1
                else:
                    # manual/其他来源关系不动；仅在无手工主部门时按外部主部门设置主标记
                    if want_primary and not row["is_primary"]:
                        operations.append((
                            "update_foreign_primary",
                            ((1, now, self.tenant_id, user_id, dept)),
                        ))
                        updated += 1

            for dept, row in sync_rows.items():
                if dept in desired_set:
                    continue
                if remove_stale:
                    operations.append((
                        "delete_sync",
                        (self.tenant_id, user_id, dept),
                    ))
                    removed += 1
                    stale.append({"dept_id": dept, "removed": True})
                else:
                    was_stale = row["stale_at"] is not None
                    needs_primary_reset = bool(row["is_primary"])
                    if not was_stale or needs_primary_reset:
                        operations.append((
                            "mark_stale",
                            (0, now, now, self.tenant_id, user_id, dept),
                        ))
                        if not was_stale:
                            stale_marked += 1
                        updated += 1
                    stale.append({"dept_id": dept, "removed": False})

            # auth_user.department_id 镜像主部门（不改变手工关系本身）
            final_primary = target_primary
            if not dry_run:
                for kind, params in operations:
                    if kind == "insert":
                        self.db.execute(
                            "INSERT INTO user_department "
                            "(tenant_id, user_id, dept_id, is_primary, position, "
                            "is_leader, source, created_at, updated_at, stale_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?, NULL)",
                            params,
                        )
                    elif kind == "update_sync":
                        self.db.execute(
                            "UPDATE user_department SET is_primary = ?, "
                            "stale_at = NULL, updated_at = ? "
                            "WHERE tenant_id = ? AND user_id = ? AND dept_id = ?",
                            params,
                        )
                    elif kind == "update_foreign_primary":
                        self.db.execute(
                            "UPDATE user_department SET is_primary = ?, updated_at = ? "
                            "WHERE tenant_id = ? AND user_id = ? AND dept_id = ? "
                            "AND source <> ?",
                            (*params, sync_source),
                        )
                    elif kind == "delete_sync":
                        self.db.execute(
                            "DELETE FROM user_department WHERE tenant_id = ? "
                            "AND user_id = ? AND dept_id = ? AND source = ?",
                            (*params, sync_source),
                        )
                    elif kind == "mark_stale":
                        self.db.execute(
                            "UPDATE user_department SET is_primary = ?, stale_at = ?, "
                            "updated_at = ? "
                            "WHERE tenant_id = ? AND user_id = ? AND dept_id = ? "
                            "AND source = ?",
                            (*params, sync_source),
                        )
                try:
                    rows_primary = self.db.query(
                        "SELECT COALESCE(department_id, '') FROM auth_user "
                        "WHERE tenant_id = ? AND (user_id = ? OR username = ?) LIMIT 1",
                        (self.tenant_id, user_id, username),
                    )
                    if rows_primary and str(rows_primary[0][0] or "") != final_primary:
                        self.db.execute(
                            "UPDATE auth_user SET department_id = ?, updated_at = ? "
                            "WHERE tenant_id = ? AND (user_id = ? OR username = ?)",
                            (final_primary, now, self.tenant_id, user_id, username),
                        )
                except Exception:  # noqa: BLE001 - 环境变量账号无 auth_user 行
                    pass
            return {
                "created": created,
                "updated": updated,
                "removed": removed,
                "stale_marked": stale_marked,
                "stale": stale,
            }

        if dry_run:
            return _run()
        with self.db.transaction():
            return _run()

    # ------------------------------------------------------------------ 状态
    def status(self, channel: str | None = None) -> dict[str, Any]:
        """映射关系 + 外部部门快照 + 同步状态（GET /channel-departments）。"""
        channel = str(channel or "").strip().lower() or None
        where = "b.tenant_id = ?"
        params: list[Any] = [self.tenant_id]
        if channel:
            where += " AND b.channel = ?"
            params.append(channel)
        try:
            binding_rows = self.db.query(
                "SELECT b.channel, b.external_dept_id, b.department_id, "
                "COALESCE(d.name, b.department_id), b.created_at, b.updated_at "
                "FROM channel_department_binding b LEFT JOIN department d "
                "ON d.tenant_id = b.tenant_id AND d.dept_id = b.department_id "
                f"WHERE {where} ORDER BY b.channel, b.external_dept_id",
                tuple(params),
            )
        except Exception:  # noqa: BLE001 - 旧库未迁移 056
            binding_rows = []
        items = [
            {
                "channel": row[0],
                "external_dept_id": row[1],
                "department_id": row[2],
                "department_name": row[3],
                "created_at": row[4],
                "updated_at": row[5],
            }
            for row in binding_rows
        ]
        binding_map = {
            (item["channel"], item["external_dept_id"]): item for item in items
        }

        ext_where = "tenant_id = ?"
        ext_params: list[Any] = [self.tenant_id]
        if channel:
            ext_where += " AND channel = ?"
            ext_params.append(channel)
        try:
            ext_rows = self.db.query(
                "SELECT channel, external_dept_id, COALESCE(external_parent_id, ''), "
                "COALESCE(name, ''), COALESCE(status, 'active'), last_synced_at "
                f"FROM channel_external_department WHERE {ext_where} "
                "ORDER BY channel, external_dept_id",
                tuple(ext_params),
            )
        except Exception:  # noqa: BLE001 - 旧库未迁移 058
            ext_rows = []
        external_departments: list[dict[str, Any]] = []
        for row in ext_rows:
            item = {
                "channel": row[0],
                "external_dept_id": row[1],
                "external_parent_id": row[2],
                "name": row[3],
                "status": row[4],
                "last_synced_at": row[5],
            }
            binding = binding_map.get((item["channel"], item["external_dept_id"]))
            item["mapped"] = binding is not None
            item["department_id"] = binding["department_id"] if binding else ""
            item["department_name"] = binding["department_name"] if binding else ""
            external_departments.append(item)

        active = [item for item in external_departments if item["status"] == "active"]
        last_synced = max(
            (str(item["last_synced_at"]) for item in external_departments
             if item.get("last_synced_at")),
            default="",
        )
        sync = {
            "last_synced_at": last_synced,
            "active": len(active),
            "stale": len(external_departments) - len(active),
            "mapped": sum(1 for item in active if item["mapped"]),
            "unmapped": sum(1 for item in active if not item["mapped"]),
            "channels": sorted({item["channel"] for item in external_departments}),
        }
        return {
            "items": items,
            "external_departments": external_departments,
            "sync": sync,
        }
