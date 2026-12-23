"""企微应用凭据配置（P0 环境变量引导）。

正式形态会把配置存到 ``channel_account(mode=app)`` 的加密凭据里；P0 先用环境
变量做无迁移引导，便于先跑通客户端与通讯录工具：

- ``CQ_WECOM_APP_CORP_ID``
- ``CQ_WECOM_APP_SECRET``
- ``CQ_WECOM_APP_AGENT_ID``（可选，消息发送时需要）
- ``CQ_WECOM_APP_BASE_URL``（可选，默认官方地址）
- ``CQ_WECOM_HTTP_TIMEOUT``（可选，默认 15 秒）
- ``CQ_WECOM_DIRECTORY_TTL``（可选，通讯录缓存秒数，默认 300）
- ``CQ_WECOM_CALLBACK_TOKEN`` / ``CQ_WECOM_ENCODING_AES_KEY``（应用回调）
- ``CQ_WECOM_EMPLOYEE_ID`` / ``CQ_WECOM_PROJECT_ID``（回调默认执行员工与项目）
- ``CQ_WECOM_TENANT_ID``（回调目标租户，默认 default）
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from cangqing_product.runtime.wecom.client import (
    DEFAULT_BASE_URL,
    DEFAULT_TIMEOUT_SECONDS,
    WecomClient,
)

DEFAULT_DIRECTORY_TTL_SECONDS = 300.0


def _float_env(value: str | None, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class WecomAppSettings:
    corp_id: str
    app_secret: str
    agent_id: int = 0
    base_url: str = DEFAULT_BASE_URL
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    directory_cache_ttl: float = DEFAULT_DIRECTORY_TTL_SECONDS
    callback_token: str = ""
    encoding_aes_key: str = ""
    employee_id: str = ""
    project_id: str = ""
    tenant_id: str = "default"
    trust_env: bool = False

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "WecomAppSettings | None":
        source = env if env is not None else os.environ
        corp_id = str(source.get("CQ_WECOM_APP_CORP_ID", "") or "").strip()
        app_secret = str(source.get("CQ_WECOM_APP_SECRET", "") or "").strip()
        if not corp_id or not app_secret:
            return None
        try:
            agent_id = int(str(source.get("CQ_WECOM_APP_AGENT_ID", "0") or 0))
        except (TypeError, ValueError):
            agent_id = 0
        return cls(
            corp_id=corp_id,
            app_secret=app_secret,
            agent_id=agent_id,
            base_url=str(source.get("CQ_WECOM_APP_BASE_URL") or DEFAULT_BASE_URL).rstrip("/"),
            timeout=_float_env(source.get("CQ_WECOM_HTTP_TIMEOUT"), DEFAULT_TIMEOUT_SECONDS),
            directory_cache_ttl=_float_env(
                source.get("CQ_WECOM_DIRECTORY_TTL"), DEFAULT_DIRECTORY_TTL_SECONDS
            ),
            callback_token=str(source.get("CQ_WECOM_CALLBACK_TOKEN", "") or "").strip(),
            encoding_aes_key=str(source.get("CQ_WECOM_ENCODING_AES_KEY", "") or "").strip(),
            employee_id=str(source.get("CQ_WECOM_EMPLOYEE_ID", "") or "").strip(),
            project_id=str(source.get("CQ_WECOM_PROJECT_ID", "") or "").strip(),
            tenant_id=str(source.get("CQ_WECOM_TENANT_ID", "") or "default").strip()
            or "default",
            trust_env=str(source.get("CQ_WECOM_TRUST_ENV", "") or "").strip().lower()
            in ("1", "true", "yes", "on"),
        )

    def client(self, *, http_client=None) -> WecomClient:
        return WecomClient(
            self.corp_id,
            self.app_secret,
            agent_id=self.agent_id,
            base_url=self.base_url,
            timeout=self.timeout,
            http_client=http_client,
            trust_env=self.trust_env,
        )

    def public(self) -> dict[str, object]:
        return {
            "corp_id": f"{self.corp_id[:4]}***" if self.corp_id else "",
            "agent_id": self.agent_id,
            "base_url": self.base_url,
        }
