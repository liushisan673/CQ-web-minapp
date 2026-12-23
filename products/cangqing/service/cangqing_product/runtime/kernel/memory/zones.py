"""记忆三区：official / learned / user（§3.2，三表物理隔离）。

| 区     | 来源                     | 升级包触碰？ |
|--------|--------------------------|--------------|
| official | 场景包（技能/上岗知识） | 整体替换     |
| learned  | 员工运行中沉淀（自创技能）| **不触碰**   |
| user     | 会话记忆/用户偏好        | 不触碰       |

隔离实现（物理，不是逻辑标签）：
- 三区各自独立表（memory_official / memory_learned / memory_user，§7），
  API 按区硬绑定表名，不存在跨区写路径；
- ``replace_official`` 是**唯一**的升级入口：删除并重建该员工 official
  行，learned / user 区零接触（"升级不伤沉淀"的实现层保证，§3.2）。
"""

from __future__ import annotations

import json
from enum import Enum
from typing import Any

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load
from cangqing_product.runtime.storage.tenant import resolve_tenant_id


class MemoryZone(str, Enum):
    OFFICIAL = "official"
    LEARNED = "learned"
    USER = "user"


class ZoneIsolationError(Exception):
    """违反三区隔离约束的访问（跨区写 / 未知区）。"""


#: 区 → 物理表（硬绑定；测试用常量断言三表互不相干）
_ZONE_TABLES: dict[MemoryZone, str] = {
    MemoryZone.OFFICIAL: "memory_official",
    MemoryZone.LEARNED: "memory_learned",
    MemoryZone.USER: "memory_user",
}

#: 三区之外的写路径一律拒绝（隔离红线）
_WRITABLE = {MemoryZone.OFFICIAL, MemoryZone.LEARNED, MemoryZone.USER}


class MemoryZones:
    """记忆三区读写门面（员工图/runner 的唯一记忆入口）。"""

    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    @property
    def _t(self) -> str:
        return self.tenant_id

    # ---------------------------------------------------------------- helpers
    def _table(self, zone: MemoryZone | str) -> str:
        z = MemoryZone(zone)
        table = _ZONE_TABLES.get(z)
        if table is None:
            raise ZoneIsolationError(f"未知记忆区: {zone!r}")
        return table

    def _dump(self, value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    # ------------------------------------------------------------------ read
    def read(
        self, employee_id: str, zone: MemoryZone | str, key: str,
        subject_id: str | None = None,
    ) -> Any | None:
        """读指定区、指定 key；subject_id 缺省回退 employee_id（兼容旧调用）。"""
        table = self._table(zone)
        subject = subject_id or employee_id
        rows = self.db.query(
            f"SELECT value FROM {table} "
            "WHERE tenant_id = ? AND employee_id = ? AND subject_id = ? AND key = ?",
            (self._t, employee_id, subject, key),
        )
        if not rows:
            return None
        return json_load(rows[0][0])

    def read_zone(
        self, employee_id: str, zone: MemoryZone | str,
        subject_id: str | None = None,
    ) -> dict[str, Any]:
        """读整区（升级校验/控制台检索用）。"""
        table = self._table(zone)
        subject = subject_id or employee_id
        rows = self.db.query(
            f"SELECT key, value FROM {table} "
            "WHERE tenant_id = ? AND employee_id = ? AND subject_id = ?",
            (self._t, employee_id, subject),
        )
        return {k: json_load(v) for k, v in rows}

    def search(
        self, employee_id: str, zone: MemoryZone | str, query: str,
        subject_id: str | None = None, limit: int = 5,
    ) -> list[dict[str, Any]]:
        """按 key/value 关键词检索（无向量依赖的降级实现，docs/42 §6.3 M2）。"""
        table = self._table(zone)
        subject = subject_id or employee_id
        like = f"%{query.strip()}%"[:200]
        # PG 的 value 是 jsonb，LIKE 前必须显式转 text；SQLite 的 CAST 同样有效。
        value_text = "CAST(value AS TEXT)" if self.db.backend == "postgresql" else "value"
        rows = self.db.query(
            f"SELECT key, value, updated_at FROM {table} "
            "WHERE tenant_id = ? AND employee_id = ? AND subject_id = ? "
            f"AND (key LIKE ? OR {value_text} LIKE ?) "
            "ORDER BY updated_at DESC LIMIT ?",
            (self._t, employee_id, subject, like, like, max(1, min(limit, 20))),
        )
        return [
            {"key": r[0], "value": json_load(r[1]), "updated_at": r[2]}
            for r in rows
        ]

    # ----------------------------------------------------------------- write
    def write(
        self, employee_id: str, zone: MemoryZone | str, key: str, value: Any,
        subject_id: str | None = None,
    ) -> None:
        """写单条（upsert，跨后端可移植 SQL：时间作参数传入）。

        official 区运行期写入仅限包内固定键的刷新；
        learned/user 由员工运行/会话沉淀调用。
        """
        from datetime import datetime, timezone

        table = self._table(zone)
        subject = subject_id or employee_id
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            f"INSERT INTO {table} "
            "(tenant_id, employee_id, subject_id, key, value, updated_at) "
            "VALUES (?,?,?,?,?,?) "
            f"ON CONFLICT(tenant_id, employee_id, subject_id, key) DO UPDATE SET "
            "value = excluded.value, updated_at = excluded.updated_at",
            (self._t, employee_id, subject, key, self._dump(value), now),
        )

    def write_many(
        self, employee_id: str, zone: MemoryZone | str, entries: dict[str, Any],
        subject_id: str | None = None,
    ) -> None:
        for k, v in entries.items():
            self.write(employee_id, zone, k, v, subject_id=subject_id)

    def delete(
        self, employee_id: str, zone: MemoryZone | str, key: str,
        subject_id: str | None = None,
    ) -> None:
        table = self._table(zone)
        subject = subject_id or employee_id
        self.db.execute(
            f"DELETE FROM {table} "
            "WHERE tenant_id = ? AND employee_id = ? AND subject_id = ? AND key = ?",
            (self._t, employee_id, subject, key),
        )

    def count(self, employee_id: str, zone: MemoryZone | str, subject_id: str | None = None) -> int:
        table = self._table(zone)
        subject = subject_id or employee_id
        rows = self.db.query(
            f"SELECT COUNT(*) FROM {table} "
            "WHERE tenant_id = ? AND employee_id = ? AND subject_id = ?",
            (self._t, employee_id, subject),
        )
        return int(rows[0][0]) if rows else 0

    # ------------------------------------------------------------- 升级入口
    def replace_official(self, employee_id: str, entries: dict[str, Any]) -> int:
        """official 区整体替换（场景包升级唯一写入口，§3.2）。

        先删该员工全部 official 行再重建；learned / user 区零接触。
        :return: 删除的旧条目数（留痕/测试用）。
        """
        old = self.db.execute(
            "DELETE FROM memory_official WHERE tenant_id = ? AND employee_id = ?",
            (self._t, employee_id),
        )
        removed = old.rowcount if old is not None else 0
        self.write_many(employee_id, MemoryZone.OFFICIAL, entries)
        return removed
