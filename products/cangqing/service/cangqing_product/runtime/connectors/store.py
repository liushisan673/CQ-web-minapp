"""外接 MCP 连接器配置存储（控制台可管理，env 加密）。"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.channels.config import CredentialCipher
from cangqing_product.runtime.connectors import quota
from cangqing_product.runtime.connectors.base import (
    TRANSPORTS,
    ConnectorConfig,
    ConnectorError,
    load_connector_configs,
    normalize_transport,
)
from cangqing_product.runtime.connectors.base import ConnectorRegistry
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.tenant import resolve_tenant_id

#: 连接器名允许中文等 Unicode 字符，但不能包含空白、点（工具名分隔符）与
#: URL 路径敏感字符，避免影响 `/connectors/{name}` 路由与 `<server>.<tool>` 解析。
_NAME_RE = re.compile(r"^[^\s./\\#?%]{1,64}$")

#: 进程内连接器配置缓存（按 db URL + 租户 + env 隔离；变更/删除时主动失效）
_CONFIG_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, ConnectorConfig]]] = {}


def _config_cache_ttl() -> float:
    raw = str(os.environ.get("CQ_CONNECTOR_CONFIG_CACHE_TTL_SECONDS", "30") or "").strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 30.0


def invalidate_connector_config_cache(
    tenant_id: str | None = None, *, db_url: str | None = None,
) -> None:
    """清理配置/解密结果缓存；不传参数清空全部。"""
    if tenant_id is None and db_url is None:
        _CONFIG_CACHE.clear()
        return
    for key in list(_CONFIG_CACHE):
        if db_url is not None and key[0] != db_url:
            continue
        if tenant_id is not None and key[1] != str(tenant_id):
            continue
        _CONFIG_CACHE.pop(key, None)


class ConnectorStore:
    def __init__(
        self,
        db: Database,
        cipher: CredentialCipher | None = None,
        tenant_id: str | None = None,
    ) -> None:
        self.db = db
        self.cipher = cipher or CredentialCipher()
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    def list_public(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT name, command, args_json, env_cipher, cwd, enabled, timeout_seconds, "
            "created_at, updated_at, transport, url, headers_cipher, calls_per_minute "
            "FROM mcp_connector WHERE tenant_id = ? ORDER BY name ASC",
            (self.tenant_id,),
        )
        out = []
        for r in rows:
            out.append(
                {
                    "name": r[0],
                    "command": r[1],
                    "args": json.loads(r[2] or "[]"),
                    "cwd": r[4] or "",
                    "enabled": bool(r[5]),
                    "timeout_seconds": float(r[6] or 30),
                    "transport": str(r[9] or "stdio"),
                    "url": r[10] or "",
                    "calls_per_minute": int(r[12] or 60),
                    "env_keys": sorted((self._unseal(r[3]) or {}).keys()),
                    "header_keys": sorted((self._unseal(r[11]) or {}).keys()),
                    "created_at": str(r[7]),
                    "updated_at": str(r[8]),
                }
            )
        return out

    def get(self, name: str) -> dict[str, Any] | None:
        for item in self.list_public():
            if item["name"] == name:
                return item
        return None

    def upsert(
        self,
        *,
        name: str,
        command: str = "",
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        enabled: bool = True,
        timeout_seconds: float = 30,
        transport: str | None = None,
        url: str | None = None,
        headers: dict[str, str] | None = None,
        calls_per_minute: int | None = None,
    ) -> dict[str, Any]:
        name = (name or "").strip()
        if not _NAME_RE.fullmatch(name):
            raise ConnectorError(
                "连接器名不能包含空格、点、斜杠、#、?、% 等特殊字符（1–64 字符）"
            )
        old = self.db.query(
            "SELECT env_cipher, headers_cipher, transport, url, calls_per_minute, command "
            "FROM mcp_connector WHERE tenant_id = ? AND name = ?",
            (self.tenant_id, name),
        )
        old_transport = normalize_transport(old[0][2]) if old else None
        transport = normalize_transport(transport) if transport else (old_transport or "stdio")
        if transport not in TRANSPORTS:
            raise ConnectorError(f"不支持的传输方式: {transport}（可选 stdio/sse/http）")
        command = (command or "").strip()
        url = (url or "").strip() or None
        if transport == "stdio":
            if not command and old and old_transport == "stdio":
                command = str(old[0][5] or "")
            if not command:
                raise ConnectorError("stdio 连接器的启动命令不能为空")
            url = None
        else:
            if url is None and old and old_transport == transport:
                url = str(old[0][3] or "").strip() or None
            if not url:
                raise ConnectorError(f"{transport} 连接器必须填写远程 url")
            if not url.lower().startswith(("http://", "https://")):
                raise ConnectorError("远程连接器 url 必须是 http(s) 地址")
            command = ""
        args = [str(x) for x in (args or [])]
        timeout_seconds = max(1.0, min(float(timeout_seconds), 300.0))
        limit = quota.normalize_limit(
            calls_per_minute if calls_per_minute is not None else (old[0][4] if old else None)
        )
        if env is None:
            env_cipher = old[0][0] if old else None
        else:
            clean_env = {str(k): str(v) for k, v in env.items()}
            env_cipher = self.cipher.seal(clean_env) if clean_env else None
        if headers is None:
            headers_cipher = old[0][1] if old else None
        else:
            clean_headers = {str(k): str(v) for k, v in headers.items()}
            headers_cipher = self.cipher.seal(clean_headers) if clean_headers else None
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            "INSERT INTO mcp_connector "
            "(tenant_id, name, command, args_json, env_cipher, cwd, enabled, timeout_seconds, "
            "transport, url, headers_cipher, calls_per_minute, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(tenant_id, name) DO UPDATE SET command=excluded.command, "
            "args_json=excluded.args_json, env_cipher=excluded.env_cipher, cwd=excluded.cwd, "
            "enabled=excluded.enabled, timeout_seconds=excluded.timeout_seconds, "
            "transport=excluded.transport, url=excluded.url, "
            "headers_cipher=excluded.headers_cipher, calls_per_minute=excluded.calls_per_minute, "
            "updated_at=excluded.updated_at",
            (self.tenant_id, name, command, json.dumps(args, ensure_ascii=False), env_cipher,
             (cwd or "").strip() or None, bool(enabled), timeout_seconds,
             transport, url, headers_cipher, limit, now, now),
        )
        got = self.get(name)
        assert got is not None
        invalidate_connector_config_cache(self.tenant_id, db_url=self._db_cache_url())
        return got

    def delete(self, name: str) -> bool:
        cur = self.db.execute(
            "DELETE FROM mcp_connector WHERE tenant_id = ? AND name = ?",
            (self.tenant_id, name),
        )
        invalidate_connector_config_cache(self.tenant_id, db_url=self._db_cache_url())
        return bool(cur is not None and getattr(cur, "rowcount", 0))

    def _db_cache_url(self) -> str:
        return str(getattr(self.db, "url", "") or "")

    def runtime_configs(self) -> dict[str, ConnectorConfig]:
        """DB 配置 + env 配置（DB 同名覆盖）；只返回 enabled。

        加载/解密结果按 (db URL, 租户, env 配置) 进程内缓存；配置变更/删除
        主动失效 + TTL 兜底（缓存不是权限/配置持久化权威来源）。
        """
        env_raw = str(os.environ.get("CQ_MCP_CONNECTORS", "") or "")
        key = (self._db_cache_url(), self.tenant_id, env_raw)
        ttl = _config_cache_ttl()
        now = time.monotonic()
        cached = _CONFIG_CACHE.get(key)
        if cached is not None and ttl > 0 and (now - cached[0]) < ttl:
            return dict(cached[1])
        merged = dict(load_connector_configs())
        rows = self.db.query(
            "SELECT name, command, args_json, env_cipher, cwd, enabled, timeout_seconds, "
            "transport, url, headers_cipher, calls_per_minute "
            "FROM mcp_connector WHERE tenant_id = ?",
            (self.tenant_id,),
        )
        for r in rows:
            if not bool(r[5]):
                continue
            name = str(r[0])
            merged[name] = ConnectorConfig(
                name=name,
                command=str(r[1] or ""),
                args=[str(x) for x in json.loads(r[2] or "[]")],
                env=self._unseal(r[3]) or {},
                cwd=str(r[4]) if r[4] else None,
                timeout=float(r[6] or 30),
                transport=normalize_transport(r[7]),
                url=str(r[8]) if r[8] else None,
                headers=self._unseal(r[9]) or {},
                calls_per_minute=int(r[10] or quota.default_calls_per_minute()),
            )
        _CONFIG_CACHE[key] = (now, dict(merged))
        return merged

    def registry(self) -> ConnectorRegistry:
        return ConnectorRegistry(self.runtime_configs())

    def _unseal(self, cipher_text: Any) -> dict[str, str] | None:
        if not cipher_text:
            return None
        try:
            return {str(k): str(v) for k, v in self.cipher.unseal(str(cipher_text)).items()}
        except Exception:  # noqa: BLE001 - 密文损坏时由调用方报错
            raise ConnectorError("连接器 env 解密失败（主密钥变更或密文损坏）")
