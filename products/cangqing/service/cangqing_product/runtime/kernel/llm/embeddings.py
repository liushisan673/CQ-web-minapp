"""文本嵌入：本地 ONNX 模型默认，可在控制台切换 Ollama 等真实模型。

- ``LocalOnnxEmbedding``：内置本地 ONNX 模型 ``all-MiniLM-L6-v2``（384 维，
  离线加载，不触发 Chroma 自动下载），预处理与 Chroma ``ONNXMiniLM_L6_V2``
  对齐（截断/填充到 max_tokens、mean pooling、L2 归一化）；
- ``OllamaEmbedding``：调用本地/内网 Ollama 的 ``/api/embed``（老版本回退
  ``/api/embeddings``），模型名与地址在控制台「知识库 → 检索配置」维护；
- ``HashEmbedding``：历史内置哈希实现（仅保留作兼容/测试用，不再作为默认）；
- ``get_embedding_model(db)`` 按配置装配；失败抛出 ``EmbeddingError``，
  不再静默回退哈希（由上层按入库失败/检索降级语义显式处理）。
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger("cangqing_product.runtime.kernel.embeddings")

_DIM = 256
_TOKEN_RE = re.compile(r"[\w\u4e00-\u9fff]+")

DEFAULT_MODEL = "BAAI/bge-small-zh-v1.5"
DEFAULT_MODEL_DIM = 512
DEFAULT_MAX_TOKENS = 512

# 模型预设（仅元数据与推荐参数；权重不随仓库分发，需部署到 deploy/models/<model>/onnx 或配置 model_dir）
# 许可证提示：BAAI/bge-* 为 MIT；text2vec 系列为 Apache-2.0（使用前复核模型仓库 LICENSE）。
EMBEDDING_MODEL_PRESETS: dict[str, dict[str, Any]] = {
    "all-MiniLM-L6-v2": {
        "display_name": "本地 ONNX · all-MiniLM-L6-v2（离线，384 维）",
        "dimension": 384,
        "max_tokens": 256,
        "pooling": "mean",
        "query_prefix": "",
        "model_version": "sentence-transformers/all-MiniLM-L6-v2",
        "language": "en",
    },
    "BAAI/bge-small-zh-v1.5": {
        "display_name": "本地 ONNX · BGE small zh v1.5（中文，512 维）",
        "dimension": 512,
        "max_tokens": 512,
        "pooling": "cls",
        "query_prefix": "为这个句子生成表示以用于检索相关文章：",
        "model_version": "bge-small-zh-v1.5",
        "language": "zh",
    },
    "bge-small-zh-v1.5": {
        "display_name": "本地 ONNX · BGE small zh v1.5（中文别名）",
        "dimension": 512,
        "max_tokens": 512,
        "pooling": "cls",
        "query_prefix": "为这个句子生成表示以用于检索相关文章：",
        "model_version": "bge-small-zh-v1.5",
        "language": "zh",
    },
    "BAAI/bge-m3": {
        "display_name": "本地 ONNX · BGE-M3（多语，1024 维，CPU 较重）",
        "dimension": 1024,
        "max_tokens": 512,
        "pooling": "cls",
        "query_prefix": "",
        "model_version": "bge-m3",
        "language": "multi",
    },
    "text2vec-base-chinese": {
        "display_name": "本地 ONNX · text2vec-base-chinese（中文，768 维）",
        "dimension": 768,
        "max_tokens": 512,
        "pooling": "mean",
        "query_prefix": "",
        "model_version": "shibing624/text2vec-base-chinese",
        "language": "zh",
    },
}


def get_model_preset(model: str) -> dict[str, Any]:
    return dict(EMBEDDING_MODEL_PRESETS.get(str(model or "").strip(), {}))


class EmbeddingError(RuntimeError):
    """嵌入计算失败（模型缺失/文件损坏/外部服务不可用等）。"""


@runtime_checkable
class EmbeddingModel(Protocol):
    """嵌入接口位（真实 provider 实现同形态替换 hash_embed）。"""

    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, texts: list[str]) -> list[list[float]]: ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...


class HashEmbedding:
    """词袋哈希嵌入（确定性、无外部依赖；仅历史兼容/测试用）。"""

    def __init__(self, dim: int = _DIM) -> None:
        self.dim = dim

    def _tokens(self, text: str) -> list[str]:
        # 中文按单字切 + 英文/数字按词切（简化分词，M1 够用）
        tokens: list[str] = []
        for chunk in _TOKEN_RE.findall(text or ""):
            if all("\u4e00" <= ch <= "\u9fff" for ch in chunk):
                tokens.extend(chunk)
            else:
                tokens.append(chunk.lower())
        return tokens

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for tok in self._tokens(text):
                h = hashlib.md5(tok.encode("utf-8")).digest()
                idx = int.from_bytes(h[:4], "big") % self.dim
                sign = 1.0 if h[4] % 2 == 0 else -1.0
                vec[idx] += sign
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out

    def embed_query(self, texts: list[str]) -> list[list[float]]:
        return self.embed(texts)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed(texts)


def _safe_model_dirname(model: str) -> str:
    name = str(model or DEFAULT_MODEL).strip().replace("\\", "/")
    return name.split("/")[-1] or DEFAULT_MODEL


def default_model_dir(model: str = DEFAULT_MODEL) -> Path:
    """默认离线模型目录：``products/cangqing/deploy/models/<model>/onnx``。

    不硬编码用户目录；可用 ``CQ_KB_MODEL_DIR`` 或控制台配置 ``embedding.model_dir`` 覆盖。
    """
    # embeddings.py → llm → kernel → runtime → cangqing_product → service → cangqing
    package_root = Path(__file__).resolve().parents[5]
    return package_root / "deploy" / "models" / _safe_model_dirname(model) / "onnx"


def resolve_model_dir(model_dir: str | Path | None = None, model: str = DEFAULT_MODEL) -> Path:
    """解析模型目录：环境变量 > 配置 > 默认（按模型）；兼容传入父目录（含 onnx 子目录）。"""
    override = os.environ.get("CQ_KB_MODEL_DIR", "").strip()
    configured = str(model_dir or "").strip()
    if override or configured:
        base = Path(override or configured).expanduser()
    else:
        base = default_model_dir(model)
    if (base / "model.onnx").is_file() and (base / "tokenizer.json").is_file():
        return base
    if (base / "onnx" / "model.onnx").is_file():
        return base / "onnx"
    if (base / _safe_model_dirname(model) / "onnx" / "model.onnx").is_file():
        return base / _safe_model_dirname(model) / "onnx"
    if (base / DEFAULT_MODEL / "onnx" / "model.onnx").is_file():
        return base / DEFAULT_MODEL / "onnx"
    return base


def _env_max_tokens() -> int:
    raw = os.environ.get("CQ_KB_EMBED_MAX_TOKENS", "").strip()
    if not raw:
        return 0
    try:
        return max(16, min(int(raw), 8192))
    except ValueError:
        return 0


#: 模型/tokenizer 会话进程内缓存（按目录 + max_tokens），避免重复加载 90MB 模型
_ONNX_CACHE: dict[tuple[str, int], tuple[Any, Any]] = {}
_ONNX_LOCK = threading.Lock()


def clear_onnx_cache() -> None:
    """清空进程内 ONNX 会话缓存（测试/切换模型目录用）。"""
    with _ONNX_LOCK:
        _ONNX_CACHE.clear()


def _compile_tokenizer(tokenizer: Any, max_tokens: int) -> Any:
    # tokenizers 0.x：enable_truncation / encode；1.x：truncation/padding + compile()
    if hasattr(tokenizer, "enable_truncation"):
        tokenizer.enable_truncation(max_length=max_tokens)
        tokenizer.enable_padding(pad_id=0, pad_token="[PAD]", length=max_tokens)
        return tokenizer
    from tokenizers import Padding, Truncation  # pragma: no cover - tokenizers 1.x

    tokenizer.truncation = Truncation(  # pragma: no cover - tokenizers 1.x
        max_length=max_tokens, strategy="longest_first", direction="right"
    )
    tokenizer.padding = Padding(  # pragma: no cover - tokenizers 1.x
        direction="right",
        pad_id=0,
        pad_type_id=0,
        pad_token="[PAD]",
        length=max_tokens,
        pad_to_multiple_of=None,
    )
    return tokenizer.compile()  # pragma: no cover - tokenizers 1.x


def _load_onnx_bundle(model_dir: Path, max_tokens: int) -> tuple[Any, Any]:
    """加载并缓存 (tokenizer, onnx session)；失败抛 EmbeddingError。"""
    key = (str(model_dir), int(max_tokens))
    cached = _ONNX_CACHE.get(key)
    if cached is not None:
        return cached
    with _ONNX_LOCK:
        cached = _ONNX_CACHE.get(key)
        if cached is not None:
            return cached
        model_file = model_dir / "model.onnx"
        tokenizer_file = model_dir / "tokenizer.json"
        missing = [str(p) for p in (model_file, tokenizer_file) if not p.is_file()]
        if missing:
            raise EmbeddingError(
                f"本地 ONNX 模型文件缺失：{', '.join(missing)}（请配置 CQ_KB_MODEL_DIR 或部署模型资产）"
            )
        try:
            from tokenizers import Tokenizer

            tokenizer = _compile_tokenizer(
                Tokenizer.from_file(str(tokenizer_file)), int(max_tokens)
            )
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.log_severity_level = 3
            options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            threads_raw = os.environ.get("CQ_KB_ONNX_THREADS", "").strip()
            if threads_raw:
                try:
                    threads = max(1, min(int(threads_raw), 32))
                    options.intra_op_num_threads = threads
                    options.inter_op_num_threads = 1
                except ValueError:
                    pass
            session = ort.InferenceSession(
                str(model_file),
                providers=["CPUExecutionProvider"],
                sess_options=options,
            )
        except EmbeddingError:
            raise
        except Exception as exc:  # noqa: BLE001 - 依赖缺失/模型损坏统一显式抛出
            raise EmbeddingError(
                f"本地 ONNX 模型加载失败（{model_dir}）：{type(exc).__name__}: {exc}"
            ) from exc
        _ONNX_CACHE[key] = (tokenizer, session)
        return tokenizer, session


class LocalOnnxEmbedding:
    """本地离线 ONNX 嵌入（支持预设中文模型、池化/维度/query 前缀配置）。

    默认 ``all-MiniLM-L6-v2``（384 维，mean pooling）保持历史行为；
    中文模型可配置 ``BAAI/bge-small-zh-v1.5``（512 维，CLS pooling + query 前缀）
    或其它本地 ONNX 模型（显式配置 model_dir/dimension/pooling）。
    """

    def __init__(
        self,
        model_dir: str | Path | None = None,
        *,
        model: str = DEFAULT_MODEL,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        dimension: int = 0,
        pooling: str = "",
        query_prefix: str | None = None,
        model_version: str = "",
    ) -> None:
        self.model = str(model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
        preset = get_model_preset(self.model)
        self.model_dir = resolve_model_dir(model_dir, model=self.model)
        env_tokens = _env_max_tokens()
        self.max_tokens = int(env_tokens or max_tokens or preset.get("max_tokens") or DEFAULT_MAX_TOKENS)
        self.max_tokens = max(16, min(self.max_tokens, 8192))
        self.pooling = str(pooling or preset.get("pooling") or "mean").strip().lower()
        if self.pooling not in ("mean", "cls"):
            self.pooling = "mean"
        if query_prefix is None:
            self.query_prefix = str(preset.get("query_prefix") or "")
        else:
            self.query_prefix = str(query_prefix or "")
        self.model_version = str(model_version or preset.get("model_version") or "")
        preset_dim = int(preset.get("dimension") or 0)
        configured_dim = int(dimension or 0)
        self.dim = configured_dim or preset_dim

    def _load(self) -> tuple[Any, Any]:
        return _load_onnx_bundle(self.model_dir, self.max_tokens)

    def _embed_raw(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        tokenizer, session = self._load()
        try:
            import numpy as np
        except Exception as exc:  # noqa: BLE001
            raise EmbeddingError(f"本地 ONNX 嵌入缺少 numpy 依赖: {exc}") from exc
        try:
            encoded = [tokenizer.encode(str(text or "")) for text in texts]
            input_ids = np.array([e.ids for e in encoded], dtype=np.int64)
            attention_mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            feeds: dict[str, Any] = {
                "input_ids": input_ids,
                "attention_mask": attention_mask,
            }
            input_names = {item.name for item in session.get_inputs()}
            if "token_type_ids" in input_names:
                feeds["token_type_ids"] = np.zeros_like(input_ids)
            outputs = session.run(None, feeds)
            last_hidden = outputs[0]
            if self.pooling == "cls":
                vectors = last_hidden[:, 0, :].astype(np.float32)
            else:
                mask = attention_mask[..., None].astype(np.float32)
                summed = (last_hidden * mask).sum(axis=1)
                counts = np.clip(mask.sum(axis=1), 1e-9, None)
                vectors = summed / counts
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            norms[norms == 0] = 1e-12
            vectors = vectors / norms
            if self.dim and int(vectors.shape[1]) != self.dim:
                self.dim = 0  # 预设维度与实际不一致时以实际为准并交由上层 profile 校验
            if not self.dim:
                self.dim = int(vectors.shape[1])
            return [[float(value) for value in row] for row in vectors]
        except EmbeddingError:
            raise
        except Exception as exc:  # noqa: BLE001 - 推理异常统一显式抛出
            raise EmbeddingError(
                f"本地 ONNX 嵌入计算失败：{type(exc).__name__}: {exc}"
            ) from exc

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._embed_raw(texts)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed_raw(texts)

    def embed_query(self, texts: list[str]) -> list[list[float]]:
        if self.query_prefix:
            texts = [f"{self.query_prefix}{text}" for text in texts]
        return self._embed_raw(texts)


class OllamaEmbedding:
    """Ollama 嵌入（``/api/embed``；老版本回退 ``/api/embeddings``）。"""

    def __init__(
        self, base_url: str, model: str, timeout: float = 20.0
    ) -> None:
        self.base_url = (base_url or "http://localhost:11434").rstrip("/")
        self.model = model
        self.timeout = float(timeout)
        self.dim = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        import httpx

        response = httpx.post(
            f"{self.base_url}/api/embed",
            json={"model": self.model, "input": texts},
            timeout=self.timeout,
        )
        if response.status_code == 404:
            vectors = [self._legacy(text) for text in texts]
        else:
            response.raise_for_status()
            vectors = response.json().get("embeddings") or []
            if len(vectors) != len(texts):
                raise RuntimeError(
                    f"Ollama 返回向量数不符：期望 {len(texts)}，实际 {len(vectors)}"
                )
        self.dim = len(vectors[0]) if vectors else self.dim
        return vectors

    def embed_query(self, texts: list[str]) -> list[list[float]]:
        return self.embed(texts)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.embed(texts)

    def _legacy(self, text: str) -> list[float]:
        import httpx

        response = httpx.post(
            f"{self.base_url}/api/embeddings",
            json={"model": self.model, "prompt": text},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return list(response.json()["embedding"])


def _default_local() -> LocalOnnxEmbedding:
    return LocalOnnxEmbedding(None, model=DEFAULT_MODEL, max_tokens=DEFAULT_MAX_TOKENS)


def get_embedding_model(db=None) -> EmbeddingModel:
    """按控制台配置装配嵌入；默认本地 ONNX（不再回退哈希）。"""
    try:
        from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore
        from cangqing_product.runtime.storage.db import Database

        config = RetrievalSettingsStore(db or Database()).embedding()
    except Exception:  # noqa: BLE001 - 配置不可读时按默认本地模型装配
        logger.warning("读取嵌入配置失败，使用默认本地 ONNX 模型", exc_info=True)
        return _default_local()
    provider = config.get("provider") or "local_onnx"
    if provider == "hash":  # 旧配置兜底映射
        provider = "local_onnx"
    if provider == "ollama" and config.get("model"):
        model_obj = OllamaEmbedding(config["base_url"], config["model"], config["timeout"])
        configured_dim = int(config.get("dimension") or 0)
        if configured_dim > 0:
            model_obj.dim = configured_dim
        return model_obj
    model = str(config.get("model") or DEFAULT_MODEL).strip() or DEFAULT_MODEL
    return LocalOnnxEmbedding(
        config.get("model_dir") or None,
        model=model,
        max_tokens=int(config.get("max_tokens") or DEFAULT_MAX_TOKENS),
        dimension=int(config.get("dimension") or 0),
        pooling=str(config.get("pooling") or ""),
        query_prefix=config.get("query_prefix") if config.get("query_prefix") not in (None, "") else None,
        model_version=str(config.get("model_version") or ""),
    )


def embedding_profile(db=None) -> dict[str, Any]:
    """当前 embedding 配置的可比较 profile（用于索引一致性校验与切换）。"""
    try:
        model = get_embedding_model(db)
    except Exception as exc:  # noqa: BLE001
        raise EmbeddingError(f"读取 embedding 模型失败: {type(exc).__name__}: {exc}") from exc
    provider = "ollama" if isinstance(model, OllamaEmbedding) else "local_onnx"
    model_name = str(getattr(model, "model", "") or "")
    dim = int(getattr(model, "dim", 0) or 0)
    version = str(getattr(model, "model_version", "") or "")
    if not dim and isinstance(model, OllamaEmbedding):
        try:
            cfg_dim = int(getattr(model, "dim", 0) or 0)
            dim = cfg_dim
        except Exception:  # noqa: BLE001
            dim = 0
    profile_parts = [provider, model_name or DEFAULT_MODEL]
    if dim:
        profile_parts.append(str(dim))
    if version:
        profile_parts.append(version)
    return {
        "provider": provider,
        "model": model_name or DEFAULT_MODEL,
        "dimension": dim,
        "pooling": str(getattr(model, "pooling", "") or ""),
        "query_prefix": str(getattr(model, "query_prefix", "") or ""),
        "model_version": version,
        "max_tokens": int(getattr(model, "max_tokens", 0) or 0),
        "profile_id": ":".join(profile_parts),
    }


def embedding_backend(db=None) -> str:
    """当前嵌入后端标识（状态/控制台展示用）。"""
    model = get_embedding_model(db)
    if isinstance(model, LocalOnnxEmbedding):
        return f"local_onnx:{model.model}"
    if isinstance(model, OllamaEmbedding):
        return f"ollama:{model.model}"
    return "local_onnx"


def prewarm_embedding(db=None) -> bool:
    """P1：启动后台预热本地 ONNX 会话/分词器（失败不影响检索降级）。"""
    raw = str(os.environ.get("CQ_KB_PREWARM_ONNX_ENABLED", "1") or "").strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    try:
        model = get_embedding_model(db)
    except Exception:  # noqa: BLE001 - 配置不可读时跳过预热
        logger.debug("读取嵌入配置失败，跳过 ONNX 预热", exc_info=True)
        return False
    if not isinstance(model, LocalOnnxEmbedding):
        return False
    try:
        model._load()
        return True
    except Exception:  # noqa: BLE001 - 模型缺失/损坏时首次检索再按降级处理
        logger.warning("本地 ONNX 嵌入预热失败（首次检索时按降级语义处理）", exc_info=True)
        return False


def embed_texts(texts: list[str], db=None, *, is_query: bool = False) -> list[list[float]]:
    """默认嵌入入口：按配置调用；失败抛出 ``EmbeddingError``（不静默回退哈希）。"""
    model = get_embedding_model(db)
    try:
        if is_query and hasattr(model, "embed_query"):
            return model.embed_query(texts)
        if (not is_query) and hasattr(model, "embed_documents"):
            return model.embed_documents(texts)
        return model.embed(texts)
    except EmbeddingError:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一显式异常，交由上层降级/失败处理
        raise EmbeddingError(
            f"嵌入模型调用失败（{type(model).__name__}）: {type(exc).__name__}: {exc}"
        ) from exc


def embed_one(text: str, db=None, *, is_query: bool = True) -> list[float]:
    return embed_texts([text], db=db, is_query=is_query)[0]
