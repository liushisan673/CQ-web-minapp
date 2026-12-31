"""W5/B9-2 · 活跃事件采集、经营日聚合与 O1 可视化面板指标接口（migration 080）。

数据分层：
- 原始事件 ``user_activity_event``（migration 075 建表，本模块落地采集与防刷）；
- 日聚合 ``user_daily_stat`` / ``ops_metric_daily`` / ``client_daily_stat`` /
  ``device_stat_daily``（可重跑幂等 upsert，T+1 批量为准 + 当日增量可配）；
- 运营查询只读聚合表与必要事实表，全部附带口径元信息与可用性标记；
  空数据返回空态（不填假 0、不画假曲线），计费依赖区块在计费未开通时标记
  ``available=False``（「依赖计费/未开通」），不伪造数据。

口径边界（95 §1 / M-06 待确认）：
- 统计时区 Asia/Shanghai，自然日 00:00–24:00；
- 有效使用时长基于有效活跃事件 active_seconds 聚合，不采用登录减退出；
- 画像聚合脱敏且满足最小分组阈值，不展示完整 PII / 私人会话正文 / 文件 / Core 数据；
- 计费/转化/成本口径待财务确认，默认配置化标注「口径待确认」。
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from cangqing_product.ops import (
    _audit,
    _current_session,
    _forbidden,
    _password_change_required,
    _role_permissions,
    _storage_unavailable,
)
from cangqing_product.ops_center import _decode_reason

logger = logging.getLogger("cangqing_product.user_analytics")

SHANGHAI_TZ = timezone(timedelta(hours=8))
ANALYTICS_VERSION = "1.0"
CLIENT_TYPES = ("web", "miniapp", "wechat_channel")
EVENT_TYPES = ("app_active", "message_send", "run_finish", "page_view", "user_action")
METRIC_PREFIX = "analytics."

#: 口径元信息（每指标带定义/来源/周期/口径版本；M-06 未确认项标注「口径待确认」）
METRIC_DEFINITIONS: dict[str, dict[str, Any]] = {
    "registered_users": {
        "label": "注册用户总数", "source": "auth_user", "period": "T+1 + 当日增量",
        "definition": "截至统计时点消费账号且未完成注销删除的数量（区分 active/disabled）",
        "definition_status": "已确认",
    },
    "new_users": {
        "label": "新增用户数", "source": "auth_user.created_at", "period": "T+1",
        "definition": "统计周期内新建消费账号数量（按 Asia/Shanghai 自然日归属）",
        "definition_status": "已确认",
    },
    "dau": {
        "label": "DAU", "source": "user_activity_event → user_daily_stat", "period": "T+1 + 当日增量",
        "definition": "统计日内至少产生 1 次有效活跃事件的去重用户数；总览按所选日期范围结束日统计",
        "definition_status": "口径待确认（有效活跃事件范围待 M-06 定稿）",
    },
    "wau": {
        "label": "WAU", "source": "user_daily_stat", "period": "T+1",
        "definition": "近 7 个自然日内至少产生 1 次有效活跃事件的去重用户数",
        "definition_status": "口径待确认（窗口待 M-06 定稿）",
    },
    "mau": {
        "label": "MAU", "source": "user_daily_stat", "period": "T+1",
        "definition": "近 30 个自然日内至少产生 1 次有效活跃事件的去重用户数",
        "definition_status": "口径待确认（窗口待 M-06 定稿）",
    },
    "active_seconds": {
        "label": "有效使用时长（秒）", "source": "user_activity_event.active_seconds", "period": "T+1 + 当日增量",
        "definition": "有效活跃片段时长之和（相邻片段窗口合并、重叠去重、单段上限防挂机；非登录减退出）",
        "definition_status": "口径待确认（合并窗口/单段上限/防刷待 M-06 定稿）",
    },
    "session_count": {
        "label": "会话数量", "source": "user_activity_event.session_id", "period": "T+1",
        "definition": "统计周期内产生有效活跃事件的去重会话数",
        "definition_status": "口径待确认",
    },
    "message_count": {
        "label": "消息数", "source": "user_activity_event(message_send)", "period": "T+1",
        "definition": "统计周期内客户端上报的有效发送消息事件数",
        "definition_status": "口径待确认",
    },
    "retention": {
        "label": "新用户留存率", "source": "auth_user + user_activity_event", "period": "T+1",
        "definition": "首日新注册用户中在次日/第 7 日/第 30 日仍有有效活跃事件的比例（cohort）",
        "definition_status": "口径待确认（留存周期待 M-06 定稿）",
    },
    "activity_hours": {
        "label": "活跃时间段分布", "source": "user_activity_event", "period": "T+1",
        "definition": "按 Asia/Shanghai 小时分桶统计有效活跃事件数与活跃用户数",
        "definition_status": "口径待确认（分桶待 M-06 定稿）",
    },
    "distribution": {
        "label": "用户画像分布", "source": "consumer_profile + auth_user + user_daily_stat", "period": "T+1",
        "definition": "按学段/年级/客户端的聚合人数分布（脱敏、最小分组阈值）",
        "definition_status": "口径待确认（画像维度待 M-06/M-07 定稿）",
    },
    "devices": {
        "label": "设备分布", "source": "user_device + device_stat_daily", "period": "T+1",
        "definition": "基于活跃设备的最小必要维度聚合（型号/OS/浏览器/版本，最小分组阈值）",
        "definition_status": "口径待确认（设备字段与阈值待 M-06/M-07 定稿）",
    },
    "conversion": {
        "label": "付费/会员转化率", "source": "commerce_order + billing_subscription", "period": "T+1",
        "definition": "新注册→首次充值、活跃→付费、注册→会员等转化（分子/分母待确认）",
        "definition_status": "口径待确认（依赖计费/会员数据，P-02/M-06 未定稿）",
        "billing_dependent": True,
    },
    "credits": {
        "label": "积分与金额", "source": "credit_transaction + commerce_order + refund_order", "period": "T+1",
        "definition": "积分充值/消费总量、充值/退款金额（积分发行量≠收入；金额 CNY 分→元）",
        "definition_status": "口径待确认（依赖计费，P-02 未定稿）",
        "billing_dependent": True,
    },
    "cost": {
        "label": "成本", "source": "provider_cost_record + billing_detail", "period": "T+1",
        "definition": "模型/供应商成本归集（失败/流中断/估算计入方式与手续费待财务确认）",
        "definition_status": "口径待确认（依赖计费成本，P-02 未定稿）",
        "billing_dependent": True,
    },
}


# ------------------------------------------------------------------ 配置/时间工具
def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = str(os.environ.get(name, "") or "").strip()
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def max_event_seconds() -> int:
    """单条活跃事件时长上限（防挂机刷时长，可配置）。"""
    return _env_int("CQ_ACTIVITY_MAX_EVENT_SECONDS", 600, 1)


def max_future_seconds() -> int:
    """允许的客户端上报未来时间偏差（超出拒绝/截断）。"""
    return _env_int("CQ_ACTIVITY_MAX_FUTURE_SECONDS", 300, 0)


def max_event_age_days() -> int:
    """允许上报的最早事件时间（天）。"""
    return _env_int("CQ_ACTIVITY_MAX_AGE_DAYS", 7, 1)


def min_group_threshold() -> int:
    """画像/设备聚合最小分组阈值（低于阈值合并为「其他」，防小样本反推个人）。"""
    return _env_int("CQ_OPS_MIN_GROUP_THRESHOLD", 5, 1)


def today_increment_enabled() -> bool:
    return str(os.environ.get("CQ_ANALYTICS_TODAY_INCREMENT", "1") or "1").strip() != "0"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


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


def _shanghai_date(value: Any) -> str | None:
    dt = _parse_dt(value)
    if dt is None:
        return None
    return dt.astimezone(SHANGHAI_TZ).date().isoformat()


def _date_bounds(stat_date: str) -> tuple[datetime, datetime]:
    day = date.fromisoformat(stat_date)
    start = datetime.combine(day, datetime.min.time(), tzinfo=SHANGHAI_TZ).astimezone(timezone.utc)
    return start, start + timedelta(days=1)


def _valid_date(value: str | None, default: str | None = None) -> str:
    if value:
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    return default or _now().astimezone(SHANGHAI_TZ).date().isoformat()


def _billing_available() -> tuple[bool, str]:
    try:
        from cangqing_product.billing import billing_mode

        mode = billing_mode()
        if mode == "off":
            return False, "依赖计费/未开通（当前计费模式 off）"
        return True, ""
    except Exception:  # noqa: BLE001
        return False, "依赖计费/未开通"


def _metric_envelope(
    key: str,
    value: Any,
    *,
    available: bool = True,
    unavailable_reason: str = "",
    updated_at: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    definition = METRIC_DEFINITIONS.get(key, {})
    item: dict[str, Any] = {
        "key": key,
        "label": definition.get("label", key),
        "definition": definition.get("definition", ""),
        "definition_status": definition.get("definition_status", "口径待确认"),
        "source": definition.get("source", ""),
        "period": definition.get("period", "T+1"),
        "timezone": "Asia/Shanghai",
        "version": ANALYTICS_VERSION,
        "available": available,
        "unavailable_reason": "" if available else (unavailable_reason or "依赖计费/未开通"),
        "updated_at": updated_at,
        "empty": value is None,
        "value": value,
    }
    if extra:
        item.update(extra)
    return item


# ------------------------------------------------------------------ 运营鉴权
def _ops_guard(
    db: Any, request: Request, permissions: tuple[str, ...]
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    context, error = _current_session(db, request)
    if error is not None:
        return None, error
    assert context is not None
    if context["account"]["must_change_password"]:
        return None, _password_change_required()
    _role_name, granted = _role_permissions(db, context["account"]["role_id"])
    if not any(code in granted for code in permissions):
        return None, _forbidden(f"缺少权限码：{' 或 '.join(permissions)}")
    return context, None


@contextmanager
def _consumer_db(tenant: str):
    from cangqing_product.runtime.storage.db import Database

    db = Database(tenant_id=tenant)
    try:
        yield db
    finally:
        db.close()


# ------------------------------------------------------------------ 活跃事件采集
class ActivityEventIn(BaseModel):
    client_type: str = Field(default="web", pattern="^(web|miniapp|wechat_channel)$")
    event_type: str = Field(default="app_active", pattern="^(app_active|message_send|run_finish|page_view|user_action)$")
    active_seconds: int = Field(default=0, ge=0, le=86400)
    session_id: str = Field(default="", max_length=128)
    run_id: str = Field(default="", max_length=128)
    device_id: str = Field(default="", max_length=128)
    occurred_at: str | None = Field(default=None, max_length=64)
    idempotency_key: str = Field(default="", max_length=128)
    source: str = Field(default="client", max_length=32)


def record_activity_event(
    db: Any,
    tenant: str,
    user_id: str,
    *,
    client_type: str = "web",
    event_type: str = "app_active",
    active_seconds: int = 0,
    session_id: str = "",
    run_id: str = "",
    device_id: str = "",
    occurred_at: str | None = None,
    idempotency_key: str = "",
    source: str = "client",
) -> dict[str, Any]:
    """采集一条有效活跃事件：幂等键防重、时间合理性校验、单段时长上限防刷。

    不接收客户端自由文本敏感字段；不写入私人会话正文、文件、Core 数据。
    """
    if not user_id:
        raise ValueError("user_id required")
    client_type = client_type if client_type in CLIENT_TYPES else "web"
    event_type = event_type if event_type in EVENT_TYPES else "app_active"
    now = _now()
    occurred = _parse_dt(occurred_at) if occurred_at else now
    if occurred is None:
        occurred = now
    # 未来时间截断；过旧事件拒绝
    if occurred > now + timedelta(seconds=max_future_seconds()):
        occurred = now
    if occurred < now - timedelta(days=max_event_age_days()):
        raise ValueError("activity_event_too_old")
    seconds = max(0, min(int(active_seconds or 0), max_event_seconds()))
    idem = str(idempotency_key or "").strip()[:128]
    if idem:
        existing = db.query(
            "SELECT event_id, occurred_at, active_seconds FROM user_activity_event "
            "WHERE idempotency_key = ? LIMIT 1",
            (idem,),
        )
        if existing:
            return {
                "event_id": str(existing[0][0]),
                "occurred_at": str(existing[0][1]),
                "active_seconds": int(existing[0][2] or 0),
                "duplicate": True,
            }
    event_id = uuid.uuid4().hex
    stamp = _iso_utc(now)
    try:
        db.execute(
            "INSERT INTO user_activity_event "
            "(event_id, user_id, session_id, run_id, device_id, client_type, event_type, "
            "active_seconds, occurred_at, idempotency_key, source, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                event_id, user_id, str(session_id or "")[:128], str(run_id or "")[:128],
                str(device_id or "")[:128], client_type, event_type, seconds,
                _iso_utc(occurred), idem, str(source or "client")[:32], stamp,
            ),
        )
    except Exception:  # noqa: BLE001 - 唯一索引兜底幂等（并发重复上报）
        if idem:
            existing = db.query(
                "SELECT event_id, occurred_at, active_seconds FROM user_activity_event "
                "WHERE idempotency_key = ? LIMIT 1",
                (idem,),
            )
            if existing:
                return {
                    "event_id": str(existing[0][0]),
                    "occurred_at": str(existing[0][1]),
                    "active_seconds": int(existing[0][2] or 0),
                    "duplicate": True,
                }
        raise
    return {"event_id": event_id, "occurred_at": _iso_utc(occurred), "active_seconds": seconds, "duplicate": False}


# ------------------------------------------------------------------ 日聚合（可重跑幂等）
def aggregate_daily(stat_date: str, tenant: str = "default", *, db: Any = None) -> dict[str, Any]:
    """按 Asia/Shanghai 自然日重算并幂等写入四张日聚合表。

    可重复执行/重跑：先清理当日聚合行再写入，结果与重跑次数无关。
    """
    if db is not None:
        return _aggregate_daily_with_db(stat_date, tenant, db)
    with _consumer_db(tenant) as database:
        return _aggregate_daily_with_db(stat_date, tenant, database)


def _aggregate_daily_with_db(stat_date: str, tenant: str, database: Any) -> dict[str, Any]:
    stat_date = _valid_date(stat_date)
    day_start, day_end = _date_bounds(stat_date)
    now = _iso_utc()
    wide_start = _iso_utc(day_start - timedelta(days=1))
    wide_end = _iso_utc(day_end + timedelta(days=1))

    # 读原始活跃事件并按自然日精确过滤
    try:
        event_rows = database.query(
            "SELECT user_id, session_id, run_id, device_id, client_type, event_type, "
            "active_seconds, occurred_at FROM user_activity_event "
            "WHERE occurred_at >= ? AND occurred_at < ?",
            (wide_start, wide_end),
        )
    except Exception:  # noqa: BLE001
        event_rows = []

    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    device_rows: dict[tuple[str, str, str, str, str, str, str], dict[str, Any]] = {}
    for user_id, session_id, run_id, device_id, client_type, event_type, active_seconds, occurred_at in event_rows:
        if _shanghai_date(occurred_at) != stat_date:
            continue
        uid = str(user_id or "")
        ctype = str(client_type or "web")
        if ctype not in CLIENT_TYPES:
            ctype = "web"
        key = (uid, ctype)
        bucket = buckets.setdefault(key, {
            "active_seconds": 0, "sessions": set(), "messages": 0, "runs": 0,
            "first": None, "last": None,
        })
        sec = max(0, min(int(active_seconds or 0), max_event_seconds()))
        bucket["active_seconds"] += sec
        if session_id:
            bucket["sessions"].add(str(session_id))
        if event_type == "message_send":
            bucket["messages"] += 1
        if event_type == "run_finish":
            bucket["runs"] += 1
        stamp = _iso_utc(_parse_dt(occurred_at) or day_start)
        if bucket["first"] is None or stamp < bucket["first"]:
            bucket["first"] = stamp
        if bucket["last"] is None or stamp > bucket["last"]:
            bucket["last"] = stamp

        # 设备维度：优先查 user_device 的最小必要字段
        dims = ("", "", "", "", "", "", "")
        dev_id = str(device_id or "")
        if dev_id:
            try:
                drows = database.query(
                    "SELECT device_model, os_name, os_version, browser_name, browser_version, "
                    "app_version, client_type FROM user_device WHERE device_id = ? LIMIT 1",
                    (dev_id,),
                )
                if drows:
                    dims = (
                        str(drows[0][0] or ""), str(drows[0][1] or ""), str(drows[0][2] or ""),
                        str(drows[0][3] or ""), str(drows[0][4] or ""), str(drows[0][5] or ""),
                        str(drows[0][6] or ctype),
                    )
            except Exception:  # noqa: BLE001
                pass
        dkey = (ctype, dims[0], dims[1], dims[2], dims[3], dims[4], dims[5])
        ditem = device_rows.setdefault(dkey, {"users": set(), "sessions": set(), "active_seconds": 0})
        ditem["users"].add(uid)
        if session_id:
            ditem["sessions"].add(str(session_id))
        ditem["active_seconds"] += sec

    # 计费数据按用户归属当日（兼容计费表未迁移/未开通）
    credits_by_user: dict[str, int] = {}
    recharge_by_user: dict[str, int] = {}
    refund_by_user: dict[str, int] = {}
    try:
        for uid, amount in database.query(
            "SELECT user_id, SUM(available_delta_micro + frozen_delta_micro) "
            "FROM credit_transaction WHERE type IN ('SETTLE','DEDUCT','EXPIRE') "
            "AND created_at >= ? AND created_at < ? GROUP BY user_id",
            (day_start.isoformat(), day_end.isoformat()),
        ):
            credits_by_user[str(uid)] = max(0, -int(amount or 0))
    except Exception:  # noqa: BLE001
        pass
    try:
        for uid, amount in database.query(
            "SELECT buyer_user_id, SUM(amount_cents) FROM commerce_order "
            "WHERE status IN ('paid','fulfilled','partially_refunded','refunded') "
            "AND paid_at >= ? AND paid_at < ? GROUP BY buyer_user_id",
            (day_start.isoformat(), day_end.isoformat()),
        ):
            recharge_by_user[str(uid)] = int(amount or 0)
    except Exception:  # noqa: BLE001
        pass
    try:
        for uid, amount in database.query(
            "SELECT user_id, SUM(amount_cents) FROM refund_order "
            "WHERE payment_refund_status = 'succeeded' AND completed_at >= ? AND completed_at < ? "
            "GROUP BY user_id",
            (day_start.isoformat(), day_end.isoformat()),
        ):
            refund_by_user[str(uid)] = int(amount or 0)
    except Exception:  # noqa: BLE001
        pass

    # 当日新增注册用户
    try:
        new_users = len(database.query(
            "SELECT user_id FROM auth_user WHERE tenant_id = ? AND created_at >= ? "
            "AND created_at < ? AND deleted_at IS NULL",
            (tenant, day_start.isoformat(), day_end.isoformat()),
        ))
    except Exception:  # noqa: BLE001
        new_users = 0

    with database.transaction():
        for table in ("user_daily_stat", "client_daily_stat", "device_stat_daily"):
            database.execute(f"DELETE FROM {table} WHERE stat_date = ?", (stat_date,))
        database.execute(
            "DELETE FROM ops_metric_daily WHERE stat_date = ? AND metric_key LIKE ?",
            (stat_date, METRIC_PREFIX + "%"),
        )
        client_agg: dict[str, dict[str, Any]] = {}
        for (uid, ctype), bucket in buckets.items():
            database.execute(
                "INSERT INTO user_daily_stat "
                "(stat_date, user_id, client_type, active_seconds, session_count, message_count, "
                "run_count, credits_consumed, recharge_cents, refund_cents, first_active_at, "
                "last_active_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    stat_date, uid, ctype, bucket["active_seconds"], len(bucket["sessions"]),
                    bucket["messages"], bucket["runs"], credits_by_user.get(uid, 0),
                    recharge_by_user.get(uid, 0), refund_by_user.get(uid, 0),
                    bucket["first"], bucket["last"], now,
                ),
            )
            citem = client_agg.setdefault(ctype, {"users": set(), "sessions": set(), "active_seconds": 0})
            citem["users"].add(uid)
            citem["sessions"].update(bucket["sessions"])
            citem["active_seconds"] += bucket["active_seconds"]

        for ctype, citem in client_agg.items():
            database.execute(
                "INSERT INTO client_daily_stat "
                "(stat_date, client_type, active_users, session_count, active_seconds, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (stat_date, ctype, len(citem["users"]), len(citem["sessions"]),
                 citem["active_seconds"], now),
            )
        for (ctype, model, os_name, os_version, browser, browser_version, app_version), ditem in device_rows.items():
            database.execute(
                "INSERT INTO device_stat_daily "
                "(stat_date, client_type, device_model, os_name, os_version, browser_name, "
                "browser_version, app_version, active_users, session_count, active_seconds, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (stat_date, ctype, model, os_name, os_version, browser, browser_version,
                 app_version, len(ditem["users"]), len(ditem["sessions"]),
                 ditem["active_seconds"], now),
            )

        metrics = _daily_metrics(stat_date, tenant, database, buckets, new_users)
        for key, info in metrics.items():
            database.execute(
                "INSERT INTO ops_metric_daily "
                "(stat_date, metric_key, dimension_key, metric_value, extra_json, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                (stat_date, METRIC_PREFIX + key, "", float(info["value"] or 0),
                 json.dumps(info.get("extra", {}), ensure_ascii=False), now),
            )
    return {"stat_date": stat_date, "updated_at": now, "users": len(buckets), "new_users": new_users}


def _daily_metrics(
    stat_date: str, tenant: str, db: Any,
    buckets: dict[tuple[str, str], dict[str, Any]], new_users: int,
) -> dict[str, dict[str, Any]]:
    users = {uid for uid, _ in buckets}
    active_seconds = sum(b["active_seconds"] for b in buckets.values())
    sessions = sum(len(b["sessions"]) for b in buckets.values())
    messages = sum(b["messages"] for b in buckets.values())
    return {
        "new_users": {"value": new_users, "extra": {}},
        "dau": {"value": len(users), "extra": {}},
        "active_seconds": {"value": active_seconds, "extra": {}},
        "session_count": {"value": sessions, "extra": {}},
        "message_count": {"value": messages, "extra": {}},
        "recharge_cents": {
            "value": sum(int(r[0] or 0) for r in db.query(
                "SELECT SUM(recharge_cents) FROM user_daily_stat WHERE stat_date = ?", (stat_date,)
            )),
            "extra": {},
        },
        "refund_cents": {
            "value": sum(int(r[0] or 0) for r in db.query(
                "SELECT SUM(refund_cents) FROM user_daily_stat WHERE stat_date = ?", (stat_date,)
            )),
            "extra": {},
        },
        "credits_consumed": {
            "value": sum(int(r[0] or 0) for r in db.query(
                "SELECT SUM(credits_consumed) FROM user_daily_stat WHERE stat_date = ?", (stat_date,)
            )),
            "extra": {},
        },
    }


def aggregate_range(
    from_date: str, to_date: str, tenant: str = "default", *, db: Any = None
) -> list[dict[str, Any]]:
    start = date.fromisoformat(_valid_date(from_date))
    end = date.fromisoformat(_valid_date(to_date))
    if end < start:
        raise ValueError("invalid_date_range")
    results = []
    cur = start
    while cur <= end and (end - cur).days < 366:
        results.append(aggregate_daily(cur.isoformat(), tenant, db=db))
        cur += timedelta(days=1)
    return results


def enqueue_daily_aggregation(
    stat_date: str, tenant: str = "default", *, db: Any = None
) -> dict[str, Any]:
    """幂等入队日聚合任务（复用 B7-2 background_job 事实源）。"""
    from cangqing_product.background_jobs import enqueue_job

    return enqueue_job(
        tenant, "analytics_daily_aggregate", _valid_date(stat_date),
        payload={"stat_date": _valid_date(stat_date)}, db=db,
    )


def run_due_aggregations(tenant: str = "default", *, db: Any = None, limit: int = 20) -> dict[str, Any]:
    """消费到期日聚合任务（幂等、失败退避重试，与在线面板隔离）。"""
    from cangqing_product.background_jobs import run_due_jobs

    return run_due_jobs(
        tenant,
        handlers={"analytics_daily_aggregate": lambda payload: aggregate_daily(
            str(payload.get("stat_date") or ""), tenant, db=db
        )},
        db=db,
        limit=limit,
    )


# ------------------------------------------------------------------ 查询辅助
def _latest_metric_date(db: Any) -> str | None:
    rows = db.query("SELECT MAX(stat_date) FROM ops_metric_daily WHERE metric_key LIKE ?", (METRIC_PREFIX + "%",))
    return str(rows[0][0]) if rows and rows[0][0] else None


def _sum_rows(rows: list[tuple]) -> Any:
    if not rows or rows[0][0] is None:
        return None
    return int(rows[0][0] or 0)


def _registered_users(db: Any, tenant: str) -> int:
    rows = db.query(
        "SELECT COUNT(*) FROM auth_user WHERE tenant_id = ? AND deleted_at IS NULL",
        (tenant,),
    )
    return int(rows[0][0] or 0) if rows else 0


def _client_filter(value: str | None) -> str:
    return value if value in CLIENT_TYPES else ""


def _metric_value(
    db: Any, key: str, from_date: str | None, to_date: str | None, client: str = "",
) -> Any:
    # 具备客户端维度的使用指标从 client_daily_stat 取数，避免选择 Web/小程序后仍展示全端总量。
    if client and key in {"active_seconds", "session_count", "message_count"}:
        sql = f"SELECT SUM({key}) FROM client_daily_stat WHERE client_type = ?"
        params: list[Any] = [client]
    else:
        sql = "SELECT SUM(metric_value) FROM ops_metric_daily WHERE metric_key = ?"
        params = [METRIC_PREFIX + key]
    if from_date:
        sql += " AND stat_date >= ?"
        params.append(from_date)
    if to_date:
        sql += " AND stat_date <= ?"
        params.append(to_date)
    rows = db.query(sql, tuple(params))
    return _sum_rows(rows)


def _distinct_active_users(db: Any, from_date: str, to_date: str, client: str = "") -> int:
    sql = "SELECT COUNT(DISTINCT user_id) FROM user_daily_stat WHERE stat_date >= ? AND stat_date <= ?"
    params: list[Any] = [from_date, to_date]
    if client:
        sql += " AND client_type = ?"
        params.append(client)
    rows = db.query(sql, tuple(params))
    return int(rows[0][0] or 0) if rows else 0


def _apply_small_group_threshold(items: list[dict[str, Any]], key_field: str = "label") -> list[dict[str, Any]]:
    """低于最小分组阈值的分组合并为「其他」，防止小样本反推个人。"""
    threshold = min_group_threshold()
    kept = [dict(item) for item in items if int(item.get("users", 0)) >= threshold]
    small = [item for item in items if int(item.get("users", 0)) < threshold]
    if small:
        other_users = sum(int(item.get("users", 0)) for item in small)
        # 合并后的「其他」仍必须达到最小阈值，否则该分组本身也可能暴露小样本。
        if other_users >= threshold:
            kept.append({key_field: "其他（小样本合并）", "users": other_users, "merged_groups": len(small)})
    return kept


def _csv_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        text = "'" + text
    return text.replace("\r", " ").replace("\n", " ")


# ------------------------------------------------------------------ 路由
def create_user_analytics_router() -> APIRouter:
    router = APIRouter()

    # ---------------------------------------------------- 消费端：活跃事件上报
    @router.post("/api/activity/events")
    async def activity_event_report(body: ActivityEventIn, request: Request) -> JSONResponse:
        from cangqing_product.consumer import profile_user_id
        from cangqing_product.identity import gateway_actor

        try:
            actor, _role, tenant = gateway_actor(request)
            user_id = profile_user_id(tenant, actor)
            if not user_id:
                return JSONResponse({"detail": "未登录"}, status_code=401)
            idem = str(request.headers.get("idempotency-key", "") or "").strip()[:128] or body.idempotency_key
            with _consumer_db(tenant) as db:
                result = record_activity_event(
                    db, tenant, user_id,
                    client_type=body.client_type, event_type=body.event_type,
                    active_seconds=body.active_seconds, session_id=body.session_id,
                    run_id=body.run_id, device_id=body.device_id,
                    occurred_at=body.occurred_at, idempotency_key=idem, source=body.source,
                )
            return JSONResponse(result, status_code=200 if result.get("duplicate") else 201)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc), "code": "invalid_activity_event"}, status_code=400)
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- O1 面板总览
    @router.get("/api/ops/analytics/overview")
    async def analytics_overview(request: Request) -> JSONResponse:
        from cangqing_product.consumer_auth import consumer_tenant

        try:
            with _consumer_db(consumer_tenant()) as db:
                _ctx, error = _ops_guard(db, request, ("ops.analytics.read",))
                if error is not None:
                    return error
                tenant = consumer_tenant()
                latest = _latest_metric_date(db)
                today = _now().astimezone(SHANGHAI_TZ).date().isoformat()
                from_raw = request.query_params.get("from")
                to_raw = request.query_params.get("to")
                client = _client_filter(request.query_params.get("client"))
                from_date = _valid_date(from_raw, latest) if (from_raw or to_raw) else latest
                to_date = _valid_date(to_raw, latest) if (from_raw or to_raw) else latest
                updated_at = str(latest or "")
                billing_ok, billing_reason = _billing_available()

                metrics: dict[str, Any] = {}
                metrics["registered_users"] = _metric_envelope(
                    "registered_users", _registered_users(db, tenant), updated_at=updated_at,
                )
                metrics["new_users"] = _metric_envelope(
                    "new_users", _metric_value(db, "new_users", from_date, to_date), updated_at=updated_at,
                )
                has_stat = bool(db.query("SELECT 1 FROM user_daily_stat LIMIT 1"))
                # DAU 是单日指标，不应把所选日期范围内的用户去重后误当成日活。
                dau_date = to_date or latest or today
                metrics["dau"] = _metric_envelope(
                    "dau", _distinct_active_users(db, dau_date, dau_date, client)
                    if has_stat else None,
                    updated_at=updated_at,
                )
                for period, days in (("wau", 7), ("mau", 30)):
                    end_d = date.fromisoformat(_valid_date(to_date, today))
                    start_d = (end_d - timedelta(days=days - 1)).isoformat()
                    metrics[period] = _metric_envelope(
                        period, _distinct_active_users(db, start_d, end_d.isoformat(), client)
                        if has_stat else None,
                        updated_at=updated_at,
                    )
                for key in ("active_seconds", "session_count", "message_count"):
                    metrics[key] = _metric_envelope(
                        key, _metric_value(db, key, from_date, to_date, client)
                        if (latest is not None or has_stat) else None,
                        updated_at=updated_at,
                    )
                for key in ("conversion", "credits", "cost"):
                    metrics[key] = _metric_envelope(
                        key, None, available=billing_ok,
                        unavailable_reason=billing_reason, updated_at=updated_at,
                    )
                return JSONResponse({
                    "available": True,
                    "stat_date": latest,
                    "from": from_date, "to": to_date,
                    "client": client or "all",
                    "today_increment_enabled": today_increment_enabled(),
                    "min_group_threshold": min_group_threshold(),
                    "metrics": metrics,
                })
        except Exception:  # noqa: BLE001
            logger.exception("运营分析总览查询失败")
            return _storage_unavailable()

    # ---------------------------------------------------- 指标趋势
    @router.get("/api/ops/analytics/trends")
    async def analytics_trends(request: Request) -> JSONResponse:
        try:
            with _consumer_db("default") as db:
                _ctx, error = _ops_guard(db, request, ("ops.analytics.read",))
                if error is not None:
                    return error
                metric = str(request.query_params.get("metric") or "dau").strip()[:64]
                key = metric if metric.startswith(METRIC_PREFIX) else METRIC_PREFIX + metric
                granularity = str(request.query_params.get("granularity") or "day")
                if granularity not in ("day", "week", "month"):
                    return JSONResponse({"detail": "invalid_granularity"}, status_code=400)
                from_date = _valid_date(request.query_params.get("from"), "2000-01-01")
                to_date = _valid_date(request.query_params.get("to"), None)
                client = _client_filter(request.query_params.get("client"))
                client_filter_applied = bool(client and metric in {
                    "dau", "active_seconds", "session_count", "message_count",
                })
                if client_filter_applied and metric == "dau":
                    rows = db.query(
                        "SELECT stat_date, COUNT(DISTINCT user_id) FROM user_daily_stat "
                        "WHERE client_type = ? AND stat_date >= ? AND stat_date <= ? "
                        "GROUP BY stat_date ORDER BY stat_date",
                        (client, from_date, to_date or "2999-12-31"),
                    )
                elif client_filter_applied:
                    rows = db.query(
                        f"SELECT stat_date, SUM({metric}) FROM client_daily_stat "
                        "WHERE client_type = ? AND stat_date >= ? AND stat_date <= ? "
                        "GROUP BY stat_date ORDER BY stat_date",
                        (client, from_date, to_date or "2999-12-31"),
                    )
                else:
                    rows = db.query(
                        "SELECT stat_date, metric_value FROM ops_metric_daily "
                        "WHERE metric_key = ? AND stat_date >= ? AND stat_date <= ? ORDER BY stat_date",
                        (key, from_date, to_date or "2999-12-31"),
                    )
                points: list[dict[str, Any]] = []
                for stat_date, value in rows:
                    d = date.fromisoformat(str(stat_date))
                    bucket = str(stat_date) if granularity == "day" else (
                        f"{d.isocalendar()[0]}-W{d.isocalendar()[1]:02d}" if granularity == "week"
                        else d.strftime("%Y-%m")
                    )
                    points.append({"date": str(stat_date), "bucket": bucket, "value": float(value or 0)})
                return JSONResponse({
                    "metric": metric, "granularity": granularity, "definition": METRIC_DEFINITIONS.get(metric, {}),
                    "client": client or "all", "client_filter_applied": client_filter_applied,
                    "empty": not points, "points": points,
                })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 留存（cohort）
    @router.get("/api/ops/analytics/retention")
    async def analytics_retention(request: Request) -> JSONResponse:
        try:
            with _consumer_db("default") as db:
                _ctx, error = _ops_guard(db, request, ("ops.analytics.read",))
                if error is not None:
                    return error
                periods = [int(p) for p in str(request.query_params.get("period", "1,7,30")).split(",") if p.strip().isdigit()]
                periods = [p for p in periods if p in (1, 7, 30)] or [1, 7, 30]
                cohort = _valid_date(request.query_params.get("cohort"), None)
                from_date = _valid_date(request.query_params.get("from"), None)
                to_date = _valid_date(request.query_params.get("to"), None)
                client = _client_filter(request.query_params.get("client"))
                # 按注册日分组的新用户 cohort，在次日/7/30 日仍有有效活跃事件的比例。
                # 日期范围限定 cohort 注册日；客户端筛选限定留存活跃事件来源。
                try:
                    users = db.query(
                        "SELECT user_id, created_at FROM auth_user WHERE tenant_id = ? "
                        "AND deleted_at IS NULL AND created_at <= ?",
                        ("default", (to_date + "T23:59:59") if to_date else "2999-12-31"),
                    )
                except Exception:  # noqa: BLE001
                    users = []
                try:
                    active_sql = "SELECT user_id, stat_date FROM user_daily_stat"
                    active_params: tuple[Any, ...] = ()
                    if client:
                        active_sql += " WHERE client_type = ?"
                        active_params = (client,)
                    active = db.query(active_sql, active_params)
                except Exception:  # noqa: BLE001
                    active = []
                active_by_user: dict[str, set[str]] = {}
                for uid, d in active:
                    active_by_user.setdefault(str(uid), set()).add(str(d))
                cohorts: dict[str, set[str]] = {}
                for uid, created_at in users:
                    d = _shanghai_date(created_at)
                    if d:
                        cohorts.setdefault(d, set()).add(str(uid))
                rows: list[dict[str, Any]] = []
                for cohort_date in sorted(cohorts):
                    if cohort and cohort_date != cohort:
                        continue
                    if from_date and cohort_date < from_date:
                        continue
                    if to_date and cohort_date > to_date:
                        continue
                    uids = cohorts[cohort_date]
                    c_start = date.fromisoformat(cohort_date)
                    rates: dict[str, Any] = {}
                    for p in periods:
                        target = (c_start + timedelta(days=p)).isoformat()
                        retained = sum(1 for uid in uids if target in active_by_user.get(uid, set()))
                        rates[f"d{p}"] = round(retained * 100.0 / len(uids), 2) if uids else None
                    rows.append({"cohort": cohort_date, "users": len(uids), "rates": rates})
                return JSONResponse({
                    "definition": METRIC_DEFINITIONS["retention"],
                    "periods": periods, "from": from_date, "to": to_date, "client": client or "all",
                    "empty": not rows, "rows": rows,
                })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 活跃时间段与使用时长
    @router.get("/api/ops/analytics/activity")
    async def analytics_activity(request: Request) -> JSONResponse:
        try:
            with _consumer_db("default") as db:
                _ctx, error = _ops_guard(db, request, ("ops.analytics.read",))
                if error is not None:
                    return error
                from_date = _valid_date(request.query_params.get("from"), None)
                to_date = _valid_date(request.query_params.get("to"), None)
                client = _client_filter(request.query_params.get("client"))
                sql = "SELECT occurred_at, active_seconds, user_id, client_type FROM user_activity_event WHERE 1=1"
                params: list[Any] = []
                if from_date:
                    sql += " AND occurred_at >= ?"
                    params.append(_date_bounds(from_date)[0].isoformat())
                if to_date:
                    sql += " AND occurred_at < ?"
                    params.append(_date_bounds(to_date)[1].isoformat())
                if client:
                    sql += " AND client_type = ?"
                    params.append(client)
                try:
                    events = db.query(sql, tuple(params))
                except Exception:  # noqa: BLE001
                    events = []
                hours = [{"hour": h, "events": 0, "active_users": 0, "active_seconds": 0} for h in range(24)]
                seen: dict[int, set[str]] = {h: set() for h in range(24)}
                total_seconds = 0
                for occurred_at, active_seconds, user_id, _ctype in events:
                    dt = _parse_dt(occurred_at)
                    if dt is None:
                        continue
                    hour = dt.astimezone(SHANGHAI_TZ).hour
                    sec = max(0, min(int(active_seconds or 0), max_event_seconds()))
                    hours[hour]["events"] += 1
                    hours[hour]["active_seconds"] += sec
                    seen[hour].add(str(user_id or ""))
                    total_seconds += sec
                for h in range(24):
                    hours[h]["active_users"] = len(seen[h])
                return JSONResponse({
                    "definition": METRIC_DEFINITIONS["activity_hours"],
                    "timezone": "Asia/Shanghai",
                    "empty": not events,
                    "hours": hours,
                    "total_active_seconds": total_seconds,
                    "method": "有效活跃事件聚合（非登录减退出）",
                })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 转化/积分/成本（计费依赖）
    @router.get("/api/ops/analytics/conversion")
    @router.get("/api/ops/analytics/credits")
    @router.get("/api/ops/analytics/cost")
    async def analytics_billing_dependent(request: Request) -> JSONResponse:
        key = request.url.path.rsplit("/", 1)[-1]
        ok, reason = _billing_available()
        try:
            with _consumer_db("default") as db:
                _ctx, error = _ops_guard(db, request, ("ops.analytics.read",))
                if error is not None:
                    return error
                if not ok:
                    return JSONResponse(_metric_envelope(key, None, available=False, unavailable_reason=reason))
                latest = _latest_metric_date(db)
                from_date = _valid_date(request.query_params.get("from"), latest)
                to_date = _valid_date(request.query_params.get("to"), latest)
                if key == "credits":
                    data = {
                        "credits_consumed": _metric_value(db, "credits_consumed", from_date, to_date),
                        "recharge_cents": _metric_value(db, "recharge_cents", from_date, to_date),
                        "refund_cents": _metric_value(db, "refund_cents", from_date, to_date),
                    }
                    empty = all(v is None for v in data.values())
                elif key == "conversion":
                    # 分子/分母待产品/财务确认，不硬编码转化率，返回原始可核对计数
                    try:
                        paid_orders = db.query(
                            "SELECT COUNT(DISTINCT buyer_user_id) FROM commerce_order "
                            "WHERE status IN ('paid','fulfilled','partially_refunded','refunded')"
                        )
                        members = db.query(
                            "SELECT COUNT(DISTINCT user_id) FROM billing_subscription WHERE status = 'active'"
                        )
                    except Exception:  # noqa: BLE001
                        paid_orders, members = [], []
                    data = {
                        "paying_users": int(paid_orders[0][0] or 0) if paid_orders else 0,
                        "active_members": int(members[0][0] or 0) if members else 0,
                        "registered_users": _registered_users(db, "default"),
                        "rate": None,
                    }
                    empty = data["paying_users"] == 0 and data["active_members"] == 0
                else:  # cost
                    try:
                        total = db.query("SELECT SUM(cost_micro) FROM provider_cost_record")
                    except Exception:  # noqa: BLE001
                        total = []
                    value = int(total[0][0] or 0) if total and total[0][0] is not None else None
                    data = {"cost_micro": value, "currency": "CNY", "note": "口径待财务确认（P-02）"}
                    empty = value is None
                return JSONResponse({
                    **_metric_envelope(key, None if empty else data, updated_at=str(latest or "")),
                    "empty": empty,
                })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 画像分布与设备分布
    @router.get("/api/ops/analytics/distribution")
    async def analytics_distribution(request: Request) -> JSONResponse:
        try:
            with _consumer_db("default") as db:
                _ctx, error = _ops_guard(db, request, ("ops.analytics.read",))
                if error is not None:
                    return error
                grade_counts: dict[str, int] = {}
                try:
                    for grade, cnt in db.query(
                        "SELECT grade, COUNT(*) FROM consumer_profile WHERE tenant_id = ? GROUP BY grade",
                        ("default",),
                    ):
                        label = str(grade or "未绑定")
                        grade_counts[label] = grade_counts.get(label, 0) + int(cnt or 0)
                except Exception:  # noqa: BLE001
                    pass
                grades = _apply_small_group_threshold(
                    [{"label": k, "users": v} for k, v in sorted(grade_counts.items())]
                )
                from_date = _valid_date(request.query_params.get("from"), None)
                to_date = _valid_date(request.query_params.get("to"), None)
                client_sql = "SELECT client_type, COUNT(DISTINCT user_id) FROM user_daily_stat WHERE 1=1"
                client_params: list[Any] = []
                if from_date:
                    client_sql += " AND stat_date >= ?"
                    client_params.append(from_date)
                if to_date:
                    client_sql += " AND stat_date <= ?"
                    client_params.append(to_date)
                client_sql += " GROUP BY client_type"
                client_rows = db.query(client_sql, tuple(client_params))
                clients = _apply_small_group_threshold(
                    [{"label": str(r[0] or ""), "users": int(r[1] or 0)} for r in client_rows]
                )
                rows = {"grade": grades, "client": clients}
                empty = not grades and not clients
                return JSONResponse({
                    "definition": METRIC_DEFINITIONS["distribution"],
                    "from": from_date, "to": to_date, "profile_scope": "current",
                    "min_group_threshold": min_group_threshold(),
                    "empty": empty, "rows": rows,
                })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    @router.get("/api/ops/analytics/devices")
    async def analytics_devices(request: Request) -> JSONResponse:
        try:
            with _consumer_db("default") as db:
                _ctx, error = _ops_guard(db, request, ("ops.analytics.read",))
                if error is not None:
                    return error
                from_date = _valid_date(request.query_params.get("from"), None)
                to_date = _valid_date(request.query_params.get("to"), None)
                sql = "SELECT os_name, os_version, browser_name, app_version, SUM(active_users) FROM device_stat_daily WHERE 1=1"
                params: list[Any] = []
                if from_date:
                    sql += " AND stat_date >= ?"
                    params.append(from_date)
                if to_date:
                    sql += " AND stat_date <= ?"
                    params.append(to_date)
                sql += " GROUP BY os_name, os_version, browser_name, app_version"
                try:
                    rows = db.query(sql, tuple(params))
                except Exception:  # noqa: BLE001
                    rows = []
                items = []
                for os_name, os_version, browser, app_version, users in rows:
                    label = " ".join(p for p in (
                        str(os_name or ""), str(os_version or ""), str(browser or ""), str(app_version or "")
                    ) if p) or "未标注"
                    items.append({"label": label, "users": int(users or 0)})
                items = _apply_small_group_threshold(items)
                return JSONResponse({
                    "definition": METRIC_DEFINITIONS["devices"],
                    "min_group_threshold": min_group_threshold(),
                    "empty": not items, "rows": items,
                })
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    # ---------------------------------------------------- 导出（脱敏/CSV 防注入/留审计）
    @router.post("/api/ops/analytics/export")
    async def analytics_export(request: Request) -> JSONResponse:
        from fastapi.responses import Response

        try:
            with _consumer_db("default") as db:
                context, error = _ops_guard(db, request, ("ops.analytics.export",))
                if error is not None:
                    return error
                assert context is not None
                actor = context["account"]
                reason = _decode_reason(request)
                if not reason:
                    return JSONResponse({"detail": "导出需提供 X-Ops-Reason 原因（确认脱敏）"}, status_code=400)
                from_date = _valid_date(request.query_params.get("from"), None)
                to_date = _valid_date(request.query_params.get("to"), None)
                client = _client_filter(request.query_params.get("client"))
                sql = "SELECT stat_date, client_type, active_users, session_count, active_seconds FROM client_daily_stat WHERE 1=1"
                params: list[Any] = []
                if from_date:
                    sql += " AND stat_date >= ?"
                    params.append(from_date)
                if to_date:
                    sql += " AND stat_date <= ?"
                    params.append(to_date)
                if client:
                    sql += " AND client_type = ?"
                    params.append(client)
                sql += " ORDER BY stat_date, client_type LIMIT 5000"
                rows = db.query(sql, tuple(params))
                buf = io.StringIO()
                writer = csv.writer(buf)
                writer.writerow(["统计日期", "客户端", "活跃用户数", "会话数", "有效使用时长(秒)"])
                for row in rows:
                    writer.writerow([_csv_cell(v) for v in row])
                _audit(
                    db, request, account_id=actor["account_id"], account_name=actor["username"],
                    action="ops.analytics.export", target_type="ops_analytics", target_id="",
                    after={"rows": len(rows), "from": from_date, "to": to_date, "client": client or "all"},
                    reason=reason,
                )
                content = "\ufeff" + buf.getvalue()  # UTF-8 BOM 防止表格公式误解析
                return Response(
                    content=content.encode("utf-8"),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="ops-analytics.csv"'},
                )
        except Exception:  # noqa: BLE001
            return _storage_unavailable()

    return router
