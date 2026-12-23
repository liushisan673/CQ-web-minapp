"""知识库检索配置：嵌入模型与向量库（控制台页面可配置）。

默认离线可用：内置本地 ONNX 嵌入（``all-MiniLM-L6-v2``，384 维）+
Chroma 持久化向量库（``CQ_DATA_DIR/chroma``，可用 ``CQ_CHROMA_DIR`` 覆盖）；
配置存在 ``system_setting`` 的 ``retrieval`` 键，不写入代码。
旧配置 ``embedding.provider=hash`` / ``vector.backend=local`` 读取时自动映射为
``local_onnx`` / ``chroma``（直到用户保存/重建）。可切换到本地 Ollama 嵌入与
Qdrant 向量库。

混合检索（向量 + 关键词 BM25，RRF 融合）默认开启，可选 HTTP 重排默认关闭；
各自开关与重排参数同存 ``retrieval`` 键（重排 API Key 用 AES-GCM 加密保存）。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from cangqing_product.runtime.storage.db import Database

logger = logging.getLogger("cangqing_product.runtime.kernel.knowledge.retrieval")

KEY = "retrieval"

EMBEDDING_PROVIDERS = [
    {"id": "local_onnx", "name": "内置本地 ONNX（all-MiniLM-L6-v2，离线）"},
    {"id": "ollama", "name": "Ollama（本地/内网）"},
]

VECTOR_BACKENDS = [
    {"id": "chroma", "name": "Chroma（内置持久化）"},
    {"id": "qdrant", "name": "Qdrant"},
]

#: 旧配置兼容映射（读取/保存时归一化）
LEGACY_EMBEDDING_PROVIDERS = {"hash": "local_onnx"}
LEGACY_VECTOR_BACKENDS = {"local": "chroma"}

DEFAULT_EMBEDDING = {
    "provider": "local_onnx",
    "model": "all-MiniLM-L6-v2",
    "base_url": "http://localhost:11434",
    "timeout": 20,
    "model_dir": "",
    "max_tokens": 256,
}

DEFAULT_VECTOR = {
    "backend": "chroma",
    "url": "",
    "timeout": 30,
}

DEFAULT_HYBRID = {"enabled": True}

DEFAULT_RERANK = {
    "enabled": False,
    "api_url": "",
    "model": "",
    "timeout": 10,
}


def _normalize_provider(provider: str) -> str:
    value = LEGACY_EMBEDDING_PROVIDERS.get(str(provider or ""), str(provider or ""))
    if value not in {p["id"] for p in EMBEDDING_PROVIDERS}:
        return str(DEFAULT_EMBEDDING["provider"])
    return value


def _normalize_vector_backend(backend: str) -> str:
    value = LEGACY_VECTOR_BACKENDS.get(str(backend or ""), str(backend or ""))
    if value not in {b["id"] for b in VECTOR_BACKENDS}:
        return str(DEFAULT_VECTOR["backend"])
    return value


class RetrievalSettingsStore:
    def __init__(self, db: Database) -> None:
        from cangqing_product.runtime.storage.tenant import normalize_tenant_id

        self.db = db
        self.tenant_id = normalize_tenant_id(db.tenant_id)

    def _raw(self) -> tuple[dict[str, Any], str]:
        rows = self.db.query(
            "SELECT value, updated_at FROM system_setting WHERE tenant_id = ? AND key = ?",
            (self.tenant_id, KEY),
        )
        if not rows:
            return {}, ""
        try:
            raw = json.loads(rows[0][0])
        except Exception:  # noqa: BLE001 - 旧值损坏时回退默认
            raw = {}
        return (raw if isinstance(raw, dict) else {}), str(rows[0][1])

    def embedding(self) -> dict[str, Any]:
        raw, _ = self._raw()
        item = raw.get("embedding") or {}
        raw_provider = str(item.get("provider") or DEFAULT_EMBEDDING["provider"])
        provider = _normalize_provider(raw_provider)
        model = str(item.get("model") or "").strip()
        if provider == "local_onnx":
            # 旧 hash 配置（或未填模型名）映射到新默认模型
            if raw_provider == "hash" or not model:
                model = str(DEFAULT_EMBEDDING["model"])
        return {
            "provider": provider,
            "model": model,
            "base_url": str(item.get("base_url") or DEFAULT_EMBEDDING["base_url"]).rstrip("/"),
            "timeout": int(item.get("timeout") or DEFAULT_EMBEDDING["timeout"]),
            "model_dir": str(item.get("model_dir") or "").strip(),
            "max_tokens": max(
                16,
                min(
                    int(item.get("max_tokens") or DEFAULT_EMBEDDING["max_tokens"]),
                    512,
                ),
            ),
        }

    def vector(self) -> dict[str, Any]:
        raw, _ = self._raw()
        item = raw.get("vector") or {}
        raw_backend = str(item.get("backend") or DEFAULT_VECTOR["backend"])
        backend = _normalize_vector_backend(raw_backend)
        return {
            "backend": backend,
            "url": str(item.get("url") or "").rstrip("/"),
            "timeout": int(item.get("timeout") or DEFAULT_VECTOR["timeout"]),
        }

    def hybrid(self) -> dict[str, Any]:
        raw, _ = self._raw()
        item = raw.get("hybrid") or {}
        return {"enabled": bool(item.get("enabled", DEFAULT_HYBRID["enabled"]))}

    def rerank(self) -> dict[str, Any]:
        """对外视图：重排配置（密钥只返回是否已配置，不回显）。"""
        raw, _ = self._raw()
        item = raw.get("rerank") or {}
        return {
            "enabled": bool(item.get("enabled", DEFAULT_RERANK["enabled"])),
            "api_url": str(item.get("api_url") or "").strip(),
            "model": str(item.get("model") or "").strip(),
            "timeout": int(item.get("timeout") or DEFAULT_RERANK["timeout"]),
            "api_key_set": bool(item.get("api_key_cipher")),
        }

    def rerank_internal(self) -> dict[str, Any]:
        """内部视图：包含解密后的 API Key；解密失败按无鉴权处理。"""
        data = self.rerank()
        raw, _ = self._raw()
        item = raw.get("rerank") or {}
        cipher_text = str(item.get("api_key_cipher") or "")
        key = ""
        if cipher_text:
            try:
                from cangqing_product.runtime.channels.config import CredentialCipher

                key = CredentialCipher().decrypt(cipher_text)
            except Exception:  # noqa: BLE001 - 密文损坏/主密钥不符时不阻断检索
                logger.warning("重排 API Key 解密失败，本次以无鉴权方式调用", exc_info=True)
                key = ""
        data["api_key"] = key
        return data

    def get(self) -> dict[str, Any]:
        """对外视图：当前配置 + 可选服务 + 更新时间（不含密钥）。"""
        _, updated_at = self._raw()
        embedding = self.embedding()
        vector = self.vector()
        return {
            "embedding": {**embedding, "providers": EMBEDDING_PROVIDERS},
            "vector": {**vector, "backends": VECTOR_BACKENDS},
            "hybrid": self.hybrid(),
            "rerank": self.rerank(),
            "updated_at": updated_at,
        }

    def save(
        self,
        *,
        embedding_provider: str = "local_onnx",
        embedding_model: str = "",
        embedding_base_url: str = "",
        embedding_timeout: int = 20,
        embedding_model_dir: str = "",
        embedding_max_tokens: int = 256,
        vector_backend: str = "chroma",
        vector_url: str = "",
        vector_timeout: int = 30,
        hybrid_enabled: bool = True,
        rerank_enabled: bool = False,
        rerank_api_url: str = "",
        rerank_api_key: str | None = None,
        rerank_model: str = "",
        rerank_timeout: int = 10,
    ) -> dict[str, Any]:
        raw_provider = str(embedding_provider or "").strip()
        provider = LEGACY_EMBEDDING_PROVIDERS.get(raw_provider, raw_provider)
        if provider not in {p["id"] for p in EMBEDDING_PROVIDERS}:
            raise ValueError(f"不支持的嵌入服务: {embedding_provider}")
        raw_vector = str(vector_backend or "").strip()
        vector_value = LEGACY_VECTOR_BACKENDS.get(raw_vector, raw_vector)
        if vector_value not in {b["id"] for b in VECTOR_BACKENDS}:
            raise ValueError(f"不支持的向量库: {vector_backend}")
        model = str(embedding_model).strip()
        if provider == "local_onnx":
            model = model or str(DEFAULT_EMBEDDING["model"])
        elif provider == "ollama" and not model:
            raise ValueError("Ollama 嵌入需要填写模型名，如 nomic-embed-text")
        if vector_value == "qdrant" and not str(vector_url).strip():
            raise ValueError("Qdrant 向量库需要填写服务地址")
        if rerank_enabled and not str(rerank_api_url).strip():
            raise ValueError("重排需要填写接口地址")

        old_raw, _ = self._raw()
        old_rerank = old_raw.get("rerank") or {}
        cipher = str(old_rerank.get("api_key_cipher") or "")
        if str(rerank_api_key or "").strip():
            from cangqing_product.runtime.channels.config import CredentialCipher

            cipher = CredentialCipher().encrypt(str(rerank_api_key).strip())

        value = {
            "embedding": {
                "provider": provider,
                "model": model,
                "base_url": (
                    str(embedding_base_url).strip().rstrip("/")
                    or DEFAULT_EMBEDDING["base_url"]
                ),
                "timeout": max(3, min(int(embedding_timeout), 120)),
                "model_dir": str(embedding_model_dir or "").strip(),
                "max_tokens": max(16, min(int(embedding_max_tokens or 256), 512)),
            },
            "vector": {
                "backend": vector_value,
                "url": str(vector_url).strip().rstrip("/"),
                "timeout": max(3, min(int(vector_timeout), 120)),
            },
            "hybrid": {"enabled": bool(hybrid_enabled)},
            "rerank": {
                "enabled": bool(rerank_enabled),
                "api_url": str(rerank_api_url).strip().rstrip("/"),
                "model": str(rerank_model).strip(),
                "timeout": max(3, min(int(rerank_timeout), 120)),
                "api_key_cipher": cipher,
            },
        }
        self.db.execute(
            "INSERT INTO system_setting (tenant_id, key, value, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(tenant_id, key) DO UPDATE SET "
            "value=excluded.value, updated_at=excluded.updated_at",
            (
                self.tenant_id,
                KEY,
                json.dumps(value, ensure_ascii=False),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        return self.get()
