"""WP10-B：任务中断后的断点恢复（真实 60 页教材子集，独立子进程中途终止后恢复）。

用法：
  .venv/Scripts/python.exe -u benchmarks/o5_perf/wp10_resume.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from harness import (  # noqa: E402
    REAL_PDF, SAMPLES_DIR, TENANT, ProcessSampler, configure_embedding, create_scope,
    ensure_dirs, env_info, init_db, ingest_file, put_retrieval_mode, read_json,
    reset_workdir, setup_env, upload_bytes, write_json,
)

CHILD = Path(__file__).resolve().parent / "wp10_child_ingest.py"


def build_60p_sample() -> Path:
    import pypdf

    ensure_dirs()
    target = SAMPLES_DIR / "pdf_resume_p20_79.pdf"
    if target.exists():
        return target
    with contextlib.redirect_stderr(io.StringIO()):
        reader = pypdf.PdfReader(str(REAL_PDF))
        writer = pypdf.PdfWriter()
        for page_no in range(20, 80):
            writer.add_page(reader.pages[page_no - 1])
        with target.open("wb") as fh:
            writer.write(fh)
    return target


def kill_tree(pid: int) -> None:
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )


def main() -> None:
    ensure_dirs()
    workdir = reset_workdir("wp10_resume")
    os.environ["CQ_KB_OCR_IMAGES"] = "0"
    os.environ["CQ_KB_CHUNK_TARGET_CHARS"] = "260"
    os.environ["CQ_KB_CHUNK_MAX_CHARS"] = "330"
    os.environ["CQ_KB_MAX_CHUNKS_PER_DOC"] = "20000"
    setup_env(workdir)
    info = env_info()
    db = init_db()
    configure_embedding(db, "bge")
    scene, base = create_scope(db, scene_key="wp10-resume", base_key="kb-resume")
    put_retrieval_mode(db, scene["id"], base["id"], "hybrid", top_k=10, candidate_k=30)

    from cangqing_product import knowledge_ingestion as ingestion
    from cangqing_product.runtime.kernel.knowledge import keyword_index
    from cangqing_product.runtime.storage.vector import get_vector_store

    sample = build_60p_sample()
    raw = sample.read_bytes()
    up = upload_bytes(db, scene["id"], base["id"], sample.name, raw)

    env = os.environ.copy()
    env["PYTHONWARNINGS"] = "ignore"
    print("== 启动子进程加工 60 页真实教材子集 ==", flush=True)
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        [sys.executable, "-u", str(CHILD), str(workdir), up["ingest_run_id"]],
        cwd=str(Path(__file__).resolve().parents[2]),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    killed_at = None
    deadline = time.perf_counter() + 120
    last_state = {}
    while time.perf_counter() < deadline:
        rows = db.query(
            "SELECT id, status, stage, progress, structured_ref, chunk_count, embedding_count, "
            "vector_indexed_count, fts_indexed_count, parser_result, started_at, finished_at "
            "FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
            (up["ingest_run_id"], TENANT),
        )
        if rows:
            r = rows[0]
            parser_result = {}
            try:
                parser_result = json.loads(r[9] or "{}")
            except Exception:  # noqa: BLE001
                pass
            last_state = {
                "status": r[1], "stage": r[2], "progress": r[3], "structured_ref": r[4],
                "chunk_count": int(r[5] or 0), "embedding_count": int(r[6] or 0),
                "vector_indexed_count": int(r[7] or 0), "fts_indexed_count": int(r[8] or 0),
                "stages_done": parser_result.get("stages_done"),
            }
            # 等待“结构化产物 + 分片已落库，正在 embedding”后终止进程
            if r[4] and int(r[5] or 0) > 0 and (int(r[6] or 0) > 0 or r[2] in ("embedding", "vector_indexing")):
                killed_at = round(time.perf_counter() - t0, 2)
                kill_tree(proc.pid)
                break
        if proc.poll() is not None:
            break
        time.sleep(0.15)
    if killed_at is None:
        kill_tree(proc.pid)
    try:
        proc.wait(timeout=10)
    except Exception:  # noqa: BLE001
        pass
    # 再查询终止后的持久化状态
    time.sleep(0.5)
    db2 = init_db()
    rows = db2.query(
        "SELECT status, stage, progress, structured_ref, chunk_count, embedding_count, "
        "vector_indexed_count, fts_indexed_count, parser_result, attempt FROM knowledge_ingest_run "
        "WHERE id=? AND tenant_id=?",
        (up["ingest_run_id"], TENANT),
    )
    r = rows[0] if rows else ()
    killed_state = {
        "killed_at_seconds": killed_at,
        "status": r[0] if r else "",
        "stage": r[1] if r else "",
        "progress": r[2] if r else 0,
        "structured_ref": r[3] if r else "",
        "chunk_count": int(r[4] or 0) if r else 0,
        "embedding_count": int(r[5] or 0) if r else 0,
        "vector_indexed_count": int(r[6] or 0) if r else 0,
        "fts_indexed_count": int(r[7] or 0) if r else 0,
        "attempt": int(r[9] or 0) if r else 0,
        "parser_result_stages_done": (json.loads(r[8] or "{}").get("stages_done") if r else []),
    }
    print("== 子进程已终止 ==", json.dumps(killed_state, ensure_ascii=False), flush=True)

    # 确认结构化产物在 KnowledgeStorage 中可读
    structured_readable = False
    raw_struct_len = 0
    if killed_state["structured_ref"]:
        from cangqing_product.knowledge_storage import ObjectRef, get_knowledge_storage

        try:
            data = get_knowledge_storage().get_object(ObjectRef(
                storage_backend="local", blob_key=killed_state["structured_ref"],
            ))
            raw_struct_len = len(data)
            structured_readable = raw_struct_len > 1000
        except Exception:  # noqa: BLE001
            structured_readable = False

    # 断点恢复：同一 run 重入
    sampler = ProcessSampler(interval=0.2)
    sampler.start()
    t_resume = time.perf_counter()
    resume_outcome = ingestion.process_ingest_run(db2, TENANT, up["ingest_run_id"])
    resume_s = time.perf_counter() - t_resume
    resume_res = sampler.stop()
    run_after = db2.query(
        "SELECT status, chunk_count, embedding_count, vector_indexed_count, fts_indexed_count, "
        "retrieval_health, parser_result, error_code FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
        (up["ingest_run_id"], TENANT),
    )[0]
    parser_after = json.loads(run_after[6] or "{}")
    chunk_rows = int(db2.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
        (TENANT, up["version_id"]),
    )[0][0] or 0)
    base_row = db2.query(
        "SELECT id, index_collection FROM knowledge_base WHERE id=? AND tenant_id=?", (base["id"], TENANT)
    )[0]
    store = get_vector_store(db=db2, tenant_id=TENANT)
    col = store._get_existing(str(base_row[1] or base_row[0]))
    chroma_count = int(col.count()) if col is not None else -1
    fts_count = 0
    fts_path = keyword_index.db_path(db2)
    if fts_path.exists():
        import sqlite3

        conn = sqlite3.connect(str(fts_path))
        try:
            fts_count = int(conn.execute(
                "SELECT COUNT(*) FROM knowledge_chunks WHERE collection=?",
                (f"{TENANT}:{scene['id']}:{base['id']}",),
            ).fetchone()[0])
        finally:
            conn.close()

    # 基线对照：新 base 中完整加工同一文件（不中断），对比耗时证明断点恢复跳过了解析
    scene2, base2 = create_scope(db2, scene_key="wp10-resume-base", base_key="kb-baseline")
    put_retrieval_mode(db2, scene2["id"], base2["id"], "hybrid", top_k=10, candidate_k=30)
    baseline = ingest_file(db2, scene2["id"], base2["id"], sample)
    print(f"== 恢复完成 {resume_s:.1f}s; 基线完整加工 {baseline['process_s']:.1f}s ==", flush=True)

    payload = {
        "env": info,
        "sample": {"file_name": sample.name, "file_size": len(raw), "pages": 60},
        "killed_state": killed_state,
        "structured_artifact_readable": structured_readable,
        "structured_artifact_bytes": raw_struct_len,
        "resume": {
            "outcome": resume_outcome,
            "resume_seconds": round(resume_s, 2),
            "resources": resume_res,
            "status": run_after[0],
            "chunk_count": int(run_after[1] or 0),
            "embedding_count": int(run_after[2] or 0),
            "vector_indexed_count": int(run_after[3] or 0),
            "fts_indexed_count": int(run_after[4] or 0),
            "retrieval_health": run_after[5],
            "error_code": run_after[7],
            "stages_done": parser_after.get("stages_done"),
            "structured_ref_unchanged": (parser_after.get("structured") or {}).get("ref", "") == killed_state["structured_ref"],
            "db_chunk_rows": chunk_rows,
            "chroma_vectors": chroma_count,
            "fts_rows": fts_count,
            "chunks_not_duplicated": chunk_rows == int(run_after[1] or 0),
            "vectors_equal_chunks": chroma_count == chunk_rows,
            "fts_equal_chunks": fts_count == chunk_rows,
        },
        "baseline_full_ingest": {
            "process_seconds": baseline["process_s"],
            "status": baseline["run"].get("status"),
            "chunk_count": baseline["run"].get("chunk_count"),
            "stages_done": (baseline["run"].get("parser_result") or {}).get("stages_done"),
        },
        "resume_saved_seconds_vs_baseline": round(baseline["process_s"] - resume_s, 2),
        "note": "子进程在结构化产物与分片落库后、embedding 进行中被强制终止；恢复在同一 run 上重入，复用 structured_ref 与已完成分片。",
    }
    out = write_json("wp10_resume.json", payload)
    print("WROTE", out, flush=True)
    db.close()
    db2.close()


if __name__ == "__main__":
    main()
