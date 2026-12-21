"""三档回归集公共夹具（§1.3 tests/ —— CI 分层：tier1 每 commit / tier2+tier3 每夜+发版）。"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]  # products/cangqing/service
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import pytest

from cangqing_product.runtime.audit.event_types import _clear_extra_for_tests
from cangqing_product.runtime.pack.registry import PackRegistry


@pytest.fixture
def valid_pack_dict() -> dict:
    """§2.1 YAML 示例的 dict 形态（合同审查员，逐字段对齐文档）。"""
    return {
        "pack": {
            "id": "contract-reviewer",
            "version": "1.0.0",
            "industry": "legal",
            "tiers": ["agent", "matrix"],
            "factory_test": "reports/factory-test.json",
        },
        "persona": {
            "name": "合同审查员",
            "system_prompt_file": "persona/prompt.md",
            "taboos": ["不谈价格", "不给法律结论只给风险提示"],
        },
        "knowledge": {
            "onboarding": "knowledge/onboarding/",
            "library": "knowledge/library/",
        },
        "skills": [
            {"id": "contract_risk_scan", "instruction_file": "skills/risk_scan.md"}
        ],
        "tools": {
            "allowed": ["kb.search", "crm.customer_search"],
            "connectors": [{"type": "mcp", "server": "crm", "mode": "read-only"}],
            "model_preference": "cloud",
        },
        "ontology": None,
        "handoff": {"accepts": [], "emits": []},
    }


@pytest.fixture
def fresh_registry() -> PackRegistry:
    """每次测试独立的导入台账。"""
    return PackRegistry()


@pytest.fixture(autouse=True)
def _isolate_dynamic_event_types():
    """动态注册的扩展 event_type 测试间互不污染（基线枚举不受影响）。"""
    _clear_extra_for_tests()
    yield
    _clear_extra_for_tests()
