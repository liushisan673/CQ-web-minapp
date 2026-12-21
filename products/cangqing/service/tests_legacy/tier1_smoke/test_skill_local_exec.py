"""技能本地可信执行（docs/43）：完整目录导入、本地执行、依赖安装与运行记录。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.skills import SkillStore
from cangqing_product.runtime.kernel.skills import runtime
from cangqing_product.runtime.kernel.skills.importer import import_skills
from cangqing_product.runtime.storage.db import Database


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _skill_files(script: str = "print('ok')") -> dict[str, bytes]:
    return {
        "exam-word/SKILL.md": (
            "---\nname: exam-word\ndescription: 试卷生成\n---\n先用脚本再说明。\n"
        ).encode("utf-8"),
        "exam-word/scripts/build_exam_docx.py": script.encode("utf-8"),
        "exam-word/requirements.txt": b"# no deps\n",
        "exam-word/assets/templates/template.docx": b"docx",
    }


def _db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Database:
    monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/runtime.db")
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
        "VALUES ('emp-1', 'same', 'pack', '1', 'active', '{}', 'default')"
    )
    return db


def test_zip_import_keeps_full_skill_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db(tmp_path, monkeypatch)
    try:
        result = import_skills(
            SkillStore(db), "emp-1", "demo.zip", _zip_bytes(_skill_files())
        )
        assert result["errors"] == []
        assert len(result["created"]) == 1
        skill = result["created"][0]
        assert skill["name"] == "exam-word"
        assert skill["execution_type"] == "code"
        assert skill["entrypoint"] == "scripts/build_exam_docx.py"
        assert skill["requirements"] == "requirements.txt"
        assert skill["trust_level"] == "local-trusted"
        assert skill["install_status"] == "pending"
        assert skill["skill_dir"].endswith("emp-1/exam-word")

        target = runtime.skills_root() / skill["skill_dir"]
        assert (target / "scripts" / "build_exam_docx.py").is_file()
        assert (target / "assets" / "templates" / "template.docx").is_file()
        manifest = runtime.read_manifest(target)
        assert manifest["requirements"] == "requirements.txt"
        assert "scripts/build_exam_docx.py" in manifest["files"]
        assert len(manifest["files"]["scripts/build_exam_docx.py"]) == 64
    finally:
        db.close()


def test_zip_import_rejects_path_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db(tmp_path, monkeypatch)
    try:
        raw = _zip_bytes({"../evil.py": b"print(1)", "SKILL.md": b"---\nname: x\n---\n"})
        with pytest.raises(Exception):
            import_skills(SkillStore(db), "emp-1", "bad.zip", raw)
    finally:
        db.close()


def test_zip_import_skips_existing_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db(tmp_path, monkeypatch)
    try:
        store = SkillStore(db)
        import_skills(store, "emp-1", "demo.zip", _zip_bytes(_skill_files()))
        again = import_skills(store, "emp-1", "demo.zip", _zip_bytes(_skill_files()))
        assert again["created"] == []
        assert again["skipped"] == ["exam-word"]
    finally:
        db.close()


def test_zip_import_keeps_top_level_markdown_instruction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db(tmp_path, monkeypatch)
    try:
        raw = _zip_bytes({"notes.md": "---\nname: notes\n---\n一段说明".encode("utf-8")})
        result = import_skills(SkillStore(db), "emp-1", "docs.zip", raw)
        assert [item["name"] for item in result["created"]] == ["notes"]
        assert result["created"][0]["execution_type"] == "instruction"
    finally:
        db.close()


def _runnable_skill(root: Path, script: str, *, name: str = "demo") -> Path:
    target = root / name
    (target / "scripts").mkdir(parents=True)
    (target / "SKILL.md").write_text(f"---\nname: {name}\n---\n说明", encoding="utf-8")
    (target / "scripts" / "main.py").write_text(script, encoding="utf-8")
    return target


def test_local_executor_maps_work_and_skill_paths(tmp_path: Path) -> None:
    from cangqing_product.runtime.kernel.skills.executor import LocalSkillExecutor

    skill = _runnable_skill(
        tmp_path / "skills",
        "import sys\nfrom pathlib import Path\n"
        "Path(sys.argv[1]).parent.mkdir(parents=True, exist_ok=True)\n"
        "Path(sys.argv[1]).write_text('ok', encoding='utf-8')\n"
        "print(sys.argv[1])\n",
    )
    project = tmp_path / "project"
    project.mkdir()

    result = LocalSkillExecutor().run(
        skill_dir=skill, entrypoint="scripts/main.py",
        args=["/work/交付/out.txt"], project_dir=project,
    )

    assert result.ok is True
    assert (project / "交付" / "out.txt").read_text(encoding="utf-8") == "ok"
    assert str(project / "交付" / "out.txt") in result.stdout


def test_local_executor_rejects_entrypoint_escape(tmp_path: Path) -> None:
    from cangqing_product.runtime.kernel.skills.executor import LocalSkillExecutor

    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "evil.py").write_text("print(1)", encoding="utf-8")

    result = LocalSkillExecutor().run(
        skill_dir=tmp_path, entrypoint="../evil.py", args=[], project_dir=project,
    )

    assert result.ok is False
    assert "越界" in result.error


def test_local_executor_strips_secret_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cangqing_product.runtime.kernel.skills.executor import LocalSkillExecutor

    monkeypatch.setenv("CQ_MASTER_KEY", "should-not-leak")
    monkeypatch.setenv("ERP_PLATFORM_JWT_SECRET", "should-not-leak")
    skill = _runnable_skill(
        tmp_path / "skills",
        "import os\nprint(os.environ.get('CQ_MASTER_KEY', ''))\n"
        "print(os.environ.get('ERP_PLATFORM_JWT_SECRET', ''))\n",
    )
    project = tmp_path / "project"
    project.mkdir()

    result = LocalSkillExecutor().run(
        skill_dir=skill, entrypoint="scripts/main.py", args=[], project_dir=project,
    )

    assert result.ok is True
    assert "should-not-leak" not in result.stdout


def test_local_executor_times_out(tmp_path: Path) -> None:
    from cangqing_product.runtime.kernel.skills.executor import LocalSkillExecutor

    skill = _runnable_skill(
        tmp_path / "skills", "import time\ntime.sleep(5)\nprint('done')\n"
    )
    project = tmp_path / "project"
    project.mkdir()

    result = LocalSkillExecutor().run(
        skill_dir=skill, entrypoint="scripts/main.py", args=[],
        project_dir=project, timeout_seconds=1,
    )

    assert result.ok is False
    assert "超时" in result.error


def test_ensure_venv_reuses_same_requirements_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cangqing_product.runtime.kernel.skills import deps

    monkeypatch.setenv("CQ_SKILL_ENVS_DIR", str(tmp_path / "envs"))
    skill = _runnable_skill(tmp_path / "skills", "print('ok')")
    (skill / "requirements.txt").write_text("# no deps\n", encoding="utf-8")

    first = deps.ensure_venv(
        skill_dir=skill, requirements="requirements.txt",
        employee_id="emp-1", skill_name="demo",
    )
    second = deps.ensure_venv(
        skill_dir=skill, requirements="requirements.txt",
        employee_id="emp-1", skill_name="demo",
    )

    assert first["status"] == "installed"
    assert first["reused"] is False
    assert second["status"] == "installed"
    assert second["reused"] is True
    venv = Path(first["venv"])
    assert (venv / "Scripts" / "python.exe").is_file() or (venv / "bin" / "python").is_file()
    assert runtime.read_manifest(skill)["venv"] == str(venv)


def test_ensure_venv_without_requirements_skips_pip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cangqing_product.runtime.kernel.skills import deps

    monkeypatch.setenv("CQ_SKILL_ENVS_DIR", str(tmp_path / "envs"))
    skill = _runnable_skill(tmp_path / "skills", "print('ok')")

    result = deps.ensure_venv(
        skill_dir=skill, requirements="", employee_id="emp-1", skill_name="demo",
    )

    assert result["status"] == "installed"
    assert "未声明 requirements" in result["log"]


def test_skill_run_log_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = _db(tmp_path, monkeypatch)
    try:
        store = SkillStore(db)
        skill = store.create(
            "emp-1", name="demo", instruction="说明", execution_type="code",
            entrypoint="scripts/main.py",
        )
        store.record_run(
            "emp-1", skill["id"], entrypoint="scripts/main.py", args=["--x", "1"],
            exit_code=0, duration_ms=12, stdout="out", stderr="", output_files=[],
            status="completed",
        )
        runs = store.runs("emp-1", skill["id"])
        assert len(runs) == 1
        assert runs[0]["args"] == ["--x", "1"]
        assert runs[0]["exit_code"] == 0
    finally:
        db.close()


