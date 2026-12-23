"""项目文件版本管理与变更审查配置（全部可由环境变量覆盖，不硬编码）。"""

from __future__ import annotations

import os


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    try:
        value = int(str(raw).strip()) if raw is not None and str(raw).strip() else default
    except (TypeError, ValueError):
        value = default
    return max(minimum, value)


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    try:
        value = float(str(raw).strip()) if raw is not None and str(raw).strip() else default
    except (TypeError, ValueError):
        value = default
    return max(minimum, value)


def review_enabled() -> bool:
    """文件变更审查开关；默认开启，关闭时 fail-closed（禁止 Agent 改正式文件）。"""
    return _env_bool("CQ_FILE_REVIEW_ENABLED", True)


def project_quota_bytes() -> int:
    return _env_int("CQ_PROJECT_QUOTA_MB", 200) * 1024 * 1024


def history_quota_bytes() -> int:
    return _env_int("CQ_PROJECT_HISTORY_QUOTA_MB", 500) * 1024 * 1024


def max_files() -> int:
    return _env_int("CQ_PROJECT_MAX_FILES", 2000, minimum=1)


def manifest_max_files() -> int:
    return _env_int("CQ_PROJECT_REVISION_MANIFEST_MAX_FILES", 2000, minimum=1)


def lock_ttl_seconds() -> float:
    return _env_float("CQ_PROJECT_LOCK_TTL_SECONDS", 30.0, minimum=0.5)


def lock_wait_seconds() -> float:
    return _env_float("CQ_PROJECT_LOCK_WAIT_SECONDS", 5.0, minimum=0.0)


def lock_heartbeat_interval() -> float:
    """心跳间隔 = TTL/3。"""
    return max(0.1, lock_ttl_seconds() / 3.0)


def idempotency_ttl_hours() -> float:
    return _env_float("CQ_IDEMPOTENCY_TTL_HOURS", 168.0, minimum=0.0)


def skill_executor_mode() -> str:
    return (os.environ.get("CQ_SKILL_EXECUTOR", "auto").strip().lower() or "auto")


def recovery_scan_interval_seconds() -> float:
    """Apply Journal 维护扫描间隔（补清理/崩溃恢复/过期幂等清理）。"""
    return _env_float("CQ_FILE_RECOVERY_INTERVAL_SECONDS", 10.0, minimum=1.0)


def skill_exec_enabled() -> bool:
    """P0-D 后按配置恢复技能执行；默认开启，但无安全隔离环境时仍按技能写能力 fail-closed。"""
    return _env_bool("CQ_SKILL_EXEC_ENABLED", True)


# ---------------------------------------------------------- P1 清理 / GC
def staging_ttl_hours() -> float:
    """已闭合提案的 .staging/<cs_id> 保留时长（小时）；过期由维护任务清理。"""
    return _env_float("CQ_PROJECT_STAGING_TTL_HOURS", 72.0, minimum=0.0)


def orphan_blob_gc_enabled() -> bool:
    return _env_bool("CQ_PROJECT_ORPHAN_BLOB_GC_ENABLED", True)


def orphan_blob_grace_minutes() -> float:
    """孤儿 Blob / 残留候选文件删除前的宽限期（分钟），避免伤及刚写入尚未提交的 Blob。"""
    return _env_float("CQ_PROJECT_ORPHAN_BLOB_GRACE_MINUTES", 60.0, minimum=0.0)


def gc_interval_seconds() -> float:
    """Blob / Staging 维护扫描间隔。"""
    return _env_float("CQ_FILE_GC_INTERVAL_SECONDS", 3600.0, minimum=1.0)


def version_retention_days() -> float:
    """项目文件历史版本保留天数（默认 15 天）；<=0 表示不自动清理。每文件最新一版始终保留。"""
    return _env_float("CQ_PROJECT_VERSION_RETENTION_DAYS", 15.0, minimum=0.0)
