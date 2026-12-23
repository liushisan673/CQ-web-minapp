"""渠道配置（§5.2）：启用状态 + 凭据存 DB 加密字段，不落平文件。

表：``channel_config``（channel_name PK, enabled, credentials, extra,
updated_at，migration 001 已建，任务 2）。

凭据加密方案【待定】（GOAL.md 红线：不得擅自定稿）：
- 当前候选实现 = **应用层 AES-256-GCM + 主密钥环境变量**（设计文档 §11
  倾向项）：密文 = base64(nonce(12B) + ciphertext + tag(16B))，每条
  凭据随机 nonce，存储形如 ``{"v": 1, "data": "<b64>"}``；
- 主密钥来源：``CQ_MASTER_KEY``（hex 或 base64，32 字节）；
  未设置时降级为**内置开发密钥**并告警（仅限开发/自测，生产必须设置）；
- 备选方案（正式定稿前供用户决策）：KMS/ Vault 托管、libsodium
  secretbox、信封加密（DEK+KEK 轮换）。**决策前本实现保持候选态。**
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

logger = logging.getLogger("cangqing_product.runtime.channels")

#: 主密钥环境变量名（【待定】项的候选实现参数）
MASTER_KEY_ENV = "CQ_MASTER_KEY"

#: 开发兜底主密钥（仅未设 CQ_MASTER_KEY 的开发/自测环境；生产必须设置）
_DEV_MASTER_KEY_HEX = (
    "6465762d6f6e6c792d6d61737465722d6b65792d646f2d6e6f742d7573652121"
    # = b"dev-only-master-key-do-not-use!!"（32 字节，AES-256-GCM 要求）
)

#: 凭据密文包装版本
_CREDENTIALS_FORMAT = 1


class CredentialCipher:
    """凭据加密（候选实现【待定】，见模块 docstring）。

    AES-256-GCM：同一明文每次加密密文不同（随机 nonce）；
    解密失败（密钥不符/密文损坏）抛 :class:`CredentialDecryptError`。
    """

    def __init__(self, master_key: bytes | None = None) -> None:
        self.master_key = master_key if master_key is not None else _load_master_key()

    # ------------------------------------------------------------ 基元
    def encrypt(self, plaintext: str) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if len(self.master_key) != 32:
            raise ValueError(f"主密钥须 32 字节（AES-256-GCM），收到 {len(self.master_key)}")
        nonce = os.urandom(12)
        aes = AESGCM(self.master_key)
        ct = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
        return base64.b64encode(nonce + ct).decode("ascii")

    def decrypt(self, token: str) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        raw = base64.b64decode(token.encode("ascii"), validate=False)
        if len(raw) < 12 + 16:
            raise CredentialDecryptError(f"密文长度异常: {len(raw)}")
        nonce, ct = raw[:12], raw[12:]
        aes = AESGCM(self.master_key)
        try:
            pt = aes.decrypt(nonce, ct, None)
        except Exception as e:  # noqa: BLE001 - 统一为业务异常
            raise CredentialDecryptError(f"AES-GCM 解密失败（主密钥不符或密文损坏）: {e}") from e
        return pt.decode("utf-8")

    # --------------------------------------------------- dict 级读写（入库用）
    def seal(self, credentials: dict[str, Any]) -> str:
        """凭据 dict → 入库字符串（整体 JSON 加密，平文件零落点）。"""
        token = self.encrypt(json.dumps(credentials, ensure_ascii=False, sort_keys=True))
        return json.dumps({"v": _CREDENTIALS_FORMAT, "data": token}, ensure_ascii=False)

    def unseal(self, stored: str) -> dict[str, Any]:
        """入库字符串 → 凭据 dict（校验包装版本 + 解密）。"""
        try:
            wrapped = json.loads(stored)
        except json.JSONDecodeError as e:
            raise CredentialDecryptError(f"凭据存储格式异常（非 JSON）: {e}") from e
        if not isinstance(wrapped, dict) or wrapped.get("v") != _CREDENTIALS_FORMAT:
            raise CredentialDecryptError(
                f"凭据包装版本不符: 期望 v={_CREDENTIALS_FORMAT}，收到 {wrapped!r}"
            )
        return json.loads(self.decrypt(wrapped["data"]))


class CredentialDecryptError(Exception):
    """凭据解密失败（主密钥不符 / 密文损坏 / 格式异常）。"""


def _load_master_key() -> bytes:
    """主密钥装载：CQ_MASTER_KEY（hex/base64，32B）；未设 → 开发兜底+告警。"""
    raw = os.environ.get(MASTER_KEY_ENV, "").strip()
    strict = os.environ.get("CQ_STRICT_SECRETS", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if not raw and strict:
        raise RuntimeError(
            "CQ_MASTER_KEY 未设置：严格模式（CQ_STRICT_SECRETS=1）拒绝使用开发密钥。"
            "请生成 32 字节主密钥（如 python -c \"import secrets;print(secrets.token_hex(32))\"）"
        )
    if raw:
        # hex 优先（64 字符），否则按 base64
        if len(raw) == 64:
            try:
                return bytes.fromhex(raw)
            except (ValueError, binascii.Error):
                pass  # 不是 hex，走 base64
        try:
            key = base64.b64decode(raw, validate=True)
            if len(key) == 32:
                return key
            raise ValueError(f"CQ_MASTER_KEY 解码后须 32 字节，收到 {len(key)}")
        except (binascii.Error, ValueError) as e:
            raise ValueError(f"CQ_MASTER_KEY 格式错误（hex64 或 base64 32B）: {e}") from e
    warnings.warn(
        f"未设置 {MASTER_KEY_ENV}，渠道凭据使用内置开发密钥加密——"
        "仅限开发/自测环境（生产部署必须设置主密钥，docs/03【待定】项）",
        stacklevel=2,
    )
    return bytes.fromhex(_DEV_MASTER_KEY_HEX)


@dataclass
class ChannelConfigState:
    """channel_config 一行的解密后形态（控制台/渠道启动读取）。"""

    channel_name: str
    enabled: bool
    credentials: dict[str, Any]
    updated_at: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        """对外形态（控制台展示）：凭据不回明文，只回字段名集合。"""
        updated = self.updated_at
        if hasattr(updated, "isoformat"):
            updated = updated.isoformat()
        return {
            "channel_name": self.channel_name,
            "enabled": self.enabled,
            "credential_keys": sorted(self.credentials.keys()),
            "updated_at": updated,
        }


class ChannelConfigStore:
    """channel_config 表读写（启用状态 + 加密凭据，§5.2 配置面分离）。"""

    def __init__(
        self,
        db: Database,
        cipher: CredentialCipher | None = None,
        tenant_id: str | None = None,
    ) -> None:
        self.db = db
        self.cipher = cipher or CredentialCipher()
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    # ------------------------------------------------------------------ 读
    def get(self, channel_name: str) -> ChannelConfigState | None:
        try:
            rows = self.db.query(
                "SELECT channel_name, enabled, credentials, updated_at "
                "FROM channel_config WHERE tenant_id = ? AND channel_name = ?",
                (self.tenant_id, channel_name),
            )
        except Exception:  # noqa: BLE001 - 表未初始化（migration 未跑）视为未配置
            return None
        if not rows:
            return None
        _, enabled, credentials, updated_at = rows[0]
        cred: dict[str, Any] = {}
        if credentials:
            # 兼容平文 JSON 旧行（升级迁移用；正常路径一律走密文）
            try:
                cred = self.cipher.unseal(credentials)
            except (CredentialDecryptError, json.JSONDecodeError):
                logger.warning("channel_config 凭据解密失败，按空凭据处理: %s", channel_name)
        return ChannelConfigState(
            channel_name=channel_name,
            enabled=bool(enabled),
            credentials=cred,
            updated_at=updated_at,
        )

    def is_enabled(self, channel_name: str) -> bool:
        """启用判定：**内置 web 渠道无配置行时默认启用**（M1 内测语义），
        外部渠道（飞书/企微等）必须显式启用（§5.2：仅实例化 enabled 的）。
        """
        state = self.get(channel_name)
        if state is None:
            return channel_name == "web"
        return state.enabled

    def credentials(self, channel_name: str) -> dict[str, Any]:
        """解密后的凭据（渠道 start 时取；无配置/无凭据返回空 dict）。"""
        state = self.get(channel_name)
        return dict(state.credentials) if state else {}

    # ------------------------------------------------------------------ 写
    def upsert(
        self,
        channel_name: str,
        *,
        enabled: bool,
        credentials: dict[str, Any] | None = None,
        keep_old_credentials: bool = True,
    ) -> ChannelConfigState:
        """启用状态 + 凭据 upsert（控制台开关/表单提交入口）。

        :param credentials: 新凭据 dict；None = 不动旧值（表单只切开关时）。
            **非空 dict 按字段合并**：只覆盖提交的键，未提交的键（如控制台
            表单里没填的 secret、没展示的 employee_id）保留旧值。
        :param keep_old_credentials: credentials=None 时是否保留旧凭据；
            False 时凭据清空（控制台"清除凭据"传 ``{}`` 也视为清空）。
        """
        old = self.get(channel_name)
        if credentials is None:
            if keep_old_credentials and old is not None:
                stored = self._raw_credentials(channel_name)
            else:
                stored = None
        elif not credentials:
            # 空 dict = 显式清空（控制台「清除凭据」）
            stored = None
        else:
            merged = dict(old.credentials) if old is not None else {}
            merged.update(credentials)
            stored = self.cipher.seal(merged)
        self.db.execute(
            "INSERT INTO channel_config "
            "(tenant_id, channel_name, enabled, credentials, updated_at) "
            "VALUES (?,?,?,?,?) "
            "ON CONFLICT(tenant_id, channel_name) DO UPDATE SET "
            "enabled = excluded.enabled, credentials = excluded.credentials, "
            "updated_at = excluded.updated_at",
            (self.tenant_id, channel_name, bool(enabled), stored, datetime.now(timezone.utc).isoformat()),
        )
        result = self.get(channel_name)
        assert result is not None  # 刚 upsert 必存在
        return result

    def _raw_credentials(self, channel_name: str) -> str | None:
        rows = self.db.query(
            "SELECT credentials FROM channel_config "
            "WHERE tenant_id = ? AND channel_name = ?",
            (self.tenant_id, channel_name),
        )
        return rows[0][0] if rows and rows[0][0] else None
