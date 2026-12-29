"""运营端模型管理接口回归（/api/ops/models*）。"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI, Request

from cangqing_product.bff import create_app
from cangqing_product.ops import create_ops_account
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def ops_db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'ops_models.db'}")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_OPS_SESSION_TTL", "3600")
    monkeypatch.delenv("CQ_TRUST_GATEWAY_HEADERS", raising=False)
    db = Database()
    db.init()
    create_ops_account(
        db,
        username="opsadmin",
        password="OpsPass123",
        display_name="运营管理员",
        must_change_password=False,
    )
    now = "2026-12-28T00:00:00+00:00"
    db.execute(
        "INSERT INTO ops_role (role_id, name, description, permissions_json, is_builtin, created_at, updated_at) "
        "VALUES ('model_reader', '模型只读', '', ?, 0, ?, ?)",
        (json.dumps(["ops.model.read"]), now, now),
    )
    create_ops_account(
        db,
        username="reader",
        password="ReaderPass123",
        role_id="model_reader",
        must_change_password=False,
    )
    yield db
    db.close()


def _kernel_app() -> tuple[FastAPI, list[dict]]:
    calls: list[dict] = []
    app = FastAPI()

    @app.get("/models/templates")
    async def templates():
        calls.append({"method": "GET", "path": "/models/templates"})
        return {"items": [{"id": "deepseek", "name": "DeepSeek"}], "total": 1}

    @app.get("/models/providers")
    async def list_providers():
        calls.append({"method": "GET", "path": "/models/providers"})
        return {
            "items": [
                {
                    "id": "p1",
                    "name": "DeepSeek",
                    "template_id": "deepseek",
                    "protocol": "openai_compatible",
                    "base_url": "https://api.deepseek.com",
                    "api_key_set": True,
                    "models": ["deepseek-chat"],
                    "default_model": "deepseek-chat",
                    "enabled": True,
                    "is_default": True,
                }
            ],
            "total": 1,
        }

    @app.post("/models/discover")
    async def discover(request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append({"method": "POST", "path": "/models/discover", "payload": payload})
        return {"models": ["m1", "m2"], "total": 2}

    @app.post("/models/providers")
    async def create_provider(request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append({"method": "POST", "path": "/models/providers", "payload": payload})
        return {
            "provider": {
                "id": "p-new",
                "name": payload.get("name"),
                "api_key_set": bool(payload.get("api_key")),
                "models": payload.get("models", []),
                "enabled": True,
            }
        }

    @app.put("/models/providers/{provider_id}")
    async def update_provider(provider_id: str, request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append(
            {
                "method": "PUT",
                "path": f"/models/providers/{provider_id}",
                "payload": payload,
            }
        )
        return {
            "provider": {
                "id": provider_id,
                "name": payload.get("name", "DeepSeek"),
                "api_key_set": True,
                "models": payload.get("models", ["deepseek-chat"]),
                "default_model": payload.get("default_model"),
            }
        }

    @app.delete("/models/providers/{provider_id}")
    async def delete_provider(provider_id: str):
        calls.append({"method": "DELETE", "path": f"/models/providers/{provider_id}"})
        return {"detail": "ok"}

    @app.post("/models/providers/{provider_id}/refresh")
    async def refresh_provider(provider_id: str):
        calls.append({"method": "POST", "path": f"/models/providers/{provider_id}/refresh"})
        return {"provider_id": provider_id, "models": ["deepseek-chat", "deepseek-reasoner"]}

    @app.post("/models/providers/{provider_id}/test")
    async def test_provider(provider_id: str):
        calls.append({"method": "POST", "path": f"/models/providers/{provider_id}/test"})
        return {"ok": True, "models": ["deepseek-chat"], "message": "连接成功"}

    @app.post("/models/providers/{provider_id}/default")
    async def default_provider(provider_id: str, request: Request):
        payload = json.loads(await request.body() or b"{}")
        calls.append(
            {
                "method": "POST",
                "path": f"/models/providers/{provider_id}/default",
                "payload": payload,
            }
        )
        return {"provider": {"id": provider_id, "default_model": payload.get("model")}}

    return app, calls


async def _client():
    kernel_app, calls = _kernel_app()
    app = create_app(
        kernel_base_url="http://kernel.internal",
        kernel_transport=httpx.ASGITransport(app=kernel_app),
    )
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops.local"
    )
    return client, calls


async def test_models_requires_ops_session(ops_db):
    client, calls = await _client()
    async with client:
        response = await client.get("/api/ops/models/providers")
    assert response.status_code == 401
    assert calls == []


async def test_models_read_permission_and_manage_forbidden(ops_db):
    client, calls = await _client()
    async with client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"username": "reader", "password": "ReaderPass123"},
        )
        assert login.status_code == 200
        providers = await client.get("/api/ops/models/providers")
        assert providers.status_code == 200
        assert providers.json()["items"][0]["id"] == "p1"

        templates = await client.get("/api/ops/models/templates")
        assert templates.status_code == 200

        denied = await client.post(
            "/api/ops/models/providers",
            json={"name": "x", "template_id": "custom", "base_url": "http://x"},
        )
        assert denied.status_code == 403
        assert "ops.model.manage" in denied.text
        assert len(calls) == 2


async def test_models_forward_lifecycle_and_audit(ops_db):
    client, calls = await _client()
    async with client:
        login = await client.post(
            "/api/ops/auth/login",
            json={"username": "opsadmin", "password": "OpsPass123"},
        )
        assert login.status_code == 200

        discover = await client.post(
            "/api/ops/models/discover",
            json={"base_url": "https://api.deepseek.com", "api_key": "sk-live-secret"},
        )
        assert discover.status_code == 200
        assert discover.json()["models"] == ["m1", "m2"]

        created = await client.post(
            "/api/ops/models/providers",
            json={
                "name": "DeepSeek 运营",
                "template_id": "deepseek",
                "base_url": "https://api.deepseek.com",
                "api_key": "sk-live-secret",
                "models": ["deepseek-chat"],
                "default_model": "deepseek-chat",
                "enabled": True,
            },
            headers={"X-Ops-Reason": "%E6%B7%BB%E5%8A%A0%E4%BE%9B%E5%BA%94%E5%95%86"},
        )
        assert created.status_code == 200
        assert created.json()["provider"]["api_key_set"] is True
        create_call = calls[-1]
        assert create_call["path"] == "/models/providers"
        assert create_call["payload"]["api_key"] == "sk-live-secret"

        refreshed = await client.post("/api/ops/models/providers/p-new/refresh")
        assert refreshed.status_code == 200
        assert refreshed.json()["models"] == ["deepseek-chat", "deepseek-reasoner"]

        tested = await client.post("/api/ops/models/providers/p-new/test")
        assert tested.status_code == 200
        assert tested.json()["ok"] is True

        defaulted = await client.post(
            "/api/ops/models/providers/p-new/default",
            json={"model": "deepseek-reasoner"},
        )
        assert defaulted.status_code == 200
        assert defaulted.json()["provider"]["default_model"] == "deepseek-reasoner"

        patched = await client.patch(
            "/api/ops/models/providers/p-new",
            json={"name": "DeepSeek 改名"},
        )
        assert patched.status_code == 200
        assert calls[-1]["method"] == "PUT"
        assert calls[-1]["path"] == "/models/providers/p-new"

        credentials = await client.post(
            "/api/ops/models/providers/p-new/credentials",
            json={"api_key": "sk-rotated-secret", "name": "不应透传"},
        )
        assert credentials.status_code == 200
        cred_call = calls[-1]
        assert cred_call["payload"] == {"api_key": "sk-rotated-secret"}

        bad_credentials = await client.post(
            "/api/ops/models/providers/p-new/credentials", json={}
        )
        assert bad_credentials.status_code == 400

        deleted = await client.delete("/api/ops/models/providers/p-new")
        assert deleted.status_code == 200
        assert calls[-1]["method"] == "DELETE"

    audit_rows = ops_db.query(
        "SELECT action, target_id, reason, result, after_json FROM ops_audit_log "
        "WHERE action LIKE 'ops.model.%'"
    )
    assert len(audit_rows) >= 7
    dumped = json.dumps(audit_rows, ensure_ascii=False, default=str)
    assert "sk-live-secret" not in dumped
    assert "sk-rotated-secret" not in dumped
    create_row = next(r for r in audit_rows if r[0] == "ops.model.provider_create")
    assert create_row[2] == "添加供应商"
    assert create_row[3] == "success"
    cred_row = next(r for r in audit_rows if r[0] == "ops.model.credentials_write")
    assert cred_row[1] == "p-new"
