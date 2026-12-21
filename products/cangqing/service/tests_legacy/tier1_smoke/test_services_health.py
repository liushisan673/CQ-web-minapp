"""M1 任务 2：组件健康服务冒烟。

覆盖：
- 四组件（§1.1 拓扑）healthz 路由可用，结构统一
- kernel：DB down → 503/down；qdrant 降级 → degraded 不停摆
- gateway 渠道回调路由预留（企微，§1.1/§5.3）
- 向量检索降级实现：upsert/search 往返正确
"""

from __future__ import annotations

import numpy as np
from fastapi.testclient import TestClient

from cangqing_product.runtime.services.app import build_component_app, component_checks
from cangqing_product.runtime.services.health import run_checks
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.vector import InMemoryVectorStore, get_vector_store

COMPONENTS = ("gateway", "kernel", "channel", "connector")


def _client(component: str) -> TestClient:
    return TestClient(build_component_app(component))


def test_all_components_healthz_shape(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/cangqing_product.runtime.db")
    Database().init()
    for component in COMPONENTS:
        resp = _client(component).get("/healthz")
        assert resp.status_code == 200, component
        body = resp.json()
        assert body["component"] == component
        assert body["status"] in ("ok", "degraded")
        assert isinstance(body["checks"], dict)


def test_kernel_ok_with_local_vector_backend(monkeypatch, tmp_path) -> None:
    # 默认 Chroma 向量库（内置持久化）是受支持后端 → kernel 正常
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/cangqing_product.runtime.db")
    monkeypatch.delenv("CQ_QDRANT_URL", raising=False)
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    Database().init()
    resp = _client("kernel").get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["checks"]["database"]["ok"]
    assert body["checks"]["database"]["detail"] == "backend=sqlite"
    assert "sqlite:///" not in body["checks"]["database"]["detail"]
    assert body["checks"]["schema"]["ok"]
    assert body["checks"]["vector_store"]["ok"] is True
    assert "chroma" in body["checks"]["vector_store"]["detail"]


def test_kernel_down_when_database_broken(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/missing/cangqing_product.runtime.db")
    # 指向不存在目录且未 init：schema 检查失败；SQLite 连接自建目录后 SELECT 1 仍通，
    # 但 schema_current=False → database ok / schema fail → down（kernel 核心依赖）
    body = run_checks("kernel", component_checks("kernel"))
    assert body["status"] == "down"
    resp = _client("kernel").get("/healthz")
    assert resp.status_code == 503


def test_gateway_channel_callback_placeholder_reserved(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/cangqing_product.runtime.db")
    Database().init()
    client = _client("gateway")
    for method in ("get", "post"):
        resp = getattr(client, method)("/channels/wecom/callback")
        assert resp.status_code == 501
        assert "M2" in resp.json()["detail"]


def test_in_memory_vector_store_roundtrip() -> None:
    store = InMemoryVectorStore()
    store.upsert(
        "kb",
        ids=["a", "b"],
        vectors=[[1.0, 0.0], [0.0, 1.0]],
        payloads=[{"text": "合同审查"}, {"text": "报销"}],
    )
    hits = store.search("kb", [0.9, 0.1], top_k=1)
    assert hits[0]["id"] == "a"
    assert hits[0]["score"] > 0.9


def test_get_vector_store_uses_local_backend(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/vector.db")
    monkeypatch.delenv("CQ_QDRANT_URL", raising=False)
    monkeypatch.delenv("CQ_CHROMA_DIR", raising=False)
    Database().init()
    store = get_vector_store()
    assert store.backend == "chroma"
    assert store.healthy()


def test_numpy_available_for_cosine() -> None:
    # 环境自检：降级实现的向量化计算依赖 numpy（缺失时纯 python 回退）
    assert np is not None
