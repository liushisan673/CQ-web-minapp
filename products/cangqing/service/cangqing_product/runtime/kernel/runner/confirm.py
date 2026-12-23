"""人工确认中断的渠道内确认辅助。

外部渠道（企业微信 / 微信等）无法展示可点击的确认卡片时，用会话内文本确认：
- 写工具 ``interrupt()`` 中断后，用简洁的中文摘要提示（不暴露内部工具名与原始
  JSON），用户回复「确认」/「取消」；
- 下一条入站消息按关键词分类，确认/取消经 ``runner.resume`` 续跑同一会话；
- 控制台会话页把同一中断渲染成确认卡片；控制台回复同样复用该分类，
  保证外部发起的待确认操作可在任一端完成。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Iterable

_CONFIRM_WORDS = frozenset(
    {
        "确认", "确认执行", "确认继续", "同意", "继续", "是", "是的", "好", "好的",
        "可以", "执行", "ok", "okay", "yes", "y", "confirm", "approved", "approve",
        "true", "1",
    }
)
_CANCEL_WORDS = frozenset(
    {
        "取消", "拒绝", "放弃", "算了", "不用了", "否", "不", "不要", "no", "n",
        "cancel", "reject", "rejected", "deny", "false", "0",
    }
)
_TRIM_PUNCT = " \t\r\n。.!！?？,，;；:：、~～"

_VERB_LABELS = {
    "create": "创建",
    "add": "添加",
    "update": "更新",
    "modify": "修改",
    "edit": "编辑",
    "delete": "删除",
    "remove": "移除",
    "cancel": "取消",
    "submit": "提交",
    "send": "发送",
    "push": "推送",
    "approve": "审批",
    "finish": "完成",
    "upload": "上传",
    "import": "导入",
    "write": "写入",
}
_RESOURCE_LABELS = {
    "schedule": "日程",
    "calendar": "日历",
    "meetingroom": "会议室",
    "meeting": "会议",
    "approval": "审批",
    "oa": "审批",
    "todo": "待办",
    "smartsheet": "智能表格",
    "doc": "文档",
    "document": "文档",
    "message": "消息",
    "contact": "通讯录",
    "contacts": "通讯录",
    "department": "部门",
    "tag": "标签",
}
_FIELD_LABELS = {
    "summary": "主题",
    "title": "标题",
    "subject": "主题",
    "name": "名称",
    "description": "备注",
    "desc": "备注",
    "content": "内容",
    "text": "内容",
    "starttime": "开始时间",
    "start_time": "开始时间",
    "startTime": "开始时间",
    "endtime": "结束时间",
    "end_time": "结束时间",
    "endTime": "结束时间",
    "time": "时间",
    "date": "日期",
    "location": "地点",
    "place": "地点",
    "attendees": "参与人",
    "attendee": "参与人",
    "userid": "成员",
    "userids": "成员",
    "user_list": "成员",
    "reminders": "提醒",
    "reminder": "提醒",
    "isremind": "是否提醒",
    "is_remind": "是否提醒",
    "isrepeat": "重复提醒",
    "is_repeat": "重复提醒",
    "remindbeforeevent_secs": "提前提醒",
    "remind_before_event_secs": "提前提醒",
    "template_id": "模板",
    "sp_no": "审批单号",
    "cal_id": "日历",
    "schedule_id": "日程",
    "schedule_id_list": "日程",
    "meeting_id": "会议",
    "admin_userid": "管理员",
    "creator_userid": "申请人",
    "to": "接收人",
    "to_user": "接收人",
    "chat_id": "会话",
    "is_whole_day": "全天",
    "op_mode": "重复处理",
}
_SKIP_FIELDS = frozenset(
    {
        "cal_id", "schedule_id", "schedule_id_list", "meeting_id",
        "op_mode", "op_start_time", "skip_attendees", "is_whole_day",
        "isremind", "isrepeat", "remindbeforeevent_secs",
    }
)


def classify_confirmation(text: Any) -> str | None:
    """把用户回复归类为 ``confirm`` / ``cancel``；其他内容返回 None。"""
    cleaned = str(text or "").strip().strip(_TRIM_PUNCT)
    cleaned = "".join(cleaned.split()).lower()
    if cleaned in _CONFIRM_WORDS:
        return "confirm"
    if cleaned in _CANCEL_WORDS:
        return "cancel"
    return None


def _tokens(value: Any) -> list[str]:
    return [t for t in re.split(r"[^a-z0-9]+", str(value or "").lower()) if t]


def _verb_resource(tool: str, action: str) -> tuple[str, str]:
    tokens = _tokens(action)
    verb = ""
    resource = ""
    for token in tokens:
        if not verb and token in _VERB_LABELS:
            verb = _VERB_LABELS[token]
        if not resource and token in _RESOURCE_LABELS:
            resource = _RESOURCE_LABELS[token]
    if not resource:
        for token in reversed(_tokens(tool)):
            if token in _RESOURCE_LABELS:
                resource = _RESOURCE_LABELS[token]
                break
    return verb, resource


def _parse_payload(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        return dict(payload)
    text = str(payload or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return {"内容": text}
    return data if isinstance(data, dict) else {"内容": data}


def _unwrap_payload(data: dict[str, Any]) -> dict[str, Any]:
    """单键壳（schedule/calendar/meeting…）展开成内层字段，便于摘要。"""
    if len(data) == 1:
        only = next(iter(data.values()))
        if isinstance(only, dict) and only:
            return only
    return data


def _is_timestamp(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value > 1_000_000_000
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip()) > 1_000_000_000
    return False


def _format_timestamp(value: Any) -> str:
    try:
        seconds = float(value)
        if seconds > 100_000_000_000:  # 毫秒时间戳
            seconds /= 1000.0
        return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return str(value)


def _format_duration(seconds: Any) -> str:
    try:
        value = int(float(seconds))
    except (TypeError, ValueError):
        return str(seconds)
    if value <= 0:
        return ""
    if value % 86400 == 0:
        return f"{value // 86400} 天"
    if value % 3600 == 0:
        return f"{value // 3600} 小时"
    if value % 60 == 0:
        return f"{value // 60} 分钟"
    return f"{value} 秒"


def _format_reminders(value: Any) -> str:
    if isinstance(value, dict):
        if "isremind" in value or "is_remind" in value:
            remind = value.get("isremind", value.get("is_remind"))
            if not remind:
                return "不提醒"
        secs = value.get(
            "remindbeforeevent_secs",
            value.get("remind_before_event_secs", value.get("seconds")),
        )
        label = f"开始前 {_format_duration(secs)}" if secs else "提醒"
        repeat = value.get("isrepeat", value.get("is_repeat"))
        if repeat:
            label += "（重复）"
        return label
    if isinstance(value, (list, tuple)):
        parts = [_format_reminders(item) for item in value]
        return "、".join(part for part in parts if part) or "提醒"
    return str(value)


def _format_attendees(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        names: list[str] = []
        for item in value:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("userid") or "").strip()
            else:
                name = str(item or "").strip()
            if name and name not in names:
                names.append(name)
        if not names:
            return ""
        shown = "、".join(names[:5])
        return f"{shown} 等 {len(names)} 人" if len(names) > 5 else shown
    if isinstance(value, dict):
        name = str(value.get("name") or value.get("userid") or "").strip()
        return name
    return str(value or "").strip()


def _format_value(key: str, value: Any) -> str:
    if value is None:
        return ""
    if _is_timestamp(value):
        return _format_timestamp(value)
    if key in ("attendees", "attendee", "userids", "user_list"):
        return _format_attendees(value)
    if key in ("reminders", "reminder") or isinstance(value, dict):
        if key in ("reminders", "reminder"):
            return _format_reminders(value)
        pairs = []
        for sub_key, sub_value in value.items():
            label = _FIELD_LABELS.get(sub_key, sub_key)
            text = _format_value(sub_key, sub_value)
            if text:
                pairs.append(f"{label} {text}")
        return "，".join(pairs)
    if isinstance(value, (list, tuple)):
        return "、".join(str(item) for item in value if item not in (None, ""))
    if isinstance(value, bool):
        return "是" if value else "否"
    text = str(value).strip()
    return text[:120] + "…" if len(text) > 120 else text


def summarize_confirmation(
    tool: str, action: str, payload: Any,
) -> tuple[str, list[str]]:
    """把工具/动作/参数转成简洁中文：返回（标题短语，详情行列表）。

    不返回内部工具名与原始 JSON；未知结构按常见字段名做通用摘要。
    """
    data = _unwrap_payload(_parse_payload(payload))
    verb, resource = _verb_resource(tool, action)
    if verb and resource:
        core = f"{verb}企业微信{resource}"
    elif verb:
        core = f"{verb}企业微信内容"
    elif resource:
        core = f"操作企业微信{resource}"
    else:
        core = "执行企业微信操作"

    subject = ""
    for key in ("summary", "title", "subject", "sp_no", "name"):
        raw = data.get(key)
        if isinstance(raw, (str, int, float)) and str(raw).strip():
            subject = str(raw).strip()[:24]
            break
    heading = f"{core}「{subject}」" if subject else core

    lines: list[str] = []
    consumed: set[str] = set()
    if subject:
        consumed.update({"summary", "title", "subject", "name"})

    # 起止时间合并成一行，避免两条重复日期。
    start = next((data.get(k) for k in ("starttime", "start_time", "startTime") if k in data), None)
    end = next((data.get(k) for k in ("endtime", "end_time", "endTime") if k in data), None)
    if _is_timestamp(start) and _is_timestamp(end):
        start_text = _format_timestamp(start)
        end_text = _format_timestamp(end)
        if start_text[:10] == end_text[:10]:
            lines.append(f"时间：{start_text}–{end_text[11:]}")
        else:
            lines.append(f"时间：{start_text} 至 {end_text}")
        consumed.update({"starttime", "start_time", "startTime", "endtime", "end_time", "endTime"})

    for key, value in data.items():
        if key in consumed or key in _SKIP_FIELDS:
            continue
        text = _format_value(key, value)
        if not text:
            continue
        label = _FIELD_LABELS.get(key, key)
        lines.append(f"{label}：{text}")
        if len(lines) >= 6:
            break

    return heading, lines


def confirmation_details(
    interrupts: Iterable[dict[str, Any]] | None,
) -> tuple[str, list[str]]:
    """从挂起中断载荷取标题短语与详情行（兼容只带 tool/action/payload 的旧载荷）。"""
    items = [item for item in (interrupts or []) if isinstance(item, dict)]
    first = items[0] if items else {}
    tool = str(first.get("tool") or first.get("approval_id") or "").strip()
    action = str(first.get("action") or "").strip()
    heading = str(first.get("heading") or "").strip()
    summary = first.get("summary")
    lines = [str(item) for item in summary if str(item).strip()] if isinstance(summary, list) else None
    if not heading or lines is None:
        derived_heading, derived_lines = summarize_confirmation(
            tool, action, first.get("payload"),
        )
        heading = heading or derived_heading
        if lines is None:
            lines = derived_lines
    return heading, lines or []


def confirmation_prompt(
    interrupts: Iterable[dict[str, Any]] | None, *, reminder: bool = False,
) -> str:
    """把挂起中断拼成外部渠道内确认提示（中文摘要，无工具名/JSON）。"""
    items = [item for item in (interrupts or []) if isinstance(item, dict)]
    first = items[0] if items else {}
    heading, lines = confirmation_details(items)
    question = str(first.get("question") or "").strip()
    if not question:
        question = f"请确认是否{heading}？" if heading else "请确认是否执行该操作？"
    if reminder:
        short = heading or question
        return (
            f"当前有待确认的操作：{short}\n"
            "请先回复「确认」继续执行，或回复「取消」放弃。"
        )
    parts = [question]
    bullets = [line for line in lines if line]
    if bullets:
        parts.append("\n".join(f"• {line}" for line in bullets[:6]))
    parts.append("回复「确认」继续执行，或回复「取消」放弃。")
    return "\n".join(parts)
