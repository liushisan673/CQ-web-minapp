"""channels —— 渠道插件（§5，manifest 模式）。

M1：内置 Web 渠道（无外部依赖、内测用）；M2 上飞书（长连接）+企微。
渠道实现不碰留痕、不碰权限（BaseChannel 收口，§5.1 红线）。

载入流程（§5.2）：discover_plugins() 扫描 manifest → channel_config
读 enabled + 凭据（DB 加密字段）→ 仅实例化 enabled 渠道 → start()。
"""
from cangqing_product.runtime.channels.accounts import ChannelAccountStore
from cangqing_product.runtime.channels.base import (
    BaseChannel,
    ChannelEnvelope,
    ChannelPlugin,
    ChannelPolicy,
    ChannelRejected,
    ChannelSetupSpec,
    FileRef,
    KernelInbox,
    OutboxMessage,
    SetupField,
)
from cangqing_product.runtime.channels.config import (
    ChannelConfigState,
    ChannelConfigStore,
    CredentialCipher,
    CredentialDecryptError,
)
from cangqing_product.runtime.channels.inbox import RunnerInbox
from cangqing_product.runtime.channels.registry import (
    ChannelConflict,
    discover_plugins,
    load_runtime,
)

__all__ = [
    "BaseChannel",
    "ChannelEnvelope",
    "ChannelPlugin",
    "ChannelPolicy",
    "ChannelRejected",
    "ChannelSetupSpec",
    "SetupField",
    "FileRef",
    "KernelInbox",
    "OutboxMessage",
    "ChannelConfigState",
    "ChannelConfigStore",
    "ChannelAccountStore",
    "CredentialCipher",
    "CredentialDecryptError",
    "RunnerInbox",
    "ChannelConflict",
    "discover_plugins",
    "load_runtime",
]
