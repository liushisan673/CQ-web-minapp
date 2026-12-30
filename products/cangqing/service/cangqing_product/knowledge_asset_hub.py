"""O5 WP17 统一智能体资产调用：统一检索/读取、授权检查、调用监控与带图 Word 组合导出。

- 统一入口按 Agent 活动场景绑定（``knowledge_scene_agent_binding``）+ ``retrieval_profile.asset_auth``
  校验资产类型与可选 ID 白名单；未绑定/未授权/未发布/跨场景资产不返回且不隐式回退；
- 支持文档、标准、图片、试题、试卷、知识点/图谱（graph）统一来源结构；
- 调用监控写 ``knowledge_asset_call_log``（命中/拒绝/耗时/来源摘要，不记录密钥/全文）；
- 组合导出复用项目工作区 ChangeService（待审查变更/回收站机制），Word 内嵌真实图片字节
  （校验图片授权与发布状态），PDF 当前未支持返回明确 501「暂未开通」。
"""

from __future__ import annotations

import io
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from cangqing_product.knowledge_scenes import (
    O5Error,
    dumps,
    iso_value,
    loads,
    require_scene,
)

logger = logging.getLogger("cangqing_product.knowledge_asset_hub")

ASSET_KINDS = (
    "document", "standard", "image", "question", "exam_paper", "knowledge_point", "graph",
)
SUPPORTED_EXPORT_FORMATS = ("docx",)
DEFAULT_ASSET_TYPES = ["document"]
ALLOWLIST_KEYS = {
    "image": "image_ids",
    "question": "question_ids",
    "exam_paper": "paper_ids",
    "standard": "standard_ids",
    "document": "document_ids",
    "knowledge_point": "knowledge_point_ids",
    "graph": "knowledge_point_ids",
}
_AUTH_LIST_KEYS = (
    "image_ids", "paper_ids", "question_ids", "standard_ids", "document_ids", "knowledge_point_ids",
)
_CALL_COLUMNS = (
    "id, tenant_id, scene_id, employee_id, user_id, session_id, tool, action, kind, asset_id, "
    "query, status, error_code, hit_count, denied_count, duration_ms, sources, created_at"
)
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

EVAL_CONFIG_SETTING_KEY = "knowledge_asset_eval_config"
DEFAULT_EVAL_CONFIG: dict[str, Any] = {
    "window_days": 7,
    "min_calls_for_eval": 5,
    "denial_rate_warning": 0.2,
    "error_rate_warning": 0.05,
    "avg_duration_warning_ms": 2000,
    "p95_duration_warning_ms": 5000,
    "note": "评估仅基于真实调用日志计算；样本不足返回 insufficient_data，不伪造评分或结论。",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tenant_id(db: Any = None) -> str:
    tenant = getattr(db, "tenant_id", None) if db is not None else None
    return str(tenant or "default")


# ================================================================ 授权配置
def normalize_asset_auth(raw: Any, *, strict: bool = False) -> dict[str, Any]:
    """规范化绑定上的资产授权（retrieval_profile.asset_auth）。"""
    data = raw if isinstance(raw, dict) else {}
    allowed_keys = {
        "types", "asset_types", "export_enabled", "prompt_template", *_AUTH_LIST_KEYS,
    }
    if strict:
        unknown = set(data) - allowed_keys
        if unknown:
            raise O5Error(
                "ASSET_AUTH_CONFIG_INVALID",
                f"未知资产授权字段: {', '.join(sorted(unknown))}", 422,
            )
    types_raw = data.get("types")
    if types_raw is None:
        types_raw = data.get("asset_types")
    if types_raw is None:
        types = list(DEFAULT_ASSET_TYPES)
    else:
        if isinstance(types_raw, str):
            types_raw = [part.strip() for part in types_raw.split(",") if part.strip()]
        if not isinstance(types_raw, (list, tuple)):
            if strict:
                raise O5Error("ASSET_AUTH_CONFIG_INVALID", "asset_auth.types 必须为数组", 422)
            types = list(DEFAULT_ASSET_TYPES)
        else:
            types = []
            for item in types_raw:
                value = str(item or "").strip()
                if not value:
                    continue
                if value not in ASSET_KINDS:
                    if strict:
                        raise O5Error(
                            "ASSET_AUTH_CONFIG_INVALID",
                            f"未知资产类型: {value}（支持 {'/'.join(ASSET_KINDS)}）", 422,
                        )
                    continue
                if value not in types:
                    types.append(value)
            if not types:
                if strict:
                    raise O5Error("ASSET_AUTH_CONFIG_INVALID", "asset_auth.types 至少保留一项", 422)
                types = list(DEFAULT_ASSET_TYPES)
    out: dict[str, Any] = {"types": types}
    for key in _AUTH_LIST_KEYS:
        raw_list = data.get(key)
        ids: list[str] = []
        if isinstance(raw_list, str):
            raw_list = [part.strip() for part in raw_list.split(",") if part.strip()]
        if isinstance(raw_list, (list, tuple)):
            for item in raw_list:
                if isinstance(item, (dict, list)):
                    if strict:
                        raise O5Error("ASSET_AUTH_CONFIG_INVALID", f"{key} 元素必须为字符串", 422)
                    continue
                text = str(item or "").strip()[:128]
                if text and text not in ids:
                    ids.append(text)
        elif raw_list is not None and strict:
            raise O5Error("ASSET_AUTH_CONFIG_INVALID", f"{key} 必须为数组", 422)
        if len(ids) > 500:
            if strict:
                raise O5Error("ASSET_AUTH_CONFIG_INVALID", f"{key} 项数不能超过 500", 422)
            ids = ids[:500]
        out[key] = ids
    export_enabled = data.get("export_enabled", True)
    if not isinstance(export_enabled, bool):
        if strict:
            raise O5Error("ASSET_AUTH_CONFIG_INVALID", "export_enabled 必须为布尔值", 422)
        export_enabled = True
    out["export_enabled"] = export_enabled
    return out


def binding_asset_auth(profile: Any) -> dict[str, Any]:
    profile_dict = profile if isinstance(profile, dict) else {}
    raw = profile_dict.get("asset_auth")
    if not isinstance(raw, dict):
        raw = {}
        if "asset_types" in profile_dict:
            raw = {"types": profile_dict.get("asset_types")}
    return normalize_asset_auth(raw, strict=False)


def resolve_asset_scopes(db: Any, tenant_id: str, employee_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT b.id, b.scene_id, b.retrieval_profile "
        "FROM knowledge_scene_agent_binding b "
        "JOIN knowledge_scene s ON s.id = b.scene_id AND s.tenant_id = b.tenant_id "
        "WHERE b.tenant_id = ? AND b.employee_id = ? AND b.status = 'active' "
        "AND s.status = 'active' ORDER BY b.created_at ASC, b.id ASC",
        (tenant_id, employee_id),
    )
    scopes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for binding_id, scene_id, raw_profile in rows:
        sid = str(scene_id)
        if sid in seen:
            continue
        seen.add(sid)
        scopes.append({
            "binding_id": str(binding_id),
            "scene_id": sid,
            "auth": binding_asset_auth(loads(raw_profile, {})),
        })
    return scopes


def _require_scopes(scopes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not scopes:
        raise O5Error(
            "ASSET_SCENE_NOT_BOUND",
            "Agent 未绑定任何启用的知识场景，无法调用统一资产能力（不隐式回退）",
            403,
        )
    return scopes


def _scopes_for_kind(scopes: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    _require_scopes(scopes)
    matched = [scope for scope in scopes if kind in scope["auth"]["types"]]
    if not matched:
        allowed = sorted({t for scope in scopes for t in scope["auth"]["types"]})
        raise O5Error(
            "ASSET_PERMISSION_DENIED",
            f"Agent 未授权访问资产类型：{kind}",
            403,
            {"kind": kind, "allowed_types": allowed},
        )
    return matched


def _allow_ids(scope: dict[str, Any], kind: str) -> set[str]:
    key = ALLOWLIST_KEYS.get(kind, "")
    if not key:
        return set()
    value = scope["auth"].get(key)
    return set(str(item) for item in value) if isinstance(value, list) else set()


# ================================================================ 调用监控
def _record_call(
    db: Any, tenant_id: str, *, scene_id: str = "", employee_id: str = "",
    user_id: str = "", session_id: str = "", tool: str = "", action: str = "",
    kind: str = "", asset_id: str = "", query: str = "", status: str = "ok",
    error_code: str = "", hit_count: int = 0, denied_count: int = 0,
    duration_ms: int = 0, sources: list[dict[str, Any]] | None = None,
) -> None:
    try:
        db.execute(
            "INSERT INTO knowledge_asset_call_log "
            "(id, tenant_id, scene_id, employee_id, user_id, session_id, tool, action, kind, "
            "asset_id, query, status, error_code, hit_count, denied_count, duration_ms, "
            "sources, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex, tenant_id, scene_id[:128], employee_id[:128],
                user_id[:128], session_id[:128], tool[:100], action[:32], kind[:32],
                asset_id[:128], query[:500], status[:32], error_code[:100],
                int(hit_count or 0), int(denied_count or 0), int(duration_ms or 0),
                dumps(sources or [])[:20000], _now(),
            ),
        )
    except Exception:  # noqa: BLE001 - 监控写入失败不阻断业务
        logger.warning("写入资产调用监控失败", exc_info=True)


def _call_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        cid, _tid, scene_id, employee_id, user_id, session_id, tool, action, kind, asset_id,
        query, status, error_code, hit_count, denied_count, duration_ms, sources, created_at,
    ) = row
    return {
        "id": str(cid),
        "scene_id": str(scene_id or ""),
        "employee_id": str(employee_id or ""),
        "user_id": str(user_id or ""),
        "session_id": str(session_id or ""),
        "tool": str(tool or ""),
        "action": str(action or ""),
        "kind": str(kind or ""),
        "asset_id": str(asset_id or ""),
        "query": str(query or ""),
        "status": str(status or ""),
        "error_code": str(error_code or ""),
        "hit_count": int(hit_count or 0),
        "denied_count": int(denied_count or 0),
        "duration_ms": int(duration_ms or 0),
        "sources": loads(sources, []),
        "created_at": iso_value(created_at),
    }


def list_call_logs(
    db: Any, tenant_id: str, *, scene_id: str = "", employee_id: str = "",
    status: str = "", tool: str = "", action: str = "", kind: str = "",
    limit: Any = 20, offset: Any = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if scene_id:
        require_scene(db, tenant_id, scene_id)
    try:
        size = max(1, min(int(limit or 20), 100))
    except (TypeError, ValueError):
        size = 20
    try:
        off = max(0, int(offset or 0))
    except (TypeError, ValueError):
        off = 0
    where = ["tenant_id = ?"]
    params: list[Any] = [tenant_id]
    for column, value in (
        ("scene_id", scene_id), ("employee_id", employee_id), ("status", status),
        ("tool", tool), ("action", action), ("kind", kind),
    ):
        if value:
            where.append(f"{column} = ?")
            params.append(str(value).strip())
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_asset_call_log WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_CALL_COLUMNS} FROM knowledge_asset_call_log WHERE {clause} "
        "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    items = [_call_dict(r) for r in rows]
    return items, {
        "limit": size, "offset": off, "total": total,
        "has_more": off + len(items) < total, "next_cursor": None,
    }


# ================================================================ 评估配置与调用质量
def _normalize_eval_config(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    default = DEFAULT_EVAL_CONFIG
    out: dict[str, Any] = {}
    for key, low, high in (
        ("window_days", 1, 90), ("min_calls_for_eval", 1, 100000),
        ("avg_duration_warning_ms", 1, 600000), ("p95_duration_warning_ms", 1, 600000),
    ):
        value = data.get(key, default[key])
        if isinstance(value, bool):
            value = default[key]
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = default[key]
        out[key] = max(low, min(number, high))
    for key in ("denial_rate_warning", "error_rate_warning"):
        value = data.get(key, default[key])
        if isinstance(value, bool):
            value = default[key]
        try:
            number = round(float(value), 4)
        except (TypeError, ValueError):
            number = default[key]
        out[key] = max(0.0, min(number, 1.0))
    out["note"] = str(data.get("note") or default["note"]).strip()[:500]
    if isinstance(data.get("_meta"), dict):
        out["meta"] = dict(data["_meta"])
    return out


def _read_eval_stored(db: Any) -> dict[str, Any]:
    try:
        rows = db.query(
            "SELECT value FROM system_setting WHERE tenant_id = ? AND key = ?",
            (_tenant_id(db), EVAL_CONFIG_SETTING_KEY),
        )
        if rows and rows[0] and rows[0][0]:
            parsed = json.loads(rows[0][0])
            if isinstance(parsed, dict):
                return parsed
    except Exception:  # noqa: BLE001
        pass
    return {}


def get_eval_config(db: Any = None) -> dict[str, Any]:
    try:
        return _normalize_eval_config(_read_eval_stored(db))
    except Exception:  # noqa: BLE001
        return _normalize_eval_config({})


def save_eval_config(
    db: Any, patch: dict[str, Any], *, actor: str = "", reason: str = "",
) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise O5Error("ASSET_EVAL_CONFIG_INVALID", "评估配置必须为对象", 422)
    allowed = set(DEFAULT_EVAL_CONFIG)
    unknown = set(patch) - allowed
    if unknown:
        raise O5Error(
            "ASSET_EVAL_CONFIG_INVALID", f"未知配置字段: {', '.join(sorted(unknown))}", 422,
        )
    current = get_eval_config(db)
    merged = {**current, **{k: v for k, v in patch.items() if k != "meta"}}
    for key, low, high in (
        ("window_days", 1, 90), ("min_calls_for_eval", 1, 100000),
        ("avg_duration_warning_ms", 1, 600000), ("p95_duration_warning_ms", 1, 600000),
    ):
        if key in patch:
            if isinstance(patch[key], bool):
                raise O5Error("ASSET_EVAL_CONFIG_INVALID", f"{key} 必须为整数", 422)
            try:
                number = int(patch[key])
            except (TypeError, ValueError) as exc:
                raise O5Error("ASSET_EVAL_CONFIG_INVALID", f"{key} 必须为整数", 422) from exc
            if not low <= number <= high:
                raise O5Error("ASSET_EVAL_CONFIG_INVALID", f"{key} 范围 {low}-{high}", 422)
            merged[key] = number
    for key in ("denial_rate_warning", "error_rate_warning"):
        if key in patch:
            if isinstance(patch[key], bool):
                raise O5Error("ASSET_EVAL_CONFIG_INVALID", f"{key} 必须为数字", 422)
            try:
                number = round(float(patch[key]), 4)
            except (TypeError, ValueError) as exc:
                raise O5Error("ASSET_EVAL_CONFIG_INVALID", f"{key} 必须为数字", 422) from exc
            if not 0 <= number <= 1:
                raise O5Error("ASSET_EVAL_CONFIG_INVALID", f"{key} 范围 0-1", 422)
            merged[key] = number
    if "note" in patch:
        if patch["note"] is not None and not isinstance(patch["note"], str):
            raise O5Error("ASSET_EVAL_CONFIG_INVALID", "note 必须为字符串", 422)
        merged["note"] = str(patch["note"] or "").strip()[:500]
    stored = {
        **{k: merged[k] for k in DEFAULT_EVAL_CONFIG},
        "_meta": {
            "updated_by": actor, "updated_reason": str(reason or ""), "updated_at": _now(),
        },
    }
    db.execute(
        "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(tenant_id, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (_tenant_id(db), EVAL_CONFIG_SETTING_KEY, json.dumps(stored, ensure_ascii=False), _now()),
    )
    return get_eval_config(db)


def _percentile(values: list[int], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(round((len(ordered) - 1) * ratio))))
    return float(ordered[index])


def _rate(numerator: int, denominator: int) -> float:
    if not denominator:
        return 0.0
    return round(numerator / denominator, 4)


def _group_stats(
    logs: list[dict[str, Any]], key_fn: Any, key_name: str,
) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for item in logs:
        key = str(key_fn(item) or "")
        bucket = groups.setdefault(key, {
            "calls": 0, "ok": 0, "denied": 0, "error": 0,
            "hit_count": 0, "denied_count": 0, "duration_total": 0,
        })
        bucket["calls"] += 1
        if item["status"] == "ok":
            bucket["ok"] += 1
        elif item["status"] == "denied":
            bucket["denied"] += 1
        else:
            bucket["error"] += 1
        bucket["hit_count"] += int(item["hit_count"] or 0)
        bucket["denied_count"] += int(item["denied_count"] or 0)
        bucket["duration_total"] += int(item["duration_ms"] or 0)
    out: list[dict[str, Any]] = []
    for key, bucket in groups.items():
        calls = bucket["calls"]
        out.append({
            key_name: key,
            "calls": calls,
            "ok": bucket["ok"],
            "denied": bucket["denied"],
            "error": bucket["error"],
            "hit_count": bucket["hit_count"],
            "denied_count": bucket["denied_count"],
            "success_rate": _rate(bucket["ok"], calls),
            "denial_rate": _rate(bucket["denied"], calls),
            "error_rate": _rate(bucket["error"], calls),
            "avg_duration_ms": round(bucket["duration_total"] / calls, 2) if calls else 0.0,
        })
    out.sort(key=lambda item: (-item["calls"], str(item[key_name])))
    return out


def get_call_quality(
    db: Any, tenant_id: str, scene_id: str, *,
    days: Any = 0, employee_id: str = "", kind: str = "",
    tool: str = "", action: str = "",
) -> dict[str, Any]:
    require_scene(db, tenant_id, scene_id)
    config = get_eval_config(db)
    try:
        window_days = int(days) if int(days or 0) > 0 else int(config["window_days"])
    except (TypeError, ValueError):
        window_days = int(config["window_days"])
    window_days = max(1, min(window_days, 90))
    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=window_days)).isoformat()
    until = now.isoformat()
    where = ["tenant_id = ?", "scene_id = ?", "created_at >= ?"]
    params: list[Any] = [tenant_id, scene_id, since]
    for column, value in (
        ("employee_id", employee_id), ("kind", kind), ("tool", tool), ("action", action),
    ):
        if value:
            where.append(f"{column} = ?")
            params.append(str(value).strip())
    rows = db.query(
        f"SELECT {_CALL_COLUMNS} FROM knowledge_asset_call_log WHERE {' AND '.join(where)} "
        "ORDER BY created_at ASC, id ASC LIMIT 50000",
        tuple(params),
    )
    logs = [_call_dict(r) for r in rows]
    calls = len(logs)
    ok = sum(1 for item in logs if item["status"] == "ok")
    denied = sum(1 for item in logs if item["status"] == "denied")
    error = calls - ok - denied
    durations = [int(item["duration_ms"] or 0) for item in logs]
    totals = {
        "calls": calls,
        "ok": ok,
        "denied": denied,
        "error": error,
        "hit_count": sum(int(item["hit_count"] or 0) for item in logs),
        "denied_count": sum(int(item["denied_count"] or 0) for item in logs),
        "success_rate": _rate(ok, calls),
        "denial_rate": _rate(denied, calls),
        "error_rate": _rate(error, calls),
        "avg_duration_ms": round(sum(durations) / calls, 2) if calls else 0.0,
        "p50_duration_ms": _percentile(durations, 0.5),
        "p95_duration_ms": _percentile(durations, 0.95),
        "max_duration_ms": max(durations) if durations else 0,
    }
    by_kind = _group_stats(logs, lambda item: item["kind"] or "unknown", "name")
    by_tool = _group_stats(
        logs, lambda item: f"{item['tool'] or 'unknown'}/{item['action'] or 'unknown'}", "name",
    )
    for item in by_tool:
        tool_name, _, action_name = str(item["name"]).partition("/")
        item["tool"] = tool_name
        item["action"] = action_name
    by_employee = _group_stats(
        logs, lambda item: item["employee_id"] or "unknown", "employee_id",
    )[:50]
    trend_map: dict[str, dict[str, Any]] = {}
    for item in logs:
        day = str(item.get("created_at") or "")[:10]
        if not day:
            continue
        bucket = trend_map.setdefault(day, {
            "date": day, "calls": 0, "ok": 0, "denied": 0, "error": 0,
            "hit_count": 0, "duration_total": 0,
        })
        bucket["calls"] += 1
        if item["status"] == "ok":
            bucket["ok"] += 1
        elif item["status"] == "denied":
            bucket["denied"] += 1
        else:
            bucket["error"] += 1
        bucket["hit_count"] += int(item["hit_count"] or 0)
        bucket["duration_total"] += int(item["duration_ms"] or 0)
    trend = [
        {
            "date": bucket["date"], "calls": bucket["calls"], "ok": bucket["ok"],
            "denied": bucket["denied"], "error": bucket["error"],
            "hit_count": bucket["hit_count"],
            "avg_duration_ms": round(bucket["duration_total"] / bucket["calls"], 2)
            if bucket["calls"] else 0.0,
        }
        for _, bucket in sorted(trend_map.items())
    ]
    reasons_map: dict[str, int] = {}
    for item in logs:
        if item["status"] == "ok":
            continue
        code = str(item.get("error_code") or item["status"])
        reasons_map[code] = reasons_map.get(code, 0) + 1
    denial_reasons = [
        {"error_code": code, "count": count}
        for code, count in sorted(reasons_map.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    evaluation_reasons: list[dict[str, Any]] = []
    if calls == 0:
        evaluation_status = "empty"
    elif calls < int(config["min_calls_for_eval"]):
        evaluation_status = "insufficient_data"
        evaluation_reasons.append({
            "code": "insufficient_samples",
            "message": f"样本数 {calls} 低于评估阈值 {config['min_calls_for_eval']}，暂不输出评估结论",
            "value": calls, "threshold": int(config["min_calls_for_eval"]),
        })
    else:
        checks = (
            ("denial_rate_high", "拒绝率偏高", totals["denial_rate"],
             float(config["denial_rate_warning"])),
            ("error_rate_high", "错误率偏高", totals["error_rate"],
             float(config["error_rate_warning"])),
            ("avg_duration_high", "平均耗时不达标", totals["avg_duration_ms"],
             int(config["avg_duration_warning_ms"])),
            ("p95_duration_high", "P95 耗时不达标", totals["p95_duration_ms"],
             int(config["p95_duration_warning_ms"])),
        )
        for code, label, value, threshold in checks:
            if float(value) > float(threshold):
                evaluation_reasons.append({
                    "code": code, "message": f"{label}（{value} > {threshold}）",
                    "value": value, "threshold": threshold,
                })
        evaluation_status = "attention" if evaluation_reasons else "healthy"
    return {
        "scene_id": scene_id,
        "has_data": calls > 0,
        "window": {
            "days": window_days, "since": since, "until": until,
            "employee_id": employee_id, "kind": kind, "tool": tool, "action": action,
        },
        "totals": totals,
        "by_kind": by_kind,
        "by_tool": by_tool,
        "by_employee": by_employee,
        "trend": trend,
        "denial_reasons": denial_reasons,
        "evaluation": {
            "status": evaluation_status,
            "reasons": evaluation_reasons,
            "min_calls_for_eval": int(config["min_calls_for_eval"]),
            "thresholds": {
                "denial_rate_warning": config["denial_rate_warning"],
                "error_rate_warning": config["error_rate_warning"],
                "avg_duration_warning_ms": config["avg_duration_warning_ms"],
                "p95_duration_warning_ms": config["p95_duration_warning_ms"],
            },
            "note": config["note"],
        },
        "config": config,
    }


# ================================================================ 统一来源结构
def _source(
    asset_kind: str, *, scene_id: str, asset_id: str = "", **extra: Any,
) -> dict[str, Any]:
    out = {
        "asset_type": asset_kind,
        "asset_id": str(asset_id or extra.get("id") or ""),
        "scene_id": str(scene_id or ""),
    }
    for key, value in extra.items():
        if value is not None and value != "":
            out[key] = value
    return out


_TERM_SPLIT = re.compile(r"[\s,，、;；/|]+")


def _query_terms(query: str) -> list[str]:
    """把自然语言多关键词（空格/顿号/逗号分隔）拆成 OR 检索词。"""
    raw = str(query or "").strip().lower()
    if not raw:
        return []
    terms: list[str] = []
    for term in _TERM_SPLIT.split(raw):
        item = term.strip()
        if item and item not in terms:
            terms.append(item)
    return (terms or [raw])[:12]


def _matched_term_score(
    terms: list[str], strong: list[Any], weak: list[Any],
) -> float:
    strong_text = " ".join(str(x or "").lower() for x in strong)
    weak_text = " ".join(str(x or "").lower() for x in weak)
    score = 0.0
    for term in terms:
        weight = 1.0 if len(term) <= 2 else 2.5
        if term in strong_text:
            score += 3.0 * weight
        elif term in weak_text:
            score += 1.0 * weight
    return score


def _search_images(
    db: Any, tenant_id: str, matched: list[dict[str, Any]], query: str, top_k: int,
) -> list[dict[str, Any]]:
    terms = _query_terms(query)
    if not terms:
        return []
    ranked: list[tuple[float, int, dict[str, Any]]] = []
    seq = 0
    candidate_limit = min(max(top_k * 40, 120), 400)
    for scope in matched:
        scene_id = scope["scene_id"]
        where = ["tenant_id = ?", "scene_id = ?", "status = 'published'"]
        params: list[Any] = [tenant_id, scene_id]
        allow = _allow_ids(scope, "image")
        if allow:
            where.append(f"id IN ({','.join('?' for _ in allow)})")
            params.extend(sorted(allow))
        term_clauses: list[str] = []
        for term in terms:
            like = f"%{term}%"
            term_clauses.append(
                "(LOWER(COALESCE(title,'')) LIKE ? OR LOWER(COALESCE(description,'')) LIKE ? "
                "OR LOWER(file_name) LIKE ? OR LOWER(COALESCE(ocr_text,'')) LIKE ? "
                "OR LOWER(COALESCE(caption,'')) LIKE ? OR LOWER(tags) LIKE ? "
                "OR LOWER(knowledge_points) LIKE ? OR LOWER(COALESCE(chapter_path,'')) LIKE ?)"
            )
            params.extend([like] * 8)
        where.append("(" + " OR ".join(term_clauses) + ")")
        rows = db.query(
            "SELECT id, asset_id, title, description, file_name, image_type, width, height, "
            "caption, ocr_text, chapter_path, source_document_id, source_page, license_type, "
            "source_note, tags, knowledge_points FROM knowledge_image_asset "
            f"WHERE {' AND '.join(where)} ORDER BY updated_at DESC, id DESC LIMIT ?",
            tuple(params) + (candidate_limit,),
        )
        for row in rows:
            image_id, asset_id, title, description, file_name, image_type, width, height, \
                caption, ocr_text, chapter_path, source_document_id, source_page, license_type, \
                source_note, tags, knowledge_points = row
            text = str(caption or description or ocr_text or title or file_name or "")
            score = _matched_term_score(
                terms,
                strong=[title, caption, description],
                weak=[file_name, ocr_text, chapter_path, tags, knowledge_points],
            )
            if score <= 0:
                continue
            item = {
                "kind": "image",
                "id": str(image_id),
                "title": str(title or file_name or ""),
                "text": text[:2000],
                "score": round(score, 4),
                "source": _source(
                    "image", scene_id=scene_id, asset_id=str(asset_id or ""), id=str(image_id),
                    image_id=str(image_id), file_name=str(file_name or ""),
                    image_type=str(image_type or ""), width=int(width or 0),
                    height=int(height or 0), caption=str(caption or ""),
                    chapter_path=str(chapter_path or ""),
                    source_document_id=str(source_document_id or ""),
                    source_page=int(source_page or 0),
                    locator=f"image:{image_id}",
                ),
                "metadata": {
                    "license_type": str(license_type or ""),
                    "source_note": str(source_note or ""),
                    "tags": loads(tags, []),
                    "knowledge_points": loads(knowledge_points, []),
                },
            }
            seq += 1
            ranked.append((score, seq, item))
        if len(ranked) >= candidate_limit:
            break
    ranked.sort(key=lambda entry: (-entry[0], entry[1]))
    return [entry[2] for entry in ranked[:top_k]]


def _search_questions(
    db: Any, tenant_id: str, matched: list[dict[str, Any]], query: str, top_k: int,
) -> list[dict[str, Any]]:
    like = f"%{query.strip().lower()}%"
    out: list[dict[str, Any]] = []
    for scope in matched:
        scene_id = scope["scene_id"]
        where = [
            "q.tenant_id = ?", "q.scene_id = ?", "q.status = 'published'",
            "(q.paper_id = '' OR EXISTS (SELECT 1 FROM knowledge_exam_paper p "
            "WHERE p.id = q.paper_id AND p.tenant_id = q.tenant_id AND p.scene_id = q.scene_id "
            "AND p.status = 'published'))",
        ]
        params: list[Any] = [tenant_id, scene_id]
        allow = _allow_ids(scope, "question")
        if allow:
            where.append(f"q.id IN ({','.join('?' for _ in allow)})")
            params.extend(sorted(allow))
        where.append(
            "(LOWER(q.question_no) LIKE ? OR LOWER(q.stem) LIKE ? "
            "OR LOWER(q.analysis) LIKE ? OR LOWER(q.options) LIKE ? "
            "OR LOWER(q.question_type) LIKE ?)"
        )
        params.extend([like] * 5)
        rows = db.query(
            "SELECT q.id, q.asset_id, q.paper_id, q.question_no, q.question_type, q.stem, "
            "q.options, q.answer, q.analysis, q.difficulty, q.score, q.knowledge_point_ids, "
            "q.source_page, q.source_version_id, q.license_type, q.updated_at "
            "FROM knowledge_exam_question q "
            f"WHERE {' AND '.join(where)} ORDER BY q.updated_at DESC, q.id DESC LIMIT ?",
            tuple(params) + (top_k,),
        )
        for row in rows:
            (qid, asset_id, paper_id, question_no, question_type, stem, options, answer,
             analysis, difficulty, score, kp_ids, source_page, source_version_id,
             license_type, _updated) = row
            out.append({
                "kind": "question",
                "id": str(qid),
                "title": f"第{question_no}题",
                "text": str(stem or "")[:4000],
                "score": 1.0,
                "source": _source(
                    "question", scene_id=scene_id, asset_id=str(asset_id or ""), id=str(qid),
                    question_id=str(qid), paper_id=str(paper_id or ""),
                    question_no=str(question_no or ""),
                    question_type=str(question_type or ""),
                    difficulty=str(difficulty or ""), score=float(score or 0),
                    source_page=int(source_page or 0),
                    source_version_id=str(source_version_id or ""),
                    locator=f"Q{question_no}",
                ),
                "metadata": {
                    "options": loads(options, []),
                    "has_answer": bool(str(answer or "").strip()),
                    "has_analysis": bool(str(analysis or "").strip()),
                    "knowledge_point_ids": loads(kp_ids, []),
                    "license_type": str(license_type or ""),
                },
            })
        if len(out) >= top_k:
            break
    return out[:top_k]


def _search_papers(
    db: Any, tenant_id: str, matched: list[dict[str, Any]], query: str, top_k: int,
) -> list[dict[str, Any]]:
    like = f"%{query.strip().lower()}%"
    out: list[dict[str, Any]] = []
    for scope in matched:
        scene_id = scope["scene_id"]
        where = ["tenant_id = ?", "scene_id = ?", "status = 'published'"]
        params: list[Any] = [tenant_id, scene_id]
        allow = _allow_ids(scope, "exam_paper")
        if allow:
            where.append(f"id IN ({','.join('?' for _ in allow)})")
            params.extend(sorted(allow))
        where.append(
            "(LOWER(title) LIKE ? OR LOWER(region) LIKE ? OR LOWER(subject) LIKE ? "
            "OR LOWER(exam_type) LIKE ? OR LOWER(source_note) LIKE ? "
            "OR LOWER(CAST(year AS TEXT)) LIKE ?)"
        )
        params.extend([like] * 6)
        rows = db.query(
            "SELECT id, asset_id, title, year, region, exam_type, subject, stage, grade, "
            "source_file_name, source_version_id, license_type, source_note "
            "FROM knowledge_exam_paper "
            f"WHERE {' AND '.join(where)} ORDER BY updated_at DESC, id DESC LIMIT ?",
            tuple(params) + (top_k,),
        )
        for row in rows:
            (pid, asset_id, title, year, region, exam_type, subject, stage, grade,
             source_file_name, source_version_id, license_type, source_note) = row
            text = " · ".join(
                str(x) for x in (year or "", region, exam_type, subject, stage, grade)
                if str(x or "").strip()
            )
            out.append({
                "kind": "exam_paper",
                "id": str(pid),
                "title": str(title or ""),
                "text": (f"{text}\n{source_note}" if source_note else text)[:2000],
                "score": 1.0,
                "source": _source(
                    "exam_paper", scene_id=scene_id, asset_id=str(asset_id or ""),
                    id=str(pid), paper_id=str(pid),
                    file_name=str(source_file_name or ""),
                    source_version_id=str(source_version_id or ""),
                    year=int(year or 0), region=str(region or ""),
                    exam_type=str(exam_type or ""), subject=str(subject or ""),
                ),
                "metadata": {
                    "stage": str(stage or ""), "grade": str(grade or ""),
                    "license_type": str(license_type or ""),
                },
            })
        if len(out) >= top_k:
            break
    return out[:top_k]


def _search_standards(
    db: Any, tenant_id: str, employee_id: str,
    matched: list[dict[str, Any]], query: str, top_k: int,
) -> list[dict[str, Any]]:
    from cangqing_product import knowledge_standards as standards_mod

    out: list[dict[str, Any]] = []
    for scope in matched:
        scene_id = scope["scene_id"]
        allow = _allow_ids(scope, "standard")
        items, _page = standards_mod.list_standards(
            db, tenant_id, scene_id, status="published", q=query, limit=100,
        )
        for std in items:
            if allow and std["id"] not in allow:
                continue
            doc_meta = (std.get("document") or {}).get("metadata") if isinstance(std.get("document"), dict) else {}
            if not standards_mod.standard_visible(
                std, employee_id=employee_id, doc_metadata=doc_meta,
            ):
                continue
            out.append({
                "kind": "standard",
                "id": std["id"],
                "title": std["title"],
                "text": str(std.get("summary") or "")[:2000],
                "score": 1.0,
                "source": _source(
                    "standard", scene_id=scene_id,
                    asset_id=str(std.get("asset_id") or ""), id=std["id"],
                    standard_id=std["id"], standard_type=str(std.get("standard_type") or ""),
                    document_id=str(std.get("document_id") or ""),
                    version=int(std.get("version") or 1),
                    effective_from=str(std.get("effective_from") or ""),
                    effective_to=str(std.get("effective_to") or ""),
                    locator=f"standard:{std['id']}",
                ),
                "metadata": {"scope": std.get("scope") or {}, "is_effective": bool(std.get("is_effective"))},
            })
            if len(out) >= top_k:
                return out[:top_k]
    return out[:top_k]


def _search_graph(
    db: Any, tenant_id: str, matched: list[dict[str, Any]], kind: str,
    query: str, top_k: int,
) -> list[dict[str, Any]]:
    terms = _query_terms(query)
    if not terms:
        return []
    ranked: list[tuple[float, int, dict[str, Any]]] = []
    seq = 0
    candidate_limit = min(max(top_k * 40, 120), 400)
    for scope in matched:
        scene_id = scope["scene_id"]
        where = ["tenant_id = ?", "scene_id = ?", "status = 'published'"]
        params: list[Any] = [tenant_id, scene_id]
        if kind == "knowledge_point":
            where.append("entity_type = 'knowledge_point'")
        allow = _allow_ids(scope, kind)
        if allow:
            where.append(f"id IN ({','.join('?' for _ in allow)})")
            params.extend(sorted(allow))
        term_clauses: list[str] = []
        for term in terms:
            like = f"%{term}%"
            term_clauses.append(
                "(LOWER(name) LIKE ? OR LOWER(canonical_key) LIKE ? OR LOWER(aliases) LIKE ? "
                "OR LOWER(properties) LIKE ?)"
            )
            params.extend([like] * 4)
        where.append("(" + " OR ".join(term_clauses) + ")")
        rows = db.query(
            "SELECT id, asset_id, entity_type, name, canonical_key, aliases, properties, "
            "confidence, source_kind FROM kg_entity "
            f"WHERE {' AND '.join(where)} ORDER BY updated_at DESC, id DESC LIMIT ?",
            tuple(params) + (candidate_limit,),
        )
        for row in rows:
            eid, asset_id, entity_type, name, canonical_key, aliases, properties, confidence, source_kind = row
            term_score = _matched_term_score(
                terms,
                strong=[name],
                weak=[canonical_key, aliases, properties],
            )
            if term_score <= 0:
                continue
            base_score = float(confidence if confidence is not None else 1.0)
            score = round(term_score * 10.0 + base_score, 4)
            item = {
                "kind": kind,
                "id": str(eid),
                "title": str(name or ""),
                "text": str(canonical_key or name or "")[:2000],
                "score": score,
                "source": _source(
                    kind, scene_id=scene_id, asset_id=str(asset_id or ""), id=str(eid),
                    entity_id=str(eid), entity_type=str(entity_type or ""),
                    canonical_key=str(canonical_key or ""),
                    locator=f"entity:{eid}",
                ),
                "metadata": {
                    "aliases": loads(aliases, []),
                    "properties": loads(properties, {}),
                    "source_kind": str(source_kind or "manual"),
                },
            }
            seq += 1
            ranked.append((score, seq, item))
        if len(ranked) >= candidate_limit:
            break
    ranked.sort(key=lambda entry: (-entry[0], entry[1]))
    return [entry[2] for entry in ranked[:top_k]]


def _search_documents(
    db: Any, tenant_id: str, employee_id: str,
    matched: list[dict[str, Any]], query: str, top_k: int, filters: Any = None,
) -> list[dict[str, Any]]:
    from cangqing_product import knowledge_runtime as runtime

    mode = runtime.get_employee_access_mode(db, tenant_id, employee_id)
    if mode == "legacy":
        raise O5Error(
            "ASSET_DOCUMENT_MODE_LEGACY",
            "文档资产统一检索需 Agent 知识访问模式为 scene 或 hybrid（禁止隐式回退 legacy）",
            409, {"access_mode": mode},
        )
    hits = runtime.search_for_agent(db, tenant_id, employee_id, query, top_k=top_k, filters=filters)
    by_scene = {scope["scene_id"]: scope for scope in matched}
    out: list[dict[str, Any]] = []
    for hit in hits or []:
        if not isinstance(hit, dict):
            continue
        source = hit.get("source") or {}
        scene_id = str(source.get("scene_id") or "")
        scope = by_scene.get(scene_id)
        if scope is None:
            continue
        doc_id = str(source.get("document_id") or hit.get("doc_id") or "")
        allow = _allow_ids(scope, "document")
        if allow and doc_id not in allow:
            continue
        text = str(hit.get("text") or "")
        title = str(source.get("file_name") or hit.get("file") or "")
        source_out = _source(
            "document", scene_id=scene_id,
            asset_id=str(source.get("asset_id") or ""),
            id=str(hit.get("chunk_id") or f"{doc_id}:{hit.get('chunk')}"),
            document_id=doc_id, chunk_id=str(hit.get("chunk_id") or ""),
            file_name=title, knowledge_base_id=str(source.get("knowledge_base_id") or ""),
            chunk_no=hit.get("chunk") if hit.get("chunk") is not None else source.get("chunk_no"),
            kind=str(source.get("kind") or hit.get("kind") or "text"),
            chapter_path=str(source.get("heading_path") or hit.get("heading_path") or ""),
            locator=str(source.get("locator") or hit.get("locator") or ""),
            page=int(source.get("page") or 0) or source.get("page"),
            access_path=str(hit.get("access_path") or "scene"),
        )
        out.append({
            "kind": "document",
            "id": str(hit.get("chunk_id") or f"{doc_id}:{hit.get('chunk')}"),
            "title": title,
            "text": text[:4000],
            "score": float(hit.get("score") or 0.0),
            "source": source_out,
        })
    return out[:top_k]


def search_assets(
    db: Any, tenant_id: str, employee_id: str, query: str, *,
    kind: str = "document", top_k: Any = 5, filters: Any = None,
    user_id: str = "", session_id: str = "", tool: str = "asset.search",
) -> list[dict[str, Any]]:
    started = time.perf_counter()
    query_text = str(query or "").strip()
    kind_value = str(kind or "document").strip()
    scene_log = ""
    scopes: list[dict[str, Any]] = []
    try:
        if not query_text:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "query 不能为空", 422)
        if kind_value not in ASSET_KINDS:
            raise O5Error(
                "KNOWLEDGE_INVALID_INPUT",
                f"kind 仅支持 {'/'.join(ASSET_KINDS)}", 422,
            )
        try:
            limit = max(1, min(int(top_k or 5), 20))
        except (TypeError, ValueError):
            limit = 5
        scopes = resolve_asset_scopes(db, tenant_id, employee_id)
        matched = _scopes_for_kind(scopes, kind_value)
        if kind_value == "document":
            results = _search_documents(db, tenant_id, employee_id, matched, query_text, limit, filters)
        elif kind_value == "image":
            results = _search_images(db, tenant_id, matched, query_text, limit)
        elif kind_value == "question":
            results = _search_questions(db, tenant_id, matched, query_text, limit)
        elif kind_value == "exam_paper":
            results = _search_papers(db, tenant_id, matched, query_text, limit)
        elif kind_value == "standard":
            results = _search_standards(db, tenant_id, employee_id, matched, query_text, limit)
        else:
            results = _search_graph(db, tenant_id, matched, kind_value, query_text, limit)
        elapsed = int((time.perf_counter() - started) * 1000)
        _record_call(
            db, tenant_id, scene_id=scene_log or (matched[0]["scene_id"] if matched else ""),
            employee_id=employee_id, user_id=user_id, session_id=session_id, tool=tool,
            action="search", kind=kind_value, query=query_text, status="ok",
            hit_count=len(results), duration_ms=elapsed,
            sources=[item.get("source", {}) for item in results],
        )
        return results
    except O5Error as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        denied = exc.code in ("ASSET_PERMISSION_DENIED", "ASSET_SCENE_NOT_BOUND")
        _record_call(
            db, tenant_id,
            scene_id=scene_log or (scopes[0]["scene_id"] if scopes else ""),
            employee_id=employee_id, user_id=user_id,
            session_id=session_id, tool=tool, action="search", kind=kind_value,
            query=query_text, status="denied" if denied else "error",
            error_code=exc.code, denied_count=1 if denied else 0, duration_ms=elapsed,
        )
        raise


# ================================================================ 统一读取
def _find_authorized_row(
    db: Any, tenant_id: str, employee_id: str, kind: str, asset_id: str,
    scopes: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """按绑定场景与授权查找已发布资产；未找到/未发布/未授权分别返回明确错误。"""
    matched = _scopes_for_kind(scopes, kind)
    table_map = {
        "image": ("knowledge_image_asset", "id"),
        "question": ("knowledge_exam_question", "id"),
        "exam_paper": ("knowledge_exam_paper", "id"),
        "standard": ("knowledge_standard", "id"),
        "knowledge_point": ("kg_entity", "id"),
        "graph": ("kg_entity", "id"),
    }
    if kind not in table_map:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"不支持读取的资产类型: {kind}", 422)
    table, column = table_map[kind]
    found_any = False
    allowlist_blocked = False
    unpublished = False
    for scope in matched:
        scene_id = scope["scene_id"]
        rows = db.query(
            f"SELECT id, status FROM {table} WHERE {column} = ? AND tenant_id = ? AND scene_id = ?",
            (asset_id, tenant_id, scene_id),
        )
        if not rows:
            continue
        found_any = True
        status = str(rows[0][1] or "")
        if kind == "question" and status == "published":
            # 所属试卷需已发布（独立试题无需）
            p_rows = db.query(
                "SELECT paper_id FROM knowledge_exam_question WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (asset_id, tenant_id, scene_id),
            )
            paper_id = str(p_rows[0][0] or "") if p_rows else ""
            if paper_id:
                pp = db.query(
                    "SELECT status FROM knowledge_exam_paper WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                    (paper_id, tenant_id, scene_id),
                )
                if not pp or str(pp[0][0] or "") != "published":
                    unpublished = True
                    continue
        if kind in ("knowledge_point", "graph") and str(rows[0][1] or "") == "published":
            e_type = db.query(
                f"SELECT entity_type FROM kg_entity WHERE {column} = ? AND tenant_id = ? AND scene_id = ?",
                (asset_id, tenant_id, scene_id),
            )
            if kind == "knowledge_point" and (not e_type or str(e_type[0][0] or "") != "knowledge_point"):
                continue
        if status != "published":
            unpublished = True
            continue
        allow = _allow_ids(scope, kind)
        if allow and asset_id not in allow:
            allowlist_blocked = True
            continue
        return scope, {"id": asset_id, "scene_id": scene_id}
    if allowlist_blocked:
        raise O5Error(
            "ASSET_PERMISSION_DENIED", "资产不在当前 Agent 的资产白名单内", 403,
            {"kind": kind, "asset_id": asset_id},
        )
    if unpublished:
        raise O5Error(
            "ASSET_NOT_PUBLISHED", "资产未发布，Agent 不可读取", 403,
            {"kind": kind, "asset_id": asset_id},
        )
    if not found_any:
        raise O5Error(
            "ASSET_NOT_FOUND", "资产不存在、未绑定当前场景或不可访问", 404,
            {"kind": kind, "asset_id": asset_id},
        )
    raise O5Error(
        "ASSET_NOT_FOUND", "资产不存在、未发布或不在授权范围", 404,
        {"kind": kind, "asset_id": asset_id},
    )


def read_asset(
    db: Any, tenant_id: str, employee_id: str, *, kind: str, asset_id: str = "",
    doc_id: str = "", file: str = "", start: Any = 0, limit: Any = 3,
    max_chars: Any = 4000, user_id: str = "", session_id: str = "",
    tool: str = "asset.read",
) -> dict[str, Any]:
    started = time.perf_counter()
    kind_value = str(kind or "").strip()
    asset_id_value = str(asset_id or "").strip()
    scene_log = ""
    scopes: list[dict[str, Any]] = []
    try:
        if kind_value not in ASSET_KINDS:
            raise O5Error(
                "KNOWLEDGE_INVALID_INPUT", f"kind 仅支持 {'/'.join(ASSET_KINDS)}", 422,
            )
        scopes = resolve_asset_scopes(db, tenant_id, employee_id)
        matched = _scopes_for_kind(scopes, kind_value)
        if kind_value == "document":
            from cangqing_product import knowledge_runtime as runtime

            mode = runtime.get_employee_access_mode(db, tenant_id, employee_id)
            if mode == "legacy":
                raise O5Error(
                    "ASSET_DOCUMENT_MODE_LEGACY",
                    "文档资产统一读取需 Agent 知识访问模式为 scene 或 hybrid（禁止隐式回退 legacy）",
                    409, {"access_mode": mode},
                )
            target_doc = str(doc_id or asset_id_value or "")
            target_file = str(file or "")
            if not target_doc and not target_file:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", "需要提供 doc_id（或 asset_id）或 file", 422)
            if target_doc:
                published = db.query(
                    "SELECT a.status, a.review_status FROM knowledge_asset a "
                    "JOIN knowledge_scene_document d ON d.asset_id = a.id AND d.tenant_id = a.tenant_id "
                    "WHERE d.id = ? AND d.tenant_id = ? AND d.deleted_at IS NULL",
                    (target_doc, tenant_id),
                )
                if not published or str(published[0][0] or "") != "published" or str(published[0][1] or "") != "approved":
                    raise O5Error("ASSET_NOT_PUBLISHED", "文档未审核发布，Agent 不可读取", 403)
            if target_doc:
                for scope in matched:
                    allow = _allow_ids(scope, "document")
                    if allow and target_doc not in allow:
                        raise O5Error(
                            "ASSET_PERMISSION_DENIED", "文档不在当前 Agent 的资产白名单内", 403,
                            {"kind": "document", "asset_id": target_doc},
                        )
            result = runtime.read_agent_chunks(
                db, tenant_id, employee_id, doc_id=target_doc, file=target_file,
                start=max(0, int(start or 0)),
                limit=max(1, min(int(limit or 3), 8)),
                max_chars=max(200, min(int(max_chars or 4000), 20000)),
            )
            if isinstance(result, dict) and result.get("error"):
                code = str(result.get("code") or result.get("error"))
                raise O5Error(code, str(result.get("message") or result.get("error")), 404)
            elapsed = int((time.perf_counter() - started) * 1000)
            _record_call(
                db, tenant_id, scene_id=scene_log or (matched[0]["scene_id"] if matched else ""),
                employee_id=employee_id, user_id=user_id, session_id=session_id, tool=tool,
                action="read", kind="document", asset_id=target_doc,
                status="ok", hit_count=len((result or {}).get("chunks") or []),
                duration_ms=elapsed,
            )
            out = dict(result or {})
            out["kind"] = "document"
            return out
        if not asset_id_value:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "asset_id 不能为空", 422)
        scope, _row = _find_authorized_row(
            db, tenant_id, employee_id, kind_value, asset_id_value, scopes,
        )
        scene_id = scope["scene_id"]
        scene_log = scene_id
        if kind_value == "image":
            rows = db.query(
                "SELECT id, asset_id, title, description, file_name, image_type, width, height, "
                "mime_type, file_size, sha256, caption, ocr_text, chapter_path, "
                "source_document_id, source_page, license_type, source_note, tags, "
                "knowledge_points, status, review_status, updated_at "
                "FROM knowledge_image_asset WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (asset_id_value, tenant_id, scene_id),
            )
            r = rows[0]
            out = {
                "kind": "image",
                "id": str(r[0]),
                "title": str(r[2] or r[4] or ""),
                "text": str(r[11] or r[3] or r[12] or ""),
                "source": _source(
                    "image", scene_id=scene_id, asset_id=str(r[1] or ""), id=str(r[0]),
                    image_id=str(r[0]), file_name=str(r[4] or ""),
                    image_type=str(r[5] or ""), width=int(r[6] or 0), height=int(r[7] or 0),
                    chapter_path=str(r[13] or ""), locator=f"image:{r[0]}",
                ),
                "image": {
                    "id": str(r[0]), "asset_id": str(r[1] or ""),
                    "title": str(r[2] or ""), "description": str(r[3] or ""),
                    "file_name": str(r[4] or ""), "image_type": str(r[5] or ""),
                    "width": int(r[6] or 0), "height": int(r[7] or 0),
                    "mime_type": str(r[8] or ""), "file_size": int(r[9] or 0),
                    "sha256": str(r[10] or ""), "caption": str(r[11] or ""),
                    "ocr_text": str(r[12] or ""), "chapter_path": str(r[13] or ""),
                    "source_document_id": str(r[14] or ""),
                    "source_page": int(r[15] or 0), "license_type": str(r[16] or ""),
                    "source_note": str(r[17] or ""), "tags": loads(r[18], []),
                    "knowledge_points": loads(r[19], []),
                    "status": str(r[20] or ""), "review_status": str(r[21] or ""),
                    "content_available": True,
                },
            }
        elif kind_value == "question":
            from cangqing_product import knowledge_exams as exams_mod

            detail = exams_mod.get_question_detail(db, tenant_id, scene_id, asset_id_value)
            detail["images"] = [
                img for img in (detail.get("images") or []) if img.get("status") == "published"
            ]
            out = {
                "kind": "question",
                "id": detail["id"],
                "title": f"第{detail['question_no']}题",
                "text": str(detail.get("stem") or ""),
                "source": _source(
                    "question", scene_id=scene_id, asset_id=detail.get("asset_id") or "",
                    id=detail["id"], question_id=detail["id"],
                    paper_id=detail.get("paper_id") or "",
                    question_no=detail.get("question_no") or "",
                    question_type=detail.get("question_type") or "",
                    difficulty=detail.get("difficulty") or "",
                    score=float(detail.get("score") or 0),
                    source_page=int(detail.get("source_page") or 0),
                    source_version_id=detail.get("source_version_id") or "",
                    locator=f"Q{detail.get('question_no')}",
                ),
                "question": detail,
            }
        elif kind_value == "exam_paper":
            from cangqing_product import knowledge_exams as exams_mod

            detail = exams_mod.get_paper_detail(db, tenant_id, scene_id, asset_id_value)
            detail["questions"] = [
                q for q in (detail.get("questions") or []) if q.get("status") == "published"
            ]
            detail["question_count"] = len(detail["questions"])
            out = {
                "kind": "exam_paper",
                "id": detail["id"],
                "title": str(detail.get("title") or ""),
                "text": " · ".join(
                    str(x) for x in (
                        detail.get("year") or "", detail.get("region"),
                        detail.get("exam_type"), detail.get("subject"),
                    ) if str(x or "").strip()
                ),
                "source": _source(
                    "exam_paper", scene_id=scene_id, asset_id=detail.get("asset_id") or "",
                    id=detail["id"], paper_id=detail["id"],
                    file_name=detail.get("source_file_name") or "",
                    source_version_id=detail.get("source_version_id") or "",
                    year=int(detail.get("year") or 0),
                    region=detail.get("region") or "",
                    exam_type=detail.get("exam_type") or "",
                    subject=detail.get("subject") or "",
                ),
                "paper": detail,
            }
        elif kind_value == "standard":
            from cangqing_product import knowledge_standards as standards_mod

            detail = standards_mod.get_standard_detail(db, tenant_id, scene_id, asset_id_value)
            doc_meta = (detail.get("document") or {}).get("metadata") if isinstance(detail.get("document"), dict) else {}
            if not standards_mod.standard_visible(
                detail, employee_id=employee_id, doc_metadata=doc_meta,
            ):
                raise O5Error(
                    "ASSET_NOT_AVAILABLE", "标准知识未生效或适用范围不匹配", 403,
                    {"kind": "standard", "asset_id": asset_id_value},
                )
            out = {
                "kind": "standard",
                "id": detail["id"],
                "title": str(detail.get("title") or ""),
                "text": str(detail.get("summary") or ""),
                "source": _source(
                    "standard", scene_id=scene_id, asset_id=detail.get("asset_id") or "",
                    id=detail["id"], standard_id=detail["id"],
                    standard_type=detail.get("standard_type") or "",
                    document_id=detail.get("document_id") or "",
                    version=int(detail.get("version") or 1),
                    effective_from=detail.get("effective_from") or "",
                    effective_to=detail.get("effective_to") or "",
                    locator=f"standard:{detail['id']}",
                ),
                "standard": detail,
            }
        else:
            from cangqing_product import knowledge_graph as graph_mod

            detail = graph_mod.get_entity_detail(db, tenant_id, scene_id, asset_id_value)
            detail["relations"] = [
                rel for rel in (detail.get("relations") or [])
                if rel.get("status") == "published"
                and (not rel.get("other_entity") or rel["other_entity"].get("status") == "published")
            ]
            out = {
                "kind": kind_value,
                "id": detail["id"],
                "title": str(detail.get("name") or ""),
                "text": str(detail.get("canonical_key") or detail.get("name") or ""),
                "source": _source(
                    kind_value, scene_id=scene_id, asset_id=detail.get("asset_id") or "",
                    id=detail["id"], entity_id=detail["id"],
                    entity_type=detail.get("entity_type") or "",
                    canonical_key=detail.get("canonical_key") or "",
                    locator=f"entity:{detail['id']}",
                ),
                "entity": detail,
            }
        elapsed = int((time.perf_counter() - started) * 1000)
        _record_call(
            db, tenant_id, scene_id=scene_log, employee_id=employee_id, user_id=user_id,
            session_id=session_id, tool=tool, action="read", kind=kind_value,
            asset_id=asset_id_value, status="ok", hit_count=1, duration_ms=elapsed,
            sources=[out.get("source", {})],
        )
        return out
    except O5Error as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        denied = exc.code in (
            "ASSET_PERMISSION_DENIED", "ASSET_SCENE_NOT_BOUND", "ASSET_NOT_PUBLISHED",
            "ASSET_NOT_AVAILABLE", "ASSET_DOCUMENT_MODE_LEGACY",
        )
        _record_call(
            db, tenant_id,
            scene_id=scene_log or (scopes[0]["scene_id"] if scopes else ""),
            employee_id=employee_id, user_id=user_id,
            session_id=session_id, tool=tool, action="read", kind=kind_value,
            asset_id=asset_id_value, status="denied" if denied else "error",
            error_code=exc.code, denied_count=1 if denied else 0, duration_ms=elapsed,
        )
        raise


# ================================================================ 带图 Word 组合导出
def _load_image_bytes(image: dict[str, Any]) -> bytes:
    from cangqing_product.knowledge_storage import (
        KnowledgeStorageError,
        ObjectRef,
        get_knowledge_storage,
    )

    backend = str(image.get("storage_backend") or "")
    blob_key = str(image.get("blob_key") or "")
    if not blob_key:
        raise O5Error("ASSET_IMAGE_CONTENT_MISSING", "图片缺少存储引用，无法导出", 502)
    storage = get_knowledge_storage(backend or None)
    try:
        return storage.get_object(ObjectRef(storage_backend=backend or storage.backend, blob_key=blob_key))
    except KnowledgeStorageError as exc:
        raise O5Error("ASSET_IMAGE_READ_FAILED", f"读取图片内容失败: {exc}", 503) from exc


def _get_image_for_export(
    db: Any, tenant_id: str, employee_id: str, image_id: str,
    scopes: list[dict[str, Any]], *, strict: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    """返回图片资产记录（含 raw 字节）或 (None, 原因)；strict=True 时抛明确错误。"""
    if not image_id:
        if strict:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "image_id 不能为空", 422)
        return None, "missing_id"
    try:
        matched = _scopes_for_kind(scopes, "image")
    except O5Error:
        if strict:
            raise
        return None, "unauthorized_type"
    found_any = False
    reason = "not_found"
    for scope in matched:
        scene_id = scope["scene_id"]
        rows = db.query(
            "SELECT id, asset_id, scene_id, storage_backend, blob_key, sha256, mime_type, "
            "file_size, title, caption, status, license_type, source_note "
            "FROM knowledge_image_asset WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (image_id, tenant_id, scene_id),
        )
        if not rows:
            continue
        found_any = True
        r = rows[0]
        if str(r[10] or "") != "published":
            reason = "unpublished"
            continue
        allow = _allow_ids(scope, "image")
        if allow and image_id not in allow:
            reason = "allowlist_denied"
            continue
        image = {
            "id": str(r[0]), "asset_id": str(r[1] or ""), "scene_id": str(r[2] or ""),
            "storage_backend": str(r[3] or ""), "blob_key": str(r[4] or ""),
            "sha256": str(r[5] or ""), "mime_type": str(r[6] or "image/png"),
            "file_size": int(r[7] or 0), "title": str(r[8] or ""),
            "caption": str(r[9] or ""), "license_type": str(r[11] or ""),
            "source_note": str(r[12] or ""),
        }
        image["raw"] = _load_image_bytes(image)
        return image, ""
    if not strict:
        return None, reason if found_any else "not_found"
    if found_any and reason == "unpublished":
        raise O5Error("ASSET_NOT_PUBLISHED", "图片未发布，不能导出", 403, {"image_id": image_id})
    if found_any and reason == "allowlist_denied":
        raise O5Error("ASSET_PERMISSION_DENIED", "图片不在 Agent 图片授权白名单内，不能导出", 403, {"image_id": image_id})
    raise O5Error("ASSET_NOT_FOUND", "图片不存在或未绑定当前场景", 404, {"image_id": image_id})


def _set_doc_font(doc: Any) -> None:
    try:
        from docx.oxml.ns import qn
        from docx.shared import Pt

        style = doc.styles["Normal"]
        style.font.name = "Microsoft YaHei"
        style.font.size = Pt(10.5)
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = rpr.makeelement(qn("w:rFonts"), {})
            rpr.append(rfonts)
        rfonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    except Exception:  # noqa: BLE001 - 字体设置失败不阻断导出
        pass


def _add_image_to_doc(
    doc: Any, image: dict[str, Any], width_inches: float, caption: str = "",
) -> None:
    from docx.shared import Inches

    raw = image.get("raw") or b""
    if not raw:
        raise O5Error("ASSET_IMAGE_CONTENT_MISSING", "图片内容为空，无法导出", 502)
    try:
        doc.add_picture(io.BytesIO(raw), width=Inches(max(1.0, min(float(width_inches or 4.5), 6.0))))
    except Exception as exc:  # noqa: BLE001
        raise O5Error("ASSET_IMAGE_INVALID", f"图片格式无法写入 Word: {exc}", 422) from exc
    label = str(caption or image.get("caption") or image.get("title") or "").strip()
    if label:
        doc.add_paragraph(f"图：{label}")


def _add_question_to_doc(
    db: Any, tenant_id: str, employee_id: str, doc: Any, question_id: str,
    scopes: list[dict[str, Any]], *, include_answer: bool, include_analysis: bool,
    include_images: bool, embedded: list[dict[str, Any]], skipped: list[dict[str, Any]],
    warnings: list[str], sources: list[dict[str, Any]],
    preview_blocks: list[dict[str, Any]] | None = None,
) -> None:
    scope, _row = _find_authorized_row(db, tenant_id, employee_id, "question", question_id, scopes)
    from cangqing_product import knowledge_exams as exams_mod

    detail = exams_mod.get_question_detail(db, tenant_id, scope["scene_id"], question_id)
    doc.add_heading(f"第{detail['question_no']}题（{detail.get('question_type') or '试题'}）", level=2)
    doc.add_paragraph(str(detail.get("stem") or ""))
    for option in detail.get("options") or []:
        if isinstance(option, dict):
            doc.add_paragraph(f"{option.get('key') or ''}. {option.get('text') or ''}")
        else:
            doc.add_paragraph(str(option))
    if include_answer:
        if detail.get("has_answer"):
            doc.add_paragraph(f"答案：{detail.get('answer')}")
        else:
            doc.add_paragraph("答案：暂无答案（未录入，不自动生成或伪造）")
    if include_analysis:
        if detail.get("has_analysis"):
            doc.add_paragraph(f"解析：{detail.get('analysis')}")
        else:
            doc.add_paragraph("解析：暂无解析（未录入，不自动生成或伪造）")
    sources.append({
        "asset_type": "question", "asset_id": detail.get("asset_id") or "",
        "scene_id": scope["scene_id"], "question_id": detail["id"],
        "locator": f"Q{detail.get('question_no')}",
    })
    preview_images: list[dict[str, Any]] = []
    if include_images:
        for img in detail.get("images") or []:
            image_id = str(img.get("image_id") or "")
            if not image_id:
                continue
            image, reason = _get_image_for_export(
                db, tenant_id, employee_id, image_id, scopes, strict=False,
            )
            if image is None:
                skipped.append({"image_id": image_id, "reason": reason or "unavailable"})
                warnings.append(f"question_image_skipped:{image_id}:{reason}")
                preview_images.append({
                    "image_id": image_id, "title": str(img.get("title") or ""),
                    "embedded": False, "reason": reason or "unavailable",
                })
                continue
            _add_image_to_doc(doc, image, 4.2, caption=str(img.get("title") or ""))
            embedded.append({
                "image_id": image_id, "asset_id": image.get("asset_id") or "",
                "sha256": image.get("sha256") or "", "size": len(image.get("raw") or b""),
            })
            preview_images.append({
                "image_id": image_id, "asset_id": image.get("asset_id") or "",
                "title": image.get("title") or "", "caption": image.get("caption") or "",
                "embedded": True,
            })
            sources.append({
                "asset_type": "image", "asset_id": image.get("asset_id") or "",
                "scene_id": image.get("scene_id") or "", "image_id": image_id,
            })
    if preview_blocks is not None:
        preview_blocks.append({
            "type": "question",
            "question_id": detail["id"],
            "asset_id": detail.get("asset_id") or "",
            "question_no": detail.get("question_no") or "",
            "question_type": detail.get("question_type") or "",
            "stem": detail.get("stem") or "",
            "options": detail.get("options") or [],
            "answer": detail.get("answer") or "",
            "analysis": detail.get("analysis") or "",
            "has_answer": bool(detail.get("has_answer")),
            "has_analysis": bool(detail.get("has_analysis")),
            "difficulty": detail.get("difficulty") or "",
            "score": detail.get("score") or 0,
            "include_answer": include_answer,
            "include_analysis": include_analysis,
            "images": preview_images,
        })


def build_export_docx(
    db: Any, tenant_id: str, employee_id: str, payload: dict[str, Any],
    *, user_id: str = "", scene_id: str = "",
) -> tuple[bytes, dict[str, Any]]:
    """按 blocks 生成带图 Word 字节与元数据（不落库，供导出台账/测试复用）。"""
    from docx import Document

    if not isinstance(payload, dict):
        raise O5Error("KNOWLEDGE_INVALID_BODY", "导出请求必须为对象", 422)
    title = str(payload.get("title") or "知题AI组合文档").strip()[:200] or "知题AI组合文档"
    blocks = payload.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "blocks 必须为非空数组", 422)
    if len(blocks) > 100:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "blocks 项数不能超过 100", 422)
    scopes = _require_scopes(resolve_asset_scopes(db, tenant_id, employee_id))
    if scene_id:
        scopes = [scope for scope in scopes if scope["scene_id"] == scene_id]
        _require_scopes(scopes)
    doc = Document()
    _set_doc_font(doc)
    doc.add_heading(title, 0)
    embedded: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    warnings: list[str] = []
    sources: list[dict[str, Any]] = []
    preview_blocks: list[dict[str, Any]] = []
    for index, raw_block in enumerate(blocks):
        if not isinstance(raw_block, dict):
            raise O5Error("KNOWLEDGE_INVALID_INPUT", f"blocks[{index}] 必须为对象", 422)
        block_type = str(raw_block.get("type") or "").strip()
        if block_type == "heading":
            text = str(raw_block.get("text") or "").strip()
            if not text:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", f"blocks[{index}].text 不能为空", 422)
            level = max(1, min(int(raw_block.get("level") or 1), 3))
            doc.add_heading(text[:500], level=level)
            preview_blocks.append({"type": "heading", "level": level, "text": text[:500]})
        elif block_type == "paragraph":
            text = str(raw_block.get("text") or "").strip()
            if not text:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", f"blocks[{index}].text 不能为空", 422)
            doc.add_paragraph(text[:20000])
            preview_blocks.append({"type": "paragraph", "text": text[:20000]})
        elif block_type == "image":
            image_id = str(raw_block.get("image_id") or "").strip()
            image, _reason = _get_image_for_export(
                db, tenant_id, employee_id, image_id, scopes, strict=True,
            )
            assert image is not None
            _add_image_to_doc(
                doc, image, float(raw_block.get("width_inches") or 4.5),
                caption=str(raw_block.get("caption") or ""),
            )
            preview_blocks.append({
                "type": "image", "image_id": image_id,
                "asset_id": image.get("asset_id") or "",
                "title": image.get("title") or "",
                "caption": str(raw_block.get("caption") or image.get("caption") or ""),
                "width_inches": float(raw_block.get("width_inches") or 4.5),
                "mime_type": image.get("mime_type") or "",
                "sha256": image.get("sha256") or "",
                "size": len(image.get("raw") or b""),
            })
            embedded.append({
                "image_id": image_id, "asset_id": image.get("asset_id") or "",
                "sha256": image.get("sha256") or "", "size": len(image.get("raw") or b""),
            })
            sources.append({
                "asset_type": "image", "asset_id": image.get("asset_id") or "",
                "scene_id": image.get("scene_id") or "", "image_id": image_id,
            })
        elif block_type == "question":
            question_id = str(raw_block.get("question_id") or raw_block.get("asset_id") or "").strip()
            if not question_id:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", f"blocks[{index}].question_id 不能为空", 422)
            _add_question_to_doc(
                db, tenant_id, employee_id, doc, question_id, scopes,
                include_answer=bool(raw_block.get("include_answer", True)),
                include_analysis=bool(raw_block.get("include_analysis", True)),
                include_images=bool(raw_block.get("include_images", True)),
                embedded=embedded, skipped=skipped, warnings=warnings, sources=sources,
                preview_blocks=preview_blocks,
            )
        elif block_type == "exam_paper":
            paper_id = str(raw_block.get("paper_id") or raw_block.get("asset_id") or "").strip()
            if not paper_id:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", f"blocks[{index}].paper_id 不能为空", 422)
            scope, _row = _find_authorized_row(
                db, tenant_id, employee_id, "exam_paper", paper_id, scopes,
            )
            from cangqing_product import knowledge_exams as exams_mod

            detail = exams_mod.get_paper_detail(db, tenant_id, scope["scene_id"], paper_id)
            doc.add_heading(str(detail.get("title") or "试卷"), level=2)
            meta_text = " · ".join(
                str(x) for x in (
                    detail.get("year") or "", detail.get("region"),
                    detail.get("exam_type"), detail.get("subject"),
                ) if str(x or "").strip()
            )
            if meta_text:
                doc.add_paragraph(meta_text)
            sources.append({
                "asset_type": "exam_paper", "asset_id": detail.get("asset_id") or "",
                "scene_id": scope["scene_id"], "paper_id": paper_id,
            })
            include_answers = bool(raw_block.get("include_answer", True))
            include_analysis = bool(raw_block.get("include_analysis", False))
            paper_questions_preview: list[dict[str, Any]] = []
            for q in detail.get("questions") or []:
                if q.get("status") != "published":
                    continue
                _add_question_to_doc(
                    db, tenant_id, employee_id, doc, q["id"], scopes,
                    include_answer=include_answers,
                    include_analysis=include_analysis,
                    include_images=bool(raw_block.get("include_images", True)),
                    embedded=embedded, skipped=skipped, warnings=warnings, sources=sources,
                    preview_blocks=paper_questions_preview,
                )
            preview_blocks.append({
                "type": "exam_paper", "paper_id": paper_id,
                "asset_id": detail.get("asset_id") or "",
                "title": detail.get("title") or "试卷",
                "text": meta_text,
                "question_count": len(paper_questions_preview),
                "questions": paper_questions_preview,
            })
        elif block_type == "standard":
            standard_id = str(raw_block.get("standard_id") or raw_block.get("asset_id") or "").strip()
            if not standard_id:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", f"blocks[{index}].standard_id 不能为空", 422)
            scope, _row = _find_authorized_row(
                db, tenant_id, employee_id, "standard", standard_id, scopes,
            )
            from cangqing_product import knowledge_standards as standards_mod

            detail = standards_mod.get_standard_detail(db, tenant_id, scope["scene_id"], standard_id)
            doc_meta = (detail.get("document") or {}).get("metadata") if isinstance(detail.get("document"), dict) else {}
            if not standards_mod.standard_visible(detail, employee_id=employee_id, doc_metadata=doc_meta):
                raise O5Error(
                    "ASSET_NOT_AVAILABLE", "标准知识未生效或适用范围不匹配", 403,
                    {"standard_id": standard_id},
                )
            doc.add_heading(str(detail.get("title") or "标准知识"), level=2)
            if detail.get("summary"):
                doc.add_paragraph(str(detail["summary"]))
            meta_bits = [
                f"版本 v{detail.get('version')}", f"类型 {detail.get('standard_type')}",
            ]
            if detail.get("effective_from") or detail.get("effective_to"):
                meta_bits.append(
                    f"生效期 {detail.get('effective_from') or '不限'} ~ {detail.get('effective_to') or '不限'}"
                )
            doc.add_paragraph("（" + " · ".join(meta_bits) + "）")
            preview_blocks.append({
                "type": "standard", "standard_id": standard_id,
                "asset_id": detail.get("asset_id") or "",
                "title": detail.get("title") or "标准知识",
                "summary": detail.get("summary") or "",
                "version": detail.get("version") or 1,
                "standard_type": detail.get("standard_type") or "",
                "meta_text": " · ".join(meta_bits),
            })
            sources.append({
                "asset_type": "standard", "asset_id": detail.get("asset_id") or "",
                "scene_id": scope["scene_id"], "standard_id": standard_id,
            })
        elif block_type == "knowledge_point":
            entity_id = str(raw_block.get("entity_id") or raw_block.get("asset_id") or "").strip()
            if not entity_id:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", f"blocks[{index}].entity_id 不能为空", 422)
            scope, _row = _find_authorized_row(
                db, tenant_id, employee_id, "knowledge_point", entity_id, scopes,
            )
            from cangqing_product import knowledge_graph as graph_mod

            detail = graph_mod.get_entity_detail(db, tenant_id, scope["scene_id"], entity_id)
            doc.add_heading(str(detail.get("name") or "知识点"), level=2)
            properties = detail.get("properties") or {}
            if isinstance(properties, dict) and properties:
                for key, value in properties.items():
                    doc.add_paragraph(f"{key}：{value}")
            relation_lines: list[str] = []
            for rel in detail.get("relations") or []:
                if rel.get("status") != "published":
                    continue
                other = rel.get("other_entity") or {}
                if other and other.get("status") != "published":
                    continue
                arrow = "→" if rel.get("direction") == "out" else "←"
                line = (
                    f"关系：{arrow} {rel.get('relation_type')} · {other.get('name') or rel.get('other_entity') or ''}"
                )
                doc.add_paragraph(line)
                relation_lines.append(line)
            preview_blocks.append({
                "type": "knowledge_point", "entity_id": entity_id,
                "asset_id": detail.get("asset_id") or "",
                "name": detail.get("name") or "知识点",
                "properties": detail.get("properties") or {},
                "relations": relation_lines,
            })
            sources.append({
                "asset_type": "knowledge_point", "asset_id": detail.get("asset_id") or "",
                "scene_id": scope["scene_id"], "entity_id": entity_id,
            })
        elif block_type == "document_excerpt":
            query = str(raw_block.get("query") or "").strip()
            if not query:
                raise O5Error("KNOWLEDGE_INVALID_INPUT", f"blocks[{index}].query 不能为空", 422)
            matched_docs = _scopes_for_kind(scopes, "document")
            hits = _search_documents(
                db, tenant_id, employee_id, matched_docs, query,
                max(1, min(int(raw_block.get("top_k") or 1), 3)),
                filters=raw_block.get("filters"),
            )
            doc_ids = raw_block.get("document_id")
            if doc_ids:
                wanted = {str(doc_ids)} if isinstance(doc_ids, str) else {str(x) for x in doc_ids}
                hits = [hit for hit in hits if (hit.get("source") or {}).get("document_id") in wanted]
            if not hits:
                raise O5Error(
                    "ASSET_NOT_FOUND", f"未检索到可用教材片段（blocks[{index}]）", 404,
                    {"query": query},
                )
            hit = hits[0]
            src = hit.get("source") or {}
            heading = str(src.get("chapter_path") or src.get("file_name") or "").strip()
            if heading:
                doc.add_heading(f"教材摘录：{heading}"[:200], level=3)
            doc.add_paragraph(str(hit.get("text") or "")[:4000])
            cite = "来源：" + " > ".join(
                x for x in (
                    str(src.get("file_name") or ""),
                    str(src.get("chapter_path") or ""),
                    str(src.get("locator") or ""),
                ) if x
            )
            doc.add_paragraph(cite)
            preview_blocks.append({
                "type": "document_excerpt",
                "title": heading,
                "text": str(hit.get("text") or "")[:4000],
                "citation": cite,
                "source": src,
            })
            sources.append(src)
        else:
            raise O5Error(
                "KNOWLEDGE_INVALID_INPUT",
                f"blocks[{index}] 类型不支持：{block_type or '(空)'}", 422,
            )
    buf = io.BytesIO()
    doc.save(buf)
    data = buf.getvalue()
    import hashlib

    meta = {
        "title": title,
        "format": "docx",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "embedded_images": embedded,
        "skipped_images": skipped,
        "warnings": sorted(set(warnings)),
        "sources": sources,
        "blocks_count": len(blocks),
        "preview_blocks": preview_blocks,
    }
    return data, meta


def _safe_export_path(value: Any, title: str) -> str:
    raw = str(value or "").strip().replace("\\", "/").lstrip("/")
    if not raw:
        safe_title = "".join(ch if ch not in '/\\:*?"<>|' else "_" for ch in title)[:60] or "组合文档"
        raw = f"交付/{safe_title}.docx"
    if any(part == ".." for part in raw.split("/") if part):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "导出文件名不合法（禁止路径穿越）", 422)
    if not raw.lower().endswith(".docx"):
        raw = f"{raw}.docx"
    return raw[:300]


def export_document(
    db: Any, tenant_id: str, employee_id: str, payload: dict[str, Any], *,
    user_id: str = "", session_id: str = "", project_id: str = "",
    scene_id: str = "", tool: str = "asset.export",
) -> dict[str, Any]:
    started = time.perf_counter()
    if not isinstance(payload, dict):
        raise O5Error("KNOWLEDGE_INVALID_BODY", "导出请求必须为对象", 422)
    fmt = str(payload.get("format") or "docx").strip().lower()
    scopes: list[dict[str, Any]] = []
    try:
        if fmt not in SUPPORTED_EXPORT_FORMATS:
            raise O5Error(
                "ASSET_EXPORT_FORMAT_UNAVAILABLE",
                "PDF/其他格式导出暂未开通（当前仅支持 Word/docx）", 501,
                {"format": fmt, "supported": list(SUPPORTED_EXPORT_FORMATS)},
            )
        scopes = _require_scopes(resolve_asset_scopes(db, tenant_id, employee_id))
        if scene_id:
            scopes = [scope for scope in scopes if scope["scene_id"] == scene_id]
            _require_scopes(scopes)
        if not any(scope["auth"].get("export_enabled", True) for scope in scopes):
            raise O5Error("ASSET_PERMISSION_DENIED", "Agent 未被授权组合导出", 403)
        resolved_project = str(payload.get("project_id") or project_id or "").strip()
        if not resolved_project and session_id:
            rows = db.query(
                "SELECT project_id FROM session WHERE id = ? AND tenant_id = ? LIMIT 1",
                (session_id, tenant_id),
            )
            resolved_project = str(rows[0][0] or "") if rows and rows[0][0] else ""
        if not resolved_project:
            raise O5Error(
                "ASSET_EXPORT_PROJECT_REQUIRED",
                "组合导出需要项目工作区（请提供 project_id 或在会话上下文中解析）", 422,
            )
        data, meta = build_export_docx(
            db, tenant_id, employee_id, payload, user_id=user_id, scene_id=scene_id,
        )
        path = _safe_export_path(payload.get("filename"), meta["title"])
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.projects.changes import (
            ChangeContext,
            ChangeService,
        )

        store = ProjectStore(db)
        service = ChangeService(db, store=store)
        ctx = ChangeContext(
            session_id=session_id or None,
            employee_id=employee_id,
            user_id=user_id or None,
            origin_type="asset_export",
            origin_id=session_id or resolved_project,
            turn_key=f"asset-export:{uuid.uuid4().hex[:12]}",
        )
        try:
            staged = service.stage_write(resolved_project, path, data, _DOCX_MIME, ctx)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ in ("ChangeError", "ProjectError"):
                raise O5Error("ASSET_EXPORT_WRITE_FAILED", str(exc), 422) from exc
            raise
        result = {
            "ok": True,
            "format": "docx",
            "title": meta["title"],
            "path": path,
            "project_id": resolved_project,
            "size": meta["size"],
            "sha256": meta["sha256"],
            "change_set_id": staged.get("change_set_id") or "",
            "pending_review": True,
            "blocks_count": meta["blocks_count"],
            "embedded_images": meta["embedded_images"],
            "skipped_images": meta["skipped_images"],
            "warnings": meta["warnings"],
            "sources": meta["sources"],
        }
        elapsed = int((time.perf_counter() - started) * 1000)
        _record_call(
            db, tenant_id, scene_id=(scopes[0]["scene_id"] if scopes else ""),
            employee_id=employee_id, user_id=user_id, session_id=session_id, tool=tool,
            action="export", kind="export", asset_id=str(staged.get("change_set_id") or ""),
            status="ok", hit_count=len(meta["embedded_images"]), duration_ms=elapsed,
            sources=meta["sources"],
        )
        return result
    except O5Error as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        denied = exc.code in (
            "ASSET_PERMISSION_DENIED", "ASSET_SCENE_NOT_BOUND",
            "ASSET_EXPORT_FORMAT_UNAVAILABLE",
        )
        _record_call(
            db, tenant_id,
            scene_id=scene_id or (scopes[0]["scene_id"] if scopes else ""),
            employee_id=employee_id, user_id=user_id, session_id=session_id,
            tool=tool, action="export", kind="export", status="denied" if denied else "error",
            error_code=exc.code, denied_count=1 if denied else 0, duration_ms=elapsed,
        )
        raise


def preview_export(
    db: Any, tenant_id: str, employee_id: str, payload: dict[str, Any], *,
    scene_id: str = "", user_id: str = "", tool: str = "ops.asset.export_preview",
) -> dict[str, Any]:
    """导出预览：真实生成 docx 字节并返回结构化预览块，不写入项目文件、不需要 project_id。"""
    started = time.perf_counter()
    if not isinstance(payload, dict):
        raise O5Error("KNOWLEDGE_INVALID_BODY", "导出预览请求必须为对象", 422)
    fmt = str(payload.get("format") or "docx").strip().lower()
    scopes: list[dict[str, Any]] = []
    try:
        if fmt not in SUPPORTED_EXPORT_FORMATS:
            raise O5Error(
                "ASSET_EXPORT_FORMAT_UNAVAILABLE",
                "PDF/其他格式导出预览暂未开通（当前仅支持 Word/docx）", 501,
                {"format": fmt, "supported": list(SUPPORTED_EXPORT_FORMATS)},
            )
        scopes = _require_scopes(resolve_asset_scopes(db, tenant_id, employee_id))
        if scene_id:
            scopes = [scope for scope in scopes if scope["scene_id"] == scene_id]
            _require_scopes(scopes)
        if not any(scope["auth"].get("export_enabled", True) for scope in scopes):
            raise O5Error("ASSET_PERMISSION_DENIED", "Agent 未被授权组合导出/预览", 403)
        data, meta = build_export_docx(
            db, tenant_id, employee_id, payload, user_id=user_id, scene_id=scene_id,
        )
        filename = _safe_export_path(payload.get("filename"), meta["title"])
        result = {
            "ok": True,
            "preview": True,
            "format": "docx",
            "title": meta["title"],
            "filename": filename,
            "path": filename,
            "size": meta["size"],
            "sha256": meta["sha256"],
            "blocks_count": meta["blocks_count"],
            "preview_blocks": meta["preview_blocks"],
            "embedded_images": meta["embedded_images"],
            "skipped_images": meta["skipped_images"],
            "warnings": meta["warnings"],
            "sources": meta["sources"],
            "pdf_status": "not_available",
            "pdf_note": "PDF 导出暂未开通（当前仅支持 Word/docx）",
        }
        elapsed = int((time.perf_counter() - started) * 1000)
        _record_call(
            db, tenant_id, scene_id=(scopes[0]["scene_id"] if scopes else scene_id),
            employee_id=employee_id, user_id=user_id, session_id="", tool=tool,
            action="export_preview", kind="export_preview", asset_id="",
            status="ok", hit_count=len(meta["embedded_images"]), duration_ms=elapsed,
            sources=meta["sources"],
        )
        return result
    except O5Error as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        denied = exc.code in (
            "ASSET_PERMISSION_DENIED", "ASSET_SCENE_NOT_BOUND",
            "ASSET_EXPORT_FORMAT_UNAVAILABLE",
        )
        _record_call(
            db, tenant_id,
            scene_id=scene_id or (scopes[0]["scene_id"] if scopes else ""),
            employee_id=employee_id, user_id=user_id, session_id="", tool=tool,
            action="export_preview", kind="export_preview",
            status="denied" if denied else "error",
            error_code=exc.code, denied_count=1 if denied else 0, duration_ms=elapsed,
        )
        raise


def materialize_image(
    db: Any, tenant_id: str, employee_id: str, image_id: str, *,
    path: str = "", project_id: str = "", user_id: str = "",
    session_id: str = "", tool: str = "asset.materialize",
    change_context: Any | None = None,
) -> dict[str, Any]:
    """将已授权/已发布图片素材复制到项目工作区（待审查变更），供技能/文档引用本地图片路径。"""
    started = time.perf_counter()
    image: dict[str, Any] | None = None
    try:
        if not str(image_id or "").strip():
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "image_id 不能为空", 422)
        scopes = _require_scopes(resolve_asset_scopes(db, tenant_id, employee_id))
        image, _reason = _get_image_for_export(
            db, tenant_id, employee_id, str(image_id).strip(), scopes, strict=True,
        )
        assert image is not None
        resolved_project = str(project_id or "").strip()
        if not resolved_project and session_id:
            rows = db.query(
                "SELECT project_id FROM session WHERE id = ? AND tenant_id = ? LIMIT 1",
                (session_id, tenant_id),
            )
            resolved_project = str(rows[0][0] or "") if rows and rows[0][0] else ""
        if not resolved_project:
            raise O5Error(
                "ASSET_EXPORT_PROJECT_REQUIRED",
                "将教材图片写入工作区需要项目上下文（project_id 或会话项目）", 422,
            )
        mime = str(image.get("mime_type") or "image/png").lower()
        ext_map = {
            "image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg",
            "image/webp": "webp", "image/gif": "gif", "image/bmp": "bmp",
        }
        ext = ext_map.get(mime, "png")
        raw_path = str(path or "").strip().replace("\\", "/").lstrip("/")
        if not raw_path:
            raw_path = f"教材图片/{image_id}.{ext}"
        if any(part == ".." for part in raw_path.split("/") if part):
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "图片路径不合法（禁止路径穿越）", 422)
        if "." not in raw_path.rsplit("/", 1)[-1]:
            raw_path = f"{raw_path}.{ext}"
        raw_path = raw_path[:300]
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.projects.changes import (
            ChangeContext,
            ChangeService,
        )

        store = ProjectStore(db)
        service = ChangeService(db, store=store)
        ctx = change_context or ChangeContext(
            session_id=session_id or None,
            employee_id=employee_id,
            user_id=user_id or None,
            origin_type="asset_materialize",
            origin_id=session_id or resolved_project,
            turn_key=f"asset-materialize:{uuid.uuid4().hex[:12]}",
        )
        try:
            staged = service.stage_write(
                resolved_project, raw_path, image.get("raw") or b"", mime, ctx,
            )
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ in ("ChangeError", "ProjectError"):
                raise O5Error("ASSET_EXPORT_WRITE_FAILED", str(exc), 422) from exc
            raise
        result = {
            "ok": True,
            "image_id": str(image_id),
            "asset_id": image.get("asset_id") or "",
            "title": image.get("title") or "",
            "caption": image.get("caption") or "",
            "file_name": image.get("file_name") or "",
            "mime_type": mime,
            "size": len(image.get("raw") or b""),
            "sha256": image.get("sha256") or "",
            "path": raw_path,
            "work_path": f"/work/{raw_path}",
            "project_id": resolved_project,
            "change_set_id": staged.get("change_set_id") or "",
            "pending_review": True,
        }
        elapsed = int((time.perf_counter() - started) * 1000)
        _record_call(
            db, tenant_id, scene_id=str(image.get("scene_id") or ""),
            employee_id=employee_id, user_id=user_id, session_id=session_id,
            tool=tool, action="materialize", kind="image",
            asset_id=str(image.get("asset_id") or ""), status="ok",
            hit_count=1, duration_ms=elapsed,
            sources=[{
                "asset_type": "image", "asset_id": image.get("asset_id") or "",
                "scene_id": image.get("scene_id") or "", "image_id": str(image_id),
            }],
        )
        return result
    except O5Error as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        denied = exc.code in (
            "ASSET_PERMISSION_DENIED", "ASSET_SCENE_NOT_BOUND", "ASSET_NOT_PUBLISHED",
        )
        _record_call(
            db, tenant_id, scene_id=str((image or {}).get("scene_id") or ""),
            employee_id=employee_id, user_id=user_id, session_id=session_id,
            tool=tool, action="materialize", kind="image", asset_id=str(image_id or ""),
            status="denied" if denied else "error", error_code=exc.code,
            denied_count=1 if denied else 0, duration_ms=elapsed,
        )
        raise


__all__ = [
    "ALLOWLIST_KEYS",
    "ASSET_KINDS",
    "DEFAULT_EVAL_CONFIG",
    "EVAL_CONFIG_SETTING_KEY",
    "SUPPORTED_EXPORT_FORMATS",
    "binding_asset_auth",
    "build_export_docx",
    "export_document",
    "get_call_quality",
    "get_eval_config",
    "list_call_logs",
    "materialize_image",
    "normalize_asset_auth",
    "preview_export",
    "read_asset",
    "resolve_asset_scopes",
    "save_eval_config",
    "search_assets",
]
