"""从资料/需求自动生成技能草稿（不自动启用）。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.kernel.skills.store import SkillError, SkillStore
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id


class SkillGenerator:
    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)
        self.skills = SkillStore(db, tenant_id=self.tenant_id)

    async def generate(self, employee_id: str, source_text: str, actor: str = "admin") -> dict[str, Any]:
        if not source_text.strip():
            raise SkillError("生成资料不能为空")
        name = ""
        description = ""
        instruction = ""
        error = ""
        try:
            from cangqing_product.runtime.kernel.llm import get_model

            prompt = (
                "根据下面的资料，提炼一个可复用的业务技能。\n"
                "只输出 JSON：{\"name\":\"技能名\",\"description\":\"一句话说明\","
                "\"instruction\":\"Markdown 技能说明，包含适用场景、步骤、检查点、禁止事项\"}\n\n"
                f"资料：\n{source_text}"
            )
            reply = await get_model(
                db=self.db, tenant_id=self.tenant_id,
            ).ainvoke([{"role": "user", "content": prompt}], tools=[])
            raw = (reply.text or "").strip()
            if raw.startswith("```"):
                raw = raw.strip("`").removeprefix("json").strip()
            data = json.loads(raw)
            name = str(data.get("name") or "").strip()
            description = str(data.get("description") or "").strip()
            instruction = str(data.get("instruction") or "").strip()
            if not name or not instruction:
                raise ValueError("生成结果缺少 name/instruction")
        except Exception as e:  # noqa: BLE001 - 失败落草稿，保留错误
            error = str(e)
        generation_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        status = "draft" if not error else "failed"
        self.db.execute(
            "INSERT INTO skill_generation (id, employee_id, source_text, name, description, instruction, "
            "status, error, created_by, created_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (generation_id, employee_id, source_text, name, description, instruction, status,
             error, actor, now, self.tenant_id),
        )
        return self.get(generation_id) or {}

    def get(
        self, generation_id: str, employee_id: str | None = None
    ) -> dict[str, Any] | None:
        sql = (
            "SELECT id, employee_id, source_text, name, description, instruction, status, error, "
            "skill_id, created_by, created_at, reviewed_by, reviewed_at FROM skill_generation "
            "WHERE id = ? AND tenant_id = ?"
        )
        params: list[Any] = [generation_id, self.tenant_id]
        if employee_id is not None:
            sql += " AND employee_id = ?"
            params.append(employee_id)
        rows = self.db.query(sql, tuple(params))
        if not rows:
            return None
        r = rows[0]
        return {
            "id": r[0], "employee_id": r[1], "source_text": r[2], "name": r[3],
            "description": r[4], "instruction": r[5], "status": r[6], "error": r[7],
            "skill_id": r[8], "created_by": r[9], "created_at": str(r[10]),
            "reviewed_by": r[11], "reviewed_at": str(r[12]) if r[12] else None,
        }

    def list(self, employee_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id FROM skill_generation WHERE employee_id = ? AND tenant_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (employee_id, self.tenant_id, limit),
        )
        return [x for r in rows if (x := self.get(str(r[0])))]

    def approve(
        self, generation_id: str, actor: str = "admin", *, employee_id: str | None = None
    ) -> dict[str, Any]:
        item = self.get(generation_id, employee_id)
        if item is None:
            raise SkillError("生成记录不存在")
        if item["status"] != "draft":
            raise SkillError("只有草稿可以审核通过")
        skill = self.skills.create(
            item["employee_id"], name=item["name"], description=item["description"],
            instruction=item["instruction"], scope="custom", source=f"auto:{generation_id}", actor=actor,
        )
        self.db.execute(
            "UPDATE skill_generation SET status = 'approved', skill_id = ?, reviewed_by = ?, reviewed_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (skill["id"], actor, datetime.now(timezone.utc).isoformat(),
             generation_id, self.tenant_id),
        )
        return self.get(generation_id, employee_id) or {}

    def reject(
        self, generation_id: str, actor: str = "admin", *, employee_id: str | None = None
    ) -> dict[str, Any]:
        item = self.get(generation_id, employee_id)
        if item is None:
            raise SkillError("生成记录不存在")
        if item["status"] != "draft":
            raise SkillError("只有草稿可以拒绝")
        self.db.execute(
            "UPDATE skill_generation SET status = 'rejected', reviewed_by = ?, reviewed_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (actor, datetime.now(timezone.utc).isoformat(), generation_id, self.tenant_id),
        )
        return self.get(generation_id, employee_id) or {}
