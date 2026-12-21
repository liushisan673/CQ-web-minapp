"""自研模型管理回归：厂商模板 / 密钥加密 / 动态模型 / 默认模型 / 运行时装配。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/models.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_LLM_PROVIDER", "mock")
    database = Database()
    database.init()
    return database


@pytest.fixture
def kernel(db):
    return TestClient(build_component_app("kernel"))


class _ModelStub(BaseHTTPRequestHandler):
    last_path: str = ""

    def log_message(self, *args):  # noqa: ANN002 - 静音测试服务
        return

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        type(self).last_path = self.path
        if self.path.endswith("/models"):
            self._json({"data": [{"id": "stub-chat"}, {"id": "stub-pro"}]})
        elif self.path.endswith("/api/tags"):
            self._json({"models": [{"name": "ollama-one"}]})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        type(self).last_path = self.path
        if self.path.endswith("/chat/completions"):
            length = int(self.headers.get("Content-Length") or 0)
            _ = self.rfile.read(length)
            self._json(
                {
                    "choices": [{"message": {"role": "assistant", "content": "pong"}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                }
            )
        else:
            self._json({"error": "not found"}, 404)


@pytest.fixture
def model_stub():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ModelStub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _create(kernel: TestClient, base_url: str, **overrides):
    body = {
        "name": "测试厂商",
        "template_id": "custom",
        "base_url": base_url,
        "api_key": "sk-unit-test-secret",
        "models": ["stub-chat"],
        "default_model": "stub-chat",
        "enabled": True,
        **overrides,
    }
    resp = kernel.post("/models/providers", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["provider"]


def test_provider_crud_key_masked_and_status(db, kernel, model_stub):
    templates = kernel.get("/models/templates").json()
    assert templates["total"] >= 5
    assert any(t["id"] == "deepseek" for t in templates["items"])

    provider = _create(kernel, model_stub)
    assert provider["api_key_set"] is True
    assert provider["is_default"] is True
    assert "sk-unit-test-secret" not in json.dumps(provider, ensure_ascii=False)
    assert db.query("SELECT COUNT(*) FROM audit_event WHERE event_type='admin_action'")[0][0] >= 1

    listed = kernel.get("/models/providers").json()
    assert listed["total"] == 1
    assert "sk-unit-test-secret" not in json.dumps(listed, ensure_ascii=False)

    status = kernel.get("/model/status").json()
    assert status["configured"] is True
    assert status["provider"] == "测试厂商"
    assert status["model"] == "stub-chat"
    assert status["api_key_set"] is True

    updated = kernel.put(
        f"/models/providers/{provider['id']}",
        json={"name": "测试厂商 2", "models": ["stub-chat", "stub-pro"], "default_model": "stub-pro"},
    )
    assert updated.status_code == 200
    assert updated.json()["provider"]["default_model"] == "stub-pro"

    deleted = kernel.delete(f"/models/providers/{provider['id']}")
    assert deleted.status_code == 200
    assert kernel.get("/models/providers").json()["total"] == 0
    assert kernel.get("/model/status").json()["configured"] is False


def test_refresh_models_and_test_connection(kernel, model_stub):
    provider = _create(kernel, model_stub, models=[], default_model=None)
    refreshed = kernel.post(f"/models/providers/{provider['id']}/refresh")
    assert refreshed.status_code == 200, refreshed.text
    assert set(refreshed.json()["models"]) == {"stub-chat", "stub-pro"}

    tested = kernel.post(f"/models/providers/{provider['id']}/test")
    assert tested.status_code == 200, tested.text
    assert tested.json()["ok"] is True
    assert tested.json()["models"]


def test_discover_models_without_saving(kernel, model_stub):
    """新建表单的“获取模型”：只发现，不落库、不需要先保存供应商。"""
    resp = kernel.post(
        "/models/discover",
        json={"base_url": model_stub, "api_key": "sk-discover-only"},
    )
    assert resp.status_code == 200, resp.text
    assert set(resp.json()["models"]) == {"stub-chat", "stub-pro"}
    assert kernel.get("/models/providers").json()["total"] == 0


def test_provider_tenant_isolation_and_same_id(monkeypatch, tmp_path):
    """034 复合主键后，Store 不能按裸 id 读写其他租户的同 ID 供应商。"""
    from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore
    from cangqing_product.runtime.storage.tenant import tenant_scope

    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/models-tenant.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "cd" * 32)
    database = Database()
    database.init()
    with tenant_scope("tenant-a"):
        store_a = ModelConfigStore(Database(database.url, tenant_id="tenant-a"))
        a = store_a.create(
            name="A 私有模型", template_id="custom", base_url="http://a.invalid/v1",
            api_key="sk-a-secret", models=["a-model"], default_model="a-model",
        )
        # 模拟迁移后不同租户出现同一个 provider id。
        database.execute("UPDATE llm_provider SET id = 'shared-provider' WHERE id = ?", (a.id,))
        a = store_a.get("shared-provider")
        assert a is not None and a.name == "A 私有模型"

    with tenant_scope("tenant-b"):
        store_b = ModelConfigStore(Database(database.url, tenant_id="tenant-b"))
        assert store_b.list() == []
        assert store_b.get("shared-provider") is None
        assert store_b.default_provider() is None
        assert store_b.decrypt_key("shared-provider") is None
        b = store_b.create(
            name="B 私有模型", template_id="custom", base_url="http://b.invalid/v1",
            api_key="sk-b-secret", models=["b-model"], default_model="b-model",
        )
        database.execute("UPDATE llm_provider SET id = 'shared-provider' WHERE id = ?", (b.id,))
        b = store_b.get("shared-provider")
        assert b is not None and b.name == "B 私有模型"
        assert store_b.decrypt_key("shared-provider") == "sk-b-secret"
        assert store_b.update("shared-provider", name="B 改名").name == "B 改名"
        store_b.set_default("shared-provider", "b-model")
        store_b.delete("shared-provider")
        assert store_b.get("shared-provider") is None

    with tenant_scope("tenant-a"):
        store_a = ModelConfigStore(Database(database.url, tenant_id="tenant-a"))
        assert store_a.get("shared-provider") is not None
        assert store_a.get("shared-provider").name == "A 私有模型"
        assert store_a.decrypt_key("shared-provider") == "sk-a-secret"
        assert store_a.default_provider().name == "A 私有模型"
        assert store_a.update("shared-provider", name="A 再改名").name == "A 再改名"
        assert database.query(
            "SELECT count(*) FROM llm_provider WHERE id = 'shared-provider'"
        )[0][0] == 1


def test_provider_http_tenant_matrix_and_member_forbidden(db, kernel, monkeypatch, model_stub):
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    admin_a = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "tenant-a"}
    admin_b = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "tenant-b"}
    member_a = {"x-cq-user": "alice", "x-cq-role": "member", "x-cq-tenant-id": "tenant-a"}
    body = {
        "name": "A 供应商", "template_id": "custom", "base_url": model_stub,
        "api_key": "sk-http-a-secret", "models": ["a-model"], "default_model": "a-model",
        "enabled": True,
    }
    created = kernel.post("/models/providers", headers=admin_a, json=body)
    assert created.status_code == 200, created.text
    provider_id = created.json()["provider"]["id"]
    db.execute("UPDATE llm_provider SET id = 'shared-http-id' WHERE id = ?", (provider_id,))

    assert kernel.post("/models/providers", headers=member_a, json={
        **body, "name": "member 不应创建",
    }).status_code == 403
    assert kernel.put(
        "/models/providers/shared-http-id", headers=admin_b, json={"name": "B 越权改名"},
    ).status_code == 400
    assert kernel.delete("/models/providers/shared-http-id", headers=admin_b).status_code == 404
    assert kernel.post(
        "/models/providers/shared-http-id/default", headers=admin_b, json={"model": "x"},
    ).status_code == 400
    assert kernel.get("/models/providers", headers=admin_b).json()["total"] == 0
    assert kernel.get("/model/status", headers=admin_b).json()["configured"] is False

    listed_a = kernel.get("/models/providers", headers=admin_a).json()
    assert listed_a["total"] == 1
    assert listed_a["items"][0]["name"] == "A 供应商"
    assert kernel.get("/model/status", headers=admin_a).json()["provider"] == "A 供应商"
    audit_rows = db.query("SELECT event_type, payload FROM audit_event")
    assert all("sk-http-a-secret" not in str(row) for row in audit_rows)


def test_runtime_get_model_uses_database(kernel, model_stub, monkeypatch):
    provider = _create(kernel, model_stub, models=["stub-chat"], default_model="stub-chat")
    assert provider["is_default"] is True

    monkeypatch.setenv("CQ_LLM_PROVIDER", "db")
    from cangqing_product.runtime.kernel.llm.registry import get_model

    model = get_model()
    assert model.model == "stub-chat"
    assert model.base_url == model_stub
    assert model.provider == "测试厂商"


@pytest.mark.asyncio
async def test_skill_test_uses_openai_compatible_http(db, model_stub, monkeypatch):
    from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore
    from cangqing_product.runtime.kernel.skills import SkillStore

    monkeypatch.setenv("CQ_LLM_PROVIDER", "db")
    ModelConfigStore(db).create(
        name="本地 HTTP 供应商", template_id="custom", base_url=model_stub,
        api_key="sk-test", models=["stub-chat"], default_model="stub-chat",
    )
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES ('skill-http-emp', '技能 HTTP 员工', 'pack', '1', 'active', '{}', 'default')"
    )
    store = SkillStore(db)
    skill = store.create(
        "skill-http-emp", name="HTTP 技能", instruction="按测试输入返回结果",
    )
    result = await store.test_skill("skill-http-emp", skill["id"], "hello")
    assert result["status"] == "completed", result["error"]
    assert result["output"] == "pong"
    rows = db.query(
        "SELECT payload FROM audit_event WHERE channel = 'skill_test' AND event_type = 'model_call'"
    )
    assert len(rows) == 1
    payload = json.loads(rows[0][0])
    assert payload["reply_model"] == "stub-chat"
    assert payload["usage"]["prompt_tokens"] == 1
    assert payload["usage"]["completion_tokens"] == 1


def test_runner_default_model_uses_explicit_tenant(tmp_path, monkeypatch):
    from cangqing_product.runtime.kernel.llm.model_store import ModelConfigStore
    from cangqing_product.runtime.kernel.runner import KernelRunner

    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/runner-model.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_LLM_PROVIDER", "db")
    db = Database()
    db.init()
    tenant_db = db.for_tenant("tenant-a")
    ModelConfigStore(tenant_db).create(
        name="A 供应商", template_id="custom", base_url="http://a-model.invalid/v1",
        api_key="sk-a", models=["a-chat"], default_model="a-chat",
    )

    # 不进入 tenant_scope：后台任务/直接调用也必须使用 runner 自己的租户。
    runner = KernelRunner(tenant_db, tenant_id="tenant-a")
    model = runner._resolve_model()
    assert model.model == "a-chat"
    assert model.base_url == "http://a-model.invalid/v1"
    db.close()
