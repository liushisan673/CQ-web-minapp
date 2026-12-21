"""tier1 冒烟：pack.id + version 全局唯一台账（§2.1 校验规则 1）。"""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from cangqing_product.runtime.pack.registry import PackAlreadyRegistered, PackRegistry
from cangqing_product.runtime.pack.models import ScenarioPack


def test_register_then_duplicate_rejected(
    valid_pack_dict: dict, fresh_registry: PackRegistry
):
    fresh_registry.import_pack(valid_pack_dict)
    with pytest.raises(PackAlreadyRegistered) as exc_info:
        fresh_registry.import_pack(valid_pack_dict)
    assert exc_info.value.pack_id == "contract-reviewer"
    assert exc_info.value.version == "1.0.0"


def test_same_id_new_version_allowed(valid_pack_dict: dict, fresh_registry: PackRegistry):
    fresh_registry.import_pack(valid_pack_dict)
    upgraded = copy.deepcopy(valid_pack_dict)
    upgraded["pack"]["version"] = "1.1.0"
    pack = fresh_registry.import_pack(upgraded)
    assert fresh_registry.has("contract-reviewer", "1.0.0")
    assert fresh_registry.has("contract-reviewer", "1.1.0")
    assert len(fresh_registry) == 2
    assert fresh_registry.get("contract-reviewer", "1.1.0") is pack


def test_import_rejects_unknown_fields_before_registration(
    valid_pack_dict: dict, fresh_registry: PackRegistry
):
    bad = copy.deepcopy(valid_pack_dict)
    bad["rogue_field"] = "x"
    with pytest.raises(ValidationError):
        fresh_registry.import_pack(bad)
    assert len(fresh_registry) == 0  # 校验失败不产生半登记状态


def test_unique_key_property(valid_pack_dict: dict):
    pack = ScenarioPack.model_validate(valid_pack_dict)
    assert pack.unique_key == ("contract-reviewer", "1.0.0")
