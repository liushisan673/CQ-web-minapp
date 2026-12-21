"""tier1 冒烟：License claims 模型 + 验签接口位（§2.5）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from cangqing_product.runtime.kernel.license import (
    Ed25519LicenseVerifier,
    LicenseClaims,
    LicenseVerificationError,
    LicenseVerifier,
    generate_keypair,
)


def _doc_claims(**overrides) -> dict:
    """§2.5 JSON 示例的 dict 形态（逐字段对齐文档）。"""
    claims = {
        "sku": "agent",
        "seats": 1,
        "modules": {"matrix": False, "factory": False, "governance": False},
        "quota": {"monthly_tokens": 0, "max_employees": 1},
        "issued_at": datetime(2026, 11, 29, tzinfo=timezone.utc),
        "expires_at": datetime(2027, 11, 29, tzinfo=timezone.utc),
        "customer_id": "cust-001",
    }
    claims.update(overrides)
    return claims


class TestLicenseClaims:
    def test_doc_example_parses(self):
        claims = LicenseClaims.model_validate(_doc_claims())
        assert claims.sku == "agent"
        assert claims.seats == 1
        assert claims.modules.model_dump() == {
            "matrix": False, "factory": False, "governance": False,
        }
        assert claims.quota.monthly_tokens == 0
        assert claims.quota.max_employees == 1
        assert claims.customer_id == "cust-001"

    @pytest.mark.parametrize("sku", ["matrix", "platform"])
    def test_all_skus_accepted(self, sku: str):
        claims = LicenseClaims.model_validate(_doc_claims(sku=sku))
        assert claims.sku == sku

    def test_bad_sku_rejected(self):
        with pytest.raises(ValidationError):
            LicenseClaims.model_validate(_doc_claims(sku="enterprise"))

    def test_seats_must_be_positive(self):
        with pytest.raises(ValidationError):
            LicenseClaims.model_validate(_doc_claims(seats=0))

    def test_unknown_module_key_rejected(self):
        with pytest.raises(ValidationError):
            LicenseClaims.model_validate(_doc_claims(modules={"matrix": False, "oops": True}))

    def test_unknown_top_level_field_rejected(self):
        with pytest.raises(ValidationError):
            LicenseClaims.model_validate(_doc_claims(grace_period_days=30))

    def test_expiry_must_be_after_issue(self):
        with pytest.raises(ValidationError):
            LicenseClaims.model_validate(
                _doc_claims(
                    issued_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
                    expires_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
                )
            )

    def test_is_expired(self):
        now = datetime.now(timezone.utc)
        expired = LicenseClaims.model_validate(
            _doc_claims(
                issued_at=now - timedelta(days=400),
                expires_at=now - timedelta(days=1),
            )
        )
        assert expired.is_expired is True
        future = LicenseClaims.model_validate(_doc_claims())
        assert future.is_expired is False


class TestDevLicenseOverride:
    """本机声明式授权覆盖：换档位/员工位无需改仓库默认文件（§2.5）。"""

    def test_configured_loads_dev_license_file(self, tmp_path, monkeypatch):
        from cangqing_product.runtime.kernel.license import LicenseFacade

        custom = tmp_path / "license.json"
        custom.write_text(
            json.dumps(
                {
                    "sku": "matrix",
                    "seats": 3,
                    "modules": {"matrix": True, "factory": False, "governance": False},
                    "quota": {"monthly_tokens": 0, "max_employees": 3},
                    "issued_at": "2026-11-29T00:00:00+00:00",
                    "expires_at": "2027-11-29T00:00:00+00:00",
                    "customer_id": "cust-local",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.delenv("CQ_LICENSE_FILE", raising=False)
        monkeypatch.setenv("CQ_DEV_LICENSE_FILE", str(custom))

        facade = LicenseFacade.load_configured()
        assert facade.sku() == "matrix"
        assert facade.max_employees() == 3
        assert facade.module_enabled("matrix") is True


class TestVerifierSlot:
    """Ed25519 验签（M2 已实装）。"""

    def test_protocol_slot(self):
        _private, public = generate_keypair()
        verifier: LicenseVerifier = Ed25519LicenseVerifier(public_key=public)
        assert isinstance(verifier, LicenseVerifier)

    def test_verify_rejects_malformed(self):
        _private, public = generate_keypair()
        verifier = Ed25519LicenseVerifier(public_key=public)
        with pytest.raises(LicenseVerificationError):
            verifier.verify(b"signed-license-blob")
