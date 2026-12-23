"""联网搜索/网页访问配置（AES-GCM 加密 API Key）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.channels.config import CredentialCipher
from cangqing_product.runtime.storage.db import Database

KEY = "web"
PROVIDERS = [
    {"id": "duckduckgo", "name": "DuckDuckGo", "credential": "none"},
    {"id": "brave", "name": "Brave Search", "credential": "api_key"},
    {"id": "tavily", "name": "Tavily", "credential": "api_key"},
    {"id": "searxng", "name": "SearXNG", "credential": "base_url"},
    {"id": "exa", "name": "Exa", "credential": "api_key"},
    {"id": "jina", "name": "Jina", "credential": "api_key"},
    {"id": "kagi", "name": "Kagi", "credential": "api_key"},
    {"id": "bocha", "name": "博查 Bocha", "credential": "api_key"},
    {"id": "volcengine", "name": "火山引擎搜索", "credential": "api_key"},
    {"id": "serper", "name": "Serper", "credential": "api_key"},
    {"id": "deepseek", "name": "DeepSeek 搜索", "credential": "api_key"},
    {"id": "keenable", "name": "Keenable", "credential": "optional_api_key"},
    {"id": "anysearch", "name": "AnySearch", "credential": "optional_api_key"},
]


class WebSettingsStore:
    def __init__(self, db: Database) -> None:
        from cangqing_product.runtime.storage.tenant import normalize_tenant_id

        self.db = db
        self.tenant_id = normalize_tenant_id(db.tenant_id)
        self.cipher = CredentialCipher()

    def get(self) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT value, updated_at FROM system_setting WHERE tenant_id = ? AND key = ?",
            (self.tenant_id, KEY),
        )
        raw: dict[str, Any] = {}
        if rows:
            try:
                raw = json.loads(rows[0][0])
            except Exception:  # noqa: BLE001
                raw = {}
            updated_at = str(rows[0][1])
        else:
            updated_at = ""
        return {
            "enabled": bool(raw.get("enabled", False)),
            "provider": str(raw.get("provider") or "duckduckgo"),
            "base_url": str(raw.get("base_url") or ""),
            "api_key_set": bool(raw.get("api_key_cipher")),
            "use_jina_reader": bool(raw.get("use_jina_reader", False)),
            "jina_api_key_set": bool(raw.get("jina_api_key_cipher")),
            "max_results": int(raw.get("max_results") or 5),
            "timeout": int(raw.get("timeout") or 20),
            "updated_at": updated_at,
            "providers": PROVIDERS,
        }

    def internal(self) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT value FROM system_setting WHERE tenant_id = ? AND key = ?",
            (self.tenant_id, KEY),
        )
        raw = {}
        if rows:
            try:
                raw = json.loads(rows[0][0])
            except Exception:  # noqa: BLE001
                raw = {}
        key = ""
        if raw.get("api_key_cipher"):
            try:
                key = self.cipher.decrypt(str(raw["api_key_cipher"]))
            except Exception:  # noqa: BLE001
                key = ""
        jina_key = ""
        if raw.get("jina_api_key_cipher"):
            try:
                jina_key = self.cipher.decrypt(str(raw["jina_api_key_cipher"]))
            except Exception:  # noqa: BLE001
                jina_key = ""
        return {
            "enabled": bool(raw.get("enabled", False)),
            "provider": str(raw.get("provider") or "duckduckgo"),
            "base_url": str(raw.get("base_url") or ""),
            "api_key": key,
            "use_jina_reader": bool(raw.get("use_jina_reader", False)),
            "jina_api_key": jina_key,
            "max_results": int(raw.get("max_results") or 5),
            "timeout": int(raw.get("timeout") or 20),
        }

    def save(self, *, enabled: bool, provider: str, base_url: str = "",
             api_key: str | None = None, use_jina_reader: bool = False,
             jina_api_key: str | None = None, max_results: int = 5,
             timeout: int = 20) -> dict[str, Any]:
        current = self.get()
        rows = self.db.query(
            "SELECT value FROM system_setting WHERE tenant_id = ? AND key = ?",
            (self.tenant_id, KEY),
        )
        old = {}
        if rows:
            try:
                old = json.loads(rows[0][0])
            except Exception:  # noqa: BLE001
                old = {}
        cipher = old.get("api_key_cipher", "")
        if api_key:
            cipher = self.cipher.encrypt(api_key)
        jina_cipher = old.get("jina_api_key_cipher", "")
        if jina_api_key:
            jina_cipher = self.cipher.encrypt(jina_api_key)
        value = {
            "enabled": bool(enabled),
            "provider": provider,
            "base_url": base_url.strip(),
            "api_key_cipher": cipher,
            "use_jina_reader": bool(use_jina_reader),
            "jina_api_key_cipher": jina_cipher,
            "max_results": max(1, min(int(max_results), 10)),
            "timeout": max(5, min(int(timeout), 60)),
        }
        self.db.execute(
            "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(tenant_id, key) DO UPDATE SET "
            "value=excluded.value, updated_at=excluded.updated_at",
            (
                self.tenant_id, KEY, json.dumps(value, ensure_ascii=False),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        return self.get()
