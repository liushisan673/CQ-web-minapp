"""知题 AI 消费端个人资料：年级绑定与基础信息（migration 069）。

消费端网页/小程序共用统一账号（按 user_id 隔离），年级注册/首次登录时必须选择、
可在「我的」页修改。积分、会员、消费记录等计费能力尚未落地，本模块不返回任何
伪造数值；未就绪能力由前端显示「暂未开通」。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from cangqing_product.identity import gateway_actor

#: 默认年级选项：知题 AI 面向初高中教育场景，仅保留初中/高中六档
#: （运营/部署可用 CQ_CONSUMER_GRADE_OPTIONS 覆盖为 JSON 数组）。
DEFAULT_GRADE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("junior_1", "初中一年级"),
    ("junior_2", "初中二年级"),
    ("junior_3", "初中三年级"),
    ("senior_1", "高中一年级"),
    ("senior_2", "高中二年级"),
    ("senior_3", "高中三年级"),
)


def grade_options() -> list[dict[str, str]]:
    """当前生效的年级选项列表（value/label 成对）。"""
    raw = str(os.environ.get("CQ_CONSUMER_GRADE_OPTIONS", "") or "").strip()
    if raw:
        parsed = _parse_grade_options_env(raw)
        if parsed:
            return parsed
    return [{"value": value, "label": label} for value, label in DEFAULT_GRADE_OPTIONS]


def _parse_grade_options_env(raw: str) -> list[dict[str, str]]:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        data = None
    if isinstance(data, list):
        items: list[dict[str, str]] = []
        for entry in data:
            if isinstance(entry, str) and entry.strip():
                value = entry.strip()
                items.append({"value": value, "label": value})
            elif isinstance(entry, dict):
                value = str(entry.get("value") or "").strip()
                label = str(entry.get("label") or value).strip()
                if value:
                    items.append({"value": value, "label": label or value})
        if items:
            return items
    # 逗号分隔兜底：value 与 label 相同
    items = [
        {"value": part.strip(), "label": part.strip()}
        for part in raw.split(",")
        if part.strip()
    ]
    return items


def grade_is_valid(grade: str) -> bool:
    value = str(grade or "").strip()
    if not value:
        return False
    return any(item["value"] == value for item in grade_options())


def grade_label(grade: str) -> str:
    value = str(grade or "").strip()
    for item in grade_options():
        if item["value"] == value:
            return item["label"]
    return ""


def profile_user_id(tenant_id: str, actor: str) -> str:
    """把网关注入的账号解析为统一 user_id（数据库/环境变量账号一致）。"""
    try:
        from cangqing_product.runtime.services.auth import resolve_directory_user

        item = resolve_directory_user(tenant_id, actor)
        if item and item.get("user_id"):
            return str(item["user_id"])
    except Exception:  # noqa: BLE001 - 目录不可用时退回用户名
        pass
    return str(actor or "")


def _profile_db(tenant_id: str):
    from cangqing_product.runtime.storage.db import Database

    return Database(tenant_id=tenant_id)


def get_consumer_grade(tenant_id: str, user_id: str) -> str:
    """读取用户已绑定的年级；未绑定/表未就绪时返回空字符串（不阻断认证）。"""
    key = str(user_id or "").strip()
    if not key:
        return ""
    try:
        db = _profile_db(tenant_id)
        rows = db.query(
            "SELECT grade FROM consumer_profile WHERE tenant_id = ? AND user_id = ?",
            (db.tenant_id, key),
        )
        return str(rows[0][0] or "") if rows else ""
    except Exception:  # noqa: BLE001 - 未迁移 069 时不阻断登录/me
        return ""


def get_consumer_profile(tenant_id: str, user_id: str) -> dict[str, Any]:
    key = str(user_id or "").strip()
    db = _profile_db(tenant_id)
    try:
        rows = db.query(
            "SELECT grade, updated_at FROM consumer_profile "
            "WHERE tenant_id = ? AND user_id = ?",
            (db.tenant_id, key),
        )
    except Exception as exc:  # noqa: BLE001 - 表未迁移时给出可行动提示
        raise HTTPException(
            503, "个人资料存储不可用，请确认已执行 migration 069"
        ) from exc
    if not rows:
        return {"grade": "", "updated_at": None}
    return {"grade": str(rows[0][0] or ""), "updated_at": rows[0][1]}


def set_consumer_grade(
    tenant_id: str, user_id: str, grade: str, *, db: Any = None,
) -> str:
    """校验并写入年级绑定（幂等 upsert），返回规范化后的 value。"""
    value = str(grade or "").strip()
    if not grade_is_valid(value):
        raise ValueError("请选择有效的年级")
    key = str(user_id or "").strip()
    if not key:
        raise ValueError("缺少用户标识")
    now = datetime.now(timezone.utc).isoformat()
    database = db if db is not None else _profile_db(tenant_id)
    tenant = getattr(database, "tenant_id", None) or tenant_id
    database.execute(
        "INSERT INTO consumer_profile (tenant_id, user_id, grade, created_at, updated_at) "
        "VALUES (?,?,?,?,?) "
        "ON CONFLICT (tenant_id, user_id) DO UPDATE SET "
        "grade = excluded.grade, updated_at = excluded.updated_at",
        (tenant, key, value, now, now),
    )
    return value


class ConsumerProfileIn(BaseModel):
    grade: str = Field(min_length=1, max_length=32)


def _profile_payload(tenant_id: str, actor: str) -> dict[str, Any]:
    user_id = profile_user_id(tenant_id, actor)
    directory: dict[str, Any] = {}
    try:
        from cangqing_product.runtime.services.auth import resolve_directory_user

        directory = resolve_directory_user(tenant_id, actor) or {}
    except Exception:  # noqa: BLE001
        directory = {}
    profile = get_consumer_profile(tenant_id, user_id)
    grade = str(profile.get("grade") or "")
    return {
        "user_id": user_id,
        "username": actor,
        "display_name": str(directory.get("display_name") or actor),
        "grade": grade,
        "grade_label": grade_label(grade),
        "grade_bound": bool(grade),
        "grade_options": grade_options(),
        "updated_at": profile.get("updated_at"),
    }


def create_consumer_router() -> APIRouter:
    """消费端个人资料 API（挂在产品服务，经 gateway 注入身份）。"""
    router = APIRouter()

    @router.get("/api/consumer/grade-options")
    async def consumer_grade_options() -> dict[str, Any]:
        return {"items": grade_options()}

    @router.get("/api/consumer/profile")
    async def consumer_profile(request: Request) -> dict[str, Any]:
        actor, _role, tenant = gateway_actor(request)
        return _profile_payload(tenant, actor)

    @router.put("/api/consumer/profile")
    async def update_consumer_profile(
        body: ConsumerProfileIn, request: Request,
    ) -> dict[str, Any]:
        actor, _role, tenant = gateway_actor(request)
        user_id = profile_user_id(tenant, actor)
        try:
            set_consumer_grade(tenant, user_id, body.grade)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - 表未迁移/存储异常
            raise HTTPException(
                503, "个人资料存储不可用，请确认已执行 migration 069"
            ) from exc
        payload = _profile_payload(tenant, actor)
        return {"detail": "ok", "profile": payload}

    return router
