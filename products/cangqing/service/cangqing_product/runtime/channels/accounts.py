"""渠道账号多实例存储、三级作用域与统一授权（docs/85 P2 + 边界 1）。

- ``channel_config`` 保留旧公司级单实例配置（只读兼容）；
- ``channel_account`` 支持 ``scope=company|department|personal``、
  ``mode=app|bot``、``visibility=private|shared``、``owner_user_id`` 与
  ``department_id`` / ``unauth_reply``；
- 统一授权表 ``channel_account_grant`` 支持 ``user`` / ``department`` 主体与
  ``use`` / ``manager`` 角色；兼容读取旧 ``channel_account_member``
  （owner/manager/member → owner/manager/use），新写入不再写旧表；
- 凭据沿用 ``CredentialCipher`` 整体加密，列表/详情只回字段名。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.channels.config import ChannelConfigStore, CredentialCipher

_ACCOUNT_COLUMNS = (
    "id, channel_name, label, employee_id, owner_user_id, enabled, "
    "credentials, extra, created_at, updated_at, mode, visibility, "
    "scope, department_id, unauth_reply"
)
_MEMBER_COLUMNS = (
    "id, account_id, user_id, role, granted_by, created_at, updated_at"
)
_GRANT_COLUMNS = (
    "id, account_id, principal_type, principal_id, role, granted_by, "
    "created_at, updated_at"
)
MODES = ("app", "bot")
VISIBILITIES = ("private", "shared")
SCOPES = ("company", "department", "personal")
GRANT_ROLES = ("use", "manager")
PRINCIPAL_TYPES = ("user", "department")
MEMBER_ROLES = ("manager", "member")
DEFAULT_UNAUTH_REPLY = "暂无使用权限"

_LEGACY_ROLE_TO_GRANT = {
    "owner": "owner",
    "manager": "manager",
    "member": "use",
    "use": "use",
}
_GRANT_ROLE_TO_LEGACY = {"manager": "manager", "use": "member"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso_value(value: Any) -> Any:
    """PG TIMESTAMPTZ → ISO 字符串（JSON 响应可序列化；SQLite 文本原样返回）。"""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def account_scope(account: dict[str, Any] | None) -> str:
    """账号作用域；旧数据缺列时按 mode 推断，兼容读取。"""
    if not account:
        return "personal"
    scope = str(account.get("scope") or "").strip().lower()
    if scope in SCOPES:
        return scope
    return "company" if str(account.get("mode") or "") == "app" else "personal"


class ChannelAccountStore:
    def __init__(
        self, db: Any, cipher: CredentialCipher | None = None,
        legacy: ChannelConfigStore | None = None,
    ) -> None:
        from cangqing_product.runtime.storage.tenant import normalize_tenant_id

        self.db = db
        self.tenant_id = normalize_tenant_id(db.tenant_id)
        self.cipher = cipher or CredentialCipher()
        self.legacy = legacy or ChannelConfigStore(db, self.cipher)

    # ------------------------------------------------------------------ 基础
    def _row(self, account_id: str) -> tuple | None:
        rows = self.db.query(
            f"SELECT {_ACCOUNT_COLUMNS} FROM channel_account "
            "WHERE id = ? AND tenant_id = ?",
            (account_id, self.tenant_id),
        )
        return rows[0] if rows else None

    def _decrypt(self, raw: str | None) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            return self.cipher.unseal(raw)
        except Exception:  # noqa: BLE001 - 解密失败按未配置处理，避免列表 500
            return {}

    def _public(
        self, row: tuple, *, include_credentials: bool = False,
        user_id: str | None = None, is_admin: bool = False,
        my_role: str | None = None, access: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        (account_id, channel_name, label, employee_id, owner_user_id, enabled,
         raw_credentials, extra, created_at, updated_at, mode, visibility,
         scope, department_id, unauth_reply) = row
        credentials = self._decrypt(raw_credentials)
        data: dict[str, Any] = {
            "id": account_id,
            "channel_name": channel_name,
            "label": label,
            "employee_id": employee_id,
            "owner_user_id": owner_user_id,
            "enabled": bool(enabled),
            "mode": str(mode or "bot"),
            "visibility": str(visibility or "private"),
            "scope": str(scope or "").strip().lower() or (
                "company" if str(mode or "") == "app" else "personal"
            ),
            "department_id": str(department_id or ""),
            "unauth_reply": str(unauth_reply or ""),
            "credential_keys": sorted(credentials),
            "extra": _json_dict(extra),
            "created_at": created_at,
            "updated_at": updated_at,
        }
        if include_credentials:
            # 仅运行时启动使用；HTTP 对外永远不要返回该字段。
            data["credentials"] = credentials
        if access is not None:
            data["my_role"] = str(access.get("role") or "")
            data["permissions"] = dict(access.get("permissions") or {})
        elif user_id is not None:
            role = my_role or _resolve_role(data, user_id)
            data["my_role"] = role
            data["permissions"] = permissions_for(data, role, is_admin=is_admin)
        return data

    def list(self, channel_name: str | None = None) -> list[dict[str, Any]]:
        """全部账号（运行时启动用，不做权限过滤）。"""
        if channel_name:
            rows = self.db.query(
                f"SELECT {_ACCOUNT_COLUMNS} FROM channel_account "
                "WHERE tenant_id = ? AND channel_name = ? ORDER BY created_at ASC",
                (self.tenant_id, channel_name),
            )
        else:
            rows = self.db.query(
                f"SELECT {_ACCOUNT_COLUMNS} FROM channel_account "
                "WHERE tenant_id = ? ORDER BY channel_name, created_at ASC",
                (self.tenant_id,),
            )
        return [self._public(r) for r in rows]

    # ------------------------------------------------------------------ 用户/部门解析
    def _user_refs(self, user_id: str) -> list[str]:
        """username / user_id 兼容：返回等价标识集合（未知标识返回原值）。"""
        try:
            from cangqing_product.runtime.auth.user_ref import user_ref_set

            refs = sorted(user_ref_set(self.tenant_id, user_id, db=self.db))
            if refs:
                return refs
        except Exception:  # noqa: BLE001
            pass
        return [str(user_id)] if user_id else [""]

    def normalize_user_id(self, ident: str | None) -> str:
        """把 username / user_id 规范为 auth_user.user_id（未知标识保留原值）。"""
        ident = str(ident or "").strip()
        if not ident:
            return ""
        try:
            from cangqing_product.runtime.auth.user_ref import lookup_user_ref

            found = lookup_user_ref(self.tenant_id, ident, db=self.db)
            if found and found.get("user_id"):
                return str(found["user_id"])
        except Exception:  # noqa: BLE001
            pass
        return ident

    def _resolve_directory(self, ident: str) -> dict[str, Any] | None:
        ident = str(ident or "").strip()
        if not ident:
            return None
        try:
            from cangqing_product.runtime.services.auth import resolve_directory_user

            return resolve_directory_user(self.tenant_id, ident, db=self.db)
        except Exception:  # noqa: BLE001 - 旧库/测试环境无目录表
            return None

    def _department_maps(self) -> tuple[dict[str, list[str]], dict[str, str]]:
        try:
            rows = self.db.query(
                "SELECT dept_id, COALESCE(parent_id, ''), COALESCE(status, 'active') "
                "FROM department WHERE tenant_id = ?",
                (self.tenant_id,),
            )
        except Exception:  # noqa: BLE001
            rows = []
        children: dict[str, list[str]] = {}
        status: dict[str, str] = {}
        for row in rows:
            dept_id = str(row[0])
            children.setdefault(str(row[1] or ""), []).append(dept_id)
            status[dept_id] = str(row[2] or "active")
        return children, status

    @staticmethod
    def _expand_departments(
        dept_ids: set[str] | list[str],
        children: dict[str, list[str]],
    ) -> set[str]:
        out: set[str] = set()
        stack = [str(item) for item in dept_ids if item]
        while stack:
            current = stack.pop()
            if not current or current in out:
                continue
            out.add(current)
            stack.extend(children.get(current, []))
        return out

    def _user_department_ids(self, ident: str) -> set[str]:
        """用户（username/user_id）所属部门集合。"""
        ident = str(ident or "").strip()
        if not ident:
            return set()
        dept_ids: set[str] = set()
        directory = self._resolve_directory(ident)
        if directory:
            for dep in directory.get("departments") or []:
                dept_id = str((dep or {}).get("dept_id") or "").strip()
                if dept_id:
                    dept_ids.add(dept_id)
            if directory.get("department_id"):
                dept_ids.add(str(directory["department_id"]))
        refs = self._user_refs(ident)
        placeholders = ",".join("?" * len(refs))
        try:
            rows = self.db.query(
                "SELECT DISTINCT dept_id FROM user_department "
                f"WHERE tenant_id = ? AND user_id IN ({placeholders})",
                (self.tenant_id, *refs),
            )
            dept_ids.update(str(row[0]) for row in rows if row[0])
        except Exception:  # noqa: BLE001
            pass
        if not dept_ids:
            try:
                rows = self.db.query(
                    "SELECT DISTINCT department_id FROM auth_user "
                    "WHERE tenant_id = ? AND department_id <> '' "
                    f"AND (username IN ({placeholders}) OR user_id IN ({placeholders}))",
                    (self.tenant_id, *refs, *refs),
                )
                dept_ids.update(str(row[0]) for row in rows if row[0])
            except Exception:  # noqa: BLE001
                pass
        return dept_ids

    # ------------------------------------------------------------------ 授权表
    def _grant_rows(self, account_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        try:
            rows = self.db.query(
                "SELECT id, principal_type, principal_id, role, granted_by, "
                "created_at, updated_at FROM channel_account_grant "
                "WHERE tenant_id = ? AND account_id = ? "
                "ORDER BY created_at ASC, principal_type, principal_id",
                (self.tenant_id, account_id),
            )
            for row in rows:
                items.append({
                    "id": str(row[0]),
                    "account_id": account_id,
                    "principal_type": str(row[1] or "user"),
                    "principal_id": str(row[2] or ""),
                    "role": str(row[3] or "use"),
                    "granted_by": row[4],
                    "created_at": _iso_value(row[5]),
                    "updated_at": _iso_value(row[6]),
                    "source": "grant",
                })
        except Exception:  # noqa: BLE001 - 旧库未迁移 057
            pass
        seen = {
            (item["principal_type"], item["principal_id"]) for item in items
        }
        try:
            rows = self.db.query(
                f"SELECT {_MEMBER_COLUMNS} FROM channel_account_member "
                "WHERE tenant_id = ? AND account_id = ? ORDER BY created_at ASC",
                (self.tenant_id, account_id),
            )
            for row in rows:
                mapped = _LEGACY_ROLE_TO_GRANT.get(
                    str(row[3] or "member").strip().lower(), "use"
                )
                principal_id = str(row[2] or "")
                key = ("user", principal_id)
                if key in seen:
                    continue
                seen.add(key)
                items.append({
                    "id": str(row[0]),
                    "account_id": account_id,
                    "principal_type": "user",
                    "principal_id": principal_id,
                    "role": mapped,
                    "granted_by": row[4],
                    "created_at": _iso_value(row[5]),
                    "updated_at": _iso_value(row[6]),
                    "source": "legacy_member",
                })
        except Exception:  # noqa: BLE001 - 旧表不存在时忽略
            pass
        return items

    def list_grants(self, account_id: str) -> list[dict[str, Any]]:
        """账号授权主体列表（合并新授权表与旧成员表，角色 use/manager/owner）。"""
        if self._row(account_id) is None:
            return []
        return self._grant_rows(account_id)

    def grant_role_for(
        self, account_id: str, refs: set[str], dept_ids: set[str],
    ) -> str:
        """计算用户/部门主体命中的最高授权角色（owner/manager/use/空）。"""
        if not refs and not dept_ids:
            return ""
        children, _status = self._department_maps()
        best = ""
        rank = {"": 0, "use": 1, "manager": 2, "owner": 3}
        for item in self._grant_rows(account_id):
            role = str(item.get("role") or "use")
            if role not in rank:
                role = "use"
            matched = False
            if item["principal_type"] == "department":
                principal = str(item.get("principal_id") or "")
                if principal and dept_ids:
                    subtree = self._expand_departments({principal}, children)
                    matched = bool(subtree & dept_ids)
            else:
                principal = str(item.get("principal_id") or "")
                if principal and refs:
                    if principal in refs:
                        matched = True
                    else:
                        matched = bool(set(self._user_refs(principal)) & refs)
            if matched and rank[role] > rank[best]:
                best = role
        return best

    def _validate_grant(
        self, principal_type: str, principal_id: str, role: str,
    ) -> tuple[str, str, str]:
        ptype = str(principal_type or "user").strip().lower()
        if ptype not in PRINCIPAL_TYPES:
            raise ValueError("授权主体类型只能是 user 或 department")
        pid = str(principal_id or "").strip()
        if not pid:
            raise ValueError("授权主体标识不能为空")
        value = str(role or "use").strip().lower()
        if value == "member":
            value = "use"
        if value not in GRANT_ROLES:
            raise ValueError("授权角色只能是 use 或 manager")
        if ptype == "user":
            pid = self.normalize_user_id(pid) or pid
        return ptype, pid, value

    def set_grants(
        self, account_id: str, items: list[dict[str, Any]],
        *, granted_by: str | None = None,
    ) -> list[dict[str, Any]] | None:
        """整量替换账号授权（旧 channel_account_member 行一并清理）。"""
        if self._row(account_id) is None:
            return None
        clean: list[tuple[str, str, str]] = []
        seen: set[tuple[str, str]] = set()
        for raw in items or []:
            ptype, pid, role = self._validate_grant(
                (raw or {}).get("principal_type", "user"),
                (raw or {}).get("principal_id", ""),
                (raw or {}).get("role", "use"),
            )
            key = (ptype, pid)
            if key in seen:
                raise ValueError(f"授权主体重复: {ptype}:{pid}")
            seen.add(key)
            clean.append((ptype, pid, role))
        now = _now()
        with self.db.transaction():
            with _ignore_missing_table(self.db):
                self.db.execute(
                    "DELETE FROM channel_account_grant "
                    "WHERE tenant_id = ? AND account_id = ?",
                    (self.tenant_id, account_id),
                )
            with _ignore_missing_table(self.db):
                self.db.execute(
                    "DELETE FROM channel_account_member "
                    "WHERE tenant_id = ? AND account_id = ?",
                    (self.tenant_id, account_id),
                )
            for ptype, pid, role in clean:
                self.db.execute(
                    "INSERT INTO channel_account_grant "
                    "(id, tenant_id, account_id, principal_type, principal_id, "
                    "role, granted_by, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        uuid.uuid4().hex, self.tenant_id, account_id,
                        ptype, pid, role, granted_by, now, now,
                    ),
                )
        return self.list_grants(account_id)

    def upsert_grant(
        self, account_id: str, principal_type: str, principal_id: str,
        role: str = "use", *, granted_by: str | None = None,
    ) -> dict[str, Any] | None:
        """新增/更新单个授权主体。"""
        if self._row(account_id) is None:
            return None
        ptype, pid, value = self._validate_grant(principal_type, principal_id, role)
        now = _now()
        self.db.execute(
            "INSERT INTO channel_account_grant "
            "(id, tenant_id, account_id, principal_type, principal_id, role, "
            "granted_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(tenant_id, account_id, principal_type, principal_id) "
            "DO UPDATE SET role = excluded.role, granted_by = excluded.granted_by, "
            "updated_at = excluded.updated_at",
            (
                uuid.uuid4().hex, self.tenant_id, account_id,
                ptype, pid, value, granted_by, now, now,
            ),
        )
        return {
            "account_id": account_id, "principal_type": ptype,
            "principal_id": pid, "role": value, "granted_by": granted_by,
            "created_at": now, "updated_at": now,
        }

    def remove_grant(
        self, account_id: str, principal_type: str = "user",
        principal_id: str = "", *, role: str | None = None,
    ) -> bool:
        """移除授权主体；principal_id 为空表示清空该账号全部授权。"""
        if self._row(account_id) is None:
            return False
        ptype = str(principal_type or "user").strip().lower()
        pid = str(principal_id or "").strip()
        removed = 0
        with self.db.transaction():
            if not pid:
                with _ignore_missing_table(self.db):
                    cur = self.db.execute(
                        "DELETE FROM channel_account_grant "
                        "WHERE tenant_id = ? AND account_id = ?",
                        (self.tenant_id, account_id),
                    )
                    removed += int(getattr(cur, "rowcount", 0) or 0)
                with _ignore_missing_table(self.db):
                    cur = self.db.execute(
                        "DELETE FROM channel_account_member "
                        "WHERE tenant_id = ? AND account_id = ?",
                        (self.tenant_id, account_id),
                    )
                    removed += int(getattr(cur, "rowcount", 0) or 0)
                return removed > 0
            if ptype == "department":
                sql = (
                    "DELETE FROM channel_account_grant "
                    "WHERE tenant_id = ? AND account_id = ? "
                    "AND principal_type = 'department' AND principal_id = ?"
                )
                params: list[Any] = [self.tenant_id, account_id, pid]
            else:
                refs = self._user_refs(pid)
                placeholders = ",".join("?" * len(refs))
                sql = (
                    "DELETE FROM channel_account_grant "
                    "WHERE tenant_id = ? AND account_id = ? "
                    "AND principal_type = 'user' "
                    f"AND principal_id IN ({placeholders})"
                )
                params = [self.tenant_id, account_id, *refs]
            if role:
                mapped = str(role).strip().lower()
                if mapped == "member":
                    mapped = "use"
                sql += " AND role = ?"
                params.append(mapped)
            with _ignore_missing_table(self.db):
                cur = self.db.execute(sql, tuple(params))
                removed += int(getattr(cur, "rowcount", 0) or 0)
            if ptype == "user":
                refs = self._user_refs(pid)
                placeholders = ",".join("?" * len(refs))
                with _ignore_missing_table(self.db):
                    cur = self.db.execute(
                        "DELETE FROM channel_account_member "
                        "WHERE tenant_id = ? AND account_id = ? "
                        f"AND user_id IN ({placeholders})",
                        (self.tenant_id, account_id, *refs),
                    )
                    removed += int(getattr(cur, "rowcount", 0) or 0)
        return removed > 0

    # ------------------------------------------------------------------ 访问判定
    def access_for(
        self, account: dict[str, Any], ident: str, *,
        is_admin: bool = False, authz: Any | None = None,
        for_inbound: bool = False,
    ) -> dict[str, Any] | None:
        """解析用户对某账号的访问角色与权限；不可见返回 None。

        - ``is_admin`` / ``system.manage``：租户管理员全量；
        - ``company``：``channel.company.manage``(公司级) 可管理，租户有效用户默认可用；
        - ``department``：管理员或 ``channel.department.manage`` 且部门在授权范围可管理，
          部门及子部门成员可用；
        - ``personal``：owner + 授权用户/部门可用，管理员可代管。
        """
        ident = str(ident or "").strip()
        if not ident:
            return None
        if is_admin:
            return _access("admin", admin=True)
        if authz is not None:
            try:
                if authz.can("system.manage", require_company=True):
                    return _access("admin", admin=True)
            except Exception:  # noqa: BLE001
                pass
        scope = account_scope(account)
        refs = set(self._user_refs(ident))
        directory = self._resolve_directory(ident)
        if directory is not None:
            status = str(directory.get("status") or "active")
            if status != "active":
                return None
            if directory.get("user_id"):
                refs.add(str(directory["user_id"]))
            if directory.get("username"):
                refs.add(str(directory["username"]))
        elif for_inbound:
            # 外部身份必须解析到有效 auth_user；未绑定/匿名/非目录用户一律拒绝。
            return None
        dept_ids = self._user_department_ids(ident)
        if directory:
            for dep in directory.get("departments") or []:
                dept_id = str((dep or {}).get("dept_id") or "").strip()
                if dept_id:
                    dept_ids.add(dept_id)
        owner_id = str(account.get("owner_user_id") or "").strip()
        is_owner = bool(
            owner_id and (
                owner_id in refs
                or self.normalize_user_id(owner_id) in refs
                or ident in set(self._user_refs(owner_id))
            )
        )
        grant_role = self.grant_role_for(
            str(account.get("id") or ""), refs, dept_ids,
        )
        if grant_role == "owner":
            is_owner = True
            grant_role = ""
        can_company = False
        can_dept = False
        if authz is not None:
            try:
                can_company = bool(
                    authz.can("channel.company.manage", require_company=True)
                )
            except Exception:  # noqa: BLE001
                can_company = False
        if scope == "department":
            account_dept = str(account.get("department_id") or "").strip()
            if authz is not None and account_dept:
                try:
                    can_dept = bool(
                        authz.can("channel.department.manage", dept_id=account_dept)
                        or can_company
                    )
                except Exception:  # noqa: BLE001
                    can_dept = False

        if scope == "company":
            if is_owner:
                role, can_manage = "owner", True
            elif can_company:
                role, can_manage = "manager", True
            elif grant_role == "manager":
                role, can_manage = "manager", False
            else:
                role, can_manage = "member", False
            can_operate = can_manage or is_owner or grant_role == "manager"
            can_manage_members = can_operate
        elif scope == "department":
            children, _status = self._department_maps()
            account_dept = str(account.get("department_id") or "").strip()
            subtree = (
                self._expand_departments({account_dept}, children)
                if account_dept else set()
            )
            in_dept = bool(subtree & dept_ids)
            if not (in_dept or is_owner or grant_role or can_dept):
                return None
            if is_owner:
                role, can_manage = "owner", True
            elif can_dept:
                role, can_manage = "manager", True
            elif grant_role == "manager":
                role, can_manage = "manager", False
            else:
                role, can_manage = "member", False
            can_operate = can_manage or is_owner or grant_role == "manager"
            can_manage_members = can_operate
        else:  # personal
            if not (is_owner or grant_role or can_company):
                return None
            if is_owner:
                role, can_manage = "owner", True
            elif can_company:
                role, can_manage = "manager", True
            elif grant_role == "manager":
                role, can_manage = "manager", False
            else:
                role, can_manage = "member", False
            can_operate = can_manage or is_owner or grant_role == "manager"
            can_manage_members = can_operate
        can_connect = bool(is_admin or is_owner or can_manage)
        return {
            "role": role,
            "permissions": {
                "role": role,
                "can_use": True,
                "can_view": True,
                "can_operate": bool(can_operate),
                "can_manage": bool(can_manage),
                "can_manage_members": bool(can_manage_members),
                "can_connect": can_connect,
            },
        }

    def inbound_access(
        self, account_id: str, ident: str,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """入站鉴权：返回 (账号, 访问结果)；账号不存在返回 (None, None)。"""
        row = self._row(account_id)
        if row is None:
            return None, None
        account = self._public(row)
        access = self.access_for(account, ident, for_inbound=True)
        return account, access

    def usable_accounts(
        self, ident: str, channel_name: str | None = None, *,
        authz: Any | None = None, is_admin: bool = False,
    ) -> list[dict[str, Any]]:
        return self.list_visible(
            ident, is_admin=is_admin, channel_name=channel_name, authz=authz,
        )

    def list_visible(
        self, user_id: str, *, is_admin: bool = False,
        channel_name: str | None = None, authz: Any | None = None,
    ) -> list[dict[str, Any]]:
        """按当前用户过滤：公司级 + 部门授权范围 + 个人归属/授权。"""
        items: list[dict[str, Any]] = []
        for row in self._query_all(channel_name):
            base = self._public(row)
            access = self.access_for(
                base, user_id, is_admin=is_admin, authz=authz,
            )
            if access is None:
                continue
            items.append(
                self._public(
                    row, user_id=user_id, is_admin=is_admin,
                    my_role=access["role"], access=access,
                )
            )
        return items

    def _query_all(self, channel_name: str | None) -> list[tuple]:
        if channel_name:
            return self.db.query(
                f"SELECT {_ACCOUNT_COLUMNS} FROM channel_account "
                "WHERE tenant_id = ? AND channel_name = ? ORDER BY created_at ASC",
                (self.tenant_id, channel_name),
            )
        return self.db.query(
            f"SELECT {_ACCOUNT_COLUMNS} FROM channel_account "
            "WHERE tenant_id = ? ORDER BY channel_name, created_at ASC",
            (self.tenant_id,),
        )

    def get(self, account_id: str) -> dict[str, Any] | None:
        row = self._row(account_id)
        return self._public(row) if row else None

    def get_for_user(
        self, account_id: str, user_id: str, *, is_admin: bool = False,
        authz: Any | None = None,
    ) -> dict[str, Any] | None:
        row = self._row(account_id)
        if row is None:
            return None
        base = self._public(row)
        access = self.access_for(
            base, user_id, is_admin=is_admin, authz=authz,
        )
        if access is None:
            return None
        return self._public(
            row, user_id=user_id, is_admin=is_admin,
            my_role=access["role"], access=access,
        )

    def runtime_credentials(self, account_id: str) -> dict[str, Any]:
        row = self._row(account_id)
        if row is None:
            return {}
        data = self._public(row, include_credentials=True)
        credentials = dict(data["credentials"])
        # 员工绑定也注入旧运行时读取的位置，四个渠道无需分别改构造函数。
        credentials["employee_id"] = data["employee_id"]
        # 来源账号 id：企微入站时落 session.account_id（docs/85 P2.5）。
        credentials["account_id"] = data["id"]
        # 归属人：微信个人号扫码后据此把扫码人身份自动映射给归属人。
        credentials["owner_user_id"] = str(data.get("owner_user_id") or "")
        # 项目绑定：优先凭据里的 project_id，兼容 extra.project_id（我的机器人自助）。
        extra_project = str((data.get("extra") or {}).get("project_id") or "").strip()
        if extra_project and not credentials.get("project_id"):
            credentials["project_id"] = extra_project
        return credentials

    def account_credentials(self, account_id: str) -> dict[str, Any]:
        """账号自身凭据（不含 employee_id/account_id 注入，扫码连接器读写用）。"""
        row = self._row(account_id)
        if row is None:
            return {}
        return self._decrypt(row[6])

    def first_app_account(self, channel_name: str = "wecom") -> dict[str, Any] | None:
        rows = self.db.query(
            f"SELECT {_ACCOUNT_COLUMNS} FROM channel_account "
            "WHERE tenant_id = ? AND channel_name = ? AND mode = 'app' AND enabled = 1 "
            "ORDER BY created_at ASC LIMIT 1",
            (self.tenant_id, channel_name),
        )
        return self._public(rows[0]) if rows else None

    def first_company_app_account(
        self, channel_name: str,
    ) -> dict[str, Any] | None:
        """组织同步用：公司级自建应用账号（优先启用中的，凭据解密由调用方处理）。"""
        rows = self.db.query(
            f"SELECT {_ACCOUNT_COLUMNS} FROM channel_account "
            "WHERE tenant_id = ? AND channel_name = ? AND mode = 'app' "
            "AND scope = 'company' "
            "ORDER BY CASE WHEN enabled = 1 THEN 0 ELSE 1 END, created_at ASC LIMIT 1",
            (self.tenant_id, channel_name),
        )
        return self._public(rows[0]) if rows else None

    # ------------------------------------------------------------------ 写入
    def create(
        self, channel_name: str, *, label: str, employee_id: str = "",
        owner_user_id: str | None = None, enabled: bool = True,
        credentials: dict[str, Any] | None = None, extra: dict[str, Any] | None = None,
        mode: str = "bot", visibility: str = "private",
        scope: str | None = None, department_id: str = "",
        unauth_reply: str | None = None,
    ) -> dict[str, Any]:
        mode = str(mode or "bot").strip().lower()
        if mode not in MODES:
            raise ValueError(f"不支持的账号类型: {mode}")
        resolved_scope = str(
            scope or ("company" if mode == "app" else "personal")
        ).strip().lower()
        if resolved_scope not in SCOPES:
            raise ValueError(f"不支持的账号作用域: {resolved_scope}")
        if mode == "app" and resolved_scope != "company":
            raise ValueError("自建应用仅支持公司级作用域")
        resolved_visibility = str(visibility or "private").strip().lower()
        if resolved_visibility not in VISIBILITIES:
            raise ValueError(f"不支持的可见性: {resolved_visibility}")
        department_id = str(department_id or "").strip()
        if resolved_scope == "company":
            resolved_visibility = "shared"
            owner_user_id = None
            department_id = ""
        elif resolved_scope == "department":
            if not department_id:
                raise ValueError("部门级账号必须指定归属部门")
            resolved_visibility = "shared"
            owner_user_id = None
        else:
            department_id = ""
            if owner_user_id:
                owner_user_id = self.normalize_user_id(owner_user_id)
        account_id = uuid.uuid4().hex
        now = _now()
        sealed = self.cipher.seal(credentials or {})
        self.db.execute(
            "INSERT INTO channel_account "
            "(id, channel_name, label, employee_id, owner_user_id, enabled, "
            "credentials, extra, created_at, updated_at, tenant_id, mode, visibility, "
            "scope, department_id, unauth_reply) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (account_id, channel_name, label, employee_id, owner_user_id,
             int(bool(enabled)), sealed, json.dumps(extra or {}, ensure_ascii=False),
             now, now, self.tenant_id, mode, resolved_visibility,
             resolved_scope, department_id, str(unauth_reply or "").strip()),
        )
        return self.get(account_id) or {}

    def update(
        self, account_id: str, *, label: str | None = None,
        employee_id: str | None = None, owner_user_id: str | None = None,
        enabled: bool | None = None, credentials: dict[str, Any] | None = None,
        keep_old_credentials: bool = True, extra: dict[str, Any] | None = None,
        mode: str | None = None, visibility: str | None = None,
        scope: str | None = None, department_id: str | None = None,
        unauth_reply: str | None = None,
    ) -> dict[str, Any] | None:
        row = self._row(account_id)
        if row is None:
            return None
        current = self._public(row, include_credentials=True)
        if credentials is not None:
            merged = dict(current["credentials"]) if keep_old_credentials else {}
            merged.update(credentials or {})
            sealed = self.cipher.seal(merged)
        elif keep_old_credentials:
            sealed = row[6]
        else:
            sealed = self.cipher.seal({})

        next_mode = str(mode or current["mode"]).strip().lower()
        if next_mode not in MODES:
            raise ValueError(f"不支持的账号类型: {next_mode}")
        next_scope = str(scope or account_scope(current)).strip().lower()
        if next_scope not in SCOPES:
            raise ValueError(f"不支持的账号作用域: {next_scope}")
        if next_mode == "app" and next_scope != "company":
            raise ValueError("自建应用仅支持公司级作用域")
        next_visibility = str(
            visibility or current["visibility"] or "private"
        ).strip().lower()
        if next_visibility not in VISIBILITIES:
            raise ValueError(f"不支持的可见性: {next_visibility}")
        next_owner = (
            current["owner_user_id"] if owner_user_id is None else owner_user_id
        )
        next_dept = (
            current["department_id"]
            if department_id is None else str(department_id or "").strip()
        )
        if next_scope == "company":
            next_visibility = "shared"
            next_owner = None
            next_dept = ""
        elif next_scope == "department":
            if not next_dept:
                raise ValueError("部门级账号必须指定归属部门")
            next_visibility = "shared"
            next_owner = None
        else:
            next_dept = ""
            if next_owner:
                next_owner = self.normalize_user_id(next_owner)
        if owner_user_id is not None and next_scope == "personal":
            next_owner = self.normalize_user_id(owner_user_id) or None
        next_unauth = (
            current["unauth_reply"]
            if unauth_reply is None else str(unauth_reply).strip()
        )
        self.db.execute(
            "UPDATE channel_account SET label = ?, employee_id = ?, owner_user_id = ?, "
            "enabled = ?, credentials = ?, extra = ?, updated_at = ?, mode = ?, "
            "visibility = ?, scope = ?, department_id = ?, unauth_reply = ? "
            "WHERE id = ? AND tenant_id = ?",
            (
                current["label"] if label is None else label,
                current["employee_id"] if employee_id is None else employee_id,
                next_owner,
                int(current["enabled"] if enabled is None else bool(enabled)),
                sealed,
                json.dumps(current["extra"] if extra is None else extra, ensure_ascii=False),
                _now(), next_mode, next_visibility, next_scope, next_dept,
                next_unauth, account_id, self.tenant_id,
            ),
        )
        return self.get(account_id)

    def delete(self, account_id: str) -> bool:
        if self._row(account_id) is None:
            return False
        with _ignore_missing_table(self.db):
            self.db.execute(
                "DELETE FROM channel_account_grant "
                "WHERE account_id = ? AND tenant_id = ?",
                (account_id, self.tenant_id),
            )
        with _ignore_missing_table(self.db):
            self.db.execute(
                "DELETE FROM channel_account_member "
                "WHERE account_id = ? AND tenant_id = ?",
                (account_id, self.tenant_id),
            )
        self.db.execute(
            "DELETE FROM channel_account WHERE id = ? AND tenant_id = ?",
            (account_id, self.tenant_id),
        )
        return True

    # ------------------------------------------------------------------ 成员（旧接口兼容）
    def member_role(self, account_id: str, user_id: str) -> str:
        account = self.get(account_id)
        if account is None:
            return ""
        refs = set(self._user_refs(user_id))
        dept_ids = self._user_department_ids(user_id)
        role = self.grant_role_for(account_id, refs, dept_ids)
        if role == "owner":
            return "owner"
        return _GRANT_ROLE_TO_LEGACY.get(role, "")

    def list_members(self, account_id: str) -> list[dict[str, Any]]:
        account = self.get(account_id)
        if account is None:
            return []
        items: list[dict[str, Any]] = []
        seen_users: set[str] = set()
        if account.get("owner_user_id"):
            items.append(
                {
                    "account_id": account_id,
                    "user_id": account["owner_user_id"],
                    "role": "owner",
                    "granted_by": None,
                    "created_at": _iso_value(account.get("created_at")),
                }
            )
            seen_users.add(str(account["owner_user_id"]))
        for grant in self._grant_rows(account_id):
            if grant["principal_type"] != "user":
                continue
            uid = str(grant["principal_id"])
            if uid in seen_users:
                continue
            seen_users.add(uid)
            role = _GRANT_ROLE_TO_LEGACY.get(
                str(grant.get("role") or "use"), "member"
            )
            if grant.get("role") == "owner":
                role = "owner"
            items.append({
                "account_id": account_id,
                "user_id": uid,
                "role": role,
                "granted_by": grant.get("granted_by"),
                "created_at": _iso_value(grant.get("created_at")),
            })
        return items

    def add_member(
        self, account_id: str, user_id: str, role: str = "member",
        granted_by: str | None = None,
    ) -> dict[str, Any] | None:
        value = str(role or "member").strip().lower()
        if value not in MEMBER_ROLES and value != "use":
            raise ValueError("角色只能是 manager 或 member")
        account = self.get(account_id)
        if account is None:
            return None
        if (
            account.get("owner_user_id")
            and account["owner_user_id"] in set(self._user_refs(user_id))
        ):
            raise ValueError("owner 不能重复加入成员列表")
        mapped = "manager" if value == "manager" else "use"
        grant = self.upsert_grant(
            account_id, "user", user_id, mapped, granted_by=granted_by,
        )
        legacy_role = "manager" if mapped == "manager" else "member"
        return {
            "account_id": account_id,
            "user_id": (grant or {}).get("principal_id", user_id),
            "principal_type": "user",
            "role": legacy_role,
            "granted_by": granted_by,
            "created_at": (grant or {}).get("created_at"),
        }

    def remove_member(self, account_id: str, user_id: str) -> bool:
        account = self.get(account_id)
        if account is None:
            return False
        refs = set(self._user_refs(user_id))
        if account.get("owner_user_id") in refs:
            return False
        return self.remove_grant(account_id, "user", user_id)

    def legacy_credentials(self, channel_name: str) -> dict[str, Any]:
        """旧单实例配置的运行时凭据（保留兼容，不与新账号混用）。"""
        return self.legacy.credentials(channel_name)


class _ignore_missing_table:
    """旧库未迁移时忽略表不存在错误（不吞业务异常）。"""

    def __init__(self, db: Any) -> None:
        self.db = db

    def __enter__(self) -> Any:
        return self.db

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc is None:
            return False
        text = str(exc).lower()
        if (
            exc_type is not None
            and issubclass(exc_type, Exception)
            and (
                "no such table" in text
                or "does not exist" in text
                or "undefinedtable" in text
            )
        ):
            return True
        return False


def _access(role: str, *, admin: bool = False) -> dict[str, Any]:
    if admin:
        return {
            "role": "admin",
            "permissions": {
                "role": "admin", "can_use": True, "can_view": True,
                "can_operate": True, "can_manage": True,
                "can_manage_members": True, "can_connect": True,
            },
        }
    return {
        "role": role,
        "permissions": permissions_for({"mode": "bot", "scope": "personal"}, role),
    }


def _resolve_role(
    account: dict[str, Any], user_id: str, member_role: str = "",
    *, refs: set[str] | None = None,
) -> str:
    ident_set = refs if refs is not None else {user_id}
    owner = account.get("owner_user_id")
    if owner and (owner == user_id or owner in ident_set):
        return "owner"
    if member_role:
        return member_role
    if account_scope(account) == "company" or str(account.get("mode") or "") == "app":
        return "member"
    return ""


def permissions_for(
    account: dict[str, Any], role: str, *, is_admin: bool = False,
) -> dict[str, Any]:
    """账号级权限矩阵：管理、启停、成员管理、使用与查看。"""
    if is_admin or role == "admin":
        return {
            "role": "admin", "can_use": True, "can_view": True,
            "can_operate": True, "can_manage": True,
            "can_manage_members": True, "can_connect": True,
        }
    scope = account_scope(account)
    if scope == "company":
        if role == "owner":
            return {
                "role": "owner", "can_use": True, "can_view": True,
                "can_operate": True, "can_manage": True,
                "can_manage_members": True, "can_connect": True,
            }
        return {
            "role": role or "member", "can_use": True, "can_view": True,
            "can_operate": False, "can_manage": False,
            "can_manage_members": False, "can_connect": False,
        }
    if role == "owner":
        return {
            "role": role, "can_use": True, "can_view": True,
            "can_operate": True, "can_manage": True,
            "can_manage_members": True, "can_connect": True,
        }
    if role == "manager":
        return {
            "role": role, "can_use": True, "can_view": True,
            "can_operate": True, "can_manage": False,
            "can_manage_members": True, "can_connect": False,
        }
    if role == "member":
        return {
            "role": role, "can_use": True, "can_view": True,
            "can_operate": False, "can_manage": False,
            "can_manage_members": False, "can_connect": False,
        }
    return {
        "role": "", "can_use": False, "can_view": False,
        "can_operate": False, "can_manage": False,
        "can_manage_members": False, "can_connect": False,
    }


def _json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}
