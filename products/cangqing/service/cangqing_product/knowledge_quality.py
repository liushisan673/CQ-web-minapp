"""O5 WP13：文档质量治理（规则配置 / 质检任务 / 问题清单 / 处置复核）。

- 质量规则阈值全部来自 ``system_setting['knowledge_quality']``（默认值仅作为缺省），
  运营端可读取/更新，不写死业务阈值；
- 质检任务复用统一 ``background_job``（job_type=knowledge_quality_check），
  按场景扫描未删除文档的当前版本，生成问题清单并更新知识资产审核记录；
- 问题处置/复核写入 ``knowledge_asset_review``（ref_id=issue_id）留痕，只增不改；
- 所有数据带 tenant_id + scene_id 隔离。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any

from cangqing_product import knowledge_assets as assets_mod
from cangqing_product import knowledge_standards as standards_mod
from cangqing_product.knowledge_scenes import (
    O5Error,
    dumps,
    iso_value,
    loads,
    new_id,
    require_scene,
)

logger = logging.getLogger("cangqing_product.knowledge_quality")

SETTING_KEY = "knowledge_quality"
JOB_TYPE = "knowledge_quality_check"
SEVERITIES = ("low", "medium", "high")
ISSUE_STATUSES = ("open", "in_progress", "resolved", "verified", "ignored")
ISSUE_ACTIVE_STATUSES = ("open", "in_progress")
ISSUE_ACTIONS = ("start", "resolve", "verify", "reject", "ignore", "reopen")

ISSUE_LABELS = {
    "empty_chunk": "存在空切片",
    "chapter_missing": "章节结构缺失",
    "chapter_attribution_low": "章节归属比例过低",
    "parse_warning": "解析存在告警",
    "ocr_unavailable": "OCR 不可用或部分失败",
    "ocr_low_confidence": "OCR 低置信内容过多",
    "page_locator_missing": "页码/定位信息缺失",
    "parse_failed": "文档解析未完成或失败",
}

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "rules": {
        "empty_chunk": {
            "enabled": True, "severity": "high", "min_chunk_chars": 1,
        },
        "chapter_missing": {
            "enabled": True, "severity": "medium", "min_chapters": 1,
        },
        "chapter_attribution_low": {
            "enabled": True, "severity": "medium", "min_attribution_ratio": 0.5,
        },
        "parse_warning": {
            "enabled": True, "severity": "medium", "ignore_patterns": [],
        },
        "ocr_unavailable": {
            "enabled": True, "severity": "medium",
        },
        "ocr_low_confidence": {
            "enabled": True, "severity": "medium", "min_confidence": 0.6,
            "max_low_confidence_ratio": 0.3, "min_blocks": 1,
        },
        "page_locator_missing": {
            "enabled": True, "severity": "low", "min_ratio": 0.5,
        },
        "parse_failed": {
            "enabled": True, "severity": "high",
        },
    },
}

_RULE_ALLOWED_KEYS: dict[str, set[str]] = {
    "empty_chunk": {"enabled", "severity", "min_chunk_chars"},
    "chapter_missing": {"enabled", "severity", "min_chapters"},
    "chapter_attribution_low": {"enabled", "severity", "min_attribution_ratio"},
    "parse_warning": {"enabled", "severity", "ignore_patterns"},
    "ocr_unavailable": {"enabled", "severity"},
    "ocr_low_confidence": {
        "enabled", "severity", "min_confidence", "max_low_confidence_ratio", "min_blocks",
    },
    "page_locator_missing": {"enabled", "severity", "min_ratio"},
    "parse_failed": {"enabled", "severity"},
}

_INT_RANGES = {
    "min_chunk_chars": (0, 10000),
    "min_chapters": (0, 1000),
    "min_blocks": (0, 100000),
}
_FLOAT_RANGES = {
    "min_attribution_ratio": (0.0, 1.0),
    "min_confidence": (0.0, 1.0),
    "max_low_confidence_ratio": (0.0, 1.0),
    "min_ratio": (0.0, 1.0),
}

_RUN_COLUMNS = (
    "id, tenant_id, scene_id, status, job_id, triggered_by, rules_snapshot, stats, "
    "error_code, error_message, started_at, finished_at, created_at, updated_at"
)
_ISSUE_COLUMNS = (
    "id, tenant_id, scene_id, run_id, asset_id, document_id, document_version_id, issue_type, "
    "fingerprint, severity, status, title, detail, evidence, rule_id, created_by, created_at, "
    "updated_at, resolved_by, resolved_at, resolution_note"
)

_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tenant_id(db: Any = None) -> str:
    tenant = getattr(db, "tenant_id", None) if db is not None else None
    return str(tenant or "default")


def _normalize_rule(rule_key: str, raw: Any, base: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", f"规则 {rule_key} 必须为对象", 422)
    unknown = set(raw) - _RULE_ALLOWED_KEYS.get(rule_key, set())
    if unknown:
        raise O5Error(
            "KNOWLEDGE_QUALITY_CONFIG_INVALID",
            f"规则 {rule_key} 含未知字段: {', '.join(sorted(unknown))}",
            422,
        )
    out = dict(base)
    if "enabled" in raw:
        if not isinstance(raw["enabled"], bool):
            raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", f"规则 {rule_key}.enabled 必须为布尔值", 422)
        out["enabled"] = raw["enabled"]
    if "severity" in raw:
        severity = str(raw["severity"] or "").strip().lower()
        if severity not in SEVERITIES:
            raise O5Error(
                "KNOWLEDGE_QUALITY_CONFIG_INVALID",
                f"规则 {rule_key}.severity 仅支持 {'/'.join(SEVERITIES)}",
                422,
            )
        out["severity"] = severity
    for key, value in raw.items():
        if key in ("enabled", "severity"):
            continue
        if key in _INT_RANGES:
            low, high = _INT_RANGES[key]
            if isinstance(value, bool):
                raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", f"规则 {rule_key}.{key} 必须为整数", 422)
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", f"规则 {rule_key}.{key} 必须为整数", 422) from exc
            if not low <= number <= high:
                raise O5Error(
                    "KNOWLEDGE_QUALITY_CONFIG_INVALID",
                    f"规则 {rule_key}.{key} 范围 {low}-{high}",
                    422,
                )
            out[key] = number
        elif key in _FLOAT_RANGES:
            low, high = _FLOAT_RANGES[key]
            if isinstance(value, bool):
                raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", f"规则 {rule_key}.{key} 必须为数字", 422)
            try:
                number = round(float(value), 6)
            except (TypeError, ValueError) as exc:
                raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", f"规则 {rule_key}.{key} 必须为数字", 422) from exc
            if not low <= number <= high:
                raise O5Error(
                    "KNOWLEDGE_QUALITY_CONFIG_INVALID",
                    f"规则 {rule_key}.{key} 范围 {low}-{high}",
                    422,
                )
            out[key] = number
        elif key == "ignore_patterns":
            if not isinstance(value, list):
                raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", f"规则 {rule_key}.ignore_patterns 必须为数组", 422)
            patterns: list[str] = []
            for item in value:
                if isinstance(item, (dict, list)):
                    raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", "ignore_patterns 元素必须为字符串", 422)
                text = str(item or "").strip()[:200]
                if text and text not in patterns:
                    patterns.append(text)
            if len(patterns) > 100:
                raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", "ignore_patterns 项数不能超过 100", 422)
            out[key] = patterns
    return out


def _normalize_settings(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {"enabled": bool(data.get("enabled", DEFAULTS["enabled"]))}
    rules_raw = data.get("rules") if isinstance(data.get("rules"), dict) else {}
    rules: dict[str, Any] = {}
    for rule_key, default_rule in DEFAULTS["rules"].items():
        rules[rule_key] = _normalize_rule(rule_key, rules_raw.get(rule_key) or {}, default_rule)
    out["rules"] = rules
    if isinstance(data.get("_meta"), dict):
        out["meta"] = dict(data["_meta"])
    return out


def _read_stored(db: Any) -> dict[str, Any]:
    try:
        rows = db.query(
            "SELECT value FROM system_setting WHERE tenant_id = ? AND key = ?",
            (_tenant_id(db), SETTING_KEY),
        )
        if rows and rows[0] and rows[0][0]:
            parsed = json.loads(rows[0][0])
            if isinstance(parsed, dict):
                return parsed
    except Exception:  # noqa: BLE001 - 表未初始化/DB 不可用时按默认值
        pass
    return {}


def get_quality_settings(db: Any = None) -> dict[str, Any]:
    stored = _read_stored(db)
    try:
        return _normalize_settings(stored)
    except O5Error:
        # 历史脏配置降级为默认，避免影响质检任务执行
        return _normalize_settings({})


def save_quality_settings(
    db: Any, patch: dict[str, Any], *, actor: str = "", reason: str = "",
) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", "质量规则配置必须为对象", 422)
    unknown = set(patch) - {"enabled", "rules"}
    if unknown:
        raise O5Error(
            "KNOWLEDGE_QUALITY_CONFIG_INVALID",
            f"未知配置字段: {', '.join(sorted(unknown))}",
            422,
        )
    current = get_quality_settings(db)
    merged_rules: dict[str, Any] = {
        key: dict(value) for key, value in (current.get("rules") or {}).items()
    }
    if "rules" in patch and patch.get("rules") is not None:
        if not isinstance(patch["rules"], dict):
            raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", "rules 必须为对象", 422)
        unknown_rules = set(patch["rules"]) - set(DEFAULTS["rules"])
        if unknown_rules:
            raise O5Error(
                "KNOWLEDGE_QUALITY_CONFIG_INVALID",
                f"未知质量规则: {', '.join(sorted(unknown_rules))}",
                422,
            )
        for rule_key, rule_patch in patch["rules"].items():
            if rule_patch is None:
                continue
            merged_rules[rule_key] = _normalize_rule(
                rule_key, {**merged_rules.get(rule_key, {}), **rule_patch}
                if isinstance(rule_patch, dict) else rule_patch,
                DEFAULTS["rules"][rule_key],
            )
    enabled = current.get("enabled", True)
    if "enabled" in patch:
        if not isinstance(patch["enabled"], bool):
            raise O5Error("KNOWLEDGE_QUALITY_CONFIG_INVALID", "enabled 必须为布尔值", 422)
        enabled = patch["enabled"]
    stored = {
        "enabled": enabled,
        "rules": merged_rules,
        "_meta": {
            "updated_by": actor,
            "updated_reason": str(reason or ""),
            "updated_at": _now(),
        },
    }
    with _lock:
        db.execute(
            "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(tenant_id, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (_tenant_id(db), SETTING_KEY, json.dumps(stored, ensure_ascii=False), _now()),
        )
    return get_quality_settings(db)


# ---------------------------------------------------------------- 行转换
def _run_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        rid, _tid, scene_id, status, job_id, triggered_by, rules_snapshot, stats,
        error_code, error_message, started_at, finished_at, created_at, updated_at,
    ) = row
    return {
        "id": str(rid),
        "scene_id": str(scene_id),
        "status": str(status or "queued"),
        "job_id": str(job_id or ""),
        "triggered_by": str(triggered_by or ""),
        "rules_snapshot": loads(rules_snapshot, {}),
        "stats": loads(stats, {}),
        "error_code": str(error_code or ""),
        "error_message": str(error_message or ""),
        "started_at": iso_value(started_at),
        "finished_at": iso_value(finished_at),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
    }


def _issue_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        iid, _tid, scene_id, run_id, asset_id, document_id, document_version_id, issue_type,
        fingerprint, severity, status, title, detail, evidence, rule_id, created_by, created_at,
        updated_at, resolved_by, resolved_at, resolution_note,
    ) = row
    return {
        "id": str(iid),
        "scene_id": str(scene_id),
        "run_id": str(run_id or ""),
        "asset_id": str(asset_id or ""),
        "document_id": str(document_id or ""),
        "document_version_id": str(document_version_id or ""),
        "issue_type": str(issue_type),
        "fingerprint": str(fingerprint),
        "severity": str(severity or "medium"),
        "status": str(status or "open"),
        "title": str(title or ""),
        "detail": str(detail or ""),
        "evidence": loads(evidence, {}),
        "rule_id": str(rule_id or ""),
        "created_by": str(created_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
        "resolved_by": str(resolved_by or ""),
        "resolved_at": iso_value(resolved_at),
        "resolution_note": str(resolution_note or ""),
    }


def _require_issue(db: Any, tenant_id: str, scene_id: str, issue_id: str) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_ISSUE_COLUMNS} FROM knowledge_quality_issue "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (issue_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_QUALITY_ISSUE_NOT_FOUND", "质量问题不存在", 404)
    return _issue_dict(rows[0])


# ---------------------------------------------------------------- 质检任务
def create_quality_run(
    db: Any, tenant_id: str, scene_id: str, actor: str,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    settings = get_quality_settings(db)
    run_id = new_id()
    now = _now()
    snapshot = {"enabled": settings.get("enabled", True), "rules": settings.get("rules") or {}}
    with db.transaction():
        db.execute(
            "INSERT INTO knowledge_quality_run "
            "(id, tenant_id, scene_id, status, job_id, triggered_by, rules_snapshot, stats, "
            "created_at, updated_at) VALUES (?,?,?,'queued','',?,?,'{}',?,?)",
            (run_id, tenant_id, scene_id, actor[:128], dumps(snapshot), now, now),
        )
    from cangqing_product import background_jobs as jobs

    job = jobs.enqueue_job(
        tenant_id, JOB_TYPE, run_id,
        {"tenant_id": tenant_id, "scene_id": scene_id, "run_id": run_id},
        db=db,
    )
    db.execute(
        "UPDATE knowledge_quality_run SET job_id = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
        (str(job.get("job_id") or ""), _now(), run_id, tenant_id),
    )
    return get_quality_run(db, tenant_id, scene_id, run_id)


def get_quality_run(db: Any, tenant_id: str, scene_id: str, run_id: str) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_RUN_COLUMNS} FROM knowledge_quality_run "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (run_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_QUALITY_RUN_NOT_FOUND", "质检任务不存在", 404)
    return _run_dict(rows[0])


def list_quality_runs(
    db: Any, tenant_id: str, scene_id: str, *, status: str = "", limit: Any = 20, offset: Any = 0,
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
    if status:
        where.append("status = ?")
        params.append(status)
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_quality_run WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_RUN_COLUMNS} FROM knowledge_quality_run WHERE {clause} "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    items = [_run_dict(r) for r in rows]
    return items, {
        "limit": size, "offset": off, "total": total,
        "has_more": off + len(items) < total, "next_cursor": None,
    }


def _warning_matches_ignore(warning: str, patterns: list[str]) -> bool:
    for pattern in patterns:
        if not pattern:
            continue
        if warning == pattern or warning.startswith(pattern):
            return True
    return False


def _chunk_has_locator(locator: str, meta: dict[str, Any]) -> bool:
    if str(locator or "").strip():
        return True
    if not isinstance(meta, dict):
        return False
    if str(meta.get("locator") or "").strip():
        return True
    source = meta.get("_source") if isinstance(meta.get("_source"), dict) else {}
    for key in ("page_start", "page_end"):
        if source.get(key):
            return True
    for key in ("page_number", "page_start", "page_end"):
        if meta.get(key):
            return True
    return False


def _detect_issues(
    db: Any, tenant_id: str, scene_id: str, doc: dict[str, Any], settings: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """执行单个文档当前版本的质量检查，返回 (问题列表, 文档统计)。"""
    rules = settings.get("rules") or {}
    document_id = doc["id"]
    issue_list: list[dict[str, Any]] = []

    def add_rule_issue(rule_key: str, detail: str, evidence: dict[str, Any]) -> None:
        rule = rules.get(rule_key) or {}
        if not rule.get("enabled", True):
            return
        label = ISSUE_LABELS.get(rule_key, rule_key)
        issue_list.append({
            "issue_type": rule_key,
            "rule_id": rule_key,
            "severity": str(rule.get("severity") or "medium"),
            "title": label,
            "detail": detail[:1000],
            "evidence": evidence,
        })

    version_id = str(doc.get("current_version_id") or "")
    version: dict[str, Any] | None = None
    source_info: dict[str, Any] = {}
    if version_id:
        vrows = db.query(
            "SELECT id, status, source_info, parser_name, file_name FROM knowledge_document_version "
            "WHERE id = ? AND tenant_id = ? AND document_id = ?",
            (version_id, tenant_id, document_id),
        )
        if vrows:
            version = {
                "id": str(vrows[0][0]),
                "status": str(vrows[0][1] or ""),
                "source_info": loads(vrows[0][2], {}),
                "parser_name": str(vrows[0][3] or ""),
                "file_name": str(vrows[0][4] or ""),
            }
            source_info = version["source_info"]
    doc_status = str(doc.get("status") or "")
    if doc_status == "failed" or version is None or version.get("status") != "ready":
        add_rule_issue(
            "parse_failed",
            f"文档状态={doc_status or '未知'}，版本状态={(version or {}).get('status') or '缺失'}",
            {"document_status": doc_status, "version_status": (version or {}).get("status") or "",
             "has_version": bool(version)},
        )
    if version is None:
        return issue_list, {"chunk_count": 0, "chapter_count": 0, "warning_count": 0}

    chunks = db.query(
        "SELECT id, chunk_no, kind, heading_path, locator, text, metadata "
        "FROM knowledge_scene_chunk WHERE tenant_id = ? AND scene_id = ? "
        "AND document_id = ? AND document_version_id = ? ORDER BY chunk_no ASC",
        (tenant_id, scene_id, document_id, version_id),
    )
    chunk_total = len(chunks)
    chapter_count = int(db.query(
        "SELECT COUNT(*) FROM knowledge_document_chapter "
        "WHERE tenant_id = ? AND scene_id = ? AND document_id = ? AND document_version_id = ?",
        (tenant_id, scene_id, document_id, version_id),
    )[0][0] or 0)
    warnings = list(dict.fromkeys([
        str(w) for w in (source_info.get("warnings") or []) if str(w)
    ]))
    structured_doc = None
    try:
        structured_doc = standards_mod._load_structured_for_version(source_info)  # noqa: SLF001
    except Exception:  # noqa: BLE001
        structured_doc = None
    if structured_doc is not None:
        warnings = list(dict.fromkeys([*warnings, *[str(w) for w in (structured_doc.warnings or [])]]))

    # 空切片
    if chunks:
        min_chars = int((rules.get("empty_chunk") or {}).get("min_chunk_chars", 1))
        empty_chunks = [
            {"chunk_id": str(c[0]), "chunk_no": int(c[1] or 0), "length": len(str(c[5] or "").strip())}
            for c in chunks if len(str(c[5] or "").strip()) < min_chars
        ]
        if empty_chunks:
            add_rule_issue(
                "empty_chunk",
                f"共 {len(empty_chunks)} 个切片内容长度小于阈值 {min_chars}",
                {"count": len(empty_chunks), "min_chunk_chars": min_chars,
                 "chunks": empty_chunks[:20]},
            )
    # 章节缺失 / 章节归属比例
    min_chapters = int((rules.get("chapter_missing") or {}).get("min_chapters", 1))
    if chapter_count < min_chapters:
        add_rule_issue(
            "chapter_missing",
            f"物化章节数 {chapter_count} 小于阈值 {min_chapters}",
            {"chapter_count": chapter_count, "min_chapters": min_chapters},
        )
    if chunks:
        min_ratio = float((rules.get("chapter_attribution_low") or {}).get("min_attribution_ratio", 0.5))
        attributed = sum(1 for c in chunks if str(c[3] or "").strip())
        ratio = round(attributed / chunk_total, 4) if chunk_total else 0.0
        if ratio < min_ratio:
            add_rule_issue(
                "chapter_attribution_low",
                f"章节归属切片占比 {ratio:.2%} 低于阈值 {min_ratio:.2%}",
                {"attributed_chunks": attributed, "chunk_count": chunk_total,
                 "ratio": ratio, "min_attribution_ratio": min_ratio},
            )
    # 解析告警
    ignore_patterns = [str(p) for p in ((rules.get("parse_warning") or {}).get("ignore_patterns") or [])]
    effective_warnings = [w for w in warnings if not _warning_matches_ignore(w, ignore_patterns)]
    if effective_warnings:
        add_rule_issue(
            "parse_warning",
            f"解析告警: {', '.join(effective_warnings[:5])}",
            {"warnings": effective_warnings[:30], "ignored_patterns": ignore_patterns},
        )
    # OCR 不可用
    ocr_warn = [
        w for w in effective_warnings
        if w.startswith("ocr_unavailable") or w.startswith("ocr_failed_pages")
        or w.startswith("docx_image_ocr_failed") or "ocr_unavailable" in w
    ]
    if ocr_warn:
        add_rule_issue(
            "ocr_unavailable",
            f"OCR 相关告警: {', '.join(ocr_warn[:5])}",
            {"warnings": ocr_warn[:20]},
        )
    # OCR 低置信
    if structured_doc is not None:
        ocr_rule = rules.get("ocr_low_confidence") or {}
        min_conf = float(ocr_rule.get("min_confidence", 0.6))
        max_ratio = float(ocr_rule.get("max_low_confidence_ratio", 0.3))
        min_blocks = int(ocr_rule.get("min_blocks", 1))
        confs = [
            float(b.confidence) for b in (structured_doc.blocks or [])
            if b.confidence is not None
        ]
        if len(confs) >= max(1, min_blocks) and confs:
            low_count = sum(1 for c in confs if c < min_conf)
            ratio = round(low_count / len(confs), 4)
            if ratio > max_ratio:
                add_rule_issue(
                    "ocr_low_confidence",
                    f"低置信块占比 {ratio:.2%} 超过阈值 {max_ratio:.2%}（置信阈值 {min_conf}）",
                    {"blocks_with_confidence": len(confs), "low_confidence_blocks": low_count,
                     "ratio": ratio, "max_low_confidence_ratio": max_ratio, "min_confidence": min_conf},
                )
    # 页码/定位缺失
    if chunks:
        page_rule = rules.get("page_locator_missing") or {}
        min_locator_ratio = float(page_rule.get("min_ratio", 0.5))
        with_locator = 0
        for c in chunks:
            meta = loads(c[6], {})
            if _chunk_has_locator(str(c[4] or ""), meta if isinstance(meta, dict) else {}):
                with_locator += 1
        ratio = round(with_locator / chunk_total, 4) if chunk_total else 0.0
        if ratio < min_locator_ratio:
            add_rule_issue(
                "page_locator_missing",
                f"带页码/定位信息的切片占比 {ratio:.2%} 低于阈值 {min_locator_ratio:.2%}",
                {"chunks_with_locator": with_locator, "chunk_count": chunk_total,
                 "ratio": ratio, "min_ratio": min_locator_ratio},
            )
    return issue_list, {
        "chunk_count": chunk_total,
        "chapter_count": chapter_count,
        "warning_count": len(effective_warnings),
    }


def _insert_issue_review(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, issue_id: str,
    *, action: str, status: str, reviewer: str, reason: str,
    before: dict[str, Any], after: dict[str, Any], now: str,
) -> None:
    if not asset_id:
        return
    try:
        db.execute(
            "INSERT INTO knowledge_asset_review "
            "(id, tenant_id, scene_id, asset_id, asset_type, review_type, action, status, reviewer, "
            "reason, before_json, after_json, ref_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_id(), tenant_id, scene_id, asset_id, "document", "quality_issue", action,
                status, reviewer[:128], (reason or "")[:500], dumps(before), dumps(after),
                issue_id, now,
            ),
        )
    except Exception:  # noqa: BLE001 - 审核留痕失败不阻断问题更新
        logger.warning("质量问题审核记录写入失败 issue=%s", issue_id, exc_info=True)


def process_quality_run(db: Any, tenant_id: str, run_id: str) -> dict[str, Any]:
    started_perf = time.perf_counter()
    rows = db.query(
        f"SELECT {_RUN_COLUMNS} FROM knowledge_quality_run WHERE id = ? AND tenant_id = ?",
        (run_id, tenant_id),
    )
    if not rows:
        return {"status": "missing"}
    run_row = rows[0]
    scene_id = str(run_row[2] or "")
    if str(run_row[3] or "") == "succeeded":
        return {"status": "succeeded", "skipped": True, "run_id": run_id}
    now = _now()
    db.execute(
        "UPDATE knowledge_quality_run SET status = 'running', started_at = COALESCE(started_at, ?), "
        "updated_at = ? WHERE id = ? AND tenant_id = ?",
        (now, now, run_id, tenant_id),
    )
    try:
        require_scene(db, tenant_id, scene_id)
        settings = _normalize_settings(loads(run_row[6], {}))
        if not settings.get("enabled", True):
            stats = {"documents_checked": 0, "skipped": True, "reason": "quality_disabled"}
            finished = _now()
            db.execute(
                "UPDATE knowledge_quality_run SET status = 'succeeded', stats = ?, "
                "finished_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
                (dumps(stats), finished, finished, run_id, tenant_id),
            )
            return {"status": "succeeded", "run_id": run_id, "stats": stats}
        docs_rows = db.query(
            "SELECT id, asset_id, knowledge_base_id, file_name, status, current_version_id, metadata "
            "FROM knowledge_scene_document WHERE tenant_id = ? AND scene_id = ? AND deleted_at IS NULL "
            "ORDER BY created_at ASC, id ASC",
            (tenant_id, scene_id),
        )
        existing_rows = db.query(
            f"SELECT {_ISSUE_COLUMNS} FROM knowledge_quality_issue "
            "WHERE tenant_id = ? AND scene_id = ?",
            (tenant_id, scene_id),
        )
        existing_by_fp: dict[str, dict[str, Any]] = {}
        for er in existing_rows:
            item = _issue_dict(er)
            existing_by_fp[item["fingerprint"]] = item
        actor = str(run_row[5] or "system")
        stats: dict[str, Any] = {
            "documents_checked": 0,
            "documents_with_issues": 0,
            "issues_detected": 0,
            "issues_new": 0,
            "issues_updated": 0,
            "issues_reopened": 0,
            "issues_auto_resolved": 0,
            "issues_by_type": {},
            "issues_by_severity": {},
        }
        for doc_row in docs_rows:
            doc = {
                "id": str(doc_row[0]),
                "asset_id": str(doc_row[1] or ""),
                "knowledge_base_id": str(doc_row[2] or ""),
                "file_name": str(doc_row[3] or ""),
                "status": str(doc_row[4] or ""),
                "current_version_id": str(doc_row[5] or ""),
                "metadata": loads(doc_row[6], {}),
            }
            if not doc["asset_id"]:
                try:
                    asset = assets_mod.sync_document_asset(db, tenant_id, scene_id, doc["id"], actor="system")
                    if asset:
                        doc["asset_id"] = str(asset.get("id") or "")
                except Exception:  # noqa: BLE001
                    pass
            stats["documents_checked"] += 1
            detected, _doc_stats = _detect_issues(db, tenant_id, scene_id, doc, settings)
            detected_fps: set[str] = set()
            if detected:
                stats["documents_with_issues"] += 1
            for issue in detected:
                fingerprint = f"{doc['id']}:{issue['issue_type']}"
                detected_fps.add(fingerprint)
                stats["issues_detected"] += 1
                stats["issues_by_type"][issue["issue_type"]] = stats["issues_by_type"].get(issue["issue_type"], 0) + 1
                stats["issues_by_severity"][issue["severity"]] = stats["issues_by_severity"].get(issue["severity"], 0) + 1
                existing = existing_by_fp.get(fingerprint)
                if existing:
                    status_value = existing["status"]
                    reopened = False
                    if status_value in ("resolved", "verified", "ignored"):
                        status_value = "open"
                        reopened = True
                        db.execute(
                            "UPDATE knowledge_quality_issue SET run_id = ?, asset_id = ?, "
                            "document_version_id = ?, severity = ?, title = ?, detail = ?, evidence = ?, "
                            "rule_id = ?, status = 'open', resolved_by = '', resolved_at = NULL, "
                            "resolution_note = '', updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                            (
                                run_id, doc["asset_id"], doc["current_version_id"], issue["severity"],
                                issue["title"], issue["detail"], dumps(issue["evidence"]),
                                issue["rule_id"], now, existing["id"], tenant_id, scene_id,
                            ),
                        )
                        stats["issues_reopened"] += 1
                        _insert_issue_review(
                            db, tenant_id, scene_id, doc["asset_id"], existing["id"],
                            action="quality_reopen", status="open", reviewer="system:quality_check",
                            reason="质检复检再次检出该问题，自动重新打开",
                            before={"status": existing["status"]}, after={"status": "open"},
                            now=now,
                        )
                        existing["status"] = "open"
                    else:
                        db.execute(
                            "UPDATE knowledge_quality_issue SET run_id = ?, asset_id = ?, "
                            "document_version_id = ?, severity = ?, title = ?, detail = ?, evidence = ?, "
                            "rule_id = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                            (
                                run_id, doc["asset_id"], doc["current_version_id"], issue["severity"],
                                issue["title"], issue["detail"], dumps(issue["evidence"]),
                                issue["rule_id"], now, existing["id"], tenant_id, scene_id,
                            ),
                        )
                    existing["severity"] = issue["severity"]
                    stats["issues_updated"] += 1
                    _ = reopened
                else:
                    issue_id = new_id()
                    db.execute(
                        "INSERT INTO knowledge_quality_issue "
                        "(id, tenant_id, scene_id, run_id, asset_id, document_id, document_version_id, "
                        "issue_type, fingerprint, severity, status, title, detail, evidence, rule_id, "
                        "created_by, created_at, updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,'open',?,?,?,?,?,?,?)",
                        (
                            issue_id, tenant_id, scene_id, run_id, doc["asset_id"], doc["id"],
                            doc["current_version_id"], issue["issue_type"], fingerprint,
                            issue["severity"], issue["title"], issue["detail"],
                            dumps(issue["evidence"]), issue["rule_id"], actor[:128], now, now,
                        ),
                    )
                    existing_by_fp[fingerprint] = {
                        "id": issue_id, "fingerprint": fingerprint, "status": "open",
                        "document_id": doc["id"], "asset_id": doc["asset_id"],
                    }
                    stats["issues_new"] += 1
            # 复检未再出现的历史问题自动标记为已解决（系统复核）
            for fp, item in existing_by_fp.items():
                if item.get("document_id") != doc["id"] or fp in detected_fps:
                    continue
                if item.get("status") in ISSUE_ACTIVE_STATUSES:
                    db.execute(
                        "UPDATE knowledge_quality_issue SET status = 'resolved', "
                        "resolved_by = 'system:quality_recheck', resolved_at = ?, "
                        "resolution_note = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                        (now, "复检未再检测到该问题（系统自动复核）", now, item["id"], tenant_id, scene_id),
                    )
                    item["status"] = "resolved"
                    stats["issues_auto_resolved"] += 1
                    _insert_issue_review(
                        db, tenant_id, scene_id, str(item.get("asset_id") or ""), str(item["id"]),
                        action="quality_auto_resolve", status="resolved",
                        reviewer="system:quality_recheck", reason="复检未再检测到该问题",
                        before={}, after={"status": "resolved"}, now=now,
                    )
        stats["duration_ms"] = int((time.perf_counter() - started_perf) * 1000)
        finished = _now()
        db.execute(
            "UPDATE knowledge_quality_run SET status = 'succeeded', stats = ?, error_code = '', "
            "error_message = '', finished_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
            (dumps(stats), finished, finished, run_id, tenant_id),
        )
        return {"status": "succeeded", "run_id": run_id, "stats": stats}
    except Exception as exc:  # noqa: BLE001
        finished = _now()
        db.execute(
            "UPDATE knowledge_quality_run SET status = 'failed', error_code = ?, error_message = ?, "
            "finished_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
            ("KNOWLEDGE_QUALITY_CHECK_FAILED", str(exc)[:500], finished, finished, run_id, tenant_id),
        )
        raise


def _handle_quality_check(payload: dict[str, Any]) -> None:
    tenant_id = str(payload.get("tenant_id") or "default")
    run_id = str(payload.get("run_id") or "")
    if not run_id:
        return
    from cangqing_product.runtime.storage.db import Database

    db = Database(tenant_id=tenant_id)
    try:
        process_quality_run(db, tenant_id, run_id)
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


HANDLERS = {JOB_TYPE: _handle_quality_check}


# ---------------------------------------------------------------- 问题查询/处置
def list_quality_issues(
    db: Any, tenant_id: str, scene_id: str, *,
    status: str = "", issue_type: str = "", severity: str = "",
    document_id: str = "", q: str = "", limit: Any = 20, offset: Any = 0,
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
    if status:
        if status not in ISSUE_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知质量问题状态", 422)
        where.append("status = ?")
        params.append(status)
    if issue_type:
        where.append("issue_type = ?")
        params.append(issue_type)
    if severity:
        if severity not in SEVERITIES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知严重级别", 422)
        where.append("severity = ?")
        params.append(severity)
    if document_id:
        where.append("document_id = ?")
        params.append(document_id)
    kw = str(q or "").strip().lower()
    if kw:
        where.append("(LOWER(title) LIKE ? OR LOWER(detail) LIKE ?)")
        params.extend([f"%{kw}%", f"%{kw}%"])
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_quality_issue WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_ISSUE_COLUMNS} FROM knowledge_quality_issue WHERE {clause} "
        "ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, "
        "updated_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    items = [_issue_dict(r) for r in rows]
    return items, {
        "limit": size, "offset": off, "total": total,
        "has_more": off + len(items) < total, "next_cursor": None,
    }


def _issue_reviews(db: Any, tenant_id: str, scene_id: str, issue_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT id, asset_id, asset_type, review_type, action, status, reviewer, reason, "
        "before_json, after_json, created_at FROM knowledge_asset_review "
        "WHERE tenant_id = ? AND scene_id = ? AND ref_id = ? ORDER BY created_at DESC",
        (tenant_id, scene_id, issue_id),
    )
    return [
        {
            "id": str(r[0]), "asset_id": str(r[1] or ""), "asset_type": str(r[2] or ""),
            "review_type": str(r[3] or ""), "action": str(r[4] or ""),
            "status": str(r[5] or ""), "reviewer": str(r[6] or ""),
            "reason": str(r[7] or ""), "before": loads(r[8], {}), "after": loads(r[9], {}),
            "created_at": iso_value(r[10]),
        }
        for r in rows
    ]


def get_quality_issue(
    db: Any, tenant_id: str, scene_id: str, issue_id: str,
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    issue = _require_issue(db, tenant_id, scene_id, issue_id)
    issue["reviews"] = _issue_reviews(db, tenant_id, scene_id, issue_id)
    if issue.get("document_id"):
        rows = db.query(
            "SELECT id, knowledge_base_id, file_name, status, current_version_id "
            "FROM knowledge_scene_document WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (issue["document_id"], tenant_id, scene_id),
        )
        if rows:
            issue["document"] = {
                "id": str(rows[0][0]),
                "knowledge_base_id": str(rows[0][1]),
                "file_name": str(rows[0][2] or ""),
                "status": str(rows[0][3] or ""),
                "current_version_id": str(rows[0][4] or ""),
            }
    return issue


def dispose_quality_issue(
    db: Any, tenant_id: str, scene_id: str, issue_id: str, actor: str, body: dict[str, Any],
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    issue = _require_issue(db, tenant_id, scene_id, issue_id)
    action = str(body.get("action") or "").strip().lower()
    if action not in ISSUE_ACTIONS:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"action 仅支持 {'/'.join(ISSUE_ACTIONS)}",
            422,
        )
    reason = str(body.get("reason") or body.get("note") or "").strip()[:500]
    note = str(body.get("note") or body.get("comment") or reason).strip()[:1000]
    current = issue["status"]
    new_status = current
    clear_resolved = False
    require_note = action in ("resolve", "reject", "ignore")
    if require_note and not reason and not note:
        raise O5Error("KNOWLEDGE_QUALITY_NOTE_REQUIRED", "该处置动作需要填写说明", 422)
    if action == "start":
        if current != "open":
            raise O5Error("KNOWLEDGE_QUALITY_INVALID_STATE", "仅待处理问题可开始处置", 409)
        new_status = "in_progress"
    elif action == "resolve":
        if current not in ("open", "in_progress"):
            raise O5Error("KNOWLEDGE_QUALITY_INVALID_STATE", "仅待处理/处置中问题可标记已解决", 409)
        new_status = "resolved"
    elif action == "verify":
        if current != "resolved":
            raise O5Error("KNOWLEDGE_QUALITY_INVALID_STATE", "仅已解决问题可复核", 409)
        new_status = "verified"
    elif action == "reject":
        if current not in ("resolved", "verified"):
            raise O5Error("KNOWLEDGE_QUALITY_INVALID_STATE", "仅已解决/已复核问题可复核驳回", 409)
        new_status = "in_progress"
        clear_resolved = True
    elif action == "ignore":
        if current not in ("open", "in_progress"):
            raise O5Error("KNOWLEDGE_QUALITY_INVALID_STATE", "仅待处理/处置中问题可忽略", 409)
        new_status = "ignored"
    elif action == "reopen":
        if current not in ("resolved", "verified", "ignored"):
            raise O5Error("KNOWLEDGE_QUALITY_INVALID_STATE", "仅已关闭类问题可重新打开", 409)
        new_status = "open"
        clear_resolved = True
    now = _now()
    before = {"status": current, "resolution_note": issue["resolution_note"]}
    if clear_resolved:
        db.execute(
            "UPDATE knowledge_quality_issue SET status = ?, resolved_by = '', resolved_at = NULL, "
            "resolution_note = '', updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, now, issue_id, tenant_id, scene_id),
        )
    elif action in ("resolve", "ignore"):
        db.execute(
            "UPDATE knowledge_quality_issue SET status = ?, resolved_by = ?, resolved_at = ?, "
            "resolution_note = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, actor[:128], now, note[:1000], now, issue_id, tenant_id, scene_id),
        )
    elif action == "verify":
        db.execute(
            "UPDATE knowledge_quality_issue SET status = ?, resolution_note = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, (note or issue["resolution_note"])[:1000], now, issue_id, tenant_id, scene_id),
        )
    else:
        db.execute(
            "UPDATE knowledge_quality_issue SET status = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, now, issue_id, tenant_id, scene_id),
        )
    after = {"status": new_status, "action": action, "note": note}
    _insert_issue_review(
        db, tenant_id, scene_id, issue["asset_id"], issue_id,
        action=f"quality_{action}", status=new_status, reviewer=actor,
        reason=reason or note, before=before, after=after, now=now,
    )
    return get_quality_issue(db, tenant_id, scene_id, issue_id)


def quality_summary(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    settings = get_quality_settings(db)
    latest_rows = db.query(
        f"SELECT {_RUN_COLUMNS} FROM knowledge_quality_run "
        "WHERE tenant_id = ? AND scene_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
        (tenant_id, scene_id),
    )
    latest_run = _run_dict(latest_rows[0]) if latest_rows else None
    status_rows = db.query(
        "SELECT status, COUNT(*) FROM knowledge_quality_issue "
        "WHERE tenant_id = ? AND scene_id = ? GROUP BY status",
        (tenant_id, scene_id),
    )
    by_status = {str(r[0]): int(r[1] or 0) for r in status_rows}
    type_rows = db.query(
        "SELECT issue_type, COUNT(*) FROM knowledge_quality_issue "
        "WHERE tenant_id = ? AND scene_id = ? GROUP BY issue_type",
        (tenant_id, scene_id),
    )
    by_type = {str(r[0]): int(r[1] or 0) for r in type_rows}
    severity_rows = db.query(
        "SELECT severity, COUNT(*) FROM knowledge_quality_issue "
        "WHERE tenant_id = ? AND scene_id = ? GROUP BY severity",
        (tenant_id, scene_id),
    )
    by_severity = {str(r[0]): int(r[1] or 0) for r in severity_rows}
    open_active = sum(by_status.get(s, 0) for s in ISSUE_ACTIVE_STATUSES)
    docs_total = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_document WHERE tenant_id = ? AND scene_id = ? "
        "AND deleted_at IS NULL",
        (tenant_id, scene_id),
    )[0][0] or 0)
    run_count = int(db.query(
        "SELECT COUNT(*) FROM knowledge_quality_run WHERE tenant_id = ? AND scene_id = ?",
        (tenant_id, scene_id),
    )[0][0] or 0)
    return {
        "scene_id": scene_id,
        "config": settings,
        "documents_total": docs_total,
        "run_count": run_count,
        "latest_run": latest_run,
        "has_runs": run_count > 0,
        "issues": {
            "total": sum(by_status.values()),
            "active": open_active,
            "by_status": by_status,
            "by_type": by_type,
            "by_severity": by_severity,
        },
        "has_issues": bool(by_status),
    }


__all__ = [
    "DEFAULTS",
    "HANDLERS",
    "ISSUE_ACTIONS",
    "ISSUE_LABELS",
    "ISSUE_STATUSES",
    "JOB_TYPE",
    "SETTING_KEY",
    "SEVERITIES",
    "create_quality_run",
    "dispose_quality_issue",
    "get_quality_issue",
    "get_quality_run",
    "get_quality_settings",
    "list_quality_issues",
    "list_quality_runs",
    "process_quality_run",
    "quality_summary",
    "save_quality_settings",
]
