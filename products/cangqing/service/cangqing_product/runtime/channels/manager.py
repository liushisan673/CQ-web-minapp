"""渠道运行态管理器：旧单实例配置 + ``channel_account`` 多实例。

运行实例键：
- ``legacy:<channel_name>``：兼容原 ``channel_config``；
- ``account:<account_id>``：同一渠道类型的独立机器人/企业账号。

所有实例共享同一个 :class:`RunnerInbox`，因此外部用户身份映射与
``user_id`` 规则一致；员工绑定来自账号凭据或 ``channel_account.employee_id``。
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.channels.config import ChannelConfigStore
from cangqing_product.runtime.channels.registry import discover_plugins, load_runtime

logger = logging.getLogger("cangqing_product.runtime.channels.manager")

#: 已有真实消息运行时的渠道
RUNTIME_READY = {"weixin", "feishu", "wecom", "dingtalk"}

# 外部 SDK 的 stop() 可能等待网络/长连接退出；账号管理不能被数据面无限阻塞。
DEFAULT_STOP_TIMEOUT_SECONDS = 5.0


def _stop_timeout_seconds() -> float:
    try:
        return max(0.1, float(os.environ.get(
            "CQ_CHANNEL_STOP_TIMEOUT", str(DEFAULT_STOP_TIMEOUT_SECONDS)
        )))
    except ValueError:
        return DEFAULT_STOP_TIMEOUT_SECONDS


def _consume_task_exception(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except Exception:  # noqa: BLE001 - 防御 cancelled/异常状态竞态
        pass


class ChannelNotRunning(RuntimeError):
    """目标渠道没有运行实例（未启用、连接失败或不在当前进程）。"""


class ChannelManager:
    def __init__(self, db: Any, runner: Any, config: ChannelConfigStore) -> None:
        self.db = db
        self.runner = runner
        self.config = config
        self.accounts = ChannelAccountStore(db, config.cipher, config)
        self.plugins = discover_plugins()
        #: instance_key → 已启动的渠道对象（不代表平台连接一定成功）
        self.channels: dict[str, Any] = {}
        self._instance_meta: dict[str, dict[str, str]] = {}
        self._inbox = None
        self._detached_stops: set[asyncio.Task[None]] = set()
        try:
            from cangqing_product.runtime.channels.identity import UserIdentityStore

            self.identity = UserIdentityStore(db)
        except Exception:  # noqa: BLE001 - 旧库未迁移时退回 sender 直用
            logger.warning("用户身份表不可用，渠道按 sender 原值作为 user_id")
            self.identity = None

    @staticmethod
    def _legacy_key(name: str) -> str:
        return f"legacy:{name}"

    @staticmethod
    def _account_key(account_id: str) -> str:
        return f"account:{account_id}"

    async def start_all(self) -> None:
        for name in sorted(self.plugins):
            if name == "web" or name not in RUNTIME_READY:
                continue
            try:
                if self.config.is_enabled(name):
                    await self.start(name)
            except Exception:  # noqa: BLE001 - 单个渠道失败不阻断其他渠道
                logger.exception("渠道启动失败: %s", name)
        try:
            accounts = self.accounts.list()
        except Exception:  # noqa: BLE001 - 032 未应用时不影响旧渠道
            logger.warning("channel_account 不可用，跳过多实例启动")
            accounts = []
        for account in accounts:
            if not account["enabled"] or account["channel_name"] not in RUNTIME_READY:
                continue
            if account.get("mode") == "app":
                # 自建应用走 HTTP 回调，不建立机器人 WS；回调服务单独装配。
                continue
            try:
                await self.start_account(account["id"])
            except Exception:  # noqa: BLE001
                logger.exception("渠道账号启动失败: %s", account["id"])

    def _ensure_inbox(self) -> Any:
        from cangqing_product.runtime.channels.inbox import RunnerInbox

        if self._inbox is None:
            self._inbox = RunnerInbox(self.runner, identity_store=self.identity)
        return self._inbox

    def _resolve_employee(self, name: str, creds: dict[str, Any]) -> dict[str, Any]:
        creds = dict(creds)
        if not creds.get("employee_id"):
            try:
                rows = self.db.query(
                    "SELECT id FROM employee WHERE status = ? AND tenant_id = ? "
                    "ORDER BY created_at ASC LIMIT 1",
                    ("active", self.db.tenant_id),
                )
                if rows:
                    creds["employee_id"] = str(rows[0][0])
                    logger.warning(
                        "渠道 %s 未绑定员工，已回退第一个 active 员工 %s；请尽快显式绑定",
                        name, creds["employee_id"],
                    )
            except Exception:  # noqa: BLE001
                logger.exception("渠道员工绑定解析失败: %s", name)
        return creds

    async def _start_instance(
        self, key: str, name: str, creds: dict[str, Any], *,
        account_id: str = "", label: str = "",
    ) -> None:
        if key in self.channels:
            return
        plugin = self.plugins.get(name)
        if plugin is None:
            return
        creds = self._resolve_employee(name, creds)
        creds["tenant_id"] = self.db.tenant_id
        cls = load_runtime(plugin.runtime)
        channel = cls(inbox=self._ensure_inbox(), credentials=creds)
        await channel.start()
        self.channels[key] = channel
        self._instance_meta[key] = {
            "channel_name": name, "account_id": account_id, "label": label,
            "employee_id": str(creds.get("employee_id") or ""),
        }
        logger.info("渠道已加载: %s (%s)", name, key)

    async def start(self, name: str) -> None:
        """启动旧 ``channel_config`` 单实例（保持原 API 语义）。"""
        if name not in self.plugins or name not in RUNTIME_READY:
            return
        if name == "weixin":
            # 微信个人号只属于用户个人：不再启动租户级 legacy 单实例，
            # 统一由 channel_account 个人机器人运行（避免与账号实例争抢同一 token）。
            logger.info("跳过 legacy 微信单实例启动；微信个人号由用户端个人机器人运行")
            return
        creds = self.config.credentials(name)
        if not creds:
            logger.warning("渠道 %s 已启用但没有可用凭据（未配置或解密失败）", name)
        await self._start_instance(self._legacy_key(name), name, creds)

    async def start_account(self, account_id: str) -> None:
        account = self.accounts.get(account_id)
        if account is None:
            return
        if account.get("mode") == "app":
            # 自建应用没有机器人 WS；由 HTTP 回调服务处理。
            return
        creds = self.accounts.runtime_credentials(account_id)
        await self._start_instance(
            self._account_key(account_id), account["channel_name"], creds,
            account_id=account_id, label=account["label"],
        )

    async def reload(self, name: str) -> None:
        """重载某类型的旧实例和全部账号实例。"""
        await self.stop(name)
        if name in RUNTIME_READY and self.config.is_enabled(name):
            await self.start(name)
        for account in self.accounts.list(name):
            if account["enabled"] and account.get("mode") != "app":
                await self.start_account(account["id"])

    async def reload_account(self, account_id: str) -> None:
        key = self._account_key(account_id)
        await self._stop_key(key)
        account = self.accounts.get(account_id)
        if account and account["enabled"]:
            await self.start_account(account_id)

    async def _stop_key(self, key: str) -> None:
        channel = self.channels.pop(key, None)
        meta = self._instance_meta.pop(key, {})
        if channel is not None:
            task = asyncio.create_task(channel.stop())
            done, _pending = await asyncio.wait(
                {task}, timeout=_stop_timeout_seconds()
            )
            if task in done:
                try:
                    task.result()
                except Exception:  # noqa: BLE001
                    logger.exception("渠道停止失败: %s", key)
                return
            # 不等待可能卡在外部网络退出的 SDK；实例已经摘除，管理 API 可
            # 正常完成。后台任务结束时消费异常，避免 "Task exception was never
            # retrieved"，任务引用由集合保持到结束。
            logger.warning("渠道停止超时，转为后台继续停止: %s", key)
            self._detached_stops.add(task)
            task.add_done_callback(self._detached_stops.discard)
            task.add_done_callback(_consume_task_exception)

    async def stop(self, name: str) -> None:
        """停止某渠道类型的全部运行实例（旧实例 + 多账号）。"""
        keys = [
            key for key, meta in self._instance_meta.items()
            if meta.get("channel_name") == name
        ]
        if not keys and self._legacy_key(name) in self.channels:
            keys = [self._legacy_key(name)]
        for key in keys:
            await self._stop_key(key)

    async def stop_account(self, account_id: str) -> None:
        await self._stop_key(self._account_key(account_id))

    async def stop_all(self) -> None:
        for key in list(self.channels):
            await self._stop_key(key)

    def runtime_status(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for key, meta in self._instance_meta.items():
            name = meta["channel_name"]
            out.setdefault(name, []).append({
                **meta,
                "instance_key": key,
                "running": key in self.channels,
            })
        return out

    # ------------------------------------------------------------ 主动出站
    def running_instance(
        self, name: str, account_id: str | None = None,
    ) -> tuple[str, Any] | None:
        """按渠道/账号定位一个运行中的实例；找不到返回 None。

        寻址优先级：显式 ``account_id`` → 旧单实例 ``legacy:<name>`` →
        同类型的任一运行实例。显式账号必须存在且类型匹配，避免把 A 渠道的
        消息从 B 渠道发出去。
        """
        if account_id:
            key = self._account_key(str(account_id))
            channel = self.channels.get(key)
            meta = self._instance_meta.get(key, {})
            if channel is None:
                return None
            if meta.get("channel_name") != name:
                return None
            return key, channel
        key = self._legacy_key(name)
        if key in self.channels:
            return key, self.channels[key]
        for key, meta in self._instance_meta.items():
            if meta.get("channel_name") == name and key in self.channels:
                return key, self.channels[key]
        return None

    async def send(
        self,
        name: str,
        chat_id: str,
        content: str,
        *,
        account_id: str | None = None,
        reply_to: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> str:
        """主动出站：把消息交给对应渠道运行实例的 ``send``。

        返回实际使用的实例键（``legacy:<name>`` / ``account:<id>``）。
        渠道没有运行实例时抛 :class:`ChannelNotRunning`，由出站服务落库重试。
        """
        from cangqing_product.runtime.channels.base import FileRef, OutboxMessage

        resolved = self.running_instance(name, account_id)
        if resolved is None:
            target = f"{name}/{account_id}" if account_id else name
            raise ChannelNotRunning(
                f"渠道 {target} 没有运行实例（请先在控制台启用并确认连接）"
            )
        key, channel = resolved
        files = [
            FileRef(**item) if isinstance(item, dict) else item
            for item in (attachments or [])
        ]
        await channel.send(
            OutboxMessage(
                chat_id=chat_id, content=content,
                reply_to=reply_to, attachments=files,
            )
        )
        return key
