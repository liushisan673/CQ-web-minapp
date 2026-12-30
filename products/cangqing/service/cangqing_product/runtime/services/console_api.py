"""控制台后端 API（M1 任务5，kernel 组件侧）。

设计文档 §8 控制台一档范围对应：
- 员工管理：导入场景包 / 员工列表/详情 / 上岗下岗 / official 区查看；
- 知识库：library 检索测试（library 在导入时灌入向量库）；
- 灰色货架：license 状态与模块开关；
- 模型状态：nanobot 同源配置只读展示（docs/07）。

路由挂在 kernel 组件（``cangqing_product.runtime.services.app`` 的 kernel 分支），由 gateway
的 ``/api/kernel/*`` 反向代理给控制台；M2 拆容器后调用方/路径不变。

导入格式：
- 推荐 **zip 场景包**（含 pack.yaml + persona/knowledge/skills 等文件）；
- 也接受单文件 ``pack.yaml/pack.yml/pack.json``（引用文件缺失时 official 区
  写占位，与 ``import_pack(content_root=None)`` 语义一致）。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import tempfile
import time
import zipfile
from mimetypes import guess_type
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field

logger = logging.getLogger("cangqing_product.runtime.console")

#: 上传大小上限（zip 压缩包 / 单文件）
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
#: zip 解压后总大小上限（防 zip bomb）
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
#: 允许的员工状态（§7 employee.status 注释）
EMPLOYEE_STATUSES = ("active", "offboarded", "suspended")

_EMPLOYEE_SQL = (
    "SELECT id, name, pack_id, pack_version, status, config, created_at, updated_at, "
    "capability FROM employee"
)


def _tenant_from_request(request: Request | None) -> str:
    """只信任认证/网关注入的状态；开发用 header 必须显式开启。"""
    import os

    from cangqing_product.runtime.storage.tenant import normalize_tenant_id

    value = getattr(getattr(request, "state", None), "tenant_id", None)
    if not value and request is None:
        # 中间件/执行桥已建立 ContextVar；未显式传 request 的旧路由也不能退回 default。
        from cangqing_product.runtime.storage.tenant import current_tenant_id

        value = current_tenant_id()
    from cangqing_product.runtime.services.auth import require_proxy_auth

    # 打开认证/代理闸门意味着请求只能来自受控网关；网关会用签名会话租户
    # 覆盖外部 X-CQ-Tenant-ID。仅设置 CQ_REQUIRE_PROXY_AUTH 的 compose
    # 部署也必须识别该头，否则所有渠道请求会错误落回 default。
    trust_tenant_header = (
        require_proxy_auth()
        or os.environ.get("CQ_TRUST_TENANT_HEADER") == "1"
    )
    if not value and trust_tenant_header and request is not None:
        value = request.headers.get("X-CQ-Tenant-ID")
    return normalize_tenant_id(value)


def _db(request: Request | None = None):
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=_tenant_from_request(request))


async def _invalidate_connector_runtime(db: Any, name: str) -> None:
    """连接器配置变更/删除后清理常驻运行时与目录缓存（失败只记录日志）。"""
    try:
        from cangqing_product.runtime.connectors.manager import (
            get_connector_runtime_manager,
        )
        from cangqing_product.runtime.connectors.store import (
            invalidate_connector_config_cache,
        )
        from cangqing_product.runtime.storage.tenant import resolve_tenant_id

        tenant = resolve_tenant_id(db=db)
        invalidate_connector_config_cache(tenant, db_url=str(getattr(db, "url", "") or ""))
        await get_connector_runtime_manager().invalidate(
            tenant_id=tenant, provider="mcp", connector_id=name,
        )
    except Exception:  # noqa: BLE001 - 配置已保存，运行时失效失败不阻断接口
        logger.exception("连接器运行时缓存失效失败: %s", name)


def _install_tenant_middleware(app: FastAPI) -> None:
    from cangqing_product.runtime.storage.tenant import tenant_scope

    @app.middleware("http")
    async def _tenant_context(request: Request, call_next):
        tenant = _tenant_from_request(request)
        request.state.tenant_id = tenant
        with tenant_scope(tenant):
            return await call_next(request)


def _loads(value: Any) -> Any:
    if value is None:
        return {}
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}


def _utc_iso(value: Any) -> Any:
    """把 SQLite 的 ``YYYY-MM-DD HH:MM:SS``（UTC，无时区）统一成带时区 ISO。

    控制台表格/详情依赖浏览器本地时区展示；不补 ``Z`` 会被 dayjs 当作本地时间，
    在 Asia/Shanghai 下偏差 8 小时。PG timestamptz 已带时区则原样归一。
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _tenant_public(tenant: dict[str, Any]) -> dict[str, Any]:
    """租户行 → 控制台展示形态（时间统一 ISO 带时区）。"""
    return {
        "tenant_id": tenant.get("tenant_id"),
        "name": tenant.get("name") or tenant.get("tenant_id"),
        "status": tenant.get("status"),
        "plan": tenant.get("plan"),
        "data_plane": tenant.get("data_plane"),
        "note": tenant.get("note") or "",
        "created_at": _utc_iso(tenant.get("created_at")),
        "updated_at": _utc_iso(tenant.get("updated_at")),
        "suspended_at": _utc_iso(tenant.get("suspended_at")),
        "deleted_at": _utc_iso(tenant.get("deleted_at")),
        "retention_until": _utc_iso(tenant.get("retention_until")),
    }


def _tenant_transition(
    request: Request, tenant_id: str, action: str, actor: str,
) -> dict[str, Any]:
    """租户停用/恢复/注销：更新状态并吊销该租户全部会话。"""
    from fastapi import HTTPException

    from cangqing_product.runtime.services.auth import revoke_tenant_sessions
    from cangqing_product.runtime.storage.tenancy import (
        STATUS_DELETED,
        STATUS_SUSPENDED,
        get_tenant,
        resume,
        soft_delete,
        suspend,
    )

    tenant = get_tenant(tenant_id)
    if tenant is None:
        raise HTTPException(404, "租户不存在")
    status = str(tenant["status"])
    if action == "suspend":
        if status == STATUS_DELETED:
            raise HTTPException(409, "已注销租户不能停用")
        suspend(tenant_id)
        reason = "tenant_suspended"
    elif action == "resume":
        if status != STATUS_SUSPENDED:
            raise HTTPException(409, "只有停用中的租户可以恢复")
        resume(tenant_id)
        reason = ""
    else:
        if tenant_id == "default":
            raise HTTPException(400, "默认租户不可注销")
        if status == STATUS_DELETED:
            raise HTTPException(409, "租户已注销")
        soft_delete(tenant_id)
        reason = "tenant_deleted"

    revoked = 0
    if reason:
        revoked = revoke_tenant_sessions(tenant_id, revoked_by=actor, reason=reason)
    _record_admin(
        db=_db(request),
        request=request,
        action=f"tenant_{action}",
        target=tenant_id,
        detail={"revoked_sessions": revoked},
        actor=actor,
    )
    from cangqing_product.runtime.storage.tenancy import get_tenant as refresh

    return {
        "detail": "ok",
        "tenant": _tenant_public(refresh(tenant_id) or {}),
        "revoked": revoked,
    }


def _employee_summary(row: tuple) -> dict[str, Any]:
    """employee 行 → 控制台列表/摘要形态（不含 official 全文）。"""
    emp_id, name, pack_id, pack_version, status, config, created, updated = row[:8]
    capability = str(row[8] or "").strip() if len(row) > 8 else ""
    cfg = _loads(config)
    pack = cfg.get("pack") or {}
    pack_meta = pack.get("pack") or {}
    persona = pack.get("persona") or {}
    return {
        "employee_id": emp_id,
        "name": name,
        "display_name": persona.get("name") or name,
        "pack_id": pack_id,
        "pack_version": pack_version,
        "status": status,
        "capability": capability,
        "industry": pack_meta.get("industry"),
        "tiers": pack_meta.get("tiers") or [],
        "created_at": _utc_iso(created),
        "updated_at": _utc_iso(updated),
    }


def _get_employee_row(db, employee_id: str) -> tuple | None:
    from cangqing_product.runtime.storage.tenant import resolve_tenant_id

    tenant = resolve_tenant_id(db=db)
    rows = db.query(
        _EMPLOYEE_SQL + " WHERE id = ? AND tenant_id = ?", (employee_id, tenant)
    )
    return rows[0] if rows else None


def _official_keys(db, employee_id: str) -> dict[str, Any]:
    from cangqing_product.runtime.kernel.memory import MemoryZones

    return MemoryZones(db).read_zone(employee_id, "official")


def _record_admin(
    db,
    request: Request,
    *,
    action: str,
    target: str,
    detail: dict[str, Any],
    employee_id: str | None = None,
    actor: str | None = None,
) -> None:
    """管理操作留痕；审计失败不阻断已完成的业务动作，但写错误日志。"""
    from cangqing_product.runtime.audit.admin import record_admin_action
    from cangqing_product.runtime.services.auth import require_proxy_admin

    if actor is None:
        actor, _role = require_proxy_admin(request)
    try:
        record_admin_action(
            db,
            actor=actor,
            action=action,
            target=target,
            detail=detail,
            employee_id=employee_id,
        )
    except Exception:  # noqa: BLE001 - 留痕失败告警，不掩盖业务结果
        logger.exception("管理操作留痕失败: action=%s target=%s actor=%s", action, target, actor)


def _sync_app_user(actor: str) -> None:
    """P3：用户体系统一到 auth_user，app_user 已废弃，不再写入。"""
    return None


def _require_admin(request: Request) -> str:
    """管理动作先鉴权再落库（防止先改后拒）。"""
    from cangqing_product.runtime.services.auth import require_proxy_admin

    actor, _role = require_proxy_admin(request)
    _sync_app_user(actor)
    return actor


def _actor_authz(request: Request):
    """返回 (actor, role, authz)。未启用代理鉴权时 authz=None 表示开发模式不限制。"""
    from cangqing_product.runtime.services.auth import proxy_actor, require_proxy_auth

    actor, role = proxy_actor(request)
    if not require_proxy_auth():
        return actor, role, None
    if role not in ("admin", "member"):
        raise HTTPException(403, "请通过控制台登录后操作")
    from cangqing_product.runtime.auth import rbac

    tenant = _tenant_from_request(request)
    return actor, role, rbac.get_authz(tenant, actor, legacy_role=role)


def _require_permission(
    request: Request, code: str, *,
    dept_id: str | None = None, require_company: bool = False,
):
    """按权限码 + 数据范围校验；返回 (actor, authz)。"""
    actor, _role, authz = _actor_authz(request)
    if authz is not None and not authz.can(
        code, dept_id=dept_id, require_company=require_company,
    ):
        raise HTTPException(403, "该操作需要管理员权限（请通过控制台登录）")
    _sync_app_user(actor)
    return actor, authz


def _require_platform_admin(request: Request) -> str:
    """租户治理仅平台管理员可用：default 租户管理员或显式 CQ_PLATFORM_ADMINS。"""
    import os

    actor = _require_admin(request)
    from fastapi import HTTPException

    from cangqing_product.runtime.services.auth import proxy_actor

    _actor, _role = proxy_actor(request)
    tenant = _tenant_from_request(request)
    allowed = tenant == "default" or actor in {
        name.strip()
        for name in os.environ.get("CQ_PLATFORM_ADMINS", "").split(",")
        if name.strip()
    }
    if not allowed:
        raise HTTPException(403, "租户治理需要平台管理员权限")
    return actor


def _require_actor(request: Request) -> str:
    """普通业务动作（项目/文件）允许登录用户，但拒绝绕过网关。"""
    actor, _role = _actor_role(request)
    _sync_app_user(actor)
    return actor

def _actor_role(request: Request) -> tuple[str, str]:
    from cangqing_product.runtime.services.auth import proxy_actor, require_proxy_auth

    actor, role = proxy_actor(request)
    if require_proxy_auth() and role not in ("admin", "member"):
        from fastapi import HTTPException

        raise HTTPException(403, "请通过控制台登录后操作")
    return actor, role


def _proxy_auth_enabled() -> bool:
    from cangqing_product.runtime.services.auth import require_proxy_auth

    return require_proxy_auth()


def _project_role(store, project_id: str, actor: str, role: str) -> str:
    """返回当前用户在该项目的角色；admin 绕过项目 ACL。

    归档项目仍可读取历史、管理成员和恢复，因此角色查询必须包含 archived；
    内容写入另由 ``_require_active_project_writer`` 限制。
    """
    if not _proxy_auth_enabled() or role == "admin":
        if store.get(project_id, include_archived=True) is None:
            raise HTTPException(404, "项目不存在")
        return "owner"
    current = store.role(project_id, actor)
    if current is None:
        raise HTTPException(404, "项目不存在")
    return current


def _require_active_project_writer(store, project_id: str, actor: str, role: str) -> str:
    current = _project_role(store, project_id, actor, role)
    if current == "viewer":
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                store.db, actor=actor, action="permission_denied",
                target=project_id,
                detail={
                    "reason_code": "permission_denied",
                    "operation": "project_write",
                    "role": current,
                    "actor_type": "user",
                },
            )
        except Exception:  # noqa: BLE001 - 审计失败不改变拒绝结果
            pass
        raise HTTPException(403, "只读成员不能修改项目内容")
    project = store.get(project_id, include_archived=True)
    if project is not None and project.get("status") == "archived":
        raise HTTPException(409, "项目已归档，请先恢复后再执行此操作")
    return current


def _validate_team_session(db, project_id: str, session_id: str | None) -> None:
    """团队任务绑定会话前校验归属，防止把结果写进其他项目的会话。"""
    if not session_id:
        return
    rows = db.query(
        "SELECT project_id FROM session WHERE id = ? AND tenant_id = ?",
        (session_id, db.tenant_id),
    )
    if not rows or str(rows[0][0] or "") != project_id:
        raise HTTPException(400, "会话不属于该项目")


def _import_result(db, employee_id: str) -> dict[str, Any]:
    row = _get_employee_row(db, employee_id)
    if row is None:  # pragma: no cover - 导入成功后必然存在
        raise HTTPException(500, f"导入后员工记录缺失: {employee_id}")
    return {
        "employee": _employee_summary(row),
        "official_keys": sorted(_official_keys(db, employee_id).keys()),
    }


def _example_pack_dir(pack_id: str) -> Path:
    """定位仓库内置场景包 ``examples/packs/<pack_id>``（与运行 cwd 解耦）。"""
    fallback = Path(__file__).resolve().parents[6] / "examples" / "packs" / pack_id
    for base in Path(__file__).resolve().parents:
        candidate = base / "examples" / "packs" / pack_id
        if (candidate / "pack.yaml").is_file():
            return candidate
    return fallback


def _import_pack_or_raise(data: dict, db, *, content_root: Path, employee_id: str | None):
    from cangqing_product.runtime.kernel.graph import PackImportError, import_pack
    from cangqing_product.runtime.kernel.license import LicenseFacade

    try:
        return import_pack(
            data,
            db,
            content_root=content_root,
            license_facade=LicenseFacade.load_configured(),
            employee_id=employee_id or None,
        )
    except PackImportError as e:
        msg = str(e)
        status_code = 409 if ("已导入" in msg or "license" in msg) else 400
        raise HTTPException(status_code, msg) from e
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001 - 导入失败统一 500 并保留原因
        raise HTTPException(500, f"场景包导入失败: {type(e).__name__}: {e}") from e


# ---------------------------------------------------------------- 上传解析
def _extract_zip(raw: bytes, dest: Path) -> None:
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as e:
        raise HTTPException(400, f"不是合法 zip 文件: {e}") from e
    with archive:
        total = sum(info.file_size for info in archive.infolist())
        if total > MAX_UNCOMPRESSED_BYTES:
            raise HTTPException(
                413, f"zip 解压后过大（{total} bytes > {MAX_UNCOMPRESSED_BYTES}）"
            )
        root = dest.resolve()
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            parts = Path(name).parts
            if not name or name.startswith("/") or ".." in parts:
                raise HTTPException(400, f"zip 含非法路径: {info.filename!r}")
            target = (dest / name).resolve()
            if target != root and root not in target.parents:
                raise HTTPException(400, f"zip 路径越界: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, target.open("wb") as out:
                out.write(src.read())


def _find_pack_file(root: Path) -> Path:
    hits: list[Path] = []
    for pattern in ("pack.yaml", "pack.yml", "pack.json"):
        hits.extend(sorted(root.rglob(pattern), key=lambda p: (len(p.parts), str(p))))
    if not hits:
        raise HTTPException(
            400, "场景包缺少 pack.yaml / pack.yml / pack.json（zip 需包含包定义与内容文件）"
        )
    return min(hits, key=lambda p: (len(p.relative_to(root).parts), str(p)))


def _prepare_pack(raw: bytes, filename: str | None, root: Path) -> Path:
    """把上传内容落到临时目录，返回 pack 定义文件路径。"""
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"文件过大（{len(raw)} > {MAX_UPLOAD_BYTES} bytes）")
    suffix = Path(filename or "").suffix.lower()
    if zipfile.is_zipfile(io.BytesIO(raw)):
        _extract_zip(raw, root)
        return _find_pack_file(root)
    if suffix in (".yaml", ".yml", ".json"):
        target = root / ("pack.yaml" if suffix in (".yaml", ".yml") else "pack.json")
        target.write_bytes(raw)
        return target
    raise HTTPException(400, "仅支持 zip 场景包或 pack.yaml/pack.yml/pack.json 单文件")


# ------------------------------------------------------------------ requests
class EmployeeStatusIn(BaseModel):
    status: Literal["active", "offboarded", "suspended"]


class EmployeeCapabilityIn(BaseModel):
    """员工能力卡：主智能体据此判断何时委派（docs/42 §1）。"""

    capability: str = Field(default="", max_length=2000)


class EmployeePromptIn(BaseModel):
    """运行时提示词（official 区）：人设与上岗知识，保存后下一轮生效。"""

    system_prompt: str = Field(min_length=1, max_length=20000)
    onboarding: str = Field(default="", max_length=50000)


class EmployeeCreateIn(BaseModel):
    """Web 控制台直接新建轻量智能体（底层生成最小场景包，复用导入链路）。"""

    employee_id: str = Field(pattern=r"^[a-z][a-z0-9_-]*$", max_length=64)
    name: str = Field(min_length=1, max_length=100)
    industry: str = Field(default="通用", max_length=100)
    capability: str = Field(default="", max_length=2000)
    system_prompt: str = Field(min_length=1, max_length=20000)
    onboarding: str = Field(default="", max_length=50000)
    taboos: list[str] = Field(default_factory=list)


class KnowledgeSearchIn(BaseModel):
    employee_id: str = Field(min_length=1)
    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=20)


class KnowledgeRebuildIn(BaseModel):
    employee_id: str = Field(min_length=1)


class KnowledgeFolderIn(BaseModel):
    employee_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=50)
    parent_id: str = Field(default="")


class KnowledgeMoveIn(BaseModel):
    employee_id: str = Field(min_length=1)
    folder_id: str = Field(default="")


class RetrievalSettingsIn(BaseModel):
    embedding_provider: Literal["local_onnx", "ollama", "hash"] = "local_onnx"
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    embedding_base_url: str = "http://localhost:11434"
    embedding_timeout: int = Field(default=20, ge=3, le=120)
    embedding_model_dir: str = ""
    embedding_max_tokens: int = Field(default=512, ge=16, le=8192)
    embedding_dimension: int = Field(default=0, ge=0, le=16384)
    embedding_pooling: str = ""
    embedding_query_prefix: str = ""
    embedding_model_version: str = ""
    vector_backend: Literal["chroma", "qdrant", "local"] = "chroma"
    vector_url: str = ""
    vector_timeout: int = Field(default=30, ge=3, le=120)
    hybrid_enabled: bool = True
    rerank_enabled: bool = False
    rerank_api_url: str = ""
    rerank_api_key: str | None = None
    rerank_model: str = ""
    rerank_timeout: int = Field(default=10, ge=3, le=120)


class RetrievalTestIn(BaseModel):
    text: str = Field(default="知识库连接测试", min_length=1, max_length=2000)


class ConnectorUpsertIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] | None = None
    cwd: str | None = None
    enabled: bool = True
    timeout_seconds: float = Field(default=30, ge=1, le=300)
    transport: str | None = Field(default=None, description="stdio / sse / http")
    url: str | None = None
    headers: dict[str, str] | None = None
    calls_per_minute: int | None = Field(default=None, ge=1, le=10000)


class ProjectCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    # 选填：为空时回落到内置通用助手（general-assistant）。
    employee_id: str | None = None


class ProjectUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    status: str | None = None
    pinned: bool | None = None


class SessionUpdateIn(BaseModel):
    title: str | None = Field(default=None, max_length=60)
    pinned: bool | None = None


class SessionRewindIn(BaseModel):
    keep_count: int = Field(ge=0)


class ProjectTransferIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)


class ProjectMemberIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)
    role: str = "member"


class WebSettingsIn(BaseModel):
    enabled: bool = False
    provider: str = "duckduckgo"
    base_url: str = ""
    api_key: str | None = None
    use_jina_reader: bool = False
    jina_api_key: str | None = None
    max_results: int = Field(default=5, ge=1, le=10)
    timeout: int = Field(default=20, ge=5, le=60)


class WebTestIn(BaseModel):
    query: str = Field(default="DeepSeek", min_length=1)


class TeamRunIn(BaseModel):
    text: str = Field(min_length=1)
    supervisor_id: str | None = None
    specialist_ids: list[str] = Field(min_length=2, max_length=6)
    budget_tokens: int = Field(default=100000, ge=1000, le=500000)
    max_parallel: int = Field(default=2, ge=1, le=6)
    task_specs: list[dict[str, Any]] | None = None
    session_id: str | None = None


class TeamConfirmIn(BaseModel):
    answer: str = ""


class RouteIn(BaseModel):
    text: str = Field(min_length=1)
    mentions: list[str] = []
    team_enabled: bool = True


class ProjectTeamIn(BaseModel):
    employee_ids: list[str] = []
    capabilities: dict[str, str] = {}  # employee_id -> 能力描述（可选，用于主智能体判断何时调用）


class SkillIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = ""
    instruction: str = Field(min_length=1)
    scope: str = "custom"
    execution_type: str = "instruction"
    execution_code: str = ""


class SkillUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = None
    instruction: str | None = None
    execution_type: str | None = None
    execution_code: str | None = None


class SkillRollbackIn(BaseModel):
    revision_id: str = Field(min_length=1)


class SkillTestIn(BaseModel):
    input: str = ""


class SkillDepsIn(BaseModel):
    depends_on: list[str] = Field(default_factory=list)


class SkillOverrideIn(BaseModel):
    user_id: str = Field(min_length=1)
    enabled: bool | None = None
    instruction: str | None = None


class SkillPublishIn(BaseModel):
    category: str = "通用"


class SkillInstallIn(BaseModel):
    market_id: str = Field(min_length=1)


class SkillGenerateIn(BaseModel):
    source_text: str = Field(min_length=1)


class AuthUserCreateIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str = Field(min_length=8, max_length=256)
    role: Literal["admin", "member"] = "member"
    display_name: str = Field(default="", max_length=120)
    email: str = Field(default="", max_length=200)
    mobile: str = Field(default="", max_length=40)
    title: str = Field(default="", max_length=120)
    department_id: str = Field(default="", max_length=64)
    department_ids: list[str] = Field(default_factory=list)


class AuthUserUpdateIn(BaseModel):
    role: Literal["admin", "member"] | None = None
    status: Literal["active", "disabled"] | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)
    display_name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=200)
    mobile: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, max_length=120)


class UserDepartmentItemIn(BaseModel):
    dept_id: str = Field(min_length=1, max_length=64)
    is_primary: bool = False
    position: str = Field(default="", max_length=120)


class UserDepartmentsIn(BaseModel):
    items: list[UserDepartmentItemIn] = Field(default_factory=list)


class DepartmentMemberIn(BaseModel):
    username: str = Field(default="", max_length=64)
    user_id: str = Field(default="", max_length=64)
    is_primary: bool = False
    position: str = Field(default="", max_length=120)


class TenantCreateIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=120)
    plan: str = Field(default="standard", max_length=32)
    data_plane: Literal["shared", "dedicated"] = "shared"
    note: str = Field(default="", max_length=500)
    admin_username: str = Field(
        default="admin", min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$",
    )
    admin_password: str = Field(min_length=8, max_length=256)


class TenantAdminIn(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str = Field(min_length=8, max_length=256)


class DepartmentIn(BaseModel):
    dept_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    parent_id: str = Field(default="", max_length=64)
    sort_order: int = 0
    external_id: str = Field(default="", max_length=120)
    manager_user_id: str | None = Field(default=None, max_length=64)
    manager_username: str | None = Field(default=None, max_length=64)


class DepartmentUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    parent_id: str | None = Field(default=None, max_length=64)
    sort_order: int | None = None
    status: Literal["active", "disabled"] | None = None
    external_id: str | None = Field(default=None, max_length=120)
    manager_user_id: str | None = Field(default=None, max_length=64)
    manager_username: str | None = Field(default=None, max_length=64)


class DepartmentImportIn(BaseModel):
    departments: list[dict[str, Any]] = Field(default_factory=list)
    members: list[dict[str, Any]] = Field(default_factory=list)
    csv: str | None = None
    dry_run: bool = False


class DepartmentAssignIn(BaseModel):
    department_id: str = Field(default="", max_length=64)


class RoleCreateIn(BaseModel):
    role_id: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    data_scope: Literal[
        "all", "company", "dept_and_children", "dept_only", "self"
    ] = "company"
    permissions: list[str] = Field(default_factory=list)


class RoleUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    data_scope: Literal[
        "all", "company", "dept_and_children", "dept_only", "self"
    ] | None = None
    permissions: list[str] | None = None


class UserRoleItemIn(BaseModel):
    role_id: str = Field(min_length=1, max_length=40)
    scope_type: Literal["company", "department"] = "company"
    scope_id: str = Field(default="", max_length=64)


class UserRolesIn(BaseModel):
    items: list[UserRoleItemIn] = Field(default_factory=list)


class ImportUserItem(BaseModel):
    username: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str | None = Field(default=None, max_length=256)
    role: Literal["admin", "member"] = "member"
    display_name: str = Field(default="", max_length=120)
    email: str = Field(default="", max_length=200)
    mobile: str = Field(default="", max_length=40)
    title: str = Field(default="", max_length=120)
    department_ids: list[str] = Field(default_factory=list)
    primary_department_id: str = Field(default="", max_length=64)
    position: str = Field(default="", max_length=120)


class UserImportIn(BaseModel):
    departments: list[dict[str, Any]] = Field(default_factory=list)
    users: list[ImportUserItem] = Field(default_factory=list)
    dry_run: bool = False


class SandboxRunIn(BaseModel):
    code: str = Field(min_length=1)
    timeout_seconds: int = Field(default=10, ge=1, le=30)


class ModelProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    template_id: str = Field(default="custom", min_length=1, max_length=64)
    base_url: str = Field(min_length=1, max_length=1024)
    api_key: str | None = Field(default=None, max_length=4096)
    models: list[str] = Field(default_factory=list)
    default_model: str | None = Field(default=None, max_length=255)
    protocol: str = Field(default="openai_compatible", max_length=64)
    enabled: bool = True


class ModelProviderUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=128)
    base_url: str | None = Field(default=None, max_length=1024)
    api_key: str | None = Field(default=None, max_length=4096)
    models: list[str] | None = None
    default_model: str | None = Field(default=None, max_length=255)
    enabled: bool | None = None


class ModelDefaultIn(BaseModel):
    model: str | None = Field(default=None, max_length=255)


class ModelDiscoverIn(BaseModel):
    base_url: str | None = Field(default=None, max_length=1024)
    api_key: str | None = Field(default=None, max_length=4096)
    provider_id: str | None = Field(default=None, max_length=64)


class ScheduleIn(BaseModel):
    """定时任务创建入参（docs/39）。"""

    name: str = Field(description="任务名称")
    project_id: str = Field(description="所属项目")
    prompt: str = Field(description="每次执行发送的提示词")
    cron: str = Field(description="5 字段 cron：分 时 日 月 周")
    timezone: str = Field(default="Asia/Shanghai")
    employee_id: str | None = Field(default=None, description="为空用项目默认智能体")
    enabled: bool = True
    target_channel: str | None = Field(
        default=None, description="推送目标渠道（如 wecom/feishu）；与 target_chat_id 成对"
    )
    target_chat_id: str | None = Field(default=None, description="推送目标会话 ID")
    target_account_id: str | None = Field(
        default=None, description="多实例账号 ID；为空用旧单实例"
    )


class SchedulePatch(BaseModel):
    """定时任务部分更新入参（未传字段保持原值）。"""

    name: str | None = None
    prompt: str | None = None
    cron: str | None = None
    timezone: str | None = None
    employee_id: str | None = None
    enabled: bool | None = None
    target_channel: str | None = None
    target_chat_id: str | None = None
    target_account_id: str | None = None


# -------------------------------------------------------------------- routes
def build_console_kernel_routes(app: FastAPI) -> None:
    """在 kernel 组件挂载控制台员工/知识/license/模型状态 API。"""
    from cangqing_product.runtime.services.auth import validate_auth_config

    validate_auth_config()
    _install_tenant_middleware(app)
    from cangqing_product.runtime.services.governance_routes import (
        register_governance_routes,
    )

    register_governance_routes(
        app, db_factory=_db, require_admin=_require_admin, record_admin=_record_admin,
    )
    from cangqing_product.runtime.services.project_change_routes import (
        register_project_change_routes,
    )

    register_project_change_routes(
        app, db_factory=_db, actor_role=_actor_role,
        project_role=_project_role,
        require_writer=_require_active_project_writer,
        record_admin=_record_admin,
    )

    def _active_lock_map(db) -> dict[str, Any]:
        """当前租户仍在锁定中的账号 → 最晚解除时间。"""
        try:
            rows = db.query(
                "SELECT username, MAX(locked_until) FROM auth_account_lock "
                "WHERE tenant_id = ? AND locked_until > ? GROUP BY username",
                (db.tenant_id, datetime.now(timezone.utc).isoformat()),
            )
        except Exception:  # noqa: BLE001 - 未迁移时按未锁定展示
            return {}
        return {str(row[0]): _utc_iso(row[1]) for row in rows if row[0]}

    def _directory_users(db) -> list[dict[str, Any]]:
        """统一目录：环境账号 + 数据库账号（含 user_id 与多部门）。"""
        from cangqing_product.runtime.services.auth import directory_users

        items = directory_users(db.tenant_id, db=db)
        locks = _active_lock_map(db)
        for item in items:
            item["locked_until"] = locks.get(item["username"])
            item["created_at"] = _utc_iso(item.get("created_at"))
            item["updated_at"] = _utc_iso(item.get("updated_at"))
        return items

    def _active_admin_count(db) -> int:
        return sum(
            1 for item in _directory_users(db)
            if item.get("role") == "admin" and item.get("status") == "active"
        )

    def _is_environment_user(db, username: str) -> bool:
        return any(
            item["username"] == username and item.get("source") == "environment"
            for item in _directory_users(db)
        )

    def _org_error(exc: ValueError, *, status: int = 409) -> HTTPException:
        message = str(exc)
        if "不存在" in message:
            return HTTPException(404, message)
        if "停用" in message:
            return HTTPException(409, message)
        return HTTPException(status, message)

    def _rbac_error(exc: ValueError) -> HTTPException:
        message = str(exc)
        if "不存在" in message:
            return HTTPException(404, message)
        if "已存在" in message or "冲突" in message:
            return HTTPException(409, message)
        return HTTPException(400, message)

    @app.get("/auth/users")
    async def list_auth_users(
        request: Request,
        department_id: str | None = None,
        include_children: bool = True,
        keyword: str | None = None,
    ) -> dict[str, Any]:
        # 项目成员选择器也需要账号建议；仅返回非敏感目录字段，写操作仍限管理员。
        actor, _role, authz = _actor_authz(request)
        _sync_app_user(actor)
        db = _db(request)
        items = _directory_users(db)
        if (
            authz is not None
            and authz.can("admin.access")
            and not authz.can("user.manage", require_company=True)
            and not authz.can("system.manage", require_company=True)
        ):
            # 部门管理员按授权部门（含子部门）收敛数据范围，始终保留自己。
            scope = authz.scope_for("org.member.manage")
            if scope is not None:
                allowed = set(scope)
                items = [
                    item for item in items
                    if item["username"] == actor or any(
                        str(dep.get("dept_id")) in allowed
                        for dep in (item.get("departments") or [])
                    )
                ]
        if department_id:
            from cangqing_product.runtime.storage.org import list_departments

            depts = list_departments(db.tenant_id)
            children: dict[str, list[str]] = {}
            for item in depts:
                children.setdefault(str(item.get("parent_id") or ""), []).append(
                    str(item["dept_id"])
                )
            target = {department_id}
            if include_children:
                stack = [department_id]
                while stack:
                    current = stack.pop()
                    for child in children.get(current, []):
                        if child not in target:
                            target.add(child)
                            stack.append(child)
            items = [
                item for item in items
                if any(
                    str(dep.get("dept_id")) in target
                    for dep in (item.get("departments") or [])
                )
            ]
        needle = str(keyword or "").strip().lower()
        if needle:
            items = [
                item for item in items
                if any(
                    needle in str(item.get(key) or "").lower()
                    for key in ("username", "display_name", "email", "mobile", "title")
                )
            ]
        return {"items": items, "total": len(items)}

    @app.post("/auth/users")
    async def create_auth_user(request: Request, body: AuthUserCreateIn) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        db = _db(request)
        username = body.username.strip()
        from cangqing_product.runtime.services.auth import (
            _load_users,
            hash_password,
            resolve_directory_user,
        )
        from cangqing_product.runtime.storage.org import (
            new_user_id,
            set_user_departments,
        )

        if username in _load_users():
            raise HTTPException(409, "该用户名由环境变量账号保留，请换一个用户名")
        dept_ids: list[str] = []
        for raw in [body.department_id, *body.department_ids]:
            value = str(raw or "").strip()
            if value and value not in dept_ids:
                dept_ids.append(value)
        primary = body.department_id.strip() or (dept_ids[0] if dept_ids else "")
        dept_items = [
            {"dept_id": dept_id, "is_primary": dept_id == primary, "position": ""}
            for dept_id in dept_ids
        ]
        user_id = new_user_id()
        display_name = body.display_name.strip() or username
        now = datetime.now(timezone.utc).isoformat()
        try:
            db.execute(
                "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
                "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
                "VALUES (?,?,?,?, 'active', ?,?,?,?,?,?,?,?)",
                (
                    db.tenant_id, username, hash_password(body.password), body.role,
                    now, now, user_id, display_name, body.email.strip(),
                    body.mobile.strip(), body.title.strip(), "local",
                ),
            )
        except Exception as exc:  # noqa: BLE001 - 唯一冲突/未迁移统一为可读错误
            logger.exception("创建控制台用户失败: tenant=%s user=%s", db.tenant_id, username)
            if "UNIQUE" in str(exc).upper() or "duplicate" in str(exc).lower():
                raise HTTPException(409, "用户已存在") from exc
            raise HTTPException(503, "用户目录不可用，请确认已执行 migration 038/053") from exc
        if dept_items:
            try:
                set_user_departments(
                    db.tenant_id, user_id, dept_items, username=username, db=db,
                )
            except ValueError as exc:
                db.execute(
                    "DELETE FROM auth_user WHERE tenant_id = ? AND username = ?",
                    (db.tenant_id, username),
                )
                raise _org_error(exc, status=400) from exc
        view = resolve_directory_user(db.tenant_id, username, db=db) or {}
        _record_admin(
            db, request, action="auth_user_create", target=username,
            detail={
                "role": body.role, "status": "active", "source": "database",
                "user_id": user_id, "departments": dept_ids,
            }, actor=actor,
        )
        payload = {
            "user_id": user_id, "username": username, "display_name": display_name,
            "role": body.role, "status": "active", "source": "database",
        }
        for key in ("departments", "department_id", "department_name", "email", "mobile", "title"):
            if key in view:
                payload[key] = view[key]
        return {"detail": "ok", "user": payload}

    @app.patch("/auth/users/{username}")
    async def update_auth_user(
        request: Request, username: str, body: AuthUserUpdateIn,
    ) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        db = _db(request)
        from cangqing_product.runtime.services.auth import (
            hash_password,
            resolve_directory_user,
            revoke_user_sessions,
        )

        try:
            rows = db.query(
                "SELECT role, status FROM auth_user WHERE tenant_id = ? AND username = ?",
                (db.tenant_id, username),
            )
        except Exception as exc:  # noqa: BLE001 - 未迁移/库不可用
            raise HTTPException(503, "用户目录不可用，请确认已执行 migration 038") from exc
        if not rows:
            if _is_environment_user(db, username):
                raise HTTPException(409, "环境变量账号请通过 CQ_AUTH_USERS 管理")
            raise HTTPException(404, "用户不存在")
        current_role, current_status = str(rows[0][0]), str(rows[0][1])
        next_role = body.role or current_role
        next_status = body.status or current_status
        removes_admin = (
            current_role == "admin" and current_status == "active"
            and (next_role != "admin" or next_status != "active")
        )
        if removes_admin and _active_admin_count(db) <= 1:
            raise HTTPException(409, "至少保留一个可用管理员")
        now = datetime.now(timezone.utc).isoformat()
        fields = ["role = ?", "status = ?", "updated_at = ?"]
        params: list[Any] = [next_role, next_status, now]
        if body.password is not None:
            fields.append("password_hash = ?")
            params.append(hash_password(body.password))
        for key, value in (
            ("display_name", body.display_name),
            ("email", body.email),
            ("mobile", body.mobile),
            ("title", body.title),
        ):
            if value is not None:
                fields.append(f"{key} = ?")
                params.append(value.strip())
        params.extend([db.tenant_id, username])
        try:
            db.execute(
                f"UPDATE auth_user SET {', '.join(fields)} "
                "WHERE tenant_id = ? AND username = ?",
                tuple(params),
            )
        except Exception as exc:  # noqa: BLE001 - 数据库错误不能返回假成功
            raise HTTPException(503, "用户目录暂不可用") from exc
        revoked = 0
        if body.password is not None or next_status != "active":
            # 重置密码/停用账号后旧会话立即失效；失败不阻断主流程（停用仍每请求校验）。
            try:
                revoked = revoke_user_sessions(
                    tenant_id=db.tenant_id, username=username,
                    revoked_by=actor, reason="password_reset" if body.password else "disabled",
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("吊销用户会话失败: tenant=%s user=%s err=%s",
                               db.tenant_id, username, type(exc).__name__)
        _record_admin(
            db, request, action="auth_user_update", target=username,
            detail={"role": next_role, "status": next_status,
                    "password_reset": body.password is not None, "revoked_sessions": revoked},
            actor=actor,
        )
        view = resolve_directory_user(db.tenant_id, username, db=db) or {}
        payload: dict[str, Any] = {
            "username": username, "role": next_role, "status": next_status,
            "source": "database", "updated_at": now,
        }
        for key in (
            "user_id", "display_name", "email", "mobile", "title",
            "departments", "department_id", "department_name",
        ):
            if key in view:
                payload[key] = view[key]
        return {"detail": "ok", "user": payload}

    @app.post("/auth/users/{username}/unlock-login")
    async def unlock_auth_user_login(request: Request, username: str) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        db = _db(request)
        from cangqing_product.runtime.services.auth import clear_login_failures

        try:
            deleted = clear_login_failures(
                db, tenant_id=db.tenant_id, username=username,
            )
        except Exception as exc:  # noqa: BLE001 - 未迁移/库不可用
            raise HTTPException(503, "登录限制记录不可用，请确认已执行 migration 042") from exc
        _record_admin(
            db, request, action="auth_login_unlock", target=username,
            detail={"deleted_attempts": deleted, "scope": "account_all_sources"},
            actor=actor,
        )
        return {"detail": "ok", "deleted_attempts": deleted}

    @app.delete("/auth/users/{username}/sessions")
    async def force_logout_auth_user(request: Request, username: str) -> dict[str, Any]:
        """管理员强制下线：吊销该账号全部会话，不解锁失败计数。"""
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        db = _db(request)
        from cangqing_product.runtime.services.auth import revoke_user_sessions

        revoked = revoke_user_sessions(
            tenant_id=db.tenant_id, username=username,
            revoked_by=actor, reason="admin_force",
        )
        _record_admin(
            db, request, action="auth_force_logout", target=username,
            detail={"revoked_sessions": revoked}, actor=actor,
        )
        return {"detail": "ok", "revoked": revoked}

    @app.delete("/auth/users/{username}")
    async def delete_auth_user(request: Request, username: str) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        db = _db(request)
        try:
            rows = db.query(
                "SELECT role, status FROM auth_user WHERE tenant_id = ? AND username = ?",
                (db.tenant_id, username),
            )
        except Exception as exc:  # noqa: BLE001 - 未迁移/库不可用
            raise HTTPException(503, "用户目录不可用，请确认已执行 migration 038") from exc
        if not rows:
            if _is_environment_user(db, username):
                raise HTTPException(409, "环境变量账号请通过 CQ_AUTH_USERS 删除")
            raise HTTPException(404, "用户不存在")
        if str(rows[0][0]) == "admin" and str(rows[0][1]) == "active":
            if _active_admin_count(db) <= 1:
                raise HTTPException(409, "至少保留一个可用管理员")
        from cangqing_product.runtime.storage.org import ensure_auth_user_id

        user_id = ensure_auth_user_id(db, db.tenant_id, username)
        with db.transaction():
            db.execute(
                "DELETE FROM auth_user WHERE tenant_id = ? AND username = ?",
                (db.tenant_id, username),
            )
            # 避免同名账号以后重建时继承已删除用户的失败计数。
            db.execute(
                "DELETE FROM auth_login_attempt WHERE tenant_id = ? AND username = ?",
                (db.tenant_id, username),
            )
            if user_id:
                try:
                    db.execute(
                        "DELETE FROM user_department "
                        "WHERE tenant_id = ? AND user_id = ?",
                        (db.tenant_id, user_id),
                    )
                    db.execute(
                        "UPDATE department SET manager_user_id = '', updated_at = ? "
                        "WHERE tenant_id = ? AND manager_user_id = ?",
                        (datetime.now(timezone.utc).isoformat(), db.tenant_id, user_id),
                    )
                except Exception:  # noqa: BLE001 - 未迁移 053 时忽略组织清理
                    logger.debug("清理用户部门关系失败: user=%s", username, exc_info=True)
        revoked = 0
        try:
            from cangqing_product.runtime.services.auth import (
                release_account_lock,
                revoke_user_sessions,
            )

            revoked = revoke_user_sessions(
                tenant_id=db.tenant_id, username=username,
                revoked_by=actor, reason="user_deleted",
            )
            release_account_lock(db, tenant_id=db.tenant_id, username=username)
        except Exception as exc:  # noqa: BLE001 - 账号已删除，会话残留由每请求校验兜底
            logger.warning("删除用户后清理会话/锁定失败: tenant=%s user=%s err=%s",
                           db.tenant_id, username, type(exc).__name__)
        _record_admin(
            db, request, action="auth_user_delete", target=username,
            detail={"source": "database", "revoked_sessions": revoked}, actor=actor,
        )
        return {"detail": "ok"}

    @app.get("/tenants")
    async def list_tenants_api(request: Request) -> dict[str, Any]:
        _require_platform_admin(request)
        from cangqing_product.runtime.storage.tenancy import list_tenants

        items = [_tenant_public(item) for item in list_tenants()]
        return {"items": items, "total": len(items)}

    @app.post("/tenants")
    async def create_tenant_api(request: Request, body: TenantCreateIn) -> dict[str, Any]:
        actor = _require_platform_admin(request)
        from cangqing_product.runtime.services.auth import hash_password
        from cangqing_product.runtime.storage.tenancy import provision, upsert_admin

        try:
            tenant = provision(
                body.tenant_id, body.name, plan=body.plan,
                data_plane=body.data_plane, note=body.note,
            )
            upsert_admin(body.tenant_id, body.admin_username, hash_password(body.admin_password))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 未迁移/库不可用
            logger.exception("租户开通失败: %s", body.tenant_id)
            raise HTTPException(503, "租户注册表不可用，请确认已执行 migration 043") from exc
        _record_admin(
            db=_db(request), request=request, action="tenant_create", target=body.tenant_id,
            detail={"plan": body.plan, "data_plane": body.data_plane,
                    "admin": body.admin_username}, actor=actor,
        )
        return {"detail": "ok", "tenant": _tenant_public(tenant)}

    @app.post("/tenants/{tenant_id}/suspend")
    async def suspend_tenant_api(request: Request, tenant_id: str) -> dict[str, Any]:
        actor = _require_platform_admin(request)
        return _tenant_transition(request, tenant_id, "suspend", actor)

    @app.post("/tenants/{tenant_id}/resume")
    async def resume_tenant_api(request: Request, tenant_id: str) -> dict[str, Any]:
        actor = _require_platform_admin(request)
        return _tenant_transition(request, tenant_id, "resume", actor)

    @app.delete("/tenants/{tenant_id}")
    async def delete_tenant_api(request: Request, tenant_id: str) -> dict[str, Any]:
        actor = _require_platform_admin(request)
        return _tenant_transition(request, tenant_id, "delete", actor)

    @app.post("/tenants/{tenant_id}/admin")
    async def handover_tenant_admin(
        request: Request, tenant_id: str, body: TenantAdminIn,
    ) -> dict[str, Any]:
        """管理员移交：在目标租户内创建/重置管理员账号，并吊销该租户全部会话。"""
        actor = _require_platform_admin(request)
        from cangqing_product.runtime.services.auth import hash_password, revoke_tenant_sessions
        from cangqing_product.runtime.storage.tenancy import (
            demote_other_admins,
            get_tenant,
            upsert_admin,
        )

        if get_tenant(tenant_id) is None:
            raise HTTPException(404, "租户不存在")
        try:
            upsert_admin(tenant_id, body.username, hash_password(body.password))
            demoted = demote_other_admins(tenant_id, body.username)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(503, "用户目录不可用") from exc
        revoked = revoke_tenant_sessions(
            tenant_id, revoked_by=actor, reason="admin_handover",
        )
        _record_admin(
            db=_db(request), request=request, action="tenant_admin_handover",
            target=tenant_id,
            detail={"admin": body.username, "revoked_sessions": revoked,
                    "demoted_admins": demoted},
            actor=actor,
        )
        return {"detail": "ok", "admin": body.username, "revoked": revoked}

    # ------------------------------------------------------------- 组织/部门
    def _enrich_departments(
        items: list[dict[str, Any]], db,
    ) -> list[dict[str, Any]]:
        users = {item["user_id"]: item for item in _directory_users(db)}
        out: list[dict[str, Any]] = []
        for item in items:
            data = dict(item)
            manager_id = str(data.get("manager_user_id") or "")
            manager = users.get(manager_id)
            data["manager_username"] = manager["username"] if manager else ""
            data["manager_display_name"] = (
                (manager.get("display_name") or manager["username"]) if manager else ""
            )
            out.append(data)
        return out

    def _resolve_manager(
        db, manager_user_id: str | None, manager_username: str | None,
    ) -> str | None:
        if manager_user_id is None and manager_username is None:
            return None
        ident = (manager_user_id or manager_username or "").strip()
        if not ident:
            return ""
        from cangqing_product.runtime.services.auth import resolve_directory_user

        user = resolve_directory_user(db.tenant_id, ident, db=db)
        if user is None:
            raise HTTPException(404, "负责人不存在或不在当前租户用户目录中")
        return user["user_id"]

    @app.get("/departments")
    async def list_departments_api(request: Request) -> dict[str, Any]:
        actor, _role, authz = _actor_authz(request)
        _sync_app_user(actor)
        from cangqing_product.runtime.storage.org import (
            build_tree,
            list_departments,
            member_counts,
        )

        db = _db(request)
        items = _enrich_departments(list_departments(db.tenant_id), db)
        if (
            authz is not None
            and authz.can("admin.access")
            and not authz.can("org.manage", require_company=True)
            and not authz.can("system.manage", require_company=True)
        ):
            scope = authz.scope_for("org.member.manage")
            if scope == set():
                scope = authz.scope_for("org.manage")
            if scope is not None:
                allowed = set(scope)
                items = [item for item in items if str(item["dept_id"]) in allowed]
        counts = member_counts(db.tenant_id)
        for item in items:
            item["member_count"] = counts.get(item["dept_id"], 0)
        return {"items": build_tree(items), "flat": items, "total": len(items)}

    @app.post("/departments")
    async def create_department_api(request: Request, body: DepartmentIn) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "org.manage", require_company=True,
        )
        from cangqing_product.runtime.storage.org import create_department

        db = _db(request)
        manager_user_id = _resolve_manager(
            db, body.manager_user_id, body.manager_username,
        ) or ""
        try:
            item = create_department(
                db.tenant_id, body.dept_id, body.name,
                parent_id=body.parent_id, sort_order=body.sort_order,
                external_id=body.external_id, manager_user_id=manager_user_id,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        _record_admin(
            db=db, request=request, action="department_create", target=body.dept_id,
            detail={
                "name": body.name, "parent_id": body.parent_id,
                "manager_user_id": manager_user_id,
            }, actor=actor,
        )
        return {"detail": "ok", "department": _enrich_departments([item], db)[0]}

    @app.patch("/departments/{dept_id}")
    async def update_department_api(
        request: Request, dept_id: str, body: DepartmentUpdateIn,
    ) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "org.manage", require_company=True,
        )
        from cangqing_product.runtime.storage.org import update_department

        db = _db(request)
        manager_user_id = _resolve_manager(
            db, body.manager_user_id, body.manager_username,
        )
        try:
            item = update_department(
                db.tenant_id, dept_id, name=body.name, parent_id=body.parent_id,
                sort_order=body.sort_order, status=body.status,
                external_id=body.external_id, manager_user_id=manager_user_id,
            )
        except ValueError as exc:
            message = str(exc)
            raise HTTPException(404 if "不存在" in message else 409, message) from exc
        _record_admin(
            db=db, request=request, action="department_update", target=dept_id,
            detail={
                "name": item["name"], "parent_id": item["parent_id"],
                "status": item["status"], "sort_order": item["sort_order"],
                "manager_user_id": item.get("manager_user_id", ""),
            },
            actor=actor,
        )
        return {"detail": "ok", "department": _enrich_departments([item], db)[0]}

    @app.delete("/departments/{dept_id}")
    async def delete_department_api(request: Request, dept_id: str) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "org.manage", require_company=True,
        )
        from cangqing_product.runtime.storage.org import delete_department

        db = _db(request)
        try:
            delete_department(db.tenant_id, dept_id)
        except ValueError as exc:
            message = str(exc)
            raise HTTPException(404 if message == "部门不存在" else 409, message) from exc
        _record_admin(
            db=db, request=request, action="department_delete", target=dept_id,
            detail={}, actor=actor,
        )
        return {"detail": "ok"}

    @app.post("/departments/import")
    async def import_departments_api(
        request: Request, body: DepartmentImportIn,
    ) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "org.manage", require_company=True,
        )
        from cangqing_product.runtime.storage.org import (
            import_org,
            parse_csv_departments,
        )

        db = _db(request)
        departments = list(body.departments)
        if body.csv and body.csv.strip():
            try:
                departments.extend(parse_csv_departments(body.csv))
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        try:
            result = import_org(
                db.tenant_id, departments, body.members, dry_run=body.dry_run,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if result["errors"]:
            raise HTTPException(400, "；".join(result["errors"][:10]))
        if not body.dry_run:
            _record_admin(
                db=db, request=request, action="department_import", target="organization",
                detail={
                    "created": result["departments"]["created"],
                    "updated": result["departments"]["updated"],
                    "members": result["members"],
                },
                actor=actor,
            )
        return {"detail": "ok", **result}

    @app.post("/auth/users/{username}/department")
    async def assign_department_api(
        request: Request, username: str, body: DepartmentAssignIn,
    ) -> dict[str, Any]:
        actor, authz = _require_permission(request, "org.member.manage")
        from cangqing_product.runtime.services.auth import resolve_directory_user
        from cangqing_product.runtime.storage.org import assign_member

        db = _db(request)
        if authz is not None:
            scope = authz.scope_for("org.member.manage")
            if scope is not None:
                allowed = set(scope)
                target = resolve_directory_user(db.tenant_id, username, db=db)
                if target is None:
                    raise HTTPException(404, "用户不存在或不在当前租户用户目录中")
                existing = {
                    str(dep["dept_id"]) for dep in (target.get("departments") or [])
                }
                if existing and not existing.issubset(allowed):
                    raise HTTPException(403, "该用户属于管理范围外的部门，请联系租户管理员")
                if body.department_id and body.department_id not in allowed:
                    raise HTTPException(403, "无权管理目标部门")
        try:
            assign_member(db.tenant_id, username, body.department_id)
        except ValueError as exc:
            message = str(exc)
            raise HTTPException(404 if "不存在" in message else 409, message) from exc
        _record_admin(
            db=db, request=request, action="auth_user_department", target=username,
            detail={"department_id": body.department_id}, actor=actor,
        )
        return {"detail": "ok", "username": username, "department_id": body.department_id}

    @app.put("/auth/users/{username}/departments")
    async def set_user_departments_api(
        request: Request, username: str, body: UserDepartmentsIn,
    ) -> dict[str, Any]:
        """整量设置用户部门归属（多部门 + 主部门 + 岗位）。"""
        actor, authz = _require_permission(request, "org.member.manage")
        from cangqing_product.runtime.services.auth import resolve_directory_user
        from cangqing_product.runtime.storage.org import set_user_departments

        db = _db(request)
        user = resolve_directory_user(db.tenant_id, username, db=db)
        if user is None:
            raise HTTPException(404, "用户不存在")
        if authz is not None:
            scope = authz.scope_for("org.member.manage")
            if scope is not None:
                allowed = set(scope)
                requested = {str(item.dept_id) for item in body.items}
                if not requested.issubset(allowed):
                    raise HTTPException(403, "无权管理目标部门")
                existing = {
                    str(dep["dept_id"]) for dep in (user.get("departments") or [])
                }
                if existing and not existing.issubset(allowed):
                    raise HTTPException(403, "该用户属于管理范围外的部门，请联系租户管理员")
        try:
            departments = set_user_departments(
                db.tenant_id, user["user_id"],
                [item.model_dump() for item in body.items],
                username=user["username"], db=db,
            )
        except ValueError as exc:
            raise _org_error(exc, status=400) from exc
        primary = next(
            (item["dept_id"] for item in departments if item["is_primary"]), ""
        )
        _record_admin(
            db, request, action="auth_user_departments", target=user["username"],
            detail={
                "user_id": user["user_id"],
                "departments": [item["dept_id"] for item in departments],
                "primary": primary,
            },
            actor=actor,
        )
        return {
            "detail": "ok",
            "user_id": user["user_id"],
            "username": user["username"],
            "departments": departments,
            "department_id": primary,
        }

    @app.get("/departments/{dept_id}/members")
    async def list_department_members_api(
        request: Request, dept_id: str, include_children: bool = False,
    ) -> dict[str, Any]:
        """部门成员明细（可含子部门），与环境变量/数据库用户统一解析。"""
        actor, _role, authz = _actor_authz(request)
        _sync_app_user(actor)
        from cangqing_product.runtime.storage.org import list_department_members

        db = _db(request)
        if (
            authz is not None
            and authz.can("admin.access")
            and not authz.can("org.manage", require_company=True)
            and not authz.can("system.manage", require_company=True)
        ):
            scope = authz.scope_for("org.member.manage")
            if scope == set():
                scope = authz.scope_for("org.manage")
            if scope is not None and dept_id not in scope:
                raise HTTPException(403, "无权查看该部门成员")
        try:
            members = list_department_members(
                db.tenant_id, dept_id, include_children=include_children,
            )
        except ValueError as exc:
            raise _org_error(exc) from exc
        return {"items": members, "total": len(members)}

    @app.post("/departments/{dept_id}/members")
    async def add_department_member_api(
        request: Request, dept_id: str, body: DepartmentMemberIn,
    ) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "org.member.manage", dept_id=dept_id,
        )
        from cangqing_product.runtime.storage.org import add_department_member

        ident = (body.user_id or body.username or "").strip()
        if not ident:
            raise HTTPException(422, "请提供 user_id 或 username")
        db = _db(request)
        try:
            member = add_department_member(
                db.tenant_id, dept_id, ident,
                is_primary=body.is_primary, position=body.position,
            )
        except ValueError as exc:
            raise _org_error(exc) from exc
        _record_admin(
            db, request, action="department_member_add",
            target=f"{dept_id}:{member['user_id']}",
            detail={
                "username": member["username"],
                "is_primary": member["is_primary"],
                "position": member["position"],
            },
            actor=actor,
        )
        return {"detail": "ok", "member": member}

    @app.delete("/departments/{dept_id}/members/{identifier}")
    async def remove_department_member_api(
        request: Request, dept_id: str, identifier: str,
    ) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "org.member.manage", dept_id=dept_id,
        )
        from cangqing_product.runtime.storage.org import remove_department_member

        db = _db(request)
        try:
            remove_department_member(db.tenant_id, dept_id, identifier)
        except ValueError as exc:
            raise _org_error(exc) from exc
        _record_admin(
            db, request, action="department_member_remove",
            target=f"{dept_id}:{identifier}", detail={}, actor=actor,
        )
        return {"detail": "ok"}

    # --------------------------------------------------------- 角色与权限（P2）
    @app.get("/authz/permissions")
    async def list_authz_permissions(request: Request) -> dict[str, Any]:
        _require_permission(request, "admin.access")
        from cangqing_product.runtime.auth import rbac

        return {
            "items": rbac.list_permissions(),
            "data_scopes": [
                {"value": key, "label": label}
                for key, label in rbac.DATA_SCOPES.items()
            ],
        }

    @app.get("/authz/roles")
    async def list_authz_roles(request: Request) -> dict[str, Any]:
        _require_permission(request, "admin.access")
        from cangqing_product.runtime.auth import rbac

        db = _db(request)
        return {"items": rbac.list_roles(db.tenant_id, db=db)}

    @app.post("/authz/roles")
    async def create_authz_role(request: Request, body: RoleCreateIn) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        from cangqing_product.runtime.auth import rbac

        db = _db(request)
        try:
            role = rbac.create_role(
                db.tenant_id, body.role_id, body.name,
                description=body.description, data_scope=body.data_scope,
                permissions=body.permissions, db=db,
            )
        except ValueError as exc:
            raise _rbac_error(exc) from exc
        _record_admin(
            db, request, action="role_create", target=role["role_id"],
            detail={
                "name": role["name"], "data_scope": role["data_scope"],
                "permissions": role["permissions"],
            }, actor=actor,
        )
        return {"detail": "ok", "role": role}

    @app.patch("/authz/roles/{role_id}")
    async def update_authz_role(
        request: Request, role_id: str, body: RoleUpdateIn,
    ) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        from cangqing_product.runtime.auth import rbac

        db = _db(request)
        try:
            role = rbac.update_role(
                db.tenant_id, role_id, name=body.name,
                description=body.description, data_scope=body.data_scope,
                permissions=body.permissions, db=db,
            )
        except ValueError as exc:
            raise _rbac_error(exc) from exc
        _record_admin(
            db, request, action="role_update", target=role_id,
            detail={
                "name": role["name"], "data_scope": role["data_scope"],
                "permissions": role["permissions"],
            }, actor=actor,
        )
        return {"detail": "ok", "role": role}

    @app.delete("/authz/roles/{role_id}")
    async def delete_authz_role(request: Request, role_id: str) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        from cangqing_product.runtime.auth import rbac

        db = _db(request)
        try:
            rbac.delete_role(db.tenant_id, role_id, db=db)
        except ValueError as exc:
            raise _rbac_error(exc) from exc
        _record_admin(
            db, request, action="role_delete", target=role_id, detail={}, actor=actor,
        )
        return {"detail": "ok"}

    @app.get("/authz/users/{username}/roles")
    async def get_authz_user_roles(request: Request, username: str) -> dict[str, Any]:
        _require_permission(request, "user.manage", require_company=True)
        from cangqing_product.runtime.auth import rbac

        db = _db(request)
        try:
            return rbac.get_user_roles(db.tenant_id, username, db=db)
        except ValueError as exc:
            raise _rbac_error(exc) from exc

    @app.put("/authz/users/{username}/roles")
    async def set_authz_user_roles(
        request: Request, username: str, body: UserRolesIn,
    ) -> dict[str, Any]:
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        from cangqing_product.runtime.auth import rbac

        db = _db(request)
        before_grants: list[dict[str, Any]] = []
        try:
            before_grants = rbac.get_user_roles(
                db.tenant_id, username, db=db,
            ).get("grants", [])
        except ValueError:
            before_grants = []
        try:
            result = rbac.set_user_roles(
                db.tenant_id, username,
                [item.model_dump() for item in body.items],
                granted_by=actor, db=db,
            )
        except ValueError as exc:
            raise _rbac_error(exc) from exc
        _record_admin(
            db, request, action="auth_user_roles", target=result["username"],
            detail={
                "user_id": result["user_id"],
                "before": [
                    {
                        "role_id": grant["role_id"],
                        "scope_type": grant["scope_type"],
                        "scope_id": grant["scope_id"],
                    }
                    for grant in before_grants
                ],
                "grants": [
                    {
                        "role_id": grant["role_id"],
                        "scope_type": grant["scope_type"],
                        "scope_id": grant["scope_id"],
                    }
                    for grant in result["grants"]
                ],
            },
            actor=actor,
        )
        return result

    @app.get("/authz/users/{username}/overview")
    async def get_authz_user_overview(
        request: Request, username: str,
    ) -> dict[str, Any]:
        """用户详情：资料/部门/角色权限/资源授权/外部身份/权限变更记录（P4）。"""
        _require_permission(request, "user.manage", require_company=True)
        from cangqing_product.runtime.auth import rbac, resource_grants, user_ref
        from cangqing_product.runtime.services.auth import resolve_directory_user

        db = _db(request)
        directory = resolve_directory_user(db.tenant_id, username, db=db)
        if directory is None:
            raise HTTPException(404, "用户不存在")
        canonical = directory["username"]
        user_public = next(
            (item for item in _directory_users(db) if item["username"] == canonical),
            directory,
        )
        legacy_role = (
            directory.get("role") if directory.get("role") in ("admin", "member")
            else "member"
        )
        authz = rbac.get_authz(
            db.tenant_id, canonical, legacy_role=legacy_role, db=db,
        )
        try:
            role_payload = rbac.get_user_roles(db.tenant_id, canonical, db=db)
        except ValueError:
            role_payload = {"grants": []}
        refs = sorted(user_ref.user_ref_set(db.tenant_id, canonical, db=db) | {canonical})
        ph = ",".join("?" * len(refs))
        try:
            channel_rows = db.query(
                "SELECT channel, external_user_id, COALESCE(display_name, ''), "
                "COALESCE(external_union_id, ''), updated_at "
                "FROM channel_identity WHERE tenant_id = ? "
                f"AND user_id IN ({ph}) ORDER BY updated_at DESC",
                (db.tenant_id, *refs),
            )
        except Exception:  # noqa: BLE001 - 未迁移 056 时退回旧列
            channel_rows = [
                (*row[:3], "", row[3]) for row in db.query(
                    "SELECT channel, external_user_id, COALESCE(display_name, ''), "
                    "updated_at FROM channel_identity WHERE tenant_id = ? "
                    f"AND user_id IN ({ph}) ORDER BY updated_at DESC",
                    (db.tenant_id, *refs),
                )
            ]
        sso_rows = db.query(
            "SELECT provider, subject, username, updated_at FROM auth_identity "
            "WHERE tenant_id = ? AND (username = ? OR user_id = ? OR user_id = ?) "
            "ORDER BY updated_at DESC",
            (db.tenant_id, canonical, directory.get("user_id") or "", canonical),
        )
        history: list[dict[str, Any]] = []
        try:
            rows = db.query(
                "SELECT ts, actor, payload FROM audit_event "
                "WHERE tenant_id = ? AND event_type = 'admin_action' "
                "AND (payload LIKE ? OR payload LIKE ?) "
                "ORDER BY ts DESC LIMIT 30",
                (
                    db.tenant_id, f"%{canonical}%",
                    f"%{directory.get('user_id') or canonical}%",
                ),
            )
            for ts, actor, raw_payload in rows:
                payload = _loads(raw_payload)
                history.append({
                    "ts": _utc_iso(ts),
                    "actor": actor,
                    "action": payload.get("action", ""),
                    "target": payload.get("target", ""),
                    "detail": payload.get("detail", {}),
                })
        except Exception:  # noqa: BLE001
            history = []
        return {
            "user": user_public,
            "role_grants": role_payload.get("grants", []),
            "roles": list(authz.roles),
            "permissions": list(authz.permissions),
            "managed_departments": list(authz.managed_departments),
            "resource_grants": resource_grants.list_user_resource_grants(
                db.tenant_id, canonical, db=db,
            ),
            "external_identities": {
                "channel": [
                    {
                        "channel": row[0],
                        "external_user_id": row[1],
                        "display_name": row[2],
                        "external_union_id": row[3],
                        "updated_at": _utc_iso(row[4]),
                    }
                    for row in channel_rows
                ],
                "sso": [
                    {
                        "provider": row[0],
                        "subject": row[1],
                        "username": row[2],
                        "updated_at": _utc_iso(row[3]),
                    }
                    for row in sso_rows
                ],
            },
            "audit_history": history,
        }

    @app.get("/authz/resources/{resource_type}/{resource_id}/grants")
    async def get_resource_grants_api(
        request: Request, resource_type: str, resource_id: str,
    ) -> dict[str, Any]:
        _require_permission(request, "user.manage", require_company=True)
        from cangqing_product.runtime.auth import resource_grants

        db = _db(request)
        try:
            return resource_grants.list_resource_grants(
                db.tenant_id, resource_type, resource_id, db=db,
            )
        except ValueError as exc:
            message = str(exc)
            raise HTTPException(
                404 if "不存在" in message else 400, message
            ) from exc

    @app.post("/auth/users/import")
    async def import_auth_users(
        request: Request, body: UserImportIn,
    ) -> dict[str, Any]:
        """批量导入部门与用户（P4）：先预览校验，通过后创建缺失用户并分配部门。"""
        actor, _authz = _require_permission(
            request, "user.manage", require_company=True,
        )
        from cangqing_product.runtime.services.auth import _load_users, hash_password
        from cangqing_product.runtime.storage.org import (
            import_org,
            list_departments,
            new_user_id,
            set_user_departments,
        )

        db = _db(request)
        errors: list[str] = []
        dept_result = {"created": 0, "updated": 0}
        if body.departments:
            try:
                dept_result = import_org(
                    db.tenant_id, list(body.departments), [], dry_run=True,
                )
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
            errors.extend(dept_result.get("errors", []))
        known_depts = {item["dept_id"] for item in list_departments(db.tenant_id)}
        for item in body.departments:
            dept_id = str((item or {}).get("dept_id") or "").strip()
            if dept_id:
                known_depts.add(dept_id)
        env_users = set(_load_users().keys())
        existing_users = {
            str(row[0]) for row in db.query(
                "SELECT username FROM auth_user WHERE tenant_id = ?",
                (db.tenant_id,),
            )
        }
        plan: list[dict[str, Any]] = []
        skipped = 0
        seen_batch: set[str] = set()
        for index, user in enumerate(body.users, start=1):
            username = user.username.strip()
            if username in env_users:
                errors.append(f"用户 {username} 与环境变量账号冲突")
                continue
            if username in existing_users:
                skipped += 1
                continue
            if username in seen_batch:
                errors.append(f"用户 {username} 在导入批次中重复")
                continue
            seen_batch.add(username)
            if not user.password or len(user.password) < 8:
                errors.append(f"用户 {username} 缺少至少 8 位的初始密码")
                continue
            dept_ids: list[str] = []
            primary = user.primary_department_id.strip()
            if primary and primary not in dept_ids:
                dept_ids.append(primary)
            for raw in [*user.department_ids, primary]:
                dept_id = str(raw or "").strip()
                if dept_id and dept_id not in dept_ids:
                    dept_ids.append(dept_id)
            bad_depts = [dept_id for dept_id in dept_ids if dept_id not in known_depts]
            if bad_depts:
                errors.append(f"用户 {username} 的部门不存在: {','.join(bad_depts)}")
                continue
            if not primary and dept_ids:
                primary = dept_ids[0]
            if primary and primary not in dept_ids:
                dept_ids.insert(0, primary)
            plan.append({
                "username": username,
                "password": user.password,
                "role": user.role,
                "display_name": user.display_name.strip() or username,
                "email": user.email.strip(),
                "mobile": user.mobile.strip(),
                "title": user.title.strip(),
                "position": user.position.strip(),
                "dept_ids": dept_ids,
                "primary": primary,
            })
        result = {
            "dry_run": body.dry_run,
            "errors": errors,
            "departments": dept_result.get("departments", dept_result),
            "users": {"created": len(plan), "skipped": skipped},
            "members": sum(1 for item in plan if item["dept_ids"]),
        }
        if errors:
            raise HTTPException(400, "；".join(errors[:10]))
        if body.dry_run:
            total_depts = sum(
                1 for item in list_departments(db.tenant_id)
            ) + int(dept_result.get("departments", {}).get("created", 0))
            return {"detail": "ok", **result, "total_departments": total_depts}
        if body.departments:
            import_org(db.tenant_id, list(body.departments), [], dry_run=False)
        now = datetime.now(timezone.utc).isoformat()
        created_names: list[str] = []
        for item in plan:
            user_id = new_user_id()
            try:
                db.execute(
                    "INSERT INTO auth_user (tenant_id, username, password_hash, role, "
                    "status, created_at, updated_at, user_id, display_name, email, "
                    "mobile, title, source) VALUES (?,?,?,?, 'active', ?,?,?,?,?,?,?, 'local')",
                    (
                        db.tenant_id, item["username"],
                        hash_password(item["password"]), item["role"],
                        now, now, user_id, item["display_name"], item["email"],
                        item["mobile"], item["title"],
                    ),
                )
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(409, f"创建用户失败: {item['username']}") from exc
            if item["dept_ids"]:
                try:
                    set_user_departments(
                        db.tenant_id, user_id,
                        [
                            {
                                "dept_id": dept_id,
                                "is_primary": dept_id == item["primary"],
                                "position": item["position"],
                            }
                            for dept_id in item["dept_ids"]
                        ],
                        username=item["username"], db=db,
                    )
                except ValueError as exc:
                    raise _org_error(exc, status=400) from exc
            created_names.append(item["username"])
        _record_admin(
            db, request, action="auth_user_import", target="users",
            detail={
                "departments": dept_result.get("departments", dept_result),
                "users_created": len(created_names),
                "users_skipped": skipped,
                "usernames": created_names[:200],
            },
            actor=actor,
        )
        return {"detail": "ok", **result}

    @app.get("/employees")
    async def list_employees(request: Request) -> dict[str, Any]:
        db = _db(request)
        rows = db.query(
            _EMPLOYEE_SQL + " WHERE tenant_id = ? ORDER BY created_at DESC, id",
            (db.tenant_id,),
        )
        return {"items": [_employee_summary(r) for r in rows], "total": len(rows)}

    @app.post("/employees")
    async def create_employee(request: Request, body: EmployeeCreateIn) -> dict[str, Any]:
        """在控制台直接新建智能体：生成最小场景包后复用导入链路。

        这样 license 席位、pack_instance、official 记忆与技能同步都和 zip 导入一致，
        不需要引入第二套员工创建逻辑。
        """
        actor = _require_admin(request)
        db = _db()
        if _get_employee_row(db, body.employee_id) is not None:
            raise HTTPException(400, f"员工已存在: {body.employee_id}")
        capability = body.capability.strip()
        with tempfile.TemporaryDirectory(prefix="cq-console-employee-") as tmp:
            root = Path(tmp)
            (root / "persona").mkdir()
            (root / "persona" / "prompt.md").write_text(body.system_prompt, encoding="utf-8")
            (root / "knowledge" / "library").mkdir(parents=True)
            (root / "knowledge" / "onboarding.md").write_text(
                body.onboarding, encoding="utf-8"
            )
            (root / "skills").mkdir()
            (root / "skills" / "core.md").write_text(
                "# 岗位职责\n\n"
                + (capability or "按用户指令完成本岗位相关工作，产出可直接交付的结果。")
                + "\n",
                encoding="utf-8",
            )
            (root / "factory_test.txt").write_text("web-created\n", encoding="utf-8")
            data = {
                "pack": {
                    "id": body.employee_id,
                    "version": "0.1.0",
                    "industry": body.industry.strip() or "通用",
                    "tiers": ["agent"],
                    "factory_test": "factory_test.txt",
                },
                "persona": {
                    "name": body.name.strip(),
                    "system_prompt_file": "persona/prompt.md",
                    "taboos": [t.strip() for t in body.taboos if t.strip()],
                },
                "knowledge": {
                    "onboarding": "knowledge/onboarding.md",
                    "library": "knowledge/library",
                },
                "skills": [{"id": "core", "instruction_file": "skills/core.md"}],
                "tools": {"allowed": [], "connectors": [], "model_preference": "cloud"},
            }
            instance = _import_pack_or_raise(
                data, db, content_root=root, employee_id=body.employee_id
            )
        if capability:
            db.execute(
                "UPDATE employee SET capability = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ?",
                (
                    capability, datetime.now(timezone.utc).isoformat(), body.employee_id,
                    _tenant_from_request(request),
                ),
            )
        _record_admin(
            db,
            request,
            action="employee_create",
            target=instance.employee_id,
            employee_id=instance.employee_id,
            detail={"name": body.name.strip(), "industry": body.industry.strip() or "通用"},
            actor=actor,
        )
        return _import_result(db, instance.employee_id)

    @app.put("/employees/{employee_id}/prompt")
    async def update_employee_prompt(
        request: Request, employee_id: str, body: EmployeePromptIn
    ) -> dict[str, Any]:
        """修改运行时提示词（official 区），下一轮对话即时生效。"""
        actor = _require_admin(request)
        db = _db()
        row = _get_employee_row(db, employee_id)
        if row is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        from cangqing_product.runtime.kernel.memory import MemoryZones

        zones = MemoryZones(db)
        zones.write(employee_id, "official", "persona.system_prompt", body.system_prompt)
        zones.write(employee_id, "official", "knowledge.onboarding", body.onboarding)
        _record_admin(
            db,
            request,
            action="employee_prompt_update",
            target=employee_id,
            employee_id=employee_id,
            detail={"keys": ["persona.system_prompt", "knowledge.onboarding"]},
            actor=actor,
        )
        return {
            "employee": _employee_summary(row),
            "official": _official_keys(db, employee_id),
        }

    @app.get("/employees/{employee_id}")
    async def get_employee(employee_id: str) -> dict[str, Any]:
        db = _db()
        row = _get_employee_row(db, employee_id)
        if row is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        cfg = _loads(row[5])
        official = _official_keys(db, employee_id)
        return {
            "employee": _employee_summary(row),
            "pack": cfg.get("pack") or {},
            "graph_def": cfg.get("graph_def") or {},
            "official": official,
            "official_keys": sorted(official.keys()),
        }

    @app.get("/employees/{employee_id}/skills")
    async def employee_skills(employee_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillStore

        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, "员工不存在")
        items = SkillStore(db).list(employee_id)
        return {"items": items, "total": len(items)}

    @app.post("/employees/{employee_id}/skills")
    async def employee_skill_create(
        request: Request, employee_id: str, body: SkillIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, "员工不存在")
        try:
            item = SkillStore(db).create(
                employee_id, name=body.name, description=body.description,
                instruction=body.instruction, scope=body.scope, actor=actor,
                execution_type=body.execution_type, execution_code=body.execution_code,
            )
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="skill_create", target=item["id"],
                      employee_id=employee_id, detail={"name": item["name"]}, actor=actor)
        return {"detail": "ok", "skill": item}

    @app.put("/employees/{employee_id}/skills/{skill_id}")
    async def employee_skill_update(
        request: Request, employee_id: str, skill_id: str, body: SkillUpdateIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        db = _db()
        try:
            item = SkillStore(db).update(
                employee_id, skill_id, name=body.name, description=body.description,
                instruction=body.instruction, actor=actor,
                execution_type=body.execution_type, execution_code=body.execution_code,
            )
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="skill_update", target=skill_id,
                      employee_id=employee_id, detail={"name": item["name"]}, actor=actor)
        return {"detail": "ok", "skill": item}

    @app.get("/employees/{employee_id}/skills/{skill_id}/revisions")
    async def employee_skill_revisions(employee_id: str, skill_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillStore

        store = SkillStore(_db())
        if store.get(employee_id, skill_id) is None:
            raise HTTPException(404, "技能不存在")
        return {"items": store.revisions(employee_id, skill_id)}

    @app.post("/employees/{employee_id}/skills/{skill_id}/rollback")
    async def employee_skill_rollback(
        request: Request, employee_id: str, skill_id: str, body: SkillRollbackIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        db = _db()
        try:
            item = SkillStore(db).rollback(
                employee_id, skill_id, body.revision_id, actor=actor
            )
        except SkillError as e:
            raise HTTPException(404, str(e)) from e
        _record_admin(db, request, action="skill_rollback", target=skill_id,
                      employee_id=employee_id,
                      detail={"revision_id": body.revision_id, "version": item["version"]},
                      actor=actor)
        return {"detail": "ok", "skill": item}

    @app.post("/employees/{employee_id}/skills/{skill_id}/test")
    async def employee_skill_test(
        request: Request, employee_id: str, skill_id: str, body: SkillTestIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            result = await SkillStore(_db()).test_skill(employee_id, skill_id, body.input, actor)
        except SkillError as e:
            raise HTTPException(404, str(e)) from e
        _record_admin(_db(), request, action="skill_test", target=skill_id,
                      employee_id=employee_id, detail={"status": result["status"]}, actor=actor)
        return {"detail": "ok", "run": result}

    @app.get("/employees/{employee_id}/skills/{skill_id}/test-runs")
    async def employee_skill_test_runs(employee_id: str, skill_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillStore

        store = SkillStore(_db())
        if store.get(employee_id, skill_id) is None:
            raise HTTPException(404, "技能不存在")
        return {"items": store.test_runs(employee_id, skill_id)}

    @app.post("/employees/{employee_id}/skills/generate")
    async def employee_skill_generate(
        request: Request, employee_id: str, body: SkillGenerateIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillGenerator

        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, "员工不存在")
        try:
            item = await SkillGenerator(db).generate(employee_id, body.source_text, actor)
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(_db(), request, action="skill_generate", target=item["id"],
                      employee_id=employee_id, detail={"status": item["status"]}, actor=actor)
        return {"detail": "ok", "generation": item}

    @app.get("/employees/{employee_id}/skills/generations")
    async def employee_skill_generations(employee_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillGenerator

        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, "员工不存在")
        return {"items": SkillGenerator(db).list(employee_id)}

    @app.post("/employees/{employee_id}/skills/generations/{generation_id}/approve")
    async def employee_skill_generation_approve(
        request: Request, employee_id: str, generation_id: str
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillGenerator

        try:
            item = SkillGenerator(_db()).approve(
                generation_id, actor, employee_id=employee_id
            )
        except SkillError as e:
            raise HTTPException(404, str(e)) from e
        _record_admin(_db(), request, action="skill_generation_approve", target=generation_id,
                      employee_id=employee_id, detail={"skill_id": item["skill_id"]}, actor=actor)
        return {"detail": "ok", "generation": item}

    @app.post("/employees/{employee_id}/skills/generations/{generation_id}/reject")
    async def employee_skill_generation_reject(
        request: Request, employee_id: str, generation_id: str
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillGenerator

        try:
            item = SkillGenerator(_db()).reject(
                generation_id, actor, employee_id=employee_id
            )
        except SkillError as e:
            raise HTTPException(404, str(e)) from e
        _record_admin(_db(), request, action="skill_generation_reject", target=generation_id,
                      employee_id=employee_id, detail={}, actor=actor)
        return {"detail": "ok", "generation": item}

    @app.post("/sandbox/execute")
    async def sandbox_execute(request: Request, body: SandboxRunIn) -> dict[str, Any]:
        """L2 诊断入口：Docker 无网络、只读根、只读脚本、资源配额。"""
        _require_admin(request)
        from cangqing_product.runtime.kernel.sandbox import DockerSandbox

        result = DockerSandbox().run(body.code, body.timeout_seconds)
        return {"result": result.as_dict()}

    @app.get("/skills/market")
    async def skills_market() -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillStore

        return {"items": SkillStore(_db()).market()}

    @app.post("/skills/market/{market_id}/approve")
    async def skills_market_approve(request: Request, market_id: str) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            item = SkillStore(_db()).approve_market(market_id, actor)
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(_db(), request, action="skill_market_approve", target=market_id,
                      employee_id=None, detail={"name": item["name"]}, actor=actor)
        return {"detail": "ok", "market": item}

    @app.post("/skills/market/{market_id}/verify")
    async def skills_market_verify(request: Request, market_id: str) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            item = SkillStore(_db()).verify_market(market_id)
        except SkillError as e:
            raise HTTPException(404, str(e)) from e
        _record_admin(_db(), request, action="skill_market_verify", target=market_id,
                      employee_id=None, detail=item, actor=actor)
        return {"detail": "ok", **item}

    @app.post("/employees/{employee_id}/skills/{skill_id}/publish")
    async def employee_skill_publish(
        request: Request, employee_id: str, skill_id: str, body: SkillPublishIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            item = SkillStore(_db()).publish_market(employee_id, skill_id, actor, body.category)
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(_db(), request, action="skill_publish", target=item["id"],
                      employee_id=employee_id, detail={"name": item["name"]}, actor=actor)
        return {"detail": "ok", "market": item}

    @app.post("/employees/{employee_id}/skills/market/install")
    async def employee_skill_install(
        request: Request, employee_id: str, body: SkillInstallIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            item = SkillStore(_db()).install_market(employee_id, body.market_id, actor)
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(_db(), request, action="skill_install", target=item["id"],
                      employee_id=employee_id, detail={"market_id": body.market_id}, actor=actor)
        return {"detail": "ok", "skill": item}

    @app.get("/employees/{employee_id}/skills/{skill_id}/overrides")
    async def employee_skill_overrides(employee_id: str, skill_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillStore

        return {"items": SkillStore(_db()).overrides(employee_id, skill_id)}

    @app.put("/employees/{employee_id}/skills/{skill_id}/overrides")
    async def employee_skill_override_set(
        request: Request, employee_id: str, skill_id: str, body: SkillOverrideIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            item = SkillStore(_db()).set_override(
                employee_id, skill_id, body.user_id,
                enabled=body.enabled, instruction=body.instruction, actor=actor,
            )
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(_db(), request, action="skill_user_override", target=skill_id,
                      employee_id=employee_id, detail={"user_id": body.user_id}, actor=actor)
        return {"detail": "ok", "override": item}

    @app.get("/employees/{employee_id}/skills/{skill_id}/dependencies")
    async def employee_skill_dependencies(employee_id: str, skill_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillStore

        return {"items": SkillStore(_db()).dependencies(employee_id, skill_id)}

    @app.put("/employees/{employee_id}/skills/{skill_id}/dependencies")
    async def employee_skill_dependencies_update(
        request: Request, employee_id: str, skill_id: str, body: SkillDepsIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            items = SkillStore(_db()).set_dependencies(employee_id, skill_id, body.depends_on)
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(_db(), request, action="skill_dependencies", target=skill_id,
                      employee_id=employee_id, detail={"depends_on": body.depends_on}, actor=actor)
        return {"detail": "ok", "items": items}

    @app.post("/employees/{employee_id}/skills/install-office")
    async def employee_skill_install_office(request: Request, employee_id: str) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillStore, install_office_skill

        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, "员工不存在")
        skill = install_office_skill(SkillStore(db), employee_id, actor)
        _record_admin(db, request, action="skill_install_office", target=skill["id"],
                      employee_id=employee_id, detail={}, actor=actor)
        return {"detail": "ok", "skill": skill}

    @app.post("/employees/{employee_id}/skills/import")
    async def employee_skill_import(
        request: Request, employee_id: str, file: UploadFile = File(...)
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore, import_skills

        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, "员工不存在")
        raw = await file.read()
        if len(raw) > 10 * 1024 * 1024:
            raise HTTPException(413, "导入文件超过 10MB")
        try:
            result = import_skills(SkillStore(db), employee_id, file.filename or "skill.md", raw, actor)
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="skill_import", target=employee_id,
                      employee_id=employee_id,
                      detail={"created": len(result["created"]), "skipped": len(result["skipped"])}, actor=actor)
        try:
            from cangqing_product.runtime.kernel.skills.events import emit_skill_event

            for item in result["created"]:
                emit_skill_event(
                    db, employee_id=employee_id, event_type="skill_import",
                    actor=f"human:{actor}",
                    payload={
                        "skill_id": item["id"], "skill_name": item["name"],
                        "execution_type": item["execution_type"],
                        "skill_dir": item.get("skill_dir", ""),
                        "requirements": item.get("requirements", ""),
                    },
                )
        except Exception:  # noqa: BLE001 - 留痕失败不阻断导入结果
            logger.exception("技能导入留痕失败: employee=%s", employee_id)
        return {"detail": "ok", **result}

    @app.post("/employees/{employee_id}/skills/{skill_id}/install")
    async def employee_skill_install_deps(
        request: Request, employee_id: str, skill_id: str
    ) -> dict[str, Any]:
        """为导入的脚本技能构建/复用独立 venv（docs/43 §4.2）。"""
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore
        from cangqing_product.runtime.kernel.skills import deps, runtime
        from cangqing_product.runtime.kernel.skills.events import emit_skill_event

        db = _db()
        store = SkillStore(db)
        skill = store.get(employee_id, skill_id)
        if skill is None:
            raise HTTPException(404, "技能不存在")
        target = runtime.skills_root() / skill["skill_dir"] if skill.get("skill_dir") else None
        if target is None or not target.is_dir():
            runnable = runtime.get_runnable(employee_id, skill["name"], store.tenant_id)
            if runnable is None:
                raise HTTPException(400, "该技能没有可安装依赖的运行时目录")
            target = Path(runnable["dir"])
            skill = store.bind_runtime(
                employee_id, skill_id,
                skill_dir=target.relative_to(runtime.skills_root()).as_posix(),
                entrypoint=str(runnable.get("entrypoint") or ""),
                requirements=str(runnable.get("requirements") or ""),
            )
        try:
            requirements = str(skill.get("requirements") or "")
            if not requirements and (target / "requirements.txt").is_file():
                # 兼容本功能上线前安装的场景包技能目录。
                requirements = "requirements.txt"
            result = await asyncio.to_thread(
                deps.ensure_venv,
                skill_dir=target,
                requirements=requirements,
                employee_id=employee_id,
                skill_name=str(skill["name"]),
                tenant_id=store.tenant_id,
            )
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        installed_at = time.strftime("%Y-%m-%dT%H:%M:%S%z") if result["status"] == "installed" else ""
        updated = store.set_install_status(employee_id, skill_id, result["status"], installed_at)
        emit_skill_event(
            db, employee_id=employee_id, event_type="skill_deps_install",
            actor=f"human:{actor}",
            payload={
                "skill_id": skill_id, "skill_name": skill["name"],
                "status": result["status"], "reused": bool(result.get("reused")),
                "rejected": bool(result.get("rejected")),
                "requirements_hash": result.get("requirements_hash", ""),
                "duration_ms": result.get("duration_ms", 0),
                "log_tail": (result.get("log") or "")[-2000:],
            },
        )
        _record_admin(db, request, action="skill_deps_install", target=skill_id,
                      employee_id=employee_id,
                      detail={"status": result["status"], "reused": result.get("reused", False)},
                      actor=actor)
        return {"detail": "ok", "install": result, "skill": updated}

    @app.get("/employees/{employee_id}/skills/{skill_id}/runs")
    async def employee_skill_runs(employee_id: str, skill_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillStore

        store = SkillStore(_db())
        if store.get(employee_id, skill_id) is None:
            raise HTTPException(404, "技能不存在")
        return {"items": store.runs(employee_id, skill_id)}

    @app.get("/employees/{employee_id}/skills/{skill_id}/revisions")
    async def employee_skill_revisions(employee_id: str, skill_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            return {"items": SkillStore(_db()).revisions(employee_id, skill_id)}
        except SkillError as e:
            raise HTTPException(404, str(e)) from e

    @app.post("/employees/{employee_id}/skills/{skill_id}/rollback")
    async def employee_skill_rollback(
        request: Request, employee_id: str, skill_id: str, body: SkillRollbackIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            item = SkillStore(_db()).rollback(employee_id, skill_id, body.revision_id, actor)
        except SkillError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(_db(), request, action="skill_rollback", target=skill_id,
                      employee_id=employee_id, detail={"revision_id": body.revision_id}, actor=actor)
        return {"detail": "ok", "skill": item}

    @app.delete("/employees/{employee_id}/skills/{skill_id}")
    async def employee_skill_delete(request: Request, employee_id: str, skill_id: str) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillStore

        db = _db()
        ok = SkillStore(db).delete(employee_id, skill_id)
        if not ok:
            raise HTTPException(404, "技能不存在")
        _record_admin(db, request, action="skill_delete", target=skill_id,
                      employee_id=employee_id, detail={}, actor=actor)
        return {"detail": "ok"}

    @app.post("/employees/{employee_id}/skills/{skill_id}/enable")
    async def employee_skill_enable(request: Request, employee_id: str, skill_id: str) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            item = SkillStore(_db()).set_enabled(employee_id, skill_id, True)
        except SkillError as e:
            raise HTTPException(404, str(e)) from e
        _record_admin(_db(), request, action="skill_enable", target=skill_id,
                      employee_id=employee_id, detail={}, actor=actor)
        return {"detail": "ok", "skill": item}

    @app.post("/employees/{employee_id}/skills/{skill_id}/disable")
    async def employee_skill_disable(request: Request, employee_id: str, skill_id: str) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.skills import SkillError, SkillStore

        try:
            item = SkillStore(_db()).set_enabled(employee_id, skill_id, False)
        except SkillError as e:
            raise HTTPException(404, str(e)) from e
        _record_admin(_db(), request, action="skill_disable", target=skill_id,
                      employee_id=employee_id, detail={}, actor=actor)
        return {"detail": "ok", "skill": item}

    @app.post("/employees/import")
    async def import_employee(
        request: Request,
        file: UploadFile = File(...),
        employee_id: str | None = Form(None),
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        raw = await file.read()
        db = _db()
        with tempfile.TemporaryDirectory(prefix="cq-console-pack-") as tmp:
            root = Path(tmp)
            pack_file = _prepare_pack(raw, file.filename, root)
            from cangqing_product.runtime.kernel.graph import parse_pack_file

            try:
                data = parse_pack_file(pack_file)
            except Exception as e:  # noqa: BLE001 - YAML/JSON 解析失败按 400
                raise HTTPException(400, f"场景包解析失败: {type(e).__name__}: {e}") from e
            instance = _import_pack_or_raise(
                data, db, content_root=pack_file.parent, employee_id=employee_id
            )
        result = _import_result(db, instance.employee_id)
        _record_admin(
            db,
            request,
            action="pack_import",
            target=instance.employee_id,
            employee_id=instance.employee_id,
            detail={
                "pack_id": instance.pack.pack.id,
                "pack_version": instance.pack.pack.version,
                "filename": file.filename,
            },
            actor=actor,
        )
        return result

    @app.post("/employees/import-demo")
    async def import_demo(request: Request) -> dict[str, Any]:
        """导入仓库内置的通用助手场景包（首次使用的一键上岗入口）。

        导入后占 1 个 license 员工位；用户可在员工详情里改提示词、配技能。
        """
        actor = _require_admin(request)
        fixture = _example_pack_dir("general-assistant")
        if not (fixture / "pack.yaml").is_file():
            raise HTTPException(404, f"内置通用助手场景包不存在: {fixture}")
        from cangqing_product.runtime.kernel.graph import parse_pack_file

        db = _db()
        instance = _import_pack_or_raise(
            parse_pack_file(fixture / "pack.yaml"),
            db,
            content_root=fixture,
            employee_id=None,
        )
        result = _import_result(db, instance.employee_id)
        _record_admin(
            db,
            request,
            action="pack_import",
            target=instance.employee_id,
            employee_id=instance.employee_id,
            detail={
                "pack_id": instance.pack.pack.id,
                "pack_version": instance.pack.pack.version,
                "filename": "builtin-demo",
            },
            actor=actor,
        )
        return result

    @app.post("/employees/{employee_id}/status")
    async def update_employee_status(
        request: Request, employee_id: str, body: EmployeeStatusIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        db.execute(
            "UPDATE employee SET status = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (
                body.status, datetime.now(timezone.utc).isoformat(), employee_id,
                _tenant_from_request(request),
            ),
        )
        row = _get_employee_row(db, employee_id)
        assert row is not None
        _record_admin(
            db,
            request,
            action="employee_onboard" if body.status == "active" else "employee_offboard",
            target=employee_id,
            employee_id=employee_id,
            detail={"status": body.status},
            actor=actor,
        )
        return {"employee": _employee_summary(row)}

    @app.patch("/employees/{employee_id}")
    async def update_employee_capability(
        request: Request, employee_id: str, body: EmployeeCapabilityIn
    ) -> dict[str, Any]:
        """更新员工能力卡（docs/42 §1）；下一轮 roster 即时生效，无需重启。"""
        actor = _require_admin(request)
        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        capability = body.capability.strip()
        from cangqing_product.runtime.storage.tenant import resolve_tenant_id

        db.execute(
            "UPDATE employee SET capability = ?, updated_at = ? "
            "WHERE id = ? AND tenant_id = ?",
            (
                capability, datetime.now(timezone.utc).isoformat(), employee_id,
                resolve_tenant_id(db=db),
            ),
        )
        row = _get_employee_row(db, employee_id)
        assert row is not None
        _record_admin(
            db,
            request,
            action="employee_capability_update",
            target=employee_id,
            employee_id=employee_id,
            detail={"capability": capability},
            actor=actor,
        )
        return {"employee": _employee_summary(row)}

    @app.get("/usage/summary")
    async def usage_summary() -> dict[str, Any]:
        """个人/控制台概览：项目、会话、模型调用与 token 用量。"""
        import json

        from cangqing_product.runtime.kernel.runner.audit import flush_pending_audit

        db = _db()
        flush_pending_audit(db)
        rows = db.query(
            "SELECT payload FROM audit_event WHERE event_type = 'model_call' "
            "AND tenant_id = ? ORDER BY ts DESC LIMIT 5000",
            (db.tenant_id,),
        )
        prompt = completion = total = calls = 0
        for row in rows:
            calls += 1
            try:
                payload = json.loads(row[0]) if isinstance(row[0], str) else (row[0] or {})
            except (TypeError, ValueError):
                continue
            usage = payload.get("usage") or {}
            if not isinstance(usage, dict):
                continue
            prompt += int(usage.get("prompt_tokens") or 0)
            completion += int(usage.get("completion_tokens") or 0)
            total += int(usage.get("total_tokens") or 0)
        return {
            "token_usage": {
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": total,
                "model_calls": calls,
            },
            "counts": {
                "projects": db.query(
                    "SELECT COUNT(*) FROM project WHERE tenant_id = ?", (db.tenant_id,)
                )[0][0],
                "sessions": db.query(
                    "SELECT COUNT(*) FROM session WHERE tenant_id = ?", (db.tenant_id,)
                )[0][0],
                "employees": db.query(
                    "SELECT COUNT(*) FROM employee WHERE tenant_id = ?", (db.tenant_id,)
                )[0][0],
            },
        }

    # ------------------------------------------------------- 定时任务（docs/39）
    def _require_schedulable_project(db, project_id: str) -> None:
        from cangqing_product.runtime.kernel.projects import ProjectStore

        project = ProjectStore(db).get(project_id, include_archived=True)
        if project is None:
            raise HTTPException(404, "项目不存在")
        if project.get("status") == "archived":
            raise HTTPException(409, "项目已归档，请先恢复后再启用或执行定时任务")

    def _schedule_view(db, item: dict[str, Any]) -> dict[str, Any]:
        project_rows = db.query(
            "SELECT name, employee_id FROM project WHERE id = ? AND tenant_id = ?",
            (item["project_id"], db.tenant_id),
        )
        employee_rows = db.query(
            "SELECT name FROM employee WHERE id = ? AND tenant_id = ?",
            (item["employee_id"], db.tenant_id),
        ) if item.get("employee_id") else []
        default_id = str(project_rows[0][1]) if project_rows else ""
        if not item.get("employee_id") and default_id:
            employee_rows = db.query(
                "SELECT name FROM employee WHERE id = ? AND tenant_id = ?",
                (default_id, db.tenant_id),
            )
        item["project_name"] = str(project_rows[0][0]) if project_rows else ""
        item["employee_name"] = str(employee_rows[0][0]) if employee_rows else "项目默认智能体"
        return item

    @app.get("/schedules")
    async def schedules_list(request: Request) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.scheduler import ScheduleStore

        actor, role = _actor_role(request)
        _sync_app_user(actor)
        db = _db(request)
        store = ScheduleStore(db)
        from cangqing_product.runtime.kernel.projects import ProjectStore

        projects = ProjectStore(db)
        items = []
        for item in store.list():
            if role != "admin" and _proxy_auth_enabled():
                if projects.role(str(item["project_id"]), actor) is None:
                    continue
            items.append(_schedule_view(db, item))
        return {"items": items}

    @app.post("/schedules")
    async def schedules_create(body: ScheduleIn, request: Request) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.scheduler import ScheduleError, ScheduleStore

        actor = _require_admin(request)
        db = _db(request)
        if body.enabled:
            _require_schedulable_project(db, body.project_id)
        store = ScheduleStore(db)
        try:
            item = store.create(
                name=body.name, project_id=body.project_id, prompt=body.prompt,
                cron=body.cron, timezone_name=body.timezone,
                employee_id=body.employee_id, enabled=body.enabled,
                created_by=actor,
                target_channel=body.target_channel,
                target_chat_id=body.target_chat_id,
                target_account_id=body.target_account_id,
            )
        except ScheduleError as exc:
            raise HTTPException(400, str(exc)) from exc
        _record_admin(db, request, action="schedule.create",
                      target=str(item.get("id")), detail={"name": body.name})
        return {"schedule": _schedule_view(db, item)}

    @app.patch("/schedules/{schedule_id}")
    async def schedules_update(
        schedule_id: str, body: SchedulePatch, request: Request
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.scheduler import ScheduleError, ScheduleStore

        _require_admin(request)
        changes = body.model_dump(exclude_unset=True)
        db = _db(request)
        if changes.get("enabled"):
            current = ScheduleStore(db).get(schedule_id)
            if current is None:
                raise HTTPException(404, "任务不存在")
            _require_schedulable_project(db, str(current["project_id"]))
        try:
            item = ScheduleStore(db).update(schedule_id, **changes)
        except ScheduleError as exc:
            status = 404 if str(exc) == "任务不存在" else 400
            raise HTTPException(status, str(exc)) from exc
        _record_admin(db, request, action="schedule.update",
                      target=schedule_id, detail={"fields": sorted(changes)})
        return {"schedule": _schedule_view(db, item)}

    @app.delete("/schedules/{schedule_id}")
    async def schedules_delete(schedule_id: str, request: Request) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.scheduler import ScheduleStore

        _require_admin(request)
        db = _db(request)
        removed = ScheduleStore(db).delete(schedule_id)
        if not removed:
            raise HTTPException(404, "任务不存在")
        _record_admin(db, request, action="schedule.delete",
                      target=schedule_id, detail={})
        return {"deleted": True}

    @app.post("/schedules/{schedule_id}/run")
    async def schedules_run_now(schedule_id: str, request: Request) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.scheduler import ScheduleError, ScheduleStore

        _require_admin(request)
        db = _db(request)
        current = ScheduleStore(db).get(schedule_id)
        if current is None:
            raise HTTPException(404, "任务不存在")
        _require_schedulable_project(db, str(current["project_id"]))
        try:
            item = ScheduleStore(db).run_now(schedule_id)
        except ScheduleError as exc:
            raise HTTPException(404, str(exc)) from exc
        _record_admin(db, request, action="schedule.run",
                      target=schedule_id, detail={})
        return {"schedule": _schedule_view(db, item)}

    @app.get("/schedules/{schedule_id}/runs")
    async def schedules_runs(schedule_id: str, request: Request) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.scheduler import ScheduleStore

        actor, role = _actor_role(request)
        _sync_app_user(actor)
        db = _db(request)
        store = ScheduleStore(db)
        item = store.get(schedule_id)
        if item is None:
            raise HTTPException(404, "任务不存在")
        if _proxy_auth_enabled():
            from cangqing_product.runtime.kernel.projects import ProjectStore

            _project_role(ProjectStore(db), str(item["project_id"]), actor, role)
        return {"items": store.runs(schedule_id)}


    @app.get("/projects")
    async def projects_list(request: Request, include_archived: bool = False) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects import ProjectStore

        actor, role = _actor_role(request)
        store = ProjectStore(_db())
        items = []
        for item in store.list(include_archived=include_archived):
            # 列表直接带当前用户角色，供控制台区分 owner/member/viewer；
            # 全局 admin 沿用 _project_role 的绕过 ACL 语义。
            member_role = "owner" if role == "admin" else store.role(item["id"], actor)
            if member_role is None:
                continue
            items.append({**item, "role": member_role})
        return {"items": items, "total": len(items)}

    @app.post("/projects")
    async def projects_create(request: Request, body: ProjectCreateIn) -> dict[str, Any]:
        actor = _require_actor(request)
        from cangqing_product.runtime.kernel.projects import (
            DEFAULT_EMPLOYEE_ID,
            ProjectError,
            ProjectStore,
        )

        db = _db()
        store = ProjectStore(db)
        selected_employee_id = (body.employee_id or "").strip()
        employee_id = selected_employee_id or DEFAULT_EMPLOYEE_ID
        if not selected_employee_id:
            # 未显式选择默认智能体时由内置通用助手兜底；未导入时给出可行动提示。
            rows = db.query(
                "SELECT status FROM employee WHERE id = ? AND tenant_id = ?",
                (DEFAULT_EMPLOYEE_ID, store.tenant_id),
            )
            if not rows or str(rows[0][0]) != "active":
                raise HTTPException(
                    400,
                    "尚未导入内置通用助手，请先在「员工管理」导入内置演示包，或选择默认智能体",
                )
        try:
            item = store.create(
                name=body.name, employee_id=employee_id,
                owner_id=actor, description=body.description,
            )
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="project_create", target=item["id"],
                      employee_id=employee_id, detail={"name": body.name}, actor=actor)
        return {"detail": "ok", "project": item}

    @app.get("/projects/{project_id}")
    async def projects_get(request: Request, project_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.projects import ProjectStore

        actor, role = _actor_role(request)
        store = ProjectStore(_db())
        _project_role(store, project_id, actor, role)
        item = store.get(project_id, include_archived=True)
        if item is None:
            raise HTTPException(404, "项目不存在")
        return {"project": item, "role": store.role(project_id, actor) or ("owner" if role == "admin" else "viewer")}

    @app.patch("/projects/{project_id}")
    async def projects_update(request: Request, project_id: str, body: ProjectUpdateIn) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        db = _db()
        store = ProjectStore(db)
        current = _project_role(store, project_id, actor, role)
        if current not in ("owner", "admin"):
            raise HTTPException(403, "只有项目负责人可以修改项目")
        try:
            item = store.update(
                project_id, name=body.name, description=body.description, status=body.status,
                pinned=body.pinned,
            )
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="project_update", target=project_id,
                      employee_id=None,
                      detail={"name": body.name, "status": body.status, "pinned": body.pinned},
                      actor=actor)
        return {"detail": "ok", "project": item}

    @app.delete("/projects/{project_id}")
    async def projects_delete(request: Request, project_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        db = _db()
        store = ProjectStore(db)
        current = _project_role(store, project_id, actor, role)
        if current not in ("owner", "admin"):
            raise HTTPException(403, "只有项目负责人可以删除项目")
        try:
            store.delete(project_id)
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from exc
        _record_admin(db, request, action="project_delete", target=project_id,
                      employee_id=None, detail={}, actor=actor)
        return {"detail": "ok"}

    @app.get("/projects/{project_id}/members")
    async def project_members(request: Request, project_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore

        store = ProjectStore(_db())
        _project_role(store, project_id, actor, role)
        return {"items": store.members(project_id)}

    @app.post("/projects/{project_id}/members")
    async def project_member_add(
        request: Request, project_id: str, body: ProjectMemberIn
    ) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        db = _db()
        store = ProjectStore(db)
        current = _project_role(store, project_id, actor, role)
        if current not in ("owner", "admin"):
            raise HTTPException(403, "只有项目负责人可以添加成员")
        try:
            existing = store.role(project_id, body.user_id)
            if existing is not None and existing != body.role:
                raise ProjectError("该用户已是项目成员，请使用角色更新接口")
            item = store.add_member(project_id, body.user_id, body.role)
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="project_member_add", target=project_id,
                      employee_id=None, detail=item, actor=actor)
        return {"detail": "ok", "member": item}

    @app.patch("/projects/{project_id}/members/{user_id}")
    async def project_member_update(
        request: Request, project_id: str, user_id: str, body: ProjectMemberIn,
    ) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        db = _db()
        store = ProjectStore(db)
        current = _project_role(store, project_id, actor, role)
        if current not in ("owner", "admin"):
            raise HTTPException(403, "只有项目负责人可以调整成员角色")
        if body.user_id != user_id:
            raise HTTPException(400, "user_id 与路径不一致")
        try:
            item = store.update_member_role(project_id, user_id, body.role)
        except ProjectError as e:
            message = str(e)
            status = 404 if message == "成员不存在" else 400
            raise HTTPException(status, message) from e
        _record_admin(db, request, action="project_member_role_update", target=project_id,
                      employee_id=None, detail=item, actor=actor)
        return {"detail": "ok", "member": item}

    @app.post("/projects/{project_id}/transfer")
    async def project_transfer_ownership(
        request: Request, project_id: str, body: ProjectTransferIn,
    ) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        db = _db()
        store = ProjectStore(db)
        current = _project_role(store, project_id, actor, role)
        if current not in ("owner", "admin"):
            raise HTTPException(403, "只有项目负责人可以转让项目")
        try:
            item = store.transfer_ownership(project_id, body.user_id)
        except ProjectError as e:
            message = str(e)
            status = 404 if message == "项目不存在" else 400
            raise HTTPException(status, message) from e
        _record_admin(db, request, action="project_owner_transfer", target=project_id,
                      employee_id=None, detail=item, actor=actor)
        from cangqing_product.runtime.auth.user_ref import same_user_ref

        return {"detail": "ok", "project": store.get(project_id, include_archived=True),
                "role": "owner" if (
                    same_user_ref(db.tenant_id, item["owner_id"], actor, db=db)
                    or role == "admin"
                ) else "member"}

    @app.delete("/projects/{project_id}/members/{user_id}")
    async def project_member_remove(request: Request, project_id: str, user_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        db = _db()
        store = ProjectStore(db)
        current = _project_role(store, project_id, actor, role)
        if current not in ("owner", "admin"):
            raise HTTPException(403, "只有项目负责人可以移除成员")
        try:
            ok = store.remove_member(project_id, user_id)
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e
        if not ok:
            raise HTTPException(404, "成员不存在")
        _record_admin(db, request, action="project_member_remove", target=project_id,
                      employee_id=None, detail={"user_id": user_id}, actor=actor)
        return {"detail": "ok"}

    @app.get("/projects/{project_id}/sessions")
    async def project_sessions(request: Request, project_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel import channel_sessions
        from cangqing_product.runtime.kernel.projects import ProjectStore

        db = _db()
        channel_sessions.bind_orphan_channel_sessions(db, db.tenant_id)
        store = ProjectStore(db)
        _project_role(store, project_id, actor, role)
        return {"items": store.list_sessions(project_id)}

    @app.post("/projects/{project_id}/sessions")
    async def project_session_create(request: Request, project_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        db = _db()
        store = ProjectStore(db)
        _require_active_project_writer(store, project_id, actor, role)
        try:
            item = store.create_session(project_id, actor)
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="project_session_create", target=item["session_id"],
                      employee_id=None, detail={"project_id": project_id}, actor=actor)
        return {"detail": "ok", "session": item}

    @app.get("/my/sessions")
    async def my_channel_sessions(
        request: Request,
        account_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """我的机器人会话：按账号成员可见过滤（docs/85 P2.5）。"""
        from cangqing_product.runtime.kernel import channel_sessions

        actor, role, authz = _actor_authz(request)
        db = _db()
        is_admin = role == "admin" or bool(
            authz is not None
            and authz.can("system.manage", require_company=True)
        )
        if account_id and not channel_sessions.account_visible(
            db, db.tenant_id, account_id, actor, is_admin=is_admin,
            authz=authz,
        ):
            raise HTTPException(404, "渠道账号不存在或无权查看")
        return channel_sessions.list_channel_sessions(
            db, db.tenant_id, actor, is_admin=is_admin,
            account_id=account_id, limit=limit, offset=offset,
            authz=authz,
        )

    def _authorize_session_access(request: Request, session_id: str) -> tuple[Any, dict[str, Any]]:
        """会话归属鉴权（复用既有项目/渠道可见性口径，不读取消息列表）。"""
        from cangqing_product.runtime.kernel import channel_sessions
        from cangqing_product.runtime.kernel.projects import ProjectStore

        actor, role, authz = _actor_authz(request)
        db = _db(request)
        store = ProjectStore(db)
        session = db.query(
            "SELECT project_id, user_id, account_id, channel FROM session "
            "WHERE id = ? AND tenant_id = ?",
            (session_id, _tenant_from_request(request)),
        )
        if not session:
            raise HTTPException(404, "会话不存在")
        project_id = session[0][0]
        channel = str(session[0][3] or "")
        internal_channel = channel in ("subagent", "team")
        if project_id and not internal_channel:
            # 绑定到工作区的会话（苍擎创建或外部渠道来源）统一按项目成员权限可见。
            _project_role(store, project_id, actor, role)
        elif not channel_sessions.session_visible(
            db, _tenant_from_request(request), session_id, actor,
            is_admin=(
                role == "admin" or bool(
                    authz is not None
                    and authz.can("system.manage", require_company=True)
                )
            ),
            authz=authz,
        ):
            raise HTTPException(403, "无权查看该会话")
        return store, {
            "session_id": session_id,
            "project_id": project_id,
            "channel": channel,
        }

    @app.get("/sessions/{session_id}/meta")
    async def session_meta(request: Request, session_id: str) -> dict[str, Any]:
        """轻量会话元数据/权限接口（BFF 鉴权用，不返回消息列表）。"""
        _store, meta = _authorize_session_access(request, session_id)
        return meta

    @app.get("/sessions/{session_id}/messages")
    async def session_messages(
        request: Request, session_id: str, limit: int | None = None,
    ) -> dict[str, Any]:
        import os

        store, meta = _authorize_session_access(request, session_id)
        try:
            default_limit = int(os.environ.get("CQ_SESSION_MESSAGES_LIMIT", "500"))
        except ValueError:
            default_limit = 500
        effective_limit = default_limit if limit is None else int(limit)
        effective_limit = max(1, min(effective_limit, 5000))
        return {
            **meta,
            "items": store.messages(session_id, limit=effective_limit),
            "limit": effective_limit,
        }

    @app.post("/sessions/{session_id}/rewind")
    async def session_rewind(
        request: Request, session_id: str, body: SessionRewindIn,
    ) -> dict[str, Any]:
        """回退会话到指定消息条数之前（用户消息编辑/回退、助手回复重新输出共用）。"""
        from cangqing_product.runtime.kernel import channel_sessions
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
        from cangqing_product.runtime.services.app import _channel_runtime

        actor, role, authz = _actor_authz(request)
        tenant = _tenant_from_request(request)
        db = _db(request)
        store = ProjectStore(db)
        rows = db.query(
            "SELECT project_id, channel FROM session WHERE id = ? AND tenant_id = ?",
            (session_id, tenant),
        )
        if not rows:
            raise HTTPException(404, "会话不存在")
        project_id = str(rows[0][0] or "")
        channel = str(rows[0][1] or "")
        if channel in ("subagent", "team"):
            raise HTTPException(400, "内部会话不支持回退")
        if project_id:
            _require_active_project_writer(store, project_id, actor, role)
        elif not channel_sessions.session_visible(
            db, tenant, session_id, actor,
            is_admin=(
                role == "admin" or bool(
                    authz is not None
                    and authz.can("system.manage", require_company=True)
                )
            ),
            authz=authz,
        ):
            raise HTTPException(403, "无权修改该会话")

        runtime = _channel_runtime(tenant)
        runner = runtime.get("runner")
        hub = getattr(runner, "steer_hub", None)
        if hub is not None and hub.is_running(session_id):
            raise HTTPException(409, "会话正在执行中，请先等待结束或停止后再操作")
        if runner is not None:
            rewind_fn = getattr(runner, "rewind_thread", None)
            if rewind_fn is not None:
                # 确认请求提醒等消息不属于模型上下文，不参与 checkpointer 截断计数。
                existing_messages = store.messages(session_id)
                model_keep = sum(
                    1 for entry in existing_messages[: body.keep_count]
                    if entry.get("role") in ("user", "assistant")
                    and str((entry.get("meta") or {}).get("kind") or "") != "confirmation_request"
                )
                try:
                    await rewind_fn(session_id, model_keep)
                except Exception as e:  # noqa: BLE001 - 上下文回退失败时拒绝静默错位
                    logger.exception("会话上下文回退失败: session=%s", session_id)
                    raise HTTPException(500, f"会话上下文回退失败: {e}") from e
        try:
            result = store.truncate_messages(session_id, body.keep_count)
        except ProjectError as e:
            detail = str(e)
            raise HTTPException(404 if "不存在" in detail else 400, detail) from e
        _record_admin(
            db, request, action="session_rewind", target=session_id,
            employee_id=None,
            detail={"keep_count": body.keep_count, **result}, actor=actor,
        )
        return {"detail": "ok", **result}

    @app.patch("/sessions/{session_id}")
    async def session_update(
        request: Request, session_id: str, body: SessionUpdateIn
    ) -> dict[str, Any]:
        """会话重命名/置顶（docs/42 侧栏树右键菜单）。"""
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore

        db = _db()
        store = ProjectStore(db)
        rows = db.query(
            "SELECT project_id, channel FROM session WHERE id = ? AND tenant_id = ?",
            (session_id, db.tenant_id),
        )
        if not rows:
            raise HTTPException(404, "会话不存在")
        project_id = str(rows[0][0] or "")
        if str(rows[0][1] or "") in ("subagent", "team") or not project_id:
            raise HTTPException(400, "只有项目会话可以修改")
        _require_active_project_writer(store, project_id, actor, role)
        try:
            item = store.update_session(session_id, title=body.title, pinned=body.pinned)
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e
        if item is None:
            raise HTTPException(404, "会话不存在")
        _record_admin(db, request, action="session_update", target=session_id,
                      employee_id=None,
                      detail={"title": body.title, "pinned": body.pinned}, actor=actor)
        return {"detail": "ok", "session": item}

    @app.delete("/sessions/{session_id}")
    async def session_delete(request: Request, session_id: str) -> dict[str, Any]:
        """删除项目会话及其消息（不可恢复）。"""
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore

        db = _db()
        store = ProjectStore(db)
        rows = db.query(
            "SELECT project_id, channel FROM session WHERE id = ? AND tenant_id = ?",
            (session_id, db.tenant_id),
        )
        if not rows:
            raise HTTPException(404, "会话不存在")
        project_id = str(rows[0][0] or "")
        if str(rows[0][1] or "") in ("subagent", "team") or not project_id:
            raise HTTPException(400, "只有项目会话可以删除")
        _require_active_project_writer(store, project_id, actor, role)
        if not store.delete_session(session_id):
            raise HTTPException(404, "会话不存在")
        _record_admin(db, request, action="session_delete", target=session_id,
                      employee_id=None, detail={"project_id": project_id}, actor=actor)
        return {"detail": "ok"}

    @app.get("/projects/{project_id}/files")
    async def project_files(
        request: Request, project_id: str,
        include_pending: int = 0, session_id: str | None = None,
    ) -> Any:
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.projects.changes import ChangeService
        from cangqing_product.runtime.kernel.projects.errors import ChangeError
        from cangqing_product.runtime.kernel.projects.locks import ProjectLock

        actor, role = _actor_role(request)
        db = _db()
        store = ProjectStore(db)
        _project_role(store, project_id, actor, role)
        try:
            store._baseline_if_needed(project_id)
            from cangqing_product.runtime.kernel.projects.apply import ensure_file_service_ready

            ensure_file_service_ready(db, project_id)
            service = ChangeService(db, store=store)
            lease = await ProjectLock(db).acquire_read_async(project_id)
            try:
                if include_pending and session_id:
                    items = service.list_files_effective(project_id, session_id)
                else:
                    items = store.list_files(project_id)
                pending_map = service.pending_changes_summary(project_id)
                for item in items:
                    item["pending_changes"] = pending_map.get(str(item.get("path") or ""), [])
            finally:
                await asyncio.to_thread(lease.release)
            try:
                from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

                states = KnowledgeStore(db).find_project_document_states(project_id)
            except Exception:  # noqa: BLE001 - 知识库状态异常不影响文件列表
                states = {}
            for item in items:
                state = states.get(str(item.get("path") or ""))
                if not state:
                    continue
                item["ingested"] = state["ingest_status"] == "ready"
                item["ingest_status"] = state["ingest_status"]
                item["chunk_count"] = state["chunk_count"]
                item["ingest_error"] = state["ingest_error"]
                item["truncated"] = state["truncated"]
            return {"items": items}
        except ChangeError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.payload())
        except Exception as exc:  # noqa: BLE001
            item_type = type(exc).__name__
            if item_type == "ChangeError":
                return JSONResponse(status_code=getattr(exc, "status_code", 400), content=getattr(exc, "payload", lambda: {"detail": str(exc)})())
            raise

    @app.post("/projects/{project_id}/files")
    async def project_file_upload(
        request: Request,
        project_id: str,
        file: UploadFile = File(...),
        path: str = Form(...),
    ) -> Any:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
        from cangqing_product.runtime.kernel.projects.changes import ChangeService
        from cangqing_product.runtime.kernel.projects.errors import ChangeError

        db = _db()
        store = ProjectStore(db)
        _require_active_project_writer(store, project_id, actor, role)
        raw = await file.read()
        try:
            item = await asyncio.to_thread(
                ChangeService(db, store=store).user_upload,
                project_id, path, raw, file.content_type or "application/octet-stream",
                actor=actor, actor_type=("admin" if role == "admin" else "user"),
            )
        except ChangeError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.payload())
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(
            db, request, action="project_file_upload", target=project_id,
            employee_id=None,
            detail={
                "path": item["path"], "size": item["size"],
                "file_id": item.get("file_id"), "revision_no": item.get("revision_no"),
                "apply_id": item.get("apply_id"),
            },
            actor=actor,
        )
        from cangqing_product.runtime.kernel.knowledge.ingest import (
            auto_ingest_threshold_bytes,
        )

        threshold = auto_ingest_threshold_bytes()
        return {
            "detail": "ok",
            "file": item,
            "auto_kb": int(item["size"]) > threshold,
            "kb_threshold_mb": round(threshold / (1024 * 1024), 2),
        }

    @app.delete("/projects/{project_id}/files")
    async def project_file_delete(
        request: Request, project_id: str,
        path: str | None = None, file_id: str | None = None,
    ) -> Any:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.projects.apply import ApplyEngine
        from cangqing_product.runtime.kernel.projects.errors import ChangeError

        db = _db()
        store = ProjectStore(db)
        _require_active_project_writer(store, project_id, actor, role)
        try:
            result = await asyncio.to_thread(
                ApplyEngine(db, store=store).user_delete,
                project_id, path=path, file_id=file_id, actor=actor,
                actor_type=("admin" if role == "admin" else "user"),
            )
        except ChangeError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.payload())
        _record_admin(
            db, request, action="project_file_delete", target=project_id,
            employee_id=None,
            detail={
                "path": result.get("path"), "file_id": result.get("file_id"),
                "revision_no": result.get("revision_no"),
                "apply_id": result.get("apply_id"),
            },
            actor=actor,
        )
        return {"detail": "ok", **result}

    @app.get("/projects/{project_id}/team")
    async def project_team_get(request: Request, project_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team.router import RouterError, TeamRouter

        try:
            _project_role(ProjectStore(_db()), project_id, actor, role)
            return {"items": TeamRouter(_db()).team(project_id)}
        except RouterError as e:
            raise HTTPException(400, str(e)) from e

    @app.put("/projects/{project_id}/team")
    async def project_team_set(request: Request, project_id: str, body: ProjectTeamIn) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team.router import RouterError, TeamRouter

        db = _db()
        try:
            _require_active_project_writer(ProjectStore(db), project_id, actor, role)
            return {"items": TeamRouter(db).set_team(project_id, body.employee_ids, body.capabilities)}
        except RouterError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/projects/{project_id}/route")
    async def project_route(request: Request, project_id: str, body: RouteIn) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team.router import RouterError, TeamRouter

        try:
            _project_role(ProjectStore(_db()), project_id, actor, role)
            return await TeamRouter(_db()).smart_route(
                project_id, body.text, body.mentions, body.team_enabled
            )
        except RouterError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/projects/{project_id}/team/start")
    async def team_run_start(
        request: Request, project_id: str, body: TeamRunIn
    ) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team import TeamError, TeamOrchestrator

        db = _db()
        store = ProjectStore(db)
        _require_active_project_writer(store, project_id, actor, role)
        project = store.get(project_id, include_archived=True)
        if project is None:
            raise HTTPException(404, "项目不存在")
        _validate_team_session(db, project_id, body.session_id)
        try:
            run = await TeamOrchestrator(db).start_run(
                project_id=project_id, user_text=body.text,
                supervisor_id=body.supervisor_id or project["employee_id"],
                specialist_ids=body.specialist_ids, user_id=actor,
                budget_tokens=body.budget_tokens, max_parallel=body.max_parallel,
                task_specs=body.task_specs, session_id=body.session_id,
            )
        except TeamError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="team_run_start", target=run["id"],
                      employee_id=None, detail={"project_id": project_id}, actor=actor)
        return {"detail": "ok", "run": run}

    @app.post("/projects/{project_id}/team/runs")
    async def team_run_create(
        request: Request, project_id: str, body: TeamRunIn
    ) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team import TeamError, TeamOrchestrator

        db = _db()
        store = ProjectStore(db)
        _require_active_project_writer(store, project_id, actor, role)
        project = store.get(project_id, include_archived=True)
        if project is None:
            raise HTTPException(404, "项目不存在")
        _validate_team_session(db, project_id, body.session_id)
        try:
            result = await TeamOrchestrator(db).run(
                project_id=project_id,
                user_text=body.text,
                supervisor_id=body.supervisor_id or project["employee_id"],
                specialist_ids=body.specialist_ids,
                user_id=actor,
                budget_tokens=body.budget_tokens,
                max_parallel=body.max_parallel,
                task_specs=body.task_specs,
                session_id=body.session_id,
            )
        except TeamError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="team_run", target=result["id"],
                      employee_id=result["supervisor_id"],
                      detail={"project_id": project_id, "status": result["status"]}, actor=actor)
        return {"detail": "ok", "run": result}

    @app.get("/projects/{project_id}/team/runs")
    async def team_run_list(
        request: Request, project_id: str, session_id: str | None = None,
    ) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team import TeamOrchestrator

        store = ProjectStore(_db())
        _project_role(store, project_id, actor, role)
        return {"items": TeamOrchestrator(_db()).list_runs(project_id, session_id=session_id)}

    @app.get("/projects/{project_id}/team/runs/{run_id}/stream")
    async def team_run_stream(request: Request, project_id: str, run_id: str):
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team import TeamError, TeamOrchestrator

        store = ProjectStore(_db())
        _project_role(store, project_id, actor, role)

        async def events():
            import asyncio

            db = _db(request)
            last = ""
            try:
                for _ in range(180):
                    try:
                        run = TeamOrchestrator(db).get_run(project_id, run_id)
                    except TeamError:
                        yield "event: error\ndata: {\"detail\":\"run not found\"}\n\n"
                        return
                    payload = json.dumps(run, ensure_ascii=False)
                    if payload != last:
                        yield f"data: {payload}\n\n"
                        last = payload
                    if run["status"] in ("completed", "partial", "failed", "cancelled", "waiting_confirmation"):
                        yield "event: done\ndata: {}\n\n"
                        return
                    await asyncio.sleep(1)
            finally:
                db.close()

        return StreamingResponse(
            events(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/projects/{project_id}/team/runs/{run_id}")
    async def team_run_get(request: Request, project_id: str, run_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team import TeamError, TeamOrchestrator

        store = ProjectStore(_db())
        _project_role(store, project_id, actor, role)
        try:
            return {"run": TeamOrchestrator(_db()).get_run(project_id, run_id)}
        except TeamError as e:
            raise HTTPException(404, str(e)) from e

    @app.post("/projects/{project_id}/team/runs/{run_id}/tasks/{task_id}/confirm")
    async def team_task_confirm(
        request: Request, project_id: str, run_id: str, task_id: str, body: TeamConfirmIn
    ) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team import TeamError, TeamOrchestrator, TeamRunNotFound

        store = ProjectStore(_db(request))
        _require_active_project_writer(store, project_id, actor, role)
        try:
            result = await TeamOrchestrator(_db(request)).resume_task(
                project_id, run_id, task_id, body.answer, actor,
            )
        except TeamRunNotFound as e:
            raise HTTPException(404, str(e)) from e
        except TeamError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(_db(), request, action="team_task_confirm", target=task_id,
                      employee_id=None, detail={"run_id": run_id}, actor=actor)
        return {"detail": "ok", "run": result}

    @app.post("/projects/{project_id}/team/runs/{run_id}/cancel")
    async def team_run_cancel(request: Request, project_id: str, run_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team import TeamError, TeamOrchestrator

        store = ProjectStore(_db())
        current = _project_role(store, project_id, actor, role)
        if current == "viewer":
            raise HTTPException(403, "只读成员不能取消团队任务")
        try:
            result = TeamOrchestrator(_db()).cancel(project_id, run_id)
        except TeamError as e:
            raise HTTPException(404, str(e)) from e
        return {"detail": "ok", "run": result}

    @app.post("/projects/{project_id}/team/runs/{run_id}/retry")
    async def team_run_retry(request: Request, project_id: str, run_id: str) -> dict[str, Any]:
        actor, role = _actor_role(request)
        from cangqing_product.runtime.kernel.projects import ProjectStore
        from cangqing_product.runtime.kernel.team import TeamError, TeamOrchestrator, TeamRunNotFound

        db = _db()
        store = ProjectStore(db)
        _require_active_project_writer(store, project_id, actor, role)
        try:
            old = TeamOrchestrator(db).get_run(project_id, run_id)
            result = await TeamOrchestrator(db).run(
                project_id=project_id,
                user_text=old["user_text"],
                supervisor_id=old["supervisor_id"],
                specialist_ids=old["specialist_ids"],
                user_id=actor,
                budget_tokens=old["budget_tokens"],
                max_parallel=old["max_parallel"],
                session_id=old.get("session_id"),
                record_user=False,
            )
        except TeamRunNotFound as e:
            raise HTTPException(404, str(e)) from e
        except TeamError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(db, request, action="team_run_retry", target=result["id"],
                      employee_id=result["supervisor_id"],
                      detail={"project_id": project_id, "retry_of": run_id}, actor=actor)
        return {"detail": "ok", "run": result}

    @app.get("/projects/{project_id}/files/versions")
    async def project_file_versions(
        request: Request, project_id: str,
        path: str | None = None, file_id: str | None = None,
        include_deleted: int = 1, include_legacy: int = 0,
    ) -> Any:
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
        from cangqing_product.runtime.kernel.projects.errors import ChangeError
        from cangqing_product.runtime.kernel.projects.locks import ProjectLock

        actor, role = _actor_role(request)
        db = _db()
        store = ProjectStore(db)
        _project_role(store, project_id, actor, role)
        try:
            store._baseline_if_needed(project_id)
            from cangqing_product.runtime.kernel.projects.apply import ensure_file_service_ready

            ensure_file_service_ready(db, project_id)
            lease = await ProjectLock(db).acquire_read_async(project_id)
            try:
                if file_id or include_legacy or (not path):
                    result = store.list_file_versions(
                        project_id, file_id=file_id, rel_path=path,
                        include_deleted=bool(include_deleted),
                        include_legacy=bool(include_legacy),
                    )
                    return result
                return {"items": store.list_versions(project_id, path)}
            finally:
                await asyncio.to_thread(lease.release)
        except ChangeError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.payload())
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e

    async def _release_read_lease(lease: Any) -> None:
        try:
            await lease.stop_heartbeat()
        finally:
            await asyncio.to_thread(lease.release)

    @app.get("/projects/{project_id}/files/version")
    async def project_file_version(
        request: Request, project_id: str, version_id: str, inline: int = 0,
    ) -> Any:
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
        from cangqing_product.runtime.kernel.projects.errors import ChangeError
        from cangqing_product.runtime.kernel.projects.locks import ProjectLock

        actor, role = _actor_role(request)
        db = _db()
        store = ProjectStore(db)
        _project_role(store, project_id, actor, role)
        try:
            from cangqing_product.runtime.kernel.projects.apply import ensure_file_service_ready

            ensure_file_service_ready(db, project_id)
            lease = await ProjectLock(db).acquire_read_async(project_id)
        except ChangeError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.payload())
        try:
            target = store.version_path(project_id, version_id)
        except ProjectError as e:
            await _release_read_lease(lease)
            raise HTTPException(404, str(e)) from e
        version_rows = db.query(
            "SELECT path FROM project_file_version "
            "WHERE tenant_id = ? AND project_id = ? AND id = ?",
            (db.tenant_id, project_id, version_id),
        )
        version_name = str(version_rows[0][0] or "") if version_rows else f"version-{version_id}"
        try:
            await lease.start_heartbeat()
        except Exception:  # noqa: BLE001
            pass

        async def _finish() -> None:
            await _release_read_lease(lease)

        from urllib.parse import quote

        from mimetypes import guess_type

        basename = version_name.split("/")[-1] or f"version-{version_id}"
        encoded = quote(basename)
        ascii_stem = basename.rsplit(".", 1)[0].encode("ascii", "ignore").decode("ascii").strip(" .")
        suffix = ("." + basename.rsplit(".", 1)[1]) if "." in basename else ""
        ascii_name = (ascii_stem or "version") + suffix
        disposition = (
            f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
            if inline else
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
        )
        return FileResponse(
            target,
            media_type=guess_type(basename)[0] or "application/octet-stream",
            headers={"Content-Disposition": disposition},
            background=BackgroundTask(_finish),
        )

    @app.get("/projects/{project_id}/files/text")
    async def project_file_text(
        request: Request, project_id: str,
        path: str | None = None, file_id: str | None = None,
        version_id: str | None = None,
        session_id: str | None = None, include_pending: int = 0,
    ) -> Any:
        """读取工作区文本文件（docs/41 对话页预览；上限 200KB）；支持历史版本预览。"""
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
        from cangqing_product.runtime.kernel.projects.changes import ChangeService
        from cangqing_product.runtime.kernel.projects.errors import ChangeError
        from cangqing_product.runtime.kernel.projects.locks import ProjectLock

        actor, role = _actor_role(request)
        db = _db()
        store = ProjectStore(db)
        _project_role(store, project_id, actor, role)
        try:
            store._baseline_if_needed(project_id)
            from cangqing_product.runtime.kernel.projects.apply import ensure_file_service_ready

            ensure_file_service_ready(db, project_id)
            if version_id:
                rows = db.query(
                    "SELECT path, COALESCE(cleaned, 0) FROM project_file_version "
                    "WHERE tenant_id = ? AND project_id = ? AND id = ?",
                    (db.tenant_id, project_id, version_id),
                )
                if not rows:
                    raise HTTPException(404, "版本不存在或已被清理")
                if int(rows[0][1] or 0):
                    raise HTTPException(404, "版本文件已被清理")
                version_path = str(rows[0][0] or "")
                target = store.version_path(project_id, version_id)
                lease = await ProjectLock(db).acquire_read_async(project_id)
                try:
                    raw = target.read_bytes()
                    if len(raw) > 200_000:
                        raise ProjectError(f"文件超过 {200_000 // 1024}KB，不能直接读取")
                    for enc in ("utf-8-sig", "utf-8", "gb18030"):
                        try:
                            return {
                                "path": version_path,
                                "version_id": version_id,
                                "text": raw.decode(enc),
                                "size": len(raw),
                            }
                        except UnicodeDecodeError:
                            continue
                    raise ProjectError("文件不是可读文本（二进制文件请先下载）")
                finally:
                    await asyncio.to_thread(lease.release)
            if file_id:
                match = next(
                    (i["path"] for i in store.list_files(project_id) if i.get("file_id") == file_id),
                    None,
                )
                if not match:
                    raise ProjectError("文件不存在")
                path = match
            if not path:
                raise ProjectError("缺少 path 或 file_id")
            try:
                lease = await ProjectLock(db).acquire_read_async(project_id)
            except ChangeError as exc:
                return JSONResponse(status_code=exc.status_code, content=exc.payload())
            try:
                if include_pending and session_id:
                    return ChangeService(db, store=store).extract_text_effective(
                        project_id, path, session_id,
                    )
                return store.read_text(project_id, path)
            finally:
                await asyncio.to_thread(lease.release)
        except ProjectError as e:
            raise HTTPException(400, str(e)) from e
        except ChangeError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.payload())

    @app.get("/projects/{project_id}/file")
    async def project_file_get(
        request: Request, project_id: str,
        path: str | None = None, file_id: str | None = None, inline: int = 0,
    ) -> Any:
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
        from cangqing_product.runtime.kernel.projects.errors import ChangeError
        from cangqing_product.runtime.kernel.projects.locks import ProjectLock

        actor, role = _actor_role(request)
        db = _db()
        store = ProjectStore(db)
        _project_role(store, project_id, actor, role)
        try:
            store._baseline_if_needed(project_id)
            from cangqing_product.runtime.kernel.projects.apply import ensure_file_service_ready

            ensure_file_service_ready(db, project_id)
            if file_id:
                match = next(
                    (i["path"] for i in store.list_files(project_id) if i.get("file_id") == file_id),
                    None,
                )
                if not match:
                    raise ProjectError("文件不存在")
                path = match
            if not path:
                raise ProjectError("缺少 path 或 file_id")
            try:
                lease = await ProjectLock(db).acquire_read_async(project_id)
            except ChangeError as exc:
                return JSONResponse(status_code=exc.status_code, content=exc.payload())
            try:
                target = store.file_path(project_id, path)
            except ProjectError as e:
                await _release_read_lease(lease)
                raise HTTPException(404, str(e)) from e
        except ChangeError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.payload())
        except ProjectError as e:
            raise HTTPException(404, str(e)) from e
        try:
            await lease.start_heartbeat()
        except Exception:  # noqa: BLE001
            pass
        from urllib.parse import quote

        encoded = quote(target.name)
        # ASCII 回退名 + RFC 5987 中文名，兼容不识别 filename* 的客户端。
        ascii_stem = target.stem.encode("ascii", "ignore").decode("ascii").strip(" .")
        ascii_name = (ascii_stem or "download") + target.suffix
        disposition = (
            f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
            if inline else
            f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
        )

        async def _finish() -> None:
            await _release_read_lease(lease)

        return FileResponse(
            target,
            media_type=guess_type(target.name)[0] or "application/octet-stream",
            headers={"Content-Disposition": disposition},
            background=BackgroundTask(_finish),
        )

    @app.get("/projects/{project_id}/download")
    async def project_download(request: Request, project_id: str) -> Any:
        from cangqing_product.runtime.kernel.projects import ProjectError, ProjectStore
        from cangqing_product.runtime.kernel.projects.errors import ChangeError
        from cangqing_product.runtime.kernel.projects.locks import ProjectLock

        actor, role = _actor_role(request)
        db = _db()
        store = ProjectStore(db)
        _project_role(store, project_id, actor, role)
        try:
            store._baseline_if_needed(project_id)
            from cangqing_product.runtime.kernel.projects.apply import ensure_file_service_ready

            ensure_file_service_ready(db, project_id)
            try:
                lease = await ProjectLock(db).acquire_read_async(project_id)
            except ChangeError as exc:
                return JSONResponse(status_code=exc.status_code, content=exc.payload())
            try:
                path = store.zip_path(project_id)
            except ProjectError as e:
                await _release_read_lease(lease)
                raise HTTPException(404, str(e)) from e
        except ChangeError as exc:
            return JSONResponse(status_code=exc.status_code, content=exc.payload())
        except ProjectError as e:
            raise HTTPException(404, str(e)) from e
        try:
            await lease.start_heartbeat()
        except Exception:  # noqa: BLE001
            pass

        async def _finish() -> None:
            try:
                path.unlink(missing_ok=True)
            finally:
                await _release_read_lease(lease)

        return FileResponse(
            path, media_type="application/zip", filename=f"{project_id}.zip",
            background=BackgroundTask(_finish),
        )

    # ------------------------------------------------------------ connectors
    @app.get("/connectors")
    async def connectors_list() -> dict[str, Any]:
        from cangqing_product.runtime.connectors.store import ConnectorStore

        items = ConnectorStore(_db()).list_public()
        return {"items": items, "total": len(items)}

    @app.post("/connectors")
    async def connectors_create(request: Request, body: ConnectorUpsertIn) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.connectors.base import ConnectorError
        from cangqing_product.runtime.connectors.store import ConnectorStore

        if not body.name:
            raise HTTPException(400, "连接器名不能为空")
        db = _db()
        try:
            item = ConnectorStore(db).upsert(
                name=body.name, command=body.command, args=body.args, env=body.env,
                cwd=body.cwd, enabled=body.enabled, timeout_seconds=body.timeout_seconds,
                transport=body.transport, url=body.url, headers=body.headers,
                calls_per_minute=body.calls_per_minute,
            )
        except ConnectorError as e:
            raise HTTPException(400, str(e)) from e
        await _invalidate_connector_runtime(db, body.name)
        _record_admin(db, request, action="connector_create", target=body.name,
                      employee_id="system",
                      detail={"transport": item["transport"], "target": item["url"] or item["command"],
                              "env_keys": item["env_keys"], "header_keys": item["header_keys"]},
                      actor=actor)
        return {"detail": "ok", "connector": item}

    @app.put("/connectors/{name}")
    async def connectors_update(request: Request, name: str, body: ConnectorUpsertIn) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.connectors.base import ConnectorError
        from cangqing_product.runtime.connectors.store import ConnectorStore

        db = _db()
        try:
            item = ConnectorStore(db).upsert(
                name=name, command=body.command, args=body.args, env=body.env,
                cwd=body.cwd, enabled=body.enabled, timeout_seconds=body.timeout_seconds,
                transport=body.transport, url=body.url, headers=body.headers,
                calls_per_minute=body.calls_per_minute,
            )
        except ConnectorError as e:
            raise HTTPException(400, str(e)) from e
        await _invalidate_connector_runtime(db, name)
        _record_admin(db, request, action="connector_update", target=name,
                      employee_id="system",
                      detail={"enabled": body.enabled, "transport": item["transport"],
                              "env_keys": item["env_keys"], "header_keys": item["header_keys"]},
                      actor=actor)
        return {"detail": "ok", "connector": item}

    @app.delete("/connectors/{name}")
    async def connectors_delete(request: Request, name: str) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.connectors.store import ConnectorStore

        db = _db()
        if not ConnectorStore(db).delete(name):
            raise HTTPException(404, "连接器不存在")
        await _invalidate_connector_runtime(db, name)
        _record_admin(db, request, action="connector_delete", target=name,
                      employee_id="system", detail={}, actor=actor)
        return {"detail": "ok"}

    @app.post("/connectors/{name}/test")
    async def connectors_test(request: Request, name: str) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.connectors.mcp import McpConnector
        from cangqing_product.runtime.connectors.store import ConnectorStore

        db = _db()
        store = ConnectorStore(db)
        item = store.get(name)
        if item is None:
            raise HTTPException(404, "连接器不存在")
        cfg = store.runtime_configs().get(name)
        if cfg is None:
            raise HTTPException(400, "连接器已禁用")
        conn = McpConnector(cfg)
        try:
            tools = await conn.list_tools()
        except Exception as e:  # noqa: BLE001 - 测试接口返回安全错误摘要
            raise HTTPException(400, f"连接失败: {type(e).__name__}: {e}") from e
        finally:
            await conn.close()
        _record_admin(db, request, action="connector_test", target=name,
                      employee_id="system",
                      detail={"transport": cfg.transport, "tools": [t.name for t in tools]},
                      actor=actor)
        return {
            "detail": "ok",
            "transport": cfg.transport,
            "calls_per_minute": cfg.calls_per_minute,
            "quota_remaining": conn.quota_remaining(),
            "tools": [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in tools
            ],
        }

    @app.get("/license")
    async def license_status() -> dict[str, Any]:
        from cangqing_product.runtime.kernel.license import LicenseFacade

        status = LicenseFacade.load_configured().status()
        db = _db()
        # 员工位限制的是可上岗员工数量：历史下岗员工不占席位。
        # license 是部署级共享配额：employee_count/remaining_seats 保持全局
        # 口径供顶部席位提示；tenant_active_employees 单独表示当前租户占用，
        # 不能把全局数字当成该租户的项目/员工统计。
        count = db.query("SELECT COUNT(*) FROM employee WHERE status = 'active'")[0][0]
        tenant_count = db.query(
            "SELECT COUNT(*) FROM employee WHERE status = 'active' AND tenant_id = ?",
            (db.tenant_id,),
        )[0][0]
        return {
            **status,
            "employee_count": count,
            "remaining_seats": max(0, int(status["max_employees"]) - int(count)),
            "tenant_active_employees": tenant_count,
        }

    @app.post("/license/import")
    async def license_import(
        request: Request, file: UploadFile = File(...)
    ) -> dict[str, Any]:
        """导入 Ed25519 签名 license；公钥由部署环境固定，不接受上传公钥。"""
        import os
        import tempfile

        from cangqing_product.runtime.kernel.license import (
            Ed25519LicenseVerifier,
            LicenseFacade,
            LicenseVerificationError,
        )

        actor = _require_admin(request)
        path_value = os.environ.get("CQ_LICENSE_FILE", "").strip()
        key_value = os.environ.get("CQ_LICENSE_PUBLIC_KEY", "").strip()
        if not path_value or not key_value:
            raise HTTPException(
                400,
                "未配置 license 装载路径：请设置 CQ_LICENSE_FILE 与 CQ_LICENSE_PUBLIC_KEY",
            )
        raw = await file.read()
        if len(raw) > 256 * 1024:
            raise HTTPException(413, "license 文件不能超过 256KB")
        try:
            claims = Ed25519LicenseVerifier(key_value).verify(raw)
        except LicenseVerificationError as e:
            raise HTTPException(400, str(e)) from e
        target = Path(path_value)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix="license-", suffix=".json", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            os.replace(tmp_name, target)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        db = _db()
        _record_admin(
            db,
            request,
            action="license_import",
            target=str(target),
            employee_id="system",
            detail={
                "sku": claims.sku,
                "seats": claims.seats,
                "customer_id": claims.customer_id,
                "expires_at": claims.expires_at.isoformat(),
            },
            actor=actor,
        )
        facade = LicenseFacade.load_configured()
        count = db.query("SELECT COUNT(*) FROM employee WHERE status = 'active'")[0][0]
        tenant_count = db.query(
            "SELECT COUNT(*) FROM employee WHERE status = 'active' AND tenant_id = ?",
            (db.tenant_id,),
        )[0][0]
        return {
            "detail": "license 已导入",
            "license": {
                **facade.status(),
                "employee_count": count,
                "remaining_seats": max(0, int(facade.max_employees()) - int(count)),
                "tenant_active_employees": tenant_count,
            },
        }

    @app.get("/settings/web")
    async def web_settings_get(request: Request) -> dict[str, Any]:
        _require_admin(request)
        from cangqing_product.runtime.kernel.web import WebSettingsStore

        return WebSettingsStore(_db()).get()

    @app.put("/settings/web")
    async def web_settings_set(request: Request, body: WebSettingsIn) -> dict[str, Any]:
        actor = _require_admin(request)
        from cangqing_product.runtime.kernel.web import WebSettingsStore

        db = _db()
        result = WebSettingsStore(db).save(
            enabled=body.enabled, provider=body.provider, base_url=body.base_url,
            api_key=body.api_key, use_jina_reader=body.use_jina_reader,
            jina_api_key=body.jina_api_key, max_results=body.max_results,
            timeout=body.timeout,
        )
        _record_admin(db, request, action="web_settings", target="web", employee_id=None,
                      detail={"enabled": body.enabled, "provider": body.provider}, actor=actor)
        return result

    @app.post("/settings/web/test")
    async def web_settings_test(request: Request, body: WebTestIn) -> dict[str, Any]:
        _require_admin(request)
        from cangqing_product.runtime.kernel.web import WebToolError, search

        try:
            result = await search(_db(), body.query, 3)
        except WebToolError as e:
            raise HTTPException(400, str(e)) from e
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"搜索失败: {type(e).__name__}: {e}") from e
        if result.get("error"):
            raise HTTPException(502, str(result["error"]))
        return result

    @app.get("/model/status")
    async def model_status() -> dict[str, Any]:
        """只读模型状态：控制台默认模型（不返回密钥）。"""
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError
        from cangqing_product.runtime.kernel.llm.registry import current_provider

        out: dict[str, Any] = {
            "active_provider": current_provider(),
            "source": "database",
            "configured": False,
        }
        try:
            provider = ModelConfigStore(_db()).default_provider()
        except ModelProviderError as e:
            return {**out, "error": str(e)}
        except Exception as e:  # noqa: BLE001 - schema 未初始化时不让状态接口 500
            return {**out, "error": f"模型配置读取失败: {type(e).__name__}"}
        if provider is None:
            return {**out, "error": "未配置默认模型，请在「模型管理」中添加供应商"}
        return {
            **out,
            "configured": True,
            "provider": provider.name,
            "model": provider.default_model,
            "api_base": provider.base_url,
            "api_key_set": bool(provider.api_key),
            "models": provider.models,
            "config_path": None,
        }

    @app.get("/models/templates")
    async def list_model_templates() -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm.model_store import PROVIDER_TEMPLATES

        return {"items": PROVIDER_TEMPLATES, "total": len(PROVIDER_TEMPLATES)}

    @app.get("/models/providers")
    async def list_model_providers() -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

        try:
            items = [p.public() for p in ModelConfigStore(_db()).list()]
        except ModelProviderError as e:
            raise HTTPException(400, str(e)) from e
        return {"items": items, "total": len(items)}

    @app.post("/models/discover")
    async def discover_models(request: Request, body: ModelDiscoverIn) -> dict[str, Any]:
        """不落库的实时模型发现（新建表单用；编辑可传 provider_id 复用旧 Key）。"""
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

        _require_admin(request)
        store = ModelConfigStore(_db())
        base_url = (body.base_url or "").strip()
        api_key = body.api_key
        if body.provider_id:
            current = store.get(body.provider_id)
            if current is None:
                raise HTTPException(404, "模型供应商不存在")
            base_url = base_url or current.base_url
            if api_key is None:
                api_key = store.decrypt_key(current.id)
        if not base_url:
            raise HTTPException(400, "请先填写 Base URL")
        try:
            models = store.discover_models(base_url, api_key)
        except ModelProviderError as e:
            raise HTTPException(400, str(e)) from e
        return {"models": models, "total": len(models)}

    @app.post("/models/providers")
    async def create_model_provider(request: Request, body: ModelProviderIn) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

        actor = _require_admin(request)
        try:
            provider = ModelConfigStore(_db()).create(
                name=body.name,
                template_id=body.template_id,
                base_url=body.base_url,
                api_key=body.api_key,
                models=body.models,
                default_model=body.default_model,
                protocol=body.protocol,
                enabled=body.enabled,
            )
        except ModelProviderError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(
            _db(),
            request,
            action="model_provider_create",
            target=provider.id,
            employee_id="system",
            detail={
                "name": provider.name,
                "template_id": provider.template_id,
                "base_url": provider.base_url,
                "models": provider.models,
            },
            actor=actor,
        )
        return {"provider": provider.public()}

    @app.put("/models/providers/{provider_id}")
    async def update_model_provider(
        request: Request, provider_id: str, body: ModelProviderUpdateIn
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

        actor = _require_admin(request)
        try:
            provider = ModelConfigStore(_db()).update(
                provider_id,
                name=body.name,
                base_url=body.base_url,
                api_key=body.api_key,
                models=body.models,
                default_model=body.default_model,
                enabled=body.enabled,
            )
        except ModelProviderError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(
            _db(),
            request,
            action="model_provider_update",
            target=provider.id,
            employee_id="system",
            detail={
                "name": provider.name,
                "base_url": provider.base_url,
                "default_model": provider.default_model,
                "enabled": provider.enabled,
            },
            actor=actor,
        )
        return {"provider": provider.public()}

    @app.delete("/models/providers/{provider_id}")
    async def delete_model_provider(request: Request, provider_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

        actor = _require_admin(request)
        try:
            ModelConfigStore(_db()).delete(provider_id)
        except ModelProviderError as e:
            raise HTTPException(404, str(e)) from e
        _record_admin(
            _db(),
            request,
            action="model_provider_delete",
            target=provider_id,
            employee_id="system",
            detail={},
            actor=actor,
        )
        return {"detail": "ok"}

    @app.post("/models/providers/{provider_id}/refresh")
    async def refresh_model_provider(request: Request, provider_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

        actor = _require_admin(request)
        try:
            models = ModelConfigStore(_db()).fetch_models(provider_id)
        except ModelProviderError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(
            _db(),
            request,
            action="model_models_refresh",
            target=provider_id,
            employee_id="system",
            detail={"models": models},
            actor=actor,
        )
        return {"provider_id": provider_id, "models": models}

    @app.post("/models/providers/{provider_id}/test")
    async def test_model_provider(request: Request, provider_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

        actor = _require_admin(request)
        try:
            result = ModelConfigStore(_db()).test_connection(provider_id)
        except ModelProviderError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(
            _db(),
            request,
            action="model_test",
            target=provider_id,
            employee_id="system",
            detail={"ok": result.get("ok"), "models": result.get("models", [])[:20]},
            actor=actor,
        )
        return result

    @app.post("/models/providers/{provider_id}/default")
    async def set_default_model(
        request: Request, provider_id: str, body: ModelDefaultIn
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore, ModelProviderError

        actor = _require_admin(request)
        try:
            provider = ModelConfigStore(_db()).set_default(provider_id, body.model)
        except ModelProviderError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(
            _db(),
            request,
            action="model_default",
            target=provider.id,
            employee_id="system",
            detail={"model": provider.default_model},
            actor=actor,
        )
        return {"provider": provider.public()}

    @app.get("/knowledge/sources")
    async def knowledge_sources(request: Request, employee_id: str) -> dict[str, Any]:
        _require_admin(request)
        db = _db()
        row = _get_employee_row(db, employee_id)
        if row is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        pack = (_loads(row[5]).get("pack") or {})
        knowledge = pack.get("knowledge") or {}
        return {
            "employee_id": employee_id,
            "library": knowledge.get("library"),
            "onboarding": knowledge.get("onboarding"),
        }

    @app.post("/knowledge/search")
    async def knowledge_search(request: Request, body: KnowledgeSearchIn) -> dict[str, Any]:
        _require_admin(request)
        db = _db()
        if _get_employee_row(db, body.employee_id) is None:
            raise HTTPException(404, f"员工不存在: {body.employee_id}")
        from cangqing_product.runtime.storage.vector import get_vector_store

        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        knowledge = KnowledgeStore(db)
        store = get_vector_store(db=db, tenant_id=knowledge.tenant_id)
        trace: dict[str, Any] = {}
        hits = knowledge.search(body.employee_id, body.query, top_k=body.top_k, trace=trace)
        items = [
            {
                "id": hit["id"],
                "score": hit["score"],
                "file": hit["file"],
                "doc_id": hit["doc_id"],
                "chunk": hit["chunk"],
                "kind": hit["kind"],
                "heading_path": hit["heading_path"],
                "locator": hit["locator"],
                "excerpt": hit["text"][:300],
            }
            for hit in hits
        ]
        return {
            "backend": store.backend,
            "items": items,
            "total": len(items),
            "retrieval": trace,
        }

    @app.get("/knowledge/documents")
    async def knowledge_documents(
        request: Request,
        employee_id: str,
        folder_id: str | None = None,
        keyword: str = "",
        page: int = 1,
        page_size: int = 10,
    ) -> dict[str, Any]:
        _require_admin(request)
        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        store = KnowledgeStore(db)
        page = max(1, int(page or 1))
        page_size = max(1, min(int(page_size or 10), 100))
        items, total = store.query_documents(
            employee_id,
            folder_id=folder_id,
            keyword=keyword,
            page=page,
            page_size=page_size,
        )
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
            "all_total": store.count_documents(employee_id),
        }

    @app.get("/knowledge/documents/{doc_id}")
    async def knowledge_document_detail(
        request: Request, employee_id: str, doc_id: str
    ) -> dict[str, Any]:
        _require_admin(request)
        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        doc = KnowledgeStore(db).get_document(doc_id)
        if doc is None or str(doc["employee_id"]) != employee_id:
            raise HTTPException(404, "知识文档不存在")
        return {
            "id": doc["id"],
            "employee_id": doc["employee_id"],
            "filename": doc["filename"],
            "source": doc["source"],
            "folder_id": doc["folder_id"],
            "chars": len(str(doc["content"] or "")),
            "chunk_count": doc["chunk_count"],
            "content": doc["content"],
        }

    @app.get("/knowledge/documents/{doc_id}/download")
    async def knowledge_document_download(request: Request, employee_id: str, doc_id: str) -> Response:
        _require_admin(request)
        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        doc = KnowledgeStore(db).get_document(doc_id)
        if doc is None or str(doc["employee_id"]) != employee_id:
            raise HTTPException(404, "知识文档不存在")
        filename = Path(str(doc["filename"] or "download")).name
        if doc["source"] == "project_file" and doc["project_id"] and doc["source_path"]:
            try:
                from cangqing_product.runtime.kernel.projects import ProjectStore

                raw = ProjectStore(db).file_path(
                    str(doc["project_id"]), str(doc["source_path"])
                ).read_bytes()
            except Exception:  # noqa: BLE001 - 原始文件不可用时回退已入库文本
                raw = str(doc["content"] or "").encode("utf-8")
        else:
            raw = str(doc["content"] or "").encode("utf-8")
        from urllib.parse import quote

        encoded = quote(filename)
        ascii_stem = Path(filename).stem.encode("ascii", "ignore").decode("ascii").strip(" .")
        ascii_name = (ascii_stem or "download") + Path(filename).suffix
        disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"
        media_type = guess_type(filename)[0] or "application/octet-stream"
        if media_type.startswith("text/"):
            media_type = f"{media_type}; charset=utf-8"
        return Response(
            content=raw,
            media_type=media_type,
            headers={"Content-Disposition": disposition},
        )

    @app.get("/knowledge/folders")
    async def knowledge_folders(request: Request, employee_id: str) -> dict[str, Any]:
        _require_admin(request)
        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        items = KnowledgeStore(db).list_folders(employee_id)
        return {"items": items, "total": len(items)}

    @app.post("/knowledge/folders")
    async def knowledge_folder_create(
        request: Request, body: KnowledgeFolderIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        if _get_employee_row(db, body.employee_id) is None:
            raise HTTPException(404, f"员工不存在: {body.employee_id}")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        store = KnowledgeStore(db)
        try:
            folder = store.create_folder(body.employee_id, body.name, body.parent_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        _record_admin(
            db,
            request,
            action="knowledge_folder_create",
            target=folder["id"],
            employee_id=body.employee_id,
            detail={
                "name": folder["name"],
                "parent_id": folder["parent_id"],
                "depth": folder["depth"],
            },
            actor=actor,
        )
        return {"folder": folder, "items": store.list_folders(body.employee_id)}

    @app.delete("/knowledge/folders/{folder_id}")
    async def knowledge_folder_delete(
        request: Request, folder_id: str, employee_id: str
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        store = KnowledgeStore(db)
        result = store.delete_folder(employee_id, folder_id)
        if result is None:
            raise HTTPException(404, "知识库目录不存在")
        _record_admin(
            db,
            request,
            action="knowledge_folder_delete",
            target=folder_id,
            employee_id=employee_id,
            detail=result,
            actor=actor,
        )
        return {"detail": "ok", **result}

    @app.post("/knowledge/documents/{doc_id}/move")
    async def knowledge_document_move(
        request: Request, doc_id: str, body: KnowledgeMoveIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        if _get_employee_row(db, body.employee_id) is None:
            raise HTTPException(404, f"员工不存在: {body.employee_id}")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        store = KnowledgeStore(db)
        try:
            moved = store.move_document(body.employee_id, doc_id, body.folder_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if moved is None:
            raise HTTPException(404, "知识文档不存在")
        _record_admin(
            db,
            request,
            action="knowledge_document_move",
            target=doc_id,
            employee_id=body.employee_id,
            detail={
                "filename": moved["filename"],
                "folder_id": moved["folder_id"],
            },
            actor=actor,
        )
        return {"detail": "ok", **moved}

    @app.post("/knowledge/upload")
    async def knowledge_upload(
        request: Request,
        employee_id: str = Form(...),
        file: UploadFile = File(...),
        folder_id: str = Form(""),
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        if _get_employee_row(db, employee_id) is None:
            raise HTTPException(404, f"员工不存在: {employee_id}")
        filename = Path(file.filename or "upload.md").name
        if Path(filename).suffix.lower() not in (".md", ".txt"):
            raise HTTPException(400, "仅支持 .md / .txt 文本知识文档")
        raw = await file.read()
        if len(raw) > 2 * 1024 * 1024:
            raise HTTPException(413, "知识文档不能超过 2MB")
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as e:
            raise HTTPException(400, "知识文档必须为 UTF-8 文本") from e
        if not content.strip():
            raise HTTPException(400, "知识文档不能为空")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        store = KnowledgeStore(db)
        folder_id = str(folder_id or "").strip()
        if folder_id and store.get_folder(employee_id, folder_id) is None:
            raise HTTPException(400, "知识库目录不存在")
        doc = store.add_chunked_document(
            employee_id,
            filename,
            content,
            source="upload",
            ingest_status="indexing",
            folder_id=folder_id,
        )
        try:
            store.index_document_vectors(employee_id, doc["id"])
            store.set_ingest_state(doc["id"], "ready")
        except Exception as e:  # noqa: BLE001 - 索引失败清理半成品并回给控制台
            store.mark_project_document_failed(doc["id"], str(e) or type(e).__name__)
            raise HTTPException(
                500, f"知识索引失败：{type(e).__name__}: {e}"
            ) from e
        doc = store.get_document(doc["id"]) or doc
        documents = store.list_documents(employee_id)
        count = len(documents)
        _record_admin(
            db,
            request,
            action="knowledge_upload",
            target=employee_id,
            employee_id=employee_id,
            detail={
                "filename": filename,
                "chars": len(content),
                "documents": count,
                "chunks": int(doc.get("chunk_count") or 0),
                "folder_id": folder_id,
            },
            actor=actor,
        )
        return {"document": doc, "documents": documents, "indexed": count}

    @app.post("/knowledge/rebuild")
    async def knowledge_rebuild(request: Request, body: KnowledgeRebuildIn) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        if _get_employee_row(db, body.employee_id) is None:
            raise HTTPException(404, f"员工不存在: {body.employee_id}")
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        store = KnowledgeStore(db)
        count = store.rebuild_vectors(body.employee_id, rechunk=True)
        try:
            from cangqing_product.runtime.kernel.knowledge.migrate import mark_collection_ready

            mark_collection_ready(
                db,
                tenant_id=store.tenant_id,
                employee_id=body.employee_id,
                documents=count,
                chunks=store.count_chunks(body.employee_id),
            )
        except Exception:  # noqa: BLE001 - 状态记录不阻断重建响应
            pass
        _record_admin(
            db,
            request,
            action="knowledge_rebuild",
            target=body.employee_id,
            employee_id=body.employee_id,
            detail={"documents": count},
            actor=actor,
        )
        return {
            "employee_id": body.employee_id,
            "indexed": count,
            "chunks": store.count_chunks(body.employee_id),
            "documents": store.list_documents(body.employee_id),
        }

    @app.delete("/knowledge/documents/{doc_id}")
    async def knowledge_delete(request: Request, doc_id: str) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

        store = KnowledgeStore(db)
        employee_id = store.delete_document(doc_id)
        if employee_id is None:
            raise HTTPException(404, "知识文档不存在")
        count = len(store.list_documents(employee_id))
        _record_admin(
            db,
            request,
            action="knowledge_delete",
            target=doc_id,
            employee_id=employee_id,
            detail={"documents": count},
            actor=actor,
        )
        return {"detail": "ok", "employee_id": employee_id, "indexed": count}

    # ------------------------------------------------------ 检索配置（embedding/向量库）
    @app.get("/knowledge/retrieval")
    async def knowledge_retrieval_get(request: Request) -> dict[str, Any]:
        _require_admin(request)
        db = _db()
        from cangqing_product.runtime.kernel.knowledge import keyword_index
        from cangqing_product.runtime.kernel.knowledge.migrate import get_reindex_state
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
        from cangqing_product.runtime.kernel.llm.embeddings import embedding_backend
        from cangqing_product.runtime.storage.vector import get_vector_store

        data = RetrievalSettingsStore(db).get()
        store = get_vector_store(db=db)
        data["embedding"]["active"] = embedding_backend(db)
        data["vector"]["active_backend"] = store.backend
        data["vector"]["healthy"] = store.healthy()
        data["keyword"] = keyword_index.status(db)
        data["reindex"] = get_reindex_state(db, tenant_id=db.tenant_id)
        return data

    @app.put("/knowledge/retrieval")
    async def knowledge_retrieval_save(
        request: Request, body: RetrievalSettingsIn
    ) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        from cangqing_product.runtime.kernel.knowledge import keyword_index
        from cangqing_product.runtime.kernel.knowledge.migrate import get_reindex_state
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
        from cangqing_product.runtime.kernel.llm.embeddings import embedding_backend
        from cangqing_product.runtime.storage.vector import get_vector_store

        try:
            data = RetrievalSettingsStore(db).save(**body.model_dump())
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        store = get_vector_store(db=db)
        data["embedding"]["active"] = embedding_backend(db)
        data["vector"]["active_backend"] = store.backend
        data["vector"]["healthy"] = store.healthy()
        data["keyword"] = keyword_index.status(db)
        data["reindex"] = get_reindex_state(db, tenant_id=db.tenant_id)
        data["needs_rebuild"] = True
        _record_admin(
            db,
            request,
            action="knowledge_retrieval",
            target="retrieval",
            detail={
                "embedding_provider": body.embedding_provider,
                "embedding_model": body.embedding_model,
                "vector_backend": body.vector_backend,
                "hybrid_enabled": body.hybrid_enabled,
                "rerank_enabled": body.rerank_enabled,
            },
            actor=actor,
        )
        return data

    @app.post("/knowledge/retrieval/test")
    async def knowledge_retrieval_test(
        request: Request, body: RetrievalTestIn
    ) -> dict[str, Any]:
        _require_admin(request)
        db = _db()
        from cangqing_product.runtime.kernel.knowledge import keyword_index
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
        from cangqing_product.runtime.kernel.llm.embeddings import (
            embedding_backend,
            get_embedding_model,
        )
        from cangqing_product.runtime.storage.vector import get_vector_store

        model = get_embedding_model(db)
        started = time.monotonic()
        try:
            vectors = model.embed([body.text])
        except Exception as e:  # noqa: BLE001 - 外部/本地嵌入错误显式回给控制台
            raise HTTPException(
                502, f"嵌入模型调用失败: {type(e).__name__}: {e}"
            ) from e
        elapsed = int((time.monotonic() - started) * 1000)
        store = get_vector_store(db=db)
        rerank_cfg = RetrievalSettingsStore(db).rerank()
        return {
            "embedding": {
                "active": embedding_backend(db),
                "dim": len(vectors[0]) if vectors else 0,
                "ms": elapsed,
            },
            "vector": {"backend": store.backend, "healthy": store.healthy()},
            "keyword": keyword_index.status(db),
            "rerank": {
                "enabled": rerank_cfg["enabled"],
                "configured": bool(rerank_cfg["api_url"]),
                "api_key_set": rerank_cfg["api_key_set"],
            },
        }

    @app.post("/knowledge/rebuild-all")
    async def knowledge_rebuild_all(request: Request) -> dict[str, Any]:
        actor = _require_admin(request)
        db = _db()
        from cangqing_product.runtime.kernel.knowledge import keyword_index
        from cangqing_product.runtime.kernel.knowledge.migrate import migrate_to_chroma

        summary = migrate_to_chroma(db, force=True, tenant_id=db.tenant_id)
        keyword_entries = keyword_index.count(db)
        _record_admin(
            db,
            request,
            action="knowledge_rebuild_all",
            target="all",
            detail={
                "employees": summary["collections"],
                "documents": summary["documents"],
                "keyword_entries": keyword_entries,
                "failed": len(summary["failed"]),
            },
            actor=actor,
        )
        return {
            "employees": summary["collections"],
            "indexed": summary["documents"],
            "keyword_entries": keyword_entries,
            "chunks": summary["chunks"],
            "failed": summary["failed"],
        }
