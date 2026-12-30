"""嵌入式 PostgreSQL 启动辅助（需在安装 pgserver 的独立 Python 3.12 环境运行）。

用法：<pg312-python> pg_helper.py <pgdata_dir>
输出：PG_URI <uri>
"""
import shutil
import sys
import time
from pathlib import Path

import pgserver

pgdata = Path(sys.argv[1])
if pgdata.exists():
    shutil.rmtree(pgdata, ignore_errors=True)
srv = pgserver.get_server(pgdata, cleanup_mode=None)
print("PG_URI", srv.get_uri(), flush=True)
print("PG_PORT", getattr(srv, "port", None), flush=True)
while True:
    time.sleep(3600)
