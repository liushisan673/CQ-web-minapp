"""tier1 冒烟：场景包 v1 模型与校验器（§2.1，每 commit 必跑）。"""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from cangqing_product.runtime.pack.models import OntologySuggestion, ScenarioPack


class TestSchemaBasics:
    def test_doc_example_parses(self, valid_pack_dict: dict):
        pack = ScenarioPack.model_validate(valid_pack_dict)
        assert pack.pack.id == "contract-reviewer"
        assert pack.pack.version == "1.0.0"
        assert pack.pack.industry == "legal"
        assert pack.pack.tiers == ["agent", "matrix"]
        assert pack.pack.factory_test == "reports/factory-test.json"
        assert pack.persona.name == "合同审查员"
        assert pack.persona.taboos == ["不谈价格", "不给法律结论只给风险提示"]
        assert pack.knowledge.onboarding == "knowledge/onboarding/"
        assert pack.skills[0].id == "contract_risk_scan"
        assert pack.tools.allowed == ["kb.search", "crm.customer_search"]
        assert pack.tools.connectors[0].model_dump() == {
            "type": "mcp", "server": "crm", "mode": "read-only",
        }
        assert pack.tools.model_preference == "cloud"
        assert pack.handoff.accepts == [] and pack.handoff.emits == []

    def test_unknown_top_level_field_rejected(self, valid_pack_dict: dict):
        """未知字段拒绝导入（§2.1：防止用新包腐蚀旧实例）。"""
        bad = copy.deepcopy(valid_pack_dict)
        bad["new_shiny_field"] = 1
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(bad)

    def test_unknown_nested_field_rejected(self, valid_pack_dict: dict):
        bad = copy.deepcopy(valid_pack_dict)
        bad["pack"]["future_field"] = True
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(bad)

    def test_missing_required_block_rejected(self, valid_pack_dict: dict):
        bad = copy.deepcopy(valid_pack_dict)
        del bad["persona"]
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(bad)

    def test_skills_must_be_non_empty(self, valid_pack_dict: dict):
        bad = copy.deepcopy(valid_pack_dict)
        bad["skills"] = []
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(bad)

    def test_roundtrip_json(self, valid_pack_dict: dict):
        pack = ScenarioPack.model_validate(valid_pack_dict)
        pack2 = ScenarioPack.model_validate_json(pack.model_dump_json())
        assert pack2 == pack


class TestIdentityValidation:
    @pytest.mark.parametrize("bad_id", ["Contract-Reviewer", "1abc", "合同", "a b"])
    def test_bad_pack_id_rejected(self, valid_pack_dict: dict, bad_id: str):
        bad = copy.deepcopy(valid_pack_dict)
        bad["pack"]["id"] = bad_id
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(bad)

    @pytest.mark.parametrize("bad_ver", ["1.0", "v1.0.0", "1.0.0.0", "latest"])
    def test_bad_version_rejected(self, valid_pack_dict: dict, bad_ver: str):
        bad = copy.deepcopy(valid_pack_dict)
        bad["pack"]["version"] = bad_ver
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(bad)

    def test_bad_tier_value_rejected(self, valid_pack_dict: dict):
        bad = copy.deepcopy(valid_pack_dict)
        bad["pack"]["tiers"] = ["agent", "enterprise"]
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(bad)

    def test_bad_model_preference_rejected(self, valid_pack_dict: dict):
        bad = copy.deepcopy(valid_pack_dict)
        bad["tools"]["model_preference"] = "hybrid"
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(bad)


class TestOntologyTriState:
    """§2.1 校验规则：ontology 字段缺失 = 未声明，不等于 false。"""

    def _without_ontology(self, valid_pack_dict: dict) -> dict:
        d = copy.deepcopy(valid_pack_dict)
        d.pop("ontology")
        return d

    def test_missing_means_undeclared_not_false(self, valid_pack_dict: dict):
        pack = ScenarioPack.model_validate(self._without_ontology(valid_pack_dict))
        assert pack.ontology is None
        assert pack.ontology is not False  # 缺失 ≠ false（文档原话）
        assert pack.ontology_declared is False

    def test_explicit_false_is_distinct_from_missing(self, valid_pack_dict: dict):
        d = self._without_ontology(valid_pack_dict)
        d["ontology"] = False
        pack = ScenarioPack.model_validate(d)
        assert pack.ontology is False
        assert pack.ontology is not None
        assert pack.ontology_declared is False

    def test_object_is_suggestion(self, valid_pack_dict: dict):
        d = self._without_ontology(valid_pack_dict)
        d["ontology"] = {"entities": ["customer", "contract"]}
        pack = ScenarioPack.model_validate(d)
        assert isinstance(pack.ontology, OntologySuggestion)
        assert pack.ontology.entities == ["customer", "contract"]
        assert pack.ontology_declared is True

    def test_true_is_rejected(self, valid_pack_dict: dict):
        d = self._without_ontology(valid_pack_dict)
        d["ontology"] = True
        with pytest.raises(ValidationError):
            ScenarioPack.model_validate(d)
