"""钉钉渠道 manifest：Client ID + Client Secret（Stream 模式）。"""

from cangqing_product.runtime.channels.base import ChannelPlugin, ChannelSetupSpec, SetupField

SETUP = ChannelSetupSpec(
    fields=[
        SetupField(name="client_id", label="Client ID", type="string"),
        SetupField(name="client_secret", label="Client Secret", type="secret"),
        SetupField(name="allow_from", label="允许用户（可空，逗号分隔）", type="string"),
    ],
    notes="钉钉使用 Client ID + Client Secret；保存后由渠道运行时建立 Stream 连接。",
)

PLUGIN = ChannelPlugin(
    name="dingtalk",
    display_name="钉钉",
    runtime="cangqing_product.runtime.channels.dingtalk.runtime:DingTalkChannel",
    connect_kind="credentials",
    setup=SETUP,
    dependencies=("dingtalk-stream>=0.24.0,<1.0.0",),
    official_url="https://open.dingtalk.com/",
)
