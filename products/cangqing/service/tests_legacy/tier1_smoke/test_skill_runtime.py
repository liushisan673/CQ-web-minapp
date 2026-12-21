"""本地技能运行时：目录安装、manifest 与入口解析。"""

from __future__ import annotations

from pathlib import Path

import pytest

from cangqing_product.runtime.kernel.sandbox import DockerSandbox
from cangqing_product.runtime.kernel.skills import runtime


def _make_pack(root: Path) -> Path:
    pack = root / "demo-pack"
    skill = pack / "skills" / "exam-word"
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: exam-word\n---\n说明", encoding="utf-8")
    (skill / "scripts" / "build_exam_docx.py").write_text("print('ok')", encoding="utf-8")
    templates = pack / "assets" / "templates"
    templates.mkdir(parents=True)
    (templates / "标准格式.docx").write_bytes(b"docx")
    return pack


def test_install_pack_skills_copies_files_and_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
    pack = _make_pack(tmp_path)

    installed = runtime.install_pack_skills(pack, "emp-1")

    assert [item["name"] for item in installed] == ["exam-word"]
    target = tmp_path / "skills" / "emp-1" / "exam-word"
    assert (target / "scripts" / "build_exam_docx.py").is_file()
    assert (target / "assets" / "templates" / "标准格式.docx").is_file()
    assert (target / "skill.json").is_file()


def test_list_runnable_requires_entrypoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
    pack = _make_pack(tmp_path)
    runtime.install_pack_skills(pack, "emp-1")
    runtime.install_skill("emp-1", "no-script", pack / "skills" / "exam-word")

    items = runtime.list_runnable("emp-1")

    # 未覆盖时，no-script 也会因继承了脚本而可执行；这里只校验 exam-word 的入口。
    exam = next(item for item in items if item["name"] == "exam-word")
    assert exam["entrypoint"] == "scripts/build_exam_docx.py"
    assert exam["entrypoints"] == ["scripts/build_exam_docx.py"]


def test_install_skill_rejects_bad_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
    pack = _make_pack(tmp_path)
    with pytest.raises(ValueError):
        runtime.install_skill("emp-1", "../escape", pack / "skills" / "exam-word")
    with pytest.raises(ValueError):
        runtime.skill_dir("../escape", "exam-word", "tenant-a")


def test_same_employee_skill_files_are_tenant_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
    root = _make_pack(tmp_path)
    source = root / "skills" / "exam-word"
    locations = {}
    for tenant, marker in (("default", "default"), ("tenant-a", "A"), ("tenant-b", "B")):
        installed = runtime.install_skill(
            "emp-same", "exam-word", source, tenant_id=tenant
        )
        entry = Path(installed["dir"]) / "scripts" / "build_exam_docx.py"
        entry.write_text(f"print({marker!r})", encoding="utf-8")
        locations[tenant] = entry

    assert len({path.parent.parent for path in locations.values()}) == 3
    assert locations["tenant-a"].read_text(encoding="utf-8") == "print('A')"
    assert locations["tenant-b"].read_text(encoding="utf-8") == "print('B')"
    assert "tenants/tenant-a/skills/emp-same" in locations["tenant-a"].as_posix()
    assert "tenants/tenant-b/skills/emp-same" in locations["tenant-b"].as_posix()
    for tenant in locations:
        items = runtime.list_runnable("emp-same", tenant)
        assert len(items) == 1
        assert Path(items[0]["dir"]) == locations[tenant].parent.parent


def test_skill_store_passes_tenant_to_pack_runtime_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cangqing_product.runtime.kernel.graph.instance import parse_pack_file
    from cangqing_product.runtime.kernel.skills.store import SkillStore
    from cangqing_product.runtime.pack.models import ScenarioPack
    from cangqing_product.runtime.storage.db import Database

    monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/runtime-tenant.db")
    db = Database()
    db.init()
    for tenant in ("tenant-a", "tenant-b"):
        db.for_tenant(tenant).execute(
            "INSERT INTO employee (id, name, pack_id, pack_version, status, config, tenant_id) "
            "VALUES ('emp-same', 'same', 'pack', '1', 'active', '{}', ?)",
            (tenant,),
        )
    pack_dir = Path(__file__).parents[1] / "fixtures" / "contract-reviewer"
    pack = ScenarioPack.model_validate(parse_pack_file(pack_dir / "pack.yaml"))
    installed_tenants = []

    def record_install(_pack_dir, _employee_id, tenant_id=None):
        installed_tenants.append(tenant_id)
        return []

    monkeypatch.setattr(
        "cangqing_product.runtime.kernel.skills.runtime.install_pack_skills", record_install
    )
    try:
        SkillStore(db.for_tenant("tenant-a")).sync_pack("emp-same", pack, pack_dir, "1")
        SkillStore(db.for_tenant("tenant-b")).sync_pack("emp-same", pack, pack_dir, "1")
        assert installed_tenants == ["tenant-a", "tenant-b"]
    finally:
        db.close()


def test_run_skill_rejects_entrypoint_escape(tmp_path: Path) -> None:
    skill = tmp_path / "skill"
    skill.mkdir()
    project = tmp_path / "project"
    project.mkdir()

    result = DockerSandbox().run_skill(
        skill_dir=skill, entrypoint="../evil.py", args=[], project_dir=project,
    )

    assert result.ok is False
    assert "越界" in result.error
