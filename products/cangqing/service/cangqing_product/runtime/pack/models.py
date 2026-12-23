"""场景包 v1 格式（§2.1 对外资产契约，两线共用）。

冻结依据：《server版开发设计文档》v1.0 §2.1（M0 接口冻结清单）。

校验规则（文档 §2.1 原文）：
1. ``pack.id + version`` 全局唯一 —— 由 :class:`cangqing_product.runtime.pack.registry.PackRegistry`
   保证（M0 进程内台账；M1 落 pack_instance 表，§7）。
2. 未知字段拒绝导入（防止用新包腐蚀旧实例）—— 所有模型 ``extra="forbid"``。
3. ``ontology`` 字段缺失 = 未声明，不等于 false —— 三态语义：
   - 缺失 → ``None``（未声明，无本体环境照常导入）
   - 显式 ``false`` → ``False``（显式关闭，与缺失严格区分）
   - 对象 → :class:`OntologySuggestion`（只有"建议"语义）
"""

from __future__ import annotations

from typing import Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

#: 适用档位（§2.1 tiers: [agent, matrix]；三档终态见规划）
Tier = Literal["agent", "matrix", "platform"]

#: 模型偏好（§2.1 model_preference: cloud | local；
#: 细化声明语法【待定：云端/内网模型路由规则】，§2.1 / §11）
ModelPreference = Literal["cloud", "local"]

_SEMVER = (
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
_PACK_ID = r"^[a-z][a-z0-9_-]*$"


class PackModel(BaseModel):
    """场景包模型基类：未知字段拒绝导入（§2.1 校验规则 2）。"""

    model_config = ConfigDict(extra="forbid")


class PackIdentity(PackModel):
    """``pack:`` 块 —— 包身份与上架凭证。"""

    id: str = Field(pattern=_PACK_ID, description="包 id，如 contract-reviewer")
    version: str = Field(pattern=_SEMVER, description="semver 版本")
    industry: str = Field(description="行业标签，中台工厂检索用（M5）")
    tiers: list[Tier] = Field(min_length=1, description="适用档位")
    factory_test: str = Field(description="出厂实测凭证路径（无实测不上架）")


class Persona(PackModel):
    """``persona:`` 块 —— 人设定义。"""

    name: str
    system_prompt_file: str
    taboos: list[str] = Field(default_factory=list)


class KnowledgeSpec(PackModel):
    """``knowledge:`` 块 —— 知识三层的前两层。"""

    onboarding: str = Field(description="上岗知识 → 编译进提示词/技能")
    library: str = Field(description="资料库 → 灌入 Qdrant")


class Skill(PackModel):
    """``skills:[]`` 元素 —— official 技能（与员工 learned 物理隔离）。"""

    id: str
    instruction_file: str


class ConnectorDecl(PackModel):
    """``tools.connectors:[]`` 元素 —— 连接器声明（配置化空间：每客户环境不同）。

    注：``type`` / ``mode`` 词表文档仅示例 ``mcp`` / ``read-only``（§2.1、§4），
    v1 不锁死取值，M2 首个连接器落地时定稿。
    """

    type: str
    server: str
    mode: str = "read-only"


class ToolsSpec(PackModel):
    """``tools:`` 块 —— 最小工具集声明。"""

    allowed: list[str] = Field(default_factory=list, description="工具白名单，如 kb.search")
    connectors: list[ConnectorDecl] = Field(default_factory=list)
    model_preference: ModelPreference


class HandoffContract(PackModel):
    """``handoff:`` 块 —— 交接契约（一档留空，矩阵导入即用，§2.1 / M3）。

    accepts / emits 为 Pydantic 模型引用列表（M3 固定 schema 校验）。
    """

    accepts: list[str] = Field(default_factory=list)
    emits: list[str] = Field(default_factory=list)


class OntologySuggestion(PackModel):
    """``ontology:`` 对象形态 —— 本体依赖建议（只有"建议"语义）。

    v1 仅承载建议语义；内部字段词表【待定】（文档 §2.1 仅示例 ``optional``）。
    """

    entities: list[str] = Field(
        default_factory=list, description="建议依赖的实体类型（如 customer）"
    )


#: ontology 三态：未声明(None) / 显式关闭(False) / 建议(OntologySuggestion)
OntologyDecl = Union[OntologySuggestion, Literal[False]]


class ScenarioPack(PackModel):
    """场景包 v1 顶层模型（对应 §2.1 YAML 全量字段）。"""

    pack: PackIdentity
    persona: Persona
    knowledge: KnowledgeSpec
    skills: list[Skill] = Field(min_length=1, description="official 技能，至少 1 个")
    tools: ToolsSpec
    ontology: OntologyDecl | None = None
    handoff: HandoffContract = Field(default_factory=HandoffContract)

    @property
    def unique_key(self) -> tuple[str, str]:
        """全局唯一键（§2.1 校验规则 1）。"""
        return (self.pack.id, self.pack.version)

    @property
    def ontology_declared(self) -> bool:
        """是否声明了本体建议（缺失=None 与 显式=False 均为未声明）。"""
        return isinstance(self.ontology, OntologySuggestion)
