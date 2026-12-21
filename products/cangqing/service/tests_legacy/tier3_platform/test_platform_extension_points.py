"""tier3 中台回归：M0 冻结的中台扩展位（每夜 + 发版跑，§10 CI 分层）。"""

from __future__ import annotations

import copy

import pytest

from cangqing_product.runtime.audit.event_types import EventTier, register_event_type, event_type_tier
from cangqing_product.runtime.pack.models import ScenarioPack


class TestPackPlatformTier:
    def test_tiers_accepts_platform(self, valid_pack_dict: dict):
        d = copy.deepcopy(valid_pack_dict)
        d["pack"]["tiers"] = ["agent", "matrix", "platform"]
        pack = ScenarioPack.model_validate(d)
        assert "platform" in pack.pack.tiers

    def test_industry_tag_for_factory_retrieval(self, valid_pack_dict: dict):
        """industry 行业标签：中台工厂检索用（§2.1 / M5）。"""
        pack = ScenarioPack.model_validate(valid_pack_dict)
        assert pack.pack.industry == "legal"


class TestAuditPlatformSlots:
    def test_approval_event_slot(self):
        assert event_type_tier("approval") is EventTier.PLATFORM

    def test_platform_event_types_extensible(self):
        """治理中心细分事件（M5/M6 值可后补）：动态登记即用。"""
        register_event_type("governance.quota_alert", EventTier.PLATFORM)
        assert event_type_tier("governance.quota_alert") is EventTier.PLATFORM


class TestLicensePlatformSku:
    def test_platform_sku_and_governance_module(self):
        from cangqing_product.runtime.kernel.license import LicenseClaims

        claims = LicenseClaims.model_validate(
            {
                "sku": "platform",
                "seats": 50,
                "modules": {"matrix": True, "factory": True, "governance": True},
                "quota": {"monthly_tokens": 0, "max_employees": 200},
                "issued_at": "2026-11-29T00:00:00+00:00",
                "expires_at": "2028-11-29T00:00:00+00:00",
                "customer_id": "cust-003",
            }
        )
        assert claims.sku == "platform"
        assert claims.modules.governance is True
        assert claims.modules.factory is True
        assert claims.quota.max_employees == 200
