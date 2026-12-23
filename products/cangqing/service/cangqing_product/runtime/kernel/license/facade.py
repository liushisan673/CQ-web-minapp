"""License 门面（§2.5）—— 读取 claims + 验签接口位。

M1 交付形态：
- **开发用本地声明式 license**：JSON 文件直接承载 claims（无签名），
  默认 ``cangqing/kernel/license/dev_license.json``（sku=agent, seats=1）；
  本机可用 ``CQ_DEV_LICENSE_FILE`` 指向 runtime 下的声明式 JSON 覆盖档位/员工位；
- **Ed25519 实际验签留 M2**（M0 冻结的 :class:`LicenseVerifier` 协议注入，
  当前未注入即视开发声明态，claims 原文记入 license_record 表，verified_at=NULL）；
- 门面方法：``max_employees`` / ``module_enabled`` / ``sku`` /
  ``current_claims``（内核各处软开关判定唯一入口，§1.2 license 轴）。

license 过期 ≠ 服务停摆（§2.5）：``status()`` 返回 expired 标记与宽限
提示，不抛异常；宽限期只读降级逻辑 M2 交付。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from cangqing_product.runtime.kernel.license.models import LicenseClaims
from cangqing_product.runtime.kernel.license.verifier import Ed25519LicenseVerifier
from cangqing_product.runtime.storage.db import Database

#: 开发用声明式 license 默认路径
DEV_LICENSE_PATH = Path(__file__).parent / "dev_license.json"


class LicenseNotLoaded(Exception):
    """未装载任何 license（claims 不可用）。"""


class LicenseFacade:
    """claims 读取 + 验签注入的门面（内核软开关判定唯一入口）。"""

    def __init__(
        self,
        claims: LicenseClaims | None = None,
        verifier: Any | None = None,
        source: str = "in-memory",
    ) -> None:
        self._claims = claims
        self._verifier = verifier  # LicenseVerifier 协议（M0 冻结位，M2 实装）
        self.source = source

    # ------------------------------------------------------------------ load
    @classmethod
    def load_dev(cls, path: str | Path = DEV_LICENSE_PATH) -> "LicenseFacade":
        """开发用：本地声明式 JSON license（无签名，宽限语义 M2）。"""
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"开发 license 不存在: {p}")
        data = json.loads(p.read_text(encoding="utf-8"))
        return cls(claims=LicenseClaims.model_validate(data), source=f"dev:{p.name}")

    @classmethod
    def load_configured(
        cls,
        license_path: str | Path | None = None,
        public_key: str | Path | None = None,
    ) -> "LicenseFacade":
        """生产/测试装载入口：

        - 设 ``CQ_LICENSE_FILE``（或显式 license_path）→ Ed25519 验签；
        - 否则若设 ``CQ_DEV_LICENSE_FILE`` → 读取本机声明式 JSON（仅开发/自测，
          用于本机档位/员工位配置，不影响仓库内置默认值）；
        - 都未设 → 仓库内置开发 license（保持 M1 本地体验）。
        """
        path = license_path or os.environ.get("CQ_LICENSE_FILE", "").strip() or None
        if not path:
            dev_path = os.environ.get("CQ_DEV_LICENSE_FILE", "").strip()
            return cls.load_dev(dev_path) if dev_path else cls.load_dev()
        key = public_key or os.environ.get("CQ_LICENSE_PUBLIC_KEY", "").strip() or None
        facade = cls(verifier=Ed25519LicenseVerifier(key))
        facade.load_signed(Path(path).read_bytes())
        return facade

    def load_signed(self, signed_license: bytes) -> LicenseClaims:
        """生产路径：注入 LicenseVerifier 验签（M2 实装 Ed25519）。"""
        if self._verifier is None:
            raise NotImplementedError(
                "Ed25519 实际验签为 M2 交付内容（§9）；当前未注入 verifier，"
                "开发期请使用 load_dev()"
            )
        claims = self._verifier.verify(signed_license)
        self._claims = claims
        self.source = "signed"
        return claims

    def record(self, db: Database) -> int:
        """claims 原文记入 license_record（§7：verified_at 仅验签通过才填）。"""
        claims = self.current_claims()
        verified = "signed" == self.source
        from datetime import datetime, timezone

        cur = db.execute(
            "INSERT INTO license_record (claims, verified_at) VALUES (?,?)",
            (
                claims.model_dump_json(),
                datetime.now(timezone.utc).isoformat() if verified else None,
            ),
        )
        return cur.lastrowid if cur is not None else -1

    # ---------------------------------------------------------------- checks
    def current_claims(self) -> LicenseClaims:
        if self._claims is None:
            raise LicenseNotLoaded("未装载 license（先 load_dev 或 load_signed）")
        return self._claims

    def sku(self) -> str:
        return self.current_claims().sku

    def max_employees(self) -> int:
        """员工位上限（quota.max_employees 与 seats 取小，一档=1）。"""
        c = self.current_claims()
        return max(1, min(c.quota.max_employees, c.seats))

    def module_enabled(self, module: str) -> bool:
        """模块软开关（matrix/factory/governance，§2.5 modules）。"""
        modules = self.current_claims().modules.model_dump()
        if module not in modules:
            return False
        return bool(modules[module])

    def status(self) -> dict[str, Any]:
        """license 状态摘要（健康检查/控制台告警用；过期不停摆，§2.5）。"""
        c = self.current_claims()
        return {
            "sku": c.sku,
            "seats": c.seats,
            "max_employees": self.max_employees(),
            "modules": c.modules.model_dump(),
            "expired": c.is_expired,
            "source": self.source,
            "note": (
                "license 已过期：只读宽限（服务不停摆，留痕不中断）"
                if c.is_expired
                else "有效"
            ),
        }
