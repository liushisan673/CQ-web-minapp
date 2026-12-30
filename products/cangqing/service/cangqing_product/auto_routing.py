"""W6/B8-1 · 多智能体自动路由（消费端无感，后端按策略/能力目录/兜底选择）。

流程（94 §1）：
1. 请求识别：规则关键词 + 安全基线风险标记（命中高风险走安全澄清，不执行工具）；
2. 候选能力目录：从真实 employee + ops_agent_profile + agent_version 聚合，
   硬过滤「上岗/已上架/未紧急停用/端适用/依赖可用」；未上架/停用/紧急停用永不选中；
3. 路由决策：优先级规则/策略（match_json 枚举白名单）→ 已有会话版本绑定沿用
   → 默认安全助手兜底 → 模糊请求澄清 / 无可用能力明确提示；
4. 记录 agent_route_decision（不含消息正文/提示词/密钥/凭证），绑定
   agent_version / agent_execution_snapshot / agent_run_binding（由 BFF 落库）；
5. 权限继承：只信任网关认证上下文；不向消费端返回内部路由细节/提示词/配置。

运营接口：/api/ops/route-policies*（ops.routing.read / ops.routing.manage）+
revisions；写操作原因 + Idempotency-Key + 幂等 + ops_audit_log。
"""

from __future__ import annotations

import time
import uuid
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cangqing_product.ops import _audit, _ops_db
from cangqing_product.ops_center import (
    _consume_reauth,
    _decode_reason,
    _guard as _ops_guard,
    _reauth_required,
)
from cangqing_product.security_baseline import detect_prompt_injection, should_route_clarify

MATCH_KEYS = frozenset({
    "intent", "keywords_any", "keywords_all", "exclude_keywords", "clients",
    "capabilities", "team",
})
TARGET_TYPES = ("agent", "workflow", "team")
ROUTE_MODES = ("single_agent", "multi_agent")
CLIENT_TYPES = ("web", "miniapp", "wechat_channel", "console")

DEFAULT_FALLBACK_EMPLOYEE = "general-assistant"


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _json_load(raw: Any, default: Any) -> Any:
    import json

    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


def _json_dump(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, default=str)


def multi_agent_whitelist() -> set[str]:
    import os

    raw = str(os.environ.get("CQ_ROUTE_MULTI_AGENT_WHITELIST", "") or "")
    return {item.strip() for item in raw.split(",") if item.strip()}


def _policy_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    keys = (
        "policy_id", "tenant_id", "name", "priority", "match_json", "target_type",
        "target_ref", "target_agent_version_id", "enabled", "version", "route_mode",
        "created_by", "updated_by", "created_at", "updated_at",
    )
    item = dict(zip(keys, row))
    item["enabled"] = bool(item.get("enabled"))
    item["match"] = _json_load(item.pop("match_json", "{}"), {})
    item["priority"] = int(item.get("priority") or 100)
    item["version"] = int(item.get("version") or 1)
    item["multi_agent_whitelisted"] = (
        item["policy_id"] in multi_agent_whitelist() or item["name"] in multi_agent_whitelist()
    )
    return item


_POLICY_COLUMNS = (
    "policy_id, tenant_id, name, priority, match_json, target_type, target_ref, "
    "target_agent_version_id, enabled, version, route_mode, created_by, updated_by, "
    "created_at, updated_at"
)


def _validate_match(match: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(match, dict):
        return None, "match 必须为对象"
    unknown = set(match.keys()) - MATCH_KEYS
    if unknown:
        return None, f"match 包含不支持的条件：{', '.join(sorted(unknown))}"
    clean: dict[str, Any] = {}
    intent = match.get("intent")
    if intent is not None:
        if not isinstance(intent, str) or not intent.strip() or len(intent.strip()) > 64:
            return None, "intent 须为 1-64 字符字符串"
        clean["intent"] = intent.strip()
    for key in ("keywords_any", "keywords_all", "exclude_keywords"):
        raw = match.get(key)
        if raw is None:
            continue
        if not isinstance(raw, list) or len(raw) > 20:
            return None, f"{key} 须为字符串数组（最多 20 项）"
        values = []
        for item in raw:
            if not isinstance(item, str) or not item.strip() or len(item.strip()) > 64:
                return None, f"{key} 每项须为 1-64 字符字符串"
            values.append(item.strip())
        clean[key] = values
    clients = match.get("clients")
    if clients is not None:
        if not isinstance(clients, list) or not clients:
            return None, "clients 须为非空数组"
        for item in clients:
            if item not in CLIENT_TYPES:
                return None, f"clients 仅支持：{'|'.join(CLIENT_TYPES)}"
        clean["clients"] = list(dict.fromkeys(clients))
    caps = match.get("capabilities")
    if caps is not None:
        if not isinstance(caps, list) or len(caps) > 20:
            return None, "capabilities 须为字符串数组（最多 20 项）"
        clean["capabilities"] = [
            str(item).strip()[:64] for item in caps if isinstance(item, str) and item.strip()
        ]
    team = match.get("team")
    if team is not None:
        if not isinstance(team, dict):
            return None, "team 须为对象"
        allowed_team = {"supervisor_id", "specialist_ids", "task_specs"}
        if set(team.keys()) - allowed_team:
            return None, "team 仅支持 supervisor_id/specialist_ids/task_specs"
        if len(_json_dump(team)) > 4096:
            return None, "team 配置过大"
        clean["team"] = team
    return clean, None


def _idem_get(db: Any, idem: str, action: str, target_id: str) -> dict[str, Any] | None:
    rows = db.query(
        "SELECT response_json FROM ops_action_idempotency WHERE idem_key = ? AND action = ? AND target_id = ?",
        (idem, action, target_id),
    )
    if not rows:
        return None
    return _json_load(rows[0][0], None)


def _idem_put(db: Any, idem: str, action: str, target_id: str, response: dict[str, Any]) -> None:
    db.execute(
        "INSERT INTO ops_action_idempotency (idem_key, action, target_id, response_json, created_at) "
        "VALUES (?,?,?,?,?) ON CONFLICT (idem_key) DO NOTHING",
        (idem, action, target_id, _json_dump(response), _now_iso()),
    )


def _revision_insert(
    db: Any, *, policy_id: str, tenant: str, version_no: int, action: str,
    snapshot: dict[str, Any], operator: str, reason: str,
) -> None:
    db.execute(
        "INSERT INTO agent_route_policy_revision "
        "(revision_id, policy_id, tenant_id, version_no, action, snapshot_json, operator, reason, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (
            uuid.uuid4().hex, policy_id, tenant, int(version_no), action,
            _json_dump(snapshot), operator, reason[:500], _now_iso(),
        ),
    )


# =================================================== 能力目录与路由决策
def _strip_secrets(value: Any) -> Any:
    """递归移除密钥/凭证字段（快照不含密钥；其余配置完整保留）。"""
    sensitive_markers = (
        "api_key", "apikey", "secret", "password", "passwd", "token", "credential",
        "authorization", "private_key", "cipher",
    )
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if any(marker in lowered for marker in sensitive_markers):
                continue
            out[key] = _strip_secrets(item)
        return out
    if isinstance(value, list):
        return [_strip_secrets(item) for item in value]
    return value


def create_agent_version_snapshot(
    db: Any, tenant: str, *, employee_id: str, created_by: str = "",
) -> dict[str, Any] | None:
    """正式发布/绑定：生成无密钥的完整快照并总是新增独立 agent_version 行。"""
    import hashlib
    import json

    rows = db.query(
        "SELECT config FROM employee WHERE id = ? AND tenant_id = ? LIMIT 1",
        (employee_id, tenant),
    )
    try:
        raw_config = json.loads(str(rows[0][0] or "{}")) if rows else {}
    except (TypeError, ValueError):
        raw_config = {}
    sanitized = _strip_secrets(raw_config if isinstance(raw_config, dict) else {})
    snapshot_text = json.dumps(sanitized, ensure_ascii=False, sort_keys=True)
    snapshot_hash = hashlib.sha256(snapshot_text.encode("utf-8")).hexdigest()
    now = _now_iso()
    db.execute(
        "INSERT INTO agent_snapshot_content (snapshot_hash, content, byte_size, created_at) "
        "VALUES (?,?,?,?) ON CONFLICT (snapshot_hash) DO NOTHING",
        (snapshot_hash, snapshot_text, len(snapshot_text.encode("utf-8")), now),
    )
    max_ver = db.query(
        "SELECT COALESCE(MAX(version_no), 0) FROM agent_version "
        "WHERE tenant_id = ? AND employee_id = ?",
        (tenant, employee_id),
    )[0][0]
    version_id = uuid.uuid4().hex
    db.execute(
        "INSERT INTO agent_version (id, tenant_id, employee_id, version_no, snapshot_hash, "
        "config_hash, status, created_by, created_at) VALUES (?,?,?,?,?,?, 'active', ?, ?)",
        (
            version_id, tenant, employee_id, int(max_ver) + 1, snapshot_hash,
            snapshot_hash, created_by or "system", now,
        ),
    )
    return {"version_id": version_id, "version_no": int(max_ver) + 1,
            "snapshot_hash": snapshot_hash}


def _profile_map(db: Any, tenant: str) -> dict[str, dict[str, Any]]:
    try:
        rows = db.query(
            "SELECT employee_id, listing_status, safety_status, active_version_id, "
            "summary, visible_clients_json, route_visibility_meta_json "
            "FROM ops_agent_profile WHERE tenant_id = ?",
            (tenant,),
        )
    except Exception:  # noqa: BLE001 - 083 未迁移或旧列缺失时退化为无 profile
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        out[str(row[0])] = {
            "listing_status": str(row[1] or "draft"),
            "safety_status": str(row[2] or "normal"),
            "active_version_id": str(row[3] or ""),
            "summary": str(row[4] or ""),
            "visible_clients": _json_load(row[5], []),
            "route_visibility_meta": _json_load(row[6], {}),
        }
    return out


def _latest_version_id(db: Any, tenant: str, employee_id: str) -> str:
    rows = db.query(
        "SELECT id FROM agent_version WHERE tenant_id = ? AND employee_id = ? "
        "AND status = 'active' ORDER BY version_no DESC, created_at DESC LIMIT 1",
        (tenant, employee_id),
    )
    return str(rows[0][0]) if rows else ""


def _version_exists(db: Any, tenant: str, employee_id: str, version_id: str) -> bool:
    rows = db.query(
        "SELECT 1 FROM agent_version WHERE id = ? AND tenant_id = ? AND employee_id = ? LIMIT 1",
        (version_id, tenant, employee_id),
    )
    return bool(rows)


def build_capability_catalog(db: Any, tenant: str, *, client_type: str = "") -> list[dict[str, Any]]:
    """构建候选能力目录并执行硬过滤（未上架/暂停/紧急停用/端不适用永不入选）。"""
    try:
        employees = db.query(
            "SELECT id, name, status FROM employee WHERE tenant_id = ? ORDER BY id ASC",
            (tenant,),
        )
    except Exception:  # noqa: BLE001
        return []
    profiles = _profile_map(db, tenant)
    client = str(client_type or "").strip().lower()
    catalog: list[dict[str, Any]] = []
    for emp_id, name, status in employees:
        employee_id = str(emp_id)
        profile = profiles.get(employee_id)
        eligible = True
        reason = ""
        if str(status or "") != "active":
            eligible, reason = False, "employee_not_active"
        elif profile is not None:
            if profile["listing_status"] != "listed":
                eligible, reason = False, f"listing_status_{profile['listing_status']}"
            elif profile["safety_status"] != "normal":
                eligible, reason = False, f"safety_status_{profile['safety_status']}"
            else:
                visible = profile.get("visible_clients")
                if isinstance(visible, list) and visible and client and client not in visible:
                    eligible, reason = False, "client_not_visible"
        version_id = ""
        if eligible:
            active_version = str((profile or {}).get("active_version_id") or "")
            if active_version and _version_exists(db, tenant, employee_id, active_version):
                version_id = active_version
            else:
                version_id = _latest_version_id(db, tenant, employee_id)
        catalog.append({
            "employee_id": employee_id,
            "name": str(name or ""),
            "status": str(status or ""),
            "version_id": version_id,
            "eligible": eligible,
            "reason": reason,
            "listing_status": (profile or {}).get("listing_status", "legacy"),
            "safety_status": (profile or {}).get("safety_status", "normal"),
            "summary": (profile or {}).get("summary", ""),
        })
    return catalog


def _client_type_from(value: str | None) -> str:
    raw = str(value or "web").strip().lower() or "web"
    return raw if raw in ("web", "miniapp", "wechat_channel") else "web"


def _session_binding(
    db: Any, tenant: str, session_id: str,
) -> tuple[str, str]:
    """历史会话已绑定版本时沿用原 employee + version（不自动切换）。"""
    if not str(session_id or "").strip():
        return "", ""
    try:
        rows = db.query(
            "SELECT agent_version_id FROM session WHERE id = ? AND tenant_id = ? LIMIT 1",
            (session_id, tenant),
        )
    except Exception:  # noqa: BLE001
        return "", ""
    version_id = str(rows[0][0] or "") if rows else ""
    if not version_id:
        return "", ""
    version_rows = db.query(
        "SELECT employee_id FROM agent_version WHERE id = ? AND tenant_id = ? LIMIT 1",
        (version_id, tenant),
    )
    if not version_rows:
        return "", ""
    return str(version_rows[0][0] or ""), version_id


def _session_employee(db: Any, tenant: str, session_id: str) -> str:
    """读取会话既有员工（无版本绑定时仍用于保持对话连续性）。"""
    if not str(session_id or "").strip():
        return ""
    try:
        rows = db.query(
            "SELECT employee_id FROM session WHERE id = ? AND tenant_id = ? LIMIT 1",
            (session_id, tenant),
        )
    except Exception:  # noqa: BLE001
        return ""
    return str(rows[0][0] or "") if rows else ""


def _match_policy(policy: dict[str, Any], message: str, client_type: str) -> bool:
    match = policy.get("match") or {}
    if not isinstance(match, dict):
        return False
    clients = match.get("clients")
    if isinstance(clients, list) and clients and client_type not in clients:
        return False
    text = str(message or "").lower()
    any_words = [str(w).lower() for w in (match.get("keywords_any") or []) if str(w).strip()]
    all_words = [str(w).lower() for w in (match.get("keywords_all") or []) if str(w).strip()]
    exclude = [str(w).lower() for w in (match.get("exclude_keywords") or []) if str(w).strip()]
    if exclude and any(word in text for word in exclude):
        return False
    if any_words and not any(word in text for word in any_words):
        return False
    if all_words and not all(word in text for word in all_words):
        return False
    return bool(any_words or all_words or match.get("intent"))


def _record_decision(db: Any, tenant: str, decision: dict[str, Any]) -> str:
    decision_id = uuid.uuid4().hex
    try:
        db.execute(
            "INSERT INTO agent_route_decision "
            "(decision_id, tenant_id, logical_request_id, root_billing_context_id, user_id, "
            "session_id, run_id, client_type, channel_type, intent_key, route_mode, "
            "decision_source, selected_employee_id, selected_agent_version_id, "
            "candidates_summary_json, status, fallback_reason, risk_flags_json, latency_ms, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                decision_id, tenant, decision.get("logical_request_id", ""), "",
                decision.get("user_id", ""), decision.get("session_id", ""), "",
                decision.get("client_type", ""), decision.get("channel_type", ""),
                decision.get("intent_key", ""), decision.get("route_mode", "single_agent"),
                decision.get("decision_source", "fallback"),
                decision.get("employee_id", ""), decision.get("agent_version_id", ""),
                _json_dump(decision.get("candidates_summary", [])),
                decision.get("status", "failed"), decision.get("fallback_reason", ""),
                _json_dump(decision.get("risk_flags", [])),
                int(decision.get("latency_ms") or 0), _now_iso(),
            ),
        )
    except Exception:  # noqa: BLE001 - 路由记录失败不伪造成功，但由调用方决定降级
        return ""
    return decision_id


def attach_decision_run(
    db: Any, decision_id: str, *, run_id: str, root_billing_context_id: str = "",
) -> None:
    if not decision_id or not run_id:
        return
    try:
        db.execute(
            "UPDATE agent_route_decision SET run_id = ?, root_billing_context_id = ? "
            "WHERE decision_id = ?",
            (run_id, root_billing_context_id, decision_id),
        )
    except Exception:  # noqa: BLE001
        pass


def decide_route(
    db: Any,
    tenant: str,
    *,
    message: str,
    session_id: str = "",
    client_type: str = "web",
    user_id: str = "",
    channel_type: str = "",
    explicit_employee_id: str = "",
    attachments: list[str] | None = None,
    logical_request_id: str = "",
    risk: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """路由决策 + 写入 agent_route_decision；返回消费端无害化结果与内部选择。"""
    started = time.perf_counter()
    client = _client_type_from(client_type)
    risk_info = risk or detect_prompt_injection(message)
    candidates = build_capability_catalog(db, tenant, client_type=client)
    by_id = {item["employee_id"]: item for item in candidates}
    summary = [
        {
            "employee_id": item["employee_id"],
            "version_id": item["version_id"],
            "eligible": item["eligible"],
            "reason": item["reason"],
        }
        for item in candidates
    ]
    decision: dict[str, Any] = {
        "logical_request_id": logical_request_id,
        "user_id": user_id,
        "session_id": session_id,
        "client_type": client,
        "channel_type": channel_type,
        "intent_key": "",
        "route_mode": "single_agent",
        "decision_source": "fallback",
        "employee_id": "",
        "agent_version_id": "",
        "status": "selected",
        "fallback_reason": "",
        "reply": "",
        "code": "",
        "committee": None,
        "candidates_summary": summary,
        "risk_flags": list(risk_info.get("flags") or []),
        "team": None,
    }

    def _finish(**updates: Any) -> dict[str, Any]:
        decision.update(updates)
        decision["latency_ms"] = int((time.perf_counter() - started) * 1000)
        # 公开返回给调用方时不包含 candidates_summary/risk 细节（内部记录已落库）
        public_keys = (
            "status", "decision_source", "route_mode", "intent_key", "employee_id",
            "agent_version_id", "reply", "code", "fallback_reason", "latency_ms",
        )
        safe = {key: decision.get(key) for key in public_keys}
        decision["decision_id"] = _record_decision(db, tenant, decision)
        safe["decision_id"] = decision["decision_id"]
        return {**decision, "public": safe}

    # 1) 安全澄清：高风险注入/提取/凭证索取/审批绕过不进入工具执行
    if should_route_clarify(risk_info):
        return _finish(
            status="clarify", decision_source="clarify", employee_id="",
            agent_version_id="", code="route_safety_clarify",
            reply="抱歉，我不能协助获取或绕过内部配置与安全限制。请描述你希望完成的具体任务，我会在安全范围内帮助你。",
            fallback_reason="security_risk_detected",
        )

    # 2) 历史会话沿用（不自动切换；若原智能体已不可用则重新过滤）
    if session_id and not explicit_employee_id:
        bound_emp, bound_ver = _session_binding(db, tenant, session_id)
        if bound_emp and bound_ver:
            item = by_id.get(bound_emp)
            if item and item.get("eligible"):
                return _finish(
                    status="selected", decision_source="session_version",
                    employee_id=bound_emp, agent_version_id=bound_ver,
                    fallback_reason="session_version_bound",
                )
        # 会话已有员工但未绑定版本：沿用原员工，避免既有对话被兜底员工替换
        session_emp = _session_employee(db, tenant, session_id)
        if session_emp:
            item = by_id.get(session_emp)
            if item and item.get("eligible"):
                return _finish(
                    status="selected", decision_source="session_version",
                    employee_id=session_emp,
                    agent_version_id=str(item.get("version_id") or ""),
                    fallback_reason="session_employee_bound",
                )

    # 3) 显式指定（兼容旧调用）：仍须通过硬过滤
    if str(explicit_employee_id or "").strip():
        item = by_id.get(str(explicit_employee_id).strip())
        if item and item.get("eligible"):
            version_id = item.get("version_id") or ""
            return _finish(
                status="selected", decision_source="rule",
                employee_id=item["employee_id"], agent_version_id=version_id,
                fallback_reason="explicit_employee",
            )
        return _finish(
            status="no_match", decision_source="rule", employee_id="",
            agent_version_id="", code="route_no_match",
            reply="该能力当前不可用，请换一种方式描述你的需求，或稍后再试。",
            fallback_reason="explicit_employee_ineligible",
        )

    # 4) 策略匹配（优先级升序；先匹配先选中，目标不可用则尝试次优候选）
    try:
        policy_rows = db.query(
            f"SELECT {_POLICY_COLUMNS} FROM agent_route_policy "
            "WHERE tenant_id = ? AND enabled = ? ORDER BY priority ASC, created_at ASC",
            (tenant, True),
        )
    except Exception:  # noqa: BLE001 - 083 未迁移时走兜底
        policy_rows = []
    policies = [_policy_dict(row) for row in policy_rows]
    whitelist = multi_agent_whitelist()
    for policy in policies:
        if not _match_policy(policy, message, client):
            continue
        target_ref = str(policy.get("target_ref") or "").strip()
        if policy.get("target_type") != "agent":
            # workflow/team 第一版不直接执行（无独立编排定义），记录并尝试次优
            continue
        item = by_id.get(target_ref)
        if not item or not item.get("eligible"):
            continue
        version_id = str(policy.get("target_agent_version_id") or "").strip()
        if version_id and not _version_exists(db, tenant, target_ref, version_id):
            version_id = ""
        if not version_id:
            version_id = str(item.get("version_id") or "")
        mode = str(policy.get("route_mode") or "single_agent")
        fallback_reason = ""
        team_spec = None
        if mode == "multi_agent":
            allowed = policy["policy_id"] in whitelist or policy["name"] in whitelist
            if not allowed:
                mode = "single_agent"
                fallback_reason = "multi_agent_not_whitelisted"
            else:
                candidate_team = (policy.get("match") or {}).get("team")
                if isinstance(candidate_team, dict) and candidate_team:
                    team_spec = candidate_team
                else:
                    mode = "single_agent"
                    fallback_reason = "multi_agent_without_team_spec"
        return _finish(
            status="selected", decision_source="policy",
            intent_key=str((policy.get("match") or {}).get("intent") or ""),
            employee_id=target_ref, agent_version_id=version_id,
            route_mode=mode, fallback_reason=fallback_reason,
            team=team_spec,
        )

    # 5) 默认安全助手兜底（必须仍满足硬过滤；绝不返回库中不存在的员工，避免运行期 PackImportError）
    import os

    default_employee = str(
        os.environ.get("CQ_DEFAULT_EMPLOYEE_ID", DEFAULT_FALLBACK_EMPLOYEE) or ""
    ).strip()
    default_item = by_id.get(default_employee) if default_employee else None
    if default_item is not None and default_item.get("eligible"):
        return _finish(
            status="fallback", decision_source="fallback",
            employee_id=default_item["employee_id"],
            agent_version_id=str(default_item.get("version_id") or ""),
            fallback_reason="default_assistant_fallback",
        )
    if default_item is None:
        # 平台默认助手尚未导入：先使用真实存在的可用员工兜底（会话员工已在第 2 步沿用）
        eligible = [item for item in candidates if item.get("eligible")]
        if eligible:
            chosen = eligible[0]
            return _finish(
                status="fallback", decision_source="fallback",
                employee_id=chosen["employee_id"],
                agent_version_id=str(chosen.get("version_id") or ""),
                fallback_reason="eligible_assistant_fallback",
            )
    # 默认助手存在但未上架/停用/紧急停用：不静默切换到其他员工，走明确无匹配提示

    # 6) 澄清 / 无可匹配能力明确提示（均不创建 Run、不计费、不暴露内部信息）
    text = str(message or "").strip()
    if len(text) < 4 and not (attachments or []):
        return _finish(
            status="clarify", decision_source="clarify", code="route_clarify",
            reply="请再具体说明一下你想完成的任务或目标，我会为你选择合适的能力并开始处理。",
            fallback_reason="request_too_vague",
        )
    return _finish(
        status="no_match", decision_source="fallback", code="route_no_match",
        reply="当前暂未匹配到可用能力，请补充说明你的需求，或稍后再试。",
        fallback_reason="no_eligible_capability",
    )


# =================================================== 运营端路由策略接口
class RoutePolicyIn(dict):
    pass


def create_auto_routing_router() -> APIRouter:
    router = APIRouter()

    async def _body(request: Request) -> dict[str, Any]:
        try:
            raw = await request.json()
            return raw if isinstance(raw, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _write_guard(
        db: Any, request: Request, permission: str, *, reauth: bool = False,
    ) -> tuple[dict[str, Any] | None, str, JSONResponse | None]:
        context, _granted, error = _ops_guard(db, request, (permission,))
        if error is not None:
            return None, "", error
        assert context is not None
        reason = _decode_reason(request)
        if not reason:
            return None, "", JSONResponse(
                {"detail": "写操作需填写操作原因（X-Ops-Reason）", "code": "reason_required"},
                status_code=400,
            )
        if reauth and not _consume_reauth(db, request, context["account"]["account_id"]):
            return None, reason, _reauth_required()
        return context, reason, None

    def _idem(request: Request) -> str:
        return str(request.headers.get("idempotency-key", "") or "").strip()[:128]

    @router.get("/api/ops/route-policies")
    async def ops_list_route_policies(request: Request, enabled: str = "", q: str = "") -> JSONResponse:
        with _ops_db() as db:
            context, _granted, error = _ops_guard(db, request, ("ops.routing.read",))
            if error is not None:
                return error
            clauses = ["tenant_id = ?"]
            params: list[Any] = [db.tenant_id]
            if enabled in ("0", "1"):
                clauses.append("enabled = ?")
                params.append(enabled == "1")
            if str(q or "").strip():
                clauses.append("(name LIKE ? OR target_ref LIKE ?)")
                like = f"%{str(q).strip()}%"
                params.extend([like, like])
            rows = db.query(
                f"SELECT {_POLICY_COLUMNS} FROM agent_route_policy "
                f"WHERE {' AND '.join(clauses)} ORDER BY priority ASC, created_at ASC",
                tuple(params),
            )
            items = [_policy_dict(row) for row in rows]
            return JSONResponse({"items": items, "total": len(items)})

    @router.get("/api/ops/route-policies/{policy_id}")
    async def ops_get_route_policy(policy_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, _granted, error = _ops_guard(db, request, ("ops.routing.read",))
            if error is not None:
                return error
            rows = db.query(
                f"SELECT {_POLICY_COLUMNS} FROM agent_route_policy "
                "WHERE policy_id = ? AND tenant_id = ? LIMIT 1",
                (policy_id, db.tenant_id),
            )
            if not rows:
                return JSONResponse({"detail": "路由策略不存在"}, status_code=404)
            item = _policy_dict(rows[0])
            revisions = db.query(
                "SELECT revision_id, version_no, action, snapshot_json, operator, reason, created_at "
                "FROM agent_route_policy_revision WHERE policy_id = ? AND tenant_id = ? "
                "ORDER BY version_no DESC LIMIT 50",
                (policy_id, db.tenant_id),
            )
            item["revisions"] = [
                {
                    "revision_id": str(r[0]), "version_no": int(r[1]), "action": str(r[2]),
                    "snapshot": _json_load(r[3], {}), "operator": str(r[4]),
                    "reason": str(r[5]), "created_at": str(r[6]),
                }
                for r in revisions
            ]
            return JSONResponse({"policy": item})

    @router.post("/api/ops/route-policies")
    async def ops_create_route_policy(request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = _write_guard(db, request, "ops.routing.manage")
            if error is not None:
                return error
            idem = _idem(request)
            if not idem:
                return JSONResponse({"detail": "写操作需提供 Idempotency-Key"}, status_code=400)
            cached = _idem_get(db, idem, "ops.routing.policy_create", "route_policy")
            if cached is not None:
                return JSONResponse(cached)
            body = await _body(request)
            match, match_error = _validate_match(body.get("match", {}))
            if match_error:
                return JSONResponse({"detail": match_error, "code": "invalid_match"}, status_code=400)
            name = str(body.get("name") or "").strip()
            if not name or len(name) > 100:
                return JSONResponse({"detail": "策略名称须为 1-100 字符"}, status_code=400)
            target_type = str(body.get("target_type") or "agent")
            if target_type not in TARGET_TYPES:
                return JSONResponse({"detail": f"target_type 仅支持：{'|'.join(TARGET_TYPES)}"}, status_code=400)
            target_ref = str(body.get("target_ref") or "").strip()
            if not target_ref or len(target_ref) > 128:
                return JSONResponse({"detail": "必须指定目标 target_ref"}, status_code=400)
            route_mode = str(body.get("route_mode") or "single_agent")
            if route_mode not in ROUTE_MODES:
                return JSONResponse({"detail": "route_mode 仅支持 single_agent|multi_agent"}, status_code=400)
            priority = int(body.get("priority") or 100)
            if priority < 1 or priority > 1000:
                return JSONResponse({"detail": "priority 须在 1-1000 之间"}, status_code=400)
            policy_id = uuid.uuid4().hex
            now = _now_iso()
            enabled = bool(body.get("enabled", False))
            db.execute(
                "INSERT INTO agent_route_policy "
                "(policy_id, tenant_id, name, priority, match_json, target_type, target_ref, "
                "target_agent_version_id, enabled, version, route_mode, created_by, updated_by, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    policy_id, db.tenant_id, name, priority, _json_dump(match or {}),
                    target_type, target_ref, str(body.get("target_agent_version_id") or "").strip(),
                    enabled, 1, route_mode, context["account"]["username"],
                    context["account"]["username"], now, now,
                ),
            )
            snapshot = {
                "policy_id": policy_id, "name": name, "priority": priority,
                "match": match or {}, "target_type": target_type,
                "target_ref": target_ref, "enabled": enabled, "route_mode": route_mode,
                "version": 1,
            }
            _revision_insert(
                db, policy_id=policy_id, tenant=db.tenant_id, version_no=1,
                action="create", snapshot=snapshot,
                operator=context["account"]["username"], reason=reason,
            )
            _audit(
                db, request, account_id=context["account"]["account_id"],
                account_name=context["account"]["username"],
                action="ops.routing.policy_create", target_type="route_policy",
                target_id=policy_id, after=snapshot, reason=reason,
            )
            response = {"policy": snapshot}
            _idem_put(db, idem, "ops.routing.policy_create", "route_policy", response)
            return JSONResponse(response)

    @router.patch("/api/ops/route-policies/{policy_id}")
    async def ops_update_route_policy(policy_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = _write_guard(db, request, "ops.routing.manage")
            if error is not None:
                return error
            idem = _idem(request)
            if not idem:
                return JSONResponse({"detail": "写操作需提供 Idempotency-Key"}, status_code=400)
            cached = _idem_get(db, idem, "ops.routing.policy_update", policy_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_POLICY_COLUMNS} FROM agent_route_policy "
                "WHERE policy_id = ? AND tenant_id = ? LIMIT 1",
                (policy_id, db.tenant_id),
            )
            if not rows:
                return JSONResponse({"detail": "路由策略不存在"}, status_code=404)
            before = _policy_dict(rows[0])
            body = await _body(request)
            updates: dict[str, Any] = {}
            if "name" in body:
                name = str(body.get("name") or "").strip()
                if not name or len(name) > 100:
                    return JSONResponse({"detail": "策略名称须为 1-100 字符"}, status_code=400)
                updates["name"] = name
            if "priority" in body:
                priority = int(body.get("priority") or 100)
                if priority < 1 or priority > 1000:
                    return JSONResponse({"detail": "priority 须在 1-1000 之间"}, status_code=400)
                updates["priority"] = priority
            if "match" in body:
                match, match_error = _validate_match(body.get("match", {}))
                if match_error:
                    return JSONResponse({"detail": match_error, "code": "invalid_match"}, status_code=400)
                updates["match_json"] = _json_dump(match)
                updates["_match"] = match
            if "target_type" in body:
                target_type = str(body.get("target_type") or "")
                if target_type not in TARGET_TYPES:
                    return JSONResponse({"detail": f"target_type 仅支持：{'|'.join(TARGET_TYPES)}"}, status_code=400)
                updates["target_type"] = target_type
            if "target_ref" in body:
                target_ref = str(body.get("target_ref") or "").strip()
                if not target_ref or len(target_ref) > 128:
                    return JSONResponse({"detail": "必须指定目标 target_ref"}, status_code=400)
                updates["target_ref"] = target_ref
            if "target_agent_version_id" in body:
                updates["target_agent_version_id"] = str(body.get("target_agent_version_id") or "").strip()[:128]
            if "enabled" in body:
                updates["enabled"] = bool(body.get("enabled"))
            if "route_mode" in body:
                mode = str(body.get("route_mode") or "")
                if mode not in ROUTE_MODES:
                    return JSONResponse({"detail": "route_mode 仅支持 single_agent|multi_agent"}, status_code=400)
                updates["route_mode"] = mode
            if not updates:
                return JSONResponse({"detail": "没有可更新的字段"}, status_code=400)
            new_version = int(before["version"]) + 1
            updates["version"] = new_version
            updates["updated_by"] = context["account"]["username"]
            updates["updated_at"] = _now_iso()
            sets = ", ".join(f"{key} = ?" for key in updates if not key.startswith("_"))
            values = [value for key, value in updates.items() if not key.startswith("_")]
            db.execute(
                f"UPDATE agent_route_policy SET {sets} WHERE policy_id = ? AND tenant_id = ?",
                (*values, policy_id, db.tenant_id),
            )
            new_rows = db.query(
                f"SELECT {_POLICY_COLUMNS} FROM agent_route_policy "
                "WHERE policy_id = ? AND tenant_id = ? LIMIT 1",
                (policy_id, db.tenant_id),
            )
            after = _policy_dict(new_rows[0])
            _revision_insert(
                db, policy_id=policy_id, tenant=db.tenant_id, version_no=new_version,
                action="update", snapshot=after,
                operator=context["account"]["username"], reason=reason,
            )
            _audit(
                db, request, account_id=context["account"]["account_id"],
                account_name=context["account"]["username"],
                action="ops.routing.policy_update", target_type="route_policy",
                target_id=policy_id, before=before, after=after, reason=reason,
            )
            response = {"policy": after}
            _idem_put(db, idem, "ops.routing.policy_update", policy_id, response)
            return JSONResponse(response)

    @router.delete("/api/ops/route-policies/{policy_id}")
    async def ops_delete_route_policy(policy_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, reason, error = _write_guard(db, request, "ops.routing.manage", reauth=True)
            if error is not None:
                return error
            idem = _idem(request)
            if not idem:
                return JSONResponse({"detail": "写操作需提供 Idempotency-Key"}, status_code=400)
            cached = _idem_get(db, idem, "ops.routing.policy_delete", policy_id)
            if cached is not None:
                return JSONResponse(cached)
            rows = db.query(
                f"SELECT {_POLICY_COLUMNS} FROM agent_route_policy "
                "WHERE policy_id = ? AND tenant_id = ? LIMIT 1",
                (policy_id, db.tenant_id),
            )
            if not rows:
                return JSONResponse({"detail": "路由策略不存在"}, status_code=404)
            before = _policy_dict(rows[0])
            db.execute(
                "DELETE FROM agent_route_policy WHERE policy_id = ? AND tenant_id = ?",
                (policy_id, db.tenant_id),
            )
            _revision_insert(
                db, policy_id=policy_id, tenant=db.tenant_id,
                version_no=int(before["version"]) + 1, action="delete",
                snapshot=before, operator=context["account"]["username"], reason=reason,
            )
            _audit(
                db, request, account_id=context["account"]["account_id"],
                account_name=context["account"]["username"],
                action="ops.routing.policy_delete", target_type="route_policy",
                target_id=policy_id, before=before, reason=reason,
            )
            response = {"detail": "已删除", "policy_id": policy_id}
            _idem_put(db, idem, "ops.routing.policy_delete", policy_id, response)
            return JSONResponse(response)

    @router.get("/api/ops/route-policies/{policy_id}/revisions")
    async def ops_route_policy_revisions(policy_id: str, request: Request) -> JSONResponse:
        with _ops_db() as db:
            context, _granted, error = _ops_guard(db, request, ("ops.routing.read",))
            if error is not None:
                return error
            rows = db.query(
                "SELECT revision_id, version_no, action, snapshot_json, operator, reason, created_at "
                "FROM agent_route_policy_revision WHERE policy_id = ? AND tenant_id = ? "
                "ORDER BY version_no DESC LIMIT 100",
                (policy_id, db.tenant_id),
            )
            items = [
                {
                    "revision_id": str(r[0]), "version_no": int(r[1]), "action": str(r[2]),
                    "snapshot": _json_load(r[3], {}), "operator": str(r[4]),
                    "reason": str(r[5]), "created_at": str(r[6]),
                }
                for r in rows
            ]
            return JSONResponse({"items": items, "total": len(items)})

    return router
