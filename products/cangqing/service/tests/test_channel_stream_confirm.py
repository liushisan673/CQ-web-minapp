"""外部渠道会话：助手流式落库 + 渠道内文本确认（回复「确认」/「取消」续跑）。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from cangqing_product.runtime.channels.base import ChannelEnvelope
from cangqing_product.runtime.channels.inbox import RunnerInbox
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.confirm import (
    classify_confirmation,
    confirmation_prompt,
    summarize_confirmation,
)
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_CHANNEL_STREAM_PERSIST_INTERVAL_MS", "0")
    database = Database(f"sqlite:///{tmp_path}/channel-stream.db")
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status) "
        "VALUES ('emp-1', '员工', 'p', '1', 'active')"
    )
    return database


def test_confirm_helpers():
    assert classify_confirmation(" 确认！") == "confirm"
    assert classify_confirmation("OK") == "confirm"
    assert classify_confirmation("取消。") == "cancel"
    assert classify_confirmation("帮我建个日程") is None
    payload = json.dumps({
        "schedule": {
            "summary": "开会",
            "starttime": 1797498000,
            "endtime": 1797501600,
            "description": "苍擎 AI 数字员工代刘佳慧创建的个人日程。",
            "attendees": [{"userid": "LiuJiaHui"}],
            "reminders": {"isremind": 1, "isrepeat": 0, "remindbeforeevent_secs": 900},
        }
    }, ensure_ascii=False)
    heading, lines = summarize_confirmation(
        "wecom.app-schedule", "schedule_create", payload,
    )
    assert heading == "创建企业微信日程「开会」"
    start = datetime.fromtimestamp(1797498000).strftime("%Y-%m-%d %H:%M")
    end = datetime.fromtimestamp(1797501600).strftime("%Y-%m-%d %H:%M")
    assert f"时间：{start}–{end[11:]}" in lines
    assert "参与人：LiuJiaHui" in lines
    assert "提醒：开始前 15 分钟" in lines
    assert any(line.startswith("备注：") for line in lines)
    assert all("wecom." not in line and "{" not in line for line in lines)

    prompt = confirmation_prompt([{
        "tool": "wecom.app-schedule",
        "action": "schedule_create",
        "question": f"请确认是否{heading}？",
        "heading": heading,
        "summary": lines,
    }])
    assert "请确认是否创建企业微信日程「开会」？" in prompt
    assert "• 时间：" in prompt
    assert "wecom.app-schedule" not in prompt
    assert '"schedule"' not in prompt
    assert "回复「确认」" in prompt and "回复「取消」" in prompt
    reminder = confirmation_prompt([{}], reminder=True)
    assert "当前有待确认的操作" in reminder


def test_inbox_persists_user_early_and_streams_assistant(db):
    class StreamRunner:
        def __init__(self) -> None:
            self.db = db
            self.tenant_id = "default"
            self.mid_snapshot: dict | None = None

        async def run(self, employee_id, text, **kwargs):
            observer = kwargs["model_observer"]
            session_id = kwargs["session_id"]
            # 模型开始前用户消息已经落库，控制台无需等整轮结束。
            rows = db.query(
                "SELECT role, content FROM session_message "
                "WHERE session_id = ? ORDER BY created_at ASC",
                (session_id,),
            )
            assert [(r[0], r[1]) for r in rows] == [("user", "你好")]

            await observer({"phase": "start", "turn": 0})
            await observer({"text": "你"})
            row = db.query(
                "SELECT id, content, meta FROM session_message "
                "WHERE session_id = ? AND role = 'assistant'",
                (session_id,),
            )[0]
            self.mid_snapshot = {
                "id": row[0], "content": row[1], "meta": json.loads(row[2]),
            }
            await observer({"text": "好"})
            return SimpleNamespace(
                employee_id=employee_id, session_id=session_id,
                status="completed", final_text="你好", interrupts=[],
                event_ids=[], attachments=[],
            )

    runner = StreamRunner()
    inbox = RunnerInbox(runner)
    result = asyncio.run(inbox(
        "emp-1",
        ChannelEnvelope(channel="wecom", chat_id="chat-1", sender="ext-1", content="你好"),
    ))
    assert result.final_text == "你好"
    assert runner.mid_snapshot is not None
    assert runner.mid_snapshot["content"] == "你"
    assert runner.mid_snapshot["meta"]["streaming"] is True

    session_id = result.session_id
    messages = ProjectStore(db).messages(session_id)
    assert [(m["role"], m["content"]) for m in messages] == [
        ("user", "你好"), ("assistant", "你好"),
    ]
    # 收尾后去掉 streaming 标记并更新为最终正文（同一 id）。
    assert messages[1]["id"] == runner.mid_snapshot["id"]
    assert messages[1]["meta"] == {"entry": "channel", "channel": "wecom"}
    assert "streaming" not in messages[1]["meta"]


def test_inbox_prompts_confirmation_and_resumes_on_reply(db):
    class ConfirmRunner:
        def __init__(self) -> None:
            self.db = db
            self.tenant_id = "default"
            self.pending = [{
                "approval_id": "wecom-mcp:1",
                "tool": "wecom.app-schedule",
                "action": "schedule_create",
                "heading": "创建企业微信日程「开会」",
                "summary": ["时间：2026-12-17 17:00–18:00", "参与人：LiuJiaHui"],
                "question": "请确认是否创建企业微信日程「开会」？",
                "payload": '{"schedule":{"summary":"开会"}}',
            }]
            self.run_calls = 0
            self.resume_calls: list[tuple] = []

        async def run(self, employee_id, text, **kwargs):
            self.run_calls += 1
            return SimpleNamespace(
                employee_id=employee_id, session_id=kwargs.get("session_id"),
                status="completed", final_text="未预期的普通执行",
                interrupts=[], event_ids=[], attachments=[],
            )

        async def pending_interrupts(self, session_id):
            return list(self.pending)

        async def resume(
            self, session_id, value, *, channel=None, user_id=None,
            tool_observer=None, model_observer=None,
        ):
            self.resume_calls.append((session_id, value, channel, user_id))
            if model_observer is not None:
                await model_observer({"phase": "start", "turn": 0})
                await model_observer({"text": "日程已创建"})
            return SimpleNamespace(
                employee_id="emp-1", session_id=session_id,
                status="completed", final_text="日程已创建",
                interrupts=[], event_ids=[], attachments=[],
            )

    runner = ConfirmRunner()
    inbox = RunnerInbox(runner)
    envelope = ChannelEnvelope(
        channel="weixin", chat_id="wx-1", sender="wx-user", content="确认",
    )
    result = asyncio.run(inbox("emp-1", envelope))
    assert result.final_text == "日程已创建"
    assert runner.run_calls == 0
    assert len(runner.resume_calls) == 1
    session_id, value, channel, user_id = runner.resume_calls[0]
    assert (value, channel, user_id) == ("确认", "weixin", "wx-user")

    stored = ProjectStore(db).messages(session_id)
    assert [(m["role"], m["content"]) for m in stored] == [
        ("user", "确认"), ("assistant", "日程已创建"),
    ]
    audit = db.query(
        "SELECT payload FROM audit_event WHERE session_id = ? AND event_type = 'message_in'",
        (session_id,),
    )
    assert audit
    assert any("confirmation" in str(row[0]) for row in audit)

    # 待确认期间发其他内容：不续跑、不新开模型轮次，只提示先确认或取消。
    reminder = asyncio.run(inbox(
        "emp-1",
        ChannelEnvelope(
            channel="weixin", chat_id="wx-1", sender="wx-user", content="改到明天",
        ),
    ))
    assert "请先回复「确认」" in str(reminder.final_text)
    assert runner.run_calls == 0
    assert len(runner.resume_calls) == 1
    reminder_rows = ProjectStore(db).messages(session_id)
    reminder_assistant = [
        item for item in reminder_rows if item["role"] == "assistant"
    ][-1]
    assert reminder_assistant["meta"]["kind"] == "confirmation_request"
    assert reminder_assistant["meta"]["confirmation"]["heading"] == "创建企业微信日程「开会」"
    assert "时间：2026-12-17 17:00–18:00" in reminder_assistant["meta"]["confirmation"]["lines"]

    # 回复「取消」同样续跑，由工具确认环节返回未确认结果。
    asyncio.run(inbox(
        "emp-1",
        ChannelEnvelope(
            channel="weixin", chat_id="wx-1", sender="wx-user", content="取消",
        ),
    ))
    assert runner.resume_calls[-1][1] == "取消"
