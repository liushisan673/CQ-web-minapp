"""微信个人号持久化状态：长轮询游标、context_token、引用缓存。

优先使用苍擎数据库（migration 061 的 ``channel_weixin_state`` /
``channel_weixin_quote``，PG/SQLite 通用）；数据库不可用或表未迁移时降级为
进程内存（只告警一次，不影响收发），重启后状态丢失但不阻断运行。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("cangqing_product.runtime.channels.weixin.state")

DEFAULT_QUOTE_RETENTION_DAYS = 30
DEFAULT_QUOTE_MAX_PER_ACCOUNT = 10_000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_ms() -> int:
    return int(time.time() * 1000)


class WeixinStateStore:
    def __init__(
        self,
        db: Any | None,
        tenant_id: str = "default",
        *,
        quote_retention_days: int = DEFAULT_QUOTE_RETENTION_DAYS,
        quote_max_per_account: int = DEFAULT_QUOTE_MAX_PER_ACCOUNT,
    ) -> None:
        self.db = db
        self.tenant_id = str(tenant_id or "default")
        self.quote_retention_ms = max(1, int(quote_retention_days)) * 86_400_000
        self.quote_max_per_account = max(1, int(quote_max_per_account))
        self._available: bool | None = None
        self._last_prune_ms = 0
        self._mem_sync: dict[str, str] = {}
        self._mem_tokens: dict[tuple[str, str], str] = {}
        self._mem_quotes: dict[tuple[str, str], dict[str, Any]] = {}

    # ------------------------------------------------------------------ 可用性
    def _check_available(self) -> bool:
        if self._available is not None:
            return self._available
        if self.db is None:
            self._available = False
            return False
        try:
            self.db.query(
                "SELECT 1 FROM channel_weixin_state "
                "WHERE tenant_id = ? AND account_id = ? AND state_key = ?",
                (self.tenant_id, "", "probe"),
            )
            self.db.query(
                "SELECT 1 FROM channel_weixin_quote "
                "WHERE tenant_id = ? AND account_id = ? AND message_id = ?",
                (self.tenant_id, "", "probe"),
            )
            self._available = True
        except Exception:  # noqa: BLE001 - 旧库未迁移/连接不可用时降级内存
            logger.warning(
                "微信渠道状态表不可用（migration 061 未应用或数据库不可达），"
                "游标/context_token/引用缓存降级为进程内存"
            )
            self._available = False
        return self._available

    # ------------------------------------------------------------------ 游标
    def load_sync_buf(self, account_id: str) -> str:
        account = str(account_id or "")
        if self._check_available():
            try:
                rows = self.db.query(
                    "SELECT value FROM channel_weixin_state "
                    "WHERE tenant_id = ? AND account_id = ? AND state_key = ?",
                    (self.tenant_id, account, "sync_buf"),
                )
                return str(rows[0][0] or "") if rows else ""
            except Exception:  # noqa: BLE001 - 读失败按空游标
                logger.warning("读取微信长轮询游标失败，按空游标处理")
                return ""
        return self._mem_sync.get(account, "")

    def save_sync_buf(self, account_id: str, buf: str) -> None:
        account = str(account_id or "")
        value = str(buf or "")
        if not value:
            return
        self._mem_sync[account] = value
        if not self._check_available():
            return
        try:
            self.db.execute(
                "INSERT INTO channel_weixin_state "
                "(tenant_id, account_id, state_key, value, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(tenant_id, account_id, state_key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (self.tenant_id, account, "sync_buf", value, _now()),
            )
        except Exception:  # noqa: BLE001 - 写失败保留内存值
            logger.warning("保存微信长轮询游标失败")

    # ------------------------------------------------------------ context_token
    @staticmethod
    def _token_key(peer_id: str) -> str:
        return f"ctx:{peer_id}"

    def get_context_token(self, account_id: str, peer_id: str) -> str:
        account = str(account_id or "")
        peer = str(peer_id or "")
        if not peer:
            return ""
        if self._check_available():
            try:
                rows = self.db.query(
                    "SELECT value FROM channel_weixin_state "
                    "WHERE tenant_id = ? AND account_id = ? AND state_key = ?",
                    (self.tenant_id, account, self._token_key(peer)),
                )
                return str(rows[0][0] or "") if rows else ""
            except Exception:  # noqa: BLE001
                return ""
        return self._mem_tokens.get((account, peer), "")

    def set_context_token(self, account_id: str, peer_id: str, token: str) -> None:
        account = str(account_id or "")
        peer = str(peer_id or "")
        value = str(token or "")
        if not peer or not value:
            return
        self._mem_tokens[(account, peer)] = value
        if not self._check_available():
            return
        try:
            self.db.execute(
                "INSERT INTO channel_weixin_state "
                "(tenant_id, account_id, state_key, value, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(tenant_id, account_id, state_key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                (
                    self.tenant_id, account, self._token_key(peer), value, _now(),
                ),
            )
        except Exception:  # noqa: BLE001
            logger.warning("保存微信 context_token 失败")

    # ------------------------------------------------------------ 引用缓存
    def _quote_key(self, account_id: str, message_id: str) -> tuple[str, str]:
        return (str(account_id or ""), str(message_id or ""))

    def put_quote(
        self,
        *,
        account_id: str,
        conversation_id: str,
        message_id: str,
        direction: str = "inbound",
        body: str = "",
        created_at: int | None = None,
        media_path: str = "",
        media_mime: str = "",
        media_name: str = "",
        raw_item: str = "",
    ) -> None:
        account = str(account_id or "")
        mid = str(message_id or "")
        if not mid:
            return
        record = {
            "tenant_id": self.tenant_id,
            "account_id": account,
            "conversation_id": str(conversation_id or ""),
            "message_id": mid,
            "direction": str(direction or "inbound"),
            "body": str(body or ""),
            "media_path": str(media_path or ""),
            "media_mime": str(media_mime or ""),
            "media_name": str(media_name or ""),
            "raw_item": str(raw_item or ""),
            "created_at": int(created_at if created_at is not None else _now_ms()),
        }
        self._mem_quotes[self._quote_key(account, mid)] = record
        self._maybe_prune()
        if not self._check_available():
            return
        try:
            self.db.execute(
                "INSERT INTO channel_weixin_quote "
                "(tenant_id, account_id, conversation_id, message_id, direction, "
                "body, media_path, media_mime, media_name, raw_item, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(tenant_id, account_id, message_id) DO UPDATE SET "
                "conversation_id = excluded.conversation_id, "
                "direction = excluded.direction, body = excluded.body, "
                "media_path = excluded.media_path, media_mime = excluded.media_mime, "
                "media_name = excluded.media_name, raw_item = excluded.raw_item, "
                "created_at = excluded.created_at",
                (
                    self.tenant_id, account, record["conversation_id"], mid,
                    record["direction"], record["body"], record["media_path"],
                    record["media_mime"], record["media_name"],
                    record["raw_item"], record["created_at"],
                ),
            )
        except Exception:  # noqa: BLE001
            logger.warning("写入微信引用缓存失败: message_id=%s", mid)

    def find_quote(
        self, account_id: str, conversation_id: str, message_id: str,
    ) -> dict[str, Any] | None:
        account = str(account_id or "")
        mid = str(message_id or "")
        if not mid:
            return None
        if self._check_available():
            try:
                rows = self.db.query(
                    "SELECT conversation_id, message_id, direction, body, "
                    "media_path, media_mime, media_name, raw_item, created_at "
                    "FROM channel_weixin_quote "
                    "WHERE tenant_id = ? AND account_id = ? "
                    "AND conversation_id = ? AND message_id = ?",
                    (self.tenant_id, account, str(conversation_id or ""), mid),
                )
                if rows:
                    row = rows[0]
                    return {
                        "account_id": account,
                        "conversation_id": str(row[0]),
                        "message_id": str(row[1]),
                        "direction": str(row[2] or "inbound"),
                        "body": str(row[3] or ""),
                        "media_path": str(row[4] or ""),
                        "media_mime": str(row[5] or ""),
                        "media_name": str(row[6] or ""),
                        "raw_item": str(row[7] or ""),
                        "created_at": int(row[8] or 0),
                    }
                return None
            except Exception:  # noqa: BLE001
                pass
        return self._mem_quotes.get(self._quote_key(account, mid))

    def add_quote_alias(
        self,
        account_id: str,
        conversation_id: str,
        primary_message_id: str,
        alias_id: str,
    ) -> None:
        """为 item 级 msg_id 登记别名（共享同一内容，便于 ref_msg 命中）。"""
        alias = str(alias_id or "")
        primary = str(primary_message_id or "")
        if not alias or not primary or alias == primary:
            return
        record = self.find_quote(account_id, conversation_id, primary)
        if not record:
            return
        if self.find_quote(account_id, conversation_id, alias):
            return
        self.put_quote(
            account_id=account_id,
            conversation_id=conversation_id,
            message_id=alias,
            direction=record.get("direction") or "inbound",
            body=record.get("body") or "",
            created_at=record.get("created_at"),
            media_path=record.get("media_path") or "",
            media_mime=record.get("media_mime") or "",
            media_name=record.get("media_name") or "",
            raw_item=record.get("raw_item") or "",
        )

    def _maybe_prune(self) -> None:
        now = _now_ms()
        if now - self._last_prune_ms < 3_600_000:
            return
        self._last_prune_ms = now
        cutoff = now - self.quote_retention_ms
        if not self._check_available():
            for key, item in list(self._mem_quotes.items()):
                if int(item.get("created_at") or 0) < cutoff:
                    self._mem_quotes.pop(key, None)
            return
        try:
            self.db.execute(
                "DELETE FROM channel_weixin_quote "
                "WHERE tenant_id = ? AND created_at < ?",
                (self.tenant_id, cutoff),
            )
        except Exception:  # noqa: BLE001 - 清理失败不影响收发
            pass
