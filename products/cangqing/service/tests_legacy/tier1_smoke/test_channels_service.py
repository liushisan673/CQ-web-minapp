"""M1 任务4 服务层冒烟：channel 组件 Web 对话路由 + kernel 组件留痕检索路由。

控制台视角的端到端链路（HTTP 形态）::

    POST /channels/web/message（channel 组件）
        → WebChannel（基类收口）→ RunnerInbox → KernelRunner
        → 全程事件流落库
    GET /audit/events?session_id=...（kernel 组件，只读检索）
        → AuditQuery → 事件流可查

注：channel 运行态为进程级单例（生产单 DB 语义）；测试间用
reset_channel_runtime() 隔离。同一 runner 多轮对话共享一个事件循环
（uvicorn 单循环；TestClient 每实例独立循环，故每测试单轮对话）。
模型经 registry 注入脚本化 mock（CQ_LLM_PROVIDER），真实模型接入为
M1 验收前置任务（GOAL.md 红线）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall
from cangqing_product.runtime.kernel.llm.mock import MockChatModel
from cangqing_product.runtime.kernel.llm.registry import register_model_factory
from cangqing_product.runtime.services.app import build_component_app, reset_channel_runtime
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"

#: 脚本化 mock provider 名（经 registry 注入，走服务真实装配路径）
_SCRIPTED_PROVIDER = "mock_scripted_for_service_test"


def _scripted_model() -> MockChatModel:
    return MockChatModel(script=[
        ModelReply(tool_calls=[
            ToolCall(id="c1", name="kb.search", args={"query": "付款条款 风险"}),
        ]),
        ModelReply(text="(mock) 已检索资料库：付款条款预付比例超50%属于高风险。"),
    ])


@pytest.fixture
def app_db(monkeypatch, tmp_path):
    """独立 DB + 已导入测试员工 + 脚本化 mock 模型 + 干净的渠道运行态。"""
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/cangqing_product.runtime.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "9f" * 32)
    monkeypatch.setenv("CQ_LLM_PROVIDER", _SCRIPTED_PROVIDER)
    register_model_factory(_SCRIPTED_PROVIDER, _scripted_model)
    db = Database()
    db.init()
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
    reset_channel_runtime()
    return db


def _message_body(**over) -> dict:
    body = {
        "employee_id": "contract-reviewer",
        "chat_id": "console-chat-1",
        "user_id": "u-console",
        "text": "帮我看付款条款风险",
    }
    body.update(over)
    return body


class TestChannelServiceRoutes:
    def test_channels_listing_with_setup_spec(self, app_db):
        """GET /channels：注册表 + 启用状态 + 表单声明（控制台渠道管理页）。"""
        resp = TestClient(build_component_app("channel")).get("/channels")
        assert resp.status_code == 200
        channels = resp.json()["channels"]
        web = [c for c in channels if c["name"] == "web"][0]
        assert web["display_name"] == "控制台对话端"
        assert web["enabled"] is True  # 内置渠道默认启用
        assert web["setup"]["fields"][0]["name"] == "allow_from"
        by_name = {c["name"]: c for c in channels}
        assert by_name["weixin"]["connect_kind"] == "qr"
        assert by_name["feishu"]["connect_kind"] == "qr"
        assert by_name["wecom"]["connect_kind"] == "credentials"
        assert by_name["dingtalk"]["connect_kind"] == "credentials"

    def test_channel_account_crud_and_identity_binding(self, app_db):
        """多实例管理 API 不回凭据明文；外部身份可绑定到本地用户。"""
        client = TestClient(build_component_app("channel"))
        created = client.post("/channel-accounts", json={
            "channel_name": "wecom", "label": "销售企微",
            "employee_id": "contract-reviewer", "enabled": False,
            "credentials": {"bot_id": "bot-1", "secret": "very-secret"},
        })
        assert created.status_code == 200, created.text
        account = created.json()["account"]
        assert account["credential_keys"] == ["bot_id", "secret"]
        assert "credentials" not in account

        patched = client.patch(f"/channel-accounts/{account['id']}", json={
            "label": "销售企微二号", "enabled": False,
        })
        assert patched.status_code == 200, patched.text
        assert patched.json()["account"]["label"] == "销售企微二号"
        assert patched.json()["account"]["credential_keys"] == ["bot_id", "secret"]

        binding = client.put("/channel-identities/bind", json={
            "channel": "wecom", "external_user_id": "zhangsan", "user_id": "u-local",
        })
        assert binding.status_code == 200, binding.text
        identities = client.get("/channel-identities", params={"channel": "wecom"})
        assert identities.status_code == 200
        item = next(i for i in identities.json()["items"]
                    if i["external_user_id"] == "zhangsan")
        assert item["user_id"] == "u-local"
        assert any(u["id"] == "u-local" for u in identities.json()["users"])

        deleted = client.delete(f"/channel-accounts/{account['id']}")
        assert deleted.status_code == 200
        assert client.delete(f"/channel-accounts/{account['id']}").status_code == 404

    def test_web_message_round_then_audit_queryable(self, app_db):
        """Web 渠道 HTTP 一轮对话 → 全程事件流 → kernel 组件只读检索。"""
        client = TestClient(build_component_app("channel"))
        resp = client.post("/channels/web/message", json=_message_body())
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "completed"
        assert body["event_count"] >= 4  # message_in + model_call + tool_call + message_out
        session_id = body["session_id"]

        # kernel 组件只读检索（控制台留痕页形态）
        kernel = TestClient(build_component_app("kernel"))
        r = kernel.get("/audit/events", params={"session_id": session_id})
        assert r.status_code == 200
        page = r.json()
        assert page["total"] == body["event_count"]
        types = [e["event_type"] for e in page["items"]]
        assert types[0] == "message_in"
        assert "model_call" in types and "tool_call" in types
        assert types[-1] == "message_out"
        assert all(e["channel"] == "web" for e in page["items"])

        # 过滤参数组合
        r2 = kernel.get("/audit/events", params={
            "session_id": session_id, "event_type": "tool_call",
        })
        assert r2.json()["total"] == types.count("tool_call")

    def test_channel_config_upsert_and_allow_from(self, app_db):
        """PUT /channels/web/config：加密凭据落库 + allowFrom 拒收 403。"""
        client = TestClient(build_component_app("channel"))
        resp = client.put("/channels/web/config", json={
            "enabled": True, "credentials": {"allow_from": "u-allowed"},
        })
        assert resp.status_code == 200
        cfg = resp.json()["config"]
        assert cfg["enabled"] is True
        assert cfg["credential_keys"] == ["allow_from"]  # 只回字段名，不回明文

        # 白名单外用户 → 403（基类 allowFrom 收口）
        r403 = client.post(
            "/channels/web/message", json=_message_body(user_id="u-stranger")
        )
        assert r403.status_code == 403
        assert "allowFrom" in r403.json()["detail"]

    def test_web_message_unknown_employee_400(self, app_db):
        client = TestClient(build_component_app("channel"))
        resp = client.post(
            "/channels/web/message", json=_message_body(employee_id="no-such")
        )
        assert resp.status_code == 400
