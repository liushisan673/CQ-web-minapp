from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/schedule-acl.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    db = Database()
    db.init()
    db.execute(
        "INSERT INTO employee (id, name, pack_id, pack_version, status, config) "
        "VALUES ('emp-1', '员工', 'pack', '1', 'active', '{}')"
    )
    with TestClient(build_component_app("kernel")) as http:
        yield http
    db.close()


def test_schedule_list_and_runs_use_project_membership(client):
    alice = {"x-cq-user": "alice", "x-cq-role": "member"}
    bob = {"x-cq-user": "bob", "x-cq-role": "member"}
    admin = {"x-cq-user": "root", "x-cq-role": "admin"}
    project = client.post(
        "/projects", json={"name": "秘密项目", "employee_id": "emp-1"}, headers=alice
    ).json()["project"]
    created = client.post(
        "/schedules",
        headers=admin,
        json={
            "name": "每日秘密", "project_id": project["id"], "prompt": "机密 prompt",
            "cron": "0 9 * * *", "timezone": "Asia/Shanghai", "enabled": True,
        },
    )
    assert created.status_code == 200, created.text
    schedule_id = created.json()["schedule"]["id"]

    session = client.post(f"/projects/{project['id']}/sessions", headers=alice).json()["session"]
    assert client.get(f"/sessions/{session['session_id']}/messages", headers=bob).status_code == 404
    assert client.get(f"/sessions/{session['session_id']}/messages", headers=alice).status_code == 200

    assert client.get("/schedules", headers=bob).json()["items"] == []
    denied = client.get(f"/schedules/{schedule_id}/runs", headers=bob)
    assert denied.status_code == 404
    assert client.get(f"/schedules/{schedule_id}/runs", headers=alice).status_code == 200
    assert len(client.get("/schedules", headers=alice).json()["items"]) == 1
    assert len(client.get("/schedules", headers=admin).json()["items"]) == 1

    member = client.post(
        f"/projects/{project['id']}/members",
        json={"user_id": "bob", "role": "viewer"}, headers=alice,
    )
    assert member.status_code == 200, member.text
    visible = client.get("/schedules", headers=bob)
    assert [item["id"] for item in visible.json()["items"]] == [schedule_id]
    assert client.get(f"/schedules/{schedule_id}/runs", headers=bob).status_code == 200

    # viewer 可读运行记录，但不能执行/修改/删除管理动作。
    assert client.post(f"/schedules/{schedule_id}/run", headers=bob).status_code == 403
    assert client.delete(f"/schedules/{schedule_id}", headers=bob).status_code == 403

    blocked = client.delete(f"/projects/{project['id']}", headers=alice)
    assert blocked.status_code == 409, blocked.text
    assert client.get(f"/projects/{project['id']}", headers=alice).status_code == 200
    assert client.delete(f"/schedules/{schedule_id}", headers=admin).status_code == 200
    assert client.delete(f"/projects/{project['id']}", headers=alice).status_code == 200
