"""M2 外接 MCP 连接器配置存储/API 回归。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.connectors.base import ConnectorError
from cangqing_product.runtime.connectors.store import ConnectorStore
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/connectors.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database()
    database.init()
    return database


def test_store_encrypts_env_and_returns_runtime_config(db):
    store = ConnectorStore(db)
    created = store.upsert(
        name="erpnext",
        command="python",
        args=["-m", "cangqing_product.runtime.connectors.adapters.erpnext_stdio"],
        env={"ERPNEXT_API_KEY": "secret-key", "ERPNEXT_URL": "http://localhost:8080"},
        cwd="/opt/cangqing",
        enabled=True,
        timeout_seconds=60,
    )
    assert created["env_keys"] == ["ERPNEXT_API_KEY", "ERPNEXT_URL"]
    assert "secret-key" not in str(created)
    cfg = store.runtime_configs()["erpnext"]
    assert cfg.env["ERPNEXT_API_KEY"] == "secret-key"
    assert cfg.timeout == 60
    assert cfg.cwd == "/opt/cangqing"


def test_store_rejects_bad_name_and_deletes(db):
    store = ConnectorStore(db)
    with pytest.raises(ConnectorError):
        store.upsert(name="bad name", command="python")
    with pytest.raises(ConnectorError):
        store.upsert(name="crm.v2", command="python")
    assert store.upsert(name="远程CRM", command="python")["name"] == "远程CRM"
    assert store.delete("远程CRM") is True
    store.upsert(name="crm", command="python")
    assert store.delete("crm") is True
    assert store.delete("crm") is False


def test_connector_api_crud(db):
    client = TestClient(build_component_app("kernel"))
    created = client.post(
        "/connectors",
        json={
            "name": "erpnext",
            "command": "python",
            "args": ["-m", "cangqing_product.runtime.connectors.adapters.erpnext_stdio"],
            "env": {"ERPNEXT_URL": "http://localhost:8080"},
            "enabled": True,
            "timeout_seconds": 30,
        },
    )
    assert created.status_code == 200, created.text
    listed = client.get("/connectors")
    assert listed.status_code == 200
    assert [x["name"] for x in listed.json()["items"]] == ["erpnext"]
    updated = client.put("/connectors/erpnext", json={"command": "python3", "enabled": False})
    assert updated.status_code == 200
    assert updated.json()["connector"]["enabled"] is False
    deleted = client.delete("/connectors/erpnext")
    assert deleted.status_code == 200
    assert client.get("/connectors").json()["items"] == []
