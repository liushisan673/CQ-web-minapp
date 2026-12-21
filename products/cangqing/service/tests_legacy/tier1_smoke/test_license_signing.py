"""M2 license：Ed25519 签发/验签/装载回归。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.license import (
    Ed25519LicenseVerifier,
    LicenseFacade,
    LicenseVerificationError,
    generate_keypair,
    sign_claims,
)


def _claims(seats: int = 1) -> dict:
    now = datetime.now(timezone.utc)
    return {
        "sku": "agent",
        "seats": seats,
        "modules": {"matrix": False, "factory": False, "governance": False},
        "quota": {"monthly_tokens": 0, "max_employees": seats},
        "issued_at": now.isoformat(),
        "expires_at": (now + timedelta(days=365)).isoformat(),
        "customer_id": "test-customer",
    }


def test_sign_verify_and_tamper_rejected():
    private, public = generate_keypair()
    signed = sign_claims(_claims(seats=3), private)
    claims = Ed25519LicenseVerifier(public).verify(signed)
    assert claims.customer_id == "test-customer"
    assert claims.seats == 3

    envelope = json.loads(signed)
    envelope["claims"]["seats"] = 99
    tampered = json.dumps(envelope).encode()
    with pytest.raises(LicenseVerificationError):
        Ed25519LicenseVerifier(public).verify(tampered)

    other_private, other_public = generate_keypair()
    assert other_private != private
    with pytest.raises(LicenseVerificationError):
        Ed25519LicenseVerifier(other_public).verify(signed)


def test_load_configured_signed_license(tmp_path, monkeypatch):
    private, public = generate_keypair()
    license_file = tmp_path / "license.json"
    public_file = tmp_path / "public.pem"
    license_file.write_bytes(sign_claims(_claims(seats=2), private))
    public_file.write_bytes(public)

    monkeypatch.setenv("CQ_LICENSE_FILE", str(license_file))
    monkeypatch.setenv("CQ_LICENSE_PUBLIC_KEY", str(public_file))
    facade = LicenseFacade.load_configured()
    assert facade.source == "signed"
    assert facade.sku() == "agent"
    assert facade.max_employees() == 2
    assert facade.status()["expired"] is False

    # 改一个字节 → 拒绝
    bad = bytearray(license_file.read_bytes())
    bad[-2] = ord("}")
    license_file.write_bytes(bytes(bad))
    with pytest.raises(LicenseVerificationError):
        LicenseFacade.load_configured()


def test_expired_license_still_loads_for_grace(monkeypatch, tmp_path):
    private, public = generate_keypair()
    claims = _claims()
    now = datetime.now(timezone.utc)
    claims["issued_at"] = (now - timedelta(days=10)).isoformat()
    claims["expires_at"] = (now - timedelta(days=1)).isoformat()
    license_file = tmp_path / "expired.json"
    public_file = tmp_path / "public.pem"
    license_file.write_bytes(sign_claims(claims, private))
    public_file.write_bytes(public)
    monkeypatch.setenv("CQ_LICENSE_FILE", str(license_file))
    monkeypatch.setenv("CQ_LICENSE_PUBLIC_KEY", str(public_file))
    facade = LicenseFacade.load_configured()
    assert facade.status()["expired"] is True
    assert "只读宽限" in facade.status()["note"]
