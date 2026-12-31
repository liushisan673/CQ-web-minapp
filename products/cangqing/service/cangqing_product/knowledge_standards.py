"""O5 WP13：标准知识体系、教材目录树自动归类与章节物化。

- 标准知识：``knowledge_standard`` 扩展表复用现有文档库/版本/切片，不复制正文；
  支持草稿→审核→发布→归档与版本化（lineage_id），scope 与生效时间控制 Agent 可见性；
  未发布/未生效标准绑定的文档不会进入 O5 检索与 Agent 检索结果。
- 教材目录树：复用 ``knowledge_directory``（stage/grade/subject/textbook/chapter/custom），
  文档 metadata 约定字段 stage/grade/subject/textbook_version 时自动匹配/创建
  学段→年级→科目→教材版本目录并关联文档资产；运营可人工移动/调整归类。
- 章节结构：``knowledge_document_chapter`` 由结构化解析产物（或切片 heading_path 兜底）
  物化生成，版本重建时更新；源仍以结构化产物为准。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product import knowledge_assets as assets_mod
from cangqing_product.knowledge_scenes import (
    O5Error,
    dumps,
    iso_value,
    loads,
    new_id,
    require_scene,
    require_writable_scope,
)

logger = logging.getLogger("cangqing_product.knowledge_standards")

STANDARD_TYPES = (
    "curriculum_standard",
    "question_standard",
    "drawing_standard",
    "teaching_standard",
    "agent_knowledge_pack",
)
STANDARD_STATUSES = ("draft", "pending_review", "published", "archived")
STANDARD_REVIEW_STATUSES = ("none", "pending", "approved", "rejected")
STANDARD_ACTIONS = ("submit_review", "approve", "reject", "publish", "archive", "new_version")
SCOPE_LIST_KEYS = ("stages", "grades", "subjects", "agents", "knowledge_base_ids", "textbook_versions")
SCOPE_ALLOWED_KEYS = frozenset((*SCOPE_LIST_KEYS, "note", "agent_ids"))
AUTO_LINK_ACTOR = "auto:classify"

_STANDARD_COLUMNS = (
    "id, tenant_id, scene_id, lineage_id, asset_id, document_id, standard_type, title, summary, "
    "scope, effective_from, effective_to, version, status, review_status, metadata, created_by, "
    "updated_by, created_at, updated_at, "
    "(SELECT knowledge_base_id FROM knowledge_asset WHERE id = knowledge_standard.asset_id "
    "AND tenant_id = knowledge_standard.tenant_id) AS knowledge_base_id"
)
_CHAPTER_COLUMNS = (
    "id, tenant_id, scene_id, document_id, document_version_id, parent_id, chapter_path, level, "
    "title, page_start, page_end, order_index, block_count, metadata, created_at, updated_at"
)
_DIR_COLUMNS = (
    "id, tenant_id, scene_id, knowledge_base_id, parent_id, name, node_type, order_index, is_system, metadata, "
    "created_by, updated_by, created_at, updated_at"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ================================================================ 通用校验
def _text(value: Any, *, field: str, max_len: int = 200, required: bool = False) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 不能为空", 422)
    if len(text) > max_len:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 长度不能超过 {max_len}", 422)
    return text


def validate_standard_type(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text not in STANDARD_TYPES:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"standard_type 仅支持 {'/'.join(STANDARD_TYPES)}",
            422,
        )
    return text


def validate_scope(value: Any) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        value = loads(value, {})
    if not isinstance(value, dict):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "scope 必须为对象", 422)
    unknown = set(value) - SCOPE_ALLOWED_KEYS
    if unknown:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"scope 含未知字段: {', '.join(sorted(unknown))}",
            422,
        )
    out: dict[str, Any] = {}
    for key in (*SCOPE_LIST_KEYS, "agent_ids"):
        if key not in value or value.get(key) is None:
            continue
        raw = value.get(key)
        if isinstance(raw, str):
            items = [raw]
        elif isinstance(raw, (list, tuple)):
            items = list(raw)
        else:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", f"scope.{key} 必须为数组", 422)
        cleaned: list[str] = []
        for item in items:
            if isinstance(item, (dict, list)):
                raise O5Error("KNOWLEDGE_INVALID_INPUT", f"scope.{key} 元素必须为字符串", 422)
            text = str(item or "").strip()
            if text and text not in cleaned:
                cleaned.append(text[:200])
        if len(cleaned) > 200:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", f"scope.{key} 项数不能超过 200", 422)
        if cleaned:
            target_key = "agents" if key == "agent_ids" else key
            out[target_key] = cleaned
    if "note" in value and value.get("note") is not None:
        out["note"] = str(value.get("note") or "").strip()[:500]
    return out


def _parse_dt(value: Any, *, end: bool = False) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if len(text) == 10:
            parsed_date = datetime.strptime(text, "%Y-%m-%d")
            if end:
                return parsed_date.replace(hour=23, minute=59, second=59, microsecond=999999, tzinfo=timezone.utc)
            return parsed_date.replace(tzinfo=timezone.utc)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError as exc:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            "生效时间需为 YYYY-MM-DD 或 ISO 时间格式",
            422,
        ) from exc


def validate_effective_window(effective_from: Any, effective_to: Any) -> tuple[str, str]:
    start_text = str(effective_from or "").strip()
    end_text = str(effective_to or "").strip()
    start = _parse_dt(start_text, end=False) if start_text else None
    end = _parse_dt(end_text, end=True) if end_text else None
    if start and end and start > end:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "effective_from 不能晚于 effective_to", 422)
    return start_text[:64], end_text[:64]


def standard_effective_state(standard: dict[str, Any], now: datetime | None = None) -> tuple[str, bool]:
    status = str(standard.get("status") or "draft")
    if status == "published":
        current = now or datetime.now(timezone.utc)
        start = _parse_dt(standard.get("effective_from"), end=False) if standard.get("effective_from") else None
        end = _parse_dt(standard.get("effective_to"), end=True) if standard.get("effective_to") else None
        if start and current < start:
            return "scheduled", False
        if end and current > end:
            return "expired", False
        return "effective", True
    return status, False


def _stage_canonical(value: Any) -> set[str]:
    raw = str(value or "").strip()
    if not raw:
        return set()
    low = raw.lower()
    out = {raw, low}
    if low.startswith("junior") or raw.startswith("初"):
        out.update({"初中", "junior"})
    if low.startswith("senior") or raw.startswith("高"):
        out.update({"高中", "senior"})
    return out


def _grade_canonical(value: Any) -> set[str]:
    raw = str(value or "").strip()
    if not raw:
        return set()
    out = {raw, raw.lower()}
    try:
        from cangqing_product.consumer import grade_options

        for item in grade_options():
            gv = str(item.get("value") or "")
            gl = str(item.get("label") or "")
            if raw in (gv, gl):
                out.update({gv, gl})
                if gv.startswith("junior"):
                    out.add("初中")
                elif gv.startswith("senior"):
                    out.add("高中")
    except Exception:  # noqa: BLE001
        pass
    return out


def _list_matches(allowed: list[str], doc_value: Any, canonicalizer: Any) -> bool:
    if not allowed:
        return True
    raw = str(doc_value or "").strip()
    if not raw:
        return True
    doc_set = canonicalizer(raw)
    allowed_set: set[str] = set()
    for item in allowed:
        allowed_set |= canonicalizer(item)
    return bool(doc_set & allowed_set)


def scope_allows(
    scope: dict[str, Any],
    *,
    employee_id: str = "",
    knowledge_base_id: str = "",
    doc_metadata: dict[str, Any] | None = None,
) -> bool:
    if not isinstance(scope, dict):
        return True
    agents = [str(x) for x in (scope.get("agents") or []) if str(x)]
    if agents and employee_id and employee_id not in agents:
        return False
    kbs = [str(x) for x in (scope.get("knowledge_base_ids") or []) if str(x)]
    if kbs and knowledge_base_id and knowledge_base_id not in kbs:
        return False
    meta = doc_metadata if isinstance(doc_metadata, dict) else {}
    checks = (
        ("stages", meta.get("stage"), _stage_canonical),
        ("grades", meta.get("grade"), _grade_canonical),
        ("subjects", meta.get("subject"), lambda v: {str(v or "").strip().lower()} if str(v or "").strip() else set()),
        ("textbook_versions", meta.get("textbook_version"), lambda v: {str(v or "").strip().lower()} if str(v or "").strip() else set()),
    )
    for key, doc_value, canon in checks:
        allowed = [str(x) for x in (scope.get(key) or []) if str(x)]
        if allowed and not _list_matches(allowed, doc_value, canon):
            return False
    return True


def standard_visible(
    standard: dict[str, Any],
    *,
    employee_id: str = "",
    knowledge_base_id: str = "",
    doc_metadata: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    _, effective = standard_effective_state(standard, now)
    if not effective:
        return False
    return scope_allows(
        standard.get("scope") or {},
        employee_id=employee_id,
        knowledge_base_id=knowledge_base_id,
        doc_metadata=doc_metadata,
    )


# ================================================================ 文档辅助
def _require_scene_document(
    db: Any, tenant_id: str, scene_id: str, document_id: str, *, allow_deleted: bool = False,
) -> dict[str, Any]:
    rows = db.query(
        "SELECT id, scene_id, knowledge_base_id, file_name, status, current_version_id, "
        "metadata, asset_id, deleted_at FROM knowledge_scene_document "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (document_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_DOCUMENT_NOT_FOUND", "文档不存在", 404)
    row = rows[0]
    if row[8] or str(row[4] or "") == "deleted":
        if not allow_deleted:
            raise O5Error("KNOWLEDGE_DOCUMENT_NOT_FOUND", "文档不存在", 404)
    return {
        "id": str(row[0]),
        "scene_id": str(row[1]),
        "knowledge_base_id": str(row[2]),
        "file_name": str(row[3] or ""),
        "status": str(row[4] or ""),
        "current_version_id": str(row[5] or ""),
        "metadata": loads(row[6], {}),
        "asset_id": str(row[7] or ""),
    }


def list_scene_documents(
    db: Any, tenant_id: str, scene_id: str, *,
    q: str = "", status: str = "", limit: Any = 50, offset: Any = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    require_scene(db, tenant_id, scene_id)
    try:
        size = max(1, min(int(limit or 50), 200))
    except (TypeError, ValueError):
        size = 50
    try:
        off = max(0, int(offset or 0))
    except (TypeError, ValueError):
        off = 0
    where = ["d.tenant_id = ?", "d.scene_id = ?", "d.deleted_at IS NULL"]
    params: list[Any] = [tenant_id, scene_id]
    if status:
        where.append("d.status = ?")
        params.append(status)
    if str(q or "").strip():
        where.append("LOWER(d.file_name) LIKE ?")
        params.append(f"%{str(q).strip().lower()}%")
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_scene_document d WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        "SELECT d.id, d.knowledge_base_id, COALESCE(b.name, ''), d.file_name, d.status, "
        "d.current_version_id, d.metadata, d.asset_id, d.updated_at, d.created_at "
        "FROM knowledge_scene_document d "
        "LEFT JOIN knowledge_base b ON b.id = d.knowledge_base_id AND b.tenant_id = d.tenant_id "
        f"WHERE {clause} ORDER BY d.updated_at DESC, d.id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    items: list[dict[str, Any]] = []
    for r in rows:
        items.append({
            "id": str(r[0]),
            "document_id": str(r[0]),
            "knowledge_base_id": str(r[1]),
            "knowledge_base_name": str(r[2] or ""),
            "file_name": str(r[3] or ""),
            "status": str(r[4] or ""),
            "current_version_id": str(r[5] or ""),
            "metadata": loads(r[6], {}),
            "asset_id": str(r[7] or ""),
            "updated_at": iso_value(r[8]),
            "created_at": iso_value(r[9]),
        })
    return items, {
        "limit": size, "offset": off, "total": total,
        "has_more": off + len(items) < total, "next_cursor": None,
    }


# ================================================================ 标准知识
def _standard_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        sid, tenant_id, scene_id, lineage_id, asset_id, document_id, standard_type,
        title, summary, scope, effective_from, effective_to, version, status,
        review_status, metadata, created_by, updated_by, created_at, updated_at, knowledge_base_id,
    ) = row
    item = {
        "id": str(sid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "knowledge_base_id": str(knowledge_base_id or ""),
        "lineage_id": str(lineage_id or sid),
        "asset_id": str(asset_id or ""),
        "document_id": str(document_id or ""),
        "standard_type": str(standard_type),
        "title": str(title or ""),
        "summary": str(summary or ""),
        "scope": loads(scope, {}),
        "effective_from": str(effective_from or ""),
        "effective_to": str(effective_to or ""),
        "version": int(version or 1),
        "status": str(status or "draft"),
        "review_status": str(review_status or "none"),
        "metadata": loads(metadata, {}),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
    }
    state, effective = standard_effective_state(item)
    item["effective_status"] = state
    item["is_effective"] = bool(effective)
    return item


def _standard_public(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out.pop("tenant_id", None)
    return out


def _require_standard(
    db: Any, tenant_id: str, scene_id: str, standard_id: str,
) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_STANDARD_COLUMNS} FROM knowledge_standard "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (standard_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_STANDARD_NOT_FOUND", "标准知识不存在", 404)
    return _standard_dict(rows[0])


def _require_education_scene(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    if str(scene.get("scene_type") or "education") != "education":
        raise O5Error(
            "KNOWLEDGE_EDUCATION_FEATURE_DISABLED",
            "标准知识仅在教育场景中启用",
            409,
        )
    return scene


def _standard_base_id(db: Any, tenant_id: str, scene_id: str, standard: dict[str, Any]) -> str:
    asset_id = str(standard.get("asset_id") or "")
    if standard.get("knowledge_base_id") is not None:
        return str(standard.get("knowledge_base_id") or "")
    rows = db.query(
        "SELECT knowledge_base_id FROM knowledge_asset "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND asset_type = 'standard'",
        (asset_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_STANDARD_ASSET_NOT_FOUND", "标准知识资产不存在", 404)
    return str(rows[0][0] or "")


def _create_standard_asset(
    db: Any, tenant_id: str, scene_id: str, actor: str, standard_id: str,
    *, title: str, summary: str, standard_type: str, document_id: str,
    doc_version_id: str, knowledge_base_id: str, now: str,
) -> str:
    asset_id = new_id()
    db.execute(
        "INSERT INTO knowledge_asset "
        "(id, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id, "
        "title, description, status, review_status, version, metadata, created_by, updated_by, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            asset_id, tenant_id, scene_id, knowledge_base_id, "standard", "document", "standard", standard_id,
            title, summary, "draft", "none", 1,
            dumps({"standard_type": standard_type, "document_id": document_id}),
            actor[:128], actor[:128], now, now,
        ),
    )
    db.execute(
        "INSERT INTO knowledge_asset_source "
        "(id, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id, "
        "source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote, "
        "extractor, extractor_version, confidence, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_id(), tenant_id, scene_id, asset_id, "document", "document", document_id,
            doc_version_id, 0, 0, "", "standard_binding", "{}", "", "standard_binding", "v1", 1.0, now,
        ),
    )
    # 标准资产与文档资产建立 derived_from 关系（若文档资产已存在）
    doc_asset_rows = db.query(
        "SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? "
        "AND knowledge_base_id = ? AND asset_type = 'document' "
        "AND source_ref_type = 'document' AND source_ref_id = ?",
        (tenant_id, scene_id, knowledge_base_id, document_id),
    )
    if doc_asset_rows:
        try:
            db.execute(
                "INSERT INTO knowledge_asset_relation "
                "(id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type, metadata, "
                "created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    new_id(), tenant_id, scene_id, asset_id, str(doc_asset_rows[0][0]),
                    "derived_from", "{}", actor[:128], now,
                ),
            )
        except Exception:  # noqa: BLE001 - 已存在关系则忽略
            pass
    return asset_id


def _insert_standard_review(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, standard_id: str,
    *, action: str, status: str, reviewer: str, reason: str,
    before: dict[str, Any], after: dict[str, Any], now: str,
) -> None:
    db.execute(
        "INSERT INTO knowledge_asset_review "
        "(id, tenant_id, scene_id, asset_id, asset_type, review_type, action, status, reviewer, "
        "reason, before_json, after_json, ref_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_id(), tenant_id, scene_id, asset_id, "standard", "standard_review", action,
            status, reviewer[:128], (reason or "")[:500], dumps(before), dumps(after),
            standard_id, now,
        ),
    )


def create_standard(
    db: Any, tenant_id: str, scene_id: str, actor: str, body: dict[str, Any],
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    standard_type = validate_standard_type(body.get("standard_type"))
    title = _text(body.get("title"), field="标准标题", max_len=200, required=True)
    summary = _text(body.get("summary") or body.get("description"), field="标准说明", max_len=2000)
    document_id = _text(body.get("document_id"), field="document_id", max_len=128, required=True)
    doc = _require_scene_document(db, tenant_id, scene_id, document_id)
    require_writable_scope(db, tenant_id, scene_id, doc["knowledge_base_id"])
    scope = validate_scope(body.get("scope"))
    eff_from, eff_to = validate_effective_window(body.get("effective_from"), body.get("effective_to"))
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    # 保证文档资产已同步（归属关系与来源追溯）
    try:
        assets_mod.sync_document_asset(db, tenant_id, scene_id, document_id, actor=actor)
    except Exception:  # noqa: BLE001
        logger.debug("同步文档资产失败（不阻断标准创建）", exc_info=True)
    now = _now()
    standard_id = new_id()
    with db.transaction():
        asset_id = _create_standard_asset(
            db, tenant_id, scene_id, actor, standard_id,
            title=title, summary=summary, standard_type=standard_type,
            document_id=document_id, doc_version_id=doc.get("current_version_id") or "",
            knowledge_base_id=doc["knowledge_base_id"], now=now,
        )
        db.execute(
            "INSERT INTO knowledge_standard "
            "(id, tenant_id, scene_id, lineage_id, asset_id, document_id, standard_type, title, "
            "summary, scope, effective_from, effective_to, version, status, review_status, "
            "metadata, created_by, updated_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,'draft','none',?,?,?,?,?)",
            (
                standard_id, tenant_id, scene_id, standard_id, asset_id, document_id,
                standard_type, title, summary, dumps(scope), eff_from, eff_to,
                dumps(metadata), actor[:128], actor[:128], now, now,
            ),
        )
        _insert_standard_review(
            db, tenant_id, scene_id, asset_id, standard_id,
            action="create", status="draft", reviewer=actor,
            reason=str(body.get("reason") or "创建标准知识"), before={},
            after={"status": "draft", "review_status": "none", "version": 1}, now=now,
        )
    return get_standard_detail(db, tenant_id, scene_id, standard_id)


def _enrich_standard(
    db: Any, tenant_id: str, scene_id: str, item: dict[str, Any], *, detail: bool = False,
) -> dict[str, Any]:
    out = dict(item)
    doc_id = str(item.get("document_id") or "")
    if doc_id:
        rows = db.query(
            "SELECT id, knowledge_base_id, file_name, status, current_version_id, metadata "
            "FROM knowledge_scene_document WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (doc_id, tenant_id, scene_id),
        )
        if rows:
            r = rows[0]
            version_id = str(r[4] or "")
            out["document"] = {
                "id": str(r[0]),
                "knowledge_base_id": str(r[1]),
                "file_name": str(r[2] or ""),
                "status": str(r[3] or ""),
                "current_version_id": version_id,
                "metadata": loads(r[5], {}),
                "chapter_count": int(db.query(
                    "SELECT COUNT(*) FROM knowledge_document_chapter "
                    "WHERE tenant_id = ? AND scene_id = ? AND document_id = ? AND document_version_id = ?",
                    (tenant_id, scene_id, doc_id, version_id),
                )[0][0] or 0) if version_id else 0,
            }
    if detail:
        lineage = str(item.get("lineage_id") or item.get("id"))
        versions_rows = db.query(
            f"SELECT {_STANDARD_COLUMNS} FROM knowledge_standard "
            "WHERE tenant_id = ? AND scene_id = ? AND lineage_id = ? "
            "ORDER BY version DESC, created_at DESC",
            (tenant_id, scene_id, lineage),
        )
        out["versions"] = [_standard_public(_standard_dict(r)) for r in versions_rows]
        asset_ids = [str(r[4]) for r in versions_rows if str(r[4] or "")]
        review_items: list[dict[str, Any]] = []
        if asset_ids:
            placeholders = ",".join("?" for _ in asset_ids)
            reviews = db.query(
                "SELECT id, tenant_id, scene_id, asset_id, asset_type, review_type, action, status, "
                "reviewer, reason, before_json, after_json, created_at FROM knowledge_asset_review "
                f"WHERE tenant_id = ? AND scene_id = ? AND asset_id IN ({placeholders}) "
                "ORDER BY created_at DESC",
                (tenant_id, scene_id, *asset_ids),
            )
            for rv in reviews:
                review_items.append({
                    "id": str(rv[0]),
                    "asset_id": str(rv[3]),
                    "asset_type": str(rv[4] or ""),
                    "review_type": str(rv[5] or ""),
                    "action": str(rv[6] or ""),
                    "status": str(rv[7] or ""),
                    "reviewer": str(rv[8] or ""),
                    "reason": str(rv[9] or ""),
                    "before": loads(rv[10], {}),
                    "after": loads(rv[11], {}),
                    "created_at": iso_value(rv[12]),
                })
        out["reviews"] = review_items
        asset_id = str(item.get("asset_id") or "")
        if asset_id:
            sources = db.query(
                "SELECT id, source_type, source_ref_type, source_ref_id, source_version_id, "
                "chapter_path, locator, extractor, confidence, created_at FROM knowledge_asset_source "
                "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
                (tenant_id, scene_id, asset_id),
            )
            out["sources"] = [
                {
                    "id": str(s[0]), "source_type": str(s[1] or ""),
                    "source_ref_type": str(s[2] or ""), "source_ref_id": str(s[3] or ""),
                    "source_version_id": str(s[4] or ""), "chapter_path": str(s[5] or ""),
                    "locator": str(s[6] or ""), "extractor": str(s[7] or ""),
                    "confidence": float(s[8] if s[8] is not None else 1.0),
                    "created_at": iso_value(s[9]),
                }
                for s in sources
            ]
    return _standard_public(out)


def get_standard_detail(
    db: Any, tenant_id: str, scene_id: str, standard_id: str,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    item = _require_standard(db, tenant_id, scene_id, standard_id)
    return _enrich_standard(db, tenant_id, scene_id, item, detail=True)


def list_standards(
    db: Any, tenant_id: str, scene_id: str, *,
    standard_type: str = "", status: str = "", review_status: str = "",
    document_id: str = "", q: str = "", effective: str = "",
    limit: Any = 20, offset: Any = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    require_scene(db, tenant_id, scene_id)
    try:
        size = max(1, min(int(limit or 20), 100))
    except (TypeError, ValueError):
        size = 20
    try:
        off = max(0, int(offset or 0))
    except (TypeError, ValueError):
        off = 0
    where = ["tenant_id = ?", "scene_id = ?"]
    params: list[Any] = [tenant_id, scene_id]
    if standard_type:
        where.append("standard_type = ?")
        params.append(validate_standard_type(standard_type))
    if status:
        if status not in STANDARD_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知标准状态", 422)
        where.append("status = ?")
        params.append(status)
    if review_status:
        if review_status not in STANDARD_REVIEW_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知审核状态", 422)
        where.append("review_status = ?")
        params.append(review_status)
    if document_id:
        where.append("document_id = ?")
        params.append(document_id)
    kw = str(q or "").strip().lower()
    if kw:
        where.append("(LOWER(title) LIKE ? OR LOWER(summary) LIKE ?)")
        params.extend([f"%{kw}%", f"%{kw}%"])
    clause = " AND ".join(where)
    rows_total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_standard WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_STANDARD_COLUMNS} FROM knowledge_standard WHERE {clause} "
        "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    items: list[dict[str, Any]] = []
    effective_filter = str(effective or "").strip().lower() in ("1", "true", "yes", "effective")
    for row in rows:
        std = _standard_dict(row)
        if effective_filter and not std["is_effective"]:
            continue
        items.append(_enrich_standard(db, tenant_id, scene_id, std))
    return items, {
        "limit": size, "offset": off, "total": rows_total if not effective_filter else len(items),
        "has_more": False if effective_filter else off + len(items) < rows_total,
        "next_cursor": None,
    }


def update_standard(
    db: Any, tenant_id: str, scene_id: str, standard_id: str, actor: str, body: dict[str, Any],
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    std = _require_standard(db, tenant_id, scene_id, standard_id)
    standard_base_id = _standard_base_id(db, tenant_id, scene_id, std)
    require_writable_scope(db, tenant_id, scene_id, standard_base_id)
    if std["status"] != "draft":
        raise O5Error(
            "KNOWLEDGE_STANDARD_IMMUTABLE",
            "仅草稿状态标准可编辑；已提交/发布版本请使用「新建版本」",
            409,
        )
    allowed = {
        "title", "summary", "description", "scope", "effective_from", "effective_to",
        "metadata", "document_id", "standard_type",
    }
    unknown = set(body) - allowed
    if unknown:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"不支持修改字段: {', '.join(sorted(unknown))}",
            422,
        )
    title = _text(body.get("title", std["title"]), field="标准标题", max_len=200, required=True)
    summary = _text(
        body.get("summary", body.get("description", std["summary"])),
        field="标准说明", max_len=2000,
    )
    standard_type = validate_standard_type(body.get("standard_type", std["standard_type"]))
    scope = validate_scope(body.get("scope", std["scope"]))
    eff_from, eff_to = validate_effective_window(
        body.get("effective_from", std["effective_from"]),
        body.get("effective_to", std["effective_to"]),
    )
    metadata = body.get("metadata", std["metadata"])
    if not isinstance(metadata, dict):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "metadata 必须为对象", 422)
    document_id = str(body.get("document_id", std["document_id"]) or "").strip()
    if not document_id:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "document_id 不能为空", 422)
    doc_changed = document_id != std["document_id"]
    doc = _require_scene_document(db, tenant_id, scene_id, document_id)
    if doc["knowledge_base_id"] != standard_base_id:
        raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "标准与关联文档必须属于同一个知识库", 409)
    if doc_changed:
        try:
            assets_mod.sync_document_asset(db, tenant_id, scene_id, document_id, actor=actor)
        except Exception:  # noqa: BLE001
            logger.debug("同步文档资产失败（不阻断标准更新）", exc_info=True)
    now = _now()
    with db.transaction():
        db.execute(
            "UPDATE knowledge_standard SET document_id = ?, standard_type = ?, title = ?, summary = ?, "
            "scope = ?, effective_from = ?, effective_to = ?, metadata = ?, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (
                document_id, standard_type, title, summary, dumps(scope), eff_from, eff_to,
                dumps(metadata), actor[:128], now, standard_id, tenant_id, scene_id,
            ),
        )
        db.execute(
            "UPDATE knowledge_asset SET title = ?, description = ?, metadata = ?, version = version + 1, "
            "updated_by = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ? "
            "AND knowledge_base_id = ?",
            (
                title, summary,
                dumps({"standard_type": standard_type, "document_id": document_id}),
                actor[:128], now, std["asset_id"], tenant_id, scene_id, standard_base_id,
            ),
        )
        if doc_changed and std["asset_id"]:
            # 当前标准只关联当前文档；旧来源仍保留在 source 审计记录中。
            db.execute(
                "DELETE FROM knowledge_asset_relation WHERE tenant_id = ? AND scene_id = ? "
                "AND from_asset_id = ? AND relation_type = 'derived_from'",
                (tenant_id, scene_id, std["asset_id"]),
            )
            doc_asset_rows = db.query(
                "SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? "
                "AND knowledge_base_id = ? AND asset_type = 'document' "
                "AND source_ref_type = 'document' AND source_ref_id = ?",
                (tenant_id, scene_id, standard_base_id, document_id),
            )
            if doc_asset_rows:
                db.execute(
                    "INSERT INTO knowledge_asset_relation "
                    "(id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type, metadata, "
                    "created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (new_id(), tenant_id, scene_id, std["asset_id"], str(doc_asset_rows[0][0]),
                     "derived_from", "{}", actor[:128], now),
                )
            db.execute(
                "INSERT INTO knowledge_asset_source "
                "(id, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id, "
                "source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote, "
                "extractor, extractor_version, confidence, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    new_id(), tenant_id, scene_id, std["asset_id"], "document", "document", document_id,
                    doc.get("current_version_id") or "", 0, 0, "", "standard_binding", "{}", "",
                    "standard_binding", "v1", 1.0, now,
                ),
            )
    return get_standard_detail(db, tenant_id, scene_id, standard_id)


def standard_action(
    db: Any, tenant_id: str, scene_id: str, standard_id: str, actor: str, body: dict[str, Any],
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    std = _require_standard(db, tenant_id, scene_id, standard_id)
    standard_base_id = _standard_base_id(db, tenant_id, scene_id, std)
    require_writable_scope(db, tenant_id, scene_id, standard_base_id)
    action = str(body.get("action") or "").strip().lower()
    if action not in STANDARD_ACTIONS:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"action 仅支持 {'/'.join(STANDARD_ACTIONS)}",
            422,
        )
    reason = _text(body.get("reason"), field="操作原因", max_len=500)
    now = _now()
    before = {
        "status": std["status"], "review_status": std["review_status"],
        "version": std["version"], "effective_from": std["effective_from"],
        "effective_to": std["effective_to"],
    }
    if action == "new_version":
        return _new_standard_version(db, tenant_id, scene_id, std, actor, body, reason, now)
    new_status = std["status"]
    new_review = std["review_status"]
    if action == "submit_review":
        if std["status"] != "draft":
            raise O5Error("KNOWLEDGE_STANDARD_INVALID_STATE", "仅草稿标准可提交审核", 409)
        new_status = "pending_review"
        new_review = "pending"
    elif action == "approve":
        if std["status"] != "pending_review":
            raise O5Error("KNOWLEDGE_STANDARD_INVALID_STATE", "仅待审核标准可审核通过", 409)
        new_review = "approved"
    elif action == "reject":
        if std["status"] != "pending_review":
            raise O5Error("KNOWLEDGE_STANDARD_INVALID_STATE", "仅待审核标准可驳回", 409)
        new_status = "draft"
        new_review = "rejected"
    elif action == "publish":
        if std["status"] != "pending_review" or std["review_status"] != "approved":
            raise O5Error(
                "KNOWLEDGE_STANDARD_REVIEW_REQUIRED",
                "需先提交审核并通过后才能发布",
                409,
            )
        new_status = "published"
        new_review = "approved"
    elif action == "archive":
        if std["status"] == "archived":
            return get_standard_detail(db, tenant_id, scene_id, standard_id)
        new_status = "archived"
    with db.transaction():
        db.execute(
            "UPDATE knowledge_standard SET status = ?, review_status = ?, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, new_review, actor[:128], now, standard_id, tenant_id, scene_id),
        )
        if std["asset_id"]:
            db.execute(
                "UPDATE knowledge_asset SET status = ?, review_status = ?, updated_by = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?",
                (new_status, new_review, actor[:128], now, std["asset_id"], tenant_id, scene_id, standard_base_id),
            )
            if action == "publish":
                # 同一版本谱系下其他已发布版本自动归档，保证同时只有一个生效发布版本
                siblings = db.query(
                    "SELECT id, asset_id FROM knowledge_standard "
                    "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
                    "AND lineage_id = ? AND id <> ? AND status = 'published'",
                    (tenant_id, scene_id, standard_base_id, std["lineage_id"], standard_id),
                )
                for sib_id, sib_asset in siblings:
                    db.execute(
                        "UPDATE knowledge_standard SET status = 'archived', updated_by = ?, updated_at = ? "
                        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                        (actor[:128], now, str(sib_id), tenant_id, scene_id),
                    )
                    if sib_asset:
                        db.execute(
                            "UPDATE knowledge_asset SET status = 'archived', updated_by = ?, updated_at = ? "
                            "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?",
                            (actor[:128], now, str(sib_asset), tenant_id, scene_id, standard_base_id),
                        )
        if std["asset_id"]:
            _insert_standard_review(
                db, tenant_id, scene_id, std["asset_id"], standard_id,
                action=action, status=new_status, reviewer=actor,
                reason=reason or str(body.get("comment") or ""), before=before,
                after={"status": new_status, "review_status": new_review, "version": std["version"]},
                now=now,
            )
    return get_standard_detail(db, tenant_id, scene_id, standard_id)


def _new_standard_version(
    db: Any, tenant_id: str, scene_id: str, std: dict[str, Any], actor: str,
    body: dict[str, Any], reason: str, now: str,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    standard_base_id = _standard_base_id(db, tenant_id, scene_id, std)
    require_writable_scope(db, tenant_id, scene_id, standard_base_id)
    document_id = str(body.get("document_id") or std["document_id"] or "").strip()
    doc = _require_scene_document(db, tenant_id, scene_id, document_id)
    if doc["knowledge_base_id"] != standard_base_id:
        raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "标准新版本必须沿用同一个知识库", 409)
    try:
        assets_mod.sync_document_asset(db, tenant_id, scene_id, document_id, actor=actor)
    except Exception:  # noqa: BLE001
        pass
    scope = validate_scope(body.get("scope", std["scope"]))
    eff_from, eff_to = validate_effective_window(
        body.get("effective_from", std["effective_from"]),
        body.get("effective_to", std["effective_to"]),
    )
    title = _text(body.get("title", std["title"]), field="标准标题", max_len=200, required=True)
    summary = _text(body.get("summary", std["summary"]), field="标准说明", max_len=2000)
    metadata = body.get("metadata", std["metadata"])
    if not isinstance(metadata, dict):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "metadata 必须为对象", 422)
    max_version = int(db.query(
        "SELECT COALESCE(MAX(version), 0) FROM knowledge_standard "
        "WHERE tenant_id = ? AND scene_id = ? AND lineage_id = ?",
        (tenant_id, scene_id, std["lineage_id"]),
    )[0][0] or 0)
    new_id_value = new_id()
    version_no = max_version + 1
    with db.transaction():
        asset_id = _create_standard_asset(
            db, tenant_id, scene_id, actor, new_id_value,
            title=title, summary=summary, standard_type=std["standard_type"],
            document_id=document_id, doc_version_id=doc.get("current_version_id") or "",
            knowledge_base_id=standard_base_id, now=now,
        )
        db.execute(
            "INSERT INTO knowledge_standard "
            "(id, tenant_id, scene_id, lineage_id, asset_id, document_id, standard_type, title, "
            "summary, scope, effective_from, effective_to, version, status, review_status, "
            "metadata, created_by, updated_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'draft','none',?,?,?,?,?)",
            (
                new_id_value, tenant_id, scene_id, std["lineage_id"], asset_id, document_id,
                std["standard_type"], title, summary, dumps(scope), eff_from, eff_to,
                version_no, dumps(metadata), actor[:128], actor[:128], now, now,
            ),
        )
        _insert_standard_review(
            db, tenant_id, scene_id, asset_id, new_id_value,
            action="new_version", status="draft", reviewer=actor, reason=reason or "新建标准版本",
            before={"previous_standard_id": std["id"], "previous_version": std["version"]},
            after={"status": "draft", "review_status": "none", "version": version_no}, now=now,
        )
        if std["asset_id"]:
            db.execute(
                "INSERT INTO knowledge_asset_relation "
                "(id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type, metadata, "
                "created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    new_id(), tenant_id, scene_id, asset_id, std["asset_id"], "derived_from",
                    dumps({"previous_standard_id": std["id"], "version": version_no}),
                    actor[:128], now,
                ),
            )
    return get_standard_detail(db, tenant_id, scene_id, new_id_value)


# ================================================================ 检索可见性
def document_standard_visibility(
    db: Any, tenant_id: str, scene_id: str, document_ids: list[str], *,
    employee_id: str = "", knowledge_base_id: str = "",
    doc_metadata_map: dict[str, dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, bool]:
    """返回文档是否可被检索：未绑定标准的文档默认可见；绑定标准后需存在已发布且生效且 scope 匹配的标准。"""
    ids = [str(doc_id) for doc_id in document_ids if str(doc_id)]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = db.query(
        f"SELECT {_STANDARD_COLUMNS} FROM knowledge_standard "
        f"WHERE tenant_id = ? AND scene_id = ? AND document_id IN ({placeholders})",
        (tenant_id, scene_id, *ids),
    )
    by_doc: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        item = _standard_dict(row)
        by_doc.setdefault(item["document_id"], []).append(item)
    visibility: dict[str, bool] = {}
    for doc_id in ids:
        candidates = by_doc.get(doc_id)
        if not candidates:
            visibility[doc_id] = True
            continue
        meta = (doc_metadata_map or {}).get(doc_id)
        if meta is None:
            meta_rows = db.query(
                "SELECT metadata FROM knowledge_scene_document "
                "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (doc_id, tenant_id, scene_id),
            )
            meta = loads(meta_rows[0][0], {}) if meta_rows else {}
        visibility[doc_id] = any(
            standard_visible(
                item, employee_id=employee_id, knowledge_base_id=knowledge_base_id,
                doc_metadata=meta if isinstance(meta, dict) else {}, now=now,
            )
            for item in candidates
        )
    return visibility


# ================================================================ 章节物化
def _load_structured_for_version(version_source_info: dict[str, Any]) -> Any:
    ref = str(version_source_info.get("structured_ref") or "")
    if not ref:
        return None
    try:
        from cangqing_product.knowledge_storage import ObjectRef, get_knowledge_storage
        from cangqing_product.runtime.kernel.knowledge.parsing.structured import StructuredDocument

        backend = str(version_source_info.get("structured_backend") or "local") or "local"
        storage = get_knowledge_storage(backend)
        raw = storage.get_object(ObjectRef(storage_backend=storage.backend, blob_key=ref))
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            return StructuredDocument.from_dict(data)
    except Exception:  # noqa: BLE001
        logger.debug("读取结构化产物失败，章节生成回退切片路径", exc_info=True)
    return None


def _assemble_chapters(entries: list[tuple[list[str], int, int]]) -> list[dict[str, Any]]:
    """根据 (path_parts, page_number, seq) 顺序组装章节节点。

    entries 元素：(章节路径分段列表, 页码, 顺序号)；返回按首次出现排序的节点列表。
    """
    nodes: dict[str, dict[str, Any]] = {}
    ordered: list[dict[str, Any]] = []
    for parts, page, _seq in entries:
        if not parts:
            continue
        for depth in range(1, len(parts) + 1):
            path = " > ".join(parts[:depth])
            node = nodes.get(path)
            if node is None:
                node = {
                    "chapter_path": path,
                    "title": parts[depth - 1][:300],
                    "level": depth,
                    "parent_path": " > ".join(parts[: depth - 1]),
                    "page_start": int(page or 0),
                    "page_end": int(page or 0),
                    "order_index": len(ordered) + 1,
                    "block_count": 0,
                }
                nodes[path] = node
                ordered.append(node)
            node["block_count"] += 1
            if page:
                if not node["page_start"] or page < node["page_start"]:
                    node["page_start"] = page
                if page > node["page_end"]:
                    node["page_end"] = page
    path_to_id = {node["chapter_path"]: new_id() for node in ordered}
    out: list[dict[str, Any]] = []
    for node in ordered:
        parent_path = node["parent_path"]
        out.append({
            "id": path_to_id[node["chapter_path"]],
            "parent_id": path_to_id.get(parent_path, "") if parent_path else "",
            "chapter_path": node["chapter_path"],
            "title": node["title"],
            "level": node["level"],
            "page_start": node["page_start"],
            "page_end": node["page_end"],
            "order_index": node["order_index"],
            "block_count": node["block_count"],
        })
    return out


def rebuild_document_chapters(
    db: Any, tenant_id: str, scene_id: str, document_id: str, version_id: str = "",
    *, structured_doc: Any = None, actor: str = "system",
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    doc = _require_scene_document(db, tenant_id, scene_id, document_id, allow_deleted=True)
    require_writable_scope(db, tenant_id, scene_id, doc["knowledge_base_id"])
    target_version = str(version_id or doc.get("current_version_id") or "")
    if not target_version:
        latest = db.query(
            "SELECT id FROM knowledge_document_version WHERE tenant_id = ? AND document_id = ? "
            "ORDER BY version_no DESC LIMIT 1",
            (tenant_id, document_id),
        )
        target_version = str(latest[0][0]) if latest else ""
    if not target_version:
        return {"document_id": document_id, "document_version_id": "", "chapter_count": 0, "source": "none"}
    vrows = db.query(
        "SELECT source_info FROM knowledge_document_version "
        "WHERE id = ? AND tenant_id = ? AND document_id = ?",
        (target_version, tenant_id, document_id),
    )
    source_info = loads(vrows[0][0], {}) if vrows else {}
    if structured_doc is None:
        structured_doc = _load_structured_for_version(source_info)
    entries: list[tuple[list[str], int, int]] = []
    source_kind = "none"
    if structured_doc is not None:
        source_kind = "structured"
        for index, block in enumerate(getattr(structured_doc, "blocks", []) or []):
            if str(getattr(block, "block_type", "")) in ("page", "document"):
                continue
            chapter_path = str(getattr(block, "chapter_path", "") or "").strip()
            parts = [p.strip() for p in chapter_path.split(" > ") if p.strip()]
            if not parts and str(getattr(block, "block_type", "")) == "heading":
                title = str(getattr(block, "content", "") or "").strip()
                if title:
                    parts = [title]
            if not parts:
                continue
            entries.append((parts, int(getattr(block, "page_number", 0) or 0), index))
    if not entries:
        # 兜底：从已落库切片 heading_path 派生（保证历史已入库文档可物化章节）
        source_kind = "chunks"
        chunk_rows = db.query(
            "SELECT chunk_no, heading_path, locator, metadata FROM knowledge_scene_chunk "
            "WHERE tenant_id = ? AND scene_id = ? AND document_id = ? AND document_version_id = ? "
            "ORDER BY chunk_no ASC",
            (tenant_id, scene_id, document_id, target_version),
        )
        for chunk_no, heading_path, locator, meta_raw in chunk_rows:
            parts = [p.strip() for p in str(heading_path or "").split(" > ") if p.strip()]
            if not parts:
                continue
            meta = loads(meta_raw, {})
            page = meta.get("_source", {}).get("page_start") if isinstance(meta.get("_source"), dict) else None
            if not page:
                loc = str(locator or "")
                page_no = 0
                if loc.startswith("p."):
                    try:
                        page_no = int(loc[2:].split("-")[0])
                    except ValueError:
                        page_no = 0
                page = page_no
            entries.append((parts, int(page or 0), int(chunk_no or 0)))
    if not entries:
        db.execute(
            "DELETE FROM knowledge_document_chapter "
            "WHERE tenant_id = ? AND scene_id = ? AND document_version_id = ?",
            (tenant_id, scene_id, target_version),
        )
        return {
            "document_id": document_id, "document_version_id": target_version,
            "chapter_count": 0, "max_level": 0, "source": source_kind,
        }
    chapters = _assemble_chapters(entries)
    now = _now()
    db.execute(
        "DELETE FROM knowledge_document_chapter "
        "WHERE tenant_id = ? AND scene_id = ? AND document_version_id = ?",
        (tenant_id, scene_id, target_version),
    )
    rows = [
        (
            c["id"], tenant_id, scene_id, document_id, target_version, c["parent_id"],
            c["chapter_path"], c["level"], c["title"], c["page_start"], c["page_end"],
            c["order_index"], c["block_count"], dumps({"source": source_kind}),
            now, now,
        )
        for c in chapters
    ]
    db.executemany(
        "INSERT INTO knowledge_document_chapter "
        "(id, tenant_id, scene_id, document_id, document_version_id, parent_id, chapter_path, "
        "level, title, page_start, page_end, order_index, block_count, metadata, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        rows,
    )
    max_level = max((c["level"] for c in chapters), default=0)
    return {
        "document_id": document_id,
        "document_version_id": target_version,
        "chapter_count": len(chapters),
        "max_level": max_level,
        "source": source_kind,
        "rebuilt_by": actor,
    }


def list_document_chapters(
    db: Any, tenant_id: str, scene_id: str, document_id: str, version_id: str = "",
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    doc = _require_scene_document(db, tenant_id, scene_id, document_id, allow_deleted=True)
    target_version = str(version_id or doc.get("current_version_id") or "")
    if not target_version:
        latest = db.query(
            "SELECT id FROM knowledge_document_version WHERE tenant_id = ? AND document_id = ? "
            "ORDER BY version_no DESC LIMIT 1",
            (tenant_id, document_id),
        )
        target_version = str(latest[0][0]) if latest else ""
    if not target_version:
        return {
            "document_id": document_id, "document_version_id": "",
            "items": [], "flat": [], "total": 0, "max_level": 0,
        }
    rows = db.query(
        f"SELECT {_CHAPTER_COLUMNS} FROM knowledge_document_chapter "
        "WHERE tenant_id = ? AND scene_id = ? AND document_id = ? AND document_version_id = ? "
        "ORDER BY order_index ASC, id ASC",
        (tenant_id, scene_id, document_id, target_version),
    )
    flat: list[dict[str, Any]] = []
    for row in rows:
        (
            cid, _tid, _sid, _doc_id, _ver_id, parent_id, chapter_path, level, title,
            page_start, page_end, order_index, block_count, metadata, created_at, updated_at,
        ) = row
        item = {
            "id": str(cid),
            "document_id": document_id,
            "document_version_id": target_version,
            "parent_id": str(parent_id or ""),
            "chapter_path": str(chapter_path or ""),
            "level": int(level or 1),
            "title": str(title or ""),
            "page_start": int(page_start or 0),
            "page_end": int(page_end or 0),
            "order_index": int(order_index or 0),
            "block_count": int(block_count or 0),
            "metadata": loads(metadata, {}),
            "created_at": iso_value(created_at),
            "updated_at": iso_value(updated_at),
        }
        item["children"] = []
        flat.append(item)
    by_id = {item["id"]: item for item in flat}
    roots: list[dict[str, Any]] = []
    for item in flat:
        parent_id = item["parent_id"]
        if parent_id and parent_id in by_id:
            by_id[parent_id]["children"].append(item)
        else:
            roots.append(item)
    return {
        "document_id": document_id,
        "document_version_id": target_version,
        "items": roots,
        "flat": flat,
        "total": len(flat),
        "max_level": max((item["level"] for item in flat), default=0),
    }


# ================================================================ 教材目录与自动归类
def _directory_rows(
    db: Any, tenant_id: str, scene_id: str, knowledge_base_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = f"SELECT {_DIR_COLUMNS} FROM knowledge_directory WHERE tenant_id = ? AND scene_id = ?"
    params: tuple[Any, ...] = (tenant_id, scene_id)
    if knowledge_base_id is not None:
        sql += " AND knowledge_base_id = ?"
        params += (str(knowledge_base_id),)
    rows = db.query(sql + " ORDER BY order_index ASC, created_at ASC, id ASC", params)
    out: list[dict[str, Any]] = []
    for row in rows:
        (
            did, _tid, _sid, base_id, parent_id, name, node_type, order_index, is_system,
            metadata, created_by, updated_by, created_at, updated_at,
        ) = row
        out.append({
            "id": str(did),
            "knowledge_base_id": str(base_id or ""),
            "parent_id": str(parent_id or ""),
            "name": str(name),
            "node_type": str(node_type or "custom"),
            "order_index": int(order_index or 0),
            "is_system": bool(is_system),
            "metadata": loads(metadata, {}),
            "created_at": iso_value(created_at),
            "updated_at": iso_value(updated_at),
        })
    return out


def _dir_path(rows: list[dict[str, Any]], directory_id: str) -> str:
    by_id = {row["id"]: row for row in rows}
    parts: list[str] = []
    seen: set[str] = set()
    current = directory_id
    while current and current not in seen and current in by_id:
        seen.add(current)
        parts.append(by_id[current]["name"])
        current = str(by_id[current].get("parent_id") or "")
    return " / ".join(reversed(parts))


def _create_directory_node(
    db: Any, tenant_id: str, scene_id: str, actor: str, *,
    parent_id: str, name: str, node_type: str, knowledge_base_id: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    require_writable_scope(db, tenant_id, scene_id, knowledge_base_id)
    rows = _directory_rows(db, tenant_id, scene_id, knowledge_base_id)
    siblings = [r for r in rows if r["parent_id"] == parent_id]
    order_index = max((int(r.get("order_index") or 0) for r in siblings), default=0) + 10
    directory_id = new_id()
    now = _now()
    meta = dict(metadata or {})
    meta.setdefault("auto_created", True)
    db.execute(
        "INSERT INTO knowledge_directory "
        "(id, tenant_id, scene_id, knowledge_base_id, parent_id, name, node_type, order_index, is_system, metadata, "
        "created_by, updated_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,0,?,?,?,?,?)",
        (
            directory_id, tenant_id, scene_id, knowledge_base_id, parent_id, name, node_type, order_index,
            dumps(meta), actor[:128], actor[:128], now, now,
        ),
    )
    return {
        "id": directory_id, "knowledge_base_id": knowledge_base_id, "parent_id": parent_id, "name": name,
        "node_type": node_type, "order_index": order_index, "is_system": False,
        "metadata": meta,
    }


def _link_directory_asset(
    db: Any, tenant_id: str, scene_id: str, directory_id: str, asset_id: str, actor: str,
    knowledge_base_id: str,
) -> bool:
    require_writable_scope(db, tenant_id, scene_id, knowledge_base_id)
    directory = assets_mod._require_directory(db, tenant_id, scene_id, directory_id, knowledge_base_id)
    assets_mod._require_asset(db, tenant_id, scene_id, asset_id, knowledge_base_id)
    existing = db.query(
        "SELECT id FROM knowledge_directory_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND directory_id = ? AND asset_id = ?",
        (tenant_id, scene_id, directory_id, asset_id),
    )
    if existing:
        return False
    db.execute(
        "INSERT INTO knowledge_directory_asset "
        "(id, tenant_id, scene_id, directory_id, asset_id, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (new_id(), tenant_id, scene_id, directory_id, asset_id, actor[:128], _now()),
    )
    return True


def _scene_doc_metadata_map(db: Any, tenant_id: str, scene_id: str) -> dict[str, dict[str, Any]]:
    rows = db.query(
        "SELECT id, metadata FROM knowledge_scene_document "
        "WHERE tenant_id = ? AND scene_id = ? AND deleted_at IS NULL",
        (tenant_id, scene_id),
    )
    return {str(r[0]): loads(r[1], {}) for r in rows}


def classify_document(
    db: Any, tenant_id: str, scene_id: str, document_id: str, actor: str = "system",
    *, mode: str = "auto", directory_id: str = "", force: bool = False,
) -> dict[str, Any]:
    scene = _require_education_scene(db, tenant_id, scene_id)
    doc = _require_scene_document(db, tenant_id, scene_id, document_id)
    require_writable_scope(db, tenant_id, scene_id, doc["knowledge_base_id"])
    knowledge_base_id = doc["knowledge_base_id"]
    mode_value = str(mode or "auto").strip().lower()
    if mode_value not in ("auto", "manual"):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "mode 仅支持 auto/manual", 422)
    try:
        asset = assets_mod.sync_document_asset(db, tenant_id, scene_id, document_id, actor=actor)
    except Exception:  # noqa: BLE001
        asset = None
    if not asset:
        raise O5Error("KNOWLEDGE_ASSET_NOT_FOUND", "文档资产不存在", 404)
    asset_id = asset["id"]
    rows = _directory_rows(db, tenant_id, scene_id, knowledge_base_id)
    by_id = {r["id"]: r for r in rows}

    def _unlink_non_auto_textbook() -> int:
        links = db.query(
            "SELECT da.id, d.node_type, d.id FROM knowledge_directory_asset da "
            "JOIN knowledge_directory d ON d.id = da.directory_id "
            "WHERE da.tenant_id = ? AND da.scene_id = ? AND da.asset_id = ? AND d.knowledge_base_id = ?",
            (tenant_id, scene_id, asset_id, knowledge_base_id),
        )
        removed = 0
        for link_id, node_type, _dir_id in links:
            if str(node_type) in ("textbook", "subject", "chapter"):
                db.execute(
                    "DELETE FROM knowledge_directory_asset WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                    (str(link_id), tenant_id, scene_id),
                )
                removed += 1
        return removed

    if mode_value == "manual":
        target_id = str(directory_id or "").strip()
        if not target_id:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "人工归类需要提供 directory_id", 422)
        if target_id not in by_id:
            raise O5Error("KNOWLEDGE_DIRECTORY_NOT_FOUND", "目标目录不存在", 404)
        removed = _unlink_non_auto_textbook()
        created = _link_directory_asset(db, tenant_id, scene_id, target_id, asset_id, actor, knowledge_base_id)
        rows2 = _directory_rows(db, tenant_id, scene_id, knowledge_base_id)
        return {
            "classified": True,
            "mode": "manual",
            "document_id": document_id,
            "asset_id": asset_id,
            "directory_id": target_id,
            "directory_path": _dir_path(rows2, target_id),
            "removed_links": removed,
            "linked": created,
        }

    # ------------- 自动归类：按 metadata 约定字段匹配/创建学段→年级→科目→教材版本
    # 通用场景不应用教育分类规则；教育场景仅在明确提供教育元数据时按当前知识库归类。
    if str(scene.get("scene_type") or "education") != "education":
        return {
            "classified": False,
            "mode": "auto",
            "document_id": document_id,
            "asset_id": asset_id,
            "reason": "scene_not_education",
        }
    meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
    raw_stage = str(meta.get("stage") or "").strip()
    raw_grade = str(meta.get("grade") or "").strip()
    subject = str(meta.get("subject") or "").strip()
    textbook_version = str(meta.get("textbook_version") or meta.get("textbook") or "").strip()
    missing = [
        name for name, value in (
            ("grade", raw_grade), ("subject", subject), ("textbook_version", textbook_version),
        ) if not value
    ]
    if missing:
        return {
            "classified": False,
            "mode": "auto",
            "document_id": document_id,
            "asset_id": asset_id,
            "reason": "missing_metadata",
            "missing": missing,
        }
    # 人工已归类保护：存在非自动关联的教材/章节节点关联时，默认不覆盖
    existing_links = db.query(
        "SELECT da.id, da.directory_id, da.created_by, d.node_type FROM knowledge_directory_asset da "
        "JOIN knowledge_directory d ON d.id = da.directory_id "
        "WHERE da.tenant_id = ? AND da.scene_id = ? AND da.asset_id = ? AND d.knowledge_base_id = ?",
        (tenant_id, scene_id, asset_id, knowledge_base_id),
    )
    manual_links = [
        (str(link_id), str(dir_id))
        for link_id, dir_id, created_by, node_type in existing_links
        if str(node_type) in ("textbook", "chapter") and str(created_by or "") != AUTO_LINK_ACTOR
    ]
    if manual_links and not force:
        return {
            "classified": False,
            "mode": "auto",
            "document_id": document_id,
            "asset_id": asset_id,
            "reason": "manual_override",
            "manual_directory_ids": [d for _l, d in manual_links],
        }

    rows = _directory_rows(db, tenant_id, scene_id, knowledge_base_id)
    created_nodes: list[dict[str, Any]] = []

    # 学段：未提供时按年级推导
    stage_candidates = _stage_canonical(raw_stage) if raw_stage else set()
    grade_canon = _grade_canonical(raw_grade)
    if not stage_candidates:
        if any(x in grade_canon for x in ("初中", "junior")) or raw_grade.startswith("junior") or raw_grade.startswith("初"):
            stage_candidates = {"初中", "junior"}
        elif any(x in grade_canon for x in ("高中", "senior")) or raw_grade.startswith("senior") or raw_grade.startswith("高"):
            stage_candidates = {"高中", "senior"}
    stage_node = next(
        (
            r for r in rows
            if r["node_type"] == "stage" and (r["name"] in stage_candidates or r["name"].lower() in {s.lower() for s in stage_candidates})
        ),
        None,
    )
    stage_name = raw_stage
    if stage_node is not None:
        stage_name = stage_node["name"]
    else:
        if not stage_name:
            stage_name = "初中" if ("初中" in stage_candidates or "junior" in stage_candidates) else (
                "高中" if ("高中" in stage_candidates or "senior" in stage_candidates) else str(raw_grade)
            )
        elif raw_stage:
            stage_name = "初中" if ("初中" in stage_candidates) else ("高中" if ("高中" in stage_candidates) else raw_stage)
        stage_node = _create_directory_node(
            db, tenant_id, scene_id, actor, parent_id="", name=stage_name, node_type="stage",
            knowledge_base_id=knowledge_base_id, metadata={"stage": raw_stage, "auto_created": True},
        )
        created_nodes.append(stage_node)
        rows.append({**stage_node, "scene_id": scene_id})

    # 年级
    grade_label = raw_grade
    try:
        from cangqing_product.consumer import grade_options

        for item in grade_options():
            if raw_grade in (str(item.get("value") or ""), str(item.get("label") or "")):
                grade_label = str(item.get("label") or raw_grade)
                break
    except Exception:  # noqa: BLE001
        pass
    grade_candidates = {raw_grade, grade_label, *grade_canon}
    grade_node = next(
        (
            r for r in rows
            if r["node_type"] == "grade" and r["parent_id"] == stage_node["id"]
            and (
                r["name"] in grade_candidates
                or str((r.get("metadata") or {}).get("grade_value") or "") == raw_grade
            )
        ),
        None,
    )
    if grade_node is None:
        grade_node = _create_directory_node(
            db, tenant_id, scene_id, actor, parent_id=stage_node["id"], name=grade_label,
            node_type="grade", knowledge_base_id=knowledge_base_id,
            metadata={"grade_value": raw_grade, "auto_created": True},
        )
        created_nodes.append(grade_node)
        rows.append({**grade_node, "scene_id": scene_id})

    # 科目
    subject_node = next(
        (
            r for r in rows
            if r["node_type"] == "subject" and r["parent_id"] == grade_node["id"] and r["name"] == subject
        ),
        None,
    )
    if subject_node is None:
        subject_node = _create_directory_node(
            db, tenant_id, scene_id, actor, parent_id=grade_node["id"], name=subject,
            node_type="subject", knowledge_base_id=knowledge_base_id,
            metadata={"subject": subject, "auto_created": True},
        )
        created_nodes.append(subject_node)
        rows.append({**subject_node, "scene_id": scene_id})

    # 教材版本
    textbook_node = next(
        (
            r for r in rows
            if r["node_type"] == "textbook" and r["parent_id"] == subject_node["id"]
            and r["name"] == textbook_version
        ),
        None,
    )
    if textbook_node is None:
        textbook_node = _create_directory_node(
            db, tenant_id, scene_id, actor, parent_id=subject_node["id"], name=textbook_version,
            node_type="textbook", knowledge_base_id=knowledge_base_id,
            metadata={"textbook_version": textbook_version, "subject": subject, "auto_created": True},
        )
        created_nodes.append(textbook_node)
        rows.append({**textbook_node, "scene_id": scene_id})

    # 清理旧自动关联（只清理 auto:classify 产生且非当前目标；force 时同时清理人工覆盖）
    removed = 0
    for link_id, dir_id, created_by, node_type in existing_links:
        if str(dir_id) == textbook_node["id"]:
            continue
        if str(node_type) not in ("textbook", "chapter", "subject"):
            continue
        is_auto = str(created_by or "") == AUTO_LINK_ACTOR
        if is_auto or force:
            db.execute(
                "DELETE FROM knowledge_directory_asset WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (str(link_id), tenant_id, scene_id),
            )
            removed += 1
    linked = _link_directory_asset(
        db, tenant_id, scene_id, textbook_node["id"], asset_id, AUTO_LINK_ACTOR, knowledge_base_id,
    )
    rows2 = _directory_rows(db, tenant_id, scene_id, knowledge_base_id)
    return {
        "classified": True,
        "mode": "auto",
        "document_id": document_id,
        "asset_id": asset_id,
        "directory_id": textbook_node["id"],
        "directory_path": _dir_path(rows2, textbook_node["id"]),
        "hierarchy": {
            "stage": stage_node["name"], "grade": grade_node["name"],
            "subject": subject_node["name"], "textbook_version": textbook_node["name"],
        },
        "created_directories": [
            {"id": n["id"], "name": n["name"], "node_type": n["node_type"]} for n in created_nodes
        ],
        "removed_links": removed,
        "linked": linked,
        "force": bool(force),
    }


def classify_scene_documents(
    db: Any, tenant_id: str, scene_id: str, actor: str = "system", *, force: bool = False,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    docs = db.query(
        "SELECT id FROM knowledge_scene_document WHERE tenant_id = ? AND scene_id = ? "
        "AND deleted_at IS NULL ORDER BY created_at ASC, id ASC",
        (tenant_id, scene_id),
    )
    results: list[dict[str, Any]] = []
    classified = skipped = 0
    for (doc_id,) in docs:
        try:
            result = classify_document(
                db, tenant_id, scene_id, str(doc_id), actor, mode="auto", force=force,
            )
        except O5Error as exc:
            result = {"classified": False, "document_id": str(doc_id), "reason": exc.code}
        results.append(result)
        if result.get("classified"):
            classified += 1
        else:
            skipped += 1
    return {
        "scene_id": scene_id,
        "documents_total": len(docs),
        "classified": classified,
        "skipped": skipped,
        "results": results,
    }


def get_textbook_tree(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    # 读取教材树不再隐式补建/同步资产；写入只发生在明确的文档加工流程中。
    rows = _directory_rows(db, tenant_id, scene_id)
    base_rows = db.query(
        "SELECT id, name FROM knowledge_base WHERE tenant_id = ? AND scene_id = ?",
        (tenant_id, scene_id),
    )
    base_names = {str(row[0]): str(row[1] or "") for row in base_rows}
    by_id = {r["id"]: r for r in rows}
    children_map: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        parent_id = row["parent_id"]
        if parent_id and parent_id in by_id:
            children_map.setdefault(parent_id, []).append(row)
    textbook_ids = [r["id"] for r in rows if r["node_type"] == "textbook"]

    # 教材目录节点关联的资产（含文档信息与章节数）
    assets_by_dir: dict[str, list[dict[str, Any]]] = {}
    if textbook_ids:
        placeholders = ",".join("?" for _ in textbook_ids)
        links = db.query(
            "SELECT da.directory_id, a.id, a.asset_type, a.title, a.status, a.review_status, "
            "a.source_ref_type, a.source_ref_id, a.version, a.metadata, a.updated_at "
            "FROM knowledge_directory_asset da "
            "JOIN knowledge_asset a ON a.id = da.asset_id AND a.tenant_id = da.tenant_id "
            f"WHERE da.tenant_id = ? AND da.scene_id = ? AND da.directory_id IN ({placeholders}) "
            "ORDER BY a.updated_at DESC, a.id ASC",
            (tenant_id, scene_id, *textbook_ids),
        )
        doc_ids = [
            str(r[7]) for r in links if str(r[6]) == "document" and str(r[7] or "")
        ]
        doc_map: dict[str, dict[str, Any]] = {}
        chapter_counts: dict[str, int] = {}
        if doc_ids:
            dph = ",".join("?" for _ in doc_ids)
            docs = db.query(
                "SELECT id, knowledge_base_id, file_name, status, current_version_id, updated_at "
                f"FROM knowledge_scene_document WHERE tenant_id = ? AND scene_id = ? AND id IN ({dph})",
                (tenant_id, scene_id, *doc_ids),
            )
            for d in docs:
                doc_map[str(d[0])] = {
                    "id": str(d[0]), "knowledge_base_id": str(d[1]),
                    "file_name": str(d[2] or ""), "status": str(d[3] or ""),
                    "current_version_id": str(d[4] or ""), "updated_at": iso_value(d[5]),
                }
            crows = db.query(
                "SELECT document_id, COUNT(*) FROM knowledge_document_chapter "
                f"WHERE tenant_id = ? AND scene_id = ? AND document_id IN ({dph}) "
                "GROUP BY document_id",
                (tenant_id, scene_id, *doc_ids),
            )
            chapter_counts = {str(r[0]): int(r[1] or 0) for r in crows}
        for r in links:
            dir_id = str(r[0])
            asset_type = str(r[2] or "")
            doc_id = str(r[7] or "") if str(r[6]) == "document" else ""
            entry = {
                "asset_id": str(r[1]),
                "asset_type": asset_type,
                "title": str(r[3] or ""),
                "status": str(r[4] or ""),
                "review_status": str(r[5] or ""),
                "document_id": doc_id,
                "document": doc_map.get(doc_id) if doc_id else None,
                "chapter_count": chapter_counts.get(doc_id, 0) if doc_id else 0,
                "metadata": loads(r[9], {}),
                "updated_at": iso_value(r[10]),
            }
            assets_by_dir.setdefault(dir_id, []).append(entry)

    def build(node: dict[str, Any]) -> dict[str, Any]:
        child_nodes = [
            build(child)
            for child in children_map.get(node["id"], [])
            if child["node_type"] in ("grade", "subject", "textbook", "chapter")
        ]
        out: dict[str, Any] = {
            "id": node["id"],
            "knowledge_base_id": node["knowledge_base_id"],
            "knowledge_base_name": base_names.get(node["knowledge_base_id"], "历史未归属"),
            "name": node["name"],
            "node_type": node["node_type"],
            "parent_id": node["parent_id"],
            "order_index": node["order_index"],
            "is_system": node["is_system"],
            "metadata": node["metadata"],
            "path": _dir_path(rows, node["id"]),
            "children": child_nodes,
        }
        if node["node_type"] == "textbook":
            out["assets"] = assets_by_dir.get(node["id"], [])
            out["asset_count"] = len(out["assets"])
        else:
            out["asset_count"] = len(assets_by_dir.get(node["id"], []))
        return out

    roots = [
        build(row) for row in rows
        if row["node_type"] == "stage" and not row["parent_id"]
    ]
    doc_total = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_document WHERE tenant_id = ? AND scene_id = ? "
        "AND deleted_at IS NULL",
        (tenant_id, scene_id),
    )[0][0] or 0)
    classified_docs = int(db.query(
        "SELECT COUNT(DISTINCT a.source_ref_id) FROM knowledge_directory_asset da "
        "JOIN knowledge_asset a ON a.id = da.asset_id AND a.tenant_id = da.tenant_id "
        "JOIN knowledge_directory d ON d.id = da.directory_id AND d.tenant_id = da.tenant_id "
        "WHERE da.tenant_id = ? AND da.scene_id = ? AND d.node_type = 'textbook' "
        "AND a.asset_type = 'document' AND a.source_ref_type = 'document'",
        (tenant_id, scene_id),
    )[0][0] or 0)
    return {
        "scene_id": scene_id,
        "items": roots,
        "totals": {
            "stages": sum(1 for r in rows if r["node_type"] == "stage"),
            "grades": sum(1 for r in rows if r["node_type"] == "grade"),
            "subjects": sum(1 for r in rows if r["node_type"] == "subject"),
            "textbooks": len(textbook_ids),
            "documents_total": doc_total,
            "documents_classified": min(classified_docs, doc_total),
            "documents_unclassified": max(0, doc_total - min(classified_docs, doc_total)),
        },
    }


__all__ = [
    "AUTO_LINK_ACTOR",
    "SCOPE_ALLOWED_KEYS",
    "SCOPE_LIST_KEYS",
    "STANDARD_ACTIONS",
    "STANDARD_REVIEW_STATUSES",
    "STANDARD_STATUSES",
    "STANDARD_TYPES",
    "classify_document",
    "classify_scene_documents",
    "create_standard",
    "document_standard_visibility",
    "get_standard_detail",
    "get_textbook_tree",
    "is_effective_standard",
    "list_document_chapters",
    "list_scene_documents",
    "list_standards",
    "rebuild_document_chapters",
    "scope_allows",
    "standard_action",
    "standard_effective_state",
    "standard_visible",
    "update_standard",
    "validate_effective_window",
    "validate_scope",
    "validate_standard_type",
]


def is_effective_standard(standard: dict[str, Any], now: datetime | None = None) -> bool:
    _state, effective = standard_effective_state(standard, now)
    return effective
