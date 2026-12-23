"""飞书 / Lark 渠道 manifest：设备码扫码授权。"""

from cangqing_product.runtime.channels.base import ChannelPlugin, ChannelSetupSpec, SetupField

SETUP = ChannelSetupSpec(
    fields=[
        SetupField(name="app_id", label="App ID", type="string"),
        SetupField(name="app_secret", label="App Secret", type="secret"),
        SetupField(name="domain", label="域名（feishu/lark）", type="string", placeholder="feishu"),
        SetupField(name="allow_from", label="允许用户（可空，逗号分隔）", type="string"),
    ],
    notes="飞书使用设备码扫码授权；授权成功后 app_id/app_secret 自动加密保存。",
)

PLUGIN = ChannelPlugin(
    name="feishu",
    display_name="飞书",
    runtime="cangqing_product.runtime.channels.feishu.runtime:FeishuChannel",
    connect="cangqing_product.runtime.channels.feishu.connect:FeishuConnect",
    connect_kind="qr",
    setup=SETUP,
    dependencies=("lark-oapi>=1.5.0,<2.0.0",),
    official_url="https://open.feishu.cn/app",
)
