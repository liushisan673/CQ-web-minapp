"""企业微信渠道 manifest：Bot ID + Secret（WebSocket 长连接）。"""

from cangqing_product.runtime.channels.base import ChannelPlugin, ChannelSetupSpec, SetupField

SETUP = ChannelSetupSpec(
    fields=[
        SetupField(
            name="bot_id",
            label="Bot ID（智能机器人，不是 AgentId）",
            type="string",
            placeholder="aibg_...",
            help="企业微信后台 → 应用管理 → 智能机器人 → 长连接模式；AgentId（如 1000002）不是 Bot ID",
        ),
        SetupField(name="secret", label="Secret", type="secret"),
        SetupField(
            name="bot_name",
            label="机器人名称（群聊 @ 识别用，可空）",
            type="string",
            placeholder="例如：合同审查员",
            help="群聊策略为 mention 时，用机器人名称判断是否被 @",
        ),
        SetupField(
            name="group_policy",
            label="群聊策略（ignore / mention / all）",
            type="string",
            placeholder="ignore",
            help="ignore=不响应群聊；mention=仅 @ 机器人时响应；all=群聊全部响应",
        ),
        SetupField(
            name="project_id",
            label="项目工作区（可空）",
            type="string",
            placeholder="留空 = 纯对话，不产出文件",
            help="绑定到某个项目后，技能/办公文件工具可用，模型产出的图片/文件会直接发回企微",
        ),
        SetupField(name="allow_from", label="允许用户（可空，逗号分隔）", type="string"),
        SetupField(name="welcome_message", label="欢迎语", type="string"),
    ],
    notes="企业微信使用智能机器人的 Bot ID 和 Secret；自建应用的 AgentId 不适用于这里。",
)

PLUGIN = ChannelPlugin(
    name="wecom",
    display_name="企业微信",
    runtime="cangqing_product.runtime.channels.wecom.runtime:WecomChannel",
    connect_kind="credentials",
    setup=SETUP,
    dependencies=("wecom-aibot-sdk-python>=0.1.7,<0.2.0",),
    official_url="https://developer.work.weixin.qq.com/",
)
