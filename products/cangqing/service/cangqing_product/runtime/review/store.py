"""人工审核队列（docs/44 §2 / G4）。

数据模型：
- ``human_review``：一次审核请求（会话内联卡片 / 外部技能上线审批共用）；
- ``human_review_item``：多问题审批表的逐条问题与回答。

状态机：``pending → submitted | rejected | expired``；只有 pending 可决定。
拒绝默认必须填写原因（``require_comment=True``），所有决定写 ``approval`` 审计事件。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.audit.event_types import AuditEventType
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load
from cangqing_product.runtime.storage.tenant import resolve_tenant_id


class ReviewError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_options(options: Any) -> list[dict[str, str]]:
    """选项统一成 ``[{"label": ..., "value": ...}]``；兼容字符串列表。"""
    if not isinstance(options, (list, tuple)):
        return []
    out: list[dict[str, str]] = []
    for item in options:
        if isinstance(item, dict):
            label = str(item.get("label") or item.get("text") or item.get("value") or "").strip()
            value = str(item.get("value") if item.get("value") is not None else label).strip()
            if label or value:
                out.append({"label": label or value, "value": value or label})
        elif str(item).strip():
            text = str(item).strip()
            out.append({"label": text, "value": text})
    return out


def _normalize_selected(selected: Any) -> list[str]:
    if selected is None:
        return []
    if isinstance(selected, (str, int, float)):
        text = str(selected).strip()
        return [text] if text else []
    if isinstance(selected, (list, tuple)):
        return [str(item).strip() for item in selected if str(item).strip()]
    return []


class HumanReviewStore:
    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    # ---------------------------------------------------------------- 创建
    def create(
        self,
        *,
        title: str,
        question: str,
        options: Any = None,
        allow_other: bool = True,
        multiple: bool = False,
        kind: str = "human_review",
        employee_id: str = "",
        session_id: str = "",
        run_id: str = "",
        source_type: str = "",
        source_id: str = "",
        source_meta: dict[str, Any] | None = None,
        items: list[dict[str, Any]] | None = None,
        created_by: str = "admin",
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        title = str(title or "").strip()[:200]
        question = str(question or "").strip()
        normalized_options = _normalize_options(options)
        if not question and not items:
            raise ReviewError("审核问题不能为空")
        if not normalized_options and question:
            normalized_options = [
                {"label": "通过", "value": "approve"},
                {"label": "拒绝", "value": "reject"},
            ]
        review_id = uuid.uuid4().hex
        now = _now()
        normalized_items: list[dict[str, Any]] = []
        if items:
            for index, raw in enumerate(items):
                if not isinstance(raw, dict):
                    continue
                item_question = str(raw.get("question") or "").strip()
                if not item_question:
                    continue
                normalized_items.append({
                    "question": item_question,
                    "options": _normalize_options(raw.get("options")),
                    "allow_other": bool(raw.get("allow_other", True)),
                    "multiple": bool(raw.get("multiple", False)),
                })
        if not normalized_items:
            normalized_items = [{
                "question": question,
                "options": normalized_options,
                "allow_other": bool(allow_other),
                "multiple": bool(multiple),
            }]
        first = normalized_items[0]
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO human_review (id, tenant_id, kind, title, question, options, "
                "allow_other, multiple, status, selected, custom_text, reviewer_id, comment, "
                "session_id, employee_id, run_id, source_type, source_id, source_meta, "
                "created_by, created_at, expires_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    review_id, self.tenant_id, kind, title, first["question"],
                    json.dumps(first["options"], ensure_ascii=False),
                    int(first["allow_other"]), int(first["multiple"]), "pending",
                    "[]", "", "", "", session_id or "", employee_id or "", run_id or "",
                    source_type or "", source_id or "",
                    json.dumps(source_meta or {}, ensure_ascii=False),
                    created_by or "", now, expires_at,
                ),
            )
            for position, item in enumerate(normalized_items):
                self.db.execute(
                    "INSERT INTO human_review_item (id, tenant_id, request_id, position, "
                    "question, options, allow_other, multiple, answer, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        uuid.uuid4().hex, self.tenant_id, review_id, position,
                        item["question"], json.dumps(item["options"], ensure_ascii=False),
                        int(item["allow_other"]), int(item["multiple"]), "{}", now,
                    ),
                )
        return self.get(review_id) or {"id": review_id}

    # ---------------------------------------------------------------- 查询
    def _items(self, review_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, position, question, options, allow_other, multiple, answer "
            "FROM human_review_item WHERE tenant_id = ? AND request_id = ? ORDER BY position",
            (self.tenant_id, review_id),
        )
        return [
            {
                "id": r[0],
                "position": int(r[1] or 0),
                "question": r[2],
                "options": json_load(r[3], []),
                "allow_other": bool(r[4]),
                "multiple": bool(r[5]),
                "answer": json_load(r[6], {}),
            }
            for r in rows
        ]

    def _row_to_dict(self, row: tuple, *, with_items: bool = True) -> dict[str, Any]:
        item = {
            "id": row[0],
            "kind": row[1],
            "title": row[2],
            "question": row[3],
            "options": json_load(row[4], []),
            "allow_other": bool(row[5]),
            "multiple": bool(row[6]),
            "status": row[7],
            "selected": json_load(row[8], []),
            "custom_text": row[9] or "",
            "reviewer_id": row[10] or "",
            "comment": row[11] or "",
            "session_id": row[12] or "",
            "employee_id": row[13] or "",
            "run_id": row[14] or "",
            "source_type": row[15] or "",
            "source_id": row[16] or "",
            "source_meta": json_load(row[17], {}),
            "created_by": row[18] or "",
            "created_at": str(row[19] or ""),
            "decided_at": str(row[20] or "") if row[20] else "",
            "expires_at": str(row[21] or "") if row[21] else "",
        }
        if with_items:
            item["items"] = self._items(item["id"])
        return item

    _COLUMNS = (
        "id, kind, title, question, options, allow_other, multiple, status, selected, "
        "custom_text, reviewer_id, comment, session_id, employee_id, run_id, "
        "source_type, source_id, source_meta, created_by, created_at, decided_at, expires_at"
    )

    def get(self, review_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"SELECT {self._COLUMNS} FROM human_review WHERE tenant_id = ? AND id = ?",
            (self.tenant_id, review_id),
        )
        return self._row_to_dict(rows[0]) if rows else None

    def list(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        session_id: str | None = None,
        source_type: str | None = None,
        source_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        conds, params = ["tenant_id = ?"], [self.tenant_id]
        for column, value in (
            ("status", status), ("kind", kind), ("session_id", session_id),
            ("source_type", source_type), ("source_id", source_id),
        ):
            if value:
                conds.append(f"{column} = ?")
                params.append(value)
        sql = (
            f"SELECT {self._COLUMNS} FROM human_review WHERE "
            + " AND ".join(conds)
            + " ORDER BY created_at DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit or 100), 500)))
        rows = self.db.query(sql, tuple(params))
        return [self._row_to_dict(row, with_items=True) for row in rows]

    def pending_for_session(self, session_id: str) -> list[dict[str, Any]]:
        return self.list(status="pending", session_id=session_id, limit=20)

    def find_by_source(self, source_type: str, source_id: str, status: str | None = None) -> dict[str, Any] | None:
        items = self.list(status=status, source_type=source_type, source_id=source_id, limit=1)
        return items[0] if items else None

    # ---------------------------------------------------------------- 决定
    def decide(
        self,
        review_id: str,
        *,
        reviewer: str,
        decision: str = "submitted",
        selected: Any = None,
        custom_text: str = "",
        comment: str = "",
        answers: list[dict[str, Any]] | None = None,
        require_comment: bool = True,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if decision not in ("submitted", "rejected"):
            raise ReviewError("decision 只能是 submitted/rejected")
        item = self.get(review_id)
        if item is None:
            raise ReviewError("审核任务不存在")
        if item["status"] != "pending":
            raise ReviewError("该审核任务已处理")
        comment = str(comment or "").strip()
        if decision == "rejected" and require_comment and not comment:
            raise ReviewError("拒绝必须填写原因")
        chosen = _normalize_selected(selected)
        if not item["multiple"] and len(chosen) > 1:
            raise ReviewError("该问题为单选，只能选择一个选项")
        custom_text = str(custom_text or "").strip()
        if decision == "submitted" and not chosen and not custom_text and not answers:
            raise ReviewError("请选择选项或填写内容")
        now = _now()
        item_answers = self._merge_item_answers(item, chosen, custom_text, answers)
        with self.db.transaction():
            self.db.execute(
                "UPDATE human_review SET status = ?, selected = ?, custom_text = ?, "
                "reviewer_id = ?, comment = ?, decided_at = ? "
                "WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                (
                    decision, json.dumps(chosen, ensure_ascii=False), custom_text,
                    reviewer or "", comment, now, self.tenant_id, review_id,
                ),
            )
            for index, answer in enumerate(item_answers):
                self.db.execute(
                    "UPDATE human_review_item SET answer = ? "
                    "WHERE tenant_id = ? AND request_id = ? AND position = ?",
                    (json.dumps(answer, ensure_ascii=False), self.tenant_id, review_id, index),
                )
        try:
            from cangqing_product.runtime.kernel.runner.audit import AuditRecorder

            AuditRecorder(self.db, tenant_id=self.tenant_id).emit(
                employee_id=item["employee_id"] or "system",
                event_type=AuditEventType.APPROVAL.value,
                actor=f"human:{reviewer or 'system'}",
                session_id=item["session_id"] or None,
                channel="console",
                payload={
                    "review_id": review_id,
                    "kind": item["kind"],
                    "decision": decision,
                    "selected": chosen,
                    "custom_text": custom_text,
                    "comment": comment,
                    "source_type": item["source_type"],
                    "source_id": item["source_id"],
                    **(meta or {}),
                },
                redactions=["custom_text_full"],
            )
        except Exception:  # noqa: BLE001 - 审核已落库，审计失败不推翻结果
            pass
        updated = self.get(review_id) or item
        return updated

    @staticmethod
    def _merge_item_answers(
        item: dict[str, Any],
        chosen: list[str],
        custom_text: str,
        answers: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        items = item.get("items") or []
        if not items:
            return []
        out: list[dict[str, Any]] = []
        explicit = list(answers or [])
        for index, sub in enumerate(items):
            explicit_item = explicit[index] if index < len(explicit) and isinstance(explicit[index], dict) else {}
            if explicit_item:
                selected_values = _normalize_selected(
                    explicit_item.get("selected") if "selected" in explicit_item else explicit_item.get("answer")
                )
                other = str(explicit_item.get("custom_text") or "").strip()
            elif index == 0:
                selected_values, other = chosen, custom_text
            else:
                selected_values, other = [], ""
            out.append({"selected": selected_values, "custom_text": other})
        return out

    def expire_due(self, now: str | None = None) -> int:
        current = now or _now()
        rows = self.db.query(
            "SELECT id, employee_id, session_id FROM human_review "
            "WHERE tenant_id = ? AND status = 'pending' AND expires_at IS NOT NULL "
            "AND expires_at != '' AND expires_at <= ?",
            (self.tenant_id, current),
        )
        if not rows:
            return 0
        with self.db.transaction():
            for row in rows:
                self.db.execute(
                    "UPDATE human_review SET status = 'expired', decided_at = ?, "
                    "comment = '超时自动关闭' WHERE tenant_id = ? AND id = ? AND status = 'pending'",
                    (current, self.tenant_id, row[0]),
                )
        try:
            from cangqing_product.runtime.kernel.runner.audit import AuditRecorder

            recorder = AuditRecorder(self.db, tenant_id=self.tenant_id)
            for row in rows:
                recorder.emit(
                    employee_id=row[1] or "system",
                    event_type=AuditEventType.APPROVAL.value,
                    actor="system",
                    session_id=row[2] or None,
                    channel="console",
                    payload={"review_id": row[0], "decision": "expired"},
                )
        except Exception:  # noqa: BLE001
            pass
        return len(rows)

    def cancel_for_session(self, session_id: str, *, reviewer: str = "system", comment: str = "会话已取消") -> int:
        pending = self.pending_for_session(session_id)
        count = 0
        for item in pending:
            try:
                self.decide(
                    item["id"], reviewer=reviewer, decision="rejected",
                    comment=comment, require_comment=False,
                )
                count += 1
            except ReviewError:
                continue
        return count
