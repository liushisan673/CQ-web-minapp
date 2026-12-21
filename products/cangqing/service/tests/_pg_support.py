"""PostgreSQL 专项测试临时库支持（仅当 CQ_TEST_PG_ADMIN_URL 设置时启用）。"""

from __future__ import annotations

import hashlib
import os
import uuid
from urllib.parse import urlsplit, urlunsplit

_TEMPLATE_CACHE: dict[str, tuple[str, str]] = {}


def pg_admin_url() -> str:
    return os.environ.get("CQ_TEST_PG_ADMIN_URL", "").strip()


def _db_url(admin_url: str, database: str) -> str:
    parts = urlsplit(admin_url)
    return urlunsplit((parts.scheme, parts.netloc, "/" + database, parts.query, ""))


def _admin_connect(admin_url: str):
    import psycopg

    return psycopg.connect(admin_url, connect_timeout=5, autocommit=True)


def _template(admin_url: str) -> tuple[str, str]:
    from cangqing_product.runtime.storage.db import CURRENT_VERSION, Database

    digest = hashlib.sha1(admin_url.encode("utf-8")).hexdigest()[:8]
    name = f"cq_fv_tpl_{CURRENT_VERSION}_{digest}"
    if name in _TEMPLATE_CACHE:
        return _TEMPLATE_CACHE[name]
    url = _db_url(admin_url, name)
    admin = _admin_connect(admin_url)
    try:
        exists = admin.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
        ).fetchone()
        if not exists:
            admin.execute(f'CREATE DATABASE "{name}"')
            from cangqing_product.runtime.storage.db import close_db_pools

            db = Database(url)
            try:
                db.init()
            finally:
                db.close()
                close_db_pools()
    finally:
        admin.close()
    _TEMPLATE_CACHE[name] = (name, url)
    return name, url


def create_pg_test_database(admin_url: str, monkeypatch) -> tuple[object, callable]:
    """为单个测试克隆一份已迁移的临时 PG 库，返回 (db, drop)。"""
    template_name, _ = _template(admin_url)
    name = "cq_fv_test_" + uuid.uuid4().hex[:10]
    admin = _admin_connect(admin_url)
    try:
        admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template_name}"')
    finally:
        admin.close()
    db_url = _db_url(admin_url, name)
    monkeypatch.setenv("CQ_DB_URL", db_url)
    from cangqing_product.runtime.storage.db import Database

    db = Database(db_url)
    db.init()

    def drop() -> None:
        try:
            db.close()
        except Exception:
            pass
        try:
            from cangqing_product.runtime.storage.db import close_db_pools

            close_db_pools()
        except Exception:
            pass
        try:
            conn = _admin_connect(admin_url)
            try:
                conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            finally:
                conn.close()
        except Exception:
            pass

    return db, drop
