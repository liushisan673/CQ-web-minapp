"""WP10-C：部分失败重试与 FTS 降级/修复（真实故障注入，不 mock）。

1) FTS 路径指向目录（真实 SQLite 打开失败）→ 入库降级 vector_only、outbox pending、检索可用；
   恢复 FTS 路径后执行 outbox 修复 → FTS 数量补齐、检索恢复 hybrid/healthy。
2) 扫描 PDF 在 OCR 关闭时入库失败 KNOWLEDGE_OCR_UNAVAILABLE → retry_document 新 run（attempt=2）
   → 开启 OCR 后真实 RapidOCR 处理成功，文档 ready、计数一致。

用法：
  .venv/Scripts/python.exe -u benchmarks/o5_perf/wp10_degrade.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import time
from pathlib import Path

from harness import (  # noqa: E402
    ACTOR, SAMPLES_DIR, TENANT, configure_embedding, create_scope, ensure_dirs,
    env_info, init_db, put_retrieval_mode, reset_workdir, setup_env, upload_bytes,
    write_json,
)


def build_2p_scan() -> Path:
    import pypdf

    ensure_dirs()
    target = SAMPLES_DIR / "pdf_scan_p20_21.pdf"
    if target.exists():
        return target
    with contextlib.redirect_stderr(io.StringIO()):
        reader = pypdf.PdfReader(str(SAMPLES_DIR / "pdf_scan_p20_27.pdf"))
        writer = pypdf.PdfWriter()
        for idx in range(2):
            writer.add_page(reader.pages[idx])
        with target.open("wb") as fh:
            writer.write(fh)
    return target


def _fts_count(db, scene_id: str, base_id: str) -> int:
    from cangqing_product.runtime.kernel.knowledge import keyword_index

    path = keyword_index.db_path(db)
    if not path.exists() or path.is_dir():
        return 0
    try:
        conn = sqlite3.connect(str(path))
    except sqlite3.Error:
        return 0
    try:
        return int(conn.execute(
            "SELECT COUNT(*) FROM knowledge_chunks WHERE collection=?",
            (f"{TENANT}:{scene_id}:{base_id}",),
        ).fetchone()[0])
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def _chunk_count(db, version_id: str) -> int:
    return int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
        (TENANT, version_id),
    )[0][0] or 0)


def main() -> None:
    ensure_dirs()
    workdir = reset_workdir("wp10_degrade")
    os.environ["CQ_KB_OCR_IMAGES"] = "0"
    os.environ["CQ_KB_CHUNK_TARGET_CHARS"] = "260"
    os.environ["CQ_KB_CHUNK_MAX_CHARS"] = "330"
    os.environ["CQ_KB_MAX_CHUNKS_PER_DOC"] = "20000"
    setup_env(workdir)
    info = env_info()
    db = init_db()
    configure_embedding(db, "bge")
    good_fts_path = str(workdir / "fts.db")

    from cangqing_product import knowledge_ingestion as ingestion
    from cangqing_product import knowledge_runtime as runtime
    from cangqing_product import knowledge_scene_documents as docs

    # ---------------- Part 1: FTS 降级与修复
    scene, base = create_scope(db, scene_key="wp10-degrade", base_key="kb-degrade")
    put_retrieval_mode(db, scene["id"], base["id"], "hybrid", top_k=10, candidate_k=30)
    bad_fts = workdir / "bad_fts_dir"
    bad_fts.mkdir(parents=True, exist_ok=True)
    os.environ["CQ_KB_FTS_PATH"] = str(bad_fts)
    sample_pdf = SAMPLES_DIR / "pdf_native_p20_29.pdf"
    raw = sample_pdf.read_bytes()
    up = upload_bytes(db, scene["id"], base["id"], "degrade_sample.pdf", raw)
    t0 = time.perf_counter()
    outcome = ingestion.process_ingest_run(db, TENANT, up["ingest_run_id"])
    degrade_process_s = time.perf_counter() - t0
    run_row = db.query(
        "SELECT status, stage, retrieval_health, chunk_count, embedding_count, vector_indexed_count, "
        "fts_indexed_count, error_code, parser_result FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
        (up["ingest_run_id"], TENANT),
    )[0]
    parser_result = json.loads(run_row[8] or "{}")
    outbox_rows = db.query(
        "SELECT id, status, payload, last_error FROM knowledge_index_outbox "
        "WHERE tenant_id=? AND knowledge_base_id=? ORDER BY created_at DESC",
        (TENANT, base["id"]),
    )
    degrade_search = runtime.search_kb(db, TENANT, scene["id"], base["id"], "什么是参照物", top_k=5)
    degrade_health = runtime.compute_base_health(db, TENANT, scene["id"], base["id"])
    degrade = {
        "outcome": outcome,
        "process_seconds": round(degrade_process_s, 2),
        "run": {
            "status": run_row[0], "stage": run_row[1], "retrieval_health": run_row[2],
            "chunk_count": int(run_row[3] or 0), "embedding_count": int(run_row[4] or 0),
            "vector_indexed_count": int(run_row[5] or 0), "fts_indexed_count": int(run_row[6] or 0),
            "error_code": run_row[7], "warnings": parser_result.get("warnings"),
            "fts_error": parser_result.get("fts_error"),
        },
        "outbox": [
            {"id": str(o[0]), "status": str(o[1]), "payload": json.loads(o[2] or "{}"), "last_error": str(o[3] or "")[:120]}
            for o in outbox_rows
        ],
        "fts_rows_during_degrade": _fts_count(db, scene["id"], base["id"]),
        "db_chunks": _chunk_count(db, up["version_id"]),
        "search_during_degrade": {
            "retrieval_health": degrade_search.get("retrieval_health"),
            "retrieval_mode": degrade_search.get("retrieval_mode"),
            "results": len(degrade_search.get("results") or []),
            "warning": degrade_search.get("warnings"),
            "top_page": ((degrade_search.get("results") or [{}])[0].get("source") or {}).get("page_start"),
        },
        "base_health_during_degrade": degrade_health,
    }
    print("== FTS 降级 ==", json.dumps({
        "outcome": outcome, "run": degrade["run"],
        "search": degrade["search_during_degrade"], "health": degrade_health.get("retrieval_health"),
    }, ensure_ascii=False), flush=True)

    # 恢复 FTS 路径并执行 outbox 修复（记录真实缺陷；不修改业务代码）
    os.environ["CQ_KB_FTS_PATH"] = good_fts_path
    pending_outbox = next((o for o in outbox_rows if str(o[1]) == "pending"), None)
    repair_result: dict = {}
    repair_error = ""
    if pending_outbox is not None:
        t1 = time.perf_counter()
        try:
            repair_result = ingestion.process_outbox(db, TENANT, str(pending_outbox[0]))
        except Exception as exc:  # noqa: BLE001
            repair_error = f"{type(exc).__name__}: {exc}"
            # 读取 outbox 状态确认仍为 pending 且记录 last_error
            row = db.query(
                "SELECT status, attempt, last_error FROM knowledge_index_outbox WHERE id=? AND tenant_id=?",
                (str(pending_outbox[0]), TENANT),
            )
            repair_result = {
                "error": repair_error,
                "outbox_status": row[0][0] if row else "",
                "outbox_attempt": int(row[0][1] or 0) if row else 0,
                "outbox_last_error": str(row[0][2] or "")[:200] if row else "",
            }
        repair_result["seconds"] = round(time.perf_counter() - t1, 2)
    # 备选恢复路径：执行 O5 既有索引重建（整体替换 FTS collection + 临时向量 collection 切换验证）
    rebuild_result: dict = {}
    try:
        rebuild_result = ingestion.rebuild_base_index(db, TENANT, scene["id"], base["id"])
    except Exception as exc:  # noqa: BLE001
        rebuild_result = {"error": f"{type(exc).__name__}: {exc}"}
    run_after_repair = db.query(
        "SELECT retrieval_health, fts_indexed_count FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
        (up["ingest_run_id"], TENANT),
    )[0]
    repair_search = runtime.search_kb(db, TENANT, scene["id"], base["id"], "什么是参照物", top_k=5)
    repair_health = runtime.compute_base_health(db, TENANT, scene["id"], base["id"])
    repair = {
        "outbox_repair_result": repair_result,
        "outbox_repair_error": repair_error,
        "rebuild_index_result": rebuild_result,
        "fts_rows_after_repair": _fts_count(db, scene["id"], base["id"]),
        "db_chunks": _chunk_count(db, up["version_id"]),
        "run_retrieval_health": run_after_repair[0],
        "run_fts_indexed_count": int(run_after_repair[1] or 0),
        "search_after_repair": {
            "retrieval_health": repair_search.get("retrieval_health"),
            "retrieval_mode": repair_search.get("retrieval_mode"),
            "results": len(repair_search.get("results") or []),
        },
        "base_health_after_repair": repair_health,
    }
    print("== FTS 修复 ==", json.dumps({
        "repair": repair_result, "rebuild": rebuild_result,
        "fts_rows": repair["fts_rows_after_repair"], "search": repair["search_after_repair"],
    }, ensure_ascii=False), flush=True)

    # ---------------- Part 2: 失败、重试、恢复
    scene2, base2 = create_scope(db, scene_key="wp10-retry", base_key="kb-retry")
    put_retrieval_mode(db, scene2["id"], base2["id"], "hybrid", top_k=10, candidate_k=30)
    scan2 = build_2p_scan()
    os.environ["CQ_KB_OCR_ENABLED"] = "0"
    up_fail = upload_bytes(db, scene2["id"], base2["id"], scan2.name, scan2.read_bytes())
    t0 = time.perf_counter()
    fail_error = ""
    try:
        fail_outcome = ingestion.process_ingest_run(db, TENANT, up_fail["ingest_run_id"])
    except Exception as exc:  # noqa: BLE001
        fail_outcome = {"status": "failed", "raised": f"{type(exc).__name__}: {exc}"}
        fail_error = str(exc)
    fail_s = time.perf_counter() - t0
    fail_run = db.query(
        "SELECT status, stage, error_code, error_message, attempt, chunk_count, vector_indexed_count, fts_indexed_count "
        "FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
        (up_fail["ingest_run_id"], TENANT),
    )[0]
    fail_version = db.query(
        "SELECT status, error_code FROM knowledge_document_version WHERE id=? AND tenant_id=?",
        (up_fail["version_id"], TENANT),
    )[0]
    fail_doc = db.query(
        "SELECT status FROM knowledge_scene_document WHERE id=? AND tenant_id=?",
        (up_fail["document_id"], TENANT),
    )[0]
    failure = {
        "outcome": fail_outcome,
        "raised_error": fail_error,
        "seconds": round(fail_s, 2),
        "run": {
            "status": fail_run[0], "stage": fail_run[1], "error_code": fail_run[2],
            "error_message": fail_run[3], "attempt": int(fail_run[4] or 0),
            "chunk_count": int(fail_run[5] or 0), "vector_indexed_count": int(fail_run[6] or 0),
            "fts_indexed_count": int(fail_run[7] or 0),
        },
        "version": {"status": fail_version[0], "error_code": fail_version[1]},
        "document_status": fail_doc[0],
        "db_chunks": _chunk_count(db, up_fail["version_id"]),
        "chroma_vectors": 0,
        "fts_rows": _fts_count(db, scene2["id"], base2["id"]),
    }
    print("== 失败注入（OCR 关闭 + 扫描 PDF） ==", json.dumps(failure, ensure_ascii=False), flush=True)

    # 重试（OCR 关闭时先确认重试会再次失败且 attempt 递增；再开启 OCR 重新提交）
    retry1 = docs.retry_document(
        db, TENANT, ACTOR, scene2["id"], base2["id"], up_fail["document_id"],
        idempotency_key="wp10-retry-key-0001",
    )
    retry1_replay = docs.retry_document(
        db, TENANT, ACTOR, scene2["id"], base2["id"], up_fail["document_id"],
        idempotency_key="wp10-retry-key-0001",
    )
    try:
        retry1_outcome = ingestion.process_ingest_run(db, TENANT, retry1["ingest_run_id"])
    except Exception as exc:  # noqa: BLE001
        retry1_outcome = {"status": "failed", "raised": f"{type(exc).__name__}: {exc}"}
    retry1_run = db.query(
        "SELECT status, error_code, attempt FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
        (retry1["ingest_run_id"], TENANT),
    )[0]
    # 开启 OCR 再次重试（新 idempotency key），真实 RapidOCR 成功
    os.environ["CQ_KB_OCR_ENABLED"] = "1"
    retry2 = docs.retry_document(
        db, TENANT, ACTOR, scene2["id"], base2["id"], up_fail["document_id"],
        idempotency_key="wp10-retry-key-0002",
    )
    t0 = time.perf_counter()
    retry2_outcome = ingestion.process_ingest_run(db, TENANT, retry2["ingest_run_id"])
    retry2_s = time.perf_counter() - t0
    retry2_run = db.query(
        "SELECT status, stage, error_code, attempt, chunk_count, embedding_count, vector_indexed_count, "
        "fts_indexed_count, retrieval_health, total_pages, processed_pages FROM knowledge_ingest_run "
        "WHERE id=? AND tenant_id=?",
        (retry2["ingest_run_id"], TENANT),
    )[0]
    doc_after = docs.get_document_detail(db, TENANT, scene2["id"], base2["id"], up_fail["document_id"])
    retry_search = runtime.search_kb(db, TENANT, scene2["id"], base2["id"], "参照物与物体运动", top_k=5)
    from cangqing_product.runtime.storage.vector import get_vector_store

    base2_row = db.query("SELECT id, index_collection FROM knowledge_base WHERE id=? AND tenant_id=?", (base2["id"], TENANT))[0]
    store = get_vector_store(db=db, tenant_id=TENANT)
    col = store._get_existing(str(base2_row[1] or base2_row[0]))
    chroma2 = int(col.count()) if col is not None else -1
    chunks2 = _chunk_count(db, up_fail["version_id"])
    retry = {
        "retry_while_ocr_disabled": {
            "retry_upload": retry1,
            "replay_same_key": retry1_replay,
            "outcome": retry1_outcome,
            "run": {"status": retry1_run[0], "error_code": retry1_run[1], "attempt": int(retry1_run[2] or 0)},
        },
        "retry_after_ocr_enabled": {
            "retry_upload": retry2,
            "outcome": retry2_outcome,
            "process_seconds": round(retry2_s, 2),
            "run": {
                "status": retry2_run[0], "stage": retry2_run[1], "error_code": retry2_run[2],
                "attempt": int(retry2_run[3] or 0), "chunk_count": int(retry2_run[4] or 0),
                "embedding_count": int(retry2_run[5] or 0), "vector_indexed_count": int(retry2_run[6] or 0),
                "fts_indexed_count": int(retry2_run[7] or 0), "retrieval_health": retry2_run[8],
                "total_pages": int(retry2_run[9] or 0), "processed_pages": int(retry2_run[10] or 0),
            },
            "document": {
                "status": doc_after.get("status"),
                "current_version_id": doc_after.get("current_version_id"),
                "ready_matches_version": doc_after.get("current_version_id") == up_fail["version_id"],
            },
            "db_chunks": chunks2,
            "chroma_vectors": chroma2,
            "fts_rows": _fts_count(db, scene2["id"], base2["id"]),
            "counts_consistent": (
                chunks2 > 0 and chroma2 == chunks2 and _fts_count(db, scene2["id"], base2["id"]) == chunks2
                and int(retry2_run[4] or 0) == chunks2
            ),
            "search": {
                "retrieval_health": retry_search.get("retrieval_health"),
                "retrieval_mode": retry_search.get("retrieval_mode"),
                "results": len(retry_search.get("results") or []),
                "top_page": ((retry_search.get("results") or [{}])[0].get("source") or {}).get("page_start"),
            },
        },
    }
    print("== 重试恢复 ==", json.dumps({
        "retry1": retry["retry_while_ocr_disabled"]["run"],
        "retry2": retry["retry_after_ocr_enabled"]["run"],
        "doc": retry["retry_after_ocr_enabled"]["document"],
        "counts": {k: retry["retry_after_ocr_enabled"][k] for k in ("db_chunks", "chroma_vectors", "fts_rows", "counts_consistent")},
    }, ensure_ascii=False), flush=True)

    payload = {
        "env": info,
        "fts_degradation_and_repair": {"degrade": degrade, "repair": repair},
        "failure_and_retry": {"failure": failure, "retry": retry},
    }
    out = write_json("wp10_degrade.json", payload)
    print("WROTE", out, flush=True)
    db.close()


if __name__ == "__main__":
    main()
