"""Windows 受限技能隔离（winguard）与 exam-word OMML Word 生成回归。"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import zipfile
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.llm.base import ToolCall
from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.runner.builtin_tools import build_builtin_tools
from cangqing_product.runtime.kernel.skills import isolation as iso
from cangqing_product.runtime.kernel.skills import runtime as skill_runtime
from cangqing_product.runtime.storage.db import Database


pytestmark = pytest.mark.skipif(
    os.name != "nt", reason="Windows 受限执行后端用例（winguard）",
)


def _make_skill(root: Path, code: str) -> Path:
    skill = root / "skills" / "demo"
    (skill / "scripts").mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text("---\nname: demo\n---\n说明", encoding="utf-8")
    (skill / "scripts" / "main.py").write_text(code, encoding="utf-8")
    return skill


def _run(
    skill: Path, work: Path, *, args: list[str] | None = None,
    session_id: str = "sess-win-1",
):
    return iso.run_skill_isolated(
        skill_dir=skill, entrypoint="scripts/main.py", args=args or [],
        work_dir=work, timeout_seconds=60, input_text="", session_id=session_id,
        writes_files=True,
    )


def test_win_guard_selected_on_windows(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_SKILL_EXECUTOR", "winguard")
    assert iso.isolation_available() is True
    assert iso.select_backend() == "winguard"
    monkeypatch.setenv("CQ_SKILL_EXECUTOR", "local")
    assert iso.select_backend() == "winguard"
    monkeypatch.setenv("CQ_SKILL_EXECUTOR", "auto")
    # 本机无可用 Docker/bwrap 时自动选择 Windows 受限后端
    assert iso.select_backend() in ("docker", "winguard")


def test_win_guard_allows_work_write_and_blocks_outside_escape(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_SKILL_EXECUTOR", "winguard")
    work = tmp_path / "work"
    work.mkdir()
    ok_skill = _make_skill(
        tmp_path / "ok",
        "from pathlib import Path\nPath('ok.txt').write_text('hello', encoding='utf-8')\nprint('done')\n",
    )
    ok = _run(ok_skill, work)
    assert ok.ok is True, ok.error + ok.stderr
    assert (work / "ok.txt").read_text(encoding="utf-8") == "hello"

    escape = tmp_path / "escaped.txt"
    bad_skill = _make_skill(
        tmp_path / "bad-write",
        f"open({str(escape)!r}, 'w', encoding='utf-8').write('evil')\n",
    )
    bad = _run(bad_skill, work)
    assert bad.ok is False
    assert escape.exists() is False
    assert "win_guard" in (bad.stderr + bad.error)

    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-VALUE", encoding="utf-8")
    read_skill = _make_skill(
        tmp_path / "bad-read",
        f"print(open({str(secret)!r}, encoding='utf-8').read())\n",
    )
    read_denied = _run(read_skill, work)
    assert read_denied.ok is False
    assert "TOP-SECRET-VALUE" not in read_denied.stdout + read_denied.stderr
    assert "win_guard" in (read_denied.stderr + read_denied.error)


def test_win_guard_blocks_network_and_subprocess(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_SKILL_EXECUTOR", "winguard")
    work = tmp_path / "work"
    work.mkdir()
    net_skill = _make_skill(
        tmp_path / "net",
        "import socket\nsocket.create_connection(('127.0.0.1', 9), timeout=1)\n",
    )
    net = _run(net_skill, work)
    assert net.ok is False
    assert "win_guard" in (net.stderr + net.error)

    proc_skill = _make_skill(
        tmp_path / "proc",
        "import subprocess\nsubprocess.run(['cmd', '/c', 'echo', 'x'], check=True)\n",
    )
    proc = _run(proc_skill, work)
    assert proc.ok is False
    assert "win_guard" in (proc.stderr + proc.error)


def test_exam_word_builds_omml_docx_in_winguard(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_SKILL_EXECUTOR", "winguard")
    service_dir = Path(__file__).resolve().parents[1]
    exam_dir = service_dir / "runtime" / "skills" / "editor-assistant" / "exam-word"
    assert (exam_dir / "scripts" / "build_exam_docx.py").is_file()
    work = tmp_path / "work"
    (work / "交付").mkdir(parents=True)
    content = {
        "title": "初中物理组稿测试",
        "questions": [
            {
                "type": "choice",
                "number": 1,
                "difficulty": 0.85,
                "stem": "密度公式 $\\frac{m}{V}$ 中，单位正确的是（ ）",
                "options": ["kg/m³", "m/kg", "kg·m³", "N/kg"],
                "answer": "A",
                "solution": "由 $\\rho=\\frac{m}{V}$ 可知单位为 kg/m³。",
            }
        ],
    }
    (work / "交付" / "exam-content.json").write_text(
        json.dumps(content, ensure_ascii=False), encoding="utf-8",
    )
    result = iso.run_skill_isolated(
        skill_dir=exam_dir,
        entrypoint="scripts/build_exam_docx.py",
        args=[
            "--input", "/work/交付/exam-content.json",
            "--output", "/work/output/初中物理_组稿.docx",
            "--template", "/skill/assets/templates/初中物理试题标准格式.docx",
        ],
        work_dir=work,
        timeout_seconds=120,
        input_text="",
        session_id="sess-exam-1",
        writes_files=True,
    )
    assert result.ok is True, result.error + result.stderr
    assert result.executor == "winguard"
    out_path = work / "output" / "sess-exam-1" / "初中物理_组稿.docx"
    assert out_path.is_file() and out_path.stat().st_size > 0
    with zipfile.ZipFile(out_path) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "http://schemas.openxmlformats.org/officeDocument/2006/math" in xml
    assert "<m:oMath" in xml or "<m:f>" in xml


def test_skill_exec_tool_exam_word_registers_pending_docx(tmp_path, monkeypatch):
    """工具级回归：skill.exec → winguard → exam-word 生成 docx 并登记为待审查变更。"""
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'exam.db'}")
    monkeypatch.setenv("CQ_SKILL_EXECUTOR", "winguard")
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES ('emp-1', '测试员工', 'pack-1', '1.0.0', 'active', '{}')"
    )
    try:
        service_dir = Path(__file__).resolve().parents[1]
        source = service_dir / "runtime" / "skills" / "editor-assistant" / "exam-word"
        dest = skill_runtime.skill_dir("emp-1", "exam-word")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(source, dest)
        manifest = json.loads((dest / "skill.json").read_text(encoding="utf-8"))
        manifest["files"] = manifest.get("files") or {}
        (dest / "skill.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

        store = ProjectStore(db)
        project = store.create(name="Word 生成", employee_id="emp-1", owner_id="alice")
        session = store.create_session(project["id"], "alice")
        content = {
            "title": "初中物理组稿测试",
            "questions": [{
                "type": "choice", "number": 1, "difficulty": 0.85,
                "stem": "密度公式 $\\frac{m}{V}$ 中，单位正确的是（ ）",
                "options": ["kg/m³", "m/kg", "kg·m³", "N/kg"],
                "answer": "A", "solution": "由 $\\rho=\\frac{m}{V}$ 可知。",
            }],
        }
        store.save_file(
            project["id"], "交付/exam-content.json",
            json.dumps(content, ensure_ascii=False).encode("utf-8"), "application/json",
        )

        async def scenario():
            _specs, fns = await build_builtin_tools(
                db, "emp-1", [], session_id=session["session_id"],
                user_id="alice",
            )
            assert "skill.exec" in fns
            return await fns["skill.exec"](ToolCall(
                id="exam-1", name="skill.exec",
                args={
                    "name": "exam-word",
                    "args": [
                        "--input", "/work/交付/exam-content.json",
                        "--output", "/work/交付/初中物理_组稿.docx",
                        "--template", "/skill/assets/templates/初中物理试题标准格式.docx",
                    ],
                },
            ))

        result = asyncio.run(scenario())
        assert result["ok"] is True, result
        assert result.get("pending_review") is True
        assert result.get("change_set_id")
        assert any(str(f.get("path", "")).endswith("初中物理_组稿.docx") for f in result["files"])
        assert not (store.root / project["id"] / "交付" / "初中物理_组稿.docx").exists()
    finally:
        db.close()
