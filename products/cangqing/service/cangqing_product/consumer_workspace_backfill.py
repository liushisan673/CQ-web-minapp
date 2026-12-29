"""B2-10 · 消费端历史数据 owner/run_id 回填脚本（migration 072 配套）。

把存量 `project`/`session` 的 `owner_user_id` 从 `owner_id`（用户名）解析回填为
统一 `user_id`（经 `auth_user` 目录匹配），并从消息 `meta` 回填
`session_message.run_id`。dry-run / 分批 / 可重跑；无法解析的行只出报告，
不误写、不修改历史归属（不改 `owner_id`/`user_id`）。

用法（在 `products/cangqing/service` 下）::

    python -m cangqing_product.consumer_workspace_backfill --dry-run
    python -m cangqing_product.consumer_workspace_backfill --apply --batch 500
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

logger = logging.getLogger("cangqing_product.consumer_workspace_backfill")


def _db():
    from cangqing_product.runtime.storage.db import Database

    return Database()


def _tenant_ids(db) -> list[str]:
    rows = db.query("SELECT DISTINCT tenant_id FROM project")
    return [str(r[0] or "default") for r in rows] or ["default"]


def backfill_owner_user_id(db, tenant: str, batch: int, apply: bool) -> dict[str, int]:
    """project/session.owner_user_id ← owner_id/user_id 经 auth_user 目录解析。"""
    stats = {"project_scanned": 0, "project_resolved": 0, "project_unresolved": 0,
             "session_scanned": 0, "session_resolved": 0, "session_unresolved": 0}
    rows = db.query(
        "SELECT p.id, p.owner_id FROM project p "
        "WHERE p.tenant_id = ? AND COALESCE(p.owner_user_id, '') = '' "
        "ORDER BY p.created_at LIMIT ?",
        (tenant, batch),
    )
    for project_id, owner_id in rows:
        stats["project_scanned"] += 1
        user_id = _resolve_user_id(db, tenant, str(owner_id or ""))
        if user_id:
            stats["project_resolved"] += 1
            if apply:
                db.execute(
                    "UPDATE project SET owner_user_id = ? WHERE id = ? AND tenant_id = ? "
                    "AND COALESCE(owner_user_id, '') = ''",
                    (user_id, str(project_id), tenant),
                )
        else:
            stats["project_unresolved"] += 1
            logger.warning("[backfill] project %s owner=%s 无法解析 user_id（保留空值）",
                           project_id, owner_id)
    rows = db.query(
        "SELECT s.id, s.user_id, s.project_id FROM session s "
        "WHERE s.tenant_id = ? AND COALESCE(s.owner_user_id, '') = '' "
        "ORDER BY s.created_at LIMIT ?",
        (tenant, batch),
    )
    for session_id, user_ref, project_id in rows:
        stats["session_scanned"] += 1
        user_id = _resolve_user_id(db, tenant, str(user_ref or ""))
        if not user_id and str(project_id or ""):
            rows2 = db.query(
                "SELECT owner_user_id FROM project WHERE id = ? AND tenant_id = ?",
                (str(project_id), tenant),
            )
            if rows2 and str(rows2[0][0] or ""):
                user_id = str(rows2[0][0])
        if user_id:
            stats["session_resolved"] += 1
            if apply:
                db.execute(
                    "UPDATE session SET owner_user_id = ? WHERE id = ? AND tenant_id = ? "
                    "AND COALESCE(owner_user_id, '') = ''",
                    (user_id, str(session_id), tenant),
                )
        else:
            stats["session_unresolved"] += 1
            logger.warning("[backfill] session %s user=%s 无法解析 user_id（保留空值）",
                           session_id, user_ref)
    return stats


def _resolve_user_id(db, tenant: str, owner_ref: str) -> str:
    """用户名/uuid → auth_user.user_id；解析失败返回空串。"""
    ref = str(owner_ref or "").strip()
    if not ref:
        return ""
    rows = db.query(
        "SELECT user_id FROM auth_user WHERE tenant_id = ? AND username = ? LIMIT 1",
        (tenant, ref),
    )
    if rows:
        return str(rows[0][0] or "")
    rows = db.query(
        "SELECT user_id FROM auth_user WHERE tenant_id = ? AND user_id = ? LIMIT 1",
        (tenant, ref),
    )
    if rows:
        return str(rows[0][0] or "")
    return ""


def backfill_message_run_id(db, tenant: str, batch: int, apply: bool) -> dict[str, int]:
    """session_message.run_id ← meta 中的 run_id/core_run_id（可重跑）。"""
    stats = {"scanned": 0, "resolved": 0, "unresolved": 0}
    rows = db.query(
        "SELECT id, meta FROM session_message WHERE tenant_id = ? "
        "AND COALESCE(run_id, '') = '' ORDER BY created_at LIMIT ?",
        (tenant, batch),
    )
    for message_id, meta_raw in rows:
        stats["scanned"] += 1
        run_id = ""
        try:
            meta = json.loads(str(meta_raw or "{}") or "{}")
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict):
            run_id = str(meta.get("run_id") or meta.get("core_run_id") or "")
        if run_id:
            stats["resolved"] += 1
            if apply:
                db.execute(
                    "UPDATE session_message SET run_id = ? WHERE id = ? AND tenant_id = ?",
                    (run_id, str(message_id), tenant),
                )
        else:
            stats["unresolved"] += 1
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="消费端 owner_user_id/run_id 历史回填")
    parser.add_argument("--apply", action="store_true", help="执行写回；缺省为 dry-run")
    parser.add_argument("--batch", type=int, default=500, help="每轮处理行数（可重跑）")
    parser.add_argument("--tenant", default="", help="限定租户键；缺省扫描全部")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    db = _db()
    tenants = [args.tenant] if args.tenant else _tenant_ids(db)
    total: dict[str, dict[str, int]] = {}
    for tenant in tenants:
        total[tenant] = {
            **backfill_owner_user_id(db, tenant, args.batch, args.apply),
            **backfill_message_run_id(db, tenant, args.batch, args.apply),
        }
    mode = "apply" if args.apply else "dry-run"
    for tenant, stats in total.items():
        logger.info("[backfill:%s:%s] %s", mode, tenant, json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
