"""知题 AI 消费端个人工作区（B2 · consumer_workspace_execution，migration 072）。

02 号文档 B2 阶段的消费端路由层：严格 owner 隔离（T-12/T-13）、默认项目懒创建、
项目/会话/文件两阶段删除与回收站、输出文件历史版本回退（仅输出文件）、
agent Run 版本绑定（T-09）与知识库固定 scope 配置（T-11）。

契约（B2-1 冻结，路径集中在 `/api/consumer/*`，与控制台 `/api/projects*`
转发路径隔离——控制台既有行为不回归，消费端按 owner 规则执行）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/consumer/projects?include_archived=` | 本人项目列表（不含回收站/清理中） |
| POST | `/api/consumer/projects` | `{name, description?}` → `{detail, project}` |
| GET | `/api/consumer/workspace/default-project` | 默认项目懒创建（幂等、唯一、不可删） |
| GET/PATCH/DELETE | `/api/consumer/projects/{id}` | 详情 / 编辑归档 / 两阶段删除（409 阻塞清单） |
| GET | `/api/consumer/projects/{id}/sessions` | 会话列表（不含已删除） |
| POST | `/api/consumer/projects/{id}/sessions` | 转发 kernel 创建会话 |
| PATCH | `/api/consumer/sessions/{id}` | 转发 kernel 重命名会话 |
| DELETE | `/api/consumer/sessions/{id}` | 会话入回收站 |
| GET | `/api/consumer/projects/{id}/files` | 文件列表（不含已删除） |
| POST | `/api/consumer/projects/{id}/files` | 转发 kernel 上传（multipart） |
| DELETE | `/api/consumer/projects/{id}/files` | 文件入回收站（`path` 或 `file_id`） |
| GET | `/api/consumer/projects/{id}/file|/files/text|/files/versions|/files/version|/download` | 转发 kernel（下载/预览/版本列表） |
| POST | `/api/consumer/projects/{id}/files/rollback` | 仅输出文件回退（`file_id`+`version_id`） |
| GET | `/api/consumer/trash?entry_type=` | 回收站列表（含剩余保留时间） |
| POST | `/api/consumer/trash/{entry_id}/restore` | 恢复到原位置 |
| GET | `/api/consumer/cleanup-jobs/{job_id}` | 清理任务状态摘要（仅 owner） |
| POST | `/api/consumer/cleanup-jobs/run` | 手动触发到期清理（开发/CLI 用） |

降级与边界：
- 两阶段删除阶段二（物理清理）由 `cleanup_job` 承载，本模块提供最小 worker
  （惰性触发 + 条件更新租约），B7-2 任务治理落地后切换统一任务平台；
- 清理仅消费端自身数据，`ProjectStore.delete` 不触达 Core 表（T-14）；
- 输出文件判定为启发式（版本关联的变更集带 session/run 归属），契约定稿前
  保守判定，宁可不开放回退也不误开放；
- 回收站保留期由 `CQ_RECYCLE_RETENTION_DAYS` 配置（默认 30），前端不写死。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from cangqing_product.consumer import profile_user_id
from cangqing_product.identity import gateway_actor
from cangqing_product.legacy_proxy import forward_request

logger = logging.getLogger("cangqing_product.consumer_workspace")

DEFAULT_PROJECT_NAME = "我的工作区"
DEFAULT_EMPLOYEE_ID = "general-assistant"
DEFAULT_KB_SCOPE_ID = "__tenant_public__"

_PURGE_JOB_TYPES = ("project_purge", "session_purge", "file_purge")


# ----------------------------------------------------------------- 配置
def retention_days(db: Any = None, tenant: str = "") -> int:
    """回收站保留期：优先运营文件策略（ops_file_policy），未配置回落环境变量。"""
    if db is not None and tenant:
        try:
            from cangqing_product.ops_files import file_policy_value

            policy_value = file_policy_value(db, tenant, "recycle_retention_days")
            if policy_value is not None:
                return max(1, min(3650, int(policy_value)))
        except Exception:  # noqa: BLE001
            pass
    raw = str(os.environ.get("CQ_RECYCLE_RETENTION_DAYS", "30") or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return 30
    return max(1, min(3650, value))


def kb_scope_id() -> str:
    raw = str(os.environ.get("CQ_TENANT_KB_SCOPE_ID", "") or "").strip()
    return raw or DEFAULT_KB_SCOPE_ID


def _db(tenant_id: str):
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant_id)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _now_str() -> str:
    return _iso(_now())


def _purge_at_str(db: Any = None, tenant: str = "") -> str:
    return _iso(_now() + timedelta(days=retention_days(db, tenant)))


# ------------------------------------------------- 消费端导出/下链水印（后端真实应用）
def _consumer_client_type(request: Request) -> str:
    raw = str(request.headers.get("x-cq-client", "web") or "web").strip().lower()
    return raw if raw in ("web", "miniapp") else "web"


def _filename_from_disposition(value: str) -> str:
    import re
    from urllib.parse import unquote

    text = str(value or "")
    match = re.search(r"filename\*=UTF-8''([^;]+)", text, flags=re.I)
    if match:
        try:
            return unquote(match.group(1))
        except Exception:  # noqa: BLE001
            return match.group(1)
    match = re.search(r'filename="?([^";]+)"?', text, flags=re.I)
    return match.group(1) if match else ""


def _apply_watermark_json_text(
    request: Request, db: Any, tenant: str, user_id: str, response: Response,
) -> Response:
    if response.status_code != 200:
        return response
    media = str(response.media_type or response.headers.get("content-type") or "")
    if "json" not in media.lower():
        return response
    try:
        payload = json.loads(bytes(response.body or b"").decode("utf-8"))
    except Exception:  # noqa: BLE001
        return response
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        return response
    file_path = str(payload.get("path") or request.query_params.get("path") or "")
    try:
        from cangqing_product.ops_files import apply_watermark_to_text

        result = apply_watermark_to_text(
            db, tenant, user_id, payload["text"], file_path=file_path,
            client_type=_consumer_client_type(request),
        )
    except Exception:  # noqa: BLE001 - 水印异常不损坏原始内容读取
        return response
    if not result.get("applied"):
        return response
    payload["text"] = result["text"]
    return Response(
        content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        status_code=response.status_code,
        media_type=response.media_type or "application/json",
    )


def _apply_watermark_binary(
    request: Request, db: Any, tenant: str, user_id: str, response: Response,
    *, fallback_path: str = "",
) -> Response:
    if response.status_code != 200:
        return response
    content_type = str(response.media_type or response.headers.get("content-type") or "")
    file_path = (
        str(request.query_params.get("path") or "")
        or _filename_from_disposition(response.headers.get("content-disposition", ""))
        or fallback_path
    )
    if not content_type.lower().startswith("text/") and not file_path.lower().endswith(
        (".txt", ".md", ".markdown", ".log", ".json", ".csv")
    ):
        return response
    try:
        text = bytes(response.body or b"").decode("utf-8")
        from cangqing_product.ops_files import apply_watermark_to_text

        result = apply_watermark_to_text(
            db, tenant, user_id, text, file_path=file_path or "output.txt",
            content_type=content_type, client_type=_consumer_client_type(request),
        )
    except Exception:  # noqa: BLE001
        return response
    if not result.get("applied"):
        return response
    headers = {
        key: value for key, value in response.headers.items()
        if key.lower() not in ("content-length", "content-type", "content-md5")
    }
    return Response(
        content=result["text"].encode("utf-8"),
        status_code=response.status_code,
        media_type=content_type or "text/plain; charset=utf-8",
        headers=headers,
    )


def _apply_watermark_zip(
    request: Request, db: Any, tenant: str, user_id: str, response: Response,
) -> Response:
    if response.status_code != 200:
        return response
    content_type = str(response.media_type or response.headers.get("content-type") or "")
    if "zip" not in content_type.lower():
        return response
    try:
        from cangqing_product.ops_files import apply_watermark_to_zip

        data, applied = apply_watermark_to_zip(
            db, tenant, user_id, bytes(response.body or b""),
            client_type=_consumer_client_type(request),
        )
    except Exception:  # noqa: BLE001
        return response
    if not applied:
        return response
    headers = {
        key: value for key, value in response.headers.items()
        if key.lower() not in ("content-length", "content-type", "content-md5")
    }
    return Response(
        content=data, status_code=response.status_code,
        media_type=content_type, headers=headers,
    )


# ------------------------------------------------------------- 身份与归属
def _actor(request: Request) -> tuple[str, str, str]:
    return gateway_actor(request)


def _identity_headers(actor: str, role: str, tenant: str) -> dict[str, str]:
    return {"x-cq-user": actor, "x-cq-role": role, "x-cq-tenant-id": tenant}


_PROJECT_COLS = (
    "id, name, description, employee_id, owner_id, owner_user_id, workspace_dir, "
    "status, project_kind, pinned_at, created_at, updated_at, deleted_at, purge_at"
)


def _is_owned(owner_user_id: str, owner_id: str, user_id: str, actor: str) -> bool:
    # owner_user_id 已回填的行严格按 user_id；历史未回填行按 owner_id（用户名）过渡
    return owner_user_id == user_id or (owner_user_id == "" and owner_id == actor)


def _project_row(db, tenant: str, project_id: str) -> tuple | None:
    rows = db.query(
        f"SELECT {_PROJECT_COLS} FROM project WHERE id = ? AND tenant_id = ?",
        (project_id, tenant),
    )
    return rows[0] if rows else None


def _row_owned(row: tuple, user_id: str, actor: str) -> bool:
    return _is_owned(str(row[5] or ""), str(row[4] or ""), user_id, actor)


def _project_payload(row: tuple) -> dict[str, Any]:
    return {
        "id": str(row[0]),
        "name": str(row[1]),
        "description": str(row[2] or ""),
        "employee_id": str(row[3] or ""),
        "owner_id": str(row[4] or ""),
        "workspace_dir": str(row[6] or ""),
        "status": str(row[7] or "active"),
        "project_kind": str(row[8] or "standard"),
        "is_default": str(row[8] or "") == "default",
        "pinned_at": str(row[9]) if row[9] else "",
        "created_at": str(row[10] or ""),
        "updated_at": str(row[11] or ""),
    }


def _require_owned_project(db, tenant: str, user_id: str, actor: str, project_id: str) -> tuple:
    """严格 owner 读取：不存在/非本人/已删除统一 404（不泄露存在性）。"""
    row = _project_row(db, tenant, project_id)
    status = str(row[7] or "") if row else ""
    if (
        row is None or status in ("trashed", "deleting")
        or not _row_owned(row, user_id, actor)
    ):
        raise HTTPException(404, "项目不存在")
    return row


def _session_project(db, tenant: str, session_id: str) -> str:
    rows = db.query(
        "SELECT project_id FROM session WHERE id = ? AND tenant_id = ?",
        (session_id, tenant),
    )
    return str(rows[0][0] or "") if rows else ""


# ------------------------------------------------------- 默认项目（T-12）
def ensure_default_project(db, tenant: str, user_id: str, actor: str) -> dict[str, Any]:
    """懒创建默认项目：每用户唯一（部分唯一索引兜底并发），幂等。"""
    rows = db.query(
        f"SELECT {_PROJECT_COLS} FROM project WHERE tenant_id = ? AND project_kind = 'default' "
        "AND (owner_user_id = ? OR (owner_user_id = '' AND owner_id = ?)) LIMIT 1",
        (tenant, user_id, actor),
    )
    if rows:
        return _project_payload(rows[0])

    employee_id = os.environ.get("CQ_DEFAULT_EMPLOYEE_ID", "") or DEFAULT_EMPLOYEE_ID
    from cangqing_product.runtime.kernel.projects.store import (
        DEFAULT_EMPLOYEE_ID as STORE_DEFAULT,
        ProjectError,
        ProjectStore,
    )

    if employee_id == DEFAULT_EMPLOYEE_ID:
        employee_id = STORE_DEFAULT
    store = ProjectStore(db, tenant_id=tenant)
    try:
        project = store.create(
            name=DEFAULT_PROJECT_NAME, employee_id=employee_id, owner_id=actor,
        )
    except ProjectError:
        # 内置助手未导入时回退到首个可用员工，保证默认工作区开箱可用
        rows = db.query(
            "SELECT id FROM employee WHERE tenant_id = ? AND status = 'active' "
            "ORDER BY created_at LIMIT 1",
            (tenant,),
        )
        if not rows:
            raise HTTPException(
                400, "默认工作区创建失败：尚无可用智能体员工",
            ) from None
        project = store.create(
            name=DEFAULT_PROJECT_NAME, employee_id=str(rows[0][0]), owner_id=actor,
        )
    project_id = str(project.get("id") or "")
    db.execute(
        "UPDATE project SET owner_user_id = ?, project_kind = 'default' "
        "WHERE id = ? AND tenant_id = ?",
        (user_id, project_id, tenant),
    )
    row = _project_row(db, tenant, project_id)
    return _project_payload(row) if row else project


# ------------------------------------------------------- 删除阻塞检查（T-13）
def project_delete_blockers(db, tenant: str, project_id: str) -> list[str]:
    blockers: list[str] = []
    rows = db.query(
        "SELECT COUNT(*) FROM schedule WHERE project_id = ? AND tenant_id = ? AND enabled = 1",
        (project_id, tenant),
    )
    if rows and int(rows[0][0] or 0) > 0:
        blockers.append("项目存在启用的定时任务，请先删除或停用")
    try:
        from cangqing_product.runtime.kernel.projects.locks import ProjectLock

        if ProjectLock(db, tenant_id=tenant).has_active_lease(project_id):
            blockers.append("项目存在进行中的文件变更应用，请稍后再删除")
    except Exception:  # noqa: BLE001 - 锁表未就绪按无阻塞处理
        pass
    try:
        rows = db.query(
            "SELECT 1 FROM artifact_apply_log WHERE tenant_id = ? AND project_id = ? "
            "AND (apply_status IN ('prepared','applying','applied') "
            "OR recovery_state IN ('pending','in_progress','manual_required') "
            "OR cleanup_status IN ('pending','cleaning','failed')) LIMIT 1",
            (tenant, project_id),
        )
        if rows:
            blockers.append("项目存在未完成的变更应用或待清理日志")
    except Exception:  # noqa: BLE001 - 旧库未迁移时跳过
        pass
    try:
        rows = db.query(
            "SELECT COUNT(*) FROM core_run WHERE tenant_id = ? AND status IN "
            "('queued','running','waiting_approval') AND conversation_id IN "
            "(SELECT id FROM session WHERE project_id = ? AND tenant_id = ?)",
            (tenant, project_id, tenant),
        )
        if rows and int(rows[0][0] or 0) > 0:
            blockers.append("项目存在进行中的对话任务，请先停止后再删除")
    except Exception:  # noqa: BLE001 - core_run 未就绪时跳过
        pass
    return blockers


# ------------------------------------------------------------- 清理 worker
def _insert_job(db, tenant: str, *, job_type: str, biz_key: str, run_at: str) -> str:
    job_id = uuid.uuid4().hex
    now = _now_str()
    # 上一轮已取消/失败/成功的同名任务先清掉（含步骤记录），避免唯一键挡住新一轮
    stale = db.query(
        "SELECT id FROM cleanup_job WHERE tenant_id = ? AND job_type = ? AND biz_key = ? "
        "AND status IN ('cancelled','succeeded','failed')",
        (tenant, job_type, biz_key),
    )
    for (stale_id,) in stale:
        db.execute(
            "DELETE FROM cleanup_job_step WHERE tenant_id = ? AND job_id = ?",
            (tenant, stale_id),
        )
        db.execute(
            "DELETE FROM cleanup_job WHERE id = ? AND tenant_id = ?",
            (stale_id, tenant),
        )
    db.execute(
        "INSERT INTO cleanup_job (id, tenant_id, job_type, biz_key, status, run_at, "
        "created_at, updated_at) VALUES (?,?,?,?, 'pending', ?, ?, ?) "
        "ON CONFLICT (tenant_id, job_type, biz_key) DO NOTHING",
        (job_id, tenant, job_type, biz_key, run_at, now, now),
    )
    return job_id


def _new_job_steps(db, tenant: str, job_id: str, step_names: list[str]) -> None:
    for no, name in enumerate(step_names, start=1):
        db.execute(
            "INSERT INTO cleanup_job_step (id, tenant_id, job_id, step_no, name, status) "
            "VALUES (?,?,?,?,?, 'pending')",
            (uuid.uuid4().hex, tenant, job_id, no, name),
        )


def _step_transition(db, tenant: str, job_id: str, step_no: int, status: str,
                     detail: str = "") -> None:
    now = _now_str()
    finished = now if status in ("succeeded", "failed") else None
    db.execute(
        "UPDATE cleanup_job_step SET status = ?, detail = ?, started_at = "
        "COALESCE(started_at, ?), finished_at = COALESCE(?, finished_at) "
        "WHERE tenant_id = ? AND job_id = ? AND step_no = ?",
        (status, detail, now, finished, tenant, job_id, step_no),
    )


def _drop_recycle_entry(db, tenant: str, entry_type: str, ref_id: str) -> None:
    db.execute(
        "DELETE FROM recycle_entry WHERE tenant_id = ? AND entry_type = ? AND ref_id = ? "
        "AND restored_at IS NULL",
        (tenant, entry_type, ref_id),
    )


def _execute_project_purge(db, tenant: str, job_id: str, project_id: str) -> None:
    _step_transition(db, tenant, job_id, 1, "running")
    blockers = project_delete_blockers(db, tenant, project_id)
    if blockers:
        _step_transition(db, tenant, job_id, 1, "failed", "; ".join(blockers))
        raise RuntimeError("; ".join(blockers))
    _step_transition(db, tenant, job_id, 1, "succeeded")

    _step_transition(db, tenant, job_id, 2, "running")
    from cangqing_product.runtime.kernel.projects.store import ProjectStore

    store = ProjectStore(db, tenant_id=tenant)
    store.delete(project_id)
    _step_transition(db, tenant, job_id, 2, "succeeded")

    _step_transition(db, tenant, job_id, 3, "running")
    rows = db.query(
        "SELECT (SELECT COUNT(*) FROM session WHERE project_id = ? AND tenant_id = ?) "
        "+ (SELECT COUNT(*) FROM project_file WHERE project_id = ? AND tenant_id = ?) "
        "+ (SELECT COUNT(*) FROM project WHERE id = ? AND tenant_id = ?)",
        (project_id, tenant, project_id, tenant, project_id, tenant),
    )
    if rows and int(rows[0][0] or 0) > 0:
        _step_transition(db, tenant, job_id, 3, "failed", "清理后仍存在残留数据")
        raise RuntimeError("清理后仍存在残留数据")
    _step_transition(db, tenant, job_id, 3, "succeeded")


def _execute_session_purge(db, tenant: str, job_id: str, session_id: str) -> None:
    _step_transition(db, tenant, job_id, 1, "running")
    db.execute(
        "DELETE FROM session_message WHERE session_id = ? AND tenant_id = ?",
        (session_id, tenant),
    )
    db.execute("DELETE FROM session WHERE id = ? AND tenant_id = ?", (session_id, tenant))
    _step_transition(db, tenant, job_id, 1, "succeeded")


def _execute_file_purge(db, tenant: str, job_id: str, project_id: str, file_id: str) -> None:
    _step_transition(db, tenant, job_id, 1, "running")
    rows = db.query(
        "SELECT path FROM project_file WHERE project_id = ? AND file_id = ? AND tenant_id = ?",
        (project_id, file_id, tenant),
    )
    paths = [str(r[0] or "") for r in rows]
    rows = db.query(
        "SELECT meta FROM recycle_entry WHERE tenant_id = ? AND entry_type = 'file' "
        "AND ref_id = ? AND restored_at IS NULL LIMIT 1",
        (tenant, file_id),
    )
    if rows and not paths:
        try:
            meta = json.loads(str(rows[0][0] or "{}"))
            path = str(meta.get("path") or "")
            if path:
                paths.append(path)
        except (TypeError, ValueError):
            pass
    if paths:
        from cangqing_product.runtime.kernel.projects.store import ProjectStore

        store = ProjectStore(db, tenant_id=tenant)
        for path in paths:
            try:
                target = store._formal_path(project_id, path)
                if target.is_file():
                    target.unlink()
                store._purge_knowledge_documents(project_id, path)
            except Exception as exc:  # noqa: BLE001
                _step_transition(db, tenant, job_id, 1, "failed", str(exc))
                raise
    db.execute(
        "DELETE FROM project_file_version WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
        (tenant, project_id, file_id),
    )
    db.execute(
        "DELETE FROM project_file WHERE tenant_id = ? AND project_id = ? AND file_id = ?",
        (tenant, project_id, file_id),
    )
    _step_transition(db, tenant, job_id, 1, "succeeded")


def _execute_consumer_erase(db, tenant: str, job_id: str, user_id: str) -> None:
    """W5/B9-2 consumer_erase：只清理消费端自身数据。

    不修改/删除 Core（core_run/core_run_event/checkpointer）、审计
    （ops_audit_log/billing_audit_log/audit_event）与财务账务
    （billing_account/credit_transaction/commerce_order/refund_order 等）；
    不承诺全链路彻底删除；注销冷静期/撤销规则由身份域保证，本任务不绕过。
    """
    _step_transition(db, tenant, job_id, 1, "running")
    try:
        projects = db.query(
            "SELECT id FROM project WHERE tenant_id = ? AND owner_user_id = ?", (tenant, user_id)
        )
        if projects:
            from cangqing_product.runtime.kernel.projects.store import ProjectStore

            store = ProjectStore(db, tenant_id=tenant)
            for (project_id,) in projects:
                try:
                    store.delete(str(project_id))
                except Exception:  # noqa: BLE001 - 有阻塞时记录待人工，不触达 Core
                    pass
        db.execute("DELETE FROM recycle_entry WHERE tenant_id = ? AND owner_user_id = ?", (tenant, user_id))
        _step_transition(db, tenant, job_id, 1, "succeeded")
    except Exception as exc:  # noqa: BLE001
        _step_transition(db, tenant, job_id, 1, "failed", str(exc))
        raise

    _step_transition(db, tenant, job_id, 2, "running")
    try:
        sessions = db.query(
            "SELECT id FROM session WHERE tenant_id = ? AND owner_user_id = ?", (tenant, user_id)
        )
        for (session_id,) in sessions:
            db.execute(
                "DELETE FROM session_message WHERE session_id = ? AND tenant_id = ?",
                (str(session_id), tenant),
            )
            db.execute("DELETE FROM session WHERE id = ? AND tenant_id = ?", (str(session_id), tenant))
        _step_transition(db, tenant, job_id, 2, "succeeded")
    except Exception as exc:  # noqa: BLE001
        _step_transition(db, tenant, job_id, 2, "failed", str(exc))
        raise

    _step_transition(db, tenant, job_id, 3, "running")
    try:
        for table, column in (
            ("consumer_profile", "user_id"),
            ("user_device", "user_id"),
            ("notification_preference", "user_id"),
            ("notification_read_state", "user_id"),
            ("notification_delivery", "user_id"),
            ("user_activity_event", "user_id"),
        ):
            try:
                db.execute(f"DELETE FROM {table} WHERE {column} = ?", (user_id,))
            except Exception:  # noqa: BLE001 - 表未迁移跳过
                pass
        db.execute(
            "DELETE FROM notification WHERE user_id = ? "
            "AND type NOT IN ('recharge_succeeded', 'refund_completed')",
            (user_id,),
        )
        _step_transition(db, tenant, job_id, 3, "succeeded")
    except Exception as exc:  # noqa: BLE001
        _step_transition(db, tenant, job_id, 3, "failed", str(exc))
        raise


def run_due_cleanup_jobs(tenant: str, *, db=None, limit: int = 20) -> list[str]:
    """最小清理 worker：领取到期任务并按步骤执行（幂等、失败退避重试）。

    B7-2 任务治理（background_job 租约/死信/恢复扫描）落地后由统一任务平台
    承载；本函数保持 cleanup_job 表结构与步骤语义不变。
    """
    database = db if db is not None else _db(tenant)
    now = _now_str()
    worker = f"consumer-workspace-{uuid.uuid4().hex[:8]}"
    due = database.query(
        "SELECT id, job_type, biz_key, attempts, max_attempts FROM cleanup_job "
        "WHERE tenant_id = ? AND status = 'pending' AND (run_at IS NULL OR run_at <= ?) "
        "ORDER BY run_at LIMIT ?",
        (tenant, now, limit),
    )
    processed: list[str] = []
    for job_id, job_type, biz_key, attempts, max_attempts in due:
        cur = database.execute(
            "UPDATE cleanup_job SET status = 'running', lease_owner = ?, "
            "lease_expires_at = ?, attempts = attempts + 1, updated_at = ? "
            "WHERE id = ? AND tenant_id = ? AND status = 'pending'",
            (worker, _iso(_now() + timedelta(minutes=5)), _now_str(), job_id, tenant),
        )
        if getattr(cur, "rowcount", 0) != 1:
            continue
        try:
            if job_type == "project_purge":
                _execute_project_purge(database, tenant, job_id, biz_key.split(":", 1)[1])
            elif job_type == "session_purge":
                _execute_session_purge(database, tenant, job_id, biz_key.split(":", 1)[1])
            elif job_type == "file_purge":
                _, project_id, file_id = biz_key.split(":", 2)
                _execute_file_purge(database, tenant, job_id, project_id, file_id)
            elif job_type == "consumer_erase":
                _execute_consumer_erase(database, tenant, job_id, biz_key.split(":", 1)[1])
            else:
                raise RuntimeError(f"未知清理任务类型: {job_type}")
            database.execute(
                "UPDATE cleanup_job SET status = 'succeeded', updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (_now_str(), job_id, tenant),
            )
            # 任务成功后移除对应回收站条目（未恢复的）
            if job_type == "project_purge":
                _drop_recycle_entry(database, tenant, "project", biz_key.split(":", 1)[1])
            elif job_type == "session_purge":
                _drop_recycle_entry(database, tenant, "session", biz_key.split(":", 1)[1])
            elif job_type == "file_purge":
                parts = biz_key.split(":", 2)
                if len(parts) == 3:
                    _drop_recycle_entry(database, tenant, "file", parts[2])
            processed.append(job_id)
        except Exception as exc:  # noqa: BLE001 - 失败退避重试，达上限置 failed
            error = str(exc)
            retry = int(attempts or 0) + 1 < int(max_attempts or 5)
            database.execute(
                "UPDATE cleanup_job SET status = ?, last_error = ?, updated_at = ?, "
                "run_at = CASE WHEN ? THEN ? ELSE run_at END WHERE id = ? AND tenant_id = ?",
                (
                    "pending" if retry else "failed",
                    error[:2000],
                    _now_str(),
                    1 if retry else 0,
                    _iso(_now() + timedelta(minutes=5 * max(1, int(attempts or 0) + 1))) if retry else "",
                    job_id,
                    tenant,
                ),
            )
    return processed


# ------------------------------------------------------ T-09 Run 版本绑定
def _sanitize_snapshot(value: Any) -> Any:
    from cangqing_product.auto_routing import _strip_secrets

    return _strip_secrets(value)


def record_run_binding(
    tenant: str, *, run_id: str, user_id: str, session_id: str,
    project_id: str, employee_id: str, client_type: str,
    agent_version_id: str = "", route_decision_id: str = "",
    route_mode: str = "", logical_request_id: str = "",
    root_billing_context_id: str = "",
) -> dict[str, Any] | None:
    """为一次 Run 落版本绑定与执行快照（幂等；失败不影响 Run 创建）。

    - 路由已选中 active 版本时绑定该版本；否则沿用会话已绑定版本；新会话
      创建独立 agent_version 行（快照内容按 hash 去重但版本行不合并）；
    - 写入 agent_run_binding 路由归属列，历史会话不自动漂移版本。
    """
    if not str(run_id or "").strip():
        return None
    try:
        db = _db(tenant)
        rows = db.query(
            "SELECT agent_version_id, snapshot_id FROM agent_run_binding "
            "WHERE tenant_id = ? AND run_id = ?",
            (tenant, run_id),
        )
        if rows:
            return {"agent_version_id": str(rows[0][0] or ""), "snapshot_id": str(rows[0][1] or "")}
        now = _now_str()
        session_version = ""
        try:
            session_rows = db.query(
                "SELECT COALESCE(agent_version_id, '') FROM session "
                "WHERE id = ? AND tenant_id = ? LIMIT 1",
                (session_id, tenant),
            )
            session_version = str(session_rows[0][0] or "") if session_rows else ""
        except Exception:  # noqa: BLE001
            session_version = ""
        version_id = ""
        snapshot_hash = ""
        chosen = str(agent_version_id or "").strip() or session_version
        if chosen:
            version_rows = db.query(
                "SELECT id, snapshot_hash FROM agent_version "
                "WHERE id = ? AND tenant_id = ? AND employee_id = ? LIMIT 1",
                (chosen, tenant, employee_id),
            )
            if version_rows:
                version_id = str(version_rows[0][0])
                snapshot_hash = str(version_rows[0][1] or "")
        config_rows = db.query(
            "SELECT config FROM employee WHERE id = ? AND tenant_id = ?",
            (employee_id, tenant),
        )
        raw_config = str(config_rows[0][0] or "{}") if config_rows else "{}"
        try:
            config_obj = json.loads(raw_config)
        except (TypeError, ValueError):
            config_obj = {}
        clean_config = _sanitize_snapshot(config_obj if isinstance(config_obj, dict) else {})
        config_str = json.dumps(clean_config, ensure_ascii=False, sort_keys=True)
        computed_hash = hashlib.sha256(config_str.encode("utf-8")).hexdigest()
        if not version_id:
            snapshot_hash = computed_hash
            version_no = int(
                db.query(
                    "SELECT COALESCE(MAX(version_no), 0) FROM agent_version "
                    "WHERE tenant_id = ? AND employee_id = ?",
                    (tenant, employee_id),
                )[0][0] or 0
            ) + 1
            version_id = uuid.uuid4().hex
            db.execute(
                "INSERT INTO agent_version (id, tenant_id, employee_id, version_no, "
                "snapshot_hash, config_hash, status, created_by, created_at) "
                "VALUES (?,?,?,?,?,?, 'active', ?, ?)",
                (version_id, tenant, employee_id, version_no, snapshot_hash,
                 snapshot_hash, actor_of(user_id), now),
            )
        if not snapshot_hash:
            snapshot_hash = computed_hash
        existing_content = db.query(
            "SELECT 1 FROM agent_snapshot_content WHERE snapshot_hash = ? LIMIT 1",
            (snapshot_hash,),
        )
        if not existing_content:
            db.execute(
                "INSERT INTO agent_snapshot_content (snapshot_hash, content, byte_size, created_at) "
                "VALUES (?,?,?,?) ON CONFLICT (snapshot_hash) DO NOTHING",
                (snapshot_hash, config_str, len(config_str.encode("utf-8")), now),
            )
        snapshot_id = uuid.uuid4().hex
        db.execute(
            "INSERT INTO agent_execution_snapshot (id, tenant_id, run_id, "
            "agent_version_id, snapshot_hash, created_at) VALUES (?,?,?,?,?,?)",
            (snapshot_id, tenant, run_id, version_id, snapshot_hash, now),
        )
        db.execute(
            "INSERT INTO agent_run_binding (id, tenant_id, run_id, user_id, session_id, "
            "project_id, employee_id, agent_version_id, snapshot_id, client_type, "
            "status, created_at, logical_request_id, root_billing_context_id, "
            "route_decision_id, route_mode) "
            "VALUES (?,?,?,?,?,?,?,?,?,?, 'active', ?,?,?,?,?) "
            "ON CONFLICT (tenant_id, run_id) DO NOTHING",
            (uuid.uuid4().hex, tenant, run_id, user_id, session_id, project_id,
             employee_id, version_id, snapshot_id, client_type, now,
             logical_request_id, root_billing_context_id, route_decision_id, route_mode),
        )
        db.execute(
            "UPDATE session SET agent_version_id = CASE WHEN COALESCE(agent_version_id, '') = '' "
            "THEN ? ELSE agent_version_id END, client_type = ?, "
            "owner_user_id = CASE WHEN COALESCE(owner_user_id, '') = '' THEN ? "
            "ELSE owner_user_id END WHERE id = ? AND tenant_id = ?",
            (version_id, client_type, user_id, session_id, tenant),
        )
        return {"agent_version_id": version_id, "snapshot_id": snapshot_id,
                "snapshot_hash": snapshot_hash}
    except Exception:  # noqa: BLE001 - 绑定失败不阻断 Run 主链路
        logger.exception("agent run binding 失败 run_id=%s", run_id)
        return None


def actor_of(user_id: str) -> str:
    return f"user:{user_id}" if user_id else ""


# ------------------------------------------------------------- 输出文件判定
def _is_output_file(db, tenant: str, project_id: str, file_id: str) -> bool:
    """启发式：文件当前版本关联的变更集带会话/Run 归属 → 视为智能体产出。

    用户上传的文件直接写入（无变更集）；智能体产出经变更集审查应用。
    契约定稿前保守判定：无法确认时不开放回退。
    """
    rows = db.query(
        "SELECT cs.run_id, cs.session_id FROM project_file_version pfv "
        "LEFT JOIN artifact_change_set cs ON cs.id = pfv.change_set_id "
        "WHERE pfv.tenant_id = ? AND pfv.project_id = ? AND pfv.file_id = ? "
        "AND pfv.deleted = 0 ORDER BY pfv.created_at DESC, pfv.revision_no DESC LIMIT 1",
        (tenant, project_id, file_id),
    )
    if not rows:
        return False
    run_id, session_id = rows[0][0], rows[0][1]
    return bool(str(run_id or "").strip() or str(session_id or "").strip())


# ----------------------------------------------------------------- 路由
class ProjectCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)


class ProjectPatchIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    status: str | None = None
    pinned: bool | None = None


def create_consumer_workspace_router(
    *,
    kernel_base_url: str | None = None,
    kernel_transport: httpx.AsyncBaseTransport | None = None,
) -> APIRouter:
    base_url = kernel_base_url or os.environ.get(
        "CQ_KERNEL_URL", "http://127.0.0.1:8001"
    )
    router = APIRouter()

    def _guard(request: Request) -> tuple[Any, str, str, str]:
        actor, role, tenant = _actor(request)
        user_id = profile_user_id(tenant, actor)
        db = _db(tenant)
        return db, tenant, actor, user_id

    async def _forward_kernel(request: Request, path: str, actor: str, role: str,
                              tenant: str) -> Response:
        return await forward_request(
            request, base_url=base_url, path=path,
            transport=kernel_transport, headers=_identity_headers(actor, role, tenant),
        )

    # ------------------------------------------------------------ 项目
    @router.get("/api/consumer/projects")
    async def list_projects(request: Request, include_archived: str = "") -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        run_due_cleanup_jobs(tenant, db=db, limit=5)
        archived = "AND status IN ('active','archived') " if str(include_archived) in ("1", "true") \
            else "AND status = 'active' "
        rows = db.query(
            "SELECT p.id, p.name, p.description, p.employee_id, p.status, p.project_kind, "
            "p.pinned_at, p.created_at, p.updated_at, "
            "(SELECT COUNT(*) FROM project_file pf WHERE pf.project_id = p.id "
            "AND pf.tenant_id = p.tenant_id), "
            "(SELECT COUNT(*) FROM session s WHERE s.project_id = p.id "
            "AND s.tenant_id = p.tenant_id AND s.deleted_at IS NULL) "
            "FROM project p WHERE p.tenant_id = ? "
            f"{archived}AND p.deleted_at IS NULL "
            "AND (p.owner_user_id = ? OR (p.owner_user_id = '' AND p.owner_id = ?)) "
            "ORDER BY (p.pinned_at IS NULL) ASC, p.pinned_at DESC, p.updated_at DESC",
            (tenant, user_id, actor),
        )
        items = [
            {
                "id": str(r[0]), "name": str(r[1]), "description": str(r[2] or ""),
                "employee_id": str(r[3] or ""), "status": str(r[4] or "active"),
                "project_kind": str(r[5] or "standard"),
                "is_default": str(r[5] or "") == "default",
                "pinned_at": str(r[6]) if r[6] else "",
                "created_at": str(r[7] or ""), "updated_at": str(r[8] or ""),
                "file_count": int(r[9] or 0), "session_count": int(r[10] or 0),
            }
            for r in rows
        ]
        return {"items": items, "total": len(items)}

    @router.post("/api/consumer/projects")
    async def create_project(body: ProjectCreateIn, request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        from cangqing_product.runtime.kernel.projects.store import (
            DEFAULT_EMPLOYEE_ID as STORE_DEFAULT,
            ProjectError,
            ProjectStore,
        )

        employee_id = STORE_DEFAULT
        store = ProjectStore(db, tenant_id=tenant)
        try:
            project = store.create(
                name=body.name, employee_id=employee_id,
                owner_id=actor, description=body.description,
            )
        except ProjectError:
            rows = db.query(
                "SELECT id FROM employee WHERE tenant_id = ? AND status = 'active' "
                "ORDER BY created_at LIMIT 1",
                (tenant,),
            )
            if not rows:
                raise HTTPException(
                    400, "创建项目失败：租户内尚无可用智能体员工",
                ) from None
            project = store.create(
                name=body.name, employee_id=str(rows[0][0]),
                owner_id=actor, description=body.description,
            )
        db.execute(
            "UPDATE project SET owner_user_id = ? WHERE id = ? AND tenant_id = ?",
            (user_id, str(project.get("id") or ""), tenant),
        )
        return {"detail": "ok", "project": project}

    @router.get("/api/consumer/workspace/default-project")
    async def default_project(request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        return {"project": ensure_default_project(db, tenant, user_id, actor)}

    @router.get("/api/consumer/projects/{project_id}")
    async def get_project(project_id: str, request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        row = _require_owned_project(db, tenant, user_id, actor, project_id)
        return {"project": _project_payload(row)}

    @router.patch("/api/consumer/projects/{project_id}")
    async def patch_project(
        project_id: str, body: ProjectPatchIn, request: Request,
    ) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        row = _require_owned_project(db, tenant, user_id, actor, project_id)
        from cangqing_product.runtime.kernel.projects.store import ProjectError, ProjectStore

        status = str(body.status or "").strip() or None
        if status is not None and status not in ("active", "archived"):
            raise HTTPException(400, "状态只能是 active/archived")
        store = ProjectStore(db, tenant_id=tenant)
        try:
            project = store.update(
                project_id, name=body.name, description=body.description,
                status=status, pinned=body.pinned,
            )
        except ProjectError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"detail": "ok", "project": project}

    @router.delete("/api/consumer/projects/{project_id}")
    async def delete_project(project_id: str, request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        row = _require_owned_project(db, tenant, user_id, actor, project_id)
        if str(row[8] or "") == "default":
            return JSONResponse(
                {
                    "detail": "默认项目不可删除，仅可归档",
                    "code": "default_project_undeletable",
                },
                status_code=409,
            )
        blockers = project_delete_blockers(db, tenant, project_id)
        if blockers:
            return JSONResponse(
                {
                    "detail": "项目暂不能删除：" + "；".join(blockers),
                    "code": "project_delete_blocked",
                    "blockers": blockers,
                },
                status_code=409,
            )
        now = _now_str()
        purge_at = _purge_at_str(db, tenant)
        entry_id = uuid.uuid4().hex
        job_id = _insert_job(
            db, tenant, job_type="project_purge",
            biz_key=f"project_purge:{project_id}", run_at=purge_at,
        )
        with db.transaction():
            db.execute(
                "UPDATE project SET status = 'trashed', deleted_at = ?, purge_at = ?, "
                "delete_requested_by = ?, delete_reason = ?, delete_job_id = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (now, purge_at, user_id, "", job_id, now, project_id, tenant),
            )
            db.execute(
                "UPDATE session SET deleted_at = ? WHERE project_id = ? AND tenant_id = ? "
                "AND deleted_at IS NULL",
                (now, project_id, tenant),
            )
            db.execute(
                "INSERT INTO recycle_entry (id, tenant_id, owner_user_id, entry_type, ref_id, "
                "project_id, title, meta, deleted_at, purge_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    entry_id, tenant, user_id, "project", project_id, project_id,
                    str(row[1] or ""),
                    json.dumps({"prev_status": str(row[7] or "active"), "job_id": job_id},
                               ensure_ascii=False),
                    now, purge_at,
                ),
            )
        _new_job_steps(db, tenant, job_id, ["复核删除阻塞", "清理消费端数据与文件", "验证清理结果"])
        return {
            "detail": "已移入回收站", "recycle_entry_id": entry_id,
            "job_id": job_id, "purge_at": purge_at,
            "retention_days": retention_days(db, tenant),
        }

    # ------------------------------------------------------------ 会话
    @router.get("/api/consumer/projects/{project_id}/sessions")
    async def list_sessions(project_id: str, request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        rows = db.query(
            "SELECT id, COALESCE(title, ''), employee_id, channel, created_at, updated_at "
            "FROM session WHERE project_id = ? AND tenant_id = ? AND deleted_at IS NULL "
            "AND channel IN ('', 'web') ORDER BY updated_at DESC",
            (project_id, tenant),
        )
        from cangqing_product.runtime.kernel.projects.store import summarize_session_title

        session_ids = [str(r[0]) for r in rows]
        fallback_titles: dict[str, str] = {}
        if session_ids:
            placeholders = ",".join("?" for _ in session_ids)
            title_rows = db.query(
                "SELECT session_id, content FROM ("
                "SELECT session_id, content, ROW_NUMBER() OVER ("
                "PARTITION BY session_id ORDER BY created_at ASC) AS rn "
                "FROM session_message WHERE role = 'user' AND tenant_id = ? "
                f"AND session_id IN ({placeholders})"
                ") t WHERE rn = 1",
                (tenant, *session_ids),
            )
            fallback_titles = {
                str(r[0]): summarize_session_title(str(r[1] or "")) for r in title_rows
            }
        items = [
            {
                "session_id": str(r[0]), "id": str(r[0]),
                "title": str(r[1] or "").strip() or fallback_titles.get(str(r[0]), ""),
                "employee_id": str(r[2] or ""),
                "created_at": str(r[4] or ""), "updated_at": str(r[5] or ""),
            }
            for r in rows
        ]
        return {"items": items, "total": len(items)}

    @router.post("/api/consumer/projects/{project_id}/sessions")
    async def create_session(project_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        return await _forward_kernel(request, f"/projects/{project_id}/sessions", actor, "member", tenant)

    @router.patch("/api/consumer/sessions/{session_id}")
    async def patch_session(session_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        project_id = _session_project(db, tenant, session_id)
        if not project_id:
            raise HTTPException(404, "会话不存在")
        _require_owned_project(db, tenant, user_id, actor, project_id)
        return await _forward_kernel(request, f"/sessions/{session_id}", actor, "member", tenant)

    @router.delete("/api/consumer/sessions/{session_id}")
    async def delete_session(session_id: str, request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        project_id = _session_project(db, tenant, session_id)
        if not project_id:
            raise HTTPException(404, "会话不存在")
        _require_owned_project(db, tenant, user_id, actor, project_id)
        now = _now_str()
        purge_at = _purge_at_str(db, tenant)
        rows = db.query(
            "SELECT COALESCE(title, ''), COALESCE(chat_id, '') FROM session "
            "WHERE id = ? AND tenant_id = ?",
            (session_id, tenant),
        )
        title = str(rows[0][0] or rows[0][1] or "未命名会话") if rows else "未命名会话"
        db.execute(
            "UPDATE session SET deleted_at = ? WHERE id = ? AND tenant_id = ?",
            (now, session_id, tenant),
        )
        db.execute(
            "INSERT INTO recycle_entry (id, tenant_id, owner_user_id, entry_type, ref_id, "
            "project_id, title, meta, deleted_at, purge_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, tenant, user_id, "session", session_id, project_id, title,
             json.dumps({"project_id": project_id}, ensure_ascii=False), now, purge_at),
        )
        _insert_job(db, tenant, job_type="session_purge",
                    biz_key=f"session_purge:{session_id}", run_at=purge_at)
        return {"detail": "已移入回收站", "purge_at": purge_at}

    # ------------------------------------------------------------ 文件
    @router.get("/api/consumer/projects/{project_id}/files")
    async def list_files(project_id: str, request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        rows = db.query(
            "SELECT id, path, size, sha256, content_type, created_at, updated_at, "
            "file_id, revision_no FROM project_file "
            "WHERE project_id = ? AND tenant_id = ? AND deleted_at IS NULL ORDER BY path",
            (project_id, tenant),
        )
        items = [
            {
                "id": str(r[0]), "path": str(r[1]), "size": int(r[2] or 0),
                "sha256": str(r[3] or ""), "content_type": str(r[4] or ""),
                "created_at": str(r[5] or ""), "updated_at": str(r[6] or ""),
                "file_id": str(r[7] or ""), "revision_no": int(r[8] or 1),
            }
            for r in rows
        ]
        return {"items": items}

    @router.post("/api/consumer/projects/{project_id}/files")
    async def upload_file(project_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        try:
            from cangqing_product.ops_files import file_policy_value

            max_mb = file_policy_value(db, tenant, "upload_max_size_mb")
            length_raw = request.headers.get("content-length")
            if max_mb is not None and length_raw and int(length_raw) > int(max_mb) * 1024 * 1024:
                return JSONResponse(
                    {"detail": f"文件超过上传大小上限（{int(max_mb)}MB）", "code": "file_too_large"},
                    status_code=413,
                )
        except Exception:  # noqa: BLE001
            pass
        return await _forward_kernel(request, f"/projects/{project_id}/files", actor, "member", tenant)

    @router.delete("/api/consumer/projects/{project_id}/files")
    async def delete_file(project_id: str, request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        query = request.query_params
        path = str(query.get("path") or "").strip()
        file_id = str(query.get("file_id") or "").strip()
        if not path and not file_id:
            raise HTTPException(400, "需要 path 或 file_id 参数")
        if file_id:
            rows = db.query(
                "SELECT id, path, size, sha256, content_type, created_at, updated_at, "
                "file_id, revision_no FROM project_file WHERE project_id = ? AND file_id = ? "
                "AND tenant_id = ? AND deleted_at IS NULL",
                (project_id, file_id, tenant),
            )
        else:
            rows = db.query(
                "SELECT id, path, size, sha256, content_type, created_at, updated_at, "
                "file_id, revision_no FROM project_file WHERE project_id = ? AND path = ? "
                "AND tenant_id = ? AND deleted_at IS NULL",
                (project_id, path, tenant),
            )
        if not rows:
            raise HTTPException(404, "文件不存在")
        r = rows[0]
        now = _now_str()
        purge_at = _purge_at_str(db, tenant)
        meta = {
            "path": str(r[1]), "size": int(r[2] or 0), "sha256": str(r[3] or ""),
            "content_type": str(r[4] or ""), "created_at": str(r[5] or ""),
            "updated_at": str(r[6] or ""), "file_id": str(r[7] or ""),
            "revision_no": int(r[8] or 1), "project_id": project_id,
        }
        db.execute(
            "DELETE FROM project_file WHERE id = ? AND tenant_id = ?",
            (str(r[0]), tenant),
        )
        db.execute(
            "INSERT INTO recycle_entry (id, tenant_id, owner_user_id, entry_type, ref_id, "
            "project_id, title, meta, deleted_at, purge_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex, tenant, user_id, "file", str(r[7] or str(r[0])),
                project_id, str(r[1]), json.dumps(meta, ensure_ascii=False), now, purge_at,
            ),
        )
        _insert_job(db, tenant, job_type="file_purge",
                    biz_key=f"file_purge:{project_id}:{r[7] or r[0]}", run_at=purge_at)
        return {"detail": "已移入回收站", "purge_at": purge_at}

    @router.get("/api/consumer/projects/{project_id}/file")
    async def get_file(project_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        await _assert_file_active(db, tenant, project_id, request)
        response = await _forward_kernel(
            request, f"/projects/{project_id}/file", actor, "member", tenant,
        )
        return _apply_watermark_binary(request, db, tenant, user_id, response)

    @router.get("/api/consumer/projects/{project_id}/files/text")
    async def get_file_text(project_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        await _assert_file_active(db, tenant, project_id, request)
        response = await _forward_kernel(
            request, f"/projects/{project_id}/files/text", actor, "member", tenant,
        )
        return _apply_watermark_json_text(request, db, tenant, user_id, response)

    @router.get("/api/consumer/projects/{project_id}/files/versions")
    async def list_file_versions(project_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        return await _forward_kernel(
            request, f"/projects/{project_id}/files/versions", actor, "member", tenant,
        )

    @router.get("/api/consumer/projects/{project_id}/files/version")
    async def get_file_version(project_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        response = await _forward_kernel(
            request, f"/projects/{project_id}/files/version", actor, "member", tenant,
        )
        return _apply_watermark_binary(request, db, tenant, user_id, response)

    @router.get("/api/consumer/projects/{project_id}/download")
    async def download_project(project_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        response = await _forward_kernel(
            request, f"/projects/{project_id}/download", actor, "member", tenant,
        )
        return _apply_watermark_zip(request, db, tenant, user_id, response)

    @router.post("/api/consumer/projects/{project_id}/files/rollback")
    async def rollback_file(project_id: str, request: Request) -> Response:
        db, tenant, actor, user_id = _guard(request)
        _require_owned_project(db, tenant, user_id, actor, project_id)
        try:
            body = await request.json()
        except (ValueError, AttributeError):
            body = {}
        file_id = str(body.get("file_id") or "").strip()
        if not file_id:
            raise HTTPException(400, "需要 file_id 参数")
        if not _is_output_file(db, tenant, project_id, file_id):
            return JSONResponse(
                {
                    "detail": "仅智能体生成的输出文件支持回退",
                    "code": "rollback_not_output_file",
                },
                status_code=403,
            )
        return await _forward_kernel(
            request, f"/projects/{project_id}/files/rollback", actor, "member", tenant,
        )

    async def _assert_file_active(db, tenant: str, project_id: str, request: Request) -> None:
        query = request.query_params
        path = str(query.get("path") or "").strip()
        file_id = str(query.get("file_id") or "").strip()
        if not path and not file_id:
            return
        if file_id:
            rows = db.query(
                "SELECT 1 FROM project_file WHERE project_id = ? AND file_id = ? "
                "AND tenant_id = ? AND deleted_at IS NULL",
                (project_id, file_id, tenant),
            )
        else:
            rows = db.query(
                "SELECT 1 FROM project_file WHERE project_id = ? AND path = ? "
                "AND tenant_id = ? AND deleted_at IS NULL",
                (project_id, path, tenant),
            )
        if not rows:
            raise HTTPException(404, "文件不存在")

    # ------------------------------------------------------------ 回收站
    @router.get("/api/consumer/trash")
    async def list_trash(request: Request, entry_type: str = "") -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        run_due_cleanup_jobs(tenant, db=db)
        type_filter = "AND entry_type = ? " if str(entry_type).strip() else ""
        params: list[Any] = [tenant, user_id]
        if type_filter:
            params.append(str(entry_type).strip())
        rows = db.query(
            "SELECT id, entry_type, ref_id, project_id, title, meta, deleted_at, purge_at "
            f"FROM recycle_entry WHERE tenant_id = ? AND owner_user_id = ? "
            f"AND restored_at IS NULL {type_filter}ORDER BY deleted_at DESC",
            tuple(params),
        )
        now = _now()
        items: list[dict[str, Any]] = []
        for r in rows:
            try:
                purge_time = datetime.fromisoformat(str(r[7]))
            except (TypeError, ValueError):
                purge_time = now
            items.append({
                "id": str(r[0]), "entry_type": str(r[1]), "ref_id": str(r[2]),
                "project_id": str(r[3] or ""), "title": str(r[4] or ""),
                "deleted_at": str(r[6] or ""), "purge_at": str(r[7] or ""),
                "remaining_seconds": max(0, int((purge_time - now).total_seconds())),
            })
        return {"items": items, "retention_days": retention_days()}

    @router.post("/api/consumer/trash/{entry_id}/restore")
    async def restore_entry(entry_id: str, request: Request) -> dict[str, Any]:
        db, tenant, actor, user_id = _guard(request)
        rows = db.query(
            "SELECT entry_type, ref_id, project_id, title, meta FROM recycle_entry "
            "WHERE id = ? AND tenant_id = ? AND owner_user_id = ? AND restored_at IS NULL",
            (entry_id, tenant, user_id),
        )
        if not rows:
            raise HTTPException(404, "回收站条目不存在或已恢复")
        entry_type, ref_id, project_id, _title, meta_raw = rows[0]
        try:
            meta = json.loads(str(meta_raw or "{}"))
        except (TypeError, ValueError):
            meta = {}
        now = _now_str()
        if entry_type == "project":
            prev_status = str(meta.get("prev_status") or "active")
            if prev_status not in ("active", "archived"):
                prev_status = "active"
            with db.transaction():
                db.execute(
                    "UPDATE project SET status = ?, deleted_at = NULL, purge_at = NULL, "
                    "delete_job_id = '', updated_at = ? WHERE id = ? AND tenant_id = ?",
                    (prev_status, now, ref_id, tenant),
                )
                db.execute(
                    "UPDATE session SET deleted_at = NULL WHERE project_id = ? AND tenant_id = ?",
                    (ref_id, tenant),
                )
                db.execute(
                    "UPDATE cleanup_job SET status = 'cancelled', updated_at = ? "
                    "WHERE tenant_id = ? AND job_type = 'project_purge' AND biz_key = ? "
                    "AND status = 'pending'",
                    (now, tenant, f"project_purge:{ref_id}"),
                )
        elif entry_type == "session":
            db.execute(
                "UPDATE session SET deleted_at = NULL WHERE id = ? AND tenant_id = ?",
                (ref_id, tenant),
            )
            db.execute(
                "UPDATE cleanup_job SET status = 'cancelled', updated_at = ? "
                "WHERE tenant_id = ? AND job_type = 'session_purge' AND biz_key = ? "
                "AND status = 'pending'",
                (now, tenant, f"session_purge:{ref_id}"),
            )
        elif entry_type == "file":
            path = str(meta.get("path") or "")
            conflict = db.query(
                "SELECT 1 FROM project_file WHERE project_id = ? AND path = ? "
                "AND tenant_id = ? LIMIT 1",
                (project_id, path, tenant),
            )
            if conflict:
                return JSONResponse(
                    {
                        "detail": "原位置已存在同名文件，无法恢复",
                        "code": "restore_conflict",
                    },
                    status_code=409,
                )
            db.execute(
                "INSERT INTO project_file (id, project_id, path, size, sha256, content_type, "
                "created_at, updated_at, tenant_id, file_id, revision_no, deleted_at, deleted_by) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,'') ON CONFLICT (tenant_id, project_id, path) "
                "DO NOTHING",
                (
                    uuid.uuid4().hex, project_id, path, int(meta.get("size") or 0),
                    str(meta.get("sha256") or ""), str(meta.get("content_type") or "application/octet-stream"),
                    str(meta.get("created_at") or now), str(meta.get("updated_at") or now),
                    tenant, str(meta.get("file_id") or ref_id), int(meta.get("revision_no") or 1),
                ),
            )
            db.execute(
                "UPDATE cleanup_job SET status = 'cancelled', updated_at = ? "
                "WHERE tenant_id = ? AND job_type = 'file_purge' AND biz_key = ? "
                "AND status = 'pending'",
                (now, tenant, f"file_purge:{project_id}:{meta.get('file_id') or ref_id}"),
            )
        else:
            raise HTTPException(400, "未知的回收站条目类型")
        db.execute(
            "UPDATE recycle_entry SET restored_at = ? WHERE id = ? AND tenant_id = ?",
            (now, entry_id, tenant),
        )
        return {"detail": "已恢复到原位置"}

    # ------------------------------------------------------- 清理任务状态
    def _job_owned(job_row: tuple, user_id: str, actor: str) -> bool:
        job_type = str(job_row[1] or "")
        biz_key = str(job_row[2] or "")
        ref_id = biz_key.split(":", 1)[1] if ":" in biz_key else ""
        if job_type == "file_purge":
            parts = biz_key.split(":", 2)
            ref_id = parts[2] if len(parts) == 3 else ""
        rows2 = db.query(
            "SELECT 1 FROM recycle_entry WHERE tenant_id = ? AND ref_id = ? "
            "AND owner_user_id = ? LIMIT 1",
            (tenant, ref_id, user_id),
        )
        if rows2:
            return True
        if job_type == "project_purge":
            rows3 = db.query(
                "SELECT owner_user_id, owner_id FROM project WHERE id = ? AND tenant_id = ?",
                (ref_id, tenant),
            )
            return bool(rows3) and _is_owned(
                str(rows3[0][0] or ""), str(rows3[0][1] or ""), user_id, actor,
            )
        return False

    @router.get("/api/consumer/cleanup-jobs/{job_id}")
    async def cleanup_job_status(job_id: str, request: Request) -> dict[str, Any]:
        actor, _role, _tenant0 = _actor(request)
        user_id = profile_user_id(_tenant0, actor)
        rows = db.query(
            "SELECT id, job_type, biz_key, status, run_at, attempts, max_attempts, "
            "last_error, created_at, updated_at FROM cleanup_job "
            "WHERE id = ? AND tenant_id = ?",
            (job_id, tenant),
        )
        if not rows or not _job_owned(rows[0], user_id, actor):
            raise HTTPException(404, "清理任务不存在")
        r = rows[0]
        steps = db.query(
            "SELECT step_no, name, status, detail FROM cleanup_job_step "
            "WHERE tenant_id = ? AND job_id = ? ORDER BY step_no",
            (tenant, job_id),
        )
        return {
            "job": {
                "id": str(r[0]), "job_type": str(r[1]), "status": str(r[3]),
                "run_at": str(r[4] or ""), "attempts": int(r[5] or 0),
                "max_attempts": int(r[6] or 0), "last_error": str(r[7] or ""),
                "created_at": str(r[8] or ""), "updated_at": str(r[9] or ""),
            },
            "steps": [
                {"step_no": int(s[0]), "name": str(s[1]), "status": str(s[2]),
                 "detail": str(s[3] or "")}
                for s in steps
            ],
        }

    @router.post("/api/consumer/cleanup-jobs/run")
    async def trigger_cleanup(request: Request) -> dict[str, Any]:
        _actor(request)
        processed = run_due_cleanup_jobs(tenant)
        return {"detail": "ok", "processed": processed}

    # 知识库固定 scope 校验（T-11）：scope 不得与真实员工 ID 冲突
    try:
        db0 = _db(os.environ.get("CQ_TENANT_KEY", "default"))
        rows0 = db0.query(
            "SELECT 1 FROM employee WHERE id = ? LIMIT 1", (kb_scope_id(),),
        )
        if rows0:
            logger.error(
                "CQ_TENANT_KB_SCOPE_ID=%s 与真实员工 ID 冲突，拒绝启动固定 scope 检索",
                kb_scope_id(),
            )
            raise RuntimeError("CQ_TENANT_KB_SCOPE_ID 与真实员工 ID 冲突")
    except RuntimeError:
        raise
    except Exception:  # noqa: BLE001 - 表未就绪（首次迁移前）跳过校验
        pass

    return router
