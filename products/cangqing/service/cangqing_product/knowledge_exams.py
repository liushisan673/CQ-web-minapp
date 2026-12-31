"""O5 WP15 试题与试卷库：试卷元数据、结构化试题、导入、来源追溯与审核发布。

- ``knowledge_exam_paper`` / ``knowledge_exam_question`` 保存业务字段，原始试卷文件经
  KnowledgeStorage 存储，数据库仅保存存储引用与 sha256 等来源信息；
- 统一资产衔接：试卷/试题分别登记 ``knowledge_asset``（asset_type=exam_paper/question），
  审核写 ``knowledge_asset_review``、来源写 ``knowledge_asset_source``、关系复用
  ``knowledge_asset_relation``（``part_of_paper`` / ``uses_image`` /
  ``tests_knowledge_point``）；
- 配图仅通过 ``uses_image`` 引用 WP14 图片资产，不复制图片 blob；
- 题型/难度/学科/考试类型与导入参数存 ``system_setting['knowledge_exam_config']``，
  阈值与枚举不写死在业务逻辑中；
- 无答案/解析时字段保持为空并返回 ``has_answer``/``has_analysis`` 标记，不伪造；
- 复杂试卷 OCR/版面自动抽题未部署前明确返回「需人工录入/暂未开通」，不伪造抽取结果。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import threading
from datetime import datetime, timezone
from typing import Any

from cangqing_product.knowledge_scenes import (
    O5Error,
    dumps,
    iso_value,
    loads,
    new_id,
    require_scene,
    require_base,
    require_writable_scope,
)
from cangqing_product.knowledge_storage import (
    KnowledgeStorageError,
    ObjectRef,
    get_knowledge_storage,
)

CONFIG_SETTING_KEY = "knowledge_exam_config"

EXAM_STATUSES = ("draft", "pending_review", "ready", "published", "archived")
REVIEW_STATUSES = ("none", "pending", "approved", "rejected")
REVIEW_ACTIONS = ("submit_review", "approve", "reject", "publish", "archive")
IMPORT_MODES = ("skip_existing", "upsert")

DEFAULT_EXAM_CONFIG: dict[str, Any] = {
    "question_types": [
        {"value": "single_choice", "label": "单选题"},
        {"value": "multiple_choice", "label": "多选题"},
        {"value": "true_false", "label": "判断题"},
        {"value": "fill_blank", "label": "填空题"},
        {"value": "short_answer", "label": "简答题"},
        {"value": "calculation", "label": "计算题"},
        {"value": "experiment", "label": "实验题"},
        {"value": "material_analysis", "label": "材料分析题"},
        {"value": "other", "label": "其他"},
    ],
    "difficulties": [
        {"value": "easy", "label": "容易"},
        {"value": "medium", "label": "中等"},
        {"value": "hard", "label": "困难"},
    ],
    "subjects": [
        "语文", "数学", "英语", "物理", "化学", "生物", "道德与法治",
        "历史", "地理", "思想政治", "科学", "信息技术", "通用技术",
    ],
    "exam_types": [
        {"value": "monthly", "label": "月考"},
        {"value": "midterm", "label": "期中考试"},
        {"value": "final", "label": "期末考试"},
        {"value": "mock", "label": "模拟考试"},
        {"value": "zhongkao", "label": "中考"},
        {"value": "gaokao", "label": "高考"},
        {"value": "proficiency", "label": "学业水平考试"},
        {"value": "competition", "label": "竞赛"},
        {"value": "other", "label": "其他"},
    ],
    "import": {
        "max_questions": 500,
        "max_file_size_mb": 50,
        "allowed_extensions": [".pdf", ".docx", ".doc", ".txt", ".md"],
        "auto_extract_enabled": False,
        "auto_extract_note": "复杂试卷 OCR/版面自动抽题能力暂未开通，当前请上传原始文件留档并使用结构化 JSON 导入或人工录入试题。",
    },
}

_PAPER_COLUMNS = (
    "id, tenant_id, scene_id, asset_id, title, year, region, exam_type, subject, "
    "stage, grade, source_type, source_file_name, source_storage_backend, source_blob_key, "
    "source_sha256, source_mime_type, source_file_size, source_version_id, license_type, "
    "source_note, status, review_status, metadata, created_by, updated_by, created_at, updated_at"
)
_QUESTION_COLUMNS = (
    "id, tenant_id, scene_id, asset_id, paper_id, question_no, question_type, stem, options, "
    "answer, analysis, difficulty, knowledge_point_ids, score, source_page, source_page_end, "
    "source_bbox, source_text, source_paper_id, source_version_id, license_type, source_note, "
    "status, review_status, metadata, created_by, updated_by, created_at, updated_at"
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
_RELATION_COLUMNS = (
    "id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type, metadata, "
    "created_by, created_at"
)

_PAPER_FIELDS = {
    "title", "year", "region", "exam_type", "subject", "stage", "grade",
    "license_type", "source_note", "metadata", "knowledge_base_id",
}
_QUESTION_FIELDS = {
    "question_no", "question_type", "stem", "options", "answer", "analysis",
    "difficulty", "knowledge_point_ids", "score", "image_ids", "source_page",
    "source_page_end", "source_bbox", "source_text", "source_paper_id",
    "source_version_id", "license_type", "source_note", "metadata", "knowledge_base_id",
}

_ENUM_VALUE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".txt": "text/plain",
    ".md": "text/markdown",
}

_lock = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _require_education_scene(db: Any, tenant_id: str, scene_id: str) -> dict[str, Any]:
    scene = require_scene(db, tenant_id, scene_id)
    if str(scene.get("scene_type") or "education") != "education":
        raise O5Error(
            "KNOWLEDGE_EDUCATION_FEATURE_DISABLED",
            "试卷与试题库仅在教育场景中启用",
            409,
        )
    return scene


def _tenant_id(db: Any = None) -> str:
    tenant = getattr(db, "tenant_id", None) if db is not None else None
    return str(tenant or "default")


def _invalid(message: str, field: str = "") -> O5Error:
    details = {"field": field} if field else None
    return O5Error("KNOWLEDGE_INVALID_INPUT", message, 422, details)


# ================================================================ 可配置口径
def _normalize_enum_entries(raw: Any, default: list[dict[str, str]], field: str) -> list[dict[str, str]]:
    if raw is None:
        return [dict(item) for item in default]
    if not isinstance(raw, list):
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", f"{field} 必须为数组", 422)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise O5Error(
                "KNOWLEDGE_EXAM_CONFIG_INVALID",
                f"{field}[{idx}] 必须为 {{value,label}} 对象",
                422,
            )
        value = str(item.get("value") or "").strip().lower()
        label = str(item.get("label") or "").strip()
        if not _ENUM_VALUE_RE.fullmatch(value):
            raise O5Error(
                "KNOWLEDGE_EXAM_CONFIG_INVALID",
                f"{field}[{idx}].value 仅支持小写字母/数字/_/-，最长 40",
                422,
            )
        if not label or len(label) > 60:
            raise O5Error(
                "KNOWLEDGE_EXAM_CONFIG_INVALID",
                f"{field}[{idx}].label 不能为空且不超过 60 字符",
                422,
            )
        if value in seen:
            raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", f"{field} 存在重复 value: {value}", 422)
        seen.add(value)
        out.append({"value": value, "label": label})
    if not out:
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", f"{field} 至少保留一项", 422)
    if len(out) > 100:
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", f"{field} 项数不能超过 100", 422)
    return out


def _normalize_subjects(raw: Any) -> list[str]:
    if raw is None:
        return list(DEFAULT_EXAM_CONFIG["subjects"])
    if not isinstance(raw, list):
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "subjects 必须为数组", 422)
    out: list[str] = []
    for item in raw:
        if isinstance(item, (dict, list)):
            raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "subjects 元素必须为字符串", 422)
        text = str(item or "").strip()[:60]
        if text and text not in out:
            out.append(text)
    if not out:
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "subjects 至少保留一项", 422)
    if len(out) > 200:
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "subjects 项数不能超过 200", 422)
    return out


def _normalize_import_settings(raw: Any) -> dict[str, Any]:
    default = DEFAULT_EXAM_CONFIG["import"]
    data = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {}
    for key, low, high in (("max_questions", 1, 5000), ("max_file_size_mb", 1, 200)):
        value = data.get(key, default[key])
        if isinstance(value, bool):
            raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", f"import.{key} 必须为整数", 422)
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", f"import.{key} 必须为整数", 422) from exc
        if not low <= number <= high:
            raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", f"import.{key} 范围 {low}-{high}", 422)
        out[key] = number
    exts_raw = data.get("allowed_extensions", default["allowed_extensions"])
    if not isinstance(exts_raw, list):
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "import.allowed_extensions 必须为数组", 422)
    exts: list[str] = []
    for item in exts_raw:
        if isinstance(item, (dict, list)):
            raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "allowed_extensions 元素必须为字符串", 422)
        text = str(item or "").strip().lower()
        if not text:
            continue
        if not text.startswith("."):
            text = f".{text}"
        if not re.fullmatch(r"\.[a-z0-9]{1,10}", text):
            raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", f"非法扩展名: {item}", 422)
        if text not in exts:
            exts.append(text)
    if not exts:
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "import.allowed_extensions 至少保留一项", 422)
    if len(exts) > 30:
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "import.allowed_extensions 项数不能超过 30", 422)
    out["allowed_extensions"] = exts
    enabled = data.get("auto_extract_enabled", default["auto_extract_enabled"])
    if not isinstance(enabled, bool):
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "import.auto_extract_enabled 必须为布尔值", 422)
    out["auto_extract_enabled"] = enabled
    note = data.get("auto_extract_note", default["auto_extract_note"])
    if not isinstance(note, str):
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "import.auto_extract_note 必须为字符串", 422)
    out["auto_extract_note"] = note.strip()[:500]
    return out


def _normalize_exam_config(raw: Any) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {
        "question_types": _normalize_enum_entries(
            data.get("question_types"), DEFAULT_EXAM_CONFIG["question_types"], "question_types",
        ),
        "difficulties": _normalize_enum_entries(
            data.get("difficulties"), DEFAULT_EXAM_CONFIG["difficulties"], "difficulties",
        ),
        "subjects": _normalize_subjects(data.get("subjects")),
        "exam_types": _normalize_enum_entries(
            data.get("exam_types"), DEFAULT_EXAM_CONFIG["exam_types"], "exam_types",
        ),
        "import": _normalize_import_settings(data.get("import")),
    }
    if isinstance(data.get("_meta"), dict):
        out["meta"] = dict(data["_meta"])
    return out


def _read_config_stored(db: Any) -> dict[str, Any]:
    try:
        rows = db.query(
            "SELECT value FROM system_setting WHERE tenant_id = ? AND key = ?",
            (_tenant_id(db), CONFIG_SETTING_KEY),
        )
        if rows and rows[0] and rows[0][0]:
            parsed = json.loads(rows[0][0])
            if isinstance(parsed, dict):
                return parsed
    except Exception:  # noqa: BLE001 - 表未初始化时按默认配置
        pass
    return {}


def get_exam_config(db: Any = None) -> dict[str, Any]:
    stored = _read_config_stored(db)
    try:
        return _normalize_exam_config(stored)
    except O5Error:
        return _normalize_exam_config({})


def save_exam_config(
    db: Any, patch: dict[str, Any], *, actor: str = "", reason: str = "",
) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "试卷库配置必须为对象", 422)
    allowed = {"question_types", "difficulties", "subjects", "exam_types", "import"}
    unknown = set(patch) - allowed
    if unknown:
        raise O5Error(
            "KNOWLEDGE_EXAM_CONFIG_INVALID",
            f"未知配置字段: {', '.join(sorted(unknown))}",
            422,
        )
    current = get_exam_config(db)
    merged: dict[str, Any] = {
        "question_types": current["question_types"],
        "difficulties": current["difficulties"],
        "subjects": current["subjects"],
        "exam_types": current["exam_types"],
        "import": dict(current["import"]),
    }
    if "question_types" in patch:
        merged["question_types"] = _normalize_enum_entries(
            patch["question_types"], DEFAULT_EXAM_CONFIG["question_types"], "question_types",
        )
    if "difficulties" in patch:
        merged["difficulties"] = _normalize_enum_entries(
            patch["difficulties"], DEFAULT_EXAM_CONFIG["difficulties"], "difficulties",
        )
    if "exam_types" in patch:
        merged["exam_types"] = _normalize_enum_entries(
            patch["exam_types"], DEFAULT_EXAM_CONFIG["exam_types"], "exam_types",
        )
    if "subjects" in patch:
        merged["subjects"] = _normalize_subjects(patch["subjects"])
    if "import" in patch:
        if patch["import"] is not None and not isinstance(patch["import"], dict):
            raise O5Error("KNOWLEDGE_EXAM_CONFIG_INVALID", "import 必须为对象", 422)
        import_unknown = set(patch["import"] or {}) - {
            "max_questions", "max_file_size_mb", "allowed_extensions",
            "auto_extract_enabled", "auto_extract_note",
        }
        if import_unknown:
            raise O5Error(
                "KNOWLEDGE_EXAM_CONFIG_INVALID",
                f"未知导入配置字段: {', '.join(sorted(import_unknown))}",
                422,
            )
        merged_import = {**current["import"], **(patch["import"] or {})}
        merged["import"] = _normalize_import_settings(merged_import)
    stored = {
        **merged,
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
            (_tenant_id(db), CONFIG_SETTING_KEY, json.dumps(stored, ensure_ascii=False), _now()),
        )
    return get_exam_config(db)


# ================================================================ 基础校验/转换
def _clean_text(value: Any, max_len: int = 500) -> str:
    return " ".join(str(value or "").split()).strip()[:max_len]


def _multiline(value: Any, max_len: int = 20000) -> str:
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()[:max_len]


def _resolve_enum(
    config: dict[str, Any], key: str, value: Any, field: str, *, required: bool = False,
) -> str:
    text = str(value or "").strip()
    if not text:
        if required:
            raise _invalid(f"{field} 不能为空", field)
        return ""
    entries = config.get(key) or []
    lowered = text.lower()
    for entry in entries:
        if entry.get("value") == lowered or entry.get("label") == text:
            return str(entry["value"])
    allowed = "、".join(f"{e.get('value')}({e.get('label')})" for e in entries)
    raise _invalid(f"{field} 不在配置枚举中，可选：{allowed}", field)


def _resolve_subject(config: dict[str, Any], value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    subjects = [str(s) for s in config.get("subjects") or []]
    if text in subjects:
        return text
    raise _invalid(f"subject 不在配置学科列表中，可选：{'、'.join(subjects)}", "subject")


def _parse_year(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise _invalid("year 必须为整数", "year")
    try:
        year = int(value)
    except (TypeError, ValueError) as exc:
        raise _invalid("year 必须为整数", "year") from exc
    if year and not 1900 <= year <= 2100:
        raise _invalid("year 范围 1900-2100（0 表示未填写）", "year")
    return year


def _parse_non_negative_int(value: Any, field: str, default: int = 0, max_value: int = 100000) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise _invalid(f"{field} 必须为整数", field)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise _invalid(f"{field} 必须为整数", field) from exc
    if not 0 <= number <= max_value:
        raise _invalid(f"{field} 范围 0-{max_value}", field)
    return number


def _parse_score(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise _invalid("score 必须为数字", "score")
    try:
        number = round(float(value), 2)
    except (TypeError, ValueError) as exc:
        raise _invalid("score 必须为数字", "score") from exc
    if not 0 <= number <= 1000:
        raise _invalid("score 范围 0-1000", "score")
    return number


def _dict_value(value: Any, field: str) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        parsed = loads(value, None)
        if parsed is None:
            raise _invalid(f"{field} 必须为 JSON 对象", field)
        value = parsed
    if not isinstance(value, dict):
        raise _invalid(f"{field} 必须为对象", field)
    return dict(value)


def _string_list(value: Any, field: str, max_items: int = 100) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("["):
            parsed = loads(raw, [])
            value = parsed if isinstance(parsed, list) else []
        else:
            value = [part.strip() for part in re.split(r"[,，\n]", raw)]
    if not isinstance(value, (list, tuple)):
        raise _invalid(f"{field} 必须为数组", field)
    out: list[str] = []
    for item in value:
        if isinstance(item, (dict, list)):
            raise _invalid(f"{field} 元素必须为字符串", field)
        text = str(item or "").strip()[:128]
        if text and text not in out:
            out.append(text)
    if len(out) > max_items:
        raise _invalid(f"{field} 项数不能超过 {max_items}", field)
    return out


def _normalize_options(value: Any, field: str = "options") -> list[dict[str, str]]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if not raw.startswith("["):
            raise _invalid("options 必须为数组或 JSON 数组", field)
        parsed = loads(raw, None)
        if not isinstance(parsed, list):
            raise _invalid("options 必须为数组或 JSON 数组", field)
        value = parsed
    if not isinstance(value, (list, tuple)):
        raise _invalid("options 必须为数组", field)
    if len(value) > 20:
        raise _invalid("options 项数不能超过 20", field)
    out: list[dict[str, str]] = []
    for idx, item in enumerate(value):
        letter = chr(65 + idx) if idx < 26 else str(idx + 1)
        if isinstance(item, str):
            text = item.strip()
            if not text:
                raise _invalid(f"options[{idx}] 不能为空", field)
            out.append({"key": letter, "text": text[:2000]})
        elif isinstance(item, dict):
            key = str(item.get("key") or item.get("label") or letter).strip()[:16] or letter
            if item.get("text") is not None:
                raw_text = item.get("text")
            elif item.get("content") is not None:
                raw_text = item.get("content")
            else:
                raw_text = item.get("value")
            text = str(raw_text or "").strip()
            if not text:
                raise _invalid(f"options[{idx}] 缺少选项文本", field)
            out.append({"key": key, "text": text[:2000]})
        else:
            raise _invalid(f"options[{idx}] 必须为字符串或对象", field)
    return out


# ================================================================ 行转换
def _paper_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        pid, tenant_id, scene_id, asset_id, title, year, region, exam_type, subject,
        stage, grade, source_type, source_file_name, source_storage_backend, source_blob_key,
        source_sha256, source_mime_type, source_file_size, source_version_id, license_type,
        source_note, status, review_status, metadata, created_by, updated_by, created_at,
        updated_at,
    ) = row
    return {
        "id": str(pid),
        "paper_id": str(pid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "asset_id": str(asset_id),
        "title": str(title or ""),
        "year": int(year or 0),
        "region": str(region or ""),
        "exam_type": str(exam_type or ""),
        "subject": str(subject or ""),
        "stage": str(stage or ""),
        "grade": str(grade or ""),
        "source_type": str(source_type or "manual"),
        "source_file_name": str(source_file_name or ""),
        "source_storage_backend": str(source_storage_backend or ""),
        "source_blob_key": str(source_blob_key or ""),
        "source_sha256": str(source_sha256 or ""),
        "source_mime_type": str(source_mime_type or ""),
        "source_file_size": int(source_file_size or 0),
        "source_version_id": str(source_version_id or ""),
        "has_source_file": bool(source_blob_key),
        "license_type": str(license_type or ""),
        "source_note": str(source_note or ""),
        "status": str(status or "draft"),
        "review_status": str(review_status or "none"),
        "metadata": loads(metadata, {}),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
    }


def _paper_public(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out.pop("tenant_id", None)
    out.pop("source_blob_key", None)
    return out


def _question_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        qid, tenant_id, scene_id, asset_id, paper_id, question_no, question_type, stem,
        options, answer, analysis, difficulty, knowledge_point_ids, score, source_page,
        source_page_end, source_bbox, source_text, source_paper_id, source_version_id,
        license_type, source_note, status, review_status, metadata, created_by, updated_by,
        created_at, updated_at,
    ) = row
    answer_text = str(answer or "")
    analysis_text = str(analysis or "")
    return {
        "id": str(qid),
        "question_id": str(qid),
        "tenant_id": str(tenant_id),
        "scene_id": str(scene_id),
        "asset_id": str(asset_id),
        "paper_id": str(paper_id or ""),
        "question_no": str(question_no or ""),
        "question_type": str(question_type or ""),
        "stem": str(stem or ""),
        "options": loads(options, []),
        "answer": answer_text,
        "analysis": analysis_text,
        "has_answer": bool(answer_text.strip()),
        "has_analysis": bool(analysis_text.strip()),
        "difficulty": str(difficulty or ""),
        "knowledge_point_ids": loads(knowledge_point_ids, []),
        "score": float(score or 0),
        "source_page": int(source_page or 0),
        "source_page_end": int(source_page_end or 0),
        "source_bbox": loads(source_bbox, {}),
        "source_text": str(source_text or ""),
        "source_paper_id": str(source_paper_id or ""),
        "source_version_id": str(source_version_id or ""),
        "license_type": str(license_type or ""),
        "source_note": str(source_note or ""),
        "status": str(status or "draft"),
        "review_status": str(review_status or "none"),
        "metadata": loads(metadata, {}),
        "created_by": str(created_by or ""),
        "updated_by": str(updated_by or ""),
        "created_at": iso_value(created_at),
        "updated_at": iso_value(updated_at),
    }


def _question_public(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    out.pop("tenant_id", None)
    return out


def _review_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        rid, _tid, _sid, asset_id, asset_type, review_type, action, status, reviewer,
        reason, before_json, after_json, created_at,
    ) = row
    return {
        "id": str(rid),
        "asset_id": str(asset_id),
        "asset_type": str(asset_type or ""),
        "review_type": str(review_type or ""),
        "action": str(action or ""),
        "status": str(status or ""),
        "reviewer": str(reviewer or ""),
        "reason": str(reason or ""),
        "before": loads(before_json, {}),
        "after": loads(after_json, {}),
        "created_at": iso_value(created_at),
    }


def _source_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        sid, _tid, _sid, asset_id, source_type, source_ref_type, source_ref_id,
        source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote,
        extractor, extractor_version, confidence, created_at,
    ) = row
    return {
        "id": str(sid),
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


def _asset_base_id(db: Any, tenant_id: str, scene_id: str, asset_id: str) -> str:
    rows = db.query(
        "SELECT knowledge_base_id FROM knowledge_asset "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (asset_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_ASSET_NOT_FOUND", "知识资产不存在", 404)
    return str(rows[0][0] or "")


def _require_paper(
    db: Any, tenant_id: str, scene_id: str, paper_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_PAPER_COLUMNS} FROM knowledge_exam_paper "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (paper_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_EXAM_PAPER_NOT_FOUND", "试卷不存在", 404)
    paper = _paper_dict(rows[0])
    paper["knowledge_base_id"] = _asset_base_id(db, tenant_id, scene_id, paper["asset_id"])
    if knowledge_base_id is not None and paper["knowledge_base_id"] != str(knowledge_base_id):
        raise O5Error("KNOWLEDGE_EXAM_PAPER_NOT_FOUND", "试卷不存在", 404)
    return paper


def _require_question(
    db: Any, tenant_id: str, scene_id: str, question_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    rows = db.query(
        f"SELECT {_QUESTION_COLUMNS} FROM knowledge_exam_question "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (question_id, tenant_id, scene_id),
    )
    if not rows:
        raise O5Error("KNOWLEDGE_EXAM_QUESTION_NOT_FOUND", "试题不存在", 404)
    question = _question_dict(rows[0])
    question["knowledge_base_id"] = _asset_base_id(db, tenant_id, scene_id, question["asset_id"])
    if knowledge_base_id is not None and question["knowledge_base_id"] != str(knowledge_base_id):
        raise O5Error("KNOWLEDGE_EXAM_QUESTION_NOT_FOUND", "试题不存在", 404)
    return question


# ================================================================ 来源/关系/审核辅助
def _append_source(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, *,
    source_type: str, source_ref_type: str, source_ref_id: str = "",
    source_version_id: str = "", page_start: int = 0, page_end: int = 0,
    chapter_path: str = "", locator: str = "", bbox: dict[str, Any] | None = None,
    quote: str = "", extractor: str = "", extractor_version: str = "",
    confidence: float = 1.0,
) -> tuple[dict[str, Any] | None, bool]:
    existing = db.query(
        f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source "
        "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? "
        "AND source_type = ? AND source_ref_type = ? AND source_ref_id = ? "
        "AND source_version_id = ? AND page_start = ? AND page_end = ? "
        "AND chapter_path = ? AND locator = ? ORDER BY created_at DESC LIMIT 1",
        (
            tenant_id, scene_id, asset_id, source_type[:64], source_ref_type[:64],
            source_ref_id[:128], source_version_id[:128], int(page_start or 0),
            int(page_end or 0), chapter_path[:500], locator[:500],
        ),
    )
    if existing:
        return _source_dict(existing[0]), False
    source_id = new_id()
    now = _now()
    db.execute(
        "INSERT INTO knowledge_asset_source "
        "(id, tenant_id, scene_id, asset_id, source_type, source_ref_type, source_ref_id, "
        "source_version_id, page_start, page_end, chapter_path, locator, bbox_json, quote, "
        "extractor, extractor_version, confidence, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            source_id, tenant_id, scene_id, asset_id, source_type[:64], source_ref_type[:64],
            source_ref_id[:128], source_version_id[:128], int(page_start or 0),
            int(page_end or 0), chapter_path[:500], locator[:500], dumps(bbox or {}),
            quote[:4000], extractor[:100], extractor_version[:64],
            max(0.0, min(float(confidence), 1.0)), now,
        ),
    )
    rows = db.query(
        f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source WHERE id = ? AND tenant_id = ?",
        (source_id, tenant_id),
    )
    return (_source_dict(rows[0]) if rows else None), True


def _add_relation(
    db: Any, tenant_id: str, scene_id: str, from_asset_id: str, to_asset_id: str,
    relation_type: str, actor: str, metadata: dict[str, Any] | None = None,
) -> bool:
    if not from_asset_id or not to_asset_id or from_asset_id == to_asset_id:
        return False
    owners = db.query(
        "SELECT id, knowledge_base_id FROM knowledge_asset "
        "WHERE tenant_id = ? AND scene_id = ? AND id IN (?, ?)",
        (tenant_id, scene_id, from_asset_id, to_asset_id),
    )
    owner_map = {str(row[0]): str(row[1] or "") for row in owners}
    if len(owner_map) != 2 or owner_map.get(from_asset_id) != owner_map.get(to_asset_id):
        raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "试题关联资产必须属于同一个知识库", 409)
    existing = db.query(
        "SELECT id FROM knowledge_asset_relation WHERE tenant_id = ? AND scene_id = ? "
        "AND from_asset_id = ? AND to_asset_id = ? AND relation_type = ?",
        (tenant_id, scene_id, from_asset_id, to_asset_id, relation_type),
    )
    if existing:
        return False
    db.execute(
        "INSERT INTO knowledge_asset_relation "
        "(id, tenant_id, scene_id, from_asset_id, to_asset_id, relation_type, metadata, "
        "created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            new_id(), tenant_id, scene_id, from_asset_id, to_asset_id, relation_type,
            dumps(metadata or {}), actor[:128], _now(),
        ),
    )
    return True


def _sync_question_relations(
    db: Any, tenant_id: str, scene_id: str, actor: str, *,
    question_asset_id: str, paper_id: str, question_no: str,
    image_ids: list[str], knowledge_point_ids: list[str],
) -> None:
    db.execute(
        "DELETE FROM knowledge_asset_relation WHERE tenant_id = ? AND scene_id = ? "
        "AND from_asset_id = ? AND relation_type IN "
        "('part_of_paper', 'uses_image', 'tests_knowledge_point')",
        (tenant_id, scene_id, question_asset_id),
    )
    if paper_id:
        paper_rows = db.query(
            "SELECT asset_id FROM knowledge_exam_paper WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (paper_id, tenant_id, scene_id),
        )
        if paper_rows:
            _add_relation(
                db, tenant_id, scene_id, question_asset_id, str(paper_rows[0][0]),
                "part_of_paper", actor, {"paper_id": paper_id, "question_no": question_no},
            )
    for image_id in image_ids:
        rows = db.query(
            "SELECT asset_id FROM knowledge_image_asset WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (image_id, tenant_id, scene_id),
        )
        if rows:
            _add_relation(
                db, tenant_id, scene_id, question_asset_id, str(rows[0][0]),
                "uses_image", actor, {"image_id": image_id},
            )
    for kp_id in knowledge_point_ids:
        rows = db.query(
            "SELECT id FROM knowledge_asset WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (kp_id, tenant_id, scene_id),
        )
        if rows:
            _add_relation(
                db, tenant_id, scene_id, question_asset_id, kp_id,
                "tests_knowledge_point", actor, {},
            )


def _question_image_ids(
    db: Any, tenant_id: str, scene_id: str, question_asset_id: str,
) -> list[str]:
    rows = db.query(
        "SELECT r.to_asset_id, r.metadata, i.id FROM knowledge_asset_relation r "
        "LEFT JOIN knowledge_image_asset i "
        "ON i.asset_id = r.to_asset_id AND i.tenant_id = r.tenant_id AND i.scene_id = r.scene_id "
        "WHERE r.tenant_id = ? AND r.scene_id = ? AND r.from_asset_id = ? "
        "AND r.relation_type = 'uses_image' ORDER BY r.created_at ASC",
        (tenant_id, scene_id, question_asset_id),
    )
    out: list[str] = []
    for to_asset_id, meta_json, image_id in rows:
        meta = loads(meta_json, {})
        candidate = str(meta.get("image_id") or image_id or to_asset_id)
        if candidate and candidate not in out:
            out.append(candidate)
    return out


def _validate_image_refs(
    db: Any, tenant_id: str, scene_id: str, image_ids: list[str],
    knowledge_base_id: str = "",
) -> None:
    for image_id in image_ids:
        rows = db.query(
            "SELECT status, knowledge_base_id FROM knowledge_image_asset "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (image_id, tenant_id, scene_id),
        )
        if not rows:
            raise _invalid(f"配图不存在（需为当前场景图片资产）: {image_id}", "image_ids")
        if knowledge_base_id and str(rows[0][1] or "") != knowledge_base_id:
            raise _invalid(f"配图必须属于当前知识库: {image_id}", "image_ids")
        if str(rows[0][0] or "") == "archived":
            raise _invalid(f"已归档图片不可引用: {image_id}", "image_ids")


def _question_asset_metadata(fields: dict[str, Any], paper_id: str) -> dict[str, Any]:
    return {
        "paper_id": paper_id,
        "question_no": fields.get("question_no") or "",
        "question_type": fields.get("question_type") or "",
        "difficulty": fields.get("difficulty") or "",
        "score": float(fields.get("score") or 0),
        "has_answer": bool(str(fields.get("answer") or "").strip()),
        "has_analysis": bool(str(fields.get("analysis") or "").strip()),
    }


def _paper_asset_metadata(paper: dict[str, Any]) -> dict[str, Any]:
    return {
        "year": int(paper.get("year") or 0),
        "region": paper.get("region") or "",
        "exam_type": paper.get("exam_type") or "",
        "subject": paper.get("subject") or "",
        "stage": paper.get("stage") or "",
        "grade": paper.get("grade") or "",
        "has_source_file": bool(paper.get("source_blob_key")),
    }


# ================================================================ 试卷载荷解析
def _parse_paper_payload(
    body: dict[str, Any], config: dict[str, Any], *, current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise O5Error("KNOWLEDGE_EXAM_INVALID_BODY", "试卷数据必须为对象", 422)
    unknown = set(body) - _PAPER_FIELDS
    if unknown:
        raise _invalid(f"不支持字段: {', '.join(sorted(unknown))}")
    base = current or {
        "title": "", "year": 0, "region": "", "exam_type": "", "subject": "",
        "stage": "", "grade": "", "license_type": "", "source_note": "", "metadata": {},
        "knowledge_base_id": "",
    }
    title = _clean_text(body.get("title", base["title"]), 300)
    if not title:
        raise _invalid("title 不能为空", "title")
    year = _parse_year(body.get("year", base["year"]), default=int(base.get("year") or 0))
    region = _clean_text(body.get("region", base["region"]), 100)
    exam_type = _resolve_enum(
        config, "exam_types", body.get("exam_type", base["exam_type"]), "exam_type",
    )
    subject = _resolve_subject(config, body.get("subject", base["subject"]))
    stage = _clean_text(body.get("stage", base["stage"]), 100)
    grade = _clean_text(body.get("grade", base["grade"]), 100)
    license_type = _clean_text(body.get("license_type", base["license_type"]), 100)
    source_note = _clean_text(body.get("source_note", base["source_note"]), 500)
    metadata = dict(base.get("metadata") or {})
    if "metadata" in body:
        metadata = _dict_value(body.get("metadata"), "metadata")
    return {
        "title": title,
        "year": year,
        "region": region,
        "exam_type": exam_type,
        "subject": subject,
        "stage": stage,
        "grade": grade,
        "license_type": license_type,
        "source_note": source_note,
        "metadata": metadata,
        "knowledge_base_id": str(body.get("knowledge_base_id", base.get("knowledge_base_id", "")) or "").strip(),
    }


def _parse_question_payload(
    body: dict[str, Any], config: dict[str, Any], *,
    current: dict[str, Any] | None = None,
    paper_id: str = "",
    default_source_version_id: str = "",
) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise O5Error("KNOWLEDGE_EXAM_INVALID_BODY", "试题数据必须为对象", 422)
    unknown = set(body) - _QUESTION_FIELDS
    if unknown:
        raise _invalid(f"不支持字段: {', '.join(sorted(unknown))}")
    base = current or {
        "question_no": "", "question_type": "", "stem": "", "options": [],
        "answer": "", "analysis": "", "difficulty": "", "knowledge_point_ids": [],
        "image_ids": [], "score": 0, "source_page": 0, "source_page_end": 0,
        "source_bbox": {}, "source_text": "", "source_paper_id": "",
        "source_version_id": "", "license_type": "", "source_note": "", "metadata": {},
        "knowledge_base_id": "",
    }
    question_no = _clean_text(body.get("question_no", base["question_no"]), 64)
    if not question_no:
        raise _invalid("question_no 不能为空", "question_no")
    question_type = _resolve_enum(
        config, "question_types", body.get("question_type", base["question_type"]),
        "question_type", required=True,
    )
    stem = _multiline(body.get("stem", base["stem"]), 40000)
    if not stem:
        raise _invalid("stem 不能为空", "stem")
    options = _normalize_options(body.get("options", base["options"]))
    answer = _multiline(body.get("answer", base["answer"]), 20000)
    analysis = _multiline(body.get("analysis", base["analysis"]), 40000)
    difficulty = _resolve_enum(
        config, "difficulties", body.get("difficulty", base["difficulty"]), "difficulty",
    )
    kp_ids = _string_list(
        body.get("knowledge_point_ids", base["knowledge_point_ids"]),
        "knowledge_point_ids", max_items=100,
    )
    image_ids = _string_list(
        body.get("image_ids", base["image_ids"]), "image_ids", max_items=50,
    )
    score = _parse_score(body.get("score", base["score"]), default=float(base.get("score") or 0))
    source_page = _parse_non_negative_int(body.get("source_page", base["source_page"]), "source_page")
    source_page_end = _parse_non_negative_int(
        body.get("source_page_end", base["source_page_end"]), "source_page_end",
    )
    source_bbox = dict(base.get("source_bbox") or {})
    if "source_bbox" in body:
        source_bbox = _dict_value(body.get("source_bbox"), "source_bbox")
    source_text = _multiline(body.get("source_text", base["source_text"]), 40000)
    source_paper_id = _clean_text(
        body.get("source_paper_id", base["source_paper_id"]), 128,
    )
    if not source_paper_id and paper_id:
        source_paper_id = paper_id
    source_version_id = _clean_text(
        body.get("source_version_id", base["source_version_id"]), 128,
    )
    if not source_version_id and default_source_version_id:
        source_version_id = default_source_version_id
    license_type = _clean_text(body.get("license_type", base["license_type"]), 100)
    source_note = _clean_text(body.get("source_note", base["source_note"]), 500)
    metadata = dict(base.get("metadata") or {})
    if "metadata" in body:
        metadata = _dict_value(body.get("metadata"), "metadata")
    return {
        "question_no": question_no,
        "question_type": question_type,
        "stem": stem,
        "options": options,
        "answer": answer,
        "analysis": analysis,
        "difficulty": difficulty,
        "knowledge_point_ids": kp_ids,
        "image_ids": image_ids,
        "score": score,
        "source_page": source_page,
        "source_page_end": source_page_end,
        "source_bbox": source_bbox,
        "source_text": source_text,
        "source_paper_id": source_paper_id,
        "source_version_id": source_version_id,
        "license_type": license_type,
        "source_note": source_note,
        "metadata": metadata,
        "knowledge_base_id": str(body.get("knowledge_base_id", base.get("knowledge_base_id", "")) or "").strip(),
    }


# ================================================================ 试卷 CRUD
def _insert_paper(
    db: Any, tenant_id: str, scene_id: str, actor: str, fields: dict[str, Any],
) -> str:
    paper_id = new_id()
    asset_id = new_id()
    now = _now()
    metadata = fields.get("metadata") or {}
    db.execute(
        "INSERT INTO knowledge_asset "
        "(id, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id, "
        "title, description, status, review_status, version, metadata, created_by, updated_by, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,'draft','none',1,?,?,?,?,?)",
        (
            asset_id, tenant_id, scene_id, fields["knowledge_base_id"], "exam_paper", "manual", "exam_paper", paper_id,
            fields["title"][:200], fields.get("source_note") or "",
            dumps(_paper_asset_metadata(fields)), actor[:128], actor[:128], now, now,
        ),
    )
    db.execute(
        "INSERT INTO knowledge_exam_paper "
        "(id, tenant_id, scene_id, asset_id, title, year, region, exam_type, subject, "
        "stage, grade, source_type, source_file_name, source_storage_backend, source_blob_key, "
        "source_sha256, source_mime_type, source_file_size, source_version_id, license_type, "
        "source_note, status, review_status, metadata, created_by, updated_by, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,'manual','','','','','',0,'',?,?,'draft','none',?,?,?,?,?)",
        (
            paper_id, tenant_id, scene_id, asset_id, fields["title"], fields["year"],
            fields["region"], fields["exam_type"], fields["subject"], fields["stage"],
            fields["grade"], fields["license_type"], fields["source_note"],
            dumps(metadata), actor[:128], actor[:128], now, now,
        ),
    )
    _append_source(
        db, tenant_id, scene_id, asset_id, source_type="manual", source_ref_type="paper",
        source_ref_id=paper_id, locator=fields["title"][:200],
        quote=fields.get("source_note") or "", extractor="manual", extractor_version="v1",
    )
    return paper_id


def create_paper(
    db: Any, tenant_id: str, scene_id: str, actor: str, body: dict[str, Any],
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    config = get_exam_config(db)
    base_id = str((body or {}).get("knowledge_base_id") or "").strip()
    if not base_id:
        raise O5Error("KNOWLEDGE_BASE_REQUIRED", "新建试卷必须选择知识库", 422)
    require_writable_scope(db, tenant_id, scene_id, base_id)
    fields = _parse_paper_payload(body, config)
    fields["knowledge_base_id"] = base_id
    with db.transaction():
        paper_id = _insert_paper(db, tenant_id, scene_id, actor, fields)
    return get_paper_detail(db, tenant_id, scene_id, paper_id)


def update_paper(
    db: Any, tenant_id: str, scene_id: str, paper_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    paper = _require_paper(db, tenant_id, scene_id, paper_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, paper["knowledge_base_id"])
    if paper["status"] != "draft":
        raise O5Error("KNOWLEDGE_EXAM_IMMUTABLE", "仅草稿状态试卷可编辑（已提交审核/发布/归档不可修改）", 409)
    config = get_exam_config(db)
    fields = _parse_paper_payload(body, config, current=paper)
    requested_base_id = str(fields.get("knowledge_base_id") or "")
    if requested_base_id and requested_base_id != paper["knowledge_base_id"]:
        raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "试卷不能移动到其他知识库", 409)
    fields["knowledge_base_id"] = paper["knowledge_base_id"]
    now = _now()
    with db.transaction():
        db.execute(
            "UPDATE knowledge_exam_paper SET title = ?, year = ?, region = ?, exam_type = ?, "
            "subject = ?, stage = ?, grade = ?, license_type = ?, source_note = ?, metadata = ?, "
            "updated_by = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (
                fields["title"], fields["year"], fields["region"], fields["exam_type"],
                fields["subject"], fields["stage"], fields["grade"], fields["license_type"],
                fields["source_note"], dumps(fields["metadata"]), actor[:128], now,
                paper_id, tenant_id, scene_id,
            ),
        )
        refreshed = _require_paper(db, tenant_id, scene_id, paper_id)
        db.execute(
            "UPDATE knowledge_asset SET title = ?, description = ?, metadata = ?, "
            "version = version + 1, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (
                fields["title"][:200], fields["source_note"], dumps(_paper_asset_metadata(refreshed)),
                actor[:128], now, paper["asset_id"], tenant_id, scene_id,
            ),
        )
    return get_paper_detail(db, tenant_id, scene_id, paper_id)


def get_paper_detail(
    db: Any, tenant_id: str, scene_id: str, paper_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    paper = _require_paper(db, tenant_id, scene_id, paper_id, knowledge_base_id)
    out = _paper_public(paper)
    asset_id = paper["asset_id"]
    out["sources"] = [
        _source_dict(r)
        for r in db.query(
            f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source "
            "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
            (tenant_id, scene_id, asset_id),
        )
    ]
    out["reviews"] = [
        _review_dict(r)
        for r in db.query(
            f"SELECT {_REVIEW_COLUMNS} FROM knowledge_asset_review "
            "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
            (tenant_id, scene_id, asset_id),
        )
    ]
    question_rows = db.query(
        f"SELECT {_QUESTION_COLUMNS} FROM knowledge_exam_question "
        "WHERE tenant_id = ? AND scene_id = ? AND paper_id = ? ORDER BY question_no ASC, created_at ASC",
        (tenant_id, scene_id, paper_id),
    )
    questions = []
    for row in question_rows:
        question = _question_dict(row)
        question["knowledge_base_id"] = _asset_base_id(db, tenant_id, scene_id, question["asset_id"])
        questions.append(_question_public(question))
    out["questions"] = questions
    out["question_count"] = len(questions)
    out["auto_extract"] = _auto_extract_status(get_exam_config(db))
    out["file_url"] = (
        f"/api/ops/knowledge/scenes/{scene_id}/papers/{paper_id}/file?knowledge_base_id={paper['knowledge_base_id']}"
        if paper.get("has_source_file") else ""
    )
    return out


def list_papers(
    db: Any, tenant_id: str, scene_id: str, *,
    q: str = "", year: Any = "", region: str = "", exam_type: str = "",
    subject: str = "", stage: str = "", grade: str = "", status: str = "",
    review_status: str = "", knowledge_base_id: str = "", limit: Any = 20, offset: Any = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    _require_education_scene(db, tenant_id, scene_id)
    try:
        size = max(1, min(int(limit or 20), 200))
    except (TypeError, ValueError):
        size = 20
    try:
        off = max(0, int(offset or 0))
    except (TypeError, ValueError):
        off = 0
    where = ["tenant_id = ?", "scene_id = ?"]
    params: list[Any] = [tenant_id, scene_id]
    if knowledge_base_id:
        where.append("asset_id IN (SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?)")
        params.extend([tenant_id, scene_id, knowledge_base_id])
    if str(year or "").strip():
        where.append("year = ?")
        params.append(_parse_year(year))
    for key, value in (
        ("region", region), ("exam_type", exam_type), ("subject", subject),
        ("stage", stage), ("grade", grade),
    ):
        if value:
            where.append(f"{key} = ?")
            params.append(str(value).strip())
    if status:
        if status not in EXAM_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知试卷状态", 422)
        where.append("status = ?")
        params.append(status)
    if review_status:
        if review_status not in REVIEW_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知审核状态", 422)
        where.append("review_status = ?")
        params.append(review_status)
    kw = str(q or "").strip().lower()
    if kw:
        like = f"%{kw}%"
        where.append(
            "(LOWER(title) LIKE ? OR LOWER(region) LIKE ? OR LOWER(source_file_name) LIKE ? "
            "OR LOWER(source_note) LIKE ? OR LOWER(metadata) LIKE ?)"
        )
        params.extend([like] * 5)
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_exam_paper WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_PAPER_COLUMNS} FROM knowledge_exam_paper WHERE {clause} "
        "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    counts = {
        str(r[0]): int(r[1] or 0)
        for r in db.query(
            "SELECT paper_id, COUNT(*) FROM knowledge_exam_question "
            "WHERE tenant_id = ? AND scene_id = ? AND paper_id <> '' GROUP BY paper_id",
            (tenant_id, scene_id),
        )
    }
    items = []
    for row in rows:
        paper = _paper_dict(row)
        paper["knowledge_base_id"] = _asset_base_id(db, tenant_id, scene_id, paper["asset_id"])
        item = _paper_public(paper)
        item["question_count"] = counts.get(item["id"], 0)
        item["file_url"] = (
            f"/api/ops/knowledge/scenes/{scene_id}/papers/{item['id']}/file?knowledge_base_id={item['knowledge_base_id']}"
            if item.get("has_source_file") else ""
        )
        items.append(item)
    return items, {
        "limit": size, "offset": off, "total": total,
        "has_more": off + len(items) < total, "next_cursor": None,
    }


def _sort_key_factory(order: list[str]):
    index = {value: idx for idx, value in enumerate(order)}
    def _key(value: str) -> tuple[int, str]:
        return (index.get(value, len(order)), value)
    return _key


def get_paper_facets(
    db: Any, tenant_id: str, scene_id: str, knowledge_base_id: str = "",
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    config = get_exam_config(db)
    exam_order = [str(e["value"]) for e in config.get("exam_types") or []]
    subject_order = [str(s) for s in config.get("subjects") or []]
    sql = (
        "SELECT year, region, exam_type, subject, COUNT(*) FROM knowledge_exam_paper "
        "WHERE tenant_id = ? AND scene_id = ?"
    )
    params: tuple[Any, ...] = (tenant_id, scene_id)
    if knowledge_base_id:
        sql += " AND asset_id IN (SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?)"
        params += (tenant_id, scene_id, knowledge_base_id)
    rows = db.query(sql + " GROUP BY year, region, exam_type, subject", params)
    tree: dict[int, dict[str, Any]] = {}
    for year_raw, region_raw, exam_raw, subject_raw, count in rows:
        year = int(year_raw or 0)
        region = str(region_raw or "")
        exam = str(exam_raw or "")
        subject = str(subject_raw or "")
        node_year = tree.setdefault(year, {"value": year, "count": 0, "regions": {}})
        node_year["count"] += int(count or 0)
        node_region = node_year["regions"].setdefault(
            region, {"value": region, "count": 0, "exam_types": {}},
        )
        node_region["count"] += int(count or 0)
        node_exam = node_region["exam_types"].setdefault(
            exam, {"value": exam, "count": 0, "subjects": {}},
        )
        node_exam["count"] += int(count or 0)
        node_subject = node_exam["subjects"].setdefault(subject, {"value": subject, "count": 0})
        node_subject["count"] += int(count or 0)
    exam_key = _sort_key_factory(exam_order)
    subject_key = _sort_key_factory(subject_order)
    hierarchy: list[dict[str, Any]] = []
    for year in sorted(tree.keys(), reverse=True):
        node_year = tree[year]
        region_nodes = []
        for region in sorted(node_year["regions"].keys()):
            node_region = node_year["regions"][region]
            exam_nodes = []
            for exam in sorted(node_region["exam_types"].keys(), key=exam_key):
                node_exam = node_region["exam_types"][exam]
                subject_nodes = []
                for subject in sorted(node_exam["subjects"].keys(), key=subject_key):
                    node_subject = node_exam["subjects"][subject]
                    subject_nodes.append({
                        "name": subject or "未填写",
                        "value": subject,
                        "count": node_subject["count"],
                        "children": [],
                    })
                exam_nodes.append({
                    "name": exam or "未填写",
                    "value": exam,
                    "count": node_exam["count"],
                    "children": subject_nodes,
                })
            region_nodes.append({
                "name": region or "未填写",
                "value": region,
                "count": node_region["count"],
                "children": exam_nodes,
            })
        hierarchy.append({
            "name": str(year) if year else "未填写年份",
            "value": str(year),
            "count": node_year["count"],
            "children": region_nodes,
        })
    totals_rows = db.query(
        "SELECT COUNT(*), "
        "SUM(CASE WHEN status = 'published' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN status = 'draft' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN status = 'archived' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN source_blob_key <> '' THEN 1 ELSE 0 END) "
        "FROM knowledge_exam_paper WHERE tenant_id = ? AND scene_id = ?",
        (tenant_id, scene_id),
    )[0]
    q_rows = db.query(
        "SELECT COUNT(*), "
        "SUM(CASE WHEN paper_id = '' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN status = 'published' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN answer = '' THEN 1 ELSE 0 END), "
        "SUM(CASE WHEN analysis = '' THEN 1 ELSE 0 END) "
        "FROM knowledge_exam_question WHERE tenant_id = ? AND scene_id = ?",
        (tenant_id, scene_id),
    )[0]

    def _group(table: str, column: str) -> list[dict[str, Any]]:
        return [
            {"name": str(r[0] or ""), "count": int(r[1] or 0)}
            for r in db.query(
                f"SELECT {column}, COUNT(*) FROM {table} "
                "WHERE tenant_id = ? AND scene_id = ? GROUP BY " + column + " ORDER BY COUNT(*) DESC",
                (tenant_id, scene_id),
            )
        ]

    return {
        "scene_id": scene_id,
        "hierarchy": hierarchy,
        "statuses": _group("knowledge_exam_paper", "status"),
        "review_statuses": _group("knowledge_exam_paper", "review_status"),
        "question_types": _group("knowledge_exam_question", "question_type"),
        "difficulties": _group("knowledge_exam_question", "difficulty"),
        "totals": {
            "papers": int(totals_rows[0] or 0),
            "published_papers": int(totals_rows[1] or 0),
            "draft_papers": int(totals_rows[2] or 0),
            "archived_papers": int(totals_rows[3] or 0),
            "papers_with_source_file": int(totals_rows[4] or 0),
            "questions": int(q_rows[0] or 0),
            "standalone_questions": int(q_rows[1] or 0),
            "published_questions": int(q_rows[2] or 0),
            "questions_missing_answer": int(q_rows[3] or 0),
            "questions_missing_analysis": int(q_rows[4] or 0),
        },
    }


# ================================================================ 原始试卷文件（KnowledgeStorage）
def _max_file_bytes(config: dict[str, Any]) -> int:
    return int(config["import"]["max_file_size_mb"]) * 1024 * 1024


def _validate_source_file(file_name: str, raw: bytes, config: dict[str, Any]) -> str:
    clean_name = os.path.basename(str(file_name or "").replace("\\", "/")).strip()
    if not clean_name or len(clean_name) > 200:
        raise _invalid("试卷文件名不合法", "file")
    if not raw:
        raise O5Error("KNOWLEDGE_EXAM_FILE_EMPTY", "试卷文件内容为空", 422)
    if len(raw) > _max_file_bytes(config):
        raise O5Error(
            "KNOWLEDGE_EXAM_FILE_TOO_LARGE",
            f"试卷文件大小超过限制 {config['import']['max_file_size_mb']}MB",
            413,
        )
    ext = os.path.splitext(clean_name)[1].lower()
    allowed = [str(e).lower() for e in config["import"]["allowed_extensions"]]
    if ext not in allowed:
        raise O5Error(
            "KNOWLEDGE_EXAM_FILE_TYPE_UNSUPPORTED",
            f"不支持的试卷文件类型 {ext or '(无扩展名)'}，允许：{', '.join(allowed)}",
            415,
        )
    return clean_name


def upload_paper_file(
    db: Any, tenant_id: str, scene_id: str, paper_id: str, actor: str,
    *, raw: bytes, file_name: str, knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    paper = _require_paper(db, tenant_id, scene_id, paper_id, knowledge_base_id)
    if paper["status"] != "draft":
        raise O5Error("KNOWLEDGE_EXAM_IMMUTABLE", "仅草稿状态试卷可上传/替换原始文件", 409)
    config = get_exam_config(db)
    clean_name = _validate_source_file(file_name, raw, config)
    ext = os.path.splitext(clean_name)[1].lower()
    mime = _MIME_BY_EXT.get(ext, "application/octet-stream")
    sha256 = hashlib.sha256(raw).hexdigest()
    storage = get_knowledge_storage()
    key = storage.generate_object_key(
        tenant_id=tenant_id, scene_id=scene_id, knowledge_base_id=paper["knowledge_base_id"],
        document_id=paper_id, version_id="source",
    )
    try:
        ref = storage.put_object(
            io.BytesIO(raw),
            metadata={
                "tenant_id": tenant_id, "scene_id": scene_id, "kind": "exam_paper_source",
                "file_name": clean_name, "mime_type": mime,
            },
            object_key=key,
        )
    except KnowledgeStorageError as exc:
        raise O5Error("KNOWLEDGE_FILE_STORAGE_FAILED", f"试卷文件存储失败: {exc}", 503) from exc
    now = _now()
    version_id = f"sha256:{sha256[:16]}"
    with db.transaction():
        db.execute(
            "UPDATE knowledge_exam_paper SET source_type = 'upload', source_file_name = ?, "
            "source_storage_backend = ?, source_blob_key = ?, source_sha256 = ?, "
            "source_mime_type = ?, source_file_size = ?, source_version_id = ?, "
            "updated_by = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (
                clean_name, ref.storage_backend, ref.blob_key, sha256, mime, len(raw),
                version_id, actor[:128], now, paper_id, tenant_id, scene_id,
            ),
        )
        refreshed = _require_paper(db, tenant_id, scene_id, paper_id)
        db.execute(
            "UPDATE knowledge_asset SET metadata = ?, version = version + 1, "
            "updated_by = ?, updated_at = ? WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (
                dumps(_paper_asset_metadata(refreshed)), actor[:128], now,
                paper["asset_id"], tenant_id, scene_id,
            ),
        )
        _append_source(
            db, tenant_id, scene_id, paper["asset_id"], source_type="upload",
            source_ref_type="paper_file", source_ref_id=paper_id,
            source_version_id=version_id, locator=clean_name,
            quote=paper.get("source_note") or "", extractor="manual_upload",
            extractor_version="v1",
        )
    return get_paper_detail(db, tenant_id, scene_id, paper_id)


def paper_file_stream(
    db: Any, tenant_id: str, scene_id: str, paper_id: str,
    knowledge_base_id: str | None = None,
) -> tuple[Any, str, str, int]:
    _require_education_scene(db, tenant_id, scene_id)
    paper = _require_paper(db, tenant_id, scene_id, paper_id, knowledge_base_id)
    if not paper.get("source_blob_key"):
        raise O5Error("KNOWLEDGE_EXAM_FILE_NOT_FOUND", "试卷暂无原始文件", 404)
    storage = get_knowledge_storage(paper["source_storage_backend"] or None)
    ref = ObjectRef(
        storage_backend=paper["source_storage_backend"] or storage.backend,
        blob_key=paper["source_blob_key"],
    )
    try:
        stream = storage.get_object_stream(ref)
    except KnowledgeStorageError as exc:
        raise O5Error("KNOWLEDGE_FILE_STORAGE_FAILED", f"读取试卷文件失败: {exc}", 503) from exc
    return (
        stream,
        paper["source_file_name"] or f"{paper_id}.bin",
        paper["source_mime_type"] or "application/octet-stream",
        int(paper["source_file_size"] or 0),
    )


# ================================================================ 试题 CRUD / 导入
def _insert_question(
    db: Any, tenant_id: str, scene_id: str, actor: str, fields: dict[str, Any], *,
    paper_id: str, source_type: str, source_ref_type: str, source_ref_id: str,
    extractor: str, extractor_version: str,
) -> str:
    question_id = new_id()
    asset_id = new_id()
    now = _now()
    title = f"第{fields['question_no']}题 {fields['stem'][:80]}".strip()[:200]
    description = fields["stem"][:500]
    db.execute(
        "INSERT INTO knowledge_asset "
        "(id, tenant_id, scene_id, knowledge_base_id, asset_type, source_type, source_ref_type, source_ref_id, "
        "title, description, status, review_status, version, metadata, created_by, updated_by, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,'draft','none',1,?,?,?,?,?)",
        (
            asset_id, tenant_id, scene_id, fields["knowledge_base_id"], "question", source_type, "question", question_id,
            title, description, dumps(_question_asset_metadata(fields, paper_id)),
            actor[:128], actor[:128], now, now,
        ),
    )
    db.execute(
        "INSERT INTO knowledge_exam_question "
        "(id, tenant_id, scene_id, asset_id, paper_id, question_no, question_type, stem, options, "
        "answer, analysis, difficulty, knowledge_point_ids, score, source_page, source_page_end, "
        "source_bbox, source_text, source_paper_id, source_version_id, license_type, source_note, "
        "status, review_status, metadata, created_by, updated_by, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'draft','none',?,?,?,?,?)",
        (
            question_id, tenant_id, scene_id, asset_id, paper_id, fields["question_no"],
            fields["question_type"], fields["stem"], dumps(fields["options"]),
            fields["answer"], fields["analysis"], fields["difficulty"],
            dumps(fields["knowledge_point_ids"]), float(fields["score"]),
            int(fields["source_page"]), int(fields["source_page_end"]),
            dumps(fields["source_bbox"]), fields["source_text"], fields["source_paper_id"],
            fields["source_version_id"], fields["license_type"], fields["source_note"],
            dumps(fields["metadata"]), actor[:128], actor[:128], now, now,
        ),
    )
    _append_source(
        db, tenant_id, scene_id, asset_id, source_type=source_type,
        source_ref_type=source_ref_type, source_ref_id=source_ref_id,
        source_version_id=fields["source_version_id"],
        page_start=int(fields["source_page"]), page_end=int(fields["source_page_end"]),
        locator=f"Q{fields['question_no']}"[:500], bbox=fields["source_bbox"],
        quote=fields["source_text"] or fields["source_note"],
        extractor=extractor, extractor_version=extractor_version,
    )
    _sync_question_relations(
        db, tenant_id, scene_id, actor,
        question_asset_id=asset_id, paper_id=paper_id,
        question_no=fields["question_no"], image_ids=fields["image_ids"],
        knowledge_point_ids=fields["knowledge_point_ids"],
    )
    return question_id


def _update_question_row(
    db: Any, tenant_id: str, scene_id: str, actor: str, question: dict[str, Any],
    fields: dict[str, Any], *, paper_id: str,
) -> None:
    now = _now()
    db.execute(
        "UPDATE knowledge_exam_question SET paper_id = ?, question_no = ?, question_type = ?, "
        "stem = ?, options = ?, answer = ?, analysis = ?, difficulty = ?, "
        "knowledge_point_ids = ?, score = ?, source_page = ?, source_page_end = ?, "
        "source_bbox = ?, source_text = ?, source_paper_id = ?, source_version_id = ?, "
        "license_type = ?, source_note = ?, metadata = ?, updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (
            paper_id, fields["question_no"], fields["question_type"], fields["stem"],
            dumps(fields["options"]), fields["answer"], fields["analysis"],
            fields["difficulty"], dumps(fields["knowledge_point_ids"]),
            float(fields["score"]), int(fields["source_page"]),
            int(fields["source_page_end"]), dumps(fields["source_bbox"]),
            fields["source_text"], fields["source_paper_id"], fields["source_version_id"],
            fields["license_type"], fields["source_note"], dumps(fields["metadata"]),
            actor[:128], now, question["id"], tenant_id, scene_id,
        ),
    )
    title = f"第{fields['question_no']}题 {fields['stem'][:80]}".strip()[:200]
    db.execute(
        "UPDATE knowledge_asset SET title = ?, description = ?, metadata = ?, "
        "version = version + 1, updated_by = ?, updated_at = ? "
        "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
        (
            title, fields["stem"][:500],
            dumps(_question_asset_metadata(fields, paper_id)),
            actor[:128], now, question["asset_id"], tenant_id, scene_id,
        ),
    )
    _sync_question_relations(
        db, tenant_id, scene_id, actor,
        question_asset_id=question["asset_id"], paper_id=paper_id,
        question_no=fields["question_no"], image_ids=fields["image_ids"],
        knowledge_point_ids=fields["knowledge_point_ids"],
    )


def create_question(
    db: Any, tenant_id: str, scene_id: str, actor: str, body: dict[str, Any],
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    payload = dict(body) if isinstance(body, dict) else {}
    paper_id = str(payload.pop("paper_id", "") or "").strip()
    requested_base_id = str(payload.get("knowledge_base_id") or "").strip()
    paper = None
    if paper_id:
        paper = _require_paper(db, tenant_id, scene_id, paper_id)
        if paper["status"] == "archived":
            raise O5Error("KNOWLEDGE_EXAM_IMMUTABLE", "已归档试卷不可新增试题", 409)
        base_id = str(paper.get("knowledge_base_id") or "")
        if requested_base_id and requested_base_id != base_id:
            raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "试题必须归属其试卷所在知识库", 409)
    else:
        base_id = requested_base_id
    if not base_id:
        raise O5Error("KNOWLEDGE_BASE_REQUIRED", "新建试题必须选择知识库", 422)
    require_writable_scope(db, tenant_id, scene_id, base_id)
    payload["knowledge_base_id"] = base_id
    config = get_exam_config(db)
    default_version = paper["source_version_id"] if paper_id else ""
    fields = _parse_question_payload(
        payload, config, paper_id=paper_id, default_source_version_id=default_version,
    )
    fields["knowledge_base_id"] = base_id
    _validate_image_refs(db, tenant_id, scene_id, fields["image_ids"], base_id)
    with db.transaction():
        question_id = _insert_question(
            db, tenant_id, scene_id, actor, fields, paper_id=paper_id,
            source_type="manual",
            source_ref_type="paper" if paper_id else "manual",
            source_ref_id=paper_id if paper_id else "",
            extractor="manual", extractor_version="v1",
        )
    return get_question_detail(db, tenant_id, scene_id, question_id)


def update_question(
    db: Any, tenant_id: str, scene_id: str, question_id: str, actor: str,
    body: dict[str, Any], knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    question = _require_question(db, tenant_id, scene_id, question_id, knowledge_base_id)
    require_writable_scope(db, tenant_id, scene_id, question["knowledge_base_id"])
    if question["status"] != "draft":
        raise O5Error("KNOWLEDGE_EXAM_IMMUTABLE", "仅草稿状态试题可编辑（已提交审核/发布/归档不可修改）", 409)
    payload = dict(body) if isinstance(body, dict) else {}
    if "paper_id" in payload:
        paper_id = str(payload.pop("paper_id") or "").strip()
    else:
        paper_id = question["paper_id"]
    if paper_id:
        paper = _require_paper(db, tenant_id, scene_id, paper_id)
        if paper["status"] == "archived":
            raise O5Error("KNOWLEDGE_EXAM_IMMUTABLE", "已归档试卷不可关联试题", 409)
        if paper["knowledge_base_id"] != question["knowledge_base_id"]:
            raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "试题与试卷必须属于同一个知识库", 409)
    if "knowledge_base_id" in payload and str(payload["knowledge_base_id"] or "") != question["knowledge_base_id"]:
        raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "试题不能移动到其他知识库", 409)
    payload["knowledge_base_id"] = question["knowledge_base_id"]
    config = get_exam_config(db)
    current = dict(question)
    current["image_ids"] = _question_image_ids(db, tenant_id, scene_id, question["asset_id"])
    fields = _parse_question_payload(payload, config, current=current, paper_id=paper_id)
    _validate_image_refs(db, tenant_id, scene_id, fields["image_ids"], question["knowledge_base_id"])
    with db.transaction():
        _update_question_row(
            db, tenant_id, scene_id, actor, question, fields, paper_id=paper_id,
        )
    return get_question_detail(db, tenant_id, scene_id, question_id)


def _question_payload_for_import(
    item: dict[str, Any], config: dict[str, Any], *,
    paper_id: str, default_source_version_id: str = "",
) -> dict[str, Any]:
    return _parse_question_payload(
        item, config, paper_id=paper_id, default_source_version_id=default_source_version_id,
    )


def import_questions_json(
    db: Any, tenant_id: str, scene_id: str, actor: str, body: dict[str, Any],
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    if not isinstance(body, dict):
        raise O5Error("KNOWLEDGE_EXAM_INVALID_BODY", "导入数据必须为对象", 422)
    allowed = {"paper_id", "knowledge_base_id", "questions", "mode", "source_version_id", "license_type", "source_note"}
    unknown = set(body) - allowed
    if unknown:
        raise _invalid(f"不支持字段: {', '.join(sorted(unknown))}")
    paper_id = str(body.get("paper_id") or "").strip()
    paper: dict[str, Any] | None = None
    if paper_id:
        paper = _require_paper(db, tenant_id, scene_id, paper_id)
        if paper["status"] == "archived":
            raise O5Error("KNOWLEDGE_EXAM_IMMUTABLE", "已归档试卷不可导入试题", 409)
        base_id = paper["knowledge_base_id"]
        requested_base_id = str(body.get("knowledge_base_id") or "")
        if requested_base_id and requested_base_id != base_id:
            raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "导入试题必须归属试卷所在知识库", 409)
    else:
        base_id = str(body.get("knowledge_base_id") or "").strip()
    if not base_id:
        raise O5Error("KNOWLEDGE_BASE_REQUIRED", "导入试题必须选择知识库", 422)
    require_writable_scope(db, tenant_id, scene_id, base_id)
    mode = str(body.get("mode") or "skip_existing").strip().lower()
    if mode not in IMPORT_MODES:
        raise _invalid(f"mode 仅支持 {'/'.join(IMPORT_MODES)}", "mode")
    raw_items = body.get("questions")
    if not isinstance(raw_items, list) or not raw_items:
        raise _invalid("questions 必须为非空数组", "questions")
    config = get_exam_config(db)
    max_questions = int(config["import"]["max_questions"])
    if len(raw_items) > max_questions:
        raise _invalid(f"单次导入试题数量不能超过 {max_questions}", "questions")
    default_version = str(body.get("source_version_id") or (
        paper["source_version_id"] if paper else ""
    )).strip()[:128]
    defaults_license = _clean_text(body.get("license_type"), 100)
    defaults_note = _clean_text(body.get("source_note"), 500)
    errors: list[dict[str, Any]] = []
    parsed_items: list[tuple[int, dict[str, Any]]] = []
    seen_keys: set[tuple[str, ...]] = set()
    for idx, raw_item in enumerate(raw_items):
        try:
            if not isinstance(raw_item, dict):
                raise _invalid("试题项必须为对象")
            item = dict(raw_item)
            if defaults_license and not item.get("license_type"):
                item["license_type"] = defaults_license
            if defaults_note and not item.get("source_note"):
                item["source_note"] = defaults_note
            if "knowledge_base_id" in item and str(item.get("knowledge_base_id") or "") != base_id:
                raise O5Error("KNOWLEDGE_ASSET_SCOPE_MISMATCH", "单条试题不能指定其他知识库", 409)
            item["knowledge_base_id"] = base_id
            parsed = _question_payload_for_import(
                item, config, paper_id=paper_id, default_source_version_id=default_version,
            )
            _validate_image_refs(db, tenant_id, scene_id, parsed["image_ids"], base_id)
            key: tuple[str, ...]
            if paper_id:
                key = (paper_id, parsed["question_no"])
            else:
                key = ("", parsed["question_no"], parsed["stem"])
            if key in seen_keys:
                raise _invalid(f"同一批次试题重复（question_no={parsed['question_no']}）", "question_no")
            seen_keys.add(key)
            parsed_items.append((idx, parsed))
        except O5Error as exc:
            field_name = str((exc.details or {}).get("field") or "")
            errors.append({
                "index": idx, "field": field_name,
                "code": exc.code, "message": exc.message,
            })
    if errors:
        raise O5Error(
            "KNOWLEDGE_EXAM_IMPORT_INVALID", "导入试题校验失败，未写入任何数据", 422,
            details={"errors": errors, "total": len(raw_items), "valid": len(parsed_items)},
        )
    created_ids: list[str] = []
    updated_ids: list[str] = []
    skipped_ids: list[str] = []
    items_result: list[dict[str, Any]] = []
    with db.transaction():
        for idx, parsed in parsed_items:
            existing = _find_existing_question_for_import(
                db, tenant_id, scene_id, paper_id=paper_id, fields=parsed,
            )
            if existing:
                if mode == "upsert" and existing["status"] == "draft":
                    _update_question_row(
                        db, tenant_id, scene_id, actor, existing, parsed, paper_id=paper_id,
                    )
                    updated_ids.append(existing["id"])
                    items_result.append({
                        "index": idx, "question_id": existing["id"],
                        "question_no": parsed["question_no"], "action": "updated",
                    })
                else:
                    skipped_ids.append(existing["id"])
                    items_result.append({
                        "index": idx, "question_id": existing["id"],
                        "question_no": parsed["question_no"], "action": "skipped",
                        "reason": "existing" if existing["status"] == "draft" else "not_editable",
                    })
                continue
            question_id = _insert_question(
                db, tenant_id, scene_id, actor, parsed, paper_id=paper_id,
                source_type="import",
                source_ref_type="paper" if paper_id else "json_import",
                source_ref_id=paper_id,
                extractor="structured_json_import", extractor_version="v1",
            )
            created_ids.append(question_id)
            items_result.append({
                "index": idx, "question_id": question_id,
                "question_no": parsed["question_no"], "action": "created",
            })
    return {
        "paper_id": paper_id,
        "mode": mode,
        "total": len(raw_items),
        "created": len(created_ids),
        "updated": len(updated_ids),
        "skipped": len(skipped_ids),
        "failed": 0,
        "created_ids": created_ids,
        "updated_ids": updated_ids,
        "skipped_ids": skipped_ids,
        "items": items_result,
    }


def _find_existing_question_for_import(
    db: Any, tenant_id: str, scene_id: str, *, paper_id: str, fields: dict[str, Any],
) -> dict[str, Any] | None:
    if paper_id:
        rows = db.query(
            f"SELECT {_QUESTION_COLUMNS} FROM knowledge_exam_question "
            "WHERE tenant_id = ? AND scene_id = ? AND paper_id = ? AND question_no = ? "
            "AND asset_id IN (SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?) "
            "ORDER BY created_at ASC LIMIT 1",
            (tenant_id, scene_id, paper_id, fields["question_no"], tenant_id, scene_id, fields["knowledge_base_id"]),
        )
    else:
        rows = db.query(
            f"SELECT {_QUESTION_COLUMNS} FROM knowledge_exam_question "
            "WHERE tenant_id = ? AND scene_id = ? AND paper_id = '' AND question_no = ? "
            "AND stem = ? AND asset_id IN (SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?) "
            "ORDER BY created_at ASC LIMIT 1",
            (tenant_id, scene_id, fields["question_no"], fields["stem"], tenant_id, scene_id, fields["knowledge_base_id"]),
        )
    if not rows:
        return None
    return _question_dict(rows[0])


def list_questions(
    db: Any, tenant_id: str, scene_id: str, *,
    q: str = "", paper_id: str = "", standalone: bool = False,
    question_type: str = "", difficulty: str = "", status: str = "",
    review_status: str = "", knowledge_point: str = "", knowledge_base_id: str = "",
    limit: Any = 20, offset: Any = 0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    _require_education_scene(db, tenant_id, scene_id)
    try:
        size = max(1, min(int(limit or 20), 200))
    except (TypeError, ValueError):
        size = 20
    try:
        off = max(0, int(offset or 0))
    except (TypeError, ValueError):
        off = 0
    where = ["tenant_id = ?", "scene_id = ?"]
    params: list[Any] = [tenant_id, scene_id]
    if knowledge_base_id:
        where.append("asset_id IN (SELECT id FROM knowledge_asset WHERE tenant_id = ? AND scene_id = ? AND knowledge_base_id = ?)")
        params.extend([tenant_id, scene_id, knowledge_base_id])
    if paper_id == "__standalone__" or standalone:
        where.append("paper_id = ''")
    elif paper_id:
        where.append("paper_id = ?")
        params.append(paper_id)
    if question_type:
        where.append("question_type = ?")
        params.append(str(question_type).strip())
    if difficulty:
        where.append("difficulty = ?")
        params.append(str(difficulty).strip())
    if status:
        if status not in EXAM_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知试题状态", 422)
        where.append("status = ?")
        params.append(status)
    if review_status:
        if review_status not in REVIEW_STATUSES:
            raise O5Error("KNOWLEDGE_INVALID_INPUT", "未知审核状态", 422)
        where.append("review_status = ?")
        params.append(review_status)
    if knowledge_point:
        where.append("knowledge_point_ids LIKE ?")
        params.append(f'%"{knowledge_point.strip()}"%')
    kw = str(q or "").strip().lower()
    if kw:
        like = f"%{kw}%"
        where.append(
            "(LOWER(question_no) LIKE ? OR LOWER(stem) LIKE ? OR LOWER(answer) LIKE ? "
            "OR LOWER(analysis) LIKE ? OR LOWER(source_text) LIKE ?)"
        )
        params.extend([like] * 5)
    clause = " AND ".join(where)
    total = int(db.query(
        f"SELECT COUNT(*) FROM knowledge_exam_question WHERE {clause}", tuple(params)
    )[0][0] or 0)
    rows = db.query(
        f"SELECT {_QUESTION_COLUMNS} FROM knowledge_exam_question WHERE {clause} "
        "ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params) + (size, off),
    )
    paper_titles = {
        str(r[0]): str(r[1] or "")
        for r in db.query(
            "SELECT id, title FROM knowledge_exam_paper WHERE tenant_id = ? AND scene_id = ?",
            (tenant_id, scene_id),
        )
    }
    items = []
    for row in rows:
        question = _question_dict(row)
        question["knowledge_base_id"] = _asset_base_id(db, tenant_id, scene_id, question["asset_id"])
        item = _question_public(question)
        item["paper_title"] = paper_titles.get(item["paper_id"], "")
        items.append(item)
    return items, {
        "limit": size, "offset": off, "total": total,
        "has_more": off + len(items) < total, "next_cursor": None,
    }


def _question_relations(
    db: Any, tenant_id: str, scene_id: str, asset_id: str, relation_type: str,
) -> list[str]:
    rows = db.query(
        "SELECT to_asset_id FROM knowledge_asset_relation "
        "WHERE tenant_id = ? AND scene_id = ? AND from_asset_id = ? AND relation_type = ? "
        "ORDER BY created_at ASC",
        (tenant_id, scene_id, asset_id, relation_type),
    )
    return [str(r[0]) for r in rows]


def get_question_detail(
    db: Any, tenant_id: str, scene_id: str, question_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    question = _require_question(db, tenant_id, scene_id, question_id, knowledge_base_id)
    out = _question_public(question)
    asset_id = question["asset_id"]
    out["sources"] = [
        _source_dict(r)
        for r in db.query(
            f"SELECT {_SOURCE_COLUMNS} FROM knowledge_asset_source "
            "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
            (tenant_id, scene_id, asset_id),
        )
    ]
    out["reviews"] = [
        _review_dict(r)
        for r in db.query(
            f"SELECT {_REVIEW_COLUMNS} FROM knowledge_asset_review "
            "WHERE tenant_id = ? AND scene_id = ? AND asset_id = ? ORDER BY created_at DESC",
            (tenant_id, scene_id, asset_id),
        )
    ]
    images: list[dict[str, Any]] = []
    for rel_asset_id in _question_relations(db, tenant_id, scene_id, asset_id, "uses_image"):
        rows = db.query(
            "SELECT id, title, file_name, image_type, status, mime_type, width, height "
            "FROM knowledge_image_asset WHERE asset_id = ? AND tenant_id = ? AND scene_id = ?",
            (rel_asset_id, tenant_id, scene_id),
        )
        if not rows:
            continue
        image_id, title, file_name, image_type, status, mime, width, height = rows[0]
        images.append({
            "image_id": str(image_id),
            "asset_id": str(rel_asset_id),
            "title": str(title or ""),
            "file_name": str(file_name or ""),
            "image_type": str(image_type or ""),
            "status": str(status or ""),
            "mime_type": str(mime or ""),
            "width": int(width or 0),
            "height": int(height or 0),
            "content_url": f"/api/ops/knowledge/scenes/{scene_id}/images/{image_id}/content",
        })
    out["images"] = images
    knowledge_points: list[dict[str, Any]] = []
    for kp_id in question["knowledge_point_ids"]:
        rows = db.query(
            "SELECT id, title, asset_type, status FROM knowledge_asset "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (kp_id, tenant_id, scene_id),
        )
        if rows:
            knowledge_points.append({
                "id": kp_id, "title": str(rows[0][1] or ""),
                "asset_type": str(rows[0][2] or ""), "status": str(rows[0][3] or ""),
                "exists": True,
            })
        else:
            knowledge_points.append({
                "id": kp_id, "title": "", "asset_type": "", "status": "", "exists": False,
            })
    out["knowledge_points"] = knowledge_points
    if question["paper_id"]:
        paper_rows = db.query(
            "SELECT id, title, year, region, exam_type, subject FROM knowledge_exam_paper "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (question["paper_id"], tenant_id, scene_id),
        )
        out["paper"] = (
            {
                "id": str(paper_rows[0][0]), "title": str(paper_rows[0][1] or ""),
                "year": int(paper_rows[0][2] or 0), "region": str(paper_rows[0][3] or ""),
                "exam_type": str(paper_rows[0][4] or ""), "subject": str(paper_rows[0][5] or ""),
            }
            if paper_rows else None
        )
    else:
        out["paper"] = None
    return out


# ================================================================ 审核/生命周期
def _insert_review(
    db: Any, tenant_id: str, scene_id: str, *, asset_id: str, asset_type: str,
    review_type: str, ref_id: str, actor: str, action: str, status: str,
    reason: str, before: dict[str, Any], after: dict[str, Any], now: str,
) -> None:
    db.execute(
        "INSERT INTO knowledge_asset_review "
        "(id, tenant_id, scene_id, asset_id, asset_type, review_type, action, status, reviewer, "
        "reason, before_json, after_json, ref_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            new_id(), tenant_id, scene_id, asset_id, asset_type, review_type, action,
            status, actor[:128], (reason or "")[:500], dumps(before), dumps(after),
            ref_id, now,
        ),
    )


def _apply_exam_action(
    db: Any, tenant_id: str, scene_id: str, *,
    entity_type: str, entity: dict[str, Any], actor: str, action: str,
    reason: str, now: str,
) -> dict[str, Any]:
    table = "knowledge_exam_paper" if entity_type == "exam_paper" else "knowledge_exam_question"
    review_type = "paper_review" if entity_type == "exam_paper" else "question_review"
    label = "试卷" if entity_type == "exam_paper" else "试题"
    before = {"status": entity["status"], "review_status": entity["review_status"]}
    new_status = entity["status"]
    new_review = entity["review_status"]
    if action == "submit_review":
        if entity["status"] != "draft":
            raise O5Error("KNOWLEDGE_EXAM_INVALID_STATE", f"仅草稿{label}可提交审核", 409)
        new_status = "pending_review"
        new_review = "pending"
    elif action == "approve":
        if entity["status"] != "pending_review":
            raise O5Error("KNOWLEDGE_EXAM_INVALID_STATE", f"仅待审核{label}可审核通过", 409)
        new_status = "ready"
        new_review = "approved"
    elif action == "reject":
        if entity["status"] != "pending_review":
            raise O5Error("KNOWLEDGE_EXAM_INVALID_STATE", f"仅待审核{label}可驳回", 409)
        new_status = "draft"
        new_review = "rejected"
    elif action == "publish":
        if entity["status"] == "archived":
            raise O5Error("KNOWLEDGE_EXAM_INVALID_STATE", f"已归档{label}不可发布", 409)
        if entity["review_status"] != "approved" or entity["status"] in ("draft", "pending_review"):
            raise O5Error("KNOWLEDGE_EXAM_REVIEW_REQUIRED", f"需先审核通过后才能发布{label}", 409)
        new_status = "published"
        new_review = "approved"
    elif action == "archive":
        if entity["status"] == "archived":
            return entity
        new_status = "archived"
    with db.transaction():
        db.execute(
            f"UPDATE {table} SET status = ?, review_status = ?, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, new_review, actor[:128], now, entity["id"], tenant_id, scene_id),
        )
        db.execute(
            "UPDATE knowledge_asset SET status = ?, review_status = ?, updated_by = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND scene_id = ?",
            (new_status, new_review, actor[:128], now, entity["asset_id"], tenant_id, scene_id),
        )
        _insert_review(
            db, tenant_id, scene_id, asset_id=entity["asset_id"], asset_type=entity_type,
            review_type=review_type, ref_id=entity["id"], actor=actor, action=action,
            status=new_status, reason=reason, before=before,
            after={"status": new_status, "review_status": new_review}, now=now,
        )
    if entity_type == "exam_paper":
        return _require_paper(db, tenant_id, scene_id, entity["id"])
    return _require_question(db, tenant_id, scene_id, entity["id"])


def _validate_action(action: str) -> str:
    text = str(action or "").strip().lower()
    if text not in REVIEW_ACTIONS:
        raise O5Error(
            "KNOWLEDGE_INVALID_INPUT",
            f"action 仅支持 {'/'.join(REVIEW_ACTIONS)}",
            422,
        )
    return text


def paper_action(
    db: Any, tenant_id: str, scene_id: str, paper_id: str, actor: str, body: dict[str, Any],
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    paper = _require_paper(db, tenant_id, scene_id, paper_id, knowledge_base_id)
    action = _validate_action(str(body.get("action") or ""))
    reason = str(body.get("reason") or "").strip()[:500]
    _apply_exam_action(
        db, tenant_id, scene_id, entity_type="exam_paper", entity=paper,
        actor=actor, action=action, reason=reason, now=_now(),
    )
    return get_paper_detail(db, tenant_id, scene_id, paper_id)


def question_action(
    db: Any, tenant_id: str, scene_id: str, question_id: str, actor: str,
    body: dict[str, Any], knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    question = _require_question(db, tenant_id, scene_id, question_id, knowledge_base_id)
    action = _validate_action(str(body.get("action") or ""))
    reason = str(body.get("reason") or "").strip()[:500]
    _apply_exam_action(
        db, tenant_id, scene_id, entity_type="question", entity=question,
        actor=actor, action=action, reason=reason, now=_now(),
    )
    return get_question_detail(db, tenant_id, scene_id, question_id)


# ================================================================ 自动抽题能力状态（未部署不伪造）
def _auto_extract_status(config: dict[str, Any]) -> dict[str, Any]:
    settings = config["import"]
    return {
        "available": False,
        "status": "not_available",
        "auto_extract_enabled": bool(settings.get("auto_extract_enabled")),
        "note": settings.get("auto_extract_note") or "",
    }


def auto_extract_paper(
    db: Any, tenant_id: str, scene_id: str, paper_id: str,
    knowledge_base_id: str | None = None,
) -> dict[str, Any]:
    _require_education_scene(db, tenant_id, scene_id)
    _require_paper(db, tenant_id, scene_id, paper_id, knowledge_base_id)
    config = get_exam_config(db)
    status = _auto_extract_status(config)
    raise O5Error(
        "KNOWLEDGE_EXAM_AUTO_EXTRACT_UNAVAILABLE",
        f"需人工录入/暂未开通：{status['note']}",
        501,
        {"paper_id": paper_id, **status},
    )


__all__ = [
    "CONFIG_SETTING_KEY",
    "DEFAULT_EXAM_CONFIG",
    "EXAM_STATUSES",
    "IMPORT_MODES",
    "REVIEW_ACTIONS",
    "REVIEW_STATUSES",
    "auto_extract_paper",
    "create_paper",
    "create_question",
    "get_exam_config",
    "get_paper_detail",
    "get_paper_facets",
    "get_question_detail",
    "import_questions_json",
    "list_papers",
    "list_questions",
    "paper_action",
    "paper_file_stream",
    "question_action",
    "save_exam_config",
    "update_paper",
    "update_question",
    "upload_paper_file",
]
