"""W4/B5-2 计量接入 Phase 2a（migration 078）：模型/工具计量、预扣结算与恢复。

链路：``/api/runs`` 在 ``幂等检查 → Run 准入 → Session 租约`` 之后、Core 创建
之前创建 Root ``billing_context`` 并做配置化预授权；``billing_context_id`` 经
Core ``metadata`` 透传（不改 Core 契约），由 ``CangqingKernelExecutor`` 绑定
Contextvar；``MeteredModel`` 在每次实际模型尝试后以**独立短事务**写
``usage_event``（D16：仅成功且有效 usage 的 attempt 可收费，同逻辑调用最多
一条可计费），``AuditedTool`` 写 TOOL/RESOURCE（D9 第一版默认 0 价仅计量）；
终态由 ``finalize_run_billing`` 结算/释放，异常走 ``billing_outbox`` 恢复。

边界：不改 ``packages/core``；不在模型/工具调用期间持事务或账户行锁；
``off`` 不写计费表，``shadow`` 只模拟不冻结，``enforce`` 才真实预扣结算；
Phase 2b（团队/子智能体/MCP/沙箱等全入口）按用户确认留 W6。
"""

from __future__ import annotations

import json
import math
import os
import time
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any

from cangqing_product import billing

_ACTIVE_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar("cq_billing_context", default=None)

RECOVERY_EVENT = "billing.settle_recovery"


def _iso(offset_seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)).isoformat()


def _uid() -> str:
    return uuid.uuid4().hex


def _db() -> Any:
    from cangqing_product.runtime.storage.db import Database

    return Database()


def _json(value: Any, default: Any) -> Any:
    try:
        return json.loads(str(value or "")) if isinstance(value, str) else (value if value is not None else default)
    except (ValueError, TypeError):
        return default


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def active_context() -> dict[str, Any] | None:
    return _ACTIVE_CONTEXT.get()


def bind_billing_context(context_id: str) -> Any:
    """在 Core 执行器入口绑定 Root Context（进程内 Contextvar，不跨进程）。"""
    rows = _db().query(
        "SELECT context_id, user_id, account_id, wallet_id, billing_mode, pricing_snapshot_json "
        "FROM billing_context WHERE context_id = ?",
        (context_id,),
    )
    if not rows:
        return _ACTIVE_CONTEXT.set(None)
    row = rows[0]
    value = {
        "context_id": str(row[0]), "user_id": str(row[1]), "account_id": str(row[2]),
        "wallet_id": str(row[3]), "billing_mode": str(row[4]),
        "pricing": _json(row[5], {}), "logical_seq": 0,
    }
    return _ACTIVE_CONTEXT.set(value)


def reset_billing_context(token: Any) -> None:
    _ACTIVE_CONTEXT.reset(token)


def _rule_value(db: Any, key: str, default: float) -> float:
    rows = db.query("SELECT value_json FROM billing_rule WHERE rule_key = ? AND status = 'active'", (key,))
    if not rows:
        return default
    value = _json(rows[0][0], {})
    raw = value.get("value", default) if isinstance(value, dict) else value
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def estimate_preauth_micro(db: Any, *, input_text: str, pricing: dict[str, Any] | None) -> int:
    """配置化预授权估算（D23）：不采用所有 Run 固定预扣相同金额。

    估算参数全部来自运营端 ``billing_rule``；此处 4/1.0/0 是中性算法兜底，
    不是业务数值。未发布价格版本时不估算（不做统一固定预扣、避免过度冻结）。
    """
    base = _int((pricing or {}).get("base_tokens_per_credit"), 0)
    if base <= 0:
        return 0
    divisor = max(1.0, _rule_value(db, "input_token_estimate_divisor", 4.0))
    max_output = max(0.0, _rule_value(db, "max_output_tokens", 0.0))
    safety = max(0.0, _rule_value(db, "preauth_safety_factor", 1.0))
    est_tokens = math.ceil(len(str(input_text or "")) / divisor) + max_output
    amount = math.ceil(est_tokens * safety / float(base))
    minimum = max(0, int(_rule_value(db, "min_preauth_micro", 0)))
    maximum = max(0, int(_rule_value(db, "max_preauth_micro", 0)))
    amount = max(amount, minimum)
    if maximum > 0:
        amount = min(amount, maximum)
    return max(0, amount)


def open_run_billing(
    db: Any, *, user_id: str, client_type: str = "web", idempotency_key: str = "",
    input_text: str = "", session_id: str = "",
) -> dict[str, Any]:
    """BFF 侧：Core 创建前创建 Root Context 与预授权；同幂等键重放不重复建账。"""
    mode = billing.billing_mode()
    if mode == "off":
        return {"billing_mode": "off", "created": False, "context_id": ""}
    estimate = estimate_preauth_micro(db, input_text=input_text, pricing=billing.active_pricing(db)) if mode == "enforce" else 0
    result = billing.open_context(
        db, user_id=user_id, client_type=client_type, session_id=session_id,
        estimated_micro=estimate, mode=mode, idempotency_key=idempotency_key,
    )
    context_id = str(result.get("context_id") or "")
    if result.get("duplicate"):
        return {"billing_mode": mode, "created": False, "context_id": context_id,
                "duplicate": True, "estimated_micro": estimate}
    if context_id and not db.query(
        "SELECT execution_id FROM billing_execution WHERE root_context_id = ? AND kind = 'ROOT'",
        (context_id,),
    ):
        db.execute(
            "INSERT INTO billing_execution (execution_id, user_id, root_context_id, "
            "parent_execution_id, kind, session_id, created_at) VALUES (?,?,?,'','ROOT',?,?)",
            (f"exe-{_uid()}", user_id, context_id, session_id, _iso()),
        )
    return {"billing_mode": mode, "created": result.get("created", False),
            "context_id": context_id, "estimated_micro": estimate,
            "status": result.get("status", "created")}


def bind_run_id(db: Any, context_id: str, run_id: str) -> bool:
    """拿到 run_id 后幂等绑定；不同 run_id 不覆盖已绑定上下文。"""
    if not context_id or not run_id:
        return False
    rows = db.query("SELECT run_id FROM billing_context WHERE context_id = ?", (context_id,))
    if not rows:
        return False
    current = str(rows[0][0] or "")
    if current == run_id:
        return True
    if current:
        return False
    cur = db.execute(
        "UPDATE billing_context SET run_id = ?, updated_at = ? "
        "WHERE context_id = ? AND run_id = ''",
        (run_id, _iso(), context_id),
    )
    if getattr(cur, "rowcount", 1) == 0:
        return False
    db.execute(
        "UPDATE billing_execution SET run_id = ? WHERE root_context_id = ? AND kind = 'ROOT'",
        (run_id, context_id),
    )
    return True


def on_core_create_failed(db: Any, context_id: str, detail: str = "") -> dict[str, Any]:
    """Core 创建**明确失败**：释放预授权；不改写流水、不伪造完成。"""
    if not context_id:
        return {"status": "noop"}
    result = billing.release_context(db, context_id, reason=f"Core 创建明确失败：{detail[:120]}")
    return result


def _enqueue_recovery(db: Any, context_id: str, reason: str) -> None:
    try:
        db.execute(
            "INSERT INTO billing_outbox (outbox_id, event_type, biz_key, payload_json, status, "
            "created_at, updated_at) VALUES (?,?,?,?,'pending',?,?) "
            "ON CONFLICT(event_type, biz_key) DO NOTHING",
            (f"out-{_uid()}", RECOVERY_EVENT, context_id,
             json.dumps({"reason": reason[:200]}, ensure_ascii=False), _iso(), _iso()),
        )
    except Exception:  # noqa: BLE001 - outbox 失败不阻断主链路
        pass


def finalize_run_billing(db: Any | None, context_id: str, outcome: str = "completed") -> dict[str, Any]:
    """Run 终态：Usage 与结算分离，结算失败保留冻结且不重跑、不改写 Run 结果。"""
    if not context_id:
        return {"status": "noop"}
    db = db if db is not None else _db()
    rows = db.query(
        "SELECT billing_mode, status, user_id FROM billing_context WHERE context_id = ?",
        (context_id,),
    )
    if not rows:
        return {"status": "not_found"}
    mode, status, _user_id = str(rows[0][0]), str(rows[0][1]), str(rows[0][2])
    if status in ("settled", "released"):
        return {"status": "already_finalized", "billing_mode": mode}
    if outcome == "cancelled":
        released = billing.release_context(db, context_id, reason="Run 取消")
        return {"status": "released", "billing_mode": mode, **released}
    if outcome == "failed":
        # 结果未知/失败：不直接释放、不重复建账，交给 outbox 恢复扫描
        db.execute(
            "UPDATE billing_context SET status = 'closing', updated_at = ? WHERE context_id = ?",
            (_iso(), context_id),
        )
        _enqueue_recovery(db, context_id, "run_failed")
        return {"status": "recovery_pending", "billing_mode": mode}

    column = "amount_micro"
    where = "root_context_id = ? AND billing_mode = 'shadow'" if mode == "shadow" else \
        "root_context_id = ? AND chargeable = 1"
    total = db.query(f"SELECT COALESCE(SUM({column}), 0) FROM usage_event WHERE {where}", (context_id,))
    actual = _int(total[0][0]) if total else 0
    try:
        settled = billing.settle_context(db, context_id, actual_micro=actual)
    except Exception as exc:  # noqa: BLE001 - 结算失败保留冻结 + outbox 重试
        db.execute(
            "UPDATE billing_context SET status = 'closing', updated_at = ? WHERE context_id = ?",
            (_iso(), context_id),
        )
        _enqueue_recovery(db, context_id, f"settlement_failed:{type(exc).__name__}")
        return {"status": "recovery_pending", "billing_mode": mode, "error": type(exc).__name__}
    if mode != "enforce" or settled.get("status") != "settled":
        return {"status": "settled", "billing_mode": mode, **settled}
    settlement = db.query(
        "SELECT settlement_id FROM billing_settlement WHERE root_context_id = ?", (context_id,),
    )
    settlement_id = str(settlement[0][0]) if settlement else ""
    consumed = _int(settled.get("consumed_micro"), 0)
    left = consumed
    events = db.query(
        "SELECT usage_event_id, amount_micro, pricing_snapshot_json FROM usage_event "
        "WHERE root_context_id = ? AND chargeable = 1 ORDER BY created_at, usage_event_id",
        (context_id,),
    )
    for usage_event_id, amount_micro, snapshot in events:
        amount = _int(amount_micro)
        settled_part = min(left, amount)
        left -= settled_part
        try:
            db.execute(
                "INSERT INTO billing_detail (detail_id, settlement_id, usage_event_id, amount_micro, "
                "settled_micro, unpaid_micro, pricing_snapshot_json, created_at) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(usage_event_id) DO NOTHING",
                (f"bd-{_uid()}", settlement_id, usage_event_id, amount, settled_part,
                 amount - settled_part, str(snapshot or "{}"), _iso()),
            )
        except Exception:  # noqa: BLE001 - 明细重复不阻断
            pass
    return {"status": "settled", "billing_mode": mode, **settled}


def process_recovery(db: Any, *, limit: int = 10) -> dict[str, Any]:
    """恢复扫描：处理结算/释放待恢复事件（幂等、失败留痕不自动改账）。"""
    rows = db.query(
        "SELECT outbox_id, biz_key, attempts, max_attempts FROM billing_outbox "
        "WHERE event_type = ? AND status = 'pending' ORDER BY created_at LIMIT ?",
        (RECOVERY_EVENT, max(1, min(limit, 100))),
    )
    done, failed = 0, 0
    for outbox_id, biz_key, attempts, max_attempts in rows:
        try:
            result = finalize_run_billing(db, str(biz_key), "completed")
            if result.get("status") in ("settled", "released", "already_finalized"):
                db.execute(
                    "UPDATE billing_outbox SET status = 'succeeded', attempts = attempts + 1, "
                    "updated_at = ? WHERE outbox_id = ?",
                    (_iso(), outbox_id),
                )
                done += 1
            else:
                new_attempts = _int(attempts) + 1
                status = "dead_letter" if new_attempts >= _int(max_attempts, 5) else "pending"
                db.execute(
                    "UPDATE billing_outbox SET attempts = ?, status = ?, last_error = ?, "
                    "updated_at = ? WHERE outbox_id = ?",
                    (new_attempts, status, str(result.get("status", "")), _iso(), outbox_id),
                )
                failed += 1
        except Exception as exc:  # noqa: BLE001
            db.execute(
                "UPDATE billing_outbox SET attempts = attempts + 1, last_error = ?, updated_at = ? "
                "WHERE outbox_id = ?",
                (type(exc).__name__[:200], _iso(), outbox_id),
            )
            failed += 1
    return {"processed": len(rows), "succeeded": done, "pending": failed}


# ------------------------------------------------------------------ 计量
def _usage_buckets(usage: dict[str, Any]) -> dict[str, int]:
    def pick(*names: str) -> int:
        for name in names:
            if name in usage:
                return max(0, _int(usage.get(name), 0))
        return 0

    buckets = {
        "input_tokens": pick("input_tokens", "prompt_tokens"),
        "output_tokens": pick("output_tokens", "completion_tokens"),
        "cache_read_tokens": pick("cache_read_tokens", "cache_read_input_tokens"),
        "cache_write_tokens": pick("cache_write_tokens", "cache_creation_input_tokens"),
        "reasoning_tokens": pick("reasoning_tokens"),
    }
    buckets["total_tokens"] = max(
        pick("total_tokens"), sum(buckets.values()),
    )
    return buckets


def _price_usage(db: Any, ctx: dict[str, Any], buckets: dict[str, int], model: str) -> tuple[int, str, str]:
    pricing = ctx.get("pricing") or billing.active_pricing(db) or {}
    version_id = str(pricing.get("pricing_version_id") or "")
    base = _int(pricing.get("base_tokens_per_credit"), 0)
    if base <= 0 or not version_id:
        return 0, version_id, json.dumps({}, ensure_ascii=False)
    rows = db.query(
        "SELECT input_multiplier, output_multiplier, cache_read_multiplier, "
        "cache_write_multiplier, reasoning_multiplier FROM model_pricing "
        "WHERE pricing_version_id = ? AND model_name = ?",
        (version_id, model),
    )
    def _mult(value: Any) -> float:
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            return 1.0

    multipliers = [_mult(v) for v in rows[0]] if rows else [1.0] * 5
    keys = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens")
    normalized = sum(buckets[k] * m for k, m in zip(keys, multipliers))
    rounding = str(pricing.get("rounding_mode") or "ceil")
    raw = normalized / float(base)
    amount = int(math.ceil(raw) if rounding == "ceil" else math.floor(raw) if rounding == "floor" else round(raw))
    snapshot = json.dumps({"pricing_version_id": version_id,
                           "base_tokens_per_credit": base,
                           "rounding_mode": rounding,
                           "multipliers": dict(zip(keys, multipliers)),
                           "model": model}, ensure_ascii=False)
    return max(0, amount), version_id, snapshot


def record_usage_event(
    *, context: dict[str, Any], logical_call_id: str, attempt_id: str,
    model: str = "", usage: dict[str, Any] | None = None,
    event_type: str = "MODEL", resource_key: str = "",
    usage_source: str = "provider", usage_invalid: bool = False,
    chargeable: bool = False, duration_ms: int = 0, error_kind: str = "",
    db: Any | None = None,
) -> str | None:
    """每次实际尝试一条 ``usage_event``；短事务；``chargeable_key`` 唯一防重复计费。"""
    handle = db if db is not None else _db()
    ctx = context
    key = f"{ctx['context_id']}:{logical_call_id}"
    buckets = _usage_buckets(usage or {}) if event_type == "MODEL" else {
        "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
        "cache_write_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0,
    }
    amount, version_id, snapshot = (0, "", "{}")
    if chargeable and ctx.get("billing_mode") == "enforce":
        amount, version_id, snapshot = _price_usage(handle, ctx, buckets, model)
    elif ctx.get("billing_mode") == "shadow":
        amount, version_id, snapshot = _price_usage(handle, ctx, buckets, model)
        chargeable = False
    event_id = f"ue-{_uid()}"
    try:
        handle.execute(
            "INSERT INTO usage_event (usage_event_id, user_id, account_id, wallet_id, "
            "root_context_id, execution_id, run_id, event_type, logical_call_id, attempt_id, "
            "chargeable_key, model, input_tokens, output_tokens, cache_read_tokens, "
            "cache_write_tokens, reasoning_tokens, total_tokens, usage_source, usage_invalid, "
            "chargeable, pricing_version_id, pricing_snapshot_json, amount_micro, billing_mode, "
            "duration_ms, error_kind, created_at) "
            "VALUES (?,?,?,?,?,'','',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                event_id, ctx["user_id"], ctx.get("account_id", ""), ctx.get("wallet_id", ""),
                ctx["context_id"], event_type, logical_call_id, attempt_id, key,
                model[:120] or resource_key[:120], buckets["input_tokens"], buckets["output_tokens"],
                buckets["cache_read_tokens"], buckets["cache_write_tokens"], buckets["reasoning_tokens"],
                buckets["total_tokens"], usage_source, 1 if usage_invalid else 0,
                1 if chargeable else 0, version_id, snapshot, amount,
                ctx.get("billing_mode", "off"), duration_ms, error_kind[:120], _iso(),
            ),
        )
        return event_id
    except Exception:  # noqa: BLE001 - 唯一键冲突/计量存储异常不中断模型调用
        return None


def record_resource_usage(tool_name: str, *, duration_ms: int = 0, failed: bool = False) -> None:
    """AuditedTool 钩子：TOOL/RESOURCE 仅计量（D9 第一版默认 0 价）。"""
    ctx = active_context()
    if ctx is None or ctx.get("billing_mode") == "off":
        return
    ctx["logical_seq"] = int(ctx.get("logical_seq", 0)) + 1
    seq = ctx["logical_seq"]
    record_usage_event(
        context=ctx, logical_call_id=f"T{seq}", attempt_id=f"A{seq}-{_uid()[:8]}",
        event_type="TOOL", resource_key=tool_name, usage_source="tool",
        usage_invalid=failed, chargeable=False, duration_ms=duration_ms,
        error_kind="ToolError" if failed else "",
    )


class MeteredModel:
    """幂等包装 ChatModel：每次实际尝试后写 usage_event，不持事务等待模型。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    @property
    def provider(self) -> str:
        return str(getattr(self.inner, "provider", "unknown"))

    async def ainvoke(self, messages: list[dict[str, Any]], tools: list[Any] | None = None) -> Any:
        return await self._invoke(lambda: self.inner.ainvoke(messages, tools), messages)

    async def ainvoke_with_observer(self, messages: list[dict[str, Any]], tools: list[Any] | None,
                                    observer: Any) -> Any:
        stream = getattr(self.inner, "ainvoke_with_observer", None)
        if callable(stream):
            return await self._invoke(lambda: stream(messages, tools, observer), messages)
        return await self.ainvoke(messages, tools)

    async def _invoke(self, call: Any, messages: list[dict[str, Any]]) -> Any:
        ctx = active_context()
        if ctx is None or ctx.get("billing_mode") == "off":
            return await call()
        ctx["logical_seq"] = int(ctx.get("logical_seq", 0)) + 1
        seq = int(ctx["logical_seq"])
        logical_call_id = f"L{seq}"
        started = time.monotonic()
        try:
            reply = await call()
        except Exception as exc:  # noqa: BLE001 - 失败 attempt 不收费，但仍留计量
            record_usage_event(
                context=ctx, logical_call_id=logical_call_id,
                attempt_id=f"A{seq}-{_uid()[:8]}", model=self.provider,
                usage_invalid=True, chargeable=False,
                duration_ms=int((time.monotonic() - started) * 1000),
                error_kind=type(exc).__name__,
            )
            raise
        usage = dict(getattr(reply, "usage", None) or {})
        total_tokens = _int(usage.get("total_tokens"), 0) or sum(
            _int(usage.get(k), 0)
            for k in ("input_tokens", "prompt_tokens", "output_tokens", "completion_tokens")
        )
        valid = bool(usage) and total_tokens > 0
        record_usage_event(
            context=ctx, logical_call_id=logical_call_id,
            attempt_id=f"A{seq}-{_uid()[:8]}",
            model=str(getattr(reply, "model", "") or self.provider), usage=usage,
            usage_invalid=not valid, chargeable=valid,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        return reply


def meter_model(model: Any) -> Any:
    """仅在主链路已绑定 Root Context 且计费开启时包装（幂等、不改 Core）。"""
    if billing.billing_mode() == "off" or isinstance(model, MeteredModel):
        return model
    if active_context() is None:
        return model
    return MeteredModel(model)
