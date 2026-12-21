"""License 控制台导入回归（M2）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.license import generate_keypair, sign_claims
from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def kernel(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/license.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_LLM_PROVIDER", "mock")
    private, public = generate_keypair()
    (tmp_path / "public.pem").write_bytes(public)
    monkeypatch.setenv("CQ_LICENSE_FILE", str(tmp_path / "license.json"))
    monkeypatch.setenv("CQ_LICENSE_PUBLIC_KEY", str(tmp_path / "public.pem"))
    db = Database()
    db.init()
    return TestClient(build_component_app("kernel")), private, tmp_path


def _claims(seats: int = 2) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "sku": "agent",
        "seats": seats,
        "modules": {"matrix": False, "factory": False, "governance": False},
        "quota": {"monthly_tokens": 0, "max_employees": seats},
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(days=30)).isoformat(),
        "customer_id": "import-test",
    }


def test_import_signed_license(kernel):
    client, private, tmp_path = kernel
    signed = sign_claims(_claims(), private)
    resp = client.post(
        "/license/import",
        files={"file": ("license.json", signed, "application/json")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["license"]["source"] == "signed"
    assert body["license"]["seats"] == 2
    assert (tmp_path / "license.json").read_bytes() == signed

    status = client.get("/license")
    assert status.status_code == 200
    assert status.json()["source"] == "signed"
    assert status.json()["seats"] == 2


def test_import_tampered_license_rejected(kernel):
    client, _private, _tmp_path = kernel
    envelope = json.loads(sign_claims(_claims(), _private))
    envelope["claims"]["seats"] = 99
    resp = client.post(
        "/license/import",
        files={"file": ("bad.json", json.dumps(envelope).encode(), "application/json")},
    )
    assert resp.status_code == 400
    assert "签名" in resp.json()["detail"]
