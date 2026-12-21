"""渠道扫码连接流程回归（不访问真实平台，mock 平台 HTTP）。"""

from __future__ import annotations

import asyncio

import pytest

from cangqing_product.runtime.channels.config import ChannelConfigStore
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/channels.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database()
    database.init()
    return database


def test_weixin_qr_flow_saves_encrypted_token(db, monkeypatch):
    from cangqing_product.runtime.channels.weixin.connect import WeixinConnect

    store = WeixinConnect(ChannelConfigStore(db))
    state = {"status": "need_verifycode"}

    async def fake_post(url, body, **kwargs):
        return {"qrcode": "qid-1", "qrcode_img_content": "https://liteapp.weixin.qq.com/q/demo"}

    async def fake_get(url, params):
        return {"status": state["status"], "bot_token": "bot-token-1", "baseurl": "https://ilinkai.weixin.qq.com"}

    monkeypatch.setattr(store, "_post", fake_post)
    monkeypatch.setattr(store, "_get", fake_get)

    started = asyncio.run(store.start(force=True))
    assert started["status"] == "pending"
    assert started["qr_url"].startswith("https://liteapp.weixin.qq.com/")

    pending = asyncio.run(store.poll(started["session_id"]))
    assert pending["status"] == "pending"
    assert pending["challenge"] == "verify_code"

    state["status"] = "confirmed"
    done = asyncio.run(store.poll(started["session_id"], verify_code="1234"))
    assert done["status"] == "succeeded"
    creds = ChannelConfigStore(db).credentials("weixin")
    assert creds["token"] == "bot-token-1"
    assert creds["base_url"] == "https://ilinkai.weixin.qq.com"
    asyncio.run(store.close())


def test_feishu_qr_flow_saves_app_credentials(db, monkeypatch):
    from cangqing_product.runtime.channels.feishu.connect import FeishuConnect

    store = FeishuConnect(ChannelConfigStore(db))

    async def fake_post(base, data):
        action = data.get("action")
        if action == "init":
            return {"supported_auth_methods": ["client_secret"]}
        if action == "begin":
            return {
                "device_code": "device-1",
                "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=ABCD",
                "interval": 2,
                "expires_in": 600,
            }
        if action == "poll":
            return {"client_id": "cli_demo", "client_secret": "secret_demo", "user_info": {"tenant_brand": "feishu"}}
        return {}

    monkeypatch.setattr(store, "_post", fake_post)
    started = asyncio.run(store.start(force=True, domain="feishu"))
    assert started["status"] == "pending"
    assert "/page/cli" in started["qr_url"]

    done = asyncio.run(store.poll(started["session_id"]))
    assert done["status"] == "succeeded"
    creds = ChannelConfigStore(db).credentials("feishu")
    assert creds["app_id"] == "cli_demo"
    assert creds["app_secret"] == "secret_demo"
    assert creds["domain"] == "feishu"
