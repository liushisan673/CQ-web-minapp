"""O5 WP07–WP10 真实教材性能/质量基准测试公共工具。

所有测试均使用真实组件：真实 SQLite/PostgreSQL + 真实 Local KnowledgeStorage +
真实 Chroma + 真实 SQLite FTS5 + 真实本地 ONNX Embedding + 真实 RapidOCR。
不 mock 业务逻辑，不修改任何业务代码。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import io
import json
import os
import platform
import shutil
import statistics
import sys
import threading
import time
from pathlib import Path
from typing import Any

SERVICE_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = SERVICE_DIR.parents[2]
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

DOCS_ROOT = PROJECT_ROOT / "docs"
O5_DOC_DIR = DOCS_ROOT / "audits" / "知题O5知识场景平台实施文档"
PERF_DOC_DIR = DOCS_ROOT / "O5" / "performance"
DATA_DIR = PERF_DOC_DIR / "data"
LOGS_DIR = PERF_DOC_DIR / "logs"
RUNS_DIR = PROJECT_ROOT / ".runtime" / "o5_perf" / "runs"
SAMPLES_DIR = PROJECT_ROOT / ".runtime" / "o5_perf" / "samples"

REAL_PDF = O5_DOC_DIR / "2.初中物理课本 沪科版.pdf"
REAL_DOCX = O5_DOC_DIR / "1.北师大版 初中物理课本.docx"

MINILM_MODEL_DIR = PROJECT_ROOT / "products" / "cangqing" / "deploy" / "models" / "all-MiniLM-L6-v2" / "onnx"
BGE_MODEL_DIR = PROJECT_ROOT / ".runtime" / "models" / "bge-small-zh-v1.5" / "onnx"

TENANT = "default"
ACTOR = "bench-ops"
BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


def ensure_dirs() -> None:
    for path in (DATA_DIR, LOGS_DIR, RUNS_DIR, SAMPLES_DIR):
        path.mkdir(parents=True, exist_ok=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(name: str, payload: Any) -> Path:
    ensure_dirs()
    path = DATA_DIR / name
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return path


def read_json(name: str) -> Any:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 环境隔离
def reset_workdir(name: str) -> Path:
    ensure_dirs()
    workdir = RUNS_DIR / name
    if workdir.exists():
        shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True, exist_ok=True)
    return workdir


def setup_env(workdir: Path, *, db_url: str | None = None, fts_path: str | None = None) -> None:
    """设置隔离运行环境变量（必须在导入 Database 前调用）。"""
    import logging
    import warnings

    warnings.filterwarnings("ignore")
    # pypdf 对真实教材 PDF 会产生大量结构修复 warning，抑制以避免日志淹没与管道阻塞
    logging.basicConfig(level=logging.ERROR, format="%(levelname)s %(name)s %(message)s")
    for noisy in ("pypdf", "pypdf._reader", "chromadb", "httpx", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    os.environ["CQ_DB_URL"] = db_url or f"sqlite:///{workdir / 'o5.db'}"
    os.environ["CQ_DATA_DIR"] = str(workdir / "data")
    os.environ["CQ_KNOWLEDGE_STORAGE_DIR"] = str(workdir / "knowledge_storage")
    os.environ["CQ_KB_FTS_PATH"] = fts_path or str(workdir / "fts.db")
    os.environ["CQ_PRODUCT_TENANT"] = TENANT
    os.environ["CQ_TENANT_KEY"] = TENANT
    os.environ["CQ_KB_PDF_ENGINE"] = os.environ.get("CQ_KB_PDF_ENGINE", "auto")
    os.environ.pop("CQ_QDRANT_URL", None)
    os.environ.pop("CQ_MINERU_SERVICE_URL", None)
    os.environ.pop("CQ_MINERU_COMMAND", None)
    # 默认 PDF 页数上限 500；真实教材 548 页，本轮测试按配置显式放宽
    os.environ.setdefault("CQ_O5_KNOWLEDGE_MAX_PDF_PAGES", "600")


def init_db():
    from cangqing_product.runtime.storage.db import Database

    db = Database()
    db.init()
    return db


def configure_embedding(db, model: str) -> dict[str, Any]:
    """将测试库的 Embedding 配置为 miniLM / bge（不修改仓库默认配置）。"""
    from cangqing_product.runtime.kernel.knowledge.retrieval import RetrievalSettingsStore

    store = RetrievalSettingsStore(db)
    if model == "minilm":
        saved = store.save(
            embedding_provider="local_onnx",
            embedding_model="all-MiniLM-L6-v2",
            embedding_model_dir=str(MINILM_MODEL_DIR),
            embedding_max_tokens=256,
            embedding_dimension=384,
            embedding_pooling="mean",
            embedding_query_prefix="",
            embedding_model_version="sentence-transformers/all-MiniLM-L6-v2",
            vector_backend="chroma",
        )
    elif model == "bge":
        saved = store.save(
            embedding_provider="local_onnx",
            embedding_model="BAAI/bge-small-zh-v1.5",
            embedding_model_dir=str(BGE_MODEL_DIR),
            embedding_max_tokens=512,
            embedding_dimension=512,
            embedding_pooling="cls",
            embedding_query_prefix=BGE_QUERY_PREFIX,
            embedding_model_version="bge-small-zh-v1.5",
            vector_backend="chroma",
        )
    else:
        raise ValueError(f"unknown model {model}")
    return saved


def create_scope(db, *, scene_key: str = "physics-bench", base_key: str = "textbooks"):
    from cangqing_product import knowledge_scenes as scenes

    scene = scenes.create_scene(db, TENANT, ACTOR, {
        "scene_key": scene_key, "name": "初中物理教材性能基准",
    })
    base = scenes.create_base(db, TENANT, ACTOR, scene["id"], {
        "base_key": base_key, "name": "真实教材库",
    })
    return scene, base


def put_retrieval_mode(db, scene_id: str, base_id: str, mode: str, *, top_k: int = 10, candidate_k: int = 30) -> None:
    from cangqing_product import knowledge_scenes as scenes

    scenes.put_retrieval_config(
        db, TENANT, ACTOR, scene_id, base_id,
        {"mode": mode, "top_k": top_k, "candidate_k": candidate_k, "rrf_k": 60},
        reason=f"bench:{mode}",
    )


def upload_bytes(db, scene_id: str, base_id: str, file_name: str, raw: bytes, *, idem: str | None = None) -> dict[str, Any]:
    from cangqing_product import knowledge_scene_documents as docs

    return docs.upload_document(
        db, TENANT, ACTOR, scene_id, base_id,
        file_name=file_name, raw=raw, idempotency_key=idem,
    )


def ingest_file(
    db, scene_id: str, base_id: str, path: Path, *, idem: str | None = None,
    file_name: str | None = None, process: bool = True,
) -> dict[str, Any]:
    """真实入库：上传 → process_ingest_run，记录耗时与结果。"""
    from cangqing_product import knowledge_ingestion as ingestion
    from cangqing_product import knowledge_scene_documents as docs

    raw = path.read_bytes()
    t0 = time.perf_counter()
    up = upload_bytes(db, scene_id, base_id, file_name or path.name, raw, idem=idem)
    upload_s = time.perf_counter() - t0
    outcome: dict[str, Any] = {}
    proc_s = 0.0
    if process:
        t1 = time.perf_counter()
        outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
        proc_s = time.perf_counter() - t1
    run = docs.get_ingest_run(db, TENANT, up["ingest_run_id"]) or {}
    return {
        "upload": up,
        "outcome": outcome,
        "run": run,
        "upload_s": round(upload_s, 3),
        "process_s": round(proc_s, 3),
        "total_s": round(upload_s + proc_s, 3),
        "file_size": len(raw),
    }


def run_counts(db, scene_id: str, base_id: str, version_id: str) -> dict[str, Any]:
    """一致性计数：Chunk / Chroma 向量 / FTS 记录 / 存储对象。"""
    from cangqing_product.runtime.storage.chroma_store import chroma_collection_name, get_chroma_client
    from cangqing_product.runtime.storage.vector import get_vector_store
    from cangqing_product.runtime.kernel.knowledge import keyword_index

    chunk_count = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=? AND document_version_id=?",
        (TENANT, base_id, version_id),
    )[0][0] or 0)
    run_chunk_sum = int(db.query(
        "SELECT COALESCE(SUM(chunk_count),0) FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=?",
        (TENANT, base_id),
    )[0][0] or 0)
    base_rows = db.query("SELECT id, index_collection, index_embedding_profile FROM knowledge_base WHERE id=? AND tenant_id=?", (base_id, TENANT))
    collection = str(base_rows[0][1] or base_id) if base_rows else base_id
    vector_count = 0
    try:
        store = get_vector_store(db=db, tenant_id=TENANT)
        col = store._get_existing(collection)
        if col is not None:
            vector_count = int(col.count())
    except Exception as exc:  # noqa: BLE001
        vector_count = -1
    fts_count = 0
    try:
        fts_path = keyword_index.db_path(db)
        if fts_path.exists():
            import sqlite3

            conn = sqlite3.connect(str(fts_path))
            try:
                fts_count = int(conn.execute(
                    "SELECT COUNT(*) FROM knowledge_chunks WHERE collection=?",
                    (f"{TENANT}:{scene_id}:{base_id}",),
                ).fetchone()[0])
            finally:
                conn.close()
    except Exception:  # noqa: BLE001
        fts_count = -1
    storage_dir = Path(os.environ.get("CQ_KNOWLEDGE_STORAGE_DIR", ""))
    storage_files = 0
    storage_bytes = 0
    if storage_dir.exists():
        for p in storage_dir.rglob("*"):
            if p.is_file():
                storage_files += 1
                storage_bytes += p.stat().st_size
    return {
        "db_chunks_version": chunk_count,
        "db_chunks_base": run_chunk_sum,
        "chroma_vectors": vector_count,
        "fts_rows": fts_count,
        "storage_files": storage_files,
        "storage_bytes": storage_bytes,
        "collection": collection,
        "index_embedding_profile": str(base_rows[0][2] or "") if base_rows else "",
    }


# ---------------------------------------------------------------- 资源采样
class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def current_rss_mb() -> float:
    try:
        counters = _PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        psapi = ctypes.windll.psapi
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wt.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), wt.DWORD]
        psapi.GetProcessMemoryInfo.restype = wt.BOOL
        handle = kernel32.GetCurrentProcess()
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return round(counters.WorkingSetSize / (1024 * 1024), 2)
    except Exception:  # noqa: BLE001
        pass
    return 0.0


class ProcessSampler:
    """后台线程采样进程 WorkingSet 峰值与 CPU 时间。"""

    def __init__(self, interval: float = 0.2) -> None:
        self.interval = interval
        self.samples: list[float] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.cpu_start = 0.0
        self.wall_start = 0.0
        self.peak_rss = 0.0

    def _run(self) -> None:
        while not self._stop.is_set():
            rss = current_rss_mb()
            self.samples.append(rss)
            self.peak_rss = max(self.peak_rss, rss)
            self._stop.wait(self.interval)

    def start(self) -> "ProcessSampler":
        self.cpu_start = time.process_time()
        self.wall_start = time.perf_counter()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        wall = time.perf_counter() - self.wall_start
        cpu = time.process_time() - self.cpu_start
        return {
            "wall_s": round(wall, 3),
            "cpu_s": round(cpu, 3),
            "cpu_percent_avg": round((cpu / wall * 100.0), 1) if wall > 0 else 0.0,
            "peak_rss_mb": round(max(self.peak_rss, current_rss_mb()), 2),
            "avg_rss_mb": round(statistics.mean(self.samples), 2) if self.samples else 0.0,
            "samples": len(self.samples),
        }


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (len(ordered) - 1) * (p / 100.0)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return round(ordered[low] * (1 - frac) + ordered[high] * frac, 3)


def latency_stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "mean_ms": round(statistics.mean(values), 2),
        "median_ms": round(statistics.median(values), 2),
        "p50_ms": percentile(values, 50),
        "p95_ms": percentile(values, 95),
        "max_ms": round(max(values), 2),
        "min_ms": round(min(values), 2),
    }


def env_info() -> dict[str, Any]:
    import importlib.metadata as md

    def pkg(name: str) -> str:
        try:
            return md.version(name)
        except Exception:  # noqa: BLE001
            return "missing"

    def env_or_default(key: str, default: str) -> str:
        return os.environ.get(key, "") or default

    return {
        "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "cpu_note": "Intel(R) Core(TM) Ultra 5 225 / 10 cores / 10 logical processors (Win32_Processor)",
        "packages": {
            "onnxruntime": pkg("onnxruntime"),
            "rapidocr-onnxruntime": pkg("rapidocr-onnxruntime"),
            "chromadb": pkg("chromadb"),
            "pypdf": pkg("pypdf"),
            "pypdfium2": pkg("pypdfium2"),
            "python-docx": pkg("python-docx"),
            "openpyxl": pkg("openpyxl"),
            "numpy": pkg("numpy"),
            "tokenizers": pkg("tokenizers"),
            "psycopg": pkg("psycopg"),
        },
        "models": {
            "all-MiniLM-L6-v2": str(MINILM_MODEL_DIR),
            "BAAI/bge-small-zh-v1.5": str(BGE_MODEL_DIR),
        },
        "params": {
            "CQ_KB_ONNX_THREADS": env_or_default("CQ_KB_ONNX_THREADS", "(unset/auto)"),
            "CQ_KB_OCR_CONCURRENCY": env_or_default("CQ_KB_OCR_CONCURRENCY", "(default=1)"),
            "CQ_KB_EMBED_BATCH_SIZE": env_or_default("CQ_KB_EMBED_BATCH_SIZE", "(default=32)"),
            "CQ_BACKGROUND_JOB_CONCURRENCY": env_or_default("CQ_BACKGROUND_JOB_CONCURRENCY", "(default=2)"),
            "CQ_KB_OCR_DPI": env_or_default("CQ_KB_OCR_DPI", "(default=160)"),
            "CQ_KB_CHUNK_TARGET_CHARS": env_or_default("CQ_KB_CHUNK_TARGET_CHARS", "(auto by model)"),
            "CQ_KB_CHUNK_MAX_CHARS": env_or_default("CQ_KB_CHUNK_MAX_CHARS", "(auto by model)"),
            "CQ_O5_KNOWLEDGE_MAX_PDF_PAGES": env_or_default("CQ_O5_KNOWLEDGE_MAX_PDF_PAGES", "(default=500)"),
            "CQ_KB_PDF_ENGINE": env_or_default("CQ_KB_PDF_ENGINE", "auto"),
            "MinerU": "not deployed / not configured",
        },
    }


def normalize_text(text: str) -> str:
    return "".join(str(text or "").split()).replace("\u2003", "").replace("\u00a0", "").replace("\ufeff", "")


def match_quotes(text: str, quotes: list[str]) -> bool:
    haystack = normalize_text(text)
    for quote in quotes or []:
        needle = normalize_text(quote)
        if needle and needle in haystack:
            return True
    return False


def full_text_sha(path: Path) -> str:
    return sha256_file(path)
