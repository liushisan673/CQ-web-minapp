"""微信渠道运行时（iLink 长轮询：文本/富媒体、引用、burst 合并、状态持久化）。

协议细节参照 ``D:\\project\\weixin``（wechat-Bot / weixin-agent-sdk，MIT）移植为 Python：
- ``get_updates_buf`` 与 ``context_token`` 落库（重启后可续拉、维持 24h 会话窗口）；
- 长轮询容错：token 失效（-14）暂停冷却、连续失败退避、服务端建议超时；
- 入站 burst 合并：同一发送动作的多条消息（图片+文字等）合并为一轮对话；
- 图片/语音/文件/视频入站下载解密（AES-128-ECB）并转为附件；
- 出站：Markdown 自动降级纯文本；附件按 MIME 分类上传 CDN 后发送；
- 引用消息解析与引用缓存；语音转写文本优先。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

from cangqing_product.runtime.channels.base import (
    BaseChannel,
    ChannelEnvelope,
    ChannelPolicy,
    FileRef,
    OutboxMessage,
)
from cangqing_product.runtime.channels.weixin.api import (
    DEFAULT_BASE_URL,
    DEFAULT_CDN_URL,
    STALE_TOKEN_ERRCODE,
    WeixinApiClient,
)
from cangqing_product.runtime.channels.weixin.burst import (
    BurstCollector,
    parse_client_id,
    resolve_burst_config,
    sort_messages_by_client_seq,
)
from cangqing_product.runtime.channels.weixin.media import (
    DownloadedMedia,
    build_media_item,
    download_media_item,
    item_has_downloadable_media,
    safe_filename,
)
from cangqing_product.runtime.channels.weixin.quotes import (
    compose_message_text,
    has_real_text,
    merge_message_texts,
    message_body,
    message_id,
    pick_quote_target,
    resolve_quote,
)
from cangqing_product.runtime.channels.weixin.state import WeixinStateStore
from cangqing_product.runtime.channels.weixin.text import format_message_text

logger = logging.getLogger("cangqing_product.runtime.channels.weixin")

_KIND_TO_MSG_TYPE = {
    "image": "image",
    "audio": "voice",
    "video": "video",
    "file": "file",
}


def _pick_value(
    creds: dict[str, Any],
    keys: tuple[str, ...],
    env_name: str,
    default: Any,
) -> Any:
    for key in keys:
        if key in creds and creds[key] not in (None, ""):
            return creds[key]
    raw = os.environ.get(env_name)
    if raw is not None and str(raw).strip() != "":
        return raw
    return default


def _pick_int(
    creds: dict[str, Any],
    keys: tuple[str, ...],
    env_name: str,
    default: int,
) -> int:
    value = _pick_value(creds, keys, env_name, default)
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _lazy_db(db: Any | None, tenant_id: str) -> Any | None:
    if db is not None:
        return db
    try:
        from cangqing_product.runtime.storage.db import Database

        return Database(tenant_id=tenant_id)
    except Exception:  # noqa: BLE001 - 数据库不可用时状态存储降级内存
        return None


def _split_text(text: str, limit: int) -> list[str]:
    limit = max(1, int(limit))
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        cut = remaining.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
        if not remaining:
            break
    if remaining:
        chunks.append(remaining)
    return chunks or [text]


def _sort_details(details: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """逐条明细优先按 client_id 客户端序号排序，其次微信时间 / seq。"""
    indexed = list(enumerate(details))

    def sort_key(pair: tuple[int, dict[str, Any]]):
        index, detail = pair
        parsed = parse_client_id(detail.get("clientId"))
        seq = parsed[2] if parsed else None
        if seq is not None:
            return (0, seq, 0, index)
        return (
            1,
            _safe_int(detail.get("wireCreatedAt")),
            _safe_int(detail.get("seq")),
            index,
        )

    indexed.sort(key=sort_key)
    return [detail for _, detail in indexed]


def _envelope_msg_type(
    merged_text: str, real_text: bool, media_list: list[DownloadedMedia],
) -> str:
    if media_list:
        if real_text:
            return "mixed"
        return _KIND_TO_MSG_TYPE.get(media_list[0].kind, "file")
    return "text"


def _policy(creds: dict[str, Any]) -> ChannelPolicy:
    raw = str(creds.get("allow_from") or "").strip()
    if raw:
        return ChannelPolicy(
            allow_from=[x.strip() for x in raw.split(",") if x.strip()],
        )
    return ChannelPolicy()


class WeixinChannel(BaseChannel):
    name = "weixin"

    def __init__(
        self,
        inbox: Any,
        credentials: dict[str, Any] | None = None,
        *,
        db: Any | None = None,
        state_store: WeixinStateStore | None = None,
        api_client: Any | None = None,
    ) -> None:
        creds = credentials or {}
        super().__init__(name="weixin", inbox=inbox, policy=_policy(creds))
        self.tenant_id = str(creds.get("tenant_id") or "default")
        self.token = str(creds.get("token") or "")
        self.base_url = str(creds.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        self.cdn_base_url = str(creds.get("cdn_base_url") or DEFAULT_CDN_URL).rstrip("/")
        self.employee_id = str(creds.get("employee_id") or "")
        self.account_id = str(creds.get("account_id") or "").strip()
        self.project_id = str(creds.get("project_id") or "").strip()
        # 扫码人微信标识与归属人：启动时自动把归属人映射到该外部身份
        self.ilink_user_id = str(creds.get("ilink_user_id") or "").strip()
        self.owner_user_id = str(creds.get("owner_user_id") or "").strip()
        # 状态作用域：多账号用 account_id 隔离；旧单实例用 legacy
        self.account_key = self.account_id or "legacy"

        # 可调参数：凭据/渠道配置优先，其次环境变量，最后协议默认值
        self.long_poll_timeout_ms = _pick_int(
            creds, ("long_poll_timeout_ms", "poll_timeout_ms"),
            "CQ_WEIXIN_POLL_TIMEOUT_MS", 35_000,
        )
        self.max_consecutive_failures = max(1, _pick_int(
            creds, ("max_consecutive_failures",),
            "CQ_WEIXIN_MAX_CONSECUTIVE_FAILURES", 3,
        ))
        self.backoff_ms = max(0, _pick_int(
            creds, ("backoff_ms",), "CQ_WEIXIN_BACKOFF_MS", 30_000,
        ))
        self.retry_ms = max(0, _pick_int(
            creds, ("retry_ms",), "CQ_WEIXIN_RETRY_MS", 2_000,
        ))
        self.stale_token_pause_ms = max(0, _pick_int(
            creds, ("stale_token_pause_ms",),
            "CQ_WEIXIN_STALE_TOKEN_PAUSE_MS", 3_600_000,
        ))
        self.max_text_chars = max(1, _pick_int(
            creds, ("max_text_chars",), "CQ_WEIXIN_MAX_TEXT_CHARS", 1_800,
        ))
        max_mb = max(1, min(_pick_int(
            creds, ("media_max_mb",), "CQ_CHANNEL_FILE_MAX_MB", 50,
        ), 100))
        self.media_max_bytes = max_mb * 1024 * 1024

        burst_opts: dict[str, Any] = {}
        for cred_key, env_name in (
            ("burst_enabled", "CQ_WEIXIN_BURST_ENABLED"),
            ("burst_idle_ms", "CQ_WEIXIN_BURST_IDLE_MS"),
            ("burst_span_ms", "CQ_WEIXIN_BURST_SPAN_MS"),
            ("burst_reorder_ms", "CQ_WEIXIN_BURST_REORDER_MS"),
            ("burst_max_messages", "CQ_WEIXIN_BURST_MAX_MESSAGES"),
            ("burst_max_media", "CQ_WEIXIN_BURST_MAX_MEDIA"),
        ):
            value = _pick_value(creds, (cred_key,), env_name, None)
            if value is not None:
                burst_opts[cred_key] = value
        self.burst_cfg = resolve_burst_config(burst_opts)

        if state_store is not None:
            self._state = state_store
            self._db = db if db is not None else getattr(state_store, "db", None)
        else:
            self._db = _lazy_db(db, self.tenant_id)
            self._state = WeixinStateStore(self._db, tenant_id=self.tenant_id)
        self._api = api_client
        self._owns_api = api_client is None
        self._buf = ""
        self._running = False
        self._task: asyncio.Task | None = None
        self._collector: BurstCollector | None = None
        self._burst_tasks: set[asyncio.Task] = set()
        self._peer_locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        if not self.token:
            logger.warning("微信渠道未配置 token，跳过启动")
            return
        if self._api is None:
            self._api = WeixinApiClient(
                base_url=self.base_url,
                cdn_base_url=self.cdn_base_url,
                token=self.token,
            )
        self._buf = self._state.load_sync_buf(self.account_key)
        self._bind_owner_identity()
        if self.burst_cfg.enabled:
            self._collector = BurstCollector(self._enqueue_burst, self.burst_cfg)
        self._running = True
        self._task = asyncio.create_task(self._poll_loop())
        logger.info(
            "微信渠道已启动: base_url=%s account=%s burst=%s",
            self.base_url, self.account_key, self.burst_cfg.enabled,
        )

    def _bind_owner_identity(self) -> None:
        """把扫码人（ilink_user_id）自动映射到归属人，本人发消息不再被判无权限。

        仅在账号级实例（有 account_id）且已有归属人时生效；外部身份已有明确
        绑定时不覆盖，只补空绑定或新建。
        """
        if not (self.account_id and self.ilink_user_id and self.owner_user_id):
            return
        if self._db is None:
            return
        try:
            from cangqing_product.runtime.channels.identity import UserIdentityStore

            rows = self._db.query(
                "SELECT COALESCE(user_id, '') FROM channel_identity "
                "WHERE tenant_id = ? AND channel = ? AND external_user_id = ?",
                (self.tenant_id, "weixin", self.ilink_user_id),
            )
            if rows and str(rows[0][0] or "").strip():
                return
            UserIdentityStore(self._db, tenant_id=self.tenant_id).bind(
                "weixin", self.ilink_user_id, self.owner_user_id,
            )
            logger.info(
                "微信归属人已自动绑定外部身份: account=%s external=%s",
                self.account_key, self.ilink_user_id,
            )
        except Exception:  # noqa: BLE001 - 绑定失败不阻断启动，可手工在外部身份页绑定
            logger.warning(
                "微信归属人自动绑定失败（可稍后在用户管理→外部身份手工绑定）",
                exc_info=True,
            )

    async def stop(self) -> None:
        self._running = False
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        collector, self._collector = self._collector, None
        if collector is not None:
            # 把已收集未 flush 的消息送出，避免停机丢消息
            collector.stop()
        if self._burst_tasks:
            await asyncio.gather(*list(self._burst_tasks), return_exceptions=True)
        api, self._api = self._api, None
        if api is not None and self._owns_api:
            await api.aclose()

    # ------------------------------------------------------------------ 长轮询
    async def _poll_loop(self) -> None:
        failures = 0
        while self._running:
            api = self._api
            if api is None:
                break
            try:
                resp = await api.get_updates(
                    self._buf, timeout_ms=self.long_poll_timeout_ms,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 网络错误退避重试
                failures += 1
                logger.warning(
                    "微信 getupdates 失败(%s/%s): %s",
                    failures, self.max_consecutive_failures, exc,
                )
                await self._sleep_ms(
                    self.backoff_ms if failures >= self.max_consecutive_failures
                    else self.retry_ms
                )
                if failures >= self.max_consecutive_failures:
                    failures = 0
                continue
            if not self._running:
                break

            ret = _safe_int(resp.get("ret"))
            errcode = _safe_int(resp.get("errcode"))
            if ret or errcode:
                if ret == STALE_TOKEN_ERRCODE or errcode == STALE_TOKEN_ERRCODE:
                    logger.warning(
                        "微信 bot token 已失效(-14)，暂停 %s 分钟后继续重试（请重新扫码登录）",
                        max(1, self.stale_token_pause_ms // 60_000),
                    )
                    failures = 0
                    await self._sleep_ms(self.stale_token_pause_ms)
                    continue
                failures += 1
                logger.warning(
                    "微信 getupdates 业务错误 ret=%s errcode=%s errmsg=%s (%s/%s)",
                    ret, errcode, resp.get("errmsg") or "",
                    failures, self.max_consecutive_failures,
                )
                await self._sleep_ms(
                    self.backoff_ms if failures >= self.max_consecutive_failures
                    else self.retry_ms
                )
                if failures >= self.max_consecutive_failures:
                    failures = 0
                continue

            failures = 0
            next_timeout = _safe_int(resp.get("longpolling_timeout_ms"))
            if next_timeout > 0:
                self.long_poll_timeout_ms = next_timeout

            new_buf = resp.get("get_updates_buf")
            if new_buf:
                self._buf = str(new_buf)
                self._state.save_sync_buf(self.account_key, self._buf)

            for msg in resp.get("msgs") or []:
                if not isinstance(msg, dict):
                    continue
                if self._collector is not None:
                    self._collector.append(msg)
                else:
                    self._enqueue_burst([msg])

    async def _sleep_ms(self, ms: int) -> None:
        try:
            await asyncio.sleep(max(0, int(ms)) / 1000.0)
        except asyncio.CancelledError:
            raise

    # ------------------------------------------------------------------ burst 调度
    def _enqueue_burst(self, fulls: list[dict[str, Any]]) -> None:
        if not fulls:
            return
        task = asyncio.create_task(self._run_burst(fulls))
        self._burst_tasks.add(task)
        task.add_done_callback(self._burst_tasks.discard)

    async def _run_burst(self, fulls: list[dict[str, Any]]) -> None:
        peer = str((fulls[0] or {}).get("from_user_id") or "")
        lock = self._peer_locks.setdefault(peer, asyncio.Lock())
        async with lock:
            try:
                await self._process_burst(fulls)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单轮失败不拖垮长轮询
                logger.exception("微信消息处理失败: peer=%s", peer)

    # ------------------------------------------------------------------ 入站处理
    async def _process_burst(self, fulls: list[dict[str, Any]]) -> None:
        fulls = [m for m in fulls if isinstance(m, dict)]
        if not fulls:
            return
        # 同一次发送内按客户端序号排序（文字/图片可能乱序到达）
        fulls = sort_messages_by_client_seq(fulls)
        last = fulls[-1]
        sender = str(last.get("from_user_id") or fulls[0].get("from_user_id") or "")
        if not sender:
            return

        # 1) context_token 持久化（一次发送内最后一条生效）
        for full in fulls:
            token = str(full.get("context_token") or "")
            peer = str(full.get("from_user_id") or sender)
            if token and peer:
                self._state.set_context_token(self.account_key, peer, token)

        employee_id = self.employee_id or _first_active_employee()
        if not employee_id:
            logger.warning("微信收到消息但没有可上岗员工")
            return

        # 2) 逐条解析文本 / 引用 / 媒体，并写引用缓存
        media_list: list[DownloadedMedia] = []
        details: list[dict[str, Any]] = []
        now_ms = int(time.time() * 1000)
        for full in fulls:
            peer = str(full.get("from_user_id") or sender)
            mid = message_id(full)
            quote = resolve_quote(full, self.account_key, self._state)
            items = full.get("item_list") or []
            own_media: list[DownloadedMedia] = []

            if self._api is not None:
                for item in items:
                    if len(media_list) >= self.burst_cfg.max_media:
                        break
                    if (
                        not isinstance(item, dict)
                        or not item_has_downloadable_media(item)
                    ):
                        continue
                    downloaded = await download_media_item(
                        item,
                        client=self._api,
                        save_dir=self._attachment_dir(peer),
                        max_bytes=self.media_max_bytes,
                    )
                    if downloaded is not None:
                        own_media.append(downloaded)
                        media_list.append(downloaded)
                    if len(media_list) >= self.burst_cfg.max_media:
                        break

            if mid:
                try:
                    body = message_body(items)
                    ref_item = pick_quote_target(items, mid)
                    raw_item = (
                        json.dumps(ref_item, ensure_ascii=False) if ref_item else ""
                    )
                    first_media = own_media[0] if own_media else None
                    self._state.put_quote(
                        account_id=self.account_key,
                        conversation_id=peer,
                        message_id=mid,
                        direction="inbound",
                        body=body,
                        created_at=_safe_int(full.get("create_time_ms")) or now_ms,
                        media_path=first_media.file_path if first_media else "",
                        media_mime=first_media.mime_type if first_media else "",
                        media_name=first_media.file_name if first_media else "",
                        raw_item=raw_item,
                    )
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        alias = str(item.get("msg_id") or "")
                        if alias and alias != mid:
                            self._state.add_quote_alias(
                                self.account_key, peer, mid, alias,
                            )
                except Exception:  # noqa: BLE001 - 引用缓存失败不影响收发
                    logger.warning("写入微信引用缓存失败: message_id=%s", mid)

            details.append({
                "messageId": mid,
                "seq": full.get("seq"),
                "clientId": full.get("client_id"),
                "wireCreatedAt": full.get("create_time_ms"),
                "text": compose_message_text(full, quote),
                "quote": quote,
                "media": own_media,
            })

        # 3) 排序合并后入 inbox（基类 deliver 负责 allowFrom 校验与回复出站）
        ordered = _sort_details(details)
        merged_text = merge_message_texts(
            [str(item.get("text") or "") for item in ordered]
        )
        real_text = has_real_text(merged_text)
        attachments = [
            FileRef(
                name=media.file_name,
                size=media.size,
                mime_type=media.mime_type,
                ref=media.file_path,
            )
            for media in media_list
        ]
        # 会话维度：群聊按 group_id 归并（同一群共享会话），单聊按联系人。
        group_id = str(last.get("group_id") or fulls[0].get("group_id") or "").strip()
        chat_type = "group" if group_id else "single"
        chat_id = group_id or sender
        raw: dict[str, Any] = {"chat_type": chat_type}
        if group_id:
            raw["group_id"] = group_id
        if self.account_id:
            raw["account_id"] = self.account_id
        if self.project_id:
            raw["project_id"] = self.project_id
        # 合并后按客户端序号排序，取最后一条作为本轮消息标识
        last_detail = ordered[-1] if ordered else {}
        last_id = str(last_detail.get("messageId") or "")
        if last_id:
            raw["message_id"] = last_id
        if last_detail.get("seq") is not None:
            raw["seq"] = last_detail.get("seq")
        if last_detail.get("clientId"):
            raw["client_id"] = last_detail.get("clientId")
        raw["attachment_count"] = len(attachments)

        envelope = ChannelEnvelope(
            channel=self.name,
            chat_id=chat_id,
            sender=sender,
            msg_type=_envelope_msg_type(merged_text, real_text, media_list),
            content=merged_text,
            attachments=attachments,
            raw=raw,
        )
        await self.deliver(envelope, employee_id)

    # ------------------------------------------------------------------ 出站
    async def send(self, out: OutboxMessage) -> None:
        api = self._api
        if api is None or not self.token:
            raise RuntimeError("微信运行未启动，无法发送")
        chat_id = str(out.chat_id or "").strip()
        if not chat_id:
            raise ValueError("微信出站缺少 chat_id")
        text = format_message_text(out.content or "", "plain").strip()
        attachments = [
            item for item in (out.attachments or [])
            if str(item.ref or "").strip() and Path(str(item.ref)).is_file()
        ]
        if not text and not attachments:
            return
        context_token = self._state.get_context_token(self.account_key, chat_id)
        if not context_token:
            raise RuntimeError(
                "缺少 context_token：对方需在最近 24 小时内与微信互动后才能发送消息"
            )
        if text:
            for chunk in _split_text(text, self.max_text_chars):
                await self._send_text(api, chat_id, chunk, context_token)
        for item in attachments:
            await self._send_attachment(api, chat_id, item, context_token)

    async def _send_text(
        self, api: Any, chat_id: str, text: str, context_token: str,
    ) -> None:
        msg = {
            "from_user_id": "",
            "to_user_id": chat_id,
            "client_id": f"cangqing-{uuid.uuid4().hex}",
            "message_type": 2,
            "message_state": 2,
            "context_token": context_token,
            "item_list": [{"type": 1, "text_item": {"text": text}}],
        }
        resp = await api.send_message(msg)
        server_id = str((resp or {}).get("message_id") or "")
        if server_id:
            try:
                self._state.put_quote(
                    account_id=self.account_key,
                    conversation_id=chat_id,
                    message_id=server_id,
                    direction="outbound",
                    body=text,
                    created_at=int(time.time() * 1000),
                )
            except Exception:  # noqa: BLE001
                pass

    async def _send_attachment(
        self, api: Any, chat_id: str, item: FileRef, context_token: str,
    ) -> None:
        path = str(item.ref or "")
        try:
            media_item = await build_media_item(
                client=api,
                file_path=path,
                to_user_id=chat_id,
                file_name=str(item.name or ""),
            )
        except Exception:  # noqa: BLE001 - 单个附件失败不阻断其他回复
            logger.exception("微信附件上传失败: chat=%s name=%s", chat_id, item.name)
            return
        msg = {
            "from_user_id": "",
            "to_user_id": chat_id,
            "client_id": f"cangqing-{uuid.uuid4().hex}",
            "message_type": 2,
            "message_state": 2,
            "context_token": context_token,
            "item_list": [media_item],
        }
        try:
            resp = await api.send_message(msg)
        except Exception:  # noqa: BLE001
            logger.exception("微信附件发送失败: chat=%s name=%s", chat_id, item.name)
            return
        server_id = str((resp or {}).get("message_id") or "")
        if server_id:
            try:
                self._state.put_quote(
                    account_id=self.account_key,
                    conversation_id=chat_id,
                    message_id=server_id,
                    direction="outbound",
                    body="[附件]",
                    created_at=int(time.time() * 1000),
                    media_path=path,
                    media_mime=str(item.mime_type or ""),
                    media_name=str(item.name or ""),
                )
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ 文件目录
    def _attachment_dir(self, chat_id: str) -> Path:
        root = (
            Path(os.environ.get("CQ_DATA_DIR") or "runtime")
            / "channel-files"
            / safe_filename(self.tenant_id, "default")
            / self.name
            / safe_filename(chat_id, "chat")
        )
        root.mkdir(parents=True, exist_ok=True)
        return root


def _first_active_employee() -> str:
    try:
        from cangqing_product.runtime.storage.db import Database

        db = Database()
        rows = db.query(
            "SELECT id FROM employee WHERE status = ? AND tenant_id = ? "
            "ORDER BY created_at ASC LIMIT 1",
            ("active", db.tenant_id),
        )
        return str(rows[0][0]) if rows else ""
    except Exception:
        return ""
