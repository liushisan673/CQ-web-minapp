"""组织/部门树与成员归属（docs/66 B1「组织/部门同步」）。

当前无 HR 系统可对接，先提供：
- 手工组织树维护（新增/改名/移动/停用/删除，删除前必须为空）；
- JSON / CSV 批量导入（部门 + 成员归属），支持 dry-run 预览；
- 变更即时生效：`/api/auth/users` 每次请求直接读库，组织调整后无需重登。

边界：不做定时同步、不做外部 HR API 拉取、不做部门级数据权限（行级 ACL 仍挂起）。
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.storage.db import Database

STATUS_ACTIVE = "active"
STATUS_DISABLED = "disabled"
MAX_DEPARTMENTS = 5000
USER_ID_NAMESPACE = "cangqing:user"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_user_id() -> str:
    """新建数据库用户的不透明稳定 ID。"""
    return uuid.uuid4().hex


def stable_user_id(tenant_id: str, username: str) -> str:
    """环境变量等非数据库用户的确定性 ID（租户内稳定、不随进程变化）。"""
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"{USER_ID_NAMESPACE}:{tenant_id}:{username}"
    ).hex


def ensure_auth_user_id(db: Any, tenant_id: str, username: str) -> str:
    """读取/回填 auth_user.user_id；用户不在数据库目录时返回空字符串。"""
    rows = db.query(
        "SELECT user_id FROM auth_user WHERE tenant_id = ? AND username = ?",
        (tenant_id, username),
    )
    if not rows:
        return ""
    uid = str(rows[0][0] or "").strip()
    if uid:
        return uid
    uid = stable_user_id(tenant_id, username)
    db.execute(
        "UPDATE auth_user SET user_id = ? WHERE tenant_id = ? AND username = ? "
        "AND (user_id = '' OR user_id IS NULL)",
        (uid, tenant_id, username),
    )
    return uid


def _db(tenant_id: str) -> Database:
    return Database(tenant_id=tenant_id)


def _row_to_dict(row: tuple) -> dict[str, Any]:
    return {
        "dept_id": row[0], "parent_id": row[1], "name": row[2],
        "sort_order": int(row[3] or 0), "status": row[4],
        "external_id": row[5] or "",
        "manager_user_id": str(row[6] or ""),
        "created_at": row[7], "updated_at": row[8],
    }


_DEPARTMENT_COLUMNS = (
    "dept_id, parent_id, name, sort_order, status, external_id, "
    "manager_user_id, created_at, updated_at"
)


def list_departments(tenant_id: str) -> list[dict[str, Any]]:
    _sync_legacy_department_members(tenant_id)
    rows = _db(tenant_id).query(
        f"SELECT {_DEPARTMENT_COLUMNS} FROM department WHERE tenant_id = ? "
        "ORDER BY sort_order, dept_id",
        (tenant_id,),
    )
    return [_row_to_dict(row) for row in rows]


def get_department(tenant_id: str, dept_id: str) -> dict[str, Any] | None:
    try:
        rows = _db(tenant_id).query(
            f"SELECT {_DEPARTMENT_COLUMNS} FROM department "
            "WHERE tenant_id = ? AND dept_id = ?",
            (tenant_id, dept_id),
        )
    except Exception:  # noqa: BLE001 - 未迁移 053 时退回旧列
        rows = _db(tenant_id).query(
            "SELECT dept_id, parent_id, name, sort_order, status, external_id, "
            "'', created_at, updated_at FROM department "
            "WHERE tenant_id = ? AND dept_id = ?",
            (tenant_id, dept_id),
        )
    return _row_to_dict(rows[0]) if rows else None


def build_tree(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """扁平列表 → 树；父级不存在（脏数据）的节点作为根展示。"""
    nodes = {item["dept_id"]: {**item, "children": []} for item in items}
    roots: list[dict[str, Any]] = []
    for item in items:
        node = nodes[item["dept_id"]]
        parent = nodes.get(item["parent_id"]) if item["parent_id"] else None
        if parent is None:
            roots.append(node)
        else:
            parent["children"].append(node)

    def sort(nodes_: list[dict[str, Any]]) -> None:
        nodes_.sort(key=lambda n: (n["sort_order"], n["dept_id"]))
        for node in nodes_:
            sort(node["children"])

    sort(roots)
    return roots


def member_counts(tenant_id: str) -> dict[str, int]:
    db = _db(tenant_id)
    _sync_legacy_department_members(tenant_id, db)
    try:
        rows = db.query(
            "SELECT dept_id, COUNT(DISTINCT user_id) FROM user_department "
            "WHERE tenant_id = ? GROUP BY dept_id",
            (tenant_id,),
        )
        return {str(row[0]): int(row[1]) for row in rows}
    except Exception:  # noqa: BLE001 - 未迁移 053 时退回旧单部门计数
        rows = db.query(
            "SELECT department_id, COUNT(*) FROM auth_user "
            "WHERE tenant_id = ? AND department_id <> '' GROUP BY department_id",
            (tenant_id,),
        )
        return {str(row[0]): int(row[1]) for row in rows}


def _would_cycle(tenant_id: str, dept_id: str, parent_id: str) -> bool:
    """把 dept_id 挂到 parent_id 下是否成环（沿父链向上找）。"""
    seen = set()
    current = parent_id
    while current:
        if current == dept_id or current in seen:
            return True
        seen.add(current)
        row = get_department(tenant_id, current)
        if row is None:
            return False
        current = row["parent_id"]
    return False


def create_department(
    tenant_id: str, dept_id: str, name: str, *,
    parent_id: str = "", sort_order: int = 0, external_id: str = "",
    manager_user_id: str = "",
) -> dict[str, Any]:
    dept_id = (dept_id or "").strip()
    name = (name or "").strip()
    if not dept_id or len(dept_id) > 64:
        raise ValueError("部门标识不能为空且不超过 64 位")
    if not name:
        raise ValueError("部门名称不能为空")
    if get_department(tenant_id, dept_id) is not None:
        raise ValueError("部门已存在")
    if parent_id:
        parent = get_department(tenant_id, parent_id)
        if parent is None:
            raise ValueError("上级部门不存在")
    now = _now()
    _db(tenant_id).execute(
        "INSERT INTO department (tenant_id, dept_id, parent_id, name, sort_order, "
        "status, external_id, manager_user_id, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (tenant_id, dept_id, parent_id or "", name, int(sort_order),
         STATUS_ACTIVE, (external_id or "").strip(), (manager_user_id or "").strip(),
         now, now),
    )
    return get_department(tenant_id, dept_id) or {}


def update_department(
    tenant_id: str, dept_id: str, *,
    name: str | None = None, parent_id: str | None = None,
    sort_order: int | None = None, status: str | None = None,
    external_id: str | None = None, manager_user_id: str | None = None,
) -> dict[str, Any]:
    current = get_department(tenant_id, dept_id)
    if current is None:
        raise ValueError("部门不存在")
    next_name = (name or current["name"]).strip() or current["name"]
    next_parent = current["parent_id"] if parent_id is None else parent_id.strip()
    if next_parent:
        if next_parent == dept_id:
            raise ValueError("上级部门不能是自己")
        if get_department(tenant_id, next_parent) is None:
            raise ValueError("上级部门不存在")
        if _would_cycle(tenant_id, dept_id, next_parent):
            raise ValueError("部门移动会形成环")
    next_status = status or current["status"]
    if next_status not in (STATUS_ACTIVE, STATUS_DISABLED):
        raise ValueError("未知部门状态")
    next_sort = current["sort_order"] if sort_order is None else int(sort_order)
    next_external = current["external_id"] if external_id is None else external_id.strip()
    next_manager = (
        current.get("manager_user_id", "")
        if manager_user_id is None
        else manager_user_id.strip()
    )
    _db(tenant_id).execute(
        "UPDATE department SET parent_id = ?, name = ?, sort_order = ?, status = ?, "
        "external_id = ?, manager_user_id = ?, updated_at = ? "
        "WHERE tenant_id = ? AND dept_id = ?",
        (next_parent, next_name, next_sort, next_status, next_external,
         next_manager, _now(), tenant_id, dept_id),
    )
    if manager_user_id is not None:
        _sync_department_leader_flags(tenant_id, dept_id, next_manager)
    return get_department(tenant_id, dept_id) or {}


def delete_department(tenant_id: str, dept_id: str) -> None:
    if get_department(tenant_id, dept_id) is None:
        raise ValueError("部门不存在")
    db = _db(tenant_id)
    _sync_legacy_department_members(tenant_id, db)
    children = db.query(
        "SELECT COUNT(*) FROM department WHERE tenant_id = ? AND parent_id = ?",
        (tenant_id, dept_id),
    )
    if children and int(children[0][0]) > 0:
        raise ValueError("部门下仍有子部门，请先移动或删除子部门")
    members = db.query(
        "SELECT COUNT(*) FROM user_department WHERE tenant_id = ? AND dept_id = ?",
        (tenant_id, dept_id),
    )
    if members and int(members[0][0]) > 0:
        raise ValueError("部门下仍有成员，请先调整成员归属")
    db.execute(
        "DELETE FROM department WHERE tenant_id = ? AND dept_id = ?",
        (tenant_id, dept_id),
    )


def assign_member(tenant_id: str, username: str, dept_id: str) -> None:
    """设置成员归属（兼容旧单部门语义）；dept_id 为空表示移出全部部门。

    支持环境变量账号：只写 ``user_department``，不要求 auth_user 存在。
    """
    user = _resolve_user(tenant_id, username)
    if user is None:
        raise ValueError("用户不存在或不在当前租户用户目录中")
    dept_id = (dept_id or "").strip()
    if dept_id:
        dept = get_department(tenant_id, dept_id)
        if dept is None:
            raise ValueError("部门不存在")
        if dept["status"] != STATUS_ACTIVE:
            raise ValueError("部门已停用，不能归属")
    _replace_user_departments(tenant_id, user["user_id"], dept_id, user["username"])


def parse_csv_departments(text: str) -> list[dict[str, Any]]:
    """CSV 表头：dept_id,name,parent_id[,sort_order,external_id]。"""
    reader = csv.DictReader(io.StringIO((text or "").strip()))
    if not reader.fieldnames:
        raise ValueError("CSV 为空或缺少表头")
    fields = {name.strip() for name in reader.fieldnames if name}
    if not {"dept_id", "name"}.issubset(fields):
        raise ValueError("CSV 表头必须包含 dept_id,name")
    out = []
    for raw in reader:
        row = {str(k).strip(): (v or "").strip() for k, v in raw.items() if k}
        if not row.get("dept_id"):
            continue
        try:
            sort_order = int(row.get("sort_order") or 0)
        except ValueError as exc:
            raise ValueError(f"sort_order 必须是整数: {row.get('dept_id')}") from exc
        out.append({
            "dept_id": row["dept_id"],
            "name": row.get("name") or row["dept_id"],
            "parent_id": row.get("parent_id") or "",
            "sort_order": sort_order,
            "external_id": row.get("external_id") or "",
        })
    return out


def import_org(
    tenant_id: str, departments: list[dict[str, Any]],
    members: list[dict[str, Any]] | None = None, *, dry_run: bool = False,
) -> dict[str, Any]:
    """批量导入组织与成员归属（幂等 upsert）。

    - 父级可以来自同批次（按输入顺序）或已存在；
    - 整批校验通过才写入，避免半套组织树；
    - 成员必须在当前租户的数据库目录中，部门必须存在且启用。
    """
    members = members or []
    if len(departments) > MAX_DEPARTMENTS:
        raise ValueError(f"单次导入部门不能超过 {MAX_DEPARTMENTS} 个")

    errors: list[str] = []
    known = {item["dept_id"] for item in list_departments(tenant_id)}
    plan: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(departments, start=1):
        dept_id = str(item.get("dept_id") or "").strip()
        name = str(item.get("name") or "").strip()
        parent_id = str(item.get("parent_id") or "").strip()
        if not dept_id:
            errors.append(f"第 {index} 行缺少 dept_id")
            continue
        if dept_id in seen:
            errors.append(f"dept_id 重复: {dept_id}")
            continue
        if not name:
            errors.append(f"部门 {dept_id} 缺少名称")
            continue
        if parent_id and parent_id not in known and parent_id not in seen:
            errors.append(f"部门 {dept_id} 的上级 {parent_id} 不存在")
            continue
        try:
            sort_order = int(item.get("sort_order") or 0)
        except (TypeError, ValueError):
            errors.append(f"部门 {dept_id} 的 sort_order 不是整数")
            continue
        seen.add(dept_id)
        plan.append({
            "dept_id": dept_id, "name": name, "parent_id": parent_id,
            "sort_order": sort_order,
            "external_id": str(item.get("external_id") or "").strip(),
        })

    member_plan: list[dict[str, str]] = []
    db = _db(tenant_id)
    for index, item in enumerate(members, start=1):
        username = str(item.get("username") or "").strip()
        dept_id = str(item.get("dept_id") or "").strip()
        if not username:
            errors.append(f"成员第 {index} 行缺少 username")
            continue
        if dept_id and dept_id not in seen and dept_id not in known:
            errors.append(f"成员 {username} 的部门 {dept_id} 不存在")
            continue
        resolved = _resolve_user(tenant_id, username)
        if resolved is None:
            errors.append(f"成员 {username} 不在当前租户用户目录中")
            continue
        member_plan.append({
            "username": resolved["username"],
            "user_id": resolved["user_id"],
            "dept_id": dept_id,
        })

    created = sum(1 for item in plan if item["dept_id"] not in known)
    updated = len(plan) - created
    result = {
        "dry_run": dry_run, "errors": errors,
        "departments": {"created": created, "updated": updated},
        "members": len(member_plan),
    }
    if dry_run or errors:
        return result

    with db.transaction():
        for item in plan:
            if item["dept_id"] in known:
                db.execute(
                    "UPDATE department SET parent_id = ?, name = ?, sort_order = ?, "
                    "external_id = ?, updated_at = ? "
                    "WHERE tenant_id = ? AND dept_id = ?",
                    (item["parent_id"], item["name"], item["sort_order"],
                     item["external_id"], _now(), tenant_id, item["dept_id"]),
                )
            else:
                db.execute(
                    "INSERT INTO department (tenant_id, dept_id, parent_id, name, "
                    "sort_order, status, external_id, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (tenant_id, item["dept_id"], item["parent_id"], item["name"],
                     item["sort_order"], STATUS_ACTIVE, item["external_id"],
                     _now(), _now()),
                )
        for item in member_plan:
            _replace_user_departments(
                tenant_id, item["user_id"], item["dept_id"], item["username"], db=db,
            )
    return result


# ------------------------------------------------------------ 用户-部门关系（053）
def _resolve_user(tenant_id: str, ident: str) -> dict[str, Any] | None:
    """按 user_id 或 username 解析目录用户（含环境变量账号）。"""
    from cangqing_product.runtime.services.auth import resolve_directory_user

    return resolve_directory_user(tenant_id, ident)


def _validate_department_for_member(
    tenant_id: str, dept_id: str, *, allow_disabled: bool = False,
) -> dict[str, Any]:
    dept = get_department(tenant_id, dept_id)
    if dept is None:
        raise ValueError(f"部门不存在: {dept_id}")
    if dept["status"] != STATUS_ACTIVE and not allow_disabled:
        raise ValueError(f"部门已停用，不能归属: {dept_id}")
    return dept


def _sync_auth_user_primary(
    tenant_id: str, user_id: str, dept_id: str, *,
    username: str | None = None, db: Any | None = None,
) -> None:
    """把主部门镜像回 auth_user.department_id（兼容旧查询/展示）。"""
    db = db or _db(tenant_id)
    now = _now()
    try:
        if username:
            db.execute(
                "UPDATE auth_user SET department_id = ?, updated_at = ? "
                "WHERE tenant_id = ? AND (username = ? OR user_id = ?)",
                (dept_id, now, tenant_id, username, user_id),
            )
        else:
            db.execute(
                "UPDATE auth_user SET department_id = ?, updated_at = ? "
                "WHERE tenant_id = ? AND user_id = ?",
                (dept_id, now, tenant_id, user_id),
            )
    except Exception:  # noqa: BLE001 - 环境变量账号无 auth_user 行
        pass


def _replace_user_departments(
    tenant_id: str, user_id: str, dept_id: str, username: str = "",
    *, db: Any | None = None,
) -> None:
    """兼容旧单部门语义：清空后写入一个主部门（dept_id 为空则移出全部）。"""
    db = db or _db(tenant_id)
    now = _now()
    db.execute(
        "DELETE FROM user_department WHERE tenant_id = ? AND user_id = ?",
        (tenant_id, user_id),
    )
    if dept_id:
        db.execute(
            "INSERT INTO user_department "
            "(tenant_id, user_id, dept_id, is_primary, position, is_leader, "
            "created_at, updated_at) VALUES (?,?,?,1,'',0,?,?)",
            (tenant_id, user_id, dept_id, now, now),
        )
    _sync_auth_user_primary(tenant_id, user_id, dept_id, username=username, db=db)


def _membership_dict(row: tuple) -> dict[str, Any]:
    return {
        "user_id": str(row[0]),
        "dept_id": str(row[1]),
        "dept_name": str(row[2] or row[1]),
        "is_primary": bool(row[3]),
        "position": str(row[4] or ""),
        "is_leader": bool(row[5]),
    }


_DEPARTMENT_MEMBERSHIP_SQL = (
    "SELECT ud.user_id, ud.dept_id, COALESCE(d.name, ud.dept_id) AS dept_name, "
    "ud.is_primary, ud.position, ud.is_leader "
    "FROM user_department ud LEFT JOIN department d "
    "ON d.tenant_id = ud.tenant_id AND d.dept_id = ud.dept_id "
    "WHERE ud.tenant_id = ?"
)


def user_departments_for(
    tenant_id: str, user_id: str, *, db: Any | None = None,
) -> list[dict[str, Any]]:
    if not user_id:
        return []
    db = db or _db(tenant_id)
    try:
        rows = db.query(
            _DEPARTMENT_MEMBERSHIP_SQL
            + " AND ud.user_id = ? ORDER BY ud.is_primary DESC, ud.dept_id",
            (tenant_id, str(user_id)),
        )
    except Exception:  # noqa: BLE001 - 未迁移 053 时返回空
        return []
    return [_membership_dict(row) for row in rows]


def all_user_departments(
    tenant_id: str, *, db: Any | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """租户内全部用户-部门关系，按 user_id 分组（用户目录批量展示用）。"""
    db = db or _db(tenant_id)
    try:
        rows = db.query(
            _DEPARTMENT_MEMBERSHIP_SQL
            + " ORDER BY ud.is_primary DESC, ud.dept_id",
            (tenant_id,),
        )
    except Exception:  # noqa: BLE001 - 未迁移 053 时返回空
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        item = _membership_dict(row)
        out.setdefault(item["user_id"], []).append(item)
    return out


def set_user_departments(
    tenant_id: str, user_id: str, items: list[dict[str, Any]],
    *, username: str = "", db: Any | None = None,
) -> list[dict[str, Any]]:
    """整量替换用户部门归属；一个用户只允许一个主部门（缺省自动选首个）。"""
    db = db or _db(tenant_id)
    existing_rows = db.query(
        "SELECT dept_id FROM user_department WHERE tenant_id = ? AND user_id = ?",
        (tenant_id, user_id),
    )
    existing_ids = {str(row[0]) for row in existing_rows}
    clean: list[dict[str, Any]] = []
    seen: set[str] = set()
    primaries = 0
    for raw in items or []:
        dept_id = str((raw or {}).get("dept_id") or "").strip()
        if not dept_id:
            continue
        if dept_id in seen:
            raise ValueError(f"部门重复: {dept_id}")
        seen.add(dept_id)
        _validate_department_for_member(
            tenant_id, dept_id, allow_disabled=dept_id in existing_ids,
        )
        is_primary = bool((raw or {}).get("is_primary"))
        if is_primary:
            primaries += 1
        clean.append({
            "dept_id": dept_id,
            "is_primary": is_primary,
            "position": str((raw or {}).get("position") or "").strip(),
        })
    if primaries > 1:
        raise ValueError("只能设置一个主部门")
    if clean and primaries == 0:
        clean[0]["is_primary"] = True

    if not username:
        rows = db.query(
            "SELECT username FROM auth_user WHERE tenant_id = ? AND user_id = ? LIMIT 1",
            (tenant_id, user_id),
        )
        username = str(rows[0][0]) if rows else ""

    now = _now()
    with db.transaction():
        db.execute(
            "DELETE FROM user_department WHERE tenant_id = ? AND user_id = ?",
            (tenant_id, user_id),
        )
        for item in clean:
            db.execute(
                "INSERT INTO user_department "
                "(tenant_id, user_id, dept_id, is_primary, position, is_leader, "
                "created_at, updated_at) VALUES (?,?,?,?,?,0,?,?)",
                (
                    tenant_id, user_id, item["dept_id"],
                    1 if item["is_primary"] else 0,
                    item["position"], now, now,
                ),
            )
        primary = next(
            (item["dept_id"] for item in clean if item["is_primary"]), ""
        )
        _sync_auth_user_primary(
            tenant_id, user_id, primary, username=username, db=db,
        )
    return user_departments_for(tenant_id, user_id, db=db)


def add_department_member(
    tenant_id: str, dept_id: str, ident: str, *,
    is_primary: bool = False, position: str = "",
) -> dict[str, Any]:
    db = _db(tenant_id)
    dept = _validate_department_for_member(tenant_id, dept_id)
    user = _resolve_user(tenant_id, ident)
    if user is None:
        raise ValueError("用户不存在或不在当前租户用户目录中")
    user_id = user["user_id"]
    username = user["username"]
    existing = db.query(
        "SELECT dept_id, is_primary FROM user_department "
        "WHERE tenant_id = ? AND user_id = ?",
        (tenant_id, user_id),
    )
    has_primary = any(
        bool(row[1]) for row in existing if str(row[0]) != dept_id
    )
    if not is_primary and not has_primary:
        is_primary = True  # 第一个部门自动成为主部门
    now = _now()
    with db.transaction():
        if is_primary:
            db.execute(
                "UPDATE user_department SET is_primary = 0, updated_at = ? "
                "WHERE tenant_id = ? AND user_id = ?",
                (now, tenant_id, user_id),
            )
        db.execute(
            "INSERT INTO user_department "
            "(tenant_id, user_id, dept_id, is_primary, position, is_leader, "
            "created_at, updated_at) VALUES (?,?,?,?,?,0,?,?) "
            "ON CONFLICT (tenant_id, user_id, dept_id) DO UPDATE SET "
            "is_primary = excluded.is_primary, position = excluded.position, "
            "updated_at = excluded.updated_at",
            (
                tenant_id, user_id, dept_id,
                1 if is_primary else 0, (position or "").strip(), now, now,
            ),
        )
        primary_rows = db.query(
            "SELECT dept_id FROM user_department "
            "WHERE tenant_id = ? AND user_id = ? AND is_primary = 1 "
            "ORDER BY dept_id LIMIT 1",
            (tenant_id, user_id),
        )
        primary = str(primary_rows[0][0]) if primary_rows else ""
        _sync_auth_user_primary(
            tenant_id, user_id, primary, username=username, db=db,
        )
    return {
        "user_id": user_id,
        "username": username,
        "display_name": user.get("display_name") or username,
        "dept_id": dept_id,
        "dept_name": dept["name"],
        "is_primary": bool(is_primary),
        "position": (position or "").strip(),
        "is_leader": False,
    }


def remove_department_member(tenant_id: str, dept_id: str, ident: str) -> None:
    db = _db(tenant_id)
    if get_department(tenant_id, dept_id) is None:
        raise ValueError("部门不存在")
    user = _resolve_user(tenant_id, ident)
    if user is None:
        raise ValueError("用户不存在或不在当前租户用户目录中")
    user_id = user["user_id"]
    username = user["username"]
    rows = db.query(
        "SELECT is_primary FROM user_department "
        "WHERE tenant_id = ? AND user_id = ? AND dept_id = ?",
        (tenant_id, user_id, dept_id),
    )
    if not rows:
        raise ValueError("用户不在该部门")
    was_primary = bool(rows[0][0])
    now = _now()
    with db.transaction():
        db.execute(
            "DELETE FROM user_department "
            "WHERE tenant_id = ? AND user_id = ? AND dept_id = ?",
            (tenant_id, user_id, dept_id),
        )
        if was_primary:
            rest = db.query(
                "SELECT dept_id FROM user_department "
                "WHERE tenant_id = ? AND user_id = ? "
                "ORDER BY created_at ASC, dept_id LIMIT 1",
                (tenant_id, user_id),
            )
            if rest:
                primary = str(rest[0][0])
                db.execute(
                    "UPDATE user_department SET is_primary = 1, updated_at = ? "
                    "WHERE tenant_id = ? AND user_id = ? AND dept_id = ?",
                    (now, tenant_id, user_id, primary),
                )
            else:
                primary = ""
        else:
            primary_rows = db.query(
                "SELECT dept_id FROM user_department "
                "WHERE tenant_id = ? AND user_id = ? AND is_primary = 1 LIMIT 1",
                (tenant_id, user_id),
            )
            primary = str(primary_rows[0][0]) if primary_rows else ""
        _sync_auth_user_primary(
            tenant_id, user_id, primary, username=username, db=db,
        )


def _sync_department_leader_flags(
    tenant_id: str, dept_id: str, manager_user_id: str,
) -> None:
    try:
        db = _db(tenant_id)
        now = _now()
        if manager_user_id:
            db.execute(
                "UPDATE user_department SET is_leader = CASE WHEN user_id = ? "
                "THEN 1 ELSE 0 END, updated_at = ? "
                "WHERE tenant_id = ? AND dept_id = ?",
                (manager_user_id, now, tenant_id, dept_id),
            )
        else:
            db.execute(
                "UPDATE user_department SET is_leader = 0, updated_at = ? "
                "WHERE tenant_id = ? AND dept_id = ?",
                (now, tenant_id, dept_id),
            )
    except Exception:  # noqa: BLE001 - 负责人标记非关键路径
        pass


def set_department_manager(
    tenant_id: str, dept_id: str, ident: str | None,
) -> dict[str, Any]:
    """设置/清空部门负责人；ident 支持 user_id、username 或空字符串。"""
    if get_department(tenant_id, dept_id) is None:
        raise ValueError("部门不存在")
    ident = (ident or "").strip()
    manager_user_id = ""
    if ident:
        user = _resolve_user(tenant_id, ident)
        if user is None:
            raise ValueError("负责人不存在或不在当前租户用户目录中")
        manager_user_id = user["user_id"]
    return update_department(tenant_id, dept_id, manager_user_id=manager_user_id)


def list_department_members(
    tenant_id: str, dept_id: str, *, include_children: bool = False,
) -> list[dict[str, Any]]:
    """某部门（可含子部门）的成员明细，合并用户目录信息。"""
    if get_department(tenant_id, dept_id) is None:
        raise ValueError("部门不存在")
    db = _db(tenant_id)
    _sync_legacy_department_members(tenant_id, db)
    depts = list_departments(tenant_id)
    dept_names = {str(item["dept_id"]): str(item["name"]) for item in depts}
    target = {dept_id}
    if include_children:
        children: dict[str, list[str]] = {}
        for item in depts:
            children.setdefault(str(item["parent_id"] or ""), []).append(
                str(item["dept_id"])
            )
        stack = [dept_id]
        while stack:
            current = stack.pop()
            for child in children.get(current, []):
                if child not in target:
                    target.add(child)
                    stack.append(child)
    placeholders = ",".join("?" * len(target))
    rows = db.query(
        "SELECT user_id, dept_id, is_primary, position, is_leader "
        f"FROM user_department WHERE tenant_id = ? AND dept_id IN ({placeholders}) "
        "ORDER BY dept_id, is_primary DESC, user_id",
        (tenant_id, *sorted(target)),
    )
    from cangqing_product.runtime.services.auth import directory_users

    users = {item["user_id"]: item for item in directory_users(tenant_id, db=db)}
    items: list[dict[str, Any]] = []
    for row in rows:
        user_id, member_dept, is_primary, position, is_leader = (
            str(row[0]), str(row[1]), bool(row[2]), str(row[3] or ""),
            bool(row[4]),
        )
        user = users.get(user_id)
        if user is None:
            continue
        items.append({
            "user_id": user_id,
            "username": user["username"],
            "display_name": user.get("display_name") or user["username"],
            "role": user.get("role") or "member",
            "status": user.get("status") or "active",
            "source": user.get("source") or "database",
            "dept_id": member_dept,
            "dept_name": dept_names.get(member_dept, member_dept),
            "is_primary": is_primary,
            "position": position,
            "is_leader": is_leader,
            "departments": user.get("departments") or [],
        })
    return items


def _sync_legacy_department_members(
    tenant_id: str, db: Any | None = None,
) -> None:
    """旧库只有 auth_user.department_id 时，惰性回填 user_department（幂等）。"""
    own = db is None
    db = db or _db(tenant_id)
    try:
        rows = db.query(
            "SELECT username, department_id, COALESCE(user_id, '') "
            "FROM auth_user WHERE tenant_id = ? AND department_id <> ''",
            (tenant_id,),
        )
        for username, dept_id, uid in rows:
            username = str(username or "")
            dept_id = str(dept_id or "").strip()
            if not dept_id:
                continue
            user_id = str(uid or "").strip()
            if not user_id:
                user_id = ensure_auth_user_id(db, tenant_id, username)
            if not user_id:
                continue
            has_any = db.query(
                "SELECT 1 FROM user_department "
                "WHERE tenant_id = ? AND user_id = ? LIMIT 1",
                (tenant_id, user_id),
            )
            if has_any:
                continue
            now = _now()
            db.execute(
                "INSERT INTO user_department "
                "(tenant_id, user_id, dept_id, is_primary, position, is_leader, "
                "created_at, updated_at) VALUES (?,?,?,1,'',0,?,?) "
                "ON CONFLICT (tenant_id, user_id, dept_id) DO NOTHING",
                (tenant_id, user_id, dept_id, now, now),
            )
    except Exception:  # noqa: BLE001 - 未迁移 053 时保持旧列兼容
        return
    finally:
        if own:
            try:
                db.close()
            except Exception:  # noqa: BLE001
                pass
