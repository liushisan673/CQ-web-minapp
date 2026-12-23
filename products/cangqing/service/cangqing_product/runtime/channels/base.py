"""渠道契约（§5.1/§5.4，M1 任务 4）—— BaseChannel + 消息信封 + 插件声明。

基类收口（§5.4 原文）：
- **in**：渠道原始事件 → ChannelEnvelope → 路由 kernel inbox（留痕在
  inbox/runner 层统一产生，见下）；
- **out**：RunResult.final_text → OutboxMessage → ``channel.send()``。

留痕归属说明（避免双写）：``message_in`` / ``message_out`` 事件由
kernel inbox（``KernelRunner.run``，任务 3 已实现）在信封进出内核时
**各产生一次**；渠道基类只做信封包装、路由与出站发送，不重复留痕。
**渠道子类不碰留痕、不碰权限**（红线，§5.1）——本文件没有任何
AuditEvent 写入路径。

群聊策略、@配对、allowFrom 白名单在基类统一配置（ChannelPolicy），
渠道子类只实现平台协议差异（start/stop/send）。
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator

logger = logging.getLogger("cangqing_product.runtime.channels.base")


# ------------------------------------------------------------------ 消息信封
class FileRef(BaseModel):
    """附件引用（§5.4 attachments 元素；M1 仅声明形态）。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    size: int = 0
    mime_type: str | None = None
    ref: str = Field(description="存储侧引用（对象存储 key / 本地路径，M1 占位）")


class ChannelEnvelope(BaseModel):
    """入站消息信封（渠道 → 内核统一协议，§5.4 逐字段对齐）。"""

    model_config = ConfigDict(extra="forbid")

    channel: str = Field(description="渠道名：feishu / wecom / web")
    chat_id: str
    sender: str = Field(description="平台侧用户标识 → auth 层映射内部 user_id")
    msg_type: str = "text"  # text / file / image / ...
    content: str = ""
    attachments: list[FileRef] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict, description="原始事件（脱敏后）")

    @field_validator("channel", "chat_id", "sender")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("channel/chat_id/sender 不能为空")
        return v


class OutboxMessage(BaseModel):
    """出站消息（内核 → 渠道，§5.4 逐字段对齐）。

    ``attachments`` 承载本轮模型产出的文件（本地绝对路径），渠道按自身
    协议发送：企微走 ``upload_media + reply_media``（图片/文件/已有音频）。
    """

    model_config = ConfigDict(extra="forbid")

    chat_id: str
    content: str
    reply_to: str | None = None
    attachments: list[FileRef] = Field(default_factory=list)


# ------------------------------------------------------------------ 插件声明
class SetupField(BaseModel):
    """渠道凭据表单字段（ChannelSetupSpec 元素，控制台表单自动生成用）。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    label: str
    type: str = "string"  # string / secret / number / boolean
    required: bool = False
    placeholder: str | None = None
    help: str | None = None
    advanced: bool = Field(
        default=False,
        description="高级/开发者配置：用户端控制台表单不展示（仅运维/接口使用）",
    )

    @field_validator("type")
    @classmethod
    def _known_type(cls, v: str) -> str:
        if v not in ("string", "secret", "number", "boolean"):
            raise ValueError(f"未知表单字段类型: {v!r}")
        return v


class ChannelSetupSpec(BaseModel):
    """渠道配置声明（§5.1：声明凭据字段 → 控制台表单自动生成，抄 nanobot）。"""

    model_config = ConfigDict(extra="forbid")

    fields: list[SetupField] = Field(default_factory=list)
    notes: str | None = None


class ChannelPlugin(BaseModel):
    """渠道插件声明（manifest.py 的 PLUGIN 常量即本结构，§5.1）。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    display_name: str
    runtime: str = Field(description="运行类：'cangqing_product.runtime.channels.feishu.runtime:FeishuChannel' 形态")
    setup: ChannelSetupSpec = Field(default_factory=ChannelSetupSpec)
    dependencies: tuple[str, ...] = Field(default_factory=tuple, description="镜像构建期安装的 pip 依赖")
    #: 连接器实现（扫码/设备码流程）；None = 只能手工配置凭据
    connect: str | None = Field(default=None, description="连接器类：'module.path:Class' 形态")
    connect_kind: Literal["qr", "credentials"] = "credentials"
    official_url: str | None = None

    @field_validator("runtime")
    @classmethod
    def _runtime_shape(cls, v: str) -> str:
        if ":" not in v or "/" in v or " " in v:
            raise ValueError(f"runtime 须为 'module.path:ClassName' 形态，收到: {v!r}")
        return v

    @field_validator("connect")
    @classmethod
    def _connect_shape(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if ":" not in v or "/" in v or " " in v:
            raise ValueError(f"connect 须为 'module.path:ClassName' 形态，收到: {v!r}")
        return v


# ------------------------------------------------------------------ 策略
class ChannelPolicy(BaseModel):
    """基类统一配置的渠道策略（§5.4：群聊策略、@配对、allowFrom 白名单）。

    M1 实现 allowFrom 白名单（发件人不在名单 → 拒收，ChannelRejected）；
    群聊策略/@配对为飞书/企微（M2）的配置位，先留字段。
    """

    model_config = ConfigDict(extra="forbid")

    allow_from: list[str] | None = Field(
        default=None, description="发件人白名单；None = 不限制"
    )
    group_policy: str = Field(default="ignore", description="群聊策略：ignore / mention / all（M2 生效）")

    def allows_sender(self, sender: str) -> bool:
        if self.allow_from is None:
            return True
        return sender in self.allow_from


class ChannelRejected(Exception):
    """渠道层拒收（allowFrom 白名单不通过等）。不属于权限拦截（§2.4），
    不产生 permission_denied 留痕事件。"""


# ------------------------------------------------------------------ inbox
@runtime_checkable
class KernelInbox(Protocol):
    """kernel inbox 协议：信封 → 内核执行（留痕在 inbox 实现内统一产生）。

    M1 实现见 :class:`cangqing_product.runtime.channels.inbox.RunnerInbox`（进程内直连
    KernelRunner）；M2 拆容器后换 HTTP 客户端实现，本协议不变。
    """

    async def __call__(
        self,
        employee_id: str,
        envelope: ChannelEnvelope,
        *,
        session_id: str | None = None,
        stream: Any | None = None,
    ) -> Any:
        """执行一轮对话，返回内核执行结果（RunResult）。

        ``stream``：渠道提供的流式 sink（可选）。inbox 把它接到模型 delta
        观测上；None = 渠道不支持流式，一次性发送。Return 的 result 上
        可带 ``attachments``（本轮产出文件），由渠道出站发送。
        """
        ...


# ------------------------------------------------------------------ 基类
@dataclass
class BaseChannel(ABC):
    """渠道基类（§5.1 渠道契约）：in/out 收口，子类只实现平台协议差异。

    子类职责（全部平台侧）：
    - ``start`` / ``stop``：建立长连接 / 注册回调 / 优雅停止；
    - ``send``：平台出站协议实现（发消息到 chat）；
    - 平台事件 → 调 ``self.deliver_text(...)`` / ``self.deliver(envelope)``。

    子类**不得**：写 AuditEvent、做权限判断、直连 kernel（一律经 inbox）。
    """

    name: str
    inbox: KernelInbox
    policy: ChannelPolicy = field(default_factory=ChannelPolicy)

    # ------------------------------------------------------------ 生命周期
    async def start(self) -> None:  # pragma: no cover - Web 渠道为空实现
        """建立长连接/注册回调（Web 渠道无外部连接，空实现）。"""

    async def stop(self) -> None:  # pragma: no cover - Web 渠道为空实现
        """停止渠道（断开连接/反注册回调）。"""

    @abstractmethod
    async def send(self, out: OutboxMessage) -> None:
        """平台出站协议：把 OutboxMessage 发到 chat（留痕已由 inbox 完成）。"""

    # ------------------------------------------------------------ 流式输出
    def open_stream(self, envelope: ChannelEnvelope) -> Any | None:
        """开启本轮流式输出（可选）；默认 None = 一次性发送。

        返回对象需实现（duck-typed）::

            await obj.turn()            # 新一轮模型调用，重置增量缓冲
            await obj.push(delta)       # 模型增量文本
            await obj.finish(final_text) -> bool  # 收尾；True = 最终文本已发

        ``finish`` 返回 True 时基类不再调用 ``send`` 重发最终文本，避免重复。
        """
        return None

    # --------------------------------------------------------------- in/out
    async def deliver_text(
        self,
        employee_id: str,
        chat_id: str,
        sender: str,
        text: str,
        *,
        session_id: str | None = None,
        raw: dict[str, Any] | None = None,
    ) -> Any:
        """便捷入口：文本消息 → 信封 → 路由（Web/长连接轮询共用）。"""
        envelope = ChannelEnvelope(
            channel=self.name, chat_id=chat_id, sender=sender,
            msg_type="text", content=text, raw=raw or {},
        )
        return await self.deliver(envelope, employee_id, session_id=session_id)

    async def deliver(
        self,
        envelope: ChannelEnvelope,
        employee_id: str,
        *,
        session_id: str | None = None,
    ) -> Any:
        """入站收口：校验信封 → allowFrom 白名单 → kernel inbox → 出站发送。

        message_in / message_out 留痕由 inbox（KernelRunner）各产生一次；
        本方法随后把 final_text 包成 OutboxMessage 走 ``send`` 出站。
        渠道支持流式时（``open_stream`` 非 None），模型增量边生成边推送，
        收尾成功则不再重发最终文本（避免重复）；失败回退一次性发送。
        """
        if envelope.channel != self.name:
            raise ValueError(
                f"信封渠道不匹配: envelope.channel={envelope.channel!r} != {self.name!r}"
            )
        if not self.policy.allows_sender(envelope.sender):
            raise ChannelRejected(
                f"allowFrom 白名单拒收: sender={envelope.sender!r} channel={self.name!r}"
            )
        stream = self.open_stream(envelope)
        try:
            result = await self.inbox(
                employee_id, envelope, session_id=session_id, stream=stream
            )
        except BaseException:
            if stream is not None:
                try:
                    await stream.finish(None)
                except Exception:  # noqa: BLE001 - 收尾失败不掩盖原始异常
                    logger.warning("流式收尾失败（原始异常继续上抛）", exc_info=True)
            raise

        final_text = getattr(result, "final_text", None)
        attachments = list(getattr(result, "attachments", None) or [])
        streamed = False
        if stream is not None:
            try:
                streamed = bool(await stream.finish(final_text))
            except Exception:  # noqa: BLE001 - 流式收尾失败回退一次性发送
                logger.warning("流式收尾失败，回退一次性发送", exc_info=True)
        if final_text is not None and not streamed:
            out = OutboxMessage(
                chat_id=envelope.chat_id, content=final_text,
                reply_to=envelope.sender, attachments=attachments,
            )
            await self.send(out)
        elif attachments:
            # 文本已经流式发出：附件单独补发，不重复整段正文。
            out = OutboxMessage(
                chat_id=envelope.chat_id, content="",
                reply_to=envelope.sender, attachments=attachments,
            )
            await self.send(out)
        return result
