"""License claims 模型（§2.5，离线签名，M0 冻结）。

字段与文档 §2.5 JSON 逐字对齐。license 是声明不是代码（§1.2）：
内核读 claims 验签放行；能力与密钥纠缠见 §6（Ed25519 验签 + 派生密钥
解密高档功能配置包，实现放 M2，投入上限一周）。

license 过期 ≠ 服务停摆：进入只读宽限期，控制台告警，留痕不中断
（宽限逻辑 M2，不在本模型）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

#: 档位 SKU（§2.5 sku: agent | matrix | platform）
SKU = Literal["agent", "matrix", "platform"]


class LicenseModules(BaseModel):
    """模块开关（§2.5 modules）。v1 冻结三个键；新模块键走版本化评审。"""

    model_config = ConfigDict(extra="forbid")

    matrix: bool = False
    factory: bool = False
    governance: bool = False


class LicenseQuota(BaseModel):
    """配额（§2.5 quota）。0 = 不限（如 monthly_tokens）。"""

    model_config = ConfigDict(extra="forbid")

    monthly_tokens: int = Field(default=0, ge=0)
    max_employees: int = Field(default=1, ge=1)


class LicenseClaims(BaseModel):
    """license 声明主体（Ed25519 签名文件的载荷部分，§2.5）。"""

    model_config = ConfigDict(extra="forbid")

    sku: SKU
    seats: int = Field(ge=1, description="员工位（一档 license 锁 1，§7 employee 表）")
    modules: LicenseModules = Field(default_factory=LicenseModules)
    quota: LicenseQuota = Field(default_factory=LicenseQuota)
    issued_at: datetime
    expires_at: datetime
    customer_id: str

    @model_validator(mode="after")
    def _expires_after_issued(self) -> "LicenseClaims":
        if self.expires_at <= self.issued_at:
            raise ValueError("expires_at 必须晚于 issued_at")
        return self

    @property
    def is_expired(self) -> bool:
        """是否已过期（过期≠停摆：只读宽限期，§2.5）。"""
        return datetime.now(self.expires_at.tzinfo) >= self.expires_at
