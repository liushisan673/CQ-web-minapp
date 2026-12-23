"""权限模型（§2.4，架构红线，M0 冻结）——数据出口执行。

执行点唯一：数据出口。员工无权的数据不进 LLM 上下文，而不是
"提示词里让它别说"（不可被提示注入绕过）。拦截即留痕
（event_type=permission_denied）。

一档交付：员工绑定工具的粗粒度 ACL + 至少一个连接器的行级过滤试点
（过滤执行器 M2 实现，本模块只冻结数据结构）。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

#: 生效语义（§2.4 effect: allow | deny）
Effect = Literal["allow", "deny"]


class FilterExpr(BaseModel):
    """行级过滤表达式（§2.4 rows 字段，如 ``region == '西北'``）。

    **语法未冻结【待定】**：文档仅给示例，未定义 DSL。此处为 v1 候选
    最小语法（field / op / value 单条件，值侧 JSON 可序列化），
    M2 连接器行级过滤试点时定稿；组合（and/or）暂不引入。
    """

    model_config = ConfigDict(extra="forbid")

    field: str = Field(description="行级字段名，如 region")
    op: Literal["eq", "ne", "in", "gt", "ge", "lt", "le", "contains"] = "eq"
    value: Any = None


class PermissionACL(BaseModel):
    """权限条目（§2.4，permission_acl 表即本结构，一档即建）。

    语义（文档原文）：
    - ``subject``：user_id / role / employee_id
    - ``resource``：connector.tool / kb.collection / entity_type
    - ``fields``：``None`` = 全量，``[]`` = 拒绝（二者必须严格区分，
      不可互相归一）
    - ``rows``：行级过滤（None = 不过滤）
    """

    model_config = ConfigDict(extra="forbid")

    subject: str
    resource: str
    rows: FilterExpr | None = None
    fields: list[str] | None = None
    effect: Effect

    @property
    def field_access(self) -> Literal["all", "deny", "whitelist"]:
        """字段语义速查：None=全量 / []=拒绝 / 白名单。"""
        if self.fields is None:
            return "all"
        if self.fields == []:
            return "deny"
        return "whitelist"
