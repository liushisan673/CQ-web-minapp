"""回归：刷新恢复终态消息落库顺序 + 技能中间产物不计入文件变更。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from cangqing_product.runtime.kernel.projects import ProjectStore
from cangqing_product.runtime.kernel.projects.changes import ChangeContext, ChangeService
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.services.cangqing_executor import CangqingKernelExecutor
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    database = Database(f"sqlite:///{tmp_path}/regression.db")
    database.init()
    database.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES (?,?,?,?,?,?)",
        ("emp-1", "测试员工", "pack-1", "1.0.0", "active", "{}"),
    )
    yield database
    database.close()


def _setup_changes(db):
    store = ProjectStore(db)
    project_id = store.create(name="R", employee_id="emp-1", owner_id="alice")["id"]
    store.save_file(project_id, "a.txt", b"old\n", "text/plain")
    return store, ChangeService(db, store=store), project_id


def _ctx(turn: str = "t1"):
    return ChangeContext(
        session_id="s1", employee_id="emp-1", turn_key=turn,
        origin_type="web_session", origin_id="s1",
    )


def test_intermediate_skill_inputs_hidden_from_change_stats_and_detail(db):
    store, service, project_id = _setup_changes(db)
    ctx = _ctx()
    intermediate = service.stage_write(
        project_id, "交付/exam-content.json", b'{"items":[]}', "application/json", ctx,
    )
    script = service.stage_write(
        project_id, "交付/circuit.py", b"import schemdraw\n", "text/x-python", ctx,
    )
    final = service.stage_write(
        project_id, "交付/初中物理_组稿.docx", b"PK\x03\x04final", "application/octet-stream", ctx,
    )
    modified = service.stage_write(project_id, "a.txt", b"old\nv2\n", "text/plain", ctx)
    cs_id = final["change_set_id"]
    assert intermediate["change_set_id"] == script["change_set_id"] == cs_id

    # 只标记新增且 pending 的中间产物；已有文件修改不会被隐藏
    assert service.mark_intermediate(
        project_id, cs_id,
        ["交付/exam-content.json", "交付/circuit.py", "a.txt", "不存在.txt"],
    ) == ["交付/circuit.py", "交付/exam-content.json"]
    assert service.mark_intermediate(
        project_id, cs_id, ["a.txt"],
    ) == []

    detail = service.get_change_set_detail(project_id, cs_id)
    visible_paths = {item["new_path"] for item in detail["items"]}
    assert visible_paths == {"交付/初中物理_组稿.docx", "a.txt"}
    assert detail["file_count"] == 2
    assert detail["stats"] == {"added": 1, "modified": 1, "deleted": 0, "renamed": 0}
    assert set(detail["origin_meta"]["intermediate_paths"]) == {
        "交付/circuit.py", "交付/exam-content.json",
    }

    listed = service.list_change_sets(project_id, open=True)
    assert len(listed["items"]) == 1
    assert listed["items"][0]["file_count"] == 2
    assert listed["items"][0]["stats"] == {"added": 1, "modified": 1, "deleted": 0, "renamed": 0}

    summary = service.pending_changes_summary(project_id)
    assert "交付/exam-content.json" not in summary
    assert "交付/circuit.py" not in summary
    assert "交付/初中物理_组稿.docx" in summary

    # 同轮技能/模型仍可通过 pending 覆盖层读取中间产物；整单接受后一并生效
    effective = {item["path"] for item in service.list_files_effective(project_id, "s1")}
    assert {"交付/exam-content.json", "交付/circuit.py", "交付/初中物理_组稿.docx"} <= effective
    service.accept_change_set(project_id, cs_id, actor="alice")
    live = {item["path"] for item in store.list_files(project_id)}
    assert {"交付/exam-content.json", "交付/circuit.py", "交付/初中物理_组稿.docx"} <= live


def test_auto_accept_intermediates_when_final_document_produced(db):
    store, service, project_id = _setup_changes(db)
    ctx = _ctx("t-doc")
    script = service.stage_write(
        project_id, "交付/circuit_fault.py", b"import schemdraw\n", "text/x-python", ctx,
    )
    service.stage_write(
        project_id, "交付/circuit_fault.svg", b"<svg/>", "image/svg+xml", ctx,
    )
    service.stage_write(
        project_id, "交付/circuit_fault.jpg", b"\xff\xd8\xff", "image/jpeg", ctx,
    )
    service.stage_write(
        project_id, "交付/exam-content-fault.json", b'{"items":[]}', "application/json", ctx,
    )
    doc = service.stage_write(
        project_id, "交付/试卷.docx", b"PK\x03\x04final", "application/octet-stream", ctx,
    )
    cs_id = doc["change_set_id"]
    assert script["change_set_id"] == cs_id
    service.mark_intermediate(project_id, cs_id, ["交付/circuit_fault.py"])

    accepted = service.auto_accept_turn_intermediates(project_id, "t-doc")
    assert accepted == [
        "交付/circuit_fault.jpg", "交付/circuit_fault.py",
        "交付/circuit_fault.svg", "交付/exam-content-fault.json",
    ]
    live = {item["path"] for item in store.list_files(project_id)}
    assert {
        "交付/circuit_fault.jpg", "交付/circuit_fault.py",
        "交付/circuit_fault.svg", "交付/exam-content-fault.json",
    } <= live
    assert "交付/试卷.docx" not in live

    detail = service.get_change_set_detail(project_id, cs_id)
    assert {item["new_path"] for item in detail["items"]} == {"交付/试卷.docx"}
    assert detail["open"] is True
    listed = service.list_change_sets(project_id, open=True)
    assert [item["id"] for item in listed["items"]] == [cs_id]
    assert listed["items"][0]["stats"] == {
        "added": 1, "modified": 0, "deleted": 0, "renamed": 0,
    }

    service.accept_change_set(project_id, cs_id, actor="alice")
    live = {item["path"] for item in store.list_files(project_id)}
    assert "交付/试卷.docx" in live


def test_auto_accept_with_markdown_and_keep_scripts_without_deliverable(db):
    store, service, project_id = _setup_changes(db)
    ctx = _ctx("t-script")
    service.stage_write(project_id, "交付/helper.py", b"pass\n", "text/x-python", ctx)
    service.stage_write(project_id, "交付/main.py", b"print('hi')\n", "text/x-python", ctx)
    cs_id = service.stage_write(
        project_id, "交付/readme.md", b"# doc\n", "text/markdown", ctx,
    )["change_set_id"]
    accepted = service.auto_accept_turn_intermediates(project_id, "t-script")
    assert accepted == ["交付/helper.py", "交付/main.py"]
    detail = service.get_change_set_detail(project_id, cs_id)
    assert {item["new_path"] for item in detail["items"]} == {"交付/readme.md"}
    live = {item["path"] for item in store.list_files(project_id)}
    assert {"交付/helper.py", "交付/main.py"} <= live
    assert "交付/readme.md" not in live

    _store2, service2, project2 = _setup_changes(db)
    ctx2 = _ctx("t-only-script")
    service2.stage_write(project2, "交付/helper.py", b"pass\n", "text/x-python", ctx2)
    script_cs = service2.stage_write(
        project2, "交付/main.py", b"print('hi')\n", "text/x-python", ctx2,
    )["change_set_id"]
    assert service2.auto_accept_turn_intermediates(project2, "t-only-script") == []
    assert {
        item["new_path"] for item in service2.get_change_set_detail(project2, script_cs)["items"]
    } == {"交付/helper.py", "交付/main.py"}


def test_final_deliverable_never_marked_or_auto_accepted_as_intermediate(db):
    store, service, project_id = _setup_changes(db)
    ctx = _ctx("t-final")
    modified = service.stage_write(
        project_id, "a.txt", b"old\nv2\n", "text/plain", ctx,
    )
    doc = service.stage_write(
        project_id, "交付/最终试卷.docx", b"PK\x03\x04final", "application/octet-stream", ctx,
    )
    cs_id = doc["change_set_id"]
    assert modified["change_set_id"] == cs_id
    # 正式交付文档不应被 mark_intermediate 标记
    assert service.mark_intermediate(
        project_id, cs_id, ["交付/最终试卷.docx"],
    ) == []

    # 模拟历史脏数据：origin_meta 里混入正式交付文档
    row = service._get_cs_row(project_id, cs_id)
    meta = json.loads(row[4]) if isinstance(row[4], str) else dict(row[4] or {})
    meta["intermediate_paths"] = sorted(set(meta.get("intermediate_paths") or []) | {"交付/最终试卷.docx"})
    db.execute(
        "UPDATE artifact_change_set SET origin_meta = ? WHERE id = ?",
        (json.dumps(meta, ensure_ascii=False), cs_id),
    )

    accepted = service.auto_accept_turn_intermediates(project_id, "t-final")
    # 修改过的辅助文件（a.txt）自动接受；正式交付 docx 必须保留待审查
    assert accepted == ["a.txt"]
    detail = service.get_change_set_detail(project_id, cs_id)
    assert {item["new_path"] for item in detail["items"]} == {"交付/最终试卷.docx"}
    assert detail["open"] is True
    live = {item["path"]: item for item in store.list_files(project_id)}
    assert live["a.txt"]["size"] == len(b"old\nv2\n")
    assert "交付/最终试卷.docx" not in live


def test_auto_accept_turn_deliverables_publishes_consumer_docx(db):
    store, service, project_id = _setup_changes(db)
    ctx = _ctx("t-consumer")
    service.stage_write(
        project_id, "交付/circuit.jpg", b"\xff\xd8\xff", "image/jpeg", ctx,
    )
    doc = service.stage_write(
        project_id, "交付/初中物理_电学综合题.docx", b"PK\x03\x04final",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document", ctx,
    )
    # 正常顺序：runner 收口先自动接受中间产物，消费端再把正式交付文档自动入库
    assert service.auto_accept_turn_intermediates(project_id, "t-consumer") == ["交付/circuit.jpg"]
    live = {item["path"] for item in store.list_files(project_id)}
    assert "交付/circuit.jpg" in live
    assert "交付/初中物理_电学综合题.docx" not in live
    published = service.auto_accept_turn_deliverables(project_id, "t-consumer")
    assert [item["path"] for item in published] == ["交付/初中物理_电学综合题.docx"]
    assert published[0]["size"] == len(b"PK\x03\x04final")
    live = {item["path"] for item in store.list_files(project_id)}
    assert "交付/初中物理_电学综合题.docx" in live
    detail = service.get_change_set_detail(project_id, doc["change_set_id"])
    by_path = {item["new_path"]: item for item in detail["items"]}
    assert by_path["交付/初中物理_电学综合题.docx"]["status"] == "accepted"
    assert service.auto_accept_turn_deliverables(project_id, "t-consumer") == []


def test_finalize_persists_assistant_before_message_out(db):
    order: list[str] = []

    class _Recorder:
        def emit(self, *, event_type: str, **kwargs: Any):
            order.append(f"emit:{event_type}")
            return SimpleNamespace(event_id="ev-1")

        def query_events(self, **kwargs: Any):
            return []

    runner = KernelRunner(db, model=SimpleNamespace(provider="fake"))
    runner.recorder = _Recorder()  # type: ignore[assignment]
    instance = SimpleNamespace(employee_id="emp-1", name="测试员工")
    result = {
        "messages": [
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "完整输出"},
        ]
    }

    def _on_final(text: str) -> None:
        order.append(f"persist:{text}")

    finalized = runner._finalize(
        instance, "s1", "web", result, {}, [],
        on_final_text=_on_final,
    )
    assert finalized.final_text == "完整输出"
    assert order[0] == "persist:完整输出"
    assert order.index("persist:完整输出") < order.index("emit:message_out")


async def test_executor_persists_assistant_once_via_runner_hook(db):
    appended: list[tuple[str, str]] = []

    class _Store:
        def append_message(self, session_id: str, role: str, content: str, meta=None):
            appended.append((role, content))

    class _Runner:
        recorder = None
        db = None

        async def run(self, employee_id: str, message: str, **kwargs: Any):
            hook = kwargs.get("on_final_text")
            if hook is not None:
                hook("最终回答")
            return SimpleNamespace(
                session_id=kwargs.get("session_id") or "s1",
                interrupts=[],
                status="completed",
                final_text="最终回答",
                event_ids=[],
                meta={},
            )

        async def pending_interrupts(self, session_id: str):
            return []

    request = SimpleNamespace(
        conversation_id="s1", tenant_id="default", run_id="r1",
        actor=SimpleNamespace(id="alice", display_name="Alice"),
        agent=SimpleNamespace(id="agent"),
        input=SimpleNamespace(message="hi"),
        metadata={"employee_id": "emp-1", "project_id": "p1", "session_id": "s1"},
    )
    context = SimpleNamespace(
        request=request, cancel_event=asyncio.Event(), resume=None,
        run_id="r1", services={},
    )

    class _Sink:
        def __init__(self):
            self.events: list[tuple[str, dict[str, Any]]] = []

        async def emit(self, event_type: str, data=None):
            self.events.append((event_type, dict(data or {})))

        async def artifact(self, **kwargs):
            pass

    sink = _Sink()
    executor = CangqingKernelExecutor(_Runner(), message_store=_Store())
    await executor._execute(context, sink, None)
    assert appended == [
        ("user", "hi"),
        ("assistant", "最终回答"),
    ]
    model_message = [data for event, data in sink.events if event == "model_message"]
    assert model_message and model_message[0]["text"] == "最终回答"
