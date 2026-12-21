"""tier1 冒烟：PermissionACL 权限模型（§2.4）。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cangqing_product.runtime.auth.acl import FilterExpr, PermissionACL


class TestPermissionACL:
    def test_full_acl(self):
        acl = PermissionACL(
            subject="user-001",
            resource="crm.customer_search",
            rows=FilterExpr(field="region", op="eq", value="西北"),
            fields=["name", "region", "level"],
            effect="allow",
        )
        assert acl.subject == "user-001"
        assert acl.resource == "crm.customer_search"
        assert acl.rows.op == "eq" and acl.rows.value == "西北"
        assert acl.effect == "allow"
        assert acl.field_access == "whitelist"

    def test_effect_literal(self):
        with pytest.raises(ValidationError):
            PermissionACL(subject="u", resource="r", effect="block")

    def test_extra_field_rejected(self):
        with pytest.raises(ValidationError):
            PermissionACL(subject="u", resource="r", effect="allow", owner="u")

    def test_coarse_grain_without_rows_or_fields(self):
        """一档交付形态：员工绑定工具的粗粒度 ACL（§2.4）。"""
        acl = PermissionACL(subject="employee:emp-001", resource="kb.search", effect="allow")
        assert acl.rows is None
        assert acl.fields is None
        assert acl.field_access == "all"

    def test_fields_none_vs_empty_list_strictly_distinct(self):
        """文档语义：fields None=全量、[]=拒绝 —— 序列化往返后仍须严格区分。"""
        full = PermissionACL(subject="u", resource="r", fields=None, effect="allow")
        deny = PermissionACL(subject="u", resource="r", fields=[], effect="allow")
        assert full.fields is None
        assert deny.fields == []
        assert full.field_access == "all"
        assert deny.field_access == "deny"

        full_rt = PermissionACL.model_validate_json(full.model_dump_json())
        deny_rt = PermissionACL.model_validate_json(deny.model_dump_json())
        assert full_rt.fields is None
        assert deny_rt.fields == []


class TestFilterExpr:
    def test_doc_example_region_eq(self):
        """§2.4 示例：region == '西北'。"""
        expr = FilterExpr(field="region", value="西北")
        assert expr.op == "eq"  # 默认 eq
        assert expr.value == "西北"

    def test_op_literal(self):
        with pytest.raises(ValidationError):
            FilterExpr(field="region", op="regex", value=".*")

    def test_extra_field_rejected(self):
        with pytest.raises(ValidationError):
            FilterExpr(field="region", value="x", combinator="and")
