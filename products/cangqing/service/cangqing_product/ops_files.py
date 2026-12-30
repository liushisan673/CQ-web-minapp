"""W6/O8 · 运营端文件管理（水印策略版本化 / 文件策略 / 导出任务 / 存储概览）。

边界：
- 不浏览/下载/暴露用户私人文件正文；仅策略、模板、聚合统计、任务元数据；
- 水印策略版本化：草稿 → 发布 → 回滚（生成新版本），历史版本只读不可覆盖；
  停用/归档不物理删除；写操作权限 + 原因 + 一次性 reauth + 幂等 + 审计；
- 水印细则未确认前（``CQ_WATERMARK_DETAILS_CONFIRMED`` 默认关闭）仅返回配置结构
  与未开通说明，发布返回 409 ``watermark_details_pending``，不硬编码水印规则；
  确认后由后端导出/下载链路真实应用文本水印（非前端 DOM 假水印），并记录聚合
  命中日志（不存正文/文件路径）；
- 文件策略 schema 由后端下发（值不写死默认，未配置即 null）；导出任务读取既有
  ``background_job`` 元数据（不含内容/路径/下载链接）；重试仅失败/死信；
- 存储概览复用既有 project_file / knowledge 文档元数据聚合 + StorageAdapter 状态。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product.capability_infra import (
    StorageAdapterError,
    get_storage_adapter,
    vector_backend_status,
)
from cangqing_product.ops import _ops_db
from cangqing_product.ops_write import (
    audit,
    error_response,
    guard,
    idem_get,
    idem_key,
    idem_put,
    json_dump,
    json_load,
    new_id,
    now_iso,
    read_json,
    write_guard,
)

WATERMARK_SCOPE_TYPES = ("global", "scenario", "client", "file_type")
WATERMARK_CLIENT_TYPES = ("web", "miniapp", "wechat_channel")
#: 第一版文本型渲染明确支持的类型（后端配置/渲染支持以确认后 schema 为准）
WATERMARK_SUPPORTED_TYPES = ("text", "markdown")
WATERMARK_VARIABLES = (
    {"key": "display_name", "label": "用户显示名"},
    {"key": "username_masked", "label": "用户名/手机号（脱敏）"},
    {"key": "user_id_short", "label": "用户标识前 8 位"},
    {"key": "date", "label": "导出日期（YYYY-MM-DD）"},
    {"key": "platform_name", "label": "平台名称"},
)
WATERMARK_STYLE_FIELDS = {
    "opacity": {"type": "number", "min": 0.05, "max": 1.0, "label": "透明度"},
    "position": {"type": "enum", "values": ["top", "bottom", "center"], "label": "位置"},
    "font_size": {"type": "number", "min": 8, "max": 72, "label": "字号"},
    "rotation": {"type": "number", "min": -90, "max": 90, "label": "旋转角度"},
    "repeat": {"type": "boolean", "label": "是否重复标记"},
    "line_spacing": {"type": "number", "min": 1, "max": 10, "label": "行距倍数"},
}
FILE_POLICY_SCHEMA = (
    {"key": "upload_max_size_mb", "label": "单文件上传大小上限（MB）", "type": "number", "min": 1, "max": 1024},
    {"key": "allowed_extensions", "label": "允许上传的扩展名（可空=不限制）", "type": "string_list"},
    {"key": "recycle_retention_days", "label": "回收站保留天数", "type": "number", "min": 1, "max": 365},
    {"key": "export_ttl_minutes", "label": "导出文件有效期（分钟）", "type": "number", "min": 1, "max": 10080},
    {"key": "export_cache_max_files", "label": "导出缓存最大文件数", "type": "number", "min": 0, "max": 100000},
)
FILE_POLICY_KEYS = {item["key"]: item for item in FILE_POLICY_SCHEMA}
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_ALLOWED_VARS = {item["key"] for item in WATERMARK_VARIABLES}


def watermark_details_confirmed() -> bool:
    return str(os.environ.get("CQ_WATERMARK_DETAILS_CONFIRMED", "") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _now_iso() -> str:
    return now_iso()


def _platform_name() -> str:
    return str(os.environ.get("CQ_PLATFORM_NAME", "知题 AI") or "知题 AI")


def _mask_username(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11:
        return f"{digits[:3]}****{digits[-4:]}"
    if len(raw) <= 4:
        return "***"
    return f"{raw[:2]}***{raw[-2:]}"


def _validate_template(template: str) -> tuple[str | None, str | None]:
    text = str(template or "").strip()
    if not text:
        return None, "content_template 不能为空"
    if len(text) > 500:
        return None, "content_template 过长（最多 500 字符）"
    if re.search(r"<\s*/?\s*[a-zA-Z][^>]*>", text):
        return None, "content_template 禁止 HTML/脚本"
    unknown = [m.group(1) for m in _VAR_RE.finditer(text) if m.group(1) not in _ALLOWED_VARS]
    if unknown:
        return None, f"content_template 含未知变量：{', '.join(sorted(set(unknown)))}"
    return text, None


def _validate_style(style: Any) -> tuple[dict[str, Any] | None, str | None]:
    if style is None:
        style = {}
    if not isinstance(style, dict):
        return None, "style 须为对象"
    clean: dict[str, Any] = {}
    for key, value in style.items():
        if key not in WATERMARK_STYLE_FIELDS:
            # 未确认细则前不允许未知字段；忽略未知并在确认 schema 中报错
            return None, f"style 含不支持字段：{key}"
        spec = WATERMARK_STYLE_FIELDS[key]
        if spec["type"] == "boolean":
            if not isinstance(value, bool):
                return None, f"style.{key} 须为布尔"
            clean[key] = value
        elif spec["type"] == "enum":
            if value not in spec["values"]:
                return None, f"style.{key} 仅支持：{'|'.join(spec['values'])}"
            clean[key] = value
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None, f"style.{key} 须为数字"
            low, high = float(spec["min"]), float(spec["max"])
            if value < low or value > high:
                return None, f"style.{key} 须在 {spec['min']} - {spec['max']} 之间"
            clean[key] = value
    return clean, None


def _render_template(template: str, context: dict[str, str]) -> str:
    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(context.get(key, ""))

    return _VAR_RE.sub(_replace, str(template or ""))


def render_watermark_text(
    text: str, *, content_template: str, style: dict[str, Any], context: dict[str, str],
) -> str:
    """真实文本水印渲染（后端导出/下载链路调用；非前端 DOM 覆盖）。"""
    marker = _render_template(content_template, context).strip()
    if not marker:
        return text
    original = str(text or "")
    style_obj = style if isinstance(style, dict) else {}
    position = str(style_obj.get("position") or "bottom")
    if position == "top":
        return f"{marker}\n{original}"
    if position == "center":
        return f"{original}\n{marker}\n"
    return f"{original}\n{marker}"


def _policy_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    keys = (
        "policy_id", "tenant_id", "name", "scope_type", "scope_value_json",
        "client_types_json", "file_types_json", "priority", "status",
        "active_version_id", "created_by", "updated_by", "created_at", "updated_at",
    )
    item = dict(zip(keys, row))
    item["scope_value"] = json_load(item.pop("scope_value_json", "{}"), {})
    item["client_types"] = json_load(item.pop("client_types_json", "[]"), [])
    item["file_types"] = json_load(item.pop("file_types_json", "[]"), [])
    item["priority"] = int(item.get("priority") or 100)
    item.pop("tenant_id", None)
    return item


_POLICY_COLUMNS = (
    "policy_id, tenant_id, name, scope_type, scope_value_json, client_types_json, "
    "file_types_json, priority, status, active_version_id, created_by, updated_by, "
    "created_at, updated_at"
)


def _version_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    keys = (
        "version_id", "policy_id", "tenant_id", "version_no", "content_template",
        "style_json", "status", "effective_at", "published_by", "published_at",
        "note", "created_by", "created_at",
    )
    item = dict(zip(keys, row))
    item["style"] = json_load(item.pop("style_json", "{}"), {})
    item["version_no"] = int(item.get("version_no") or 1)
    item.pop("tenant_id", None)
    return item


_VERSION_COLUMNS = (
    "version_id, policy_id, tenant_id, version_no, content_template, style_json, "
    "status, effective_at, published_by, published_at, note, created_by, created_at"
)


def _file_type_for(path: str, content_type: str = "") -> str:
    name = str(path or "").lower().strip()
    ctype = str(content_type or "").lower()
    if name.endswith((".md", ".markdown")) or "markdown" in ctype:
        return "markdown"
    if name.endswith((".txt", ".log", ".json", ".csv")) or ctype.startswith("text/"):
        return "text"
    return ""


def resolve_active_watermark(
    db: Any, tenant: str, *, client_type: str = "web", file_type: str = "",
    scenario: str = "",
) -> dict[str, Any] | None:
    """选择当前生效水印策略（按优先级升序/更新时间倒序；仅文本型已确认支持）。"""
    if not watermark_details_confirmed():
        return None
    file_type = str(file_type or "").strip().lower()
    if file_type not in WATERMARK_SUPPORTED_TYPES:
        return None
    client = str(client_type or "web").strip().lower() or "web"
    now = _now_iso()
    try:
        rows = db.query(
            f"SELECT {_POLICY_COLUMNS} FROM ops_file_watermark_policy "
            "WHERE tenant_id = ? AND status = 'active' AND active_version_id <> '' "
            "ORDER BY priority ASC, updated_at DESC",
            (tenant,),
        )
    except Exception:  # noqa: BLE001
        return None
    for row in rows:
        policy = _policy_dict(row)
        clients = policy.get("client_types") or []
        if clients and client not in clients:
            continue
        file_types = [str(x).lower() for x in (policy.get("file_types") or [])]
        if not file_types or file_type not in file_types:
            continue
        scope_value = policy.get("scope_value") if isinstance(policy.get("scope_value"), dict) else {}
        if policy["scope_type"] == "scenario":
            expected = str(scope_value.get("scenario") or "")
            if expected and scenario and expected != scenario:
                continue
            if expected and not scenario:
                continue
        version_rows = db.query(
            f"SELECT {_VERSION_COLUMNS} FROM ops_file_watermark_version "
            "WHERE version_id = ? AND policy_id = ? AND tenant_id = ? LIMIT 1",
            (policy["active_version_id"], policy["policy_id"], tenant),
        )
        if not version_rows:
            continue
        version = _version_dict(version_rows[0])
        if version.get("effective_at") and str(version["effective_at"]) > now:
            continue
        return {"policy": policy, "version": version}
    return None


def user_watermark_context(db: Any, tenant: str, user_id: str) -> dict[str, str]:
    display_name = ""
    username = ""
    try:
        rows = db.query(
            "SELECT COALESCE(display_name, ''), COALESCE(username, '') FROM auth_user "
            "WHERE tenant_id = ? AND user_id = ? LIMIT 1",
            (tenant, user_id),
        )
        if rows:
            display_name = str(rows[0][0] or "")
            username = str(rows[0][1] or "")
    except Exception:  # noqa: BLE001
        pass
    return {
        "display_name": display_name or "用户",
        "username_masked": _mask_username(username or display_name or user_id),
        "user_id_short": str(user_id or "")[:8],
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "platform_name": _platform_name(),
    }


def apply_watermark_to_text(
    db: Any,
    tenant: str,
    user_id: str,
    text: str,
    *,
    file_path: str = "",
    content_type: str = "",
    client_type: str = "web",
    scenario: str = "",
) -> dict[str, Any]:
    """消费端导出/下载链路水印应用入口（返回 applied 与渲染文本）。"""
    file_type = _file_type_for(file_path, content_type)
    if not file_type:
        return {"applied": False, "text": text, "policy_id": "", "version_id": ""}
    try:
        match = resolve_active_watermark(
            db, tenant, client_type=client_type, file_type=file_type, scenario=scenario,
        )
    except Exception:  # noqa: BLE001
        match = None
    if not match:
        return {"applied": False, "text": text, "policy_id": "", "version_id": ""}
    context = user_watermark_context(db, tenant, user_id)
    rendered = render_watermark_text(
        text,
        content_template=str(match["version"].get("content_template") or ""),
        style=match["version"].get("style") or {},
        context=context,
    )
    try:
        db.execute(
            "INSERT INTO ops_file_watermark_apply_log "
            "(id, tenant_id, policy_id, version_id, user_id_hash, file_type, client_type, created_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                new_id(), tenant, match["policy"]["policy_id"], match["version"]["version_id"],
                hashlib.sha256(str(user_id or "").encode("utf-8")).hexdigest()[:32],
                file_type, str(client_type or "web"), _now_iso(),
            ),
        )
    except Exception:  # noqa: BLE001
        pass
    return {
        "applied": True,
        "text": rendered,
        "policy_id": match["policy"]["policy_id"],
        "version_id": match["version"]["version_id"],
        "file_type": file_type,
    }


def apply_watermark_to_zip(
    db: Any,
    tenant: str,
    user_id: str,
    payload: bytes,
    *,
    client_type: str = "web",
    scenario: str = "",
) -> tuple[bytes, int]:
    """ZIP 导出链路：仅对文本/ Markdown 条目应用水印，其他二进制保持原样。"""
    if not payload or not watermark_details_confirmed():
        return payload, 0
    try:
        source = zipfile.ZipFile(io.BytesIO(payload), "r")
    except Exception:  # noqa: BLE001
        return payload, 0
    out = io.BytesIO()
    applied = 0
    try:
        with source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
            for info in source.infolist():
                data = source.read(info.filename)
                if not info.is_dir() and _file_type_for(info.filename):
                    try:
                        text = data.decode("utf-8")
                    except UnicodeDecodeError:
                        text = ""
                    if text:
                        result = apply_watermark_to_text(
                            db, tenant, user_id, text, file_path=info.filename,
                            client_type=client_type, scenario=scenario,
                        )
                        if result.get("applied"):
                            data = result["text"].encode("utf-8")
                            applied += 1
                target.writestr(info, data)
        return out.getvalue(), applied
    except Exception:  # noqa: BLE001
        return payload, 0


def file_policy_value(db: Any, tenant: str, key: str) -> Any:
    try:
        rows = db.query(
            "SELECT value_json FROM ops_file_policy WHERE tenant_id = ? AND policy_key = ? LIMIT 1",
            (tenant, key),
        )
    except Exception:  # noqa: BLE001
        return None
    if not rows:
        return None
    return json_load(rows[0][0], None)


def _file_policy_values(db: Any, tenant: str) -> dict[str, Any]:
    values: dict[str, Any] = {key: None for key in FILE_POLICY_KEYS}
    try:
        rows = db.query(
            "SELECT policy_key, value_json FROM ops_file_policy WHERE tenant_id = ?",
            (tenant,),
        )
        for key, raw in rows:
            if str(key) in values:
                values[str(key)] = json_load(raw, None)
    except Exception:  # noqa: BLE001
        pass
    return values


def _validate_file_policy_values(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(raw, dict) or not raw:
        return None, "values 须为非空对象"
    clean: dict[str, Any] = {}
    for key, value in raw.items():
        spec = FILE_POLICY_KEYS.get(str(key))
        if spec is None:
            return None, f"不支持的策略键：{key}"
        if value is None:
            clean[key] = None
            continue
        if spec["type"] == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None, f"{key} 须为数字"
            if value < spec["min"] or value > spec["max"]:
                return None, f"{key} 须在 {spec['min']} - {spec['max']} 之间"
            clean[key] = int(value)
        elif spec["type"] == "string_list":
            if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
                return None, f"{key} 须为字符串数组"
            clean[key] = [x.strip().lower() for x in value if x.strip()][:64]
    return clean, None


def create_ops_files_router() -> APIRouter:
    router = APIRouter()

    def _get_policy_row(db: Any, tenant: str, policy_id: str) -> tuple[Any, ...] | None:
        rows = db.query(
            f"SELECT {_POLICY_COLUMNS} FROM ops_file_watermark_policy "
            "WHERE policy_id = ? AND tenant_id = ? LIMIT 1",
            (policy_id, tenant),
        )
        return rows[0] if rows else None

    def _draft_version(db: Any, tenant: str, policy_id: str) -> dict[str, Any] | None:
        rows = db.query(
            f"SELECT {_VERSION_COLUMNS} FROM ops_file_watermark_version "
            "WHERE tenant_id = ? AND policy_id = ? AND status = 'draft' "
            "ORDER BY version_no DESC LIMIT 1",
            (tenant, policy_id),
        )
        return _version_dict(rows[0]) if rows else None

    def _latest_version(db: Any, tenant: str, policy_id: str) -> dict[str, Any] | None:
        rows = db.query(
            f"SELECT {_VERSION_COLUMNS} FROM ops_file_watermark_version "
            "WHERE tenant_id = ? AND policy_id = ? ORDER BY version_no DESC LIMIT 1",
            (tenant, policy_id),
        )
        return _version_dict(rows[0]) if rows else None

    def _policy_response(db: Any, tenant: str, policy_id: str) -> dict[str, Any]:
        row = _get_policy_row(db, tenant, policy_id)
        assert row is not None
        item = _policy_dict(row)
        active = None
        if item["active_version_id"]:
            vrows = db.query(
                f"SELECT {_VERSION_COLUMNS} FROM ops_file_watermark_version "
                "WHERE tenant_id = ? AND policy_id = ? AND version_id = ? LIMIT 1",
                (tenant, policy_id, item["active_version_id"]),
            )
            active = _version_dict(vrows[0]) if vrows else None
        item["active_version"] = active
        item["draft_version"] = _draft_version(db, tenant, policy_id)
        item["latest_version"] = _latest_version(db, tenant, policy_id)
        item["available"] = watermark_details_confirmed()
        return item

    @router.get("/api/ops/files/meta")
    async def ops_files_meta(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            confirmed = watermark_details_confirmed()
            try:
                storage = get_storage_adapter().status()
            except StorageAdapterError as exc:
                storage = {"backend": "unknown", "available": False, "error": str(exc)}
            return JSONResponse({
                "watermark_available": confirmed,
                "watermark_pending_reason": "" if confirmed else "watermark_details_pending",
                "watermark_note": (
                    "水印由后端导出/下载链路真实应用（非前端 DOM 假水印）。"
                    if confirmed else
                    "水印细则（文件类型/渲染引擎/变量/样式/降级策略）待确认：当前仅提供配置结构，发布返回未开通，不硬编码水印规则。"
                ),
                "scope_types": list(WATERMARK_SCOPE_TYPES),
                "client_types": list(WATERMARK_CLIENT_TYPES),
                "variables": list(WATERMARK_VARIABLES) if confirmed else [],
                "style_schema": dict(WATERMARK_STYLE_FIELDS) if confirmed else {},
                "supported_file_types": list(WATERMARK_SUPPORTED_TYPES) if confirmed else [],
                "file_policy_schema": list(FILE_POLICY_SCHEMA),
                "storage": storage,
                "vector": vector_backend_status(),
            })

    # ================================================= 水印策略
    @router.get("/api/ops/files/watermark-policies")
    async def ops_list_watermark_policies(
        request: Request, status: str = "", q: str = "",
    ) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            clauses = ["tenant_id = ?"]
            params: list[Any] = [db.tenant_id]
            if status:
                clauses.append("status = ?")
                params.append(status)
            if str(q or "").strip():
                clauses.append("name LIKE ?")
                params.append(f"%{str(q).strip()}%")
            rows = db.query(
                f"SELECT {_POLICY_COLUMNS} FROM ops_file_watermark_policy "
                f"WHERE {' AND '.join(clauses)} ORDER BY priority ASC, updated_at DESC",
                tuple(params),
            )
            items = [_policy_response(db, db.tenant_id, str(row[0])) for row in rows]
            return JSONResponse({
                "items": items, "total": len(items),
                "available": watermark_details_confirmed(),
            })

    @router.post("/api/ops/files/watermark-policies")
    async def ops_create_watermark_policy(request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.file.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.file.watermark_create", "watermark_policy")
            if cached is not None:
                return JSONResponse(cached)
            body = await read_json(request)
            name = str(body.get("name") or "").strip()
            if not name or len(name) > 100:
                return error_response("策略名称须为 1-100 字符")
            scope_type = str(body.get("scope_type") or "global")
            if scope_type not in WATERMARK_SCOPE_TYPES:
                return error_response(f"scope_type 仅支持：{'|'.join(WATERMARK_SCOPE_TYPES)}")
            scope_value = body.get("scope_value") if isinstance(body.get("scope_value"), dict) else {}
            client_types = body.get("client_types") or []
            if not isinstance(client_types, list) or any(c not in WATERMARK_CLIENT_TYPES for c in client_types):
                return error_response(f"client_types 仅支持：{'|'.join(WATERMARK_CLIENT_TYPES)}")
            file_types = body.get("file_types") or []
            if not isinstance(file_types, list) or any(
                str(f).lower() not in WATERMARK_SUPPORTED_TYPES for f in file_types
            ):
                return error_response(
                    f"file_types 仅支持：{'|'.join(WATERMARK_SUPPORTED_TYPES)}（其余类型待渲染确认）"
                )
            priority = int(body.get("priority") or 100)
            if priority < 1 or priority > 1000:
                return error_response("priority 须在 1-1000 之间")
            template, template_error = _validate_template(str(body.get("content_template") or ""))
            if template_error:
                return error_response(template_error)
            style, style_error = _validate_style(body.get("style") or body.get("style_json"))
            if style_error:
                return error_response(style_error)
            policy_id = new_id()
            version_id = new_id()
            now = _now_iso()
            db.execute(
                "INSERT INTO ops_file_watermark_policy "
                "(policy_id, tenant_id, name, scope_type, scope_value_json, client_types_json, "
                "file_types_json, priority, status, active_version_id, created_by, updated_by, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?, 'draft', '', ?,?,?,?)",
                (
                    policy_id, db.tenant_id, name, scope_type, json_dump(scope_value),
                    json_dump(list(dict.fromkeys(client_types))),
                    json_dump([str(x).lower() for x in file_types]),
                    priority, context["account"]["username"],
                    context["account"]["username"], now, now,
                ),
            )
            db.execute(
                "INSERT INTO ops_file_watermark_version "
                "(version_id, policy_id, tenant_id, version_no, content_template, style_json, "
                "status, effective_at, published_by, published_at, note, created_by, created_at) "
                "VALUES (?,?,?,?,?,?, 'draft', NULL, '', NULL, ?, ?, ?)",
                (
                    version_id, policy_id, db.tenant_id, 1, template or "",
                    json_dump(style or {}), str(body.get("note") or "")[:500],
                    context["account"]["username"], now,
                ),
            )
            item = _policy_response(db, db.tenant_id, policy_id)
            audit(db, request, context, action="ops.file.watermark_create",
                  target_type="watermark_policy", target_id=policy_id, reason=reason,
                  after={"name": name, "scope_type": scope_type, "priority": priority,
                         "file_types": item["file_types"], "version_no": 1,
                         "available": watermark_details_confirmed()})
            response = {"policy": item}
            idem_put(db, idem, "ops.file.watermark_create", "watermark_policy", response)
            return JSONResponse(response)

    @router.get("/api/ops/files/watermark-policies/{policy_id}")
    async def ops_get_watermark_policy(policy_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            if _get_policy_row(db, db.tenant_id, policy_id) is None:
                return error_response("水印策略不存在", status_code=404)
            item = _policy_response(db, db.tenant_id, policy_id)
            versions_rows = db.query(
                f"SELECT {_VERSION_COLUMNS} FROM ops_file_watermark_version "
                "WHERE tenant_id = ? AND policy_id = ? ORDER BY version_no DESC",
                (db.tenant_id, policy_id),
            )
            item["versions"] = [_version_dict(row) for row in versions_rows]
            return JSONResponse({"policy": item})

    @router.patch("/api/ops/files/watermark-policies/{policy_id}")
    async def ops_patch_watermark_policy(policy_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.file.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.file.watermark_update", policy_id)
            if cached is not None:
                return JSONResponse(cached)
            row = _get_policy_row(db, db.tenant_id, policy_id)
            if row is None:
                return error_response("水印策略不存在", status_code=404)
            before = _policy_dict(row)
            if before["status"] == "archived":
                return error_response("归档策略不可编辑", code="watermark_policy_archived", status_code=409)
            body = await read_json(request)
            updates: dict[str, Any] = {}
            if "name" in body:
                name = str(body.get("name") or "").strip()
                if not name or len(name) > 100:
                    return error_response("策略名称须为 1-100 字符")
                updates["name"] = name
            if "scope_type" in body:
                scope_type = str(body.get("scope_type") or "")
                if scope_type not in WATERMARK_SCOPE_TYPES:
                    return error_response(f"scope_type 仅支持：{'|'.join(WATERMARK_SCOPE_TYPES)}")
                updates["scope_type"] = scope_type
            if "scope_value" in body:
                scope_value = body.get("scope_value") if isinstance(body.get("scope_value"), dict) else {}
                updates["scope_value_json"] = json_dump(scope_value)
            if "client_types" in body:
                client_types = body.get("client_types")
                if not isinstance(client_types, list) or any(c not in WATERMARK_CLIENT_TYPES for c in client_types):
                    return error_response(f"client_types 仅支持：{'|'.join(WATERMARK_CLIENT_TYPES)}")
                updates["client_types_json"] = json_dump(list(dict.fromkeys(client_types)))
            if "file_types" in body:
                file_types = body.get("file_types")
                if not isinstance(file_types, list) or any(
                    str(f).lower() not in WATERMARK_SUPPORTED_TYPES for f in file_types
                ):
                    return error_response(f"file_types 仅支持：{'|'.join(WATERMARK_SUPPORTED_TYPES)}")
                updates["file_types_json"] = json_dump([str(x).lower() for x in file_types])
            if "priority" in body:
                priority = int(body.get("priority") or 100)
                if priority < 1 or priority > 1000:
                    return error_response("priority 须在 1-1000 之间")
                updates["priority"] = priority
            version_updates = False
            template = ""
            style: dict[str, Any] = {}
            note = ""
            if any(key in body for key in ("content_template", "style", "style_json", "note")):
                version_updates = True
                draft = _draft_version(db, db.tenant_id, policy_id)
                if draft is None:
                    latest = _latest_version(db, db.tenant_id, policy_id)
                    base = latest or {}
                    template_raw = body.get("content_template", base.get("content_template", ""))
                    style_raw = body.get("style", body.get("style_json", base.get("style") or {}))
                    note = str(body.get("note", base.get("note") or ""))[:500]
                    max_no = int(
                        db.query(
                            "SELECT COALESCE(MAX(version_no), 0) FROM ops_file_watermark_version "
                            "WHERE tenant_id = ? AND policy_id = ?",
                            (db.tenant_id, policy_id),
                        )[0][0] or 0
                    )
                    template, template_error = _validate_template(str(template_raw or ""))
                    if template_error:
                        return error_response(template_error)
                    style, style_error = _validate_style(style_raw)
                    if style_error:
                        return error_response(style_error)
                    db.execute(
                        "INSERT INTO ops_file_watermark_version "
                        "(version_id, policy_id, tenant_id, version_no, content_template, style_json, "
                        "status, effective_at, published_by, published_at, note, created_by, created_at) "
                        "VALUES (?,?,?,?,?,?, 'draft', NULL, '', NULL, ?, ?, ?)",
                        (new_id(), policy_id, db.tenant_id, max_no + 1, template or "",
                         json_dump(style or {}), note, context["account"]["username"], _now_iso()),
                    )
                else:
                    template = str(body.get("content_template", draft.get("content_template") or ""))
                    template, template_error = _validate_template(template)
                    if template_error:
                        return error_response(template_error)
                    style_raw = body.get("style", body.get("style_json", draft.get("style") or {}))
                    style, style_error = _validate_style(style_raw)
                    if style_error:
                        return error_response(style_error)
                    note = str(body.get("note", draft.get("note") or ""))[:500]
                    db.execute(
                        "UPDATE ops_file_watermark_version SET content_template = ?, style_json = ?, note = ? "
                        "WHERE version_id = ? AND tenant_id = ? AND status = 'draft'",
                        (template, json_dump(style or {}), note, draft["version_id"], db.tenant_id),
                    )
            if not updates and not version_updates:
                return error_response("没有可更新的字段")
            now = _now_iso()
            updates["updated_by"] = context["account"]["username"]
            updates["updated_at"] = now
            sets = ", ".join(f"{key} = ?" for key in updates)
            db.execute(
                f"UPDATE ops_file_watermark_policy SET {sets} WHERE policy_id = ? AND tenant_id = ?",
                (*updates.values(), policy_id, db.tenant_id),
            )
            item = _policy_response(db, db.tenant_id, policy_id)
            audit(db, request, context, action="ops.file.watermark_update",
                  target_type="watermark_policy", target_id=policy_id, reason=reason,
                  before={"name": before["name"], "priority": before["priority"],
                          "status": before["status"]},
                  after={"name": item["name"], "priority": item["priority"],
                         "status": item["status"], "draft_version_no":
                         (item.get("draft_version") or {}).get("version_no")})
            response = {"policy": item}
            idem_put(db, idem, "ops.file.watermark_update", policy_id, response)
            return JSONResponse(response)

    @router.get("/api/ops/files/watermark-policies/{policy_id}/versions")
    async def ops_watermark_versions(policy_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            rows = db.query(
                f"SELECT {_VERSION_COLUMNS} FROM ops_file_watermark_version "
                "WHERE tenant_id = ? AND policy_id = ? ORDER BY version_no DESC",
                (db.tenant_id, policy_id),
            )
            items = [_version_dict(row) for row in rows]
            return JSONResponse({"items": items, "total": len(items)})

    @router.get("/api/ops/files/watermark-policies/{policy_id}/versions/{version_id}")
    async def ops_watermark_version_detail(
        policy_id: str, version_id: str, request: Request,
    ) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            rows = db.query(
                f"SELECT {_VERSION_COLUMNS} FROM ops_file_watermark_version "
                "WHERE tenant_id = ? AND policy_id = ? AND version_id = ? LIMIT 1",
                (db.tenant_id, policy_id, version_id),
            )
            if not rows:
                return error_response("水印版本不存在", status_code=404)
            return JSONResponse({"version": _version_dict(rows[0])})

    @router.post("/api/ops/files/watermark-policies/{policy_id}/preview")
    async def ops_watermark_preview(policy_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            if _get_policy_row(db, db.tenant_id, policy_id) is None:
                return error_response("水印策略不存在", status_code=404)
            body = await read_json(request)
            draft = _draft_version(db, db.tenant_id, policy_id)
            latest = _latest_version(db, db.tenant_id, policy_id)
            base = draft or latest or {}
            if not watermark_details_confirmed():
                return JSONResponse({
                    "available": False,
                    "reason": "watermark_details_pending",
                    "preview_text": "",
                    "note": "水印细则未确认：不生成预览、不硬编码水印规则；仅可配置结构。",
                })
            template_raw = body.get("content_template", base.get("content_template") or "")
            template, template_error = _validate_template(str(template_raw or ""))
            if template_error:
                return error_response(template_error)
            style_raw = body.get("style", body.get("style_json", base.get("style") or {}))
            style, style_error = _validate_style(style_raw)
            if style_error:
                return error_response(style_error)
            sample_context = user_watermark_context(db, db.tenant_id, "sample-user")
            sample_context["display_name"] = "示例用户"
            sample_context["username_masked"] = "138****0000"
            sample_context["user_id_short"] = "sample01"
            preview_text = render_watermark_text(
                "示例输出文件正文第一行\n示例输出文件正文第二行",
                content_template=template or "", style=style or {}, context=sample_context,
            )
            return JSONResponse({
                "available": True,
                "preview_text": preview_text,
                "sample_context": sample_context,
                "note": "预览效果，实际以导出文件为准；水印由后端导出链路真实应用，非前端 DOM 覆盖。",
            })

    async def _publish_or_rollback(
        policy_id: str, request: Request, *, action: str, rollback_version_id: str = "",
    ) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.file.publish", reauth=True)
            if error is not None:
                return error
            if not watermark_details_confirmed():
                return error_response(
                    "水印细则未确认：当前仅提供配置结构/未开通，暂不可发布水印策略",
                    code="watermark_details_pending", status_code=409,
                )
            idem = idem_key(request)
            cached = idem_get(db, idem, action, policy_id)
            if cached is not None:
                return JSONResponse(cached)
            row = _get_policy_row(db, db.tenant_id, policy_id)
            if row is None:
                return error_response("水印策略不存在", status_code=404)
            policy = _policy_dict(row)
            now = _now_iso()
            if rollback_version_id:
                target_rows = db.query(
                    f"SELECT {_VERSION_COLUMNS} FROM ops_file_watermark_version "
                    "WHERE tenant_id = ? AND policy_id = ? AND version_id = ? LIMIT 1",
                    (db.tenant_id, policy_id, rollback_version_id),
                )
                if not target_rows:
                    return error_response("目标历史版本不存在", status_code=404)
                target = _version_dict(target_rows[0])
                if target["status"] == "draft":
                    return error_response("草稿版本不可回滚，请先发布", code="watermark_version_draft",
                                          status_code=409)
                template = str(target.get("content_template") or "")
                style = target.get("style") or {}
                note = f"回滚自版本 v{target['version_no']}"
            else:
                draft = _draft_version(db, db.tenant_id, policy_id)
                if draft is None:
                    return error_response("没有待发布的草稿版本", code="watermark_no_draft", status_code=409)
                template = str(draft.get("content_template") or "")
                style = draft.get("style") or {}
                note = str(draft.get("note") or "")
            template_clean, template_error = _validate_template(template)
            if template_error:
                return error_response(template_error)
            style_clean, style_error = _validate_style(style)
            if style_error:
                return error_response(style_error)
            file_types = policy.get("file_types") or []
            if not file_types:
                return error_response("发布前需配置至少一个支持的文件类型", code="watermark_file_types_empty")
            max_no = int(
                db.query(
                    "SELECT COALESCE(MAX(version_no), 0) FROM ops_file_watermark_version "
                    "WHERE tenant_id = ? AND policy_id = ?",
                    (db.tenant_id, policy_id),
                )[0][0] or 0
            )
            previous_active = policy.get("active_version_id") or ""
            db.execute(
                "UPDATE ops_file_watermark_version SET status = 'archived' "
                "WHERE tenant_id = ? AND policy_id = ? AND status = 'published'",
                (db.tenant_id, policy_id),
            )
            new_version_id = new_id()
            db.execute(
                "INSERT INTO ops_file_watermark_version "
                "(version_id, policy_id, tenant_id, version_no, content_template, style_json, "
                "status, effective_at, published_by, published_at, note, created_by, created_at) "
                "VALUES (?,?,?,?,?,?, 'published', ?, ?, ?, ?, ?, ?)",
                (
                    new_version_id, policy_id, db.tenant_id, max_no + 1, template,
                    json_dump(style_clean or {}), now, context["account"]["username"], now,
                    note[:500], context["account"]["username"], now,
                ),
            )
            db.execute(
                "UPDATE ops_file_watermark_policy SET status = 'active', active_version_id = ?, "
                "updated_by = ?, updated_at = ? WHERE policy_id = ? AND tenant_id = ?",
                (new_version_id, context["account"]["username"], now, policy_id, db.tenant_id),
            )
            item = _policy_response(db, db.tenant_id, policy_id)
            audit(
                db, request, context, action=action,
                target_type="watermark_policy", target_id=policy_id, reason=reason,
                before={"status": policy["status"], "active_version_id": previous_active},
                after={"status": item["status"], "active_version_id": new_version_id,
                       "version_no": max_no + 1, "scope_type": item["scope_type"],
                       "file_types": item["file_types"], "priority": item["priority"]},
            )
            response = {"policy": item, "version_id": new_version_id, "version_no": max_no + 1}
            idem_put(db, idem, action, policy_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/files/watermark-policies/{policy_id}/publish")
    async def ops_publish_watermark(policy_id: str, request: Request) -> JSONResponse:
        return await _publish_or_rollback(policy_id, request, action="ops.file.watermark_publish")

    @router.post("/api/ops/files/watermark-policies/{policy_id}/rollback")
    async def ops_rollback_watermark(policy_id: str, request: Request) -> JSONResponse:
        body = await read_json(request)
        version_id = str(body.get("version_id") or "").strip()
        if not version_id:
            return error_response("需提供 version_id")
        return await _publish_or_rollback(
            policy_id, request, action="ops.file.watermark_rollback",
            rollback_version_id=version_id,
        )

    async def _policy_status_change(policy_id: str, request: Request, *, target: str) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.file.publish", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            action = f"ops.file.watermark_{target}"
            cached = idem_get(db, idem, action, policy_id)
            if cached is not None:
                return JSONResponse(cached)
            row = _get_policy_row(db, db.tenant_id, policy_id)
            if row is None:
                return error_response("水印策略不存在", status_code=404)
            before = _policy_dict(row)
            if before["status"] == "archived" and target != "archived":
                return error_response("归档策略不可恢复", code="watermark_policy_archived", status_code=409)
            now = _now_iso()
            db.execute(
                "UPDATE ops_file_watermark_policy SET status = ?, updated_by = ?, updated_at = ? "
                "WHERE policy_id = ? AND tenant_id = ?",
                (target, context["account"]["username"], now, policy_id, db.tenant_id),
            )
            item = _policy_response(db, db.tenant_id, policy_id)
            audit(db, request, context, action=action, target_type="watermark_policy",
                  target_id=policy_id, reason=reason,
                  before={"status": before["status"]}, after={"status": item["status"]})
            response = {"policy": item}
            idem_put(db, idem, action, policy_id, response)
            return JSONResponse(response)

    @router.post("/api/ops/files/watermark-policies/{policy_id}/disable")
    async def ops_disable_watermark(policy_id: str, request: Request) -> JSONResponse:
        return await _policy_status_change(policy_id, request, target="disabled")

    @router.post("/api/ops/files/watermark-policies/{policy_id}/archive")
    async def ops_archive_watermark(policy_id: str, request: Request) -> JSONResponse:
        return await _policy_status_change(policy_id, request, target="archived")

    # ================================================= 文件策略
    @router.get("/api/ops/files/policies")
    async def ops_get_file_policies(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            return JSONResponse({
                "schema": list(FILE_POLICY_SCHEMA),
                "values": _file_policy_values(db, db.tenant_id),
                "note": "策略值由运营配置，未配置保持 null（不写死默认值）；上传大小上限在消费端上传入口真实校验，回收站保留天数由清理任务读取。",
            })

    @router.put("/api/ops/files/policies")
    async def ops_put_file_policies(request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.file.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.file.policies_update", "file_policies")
            if cached is not None:
                return JSONResponse(cached)
            body = await read_json(request)
            values, value_error = _validate_file_policy_values(body.get("values", body))
            if value_error:
                return error_response(value_error)
            before = _file_policy_values(db, db.tenant_id)
            now = _now_iso()
            for key, value in (values or {}).items():
                existing = db.query(
                    "SELECT version FROM ops_file_policy WHERE tenant_id = ? AND policy_key = ? LIMIT 1",
                    (db.tenant_id, key),
                )
                if existing:
                    db.execute(
                        "UPDATE ops_file_policy SET value_json = ?, version = version + 1, "
                        "status = 'active', updated_by = ?, updated_at = ? "
                        "WHERE tenant_id = ? AND policy_key = ?",
                        (json_dump(value), context["account"]["username"], now, db.tenant_id, key),
                    )
                else:
                    db.execute(
                        "INSERT INTO ops_file_policy "
                        "(policy_key, tenant_id, value_json, version, status, updated_by, created_at, updated_at) "
                        "VALUES (?,?,?,1,'active',?,?,?)",
                        (key, db.tenant_id, json_dump(value), context["account"]["username"], now, now),
                    )
            after = _file_policy_values(db, db.tenant_id)
            audit(db, request, context, action="ops.file.policies_update",
                  target_type="file_policy", target_id="file_policies", reason=reason,
                  before=before, after=after)
            response = {"schema": list(FILE_POLICY_SCHEMA), "values": after}
            idem_put(db, idem, "ops.file.policies_update", "file_policies", response)
            return JSONResponse(response)

    # ================================================= 导出任务与存储概览
    _EXPORT_JOB_TYPES = ("file_export", "export_file", "export")
    _SAFE_PAYLOAD_KEYS = ("format", "client", "file_type", "file_size", "size", "error_code", "export_type")

    def _export_job_dict(row: tuple[Any, ...]) -> dict[str, Any]:
        item = dict(zip(
            ("job_id", "job_type", "biz_key", "status", "payload_json", "attempts",
             "max_attempts", "last_error", "created_at", "updated_at", "dead_letter_reason"),
            row,
        ))
        payload = json_load(item.pop("payload_json", "{}"), {})
        safe_payload = {}
        if isinstance(payload, dict):
            for key in _SAFE_PAYLOAD_KEYS:
                if key in payload and not isinstance(payload[key], (dict, list)):
                    safe_payload[key] = payload[key]
        item["payload"] = safe_payload
        item["last_error"] = str(item.get("last_error") or "")[:300]
        return item

    @router.get("/api/ops/files/export-tasks")
    async def ops_list_export_tasks(
        request: Request, status: str = "", job_type: str = "",
        page: int = 1, page_size: int = 20,
    ) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            page_no = max(1, int(page or 1))
            size = max(1, min(int(page_size or 20), 100))
            clauses = ["tenant_id = ?"]
            params: list[Any] = [db.tenant_id]
            if job_type:
                clauses.append("job_type = ?")
                params.append(job_type)
            else:
                clauses.append(f"job_type IN ({','.join('?' for _ in _EXPORT_JOB_TYPES)})")
                params.extend(_EXPORT_JOB_TYPES)
            if status:
                clauses.append("status = ?")
                params.append(status)
            where = " AND ".join(clauses)
            total = int(db.query(f"SELECT COUNT(*) FROM background_job WHERE {where}", tuple(params))[0][0] or 0)
            rows = db.query(
                "SELECT job_id, job_type, biz_key, status, payload_json, attempts, max_attempts, "
                "last_error, created_at, updated_at, dead_letter_reason FROM background_job "
                f"WHERE {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (*params, size, (page_no - 1) * size),
            )
            items = [_export_job_dict(row) for row in rows]
            return JSONResponse({"items": items, "total": total, "page": page_no, "page_size": size,
                                 "note": "仅导出任务元数据，不返回用户私人文件内容/路径/下载链接。"})

    @router.get("/api/ops/files/export-tasks/{job_id}")
    async def ops_get_export_task(job_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            rows = db.query(
                "SELECT job_id, job_type, biz_key, status, payload_json, attempts, max_attempts, "
                "last_error, created_at, updated_at, dead_letter_reason FROM background_job "
                "WHERE tenant_id = ? AND job_id = ? LIMIT 1",
                (db.tenant_id, job_id),
            )
            if not rows:
                return error_response("导出任务不存在", status_code=404)
            return JSONResponse({"task": _export_job_dict(rows[0])})

    @router.post("/api/ops/files/export-tasks/{job_id}/retry")
    async def ops_retry_export_task(job_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = write_guard(db, request, "ops.file.manage", reauth=True)
            if error is not None:
                return error
            idem = idem_key(request)
            cached = idem_get(db, idem, "ops.file.export_retry", job_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                "SELECT job_id, job_type, biz_key, status, payload_json, attempts, max_attempts, "
                "last_error, created_at, updated_at, dead_letter_reason FROM background_job "
                "WHERE tenant_id = ? AND job_id = ? LIMIT 1",
                (db.tenant_id, job_id),
            )
            if not rows:
                return error_response("导出任务不存在", status_code=404)
            task = _export_job_dict(rows[0])
            if task["status"] not in ("failed", "dead_letter"):
                return error_response("仅失败/死信任务可重试", code="export_task_not_retryable",
                                      status_code=409)
            now = _now_iso()
            db.execute(
                "UPDATE background_job SET status = 'pending', attempts = 0, last_error = '', "
                "run_at = ?, lease_owner = '', lease_expires_at = NULL, dead_letter_at = NULL, "
                "dead_letter_reason = '', updated_at = ? "
                "WHERE job_id = ? AND tenant_id = ? AND status IN ('failed','dead_letter')",
                (now, now, job_id, db.tenant_id),
            )
            try:
                db.execute(
                    "INSERT INTO background_job_event "
                    "(event_id, job_id, tenant_id, from_status, to_status, attempts, worker, detail, created_at) "
                    "VALUES (?,?,?,?, 'pending', 0, 'ops', 'manual_retry', ?)",
                    (new_id(), job_id, db.tenant_id, task["status"], now),
                )
            except Exception:  # noqa: BLE001
                pass
            audit(db, request, context, action="ops.file.export_task_retry",
                  target_type="export_task", target_id=job_id, reason=reason,
                  before={"status": task["status"]}, after={"status": "pending"})
            response = {"job_id": job_id, "status": "pending", "retried": True}
            idem_put(db, idem, "ops.file.export_retry", job_id, response)
            return JSONResponse(response)

    @router.get("/api/ops/files/storage-overview")
    async def ops_storage_overview(request: Request) -> JSONResponse:
        with _ops_db() as db:
            _context, error = guard(db, request, "ops.file.read")
            if error is not None:
                return error
            by_type: dict[str, dict[str, int]] = {}
            by_month: dict[str, dict[str, int]] = {}
            total_files = 0
            total_bytes = 0

            def _add(content_type: str, size: int, created_at: str) -> None:
                nonlocal total_files, total_bytes
                total_files += 1
                total_bytes += max(0, int(size or 0))
                ctype = str(content_type or "application/octet-stream")[:64]
                bucket = by_type.setdefault(ctype, {"count": 0, "bytes": 0})
                bucket["count"] += 1
                bucket["bytes"] += max(0, int(size or 0))
                month = str(created_at or "")[:7] or "unknown"
                mb = by_month.setdefault(month, {"count": 0, "bytes": 0})
                mb["count"] += 1
                mb["bytes"] += max(0, int(size or 0))

            project_rows = []
            try:
                project_rows = db.query(
                    "SELECT COALESCE(content_type, ''), COALESCE(size, 0), COALESCE(created_at, '') "
                    "FROM project_file WHERE tenant_id = ? AND deleted_at IS NULL",
                    (db.tenant_id,),
                )
                for ctype, size, created_at in project_rows:
                    _add(str(ctype), int(size or 0), str(created_at))
            except Exception:  # noqa: BLE001
                pass
            knowledge_files = 0
            try:
                doc_rows = db.query(
                    "SELECT COALESCE(mime_type, ''), COALESCE(file_size, 0), COALESCE(created_at, '') "
                    "FROM knowledge_document_version WHERE tenant_id = ?",
                    (db.tenant_id,),
                )
                for ctype, size, created_at in doc_rows:
                    knowledge_files += 1
                    _add(str(ctype), int(size or 0), str(created_at))
            except Exception:  # noqa: BLE001
                pass
            watermark_applied = 0
            try:
                watermark_applied = int(
                    db.query(
                        "SELECT COUNT(*) FROM ops_file_watermark_apply_log WHERE tenant_id = ?",
                        (db.tenant_id,),
                    )[0][0] or 0
                )
            except Exception:  # noqa: BLE001
                pass
            export_stats = {"total": 0, "succeeded": 0, "failed": 0, "dead_letter": 0,
                            "pending": 0, "success_rate": None}
            try:
                export_rows = db.query(
                    "SELECT status, COUNT(*) FROM background_job WHERE tenant_id = ? "
                    f"AND job_type IN ({','.join('?' for _ in _EXPORT_JOB_TYPES)}) GROUP BY status",
                    (db.tenant_id, *_EXPORT_JOB_TYPES),
                )
                for status_value, count in export_rows:
                    count_int = int(count or 0)
                    export_stats["total"] += count_int
                    key = str(status_value or "")
                    if key in export_stats:
                        export_stats[key] += count_int
                done = export_stats["succeeded"] + export_stats["failed"] + export_stats["dead_letter"]
                if done > 0:
                    export_stats["success_rate"] = round(export_stats["succeeded"] / done * 100, 1)
            except Exception:  # noqa: BLE001
                pass
            try:
                storage = get_storage_adapter().status()
            except StorageAdapterError as exc:
                storage = {"backend": "unavailable", "available": False, "error": str(exc)}
            return JSONResponse({
                "available": True,
                "has_data": total_files > 0,
                "totals": {"file_count": total_files, "total_bytes": total_bytes},
                "counts": {"project_files": len(project_rows), "knowledge_document_versions": knowledge_files},
                "by_content_type": [
                    {"content_type": key, "count": val["count"], "bytes": val["bytes"]}
                    for key, val in sorted(by_type.items(), key=lambda kv: kv[1]["bytes"], reverse=True)[:20]
                ],
                "by_month": [
                    {"month": key, "count": val["count"], "bytes": val["bytes"]}
                    for key, val in sorted(by_month.items(), reverse=True)[:12]
                ],
                "watermark_applied_total": watermark_applied,
                "export_tasks": export_stats,
                "storage": storage,
                "vector": vector_backend_status(),
                "note": "仅聚合脱敏统计，不含用户私人文件正文/路径/下载入口，不展示预览内容。",
            })

    return router
