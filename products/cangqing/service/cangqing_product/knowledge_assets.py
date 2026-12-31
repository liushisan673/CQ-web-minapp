"""O5 场景统一资产、知识库目录树、来源/审核/关系模型。

- 统一资产通过 ``knowledge_asset`` 为各类型资产提供公共身份/状态/审核/元数据；
  文档资产与 ``knowledge_scene_document`` 通过 ``asset_id`` 映射，并与文档知识库归属同步；
- 目录树按 ``tenant_id + scene_id + knowledge_base_id`` 隔离，目录由运营人员自定义；
  不自动生成教育分类，不允许跨知识库移动目录或关联资产；
- 关系/审核/来源分别落 ``knowledge_asset_relation``/``knowledge_asset_review``/
  ``knowledge_asset_source``，审核记录只增；
- 所有读写带 tenant_id + scene_id 作用域校验，不修改旧的 knowledge_document 体系。
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from cangqing_product.knowledge_scenes import (
    O5Error,
    dumps,
    iso_value,
    loads,
    new_id,
    platform_tenant,
    require_scene,
    require_writable_scope,
)

SCENE_TYPES = ("education", "general")
ASSET_TYPES = (
    "document", "standard", "image", "exam_paper", "question",
    "knowledge_point", "graph_entity", "custom",
)
ASSET_STATUSES = ("draft", "processing", "ready", "failed", "pending_review", "published", "archived")
REVIEW_STATUSES = ("none", "pending", "approved", "rejected")
REVIEW_ACTIONS = ("submit_review", "approve", "reject", "publish", "archive", "quality_check")
RELATION_TYPES = (
    "related_to", "derived_from", "belongs_to_chapter", "cites_standard",
    "uses_image", "tests_knowledge_point", "part_of_paper", "illustrates",
)
DIRECTORY_NODE_TYPES = ("stage", "grade", "subject", "textbook", "chapter", "custom")

_DOC_STATUS_TO_ASSET = {
    "uploaded": "draft",
    "queued": "draft",
    "processing": "processing",
    "paused": "processing",
    "ready": "ready",
    "failed": "failed",
    "deleted": "archived",
}

_ASSET_COLUMNS = (
    "id, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id, "
    "title, description, status, review_status, version, metadata, created_by, updated_by, "
    "created_at, updated_at"
)
_DIRECTORY_COLUMNS = (
    "id, tenant_id, scene_id, knowledge_base_id, parent_id, name, node_type, order_index, is_system, metadata, "
    "created_by, updated_by, created_at, updated_at"
)
_RELATION_COLUMNS = (
    "id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type, metadata, "
    "created_by, created_at"
)
_REVIEW_COLUMNS = (
    "id, tenant_id, scene_id, asset_id, asset_type, review_type, action, status, reviewer, "
    "reason, before_json, after_json, created_at"
)
_SOURCE_COLUMNS = (
    "id, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id, "
    "source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote, "
    "extractor, extractor_version, confidence, created_at"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _validate_name(value: Any, *, field: str = "name", max_len: int = 120) -> str:
    text = " ".join(str(value or "").split()).strip()
    if not text:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 不能为空", 422)
    if len(text) > max_len:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{field} 长度不能超过 {max_len}", 422)
    return text


def _require_asset(
    db: Any, tenant_id: str, scene_id: str, asset_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    sql = (
        f"SELECT {_ASSET_COLUMNS} FROM knowledge_asset "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?"
    )
    params: tuple[Any, ...] = (asset_id, tenant_id, scene_id)
    if knowledge_base_id is not None:
        sql += " AND knowledge_base_id = ?"
        params += (str(knowledge_base_id),)
    rows = db.query(sql, params)
    if not rows:
        raise O5Error("KNOWLEDGE_ASSET_NOT_FOUND", "资产不存在", 404)
    return _asset_dict(rows[0])


def _asset_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        aid, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id,
        title, description, status, review_status, version, metadata,
        created_by, updated_by, created_at, updated_at,
    ) = row
    item = {
        "id": str(aid),
        "asset_id": str(aid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "knowledge_base_id": str(knowledge_base_id or ""),
        "asset_type": str(asset_type),
        "source_type": str(source_type or "manual"),
        "source_ref_type": str(source_ref_type or ""),
        "source_ref_id": str(source_ref_id or ""),
        "title": str(title or ""),
        "description": str(description or ""),
        "status": str(status or "draft"),
        "review_status": str(review_status or "none"),
        "version": int(version or 1),
        "metadata": loads(metadata, {}),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
    }
    return item


def _asset_public(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out.pop("tenant_id", None)
    return out


def _directory_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        did, tenant_id, scene_id, knowledge_base_id, parent_id, name, node_type, order_index, is_system,
        metadata, created_by, updated_by, created_at, updated_at,
    ) = row
    return {
        "id": str(did),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "knowledge_base_id": str(knowledge_base_id or ""),
        "parent_id": str(parent_id or ""),
        "name": str(name),
        "node_type": str(node_type or "custom"),
        "order_index": int(order_index or 0),
        "is_system": bool(is_system),
        "metadata": loads(metadata, {}),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
    }


def _directory_public(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out.pop("tenant_id", None)
    return out


def _review_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        rid, tenant_id, scene_id, asset_id, asset_type, review_type, action, status,
        reviewer, reason, before_json, after_json, created_at,
    ) = row
    return {
        "id": str(rid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "asset_id": str(asset_id),
        "asset_type": str(asset_type or ""),
        "review_type": str(review_type or "manual_review"),
        "action": str(action),
        "status": str(status or ""),
        "reviewer": str(reviewer or ""),
        "reason": str(reason or ""),
        "before": loads(before_json, {}),
        "after": loads(after_json, {}),
        "created_at": iso_value(created_at),
    }


def _relation_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    rid, tenant_id, scene_id, from_id, to_id, rel_type, metadata, created_by, created_at = row
    return {
        "id": str(rid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "from_asset_id": str(from_id),
        "to_asset_id": str(to_id),
        "relation_type": str(rel_type),
        "metadata": loads(metadata, {}),
        "created_by": str(created_by or ""),
        "created_at": iso_value(created_at),
    }


def _source_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        sid, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id,
        source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote,
        extractor, extractor_version, confidence, created_at,
    ) = row
    return {
        "id": str(sid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "asset_id": str(asset_id),
        "source_type": str(source_type or ""),
        "source_ref_type": str(source_ref_type or ""),
        "source_ref_id": str(source_ref_id or ""),
        "source_version_id": str(source_version_id or ""),
        "page_start": int(page_start or 0),
        "page_end": int(page_end or 0),
        "chapter_path": str(chapter_path or ""),
        "locator": str(locator or ""),
        "bbox": loads(bbox_json, {}),
        "quote": str(quote or ""),
        "extractor": str(extractor or ""),
        "extractor_version": str(extractor_version or ""),
        "confidence": float(confidence if confidence is not None else 1.0),
        "created_at": iso_value(created_at),
    }


# ================================================================ 目录树
def _directory_tree_rows(
    db: Any, tenant_id: str, scene_id: str, knowledge_base_id: str = "",
) -> list[dict[str, Any]]:
    sql = (
        f"SELECT {_DIRECTORY_COLUMNS} FROM knowledge_directory "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?"
    )
    params: tuple[Any, ...] = (tenant_id, scene_id, knowledge_base_id)
    sql += " ORDER BY order_index ASC, created_at ASC, id ASC"
    rows = db.query(sql, params)
    return [_directory_dict(row) for row in rows]


def _directory_counts(db: Any, tenant_id: str, scene_id: str) -> dict[str, int]:
    rows = db.query(
        "SELECT directory_id, COUNT(*) FROM knowledge_directory_asset "
        "WHERE tenant_id = ? AND scene_id = ? GROUP BY directory_id",
        (tenant_id, scene_id),
    )
    return {str(r[0]): int(r[1] or 0) for r in rows}


def ensure_default_directories(
    db: Any, tenant_id: str, scene_id: str, scene_type: str = "education",
) -> dict[str, Any]:
    """教育场景初始化默认目录模板：学段（初中/高中）→ 年级（来自合法年级配置）。

    仅当场景尚无任何目录时创建；已有目录时幂等返回（不覆盖用户自定义目录）。
    """
    scene = require_scene(db, tenant_id, scene_id)
    actual_type = str(scene_type or scene.get("scene_type") or "education")
    existing = int(db.query(
        "SELECT COUNT(*) FROM knowledge_directory WHERE tenant_id = ? AND scene_id = ?",
        (tenant_id, scene_id),
    )[0][0] or 0)
    if actual_type != "education" or existing > 0:
        return {"created": 0, "skipped": True, "scene_type": actual_type}

    try:
        from cangqing_product.consumer import grade_options

        grades = grade_options()
    except Exception:  # noqa: BLE001
        grades = []
    if not grades:
        return {"created": 0, "skipped": True, "scene_type": actual_type}

    stages: dict[str, dict[str, Any]] = {}
    created = 0
    now = _now()
    # 按学段分组（value 前缀 junior_/senior_，未匹配归入“其他”）
    grouped: dict[str, list[dict[str, str]]] = {}
    stage_names = {"junior": "初中", "senior": "高中", "other": "其他学段"}
    for grade in grades:
        value = str(grade.get("value") or "")
        key = "junior" if value.startswith("junior") else ("senior" if value.startswith("senior") else "other")
        grouped.setdefault(key, []).append(grade)
    try:
        for order, key in enumerate(("junior", "senior", "other")):
            if key not in grouped:
                continue
            stage_id = new_id()
            db.execute(
                "INSERT INTO knowledge_directory "
                "(id, tenant_id, scene_id, parent_id, name, node_type, order_index, is_system, "
                "metadata, created_by, updated_by, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    stage_id, tenant_id, scene_id, "", stage_names[key], "stage",
                    (order + 1) * 10, 1, dumps({"template": "default_education"}),
                    "system", "system", now, now,
                ),
            )
            created += 1
            stages[key] = {"id": stage_id}
            for g_order, grade in enumerate(grouped[key]):
                db.execute(
                    "INSERT INTO knowledge_directory "
                    "(id, tenant_id, scene_id, parent_id, name, node_type, order_index, is_system, "
                    "metadata, created_by, updated_by, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        new_id(), tenant_id, scene_id, stage_id,
                        str(grade.get("label") or grade.get("value") or "未命名年级"),
                        "grade", (g_order + 1) * 10, 1,
                        dumps({"grade_value": str(grade.get("value") or ""), "template": "default_education"}),
                        "system", "system", now, now,
                    ),
                )
                created += 1
    except Exception as exc:  # noqa: BLE001
        # 并发/唯一冲突时忽略；保留已有目录
        logger_text = str(exc).lower()
        if "unique" not in logger_text and "duplicate" not in logger_text:
            raise
    return {"created": created, "skipped": False, "scene_type": actual_type}


def list_directories(
    db: Any, tenant_id: str, scene_id: str, *, knowledge_base_id: str = "",
    ensure_default: bool = False,
) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    if knowledge_base_id:
        from cangqing_product.knowledge_scenes import require_base
        require_base(db, tenant_id, scene_id, knowledge_base_id)
    rows = _directory_tree_rows(db, tenant_id, scene_id, knowledge_base_id)
    counts = _directory_counts(db, tenant_id, scene_id)
    by_id = {item["id"]: item for item in rows}
    for item in rows:
        item["asset_count"] = counts.get(item["id"], 0)
        item.pop("tenant_id", None)

    def path_of(node: dict[str, Any]) -> str:
        parts: list[str] = []
        current = node
        seen: set[str] = set()
        while current and current["id"] not in seen:
            seen.add(current["id"])
            parts.append(current["name"])
            parent_id = str(current.get("parent_id") or "")
            current = by_id.get(parent_id)
        return " / ".join(reversed(parts))

    roots: list[dict[str, Any]] = []
    children_map: dict[str, list[dict[str, Any]]] = {}
    for item in rows:
        item["path"] = path_of(item)
        item["children"] = []
        parent_id = str(item.get("parent_id") or "")
        if parent_id and parent_id in by_id:
            children_map.setdefault(parent_id, []).append(item)
        else:
            roots.append(item)

    def attach(node: dict[str, Any]) -> dict[str, Any]:
        node["children"] = children_map.get(node["id"], [])
        for child in node["children"]:
            attach(child)
        return node

    for root in roots:
        attach(root)
    unlinked = int(db.query(
        "SELECT COUNT(*) FROM knowledge_asset a WHERE a.tenant_id = ? AND a.scene_id = ? "
        "AND a.knowledge_base_id = ? AND NOT EXISTS (SELECT 1 FROM knowledge_directory_asset da "
        "WHERE da.tenant_id = a.tenant_id AND da.scene_id = a.scene_id AND da.asset_id = a.id)",
        (tenant_id, scene_id, knowledge_base_id),
    )[0][0] or 0)
    return {
        "items": roots,
        "total": len(rows),
        "unassigned_assets": unlinked,
        "scene_type": str(scene.get("scene_type") or "education"),
    }


def _require_directory(
    db: Any, tenant_id: str, scene_id: str, directory_id: str, knowledge_base_id: str = "",
) -> dict[str, Any]:
    sql = f"SELECT {_DIRECTORY_COLUMNS} FROM knowledge_directory WHERE id = ? AND tenant_id = ? AND scene_id = ?"
    sql += " AND knowledge_base_id = ?"
    params: tuple[Any, ...] = (directory_id, tenant_id, scene_id, knowledge_base_id)
    rows = db.query(sql, params)
    if not rows:
        raise O5Error("KNOWLEDGE_DIRECTORY_NOT_FOUND", "目录不存在", 404)
    return _directory_dict(rows[0])


def create_directory(
    db: Any, tenant_id: str, scene_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str = "",
) -> dict[str, Any]:
    require_writable_scope(db, tenant_id, scene_id, str(knowledge_base_id or ""))
    name = _validate_name(body.get("name"), field="目录名称", max_len=80)
    parent_id = str(body.get("parent_id") or "").strip()
    node_type = str(body.get("node_type") or "custom").strip().lower()
    if node_type not in DIRECTORY_NODE_TYPES:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"node_type 仅支持 {'/'.join(DIRECTORY_NODE_TYPES)}", 422)
    if parent_id:
        _require_directory(db, tenant_id, scene_id, parent_id, knowledge_base_id)
    try:
        order_index = int(body.get("order_index") if body.get("order_index") is not None else 0)
    except (TypeError, ValueError) as exc:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "order_index 必须为整数", 422) from exc
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    directory_id = new_id()
    now = _now()
    try:
        db.execute(
            "INSERT INTO knowledge_directory "
            "(id, tenant_id, scene_id, knowledge_base_id, parent_id, name, node_type, order_index, is_system, "
            "metadata, created_by, updated_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,0,?,?,?,?,?)",
            (
                directory_id, tenant_id, scene_id, knowledge_base_id, parent_id, name, node_type, order_index,
                dumps(metadata), actor[:128], actor[:128], now, now,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        if "unique" in text or "duplicate" in text:
            raise O5Error("KNOWLEDGE_DIRECTORY_NAME_CONFLICT", "同级目录下已存在同名目录", 409) from exc
        raise
    item = _require_directory(db, tenant_id, scene_id, directory_id, knowledge_base_id)
    return _directory_public(item)


def update_directory(
    db: Any, tenant_id: str, scene_id: str, directory_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str = "",
) -> dict[str, Any]:
    node = _require_directory(db, tenant_id, scene_id, directory_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, str(node.get("knowledge_base_id") or ""))
    name = node["name"]
    node_type = node["node_type"]
    parent_id = node["parent_id"]
    order_index = node["order_index"]
    metadata = node["metadata"]
    if "name" in body:
        name = _validate_name(body.get("name"), field="目录名称", max_len=80)
    if "node_type" in body:
        candidate = str(body.get("node_type") or "custom").strip().lower()
        if candidate not in DIRECTORY_NODE_TYPES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知目录类型", 422)
        node_type = candidate
    if "order_index" in body and body.get("order_index") is not None:
        try:
            order_index = int(body.get("order_index"))
        except (TypeError, ValueError) as exc:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "order_index 必须为整数", 422) from exc
    if "metadata" in body:
        if not isinstance(body.get("metadata"), dict):
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "metadata 必须为对象", 422)
        metadata = body.get("metadata") or {}
    if "parent_id" in body:
        new_parent = str(body.get("parent_id") or "").strip()
        if new_parent:
            if new_parent == directory_id:
                raise O5Error("KNOWLEDGE_DIRECTORY_CYCLE", "不能将目录移动到自身", 422)
            _require_directory(db, tenant_id, scene_id, new_parent, node["knowledge_base_id"])
            # 防环：新父级不能是当前节点的后代
            ancestor_id = new_parent
            seen: set[str] = set()
            while ancestor_id:
                if ancestor_id == directory_id:
                    raise O5Error("KNOWLEDGE_DIRECTORY_CYCLE", "不能将目录移动到其子目录下", 422)
                if ancestor_id in seen:
                    break
                seen.add(ancestor_id)
                rows = db.query(
                    "SELECT parent_id FROM knowledge_directory WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                    (ancestor_id, tenant_id, scene_id),
                )
                ancestor_id = str(rows[0][0] or "") if rows else ""
        parent_id = new_parent
    now = _now()
    try:
        db.execute(
            "UPDATE knowledge_directory SET parent_id = ?, name = ?, node_type = ?, "
            "order_index = ?, metadata = ?, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?",
            (parent_id, name, node_type, order_index, dumps(metadata), actor[:128], now,
             directory_id, tenant_id, scene_id, node["knowledge_base_id"]),
        )
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        if "unique" in text or "duplicate" in text:
            raise O5Error("KNOWLEDGE_DIRECTORY_NAME_CONFLICT", "同级目录下已存在同名目录", 409) from exc
        raise
    return _directory_public(_require_directory(db, tenant_id, scene_id, directory_id, node["knowledge_base_id"]))


def delete_directory(
    db: Any, tenant_id: str, scene_id: str, directory_id: str, knowledge_base_id: str = "",
) -> dict[str, Any]:
    node = _require_directory(db, tenant_id, scene_id, directory_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, str(node.get("knowledge_base_id") or ""))
    if node["is_system"]:
        raise O5Error("KNOWLEDGE_DIRECTORY_SYSTEM_PROTECTED", "系统默认目录不可删除，可重命名或在其下创建目录", 409)
    children = int(db.query(
        "SELECT COUNT(*) FROM knowledge_directory WHERE tenant_id = ? AND scene_id = ? AND parent_id = ?",
        (tenant_id, scene_id, directory_id),
    )[0][0] or 0)
    if children > 0:
        raise O5Error("KNOWLEDGE_DIRECTORY_NOT_EMPTY", "目录下存在子目录，请先移走或删除子目录", 409)
    linked = int(db.query(
        "SELECT COUNT(*) FROM knowledge_directory_asset WHERE tenant_id = ? AND scene_id = ? AND directory_id = ?",
        (tenant_id, scene_id, directory_id),
    )[0][0] or 0)
    if linked > 0:
        raise O5Error("KNOWLEDGE_DIRECTORY_HAS_ASSETS", "目录下仍关联资产，请先解除关联", 409)
    db.execute(
        "DELETE FROM knowledge_directory WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?",
        (directory_id, tenant_id, scene_id, node["knowledge_base_id"]),
    )
    return {"deleted": True, "id": directory_id}


def link_asset_to_directory(
    db: Any, tenant_id: str, scene_id: str, directory_id: str, asset_id: str, actor: str,
    knowledge_base_id: str = "",
) -> dict[str, Any]:
    directory = _require_directory(db, tenant_id, scene_id, directory_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, str(directory.get("knowledge_base_id") or ""))
    _require_asset(db, tenant_id, scene_id, asset_id)
    asset_rows = db.query(
        "SELECT knowledge_base_id FROM knowledge_asset WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (asset_id, tenant_id, scene_id),
    )
    asset_base_id = str(asset_rows[0][0] or "") if asset_rows else ""
    if str(directory.get("knowledge_base_id") or "") != asset_base_id:
        raise O5Error("KNOWLEDGE_DIRECTORY_SCOPE_MISMATCH", "目录与资产必须属于同一个知识库", 409)
    if knowledge_base_id and asset_base_id != knowledge_base_id:
        raise O5Error("KNOWLEDGE_DIRECTORY_SCOPE_MISMATCH", "资产不属于当前知识库", 409)
    existing = db.query(
        "SELECT id FROM knowledge_directory_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND directory_id = ? AND asset_id = ?",
        (tenant_id, scene_id, directory_id, asset_id),
    )
    if existing:
        return {"linked": True, "replayed": True, "directory_id": directory_id, "asset_id": asset_id}
    db.execute(
        "INSERT INTO knowledge_directory_asset "
        "(id, tenant_id, scene_id, directory_id, asset_id, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (new_id(), tenant_id, scene_id, directory_id, asset_id, actor[:128], _now()),
    )
    return {"linked": True, "replayed": False, "directory_id": directory_id, "asset_id": asset_id}


def unlink_asset_from_directory(
    db: Any, tenant_id: str, scene_id: str, directory_id: str, asset_id: str,
    knowledge_base_id: str = "",
) -> dict[str, Any]:
    directory = _require_directory(db, tenant_id, scene_id, directory_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, str(directory.get("knowledge_base_id") or ""))
    _require_asset(db, tenant_id, scene_id, asset_id, directory["knowledge_base_id"])
    rows = db.query(
        "SELECT id FROM knowledge_directory_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND directory_id = ? AND asset_id = ?",
        (tenant_id, scene_id, directory_id, asset_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_DIRECTORY_LINK_NOT_FOUND", "目录未关联该资产", 404)
    db.execute(
        "DELETE FROM knowledge_directory_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND directory_id = ? AND asset_id = ?",
        (tenant_id, scene_id, directory_id, asset_id),
    )
    return {"unlinked": True, "directory_id": directory_id, "asset_id": asset_id}


# ================================================================ 资产与文档同步
def sync_document_asset(
    db: Any, tenant_id: str, scene_id: str, document_id: str, *, actor: str = "system",
) -> dict[str, Any] | None:
    """确保文档对应统一资产存在，并把文档状态/版本同步到资产与来源记录。"""
    rows = db.query(
        "SELECT id, scene_id, knowledge_base_id, file_name, source, status, "
        "current_version_id, metadata, deleted_at, updated_at "
        "FROM knowledge_scene_document WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (document_id, tenant_id, scene_id),
    )
    if not rows:
        return None
    doc_id, doc_scene, base_id, file_name, source, doc_status, current_version_id, metadata, deleted_at, doc_updated_at = rows[0]
    status = "archived" if deleted_at else _DOC_STATUS_TO_ASSET.get(str(doc_status or ""), "draft")
    now = _now()
    existing = db.query(
        f"SELECT {_ASSET_COLUMNS} FROM knowledge_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_type = 'document' "
        "AND source_ref_type = 'document' AND source_ref_id = ?",
        (tenant_id, scene_id, document_id),
    )
    if not existing:
        asset_id = new_id()
        try:
            db.execute(
                "INSERT INTO knowledge_asset "
                "(id, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id, "
                "title, description, status, review_status, version, metadata, created_by, updated_by, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    asset_id, tenant_id, scene_id, str(base_id or ""), "document", str(source or "upload"),
                    "document", document_id, str(file_name or "未命名文档"), "", status, "none",
                    1, dumps({"knowledge_base_id": str(base_id or "")}),
                    actor[:128], actor[:128], now, now,
                ),
            )
            db.execute(
                "UPDATE knowledge_scene_document SET asset_id = ? WHERE id = ? AND tenant_id = ?",
                (asset_id, document_id, tenant_id),
            )
        except Exception as exc:  # noqa: BLE001 - 唯一冲突重查
            text = str(exc).lower()
            if "unique" not in text and "duplicate" not in text:
                raise
            again = db.query(
                f"SELECT {_ASSET_COLUMNS} FROM knowledge_asset "
                "WHERE tenant_id = ? AND scene_id = ? AND asset_type = 'document' "
                "AND source_ref_type = 'document' AND source_ref_id = ?",
                (tenant_id, scene_id, document_id),
            )
            if not again:
                raise
            asset_id = str(again[0][0])
    else:
        asset_id = str(existing[0][0])
        old_status = str(existing[0][9] or "")
        old_review_status = str(existing[0][10] or "none")
        latest_source = db.query(
            "SELECT source_version_id FROM knowledge_asset_source "
            "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? AND source_ref_type = 'document' "
            "ORDER BY created_at DESC LIMIT 1",
            (tenant_id, scene_id, asset_id),
        )
        latest_source_version = str(latest_source[0][0] or "") if latest_source else ""
        version_id = str(current_version_id or "")
        version_changed = bool(version_id and version_id != latest_source_version)
        # 新版本完成后必须重新审核；同一已发布版本的普通列表/详情同步不得撤销发布。
        next_review_status = "none" if version_changed else old_review_status
        next_status = status
        if not version_changed and old_status == "pending_review":
            # 同一文档版本的重复同步不能覆盖正在进行的审核状态。
            next_status = "pending_review"
        if old_status == "archived":
            # 资产归档是运营决策，文档列表/详情同步不能将其自动恢复。
            next_status = "archived"
            next_review_status = old_review_status
        elif not version_changed and old_status == "published" and status != "archived" and version_id:
            # 新版本尚未切换 current_version_id 时继续服务旧的已发布版本；新版本切换后必须重新审核。
            next_status = "published"
        if (
            old_status != next_status
            or old_review_status != next_review_status
            or str(existing[0][7] or "") != str(file_name or "")
        ):
            db.execute(
                "UPDATE knowledge_asset SET title = ?, status = ?, review_status = ?, "
                "version = version + 1, updated_by = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (str(file_name or "未命名文档"), next_status, next_review_status,
                 actor[:128], now, asset_id, tenant_id, scene_id),
            )
        db.execute(
            "UPDATE knowledge_scene_document SET asset_id = ? WHERE id = ? AND tenant_id = ? AND asset_id = ''",
            (asset_id, document_id, tenant_id),
        )
    # 文档表是文档资产知识库归属的唯一事实来源，重复同步时也校准归属。
    db.execute(
        "UPDATE knowledge_asset SET knowledge_base_id = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (str(base_id or ""), asset_id, tenant_id, scene_id),
    )
    # 来源记录：首次或文档版本变化时追加（保留历史版本来源）
    latest_source = db.query(
        "SELECT id, source_version_id FROM knowledge_asset_source "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? AND source_ref_type = 'document' "
        "ORDER BY created_at DESC LIMIT 1",
        (tenant_id, scene_id, asset_id),
    )
    version_id = str(current_version_id or "")
    if not latest_source or str(latest_source[0][1] or "") != version_id:
        db.execute(
            "INSERT INTO knowledge_asset_source "
            "(id, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id, "
            "source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote, "
            "extractor, extractor_version, confidence, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_id(), tenant_id, scene_id, asset_id, str(source or "upload"), "document",
                document_id, version_id, 0, 0, "", "document", "{}", "", "document_ingest", "v2", 1.0, now,
            ),
        )
    asset = _require_asset(db, tenant_id, scene_id, asset_id)
    return _asset_public(asset)


def sync_scene_document_assets(
    db: Any, tenant_id: str, scene_id: str, *, actor: str = "system",
) -> dict[str, int]:
    require_scene(db, tenant_id, scene_id)
    docs = db.query(
        "SELECT id FROM knowledge_scene_document WHERE tenant_id = ? AND scene_id = ?",
        (tenant_id, scene_id),
    )
    created = updated = 0
    for row in docs:
        before = db.query(
            "SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? "
            "AND asset_type = 'document' AND source_ref_type = 'document' AND source_ref_id = ?",
            (tenant_id, scene_id, str(row[0])),
        )
        result = sync_document_asset(db, tenant_id, scene_id, str(row[0]), actor=actor)
        if result is None:
            continue
        if before:
            updated += 1
        else:
            created += 1
    return {"documents": len(docs), "created": created, "updated": updated}


def backfill_document_assets(
    db: Any, tenant_id: str, scene_id: str = "", *, dry_run: bool = True, actor: str = "backfill",
) -> dict[str, Any]:
    """文档资产回填：dry_run 只统计不写；apply 幂等创建/修复映射。"""
    where = ["tenant_id = ?"]
    params: list[Any] = [tenant_id]
    if scene_id:
        where.append("scene_id = ?")
        params.append(scene_id)
        require_scene(db, tenant_id, scene_id)
    docs = db.query(
        "SELECT id, scene_id FROM knowledge_scene_document WHERE " + " AND ".join(where),
        tuple(params),
    )
    missing = 0
    existing_count = 0
    for row in docs:
        found = db.query(
            "SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? "
            "AND asset_type = 'document' AND source_ref_type = 'document' AND source_ref_id = ?",
            (tenant_id, str(row[1]), str(row[0])),
        )
        if found:
            existing_count += 1
        else:
            missing += 1
    result: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "tenant_id": tenant_id,
        "scene_id": scene_id,
        "documents_total": len(docs),
        "existing_assets": existing_count,
        "missing_assets": missing,
    }
    if dry_run:
        return result
    scenes_list = sorted({str(row[1]) for row in docs})
    created = updated = 0
    for sid in scenes_list:
        stats = sync_scene_document_assets(db, tenant_id, sid, actor=actor)
        created += stats["created"]
        updated += stats["updated"]
    result.update({"created": created, "updated": updated})
    return result


# ================================================================ 资产查询/创建/更新
def create_asset_manual(
    db: Any, tenant_id: str, scene_id: str, actor: str, body: dict[str, Any],
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    asset_type = str(body.get("asset_type") or "").strip().lower()
    if asset_type not in ASSET_TYPES or asset_type == "document":
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            "手动创建资产类型仅支持 standard/image/exam_paper/question/knowledge_point/graph_entity/custom；文档资产请通过文档上传创建",
            422,
        )
    title = _validate_name(body.get("title"), field="资产标题", max_len=200)
    description = str(body.get("description") or "")[:2000]
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    status = str(body.get("status") or "draft").strip()
    if status not in ASSET_STATUSES:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知资产状态", 422)
    asset_id = new_id()
    now = _now()
    knowledge_base_id = str(body.get("knowledge_base_id") or "").strip()
    if not knowledge_base_id:
        raise O5Error("KNOWLEDGE_BASE_REQUIRED", "新建知识资产必须选择知识库", 422)
    require_writable_scope(db, tenant_id, scene_id, knowledge_base_id)
    db.execute(
        "INSERT INTO knowledge_asset "
        "(id, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id, "
        "title, description, status, review_status, version, metadata, created_by, updated_by, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            asset_id, tenant_id, scene_id, knowledge_base_id, asset_type, str(body.get("source_type") or "manual"),
            "", "", title, description, status, "none", 1, dumps(metadata),
            actor[:128], actor[:128], now, now,
        ),
    )
    return _asset_public(_require_asset(db, tenant_id, scene_id, asset_id, knowledge_base_id))


def _asset_document_enrichment(db: Any, tenant_id: str, asset: dict[str, Any]) -> dict[str, Any]:
    out = dict(asset)
    if asset.get("asset_type") == "document" and asset.get("source_ref_type") == "document":
        doc_id = str(asset.get("source_ref_id") or "")
        rows = db.query(
            "SELECT id, knowledge_base_id, document_key, file_name, status, current_version_id, "
            "metadata, created_at, updated_at FROM knowledge_scene_document "
            "WHERE id = ? AND tenant_id = ?",
            (doc_id, tenant_id),
        )
        if rows:
            doc = rows[0]
            out["document"] = {
                "id": str(doc[0]),
                "knowledge_base_id": str(doc[1]),
                "document_key": str(doc[2] or ""),
                "file_name": str(doc[3] or ""),
                "status": str(doc[4] or ""),
                "current_version_id": str(doc[5] or ""),
                "metadata": loads(doc[6], {}),
                "created_at": iso_value(doc[7]),
                "updated_at": iso_value(doc[8]),
            }
            version_id = str(doc[5] or "")
            if version_id:
                vrows = db.query(
                    "SELECT id, version_no, file_name, mime_type, file_size, parser_name, "
                    "parser_version, status, created_at FROM knowledge_document_version "
                    "WHERE id = ? AND tenant_id = ?",
                    (version_id, tenant_id),
                )
                if vrows:
                    v = vrows[0]
                    out["version"] = {
                        "id": str(v[0]), "version_no": int(v[1] or 0),
                        "file_name": str(v[2] or ""), "mime_type": str(v[3] or ""),
                        "file_size": int(v[4] or 0), "parser_name": str(v[5] or ""),
                        "parser_version": str(v[6] or ""), "status": str(v[7] or ""),
                        "created_at": iso_value(v[8]),
                    }
                out["chunk_count"] = int(db.query(
                    "SELECT COUNT(*) FROM knowledge_scene_chunk "
                    "WHERE tenant_id = ? AND document_version_id = ?",
                    (tenant_id, version_id),
                )[0][0] or 0)
    return out


def list_assets(
    db: Any, tenant_id: str, scene_id: str, *,
    knowledge_base_id: str = "",
    asset_type: str = "", status: str = "", review_status: str = "",
    directory_id: str = "", q: str = "", limit: Any = 20, offset: int = 0,
    sync_documents: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    scene = require_scene(db, tenant_id, scene_id)
    if sync_documents:
        sync_scene_document_assets(db, tenant_id, scene_id)
    try:
        size = max(1, min(int(limit or 20), 100))
    except (TypeError, ValueError):
        size = 20
    try:
        off = max(0, int(offset or 0))
    except (TypeError, ValueError):
        off = 0
    where = ["a.tenant_id = ?", "a.scene_id = ?", "a.knowledge_base_id = ?"]
    params: list[Any] = [tenant_id, scene_id, knowledge_base_id]
    if asset_type:
        if asset_type not in ASSET_TYPES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知资产类型", 422)
        where.append("a.asset_type = ?")
        params.append(asset_type)
    if status:
        if status not in ASSET_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知资产状态", 422)
        where.append("a.status = ?")
        params.append(status)
    if review_status:
        if review_status not in REVIEW_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知审核状态", 422)
        where.append("a.review_status = ?")
        params.append(review_status)
    if directory_id:
        _require_directory(db, tenant_id, scene_id, directory_id, knowledge_base_id)
        where.append(
            "EXISTS (SELECT 1 FROM knowledge_directory_asset da "
            "WHERE da.tenant_id = a.tenant_id AND da.scene_id = a.scene_id "
            "AND da.asset_id = a.id AND da.directory_id = ?)"
        )
        params.append(directory_id)
    kw = str(q or "").strip().lower()
    if kw:
        where.append("(LOWER(a.title) LIKE ? OR LOWER(a.description) LIKE ? OR LOWER(a.source_ref_id) LIKE ?)")
        params.extend([f"%{kw}%", f"%{kw}%", f"%{kw}%"])
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_asset a WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT a.id, a.tenant_id, a.scene_id, a.knowledge_base_id, a.asset_type, a.source_type, a.source_ref_type, "
        f"a.source_ref_id, a.title, a.description, a.status, a.review_status, a.version, a.metadata, "
        f"a.created_by, a.updated_by, a.created_at, a.updated_at FROM knowledge_asset a "
        f"WHERE {clause} ORDER BY a.updated_at DESC, a.id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    assets = [_asset_dict(row) for row in rows]
    # 批量补充目录关联与文档信息
    asset_ids = [a["id"] for a in assets]
    dir_map: dict[str, list[dict[str, str]]] = {}
    if asset_ids:
        placeholders = ",".join("?" for _ in asset_ids)
        links = db.query(
            "SELECT da.asset_id, d.id, d.name, d.parent_id FROM knowledge_directory_asset da "
            "JOIN knowledge_directory d ON d.id = da.directory_id "
            f"WHERE da.tenant_id = ? AND da.scene_id = ? AND d.knowledge_base_id = ? AND da.asset_id IN ({placeholders})",
            (tenant_id, scene_id, knowledge_base_id, *asset_ids),
        )
        all_dirs = {d["id"]: d for d in _directory_tree_rows(db, tenant_id, scene_id, knowledge_base_id)}

        def _dir_path(did: str) -> str:
            parts: list[str] = []
            seen: set[str] = set()
            cur = did
            while cur and cur not in seen and cur in all_dirs:
                seen.add(cur)
                parts.append(all_dirs[cur]["name"])
                cur = str(all_dirs[cur].get("parent_id") or "")
            return " / ".join(reversed(parts))

        for aid, did, dname, _parent in links:
            dir_map.setdefault(str(aid), []).append(
                {"id": str(did), "name": str(dname), "path": _dir_path(str(did))}
            )
    items: list[dict[str, Any]] = []
    for asset in assets:
        asset["directories"] = dir_map.get(asset["id"], [])
        if asset["asset_type"] == "document" and asset["source_ref_type"] == "document":
            doc_id = asset["source_ref_id"]
            rows_doc = db.query(
                "SELECT id, knowledge_base_id, file_name, status, current_version_id "
                "FROM knowledge_scene_document WHERE id = ? AND tenant_id = ?",
                (doc_id, tenant_id),
            )
            if rows_doc:
                d = rows_doc[0]
                asset["document"] = {
                    "id": str(d[0]), "knowledge_base_id": str(d[1]),
                    "file_name": str(d[2] or ""), "status": str(d[3] or ""),
                    "current_version_id": str(d[4] or ""),
                }
        items.append(_asset_public(asset))
    return items, {
        "limit": size, "offset": off, "total": total,
        "has_more": off + len(items) < total, "next_cursor": None,
    }


def get_asset_detail(
    db: Any, tenant_id: str, scene_id: str, asset_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    existing = db.query(
        f"SELECT {_ASSET_COLUMNS} FROM knowledge_asset "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (asset_id, tenant_id, scene_id),
    )
    if existing and (knowledge_base_id is None or str(existing[0][3] or "") == str(knowledge_base_id)) and str(existing[0][4] or "") == "document":
        doc_id = str(existing[0][7] or "")
        if doc_id:
            sync_document_asset(db, tenant_id, scene_id, doc_id)
    asset = _require_asset(db, tenant_id, scene_id, asset_id, knowledge_base_id)
    out = _asset_document_enrichment(db, tenant_id, asset)
    all_dirs = {d["id"]: d for d in _directory_tree_rows(db, tenant_id, scene_id, asset["knowledge_base_id"])}

    def _dir_path(did: str) -> str:
        parts: list[str] = []
        seen: set[str] = set()
        cur = did
        while cur and cur not in seen and cur in all_dirs:
            seen.add(cur)
            parts.append(all_dirs[cur]["name"])
            cur = str(all_dirs[cur].get("parent_id") or "")
        return " / ".join(reversed(parts))

    links = db.query(
        "SELECT d.id, d.name, d.parent_id, d.node_type FROM knowledge_directory_asset da "
        "JOIN knowledge_directory d ON d.id = da.directory_id "
        "WHERE da.tenant_id = ? AND da.scene_id = ? AND da.asset_id = ? AND d.knowledge_base_id = ? "
        "ORDER BY d.order_index ASC, d.name ASC",
        (tenant_id, scene_id, asset_id, asset["knowledge_base_id"]),
    )
    out["directories"] = [
        {"id": str(r[0]), "name": str(r[1]), "parent_id": str(r[2] or ""),
         "node_type": str(r[3] or "custom"), "path": _dir_path(str(r[0]))}
        for r in links
    ]
    sources = db.query(
        f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
        (tenant_id, scene_id, asset_id),
    )
    out["sources"] = [_source_dict(row) for row in sources]
    reviews = db.query(
        f"SELECT {_REVIEW_COLUMNS} FROM knowledge_asset_review "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
        (tenant_id, scene_id, asset_id),
    )
    out["reviews"] = [_review_dict(row) for row in reviews]
    rels = db.query(
        f"SELECT {_RELATION_COLUMNS} FROM knowledge_asset_relation "
        "WHERE tenant_id = ? AND scene_id = ? AND (from_asset_id = ? OR to_asset_id = ?) "
        "ORDER BY created_at DESC",
        (tenant_id, scene_id, asset_id, asset_id),
    )
    related: list[dict[str, Any]] = []
    for row in rels:
        rel = _relation_dict(row)
        other_id = rel["to_asset_id"] if rel["from_asset_id"] == asset_id else rel["from_asset_id"]
        other_rows = db.query(
            "SELECT id, title, asset_type, status FROM knowledge_asset "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?",
            (other_id, tenant_id, scene_id, asset["knowledge_base_id"]),
        )
        if not other_rows:
            continue
        rel["direction"] = "out" if rel["from_asset_id"] == asset_id else "in"
        rel["related_asset"] = (
            {"id": str(other_rows[0][0]), "title": str(other_rows[0][1] or ""),
             "asset_type": str(other_rows[0][2] or ""), "status": str(other_rows[0][3] or "")}
            if other_rows else None
        )
        related.append(rel)
    out["relations"] = related
    return _asset_public(out)


def update_asset(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    asset = _require_asset(db, tenant_id, scene_id, asset_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, asset["knowledge_base_id"])
    allowed = {"title", "description", "metadata", "status", "review_status"}
    unknown = set(body) - allowed
    if unknown:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"不支持修改字段: {', '.join(sorted(unknown))}", 422)
    title = asset["title"]
    description = asset["description"]
    metadata = asset["metadata"]
    status = asset["status"]
    review_status = asset["review_status"]
    if "title" in body:
        title = _validate_name(body.get("title"), field="资产标题", max_len=200)
    if "description" in body:
        description = str(body.get("description") or "")[:2000]
    if "metadata" in body:
        if not isinstance(body.get("metadata"), dict):
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "metadata 必须为对象", 422)
        metadata = body.get("metadata") or {}
    if "status" in body:
        candidate = str(body.get("status") or "").strip()
        if candidate not in ASSET_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知资产状态", 422)
        if asset["asset_type"] == "document" and candidate != asset["status"]:
            raise O5Error(
                "KNOWLEDGE_ASSET_STATUS_MANAGED",
                "文档资产状态由文档加工流水线管理，不支持手工修改；可通过审核记录留痕",
                409,
            )
        status = candidate
    if "review_status" in body:
        candidate = str(body.get("review_status") or "").strip()
        if candidate not in REVIEW_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知审核状态", 422)
        review_status = candidate
    now = _now()
    db.execute(
        "UPDATE knowledge_asset SET title = ?, description = ?, metadata = ?, status = ?, "
        "review_status = ?, version = version + 1, updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?",
        (title, description, dumps(metadata), status, review_status, actor[:128], now,
         asset_id, tenant_id, scene_id, asset["knowledge_base_id"]),
    )
    return _asset_public(_require_asset(db, tenant_id, scene_id, asset_id))


def add_asset_review(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    asset = _require_asset(db, tenant_id, scene_id, asset_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, asset["knowledge_base_id"])
    if asset["asset_type"] == "document":
        sync_document_asset(
            db, tenant_id, scene_id, str(asset.get("source_ref_id") or ""), actor=actor,
        )
        asset = _require_asset(db, tenant_id, scene_id, asset_id, knowledge_base_id)
    action = str(body.get("action") or "").strip().lower()
    if action not in REVIEW_ACTIONS:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"action 仅支持 {'/'.join(REVIEW_ACTIONS)}", 422)
    review_type = _validate_name(body.get("review_type") or "manual_review", field="review_type", max_len=40)
    reason = str(body.get("reason") or "").strip()[:500]
    comment = str(body.get("comment") or "").strip()[:1000]
    before = {"status": asset["status"], "review_status": asset["review_status"]}
    new_status = asset["status"]
    new_review = asset["review_status"]
    is_doc = asset["asset_type"] == "document"
    if action == "submit_review":
        if is_doc and asset["status"] != "ready":
            raise O5Error("KNOWLEDGE_DOCUMENT_NOT_READY", "文档加工与索引完成后才能提交审核", 409)
        new_review = "pending"
        new_status = "pending_review"
    elif action == "approve":
        if is_doc and (asset["status"] != "pending_review" or asset["review_status"] != "pending"):
            raise O5Error("KNOWLEDGE_REVIEW_STATE_INVALID", "文档必须先提交审核才能审核通过", 409)
        new_review = "approved"
        if new_status in ("draft", "pending_review"):
            new_status = "ready"
    elif action == "reject":
        new_review = "rejected"
        if new_status == "pending_review":
            new_status = "ready" if is_doc else "draft"
    elif action == "publish":
        if new_review != "approved":
            raise O5Error("KNOWLEDGE_ASSET_REVIEW_REQUIRED", "需先审核通过后才能发布", 409)
        if is_doc:
            doc_id = str(asset.get("source_ref_id") or "")
            rows_doc = db.query(
                "SELECT d.current_version_id, v.status FROM knowledge_scene_document d "
                "LEFT JOIN knowledge_document_version v ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
                "WHERE d.id = ? AND d.tenant_id = ? AND d.scene_id = ? AND d.deleted_at IS NULL",
                (doc_id, tenant_id, scene_id),
            )
            if asset["status"] != "ready" or not rows_doc or not rows_doc[0][0] or str(rows_doc[0][1] or "") != "ready":
                raise O5Error("KNOWLEDGE_DOCUMENT_NOT_READY", "文档当前版本尚未完成解析与索引，不能发布", 409)
        new_status = "published"
    elif action == "archive":
        new_status = "archived"
    elif action == "quality_check":
        # 仅记录检查动作，不改变状态
        pass
    now = _now()
    db.execute(
        "UPDATE knowledge_asset SET status = ?, review_status = ?, updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?",
        (new_status, new_review, actor[:128], now, asset_id, tenant_id, scene_id, asset["knowledge_base_id"]),
    )
    review_id = new_id()
    after = {"status": new_status, "review_status": new_review}
    db.execute(
        "INSERT INTO knowledge_asset_review "
        "(id, tenant_id, scene_id, asset_id, asset_type, review_type, action, status, reviewer, "
        "reason, before_json, after_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            review_id, tenant_id, scene_id, asset_id, asset["asset_type"], review_type, action,
            new_status, actor[:128], (reason or comment)[:500], dumps(before), dumps(after), now,
        ),
    )
    rows = db.query(
        f"SELECT {_REVIEW_COLUMNS} FROM knowledge_asset_review WHERE id = ? AND tenant_id = ?",
        (review_id, tenant_id),
    )
    return _review_dict(rows[0])


def add_asset_relation(
    db: Any, tenant_id: str, scene_id: str, from_asset_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    from_asset = _require_asset(db, tenant_id, scene_id, from_asset_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, from_asset["knowledge_base_id"])
    to_asset_id = str(body.get("to_asset_id") or "").strip()
    if not to_asset_id:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "to_asset_id 不能为空", 422)
    if to_asset_id == from_asset_id:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "不能关联资产自身", 422)
    to_asset = _require_asset(db, tenant_id, scene_id, to_asset_id, from_asset["knowledge_base_id"])
    if to_asset["knowledge_base_id"] != from_asset["knowledge_base_id"]:
        raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "资产关系两端必须属于同一个知识库", 409)
    owners = db.query(
        "SELECT id, knowledge_base_id FROM knowledge_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND id IN (?, ?)",
        (tenant_id, scene_id, from_asset_id, to_asset_id),
    )
    owner_map = {str(row[0]): str(row[1] or "") for row in owners}
    if owner_map.get(from_asset_id) != owner_map.get(to_asset_id):
        raise O5Error(
            "KNOWLEDGE_ASSET_SCOPE_MISMATCH",
            "资产关系两端必须属于同一个知识库",
            409,
        )
    relation_type = str(body.get("relation_type") or "related_to").strip()
    if relation_type not in RELATION_TYPES:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"relation_type 仅支持 {'/'.join(RELATION_TYPES)}", 422)
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    existing = db.query(
        f"SELECT {_RELATION_COLUMNS} FROM knowledge_asset_relation "
        "WHERE tenant_id = ? AND scene_id = ? AND from_asset_id = ? AND to_asset_id = ? "
        "AND relation_type = ?",
        (tenant_id, scene_id, from_asset_id, to_asset_id, relation_type),
    )
    if existing:
        return _relation_dict(existing[0])
    relation_id = new_id()
    now = _now()
    db.execute(
        "INSERT INTO knowledge_asset_relation "
        "(id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type, metadata, "
        "created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            relation_id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type,
            dumps(metadata), actor[:128], now,
        ),
    )
    rows = db.query(
        f"SELECT {_RELATION_COLUMNS} FROM knowledge_asset_relation WHERE id = ? AND tenant_id = ?",
        (relation_id, tenant_id),
    )
    return _relation_dict(rows[0])


def delete_asset_relation(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, relation_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    asset = _require_asset(db, tenant_id, scene_id, asset_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, asset["knowledge_base_id"])
    rows = db.query(
        "SELECT id, from_asset_id, to_asset_id FROM knowledge_asset_relation "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND (from_asset_id = ? OR to_asset_id = ?)",
        (relation_id, tenant_id, scene_id, asset_id, asset_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_ASSET_RELATION_NOT_FOUND", "资产关系不存在", 404)
    other_id = str(rows[0][2] if str(rows[0][1]) == asset_id else rows[0][1])
    _require_asset(db, tenant_id, scene_id, other_id, asset["knowledge_base_id"])
    db.execute(
        "DELETE FROM knowledge_asset_relation WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (relation_id, tenant_id, scene_id),
    )
    return {"deleted": True, "id": relation_id}


def add_asset_source(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    asset = _require_asset(db, tenant_id, scene_id, asset_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, asset["knowledge_base_id"])

    def _int(value: Any, default: int = 0) -> int:
        try:
            return max(0, int(value if value is not None else default))
        except (TypeError, ValueError):
            return default

    source_ref_type = str(body.get("source_ref_type") or "").strip()
    source_ref_id = str(body.get("source_ref_id") or "").strip()
    if source_ref_type == "document" and source_ref_id:
        source_rows = db.query(
            "SELECT knowledge_base_id FROM knowledge_scene_document "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ? AND deleted_at IS NULL",
            (source_ref_id, tenant_id, scene_id),
        )
        if not source_rows:
            raise O5Error("KNOWLEDGE_DOCUMENT_NOT_FOUND", "证据来源文档不存在", 404)
        if str(source_rows[0][0] or "") != asset["knowledge_base_id"]:
            raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "证据来源文档必须属于目标资产所在知识库", 409)
    elif source_ref_type == "asset" and source_ref_id:
        _require_asset(db, tenant_id, scene_id, source_ref_id, asset["knowledge_base_id"])
    source_id = new_id()
    now = _now()
    try:
        confidence = max(0.0, min(float(body.get("confidence", 1.0)), 1.0))
    except (TypeError, ValueError):
        confidence = 1.0
    bbox = body.get("bbox") if isinstance(body.get("bbox"), dict) else {}
    db.execute(
        "INSERT INTO knowledge_asset_source "
        "(id, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id, "
        "source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote, "
        "extractor, extractor_version, confidence, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            source_id, tenant_id, scene_id, asset_id, str(body.get("source_type") or "manual"),
            source_ref_type, source_ref_id,
            str(body.get("source_version_id") or ""), _int(body.get("page_start")),
            _int(body.get("page_end")), str(body.get("chapter_path") or "")[:500],
            str(body.get("locator") or "")[:500], dumps(bbox), str(body.get("quote") or "")[:4000],
            str(body.get("extractor") or "")[:100], str(body.get("extractor_version") or "")[:64],
            confidence, now,
        ),
    )
    rows = db.query(
        f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source WHERE id = ? AND tenant_id = ?",
        (source_id, tenant_id),
    )
    return _source_dict(rows[0])


def summary_for_scene(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    rows = db.query(
        "SELECT asset_type, COUNT(*) FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? "
        "GROUP BY asset_type",
        (tenant_id, scene_id),
    )
    by_type = {str(r[0]): int(r[1] or 0) for r in rows}
    total = sum(by_type.values())
    pending = int(db.query(
        "SELECT COUNT(*) FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? "
        "AND review_status = 'pending'",
        (tenant_id, scene_id),
    )[0][0] or 0)
    return {"total": total, "by_type": by_type, "pending_review": pending}


# ---------------------------------------------------------------- CLI 回填
def _main() -> int:
    import argparse

    from cangqing_product.runtime.storage.db import Database

    parser = argparse.ArgumentParser(description="O5 WP12 文档资产回填（默认 dry-run）")
    parser.add_argument("--tenant", default=platform_tenant())
    parser.add_argument("--scene-id", default="")
    parser.add_argument("--apply", action="store_true", help="执行写入（默认仅 dry-run）")
    args = parser.parse_args()
    db = Database()
    try:
        result = backfill_document_assets(
            db, args.tenant or "default", args.scene_id,
            dry_run=not args.apply, actor="cli-backfill",
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
