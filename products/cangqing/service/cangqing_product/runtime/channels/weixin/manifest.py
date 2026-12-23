"""微信（个人号）渠道 manifest：扫码 + 验证码连接，参照 nanobot 的 iLink 协议。"""

from cangqing_product.runtime.channels.base import ChannelPlugin, ChannelSetupSpec, SetupField

SETUP = ChannelSetupSpec(
    fields=[
        # 微信个人号用户端只需扫码登录；以下均为协议默认/高级项，不在用户端表单展示。
        SetupField(
            name="allow_from", label="允许用户（可空，逗号分隔）", type="string",
            advanced=True,
        ),
        SetupField(
            name="send_progress", label="发送进度", type="boolean", advanced=True,
        ),
        SetupField(
            name="streaming", label="流式回复", type="boolean", advanced=True,
        ),
        SetupField(
            name="base_url", label="API 地址", type="string",
            placeholder="https://ilinkai.weixin.qq.com", advanced=True,
        ),
        SetupField(
            name="cdn_base_url", label="CDN 地址", type="string", advanced=True,
        ),
    ],
    notes="微信使用扫码登录即可，API/CDN 地址为官方默认，无需手工填写参数。",
)

PLUGIN = ChannelPlugin(
    name="weixin",
    display_name="微信",
    runtime="cangqing_product.runtime.channels.weixin.runtime:WeixinChannel",
    connect="cangqing_product.runtime.channels.weixin.connect:WeixinConnect",
    connect_kind="qr",
    setup=SETUP,
    dependencies=("httpx",),
    official_url="https://weixin.qq.com/",
)
