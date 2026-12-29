"""W4 批 2 专项测试：B5-2 计量接入 Phase 2a（migration 078）。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cangqing_product import billing, billing_metering as metering
from cangqing_product.bff import create_app
from cangqing_product.ops import create_ops_account, create_ops_router
from cangqing_product.runtime.storage.db import Database

METERING_TABLES = ("billing_execution", "usage_event", "billing_detail", "provider_cost_record")


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ef" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/w4b2.db")
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_CONSUMER_TENANT", "default")
    monkeypatch.setenv("CQ_BILLING_MODE", "off")
    monkeypatch.delenv("CQ_PRODUCT_TENANT", raising=False)
    database = Database()
    database.init()
    create_ops_account(
        database, username="opsadmin", password="OpsPass123",
        display_name="运营管理员", must_change_password=False,
    )
    yield database
    database.close()


def _seed_user(db, phone: str = "13900000101") -> str:
    now = datetime.now(timezone.utc).isoformat()
    user_id = f"u-{phone}"
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at, user_id, display_name, email, mobile, title, source) "
        "VALUES (?,?,?, 'member', 'active', ?,?,?,?, '', ?, '', 'phone')",
        ("default", phone, "x", now, now, user_id, "测试用户", phone),
    )
    return user_id


def _pricing(db, *, base: int = 100, input_multiplier: str = "1") -> str:
    now = datetime.now(timezone.utc).isoformat()
    db.execute(
        "INSERT INTO pricing_version (pricing_version_id, version_no, base_tokens_per_credit, "
        "rounding_mode, status, effective_at, created_at) VALUES ('pv1',1,?,'ceil','active',?,?)",
        (base, now, now),
    )
    db.execute(
        "INSERT INTO model_pricing (model_pricing_id, pricing_version_id, model_name, "
        "input_multiplier, output_multiplier, created_at) VALUES ('mp1','pv1','mock',?,'1',?)",
        (input_multiplier, now),
    )
    return "pv1"


def _wallet(db) -> tuple[int, int]:
    rows = db.query("SELECT available_micro, frozen_micro FROM credit_wallet")
    return (int(rows[0][0]), int(rows[0][1])) if rows else (0, 0)


def _consumer_client() -> TestClient:
    app = FastAPI()
    app.include_router(create_ops_router())
    app.include_router(billing.create_billing_router())
    return TestClient(app)


def _headers(phone: str = "13900000101", client: str = "web") -> dict[str, str]:
    return {"x-cq-user": phone, "x-cq-role": "member", "x-cq-tenant-id": "default",
            "x-cq-client": client}


class _FakeModel:
    provider = "mock"

    def __init__(self, usage: dict | None = None, fail: bool = False):
        self.usage = usage if usage is not None else {"total_tokens": 100, "prompt_tokens": 100}
        self.fail = fail
        self.calls = 0

    async def ainvoke(self, messages, tools=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("provider_error")
        from cangqing_product.runtime.kernel.llm.base import ModelReply

        return ModelReply(text="ok", model="mock", usage=dict(self.usage))


def test_migration_078_open_and_bind_idempotent(db, monkeypatch):
    assert db.schema_current() is True and "078" in db.applied_versions()
    for name in METERING_TABLES:
        assert name in db.table_names(), name
    assert "idempotency_key" in {
        str(r[1]) for r in db.query("PRAGMA table_info(billing_context)")
    }

    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    _pricing(db)
    billing.grant_credits(db, user_id="u-billing-1", amount_micro=1000,
                          source="TEST", source_ref="seed")
    first = metering.open_run_billing(
        db, user_id="u-billing-1", idempotency_key="run-idem-1", input_text="你好",
    )
    assert first["billing_mode"] == "enforce" and first["context_id"]
    assert first["estimated_micro"] > 0  # 配置化估算，不是固定统一预扣
    assert _wallet(db)[1] == first["estimated_micro"]
    second = metering.open_run_billing(
        db, user_id="u-billing-1", idempotency_key="run-idem-1", input_text="你好",
    )
    assert second["duplicate"] is True and second["context_id"] == first["context_id"]
    assert db.query("SELECT COUNT(*) FROM billing_context")[0][0] == 1
    assert db.query("SELECT COUNT(*) FROM billing_execution")[0][0] == 1
    assert metering.bind_run_id(db, first["context_id"], "run-1") is True
    assert metering.bind_run_id(db, first["context_id"], "run-1") is True
    assert metering.bind_run_id(db, first["context_id"], "run-2") is False
    assert db.query("SELECT run_id FROM billing_context")[0][0] == "run-1"

    # 额度不足不创建 Core Run（open_run_billing 返回 quota_exhausted，无负余额）
    db.execute(
        "INSERT INTO billing_rule (rule_id, rule_key, value_json, status, updated_at) "
        "VALUES ('rule-safety','preauth_safety_factor','{\"value\":1000000}','active','2026-01-01')"
    )
    exhausted = metering.open_run_billing(
        db, user_id="u-billing-1", idempotency_key="run-idem-2", input_text="x" * 10000,
    )
    assert exhausted["status"] == "quota_exhausted" and _wallet(db)[0] >= 0

    # 明确失败释放；usage_event / billing_detail append-only
    assert metering.on_core_create_failed(db, first["context_id"], "core rejected")["released_micro"] > 0
    assert _wallet(db)[1] == 0
    db.execute(
        "INSERT INTO usage_event (usage_event_id, user_id, root_context_id, chargeable_key, created_at) "
        "VALUES ('ue1','u-billing-1','ctx','k1','2026-01-01')"
    )
    db.execute(
        "INSERT INTO billing_detail (detail_id, usage_event_id, created_at) "
        "VALUES ('bd1','ue1','2026-01-01')"
    )
    for sql in ("UPDATE usage_event SET amount_micro = 1", "DELETE FROM usage_event",
                "UPDATE billing_detail SET amount_micro = 1", "DELETE FROM billing_detail"):
        with pytest.raises(Exception):
            db.execute(sql)


def test_metered_model_d16_settlement_and_consumer_endpoints(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    _pricing(db, base=100, input_multiplier="2")
    user_id = _seed_user(db)
    billing.grant_credits(db, user_id=user_id, amount_micro=1000, source="TEST", source_ref="seed")
    opened = metering.open_run_billing(db, user_id=user_id, idempotency_key="idem-1",
                                       input_text="测试消息")
    token = metering.bind_billing_context(opened["context_id"])
    try:
        model = metering.meter_model(_FakeModel())
        assert isinstance(model, metering.MeteredModel)
        asyncio.run(model.ainvoke([]))
        asyncio.run(model.ainvoke([]))
        # 失败 attempt 与无 usage 的调用都不可收费（D16）
        with pytest.raises(RuntimeError):
            asyncio.run(metering.meter_model(_FakeModel(fail=True)).ainvoke([]))
        asyncio.run(metering.meter_model(_FakeModel(usage={})).ainvoke([]))
        metering.record_resource_usage("web.search", duration_ms=12)
    finally:
        metering.reset_billing_context(token)

    events = db.query(
        "SELECT event_type, chargeable, usage_invalid, amount_micro, error_kind FROM usage_event "
        "ORDER BY created_at, usage_event_id",
    )
    assert len(events) == 5
    chargeable = [r for r in events if r[1]]
    assert len(chargeable) == 2 and all(int(r[3]) == 2 for r in chargeable)  # 100 token × 2 / 100
    assert any(r[0] == "TOOL" and not r[1] for r in events)
    assert any(r[4] == "RuntimeError" and not r[1] for r in events)
    assert any(r[2] and not r[1] for r in events)
    # 同逻辑调用重复上报不产生第二条可计费事件
    ctx = {"context_id": opened["context_id"], "user_id": user_id,
           "account_id": "", "wallet_id": "", "billing_mode": "enforce",
           "pricing": {"pricing_version_id": "pv1", "base_tokens_per_credit": 100,
                       "rounding_mode": "ceil"}}
    assert metering.record_usage_event(
        context=ctx, logical_call_id="L1", attempt_id="A1", model="mock",
        usage={"prompt_tokens": 100}, chargeable=True, db=db,
    ) is None
    assert db.query("SELECT COUNT(*) FROM usage_event WHERE chargeable = 1")[0][0] == 2

    result = metering.finalize_run_billing(db, opened["context_id"], "completed")
    assert result["status"] == "settled" and result["consumed_micro"] == 1
    assert result["shortfall_micro"] == 3  # 超预扣只记 Shortfall，不欠费/自动追扣
    assert metering.finalize_run_billing(db, opened["context_id"], "completed")["status"] == "already_finalized"
    assert db.query("SELECT COUNT(*) FROM billing_detail")[0][0] == 2
    assert db.query("SELECT shortfall_micro FROM billing_context")[0][0] == 3
    assert _wallet(db)[1] == 0

    client = _consumer_client()
    usage = client.get("/api/billing/usage", headers=_headers())
    assert usage.status_code == 200 and usage.json()["total"] == 5
    bill = client.get(f"/api/billing/runs/{opened['context_id']}", headers=_headers())
    assert bill.status_code == 200, bill.text
    assert bill.json()["status"] == "settled" and bill.json()["consumed_micro"] == 1
    assert bill.json()["accrued_micro"] == 4 and bill.json()["unpaid_micro"] == 3
    assert bill.json()["shortfall_micro"] == 3
    # 他人不可读本人任务账单
    assert client.get(f"/api/billing/runs/{opened['context_id']}",
                      headers=_headers("13900000102")).status_code == 404
    # 小程序与 Web 同一 user_id 共用同一账户/钱包/上下文
    mini = metering.open_run_billing(db, user_id=user_id, client_type="miniapp",
                                     idempotency_key="idem-mini", input_text="小程序请求")
    contexts = db.query(
        "SELECT DISTINCT wallet_id, account_id FROM billing_context WHERE user_id = ?", (user_id,),
    )
    assert len(contexts) == 1
    assert db.query("SELECT client_type FROM billing_context WHERE context_id = ?",
                    (mini["context_id"],))[0][0] == "miniapp"
    assert db.query("SELECT COUNT(*) FROM billing_account")[0][0] == 1


def test_off_shadow_and_outbox_recovery(db, monkeypatch):
    client = _consumer_client()
    assert client.get("/api/billing/usage", headers=_headers()).json()["items"] == []
    # off：/api/runs 前置不写任何计费表
    off = metering.open_run_billing(db, user_id="u-off", idempotency_key="off-1", input_text="hi")
    assert off["context_id"] == "" and db.query("SELECT COUNT(*) FROM billing_context")[0][0] == 0

    monkeypatch.setenv("CQ_BILLING_MODE", "shadow")
    _pricing(db)
    opened = metering.open_run_billing(db, user_id="u-shadow", idempotency_key="shadow-1",
                                       input_text="hi")
    token = metering.bind_billing_context(opened["context_id"])
    try:
        asyncio.run(metering.meter_model(_FakeModel()).ainvoke([]))
    finally:
        metering.reset_billing_context(token)
    assert _wallet(db) == (0, 0)
    assert db.query("SELECT chargeable FROM usage_event")[0][0] == 0
    settled = metering.finalize_run_billing(db, opened["context_id"], "completed")
    assert settled["billing_mode"] == "shadow"
    assert db.query("SELECT status, simulated_micro FROM billing_settlement")[0] == ("shadow_computed", 1)
    assert db.query("SELECT COUNT(*) FROM billing_detail")[0][0] == 0
    assert db.query("SELECT COUNT(*) FROM credit_transaction")[0][0] == 0

    # 结果未知/失败：不直接释放，登记 outbox，恢复扫描幂等结算
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    billing.grant_credits(db, user_id="u-recover", amount_micro=1000, source="TEST", source_ref="seed")
    rec = metering.open_run_billing(db, user_id="u-recover", idempotency_key="rec-1", input_text="hi")
    pending = metering.finalize_run_billing(db, rec["context_id"], "failed")
    assert pending["status"] == "recovery_pending"
    assert db.query("SELECT status FROM billing_context WHERE context_id = ?",
                    (rec["context_id"],))[0][0] == "closing"
    result = metering.process_recovery(db)
    assert result["succeeded"] >= 1
    assert db.query("SELECT status FROM billing_outbox WHERE biz_key = ?",
                    (rec["context_id"],))[0][0] == "succeeded"
    assert metering.process_recovery(db)["processed"] == 0


CORE_RUN = {"run_id": "run-1", "status": "queued", "conversation_id": "session-1"}


def _transports(core_calls: list, *, core_status: int = 202):
    async def kernel_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/projects/project-1":
            return httpx.Response(200, json={"project": {"id": "project-1", "status": "active"},
                                             "role": "member"})
        return httpx.Response(200, json={"session_id": "session-1", "project_id": "project-1", "items": []})

    async def core_handler(request: httpx.Request) -> httpx.Response:
        core_calls.append(request)
        if request.method == "POST" and request.url.path == "/v1/runs":
            if core_status != 202:
                return httpx.Response(core_status, json={"error": {"code": "invalid_request",
                                                                    "message": "core rejected"}})
            return httpx.Response(202, json=CORE_RUN)
        return httpx.Response(200, json=CORE_RUN)

    return httpx.MockTransport(core_handler), httpx.MockTransport(kernel_handler)


@pytest.mark.asyncio
async def test_bff_run_billing_preflight_idempotency_and_core_failure(db, monkeypatch):
    monkeypatch.setenv("CQ_BILLING_MODE", "enforce")
    monkeypatch.setenv("AICORE_JWT_SECRET", "test-secret")
    _pricing(db)
    user_id = _seed_user(db)
    billing.grant_credits(db, user_id=user_id, amount_micro=10000, source="TEST", source_ref="seed")
    calls: list = []
    core, kernel = _transports(calls)
    app = create_app(jwt_secret="test-secret", core_transport=core, kernel_transport=kernel)
    body = {"session_id": "session-1", "project_id": "project-1", "message": "你好"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bff") as client:
        resp = await client.post("/api/runs", json=body,
                                 headers={**_headers(), "Idempotency-Key": "run-key-1"})
        assert resp.status_code == 202, resp.text
        sent = json.loads(calls[-1].content)
        context_id = sent["metadata"]["billing_context_id"]
        assert context_id
        assert db.query("SELECT run_id FROM billing_context WHERE context_id = ?",
                        (context_id,))[0][0] == "run-1"
        frozen = _wallet(db)[1]
        assert frozen > 0
        # 同一幂等键重放：不重复建 Root Context / 预扣
        again = await client.post("/api/runs", json=body,
                                  headers={**_headers(), "Idempotency-Key": "run-key-1"})
        assert again.status_code == 202
        assert db.query("SELECT COUNT(*) FROM billing_context")[0][0] == 1
        assert _wallet(db)[1] == frozen
        # 额度不足：409 quota_exhausted，不创建 Core Run
        db.execute("UPDATE credit_wallet SET available_micro = 0")
        blocked = await client.post("/api/runs", json=body,
                                    headers={**_headers(), "Idempotency-Key": "run-key-2"})
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "quota_exhausted"
        assert len([c for c in calls if c.method == "POST" and c.url.path == "/v1/runs"]) == 2

    # Core 创建明确失败：释放预授权
    calls2: list = []
    core2, kernel2 = _transports(calls2, core_status=422)
    app2 = create_app(jwt_secret="test-secret", core_transport=core2, kernel_transport=kernel2)
    db.execute("UPDATE credit_wallet SET available_micro = 10000")
    frozen_before = _wallet(db)[1]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url="http://bff") as client:
        failed = await client.post("/api/runs", json=body,
                                   headers={**_headers(), "Idempotency-Key": "run-key-3"})
        assert failed.status_code == 422, failed.text
    assert db.query("SELECT status FROM billing_context ORDER BY created_at DESC, context_id DESC")[0][0] == "released"
    assert _wallet(db)[1] == frozen_before
