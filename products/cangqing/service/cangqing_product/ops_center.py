"""运营端 · O9 操作审计与运营账号/角色管理（复用 migration 070 的 ops_* 表）。

提供：
- 操作审计查询/详情/导出（``ops.audit.read``；只读不可改删、字段级 diff、敏感字段脱敏）；
- 运营账号列表/创建/编辑/重置密码/停用启用/强制下线/解锁（``ops.account.manage``；
  变更角色另需 ``ops.role.manage``；一次性临时密码仅响应返回一次、首登强制改密；
  最后超管保护；当前账号自我保护）；
- 角色 CRUD 与权限矩阵（内置角色只读、有引用禁删、权限即时生效）；
- 写操作统一校验运营会话 + 权限码 + 短时 reauth 令牌（``X-Ops-Reauth``）并写审计。

计费审计依赖 B5-1 的 ``billing_audit_log``，当前未实现，由前端显示「暂未开通」占位。
"""

from __future__ import annotations

import csv
import io
import json
import re
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from cangqing_product.ops import (
    ALL_PERMISSION_CODES,
    _audit,
    _current_session,
    _forbidden,
    _hash_token,
    _iso,
    _mask_ip,
    _now,
    _ops_db,
    _password_change_required,
    _role_permissions,
    _storage_unavailable,
    _to_dt,
    create_ops_account,
    reset_ops_password,
)

# ------------------------------------------------------------------ 展示映射
ACTION_LABELS: dict[str, str] = {
    "ops.auth.login": "运营登录",
    "ops.auth.logout": "退出登录",
    "ops.auth.password_change": "修改密码",
    "ops.auth.reauth": "敏感操作再验证",
    "ops.auth.session_revoke": "下线会话",
    "ops.auth.sessions_revoke_others": "下线其他会话",
    "ops.agent.list": "查看智能体列表",
    "ops.agent.create": "新建智能体",
    "ops.agent.import_pack": "导入场景包",
    "ops.agent.import_demo": "导入示例智能体",
    "ops.agent.detail": "查看智能体详情",
    "ops.agent.capability_update": "修改智能体能力卡",
    "ops.agent.prompt_update": "修改智能体提示词",
    "ops.agent.status_update": "变更智能体状态",
    "ops.agent.skill_list": "查看技能列表",
    "ops.agent.skill_create": "新建技能",
    "ops.agent.skill_import": "导入技能",
    "ops.agent.skill_install_office": "安装办公技能",
    "ops.agent.skill_generate": "生成技能",
    "ops.agent.skill_generations": "查看技能生成记录",
    "ops.agent.skill_generation_approve": "通过技能生成",
    "ops.agent.skill_generation_reject": "驳回技能生成",
    "ops.agent.skill_update": "修改技能",
    "ops.agent.skill_delete": "删除技能",
    "ops.agent.skill_enable": "启用技能",
    "ops.agent.skill_disable": "停用技能",
    "ops.agent.skill_revisions": "查看技能历史",
    "ops.agent.skill_rollback": "回滚技能版本",
    "ops.agent.skill_test": "测试技能",
    "ops.agent.skill_test_runs": "查看技能测试记录",
    "ops.agent.skill_dependencies": "查看技能依赖",
    "ops.agent.skill_dependencies_update": "修改技能依赖",
    "ops.agent.skill_overrides": "查看技能覆盖配置",
    "ops.agent.skill_override_set": "修改技能覆盖配置",
    "ops.agent.skill_install": "安装技能依赖",
    "ops.agent.skill_publish": "发布技能",
    "ops.agent.skill_market_install": "安装技能市场技能",
    "ops.agent.skill_market_list": "查看技能市场",
    "ops.privacy_document.create": "新建隐私协议草稿",
    "ops.privacy_document.update": "修改隐私协议草稿",
    "ops.privacy_document.delete": "删除隐私协议草稿",
    "ops.privacy_document.publish": "发布隐私协议版本",
    "ops.account.create": "新建运营账号",
    "ops.account.update": "修改运营账号",
    "ops.account.reset_password": "重置运营账号密码",
    "ops.account.disable": "停用运营账号",
    "ops.account.enable": "启用运营账号",
    "ops.account.force_logout": "强制运营账号下线",
    "ops.account.unlock": "解锁运营账号",
    "ops.role.create": "新建运营角色",
    "ops.role.update": "修改运营角色权限",
    "ops.role.delete": "删除运营角色",
    "ops.audit.view": "查看审计详情",
    "ops.audit.export": "导出操作审计",
    "ops.user.read": "查看用户列表/详情",
    "ops.user.pii.view": "查看用户完整手机号",
    "ops.user.disable": "封禁用户",
    "ops.user.enable": "解封用户",
    "ops.user.force_logout": "强制用户下线",
    "ops.user.deletion_process": "注销处理",
    "ops.user.erase_consumer_data": "消费端数据清理",
    "ops.analytics.export": "导出经营分析",
    "ops.feedback.update": "处理用户反馈",
    "ops.minor_mode.pending": "未成年人模式配置待确认拦截",
    "ops.minor_mode.publish_pending": "未成年人模式发布待确认拦截",
    "knowledge.scene.create": "新建知识场景",
    "knowledge.scene.update": "编辑知识场景",
    "knowledge.scene.activate": "启用知识场景",
    "knowledge.scene.disable": "停用知识场景",
    "knowledge.scene.archive": "归档知识场景",
    "knowledge.scene.delete": "删除知识场景",
    "knowledge.base.create": "新建知识库",
    "knowledge.base.update": "编辑知识库",
    "knowledge.base.activate": "启用知识库",
    "knowledge.base.disable": "停用知识库",
    "knowledge.base.archive": "归档知识库",
    "knowledge.base.delete": "删除知识库",
    "knowledge.document.upload": "上传知识文档",
    "knowledge.document.download": "下载知识文档",
    "knowledge.document.delete": "删除知识文档",
    "knowledge.document.retry": "重试知识加工",
    "knowledge.metadata_schema.update": "更新元数据 Schema",
    "knowledge.metadata_schema.rollback": "回滚元数据 Schema",
    "knowledge.retrieval_config.update": "更新检索配置",
    "knowledge.retrieval_config.rollback": "回滚检索配置",
    "knowledge.agent_binding.create": "授权 Agent 知识场景",
    "knowledge.agent_binding.revoke": "撤销 Agent 知识场景授权",
    "knowledge.agent_access_mode.update": "变更 Agent 知识访问模式",
    "knowledge.index.rebuild": "重建知识库索引",
    "knowledge.index.rollback": "回退知识库索引",
    "knowledge.index.cleanup": "清理知识索引",
    "knowledge.embedding_config.update": "更新知识库 Embedding 配置",
    "knowledge.standard.create": "新建标准知识",
    "knowledge.standard.update": "编辑标准知识",
    "knowledge.standard.submit_review": "提交标准知识审核",
    "knowledge.standard.approve": "审核通过标准知识",
    "knowledge.standard.reject": "驳回标准知识",
    "knowledge.standard.publish": "发布标准知识",
    "knowledge.standard.archive": "归档标准知识",
    "knowledge.standard.new_version": "新建标准知识版本",
    "knowledge.document.classify": "文档教材目录归类",
    "knowledge.document.classify_bulk": "批量自动归类文档",
    "knowledge.chapter.rebuild": "重建文档章节结构",
    "knowledge.quality.config.update": "更新文档质量规则配置",
    "knowledge.quality.check.create": "发起文档质检任务",
    "knowledge.quality.issue.dispose": "处置文档质量问题",
    "knowledge.image.config.update": "更新图片处理配置",
    "knowledge.image.upload": "上传图片素材",
    "knowledge.image.update": "编辑图片素材",
    "knowledge.image.extract": "发起文档图片抽取",
    "knowledge.image.process": "发起图片 OCR/描述处理",
    "knowledge.image.submit_review": "提交图片审核",
    "knowledge.image.approve": "审核通过图片",
    "knowledge.image.reject": "驳回图片",
    "knowledge.image.publish": "发布图片素材",
    "knowledge.image.archive": "归档图片素材",
    "knowledge.image.batch_review": "批量审核图片素材",
    "knowledge.exam.config.update": "更新试卷库配置",
    "knowledge.exam.paper.create": "新建试卷",
    "knowledge.exam.paper.update": "编辑试卷",
    "knowledge.exam.paper.upload_file": "上传试卷原始文件",
    "knowledge.exam.paper.submit_review": "提交试卷审核",
    "knowledge.exam.paper.approve": "审核通过试卷",
    "knowledge.exam.paper.reject": "驳回试卷",
    "knowledge.exam.paper.publish": "发布试卷",
    "knowledge.exam.paper.archive": "归档试卷",
    "knowledge.exam.question.create": "新建试题",
    "knowledge.exam.question.update": "编辑试题",
    "knowledge.exam.question.import": "导入结构化试题",
    "knowledge.exam.question.submit_review": "提交试题审核",
    "knowledge.exam.question.approve": "审核通过试题",
    "knowledge.exam.question.reject": "驳回试题",
    "knowledge.exam.question.publish": "发布试题",
    "knowledge.exam.question.archive": "归档试题",
    "knowledge.graph.config.update": "更新知识图谱抽取配置",
    "knowledge.graph.entity.create": "新建图谱实体",
    "knowledge.graph.entity.update": "编辑图谱实体",
    "knowledge.graph.entity.submit_review": "提交图谱实体审核",
    "knowledge.graph.entity.approve": "审核通过图谱实体",
    "knowledge.graph.entity.reject": "驳回图谱实体",
    "knowledge.graph.entity.publish": "发布图谱实体",
    "knowledge.graph.entity.archive": "归档图谱实体",
    "knowledge.graph.entity.merge": "合并图谱实体",
    "knowledge.graph.entity.split": "拆分图谱实体",
    "knowledge.graph.relation.create": "新建图谱关系",
    "knowledge.graph.relation.update": "编辑图谱关系",
    "knowledge.graph.relation.submit_review": "提交图谱关系审核",
    "knowledge.graph.relation.approve": "审核通过图谱关系",
    "knowledge.graph.relation.reject": "驳回图谱关系",
    "knowledge.graph.relation.publish": "发布图谱关系",
    "knowledge.graph.relation.archive": "归档图谱关系",
    "knowledge.graph.evidence.add": "追加图谱来源证据",
    "knowledge.graph.extract": "发起知识图谱抽取任务",
    "knowledge.graph.build_structure": "从教材目录生成图谱候选",
    "knowledge.graph.batch_action": "批量审核/发布图谱候选",
    "knowledge.asset.export": "导出带图 Word 组合文档",
    "knowledge.asset.export_preview": "预览资产组合 Word 导出",
    "knowledge.asset.eval_config.update": "更新资产调用评估配置",
    "knowledge.agent_binding.asset_auth.update": "更新 Agent 资产授权",
}

TARGET_TYPE_LABELS: dict[str, str] = {
    "ops_account": "运营账号",
    "ops_role": "运营角色",
    "ops_session": "运营会话",
    "ops_agent": "内部智能体",
    "ops_skill": "技能",
    "privacy_document": "隐私协议",
    "ops_audit": "审计记录",
    "consumer_user": "消费用户",
    "ops_analytics": "经营分析",
    "ops_feedback": "用户反馈",
    "minor_mode_policy": "未成年人模式策略",
    "knowledge_scene": "知识场景",
    "knowledge_base": "知识库",
    "knowledge_scene_document": "知识场景文档",
    "knowledge_document_version": "知识文档版本",
    "knowledge_scene_agent_binding": "Agent 场景绑定",
    "knowledge_index_outbox": "知识索引补偿",
    "knowledge_embedding_config": "知识库 Embedding 配置",
    "knowledge_standard": "标准知识",
    "knowledge_document_chapter": "文档章节结构",
    "knowledge_quality_config": "文档质量规则配置",
    "knowledge_quality_run": "文档质检任务",
    "knowledge_quality_issue": "文档质量问题",
    "knowledge_directory": "知识目录",
    "knowledge_asset": "知识资产",
    "knowledge_image_asset": "图片素材",
    "knowledge_image_config": "图片处理配置",
    "knowledge_exam_paper": "试卷",
    "knowledge_exam_question": "试题",
    "knowledge_exam_config": "试卷库配置",
    "kg_entity": "图谱实体",
    "kg_relation": "图谱关系",
    "kg_evidence": "图谱证据",
    "knowledge_graph_config": "知识图谱抽取配置",
    "knowledge_asset_eval_config": "资产调用评估配置",
}

FIELD_LABELS: dict[str, str] = {
    "display_name": "显示名",
    "role_id": "角色",
    "role_name": "角色名称",
    "name": "名称",
    "status": "状态",
    "permissions": "权限",
    "description": "说明",
    "permission_count": "权限数量",
    "username": "用户名",
    "doc_type": "协议类型",
    "version": "版本号",
    "title": "标题",
    "content_format": "内容格式",
    "effective_at": "生效时间",
    "change_summary": "变更说明",
    "session_id": "会话",
    "revoked": "下线会话数",
    "must_change_password": "首登强制改密",
    "temporary_password_issued": "已签发一次性临时密码",
    "method": "请求方法",
    "path": "请求路径",
    "http_status": "响应状态",
    "count": "导出条数",
    "filters": "筛选条件",
}

_SENSITIVE_KEY_RE = re.compile(
    r"(password|passwd|pwd|secret|token|credential|api[_-]?key|private[_-]?key|"
    r"access[_-]?key|authorization|cookie|hash|otp|verification|verify[_-]?code|captcha)",
    re.IGNORECASE,
)
_PII_KEY_RE = re.compile(r"(mobile|phone|tel|email|contact)", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)")
_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def _mask_text(value: str) -> str:
    text = _PHONE_RE.sub(lambda m: f"{m.group(1)}****{m.group(3)}", value)
    text = _EMAIL_RE.sub(lambda m: f"{m.group(1)}***{m.group(2)}", text)
    return text


def _mask_account(value: str) -> str:
    """登录记录账号脱敏（手机号/邮箱/其他标识均不返回原文）。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "@" in text:
        local, _, domain = text.partition("@")
        return f"{local[:2]}***@{domain}"
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 7:
        return f"{digits[:3]}****{digits[-4:]}"
    if len(text) <= 2:
        return "***"
    return f"{text[:2]}***{text[-2:]}"


def _readable(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        text = _mask_text(value)
        return text if len(text) <= 300 else f"{text[:297]}..."
    if isinstance(value, list):
        if not value:
            return "（空）"
        if all(isinstance(item, (str, int, float, bool)) or item is None for item in value):
            text = "、".join(_readable(item) for item in value)
            return text if len(text) <= 300 else f"{text[:297]}..."
        return f"共 {len(value)} 项"
    if isinstance(value, dict):
        return f"共 {len(value)} 个字段"
    return _mask_text(str(value))[:300]


def _parse_json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, list):
        return {"value": raw}
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return {"value": text}
    if isinstance(parsed, dict):
        return parsed
    return {"value": parsed}


def _sanitize_object(raw: Any) -> dict[str, Any]:
    obj = _parse_json_object(raw)
    sanitized: dict[str, Any] = {}
    for key, value in obj.items():
        key_text = str(key)
        if _SENSITIVE_KEY_RE.search(key_text):
            configured = value not in (None, "", [], {})
            sanitized[key_text] = "已配置" if configured else "—"
        else:
            sanitized[key_text] = _readable(value)
    return sanitized


def _field_label(key: str) -> str:
    return FIELD_LABELS.get(key, key)


def _diff_fields(before_raw: Any, after_raw: Any) -> list[dict[str, Any]]:
    before = _parse_json_object(before_raw)
    after = _parse_json_object(after_raw)
    keys = list(before.keys()) + [key for key in after.keys() if key not in before]
    diff: list[dict[str, Any]] = []
    for key in keys:
        key_text = str(key)
        in_before = key in before
        in_after = key in after
        b_val = before.get(key)
        a_val = after.get(key)
        if in_before and in_after and b_val == a_val:
            continue
        if _SENSITIVE_KEY_RE.search(key_text):
            diff.append(
                {
                    "field": key_text,
                    "label": _field_label(key_text),
                    "before": "已配置" if in_before else "—",
                    "after": "已更新" if in_after else "已删除",
                    "masked": True,
                }
            )
            continue
        diff.append(
            {
                "field": key_text,
                "label": _field_label(key_text),
                "before": _readable(b_val) if in_before else "—",
                "after": _readable(a_val) if in_after else "—",
                "masked": False,
            }
        )
    return diff


def _audit_item(row: tuple[Any, ...], *, with_detail: bool = False) -> dict[str, Any]:
    (
        audit_id, account_id, account_name, action, target_type, target_id,
        before_json, after_json, reason, result, error_summary, ip, user_agent,
        request_id, created_at,
    ) = row
    action_text = str(action or "")
    target_text = str(target_type or "")
    item: dict[str, Any] = {
        "audit_id": str(audit_id),
        "account_id": str(account_id or ""),
        "account_name": str(account_name or ""),
        "action": action_text,
        "action_label": ACTION_LABELS.get(action_text, "其他操作"),
        "target_type": target_text,
        "target_type_label": TARGET_TYPE_LABELS.get(target_text, target_text or "—"),
        "target_id": str(target_id or ""),
        "reason": str(reason or ""),
        "result": str(result or ""),
        "error_summary": str(error_summary or ""),
        "ip": _mask_ip(str(ip or "")),
        "created_at": created_at,
    }
    if with_detail:
        item.update(
            {
                "user_agent": str(user_agent or "")[:200],
                "request_id": str(request_id or ""),
                "before": _sanitize_object(before_json),
                "after": _sanitize_object(after_json),
                "diff": _diff_fields(before_json, after_json),
            }
        )
    return item


def _decode_reason(request: Request) -> str:
    from urllib.parse import unquote

    return unquote(str(request.headers.get("x-ops-reason", "") or "")).strip()[:500]


# ------------------------------------------------------------------ 鉴权辅助
def _guard(
    db: Any,
    request: Request,
    permissions: tuple[str, ...],
) -> tuple[dict[str, Any] | None, list[str], JSONResponse | None]:
    context, error = _current_session(db, request)
    if error is not None:
        return None, [], error
    assert context is not None
    account = context["account"]
    if account["must_change_password"]:
        return None, [], _password_change_required()
    _role_name, granted = _role_permissions(db, account["role_id"])
    if not any(code in granted for code in permissions):
        label = " 或 ".join(permissions) if len(permissions) > 1 else permissions[0]
        return None, granted, _forbidden(f"缺少权限码：{label}")
    return context, granted, None


def _reauth_required() -> JSONResponse:
    return JSONResponse(
        {"detail": "敏感操作需要再验证当前密码", "code": "ops_reauth_required"},
        status_code=403,
    )


def _consume_reauth(db: Any, request: Request, account_id: str) -> bool:
    token = str(request.headers.get("x-ops-reauth", "") or "").strip()
    if not token:
        return False
    rows = db.query(
        "SELECT token_id, expires_at FROM ops_reauth_token "
        "WHERE token_hash = ? AND account_id = ? AND purpose = 'sensitive_action' LIMIT 1",
        (_hash_token(token), account_id),
    )
    if not rows:
        return False
    token_id = str(rows[0][0])
    expires_at = _to_dt(rows[0][1])
    # 一次性使用：校验后立即删除（无论是否过期），过期令牌需要重新 reauth
    db.execute("DELETE FROM ops_reauth_token WHERE token_id = ?", (token_id,))
    return bool(expires_at is not None and expires_at > _now())


def _page(values: tuple[int, int]) -> tuple[int, int]:
    page = max(1, int(values[0] or 1))
    page_size = max(1, min(int(values[1] or 20), 100))
    return page, page_size


def _parse_time(value: str | None) -> tuple[str | None, bool]:
    if not value:
        return None, True
    parsed = _to_dt(value)
    if parsed is None:
        return None, False
    return _iso(parsed), True


# ------------------------------------------------------------------ 审计查询
def _audit_where(
    *,
    account: str | None,
    action: str | None,
    target_type: str | None,
    target_id: str | None,
    result: str | None,
    start: str | None,
    end: str | None,
    keyword: str | None,
) -> tuple[str, list[Any], str | None]:
    clauses = ["1=1"]
    params: list[Any] = []
    if account:
        clauses.append("(account_id = ? OR LOWER(account_name) LIKE ?)")
        params.extend([account.strip(), f"%{account.strip().lower()}%"])
    if action:
        clauses.append("action = ?")
        params.append(action.strip())
    if target_type:
        clauses.append("target_type = ?")
        params.append(target_type.strip())
    if target_id:
        clauses.append("target_id = ?")
        params.append(target_id.strip())
    if result:
        clauses.append("result = ?")
        params.append(result.strip())
    start_iso, ok = _parse_time(start)
    if not ok:
        return "", [], "开始时间格式不正确"
    if start_iso:
        clauses.append("created_at >= ?")
        params.append(start_iso)
    end_iso, ok = _parse_time(end)
    if not ok:
        return "", [], "结束时间格式不正确"
    if end_iso:
        clauses.append("created_at <= ?")
        params.append(end_iso)
    if keyword:
        like = f"%{keyword.strip().lower()}%"
        clauses.append(
            "(LOWER(action) LIKE ? OR LOWER(target_id) LIKE ? OR LOWER(account_name) LIKE ? "
            "OR LOWER(reason) LIKE ? OR LOWER(error_summary) LIKE ?)"
        )
        params.extend([like, like, like, like, like])
    return " WHERE " + " AND ".join(clauses), params, None


_AUDIT_COLUMNS = (
    "audit_id, account_id, account_name, action, target_type, target_id, before_json, "
    "after_json, reason, result, error_summary, ip, user_agent, request_id, created_at"
)


# ------------------------------------------------------------------ 账号辅助
_ACCOUNT_SELECT = (
    "SELECT a.account_id, a.username, a.display_name, a.role_id, r.name, "
    "a.status, a.must_change_password, a.password_changed_at, a.failed_attempts, "
    "a.locked_until, a.last_login_at, a.last_login_ip, a.created_by, a.created_at, "
    "a.updated_at FROM ops_account a LEFT JOIN ops_role r ON r.role_id = a.role_id"
)


def _account_item(row: tuple[Any, ...]) -> dict[str, Any]:
    (
        account_id, username, display_name, role_id, role_name, status,
        must_change_password, password_changed_at, failed_attempts, locked_until,
        last_login_at, last_login_ip, created_by, created_at, updated_at,
    ) = row
    locked_until_dt = _to_dt(locked_until)
    now = _now()
    locked = str(status or "") == "locked" or (
        locked_until_dt is not None and locked_until_dt > now
    )
    return {
        "account_id": str(account_id),
        "username": str(username),
        "display_name": str(display_name or ""),
        "role_id": str(role_id or ""),
        "role_name": str(role_name or ""),
        "status": str(status or ""),
        "locked": locked,
        "must_change_password": bool(must_change_password),
        "password_changed_at": password_changed_at,
        "failed_attempts": int(failed_attempts or 0),
        "locked_until": locked_until,
        "last_login_at": last_login_at,
        "last_login_ip": _mask_ip(str(last_login_ip or "")),
        "created_by": str(created_by or ""),
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _find_account_by_id(db: Any, account_id: str) -> dict[str, Any] | None:
    rows = db.query(f"{_ACCOUNT_SELECT} WHERE a.account_id = ? LIMIT 1", (account_id,))
    return _account_item(rows[0]) if rows else None


def _role_is_super(db: Any, role_id: str) -> bool:
    rows = db.query("SELECT permissions_json FROM ops_role WHERE role_id = ?", (role_id,))
    if not rows:
        return False
    try:
        parsed = json.loads(str(rows[0][0] or "[]"))
    except (TypeError, ValueError):
        parsed = []
    return isinstance(parsed, list) and "*" in [str(item) for item in parsed]


def _active_super_count(db: Any, exclude_account_id: str = "") -> int:
    rows = db.query("SELECT account_id, role_id FROM ops_account WHERE status = 'active'")
    cache: dict[str, bool] = {}
    count = 0
    for account_id, role_id in rows:
        if str(account_id) == exclude_account_id:
            continue
        rid = str(role_id or "")
        if rid not in cache:
            cache[rid] = _role_is_super(db, rid)
        if cache[rid]:
            count += 1
    return count


def _is_last_active_super(db: Any, account: dict[str, Any]) -> bool:
    if account.get("status") != "active" or not _role_is_super(db, account["role_id"]):
        return False
    return _active_super_count(db, exclude_account_id=account["account_id"]) == 0


def _generate_temp_password(length: int = 16) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%"
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(char.islower() for char in password)
            and any(char.isupper() for char in password)
            and any(char.isdigit() for char in password)
            and any(char in "!@#$%" for char in password)
        ):
            return password


def _revoke_account_sessions(db: Any, account_id: str, reason_code: str) -> int:
    cur = db.execute(
        "UPDATE ops_session SET revoked_at = ?, revoke_reason = ? "
        "WHERE account_id = ? AND revoked_at IS NULL",
        (_iso(), reason_code, account_id),
    )
    return int(getattr(cur, "rowcount", 0) or 0)


def _role_item(db: Any, row: tuple[Any, ...]) -> dict[str, Any]:
    role_id, name, description, permissions_json, is_builtin, created_at, updated_at = row
    try:
        parsed = json.loads(str(permissions_json or "[]"))
    except (TypeError, ValueError):
        parsed = []
    permissions = [str(item) for item in parsed] if isinstance(parsed, list) else []
    wildcard = "*" in permissions
    account_rows = db.query(
        "SELECT COUNT(*) FROM ops_account WHERE role_id = ?", (str(role_id),),
    )
    return {
        "role_id": str(role_id),
        "name": str(name or ""),
        "description": str(description or ""),
        "permissions": ["*"] if wildcard else permissions,
        "permission_count": len(ALL_PERMISSION_CODES) if wildcard else len(permissions),
        "is_builtin": bool(is_builtin),
        "account_count": int(account_rows[0][0]) if account_rows else 0,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _clean_permissions(raw: list[str]) -> tuple[list[str] | None, str | None]:
    allowed = set(ALL_PERMISSION_CODES)
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw:
        code = str(item or "").strip()
        if not code:
            continue
        if code == "*":
            return None, "自定义角色不可使用通配符权限"
        if code not in allowed:
            return None, f"未知权限码：{code}"
        if code not in seen:
            seen.add(code)
            cleaned.append(code)
    order = {code: index for index, code in enumerate(ALL_PERMISSION_CODES)}
    cleaned.sort(key=lambda code: order.get(code, 9999))
    return cleaned, None


# ------------------------------------------------------------------ 请求模型
class AccountCreateIn(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    display_name: str = Field(default="", max_length=100)
    role_id: str = Field(min_length=1, max_length=64)
    password: str | None = Field(default=None, min_length=8, max_length=200)


class AccountUpdateIn(BaseModel):
    display_name: str | None = Field(default=None, max_length=100)
    role_id: str | None = Field(default=None, min_length=1, max_length=64)


class RoleCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)
    permissions: list[str] = Field(default_factory=list, max_length=200)


class RoleUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    permissions: list[str] | None = Field(default=None, max_length=200)


def _csv_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    # CSV 注入防护：以公式引导字符开头的单元格前置单引号
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        text = "'" + text
    return text


def _diff_text(diff: list[dict[str, Any]]) -> str:
    if not diff:
        return ""
    parts = []
    for item in diff:
        if item.get("masked"):
            parts.append(f"{item['label']}: 已配置 → 已更新")
        else:
            parts.append(f"{item['label']}: {item['before']} → {item['after']}")
    return "；".join(parts)


def create_ops_center_router() -> APIRouter:
    router = APIRouter()

    # =============================================================== 操作审计
    @router.get("/api/ops/audit")
    async def ops_audit_list(
        request: Request,
        account: str | None = None,
        action: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        result: str | None = None,
        start: str | None = None,
        end: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> JSONResponse:
        try:
            with _ops_db() as db:
                _context, _perms, error = _guard(db, request, ("ops.audit.read",))
                if error is not None:
                    return error
                where, params, validation = _audit_where(
                    account=account, action=action, target_type=target_type,
                    target_id=target_id, result=result, start=start, end=end,
                    keyword=keyword,
                )
                if validation:
                    return JSONResponse({"detail": validation}, status_code=400)
                page_no, size = _page((page, page_size))
                total_rows = db.query(f"SELECT COUNT(*) FROM ops_audit_log{where}", params)
                total = int(total_rows[0][0]) if total_rows else 0
                rows = db.query(
                    f"SELECT {_AUDIT_COLUMNS} FROM ops_audit_log{where} "
                    "ORDER BY created_at DESC, audit_id DESC LIMIT ? OFFSET ?",
                    [*params, size, (page_no - 1) * size],
                )
                actions = [
                    str(row[0]) for row in db.query(
                        "SELECT DISTINCT action FROM ops_audit_log ORDER BY action LIMIT 100"
                    ) if row and row[0]
                ]
                target_types = [
                    str(row[0]) for row in db.query(
                        "SELECT DISTINCT target_type FROM ops_audit_log "
                        "WHERE target_type <> '' ORDER BY target_type LIMIT 50"
                    ) if row and row[0]
                ]
                return JSONResponse(
                    {
                        "items": [_audit_item(row) for row in rows],
                        "total": total,
                        "page": page_no,
                        "page_size": size,
                        "facets": {
                            "actions": [
                                {"value": code, "label": ACTION_LABELS.get(code, "其他操作")}
                                for code in actions
                            ],
                            "target_types": [
                                {
                                    "value": code,
                                    "label": TARGET_TYPE_LABELS.get(code, code),
                                }
                                for code in target_types
                            ],
                        },
                    }
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/audit/export")
    async def ops_audit_export(
        request: Request,
        account: str | None = None,
        action: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        result: str | None = None,
        start: str | None = None,
        end: str | None = None,
        keyword: str | None = None,
    ) -> Response:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.audit.read",))
                if error is not None:
                    return error
                assert context is not None
                where, params, validation = _audit_where(
                    account=account, action=action, target_type=target_type,
                    target_id=target_id, result=result, start=start, end=end,
                    keyword=keyword,
                )
                if validation:
                    return JSONResponse({"detail": validation}, status_code=400)
                rows = db.query(
                    f"SELECT {_AUDIT_COLUMNS} FROM ops_audit_log{where} "
                    "ORDER BY created_at DESC, audit_id DESC LIMIT 5000",
                    params,
                )
                buffer = io.StringIO()
                writer = csv.writer(buffer)
                writer.writerow(
                    [
                        "时间", "操作人账号", "操作人显示名", "动作编码", "动作",
                        "对象类型", "对象ID", "结果", "原因", "错误摘要", "IP(Masked)",
                        "字段差异", "审计ID",
                    ]
                )
                for row in rows:
                    item = _audit_item(row, with_detail=True)
                    writer.writerow(
                        [
                            _csv_cell(item["created_at"]),
                            _csv_cell(item["account_name"]),
                            _csv_cell(item["account_id"]),
                            _csv_cell(item["action"]),
                            _csv_cell(item["action_label"]),
                            _csv_cell(item["target_type_label"]),
                            _csv_cell(item["target_id"]),
                            _csv_cell(item["result"]),
                            _csv_cell(item["reason"]),
                            _csv_cell(item["error_summary"]),
                            _csv_cell(item["ip"]),
                            _csv_cell(_diff_text(item["diff"])),
                            _csv_cell(item["audit_id"]),
                        ]
                    )
                actor = context["account"]
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.audit.export", target_type="ops_audit",
                    after={
                        "count": len(rows),
                        "filters": {
                            key: value for key, value in (
                                ("account", account),
                                ("action", action),
                                ("target_type", target_type),
                                ("target_id", target_id),
                                ("result", result),
                                ("start", start),
                                ("end", end),
                                ("keyword", keyword),
                            ) if value
                        },
                    },
                    reason=_decode_reason(request),
                )
                content = "\ufeff" + buffer.getvalue()
                return Response(
                    content=content.encode("utf-8"),
                    media_type="text/csv; charset=utf-8",
                    headers={
                        "Content-Disposition": 'attachment; filename="ops-audit-export.csv"',
                        "Cache-Control": "no-store",
                    },
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/audit/{audit_id}")
    async def ops_audit_detail(audit_id: str, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.audit.read",))
                if error is not None:
                    return error
                assert context is not None
                rows = db.query(
                    f"SELECT {_AUDIT_COLUMNS} FROM ops_audit_log WHERE audit_id = ? LIMIT 1",
                    (audit_id,),
                )
                if not rows:
                    return JSONResponse({"detail": "审计记录不存在"}, status_code=404)
                item = _audit_item(rows[0], with_detail=True)
                account = context["account"]
                _audit(
                    db, request,
                    account_id=account["account_id"], account_name=account["username"],
                    action="ops.audit.view", target_type="ops_audit", target_id=audit_id,
                    after={"action": item["action"], "target_type": item["target_type"]},
                )
                return JSONResponse({"item": item})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # =============================================== O9 统一登录记录（运营 / 消费脱敏）
    @router.get("/api/ops/login-records")
    async def ops_login_records(
        request: Request,
        scope: str = "ops",
        keyword: str | None = None,
        username: str | None = None,
        result: str | None = None,
        start: str | None = None,
        end: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> JSONResponse:
        """统一登录记录：scope=ops 读 ops_login_attempt（ops.audit.read）；
        scope=consumer 读 auth_session 脱敏会话摘要（ops.user.read 或 ops.audit.read），
        不暴露私人会话内容，IP/账号脱敏，不伪造数据。
        """
        try:
            if scope not in ("ops", "consumer"):
                return JSONResponse({"detail": "scope 仅支持 ops|consumer"}, status_code=400)
            with _ops_db() as db:
                perms = ("ops.audit.read",) if scope == "ops" else ("ops.user.read", "ops.audit.read")
                context, _granted, error = _guard(db, request, perms)
                if error is not None:
                    return error
                assert context is not None
                kw = str(keyword or username or "").strip()[:64]
                res = str(result or "").strip()
                start_iso, ok = _parse_time(start)
                if not ok:
                    return JSONResponse({"detail": "开始时间格式不正确"}, status_code=400)
                end_iso, ok = _parse_time(end)
                if not ok:
                    return JSONResponse({"detail": "结束时间格式不正确"}, status_code=400)
                page_no = max(1, int(page or 1))
                size = max(1, min(int(page_size or 20), 100))

                if scope == "ops":
                    clauses = ["1=1"]
                    params: list[Any] = []
                    if kw:
                        clauses.append("LOWER(username) LIKE ?")
                        params.append(f"%{kw.lower()}%")
                    if res:
                        clauses.append("result = ?")
                        params.append(res)
                    if start_iso:
                        clauses.append("created_at >= ?")
                        params.append(start_iso)
                    if end_iso:
                        clauses.append("created_at <= ?")
                        params.append(end_iso)
                    where = " WHERE " + " AND ".join(clauses)
                    total_rows = db.query(f"SELECT COUNT(*) FROM ops_login_attempt{where}", params)
                    total = int(total_rows[0][0]) if total_rows else 0
                    rows = db.query(
                        "SELECT attempt_id, username, ip, result, reason, created_at "
                        f"FROM ops_login_attempt{where} ORDER BY created_at DESC, attempt_id DESC "
                        "LIMIT ? OFFSET ?",
                        [*params, size, (page_no - 1) * size],
                    )
                    items = [{
                        "attempt_id": str(r[0]),
                        "username": str(r[1] or ""),
                        "ip": _mask_ip(str(r[2] or "")),
                        "result": str(r[3] or ""),
                        "reason": str(r[4] or ""),
                        "created_at": r[5],
                    } for r in rows]
                    return JSONResponse({
                        "scope": "ops", "items": items, "total": total,
                        "page": page_no, "page_size": size,
                        "boundary": "运营端登录记录（账号/结果/原因/IP 脱敏）",
                    })

                now_iso = _iso(_now())
                clauses = ["1=1", "COALESCE(user_id, '') <> ''"]
                params = []
                if kw:
                    clauses.append("(user_id LIKE ? OR username LIKE ?)")
                    params.extend([f"%{kw}%", f"%{kw}%"])
                if res == "active":
                    clauses.append("revoked_at IS NULL AND expires_at > ?")
                    params.append(now_iso)
                elif res == "revoked":
                    clauses.append("revoked_at IS NOT NULL")
                elif res == "expired":
                    clauses.append("revoked_at IS NULL AND expires_at <= ?")
                    params.append(now_iso)
                if start_iso:
                    clauses.append("created_at >= ?")
                    params.append(start_iso)
                if end_iso:
                    clauses.append("created_at <= ?")
                    params.append(end_iso)
                where = " WHERE " + " AND ".join(clauses)
                total_rows = db.query(f"SELECT COUNT(*) FROM auth_session{where}", params)
                total = int(total_rows[0][0]) if total_rows else 0
                try:
                    rows = db.query(
                        "SELECT id, user_id, username, client_type, device_info, user_agent, "
                        "created_at, last_seen_at, expires_at, revoked_at, revoked_reason "
                        f"FROM auth_session{where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                        [*params, size, (page_no - 1) * size],
                    )
                except Exception:  # noqa: BLE001 - 074 未迁移时退回基础列
                    rows = db.query(
                        "SELECT id, '', username, '', '', user_agent, created_at, last_seen_at, "
                        "expires_at, revoked_at, revoked_reason "
                        f"FROM auth_session{where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                        [*params, size, (page_no - 1) * size],
                    )
                items = []
                for r in rows:
                    revoked_at = r[9]
                    expires_at = str(r[8] or "")
                    if revoked_at:
                        status = "revoked"
                    elif expires_at and expires_at <= now_iso:
                        status = "expired"
                    else:
                        status = "active"
                    items.append({
                        "session_id": str(r[0]),
                        "user_id": str(r[1] or ""),
                        "username_masked": _mask_account(str(r[2] or "")),
                        "client_type": str(r[3] or ""),
                        "device_summary": (str(r[4] or "") or str(r[5] or ""))[:120],
                        "created_at": r[6],
                        "last_seen_at": r[7],
                        "revoked_at": revoked_at,
                        "revoked_reason": str(r[10] or "")[:120],
                        "status": status,
                        "ip_masked": "",
                    })
                return JSONResponse({
                    "scope": "consumer", "items": items, "total": total,
                    "page": page_no, "page_size": size,
                    "boundary": "消费端登录/会话记录（user_id 与账号脱敏、设备摘要、会话状态；不展示私人会话与文件内容）",
                })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # =============================================== 计费运营接口占位（B5-1 未开通）
    @router.api_route(
        "/api/billing/ops/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    )
    async def billing_ops_unavailable(path: str, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, error = _current_session(db, request)
                if error is not None:
                    return error
                assert context is not None
                account = context["account"]
                if account["must_change_password"]:
                    return _password_change_required()
                _role_name, granted = _role_permissions(db, account["role_id"])
                if not any(code.startswith("billing.") for code in granted):
                    return _forbidden("缺少权限码：billing.read")
                return JSONResponse(
                    {
                        "detail": "计费模块暂未开通（依赖 B5-1 计费账务底座）",
                        "code": "billing_not_available",
                    },
                    status_code=501,
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # =============================================================== 运营账号
    @router.get("/api/ops/accounts")
    async def ops_accounts_list(
        request: Request,
        username: str | None = None,
        display_name: str | None = None,
        role_id: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> JSONResponse:
        try:
            with _ops_db() as db:
                _context, _perms, error = _guard(db, request, ("ops.account.manage",))
                if error is not None:
                    return error
                clauses = ["1=1"]
                params: list[Any] = []
                if username:
                    clauses.append("LOWER(a.username) LIKE ?")
                    params.append(f"%{username.strip().lower()}%")
                if display_name:
                    clauses.append("LOWER(a.display_name) LIKE ?")
                    params.append(f"%{display_name.strip().lower()}%")
                if role_id:
                    clauses.append("a.role_id = ?")
                    params.append(role_id.strip())
                now_iso = _iso()
                if status == "active":
                    clauses.append("a.status = 'active' AND (a.locked_until IS NULL OR a.locked_until <= ?)")
                    params.append(now_iso)
                elif status == "disabled":
                    clauses.append("a.status = 'disabled'")
                elif status == "locked":
                    clauses.append("(a.status = 'locked' OR (a.locked_until IS NOT NULL AND a.locked_until > ?))")
                    params.append(now_iso)
                where = " WHERE " + " AND ".join(clauses)
                page_no, size = _page((page, page_size))
                count_rows = db.query(
                    f"SELECT COUNT(*) FROM ops_account a{where}", params,
                )
                total = int(count_rows[0][0]) if count_rows else 0
                rows = db.query(
                    f"{_ACCOUNT_SELECT}{where} ORDER BY a.created_at ASC, a.account_id ASC "
                    "LIMIT ? OFFSET ?",
                    [*params, size, (page_no - 1) * size],
                )
                return JSONResponse(
                    {
                        "items": [_account_item(row) for row in rows],
                        "total": total,
                        "page": page_no,
                        "page_size": size,
                    }
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/accounts")
    async def ops_accounts_create(body: AccountCreateIn, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.account.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                username = body.username.strip()
                if not re.fullmatch(r"[A-Za-z0-9_.\-]{2,64}", username):
                    return JSONResponse(
                        {"detail": "用户名仅支持 2-64 位字母、数字及 ._-"},
                        status_code=400,
                    )
                existing = db.query(
                    "SELECT 1 FROM ops_account WHERE username = ?", (username,),
                )
                if existing:
                    return JSONResponse({"detail": "运营账号已存在"}, status_code=409)
                role_rows = db.query(
                    "SELECT 1 FROM ops_role WHERE role_id = ?", (body.role_id,),
                )
                if not role_rows:
                    return JSONResponse({"detail": "运营角色不存在"}, status_code=400)
                generated = body.password is None
                password = body.password or _generate_temp_password()
                display_name = body.display_name.strip()
                try:
                    created = create_ops_account(
                        db,
                        username=username,
                        password=password,
                        display_name=display_name or username,
                        role_id=body.role_id,
                        must_change_password=True,
                        created_by=actor["username"],
                    )
                except ValueError as exc:
                    return JSONResponse({"detail": str(exc)}, status_code=400)
                account_item = _find_account_by_id(db, created["account_id"])
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.account.create", target_type="ops_account",
                    target_id=created["account_id"],
                    after={
                        "username": username,
                        "display_name": account_item["display_name"] if account_item else username,
                        "role_id": body.role_id,
                        "status": "active",
                        "must_change_password": True,
                        "temporary_password_issued": generated,
                    },
                    reason=_decode_reason(request),
                )
                payload: dict[str, Any] = {
                    "detail": "ok",
                    "account": account_item,
                    "temporary_password_issued": generated,
                }
                if generated:
                    # 一次性临时密码：仅在本次响应中返回，不落库明文、不写审计/日志
                    payload["temporary_password"] = password
                return JSONResponse(payload)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.patch("/api/ops/accounts/{account_id}")
    async def ops_accounts_update(
        account_id: str, body: AccountUpdateIn, request: Request,
    ) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.account.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                target = _find_account_by_id(db, account_id)
                if target is None:
                    return JSONResponse({"detail": "运营账号不存在"}, status_code=404)
                if body.display_name is None and body.role_id is None:
                    return JSONResponse({"detail": "没有需要修改的字段"}, status_code=400)
                before: dict[str, Any] = {}
                after: dict[str, Any] = {}
                sets: list[str] = []
                params: list[Any] = []
                if body.display_name is not None:
                    next_name = body.display_name.strip()
                    if not next_name:
                        return JSONResponse({"detail": "显示名不能为空"}, status_code=400)
                    if next_name != target["display_name"]:
                        before["display_name"] = target["display_name"]
                        after["display_name"] = next_name
                        sets.append("display_name = ?")
                        params.append(next_name)
                if body.role_id is not None and body.role_id != target["role_id"]:
                    _ctx, _granted_role, role_error = _guard(
                        db, request, ("ops.role.manage",),
                    )
                    if role_error is not None:
                        return role_error
                    if account_id == actor["account_id"]:
                        return JSONResponse(
                            {"detail": "不能修改当前登录账号的角色"},
                            status_code=400,
                        )
                    role_rows = db.query(
                        "SELECT 1 FROM ops_role WHERE role_id = ?", (body.role_id,),
                    )
                    if not role_rows:
                        return JSONResponse({"detail": "运营角色不存在"}, status_code=400)
                    if _is_last_active_super(db, target) and not _role_is_super(db, body.role_id):
                        return JSONResponse(
                            {
                                "detail": "不能降级最后一个拥有超管权限的账号",
                                "code": "last_super_admin",
                            },
                            status_code=409,
                        )
                    before["role_id"] = target["role_id"]
                    after["role_id"] = body.role_id
                    sets.append("role_id = ?")
                    params.append(body.role_id)
                if not sets:
                    return JSONResponse(
                        {"detail": "ok", "account": target, "changed": False},
                    )
                sets.append("updated_at = ?")
                params.append(_iso())
                params.append(account_id)
                db.execute(
                    f"UPDATE ops_account SET {', '.join(sets)} WHERE account_id = ?",
                    params,
                )
                item = _find_account_by_id(db, account_id)
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.account.update", target_type="ops_account",
                    target_id=account_id, before=before, after=after,
                    reason=_decode_reason(request),
                )
                return JSONResponse({"detail": "ok", "account": item})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/accounts/{account_id}/reset-password")
    async def ops_accounts_reset_password(
        account_id: str, request: Request,
    ) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.account.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                target = _find_account_by_id(db, account_id)
                if target is None:
                    return JSONResponse({"detail": "运营账号不存在"}, status_code=404)
                if account_id == actor["account_id"]:
                    return JSONResponse(
                        {"detail": "当前账号请在个人设置中修改密码"}, status_code=400,
                    )
                temporary_password = _generate_temp_password()
                try:
                    reset_ops_password(
                        db,
                        username=target["username"],
                        new_password=temporary_password,
                        must_change_password=True,
                    )
                except ValueError as exc:
                    return JSONResponse({"detail": str(exc)}, status_code=400)
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.account.reset_password", target_type="ops_account",
                    target_id=account_id,
                    after={"username": target["username"], "temporary_password_issued": True},
                    reason=_decode_reason(request),
                )
                return JSONResponse(
                    {
                        "detail": "ok",
                        "temporary_password": temporary_password,
                        "temporary_password_issued": True,
                        "account": _find_account_by_id(db, account_id),
                    }
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/accounts/{account_id}/disable")
    async def ops_accounts_disable(account_id: str, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.account.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                target = _find_account_by_id(db, account_id)
                if target is None:
                    return JSONResponse({"detail": "运营账号不存在"}, status_code=404)
                if account_id == actor["account_id"]:
                    return JSONResponse(
                        {"detail": "不能停用当前登录账号"}, status_code=400,
                    )
                if _is_last_active_super(db, target):
                    return JSONResponse(
                        {
                            "detail": "不能停用最后一个拥有超管权限的账号",
                            "code": "last_super_admin",
                        },
                        status_code=409,
                    )
                now = _iso()
                db.execute(
                    "UPDATE ops_account SET status = 'disabled', updated_at = ? "
                    "WHERE account_id = ?",
                    (now, account_id),
                )
                revoked = _revoke_account_sessions(db, account_id, "account_disabled")
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.account.disable", target_type="ops_account",
                    target_id=account_id,
                    before={"status": target["status"]},
                    after={"status": "disabled", "revoked": revoked},
                    reason=_decode_reason(request),
                )
                return JSONResponse(
                    {
                        "detail": "已停用账号并撤销会话",
                        "revoked": revoked,
                        "account": _find_account_by_id(db, account_id),
                    }
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/accounts/{account_id}/enable")
    async def ops_accounts_enable(account_id: str, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.account.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                target = _find_account_by_id(db, account_id)
                if target is None:
                    return JSONResponse({"detail": "运营账号不存在"}, status_code=404)
                now = _iso()
                db.execute(
                    "UPDATE ops_account SET status = 'active', failed_attempts = 0, "
                    "locked_until = NULL, updated_at = ? WHERE account_id = ?",
                    (now, account_id),
                )
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.account.enable", target_type="ops_account",
                    target_id=account_id,
                    before={"status": target["status"], "locked": target["locked"]},
                    after={"status": "active", "locked": False},
                    reason=_decode_reason(request),
                )
                return JSONResponse(
                    {"detail": "已启用账号", "account": _find_account_by_id(db, account_id)}
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/accounts/{account_id}/unlock")
    async def ops_accounts_unlock(account_id: str, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.account.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                target = _find_account_by_id(db, account_id)
                if target is None:
                    return JSONResponse({"detail": "运营账号不存在"}, status_code=404)
                now = _iso()
                next_status = "active" if target["status"] == "locked" else target["status"]
                db.execute(
                    "UPDATE ops_account SET status = ?, failed_attempts = 0, "
                    "locked_until = NULL, updated_at = ? WHERE account_id = ?",
                    (next_status, now, account_id),
                )
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.account.unlock", target_type="ops_account",
                    target_id=account_id,
                    before={
                        "status": target["status"],
                        "locked": target["locked"],
                        "failed_attempts": target["failed_attempts"],
                    },
                    after={"status": next_status, "locked": False, "failed_attempts": 0},
                    reason=_decode_reason(request),
                )
                return JSONResponse(
                    {"detail": "已解锁账号", "account": _find_account_by_id(db, account_id)}
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.delete("/api/ops/accounts/{account_id}/sessions")
    async def ops_accounts_revoke_sessions(
        account_id: str, request: Request,
    ) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.account.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                target = _find_account_by_id(db, account_id)
                if target is None:
                    return JSONResponse({"detail": "运营账号不存在"}, status_code=404)
                if account_id == actor["account_id"]:
                    return JSONResponse(
                        {"detail": "请通过个人设置退出当前账号会话"}, status_code=400,
                    )
                revoked = _revoke_account_sessions(db, account_id, "admin_force_logout")
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.account.force_logout", target_type="ops_account",
                    target_id=account_id,
                    after={"username": target["username"], "revoked": revoked},
                    reason=_decode_reason(request),
                )
                return JSONResponse({"detail": "已强制下线该账号全部会话", "revoked": revoked})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # =============================================================== 运营角色
    @router.get("/api/ops/roles")
    async def ops_roles_list(request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                _context, _perms, error = _guard(
                    db, request, ("ops.account.manage", "ops.role.manage"),
                )
                if error is not None:
                    return error
                rows = db.query(
                    "SELECT role_id, name, description, permissions_json, is_builtin, "
                    "created_at, updated_at FROM ops_role "
                    "ORDER BY is_builtin DESC, created_at ASC, role_id ASC"
                )
                return JSONResponse(
                    {"items": [_role_item(db, row) for row in rows]}
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.post("/api/ops/roles")
    async def ops_roles_create(body: RoleCreateIn, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.role.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                name = body.name.strip()
                if not name:
                    return JSONResponse({"detail": "角色名称不能为空"}, status_code=400)
                cleaned, invalid = _clean_permissions(body.permissions)
                if cleaned is None:
                    return JSONResponse({"detail": invalid}, status_code=400)
                existing = db.query("SELECT 1 FROM ops_role WHERE name = ?", (name,))
                if existing:
                    return JSONResponse({"detail": "角色名称已存在"}, status_code=409)
                role_id = uuid.uuid4().hex
                now = _iso()
                db.execute(
                    "INSERT INTO ops_role (role_id, name, description, permissions_json, "
                    "is_builtin, created_at, updated_at) VALUES (?,?,?,?,0,?,?)",
                    (
                        role_id, name, body.description.strip(),
                        json.dumps(cleaned, ensure_ascii=False), now, now,
                    ),
                )
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.role.create", target_type="ops_role", target_id=role_id,
                    after={
                        "name": name,
                        "description": body.description.strip(),
                        "permissions": cleaned,
                        "permission_count": len(cleaned),
                    },
                    reason=_decode_reason(request),
                )
                row = db.query(
                    "SELECT role_id, name, description, permissions_json, is_builtin, "
                    "created_at, updated_at FROM ops_role WHERE role_id = ?",
                    (role_id,),
                )[0]
                return JSONResponse({"detail": "ok", "role": _role_item(db, row)})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.patch("/api/ops/roles/{role_id}")
    async def ops_roles_update(
        role_id: str, body: RoleUpdateIn, request: Request,
    ) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.role.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                rows = db.query(
                    "SELECT role_id, name, description, permissions_json, is_builtin, "
                    "created_at, updated_at FROM ops_role WHERE role_id = ?",
                    (role_id,),
                )
                if not rows:
                    return JSONResponse({"detail": "运营角色不存在"}, status_code=404)
                current = _role_item(db, rows[0])
                if current["is_builtin"]:
                    return JSONResponse(
                        {"detail": "内置角色只读，不可修改", "code": "builtin_role_readonly"},
                        status_code=409,
                    )
                if body.name is None and body.description is None and body.permissions is None:
                    return JSONResponse({"detail": "没有需要修改的字段"}, status_code=400)
                sets: list[str] = []
                params: list[Any] = []
                before: dict[str, Any] = {}
                after: dict[str, Any] = {}
                if body.name is not None:
                    name = body.name.strip()
                    if not name:
                        return JSONResponse({"detail": "角色名称不能为空"}, status_code=400)
                    duplicate = db.query(
                        "SELECT 1 FROM ops_role WHERE name = ? AND role_id <> ?",
                        (name, role_id),
                    )
                    if duplicate:
                        return JSONResponse({"detail": "角色名称已存在"}, status_code=409)
                    if name != current["name"]:
                        before["name"] = current["name"]
                        after["name"] = name
                        sets.append("name = ?")
                        params.append(name)
                if body.description is not None:
                    description = body.description.strip()
                    if description != current["description"]:
                        before["description"] = current["description"]
                        after["description"] = description
                        sets.append("description = ?")
                        params.append(description)
                if body.permissions is not None:
                    cleaned, invalid = _clean_permissions(body.permissions)
                    if cleaned is None:
                        return JSONResponse({"detail": invalid}, status_code=400)
                    if cleaned != current["permissions"]:
                        before["permissions"] = current["permissions"]
                        after["permissions"] = cleaned
                        after["permission_count"] = len(cleaned)
                        sets.append("permissions_json = ?")
                        params.append(json.dumps(cleaned, ensure_ascii=False))
                if not sets:
                    return JSONResponse({"detail": "ok", "role": current, "changed": False})
                sets.append("updated_at = ?")
                params.append(_iso())
                params.append(role_id)
                db.execute(
                    f"UPDATE ops_role SET {', '.join(sets)} WHERE role_id = ?", params,
                )
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.role.update", target_type="ops_role", target_id=role_id,
                    before=before, after=after,
                    reason=_decode_reason(request),
                )
                row = db.query(
                    "SELECT role_id, name, description, permissions_json, is_builtin, "
                    "created_at, updated_at FROM ops_role WHERE role_id = ?",
                    (role_id,),
                )[0]
                return JSONResponse(
                    {
                        "detail": "ok",
                        "role": _role_item(db, row),
                        "affected_accounts": current["account_count"],
                    }
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.delete("/api/ops/roles/{role_id}")
    async def ops_roles_delete(role_id: str, request: Request) -> JSONResponse:
        try:
            with _ops_db() as db:
                context, _perms, error = _guard(db, request, ("ops.role.manage",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                if not _consume_reauth(db, request, actor["account_id"]):
                    return _reauth_required()
                rows = db.query(
                    "SELECT role_id, name, description, permissions_json, is_builtin, "
                    "created_at, updated_at FROM ops_role WHERE role_id = ?",
                    (role_id,),
                )
                if not rows:
                    return JSONResponse({"detail": "运营角色不存在"}, status_code=404)
                current = _role_item(db, rows[0])
                if current["is_builtin"]:
                    return JSONResponse(
                        {"detail": "内置角色只读，不可删除", "code": "builtin_role_readonly"},
                        status_code=409,
                    )
                if current["account_count"] > 0:
                    return JSONResponse(
                        {
                            "detail": f"该角色仍被 {current['account_count']} 个账号引用，不可删除",
                            "code": "role_in_use",
                            "account_count": current["account_count"],
                        },
                        status_code=409,
                    )
                db.execute("DELETE FROM ops_role WHERE role_id = ?", (role_id,))
                _audit(
                    db, request,
                    account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.role.delete", target_type="ops_role", target_id=role_id,
                    before={
                        "name": current["name"],
                        "description": current["description"],
                        "permissions": current["permissions"],
                    },
                    reason=_decode_reason(request),
                )
                return JSONResponse({"detail": "已删除角色"})
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    return router
