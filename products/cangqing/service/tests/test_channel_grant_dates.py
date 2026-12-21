"""渠道授权列表时间字段序列化（PG TIMESTAMPTZ → ISO 字符串）。"""

from __future__ import annotations

from datetime import datetime, timezone

from cangqing_product.runtime.channels.accounts import ChannelAccountStore


class _FakeDb:
    def query(self, sql, params):
        if "FROM channel_account_grant" in sql:
            moment = datetime(2026, 12, 16, 2, 43, 0, tzinfo=timezone.utc)
            return [(
                "g1", "user", "u1", "use", "admin", moment, moment,
            )]
        return []


def test_grant_rows_serialize_datetime_for_json_response():
    store = ChannelAccountStore.__new__(ChannelAccountStore)
    store.db = _FakeDb()
    store.tenant_id = "default"
    rows = store._grant_rows("acc-1")
    assert len(rows) == 1
    assert isinstance(rows[0]["created_at"], str)
    assert isinstance(rows[0]["updated_at"], str)
    assert rows[0]["created_at"].startswith("2026-12-16T02:43:00")
