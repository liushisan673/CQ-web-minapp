"""web 渠道插件声明（§5.1 manifest 模式：PLUGIN 常量即插件注册单元）。"""

from __future__ import annotations

from cangqing_product.runtime.channels.base import ChannelPlugin, ChannelSetupSpec, SetupField

PLUGIN = ChannelPlugin(
    name="web",
    display_name="控制台对话端",
    runtime="cangqing_product.runtime.channels.web.runtime:WebChannel",
    setup=ChannelSetupSpec(
        fields=[
            SetupField(
                name="allow_from",
                label="发件人白名单（逗号分隔，留空不限制）",
                type="string",
                required=False,
                placeholder="如 u-001,u-002；留空=所有人可用",
                help="web 渠道无平台凭据；此字段控制哪些内部用户可对话（基类统一执行）",
            )
        ],
        notes="内置渠道：控制台 Web 对话端，随镜像交付，无外部依赖（M1 内测用）",
    ),
    dependencies=(),  # 无 pip 依赖（§5.1 dependencies：镜像构建期安装）
)
