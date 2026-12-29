"""知题 AI 隐私协议、接受记录与设备管理（B9-1 · migration 075）。

消费端：
- ``GET /api/privacy/documents/{doc_type}/current``（登录前公开读取当前生效版本）
- ``GET /api/privacy/documents/{doc_type}/versions/{version}``（历史只读）
- ``POST/GET /api/privacy/consents``（已登录，接受记录幂等）
- ``POST /api/devices/register``、``GET /api/devices``、``DELETE /api/devices/{device_id}``

运营端（供 O7 内容运营后续页面复用，B9-1 后端先行）：
- ``GET/POST /api/ops/privacy-documents``、``GET/PATCH/DELETE /api/ops/privacy-documents/{doc_id}``
- ``POST /api/ops/privacy-documents/{doc_id}/publish``
- ``GET /api/ops/privacy-documents/{doc_type}/versions``
- ``GET /api/ops/privacy-consents``

边界：只保存最小必要设备字段（设备标识仅存哈希，不返回原始标识/IP）；
协议版本独立不覆盖；不伪造协议文本；不修改 Core。
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

PRIVACY_DOC_TYPES = (
    "privacy_policy",
    "user_agreement",
    "third_party_services",
    "personal_info_collection_list",
    "device_info_notice",
)
DOC_TYPE_PATTERN = "^(" + "|".join(PRIVACY_DOC_TYPES) + ")$"


def _iso(dt: datetime | None = None) -> str:
    return (dt or datetime.now(timezone.utc)).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _mask_ip(request: Request) -> str:
    ip = request.client.host if request.client else ""
    if not ip:
        return ""
    if ":" in ip:
        parts = [part for part in ip.split(":") if part]
        return f"{':'.join(parts[:2])}::" if len(parts) >= 2 else "***"
    parts = ip.split(".")
    if len(parts) == 4:
        return f"{parts[0]}.{parts[1]}.*.*"
    return "***"


def _hash_text(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _doc_dict(row: Any, *, public: bool = False) -> dict[str, Any]:
    item = dict(zip(
        (
            "doc_id", "doc_type", "version", "title", "content", "content_format",
            "effective_at", "status", "change_summary", "created_by", "published_by",
            "published_at", "created_at", "updated_at",
        ),
        row,
    ))
    if public:
        item.pop("created_by", None)
        item.pop("published_by", None)
    return item


_DOC_COLUMNS = (
    "doc_id, doc_type, version, title, content, content_format, effective_at, status, "
    "change_summary, created_by, published_by, published_at, created_at, updated_at"
)


def _clean_model(value: Any) -> str:
    # 去掉系统附带硬件代号（如 "iPhone 15 Pro <iPhone16,1>"），保留面向用户的型号
    return re.sub(r"<[^>]*>", "", str(value or "")).strip()


def _device_label(item: dict[str, Any]) -> str:
    os_label = " ".join(
        part for part in (str(item.get("os_name") or "").strip(), str(item.get("os_version") or "").strip())
        if part
    )
    model = _clean_model(item.get("device_model"))
    if str(item.get("client_type") or "") == "miniapp":
        parts = [model or "微信小程序", os_label]
        return " · ".join(part for part in parts if part) or "微信小程序"
    browser = " ".join(
        part for part in (
            str(item.get("browser_name") or "").strip(),
            str(item.get("browser_version") or "").strip(),
        )
        if part
    )
    parts = [browser, os_label]
    label = " · ".join(part for part in parts if part)
    return label or model or "网页浏览器"


def _device_dict(row: Any) -> dict[str, Any]:
    item = dict(zip(
        (
            "device_id", "client_type", "device_type", "device_model", "os_name",
            "os_version", "browser_name", "browser_version", "app_version",
            "first_seen_at", "last_seen_at", "status", "consent_version",
        ),
        row,
    ))
    item["device_label"] = _device_label(item)
    return item


def _current_document(db: Any, doc_type: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {_DOC_COLUMNS} FROM privacy_document "
        "WHERE doc_type = ? AND status = 'published' AND effective_at <= ? "
        "ORDER BY effective_at DESC, published_at DESC, created_at DESC LIMIT 1",
        (doc_type, _iso()),
    )
    if not rows:
        return None
    return _doc_dict(rows[0], public=True)


def _find_document(db: Any, doc_id: str) -> dict[str, Any] | None:
    rows = db.query(
        f"SELECT {_DOC_COLUMNS} FROM privacy_document WHERE doc_id = ? LIMIT 1",
        (doc_id,),
    )
    return _doc_dict(rows[0]) if rows else None


def _ops_guard(db: Any, request: Request, permission: str) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    from cangqing_product.ops import (
        _current_session,
        _forbidden,
        _password_change_required,
        _role_permissions,
    )

    session, error = _current_session(db, request)
    if error is not None:
        return None, error
    assert session is not None
    if session["account"]["must_change_password"]:
        return None, _password_change_required()
    _role_name, permissions = _role_permissions(db, session["account"]["role_id"])
    if permission not in permissions:
        return None, _forbidden()
    return session, None


class ConsentIn(BaseModel):
    doc_type: str = Field(pattern=DOC_TYPE_PATTERN)
    doc_version: str = Field(min_length=1, max_length=64)
    client_type: str = Field(default="web", pattern="^(web|miniapp)$")


class DeviceRegisterIn(BaseModel):
    client_type: str = Field(default="web", pattern="^(web|miniapp)$")
    device_key: str | None = Field(default=None, max_length=256)
    device_type: str | None = Field(default=None, max_length=32)
    device_model: str | None = Field(default=None, max_length=120)
    os_name: str | None = Field(default=None, max_length=64)
    os_version: str | None = Field(default=None, max_length=64)
    browser_name: str | None = Field(default=None, max_length=64)
    browser_version: str | None = Field(default=None, max_length=64)
    app_version: str | None = Field(default=None, max_length=64)
    consent_version: str | None = Field(default=None, max_length=64)


class OpsDocIn(BaseModel):
    doc_type: str = Field(pattern=DOC_TYPE_PATTERN)
    version: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1)
    content_format: str = Field(default="markdown", pattern="^(markdown|plain)$")
    effective_at: str | None = Field(default=None, max_length=64)
    change_summary: str | None = Field(default=None, max_length=500)


class OpsDocPatchIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    content: str | None = Field(default=None, min_length=1)
    content_format: str | None = Field(default=None, pattern="^(markdown|plain)$")
    effective_at: str | None = Field(default=None, max_length=64)
    change_summary: str | None = Field(default=None, max_length=500)


class OpsPublishIn(BaseModel):
    effective_at: str | None = Field(default=None, max_length=64)
    reason: str | None = Field(default=None, max_length=200)


def _authed(request: Request) -> tuple[Any, str, str, str]:
    from cangqing_product.consumer import profile_user_id
    from cangqing_product.identity import gateway_actor
    from cangqing_product.runtime.storage.db import Database

    actor, _role, tenant = gateway_actor(request)
    db = Database(tenant_id=tenant)
    user_id = profile_user_id(tenant, actor)
    return db, tenant, actor, user_id


def create_consumer_privacy_router() -> APIRouter:
    router = APIRouter()

    # ------------------------------------------------ 消费端：协议文档（公开读取）
    @router.get("/api/privacy/documents/{doc_type}/current")
    async def privacy_document_current(doc_type: str) -> JSONResponse:
        if doc_type not in PRIVACY_DOC_TYPES:
            return JSONResponse({"detail": "未知的协议文档类型"}, status_code=400)
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        try:
            item = _current_document(db, doc_type)
        except Exception:  # noqa: BLE001 - 075 未迁移
            return JSONResponse(
                {"detail": "协议存储不可用，请确认已执行 migration 075"}, status_code=503,
            )
        if item is None:
            return JSONResponse(
                {
                    "detail": "当前协议文档暂未发布",
                    "code": "privacy_document_not_found",
                },
                status_code=404,
            )
        return JSONResponse({"document": item})

    @router.get("/api/privacy/documents/{doc_type}/versions/{version}")
    async def privacy_document_version(doc_type: str, version: str) -> JSONResponse:
        if doc_type not in PRIVACY_DOC_TYPES:
            return JSONResponse({"detail": "未知的协议文档类型"}, status_code=400)
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        rows = db.query(
            f"SELECT {_DOC_COLUMNS} FROM privacy_document "
            "WHERE doc_type = ? AND version = ? AND status <> 'draft' LIMIT 1",
            (doc_type, version),
        )
        if not rows:
            return JSONResponse({"detail": "协议版本不存在"}, status_code=404)
        return JSONResponse({"document": _doc_dict(rows[0], public=True)})

    # ------------------------------------------------ 消费端：接受记录
    @router.post("/api/privacy/consents")
    async def privacy_accept_consent(body: ConsentIn, request: Request) -> JSONResponse:
        db, _tenant, _actor, user_id = _authed(request)
        if not user_id:
            return JSONResponse({"detail": "未登录或登录状态已失效"}, status_code=401)
        try:
            current = _current_document(db, body.doc_type)
        except Exception:  # noqa: BLE001
            return JSONResponse(
                {"detail": "协议存储不可用，请确认已执行 migration 075"}, status_code=503,
            )
        if current is None:
            return JSONResponse(
                {"detail": "当前协议文档暂未发布", "code": "privacy_document_not_found"},
                status_code=404,
            )
        if str(current.get("version") or "") != body.doc_version:
            return JSONResponse(
                {
                    "detail": "协议已更新，请重新查看并确认当前生效版本",
                    "code": "privacy_version_outdated",
                    "current_version": current.get("version"),
                },
                status_code=409,
            )
        rows = db.query(
            "SELECT consent_id, doc_type, doc_version, client_type, accepted_at, action "
            "FROM privacy_consent_record "
            "WHERE user_id = ? AND doc_type = ? AND doc_version = ? LIMIT 1",
            (user_id, body.doc_type, body.doc_version),
        )
        if rows:
            existing = dict(zip(
                ("consent_id", "doc_type", "doc_version", "client_type", "accepted_at", "action"),
                rows[0],
            ))
            return JSONResponse({"detail": "已记录", "consent": existing, "duplicate": True})
        now = _iso()
        consent_id = uuid.uuid4().hex
        db.execute(
            "INSERT INTO privacy_consent_record "
            "(consent_id, user_id, doc_type, doc_version, client_type, accepted_at, "
            "ip_masked, user_agent_summary, action, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                consent_id, user_id, body.doc_type, body.doc_version, body.client_type,
                now, _mask_ip(request),
                request.headers.get("user-agent", "")[:120], "accept", now,
            ),
        )
        return JSONResponse({
            "detail": "已记录",
            "duplicate": False,
            "consent": {
                "consent_id": consent_id,
                "doc_type": body.doc_type,
                "doc_version": body.doc_version,
                "client_type": body.client_type,
                "accepted_at": now,
                "action": "accept",
            },
        })

    @router.get("/api/privacy/consents")
    async def privacy_list_consents(
        request: Request, doc_type: str | None = None,
    ) -> JSONResponse:
        db, _tenant, _actor, user_id = _authed(request)
        if not user_id:
            return JSONResponse({"detail": "未登录或登录状态已失效"}, status_code=401)
        sql = (
            "SELECT consent_id, doc_type, doc_version, client_type, accepted_at, action "
            "FROM privacy_consent_record WHERE user_id = ?"
        )
        params: list[Any] = [user_id]
        if doc_type:
            sql += " AND doc_type = ?"
            params.append(doc_type)
        sql += " ORDER BY accepted_at DESC"
        rows = db.query(sql, params)
        items = [
            dict(zip(
                ("consent_id", "doc_type", "doc_version", "client_type", "accepted_at", "action"),
                row,
            ))
            for row in rows
        ]
        return JSONResponse({"items": items})

    # ------------------------------------------------ 消费端：设备管理
    @router.post("/api/devices/register")
    async def device_register(body: DeviceRegisterIn, request: Request) -> JSONResponse:
        db, _tenant, _actor, user_id = _authed(request)
        if not user_id:
            return JSONResponse({"detail": "未登录或登录状态已失效"}, status_code=401)
        # 同意版本前不登记：必须先发布当前设备信息采集告知、按当前版本接受，
        # 且同一 user_id 存在该版本的接受记录（跨端共享）。
        try:
            notice = _current_document(db, "device_info_notice")
        except Exception:  # noqa: BLE001
            return JSONResponse(
                {"detail": "设备告知存储不可用，请确认已执行 migration 075"}, status_code=503,
            )
        if notice is None:
            return JSONResponse(
                {
                    "detail": "设备信息采集告知尚未发布，暂不采集设备信息",
                    "code": "device_notice_unavailable",
                },
                status_code=409,
            )
        current_notice_version = str(notice.get("version") or "")
        provided_version = str(body.consent_version or "").strip()
        if not provided_version:
            return JSONResponse(
                {
                    "detail": "首次登记设备前需先阅读并同意设备信息采集告知",
                    "code": "device_consent_required",
                    "current_version": current_notice_version,
                },
                status_code=409,
            )
        if provided_version != current_notice_version:
            return JSONResponse(
                {
                    "detail": "设备信息采集告知已更新，请重新阅读并同意当前生效版本",
                    "code": "privacy_version_outdated",
                    "current_version": current_notice_version,
                },
                status_code=409,
            )
        try:
            consent_rows = db.query(
                "SELECT 1 FROM privacy_consent_record "
                "WHERE user_id = ? AND doc_type = 'device_info_notice' AND doc_version = ? LIMIT 1",
                (user_id, current_notice_version),
            )
        except Exception:  # noqa: BLE001
            return JSONResponse(
                {"detail": "设备告知存储不可用，请确认已执行 migration 075"}, status_code=503,
            )
        if not consent_rows:
            return JSONResponse(
                {
                    "detail": "尚未同意当前设备信息采集告知，暂不登记设备",
                    "code": "device_consent_required",
                    "current_version": current_notice_version,
                },
                status_code=409,
            )
        ua = request.headers.get("user-agent", "")
        key_source = str(body.device_key or "").strip() or f"{body.client_type}:{ua[:160]}"
        device_key_hash = _hash_text(key_source)
        now = _iso()
        try:
            rows = db.query(
                "SELECT device_id FROM user_device "
                "WHERE user_id = ? AND client_type = ? AND device_key_hash = ? LIMIT 1",
                (user_id, body.client_type, device_key_hash),
            )
            values = {
                "device_type": (body.device_type or "")[:32],
                "device_model": _clean_model(body.device_model)[:120],
                "os_name": (body.os_name or "")[:64],
                "os_version": (body.os_version or "")[:64],
                "browser_name": (body.browser_name or "")[:64],
                "browser_version": (body.browser_version or "")[:64],
                "app_version": (body.app_version or "")[:64],
                "consent_version": current_notice_version,
            }
            if rows:
                device_id = str(rows[0][0])
                # 字段缺失时不覆盖原有值；存在则更新
                sets = ["last_seen_at = ?", "last_ip_masked = ?", "status = 'active'", "updated_at = ?"]
                params: list[Any] = [now, _mask_ip(request), now]
                for col, val in values.items():
                    if val:
                        sets.append(f"{col} = ?")
                        params.append(val)
                params.append(device_id)
                db.execute(
                    f"UPDATE user_device SET {', '.join(sets)} WHERE device_id = ?",
                    params,
                )
            else:
                device_id = uuid.uuid4().hex
                db.execute(
                    "INSERT INTO user_device "
                    "(device_id, user_id, device_key_hash, client_type, device_type, device_model, "
                    "os_name, os_version, browser_name, browser_version, app_version, "
                    "first_seen_at, last_seen_at, last_ip_masked, status, consent_version, "
                    "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active',?,?,?)",
                    (
                        device_id, user_id, device_key_hash, body.client_type,
                        values["device_type"], values["device_model"], values["os_name"],
                        values["os_version"], values["browser_name"], values["browser_version"],
                        values["app_version"], now, now, _mask_ip(request),
                        values["consent_version"], now, now,
                    ),
                )
            row = db.query(
                "SELECT device_id, client_type, device_type, device_model, os_name, os_version, "
                "browser_name, browser_version, app_version, first_seen_at, last_seen_at, "
                "status, consent_version FROM user_device WHERE device_id = ? AND user_id = ?",
                (device_id, user_id),
            )
        except Exception:  # noqa: BLE001
            return JSONResponse(
                {"detail": "设备存储不可用，请确认已执行 migration 075"}, status_code=503,
            )
        return JSONResponse({"detail": "ok", "device": _device_dict(row[0]) if row else {}})

    @router.get("/api/devices")
    async def device_list(request: Request) -> JSONResponse:
        db, _tenant, _actor, user_id = _authed(request)
        if not user_id:
            return JSONResponse({"detail": "未登录或登录状态已失效"}, status_code=401)
        try:
            rows = db.query(
                "SELECT device_id, client_type, device_type, device_model, os_name, os_version, "
                "browser_name, browser_version, app_version, first_seen_at, last_seen_at, "
                "status, consent_version FROM user_device "
                "WHERE user_id = ? AND status = 'active' ORDER BY last_seen_at DESC",
                (user_id,),
            )
        except Exception:  # noqa: BLE001
            return JSONResponse(
                {"detail": "设备存储不可用，请确认已执行 migration 075"}, status_code=503,
            )
        return JSONResponse({"items": [_device_dict(row) for row in rows]})

    @router.delete("/api/devices/{device_id}")
    async def device_remove(device_id: str, request: Request) -> JSONResponse:
        db, _tenant, _actor, user_id = _authed(request)
        if not user_id:
            return JSONResponse({"detail": "未登录或登录状态已失效"}, status_code=401)
        rows = db.query(
            "SELECT device_id FROM user_device WHERE device_id = ? AND user_id = ? LIMIT 1",
            (device_id, user_id),
        )
        if not rows:
            return JSONResponse({"detail": "设备不存在或无权操作"}, status_code=404)
        now = _iso()
        db.execute(
            "UPDATE user_device SET status = 'removed', updated_at = ? WHERE device_id = ?",
            (now, device_id),
        )
        return JSONResponse({"detail": "已移除设备关联"})

    # ------------------------------------------------ 运营端：协议版本管理（O7 后端先行）
    @router.get("/api/ops/privacy-documents")
    async def ops_privacy_list(
        request: Request, doc_type: str | None = None, status: str | None = None,
    ) -> JSONResponse:
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        session, error = _ops_guard(db, request, "ops.privacy.read")
        if error is not None:
            return error
        sql = f"SELECT {_DOC_COLUMNS} FROM privacy_document WHERE 1=1"
        params: list[Any] = []
        if doc_type:
            sql += " AND doc_type = ?"
            params.append(doc_type)
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY doc_type ASC, effective_at DESC, created_at DESC"
        rows = db.query(sql, params)
        return JSONResponse({"items": [_doc_dict(row) for row in rows]})

    @router.post("/api/ops/privacy-documents")
    async def ops_privacy_create(body: OpsDocIn, request: Request) -> JSONResponse:
        from cangqing_product.ops import _audit
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        session, error = _ops_guard(db, request, "ops.privacy.manage")
        if error is not None:
            return error
        assert session is not None
        effective_at = body.effective_at or _iso()
        if _parse_dt(effective_at) is None:
            return JSONResponse({"detail": "生效时间格式不正确"}, status_code=400)
        doc_id = uuid.uuid4().hex
        now = _iso()
        try:
            db.execute(
                "INSERT INTO privacy_document "
                "(doc_id, doc_type, version, title, content, content_format, effective_at, "
                "status, change_summary, created_by, published_by, published_at, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,'draft',?,?,'',NULL,?,?)",
                (
                    doc_id, body.doc_type, body.version, body.title, body.content,
                    body.content_format, effective_at, body.change_summary or "",
                    session["account"]["username"], now, now,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            if "UNIQUE" in str(exc).upper() or "duplicate" in str(exc).lower():
                return JSONResponse({"detail": "该文档类型与版本号已存在"}, status_code=409)
            return JSONResponse({"detail": "协议草稿存储失败"}, status_code=503)
        _audit(
            db, request,
            account_id=session["account"]["account_id"],
            account_name=session["account"]["username"],
            action="ops.privacy_document.create",
            target_type="privacy_document", target_id=doc_id,
            after={"doc_type": body.doc_type, "version": body.version, "status": "draft"},
        )
        return JSONResponse({"detail": "ok", "document": _find_document(db, doc_id)})

    @router.get("/api/ops/privacy-documents/{doc_type}/versions")
    async def ops_privacy_versions(doc_type: str, request: Request) -> JSONResponse:
        if doc_type not in PRIVACY_DOC_TYPES:
            return JSONResponse({"detail": "未知的协议文档类型"}, status_code=400)
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        _session, error = _ops_guard(db, request, "ops.privacy.read")
        if error is not None:
            return error
        rows = db.query(
            f"SELECT {_DOC_COLUMNS} FROM privacy_document WHERE doc_type = ? "
            "ORDER BY effective_at DESC, created_at DESC",
            (doc_type,),
        )
        return JSONResponse({"items": [_doc_dict(row) for row in rows]})

    @router.get("/api/ops/privacy-documents/{doc_id}")
    async def ops_privacy_detail(doc_id: str, request: Request) -> JSONResponse:
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        _session, error = _ops_guard(db, request, "ops.privacy.read")
        if error is not None:
            return error
        item = _find_document(db, doc_id)
        if item is None:
            return JSONResponse({"detail": "协议文档不存在"}, status_code=404)
        return JSONResponse({"document": item})

    @router.patch("/api/ops/privacy-documents/{doc_id}")
    async def ops_privacy_patch(
        doc_id: str, body: OpsDocPatchIn, request: Request,
    ) -> JSONResponse:
        from cangqing_product.ops import _audit
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        session, error = _ops_guard(db, request, "ops.privacy.manage")
        if error is not None:
            return error
        assert session is not None
        item = _find_document(db, doc_id)
        if item is None:
            return JSONResponse({"detail": "协议文档不存在"}, status_code=404)
        if item.get("status") != "draft":
            return JSONResponse(
                {"detail": "已发布版本不可修改，请新建草稿版本", "code": "privacy_document_published"},
                status_code=409,
            )
        updates: list[str] = ["updated_at = ?"]
        params: list[Any] = [_iso()]
        if body.title is not None:
            updates.append("title = ?")
            params.append(body.title)
        if body.content is not None:
            updates.append("content = ?")
            params.append(body.content)
        if body.content_format is not None:
            updates.append("content_format = ?")
            params.append(body.content_format)
        if body.effective_at is not None:
            if _parse_dt(body.effective_at) is None:
                return JSONResponse({"detail": "生效时间格式不正确"}, status_code=400)
            updates.append("effective_at = ?")
            params.append(body.effective_at)
        if body.change_summary is not None:
            updates.append("change_summary = ?")
            params.append(body.change_summary)
        params.append(doc_id)
        db.execute(
            f"UPDATE privacy_document SET {', '.join(updates)} WHERE doc_id = ?",
            params,
        )
        _audit(
            db, request,
            account_id=session["account"]["account_id"],
            account_name=session["account"]["username"],
            action="ops.privacy_document.update",
            target_type="privacy_document", target_id=doc_id,
            after={"doc_type": item["doc_type"], "version": item["version"]},
        )
        return JSONResponse({"detail": "ok", "document": _find_document(db, doc_id)})

    @router.delete("/api/ops/privacy-documents/{doc_id}")
    async def ops_privacy_delete(doc_id: str, request: Request) -> JSONResponse:
        from cangqing_product.ops import _audit
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        session, error = _ops_guard(db, request, "ops.privacy.manage")
        if error is not None:
            return error
        assert session is not None
        item = _find_document(db, doc_id)
        if item is None:
            return JSONResponse({"detail": "协议文档不存在"}, status_code=404)
        if item.get("status") != "draft":
            return JSONResponse(
                {"detail": "已发布版本不可删除", "code": "privacy_document_published"},
                status_code=409,
            )
        db.execute("DELETE FROM privacy_document WHERE doc_id = ?", (doc_id,))
        _audit(
            db, request,
            account_id=session["account"]["account_id"],
            account_name=session["account"]["username"],
            action="ops.privacy_document.delete",
            target_type="privacy_document", target_id=doc_id,
            before={"doc_type": item["doc_type"], "version": item["version"]},
        )
        return JSONResponse({"detail": "已删除草稿"})

    @router.post("/api/ops/privacy-documents/{doc_id}/publish")
    async def ops_privacy_publish(
        doc_id: str, request: Request, body: OpsPublishIn | None = None,
    ) -> JSONResponse:
        from cangqing_product.ops import _audit
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        session, error = _ops_guard(db, request, "ops.privacy.manage")
        if error is not None:
            return error
        assert session is not None
        item = _find_document(db, doc_id)
        if item is None:
            return JSONResponse({"detail": "协议文档不存在"}, status_code=404)
        if item.get("status") == "published":
            return JSONResponse({"detail": "该版本已发布"}, status_code=409)
        now_dt = datetime.now(timezone.utc)
        now = _iso(now_dt)
        effective_raw = (body.effective_at if body else None) or item.get("effective_at") or now
        effective_dt = _parse_dt(effective_raw)
        if effective_dt is None:
            return JSONResponse({"detail": "生效时间格式不正确"}, status_code=400)
        db.execute(
            "UPDATE privacy_document SET status = 'published', effective_at = ?, "
            "published_by = ?, published_at = ?, updated_at = ? WHERE doc_id = ?",
            (
                _iso(effective_dt), session["account"]["username"], now, now, doc_id,
            ),
        )
        # 新版本立即生效时归档旧发布版本；定时生效保留旧版本继续生效至生效时间
        if effective_dt <= now_dt:
            db.execute(
                "UPDATE privacy_document SET status = 'archived', updated_at = ? "
                "WHERE doc_type = ? AND doc_id <> ? AND status = 'published'",
                (now, item["doc_type"], doc_id),
            )
        _audit(
            db, request,
            account_id=session["account"]["account_id"],
            account_name=session["account"]["username"],
            action="ops.privacy_document.publish",
            target_type="privacy_document", target_id=doc_id,
            before={"status": item.get("status"), "version": item.get("version")},
            after={
                "status": "published",
                "version": item.get("version"),
                "effective_at": _iso(effective_dt),
            },
            reason=str((body.reason if body else "") or ""),
        )
        return JSONResponse({"detail": "已发布", "document": _find_document(db, doc_id)})

    @router.get("/api/ops/privacy-consents")
    async def ops_privacy_consents(
        request: Request,
        doc_type: str | None = None,
        user_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> JSONResponse:
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        _session, error = _ops_guard(db, request, "ops.privacy.read")
        if error is not None:
            return error
        limit = max(1, min(int(limit or 50), 200))
        offset = max(0, int(offset or 0))
        where = "WHERE 1=1"
        params: list[Any] = []
        if doc_type:
            where += " AND doc_type = ?"
            params.append(doc_type)
        if user_id:
            where += " AND user_id = ?"
            params.append(user_id)
        total_rows = db.query(
            f"SELECT COUNT(*) FROM privacy_consent_record {where}", params,
        )
        rows = db.query(
            "SELECT consent_id, user_id, doc_type, doc_version, client_type, accepted_at, action "
            f"FROM privacy_consent_record {where} ORDER BY accepted_at DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        )
        items = [
            dict(zip(
                (
                    "consent_id", "user_id", "doc_type", "doc_version", "client_type",
                    "accepted_at", "action",
                ),
                row,
            ))
            for row in rows
        ]
        return JSONResponse({
            "items": items,
            "total": int(total_rows[0][0]) if total_rows else 0,
        })

    return router
