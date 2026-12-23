"""web 渠道运行时：控制台对话端（BaseChannel 子类，只实现平台差异）。

职责边界（§5.1 红线）：
- 本类**不碰留痕**（message_in/out 由 inbox 的 KernelRunner 统一产生）、
  **不碰权限**（ACL 出口过滤在 runner 工具装配处执行）；
- 平台协议 = "同步请求-响应"：控制台 POST → deliver_text → RunResult；
  ``send`` 仅把出站消息记入内存列表（控制台从执行结果读取 final_text，
  无推送通道）；
- allowFrom 白名单从 channel_config 凭据字段 ``allow_from`` 读取
  （逗号分隔），由基类统一执行（§5.4：白名单在基类统一配置）。
"""

from __future__ import annotations

from typing import Any

from cangqing_product.runtime.channels.base import BaseChannel, ChannelPolicy, OutboxMessage


class WebChannel(BaseChannel):
    """控制台对话端渠道（内置，M1）。

    :param inbox: kernel inbox（RunnerInbox 或 M2 的 HTTP 客户端实现）。
    :param credentials: channel_config 解密后的凭据（含 allow_from）。
    """

    def __init__(
        self,
        inbox: Any,
        credentials: dict[str, Any] | None = None,
    ) -> None:
        policy = ChannelPolicy()
        creds = credentials or {}
        raw_allow = str(creds.get("allow_from", "") or "").strip()
        if raw_allow:
            allow = [s.strip() for s in raw_allow.split(",") if s.strip()]
            if allow:
                policy = ChannelPolicy(allow_from=allow)
        super().__init__(name="web", inbox=inbox, policy=policy)
        #: 出站消息台账（控制台/自测可查；RunResult.final_text 同步承载）
        self.sent: list[OutboxMessage] = []

    async def start(self) -> None:
        """Web 渠道无长连接/回调注册，空实现。"""

    async def stop(self) -> None:
        """Web 渠道无外部资源，空实现。"""

    async def send(self, out: OutboxMessage) -> None:
        """出站：记入内存台账（控制台同步请求-响应模型，无推送）。"""
        self.sent.append(out)

    # ------------------------------------------------------------- 控制台入口
    async def console_chat(
        self,
        employee_id: str,
        chat_id: str,
        user_id: str,
        text: str,
        *,
        session_id: str | None = None,
        reasoning_effort: str | None = None,
    ) -> Any:
        """控制台一轮对话入口（HTTP 层薄封装）。"""
        from cangqing_product.runtime.kernel.llm.reasoning import reset_reasoning_effort, set_reasoning_effort

        token = set_reasoning_effort(reasoning_effort)
        try:
            return await self.deliver_text(
                employee_id, chat_id, user_id, text,
                session_id=session_id,
                raw={"origin": "console"},
            )
        finally:
            reset_reasoning_effort(token)
