"""O5 知识场景与知识库领域服务（独立领域表，不与旧员工知识库混用）。

覆盖 V1.1 01/02 文档：
- 场景/知识库 CRUD 与生命周期（draft/active/disabled/archived）；
- metadata_schema 与 retrieval_config 的校验、分层合并、不可变版本与回滚；
- KnowledgeScope 可信作用域对象与统一 O5Error。
"""

from __future__ import annotations

import base64
import json
import os
import re
import uuid
from datetime import date, datetime, timezone
from typing import Any

# ---------------------------------------------------------------- 常量/枚举
SCENE_STATUSES = ("draft", "active", "disabled", "archived")
BASE_STATUSES = ("active", "disabled", "archived")
BASE_TYPES = ("document", "structured", "mixed")
DOCUMENT_SOURCES = ("upload", "import", "url", "api", "system")
DOCUMENT_STATUSES = (
    "uploaded", "queued", "processing", "ready", "failed", "paused", "deleted",
)
VERSION_STATUSES = ("uploaded", "processing", "ready", "failed", "superseded")
INGEST_STATUSES = (
    "queued", "parsing", "chunking", "embedding", "indexing",
    "succeeded", "failed", "cancelled", "dead_letter",
)
INGEST_ACTIVE_STATUSES = ("queued", "parsing", "chunking", "embedding", "indexing")
RETRIEVAL_HEALTH = ("pending", "healthy", "degraded", "unavailable")

_SCENE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_BASE_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_FIELD_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CONTENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")

RESERVED_FIELD_KEYS = frozenset({
    "tenant_id", "scene_id", "knowledge_base_id", "document_id", "document_version_id",
    "version_id", "chunk_id", "chunk_no", "current_version_id", "blob_key",
    "storage_backend", "content_sha256", "created_at", "updated_at", "created_by",
    "updated_by", "deleted_at", "status", "system",
})

ALLOWED_FIELD_TYPES = ("string", "text", "integer", "number", "boolean", "enum", "date", "datetime")
ALLOWED_FIELD_KEYS = frozenset({
    "key", "label", "type", "required", "options", "max_length", "description",
})

RETRIEVAL_CONFIG_KEYS = frozenset({
    "mode", "top_k", "candidate_k", "rrf_k", "vector_weight", "keyword_weight",
    "rerank", "filters", "citation",
})
RETRIEVAL_MODES = ("hybrid", "vector", "keyword")
RERANK_KEYS = frozenset({"enabled", "provider", "model", "api_url", "timeout", "top_n"})
CITATION_KEYS = frozenset({"enabled", "include_locator"})

PLATFORM_DEFAULT_RETRIEVAL_CONFIG: dict[str, Any] = {
    "mode": "hybrid",
    "top_k": 8,
    "candidate_k": 30,
    "rrf_k": 60,
    "vector_weight": 1.0,
    "keyword_weight": 1.0,
    "rerank": {"enabled": False, "provider": "none", "top_n": 8},
    "filters": {"metadata": {}},
    "citation": {"enabled": True, "include_locator": True},
}
PLATFORM_DEFAULT_METADATA_SCHEMA: dict[str, Any] = {"fields": []}


def platform_tenant() -> str:
    """平台默认租户（Q6）：由服务端配置注入，不在业务代码散落硬编码。"""
    raw = (
        os.environ.get("CQ_PRODUCT_TENANT")
        or os.environ.get("CQ_TENANT_KEY")
        or "default"
    ).strip()
    return raw or "default"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def iso_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat() if value.tzinfo else value.replace(tzinfo=timezone.utc).isoformat()
    return str(value)


def loads(raw: Any, default: Any = None) -> Any:
    if raw is None or raw == "":
        return {} if default is None else default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return {} if default is None else default


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def new_id() -> str:
    return uuid.uuid4().hex


class O5Error(Exception):
    """O5 稳定错误（API 层统一转换为 {error:{code,message,details}}）。"""

    def __init__(
        self,
        code: str,
        message: str = "",
        status: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.status = status
        self.details = details or {}


class KnowledgeScope:
    """可信知识作用域：只在运营 session 或 Agent 认证后构造，不接受请求体构造。"""

    __slots__ = ("tenant_id", "scene_id", "knowledge_base_id")

    def __init__(self, tenant_id: str, scene_id: str, knowledge_base_id: str) -> None:
        if not tenant_id or not scene_id or not knowledge_base_id:
            raise ValueError("KnowledgeScope 参数不能为空")
        object.__setattr__(self, "tenant_id", str(tenant_id))
        object.__setattr__(self, "scene_id", str(scene_id))
        object.__setattr__(self, "knowledge_base_id", str(knowledge_base_id))

    def __setattr__(self, name: str, value: Any) -> None:  # pragma: no cover - 冻结对象
        raise AttributeError("KnowledgeScope 不可修改")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, KnowledgeScope):
            return NotImplemented
        return (
            self.tenant_id == other.tenant_id
            and self.scene_id == other.scene_id
            and self.knowledge_base_id == other.knowledge_base_id
        )

    def __hash__(self) -> int:
        return hash((self.tenant_id, self.scene_id, self.knowledge_base_id))

    def __repr__(self) -> str:
        return (
            f"KnowledgeScope(tenant_id={self.tenant_id!r}, scene_id={self.scene_id!r}, "
            f"knowledge_base_id={self.knowledge_base_id!r})"
        )

    def fts_collection(self) -> str:
        return f"{self.tenant_id}:{self.scene_id}:{self.knowledge_base_id}"

    def as_dict(self) -> dict[str, str]:
        return {
            "tenant_id": self.tenant_id,
            "scene_id": self.scene_id,
            "knowledge_base_id": self.knowledge_base_id,
        }


# ---------------------------------------------------------------- 分页游标
def encode_cursor(offset: int) -> str:
    raw = json.dumps({"offset": max(0, int(offset))}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str | None) -> int:
    text = str(cursor or "").strip()
    if not text:
        return 0
    try:
        raw = base64.urlsafe_b64decode(text.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        offset = int(data.get("offset", 0))
        if offset < 0:
            raise ValueError
        return offset
    except Exception as exc:  # noqa: BLE001
        raise O5Error("KNOWLEDGE_INVALID_CURSOR", "分页 cursor 不合法", 422) from exc


def page_limit(limit: Any) -> int:
    try:
        value = int(limit if limit is not None else 20)
    except (TypeError, ValueError):
        value = 20
    return max(1, min(value, 100))


# ---------------------------------------------------------------- 校验
def validate_scene_key(value: str) -> str:
    key = str(value or "").strip()
    if not _SCENE_KEY_RE.fullmatch(key):
        raise O5Error(
            "KNOWLEDGE_INVALID_SCENE_KEY",
            "scene_key 仅支持 2-64 位小写字母、数字、-、_",
            422,
        )
    return key


def validate_base_key(value: str) -> str:
    key = str(value or "").strip()
    if not _BASE_KEY_RE.fullmatch(key):
        raise O5Error(
            "KNOWLEDGE_INVALID_BASE_KEY",
            "base_key 仅支持 2-64 位小写字母、数字、-、_",
            422,
        )
    return key


def validate_name(value: str, label: str = "name", *, max_len: int = 100) -> str:
    text = str(value or "").strip()
    if not text:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{label} 不能为空", 422)
    if len(text) > max_len:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"{label} 不能超过 {max_len} 字", 422)
    return text


def validate_description(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) > 2000:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "description 不能超过 2000 字", 422)
    return text


def validate_icon(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) > 64:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "icon 不能超过 64 字", 422)
    if "<" in text or ">" in text:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "icon 不合法", 422)
    return text


def validate_content_type(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not _CONTENT_TYPE_RE.fullmatch(text):
        raise O5Error(
            "KNOWLEDGE_INVALID_CONTENT_TYPE",
            "content_type 仅支持小写字母/数字/_.:-，最长 64 字",
            422,
        )
    return text


def validate_source(value: Any, *, default: str = "upload") -> str:
    text = str(value or default).strip() or default
    if text not in DOCUMENT_SOURCES:
        raise O5Error(
            "KNOWLEDGE_INVALID_SOURCE",
            f"source 仅支持 {'/'.join(DOCUMENT_SOURCES)}",
            422,
        )
    return text


def validate_metadata_schema(schema: Any) -> dict[str, Any]:
    """校验 metadata_schema，返回规范化结构 {fields:[...]}。"""
    if schema is None:
        return {"fields": []}
    if not isinstance(schema, dict):
        raise O5Error("KNOWLEDGE_SCHEMA_INVALID", "metadata_schema 必须为对象", 422)
    unknown = set(schema) - {"fields", "version", "description"}
    if unknown:
        raise O5Error(
            "KNOWLEDGE_SCHEMA_INVALID",
            f"metadata_schema 含未知字段: {', '.join(sorted(unknown))}",
            422,
        )
    fields = schema.get("fields", [])
    if not isinstance(fields, list):
        raise O5Error("KNOWLEDGE_SCHEMA_INVALID", "fields 必须为数组", 422)
    if len(fields) > 100:
        raise O5Error("KNOWLEDGE_SCHEMA_INVALID", "字段数量不能超过 100", 422)
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in fields:
        if not isinstance(item, dict):
            raise O5Error("KNOWLEDGE_SCHEMA_INVALID", "字段定义必须为对象", 422)
        bad = set(item) - ALLOWED_FIELD_KEYS
        if bad:
            raise O5Error(
                "KNOWLEDGE_SCHEMA_INVALID",
                f"字段定义含未知属性: {', '.join(sorted(bad))}",
                422,
            )
        key = str(item.get("key") or "").strip()
        if not _FIELD_KEY_RE.fullmatch(key):
            raise O5Error("KNOWLEDGE_SCHEMA_INVALID", f"字段 key 不合法: {key}", 422)
        if key in RESERVED_FIELD_KEYS or key.startswith("_"):
            raise O5Error("KNOWLEDGE_SCHEMA_INVALID", f"字段 key 为系统保留: {key}", 422)
        if key in seen:
            raise O5Error("KNOWLEDGE_SCHEMA_INVALID", f"字段 key 重复: {key}", 422)
        seen.add(key)
        label = str(item.get("label") or key).strip()[:100]
        field_type = str(item.get("type") or "string").strip()
        if field_type not in ALLOWED_FIELD_TYPES:
            raise O5Error(
                "KNOWLEDGE_SCHEMA_INVALID",
                f"字段 {key} 类型不支持: {field_type}",
                422,
            )
        entry: dict[str, Any] = {
            "key": key,
            "label": label,
            "type": field_type,
            "required": bool(item.get("required", False)),
        }
        if field_type == "enum":
            options = item.get("options")
            if not isinstance(options, list) or not options or len(options) > 200:
                raise O5Error(
                    "KNOWLEDGE_SCHEMA_INVALID",
                    f"枚举字段 {key} 需要非空 options（最多 200 项）",
                    422,
                )
            clean_options = [str(opt).strip() for opt in options if str(opt).strip()]
            if not clean_options or len(set(clean_options)) != len(clean_options):
                raise O5Error(
                    "KNOWLEDGE_SCHEMA_INVALID",
                    f"枚举字段 {key} options 为空或重复",
                    422,
                )
            entry["options"] = clean_options
        elif "options" in item:
            raise O5Error(
                "KNOWLEDGE_SCHEMA_INVALID",
                f"非枚举字段 {key} 不允许 options",
                422,
            )
        if "max_length" in item and item.get("max_length") is not None:
            try:
                max_length = int(item["max_length"])
            except (TypeError, ValueError) as exc:
                raise O5Error("KNOWLEDGE_SCHEMA_INVALID", f"字段 {key} max_length 不合法", 422) from exc
            if max_length < 1 or max_length > 10000:
                raise O5Error("KNOWLEDGE_SCHEMA_INVALID", f"字段 {key} max_length 范围 1-10000", 422)
            entry["max_length"] = max_length
        if "description" in item and item.get("description"):
            entry["description"] = str(item["description"])[:500]
        cleaned.append(entry)
    return {"fields": cleaned}


def _validate_field_value(field: dict[str, Any], value: Any) -> Any:
    key = field["key"]
    ftype = field["type"]
    if value is None:
        if field.get("required"):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据缺少必填字段: {key}", 422, {"field": key})
        return None
    if ftype == "enum":
        if not isinstance(value, str) or value not in field.get("options", []):
            raise O5Error(
                "KNOWLEDGE_METADATA_INVALID",
                f"元数据字段 {key} 不在允许选项内",
                422,
                {"field": key},
            )
        return value
    if ftype in ("string", "text"):
        if not isinstance(value, str):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 必须为字符串", 422, {"field": key})
        if len(value) > int(field.get("max_length") or 2000):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 超出长度限制", 422, {"field": key})
        return value
    if ftype == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 必须为整数", 422, {"field": key})
        return value
    if ftype == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 必须为数字", 422, {"field": key})
        return value
    if ftype == "boolean":
        if not isinstance(value, bool):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 必须为布尔值", 422, {"field": key})
        return value
    if ftype == "date":
        if not isinstance(value, str):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 必须为日期字符串", 422, {"field": key})
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 日期格式不合法", 422, {"field": key}) from exc
        return value
    if ftype == "datetime":
        if not isinstance(value, str):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 必须为时间字符串", 422, {"field": key})
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 时间格式不合法", 422, {"field": key}) from exc
        return value
    raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据字段 {key} 类型不支持", 422)


def validate_document_metadata(metadata: Any, schema: dict[str, Any]) -> dict[str, Any]:
    if metadata is None:
        metadata = {}
    if isinstance(metadata, str):
        metadata = loads(metadata, {})
    if not isinstance(metadata, dict):
        raise O5Error("KNOWLEDGE_METADATA_INVALID", "metadata 必须为 JSON 对象", 422)
    fields = {f["key"]: f for f in (schema.get("fields") or [])}
    unknown = [k for k in metadata if k not in fields]
    if unknown:
        raise O5Error(
            "KNOWLEDGE_METADATA_INVALID",
            f"元数据含未登记字段: {', '.join(sorted(str(k) for k in unknown))}",
            422,
            {"fields": sorted(str(k) for k in unknown)},
        )
    out: dict[str, Any] = {}
    for key, field in fields.items():
        if key in metadata:
            value = _validate_field_value(field, metadata[key])
            if value is not None:
                out[key] = value
        elif field.get("required"):
            raise O5Error("KNOWLEDGE_METADATA_INVALID", f"元数据缺少必填字段: {key}", 422, {"field": key})
    return out


def _validate_retrieval_leaf(key: str, value: Any) -> Any:
    if key == "mode":
        if value not in RETRIEVAL_MODES:
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", f"mode 仅支持 {'/'.join(RETRIEVAL_MODES)}", 422)
        return value
    if key == "top_k":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 20:
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "top_k 范围 1-20", 422)
        return value
    if key == "candidate_k":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100:
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "candidate_k 范围 1-100", 422)
        return value
    if key == "rrf_k":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 200:
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "rrf_k 范围 1-200", 422)
        return value
    if key in ("vector_weight", "keyword_weight"):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= float(value) <= 2:
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", f"{key} 范围 0-2", 422)
        return float(value)
    if key == "rerank":
        if not isinstance(value, dict):
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "rerank 必须为对象", 422)
        unknown = set(value) - RERANK_KEYS
        if unknown:
            raise O5Error(
                "KNOWLEDGE_RETRIEVAL_CONFIG_INVALID",
                f"rerank 含未知字段: {', '.join(sorted(unknown))}",
                422,
            )
        out: dict[str, Any] = {}
        if "enabled" in value:
            if not isinstance(value["enabled"], bool):
                raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "rerank.enabled 必须为布尔值", 422)
            out["enabled"] = value["enabled"]
        if "provider" in value:
            if not isinstance(value["provider"], str) or len(value["provider"]) > 64:
                raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "rerank.provider 不合法", 422)
            out["provider"] = value["provider"].strip()
        if "model" in value:
            if not isinstance(value["model"], str) or len(value["model"]) > 128:
                raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "rerank.model 不合法", 422)
            out["model"] = value["model"].strip()
        if "api_url" in value:
            if not isinstance(value["api_url"], str) or len(value["api_url"]) > 500:
                raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "rerank.api_url 不合法", 422)
            out["api_url"] = value["api_url"].strip()
        if "timeout" in value:
            if isinstance(value["timeout"], bool) or not isinstance(value["timeout"], int) or not 1 <= value["timeout"] <= 120:
                raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "rerank.timeout 范围 1-120", 422)
            out["timeout"] = value["timeout"]
        if "top_n" in value:
            if isinstance(value["top_n"], bool) or not isinstance(value["top_n"], int) or not 1 <= value["top_n"] <= 20:
                raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "rerank.top_n 范围 1-20", 422)
            out["top_n"] = value["top_n"]
        return out
    if key == "filters":
        if not isinstance(value, dict):
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "filters 必须为对象", 422)
        unknown = set(value) - {"metadata"}
        if unknown:
            raise O5Error(
                "KNOWLEDGE_RETRIEVAL_CONFIG_INVALID",
                f"filters 含未知字段: {', '.join(sorted(unknown))}",
                422,
            )
        meta = value.get("metadata", {})
        if not isinstance(meta, dict):
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "filters.metadata 必须为对象", 422)
        return {"metadata": dict(meta)}
    if key == "citation":
        if not isinstance(value, dict):
            raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "citation 必须为对象", 422)
        unknown = set(value) - CITATION_KEYS
        if unknown:
            raise O5Error(
                "KNOWLEDGE_RETRIEVAL_CONFIG_INVALID",
                f"citation 含未知字段: {', '.join(sorted(unknown))}",
                422,
            )
        out = {}
        for name in ("enabled", "include_locator"):
            if name in value:
                if not isinstance(value[name], bool):
                    raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", f"citation.{name} 必须为布尔值", 422)
                out[name] = value[name]
        return out
    raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", f"未知检索配置字段: {key}", 422)


def validate_retrieval_overrides(config: Any) -> dict[str, Any]:
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise O5Error("KNOWLEDGE_RETRIEVAL_CONFIG_INVALID", "retrieval_config 必须为对象", 422)
    unknown = set(config) - RETRIEVAL_CONFIG_KEYS
    if unknown:
        raise O5Error(
            "KNOWLEDGE_RETRIEVAL_CONFIG_INVALID",
            f"未知检索配置字段: {', '.join(sorted(unknown))}",
            422,
        )
    out: dict[str, Any] = {}
    for key, value in config.items():
        if key in ("rerank", "filters", "citation"):
            out[key] = _validate_retrieval_leaf(key, value)
        else:
            out[key] = _validate_retrieval_leaf(key, value)
    return out


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _validate_effective_retrieval(config: dict[str, Any]) -> dict[str, Any]:
    if int(config.get("candidate_k") or 30) < int(config.get("top_k") or 8):
        raise O5Error(
            "KNOWLEDGE_RETRIEVAL_CONFIG_INVALID",
            "candidate_k 不能小于 top_k",
            422,
        )
    return config


def _insert_config_version(
    db: Any,
    *,
    tenant_id: str,
    scope_type: str,
    scope_id: str,
    config_type: str,
    version_no: int,
    config: Any,
    schema_version: int = 1,
    actor: str = "",
    reason: str = "",
) -> None:
    db.execute(
        "INSERT INTO knowledge_config_version "
        "(id, tenant_id, scope_type, scope_id, config_type, version_no, "
        "config_json, schema_version, created_by, created_at, change_reason) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_id(), tenant_id, scope_type, scope_id, config_type, int(version_no),
            dumps(config), int(schema_version), actor[:128], _now(), str(reason or "")[:500],
        ),
    )


# ---------------------------------------------------------------- 行映射
_SCENE_COLUMNS = (
    "id, tenant_id, scene_key, name, description, icon, scene_type, status, metadata_schema, "
    "metadata_schema_version, retrieval_config, retrieval_config_version, "
    "created_by, updated_by, created_at, updated_at, archived_at"
)
_BASE_COLUMNS = (
    "id, tenant_id, scene_id, base_key, name, description, base_type, status, "
    "retrieval_config, retrieval_config_version, metadata, index_collection, "
    "index_embedding_profile, previous_index_collection, previous_embedding_profile, "
    "created_by, updated_by, created_at, updated_at, archived_at"
)


def _scene_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        sid, tenant_id, scene_key, name, description, icon, scene_type, status,
        metadata_schema, metadata_schema_version, retrieval_config,
        retrieval_config_version, created_by, updated_by,
        created_at, updated_at, archived_at,
    ) = row
    return {
        "id": str(sid),
        "tenant_id": str(tenant_id),
        "scene_key": str(scene_key),
        "name": str(name),
        "description": str(description or ""),
        "icon": str(icon or ""),
        "scene_type": str(scene_type or "education"),
        "status": str(status),
        "metadata_schema": loads(metadata_schema, {"fields": []}),
        "metadata_schema_version": int(metadata_schema_version or 1),
        "retrieval_config": loads(retrieval_config, {}),
        "retrieval_config_version": int(retrieval_config_version or 1),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
        "archived_at": iso_value(archived_at),
    }


def _base_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        bid, tenant_id, scene_id, base_key, name, description, base_type, status,
        retrieval_config, retrieval_config_version, metadata, index_collection,
        index_embedding_profile, previous_index_collection, previous_embedding_profile,
        created_by, updated_by, created_at, updated_at, archived_at,
    ) = row
    return {
        "id": str(bid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "base_key": str(base_key),
        "name": str(name),
        "description": str(description or ""),
        "base_type": str(base_type or "document"),
        "status": str(status),
        "retrieval_config": loads(retrieval_config, {}),
        "retrieval_config_version": int(retrieval_config_version or 1),
        "metadata": loads(metadata, {}),
        "index_collection": str(index_collection or ""),
        "index_embedding_profile": str(index_embedding_profile or ""),
        "previous_index_collection": str(previous_index_collection or ""),
        "previous_embedding_profile": str(previous_embedding_profile or ""),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
        "archived_at": iso_value(archived_at),
    }


def _scene_public(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out.pop("tenant_id", None)
    return out


def _base_public(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out.pop("tenant_id", None)
    previous = out.pop("previous_index_collection", "")
    out["has_previous_index"] = bool(previous)
    return out


# ---------------------------------------------------------------- 查询基础
def require_scene(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_SCENE_COLUMNS} FROM knowledge_scene WHERE id = ? AND tenant_id = ?",
        (scene_id, tenant_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_SCENE_NOT_FOUND", "Knowledge scene was not found", 404)
    return _scene_dict(rows[0])


def require_base(db: Any, tenant_id: str, scene_id: str, base_id: str) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_BASE_COLUMNS} FROM knowledge_base "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (base_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_BASE_NOT_FOUND", "Knowledge base was not found", 404)
    return _base_dict(rows[0])


def require_writable_scope(db: Any, tenant_id: str, scene_id: str, base_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    scene = require_scene(db, tenant_id, scene_id)
    base = require_base(db, tenant_id, scene_id, base_id)
    if scene["status"] in ("disabled", "archived"):
        raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "知识场景已停用或归档", 409)
    if base["status"] != "active":
        raise O5Error("KNOWLEDGE_BASE_INACTIVE", "知识库未启用", 409)
    return scene, base


# ---------------------------------------------------------------- 场景服务
def _scene_stats(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    def _count(sql: str, params: tuple[Any, ...]) -> int:
        rows = db.query(sql, params)
        return int(rows[0][0] or 0) if rows else 0

    return {
        "base_count": _count(
            "SELECT COUNT(*) FROM knowledge_base WHERE tenant_id = ? AND scene_id = ?",
            (tenant_id, scene_id),
        ),
        "document_count": _count(
            "SELECT COUNT(*) FROM knowledge_scene_document "
            "WHERE tenant_id = ? AND scene_id = ? AND deleted_at IS NULL",
            (tenant_id, scene_id),
        ),
        "ready_document_count": _count(
            "SELECT COUNT(*) FROM knowledge_scene_document d "
            "JOIN knowledge_document_version v ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
            "WHERE d.tenant_id = ? AND d.scene_id = ? AND d.deleted_at IS NULL "
            "AND d.current_version_id IS NOT NULL AND v.status = 'ready'",
            (tenant_id, scene_id),
        ),
        "failed_document_count": _count(
            "SELECT COUNT(*) FROM knowledge_scene_document "
            "WHERE tenant_id = ? AND scene_id = ? AND deleted_at IS NULL AND status = 'failed'",
            (tenant_id, scene_id),
        ),
        "active_agent_count": _count(
            "SELECT COUNT(*) FROM knowledge_scene_agent_binding "
            "WHERE tenant_id = ? AND scene_id = ? AND status = 'active'",
            (tenant_id, scene_id),
        ),
        "pending_job_count": _count(
            "SELECT COUNT(*) FROM knowledge_ingest_run "
            "WHERE tenant_id = ? AND scene_id = ? AND status IN "
            "('queued','parsing','chunking','embedding','indexing')",
            (tenant_id, scene_id),
        ),
    }


def create_scene(db: Any, tenant_id: str, actor: str, body: dict[str, Any]) -> dict[str, Any]:
    scene_key = validate_scene_key(body.get("scene_key", ""))
    name = validate_name(body.get("name", ""))
    description = validate_description(body.get("description"))
    icon = validate_icon(body.get("icon"))
    scene_type = str(body.get("scene_type") or "education").strip().lower()
    if scene_type not in ("education", "general"):
        raise O5Error("KNOWLEDGE_INVALID_INPUT", "scene_type 仅支持 education/general", 422)
    schema = validate_metadata_schema(body.get("metadata_schema"))
    retrieval = validate_retrieval_overrides(body.get("retrieval_config"))
    _validate_effective_retrieval(deep_merge(PLATFORM_DEFAULT_RETRIEVAL_CONFIG, retrieval))
    exists = db.query(
        "SELECT 1 FROM knowledge_scene WHERE tenant_id = ? AND scene_key = ? LIMIT 1",
        (tenant_id, scene_key),
    )
    if exists:
        raise O5Error("KNOWLEDGE_SCENE_KEY_CONFLICT", "scene_key 已存在", 409)
    scene_id = new_id()
    now = _now()
    try:
        db.execute(
            "INSERT INTO knowledge_scene "
            "(id, tenant_id, scene_key, name, description, icon, scene_type, status, "
            "metadata_schema, metadata_schema_version, retrieval_config, "
            "retrieval_config_version, created_by, updated_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?, 'draft', ?, 1, ?, 1, ?, ?, ?, ?)",
            (
                scene_id, tenant_id, scene_key, name, description, icon, scene_type,
                dumps(schema), dumps(retrieval), actor[:128], actor[:128], now, now,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        if "unique" in text or "duplicate" in text:
            raise O5Error("KNOWLEDGE_SCENE_KEY_CONFLICT", "scene_key 已存在", 409) from exc
        raise
    _insert_config_version(
        db, tenant_id=tenant_id, scope_type="scene", scope_id=scene_id,
        config_type="metadata_schema", version_no=1, config=schema,
        schema_version=1, actor=actor, reason="initial",
    )
    _insert_config_version(
        db, tenant_id=tenant_id, scope_type="scene", scope_id=scene_id,
        config_type="retrieval_config", version_no=1, config=retrieval,
        schema_version=1, actor=actor, reason="initial",
    )
    # WP12：教育场景自动初始化默认目录树（学段/年级），运营端可继续创建自定义目录
    if scene_type == "education":
        try:
            from cangqing_product import knowledge_assets as asset_mod

            asset_mod.ensure_default_directories(db, tenant_id, scene_id, scene_type)
        except Exception:  # noqa: BLE001 - 目录初始化失败不阻断场景创建，可后续 ensure 端点补建
            pass
    return _scene_public(require_scene(db, tenant_id, scene_id))


def list_scenes(
    db: Any, tenant_id: str, *, status: str = "", q: str = "",
    limit: Any = 20, cursor: str | None = None, sort: str = "updated_at",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    sort_key = str(sort or "updated_at").strip()
    sort_map = {
        "updated_at": "updated_at DESC",
        "created_at": "created_at DESC",
        "name": "name ASC",
    }
    if sort_key not in sort_map:
        raise O5Error("KNOWLEDGE_INVALID_SORT", "不支持的排序字段", 422)
    size = page_limit(limit)
    offset = decode_cursor(cursor)
    where = ["tenant_id = ?"]
    params: list[Any] = [tenant_id]
    if status:
        if status not in SCENE_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知场景状态", 422)
        where.append("status = ?")
        params.append(status)
    kw = str(q or "").strip().lower()
    if kw:
        where.append("(LOWER(name) LIKE ? OR LOWER(scene_key) LIKE ?)")
        params.extend([f"%{kw}%", f"%{kw}%"])
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_scene WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_SCENE_COLUMNS} FROM knowledge_scene WHERE {clause} "
        f"ORDER BY {sort_map[sort_key]}, id ASC LIMIT ? OFFSET ?",
        tuple(params) + (size, offset),
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        item = _scene_dict(row)
        item.update(_scene_stats(db, tenant_id, item["id"]))
        try:
            from cangqing_product.knowledge_runtime import compute_scene_health
            health = compute_scene_health(db, tenant_id, item["id"])
            item["retrieval_health"] = health["retrieval_health"]
            item["retrieval_health_reason"] = health.get("reason", "")
        except Exception:  # noqa: BLE001
            item["retrieval_health"] = "pending"
            item["retrieval_health_reason"] = ""
        items.append(_scene_public(item))
    next_offset = offset + len(items)
    page = {
        "limit": size,
        "next_cursor": encode_cursor(next_offset) if next_offset < total else None,
        "has_more": next_offset < total,
        "total": total,
    }
    return items, page


def get_scene_detail(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    item = _scene_public(scene)
    item.update(_scene_stats(db, tenant_id, scene_id))
    from cangqing_product.knowledge_runtime import compute_scene_health
    health = compute_scene_health(db, tenant_id, scene_id)
    item["retrieval_health"] = health["retrieval_health"]
    item["retrieval_health_reason"] = health.get("reason", "")
    return item


def _documents_metadata_compatible(
    db: Any, tenant_id: str, scene_id: str, schema: dict[str, Any]
) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT id, metadata FROM knowledge_scene_document "
        "WHERE tenant_id = ? AND scene_id = ? AND deleted_at IS NULL",
        (tenant_id, scene_id),
    )
    incompatible: list[dict[str, Any]] = []
    for doc_id, raw_meta in rows:
        try:
            validate_document_metadata(loads(raw_meta, {}), schema)
        except O5Error as exc:
            incompatible.append({
                "document_id": str(doc_id),
                "code": exc.code,
                "message": exc.message,
            })
    return incompatible


def update_scene(
    db: Any, tenant_id: str, actor: str, scene_id: str, body: dict[str, Any],
    *, reason: str = "",
) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    if scene["status"] == "archived":
        raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "已归档场景只读", 409)
    updates: dict[str, Any] = {}
    if "name" in body:
        updates["name"] = validate_name(body.get("name", ""))
    if "description" in body:
        updates["description"] = validate_description(body.get("description"))
    if "icon" in body:
        updates["icon"] = validate_icon(body.get("icon"))
    schema_changed = False
    new_schema = scene["metadata_schema"]
    if "metadata_schema" in body:
        new_schema = validate_metadata_schema(body.get("metadata_schema"))
        if new_schema != scene["metadata_schema"]:
            incompatible = _documents_metadata_compatible(db, tenant_id, scene_id, new_schema)
            if incompatible:
                raise O5Error(
                    "KNOWLEDGE_SCHEMA_INCOMPATIBLE",
                    "新 metadata_schema 与已有文档元数据不兼容，拒绝静默丢弃",
                    409,
                    {"incompatible_documents": incompatible[:20], "count": len(incompatible)},
                )
            schema_changed = True
    retrieval_changed = False
    new_retrieval = scene["retrieval_config"]
    if "retrieval_config" in body:
        new_retrieval = validate_retrieval_overrides(body.get("retrieval_config"))
        _validate_effective_retrieval(deep_merge(PLATFORM_DEFAULT_RETRIEVAL_CONFIG, new_retrieval))
        if new_retrieval != scene["retrieval_config"]:
            retrieval_changed = True
    now = _now()
    next_schema_version = int(scene["metadata_schema_version"]) + (1 if schema_changed else 0)
    next_retrieval_version = int(scene["retrieval_config_version"]) + (1 if retrieval_changed else 0)
    sets = ["updated_by = ?", "updated_at = ?"]
    params: list[Any] = [actor[:128], now]
    if "name" in updates:
        sets.append("name = ?")
        params.append(updates["name"])
    if "description" in updates:
        sets.append("description = ?")
        params.append(updates["description"])
    if "icon" in updates:
        sets.append("icon = ?")
        params.append(updates["icon"])
    if schema_changed:
        sets.extend(["metadata_schema = ?", "metadata_schema_version = ?"])
        params.extend([dumps(new_schema), next_schema_version])
    if retrieval_changed:
        sets.extend(["retrieval_config = ?", "retrieval_config_version = ?"])
        params.extend([dumps(new_retrieval), next_retrieval_version])
    params.extend([scene_id, tenant_id])
    with db.transaction():
        db.execute(
            f"UPDATE knowledge_scene SET {', '.join(sets)} WHERE id = ? AND tenant_id = ?",
            tuple(params),
        )
        if schema_changed:
            _insert_config_version(
                db, tenant_id=tenant_id, scope_type="scene", scope_id=scene_id,
                config_type="metadata_schema", version_no=next_schema_version,
                config=new_schema, schema_version=next_schema_version,
                actor=actor, reason=reason,
            )
        if retrieval_changed:
            _insert_config_version(
                db, tenant_id=tenant_id, scope_type="scene", scope_id=scene_id,
                config_type="retrieval_config", version_no=next_retrieval_version,
                config=new_retrieval, schema_version=next_retrieval_version,
                actor=actor, reason=reason,
            )
    return get_scene_detail(db, tenant_id, scene_id)


def activate_scene(db: Any, tenant_id: str, actor: str, scene_id: str) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    if scene["status"] not in ("draft", "disabled"):
        raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "仅 draft/disabled 场景可启用", 409)
    bases = db.query(
        f"SELECT {_BASE_COLUMNS} FROM knowledge_base "
        "WHERE tenant_id = ? AND scene_id = ? AND status = 'active'",
        (tenant_id, scene_id),
    )
    if not bases:
        raise O5Error("KNOWLEDGE_SCENE_NOT_READY", "场景至少需要一个 active 知识库", 409)
    from cangqing_product.knowledge_runtime import compute_base_health
    healths = [compute_base_health(db, tenant_id, scene_id, str(row[0])) for row in bases]
    usable = [h for h in healths if h["retrieval_health"] in ("healthy", "degraded")]
    if not usable:
        raise O5Error(
            "KNOWLEDGE_SCENE_NOT_READY",
            "场景启用需要至少一个知识库具备已完成索引且可检索的内容，且向量索引可用",
            409,
            {"bases": healths},
        )
    now = _now()
    db.execute(
        "UPDATE knowledge_scene SET status = 'active', updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND status IN ('draft','disabled')",
        (actor[:128], now, scene_id, tenant_id),
    )
    return get_scene_detail(db, tenant_id, scene_id)


def disable_scene(db: Any, tenant_id: str, actor: str, scene_id: str) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    if scene["status"] != "active":
        raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "仅 active 场景可停用", 409)
    now = _now()
    db.execute(
        "UPDATE knowledge_scene SET status = 'disabled', updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ?",
        (actor[:128], now, scene_id, tenant_id),
    )
    return get_scene_detail(db, tenant_id, scene_id)


def archive_scene(db: Any, tenant_id: str, actor: str, scene_id: str) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    if scene["status"] != "disabled":
        raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "归档前必须先停用场景", 409)
    active_bindings = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_agent_binding "
        "WHERE tenant_id = ? AND scene_id = ? AND status = 'active'",
        (tenant_id, scene_id),
    )[0][0] or 0)
    if active_bindings:
        raise O5Error("KNOWLEDGE_SCENE_HAS_ACTIVE_BINDING", "存在活跃 Agent 绑定，请先解绑", 409)
    running = int(db.query(
        "SELECT COUNT(*) FROM knowledge_ingest_run "
        "WHERE tenant_id = ? AND scene_id = ? AND status IN "
        "('queued','parsing','chunking','embedding','indexing')",
        (tenant_id, scene_id),
    )[0][0] or 0)
    if running:
        raise O5Error("KNOWLEDGE_SCENE_HAS_RUNNING_JOBS", "存在运行中的加工任务，暂不可归档", 409)
    now = _now()
    db.execute(
        "UPDATE knowledge_scene SET status = 'archived', archived_at = ?, updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ?",
        (now, actor[:128], now, scene_id, tenant_id),
    )
    return get_scene_detail(db, tenant_id, scene_id)


def get_metadata_schema(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    rows = db.query(
        "SELECT version_no, config_json, created_by, created_at, change_reason "
        "FROM knowledge_config_version "
        "WHERE tenant_id = ? AND scope_type = 'scene' AND scope_id = ? "
        "AND config_type = 'metadata_schema' ORDER BY version_no DESC",
        (tenant_id, scene_id),
    )
    history = [
        {
            "version": int(r[0]),
            "config": loads(r[1], {}),
            "created_by": str(r[2] or ""),
            "created_at": iso_value(r[3]),
            "change_reason": str(r[4] or ""),
        }
        for r in rows
    ]
    return {
        "scene_id": scene_id,
        "schema": scene["metadata_schema"],
        "version": scene["metadata_schema_version"],
        "history": history,
    }


def put_metadata_schema(
    db: Any, tenant_id: str, actor: str, scene_id: str,
    schema: Any, *, reason: str = "",
) -> dict[str, Any]:
    return update_scene(
        db, tenant_id, actor, scene_id, {"metadata_schema": schema}, reason=reason,
    ) and get_metadata_schema(db, tenant_id, scene_id)


def rollback_metadata_schema(
    db: Any, tenant_id: str, actor: str, scene_id: str, version_no: int, *,
    reason: str = "",
) -> dict[str, Any]:
    rows = db.query(
        "SELECT config_json FROM knowledge_config_version "
        "WHERE tenant_id = ? AND scope_type = 'scene' AND scope_id = ? "
        "AND config_type = 'metadata_schema' AND version_no = ?",
        (tenant_id, scene_id, int(version_no)),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_CONFIG_VERSION_NOT_FOUND", "配置版本不存在", 404)
    schema = validate_metadata_schema(loads(rows[0][0], {}))
    return put_metadata_schema(db, tenant_id, actor, scene_id, schema, reason=reason or f"rollback:{version_no}")


def get_retrieval_config(
    db: Any, tenant_id: str, scene_id: str, base_id: str | None = None
) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    base = require_base(db, tenant_id, scene_id, base_id) if base_id else None
    overrides = base["retrieval_config"] if base else scene["retrieval_config"]
    version = base["retrieval_config_version"] if base else scene["retrieval_config_version"]
    effective = deep_merge(PLATFORM_DEFAULT_RETRIEVAL_CONFIG, scene["retrieval_config"])
    if base:
        effective = deep_merge(effective, base["retrieval_config"])
    effective = _validate_effective_retrieval(effective)
    scope_type = "knowledge_base" if base else "scene"
    scope_id = base["id"] if base else scene["id"]
    rows = db.query(
        "SELECT version_no, config_json, created_by, created_at, change_reason "
        "FROM knowledge_config_version "
        "WHERE tenant_id = ? AND scope_type = ? AND scope_id = ? "
        "AND config_type = 'retrieval_config' ORDER BY version_no DESC",
        (tenant_id, scope_type, scope_id),
    )
    history = [
        {
            "version": int(r[0]),
            "config": loads(r[1], {}),
            "created_by": str(r[2] or ""),
            "created_at": iso_value(r[3]),
            "change_reason": str(r[4] or ""),
        }
        for r in rows
    ]
    return {
        "scope_type": scope_type,
        "scope_id": scope_id,
        "scene_id": scene_id,
        "knowledge_base_id": base_id or "",
        "overrides": overrides,
        "effective": effective,
        "version": int(version),
        "layers": {
            "platform": {"version": "default", "config": PLATFORM_DEFAULT_RETRIEVAL_CONFIG},
            "scene": {"version": scene["retrieval_config_version"], "config": scene["retrieval_config"]},
            "knowledge_base": (
                {"version": base["retrieval_config_version"], "config": base["retrieval_config"]}
                if base else None
            ),
        },
        "history": history,
    }


def put_retrieval_config(
    db: Any, tenant_id: str, actor: str, scene_id: str, base_id: str | None,
    config: Any, *, reason: str = "",
) -> dict[str, Any]:
    overrides = validate_retrieval_overrides(config)
    scene = require_scene(db, tenant_id, scene_id)
    if base_id:
        base = require_base(db, tenant_id, scene_id, base_id)
        _validate_effective_retrieval(deep_merge(
            deep_merge(PLATFORM_DEFAULT_RETRIEVAL_CONFIG, scene["retrieval_config"]), overrides
        ))
        next_version = int(base["retrieval_config_version"]) + 1
        if overrides == base["retrieval_config"]:
            return get_retrieval_config(db, tenant_id, scene_id, base_id)
        with db.transaction():
            db.execute(
                "UPDATE knowledge_base SET retrieval_config = ?, retrieval_config_version = ?, "
                "updated_by = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
                (dumps(overrides), next_version, actor[:128], _now(), base_id, tenant_id, scene_id),
            )
            _insert_config_version(
                db, tenant_id=tenant_id, scope_type="knowledge_base", scope_id=base_id,
                config_type="retrieval_config", version_no=next_version,
                config=overrides, schema_version=next_version, actor=actor, reason=reason,
            )
        return get_retrieval_config(db, tenant_id, scene_id, base_id)
    _validate_effective_retrieval(deep_merge(PLATFORM_DEFAULT_RETRIEVAL_CONFIG, overrides))
    if overrides == scene["retrieval_config"]:
        return get_retrieval_config(db, tenant_id, scene_id)
    next_version = int(scene["retrieval_config_version"]) + 1
    with db.transaction():
        db.execute(
            "UPDATE knowledge_scene SET retrieval_config = ?, retrieval_config_version = ?, "
            "updated_by = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
            (dumps(overrides), next_version, actor[:128], _now(), scene_id, tenant_id),
        )
        _insert_config_version(
            db, tenant_id=tenant_id, scope_type="scene", scope_id=scene_id,
            config_type="retrieval_config", version_no=next_version,
            config=overrides, schema_version=next_version, actor=actor, reason=reason,
        )
    return get_retrieval_config(db, tenant_id, scene_id)


def rollback_retrieval_config(
    db: Any, tenant_id: str, actor: str, scene_id: str, base_id: str | None,
    version_no: int, *, reason: str = "",
) -> dict[str, Any]:
    scope_type = "knowledge_base" if base_id else "scene"
    scope_id = base_id or scene_id
    rows = db.query(
        "SELECT config_json FROM knowledge_config_version "
        "WHERE tenant_id = ? AND scope_type = ? AND scope_id = ? "
        "AND config_type = 'retrieval_config' AND version_no = ?",
        (tenant_id, scope_type, scope_id, int(version_no)),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_CONFIG_VERSION_NOT_FOUND", "配置版本不存在", 404)
    config = validate_retrieval_overrides(loads(rows[0][0], {}))
    return put_retrieval_config(
        db, tenant_id, actor, scene_id, base_id, config,
        reason=reason or f"rollback:{version_no}",
    )


# ---------------------------------------------------------------- 知识库服务
def _base_stats(db: Any, tenant_id: str, scene_id: str, base_id: str) -> dict[str, Any]:
    def _count(sql: str, params: tuple[Any, ...]) -> int:
        rows = db.query(sql, params)
        return int(rows[0][0] or 0) if rows else 0

    return {
        "document_count": _count(
            "SELECT COUNT(*) FROM knowledge_scene_document "
            "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? AND deleted_at IS NULL",
            (tenant_id, scene_id, base_id),
        ),
        "ready_document_count": _count(
            "SELECT COUNT(*) FROM knowledge_scene_document d "
            "JOIN knowledge_document_version v ON v.id = d.current_version_id AND v.tenant_id = d.tenant_id "
            "WHERE d.tenant_id = ? AND d.scene_id = ? AND d.knowledge_base_id = ? "
            "AND d.deleted_at IS NULL AND d.current_version_id IS NOT NULL AND v.status = 'ready'",
            (tenant_id, scene_id, base_id),
        ),
        "failed_document_count": _count(
            "SELECT COUNT(*) FROM knowledge_scene_document "
            "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
            "AND deleted_at IS NULL AND status = 'failed'",
            (tenant_id, scene_id, base_id),
        ),
        "pending_job_count": _count(
            "SELECT COUNT(*) FROM knowledge_ingest_run "
            "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
            "AND status IN ('queued','parsing','chunking','embedding','indexing')",
            (tenant_id, scene_id, base_id),
        ),
    }


def create_base(
    db: Any, tenant_id: str, actor: str, scene_id: str, body: dict[str, Any]
) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    if scene["status"] == "archived":
        raise O5Error("KNOWLEDGE_SCENE_INACTIVE", "已归档场景只读", 409)
    base_key = validate_base_key(body.get("base_key", ""))
    name = validate_name(body.get("name", ""))
    description = validate_description(body.get("description"))
    base_type = str(body.get("base_type") or "document").strip()
    if base_type not in BASE_TYPES:
        raise O5Error("KNOWLEDGE_INVALID_INPUT", f"base_type 仅支持 {'/'.join(BASE_TYPES)}", 422)
    exists = db.query(
        "SELECT 1 FROM knowledge_base WHERE tenant_id = ? AND scene_id = ? AND base_key = ? LIMIT 1",
        (tenant_id, scene_id, base_key),
    )
    if exists:
        raise O5Error("KNOWLEDGE_BASE_KEY_CONFLICT", "base_key 已存在", 409)
    base_id = new_id()
    now = _now()
    try:
        db.execute(
            "INSERT INTO knowledge_base "
            "(id, tenant_id, scene_id, base_key, name, description, base_type, status, "
            "retrieval_config, retrieval_config_version, metadata, index_collection, "
            "created_by, updated_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?, 'active', '{}', 1, '{}', '', ?, ?, ?, ?)",
            (base_id, tenant_id, scene_id, base_key, name, description, base_type,
             actor[:128], actor[:128], now, now),
        )
    except Exception as exc:  # noqa: BLE001
        text = str(exc).lower()
        if "unique" in text or "duplicate" in text:
            raise O5Error("KNOWLEDGE_BASE_KEY_CONFLICT", "base_key 已存在", 409) from exc
        raise
    _insert_config_version(
        db, tenant_id=tenant_id, scope_type="knowledge_base", scope_id=base_id,
        config_type="retrieval_config", version_no=1, config={},
        schema_version=1, actor=actor, reason="initial",
    )
    return get_base_detail(db, tenant_id, scene_id, base_id)


def list_bases(
    db: Any, tenant_id: str, scene_id: str, *, status: str = "", q: str = "",
    limit: Any = 20, cursor: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    require_scene(db, tenant_id, scene_id)
    size = page_limit(limit)
    offset = decode_cursor(cursor)
    where = ["tenant_id = ?", "scene_id = ?"]
    params: list[Any] = [tenant_id, scene_id]
    if status:
        if status not in BASE_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知知识库状态", 422)
        where.append("status = ?")
        params.append(status)
    kw = str(q or "").strip().lower()
    if kw:
        where.append("(LOWER(name) LIKE ? OR LOWER(base_key) LIKE ?)")
        params.extend([f"%{kw}%", f"%{kw}%"])
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_base WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_BASE_COLUMNS} FROM knowledge_base WHERE {clause} "
        "ORDER BY created_at ASC, id ASC LIMIT ? OFFSET ?",
        tuple(params) + (size, offset),
    )
    from cangqing_product.knowledge_runtime import compute_base_health
    items: list[dict[str, Any]] = []
    for row in rows:
        base = _base_dict(row)
        base.update(_base_stats(db, tenant_id, scene_id, base["id"]))
        health = compute_base_health(db, tenant_id, scene_id, base["id"])
        base["retrieval_health"] = health["retrieval_health"]
        base["retrieval_health_reason"] = health.get("reason", "")
        items.append(_base_public(base))
    next_offset = offset + len(items)
    return items, {
        "limit": size,
        "next_cursor": encode_cursor(next_offset) if next_offset < total else None,
        "has_more": next_offset < total,
        "total": total,
    }


def get_base_detail(db: Any, tenant_id: str, scene_id: str, base_id: str) -> dict[str, Any]:
    base = require_base(db, tenant_id, scene_id, base_id)
    item = _base_public(base)
    item.update(_base_stats(db, tenant_id, scene_id, base_id))
    item["retrieval_config"] = get_retrieval_config(db, tenant_id, scene_id, base_id)
    from cangqing_product.knowledge_runtime import compute_base_health
    health = compute_base_health(db, tenant_id, scene_id, base_id)
    item["retrieval_health"] = health["retrieval_health"]
    item["retrieval_health_reason"] = health.get("reason", "")
    item["index_health"] = health
    return item


def update_base(
    db: Any, tenant_id: str, actor: str, scene_id: str, base_id: str, body: dict[str, Any]
) -> dict[str, Any]:
    base = require_base(db, tenant_id, scene_id, base_id)
    if base["status"] == "archived":
        raise O5Error("KNOWLEDGE_BASE_INACTIVE", "已归档知识库只读", 409)
    sets: list[str] = ["updated_by = ?", "updated_at = ?"]
    params: list[Any] = [actor[:128], _now()]
    if "name" in body:
        sets.append("name = ?")
        params.append(validate_name(body.get("name", "")))
    if "description" in body:
        sets.append("description = ?")
        params.append(validate_description(body.get("description")))
    if "metadata" in body:
        meta = body.get("metadata")
        if meta is None:
            meta = {}
        if not isinstance(meta, dict):
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "metadata 必须为对象", 422)
        sets.append("metadata = ?")
        params.append(dumps(meta))
    params.extend([base_id, tenant_id, scene_id])
    db.execute(
        f"UPDATE knowledge_base SET {', '.join(sets)} "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        tuple(params),
    )
    if "retrieval_config" in body:
        put_retrieval_config(
            db, tenant_id, actor, scene_id, base_id, body.get("retrieval_config"),
        )
    return get_base_detail(db, tenant_id, scene_id, base_id)


def disable_base(
    db: Any, tenant_id: str, actor: str, scene_id: str, base_id: str
) -> dict[str, Any]:
    base = require_base(db, tenant_id, scene_id, base_id)
    if base["status"] != "active":
        raise O5Error("KNOWLEDGE_BASE_INACTIVE", "仅 active 知识库可停用", 409)
    db.execute(
        "UPDATE knowledge_base SET status = 'disabled', updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (actor[:128], _now(), base_id, tenant_id, scene_id),
    )
    return get_base_detail(db, tenant_id, scene_id, base_id)


def activate_base(
    db: Any, tenant_id: str, actor: str, scene_id: str, base_id: str
) -> dict[str, Any]:
    base = require_base(db, tenant_id, scene_id, base_id)
    if base["status"] != "disabled":
        raise O5Error("KNOWLEDGE_BASE_INACTIVE", "仅 disabled 知识库可重新启用", 409)
    from cangqing_product.knowledge_runtime import compute_base_health
    health = compute_base_health(db, tenant_id, scene_id, base_id)
    if health["retrieval_health"] not in ("healthy", "degraded"):
        raise O5Error(
            "KNOWLEDGE_BASE_NOT_READY",
            "知识库没有已完成索引且可检索的有效内容",
            409,
            {"health": health},
        )
    db.execute(
        "UPDATE knowledge_base SET status = 'active', updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (actor[:128], _now(), base_id, tenant_id, scene_id),
    )
    return get_base_detail(db, tenant_id, scene_id, base_id)


def archive_base(
    db: Any, tenant_id: str, actor: str, scene_id: str, base_id: str
) -> dict[str, Any]:
    require_base(db, tenant_id, scene_id, base_id)
    running = int(db.query(
        "SELECT COUNT(*) FROM knowledge_ingest_run "
        "WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ? "
        "AND status IN ('queued','parsing','chunking','embedding','indexing')",
        (tenant_id, scene_id, base_id),
    )[0][0] or 0)
    if running:
        raise O5Error("KNOWLEDGE_BASE_HAS_RUNNING_JOBS", "存在运行中的加工任务，暂不可归档", 409)
    now = _now()
    db.execute(
        "UPDATE knowledge_base SET status = 'archived', archived_at = ?, updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (now, actor[:128], now, base_id, tenant_id, scene_id),
    )
    return get_base_detail(db, tenant_id, scene_id, base_id)


def effective_configs(
    db: Any, tenant_id: str, scene: dict[str, Any], base: dict[str, Any]
) -> dict[str, Any]:
    retrieval = deep_merge(PLATFORM_DEFAULT_RETRIEVAL_CONFIG, scene["retrieval_config"])
    retrieval = deep_merge(retrieval, base["retrieval_config"])
    retrieval = _validate_effective_retrieval(retrieval)
    return {
        "metadata_schema": scene["metadata_schema"],
        "retrieval_config": retrieval,
        "versions": {
            "metadata_schema": int(scene["metadata_schema_version"]),
            "scene_retrieval_config": int(scene["retrieval_config_version"]),
            "knowledge_base_retrieval_config": int(base["retrieval_config_version"]),
        },
    }


__all__ = [
    "ALLOWED_FIELD_TYPES",
    "BASE_STATUSES",
    "BASE_TYPES",
    "DOCUMENT_SOURCES",
    "DOCUMENT_STATUSES",
    "INGEST_ACTIVE_STATUSES",
    "INGEST_STATUSES",
    "KnowledgeScope",
    "O5Error",
    "PLATFORM_DEFAULT_METADATA_SCHEMA",
    "PLATFORM_DEFAULT_RETRIEVAL_CONFIG",
    "RETRIEVAL_HEALTH",
    "SCENE_STATUSES",
    "VERSION_STATUSES",
    "activate_base",
    "activate_scene",
    "archive_base",
    "archive_scene",
    "create_base",
    "create_scene",
    "deep_merge",
    "disable_base",
    "disable_scene",
    "dumps",
    "effective_configs",
    "encode_cursor",
    "get_base_detail",
    "get_metadata_schema",
    "get_retrieval_config",
    "get_scene_detail",
    "iso_value",
    "list_bases",
    "list_scenes",
    "loads",
    "new_id",
    "page_limit",
    "platform_tenant",
    "put_metadata_schema",
    "put_retrieval_config",
    "require_base",
    "require_scene",
    "require_writable_scope",
    "rollback_metadata_schema",
    "rollback_retrieval_config",
    "update_base",
    "update_scene",
    "validate_content_type",
    "validate_document_metadata",
    "validate_icon",
    "validate_metadata_schema",
    "validate_name",
    "validate_retrieval_overrides",
    "validate_scene_key",
    "validate_base_key",
    "validate_source",
]
