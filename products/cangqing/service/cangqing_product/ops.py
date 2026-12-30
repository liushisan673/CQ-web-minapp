"""知题 AI 运营管理端后端（B3-1 最小闭环）。

独立运营身份与会话：
- 独立账号表 ``ops_account`` / 角色表 ``ops_role`` / 会话表 ``ops_session``；
- 独立 HttpOnly Cookie ``cq_ops_session``，不与租户控制台 ``cq_session``、
  消费端会话共用；
- 后端双重校验（运营会话 + 权限码），前端隐藏菜单不作为安全边界。

当前仅落地 O0 最小闭环：登录/登出/当前账号/改密/再验证/登录设备/登录记录、
权限目录、系统状态与工作台概览占位；O1–O6 业务接口后续按阶段复用
``products/cangqing/service`` 既有领域逻辑实现（不再复制租户控制台页面）。

CLI：
    python -m cangqing_product.ops create-admin --username opsadmin
    python -m cangqing_product.ops reset-password --username opsadmin
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

OPS_SESSION_COOKIE = "cq_ops_session"
DEFAULT_SESSION_TTL_SECONDS = 8 * 3600
DEFAULT_REAUTH_TTL_SECONDS = 300
DEFAULT_MAX_FAILURES = 8
DEFAULT_LOCK_SECONDS = 900
DEFAULT_FAILURE_WINDOW_SECONDS = 300
DEFAULT_SUPER_ROLE = "super_admin"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,64}$")
MIN_PASSWORD_LENGTH = 8

#: 权限目录（代码常驻，不建表；``GET /api/ops/permissions`` 返回）。
PERMISSION_GROUPS: tuple[dict[str, Any], ...] = (
    {
        "key": "ops_identity",
        "label": "运营身份与权限",
        "items": (
            {"code": "ops.audit.read", "name": "查看审计中心", "description": "运营操作审计/计费审计/登录记录只读查询", "dangerous": False},
            {"code": "ops.account.manage", "name": "运营账号管理", "description": "新建/停用/启用/重置密码/强制下线运营账号", "dangerous": True},
            {"code": "ops.role.manage", "name": "运营角色与权限管理", "description": "自定义角色与权限矩阵变更", "dangerous": True},
            {"code": "ops.job.read", "name": "查看后台任务", "description": "只读查看后台任务状态/事件/死信", "dangerous": False},
            {"code": "ops.job.manage", "name": "后台任务死信处置", "description": "死信人工重放与恢复扫描", "dangerous": True},
        ),
    },
    {
        "key": "agents",
        "label": "智能体与路由",
        "items": (
            {"code": "ops.agent.read", "name": "查看内部智能体运营", "description": "查看内部智能体运营列表/详情/分类标签", "dangerous": False},
            {"code": "ops.agent.manage", "name": "内部智能体运营配置", "description": "内部元数据/上下架/暂停/版本发布", "dangerous": True},
            {"code": "ops.agent.emergency_manage", "name": "内部智能体紧急停用", "description": "最高优先级安全停用与解除", "dangerous": True},
            {"code": "ops.routing.read", "name": "查看路由策略", "description": "查看内部路由策略", "dangerous": False},
            {"code": "ops.routing.manage", "name": "路由策略管理", "description": "编辑/启停内部路由策略", "dangerous": True},
            {"code": "ops.mcp.read", "name": "查看平台 MCP", "description": "查看平台 MCP 配置与工具白名单", "dangerous": False},
            {"code": "ops.mcp.manage", "name": "平台 MCP 管理", "description": "配置/测试/发布/停用平台 MCP", "dangerous": True},
            {"code": "ops.mcp.emergency_manage", "name": "平台 MCP 紧急停用", "description": "平台 MCP 紧急停用与解除", "dangerous": True},
        ),
    },
    {
        "key": "channel",
        "label": "渠道与内容",
        "items": (
            {"code": "ops.endconfig.read", "name": "查看端配置", "description": "查看端配置草稿/版本", "dangerous": False},
            {"code": "ops.endconfig.manage", "name": "编辑端配置草稿", "description": "保存/放弃端配置草稿", "dangerous": False},
            {"code": "ops.endconfig.publish", "name": "发布端配置", "description": "发布/回滚端配置", "dangerous": True},
            {"code": "ops.announcement.read", "name": "查看公告", "description": "查看平台公告", "dangerous": False},
            {"code": "ops.announcement.manage", "name": "公告管理", "description": "新建/编辑/发布/下线/归档公告", "dangerous": True},
            {"code": "ops.notification.read", "name": "查看通知", "description": "查看个人通知批次与统计", "dangerous": False},
            {"code": "ops.notification.manage", "name": "通知管理", "description": "创建/发送个人通知", "dangerous": True},
            {"code": "ops.channel.read", "name": "查看微信渠道", "description": "查看微信 AI 渠道配置与状态摘要", "dangerous": False},
            {"code": "ops.channel.manage", "name": "微信渠道管理", "description": "配置/测试/启停微信 AI 渠道", "dangerous": True},
        ),
    },
    {
        "key": "analytics",
        "label": "经营分析",
        "items": (
            {"code": "ops.analytics.read", "name": "查看经营分析", "description": "查看经营分析面板", "dangerous": False},
            {"code": "ops.analytics.export", "name": "导出经营分析", "description": "导出经营分析数据（脱敏、留审计）", "dangerous": False},
        ),
    },
    {
        "key": "billing",
        "label": "计费运营",
        "items": (
            {"code": "billing.read", "name": "查看计费运营", "description": "只读查看定价/规则/套餐/渠道/账户/订单/退款/对账/模拟器", "dangerous": False},
            {"code": "billing.pricing.manage", "name": "定价与规则管理", "description": "价格版本/模型倍率/资源定价/计费规则", "dangerous": True},
            {"code": "billing.product.manage", "name": "会员套餐与积分规则管理", "description": "会员套餐/积分规则版本与上下架", "dangerous": True},
            {"code": "billing.payment.manage", "name": "支付渠道与订单处置", "description": "支付渠道配置、查单/重放履约/关单", "dangerous": True},
            {"code": "billing.account.adjust", "name": "账户调整", "description": "后台发放/扣除/补偿（只生成批次与流水）", "dangerous": True},
            {"code": "billing.refund.review", "name": "退款申请审核", "description": "审核用户退款申请：通过或拒绝（拒绝须填写原因）；不含支付退款执行", "dangerous": True},
            {"code": "billing.refund.execute", "name": "退款执行", "description": "直接发起退款、执行支付渠道退款、重试与查看执行结果；不含审核用户申请", "dangerous": True},
            {"code": "billing.refund.deadletter", "name": "退款异常处理", "description": "查询退款/计费死信任务、人工重试与标记已处理（不直接修改账务结果）", "dangerous": True},
            {"code": "billing.refund.manage", "name": "退款综合管理", "description": "综合管理退款审核/发起/执行/异常处理（包含上述细粒度权限）", "dangerous": True},
            {"code": "billing.reconciliation.manage", "name": "对账管理", "description": "对账导入/差异处置/关闭批次", "dangerous": True},
            {"code": "billing.report.read", "name": "查看计费报表", "description": "查看计费报表与成本毛利", "dangerous": False},
            {"code": "billing.audit.read", "name": "查看计费审计", "description": "查看计费审计记录", "dangerous": False},
        ),
    },
    {
        "key": "users",
        "label": "用户运营",
        "items": (
            {"code": "ops.user.read", "name": "查看用户运营", "description": "脱敏查看用户列表/详情（不含私人会话/文件/Core 数据）", "dangerous": False},
            {"code": "ops.user.manage", "name": "用户状态管理", "description": "封禁/解封/强制下线/注销处理", "dangerous": True},
            {"code": "ops.user.pii.read", "name": "查看完整手机号", "description": "查看用户完整手机号（需审计）", "dangerous": True},
            {"code": "ops.user.erase", "name": "消费端数据清理", "description": "高风险：删除及消费端数据清理（不触达 Core）", "dangerous": True},
            {"code": "ops.privacy.read", "name": "查看隐私协议", "description": "查看隐私协议版本与接受记录", "dangerous": False},
            {"code": "ops.privacy.manage", "name": "隐私协议管理", "description": "编辑/发布隐私协议版本", "dangerous": True},
            {"code": "ops.feedback.read", "name": "查看用户反馈", "description": "查看用户反馈列表/详情", "dangerous": False},
            {"code": "ops.feedback.manage", "name": "处理用户反馈", "description": "反馈状态流转、备注与补偿联动", "dangerous": False},
            {"code": "ops.compliance.read", "name": "查看内容合规", "description": "查看脱敏风险队列与处置记录", "dangerous": False},
            {"code": "ops.compliance.manage", "name": "处置内容合规", "description": "合规队列处置留痕", "dangerous": True},
            {"code": "ops.minor_mode.read", "name": "查看未成年人模式配置", "description": "查看未成年人模式受限功能配置与版本", "dangerous": False},
            {"code": "ops.minor_mode.manage", "name": "未成年人模式配置管理", "description": "配置/发布未成年人模式受限功能策略", "dangerous": True},
        ),
    },
    {
        "key": "knowledge",
        "label": "知识库管理",
        "items": (
            {"code": "ops.knowledge.read", "name": "查看知识场景", "description": "查看场景/知识库/文档/版本/任务/健康/检索测试", "dangerous": False},
            {"code": "ops.knowledge.manage", "name": "知识场景管理", "description": "创建/编辑/启停/归档场景和知识库、配置 Schema 与检索策略", "dangerous": True},
            {"code": "ops.knowledge.process", "name": "知识加工处理", "description": "上传文档、发起/重试加工、重建索引、处理加工任务", "dangerous": True},
            {"code": "ops.knowledge.bind_agent", "name": "Agent 场景授权", "description": "创建/撤销 Agent 场景授权与知识访问模式", "dangerous": True},
            {"code": "ops.knowledge.delete", "name": "知识资产删除", "description": "真正删除文档及不可逆清理（不自动授予 read/manage）", "dangerous": True},
        ),
    },
    {
        "key": "models",
        "label": "模型管理",
        "items": (
            {"code": "ops.model.read", "name": "查看模型管理", "description": "查看模型供应商/模型清单/默认模型", "dangerous": False},
            {"code": "ops.model.manage", "name": "模型管理", "description": "配置供应商/模型/默认模型/测试/发现刷新（凭证只写不回显）", "dangerous": True},
        ),
    },
    {
        "key": "files",
        "label": "文件管理",
        "items": (
            {"code": "ops.file.read", "name": "查看文件管理", "description": "查看水印策略/文件策略/导出任务/存储概览", "dangerous": False},
            {"code": "ops.file.manage", "name": "文件策略管理", "description": "配置文件策略与水印草稿（不展示私人文件正文）", "dangerous": True},
            {"code": "ops.file.publish", "name": "水印策略发布", "description": "发布/回滚输出文件水印策略", "dangerous": True},
        ),
    },
    {
        "key": "education",
        "label": "内容运营（教育内容）",
        "items": (
            {"code": "ops.education.read", "name": "查看教育内容", "description": "查看题库/图库素材/教材课标/模板提示词/抽检配置", "dangerous": False},
            {"code": "ops.education.manage", "name": "教育内容管理", "description": "编辑/导入/上下架教育内容", "dangerous": True},
            {"code": "ops.education.review", "name": "内容抽检处置", "description": "内容抽检与问题处置留痕", "dangerous": True},
            {"code": "ops.education.config", "name": "教育内容与外部能力配置", "description": "配置学科范围/外部 AI 能力供应商/版权图元规则", "dangerous": True},
        ),
    },
)

ALL_PERMISSION_CODES: tuple[str, ...] = tuple(
    item["code"] for group in PERMISSION_GROUPS for item in group["items"]
)


def _truthy(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, str(default))))
    except ValueError:
        return default


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat()


def _to_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _session_ttl() -> int:
    return _env_int("CQ_OPS_SESSION_TTL", DEFAULT_SESSION_TTL_SECONDS)


def _reauth_ttl() -> int:
    return _env_int("CQ_OPS_REAUTH_TTL", DEFAULT_REAUTH_TTL_SECONDS)


def _max_failures() -> int:
    return _env_int("CQ_OPS_LOGIN_MAX_FAILURES", DEFAULT_MAX_FAILURES)


def _lock_seconds() -> int:
    return _env_int("CQ_OPS_LOGIN_LOCK_SECONDS", DEFAULT_LOCK_SECONDS)


def _failure_window_seconds() -> int:
    return _env_int("CQ_OPS_LOGIN_FAILURE_WINDOW", DEFAULT_FAILURE_WINDOW_SECONDS)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    host = forwarded or (request.client.host if request.client else "")
    return host[:120]


def _mask_ip(ip: str) -> str:
    if not ip:
        return ""
    if ":" in ip:
        parts = [part for part in ip.split(":") if part]
        return f"{':'.join(parts[:2])}::" if len(parts) >= 2 else "***"
    parts = ip.split(".")
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.*.*"
    return "***"


def _client_ua(request: Request) -> str:
    return request.headers.get("user-agent", "")[:200]


@contextmanager
def _ops_db():
    from cangqing_product.runtime.storage.db import Database

    db = Database()
    try:
        yield db
    finally:
        try:
            db.close()
        except Exception:  # noqa: BLE001
            pass


def _seed_builtin_roles(db: Any) -> None:
    now = _iso()
    db.execute(
        "INSERT INTO ops_role "
        "(role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?) ON CONFLICT (role_id) DO NOTHING",
        (
            DEFAULT_SUPER_ROLE,
            "超级管理员",
            "内置超级运营角色，拥有全部运营权限",
            json.dumps(["*"]),
            1,
            now,
            now,
        ),
    )


def create_ops_account(
    db: Any,
    *,
    username: str,
    password: str,
    display_name: str = "",
    role_id: str = DEFAULT_SUPER_ROLE,
    must_change_password: bool = True,
    created_by: str = "system",
) -> dict[str, Any]:
    """创建运营账号（CLI/测试复用）；不返回密码哈希。"""
    from cangqing_product.runtime.services.auth import hash_password

    username = username.strip()
    if not USERNAME_RE.fullmatch(username):
        raise ValueError("用户名仅支持 2-64 位字母、数字及 ._-")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"密码至少 {MIN_PASSWORD_LENGTH} 位")
    _seed_builtin_roles(db)
    role_rows = db.query("SELECT 1 FROM ops_role WHERE role_id = ?", (role_id,))
    if not role_rows:
        raise ValueError(f"运营角色不存在: {role_id}")
    existing = db.query("SELECT 1 FROM ops_account WHERE username = ?", (username,))
    if existing:
        raise ValueError("运营账号已存在")
    account_id = uuid.uuid4().hex
    now = _iso()
    db.execute(
        "INSERT INTO ops_account "
        "(account_id, username, display_name, password_hash, role_id, status, "
        "must_change_password, failed_attempts, created_by, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            account_id,
            username,
            display_name.strip() or username,
            hash_password(password),
            role_id,
            "active",
            1 if must_change_password else 0,
            0,
            created_by,
            now,
            now,
        ),
    )
    return {
        "account_id": account_id,
        "username": username,
        "display_name": display_name.strip() or username,
        "role_id": role_id,
        "must_change_password": bool(must_change_password),
    }


def reset_ops_password(
    db: Any,
    *,
    username: str,
    new_password: str,
    must_change_password: bool = True,
) -> str:
    """重置运营账号密码并吊销全部会话，返回 account_id。"""
    from cangqing_product.runtime.services.auth import hash_password

    if len(new_password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"密码至少 {MIN_PASSWORD_LENGTH} 位")
    rows = db.query("SELECT account_id FROM ops_account WHERE username = ?", (username,))
    if not rows:
        raise ValueError("运营账号不存在")
    account_id = str(rows[0][0])
    now = _iso()
    db.execute(
        "UPDATE ops_account SET password_hash = ?, must_change_password = ?, "
        "password_changed_at = ?, failed_attempts = 0, locked_until = NULL, updated_at = ? "
        "WHERE account_id = ?",
        (hash_password(new_password), 1 if must_change_password else 0, now, now, account_id),
    )
    db.execute(
        "UPDATE ops_session SET revoked_at = ?, revoke_reason = 'password_reset' "
        "WHERE account_id = ? AND revoked_at IS NULL",
        (now, account_id),
    )
    return account_id


def _account_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "account_id": str(row[0]),
        "username": str(row[1]),
        "display_name": str(row[2] or ""),
        "password_hash": str(row[3] or ""),
        "role_id": str(row[4] or ""),
        "status": str(row[5] or ""),
        "must_change_password": bool(row[6]),
        "failed_attempts": int(row[7] or 0),
        "locked_until": row[8],
        "last_login_at": row[9],
        "last_login_ip": str(row[10] or ""),
    }


def _find_account(db: Any, username: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT account_id, username, display_name, password_hash, role_id, status, "
        "must_change_password, failed_attempts, locked_until, last_login_at, last_login_ip "
        "FROM ops_account WHERE username = ?",
        (username,),
    )
    return _account_dict(rows[0]) if rows else None


def _role_permissions(db: Any, role_id: str) -> tuple[str, list[str]]:
    rows = db.query("SELECT name, permissions_json FROM ops_role WHERE role_id = ?", (role_id,))
    if not rows:
        return "", []
    role_name = str(rows[0][0] or "")
    try:
        parsed = json.loads(str(rows[0][1] or "[]"))
    except (TypeError, ValueError):
        parsed = []
    permissions = [str(item) for item in parsed] if isinstance(parsed, list) else []
    if "*" in permissions:
        permissions = list(ALL_PERMISSION_CODES)
    return role_name, permissions


def _public_user(db: Any, account: dict[str, Any]) -> dict[str, Any]:
    role_name, permissions = _role_permissions(db, account["role_id"])
    return {
        "account_id": account["account_id"],
        "username": account["username"],
        "display_name": account["display_name"] or account["username"],
        "role_names": [role_name] if role_name else [],
        "role_label": role_name,
        "permissions": permissions,
        "must_change_password": account["must_change_password"],
        "status": account["status"],
    }


def _set_session_cookie(response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        key=OPS_SESSION_COOKIE,
        value=token,
        max_age=max_age,
        path="/",
        httponly=True,
        secure=_truthy("CQ_OPS_COOKIE_SECURE", False),
        samesite=os.environ.get("CQ_OPS_COOKIE_SAMESITE", "lax"),
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=OPS_SESSION_COOKIE,
        path="/",
        secure=_truthy("CQ_OPS_COOKIE_SECURE", False),
        samesite=os.environ.get("CQ_OPS_COOKIE_SAMESITE", "lax"),
    )


def _unauthorized(detail: str = "未登录或会话已过期，请重新登录") -> JSONResponse:
    return JSONResponse({"detail": detail, "code": "unauthorized"}, status_code=401)


def _password_change_required() -> JSONResponse:
    return JSONResponse(
        {"detail": "首次登录需先修改初始密码", "code": "password_change_required"},
        status_code=403,
    )


def _forbidden(detail: str = "缺少所需运营权限") -> JSONResponse:
    return JSONResponse({"detail": detail, "code": "forbidden"}, status_code=403)


def _storage_unavailable() -> JSONResponse:
    return JSONResponse(
        {"detail": "运营身份/会话存储不可用，请确认已执行 migration 070"},
        status_code=503,
    )


def _audit(
    db: Any,
    request: Request,
    *,
    account_id: str = "",
    account_name: str = "",
    action: str,
    target_type: str = "",
    target_id: str = "",
    before: Any = None,
    after: Any = None,
    reason: str = "",
    result: str = "success",
    error_summary: str = "",
) -> None:
    try:
        db.execute(
            "INSERT INTO ops_audit_log "
            "(audit_id, account_id, account_name, action, target_type, target_id, "
            "before_json, after_json, reason, result, error_summary, ip, user_agent, "
            "request_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                uuid.uuid4().hex,
                account_id,
                account_name,
                action,
                target_type,
                target_id,
                "" if before is None else json.dumps(before, ensure_ascii=False, default=str),
                "" if after is None else json.dumps(after, ensure_ascii=False, default=str),
                reason[:500],
                result,
                error_summary[:500],
                _client_ip(request),
                _client_ua(request),
                request.headers.get("x-request-id", "")[:64],
                _iso(),
            ),
        )
    except Exception:  # noqa: BLE001 - 审计失败不阻断已通过校验的主流程
        pass


def _record_attempt(db: Any, username: str, ip: str, result: str, reason: str = "") -> None:
    try:
        db.execute(
            "INSERT INTO ops_login_attempt (attempt_id, username, ip, result, reason, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (uuid.uuid4().hex, username[:64], ip[:120], result, reason[:120], _iso()),
        )
    except Exception:  # noqa: BLE001
        pass


def _current_session(
    db: Any, request: Request
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    token = request.cookies.get(OPS_SESSION_COOKIE, "")
    if not token:
        return None, _unauthorized()
    now = _now()
    rows = db.query(
        "SELECT s.session_id, s.account_id, s.expires_at, s.revoked_at, s.last_seen_at, "
        "a.username, a.display_name, a.role_id, a.status, a.must_change_password, "
        "a.password_hash, a.failed_attempts, a.locked_until, a.last_login_at, a.last_login_ip "
        "FROM ops_session s JOIN ops_account a ON a.account_id = s.account_id "
        "WHERE s.token_hash = ?",
        (_hash_token(token),),
    )
    if not rows:
        return None, _unauthorized()
    row = rows[0]
    expires_at = _to_dt(row[2])
    revoked_at = row[3]
    if revoked_at is not None or expires_at is None or expires_at <= now:
        return None, _unauthorized()
    account = {
        "account_id": str(row[1]),
        "username": str(row[5]),
        "display_name": str(row[6] or ""),
        "role_id": str(row[7] or ""),
        "status": str(row[8] or ""),
        "must_change_password": bool(row[9]),
        "password_hash": str(row[10] or ""),
        "failed_attempts": int(row[11] or 0),
        "locked_until": row[12],
        "last_login_at": row[13],
        "last_login_ip": str(row[14] or ""),
    }
    if account["status"] != "active":
        return None, JSONResponse(
            {"detail": "运营账号已停用，请联系超级管理员", "code": "account_disabled"},
            status_code=403,
        )
    session_id = str(row[0])
    last_seen = _to_dt(row[4])
    if last_seen is None or (now - last_seen).total_seconds() > 60:
        try:
            db.execute(
                "UPDATE ops_session SET last_seen_at = ? WHERE session_id = ?",
                (_iso(now), session_id),
            )
        except Exception:  # noqa: BLE001
            pass
    return {"session_id": session_id, "account": account}, None


def _system_status() -> dict[str, Any]:
    from cangqing_product.runtime.storage.db import CURRENT_VERSION

    from cangqing_product.billing import billing_mode as _current_billing_mode

    billing_mode = _current_billing_mode()
    module_keys = (
        "agent_ops",
        "routing",
        "mcp",
        "models",
        "channel",
        "analytics",
        "end_config",
        "announcements",
        "notifications",
        "users",
        "privacy",
        "feedback",
        "compliance",
        "billing",
        "reports",
        "audit",
        "ops_accounts",
        "knowledge",
    )
    modules: dict[str, bool] = {key: False for key in module_keys}
    # 已落地模块如实标记；其余 O1–O6 业务模块接口未实现前保持未开通。
    modules["agent_ops"] = True
    modules["audit"] = True
    modules["ops_accounts"] = True
    modules["end_config"] = True
    modules["announcements"] = True
    modules["notifications"] = True
    modules["privacy"] = True
    modules["models"] = True
    modules["analytics"] = True
    modules["users"] = True
    modules["feedback"] = True
    modules["knowledge"] = True
    modules["routing"] = True
    modules["mcp"] = True
    modules["channel"] = True
    modules["files"] = True
    return {
        "billing_mode": billing_mode,
        "modules": modules,
        "version": "0.1.0",
        "migration_version": CURRENT_VERSION,
        "health": {"status": "ok"},
    }


def _permission_catalog() -> dict[str, Any]:
    groups = [
        {
            "key": group["key"],
            "label": group["label"],
            "items": [dict(item) for item in group["items"]],
        }
        for group in PERMISSION_GROUPS
    ]
    flat = [dict(item) for group in PERMISSION_GROUPS for item in group["items"]]
    return {"items": flat, "groups": groups}


class OpsLoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)
    totp: str | None = Field(default=None, max_length=32)


class OpsPasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class OpsReauthIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    totp: str | None = Field(default=None, max_length=32)


def create_ops_router() -> APIRouter:
    """运营端 O0 接口（挂在产品服务 BFF，独立 ``cq_ops_session`` 会话）。"""
    router = APIRouter()

    @router.post("/api/ops/auth/login")
    async def ops_login(body: OpsLoginIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import verify_password

        username = body.username.strip()
        ip = _client_ip(request)
        try:
            with _ops_db() as db:
                now = _now()
                account = _find_account(db, username)
                if account is None:
                    _record_attempt(db, username, ip, "failed", "unknown_user")
                    _audit(
                        db, request, account_name=username, action="ops.auth.login",
                        target_type="ops_account", target_id=username,
                        result="failed", error_summary="invalid_credentials",
                    )
                    return JSONResponse({"detail": "账号或密码错误"}, status_code=401)
                if account["status"] != "active":
                    _record_attempt(db, username, ip, "failed", "account_disabled")
                    return JSONResponse(
                        {"detail": "运营账号已停用，请联系超级管理员"},
                        status_code=403,
                    )
                locked_until = _to_dt(account["locked_until"])
                if locked_until is not None and locked_until > now:
                    retry_after = max(1, int((locked_until - now).total_seconds()))
                    _record_attempt(db, username, ip, "locked", "account_locked")
                    return JSONResponse(
                        {"detail": f"失败次数过多，请 {retry_after} 秒后再试", "code": "account_locked"},
                        status_code=429,
                        headers={"Retry-After": str(retry_after)},
                    )
                window_start = _iso(now - timedelta(seconds=_failure_window_seconds()))
                recent = db.query(
                    "SELECT COUNT(*) FROM ops_login_attempt "
                    "WHERE username = ? AND result = 'failed' AND created_at > ?",
                    (username, window_start),
                )
                if int(recent[0][0] or 0) >= _max_failures():
                    retry_after = _failure_window_seconds()
                    _record_attempt(db, username, ip, "locked", "rate_limited")
                    return JSONResponse(
                        {"detail": f"失败次数过多，请 {retry_after} 秒后再试", "code": "rate_limited"},
                        status_code=429,
                        headers={"Retry-After": str(retry_after)},
                    )
                if not verify_password(body.password, account["password_hash"]):
                    failed_attempts = account["failed_attempts"] + 1
                    if failed_attempts >= _max_failures():
                        locked_at = now + timedelta(seconds=_lock_seconds())
                        db.execute(
                            "UPDATE ops_account SET failed_attempts = ?, locked_until = ?, "
                            "updated_at = ? WHERE account_id = ?",
                            (failed_attempts, _iso(locked_at), _iso(now), account["account_id"]),
                        )
                    else:
                        db.execute(
                            "UPDATE ops_account SET failed_attempts = ?, updated_at = ? "
                            "WHERE account_id = ?",
                            (failed_attempts, _iso(now), account["account_id"]),
                        )
                    _record_attempt(db, username, ip, "failed", "invalid_credentials")
                    _audit(
                        db, request, account_id=account["account_id"], account_name=username,
                        action="ops.auth.login", target_type="ops_account",
                        target_id=account["account_id"], result="failed",
                        error_summary="invalid_credentials",
                    )
                    return JSONResponse({"detail": "账号或密码错误"}, status_code=401)

                # 登录成功：重置失败计数、创建服务端会话
                ttl = _session_ttl()
                token = secrets.token_urlsafe(32)
                session_id = uuid.uuid4().hex
                expires_at = now + timedelta(seconds=ttl)
                db.execute(
                    "UPDATE ops_account SET failed_attempts = 0, locked_until = NULL, "
                    "last_login_at = ?, last_login_ip = ?, updated_at = ? WHERE account_id = ?",
                    (_iso(now), ip, _iso(now), account["account_id"]),
                )
                db.execute(
                    "INSERT INTO ops_session "
                    "(session_id, account_id, token_hash, ip, user_agent, created_at, "
                    "last_seen_at, expires_at) VALUES (?,?,?,?,?,?,?,?)",
                    (
                        session_id,
                        account["account_id"],
                        _hash_token(token),
                        ip,
                        _client_ua(request),
                        _iso(now),
                        _iso(now),
                        _iso(expires_at),
                    ),
                )
                _record_attempt(db, username, ip, "success", "ok")
                _audit(
                    db, request, account_id=account["account_id"], account_name=username,
                    action="ops.auth.login", target_type="ops_account",
                    target_id=account["account_id"],
                    after={"session_id": session_id},
                )
                public_user = _public_user(db, account)
                response = JSONResponse(
                    {
                        "detail": "ok",
                        "user": public_user,
                        "must_change_password": public_user["must_change_password"],
                    }
                )
                _set_session_cookie(response, token, ttl)
                return response
        except Exception as exc:  # noqa: BLE001
            return _storage_unavailable() if "ops_" in str(exc).lower() or "no such table" in str(exc).lower() else JSONResponse(
                {"detail": f"登录失败：{exc.__class__.__name__}"}, status_code=503
            )

    @router.get("/api/ops/auth/me")
    async def ops_me(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    # /me 未登录返回 200（与前端约定一致：后端可用但未登录，不当作接口未开通）
                    if error.status_code == 401:
                        return JSONResponse(
                            {"auth_enabled": True, "authenticated": False, "user": None}
                        )
                    return error
                assert context is not None
                return JSONResponse(
                    {
                        "auth_enabled": True,
                        "authenticated": True,
                        "user": _public_user(db, context["account"]),
                        "system": _system_status(),
                    }
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/auth/logout")
    async def ops_logout(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                token = request.cookies.get(OPS_SESSION_COOKIE, "")
                account_id = ""
                account_name = ""
                if token:
                    rows = db.query(
                        "SELECT s.session_id, s.account_id, a.username FROM ops_session s "
                        "JOIN ops_account a ON a.account_id = s.account_id "
                        "WHERE s.token_hash = ?",
                        (_hash_token(token),),
                    )
                    if rows:
                        session_id, account_id, account_name = str(rows[0][0]), str(rows[0][1]), str(rows[0][2])
                        db.execute(
                            "UPDATE ops_session SET revoked_at = ?, revoke_reason = 'logout' "
                            "WHERE session_id = ? AND revoked_at IS NULL",
                            (_iso(), session_id),
                        )
                _audit(
                    db, request, account_id=account_id, account_name=account_name,
                    action="ops.auth.logout", target_type="ops_account", target_id=account_id,
                )
        except Exception:  # noqa: BLE001
            pass
        response = JSONResponse({"detail": "ok"})
        _clear_session_cookie(response)
        return response

    @router.post("/api/ops/auth/password")
    async def ops_change_password(body: OpsPasswordIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import hash_password, verify_password

        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                account = context["account"]
                if not verify_password(body.current_password, account["password_hash"]):
                    return JSONResponse({"detail": "当前密码不正确"}, status_code=400)
                if body.new_password == body.current_password:
                    return JSONResponse({"detail": "新密码不能与当前密码相同"}, status_code=400)
                now = _iso()
                db.execute(
                    "UPDATE ops_account SET password_hash = ?, must_change_password = 0, "
                    "password_changed_at = ?, failed_attempts = 0, locked_until = NULL, "
                    "updated_at = ? WHERE account_id = ?",
                    (hash_password(body.new_password), now, now, account["account_id"]),
                )
                db.execute(
                    "UPDATE ops_session SET revoked_at = ?, revoke_reason = 'password_changed' "
                    "WHERE account_id = ? AND session_id <> ? AND revoked_at IS NULL",
                    (now, account["account_id"], context["session_id"]),
                )
                _audit(
                    db, request, account_id=account["account_id"], account_name=account["username"],
                    action="ops.auth.password_change", target_type="ops_account",
                    target_id=account["account_id"],
                )
                return JSONResponse({"detail": "密码已修改"})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/auth/reauth")
    async def ops_reauth(body: OpsReauthIn, request: Request) -> JSONResponse:
        from cangqing_product.runtime.services.auth import verify_password

        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                account = context["account"]
                if not verify_password(body.password, account["password_hash"]):
                    return JSONResponse({"detail": "当前密码不正确"}, status_code=400)
                token = secrets.token_urlsafe(32)
                ttl = _reauth_ttl()
                now = _now()
                db.execute(
                    "INSERT INTO ops_reauth_token "
                    "(token_id, account_id, token_hash, purpose, expires_at, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        uuid.uuid4().hex,
                        account["account_id"],
                        _hash_token(token),
                        "sensitive_action",
                        _iso(now + timedelta(seconds=ttl)),
                        _iso(now),
                    ),
                )
                _audit(
                    db, request, account_id=account["account_id"], account_name=account["username"],
                    action="ops.auth.reauth", target_type="ops_account",
                    target_id=account["account_id"],
                )
                return JSONResponse({"token": token, "expires_in": ttl})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/auth/sessions")
    async def ops_sessions(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                account = context["account"]
                if account["must_change_password"]:
                    return _password_change_required()
                rows = db.query(
                    "SELECT session_id, ip, user_agent, created_at, last_seen_at, expires_at "
                    "FROM ops_session WHERE account_id = ? AND revoked_at IS NULL AND expires_at > ? "
                    "ORDER BY created_at DESC",
                    (account["account_id"], _iso()),
                )
                items = [
                    {
                        "session_id": str(row[0]),
                        "ip": _mask_ip(str(row[1] or "")),
                        "user_agent": str(row[2] or ""),
                        "created_at": row[3],
                        "last_seen_at": row[4],
                        "expires_at": row[5],
                        "current": str(row[0]) == context["session_id"],
                    }
                    for row in rows
                ]
                return JSONResponse({"items": items})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.delete("/api/ops/auth/sessions/{session_id}")
    async def ops_revoke_session(session_id: str, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                account = context["account"]
                if account["must_change_password"]:
                    return _password_change_required()
                cur = db.execute(
                    "UPDATE ops_session SET revoked_at = ?, revoke_reason = 'user_revoke' "
                    "WHERE session_id = ? AND account_id = ? AND revoked_at IS NULL",
                    (_iso(), session_id, account["account_id"]),
                )
                if int(getattr(cur, "rowcount", 0) or 0) == 0:
                    return JSONResponse({"detail": "会话不存在或已失效"}, status_code=404)
                _audit(
                    db, request, account_id=account["account_id"], account_name=account["username"],
                    action="ops.auth.session_revoke", target_type="ops_session",
                    target_id=session_id,
                )
                response = JSONResponse({"detail": "ok"})
                if session_id == context["session_id"]:
                    _clear_session_cookie(response)
                return response
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/auth/sessions/revoke-others")
    async def ops_revoke_other_sessions(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                account = context["account"]
                if account["must_change_password"]:
                    return _password_change_required()
                cur = db.execute(
                    "UPDATE ops_session SET revoked_at = ?, revoke_reason = 'user_revoke_others' "
                    "WHERE account_id = ? AND session_id <> ? AND revoked_at IS NULL",
                    (_iso(), account["account_id"], context["session_id"]),
                )
                revoked = int(getattr(cur, "rowcount", 0) or 0)
                _audit(
                    db, request, account_id=account["account_id"], account_name=account["username"],
                    action="ops.auth.sessions_revoke_others", target_type="ops_account",
                    target_id=account["account_id"], after={"revoked": revoked},
                )
                return JSONResponse({"detail": "ok", "revoked": revoked})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/auth/login-attempts")
    async def ops_login_attempts(
        request: Request,
        username: str | None = None,
        result: str | None = None,
        start: str | None = None,
        end: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                account = context["account"]
                if account["must_change_password"]:
                    return _password_change_required()
                _role_name, permissions = _role_permissions(db, account["role_id"])
                if "ops.audit.read" not in permissions:
                    return _forbidden("缺少权限码：ops.audit.read")
                clauses = ["1=1"]
                params: list[Any] = []
                if username:
                    clauses.append("LOWER(username) LIKE ?")
                    params.append(f"%{username.strip().lower()}%")
                if result:
                    clauses.append("result = ?")
                    params.append(result.strip())
                if start:
                    start_dt = _to_dt(start)
                    if start_dt is None:
                        return JSONResponse({"detail": "开始时间格式不正确"}, status_code=400)
                    clauses.append("created_at >= ?")
                    params.append(_iso(start_dt))
                if end:
                    end_dt = _to_dt(end)
                    if end_dt is None:
                        return JSONResponse({"detail": "结束时间格式不正确"}, status_code=400)
                    clauses.append("created_at <= ?")
                    params.append(_iso(end_dt))
                where = " WHERE " + " AND ".join(clauses)
                page_no = max(1, int(page or 1))
                size = max(1, min(int(page_size or 20), 100))
                total_rows = db.query(
                    f"SELECT COUNT(*) FROM ops_login_attempt{where}", params,
                )
                total = int(total_rows[0][0]) if total_rows else 0
                rows = db.query(
                    "SELECT attempt_id, username, ip, result, reason, created_at "
                    f"FROM ops_login_attempt{where} ORDER BY created_at DESC, attempt_id DESC "
                    "LIMIT ? OFFSET ?",
                    [*params, size, (page_no - 1) * size],
                )
                items = [
                    {
                        "attempt_id": str(row[0]),
                        "username": str(row[1] or ""),
                        "ip": _mask_ip(str(row[2] or "")),
                        "result": str(row[3] or ""),
                        "reason": str(row[4] or ""),
                        "created_at": row[5],
                    }
                    for row in rows
                ]
                return JSONResponse(
                    {
                        "items": items,
                        "total": total,
                        "page": page_no,
                        "page_size": size,
                    }
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/permissions")
    async def ops_permissions(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                if context["account"]["must_change_password"]:
                    return _password_change_required()
                return JSONResponse(_permission_catalog())
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/system/status")
    async def ops_system_status(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                if context["account"]["must_change_password"]:
                    return _password_change_required()
                return JSONResponse(_system_status())
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/dashboard/overview")
    async def ops_dashboard_overview(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                if context["account"]["must_change_password"]:
                    return _password_change_required()
                # 指标数据依赖 O1/O2/O4 业务接口；当前如实返回空结构，不填假 0。
                return JSONResponse({"available": False, "items": [], "metrics": {}})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    return router


# ------------------------------------------------------------------ CLI
def _prompt_or_generate_password(provided: str | None) -> tuple[str, bool]:
    if provided:
        return provided, False
    password = secrets.token_urlsafe(12)
    return password, True


def _cli_create_admin(args: argparse.Namespace) -> int:
    with _ops_db() as db:
        db.init()
        password, generated = _prompt_or_generate_password(args.password)
        try:
            account = create_ops_account(
                db,
                username=args.username,
                password=password,
                display_name=args.display_name or args.username,
                role_id=args.role,
                must_change_password=not args.no_force_change,
                created_by="cli",
            )
        except ValueError as exc:
            print(json.dumps({"detail": str(exc)}, ensure_ascii=False))
            return 1
        result: dict[str, Any] = {
            "detail": "ok",
            "account": account,
            "migration_version": None,
        }
        from cangqing_product.runtime.storage.db import CURRENT_VERSION

        result["migration_version"] = CURRENT_VERSION
        if generated:
            result["generated_password"] = password
        print(json.dumps(result, ensure_ascii=False))
        return 0


def _cli_reset_password(args: argparse.Namespace) -> int:
    with _ops_db() as db:
        db.init()
        password, generated = _prompt_or_generate_password(args.password)
        try:
            account_id = reset_ops_password(
                db,
                username=args.username,
                new_password=password,
                must_change_password=not args.no_force_change,
            )
        except ValueError as exc:
            print(json.dumps({"detail": str(exc)}, ensure_ascii=False))
            return 1
        result: dict[str, Any] = {
            "detail": "ok",
            "account_id": account_id,
            "username": args.username,
        }
        if generated:
            result["generated_password"] = password
        print(json.dumps(result, ensure_ascii=False))
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cangqing_product.ops",
        description="知题 AI 运营端账号管理 CLI（不写入默认弱密码）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-admin", help="创建运营账号（默认 super_admin 角色）")
    create.add_argument("--username", required=True)
    create.add_argument("--display-name", default="")
    create.add_argument("--password", default=None, help="不传则生成随机密码并仅展示一次")
    create.add_argument("--role", default=DEFAULT_SUPER_ROLE)
    create.add_argument("--no-force-change", action="store_true")
    create.set_defaults(func=_cli_create_admin)

    reset = sub.add_parser("reset-password", help="重置运营账号密码并吊销其全部会话")
    reset.add_argument("--username", required=True)
    reset.add_argument("--password", default=None, help="不传则生成随机密码并仅展示一次")
    reset.add_argument("--no-force-change", action="store_true")
    reset.set_defaults(func=_cli_reset_password)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
