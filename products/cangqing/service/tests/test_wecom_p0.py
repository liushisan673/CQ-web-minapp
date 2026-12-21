"""企微 P0：客户端、加密、媒体、通讯录只读工具（MockTransport 单测）。"""

from __future__ import annotations

import httpx
import pytest

from cangqing_product.runtime.wecom.client import WecomClient, reset_token_cache
from cangqing_product.runtime.wecom.contacts import WecomContacts
from cangqing_product.runtime.wecom.crypto import WecomCrypto
from cangqing_product.runtime.wecom.errors import WecomError
from cangqing_product.runtime.wecom.media import download_media, upload_media
from cangqing_product.runtime.wecom.settings import WecomAppSettings

BASE_URL = "https://qyapi.weixin.qq.com"


@pytest.fixture(autouse=True)
def _clear_token_cache():
    reset_token_cache()
    yield
    reset_token_cache()


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)


def _wecom(http_client: httpx.AsyncClient) -> WecomClient:
    return WecomClient("corp-1", "secret-1", http_client=http_client)


def test_settings_from_env():
    settings = WecomAppSettings.from_env(
        {
            "CQ_WECOM_APP_CORP_ID": "corp-1",
            "CQ_WECOM_APP_SECRET": "secret-1",
            "CQ_WECOM_APP_AGENT_ID": "1000002",
            "CQ_WECOM_DIRECTORY_TTL": "60",
            "CQ_WECOM_TRUST_ENV": "1",
        }
    )
    assert settings is not None
    assert settings.corp_id == "corp-1"
    assert settings.agent_id == 1000002
    assert settings.directory_cache_ttl == 60.0
    assert settings.trust_env is True
    assert WecomAppSettings.from_env({}) is None


async def test_network_error_message_is_not_empty():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("")

    async with _client(handler) as http:
        with pytest.raises(WecomError) as exc:
            await WecomClient("corp-1", "secret-1", http_client=http).get_json(
                "/cgi-bin/gettoken"
            )
    assert "ConnectError" in exc.value.message


async def test_token_is_cached_and_reused():
    calls = {"token": 0, "list": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            calls["token"] += 1
            return httpx.Response(200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200})
        if request.url.path == "/cgi-bin/department/list":
            calls["list"] += 1
            assert request.url.params["access_token"] == "T1"
            return httpx.Response(200, json={"errcode": 0, "department": []})
        raise AssertionError(request.url)

    async with _client(handler) as http:
        client = _wecom(http)
        await client.get_json("/cgi-bin/department/list")
        await client.get_json("/cgi-bin/department/list")
    assert calls == {"token": 1, "list": 2}


async def test_token_invalid_refreshes_and_retries_once():
    calls = {"token": 0, "user": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            calls["token"] += 1
            return httpx.Response(
                200,
                json={"errcode": 0, "access_token": f"T{calls['token']}", "expires_in": 7200},
            )
        if request.url.path == "/cgi-bin/user/get":
            calls["user"] += 1
            if request.url.params["access_token"] == "T1":
                return httpx.Response(200, json={"errcode": 42001, "errmsg": "token expired"})
            assert request.url.params["access_token"] == "T2"
            return httpx.Response(
                200, json={"errcode": 0, "userid": "zhangsan", "name": "张三"}
            )
        raise AssertionError(request.url)

    async with _client(handler) as http:
        contacts = WecomContacts(_wecom(http))
        user = await contacts.get_user("zhangsan")
    assert user["name"] == "张三"
    assert calls == {"token": 2, "user": 2}


async def test_api_error_mapping():
    async def token_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200})

    async def api_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return await token_handler(request)
        return httpx.Response(200, json={"errcode": 60020, "errmsg": "not allow to access from your ip"})

    async with _client(api_handler) as http:
        client = _wecom(http)
        with pytest.raises(WecomError) as exc:
            await client.get_json("/cgi-bin/user/get", {"userid": "u1"})
    assert exc.value.code == "WECOM_API_ERROR"
    assert "白名单" in exc.value.message

    async def rate_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return await token_handler(request)
        return httpx.Response(200, json={"errcode": 45009, "errmsg": "api freq out of limit"})

    async with _client(rate_handler) as http:
        client = _wecom(http)
        with pytest.raises(WecomError) as exc2:
            await client.get_json("/cgi-bin/user/get", {"userid": "u1"})
    assert exc2.value.code == "RATE_LIMITED"


async def test_contacts_read_only_methods_and_masking():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200})
        if request.url.path == "/cgi-bin/user/get":
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "userid": "zhangsan",
                    "name": "张三",
                    "department": [1, 2],
                    "mobile": "13800001234",
                    "email": "zhangsan@example.com",
                    "position": "销售",
                    "status": 1,
                },
            )
        if request.url.path == "/cgi-bin/user/simplelist":
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "userlist": [
                        {"userid": "zhangsan", "name": "张三", "department": [1]},
                        {"userid": "lisi", "name": "李四", "department": [1]},
                    ],
                },
            )
        if request.url.path == "/cgi-bin/user/list":
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "userlist": [
                        {
                            "userid": "zhangsan",
                            "name": "张三",
                            "department": [1],
                            "mobile": "13800001234",
                            "email": "zhangsan@example.com",
                        }
                    ],
                },
            )
        if request.url.path == "/cgi-bin/tag/list":
            return httpx.Response(200, json={"errcode": 0, "taglist": [{"tagid": 7, "tagname": "销售"}]})
        raise AssertionError(request.url)

    async with _client(handler) as http:
        contacts = WecomContacts(_wecom(http))
        user = await contacts.get_user("zhangsan")
        assert user["department_ids"] == [1, 2]
        assert user["mobile"] == "138****1234"
        assert user["email"] == "z***@example.com"
        assert (await contacts.list_simple_users(1))[1]["userid"] == "lisi"
        detail = await contacts.list_detail_users(1)
        assert detail[0]["mobile"] == "138****1234"
        tags = await contacts.list_tags()
        assert tags == [{"id": 7, "name": "销售"}]


async def test_contacts_search_uses_department_index_and_cache():
    calls = {"departments": 0, "simple": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200})
        if request.url.path == "/cgi-bin/department/list":
            calls["departments"] += 1
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "department": [
                        {"id": 1, "name": "销售部", "parentid": 0},
                        {"id": 2, "name": "技术部", "parentid": 0},
                    ],
                },
            )
        if request.url.path == "/cgi-bin/user/simplelist":
            calls["simple"] += 1
            department = int(request.url.params["department_id"])
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "userlist": [
                        {"userid": f"user{department}", "name": f"员工{department}", "department": [department]}
                    ],
                },
            )
        raise AssertionError(request.url)

    clock = {"now": 1000.0}
    async with _client(handler) as http:
        contacts = WecomContacts(_wecom(http), now=lambda: clock["now"])
        first = await contacts.search_users("员工1")
        assert [item["userid"] for item in first] == ["user1"]
        second = await contacts.search_users("员工2")
        assert [item["userid"] for item in second] == ["user2"]
        # 索引命中后不再重复请求
        assert calls == {"departments": 1, "simple": 2}
        clock["now"] += 301
        await contacts.search_users("员工1")
    assert calls["departments"] == 2


async def test_media_upload_and_download():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200})
        if request.url.path == "/cgi-bin/media/upload":
            assert request.url.params["type"] == "image"
            assert b'name="media"' in request.content
            assert b"logo.png" in request.content
            return httpx.Response(200, json={"errcode": 0, "media_id": "MEDIA-1"})
        if request.url.path == "/cgi-bin/media/get":
            assert request.url.params["media_id"] == "MEDIA-1"
            return httpx.Response(
                200,
                content=b"\x89PNG\r\n",
                headers={
                    "content-type": "image/png",
                    "content-disposition": "attachment; filename*=UTF-8''%E5%9B%BE.png",
                },
            )
        raise AssertionError(request.url)

    async with _client(handler) as http:
        client = _wecom(http)
        uploaded = await upload_media(client, "image", "logo.png", b"\x89PNG\r\n")
        assert uploaded.media_id == "MEDIA-1"
        downloaded = await download_media(client, "MEDIA-1")
        assert downloaded.data.startswith(b"\x89PNG")
        assert downloaded.content_type == "image/png"
        assert downloaded.filename == "图.png"
        with pytest.raises(WecomError):
            await upload_media(client, "image", "empty.png", b"")


async def test_download_json_error_is_mapped():
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cgi-bin/gettoken":
            return httpx.Response(200, json={"errcode": 0, "access_token": "T1", "expires_in": 7200})
        return httpx.Response(
            200, json={"errcode": 40007, "errmsg": "invalid media_id"},
            headers={"content-type": "application/json"},
        )

    async with _client(handler) as http:
        with pytest.raises(WecomError) as exc:
            await download_media(_wecom(http), "bad")
    assert exc.value.code == "WECOM_API_ERROR"


def test_crypto_official_signature_and_decrypt():
    crypto = WecomCrypto(
        "QDG6eK",
        "jWmYm7qr5nMoAUwZRjGtBxmz3KA1tkAj3ykkR6q2B2C",
        "wx5823bf96d3bd56c7",
    )
    timestamp = "1409659589"
    nonce = "263014780"
    encrypt = (
        "P9nAzCzyDtyTWESHep1vC5X9xho/qYX3Zpb4yKa9SKld1DsH3Iyt3tP3zNdtp+4RPcs8TgAE7OaBO+FZXvnaqQ=="
    )
    signature = "5c45ff5e21c57e6ad56bac8758b79b1d9ac89fd3"
    assert crypto.verify_signature(signature, timestamp, nonce, encrypt)
    assert not crypto.verify_signature("0" * 40, timestamp, nonce, encrypt)
    # 官方样例密文对应的明文是 URL 验证 echostr（同时验证 receiveId 校验）
    assert crypto.decrypt(encrypt) == "1616140317555161061"


def test_crypto_round_trip_and_receive_id_check():
    crypto = WecomCrypto(
        "token-1", "jWmYm7qr5nMoAUwZRjGtBxmz3KA1tkAj3ykkR6q2B2C", "corp-1"
    )
    for text in ("", "hello", "你好，企业微信", "x" * 32, "y" * 33):
        encrypt, signature = crypto.encrypt(
            text, "1700000000", "nonce-1", random16=b"0123456789abcdef"
        )
        assert crypto.verify_signature(signature, "1700000000", "nonce-1", encrypt)
        assert crypto.decrypt(encrypt) == text

    crypto.assert_fresh("1700000000", now=1700000000)
    with pytest.raises(WecomError):
        crypto.assert_fresh("1700000000", now=1700001000)

    other = WecomCrypto(
        "token-1", "jWmYm7qr5nMoAUwZRjGtBxmz3KA1tkAj3ykkR6q2B2C", "corp-2"
    )
    encrypt, _ = crypto.encrypt("hello", "1700000000", "n", random16=b"0" * 16)
    with pytest.raises(WecomError) as exc:
        other.decrypt(encrypt)
    assert exc.value.code == "WECOM_DECRYPT_FAILED"



