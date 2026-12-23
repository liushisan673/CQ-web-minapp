"""统一用户身份：外部渠道 sender → auth_user / 稳定匿名 id（P3 / docs/42 §6.6）。

- 规范存储：``channel_identity.user_id`` 指向 ``auth_user.user_id``（P3 migration 055）；
- 旧数据兼容：旧行里存的是 username 时惰性回填为规范 user_id；无法映射到目录的
  历史绑定保留原值并写入 ``app_user`` 作为兜底；
- 运行时兼容：``resolve_external`` 返回 auth_user.username（既有 session/记忆以
  username 兼容），后续资源引用迁移时可统一切换为 user_id；
- 已绑定：命中 ``channel_identity``；未绑定：记录观察态（user_id=''）并返回
  ``anon:{channel}:{external_user_id}``，不阻断对话；按 tenant 隔离。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.storage.tenant import resolve_tenant_id


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class UserIdentityStore:
    def __init__(self, db: Any, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        self._legacy_backfilled = False

    # ------------------------------------------------------------------ 目录解析
    def _lookup_directory_user(self, ident: str) -> dict[str, Any] | None:
        """按 username 或 user_id 查找 auth_user（含环境变量静态账号）。"""
        ident = str(ident or "").strip()
        if not ident:
            return None
        from cangqing_product.runtime.storage import org

        try:
            rows = self.db.query(
                "SELECT username, COALESCE(user_id, ''), COALESCE(display_name, '') "
                "FROM auth_user WHERE tenant_id = ? "
                "AND (username = ? OR user_id = ?) LIMIT 1",
                (self.tenant_id, ident, ident),
            )
        except Exception:  # noqa: BLE001 - 旧库未迁移 053
            rows = []
        if rows:
            username = str(rows[0][0])
            user_id = str(rows[0][1] or "").strip()
            if not user_id:
                user_id = org.ensure_auth_user_id(self.db, self.tenant_id, username)
            display = str(rows[0][2] or "") or username
            return {"user_id": user_id, "username": username, "display_name": display}
        try:
            from cangqing_product.runtime.services.auth import _load_users
            from cangqing_product.runtime.storage.tenant import normalize_tenant_id

            static = _load_users()
            for username, item in static.items():
                if not isinstance(item, dict):
                    continue
                if normalize_tenant_id(
                    str(item.get("tenant_id") or "default")
                ) != self.tenant_id:
                    continue
                if username != ident and org.stable_user_id(
                    self.tenant_id, str(username)
                ) != ident:
                    continue
                return {
                    "user_id": org.stable_user_id(self.tenant_id, str(username)),
                    "username": str(username),
                    "display_name": str(
                        item.get("display_name") or item.get("name") or username
                    ),
                }
        except Exception:  # noqa: BLE001
            pass
        return None

    def _runtime_user_id(self, stored: str) -> str:
        """channel_identity.user_id → 运行时用户标识（当前为 auth_user.username）。"""
        found = self._lookup_directory_user(stored)
        if found:
            return found["username"]
        return str(stored or "").strip()

    def _ensure_legacy_backfilled(self) -> None:
        """旧数据 user_id 存 username 时惰性改为 auth_user.user_id（幂等）。"""
        if self._legacy_backfilled:
            return
        self._legacy_backfilled = True
        try:
            rows = self.db.query(
                "SELECT channel, external_user_id, user_id FROM channel_identity "
                "WHERE tenant_id = ? AND user_id <> ''",
                (self.tenant_id,),
            )
        except Exception:  # noqa: BLE001
            return
        for channel, external_id, stored in rows:
            stored = str(stored or "").strip()
            if not stored or stored.startswith("anon:"):
                continue
            found = self._lookup_directory_user(stored)
            if not found or found["user_id"] == stored:
                continue
            try:
                self.db.execute(
                    "UPDATE channel_identity SET user_id = ?, updated_at = ? "
                    "WHERE tenant_id = ? AND channel = ? AND external_user_id = ?",
                    (
                        found["user_id"], _now(), self.tenant_id,
                        str(channel), str(external_id),
                    ),
                )
            except Exception:  # noqa: BLE001
                continue

    # ------------------------------------------------------------------ 本地用户 → 外部身份
    def resolve_local_external(
        self, channel: str, local_user: str,
    ) -> dict[str, str] | None:
        """本地用户 → 外部平台身份（会话内调用平台工具时的当前用户映射）。

        ``channel_identity.user_id`` 存的是规范 ``auth_user.user_id``，而会话
        actor 可能是 username；用 ``user_ref_set`` 展开等价写法后匹配，取最近
        更新的一条。未绑定或旧库未迁移时返回 None。
        """
        local_user = str(local_user or "").strip()
        channel = str(channel or "").strip()
        if not local_user or not channel:
            return None
        from cangqing_product.runtime.auth.user_ref import user_ref_set

        refs = user_ref_set(self.tenant_id, local_user, db=self.db)
        if not refs:
            return None
        placeholders = ",".join("?" * len(refs))
        try:
            rows = self.db.query(
                "SELECT external_user_id, COALESCE(display_name, '') "
                "FROM channel_identity "
                "WHERE tenant_id = ? AND channel = ? "
                "AND user_id <> '' AND external_user_id <> '' "
                f"AND user_id IN ({placeholders}) "
                "ORDER BY updated_at DESC LIMIT 1",
                (self.tenant_id, channel, *sorted(refs)),
            )
        except Exception:  # noqa: BLE001 - 旧库未迁移时视为未绑定
            return None
        if not rows:
            return None
        return {
            "external_user_id": str(rows[0][0]),
            "display_name": str(rows[0][1] or ""),
        }

    # ------------------------------------------------------------------ 兼容 app_user
    def ensure_app_user(
        self, user_id: str, display_name: str = "", dept: str = "",
    ) -> None:
        """已废弃主路径：仅对无法映射到 auth_user 的旧外部绑定做兼容兜底。"""
        if not user_id or self._lookup_directory_user(user_id) is not None:
            return
        now = _now()
        self.db.execute(
            "INSERT INTO app_user "
            "(id, display_name, dept, status, created_at, updated_at, tenant_id) "
            "VALUES (?, ?, ?, 'active', ?, ?, ?) "
            "ON CONFLICT(tenant_id, id) DO UPDATE SET updated_at = excluded.updated_at",
            (user_id, display_name, dept, now, now, self.tenant_id),
        )

    # ------------------------------------------------------------------ 外部身份
    def resolve_external(
        self, channel: str, external_user_id: str, display_name: str = "",
        *, external_union_id: str = "",
    ) -> str:
        self._ensure_legacy_backfilled()
        external_union_id = str(external_union_id or "").strip()
        rows = self.db.query(
            "SELECT user_id FROM channel_identity "
            "WHERE tenant_id = ? AND channel = ? AND external_user_id = ?",
            (self.tenant_id, channel, external_user_id),
        )
        if rows and rows[0][0]:
            if external_union_id:
                try:
                    self.db.execute(
                        "UPDATE channel_identity SET external_union_id = ?, updated_at = ? "
                        "WHERE tenant_id = ? AND channel = ? AND external_user_id = ? "
                        "AND external_union_id = ''",
                        (
                            external_union_id, _now(), self.tenant_id,
                            channel, external_user_id,
                        ),
                    )
                except Exception:  # noqa: BLE001
                    pass
            return self._runtime_user_id(str(rows[0][0]))
        if not rows and external_union_id:
            # 平台同一主体可能在单聊/群聊/不同应用下暴露不同 open_id，
            # 用 union_id 兜底匹配已绑定记录（P3）。
            try:
                union_rows = self.db.query(
                    "SELECT user_id FROM channel_identity "
                    "WHERE tenant_id = ? AND channel = ? AND external_union_id = ? "
                    "AND user_id <> '' LIMIT 1",
                    (self.tenant_id, channel, external_union_id),
                )
            except Exception:  # noqa: BLE001 - 未迁移 056
                union_rows = []
            if union_rows and union_rows[0][0]:
                return self._runtime_user_id(str(union_rows[0][0]))
        now = _now()
        # 未绑定也记录一次观察到的外部身份（user_id=''），控制台才能列出
        # “待绑定”；空字符串不是合法用户主键，仅表示未绑定。
        self.db.execute(
            "INSERT INTO channel_identity "
            "(channel, external_user_id, user_id, display_name, external_union_id, "
            "created_at, updated_at, tenant_id) "
            "VALUES (?, ?, '', ?, ?, ?, ?, ?) "
            "ON CONFLICT(tenant_id, channel, external_user_id) DO UPDATE SET "
            "display_name = CASE WHEN excluded.display_name != '' "
            "THEN excluded.display_name ELSE channel_identity.display_name END, "
            "external_union_id = CASE WHEN excluded.external_union_id != '' "
            "THEN excluded.external_union_id ELSE channel_identity.external_union_id END, "
            "updated_at = excluded.updated_at",
            (
                channel, external_user_id, display_name, external_union_id,
                now, now, self.tenant_id,
            ),
        )
        return f"anon:{channel}:{external_user_id}"

    def bind(
        self, channel: str, external_user_id: str, user_id: str,
        display_name: str = "", *, external_union_id: str = "",
    ) -> None:
        found = self._lookup_directory_user(user_id)
        stored_id = found["user_id"] if found else str(user_id or "").strip()
        if found:
            display_name = display_name or found.get("display_name", "")
        else:
            # 旧兼容：绑定到不在目录里的历史 app_user ID，保留原值并建档。
            self.ensure_app_user(stored_id, display_name=display_name)
            self._legacy_backfilled = True
        now = _now()
        external_union_id = str(external_union_id or "").strip()
        self.db.execute(
            "INSERT INTO channel_identity "
            "(channel, external_user_id, user_id, display_name, external_union_id, "
            "created_at, updated_at, tenant_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(tenant_id, channel, external_user_id) DO UPDATE SET "
            "user_id = excluded.user_id, display_name = excluded.display_name, "
            "external_union_id = CASE WHEN excluded.external_union_id != '' "
            "THEN excluded.external_union_id ELSE channel_identity.external_union_id END, "
            "updated_at = excluded.updated_at",
            (
                channel, external_user_id, stored_id, display_name,
                external_union_id, now, now, self.tenant_id,
            ),
        )
        try:
            from cangqing_product.runtime.wecom.mcp_tools import (
                invalidate_wecom_identity_cache,
            )

            invalidate_wecom_identity_cache(self.tenant_id)
        except Exception:  # noqa: BLE001 - 缓存失效失败不影响绑定
            pass

    def list_app_users(self) -> list[dict[str, Any]]:
        """可绑定用户列表：以 auth_user 目录为主，兼容遗留 app_user 行。"""
        items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        seen_usernames: set[str] = set()
        try:
            from cangqing_product.runtime.services.auth import (
                auth_enabled,
                directory_users,
            )

            for user in directory_users(self.tenant_id, db=self.db):
                if user.get("source") == "environment" and not auth_enabled():
                    # 认证关闭时的开发默认账号（admin/viewer）不进入绑定列表。
                    continue
                uid = str(user.get("user_id") or "")
                username = str(user.get("username") or "")
                if not uid:
                    continue
                seen_ids.add(uid)
                if username:
                    seen_usernames.add(username)
                items.append({
                    "id": uid,
                    "user_id": uid,
                    "username": username,
                    "display_name": str(user.get("display_name") or username),
                    "dept": str(user.get("department_name") or ""),
                    "status": str(user.get("status") or "active"),
                })
        except Exception:  # noqa: BLE001 - 目录不可用时退回遗留表
            pass
        try:
            legacy_rows = self.db.query(
                "SELECT id, display_name, dept, status FROM app_user "
                "WHERE tenant_id = ? ORDER BY updated_at DESC LIMIT 500",
                (self.tenant_id,),
            )
        except Exception:  # noqa: BLE001
            legacy_rows = []
        for row in legacy_rows:
            legacy_id = str(row[0])
            if legacy_id in seen_ids or legacy_id in seen_usernames:
                continue
            items.append({
                "id": legacy_id,
                "user_id": legacy_id,
                "username": legacy_id,
                "display_name": str(row[1] or legacy_id),
                "dept": str(row[2] or ""),
                "status": str(row[3] or "active"),
            })
        return items

    def list_bindings(self, channel: str | None = None) -> list[dict[str, Any]]:
        self._ensure_legacy_backfilled()
        columns = (
            "channel, external_user_id, user_id, display_name, "
            "COALESCE(external_union_id, ''), updated_at"
        )
        if channel:
            try:
                rows = self.db.query(
                    f"SELECT {columns} FROM channel_identity "
                    "WHERE tenant_id = ? AND channel = ? ORDER BY updated_at DESC",
                    (self.tenant_id, channel),
                )
            except Exception:  # noqa: BLE001 - 未迁移 056 时退回旧列
                rows = [
                    (*r[:4], "", r[4]) for r in self.db.query(
                        "SELECT channel, external_user_id, user_id, display_name, updated_at "
                        "FROM channel_identity WHERE tenant_id = ? AND channel = ? "
                        "ORDER BY updated_at DESC",
                        (self.tenant_id, channel),
                    )
                ]
        else:
            try:
                rows = self.db.query(
                    f"SELECT {columns} FROM channel_identity "
                    "WHERE tenant_id = ? ORDER BY updated_at DESC",
                    (self.tenant_id,),
                )
            except Exception:  # noqa: BLE001
                rows = [
                    (*r[:4], "", r[4]) for r in self.db.query(
                        "SELECT channel, external_user_id, user_id, display_name, updated_at "
                        "FROM channel_identity WHERE tenant_id = ? ORDER BY updated_at DESC",
                        (self.tenant_id,),
                    )
                ]
        out: list[dict[str, Any]] = []
        for row in rows:
            stored = str(row[2] or "")
            user = self._lookup_directory_user(stored) if stored else None
            out.append({
                "channel": row[0],
                "external_user_id": row[1],
                "user_id": stored,
                "username": user["username"] if user else "",
                "display_name": row[3],
                "external_union_id": str(row[4] or ""),
                "updated_at": row[5],
            })
        return out

    # ------------------------------------------------------------------ 部门映射
    def bind_department(
        self, channel: str, external_dept_id: str, department_id: str,
    ) -> dict[str, Any]:
        """外部平台部门 → 苍擎 department 映射（upsert）。"""
        from cangqing_product.runtime.storage import org

        channel = str(channel or "").strip().lower()
        external_dept_id = str(external_dept_id or "").strip()
        department_id = str(department_id or "").strip()
        if not channel or not external_dept_id:
            raise ValueError("渠道与外部部门标识不能为空")
        dept = org.get_department(self.tenant_id, department_id)
        if dept is None:
            raise ValueError(f"部门不存在: {department_id}")
        if dept.get("status") != "active":
            raise ValueError(f"部门已停用: {department_id}")
        now = _now()
        self.db.execute(
            "INSERT INTO channel_department_binding "
            "(tenant_id, channel, external_dept_id, department_id, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(tenant_id, channel, external_dept_id) DO UPDATE SET "
            "department_id = excluded.department_id, updated_at = excluded.updated_at",
            (self.tenant_id, channel, external_dept_id, department_id, now, now),
        )
        return {
            "channel": channel,
            "external_dept_id": external_dept_id,
            "department_id": department_id,
            "department_name": str(dept.get("name") or department_id),
            "updated_at": now,
        }

    def resolve_department(self, channel: str, external_dept_id: str) -> str:
        """外部部门 → 本地 department_id；未映射返回空字符串。"""
        try:
            rows = self.db.query(
                "SELECT department_id FROM channel_department_binding "
                "WHERE tenant_id = ? AND channel = ? AND external_dept_id = ?",
                (
                    self.tenant_id, str(channel or "").lower(),
                    str(external_dept_id or "").strip(),
                ),
            )
        except Exception:  # noqa: BLE001 - 未迁移 056
            return ""
        return str(rows[0][0]) if rows else ""

    def list_department_bindings(
        self, channel: str | None = None,
    ) -> list[dict[str, Any]]:
        where = "b.tenant_id = ?"
        params: list[Any] = [self.tenant_id]
        if channel:
            where += " AND b.channel = ?"
            params.append(str(channel).strip().lower())
        try:
            rows = self.db.query(
                "SELECT b.channel, b.external_dept_id, b.department_id, "
                "COALESCE(d.name, b.department_id), b.created_at, b.updated_at "
                "FROM channel_department_binding b LEFT JOIN department d "
                "ON d.tenant_id = b.tenant_id AND d.dept_id = b.department_id "
                f"WHERE {where} ORDER BY b.channel, b.external_dept_id",
                tuple(params),
            )
        except Exception:  # noqa: BLE001 - 未迁移 056
            return []
        return [
            {
                "channel": row[0],
                "external_dept_id": row[1],
                "department_id": row[2],
                "department_name": row[3],
                "created_at": row[4],
                "updated_at": row[5],
            }
            for row in rows
        ]

    def remove_department_binding(self, channel: str, external_dept_id: str) -> bool:
        cur = self.db.execute(
            "DELETE FROM channel_department_binding "
            "WHERE tenant_id = ? AND channel = ? AND external_dept_id = ?",
            (
                self.tenant_id, str(channel or "").strip().lower(),
                str(external_dept_id or "").strip(),
            ),
        )
        return bool(getattr(cur, "rowcount", 0))
