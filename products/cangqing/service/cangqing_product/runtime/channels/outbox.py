"""渠道主动出站：``channel_outbox`` 仓储 + 投递服务。

入站回复仍由 ``BaseChannel.deliver`` 的 ``send`` 完成；本模块负责**外部触发**
的主动消息（控制台/API、定时任务结果、业务事件）：先落库再投递，失败退避
重试，供跨进程（scheduler → channel）解耦使用。

状态机::

    pending --claim--> sending --send ok--> sent
                                  --send fail--> pending（未达上限，退避）
                                              --> failed（达到上限）
    failed/pending --retry--> pending

留痕：管理员 API 入口写 ``admin_action``；消息本身不写 ``audit_event``，
渠道层不碰留痕（§5.1 红线）。
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from cangqing_product.runtime.storage.db import Database

logger = logging.getLogger("cangqing_product.runtime.channels.outbox")

_COLUMNS = (
    "id, tenant_id, channel_name, account_id, chat_id, reply_to, content, "
    "attachments, status, attempts, max_attempts, next_attempt_at, last_error, "
    "idempotency_key, source, source_id, created_by, created_at, updated_at, sent_at"
)

STATUSES = ("pending", "sending", "sent", "failed")

#: 投递失败后的退避基数（秒）；实际等待 = min(300, 基数 × 已尝试次数)
_RETRY_BASE_SECONDS = 30
_RETRY_MAX_SECONDS = 300


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat()


def _row(row: tuple) -> dict[str, Any]:
    keys = [name.strip() for name in _COLUMNS.split(",")]
    item = dict(zip(keys, row))
    item["attachments"] = _json_list(item.get("attachments"))
    item["attempts"] = int(item.get("attempts") or 0)
    item["max_attempts"] = int(item.get("max_attempts") or 3)
    item["account_id"] = item.get("account_id") or None
    item["reply_to"] = item.get("reply_to") or None
    item["last_error"] = item.get("last_error") or None
    item["idempotency_key"] = item.get("idempotency_key") or None
    item["source_id"] = item.get("source_id") or None
    return item


def _json_list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw or "[]")
        return value if isinstance(value, list) else []
    except (TypeError, ValueError):
        return []


class ChannelOutboxStore:
    """当前租户的 ``channel_outbox`` 读写（幂等键由唯一索引兜底）。"""

    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        from cangqing_product.runtime.storage.tenant import normalize_tenant_id

        self.db = db
        self.tenant_id = normalize_tenant_id(
            tenant_id if tenant_id is not None else db.tenant_id
        )

    # ------------------------------------------------------------------ 写入
    def enqueue(
        self,
        *,
        channel_name: str,
        chat_id: str,
        content: str,
        account_id: str | None = None,
        reply_to: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
        idempotency_key: str | None = None,
        source: str = "api",
        source_id: str | None = None,
        created_by: str | None = None,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        """入队一条出站消息；同租户幂等键重复时直接返回已有记录。"""
        if idempotency_key:
            rows = self.db.query(
                f"SELECT {_COLUMNS} FROM channel_outbox "
                "WHERE tenant_id = ? AND idempotency_key = ?",
                (self.tenant_id, idempotency_key),
            )
            if rows:
                return _row(rows[0])

        message_id = uuid.uuid4().hex
        now = _iso()
        try:
            self.db.execute(
                "INSERT INTO channel_outbox "
                "(id, tenant_id, channel_name, account_id, chat_id, reply_to, content, "
                "attachments, status, attempts, max_attempts, next_attempt_at, last_error, "
                "idempotency_key, source, source_id, created_by, created_at, updated_at, sent_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    message_id, self.tenant_id, channel_name, account_id or None,
                    chat_id, reply_to or None, content,
                    json.dumps(attachments or [], ensure_ascii=False),
                    "pending", 0, max(1, int(max_attempts)), None, None,
                    idempotency_key or None, source, source_id or None,
                    created_by or None, now, now, None,
                ),
            )
        except Exception:
            # 并发下唯一索引冲突：回读已存在记录（调用方得到同一 message_id）。
            if idempotency_key:
                rows = self.db.query(
                    f"SELECT {_COLUMNS} FROM channel_outbox "
                    "WHERE tenant_id = ? AND idempotency_key = ?",
                    (self.tenant_id, idempotency_key),
                )
                if rows:
                    return _row(rows[0])
            raise
        return self.get(message_id) or {}

    # ------------------------------------------------------------------ 读取
    def get(self, message_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"SELECT {_COLUMNS} FROM channel_outbox "
            "WHERE id = ? AND tenant_id = ?",
            (message_id, self.tenant_id),
        )
        return _row(rows[0]) if rows else None

    def list(
        self, *, status: str | None = None, limit: int = 50, offset: int = 0,
    ) -> list[dict[str, Any]]:
        where = "tenant_id = ?"
        params: list[Any] = [self.tenant_id]
        if status:
            where += " AND status = ?"
            params.append(status)
        params.extend([max(1, min(int(limit), 200)), max(0, int(offset))])
        rows = self.db.query(
            f"SELECT {_COLUMNS} FROM channel_outbox WHERE {where} "
            "ORDER BY created_at DESC LIMIT ? OFFSET ?",
            tuple(params),
        )
        return [_row(row) for row in rows]

    def claim_due(
        self, *, limit: int = 20, now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """领取到期待发记录（先查后按 pending 条件更新，避免重复投递）。"""
        moment = now or _now()
        stamp = _iso(moment)
        rows = self.db.query(
            f"SELECT {_COLUMNS} FROM channel_outbox "
            "WHERE tenant_id = ? AND status = ? "
            "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
            "ORDER BY created_at ASC LIMIT ?",
            (self.tenant_id, "pending", stamp, max(1, int(limit))),
        )
        claimed: list[dict[str, Any]] = []
        for row in rows:
            item = _row(row)
            cur = self.db.execute(
                "UPDATE channel_outbox SET status = ?, updated_at = ? "
                "WHERE id = ? AND tenant_id = ? AND status = ?",
                ("sending", stamp, item["id"], self.tenant_id, "pending"),
            )
            if getattr(cur, "rowcount", 0):
                claimed.append({**item, "status": "sending"})
        return claimed

    # ------------------------------------------------------------------ 状态
    def mark_sent(self, message_id: str) -> dict[str, Any] | None:
        now = _iso()
        self.db.execute(
            "UPDATE channel_outbox SET status = ?, sent_at = ?, updated_at = ?, "
            "last_error = NULL, next_attempt_at = NULL "
            "WHERE id = ? AND tenant_id = ?",
            ("sent", now, now, message_id, self.tenant_id),
        )
        return self.get(message_id)

    def mark_failed(
        self, message_id: str, error: str, *, max_attempts: int | None = None,
    ) -> dict[str, Any] | None:
        item = self.get(message_id)
        if item is None:
            return None
        attempts = item["attempts"] + 1
        limit = int(max_attempts or item["max_attempts"])
        now = _now()
        if attempts >= limit:
            self.db.execute(
                "UPDATE channel_outbox SET status = ?, attempts = ?, last_error = ?, "
                "next_attempt_at = NULL, updated_at = ? WHERE id = ? AND tenant_id = ?",
                ("failed", attempts, str(error)[:2000], _iso(now),
                 message_id, self.tenant_id),
            )
        else:
            delay = min(_RETRY_MAX_SECONDS, _RETRY_BASE_SECONDS * attempts)
            self.db.execute(
                "UPDATE channel_outbox SET status = ?, attempts = ?, last_error = ?, "
                "next_attempt_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
                ("pending", attempts, str(error)[:2000],
                 _iso(now + timedelta(seconds=delay)), _iso(now),
                 message_id, self.tenant_id),
            )
        return self.get(message_id)

    def reset_for_retry(self, message_id: str) -> dict[str, Any] | None:
        """人工重试：清错误、立即到期待发（保留累计尝试次数）。"""
        now = _iso()
        self.db.execute(
            "UPDATE channel_outbox SET status = ?, next_attempt_at = ?, "
            "last_error = NULL, updated_at = ? WHERE id = ? AND tenant_id = ?",
            ("pending", now, now, message_id, self.tenant_id),
        )
        return self.get(message_id)

    def recover_stale(
        self, *, stale_seconds: int = 120, now: datetime | None = None,
    ) -> int:
        """把进程崩溃遗留的 ``sending`` 记录退回 ``pending``（幂等）。"""
        moment = now or _now()
        cutoff = _iso(moment - timedelta(seconds=max(1, int(stale_seconds))))
        cur = self.db.execute(
            "UPDATE channel_outbox SET status = ?, updated_at = ? "
            "WHERE tenant_id = ? AND status = ? AND updated_at < ?",
            ("pending", _iso(moment), self.tenant_id, "sending", cutoff),
        )
        return int(getattr(cur, "rowcount", 0) or 0)


async def dispatch_outbox_row(
    store: ChannelOutboxStore,
    manager: Any,
    item: dict[str, Any],
    *,
    max_attempts: int | None = None,
) -> dict[str, Any]:
    """投递单条记录：成功 ``sent``，异常按退避重试。"""
    try:
        await manager.send(
            item["channel_name"],
            item["chat_id"],
            item["content"],
            account_id=item.get("account_id") or None,
            reply_to=item.get("reply_to") or None,
            attachments=item.get("attachments") or None,
        )
    except Exception as exc:  # noqa: BLE001 - 失败要落库，不能吞掉状态
        logger.warning(
            "渠道出站失败 message=%s channel=%s chat=%s: %s",
            item.get("id"), item.get("channel_name"), item.get("chat_id"), exc,
        )
        return store.mark_failed(
            item["id"], f"{type(exc).__name__}: {exc}", max_attempts=max_attempts,
        ) or item
    sent = store.mark_sent(item["id"]) or item
    try:
        from cangqing_product.runtime.kernel.channel_sessions import (
            record_outbound_message,
        )

        db = getattr(store, "db", None)
        if db is not None:
            record_outbound_message(
                db, str(getattr(store, "tenant_id", "") or getattr(db, "tenant_id", "default")),
                channel=str(item.get("channel_name") or ""),
                chat_id=str(item.get("chat_id") or ""),
                content=str(item.get("content") or ""),
                account_id=item.get("account_id") or None,
                created_by=item.get("created_by") or None,
            )
    except Exception:  # noqa: BLE001 - 会话记录失败不影响已发送结果
        logger.warning(
            "出站消息写入外部会话失败 message=%s", item.get("id"), exc_info=True,
        )
    return sent


class ChannelOutboxService:
    """后台投递循环：扫描所有租户的待发记录，经 ChannelManager 发送。

    只在渠道运行时所在进程启动（channel 组件 / 产品服务进程内模式）；
    scheduler 等进程只写库，不启动本服务。
    """

    def __init__(
        self,
        resolve_state: Callable[[str], dict[str, Any]],
        *,
        interval_seconds: float | None = None,
        batch: int | None = None,
        max_attempts: int | None = None,
        stale_seconds: int | None = None,
    ) -> None:
        self.resolve_state = resolve_state
        self.interval_seconds = float(
            interval_seconds
            if interval_seconds is not None
            else os.environ.get("CQ_CHANNEL_OUTBOX_INTERVAL", 3)
        )
        self.batch = max(1, int(
            batch if batch is not None
            else os.environ.get("CQ_CHANNEL_OUTBOX_BATCH", 20)
        ))
        self.max_attempts = max(1, int(
            max_attempts
            if max_attempts is not None
            else os.environ.get("CQ_CHANNEL_OUTBOX_MAX_ATTEMPTS", 3)
        ))
        self.stale_seconds = max(30, int(
            stale_seconds
            if stale_seconds is not None
            else os.environ.get("CQ_CHANNEL_OUTBOX_STALE_SECONDS", 120)
        ))
        self._stopped = False

    async def run_forever(self) -> None:
        if self.interval_seconds <= 0:  # 0 = 关闭后台投递（仅保留同步发送）
            logger.info("渠道出站后台循环已关闭（CQ_CHANNEL_OUTBOX_INTERVAL=0）")
            return
        logger.info(
            "渠道出站循环启动 interval=%ss batch=%s",
            self.interval_seconds, self.batch,
        )
        while not self._stopped:
            try:
                await self.dispatch_once()
            except Exception:  # noqa: BLE001 - 单轮失败不终止循环
                logger.exception("渠道出站 tick 失败")
            await _sleep(self.interval_seconds)

    async def stop(self) -> None:
        self._stopped = True

    async def dispatch_once(self) -> list[dict[str, Any]]:
        """扫描所有租户的待发记录并投递；返回本轮结果摘要。"""
        probe = Database()
        try:
            rows = probe.query(
                "SELECT DISTINCT tenant_id FROM channel_outbox WHERE status = ?",
                ("pending",),
            )
        except Exception:  # noqa: BLE001 - migration 未应用时静默跳过
            return []
        finally:
            probe.close()
        results: list[dict[str, Any]] = []
        for (tenant_id,) in rows:
            tenant = str(tenant_id or "default")
            try:
                state = self.resolve_state(tenant)
                store = ChannelOutboxStore(state["db"])
                store.recover_stale(stale_seconds=self.stale_seconds)
                for item in store.claim_due(limit=self.batch):
                    results.append(await self.dispatch_row(state, item))
            except Exception:  # noqa: BLE001 - 单租户失败不阻断其他租户
                logger.exception("渠道出站租户处理失败: %s", tenant)
        return results

    async def dispatch_row(
        self, state: dict[str, Any], item: dict[str, Any],
    ) -> dict[str, Any]:
        store = ChannelOutboxStore(state["db"])
        return await dispatch_outbox_row(
            store, state["manager"], item, max_attempts=self.max_attempts
        )


async def _sleep(seconds: float) -> None:
    import asyncio

    try:
        await asyncio.sleep(max(0.5, seconds))
    except asyncio.CancelledError:
        raise


# 供类型检查/调用方参考的协议（ChannelManager.send 签名）
SendCallable = Callable[..., Awaitable[Any]]
