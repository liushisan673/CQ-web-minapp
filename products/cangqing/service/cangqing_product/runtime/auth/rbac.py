"""用户 RBAC（migration 054）：权限码、角色、作用域与数据范围。

- 内置角色（tenant_admin / department_admin / member）定义在代码，按租户惰性落库；
- ``user_role`` 以 ``user_id`` 关联，带 ``scope_type(company|department)`` 与 ``scope_id``；
- 旧 ``auth_user.role=admin`` 视为隐式 ``tenant_admin``（兼容既有管理员账号）；
- 未授予额外角色的普通成员保持 ``member`` 行为（无管理权限）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

PERMISSIONS: dict[str, dict[str, str]] = {
    "admin.access": {
        "name": "进入管理后台",
        "module": "基础",
        "description": "可进入控制台管理后台；具体操作仍需其他权限码",
    },
    "system.manage": {
        "name": "系统全量管理",
        "module": "基础",
        "description": "租户级全量管理（兼容旧管理员）；仅租户管理员拥有",
    },
    "user.manage": {
        "name": "用户与角色管理",
        "module": "系统",
        "description": "创建/编辑/删除用户、分配角色与作用域",
    },
    "org.manage": {
        "name": "组织与部门管理",
        "module": "系统",
        "description": "新增/编辑/停用/删除部门、导入组织树、设置负责人",
    },
    "org.member.manage": {
        "name": "部门成员管理",
        "module": "组织",
        "description": "在授权部门范围内添加/移除成员、调整部门归属",
    },
    "employee.manage": {
        "name": "员工/智能体管理",
        "module": "运营",
        "description": "导入、上下岗、提示词与员工配置",
    },
    "model.manage": {
        "name": "模型管理",
        "module": "能力",
        "description": "模型供应商与默认模型配置",
    },
    "knowledge.manage": {
        "name": "知识库管理",
        "module": "能力",
        "description": "知识文档上传、重建与删除",
    },
    "connector.manage": {
        "name": "连接器管理",
        "module": "能力",
        "description": "MCP 连接器增删改与测试",
    },
    "skill.manage": {
        "name": "技能管理",
        "module": "能力",
        "description": "技能编辑、版本、市场与覆盖",
    },
    "schedule.manage": {
        "name": "定时任务管理",
        "module": "运营",
        "description": "定时任务创建、修改与启停",
    },
    "channel.company.manage": {
        "name": "公司级渠道管理",
        "module": "渠道",
        "description": "公司级渠道接入、企业应用与共享机器人配置",
    },
    "channel.department.manage": {
        "name": "部门级渠道管理",
        "module": "渠道",
        "description": "授权部门范围内的渠道与部门共享机器人",
    },
    "audit.read": {
        "name": "查看处理记录/审计",
        "module": "运营",
        "description": "按数据范围查看处理记录与审计事件",
    },
    "tenant.manage": {
        "name": "租户治理",
        "module": "平台",
        "description": "租户开通/停用/移交（另受平台管理员约束）",
    },
}

PERMISSION_ORDER = tuple(PERMISSIONS)
ALL_PERMISSION_CODES = PERMISSION_ORDER

DATA_SCOPES: dict[str, str] = {
    "all": "全部（租户内）",
    "company": "公司级",
    "dept_and_children": "本部门及子部门",
    "dept_only": "仅本部门",
    "self": "仅本人",
}

BUILTIN_ROLES: dict[str, dict[str, Any]] = {
    "tenant_admin": {
        "name": "租户管理员",
        "description": "租户内全部管理权限（兼容旧 admin 账号）",
        "data_scope": "all",
        "permissions": list(ALL_PERMISSION_CODES),
    },
    "department_admin": {
        "name": "部门管理员",
        "description": "管理所授权部门及子部门的成员、部门级渠道与审计只读",
        "data_scope": "dept_and_children",
        "permissions": [
            "admin.access",
            "org.member.manage",
            "channel.department.manage",
            "audit.read",
        ],
    },
    "member": {
        "name": "普通成员",
        "description": "工作区对话与个人资源（默认角色，无管理权限）",
        "data_scope": "self",
        "permissions": [],
    },
}

ROLE_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,39}$")
SCOPE_TYPES = ("company", "department")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_tenant(tenant_id: str | None) -> str:
    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    return normalize_tenant_id(tenant_id)


def _open_db(tenant_id: str):
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant_id)


def _close_db(db: Any) -> None:
    try:
        db.close()
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ 内置角色落库
def ensure_builtin_roles(tenant_id: str, db: Any) -> None:
    """把代码中的权限码与内置角色同步到库（幂等；未迁移 054 时静默跳过）。"""
    try:
        role_rows = db.query(
            "SELECT role_id, name, description, data_scope FROM role "
            "WHERE tenant_id = ? AND builtin = 1",
            (tenant_id,),
        )
        existing_roles = {
            str(row[0]): (str(row[1]), str(row[2]), str(row[3])) for row in role_rows
        }
        perm_rows = db.query(
            "SELECT role_id, permission_code FROM role_permission WHERE tenant_id = ?",
            (tenant_id,),
        )
        existing_perms: dict[str, set[str]] = {}
        for role_id, code in perm_rows:
            existing_perms.setdefault(str(role_id), set()).add(str(code))
        perm_count = int(db.query("SELECT COUNT(*) FROM permission")[0][0] or 0)
        need = perm_count < len(PERMISSIONS)
        if not need:
            for role_id, spec in BUILTIN_ROLES.items():
                expected = set(spec["permissions"])
                if role_id not in existing_roles:
                    need = True
                    break
                if existing_roles[role_id] != (
                    spec["name"], spec["description"], spec["data_scope"],
                ):
                    need = True
                    break
                if existing_perms.get(role_id, set()) != expected:
                    need = True
                    break
        if not need:
            return
        now = _now()
        with db.transaction():
            for code, spec in PERMISSIONS.items():
                db.execute(
                    "INSERT INTO permission (code, name, module, description) "
                    "VALUES (?,?,?,?) ON CONFLICT (code) DO UPDATE SET "
                    "name = excluded.name, module = excluded.module, "
                    "description = excluded.description",
                    (code, spec["name"], spec["module"], spec.get("description", "")),
                )
            for role_id, spec in BUILTIN_ROLES.items():
                db.execute(
                    "INSERT INTO role "
                    "(tenant_id, role_id, name, description, builtin, data_scope, "
                    "created_at, updated_at) VALUES (?,?,?,?,1,?,?,?) "
                    "ON CONFLICT (tenant_id, role_id) DO UPDATE SET "
                    "name = excluded.name, description = excluded.description, "
                    "builtin = excluded.builtin, data_scope = excluded.data_scope, "
                    "updated_at = excluded.updated_at",
                    (
                        tenant_id, role_id, spec["name"], spec["description"],
                        spec["data_scope"], now, now,
                    ),
                )
                db.execute(
                    "DELETE FROM role_permission WHERE tenant_id = ? AND role_id = ?",
                    (tenant_id, role_id),
                )
                for code in spec["permissions"]:
                    db.execute(
                        "INSERT INTO role_permission "
                        "(tenant_id, role_id, permission_code) VALUES (?,?,?) "
                        "ON CONFLICT (tenant_id, role_id, permission_code) DO NOTHING",
                        (tenant_id, role_id, code),
                    )
    except Exception:  # noqa: BLE001 - 旧库未迁移时保持 legacy admin/member 行为
        return


# ------------------------------------------------------------------ 授权解析
@dataclass(frozen=True)
class RoleGrant:
    role_id: str
    role_name: str
    data_scope: str
    scope_type: str
    scope_id: str
    permissions: tuple[str, ...]
    company_wide: bool
    department_ids: tuple[str, ...]
    builtin: bool = False

    def to_public(self) -> dict[str, Any]:
        return {
            "role_id": self.role_id,
            "name": self.role_name,
            "data_scope": self.data_scope,
            "scope_type": self.scope_type,
            "scope_id": self.scope_id,
            "company_wide": self.company_wide,
            "department_ids": list(self.department_ids),
            "permissions": list(self.permissions),
            "builtin": self.builtin,
        }


@dataclass(frozen=True)
class Authz:
    tenant_id: str
    username: str
    user_id: str
    legacy_role: str
    permissions: tuple[str, ...]
    grants: tuple[RoleGrant, ...]
    roles: tuple[dict[str, Any], ...]
    managed_departments: tuple[dict[str, Any], ...]

    def can(
        self, code: str, *, dept_id: str | None = None,
        require_company: bool = False,
    ) -> bool:
        if code not in self.permissions:
            return False
        matching = [g for g in self.grants if code in g.permissions]
        if not matching:
            return False
        if require_company:
            return any(g.company_wide for g in matching)
        if dept_id is None:
            return True
        return any(
            g.company_wide or dept_id in g.department_ids for g in matching
        )

    def scope_for(self, code: str) -> set[str] | None:
        """权限码的数据范围：None=公司/租户全部；set=部门 id 集合；空集=无权。"""
        matching = [g for g in self.grants if code in g.permissions]
        if not matching:
            return set()
        if any(g.company_wide for g in matching):
            return None
        out: set[str] = set()
        for grant in matching:
            out.update(grant.department_ids)
        return out


def _empty_authz(
    tenant_id: str, username: str, user_id: str, legacy_role: str,
) -> Authz:
    member = {
        "role_id": "member",
        "name": BUILTIN_ROLES["member"]["name"],
        "data_scope": "self",
        "scope_type": "company",
        "scope_id": "",
        "builtin": True,
        "permissions": [],
    }
    return Authz(
        tenant_id=tenant_id,
        username=username,
        user_id=user_id,
        legacy_role=legacy_role,
        permissions=(),
        grants=(),
        roles=(member,),
        managed_departments=(),
    )


def _admin_authz(
    tenant_id: str, username: str, user_id: str, legacy_role: str,
) -> Authz:
    all_perms = tuple(ALL_PERMISSION_CODES)
    grant = RoleGrant(
        role_id="tenant_admin",
        role_name=BUILTIN_ROLES["tenant_admin"]["name"],
        data_scope="all",
        scope_type="company",
        scope_id="",
        permissions=all_perms,
        company_wide=True,
        department_ids=(),
        builtin=True,
    )
    role = {
        "role_id": "tenant_admin",
        "name": BUILTIN_ROLES["tenant_admin"]["name"],
        "data_scope": "all",
        "scope_type": "company",
        "scope_id": "",
        "builtin": True,
        "permissions": list(all_perms),
    }
    return Authz(
        tenant_id=tenant_id,
        username=username,
        user_id=user_id,
        legacy_role=legacy_role,
        permissions=all_perms,
        grants=(grant,),
        roles=(role,),
        managed_departments=(),
    )


def _department_maps(
    tenant_id: str, db: Any,
) -> tuple[dict[str, list[str]], dict[str, str]]:
    from cangqing_product.runtime.storage import org

    try:
        depts = org.list_departments(tenant_id)
    except Exception:  # noqa: BLE001
        depts = []
    children: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for item in depts:
        dept_id = str(item["dept_id"])
        names[dept_id] = str(item.get("name") or dept_id)
        children.setdefault(str(item.get("parent_id") or ""), []).append(dept_id)
    return children, names


def _expand_department(
    dept_id: str, children: dict[str, list[str]], include_children: bool,
) -> list[str]:
    if not dept_id or not include_children:
        return [dept_id] if dept_id else []
    out: list[str] = []
    stack = [dept_id]
    seen: set[str] = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        out.append(current)
        stack.extend(children.get(current, []))
    return out


def _lookup_user(
    tenant_id: str, ident: str, db: Any,
) -> tuple[str, str, str]:
    """返回 (username, user_id, db_role)；环境变量/不存在账号按稳定 ID 处理。"""
    from cangqing_product.runtime.storage import org

    ident = str(ident or "").strip()
    if not ident:
        return "", "", ""
    row = None
    try:
        rows = db.query(
            "SELECT username, COALESCE(user_id, ''), role FROM auth_user "
            "WHERE tenant_id = ? AND username = ?",
            (tenant_id, ident),
        )
        if not rows:
            rows = db.query(
                "SELECT username, COALESCE(user_id, ''), role FROM auth_user "
                "WHERE tenant_id = ? AND user_id = ?",
                (tenant_id, ident),
            )
        row = rows[0] if rows else None
    except Exception:  # noqa: BLE001
        row = None
    if row is None:
        return ident, org.stable_user_id(tenant_id, ident), ""
    username = str(row[0])
    user_id = str(row[1] or "").strip()
    if not user_id:
        user_id = org.ensure_auth_user_id(db, tenant_id, username)
    return username, user_id, str(row[2] or "")


def get_authz(
    tenant_id: str | None, ident: str, *,
    legacy_role: str | None = None, db: Any | None = None,
) -> Authz:
    """解析用户有效权限、角色授权与可管理部门集合。"""
    tenant = _normalize_tenant(tenant_id)
    ident = str(ident or "").strip()
    if not ident:
        return _empty_authz(tenant, "", "", legacy_role or "member")
    if legacy_role == "admin":
        # 兼容旧管理员/开发身份：无需访问数据库即可获得全部权限。
        return _admin_authz(tenant, ident, ident, "admin")
    own_db = False
    if db is None:
        try:
            db = _open_db(tenant)
            own_db = True
        except Exception:  # noqa: BLE001
            db = None
    try:
        if db is None:
            role = legacy_role if legacy_role in ("admin", "member") else "member"
            return (
                _admin_authz(tenant, ident, ident, "admin")
                if role == "admin"
                else _empty_authz(tenant, ident, ident, role)
            )
        username, user_id, db_role = _lookup_user(tenant, ident, db)
        effective_role = (
            legacy_role if legacy_role in ("admin", "member")
            else (db_role if db_role in ("admin", "member") else "member")
        )
        if effective_role == "admin":
            return _admin_authz(tenant, username or ident, user_id, "admin")
        if not username:
            username = ident
        ensure_builtin_roles(tenant, db)
        grant_rows = db.query(
            "SELECT ur.role_id, ur.scope_type, ur.scope_id, COALESCE(r.name, ''), "
            "COALESCE(r.data_scope, 'company'), COALESCE(r.builtin, 0) "
            "FROM user_role ur LEFT JOIN role r "
            "ON r.tenant_id = ur.tenant_id AND r.role_id = ur.role_id "
            "WHERE ur.tenant_id = ? AND ur.user_id = ? "
            "ORDER BY ur.role_id, ur.scope_type, ur.scope_id",
            (tenant, user_id),
        )
        if not grant_rows:
            return _empty_authz(tenant, username, user_id, "member")
        perm_rows = db.query(
            "SELECT role_id, permission_code FROM role_permission WHERE tenant_id = ?",
            (tenant,),
        )
        role_perms: dict[str, list[str]] = {}
        for role_id, code in perm_rows:
            role_perms.setdefault(str(role_id), []).append(str(code))
        children, dept_names = _department_maps(tenant, db)
        grants: list[RoleGrant] = []
        role_items: list[dict[str, Any]] = []
        permissions: set[str] = set()
        managed_dept_ids: set[str] = set()
        for row in grant_rows:
            role_id = str(row[0])
            scope_type = str(row[1] or "company")
            if scope_type not in SCOPE_TYPES:
                scope_type = "company"
            scope_id = str(row[2] or "").strip()
            role_name = str(row[3] or role_id)
            data_scope = str(row[4] or "company")
            builtin = bool(row[5])
            perms = tuple(sorted(set(role_perms.get(role_id, []))))
            if scope_type == "department" and scope_id:
                include_children = data_scope == "dept_and_children"
                dept_ids = tuple(
                    _expand_department(scope_id, children, include_children)
                )
                company_wide = False
            else:
                dept_ids = ()
                company_wide = True
                scope_id = ""
            grants.append(RoleGrant(
                role_id=role_id,
                role_name=role_name,
                data_scope=data_scope,
                scope_type=scope_type,
                scope_id=scope_id,
                permissions=perms,
                company_wide=company_wide,
                department_ids=dept_ids,
                builtin=builtin,
            ))
            permissions.update(perms)
            if not company_wide:
                managed_dept_ids.update(dept_ids)
            role_items.append({
                "role_id": role_id,
                "name": role_name,
                "data_scope": data_scope,
                "scope_type": scope_type,
                "scope_id": scope_id,
                "builtin": builtin,
                "company_wide": company_wide,
                "department_ids": list(dept_ids),
                "permissions": list(perms),
            })
        managed_departments = tuple(
            {
                "dept_id": dept_id,
                "name": dept_names.get(dept_id, dept_id),
            }
            for dept_id in sorted(managed_dept_ids)
        )
        return Authz(
            tenant_id=tenant,
            username=username,
            user_id=user_id,
            legacy_role="member",
            permissions=tuple(sorted(permissions)),
            grants=tuple(grants),
            roles=tuple(role_items),
            managed_departments=managed_departments,
        )
    except Exception:  # noqa: BLE001 - 权限表不可用时不放权
        if legacy_role == "admin":
            return _admin_authz(tenant, ident, ident, "admin")
        return _empty_authz(tenant, ident, ident, legacy_role or "member")
    finally:
        if own_db and db is not None:
            _close_db(db)


# ------------------------------------------------------------------ 角色管理
def list_permissions() -> list[dict[str, Any]]:
    return [
        {
            "code": code,
            "name": spec["name"],
            "module": spec.get("module", ""),
            "description": spec.get("description", ""),
        }
        for code, spec in PERMISSIONS.items()
    ]


def _role_public(
    role_id: str, name: str, description: str, builtin: bool,
    data_scope: str, permissions: list[str],
) -> dict[str, Any]:
    return {
        "role_id": role_id,
        "name": name,
        "description": description,
        "builtin": builtin,
        "data_scope": data_scope,
        "permissions": sorted(set(permissions)),
    }


def list_roles(tenant_id: str | None, *, db: Any | None = None) -> list[dict[str, Any]]:
    tenant = _normalize_tenant(tenant_id)
    own_db = db is None
    if db is None:
        db = _open_db(tenant)
    try:
        ensure_builtin_roles(tenant, db)
        rows = db.query(
            "SELECT role_id, name, description, builtin, data_scope FROM role "
            "WHERE tenant_id = ? ORDER BY builtin DESC, role_id",
            (tenant,),
        )
        perm_rows = db.query(
            "SELECT role_id, permission_code FROM role_permission WHERE tenant_id = ?",
            (tenant,),
        )
        perms: dict[str, list[str]] = {}
        for role_id, code in perm_rows:
            perms.setdefault(str(role_id), []).append(str(code))
        items = [
            _role_public(
                str(row[0]), str(row[1]), str(row[2] or ""), bool(row[3]),
                str(row[4] or "company"), perms.get(str(row[0]), []),
            )
            for row in rows
        ]
        order = {role_id: index for index, role_id in enumerate(BUILTIN_ROLES)}
        items.sort(key=lambda item: (
            0 if item["role_id"] in order else 1,
            order.get(item["role_id"], 999),
            item["role_id"],
        ))
        return items
    finally:
        if own_db:
            _close_db(db)


def _validate_permissions(permissions: list[str] | None) -> list[str]:
    clean: list[str] = []
    for code in permissions or []:
        value = str(code or "").strip()
        if not value:
            continue
        if value not in PERMISSIONS:
            raise ValueError(f"未知权限码: {value}")
        if value not in clean:
            clean.append(value)
    return clean


def _validate_data_scope(data_scope: str | None) -> str:
    value = str(data_scope or "company").strip()
    if value not in DATA_SCOPES:
        raise ValueError(f"未知数据范围: {value}")
    return value


def create_role(
    tenant_id: str | None, role_id: str, name: str, *,
    description: str = "", data_scope: str = "company",
    permissions: list[str] | None = None, db: Any | None = None,
) -> dict[str, Any]:
    tenant = _normalize_tenant(tenant_id)
    role_id = str(role_id or "").strip()
    name = str(name or "").strip()
    if not ROLE_ID_RE.match(role_id):
        raise ValueError("角色标识需以字母开头，2–40 位字母/数字/下划线/短横线")
    if role_id in BUILTIN_ROLES:
        raise ValueError("角色标识与内置角色冲突")
    if not name:
        raise ValueError("角色名称不能为空")
    scope = _validate_data_scope(data_scope)
    perms = _validate_permissions(permissions)
    own_db = db is None
    if db is None:
        db = _open_db(tenant)
    try:
        ensure_builtin_roles(tenant, db)
        exists = db.query(
            "SELECT 1 FROM role WHERE tenant_id = ? AND role_id = ?",
            (tenant, role_id),
        )
        if exists:
            raise ValueError("角色已存在")
        now = _now()
        with db.transaction():
            db.execute(
                "INSERT INTO role (tenant_id, role_id, name, description, builtin, "
                "data_scope, created_at, updated_at) VALUES (?,?,?,?,0,?,?,?)",
                (tenant, role_id, name, description.strip(), scope, now, now),
            )
            for code in perms:
                db.execute(
                    "INSERT INTO role_permission (tenant_id, role_id, permission_code) "
                    "VALUES (?,?,?) ON CONFLICT (tenant_id, role_id, permission_code) "
                    "DO NOTHING",
                    (tenant, role_id, code),
                )
        return _role_public(role_id, name, description.strip(), False, scope, perms)
    finally:
        if own_db:
            _close_db(db)


def update_role(
    tenant_id: str | None, role_id: str, *,
    name: str | None = None, description: str | None = None,
    data_scope: str | None = None, permissions: list[str] | None = None,
    db: Any | None = None,
) -> dict[str, Any]:
    tenant = _normalize_tenant(tenant_id)
    role_id = str(role_id or "").strip()
    own_db = db is None
    if db is None:
        db = _open_db(tenant)
    try:
        ensure_builtin_roles(tenant, db)
        rows = db.query(
            "SELECT name, description, builtin, data_scope FROM role "
            "WHERE tenant_id = ? AND role_id = ?",
            (tenant, role_id),
        )
        if not rows:
            raise ValueError("角色不存在")
        if bool(rows[0][2]):
            raise ValueError("内置角色不可修改")
        current_name = str(rows[0][0])
        current_desc = str(rows[0][1] or "")
        current_scope = str(rows[0][3] or "company")
        next_name = (name.strip() if name is not None else current_name) or current_name
        next_desc = description.strip() if description is not None else current_desc
        next_scope = (
            _validate_data_scope(data_scope) if data_scope is not None else current_scope
        )
        next_perms = (
            _validate_permissions(permissions) if permissions is not None else None
        )
        now = _now()
        with db.transaction():
            db.execute(
                "UPDATE role SET name = ?, description = ?, data_scope = ?, "
                "updated_at = ? WHERE tenant_id = ? AND role_id = ?",
                (next_name, next_desc, next_scope, now, tenant, role_id),
            )
            if next_perms is not None:
                db.execute(
                    "DELETE FROM role_permission WHERE tenant_id = ? AND role_id = ?",
                    (tenant, role_id),
                )
                for code in next_perms:
                    db.execute(
                        "INSERT INTO role_permission "
                        "(tenant_id, role_id, permission_code) VALUES (?,?,?) "
                        "ON CONFLICT (tenant_id, role_id, permission_code) DO NOTHING",
                        (tenant, role_id, code),
                    )
        if next_perms is None:
            next_perms = [
                str(row[0]) for row in db.query(
                    "SELECT permission_code FROM role_permission "
                    "WHERE tenant_id = ? AND role_id = ?",
                    (tenant, role_id),
                )
            ]
        return _role_public(role_id, next_name, next_desc, False, next_scope, next_perms)
    finally:
        if own_db:
            _close_db(db)


def delete_role(tenant_id: str | None, role_id: str, *, db: Any | None = None) -> None:
    tenant = _normalize_tenant(tenant_id)
    role_id = str(role_id or "").strip()
    own_db = db is None
    if db is None:
        db = _open_db(tenant)
    try:
        ensure_builtin_roles(tenant, db)
        rows = db.query(
            "SELECT builtin FROM role WHERE tenant_id = ? AND role_id = ?",
            (tenant, role_id),
        )
        if not rows:
            raise ValueError("角色不存在")
        if bool(rows[0][0]):
            raise ValueError("内置角色不可删除")
        with db.transaction():
            db.execute(
                "DELETE FROM role_permission WHERE tenant_id = ? AND role_id = ?",
                (tenant, role_id),
            )
            db.execute(
                "DELETE FROM user_role WHERE tenant_id = ? AND role_id = ?",
                (tenant, role_id),
            )
            db.execute(
                "DELETE FROM role WHERE tenant_id = ? AND role_id = ?",
                (tenant, role_id),
            )
    finally:
        if own_db:
            _close_db(db)


# ------------------------------------------------------------------ 用户角色授权
def _resolve_directory_identity(
    tenant: str, ident: str, db: Any,
) -> dict[str, Any] | None:
    from cangqing_product.runtime.services.auth import resolve_directory_user

    try:
        return resolve_directory_user(tenant, ident, db=db)
    except Exception:  # noqa: BLE001
        return None


def _grant_public_rows(
    tenant: str, user_id: str, db: Any,
) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT ur.role_id, ur.scope_type, ur.scope_id, ur.granted_by, "
        "ur.created_at, COALESCE(r.name, ur.role_id), "
        "COALESCE(r.data_scope, 'company'), COALESCE(r.builtin, 0) "
        "FROM user_role ur LEFT JOIN role r "
        "ON r.tenant_id = ur.tenant_id AND r.role_id = ur.role_id "
        "WHERE ur.tenant_id = ? AND ur.user_id = ? "
        "ORDER BY ur.role_id, ur.scope_type, ur.scope_id",
        (tenant, user_id),
    )
    return [
        {
            "role_id": str(row[0]),
            "role_name": str(row[5]),
            "scope_type": str(row[1] or "company"),
            "scope_id": str(row[2] or ""),
            "granted_by": row[3],
            "created_at": row[4],
            "data_scope": str(row[6] or "company"),
            "builtin": bool(row[7]),
        }
        for row in rows
    ]


def get_user_roles(
    tenant_id: str | None, ident: str, *, db: Any | None = None,
) -> dict[str, Any]:
    tenant = _normalize_tenant(tenant_id)
    own_db = db is None
    if db is None:
        db = _open_db(tenant)
    try:
        ensure_builtin_roles(tenant, db)
        user = _resolve_directory_identity(tenant, ident, db)
        if user is None:
            raise ValueError("用户不存在")
        grants = _grant_public_rows(tenant, user["user_id"], db)
        authz = get_authz(tenant, user["username"], legacy_role="member", db=db)
        return {
            "user_id": user["user_id"],
            "username": user["username"],
            "display_name": user.get("display_name") or user["username"],
            "grants": grants,
            "roles": list(authz.roles),
            "permissions": list(authz.permissions),
            "managed_departments": list(authz.managed_departments),
        }
    finally:
        if own_db:
            _close_db(db)


def set_user_roles(
    tenant_id: str | None, ident: str, items: list[dict[str, Any]],
    *, granted_by: str | None = None, db: Any | None = None,
) -> dict[str, Any]:
    from cangqing_product.runtime.storage import org

    tenant = _normalize_tenant(tenant_id)
    own_db = db is None
    if db is None:
        db = _open_db(tenant)
    try:
        ensure_builtin_roles(tenant, db)
        user = _resolve_directory_identity(tenant, ident, db)
        if user is None:
            raise ValueError("用户不存在")
        user_id = user["user_id"]
        roles = {
            str(row[0]): str(row[1]) for row in db.query(
                "SELECT role_id, COALESCE(data_scope, 'company') FROM role "
                "WHERE tenant_id = ?",
                (tenant,),
            )
        }
        clean: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for raw in items or []:
            role_id = str((raw or {}).get("role_id") or "").strip()
            if not role_id:
                continue
            if role_id not in roles:
                raise ValueError(f"角色不存在: {role_id}")
            scope_type = str((raw or {}).get("scope_type") or "company").strip()
            if scope_type not in SCOPE_TYPES:
                raise ValueError(f"未知作用域类型: {scope_type}")
            scope_id = str((raw or {}).get("scope_id") or "").strip()
            if scope_type == "department":
                if not scope_id:
                    raise ValueError(f"部门作用域必须指定 scope_id: {role_id}")
                dept = org.get_department(tenant, scope_id)
                if dept is None:
                    raise ValueError(f"部门不存在: {scope_id}")
                if dept.get("status") != "active":
                    raise ValueError(f"部门已停用，不能授权: {scope_id}")
            else:
                scope_id = ""
            key = (role_id, scope_type, scope_id)
            if key in seen:
                continue
            seen.add(key)
            clean.append({
                "role_id": role_id,
                "scope_type": scope_type,
                "scope_id": scope_id,
            })
        now = _now()
        with db.transaction():
            db.execute(
                "DELETE FROM user_role WHERE tenant_id = ? AND user_id = ?",
                (tenant, user_id),
            )
            for item in clean:
                db.execute(
                    "INSERT INTO user_role "
                    "(tenant_id, user_id, role_id, scope_type, scope_id, granted_by, "
                    "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        tenant, user_id, item["role_id"], item["scope_type"],
                        item["scope_id"], granted_by, now, now,
                    ),
                )
        authz = get_authz(tenant, user["username"], legacy_role="member", db=db)
        return {
            "user_id": user_id,
            "username": user["username"],
            "display_name": user.get("display_name") or user["username"],
            "grants": _grant_public_rows(tenant, user_id, db),
            "roles": list(authz.roles),
            "permissions": list(authz.permissions),
            "managed_departments": list(authz.managed_departments),
        }
    finally:
        if own_db:
            _close_db(db)


def sync_external_roles(
    tenant_id: str | None, user_id: str, items: list[dict[str, Any]],
    *, source: str, db: Any | None = None,
) -> list[dict[str, Any]]:
    """同步外部身份源（IdP）授予的角色：只替换 granted_by=source 的授权。

    手工在控制台授予的其它授权（granted_by 为管理员账号）保持不变。
    """
    from cangqing_product.runtime.storage import org

    tenant = _normalize_tenant(tenant_id)
    source = str(source or "").strip()
    if not source:
        raise ValueError("外部角色同步需要 source 标识")
    own_db = db is None
    if db is None:
        db = _open_db(tenant)
    try:
        ensure_builtin_roles(tenant, db)
        roles = {
            str(row[0]) for row in db.query(
                "SELECT role_id FROM role WHERE tenant_id = ?", (tenant,),
            )
        }
        clean: list[dict[str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for raw in items or []:
            role_id = str((raw or {}).get("role_id") or "").strip()
            if not role_id:
                continue
            if role_id not in roles:
                raise ValueError(f"角色不存在: {role_id}")
            scope_type = str((raw or {}).get("scope_type") or "company").strip()
            if scope_type not in SCOPE_TYPES:
                raise ValueError(f"未知作用域类型: {scope_type}")
            scope_id = str((raw or {}).get("scope_id") or "").strip()
            if scope_type == "department":
                if not scope_id:
                    raise ValueError(f"部门作用域必须指定 scope_id: {role_id}")
                if org.get_department(tenant, scope_id) is None:
                    raise ValueError(f"部门不存在: {scope_id}")
            else:
                scope_id = ""
            key = (role_id, scope_type, scope_id)
            if key in seen:
                continue
            seen.add(key)
            clean.append({
                "role_id": role_id, "scope_type": scope_type, "scope_id": scope_id,
            })
        now = _now()
        with db.transaction():
            db.execute(
                "DELETE FROM user_role WHERE tenant_id = ? AND user_id = ? "
                "AND granted_by = ?",
                (tenant, user_id, source),
            )
            for item in clean:
                db.execute(
                    "INSERT INTO user_role "
                    "(tenant_id, user_id, role_id, scope_type, scope_id, granted_by, "
                    "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?) "
                    "ON CONFLICT (tenant_id, user_id, role_id, scope_type, scope_id) "
                    "DO UPDATE SET granted_by = excluded.granted_by, "
                    "updated_at = excluded.updated_at",
                    (
                        tenant, user_id, item["role_id"], item["scope_type"],
                        item["scope_id"], source, now, now,
                    ),
                )
        return _grant_public_rows(tenant, user_id, db)
    finally:
        if own_db:
            _close_db(db)


# ------------------------------------------------------------------ 请求侧校验
def request_tenant(request: Any, default: str = "default") -> str:
    from cangqing_product.runtime.storage.tenant import (
        current_tenant_id,
        normalize_tenant_id,
    )

    value = getattr(getattr(request, "state", None), "tenant_id", None)
    if not value:
        headers = getattr(request, "headers", {}) or {}
        value = headers.get("x-cq-tenant-id") or headers.get("X-CQ-Tenant-ID")
    if not value:
        value = current_tenant_id()
    return normalize_tenant_id(value or default)


def authz_from_request(request: Any) -> tuple[str, str, Authz]:
    from cangqing_product.runtime.services.auth import proxy_actor

    actor, role = proxy_actor(request)
    tenant = request_tenant(request)
    return actor, role, get_authz(tenant, actor, legacy_role=role)


def scoped_directory_users(
    tenant_id: str | None, authz: Authz, *, db: Any | None = None,
    permission: str = "org.member.manage",
) -> list[dict[str, Any]] | None:
    """按权限的数据范围返回部门内用户目录；None 表示公司级不限。"""
    scope = authz.scope_for(permission)
    if scope is None:
        return None
    if not scope:
        return []
    from cangqing_product.runtime.services.auth import directory_users
    from cangqing_product.runtime.storage import org

    tenant = _normalize_tenant(tenant_id)
    memberships = org.all_user_departments(tenant, db=db)
    out: list[dict[str, Any]] = []
    for item in directory_users(tenant, db=db):
        depts = {
            dep["dept_id"] for dep in memberships.get(item["user_id"], [])
        }
        if depts & scope:
            out.append(item)
    return out


def scoped_usernames_for_permission(
    tenant_id: str | None, authz: Authz, permission: str,
    *, db: Any | None = None,
) -> list[str] | None:
    """权限数据范围内的用户名集合；None 表示公司级不限。"""
    users = scoped_directory_users(
        tenant_id, authz, db=db, permission=permission,
    )
    if users is None:
        return None
    names = [item["username"] for item in users]
    if authz.username and authz.username not in names:
        names.append(authz.username)
    return sorted(set(names))


def audit_visible_scope(
    tenant_id: str | None, actor: str, role: str, *, db: Any | None = None,
) -> tuple[str | None, list[str] | None]:
    """审计/处理记录可见范围：返回 (visible_user, visible_actors)。

    - 旧管理员或公司级 audit.read：全部可见 (None, None)；
    - 部门级 audit.read：可见部门内用户 + 自己 (None, [usernames])；
    - 其他用户：沿用原有仅本人会话范围 (actor, None)。
    """
    authz = get_authz(tenant_id, actor, legacy_role=role, db=db)
    if authz.can("audit.read"):
        scope = authz.scope_for("audit.read")
        if scope is None:
            return None, None
        names = scoped_usernames_for_permission(
            tenant_id, authz, "audit.read", db=db,
        )
        actors: set[str] = set()
        for name in (names or [actor]):
            if not name:
                continue
            actors.add(name)
            actors.add(f"human:{name}")
        return None, sorted(actors)
    return actor, None
