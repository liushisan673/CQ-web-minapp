"""租户映射唯一性：产品租户键 → Core tenant_uuid 只走 identity.py。"""

from __future__ import annotations

import uuid

from cangqing_product.identity import DEFAULT_GLOBAL_TENANT, tenant_uuid


def test_default_tenant_keeps_fixed_global_uuid():
    assert DEFAULT_GLOBAL_TENANT == "00000000-0000-4000-8000-000000000001"
    assert tenant_uuid("default") == DEFAULT_GLOBAL_TENANT
    assert tenant_uuid(None) == DEFAULT_GLOBAL_TENANT
    assert tenant_uuid("") == DEFAULT_GLOBAL_TENANT


def test_other_tenant_keys_map_deterministically():
    first = tenant_uuid("tenant-a")
    assert first == tenant_uuid("tenant-a")
    assert first != DEFAULT_GLOBAL_TENANT
    assert tenant_uuid("tenant-b") != first
    assert uuid.UUID(first).version == 5


def test_uuid_tenant_key_is_used_as_is():
    value = str(uuid.uuid4())
    assert tenant_uuid(value) == value
