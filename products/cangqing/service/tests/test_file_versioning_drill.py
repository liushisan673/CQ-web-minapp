"""真实进程强杀恢复演练：子进程在提交前/清理前被 os._exit 终止，重启后扫描恢复。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.apply import ApplyEngine, recover_all_pending
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/drill.db")
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    # 模拟崩溃后租约 TTL 到期（默认 30s 过长，演练用短 TTL 配置）
    monkeypatch.setenv("CQ_PROJECT_LOCK_TTL_SECONDS", "0.5")
    database = Database()
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "演练员工", "pack-1", "1.0.0", "active", "{}"),
    )
    yield database
    database.close()


_CHILD_SCRIPT = """
import os
from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.kernel.projects.store import ProjectStore
from cangqing_product.runtime.kernel.projects.changes import ChangeService
from cangqing_product.runtime.kernel.projects import apply as apply_mod

mode = os.environ["DRILL_MODE"]
if mode == "before_commit":
    def kill(*args, **kwargs):
        os._exit(42)
    apply_mod.ProjectLock.assert_fence_in_tx = staticmethod(kill)
elif mode == "after_commit_before_cleanup":
    def kill_cleanup(self, *args, **kwargs):
        os._exit(43)
    apply_mod.ApplyEngine._cleanup_apply = kill_cleanup

db = Database()
store = ProjectStore(db)
service = ChangeService(db, store=store)
try:
    service.accept_change_set(
        os.environ["DRILL_PROJECT"], os.environ["DRILL_CS"],
        actor="alice",
    )
except BaseException:
    pass
os._exit(0)
"""


def _setup_offer(db, tmp_path: Path):
    store = ProjectStore(db)
    project_id = store.create(name="强杀演练", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"old", "text/plain")
    service = ChangeService(db, store=store)
    offer = service.stage_write(
        project_id, "a.txt", b"new-after-crash", "text/plain",
        ChangeContext(session_id="s1", employee_id="emp-1", turn_key="drill-turn"),
    )
    script = tmp_path / "drill_child.py"
    script.write_text(_CHILD_SCRIPT, encoding="utf-8")
    return store, service, project_id, offer


def _run_child(tmp_path: Path, project_id: str, cs_id: str, mode: str) -> int:
    env = dict(os.environ)
    env.update({
        "DRILL_MODE": mode,
        "DRILL_PROJECT": project_id,
        "DRILL_CS": cs_id,
        "PYTHONPATH": str(Path.cwd()),
    })
    result = subprocess.run(
        [sys.executable, str(tmp_path / "drill_child.py")],
        cwd=str(Path.cwd()), env=env, capture_output=True, text=True, timeout=60,
    )
    return result.returncode


def test_real_process_kill_before_commit_recovers_old_state(db, tmp_path):
    store, service, project_id, offer = _setup_offer(db, tmp_path)
    code = _run_child(tmp_path, project_id, offer["change_set_id"], "before_commit")
    assert code == 42
    # 子进程已完成文件替换但未提交 DB
    assert store.root.joinpath(project_id, "a.txt").read_bytes() == b"new-after-crash"
    live = db.query(
        "SELECT sha256, revision_no FROM project_file WHERE tenant_id = 'default' AND project_id = ?",
        (project_id,),
    )[0]
    assert live[1] == 1  # DB 仍是旧版本
    rows = db.query(
        "SELECT apply_status, cleanup_status FROM artifact_apply_log WHERE project_id = ?",
        (project_id,),
    )
    assert rows and rows[0][0] == "applied"
    # 进程重启扫描：等待崩溃进程的写租约 TTL 过期后接管恢复
    time.sleep(0.7)
    summary = recover_all_pending()
    assert summary["recovered"] >= 1
    assert store.read_text(project_id, "a.txt")["text"] == "old"
    detail = service.get_change_set_detail(project_id, offer["change_set_id"])
    assert detail["items"][0]["status"] == "pending"
    row = db.query(
        "SELECT apply_status, cleanup_status, recovery_state FROM artifact_apply_log "
        "WHERE project_id = ? ORDER BY created_at DESC LIMIT 1",
        (project_id,),
    )[0]
    assert tuple(row) == ("recovered", "completed", "none")
    # 恢复后可正常重新接受
    accepted = service.accept_change_set(project_id, offer["change_set_id"], actor="alice")
    assert accepted["detail"] == "ok"
    assert store.read_text(project_id, "a.txt")["text"] == "new-after-crash"


def test_real_process_kill_after_commit_before_cleanup_keeps_new_state(db, tmp_path):
    store, service, project_id, offer = _setup_offer(db, tmp_path)
    code = _run_child(tmp_path, project_id, offer["change_set_id"], "after_commit_before_cleanup")
    assert code == 43
    # 提交已生效：正式文件为新内容，DB 已更新，变更项已接受
    assert store.read_text(project_id, "a.txt")["text"] == "new-after-crash"
    live = db.query(
        "SELECT revision_no FROM project_file WHERE tenant_id = 'default' AND project_id = ?",
        (project_id,),
    )[0]
    assert live[0] == 2
    detail = service.get_change_set_detail(project_id, offer["change_set_id"])
    assert detail["items"][0]["status"] == "accepted"
    rev_count_before = db.query(
        "SELECT COUNT(*) FROM project_revision WHERE tenant_id = 'default' AND project_id = ?",
        (project_id,),
    )[0][0]
    row = db.query(
        "SELECT apply_status, cleanup_status FROM artifact_apply_log WHERE project_id = ?",
        (project_id,),
    )[0]
    assert tuple(row) == ("committed", "pending")
    # 重启扫描仅补清理，不回滚已提交结果、不新增修订
    time.sleep(0.7)
    summary = recover_all_pending()
    assert summary["cleaned"] >= 1
    assert store.read_text(project_id, "a.txt")["text"] == "new-after-crash"
    row = db.query(
        "SELECT apply_status, cleanup_status FROM artifact_apply_log WHERE project_id = ?",
        (project_id,),
    )[0]
    assert tuple(row) == ("committed", "completed")
    assert db.query(
        "SELECT COUNT(*) FROM project_revision WHERE tenant_id = 'default' AND project_id = ?",
        (project_id,),
    )[0][0] == rev_count_before
