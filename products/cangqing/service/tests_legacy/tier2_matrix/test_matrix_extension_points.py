"""tier2 矩阵回归：M0 冻结的矩阵扩展位（每夜 + 发版跑，§10 CI 分层）。

一档客户的包里就有矩阵代码/枚举位，三档解禁时不能补课（§1.2）。
"""

from __future__ import annotations

import copy

import pytest

from cangqing_product.runtime.audit.event_types import AuditEventType, EventTier, event_type_tier
from cangqing_product.runtime.pack.models import ScenarioPack


class TestPackMatrixTier:
    def test_tiers_accepts_matrix(self, valid_pack_dict: dict):
        pack = ScenarioPack.model_validate(valid_pack_dict)
        assert "matrix" in pack.pack.tiers

    def test_handoff_contract_fields_present(self, valid_pack_dict: dict):
        """交接契约（一档留空，矩阵导入即用，§2.1）。"""
        pack = ScenarioPack.model_validate(valid_pack_dict)
        assert pack.handoff.accepts == []
        assert pack.handoff.emits == []
        with_matrix_handoff = copy.deepcopy(valid_pack_dict)
        with_matrix_handoff["handoff"] = {
            "accepts": ["cangqing_product.runtime.matrix.LeadRef"],
            "emits": ["cangqing_product.runtime.matrix.RiskReport"],
        }
        pack2 = ScenarioPack.model_validate(with_matrix_handoff)
        assert pack2.handoff.accepts == ["cangqing_product.runtime.matrix.LeadRef"]


class TestAuditMatrixSlots:
    def test_handoff_event_slot(self):
        assert AuditEventType.HANDOFF.value == "handoff"
        assert event_type_tier("handoff") is EventTier.MATRIX

    def test_module_flag_slot(self):
        from cangqing_product.runtime.kernel.license import LicenseClaims, LicenseModules

        claims = LicenseClaims.model_validate(
            {
                "sku": "matrix",
                "seats": 8,
                "modules": {"matrix": True, "factory": False, "governance": False},
                "quota": {"monthly_tokens": 0, "max_employees": 8},
                "issued_at": "2026-11-29T00:00:00+00:00",
                "expires_at": "2027-11-29T00:00:00+00:00",
                "customer_id": "cust-002",
            }
        )
        assert claims.modules.matrix is True
        assert claims.sku == "matrix"


class TestSupervisorCompileSlot:
    """M1 任务3：compile_matrix 接口位行为（M3 实装前的守恒断言）。"""

    def test_blocked_under_agent_license(self):
        from cangqing_product.runtime.kernel.graph import compile_matrix
        from cangqing_product.runtime.kernel.graph.compiler import MatrixNotEnabled
        from cangqing_product.runtime.kernel.license import LicenseFacade

        lic = LicenseFacade.load_dev()  # sku=agent, modules.matrix=False
        with pytest.raises(MatrixNotEnabled):
            compile_matrix([], license_facade=lic)

    def test_not_implemented_under_matrix_license(self):
        from cangqing_product.runtime.kernel.graph import compile_matrix
        from cangqing_product.runtime.kernel.license import LicenseClaims, LicenseFacade

        matrix_claims = LicenseClaims.model_validate(
            {
                "sku": "matrix",
                "seats": 8,
                "modules": {"matrix": True, "factory": False, "governance": False},
                "quota": {"monthly_tokens": 0, "max_employees": 8},
                "issued_at": "2026-11-29T00:00:00+00:00",
                "expires_at": "2027-11-29T00:00:00+00:00",
                "customer_id": "cust-002",
            }
        )
        lic = LicenseFacade(claims=matrix_claims, source="dev:matrix")
        with pytest.raises(NotImplementedError, match="M3"):
            compile_matrix([], license_facade=lic)
