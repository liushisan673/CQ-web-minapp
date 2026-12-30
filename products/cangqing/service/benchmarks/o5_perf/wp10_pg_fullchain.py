"""WP10-D：PostgreSQL 全链路真实业务验证（独立测试库，不接触任何生产库）。

使用独立嵌入式 PostgreSQL 实例（pgserver，Python 3.12 环境）创建一次性测试数据库：
迁移 001–084 → 场景/知识库 → 上传 → 入库任务 → 结构化产物引用 → Chunk → Embedding Profile
→ Chroma 向量 + SQLite FTS5 → 混合检索（引用页码/章节/角色）→ 失败重试 → 任务中断恢复
→ 并发入库 → 软删清理（向量/FTS/存储/DB）→ 与 SQLite 行为一致性对比。

用法：
  .venv/Scripts/python.exe -u benchmarks/o5_perf/wp10_pg_fullchain.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from harness import (  # noqa: E402
    ACTOR, DATA_DIR, PROJECT_ROOT, REAL_PDF, RUNS_DIR, SAMPLES_DIR, TENANT,
    configure_embedding, create_scope, ensure_dirs, env_info, init_db, put_retrieval_mode,
    reset_workdir, setup_env, upload_bytes, write_json,
)

PG312_PY = Path(r"C:\Users\13186\AppData\Local\Temp\pg312\Scripts\python.exe")
PG_HELPER = Path(__file__).resolve().parent / "pg_helper.py"
CHILD = Path(__file__).resolve().parent / "wp10_child_ingest.py"


def _kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def _build_pdf(name: str, pages: list[int]) -> Path:
    import pypdf

    ensure_dirs()
    target = SAMPLES_DIR / name
    if target.exists():
        return target
    with contextlib.redirect_stderr(io.StringIO()):
        reader = pypdf.PdfReader(str(REAL_PDF))
        writer = pypdf.PdfWriter()
        for pg in pages:
            writer.add_page(reader.pages[pg - 1])
        with target.open("wb") as fh:
            writer.write(fh)
    return target


def _pg_admin(base_netloc: str, db_name: str = "postgres") -> str:
    return f"postgresql://{base_netloc}/{db_name}"


def _start_pg(pgdata: Path) -> tuple[subprocess.Popen, str]:
    import psycopg

    proc = subprocess.Popen(
        [str(PG312_PY), "-u", str(PG_HELPER), str(pgdata)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    uri = ""
    deadline = time.time() + 60
    while time.time() < deadline:
        line = proc.stdout.readline() if proc.stdout else ""
        if not line:
            if proc.poll() is not None:
                err = proc.stderr.read() if proc.stderr else ""
                raise RuntimeError(f"pg_helper exited: {err[-500:]}")
            time.sleep(0.1)
            continue
        if line.startswith("PG_URI"):
            uri = line.split(" ", 1)[1].strip()
            break
    if not uri:
        raise RuntimeError("PG_URI not received")
    # 解析 netloc，构造 admin 连接串并等待可连接
    netloc = uri.split("://", 1)[1].split("/", 1)[0]
    admin = _pg_admin(netloc)
    for _ in range(60):
        try:
            with psycopg.connect(admin, connect_timeout=2):
                return proc, admin
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    raise RuntimeError(f"cannot connect to {admin}")


def _create_db(admin: str, name: str) -> None:
    import psycopg

    conn = psycopg.connect(admin, autocommit=True)
    try:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        conn.close()


def _drop_db(admin: str, name: str) -> None:
    import psycopg

    try:
        conn = psycopg.connect(admin, autocommit=True)
        try:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        pass


def _fts_count(db, scene_id: str, base_id: str) -> int:
    from cangqing_product.runtime.kernel.knowledge import keyword_index
    import sqlite3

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


def _chroma_count(db, base_id: str) -> int:
    from cangqing_product.runtime.storage.vector import get_vector_store

    base_row = db.query("SELECT id, index_collection FROM knowledge_base WHERE id=? AND tenant_id=?", (base_id, TENANT))[0]
    store = get_vector_store(db=db, tenant_id=TENANT)
    col = store._get_existing(str(base_row[1] or base_row[0]))
    return int(col.count()) if col is not None else -1


def _search(db, scene_id: str, base_id: str, query: str, top_k: int = 5) -> dict:
    from cangqing_product import knowledge_runtime as runtime

    out = runtime.search_kb(db, TENANT, scene_id, base_id, query, top_k=top_k)
    top = (out.get("results") or [{}])[0]
    src = top.get("source") or {}
    return {
        "retrieval_health": out.get("retrieval_health"),
        "retrieval_mode": out.get("retrieval_mode"),
        "results": len(out.get("results") or []),
        "top_chunk_id": top.get("chunk_id"),
        "top_score": top.get("score"),
        "top_page_start": src.get("page_start"),
        "top_page_end": src.get("page_end"),
        "top_chapter_path": src.get("chapter_path"),
        "top_content_role": src.get("content_role"),
        "top_locator": src.get("locator"),
        "top_kind": src.get("kind"),
        "top_text_preview": str(top.get("text") or "")[:90],
        "all_pages": [(r.get("source") or {}).get("page_start") for r in (out.get("results") or [])],
        "trace": out.get("trace"),
    }


def _run_sqlite_parity(xlsx: Path, pdf: Path) -> dict:
    """在独立 SQLite 环境执行同样的最小链路，用于 PG/SQLite 行为对比。"""
    workdir = reset_workdir("wp10_pg_sqlite_parity")
    os.environ["CQ_KB_OCR_IMAGES"] = "0"
    os.environ["CQ_KB_OCR_ENABLED"] = "0"
    os.environ["CQ_KB_CHUNK_TARGET_CHARS"] = "260"
    os.environ["CQ_KB_CHUNK_MAX_CHARS"] = "330"
    os.environ["CQ_KB_MAX_CHUNKS_PER_DOC"] = "20000"
    setup_env(workdir)
    db = init_db()
    configure_embedding(db, "bge")
    scene, base = create_scope(db, scene_key="pg-parity", base_key="kb-parity")
    put_retrieval_mode(db, scene["id"], base["id"], "hybrid", top_k=5, candidate_k=30)
    from cangqing_product import knowledge_ingestion as ingestion
    from cangqing_product import knowledge_scene_documents as docs
    from cangqing_product.knowledge_scenes import O5Error

    # 重复 scene_key 唯一约束
    dup_error = ""
    try:
        create_scope(db, scene_key="pg-parity", base_key="kb-dup")
    except Exception as exc:  # noqa: BLE001
        dup_error = getattr(exc, "code", "") or type(exc).__name__
    xlsx_raw = xlsx.read_bytes()
    up_x = upload_bytes(db, scene["id"], base["id"], xlsx.name, xlsx_raw)
    out_x = ingestion.process_ingest_run(db, TENANT, up_x["ingest_run_id"])
    search_x = _search(db, scene["id"], base["id"], "停车距离表中行驶速度 45 km/h 对应的停车距离是多少米？")
    # 失败注入（OCR 关闭 + 扫描 PDF）
    scan2 = SAMPLES_DIR / "pdf_scan_p20_21.pdf"
    up_f = upload_bytes(db, scene["id"], base["id"], scan2.name, scan2.read_bytes())
    fail_error = ""
    try:
        ingestion.process_ingest_run(db, TENANT, up_f["ingest_run_id"])
    except Exception as exc:  # noqa: BLE001
        fail_error = str(exc)[:80]
    fail_row = db.query(
        "SELECT status, error_code, chunk_count FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
        (up_f["ingest_run_id"], TENANT),
    )[0]
    # 删除与清理
    deleted = docs.soft_delete_document(db, TENANT, ACTOR, scene["id"], base["id"], up_x["document_id"], reason="parity delete")
    cleanup_outbox = deleted["cleanup"]["outbox_id"]
    cleanup_res = ingestion.process_outbox(db, TENANT, cleanup_outbox)
    remain_chunks = int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND base_id=?",
        (TENANT, base["id"]),
    )[0][0]) if False else int(db.query(
        "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=?",
        (TENANT, base["id"]),
    )[0][0])
    doc_row = db.query(
        "SELECT status, deleted_at FROM knowledge_scene_document WHERE id=? AND tenant_id=?",
        (up_x["document_id"], TENANT),
    )[0]
    out = {
        "duplicate_scene_key_error": dup_error,
        "xlsx_process": out_x,
        "search_xlsx": search_x,
        "failure": {
            "raised": fail_error,
            "run_status": fail_row[0], "error_code": fail_row[1], "chunk_count": int(fail_row[2] or 0),
        },
        "delete": {
            "cleanup_result": cleanup_res,
            "document_status": doc_row[0], "deleted_at_set": bool(doc_row[1]),
            "remaining_chunks": remain_chunks,
            "remaining_chroma": _chroma_count(db, base["id"]),
            "remaining_fts": _fts_count(db, scene["id"], base["id"]),
        },
    }
    db.close()
    return out


def main() -> None:
    ensure_dirs()
    workdir = reset_workdir("wp10_pg")
    pgdata = RUNS_DIR / "pgdata"
    if pgdata.exists():
        import shutil

        shutil.rmtree(pgdata, ignore_errors=True)

    print("== 启动独立嵌入式 PostgreSQL 测试实例 ==", flush=True)
    pg_proc, admin_url = _start_pg(pgdata)
    netloc = admin_url.split("://", 1)[1].rsplit("/", 1)[0]
    db_name = f"o5_wp10_{uuid.uuid4().hex[:8]}"
    pg_url = _pg_admin(netloc, db_name)
    print("  admin", admin_url.replace(netloc, "<netloc>"), "db", db_name, flush=True)

    result: dict = {"ok": False}
    try:
        os.environ["CQ_KB_OCR_IMAGES"] = "0"
        os.environ["CQ_KB_CHUNK_TARGET_CHARS"] = "260"
        os.environ["CQ_KB_CHUNK_MAX_CHARS"] = "330"
        os.environ["CQ_KB_MAX_CHUNKS_PER_DOC"] = "20000"
        setup_env(workdir, db_url=pg_url)
        info = env_info()
        _create_db(admin_url, db_name)

        from cangqing_product.runtime.storage.db import CURRENT_VERSION, Database

        # ---------------- 1) 迁移 001–084
        db = init_db()
        schema_current = bool(db.schema_current())
        applied = sorted(db.applied_versions()) if hasattr(db, "applied_versions") else []
        tables = set(db.table_names())
        o5_tables = [
            "knowledge_scene", "knowledge_base", "knowledge_scene_document",
            "knowledge_document_version", "knowledge_scene_chunk",
            "knowledge_scene_agent_binding", "knowledge_ingest_run",
            "knowledge_index_outbox", "knowledge_config_version",
        ]
        migration = {
            "current_version_code": CURRENT_VERSION,
            "schema_current": schema_current,
            "applied_count": len(applied),
            "applied_tail": [v for v in applied if v >= "080"],
            "o5_tables_present": {t: (t in tables) for t in o5_tables},
            "table_count": len(tables),
        }
        print("== PG 迁移 ==", json.dumps(migration, ensure_ascii=False), flush=True)

        from cangqing_product import knowledge_ingestion as ingestion
        from cangqing_product import knowledge_scene_documents as docs
        from cangqing_product.knowledge_scenes import O5Error

        configure_embedding(db, "bge")
        scene, base = create_scope(db, scene_key="wp10-pg", base_key="kb-pg")
        put_retrieval_mode(db, scene["id"], base["id"], "hybrid", top_k=5, candidate_k=30)

        # ---------------- 2) 正常入库：原生 PDF + XLSX
        def ingest_row(db_, scene_id, base_id, path: Path, idem=None):
            raw = path.read_bytes()
            t0 = time.perf_counter()
            up = upload_bytes(db_, scene_id, base_id, path.name, raw, idem=idem)
            t1 = time.perf_counter()
            outcome = ingestion.process_ingest_run(db_, TENANT, up["ingest_run_id"])
            t2 = time.perf_counter()
            row = db_.query(
                "SELECT status, stage, chunk_count, embedding_count, vector_indexed_count, fts_indexed_count, "
                "retrieval_health, total_pages, processed_pages, structured_ref, embedding_profile, "
                "parser_result, error_code, started_at, finished_at, created_at FROM knowledge_ingest_run "
                "WHERE id=? AND tenant_id=?",
                (up["ingest_run_id"], TENANT),
            )[0]
            parser_result = json.loads(row[11] or "{}")
            return {
                "upload": up, "outcome": outcome, "upload_s": round(t1 - t0, 3),
                "process_s": round(t2 - t1, 2),
                "run": {
                    "status": row[0], "stage": row[1], "chunk_count": int(row[2] or 0),
                    "embedding_count": int(row[3] or 0), "vector_indexed_count": int(row[4] or 0),
                    "fts_indexed_count": int(row[5] or 0), "retrieval_health": row[6],
                    "total_pages": int(row[7] or 0), "processed_pages": int(row[8] or 0),
                    "structured_ref": row[9], "embedding_profile": row[10],
                    "parser": parser_result.get("parser"), "warnings": parser_result.get("warnings"),
                    "stages_done": parser_result.get("stages_done"),
                    "error_code": row[12], "started_at": row[13], "finished_at": row[14],
                    "created_at": row[15],
                    "timestamps_ordered": bool(row[13] and row[14] and str(row[14]) >= str(row[13])),
                },
            }

        pdf_sample = SAMPLES_DIR / "pdf_native_p20_29.pdf"
        xlsx_sample = SAMPLES_DIR / "real_docx_tables_derived.xlsx"
        print("== PG 上传并加工 PDF 子集 ==", flush=True)
        pdf_res = ingest_row(db, scene["id"], base["id"], pdf_sample)
        print("  pdf:", pdf_res["run"]["status"], "chunks", pdf_res["run"]["chunk_count"],
              "process_s", pdf_res["process_s"], flush=True)
        xlsx_res = ingest_row(db, scene["id"], base["id"], xlsx_sample)
        print("  xlsx:", xlsx_res["run"]["status"], "chunks", xlsx_res["run"]["chunk_count"], flush=True)

        # 计数与一致性
        total_chunks = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND scene_id=? AND knowledge_base_id=?",
            (TENANT, scene["id"], base["id"]),
        )[0][0] or 0)
        chroma_count = _chroma_count(db, base["id"])
        fts_count = _fts_count(db, scene["id"], base["id"])
        sum_run_chunks = pdf_res["run"]["chunk_count"] + xlsx_res["run"]["chunk_count"]
        # JSON 字段与结构化产物引用
        meta_rows = db.query(
            "SELECT metadata FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=? LIMIT 3",
            (TENANT, base["id"]),
        )
        meta_json_ok = True
        meta_has_source = False
        for (raw_meta,) in meta_rows:
            try:
                loaded = json.loads(raw_meta or "{}")
                meta_has_source = meta_has_source or ("_source" in loaded)
            except Exception:  # noqa: BLE001
                meta_json_ok = False
        structured_exists = False
        for ref in (pdf_res["run"]["structured_ref"], xlsx_res["run"]["structured_ref"]):
            if not ref:
                continue
            from cangqing_product.knowledge_storage import ObjectRef, get_knowledge_storage

            try:
                data = get_knowledge_storage().get_object(ObjectRef(storage_backend="local", blob_key=ref))
                structured_exists = len(data) > 100
            except Exception:  # noqa: BLE001
                structured_exists = False
        search_pdf = _search(db, scene["id"], base["id"], "什么是参照物", 5)
        search_xlsx = _search(db, scene["id"], base["id"], "停车距离表中行驶速度 45 km/h 对应的停车距离是多少米？", 5)
        print("== PG 检索 ==", json.dumps({
            "pdf": {k: search_pdf[k] for k in ("retrieval_health", "retrieval_mode", "results", "top_page_start", "top_chapter_path", "top_content_role")},
            "xlsx": {k: search_xlsx[k] for k in ("retrieval_health", "retrieval_mode", "results", "top_page_start", "top_kind")},
        }, ensure_ascii=False), flush=True)

        # 唯一约束 & 事务回滚（失败任务不留下 chunk/向量/FTS）
        dup_key_error = ""
        try:
            create_scope(db, scene_key="wp10-pg", base_key="kb-dup")
        except O5Error as exc:
            dup_key_error = exc.code
        except Exception as exc:  # noqa: BLE001
            dup_key_error = f"{type(exc).__name__}: {str(exc)[:100]}"

        os.environ["CQ_KB_OCR_ENABLED"] = "0"
        scan2 = SAMPLES_DIR / "pdf_scan_p20_21.pdf"
        up_fail = upload_bytes(db, scene["id"], base["id"], scan2.name, scan2.read_bytes())
        fail_raised = ""
        try:
            ingestion.process_ingest_run(db, TENANT, up_fail["ingest_run_id"])
        except Exception as exc:  # noqa: BLE001
            fail_raised = str(exc)[:100]
        fail_run = db.query(
            "SELECT status, error_code, chunk_count, vector_indexed_count, fts_indexed_count, error_message "
            "FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
            (up_fail["ingest_run_id"], TENANT),
        )[0]
        fail_chunks = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
            (TENANT, up_fail["version_id"]),
        )[0][0] or 0)
        fail_counts = {
            "db_chunks_total_after_failure": int(db.query(
                "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=?",
                (TENANT, base["id"]),
            )[0][0] or 0),
            "chroma_after_failure": _chroma_count(db, base["id"]),
            "fts_after_failure": _fts_count(db, scene["id"], base["id"]),
        }
        # 开启 OCR 后重试
        os.environ["CQ_KB_OCR_ENABLED"] = "1"
        retry1 = docs.retry_document(db, TENANT, ACTOR, scene["id"], base["id"], up_fail["document_id"], idempotency_key="pg-retry-key-0001")
        retry1_replay = docs.retry_document(db, TENANT, ACTOR, scene["id"], base["id"], up_fail["document_id"], idempotency_key="pg-retry-key-0001")
        t_retry = time.perf_counter()
        retry_outcome = ingestion.process_ingest_run(db, TENANT, retry1["ingest_run_id"])
        retry_s = round(time.perf_counter() - t_retry, 2)
        retry_run = db.query(
            "SELECT status, error_code, chunk_count, embedding_count, vector_indexed_count, fts_indexed_count, "
            "retrieval_health, total_pages, processed_pages FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
            (retry1["ingest_run_id"], TENANT),
        )[0]
        retry_chunks = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
            (TENANT, up_fail["version_id"]),
        )[0][0] or 0)
        retry_counts = {
            "db_chunks": retry_chunks,
            "chroma": _chroma_count(db, base["id"]),
            "fts": _fts_count(db, scene["id"], base["id"]),
        }
        print("== PG 失败重试 ==", json.dumps({
            "fail": {"raised": fail_raised, "status": fail_run[0], "error_code": fail_run[1]},
            "retry": {"status": retry_run[0], "chunks": int(retry_run[2] or 0), "seconds": retry_s},
            "counts": retry_counts,
        }, ensure_ascii=False), flush=True)

        # ---------------- 3) 并发入库（两个线程、各自独立 PG 连接）
        conc_files = [SAMPLES_DIR / "pdf_native_p70_79.pdf", SAMPLES_DIR / "pdf_native_p190_199.pdf"]
        conc_results: list[dict] = []
        lock = threading.Lock()

        def worker(path: Path) -> None:
            wdb = Database()  # 环境 CQ_DB_URL 指向 PG 测试库
            try:
                t0 = time.perf_counter()
                up = upload_bytes(wdb, scene["id"], base["id"], path.name, path.read_bytes())
                out = ingestion.process_ingest_run(wdb, TENANT, up["ingest_run_id"])
                row = wdb.query(
                    "SELECT status, chunk_count, error_code FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
                    (up["ingest_run_id"], TENANT),
                )[0]
                with lock:
                    conc_results.append({
                        "file_name": path.name, "seconds": round(time.perf_counter() - t0, 2),
                        "outcome": out, "status": row[0], "chunk_count": int(row[1] or 0), "error_code": row[2],
                    })
            finally:
                wdb.close()

        t0 = time.perf_counter()
        threads = [threading.Thread(target=worker, args=(p,)) for p in conc_files]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        conc_wall = round(time.perf_counter() - t0, 2)
        total_chunks_after_conc = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=?",
            (TENANT, base["id"]),
        )[0][0] or 0)
        conc_summary = {
            "wall_seconds": conc_wall,
            "results": conc_results,
            "db_chunks_total": total_chunks_after_conc,
            "chroma_total": _chroma_count(db, base["id"]),
            "fts_total": _fts_count(db, scene["id"], base["id"]),
        }
        print("== PG 并发入库 ==", json.dumps({
            "wall": conc_wall,
            "results": [(r["file_name"], r["status"], r["chunk_count"], r["seconds"]) for r in conc_results],
            "totals": (conc_summary["db_chunks_total"], conc_summary["chroma_total"], conc_summary["fts_total"]),
        }, ensure_ascii=False), flush=True)

        # ---------------- 4) 任务中断恢复（30 页真实教材子集，子进程中途终止）
        resume_pdf = _build_pdf("pdf_pg_resume_p20_49.pdf", list(range(20, 50)))
        up_resume = upload_bytes(db, scene["id"], base["id"], resume_pdf.name, resume_pdf.read_bytes())
        env = os.environ.copy()
        env["PYTHONWARNINGS"] = "ignore"
        env["CQ_DB_URL"] = pg_url
        proc = subprocess.Popen(
            [sys.executable, "-u", str(CHILD), str(workdir), up_resume["ingest_run_id"], pg_url],
            cwd=str(Path(__file__).resolve().parents[2]), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        killed_at = None
        t0 = time.perf_counter()
        deadline = time.time() + 150
        while time.time() < deadline:
            rows = db.query(
                "SELECT structured_ref, chunk_count, embedding_count, stage FROM knowledge_ingest_run "
                "WHERE id=? AND tenant_id=?",
                (up_resume["ingest_run_id"], TENANT),
            )
            if rows:
                r = rows[0]
                if r[0] and int(r[1] or 0) > 0 and (int(r[2] or 0) > 0 or r[3] in ("embedding", "vector_indexing")):
                    killed_at = round(time.perf_counter() - t0, 2)
                    _kill_tree(proc.pid)
                    break
            if proc.poll() is not None:
                break
            time.sleep(0.2)
        if killed_at is None:
            _kill_tree(proc.pid)
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
        kr = db.query(
            "SELECT status, stage, progress, structured_ref, chunk_count, embedding_count, "
            "vector_indexed_count, fts_indexed_count FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
            (up_resume["ingest_run_id"], TENANT),
        )[0]
        killed_state = {
            "killed_at_seconds": killed_at, "status": kr[0], "stage": kr[1], "progress": kr[2],
            "structured_ref": kr[3], "chunk_count": int(kr[4] or 0), "embedding_count": int(kr[5] or 0),
            "vector_indexed_count": int(kr[6] or 0), "fts_indexed_count": int(kr[7] or 0),
        }
        t_res = time.perf_counter()
        resume_outcome = ingestion.process_ingest_run(db, TENANT, up_resume["ingest_run_id"])
        resume_s = round(time.perf_counter() - t_res, 2)
        rr = db.query(
            "SELECT status, chunk_count, embedding_count, vector_indexed_count, fts_indexed_count, "
            "retrieval_health, parser_result, error_code FROM knowledge_ingest_run WHERE id=? AND tenant_id=?",
            (up_resume["ingest_run_id"], TENANT),
        )[0]
        parser_after = json.loads(rr[6] or "{}")
        resume_chunks = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_version_id=?",
            (TENANT, up_resume["version_id"]),
        )[0][0] or 0)
        resume_summary = {
            "killed_state": killed_state,
            "resume_outcome": resume_outcome,
            "resume_seconds": resume_s,
            "status": rr[0], "chunk_count": int(rr[1] or 0),
            "embedding_count": int(rr[2] or 0), "vector_indexed_count": int(rr[3] or 0),
            "fts_indexed_count": int(rr[4] or 0), "retrieval_health": rr[5],
            "error_code": rr[7],
            "stages_done": parser_after.get("stages_done"),
            "structured_ref_unchanged": (parser_after.get("structured") or {}).get("ref", "") == killed_state["structured_ref"],
            "db_chunk_rows": resume_chunks,
            "chunks_not_duplicated": resume_chunks == int(rr[1] or 0),
            "chroma_total": _chroma_count(db, base["id"]),
            "fts_total": _fts_count(db, scene["id"], base["id"]),
            "db_chunks_total": int(db.query(
                "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=?",
                (TENANT, base["id"]),
            )[0][0] or 0),
        }
        print("== PG 中断恢复 ==", json.dumps({
            "killed": killed_state, "resume_s": resume_s, "status": rr[0],
            "chunks": resume_summary["chunk_count"], "stages": resume_summary["stages_done"],
        }, ensure_ascii=False), flush=True)

        # ---------------- 5) 删除与关联数据处理（XLSX 文档）
        total_before_delete = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=?",
            (TENANT, base["id"]),
        )[0][0] or 0)
        deleted = docs.soft_delete_document(
            db, TENANT, ACTOR, scene["id"], base["id"], xlsx_res["upload"]["document_id"], reason="wp10 pg cleanup",
        )
        cleanup_id = deleted["cleanup"]["outbox_id"]
        cleanup_res = ingestion.process_outbox(db, TENANT, cleanup_id)
        doc_row = db.query(
            "SELECT status, deleted_at FROM knowledge_scene_document WHERE id=? AND tenant_id=?",
            (xlsx_res["upload"]["document_id"], TENANT),
        )[0]
        version_rows = db.query(
            "SELECT id FROM knowledge_document_version WHERE document_id=? AND tenant_id=?",
            (xlsx_res["upload"]["document_id"], TENANT),
        )
        xlsx_chunks_remaining = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND document_id=?",
            (TENANT, xlsx_res["upload"]["document_id"]),
        )[0][0] or 0)
        total_after_delete = int(db.query(
            "SELECT COUNT(*) FROM knowledge_scene_chunk WHERE tenant_id=? AND knowledge_base_id=?",
            (TENANT, base["id"]),
        )[0][0] or 0)
        search_after_delete = _search(db, scene["id"], base["id"], "停车距离表中行驶速度 45 km/h 对应的停车距离是多少米？", 5)
        delete_summary = {
            "soft_delete_result": deleted,
            "cleanup_outbox_result": cleanup_res,
            "document_status": doc_row[0], "deleted_at_set": bool(doc_row[1]),
            "remaining_chunks_for_document": xlsx_chunks_remaining,
            "total_chunks_before": total_before_delete,
            "total_chunks_after": total_after_delete,
            "chunks_removed": total_before_delete - total_after_delete == xlsx_res["run"]["chunk_count"],
            "chroma_total": _chroma_count(db, base["id"]),
            "fts_total": _fts_count(db, scene["id"], base["id"]),
            "chroma_equals_db": _chroma_count(db, base["id"]) == total_after_delete,
            "fts_equals_db": _fts_count(db, scene["id"], base["id"]) == total_after_delete,
            "search_after_delete": {
                k: search_after_delete[k] for k in ("retrieval_health", "retrieval_mode", "results", "top_page_start")
            },
        }
        print("== PG 删除清理 ==", json.dumps({
            "cleanup": cleanup_res, "doc_status": doc_row[0], "deleted_at": bool(doc_row[1]),
            "chunks_before_after": (total_before_delete, total_after_delete),
            "chroma": delete_summary["chroma_total"], "fts": delete_summary["fts_total"],
        }, ensure_ascii=False), flush=True)

        # 最终一致性
        final_db_chunks = total_after_delete
        final_consistency = {
            "db_chunks": final_db_chunks,
            "chroma": delete_summary["chroma_total"],
            "fts": delete_summary["fts_total"],
            "all_equal": final_db_chunks == delete_summary["chroma_total"] == delete_summary["fts_total"],
        }

        # ---------------- 6) 与 SQLite 最小链路 parity
        print("== SQLite parity 最小链路 ==", flush=True)
        sqlite_parity = _run_sqlite_parity(xlsx_sample, pdf_sample)
        pg_failure_summary = {
            "raised": fail_raised,
            "run_status": fail_run[0], "error_code": fail_run[1],
            "chunk_count": int(fail_run[2] or 0),
        }
        pg_delete_summary = {
            "cleanup_result": cleanup_res,
            "document_status": doc_row[0], "deleted_at_set": bool(doc_row[1]),
            "remaining_chunks": total_after_delete,
            "remaining_chroma": delete_summary["chroma_total"],
            "remaining_fts": delete_summary["fts_total"],
        }
        parity = {
            "migration": migration,
            "pg": {
                "duplicate_scene_key_error": dup_key_error,
                "xlsx_process": {"status": xlsx_res["run"]["status"], "chunk_count": xlsx_res["run"]["chunk_count"],
                                 "retrieval_health": xlsx_res["run"]["retrieval_health"]},
                "search_xlsx": {k: search_xlsx[k] for k in ("retrieval_health", "retrieval_mode", "results", "top_page_start", "top_kind")},
                "failure": pg_failure_summary,
                "delete": pg_delete_summary,
            },
            "sqlite": {
                "duplicate_scene_key_error": sqlite_parity["duplicate_scene_key_error"],
                "xlsx_process": {"status": sqlite_parity["xlsx_process"]["status"],
                                 "chunk_count": sqlite_parity["xlsx_process"]["chunk_count"],
                                 "retrieval_health": sqlite_parity["xlsx_process"]["retrieval_health"]},
                "search_xlsx": {k: sqlite_parity["search_xlsx"][k] for k in ("retrieval_health", "retrieval_mode", "results", "top_page_start", "top_kind")},
                "failure": sqlite_parity["failure"],
                "delete": sqlite_parity["delete"],
            },
        }
        parity["checks"] = {
            "duplicate_key_same": parity["pg"]["duplicate_scene_key_error"] == parity["sqlite"]["duplicate_scene_key_error"],
            "xlsx_chunk_count_same": parity["pg"]["xlsx_process"]["chunk_count"] == parity["sqlite"]["xlsx_process"]["chunk_count"],
            "xlsx_status_same": parity["pg"]["xlsx_process"]["status"] == parity["sqlite"]["xlsx_process"]["status"],
            "search_mode_same": parity["pg"]["search_xlsx"]["retrieval_mode"] == parity["sqlite"]["search_xlsx"]["retrieval_mode"],
            "search_top_kind_same": parity["pg"]["search_xlsx"]["top_kind"] == parity["sqlite"]["search_xlsx"]["top_kind"],
            "failure_error_code_same": parity["pg"]["failure"]["error_code"] == parity["sqlite"]["failure"]["error_code"],
            "failure_chunk_zero_same": parity["pg"]["failure"]["chunk_count"] == parity["sqlite"]["failure"]["chunk_count"] == 0,
            "delete_status_same": parity["pg"]["delete"]["document_status"] == parity["sqlite"]["delete"]["document_status"],
            "delete_remaining_chunks_same": parity["pg"]["delete"]["remaining_chunks"] == parity["sqlite"]["delete"]["remaining_chunks"],
            "delete_remaining_chroma_same": parity["pg"]["delete"]["remaining_chroma"] == parity["sqlite"]["delete"]["remaining_chroma"],
            "delete_remaining_fts_same": parity["pg"]["delete"]["remaining_fts"] == parity["sqlite"]["delete"]["remaining_fts"],
        }

        result = {
            "ok": True,
            "env": info,
            "pg_instance": {"admin_host": netloc, "test_database": db_name, "engine": "embedded pgserver (independent test instance)"},
            "migration": migration,
            "first_ingestion": {"pdf": pdf_res, "xlsx": xlsx_res},
            "counts_initial": {
                "db_chunks": total_chunks, "chroma": chroma_count, "fts": fts_count,
                "run_sum": sum_run_chunks,
                "all_equal": total_chunks == chroma_count == fts_count == sum_run_chunks,
            },
            "json_fields": {"metadata_json_parse_ok": meta_json_ok, "metadata_has_source": meta_has_source},
            "structured_artifact_readable": structured_exists,
            "search_pdf": search_pdf,
            "search_xlsx": search_xlsx,
            "constraints": {"duplicate_scene_key_error": dup_key_error},
            "failure_and_retry": {
                "failure": {
                    "raised": fail_raised, "run_status": fail_run[0], "error_code": fail_run[1],
                    "chunk_count": int(fail_run[2] or 0), "vector_indexed_count": int(fail_run[3] or 0),
                    "fts_indexed_count": int(fail_run[4] or 0), "error_message": fail_run[5],
                    "db_chunks_for_version": fail_chunks, "counts_after_failure": fail_counts,
                },
                "retry": {
                    "retry_upload": retry1, "replay_same_key": retry1_replay,
                    "outcome": retry_outcome, "process_seconds": retry_s,
                    "run": {
                        "status": retry_run[0], "error_code": retry_run[1],
                        "chunk_count": int(retry_run[2] or 0), "embedding_count": int(retry_run[3] or 0),
                        "vector_indexed_count": int(retry_run[4] or 0), "fts_indexed_count": int(retry_run[5] or 0),
                        "retrieval_health": retry_run[6], "total_pages": int(retry_run[7] or 0),
                        "processed_pages": int(retry_run[8] or 0),
                    },
                    "counts": retry_counts,
                },
            },
            "concurrent_ingestion": conc_summary,
            "resume": resume_summary,
            "delete_cleanup": delete_summary,
            "final_consistency": final_consistency,
            "sqlite_parity": parity,
        }
    except Exception as exc:  # noqa: BLE001
        import traceback

        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-3000:]}
        print("PG TEST FAILED:", result["error"], flush=True)
        print(result["traceback"], flush=True)
    finally:
        try:
            _drop_db(admin_url, db_name)
        except Exception:  # noqa: BLE001
            pass
        _kill_tree(pg_proc.pid)
        try:
            pg_proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        out = write_json("wp10_pg_fullchain.json", result)
        print("WROTE", out, flush=True)


if __name__ == "__main__":
    main()
