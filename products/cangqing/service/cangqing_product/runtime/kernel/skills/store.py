"""Skills 管理：正文、启停、注入预算、来源。"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id


class SkillError(Exception):
    pass


def _estimate(text: str) -> int:
    return max(1, (len(text or "") + 3) // 4)


class SkillStore:
    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    def dependencies(self, employee_id: str, skill_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT d.depends_on_skill_id, s.name FROM skill_dependency d "
            "JOIN skill s ON s.id = d.depends_on_skill_id AND s.tenant_id = d.tenant_id "
            "WHERE d.employee_id = ? AND d.skill_id = ? AND d.tenant_id = ? ORDER BY s.name",
            (employee_id, skill_id, self.tenant_id),
        )
        return [{"skill_id": r[0], "name": r[1]} for r in rows]

    def overrides(
        self, employee_id: str, skill_id: str | None = None, *,
        user_id: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT skill_id, user_id, enabled, instruction, updated_by, updated_at "
            "FROM skill_user_override WHERE employee_id = ? AND tenant_id = ?"
        )
        args: tuple[Any, ...] = (employee_id, self.tenant_id)
        if skill_id:
            sql += " AND skill_id = ?"
            args = (employee_id, self.tenant_id, skill_id)
        if user_id:
            sql += " AND user_id = ?"
            args = (*args, user_id)
        sql += " ORDER BY user_id"
        return [
            {
                "skill_id": r[0], "user_id": r[1],
                "enabled": None if r[2] is None else bool(r[2]),
                "instruction": r[3], "updated_by": r[4], "updated_at": str(r[5]),
            }
            for r in self.db.query(sql, args)
        ]

    def publish_market(
        self, employee_id: str, skill_id: str, publisher: str = "admin", category: str = "通用"
    ) -> dict[str, Any]:
        skill = self.get(employee_id, skill_id)
        if skill is None:
            raise SkillError("技能不存在")
        market_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        checksum = hashlib.sha256(skill["instruction"].encode("utf-8")).hexdigest()
        payload = {**skill, "checksum": checksum}
        from cangqing_product.runtime.kernel.skills.signing import sign_payload

        signature, signature_alg = sign_payload(payload)
        self.db.execute(
            "INSERT INTO skill_market (id, name, description, instruction, category, version, "
            "publisher, status, checksum, source_employee, created_at, updated_at, execution_type, execution_code, "
            "signature, signature_alg, review_status, tenant_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (market_id, skill["name"], skill["description"], skill["instruction"], category,
             skill["version"], publisher, "published", checksum, employee_id, now, now,
             skill.get("execution_type", "instruction"), skill.get("execution_code", ""),
             signature, signature_alg, "pending", self.tenant_id),
        )
        return self.market_item(market_id) or {}

    def market(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, name, description, instruction, category, version, publisher, status, "
            "checksum, source_employee, created_at, updated_at, sandbox_status, scan_result, "
            "execution_type, execution_code, signature, signature_alg, review_status "
            "FROM skill_market WHERE status = 'published' AND tenant_id = ? "
            "ORDER BY updated_at DESC LIMIT ?",
            (self.tenant_id, limit),
        )
        return [
            {
                "id": r[0], "name": r[1], "description": r[2], "instruction": r[3],
                "category": r[4], "version": r[5], "publisher": r[6], "status": r[7],
                "checksum": r[8], "source_employee": r[9],
                "created_at": str(r[10]), "updated_at": str(r[11]),
                "sandbox_status": r[12], "scan_result": r[13],
                "execution_type": r[14] or "instruction", "execution_code": r[15] or "",
                "signature": r[16], "signature_alg": r[17], "review_status": r[18],
            }
            for r in rows
        ]

    def verify_market(self, market_id: str) -> dict[str, Any]:
        item = self.market_item(market_id)
        if item is None:
            raise SkillError("市场技能不存在")
        actual = hashlib.sha256(item["instruction"].encode("utf-8")).hexdigest()
        if item.get("execution_type") == "code":
            if actual != item["checksum"]:
                status, scan = "rejected", "checksum 不匹配"
            else:
                from cangqing_product.runtime.kernel.sandbox import DockerSandbox

                result = DockerSandbox().run(item.get("execution_code", ""), 10)
                if result.ok:
                    status, scan = "code_sandbox_verified", "L2 沙箱执行通过"
                else:
                    status, scan = "rejected", f"L2 沙箱执行失败: {result.error or result.stderr[:200]}"
            self.db.execute(
                "UPDATE skill_market SET sandbox_status = ?, scan_result = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (status, scan, datetime.now(timezone.utc).isoformat(), market_id, self.tenant_id),
            )
            return {"market_id": market_id, "sandbox_status": status, "scan_result": scan}
        patterns = ["os.system", "subprocess", "eval(", "exec(", "socket.", "rm -rf",
                    "curl ", "base64 -d", "<script", "powershell"]
        hits = [p for p in patterns if p in item["instruction"]]
        if actual != item["checksum"]:
            status, scan = "rejected", "checksum 不匹配"
        elif hits:
            status, scan = "rejected", "命中危险模式: " + ", ".join(hits)
        else:
            # instruction-only：没有代码产物，静态扫描通过；不是 L2/L3 代码沙箱。
            status, scan = "instruction_verified", "checksum 通过；无危险指令；instruction-only"
        from cangqing_product.runtime.kernel.skills.signing import verify_signature

        if item.get("signature_alg") == "ed25519":
            if not verify_signature(item, item.get("signature", "")):
                status, scan = "rejected", scan + "；签名校验失败"
        elif __import__("os").environ.get("CQ_SKILL_REQUIRE_SIGNATURE") == "1":
            status, scan = "rejected", scan + "；未签名"
        self.db.execute(
            "UPDATE skill_market SET sandbox_status = ?, scan_result = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (status, scan, datetime.now(timezone.utc).isoformat(), market_id, self.tenant_id),
        )
        return {"market_id": market_id, "sandbox_status": status, "scan_result": scan}

    def approve_market(self, market_id: str, actor: str = "admin") -> dict[str, Any]:
        item = self.market_item(market_id)
        if item is None:
            raise SkillError("市场技能不存在")
        if item.get("review_status") != "pending":
            raise SkillError("该技能不在待审核状态")
        if item.get("sandbox_status") not in ("instruction_verified", "code_sandbox_verified"):
            raise SkillError("技能尚未通过沙箱校验")
        if item.get("signature_alg") == "ed25519":
            from cangqing_product.runtime.kernel.skills.signing import verify_signature

            if not verify_signature(item, item.get("signature", "")):
                raise SkillError("签名校验失败")
        elif __import__("os").environ.get("CQ_SKILL_REQUIRE_SIGNATURE") == "1":
            raise SkillError("未签名技能不能上架")
        self.db.execute(
            "UPDATE skill_market SET review_status = 'approved', updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (datetime.now(timezone.utc).isoformat(), market_id, self.tenant_id),
        )
        return self.market_item(market_id) or {}

    def market_item(self, market_id: str) -> dict[str, Any] | None:
        return next((item for item in self.market(1000) if item["id"] == market_id), None)

    def install_market(self, employee_id: str, market_id: str, actor: str = "admin") -> dict[str, Any]:
        item = self.market_item(market_id)
        if item is None:
            raise SkillError("市场技能不存在")
        if item.get("review_status") != "approved":
            raise SkillError("市场技能尚未审核通过")
        return self.create(
            employee_id, name=item["name"], description=item["description"],
            instruction=item["instruction"], scope="custom",
            source=f"market:{market_id}@{item['version']}", actor=actor,
            execution_type=item.get("execution_type", "instruction"),
            execution_code=item.get("execution_code", ""),
        )

    def set_override(        self, employee_id: str, skill_id: str, user_id: str, *,
        enabled: bool | None = None, instruction: str | None = None, actor: str = "admin",
    ) -> dict[str, Any]:
        if self.get(employee_id, skill_id) is None:
            raise SkillError("技能不存在")
        user_id = user_id.strip()
        if not user_id:
            raise SkillError("用户不能为空")
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO skill_user_override (id, employee_id, skill_id, user_id, enabled, instruction, "
            "updated_by, updated_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(tenant_id, employee_id, skill_id, user_id) DO UPDATE SET enabled = excluded.enabled, "
            "instruction = excluded.instruction, updated_by = excluded.updated_by, "
            "updated_at = excluded.updated_at",
            (uuid.uuid4().hex, employee_id, skill_id, user_id, enabled, instruction, actor, now, self.tenant_id),
        )
        return {"skill_id": skill_id, "user_id": user_id, "enabled": enabled, "instruction": instruction}

    def set_dependencies(self, employee_id: str, skill_id: str, depends_on: list[str]) -> list[dict[str, Any]]:
        if self.get(employee_id, skill_id) is None:
            raise SkillError("技能不存在")
        ids = list(dict.fromkeys(x for x in depends_on if x and x != skill_id))
        for dep_id in ids:
            if self.get(employee_id, dep_id) is None:
                raise SkillError(f"依赖技能不存在: {dep_id}")
        # 构造现有图（排除当前技能旧边），加新边后做环检测。
        edges: dict[str, set[str]] = {}
        for row in self.db.query(
            "SELECT skill_id, depends_on_skill_id FROM skill_dependency "
            "WHERE employee_id = ? AND tenant_id = ?",
            (employee_id, self.tenant_id),
        ):
            if str(row[0]) == skill_id:
                continue
            edges.setdefault(str(row[0]), set()).add(str(row[1]))
        edges[skill_id] = set(ids)
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(node: str) -> None:
            if node in visiting:
                raise SkillError("技能依赖存在环")
            if node in visited:
                return
            visiting.add(node)
            for nxt in edges.get(node, set()):
                visit(nxt)
            visiting.remove(node)
            visited.add(node)

        for node in list(edges):
            visit(node)

        self.db.execute(
            "DELETE FROM skill_dependency WHERE employee_id = ? AND skill_id = ? AND tenant_id = ?",
            (employee_id, skill_id, self.tenant_id),
        )
        now = datetime.now(timezone.utc).isoformat()
        for dep_id in ids:
            self.db.execute(
                "INSERT INTO skill_dependency "
                "(id, employee_id, skill_id, depends_on_skill_id, created_at, tenant_id) "
                "VALUES (?,?,?,?,?,?)",
                (uuid.uuid4().hex, employee_id, skill_id, dep_id, now, self.tenant_id),
            )
        return self.dependencies(employee_id, skill_id)

    def _order(self, employee_id: str, active: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(active) <= 1:
            return list(active)
        by_id = {s["id"]: s for s in active}
        edges: dict[str, set[str]] = {}
        for row in self.db.query(
            "SELECT skill_id, depends_on_skill_id FROM skill_dependency "
            "WHERE employee_id = ? AND tenant_id = ?",
            (employee_id, self.tenant_id),
        ):
            sid, dep = str(row[0]), str(row[1])
            if sid in by_id and dep in by_id:
                edges.setdefault(sid, set()).add(dep)
        scope_rank = {"official": 0, "custom": 1, "user": 2}
        ordered: list[dict[str, Any]] = []
        visited: set[str] = set()

        def visit(sid: str) -> None:
            if sid in visited:
                return
            visited.add(sid)
            for dep in sorted(edges.get(sid, set())):
                if dep in by_id:
                    visit(dep)
            ordered.append(by_id[sid])

        for skill in sorted(active, key=lambda s: (scope_rank.get(s["scope"], 3), s["name"])):
            visit(skill["id"])
        return ordered

    def list(self, employee_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, employee_id, name, description, instruction, enabled, scope, version, "
            "source, token_estimate, created_at, updated_at, execution_type, execution_code, "
            "skill_dir, entrypoint, requirements, trust_level, install_status, installed_at "
            "FROM skill WHERE employee_id = ? AND tenant_id = ? "
            "ORDER BY CASE scope WHEN 'official' THEN 0 WHEN 'custom' THEN 1 ELSE 2 END, name",
            (employee_id, self.tenant_id),
        )
        return [
            {
                "id": r[0], "employee_id": r[1], "name": r[2], "description": r[3],
                "instruction": r[4], "enabled": bool(r[5]), "scope": r[6], "version": r[7],
                "source": r[8], "token_estimate": int(r[9]),
                "created_at": str(r[10]), "updated_at": str(r[11]),
                "execution_type": r[12] or "instruction", "execution_code": r[13] or "",
                "skill_dir": r[14] or "", "entrypoint": r[15] or "",
                "requirements": r[16] or "", "trust_level": r[17] or "local-trusted",
                "install_status": r[18] or "pending",
                "installed_at": str(r[19]) if r[19] else "",
            }
            for r in rows
        ]

    def get(self, employee_id: str, skill_id: str) -> dict[str, Any] | None:
        return next((s for s in self.list(employee_id) if s["id"] == skill_id), None)

    def create(
        self, employee_id: str, *, name: str, description: str = "", instruction: str,
        scope: str = "custom", source: str = "manual", actor: str = "admin",
        execution_type: str = "instruction", execution_code: str = "",
        skill_dir: str = "", entrypoint: str = "", requirements: str = "",
        trust_level: str = "local-trusted", install_status: str | None = None,
    ) -> dict[str, Any]:
        if not name.strip() or not instruction.strip():
            raise SkillError("技能名和说明不能为空")
        if scope not in ("official", "custom", "user"):
            raise SkillError("scope 只能是 official/custom/user")
        skill_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        if install_status is None:
            install_status = "pending" if (execution_type == "code" and requirements) else "installed"
        try:
            self.db.execute(
                "INSERT INTO skill (id, employee_id, name, description, instruction, enabled, "
                "scope, version, source, token_estimate, created_by, updated_by, created_at, updated_at, "
                "execution_type, execution_code, skill_dir, entrypoint, requirements, trust_level, "
                "install_status, tenant_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (skill_id, employee_id, name.strip(), description.strip(), instruction, True,
                 scope, "1", source, _estimate(instruction), actor, actor, now, now,
                 execution_type, execution_code, skill_dir, entrypoint, requirements, trust_level,
                 install_status, self.tenant_id),
            )
        except Exception as e:  # noqa: BLE001 - 唯一键冲突给业务错误
            raise SkillError("同一 scope 下技能名已存在") from e
        created = self.get(employee_id, skill_id) or {}
        self._snapshot(created, actor)
        return created

    def set_install_status(
        self, employee_id: str, skill_id: str, status: str, installed_at: str = ""
    ) -> dict[str, Any]:
        if status not in ("pending", "installed", "failed"):
            raise SkillError("install_status 只能是 pending/installed/failed")
        if self.get(employee_id, skill_id) is None:
            raise SkillError("技能不存在")
        self.db.execute(
            "UPDATE skill SET install_status = ?, installed_at = ?, updated_at = ? "
            "WHERE employee_id = ? AND id = ? AND tenant_id = ?",
            (status, installed_at or None, datetime.now(timezone.utc).isoformat(),
             employee_id, skill_id, self.tenant_id),
        )
        return self.get(employee_id, skill_id) or {}

    def bind_runtime(
        self, employee_id: str, skill_id: str, *, skill_dir: str,
        entrypoint: str, requirements: str,
    ) -> dict[str, Any]:
        """把场景包安装的运行时目录回填到 skill 表（导入技能已有值）。"""
        if self.get(employee_id, skill_id) is None:
            raise SkillError("技能不存在")
        self.db.execute(
            "UPDATE skill SET skill_dir = ?, entrypoint = ?, requirements = ?, "
            "execution_type = ?, updated_at = ? "
            "WHERE employee_id = ? AND id = ? AND tenant_id = ?",
            (skill_dir, entrypoint, requirements, "code" if entrypoint else "instruction",
             datetime.now(timezone.utc).isoformat(), employee_id, skill_id, self.tenant_id),
        )
        return self.get(employee_id, skill_id) or {}

    def record_run(
        self, employee_id: str, skill_id: str, *, session_id: str = "",
        entrypoint: str = "", args: list[str] | None = None,
        exit_code: int | None = None, duration_ms: int = 0,
        stdout: str = "", stderr: str = "", output_files: list[dict[str, Any]] | None = None,
        status: str = "completed", error: str = "", executor: str = "",
        limit_reason: str = "", limits: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """记录一次技能执行（stdout/stderr 只存尾部）。"""
        run_id = uuid.uuid4().hex
        self.db.execute(
            "INSERT INTO skill_run_log (id, tenant_id, employee_id, skill_id, session_id, "
            "entrypoint, args, exit_code, duration_ms, stdout_tail, stderr_tail, "
            "output_files, status, error, executor, limit_reason, limits, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, self.tenant_id, employee_id, skill_id, session_id or None,
             entrypoint, json.dumps(args or [], ensure_ascii=False), exit_code, duration_ms,
             (stdout or "")[-8000:], (stderr or "")[-8000:],
             json.dumps(output_files or [], ensure_ascii=False), status, error,
             executor, limit_reason, json.dumps(limits or {}, ensure_ascii=False),
             datetime.now(timezone.utc).isoformat()),
        )
        return {"id": run_id, "status": status}

    def runs(self, employee_id: str, skill_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, session_id, entrypoint, args, exit_code, duration_ms, "
            "stdout_tail, stderr_tail, output_files, status, error, created_at, "
            "executor, limit_reason, limits "
            "FROM skill_run_log WHERE employee_id = ? AND skill_id = ? AND tenant_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (employee_id, skill_id, self.tenant_id, limit),
        )
        return [
            {
                "id": r[0], "session_id": r[1], "entrypoint": r[2],
                "args": json.loads(r[3] or "[]"), "exit_code": r[4],
                "duration_ms": int(r[5] or 0), "stdout": r[6], "stderr": r[7],
                "output_files": json.loads(r[8] or "[]"), "status": r[9],
                "error": r[10], "created_at": str(r[11]),
                "executor": r[12] or "", "limit_reason": r[13] or "",
                "limits": json.loads(r[14] or "{}"),
            }
            for r in rows
        ]

    def _snapshot(self, skill: dict[str, Any], actor: str = "admin") -> None:
        self.db.execute(
            "INSERT INTO skill_revision (id, skill_id, employee_id, name, description, instruction, "
            "version, created_by, created_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, skill["id"], skill["employee_id"], skill["name"],
             skill["description"], skill["instruction"], skill["version"], actor,
             datetime.now(timezone.utc).isoformat(), self.tenant_id),
        )

    def _ensure_snapshot(self, skill: dict[str, Any], actor: str) -> None:
        """确保当前状态已有可回滚快照，避免重复编辑产生相同版本。

        历史数据可能只有编辑前快照而缺少当前版本，因此不能简单按 version 去重；
        只有最新快照的版本和内容都与当前状态一致时才跳过。
        """
        rows = self.db.query(
            "SELECT version, name, description, instruction FROM skill_revision "
            "WHERE employee_id = ? AND skill_id = ? AND tenant_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (skill["employee_id"], skill["id"], self.tenant_id),
        )
        if rows:
            version, name, description, instruction = rows[0]
            if (
                str(version) == str(skill["version"])
                and name == skill["name"]
                and description == skill["description"]
                and instruction == skill["instruction"]
            ):
                return
        self._snapshot(skill, actor)

    def revisions(self, employee_id: str, skill_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, version, name, description, instruction, created_by, created_at "
            "FROM skill_revision WHERE employee_id = ? AND skill_id = ? AND tenant_id = ? "
            "ORDER BY created_at DESC",
            (employee_id, skill_id, self.tenant_id),
        )
        return [
            {
                "id": r[0], "version": r[1], "name": r[2], "description": r[3],
                "instruction": r[4], "created_by": r[5], "created_at": str(r[6]),
            }
            for r in rows
        ]

    def rollback(self, employee_id: str, skill_id: str, revision_id: str, actor: str = "admin") -> dict[str, Any]:
        current = self.get(employee_id, skill_id)
        if current is None:
            raise SkillError("技能不存在")
        rows = self.db.query(
            "SELECT name, description, instruction, version FROM skill_revision "
            "WHERE employee_id = ? AND skill_id = ? AND id = ? AND tenant_id = ?",
            (employee_id, skill_id, revision_id, self.tenant_id),
        )
        if not rows:
            raise SkillError("版本不存在")
        self._ensure_snapshot(current, actor)
        name, description, instruction, _version = rows[0]
        next_version = str(int(current["version"]) + 1 if str(current["version"]).isdigit() else 1)
        self.db.execute(
            "UPDATE skill SET name = ?, description = ?, instruction = ?, version = ?, "
            "token_estimate = ?, updated_by = ?, updated_at = ? "
            "WHERE employee_id = ? AND id = ? AND tenant_id = ?",
            (name, description, instruction, next_version, _estimate(instruction), actor,
             datetime.now(timezone.utc).isoformat(), employee_id, skill_id, self.tenant_id),
        )
        restored = self.get(employee_id, skill_id) or {}
        self._snapshot(restored, actor)
        return restored

    def update(
        self, employee_id: str, skill_id: str, *, name: str | None = None,
        description: str | None = None, instruction: str | None = None, actor: str = "admin",
        execution_type: str | None = None, execution_code: str | None = None,
    ) -> dict[str, Any]:
        current = self.get(employee_id, skill_id)
        if current is None:
            raise SkillError("技能不存在")
        next_name = name.strip() if name is not None else current["name"]
        next_desc = description if description is not None else current["description"]
        next_body = instruction if instruction is not None else current["instruction"]
        if not next_name or not next_body.strip():
            raise SkillError("技能名和说明不能为空")
        self._ensure_snapshot(current, actor)
        now = datetime.now(timezone.utc).isoformat()
        next_type = execution_type if execution_type is not None else current.get("execution_type", "instruction")
        next_code = execution_code if execution_code is not None else current.get("execution_code", "")
        self.db.execute(
            "UPDATE skill SET name = ?, description = ?, instruction = ?, version = ?, "
            "token_estimate = ?, updated_by = ?, updated_at = ?, execution_type = ?, execution_code = ? "
            "WHERE employee_id = ? AND id = ? AND tenant_id = ?",
            (next_name, next_desc, next_body, str(int(current["version"]) + 1 if str(current["version"]).isdigit() else 1),
             _estimate(next_body), actor, now, next_type, next_code,
             employee_id, skill_id, self.tenant_id),
        )
        updated = self.get(employee_id, skill_id) or {}
        self._snapshot(updated, actor)
        return updated

    def set_enabled(self, employee_id: str, skill_id: str, enabled: bool) -> dict[str, Any]:
        if self.get(employee_id, skill_id) is None:
            raise SkillError("技能不存在")
        self.db.execute(
            "UPDATE skill SET enabled = ?, updated_at = ? "
            "WHERE employee_id = ? AND id = ? AND tenant_id = ?",
            (enabled, datetime.now(timezone.utc).isoformat(), employee_id, skill_id, self.tenant_id),
        )
        return self.get(employee_id, skill_id) or {}

    def delete(self, employee_id: str, skill_id: str) -> bool:
        # 子表（revision/test_run/override/dependency）没有 ON DELETE CASCADE，
        # 直接删 skill 会触发外键错误（旧控制台 500）。这里按依赖顺序在同一
        # 事务内先清子表，再删主表；任一失败整体回滚。
        with self.db.transaction():
            for table, column in (
                ("skill_revision", "skill_id"),
                ("skill_test_run", "skill_id"),
                ("skill_user_override", "skill_id"),
                ("skill_dependency", "skill_id"),
                ("skill_dependency", "depends_on_skill_id"),
            ):
                self.db.execute(
                    f"DELETE FROM {table} WHERE {column} = ? AND tenant_id = ?",
                    (skill_id, self.tenant_id),
                )
            result = self.db.execute(
                "DELETE FROM skill WHERE employee_id = ? AND id = ? AND tenant_id = ?",
                (employee_id, skill_id, self.tenant_id),
            )
        return bool(result and result.rowcount)

    def sync_pack(self, employee_id: str, pack: Any, content_root: Path | None, version: str) -> None:
        """把场景包 skills 的说明正文写入 skill 表，保留 custom/user。"""
        names: set[str] = set()
        for item in pack.skills:
            name = str(item.id)
            names.add(name)
            body = "[pack-file 缺失]"
            if content_root is not None:
                root = content_root.resolve()
                target = (root / item.instruction_file).resolve()
                if root not in target.parents and target != root:
                    body = "[pack-file 路径越界]"
                elif target.is_file():
                    body = target.read_text(encoding="utf-8", errors="replace")
                else:
                    body = f"[pack-file:{item.instruction_file} 缺失]"
            now = datetime.now(timezone.utc).isoformat()
            self.db.execute(
                "INSERT INTO skill (id, employee_id, name, description, instruction, enabled, scope, "
                "version, source, token_estimate, created_by, updated_by, created_at, updated_at, tenant_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(tenant_id, employee_id, name, scope) DO UPDATE SET instruction = excluded.instruction, "
                "version = excluded.version, source = excluded.source, token_estimate = excluded.token_estimate, "
                "updated_at = excluded.updated_at",
                (uuid.uuid4().hex, employee_id, name, "", body, True, "official", version,
                 f"pack:{pack.pack.id}@{version}", _estimate(body), "system", "system", now, now,
                 self.tenant_id),
            )
        # 移除旧的 legacy 合集，避免与拆分后的技能重复注入
        self.db.execute(
            "DELETE FROM skill WHERE employee_id = ? AND scope = 'official' "
            "AND source = 'legacy' AND tenant_id = ?",
            (employee_id, self.tenant_id),
        )
        if names:
            placeholders = ",".join("?" for _ in names)
            self.db.execute(
                f"UPDATE skill SET enabled = FALSE WHERE employee_id = ? AND scope = 'official' "
                f"AND tenant_id = ? AND source != 'legacy' AND name NOT IN ({placeholders})",
                (employee_id, self.tenant_id, *names),
            )
        # 技能脚本与资源落盘到本地运行时目录，供 skill.exec 本地可信执行。
        if content_root is not None:
            try:
                from cangqing_product.runtime.kernel.skills.runtime import (
                    install_pack_skills,
                    skills_root,
                )

                installed = install_pack_skills(content_root, employee_id, self.tenant_id)
                # 有入口脚本的技能回填为 code 型，否则控制台无法展示依赖/运行记录。
                for item in installed:
                    if not item.get("entrypoint"):
                        continue
                    rows = self.db.query(
                        "SELECT id FROM skill WHERE employee_id = ? AND name = ? "
                        "AND tenant_id = ?",
                        (employee_id, item["name"], self.tenant_id),
                    )
                    if not rows:
                        continue
                    try:
                        relative = Path(item["dir"]).relative_to(skills_root()).as_posix()
                    except ValueError:
                        relative = ""
                    if relative:
                        self.bind_runtime(
                            employee_id, str(rows[0][0]), skill_dir=relative,
                            entrypoint=str(item["entrypoint"]),
                            requirements=str(item.get("requirements") or ""),
                        )
            except Exception:  # noqa: BLE001 - 运行时安装失败不阻断场景包导入
                pass

    async def test_skill(
        self, employee_id: str, skill_id: str, input_text: str, actor: str = "admin"
    ) -> dict[str, Any]:
        """说明型走 L1 模型测试；代码型走 L2 沙箱，输入文本经 stdin 传入。"""
        skill = self.get(employee_id, skill_id)
        if skill is None:
            raise SkillError("技能不存在")
        started = time.monotonic()
        run_id = uuid.uuid4().hex
        output = ""
        error = ""
        status = "completed"
        try:
            if skill.get("execution_type") == "code":
                from cangqing_product.runtime.kernel.sandbox import DockerSandbox

                sandbox = DockerSandbox().run(
                    skill.get("execution_code", ""), 10, input_text=input_text
                )
                output = sandbox.stdout.strip()
                if not sandbox.ok:
                    status, error = "failed", sandbox.error or sandbox.stderr
            else:
                from cangqing_product.runtime.kernel.llm import get_model
                from cangqing_product.runtime.kernel.runner.audit import (
                    AuditedModel,
                    AuditRecorder,
                    make_audit_ctx,
                )

                base_model = get_model(db=self.db, tenant_id=self.tenant_id)
                # 技能测试也是真实模型调用：供应商、耗时、token 与失败必须
                # 进入本租户审计，但不记录完整提示词/回复原文。
                recorder = AuditRecorder(self.db, self.tenant_id)
                actx = make_audit_ctx(recorder, employee_id, None, "skill_test")
                model = AuditedModel(
                    base_model, actx, skill_meta={"test_run_id": run_id},
                )
                reply = await model.ainvoke([
                    {"role": "system", "content": f"你正在测试以下技能。\n\n{skill['instruction']}"},
                    {"role": "user", "content": input_text or "请按技能说明处理这个测试输入。"},
                ], tools=[])
                output = (reply.text or "").strip()
                if not output:
                    status, error = "failed", "模型未返回文本"
                recorder.flush()
        except Exception as e:  # noqa: BLE001 - 测试失败要落库并返回
            status, error = "failed", str(e)
        duration = int((time.monotonic() - started) * 1000)
        self.db.execute(
            "INSERT INTO skill_test_run (id, employee_id, skill_id, input, output, status, error, "
            "duration_ms, created_by, created_at, tenant_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, employee_id, skill_id, input_text, output, status, error, duration,
             actor, datetime.now(timezone.utc).isoformat(), self.tenant_id),
        )
        return {
            "id": run_id, "skill_id": skill_id, "input": input_text, "output": output,
            "status": status, "error": error, "duration_ms": duration,
        }

    def test_runs(self, employee_id: str, skill_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, input, output, status, error, duration_ms, created_at FROM skill_test_run "
            "WHERE employee_id = ? AND skill_id = ? AND tenant_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (employee_id, skill_id, self.tenant_id, limit),
        )
        return [
            {"id": r[0], "input": r[1], "output": r[2], "status": r[3], "error": r[4],
             "duration_ms": int(r[5]), "created_at": str(r[6])}
            for r in rows
        ]

    def effective_skills(
        self, employee_id: str, user_id: str | None = None,
        *, runnable: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """返回应用指定用户 enabled/instruction 覆盖后的启用技能。

        ``runnable`` 可由调用方传入已扫描结果，避免同一轮重复扫描技能目录。
        """
        overrides = (
            {o["skill_id"]: o for o in self.overrides(employee_id, user_id=user_id)}
            if user_id else {}
        )
        active: list[dict[str, Any]] = []
        try:
            if runnable is None:
                from cangqing_product.runtime.kernel.skills.runtime import list_runnable

                runnable = list_runnable(employee_id, self.tenant_id)
            runtime_map = {
                item["name"]: item for item in runnable
            }
        except Exception:  # noqa: BLE001 - 技能运行时不可用不影响提示词装配
            runtime_map = {}
        for skill in self.list(employee_id):
            override = overrides.get(skill["id"])
            enabled = skill["enabled"]
            instruction = skill["instruction"]
            if override:
                if override["enabled"] is not None:
                    enabled = override["enabled"]
                if override["instruction"]:
                    instruction = override["instruction"]
            if enabled:
                note = ""
                runtime_skill = runtime_map.get(skill["name"])
                if runtime_skill and runtime_skill.get("usage"):
                    note = (
                        "\n\n## 苍擎运行环境（优先按此执行）\n"
                        f"本技能脚本已安装到运行时，可用 skill.exec 在本地可信环境执行。{runtime_skill['usage']}"
                    )
                active.append({**skill, "instruction": instruction + note})
        return self._order(employee_id, active)

    def render_prompt_with_meta(
        self, employee_id: str, max_tokens: int | None = None, user_id: str | None = None
    ) -> tuple[str, dict[str, Any]]:
        """拼接技能提示词，并返回实际注入及预算跳过的技能明细。"""
        import os

        budget = max_tokens or int(os.environ.get("CQ_SKILL_TOKEN_BUDGET", "4000"))
        active = self.effective_skills(employee_id, user_id=user_id)
        parts: list[str] = []
        injected: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        used = 0
        for skill in active:
            body = f"### 技能 {skill['name']}\n{skill['instruction']}"
            cost = _estimate(body)
            item = {"skill_id": skill["id"], "name": skill["name"], "version": skill["version"]}
            if used + cost > budget:
                skipped.append({**item, "reason": "token_budget"})
                continue
            parts.append(body)
            injected.append(item)
            used += cost
        meta = {
            "injected": injected, "skipped": skipped,
            "token_budget": budget, "used_tokens": used,
        }
        return "\n\n".join(parts), meta

    def render_prompt(
        self, employee_id: str, max_tokens: int | None = None, user_id: str | None = None
    ) -> str:
        """按 scope 优先级、依赖和 token 预算拼技能正文；user 覆盖优先。

        这是管理端“全文预览/测试”语义。真实对话使用
        :meth:`render_runtime_prompt_with_meta` 的渐进披露模式。
        """
        return self.render_prompt_with_meta(employee_id, max_tokens, user_id)[0]

    def render_runtime_prompt_with_meta(
        self, employee_id: str, user_text: str, *, user_id: str | None = None,
        max_body_tokens: int | None = None, max_catalog_tokens: int | None = None,
        top_k: int | None = None, effective_skills: list[dict[str, Any]] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """对话用渐进式技能提示（docs/42 §7.4 P0）。

        - 目录常驻：名称 + 描述，不注入全部正文；
        - 小技能集（≤ top_k）保持全量正文，兼容简单场景包；
        - 大技能集按本轮问题做词法相关性排序，最多展开 top_k 条；
        - 未展开/超预算均记录原因，并提示模型用 ``skill.read`` 读取。

        这里的相关性排序是确定性词法匹配，不引入额外模型调用或 embedding
        依赖；后续可替换为检索器而不改变 PromptAssembler 接口。
        """
        import os
        import re

        body_budget = max_body_tokens or int(os.environ.get("CQ_SKILL_BODY_TOKEN_BUDGET", "3000"))
        catalog_budget = max_catalog_tokens or int(
            os.environ.get("CQ_SKILL_CATALOG_TOKEN_BUDGET", "1200")
        )
        limit = max(1, top_k or int(os.environ.get("CQ_SKILL_TOP_K", "3")))
        active = (
            effective_skills if effective_skills is not None
            else self.effective_skills(employee_id, user_id=user_id)
        )
        if not active:
            return "", {
                "mode": "progressive", "injected": [], "skipped": [],
                "token_budget": body_budget, "used_tokens": 0,
                "catalog_tokens_used": 0, "top_k": limit,
            }

        catalog_lines: list[str] = []
        catalog_items: list[dict[str, Any]] = []
        catalog_omitted: list[dict[str, Any]] = []
        catalog_used = 0
        catalog_ids: set[str] = set()
        for skill in active:
            description = (skill.get("description") or "").strip() or "未提供说明"
            line = f"- {skill['name']}（id: {skill['id']}）：{description}"
            cost = _estimate(line)
            item = {"skill_id": skill["id"], "name": skill["name"], "version": skill["version"]}
            if catalog_used + cost > catalog_budget:
                catalog_omitted.append({**item, "reason": "catalog_budget"})
                continue
            catalog_lines.append(line)
            catalog_items.append(item)
            catalog_ids.add(skill["id"])
            catalog_used += cost

        def terms(text: str) -> set[str]:
            lowered = (text or "").lower()
            result = set(re.findall(r"[a-z0-9_][a-z0-9_.-]*", lowered))
            # 保留“领域3”“合同v2”这类中文+编号整体，避免只按公共中文词排序。
            result.update(re.findall(r"[\u4e00-\u9fff]+[a-z0-9_.-]*", lowered))
            for run in re.findall(r"[\u4e00-\u9fff]{2,}", lowered):
                result.add(run)
                result.update(run[i:i + 2] for i in range(len(run) - 1))
            return result

        query_terms = terms(user_text)

        def score(skill: dict[str, Any]) -> int:
            if not query_terms:
                return 0
            name_terms = terms(str(skill["name"]))
            desc_terms = terms(str(skill.get("description") or ""))
            body_terms = terms(str(skill.get("instruction") or "")[:1200])
            return (
                5 * len(query_terms & name_terms)
                + 3 * len(query_terms & desc_terms)
                + len(query_terms & body_terms)
            )

        ranked = sorted(
            (s for s in active if s["id"] in catalog_ids),
            key=lambda s: (-score(s), active.index(s)),
        )
        small_catalog = len(active) <= limit and not catalog_omitted
        if small_catalog:
            selected = ranked[:limit]
            selection_reason = "small_catalog"
        else:
            positive = [s for s in ranked if score(s) > 0]
            selected = positive[:limit]
            selection_reason = "lexical_top_k"

        parts = [
            "【技能目录】以下是当前可用技能的名称与说明，不代表正文已加载。"
            "需要某技能的完整步骤时调用 skill.read，参数可用 name 或 skill_id；"
            "不要仅凭名称猜测具体规则。\n" + "\n".join(catalog_lines)
        ]
        if catalog_omitted:
            names = "、".join(s["name"] for s in catalog_omitted[:10])
            parts.append(
                f"（另有 {len(catalog_omitted)} 个技能因目录预算未列出：{names}"
                f"{'等' if len(catalog_omitted) > 10 else ''}；可让管理员调整技能目录预算。）"
            )

        injected: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        used = 0
        selected_ids = {s["id"] for s in selected}
        for skill in active:
            item = {"skill_id": skill["id"], "name": skill["name"], "version": skill["version"]}
            if skill["id"] not in selected_ids:
                skipped.append({
                    **item,
                    "reason": "not_selected" if skill["id"] in catalog_ids else "catalog_budget",
                })

        body_parts: list[str] = []
        for skill in selected:
            body = f"### 技能 {skill['name']}\n{skill['instruction']}"
            cost = _estimate(body)
            item = {
                "skill_id": skill["id"], "name": skill["name"], "version": skill["version"],
                "selection": selection_reason, "match_score": score(skill),
            }
            if used + cost > body_budget:
                skipped.append({**item, "reason": "token_budget"})
                continue
            body_parts.append(body)
            injected.append(item)
            used += cost
        if body_parts:
            parts.append("【本轮已展开的技能正文】\n" + "\n\n".join(body_parts))
        skipped_names = [
            f"{s['name']}({s['reason']})" for s in skipped
            if s["reason"] in ("token_budget", "catalog_budget")
        ]
        not_selected_count = sum(1 for s in skipped if s["reason"] == "not_selected")
        if skipped_names or not_selected_count:
            detail = "、".join(skipped_names[:10])
            if not_selected_count:
                detail += f"{'；' if detail else ''}{not_selected_count} 个未命中本轮问题的技能未展开"
            parts.append(
                "【技能加载说明】" + detail
                + "。需要其完整正文时使用 skill.read；这不是技能不可用。"
            )

        meta = {
            "mode": "progressive",
            "injected": injected,
            "skipped": skipped,
            "token_budget": body_budget,
            "used_tokens": used,
            "catalog_token_budget": catalog_budget,
            "catalog_tokens_used": catalog_used,
            "catalog_listed": catalog_items,
            "catalog_omitted": catalog_omitted,
            "top_k": limit,
            "selection": selection_reason,
        }
        return "\n\n".join(parts), meta
