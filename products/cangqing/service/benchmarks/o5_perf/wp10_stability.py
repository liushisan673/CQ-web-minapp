"""WP10-A：连续多文档入库稳定性（真实 SQLite + Chroma + FTS5 + RapidOCR + BGE）。

使用真实 SchedulerService.run_background_jobs 有界线程池（CQ_BACKGROUND_JOB_CONCURRENCY=2）
处理真实派生教材样本：PDF 原生 / 扫描 PDF / 混合 PDF / XLSX 交替连续入库，验证：
任务统计、耗时分布、CPU/峰值内存、Chunk/向量/FTS/存储一致性、幂等与重复处理。

用法：
  .venv/Scripts/python.exe -u benchmarks/o5_perf/wp10_stability.py
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from harness import (  # noqa: E402
    SAMPLES_DIR, TENANT, ProcessSampler, configure_embedding, create_scope,
    ensure_dirs, env_info, init_db, put_retrieval_mode, reset_workdir, setup_env,
    upload_bytes, write_json,
)


def _terminal(status: str) -> bool:
    return status in ("succeeded", "failed", "cancelled")


def _iso_diff(a: Any, b: Any) -> float:
    try:
        da = datetime.fromisoformat(str(a).replace("Z", "+00:00"))
        db_ = datetime.fromisoformat(str(b).replace("Z", "+00:00"))
        return round((db_ - da).total_seconds(), 3)
    except Exception:  # noqa: BLE001
        return 0.0


def _load_counts(db, scene_id: str, base_id: str) -> dict[str, Any]:
    from cangqing_product.runtime.kernel.knowledge import keyword_index
    from cangqing_product.runtime.storage.vector import get_vector_store

    base_row = db.query(
        "SELECT id, index_collection, index_embedding_profile FROM knowledge_base WHERE id=? AND tenant_id=?",
        (base_id, TENANT),
    )[0]
    collection = str(base_row[1] or base_row[0])
    store = get_vector_store(db=db, tenant_id=TENANT)
    col = store._get_existing(collection)
    chroma = int(col.count()) if col is not None else -1
    fts_path = keyword_index.db_path(db)
    fts = 0
    if fts_path.exists():
        import sqlite3

        conn = sqlite3.connect(str(fts_path))
        try:
            fts = int(conn.execute(
                "SELECT COUNT(*) FROM knowledge_chunks WHERE collection=?",
                (f"{TENANT}:{scene_id}:{base_id}",),
            ).fetchone()[0])
        finally:
            conn.close()
    db_chunks = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND scene_id=? AND knowledge_base_id=?",
        (TENANT, scene_id, base_id),
    )[0][0] or 0)
    return {
        "db_chunks": db_chunks,
        "chroma_vectors": chroma,
        "fts_rows": fts,
        "index_collection": collection,
        "index_embedding_profile": str(base_row[2] or ""),
    }


def main() -> None:
    ensure_dirs()
    workdir = reset_workdir("wp10_stability")
    os.environ["CQ_BACKGROUND_JOB_CONCURRENCY"] = "2"
    os.environ["CQ_KB_OCR_IMAGES"] = "0"
    os.environ["CQ_KB_CHUNK_TARGET_CHARS"] = "260"
    os.environ["CQ_KB_CHUNK_MAX_CHARS"] = "330"
    os.environ["CQ_KB_MAX_CHUNKS_PER_DOC"] = "20000"
    setup_env(workdir)
    info = env_info()
    db = init_db()
    configure_embedding(db, "bge")
    scene, base = create_scope(db, scene_key="wp10-stability", base_key="kb-main")
    put_retrieval_mode(db, scene["id"], base["id"], "hybrid", top_k=10, candidate_k=30)

    from cangqing_product import knowledge_ingestion as ingestion
    from cangqing_product import knowledge_runtime as runtime
    from cangqing_product import knowledge_scene_documents as docs
    from cangqing_product.runtime.services.scheduler_runtime import SchedulerService

    # 大小/类型交替：原生 PDF（小）→ 扫描 PDF（OCR 大）→ 原生 → 混合(OCR) → XLSX → 连续原生
    order = [
        "pdf_native_p20_29.pdf",
        "pdf_scan_p20_27.pdf",
        "pdf_native_p70_79.pdf",
        "pdf_mixed_p20_29.pdf",
        "real_docx_tables_derived.xlsx",
        "pdf_native_p118_127.pdf",
        "pdf_native_p190_199.pdf",
        "pdf_native_p220_229.pdf",
    ]
    uploads: list[dict[str, Any]] = []
    print("== 上传 8 份真实派生样本（进入 background_job 队列） ==", flush=True)
    for name in order:
        path = SAMPLES_DIR / name
        raw = path.read_bytes()
        t0 = time.perf_counter()
        up = upload_bytes(db, scene["id"], base["id"], name, raw)
        upload_s = time.perf_counter() - t0
        uploads.append({
            "file_name": name, "file_size": len(raw), "upload_s": round(upload_s, 3),
            **up,
        })
        print(f"  uploaded {name} size={len(raw)} in {upload_s:.2f}s", flush=True)

    scheduler = SchedulerService(db)
    sampler = ProcessSampler(interval=0.2)
    sampler.start()
    t0 = time.perf_counter()
    loop_rounds = 0
    submit_history: list[dict[str, int]] = []
    deadline = t0 + 900
    while time.perf_counter() < deadline:
        loop_rounds += 1
        res = scheduler.run_background_jobs()
        if res.get("submitted") or res.get("inflight"):
            submit_history.append({"round": loop_rounds, **res})
        rows = db.query(
            "SELECT id, status FROM knowledge_ingest_run WHERE tenant_id=? AND knowledge_base_id=?",
            (TENANT, base["id"]),
        )
        statuses = {str(r[0]): str(r[1]) for r in rows}
        if statuses and all(_terminal(s) for s in statuses.values()):
            break
        time.sleep(0.3)
    total_wall = time.perf_counter() - t0
    resources = sampler.stop()
    scheduler_runtime_inflight = len(scheduler._job_futures)

    print(f"== 连续入库结束 wall={total_wall:.1f}s rounds={loop_rounds} inflight={scheduler_runtime_inflight} ==", flush=True)

    per_run = []
    durations = []
    for up in uploads:
        run_rows = db.query(
            "SELECT id, status, stage, error_code, error_message, chunk_count, embedding_count, "
            "vector_indexed_count, fts_indexed_count, retrieval_health, total_pages, processed_pages, "
            "started_at, finished_at, created_at, embedding_profile "
            "FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
            (up["ingest_run_id"], TENANT),
        )
        r = run_rows[0] if run_rows else ()
        doc_rows = db.query(
            "SELECT status, current_version_id FROM knowledge_scene_document WHERE id=? AND tenant_id=?",
            (up["document_id"], TENANT),
        )
        run_duration = _iso_diff(r[12], r[13]) if r and r[12] and r[13] else 0.0
        # queued→started 等待时间与加工耗时分开记录
        wait_s = _iso_diff(r[14], r[12]) if r and r[14] and r[12] else 0.0
        item = {
            "file_name": up["file_name"],
            "file_size": up["file_size"],
            "ingest_run_id": up["ingest_run_id"],
            "document_id": up["document_id"],
            "version_id": up["version_id"],
            "status": r[1] if r else "",
            "stage": r[2] if r else "",
            "error_code": r[3] if r else "",
            "error_message": r[4] if r else "",
            "chunk_count": int(r[5] or 0) if r else 0,
            "embedding_count": int(r[6] or 0) if r else 0,
            "vector_indexed_count": int(r[7] or 0) if r else 0,
            "fts_indexed_count": int(r[8] or 0) if r else 0,
            "retrieval_health": r[9] if r else "",
            "total_pages": int(r[10] or 0) if r else 0,
            "processed_pages": int(r[11] or 0) if r else 0,
            "doc_status": doc_rows[0][0] if doc_rows else "",
            "processing_seconds": run_duration,
            "queue_wait_seconds": wait_s,
            "embedding_profile": r[15] if r else "",
        }
        per_run.append(item)
        if run_duration > 0:
            durations.append(run_duration)
        print(f"  {item['file_name']}: status={item['status']} chunks={item['chunk_count']} "
              f"proc={run_duration:.1f}s wait={wait_s:.1f}s pages={item['processed_pages']}/{item['total_pages']}", flush=True)

    counts = _load_counts(db, scene["id"], base["id"])
    sum_chunks = sum(x["chunk_count"] for x in per_run)
    sum_embed = sum(x["embedding_count"] for x in per_run)
    sum_vec = sum(x["vector_indexed_count"] for x in per_run)
    sum_fts = sum(x["fts_indexed_count"] for x in per_run)
    outbox_rows = db.query(
        "SELECT status, COUNT(*) FROM knowledge_index_outbox WHERE tenant_id=? AND knowledge_base_id=? GROUP BY status",
        (TENANT, base["id"]),
    )
    outbox = {str(r[0]): int(r[1]) for r in outbox_rows}
    storage_dir = Path(os.environ["CQ_KNOWLEDGE_STORAGE_DIR"])
    storage_files = sum(1 for p in storage_dir.rglob("*") if p.is_file()) if storage_dir.exists() else 0
    storage_bytes = sum(p.stat().st_size for p in storage_dir.rglob("*") if p.is_file()) if storage_dir.exists() else 0
    health = runtime.compute_base_health(db, TENANT, scene["id"], base["id"])

    # 抽检检索：每类教材一个真实问题
    probe_queries = [
        ("参考物是什么？", "参照物" if False else "什么是参照物"),
        ("声音是由什么产生的？", "声音是由什么产生的"),
        ("密度公式是什么？", "密度计算公式"),
        ("什么是机械效率？", "什么是机械效率"),
    ]
    probes = []
    for label, q in probe_queries:
        try:
            out = runtime.search_kb(db, TENANT, scene["id"], base["id"], q, top_k=5)
            top = (out.get("results") or [{}])[0]
            src = top.get("source") or {}
            probes.append({
                "query": q,
                "health": out.get("retrieval_health"),
                "mode": out.get("retrieval_mode"),
                "results": len(out.get("results") or []),
                "top_page": src.get("page_start"),
                "top_chapter": src.get("chapter_path", ""),
                "top_role": src.get("content_role", ""),
                "top_preview": str(top.get("text") or "")[:80],
            })
        except Exception as exc:  # noqa: BLE001
            probes.append({"query": q, "error": f"{type(exc).__name__}: {exc}"})

    consistency_checks = {
        "all_runs_succeeded": all(x["status"] == "succeeded" for x in per_run),
        "all_docs_ready": all(x["doc_status"] == "ready" for x in per_run),
        "chunk_rows_equal_run_sum": counts["db_chunks"] == sum_chunks,
        "chroma_equal_run_sum": counts["chroma_vectors"] == sum_chunks,
        "fts_equal_run_sum": counts["fts_rows"] == sum_chunks,
        "embedding_equal_chunks": sum_embed == sum_chunks,
        "vector_indexed_equal_chunks": sum_vec == sum_chunks,
        "fts_indexed_equal_chunks": sum_fts == sum_chunks,
        "outbox_all_succeeded": outbox.get("succeeded", 0) == len(per_run) and not outbox.get("pending"),
        "pdf_pages_processed": all(
            x["processed_pages"] == x["total_pages"] and x["total_pages"] > 0
            for x in per_run if x["file_name"].endswith(".pdf")
        ),
        "empty_chunk_docs": [x["file_name"] for x in per_run if x["chunk_count"] <= 0],
    }

    # 幂等：相同 Idempotency-Key 重复上传 + 重复执行已完成 run + 重复文档 new_version
    idem_results: dict[str, Any] = {}
    sample_path = SAMPLES_DIR / "pdf_native_p20_29.pdf"
    raw = sample_path.read_bytes()
    up1 = upload_bytes(db, scene["id"], base["id"], "idem_sample.pdf", raw, idem="wp10-idem-key-0001")
    up2 = upload_bytes(db, scene["id"], base["id"], "idem_sample.pdf", raw, idem="wp10-idem-key-0001")
    out1 = ingestion.process_ingest_run(db, TENANT, up1["ingest_run_id"])
    out_again = ingestion.process_ingest_run(db, TENANT, up1["ingest_run_id"])
    before = _load_counts(db, scene["id"], base["id"])
    out_again2 = ingestion.process_ingest_run(db, TENANT, up1["ingest_run_id"])
    after = _load_counts(db, scene["id"], base["id"])
    # 重复文档（同名同内容，默认 duplicate_mode=new_version）
    up_v2 = upload_bytes(db, scene["id"], base["id"], "idem_sample.pdf", raw)
    out_v2 = ingestion.process_ingest_run(db, TENANT, up_v2["ingest_run_id"])
    versions = docs.list_versions(db, TENANT, scene["id"], base["id"], up_v2["document_id"])
    after_v2 = _load_counts(db, scene["id"], base["id"])
    # 新版本提交后再次检索（只应返回当前版本）
    search_after_v2 = runtime.search_kb(db, TENANT, scene["id"], base["id"], "什么是参照物", top_k=5)
    idem_results = {
        "same_idempotency_key_replayed": bool(up2.get("replayed")),
        "same_ids": (up1["document_id"], up1["version_id"], up1["ingest_run_id"]) == (
            up2["document_id"], up2["version_id"], up2["ingest_run_id"]),
        "first_process": out1,
        "reprocess_completed_run": out_again,
        "reprocess_completed_run_second": out_again2,
        "counts_unchanged_after_reprocess": before == after,
        "new_version_upload": {
            "same_document": up_v2["document_id"] == up1["document_id"],
            "new_version_id": up_v2["version_id"] != up1["version_id"],
            "process_outcome": out_v2,
            "versions": [{"version_no": v.get("version_no"), "status": v.get("status")} for v in versions],
            "counts_before_v2": before,
            "counts_after_v2": after_v2,
            "search_after_v2_health": search_after_v2.get("retrieval_health"),
            "search_after_v2_top_doc_version": ((search_after_v2.get("results") or [{}])[0].get("source") or {}).get("document_version_id"),
            "search_after_v2_returns_new_version": (
                ((search_after_v2.get("results") or [{}])[0].get("source") or {}).get("document_version_id") == up_v2["version_id"]
            ),
        },
    }

    payload = {
        "env": info,
        "params": {
            "CQ_BACKGROUND_JOB_CONCURRENCY": "2",
            "embedding": "BAAI/bge-small-zh-v1.5",
            "chunk_target_chars": "260",
            "chunk_max_chars": "330",
            "CQ_KB_OCR_IMAGES": "0 (DOCX not in this batch)",
        },
        "documents": per_run,
        "summary": {
            "total_tasks": len(per_run),
            "succeeded": sum(1 for x in per_run if x["status"] == "succeeded"),
            "failed": sum(1 for x in per_run if x["status"] == "failed"),
            "skipped": 0,
            "total_wall_seconds": round(total_wall, 2),
            "processing_seconds_avg": round(sum(durations) / max(1, len(durations)), 2),
            "processing_seconds_p95": round(sorted(durations)[int(0.95 * (len(durations) - 1))], 2) if durations else 0,
            "processing_seconds_sum": round(sum(durations), 2),
            "parallel_speedup_vs_serial": round(sum(durations) / max(1.0, total_wall), 2),
            "scheduler_rounds": loop_rounds,
            "resources": resources,
            "storage_files": storage_files,
            "storage_bytes": storage_bytes,
            "retrieval_health": health,
        },
        "data_counts": {
            "run_sum": {"chunks": sum_chunks, "embeddings": sum_embed, "vectors": sum_vec, "fts": sum_fts},
            "actual": counts,
            "outbox": outbox,
        },
        "consistency_checks": consistency_checks,
        "search_probes": probes,
        "idempotency_and_versioning": idem_results,
        "notes": [
            "每个文件 processing_seconds 为 ingest_run.started_at→finished_at（实际加工耗时），并发度 2 下两者可能重叠，因此 parallel_speedup_vs_serial > 1 表示并发执行。",
            "幂等/版本测试在初始一致性统计之后追加，不影响初始 8 文档一致性结论。",
        ],
    }
    out = write_json("wp10_stability.json", payload)
    print("WROTE", out)
    print("checks:", json.dumps(consistency_checks, ensure_ascii=False), flush=True)
    print("idem:", json.dumps({k: v for k, v in idem_results.items() if k not in ("new_version_upload",)}, ensure_ascii=False), flush=True)
    db.close()


if __name__ == "__main__":
    main()
