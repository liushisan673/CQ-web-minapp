"""渠道插件注册表（§5.1/§5.2，任务 4）—— discover_plugins() 启动扫描。

载入流程（§5.2 启动时序）::

    内核启动 → license 验签 → discover_plugins()（扫描 cangqing_product.runtime.channels.*
    下含 manifest.py 的目录） → 读控制台渠道配置（enabled + 凭据，DB）
    → 仅实例化 enabled 的渠道 → channel.start()

设计（与 nanobot manifest 模式一致）：
- 渠道插件 = 仓库内 Python 包 + manifest.py，**不是**商店、不是运行期
  动态安装——所有渠道随镜像交付（私有化内网无在线 pip 场景）；
- 配置面分离：插件清单 = 扫描代码；启用状态 + 凭据 = 控制台（DB），
    加新渠道 = 发新镜像，开渠道 = 控制台开关，两者互不绑架；
- **entry_points 预留**：``_entry_point_plugins()`` 的代码位保留（合并
  ``importlib.metadata`` 入口组），v1 不开放（``ENABLE_ENTRY_POINTS=False``）。
  将来服务商生态需要第三方渠道时，开一个 entry group 即可——
  属架构扩展不属重构（§5.2 原文）。
"""

from __future__ import annotations

import importlib
import logging
import pkgutil

from cangqing_product.runtime.channels.base import ChannelPlugin

logger = logging.getLogger("cangqing_product.runtime.channels")

#: 扫描根包
_CHANNEL_ROOT_PACKAGE = "cangqing_product.runtime.channels"

#: entry_points 入口组名（v1 不开放，仅预留代码位，§5.2）
ENTRY_GROUP = "cangqing_product.runtime.channels"

#: entry_points 总开关：v1 = False（仓库内 manifest 扫描为唯一来源）
ENABLE_ENTRY_POINTS = False


class ChannelConflict(Exception):
    """插件名冲突（manifest 扫描与 entry_points 撞名时拒绝启动）。"""


def _scan_builtin() -> dict[str, ChannelPlugin]:
    """扫描 ``cangqing_product.runtime.channels.*`` 下含 manifest.py 的子包（随镜像交付）。"""
    import cangqing_product.runtime.channels as root_pkg

    found: dict[str, ChannelPlugin] = {}
    for mod_info in pkgutil.iter_modules(root_pkg.__path__):
        if not mod_info.ispkg:
            continue  # base/registry/config 等模块不是渠道插件
        manifest_mod = f"{_CHANNEL_ROOT_PACKAGE}.{mod_info.name}.manifest"
        try:
            module = importlib.import_module(manifest_mod)
        except ImportError as e:
            logger.warning("渠道子包缺 manifest 或导入失败，跳过: %s (%s)", mod_info.name, e)
            continue
        plugin = getattr(module, "PLUGIN", None)
        if not isinstance(plugin, ChannelPlugin):
            logger.warning("manifest.PLUGIN 缺失或类型不符，跳过: %s", manifest_mod)
            continue
        if plugin.name in found:
            raise ChannelConflict(
                f"渠道插件名冲突: {plugin.name!r}（{mod_info.name} 与已有插件撞名）"
            )
        found[plugin.name] = plugin
    return found


def _entry_point_plugins() -> dict[str, ChannelPlugin]:  # pragma: no cover - v1 不开放
    """entry_points 合并位（§5.2 预留，v1 不开放）。

    将来开放第三方渠道：置 ``ENABLE_ENTRY_POINTS = True`` 并发布 entry
    group ``cangqing_product.runtime.channels``；实现方在 pyproject 声明::

        [project.entry-points."cangqing_product.runtime.channels"]
        feishu = "cangqing_ext_feishu:PLUGIN"
    """
    found: dict[str, ChannelPlugin] = {}
    import importlib.metadata as im

    for ep in im.entry_points(group=ENTRY_GROUP):
        try:
            obj = ep.load()
        except Exception as e:  # noqa: BLE001 - 第三方插件坏包不拖垮启动
            logger.warning("entry point 加载失败，跳过: %s (%s)", ep.name, e)
            continue
        plugin = obj.PLUGIN if hasattr(obj, "PLUGIN") else obj
        if not isinstance(plugin, ChannelPlugin):
            logger.warning("entry point 声明类型不符，跳过: %s", ep.name)
            continue
        if plugin.name != ep.name:
            logger.warning(
                "entry point 名与 PLUGIN.name 不一致: %s != %s，以 PLUGIN.name 为准",
                ep.name, plugin.name,
            )
        found[plugin.name] = plugin
    return found


def discover_plugins() -> dict[str, ChannelPlugin]:
    """发现全部渠道插件（启动时序 §5.2 的第 3 步）。

    :return: name → ChannelPlugin（仅注册在案；是否实例化由
        channel_config.enabled 决定，见 :mod:`cangqing_product.runtime.channels.config`）。
    """
    plugins = _scan_builtin()
    if ENABLE_ENTRY_POINTS:  # pragma: no cover - v1 不开放
        for name, plugin in _entry_point_plugins().items():
            if name in plugins:
                raise ChannelConflict(
                    f"entry point 渠道与内置渠道撞名: {name!r}（内置优先，拒绝启动）"
                )
            plugins[name] = plugin
    return plugins


def load_runtime(runtime: str) -> type:
    """按 ``module.path:ClassName`` 载入渠道运行类（实例化由调用方做）。"""
    module_path, _, class_name = runtime.partition(":")
    if not module_path or not class_name:
        raise ValueError(f"runtime 形态错误: {runtime!r}（须 'module.path:ClassName'）")
    module = importlib.import_module(module_path)
    cls = getattr(module, class_name, None)
    if cls is None or not isinstance(cls, type):
        raise ValueError(f"runtime 类不存在: {runtime!r}")
    return cls
