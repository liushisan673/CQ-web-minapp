"""WP08：Embedding 检索质量与性能对比（MiniLM vs BGE-small-zh-v1.5）。

每个模型在独立进程、独立工作目录执行真实入库（真实 SQLite + Chroma + FTS5 + ONNX），
使用相同教材、相同 Chunker 参数、相同问题集、相同 TopK / RRF 参数。

用法：
  .venv/Scripts/python.exe benchmarks/o5_perf/wp08_retrieval_eval.py minilm
  .venv/Scripts/python.exe benchmarks/o5_perf/wp08_retrieval_eval.py bge
  .venv/Scripts/python.exe benchmarks/o5_perf/wp08_retrieval_eval.py summarize
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

from harness import (  # noqa: E402
    DATA_DIR, REAL_DOCX, REAL_PDF, TENANT, ProcessSampler, configure_embedding,
    create_scope, ensure_dirs, env_info, ingest_file, init_db, latency_stats,
    match_quotes, normalize_text, percentile, put_retrieval_mode, read_json,
    reset_workdir, run_counts, setup_env, write_json,
)

CHUNK_TARGET = "260"
CHUNK_MAX = "330"
TOP_K = 10
CANDIDATE_K = 30
RRF_K = 60


def load_questions() -> list[dict[str, Any]]:
    path = DATA_DIR / "questions.json"
    return json.loads(path.read_text(encoding="utf-8"))["questions"]


def _load_chunks(db, base_id: str, version_ids: list[str]) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT id, kind, heading_path, locator, text, metadata, document_version_id "
        "FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=? ORDER BY chunk_no ASC",
        (TENANT, base_id),
    )
    out = []
    for cid, kind, heading_path, locator, text, meta_raw, version_id in rows:
        try:
            meta = json.loads(meta_raw or "{}")
        except Exception:  # noqa: BLE001
            meta = {}
        out.append({
            "chunk_id": str(cid), "kind": str(kind or "text"), "heading_path": str(heading_path or ""),
            "locator": str(locator or ""), "text": str(text or ""), "metadata": meta,
            "version_id": str(version_id or ""),
        })
    return out


def _annotate_questions(questions: list[dict[str, Any]], chunks: list[dict[str, Any]]) -> dict[str, Any]:
    report = {"matched": 0, "unmatched": [], "multi_chunk": [], "page_fallback": []}
    for q in questions:
        quotes = q.get("evidence_quotes") or []
        matched = [c["chunk_id"] for c in chunks if match_quotes(c["text"], quotes)]
        if not matched and q.get("expected_page"):
            # 章节定位类问题：标题块不进入 chunk 正文，以“证据页码覆盖的 chunk”作为结构化真值
            page = int(q["expected_page"])
            matched = []
            for c in chunks:
                src = (c.get("metadata") or {}).get("_source") or {}
                start = int(src.get("page_start") or 0)
                end = int(src.get("page_end") or start)
                if start and end and start <= page <= end:
                    matched.append(c["chunk_id"])
            if matched:
                report["page_fallback"].append(q["question_id"])
        q["expected_relevant_chunk_ids"] = matched
        q["ground_truth_method"] = (
            "evidence_quote" if matched and q["question_id"] not in report["page_fallback"]
            else ("page_range" if matched else "unmatched")
        )
        if matched:
            report["matched"] += 1
            if len(matched) > 5:
                report["multi_chunk"].append({"question_id": q["question_id"], "count": len(matched)})
        else:
            report["unmatched"].append({"question_id": q["question_id"], "quotes": quotes})
    return report


def _chapter_keys(expected: str) -> list[str]:
    parts = normalize_text(expected)
    keys = []
    # 章号（第一章 / 第二章 ...）与章节标题
    if "章" in parts:
        keys.append(parts.split("章")[0] + "章")
        rest = parts.split("章", 1)[1]
        if rest:
            keys.append(rest)
    else:
        keys.append(parts)
    return [k for k in keys if k]


def _chapter_hit(results: list[dict[str, Any]], expected: str, k: int = 5) -> bool:
    if not expected:
        return False
    keys = _chapter_keys(expected)
    for item in results[:k]:
        src = item.get("source") or {}
        hay = normalize_text(src.get("chapter_path") or "") + normalize_text(src.get("heading_path") or "")
        if any(key in hay for key in keys):
            return True
    return False


def _page_hit(results: list[dict[str, Any]], expected_page: int | None, k: int = 5) -> bool:
    if expected_page is None:
        return False
    for item in results[:k]:
        src = item.get("source") or {}
        start = src.get("page_start")
        end = src.get("page_end") or start
        if start and end and int(start) <= int(expected_page) <= int(end):
            return True
    return False


def _role_hit(results: list[dict[str, Any]], expected_role: str, k: int = 5) -> bool:
    if not expected_role or expected_role == "content":
        # content 为默认角色：有结果即命中（单独统计非 content 角色）
        return bool(results[:k]) if expected_role == "content" else False
    for item in results[:k]:
        src = item.get("source") or {}
        role = str(src.get("content_role") or "")
        kind = str(src.get("kind") or "")
        if role == expected_role:
            return True
        if expected_role == "table" and kind == "table":
            return True
        if expected_role == "figure" and kind == "figure":
            return True
    return False


def _evaluate(results: list[dict[str, Any]], q: dict[str, Any], expected_ids: set[str]) -> dict[str, Any]:
    rank = None
    for idx, item in enumerate(results[:10], start=1):
        cid = str(item.get("chunk_id") or "")
        if cid in expected_ids or match_quotes(item.get("text") or "", q.get("evidence_quotes") or []):
            rank = idx
            break
    return {
        "rank": rank,
        "hit1": rank is not None and rank <= 1,
        "hit3": rank is not None and rank <= 3,
        "hit5": rank is not None and rank <= 5,
        "hit10": rank is not None and rank <= 10,
        "reciprocal_rank": (1.0 / rank) if rank else 0.0,
        "chapter_hit5": _chapter_hit(results, q.get("expected_chapter") or ""),
        "page_hit5": _page_hit(results, q.get("expected_page")),
        "role_hit5": _role_hit(results, q.get("expected_content_role") or "", 5),
    }


def _aggregate(per_question: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(per_question)
    def rate(key: str, qs: list[dict[str, Any]] | None = None) -> float:
        items = qs if qs is not None else per_question
        return round(sum(1 for x in items if x["metrics"].get(key)) / max(1, len(items)), 4)

    pdf_qs = [x for x in per_question if x["document"] == "pdf"]
    docx_qs = [x for x in per_question if x["document"] == "docx"]
    out = {
        "questions": n,
        "recall_at_1": rate("hit1"),
        "recall_at_3": rate("hit3"),
        "recall_at_5": rate("hit5"),
        "recall_at_10": rate("hit10"),
        "mrr_at_10": round(sum(x["metrics"]["reciprocal_rank"] for x in per_question) / max(1, n), 4),
        "top1_hit_rate": rate("hit1"),
        "chapter_hit_rate_at_5": rate("chapter_hit5"),
        "page_hit_rate_at_5": rate("page_hit5"),
        "role_hit_rate_at_5": rate("role_hit5"),
        "by_document": {
            "pdf": {
                "questions": len(pdf_qs),
                "recall_at_1": rate("hit1", pdf_qs),
                "recall_at_5": rate("hit5", pdf_qs),
                "recall_at_10": rate("hit10", pdf_qs),
                "mrr_at_10": round(sum(x["metrics"]["reciprocal_rank"] for x in pdf_qs) / max(1, len(pdf_qs)), 4),
                "chapter_hit_rate_at_5": rate("chapter_hit5", pdf_qs),
                "page_hit_rate_at_5": rate("page_hit5", pdf_qs),
                "role_hit_rate_at_5": rate("role_hit5", pdf_qs),
            },
            "docx": {
                "questions": len(docx_qs),
                "recall_at_1": rate("hit1", docx_qs),
                "recall_at_5": rate("hit5", docx_qs),
                "recall_at_10": rate("hit10", docx_qs),
                "mrr_at_10": round(sum(x["metrics"]["reciprocal_rank"] for x in docx_qs) / max(1, len(docx_qs)), 4),
                "chapter_hit_rate_at_5": rate("chapter_hit5", docx_qs),
                "role_hit_rate_at_5": rate("role_hit5", docx_qs),
            },
        },
        "by_type": {},
    }
    types = sorted({x["question_type"] for x in per_question})
    for qtype in types:
        qs = [x for x in per_question if x["question_type"] == qtype]
        out["by_type"][qtype] = {
            "questions": len(qs),
            "recall_at_1": rate("hit1", qs),
            "recall_at_5": rate("hit5", qs),
            "recall_at_10": rate("hit10", qs),
            "mrr_at_10": round(sum(x["metrics"]["reciprocal_rank"] for x in qs) / max(1, len(qs)), 4),
        }
    return out


def _run_queries(db, scene_id: str, base_id: str, questions: list[dict], mode: str, model_key: str) -> dict[str, Any]:
    from cangqing_product import knowledge_runtime as runtime
    from cangqing_product.runtime.kernel.llm.embeddings import get_embedding_model
    from cangqing_product.runtime.storage.vector import get_vector_store
    from cangqing_product.runtime.kernel.knowledge import keyword_index

    put_retrieval_mode(db, scene_id, base_id, mode, top_k=TOP_K, candidate_k=CANDIDATE_K)
    model = get_embedding_model(db)
    store = get_vector_store(db=db, tenant_id=TENANT)
    base_row = db.query("SELECT id, index_collection FROM knowledge_base WHERE id=? AND tenant_id=?", (base_id, TENANT))[0]
    collection = str(base_row[1] or base_row[0])
    fts_collection = f"{TENANT}:{scene_id}:{base_id}"

    # 预热
    for q in questions[:5]:
        runtime.search_kb(db, TENANT, scene_id, base_id, q["question"])

    per_query: list[dict[str, Any]] = []
    latencies_total: list[float] = []
    latencies_vector: list[float] = []
    latencies_keyword: list[float] = []
    latencies_fuse_other: list[float] = []
    latencies_embed: list[float] = []
    latencies_store: list[float] = []
    latencies_fts_direct: list[float] = []

    # 组件单独计时（真实调用，使用真实 collection / FTS）
    for q in questions:
        query = q["question"]
        t0 = time.perf_counter()
        vec = model.embed_query([query])[0]
        latencies_embed.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        store.search(collection, vec, top_k=CANDIDATE_K)
        latencies_store.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        keyword_index.search(db, fts_collection, query, top_k=CANDIDATE_K)
        latencies_fts_direct.append((time.perf_counter() - t0) * 1000)

    # 正式检索：正序 + 逆序两轮，降低缓存/顺序影响
    passes = [list(questions), list(reversed(questions))]
    records: dict[str, list[dict]] = {q["question_id"]: [] for q in questions}
    for pass_index, pass_qs in enumerate(passes):
        for q in pass_qs:
            out = runtime.search_kb(db, TENANT, scene_id, base_id, q["question"], top_k=TOP_K)
            trace = out.get("trace") or {}
            results = out.get("results") or []
            expected_ids = set(q.get("expected_relevant_chunk_ids") or [])
            metrics = _evaluate(results, q, expected_ids)
            elapsed = float(trace.get("elapsed_ms") or 0.0)
            vec_ms = float(trace.get("vector_ms") or 0.0)
            kw_ms = float(trace.get("keyword_ms") or 0.0)
            latencies_total.append(elapsed)
            latencies_vector.append(vec_ms)
            latencies_keyword.append(kw_ms)
            latencies_fuse_other.append(max(0.0, elapsed - vec_ms - kw_ms))
            top = results[0] if results else {}
            src = top.get("source") or {}
            records[q["question_id"]].append({
                "pass": pass_index,
                "metrics": metrics,
                "elapsed_ms": round(elapsed, 2),
                "vector_ms": round(vec_ms, 2),
                "keyword_ms": round(kw_ms, 2),
                "retrieval_mode": out.get("retrieval_mode"),
                "retrieval_health": out.get("retrieval_health"),
                "top1": {
                    "chunk_id": top.get("chunk_id", ""),
                    "score": top.get("score"),
                    "page_start": src.get("page_start"),
                    "page_end": src.get("page_end"),
                    "chapter_path": src.get("chapter_path", ""),
                    "content_role": src.get("content_role", ""),
                    "kind": src.get("kind", ""),
                    "text_preview": str(top.get("text") or "")[:160],
                },
                "top5": [
                    {
                        "rank": i + 1,
                        "chunk_id": r.get("chunk_id", ""),
                        "score": r.get("score"),
                        "page_start": (r.get("source") or {}).get("page_start"),
                        "chapter_path": (r.get("source") or {}).get("chapter_path", ""),
                        "content_role": (r.get("source") or {}).get("content_role", ""),
                        "kind": (r.get("source") or {}).get("kind", ""),
                        "text_preview": str(r.get("text") or "")[:120],
                    }
                    for i, r in enumerate(results[:5])
                ],
            })

    # 两条 pass 合并成每题（取两轮中更优 rank 记质量，耗时用全部样本）
    merged: list[dict[str, Any]] = []
    for q in questions:
        recs = records[q["question_id"]]
        best = min(recs, key=lambda r: (r["metrics"]["rank"] is None, r["metrics"]["rank"] or 99))
        ranks = [r["metrics"]["rank"] for r in recs if r["metrics"]["rank"] is not None]
        merged.append({
            "question_id": q["question_id"],
            "document": q["document"],
            "question_type": q["question_type"],
            "question": q["question"],
            "expected_chapter": q.get("expected_chapter"),
            "expected_page": q.get("expected_page"),
            "expected_content_role": q.get("expected_content_role"),
            "expected_relevant_chunk_ids": q.get("expected_relevant_chunk_ids"),
            "metrics": best["metrics"],
            "ranks_by_pass": [r["metrics"]["rank"] for r in recs],
            "pass_detail": recs,
        })

    return {
        "model": model_key,
        "mode": mode,
        "summary": _aggregate(merged),
        "latency": {
            "total_ms": latency_stats(latencies_total),
            "vector_path_ms": latency_stats(latencies_vector),
            "keyword_path_ms": latency_stats(latencies_keyword),
            "rrf_fusion_and_overhead_ms": latency_stats(latencies_fuse_other),
            "embed_query_ms": latency_stats(latencies_embed),
            "chroma_search_ms": latency_stats(latencies_store),
            "fts_search_ms": latency_stats(latencies_fts_direct),
        },
        "per_question": merged,
    }


def _model_smoke_bench(db, chunks: list[dict[str, Any]], model_key: str) -> dict[str, Any]:
    """真实模型：短文本 / 长文本 / 批量吞吐 / 索引一致性。"""
    from cangqing_product.runtime.kernel.llm.embeddings import embedding_profile, get_embedding_model

    model = get_embedding_model(db)
    profile = embedding_profile(db)
    model.embed_query(["预热查询"])  # 加载 ONNX
    # 单条短查询耗时
    short_lat = []
    for _ in range(20):
        t0 = time.perf_counter()
        model.embed_query(["密度与质量的关系是什么？"])
        short_lat.append((time.perf_counter() - t0) * 1000)
    # 长文本单条
    long_text = "物理" * 900
    t0 = time.perf_counter()
    model.embed_documents([long_text])
    long_s = time.perf_counter() - t0
    # 批量吞吐（真实 chunk 前 96 条，batch 32）
    sample = [c["text"] for c in chunks[:96]]
    batch_size = 32
    t0 = time.perf_counter()
    total_batches = 0
    for start in range(0, len(sample), batch_size):
        model.embed_documents(sample[start:start + batch_size])
        total_batches += 1
    batch_s = time.perf_counter() - t0
    # 确定性
    v1 = model.embed_documents(["函数单调性的判断方法"])
    v2 = model.embed_documents(["函数单调性的判断方法"])
    same = v1[0] == v2[0]
    norm = sum(x * x for x in v1[0]) ** 0.5
    return {
        "profile": profile,
        "dim": len(v1[0]),
        "deterministic": same,
        "l2_norm": round(norm, 6),
        "query_short_ms": latency_stats(short_lat),
        "long_text_1800chars_s": round(long_s, 3),
        "batch_chunks": len(sample),
        "batch_size": batch_size,
        "batch_total_s": round(batch_s, 3),
        "chunks_per_second": round(len(sample) / batch_s, 2) if batch_s > 0 else 0,
        "ms_per_chunk": round(batch_s * 1000 / max(1, len(sample)), 2),
        "batches": total_batches,
    }


def run_model(model_key: str) -> None:
    ensure_dirs()
    workdir = reset_workdir(f"wp08_{model_key}")
    os.environ["CQ_KB_CHUNK_TARGET_CHARS"] = CHUNK_TARGET
    os.environ["CQ_KB_CHUNK_MAX_CHARS"] = CHUNK_MAX
    os.environ["CQ_KB_CHUNK_OVERLAP_CHARS"] = "40"
    os.environ["CQ_KB_TABLE_ROWS_PER_CHUNK"] = "10"
    os.environ["CQ_KB_OCR_IMAGES"] = "0"  # WP08 关注检索语料，DOCX 图片 OCR 在 WP09 单独抽样测试
    # 大型图文教材（945 图 + 81 表）默认 max_chunks=2000 会在约 40% 处截断，本轮显式放宽以覆盖完整教材
    os.environ["CQ_KB_MAX_CHUNKS_PER_DOC"] = "20000"
    setup_env(workdir)
    info = env_info()
    print(f"[{model_key}] workdir={workdir}")
    db = init_db()
    saved_embedding = configure_embedding(db, model_key)
    scene, base = create_scope(db)
    put_retrieval_mode(db, scene["id"], base["id"], "hybrid", top_k=TOP_K, candidate_k=CANDIDATE_K)

    ingest_results: dict[str, Any] = {}
    sampler = ProcessSampler(interval=0.25)
    sampler.start()
    for label, path in (("pdf", REAL_PDF), ("docx", REAL_DOCX)):
        print(f"[{model_key}] ingesting {label} ...", flush=True)
        res = ingest_file(db, scene["id"], base["id"], path)
        run = res["run"]
        ingest_results[label] = {
            "file_name": path.name,
            "file_size": res["file_size"],
            "upload_s": res["upload_s"],
            "process_s": res["process_s"],
            "total_s": res["total_s"],
            "status": run.get("status"),
            "stage": run.get("stage"),
            "error_code": run.get("error_code"),
            "error_message": run.get("error_message"),
            "chunk_count": run.get("chunk_count"),
            "embedding_count": run.get("embedding_count"),
            "vector_indexed_count": run.get("vector_indexed_count"),
            "fts_indexed_count": run.get("fts_indexed_count"),
            "total_pages": run.get("total_pages"),
            "processed_pages": run.get("processed_pages"),
            "retrieval_health": run.get("retrieval_health"),
            "embedding_profile": run.get("embedding_profile"),
            "parser": (run.get("parser_result") or {}).get("parser"),
            "warnings": (run.get("parser_result") or {}).get("warnings"),
            "structured": (run.get("parser_result") or {}).get("structured"),
        }
        print(f"[{model_key}] {label} -> status={run.get('status')} chunks={run.get('chunk_count')} "
              f"process_s={res['process_s']} err={run.get('error_code')}", flush=True)
    ingest_sampler = sampler.stop()

    chunks = _load_chunks(db, base["id"], [])
    # 每个文档版本分别统计数量
    doc_consistency = {}
    run_rows = db.query(
        "SELECT r.id, r.document_version_id, r.chunk_count, r.embedding_count, r.vector_indexed_count, r.fts_indexed_count "
        "FROM knowledge_ingest_run r JOIN knowledge_scene_document d ON d.id=r.document_id "
        "WHERE r.tenant_id=? AND r.knowledge_base_id=? ORDER BY r.created_at ASC",
        (TENANT, base["id"]),
    )
    for row in run_rows:
        run_id, version_id, c_count, e_count, v_count, f_count = row
        doc_row = db.query(
            "SELECT file_name FROM knowledge_scene_document d JOIN knowledge_ingest_run r ON r.document_id=d.id WHERE r.id=?",
            (run_id,),
        )
        file_name = str(doc_row[0][0]) if doc_row else run_id
        db_chunks = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
            (TENANT, version_id),
        )[0][0] or 0)
        fts_rows = int(db.query("SELECT COUNT(*) FROM knowledge_ingest_run WHERE id=?", (run_id,))[0][0] or 0)
        doc_consistency[file_name] = {
            "version_id": version_id,
            "run_chunk_count": c_count,
            "db_chunk_rows": db_chunks,
            "embedding_count": e_count,
            "vector_indexed_count": v_count,
            "fts_indexed_count": f_count,
        }
    # Chroma 总向量与 FTS 各自核对
    from cangqing_product.runtime.storage.chroma_store import chroma_collection_name, get_chroma_client
    from cangqing_product.runtime.kernel.knowledge import keyword_index

    base_row = db.query("SELECT index_collection FROM knowledge_base WHERE id=? AND tenant_id=?", (base["id"], TENANT))[0]
    collection = str(base_row[0] or base["id"])
    client = get_chroma_client(workdir / "chroma")
    try:
        chroma_count = int(client.get_collection(chroma_collection_name(collection)).count())
    except Exception:
        # Chroma 集合需要 embedding_function 校验，改用内部缓存 store
        from cangqing_product.runtime.storage.vector import get_vector_store
        store = get_vector_store(db=db, tenant_id=TENANT)
        col = store._get_existing(collection)
        chroma_count = int(col.count()) if col is not None else -1
    fts_total = 0
    fts_path = keyword_index.db_path(db)
    if fts_path.exists():
        import sqlite3

        conn = sqlite3.connect(str(fts_path))
        try:
            fts_total = int(conn.execute(
                "SELECT COUNT(*) FROM knowledge_chunks WHERE collection=?",
                (f"{TENANT}:{scene['id']}:{base['id']}",),
            ).fetchone()[0])
        finally:
            conn.close()

    print(f"[{model_key}] chunks={len(chunks)} chroma={chroma_count} fts={fts_total}", flush=True)
    model_bench = _model_smoke_bench(db, chunks, model_key)
    print(f"[{model_key}] model bench: {model_bench['chunks_per_second']} chunks/s, dim={model_bench['dim']}", flush=True)

    questions = load_questions()
    annotation = _annotate_questions(questions, chunks)
    print(f"[{model_key}] annotated matched={annotation['matched']}/{len(questions)} unmatched={annotation['unmatched']}", flush=True)

    eval_start = time.perf_counter()
    query_sampler = ProcessSampler(interval=0.25)
    query_sampler.start()
    mode_results: dict[str, Any] = {}
    for mode in ("vector", "hybrid"):
        print(f"[{model_key}] evaluating mode={mode} ...", flush=True)
        mode_results[mode] = _run_queries(db, scene["id"], base["id"], questions, mode, model_key)
    query_sampler_stats = query_sampler.stop()

    payload = {
        "model_key": model_key,
        "env": info,
        "config": {
            "chunk_target_chars": CHUNK_TARGET,
            "chunk_max_chars": CHUNK_MAX,
            "chunk_overlap_chars": "40",
            "table_rows_per_chunk": "10",
            "top_k": TOP_K,
            "candidate_k": CANDIDATE_K,
            "rrf_k": RRF_K,
            "embedding": saved_embedding["embedding"],
            "ocr_images": "0 (DOCX)",
        },
        "ingestion": ingest_results,
        "ingestion_resources": ingest_sampler,
        "corpus": {
            "chunks": len(chunks),
            "chunks_by_kind": _count_by(chunks, "kind"),
            "chroma_vectors": chroma_count,
            "fts_rows": fts_total,
            "consistency": doc_consistency,
        },
        "model_bench": model_bench,
        "annotation": annotation,
        "query_resources": query_sampler_stats,
        "evaluation_seconds": round(time.perf_counter() - eval_start, 2),
        "modes": mode_results,
    }
    out = write_json(f"wp08_{model_key}.json", payload)
    print("WROTE", out)
    # 把带 expected_relevant_chunk_ids 的标注也单独存档（每模型各自 chunk id）
    write_json(f"wp08_questions_annotated_{model_key}.json", questions)
    db.close()


def _count_by(items: list[dict[str, Any]], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        value = str(item.get(key) or "")
        out[value] = out.get(value, 0) + 1
    return out


def summarize() -> None:
    """汇总两模型结果生成对比摘要 JSON（供报告引用）。"""
    ensure_dirs()
    data = {}
    for key in ("minilm", "bge"):
        path = DATA_DIR / f"wp08_{key}.json"
        if path.exists():
            data[key] = read_json(f"wp08_{key}.json")
    if len(data) < 2:
        print("missing model results:", list(data))
        return
    summary: dict[str, Any] = {"models": {}, "comparison": {}}
    for key, payload in data.items():
        entry = {
            "embedding_profile": payload["model_bench"]["profile"],
            "model_bench": payload["model_bench"],
            "ingestion": {
                k: {kk: v[kk] for kk in ("status", "process_s", "chunk_count", "error_code")}
                for k, v in payload["ingestion"].items()
            },
            "ingestion_resources": payload["ingestion_resources"],
            "corpus": payload["corpus"],
            "modes": {
                mode: {
                    "summary": payload["modes"][mode]["summary"],
                    "latency": payload["modes"][mode]["latency"],
                }
                for mode in ("vector", "hybrid")
            },
        }
        summary["models"][key] = entry
    for mode in ("vector", "hybrid"):
        m = data["minilm"]["modes"][mode]["summary"]
        b = data["bge"]["modes"][mode]["summary"]
        summary["comparison"][mode] = {
            "recall_at_1_delta": round(b["recall_at_1"] - m["recall_at_1"], 4),
            "recall_at_5_delta": round(b["recall_at_5"] - m["recall_at_5"], 4),
            "recall_at_10_delta": round(b["recall_at_10"] - m["recall_at_10"], 4),
            "mrr_at_10_delta": round(b["mrr_at_10"] - m["mrr_at_10"], 4),
            "chapter_hit_rate_at_5_delta": round(b["chapter_hit_rate_at_5"] - m["chapter_hit_rate_at_5"], 4),
            "page_hit_rate_at_5_delta": round(b["page_hit_rate_at_5"] - m["page_hit_rate_at_5"], 4),
            "role_hit_rate_at_5_delta": round(b["role_hit_rate_at_5"] - m["role_hit_rate_at_5"], 4),
        }
    # 典型成功/失败案例（每题两模型结果）
    cases = []
    bge_q = {x["question_id"]: x for x in data["bge"]["modes"]["hybrid"]["per_question"]}
    mini_q = {x["question_id"]: x for x in data["minilm"]["modes"]["hybrid"]["per_question"]}
    for qid in bge_q:
        bq = bge_q[qid]
        mq = mini_q.get(qid, {})
        cases.append({
            "question_id": qid,
            "question_type": bq["question_type"],
            "question": bq["question"],
            "minilm_rank": (mq.get("metrics") or {}).get("rank"),
            "bge_rank": (bq.get("metrics") or {}).get("rank"),
            "minilm_top1": ((mq.get("pass_detail") or [{}])[0].get("top1") or {}),
            "bge_top1": ((bq.get("pass_detail") or [{}])[0].get("top1") or {}),
        })
    summary["cases"] = cases
    out = write_json("wp08_summary.json", summary)
    print("WROTE", out)
    for mode in ("vector", "hybrid"):
        print("==", mode, "==")
        for key in ("minilm", "bge"):
            s = summary["models"][key]["modes"][mode]["summary"]
            lat = summary["models"][key]["modes"][mode]["latency"]["total_ms"]
            print(f"  {key}: R@1={s['recall_at_1']} R@5={s['recall_at_5']} R@10={s['recall_at_10']} "
                  f"MRR={s['mrr_at_10']} chapter@5={s['chapter_hit_rate_at_5']} page@5={s['page_hit_rate_at_5']} "
                  f"role@5={s['role_hit_rate_at_5']} mean_ms={lat.get('mean_ms')} p95={lat.get('p95_ms')}")


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "minilm"
    if action == "summarize":
        summarize()
    elif action in ("minilm", "bge"):
        run_model(action)
    else:
        print("usage: wp08_retrieval_eval.py [minilm|bge|summarize]")
