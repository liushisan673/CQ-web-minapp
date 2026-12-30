"""WP10 断点恢复子进程：在独立进程中执行 process_ingest_run（可被父进程中途终止）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import TENANT, init_db, setup_env  # noqa: E402

workdir = Path(sys.argv[1])
run_id = sys.argv[2]
db_url = sys.argv[3] if len(sys.argv) > 3 else None
setup_env(workdir, db_url=db_url)
db = init_db()
from cangqing_product import knowledge_ingestion as ingestion  # noqa: E402

out = ingestion.process_ingest_run(db, TENANT, run_id)
print("CHILD_DONE", out, flush=True)
db.close()
