"""G3.1c 组织/部门同步：组织树、移动/环校验、批量导入、成员归属即时生效。

对应 docs/66 B1「组织/部门同步」；无外部 HR 系统，先做手工组织树 + JSON/CSV 导入。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.services.auth import hash_password
from cangqing_product.runtime.storage.db import Database


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/org.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    database = Database()
    database.init()
    return database


def _headers(tenant: str = "default", user: str = "platform", role: str = "admin") -> dict:
    return {"x-cq-user": user, "x-cq-role": role, "X-CQ-Tenant-ID": tenant}


def _kernel(db) -> TestClient:
    return TestClient(build_component_app("kernel"))


def _create_user(db, tenant: str, username: str, role: str = "member") -> None:
    now = "2026-12-10T00:00:00+00:00"
    db.execute(
        "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
        "created_at, updated_at) VALUES (?,?,?,?, 'active', ?, ?)",
        (tenant, username, hash_password("pass-1234"), role, now, now),
    )


def test_create_tree_and_list_nested(db):
    kernel = _kernel(db)
    for body in (
        {"dept_id": "D001", "name": "总部"},
        {"dept_id": "D002", "name": "研发部", "parent_id": "D001", "sort_order": 2},
        {"dept_id": "D003", "name": "财务部", "parent_id": "D001", "sort_order": 1},
    ):
        assert kernel.post("/departments", headers=_headers(), json=body).status_code == 200

    payload = kernel.get("/departments", headers=_headers()).json()
    assert payload["total"] == 3
    roots = payload["items"]
    assert [node["dept_id"] for node in roots] == ["D001"]
    assert [child["dept_id"] for child in roots[0]["children"]] == ["D003", "D002"]
    # 重复创建与不存在的上级被拒绝。
    assert kernel.post("/departments", headers=_headers(), json={
        "dept_id": "D001", "name": "重复",
    }).status_code == 409
    assert kernel.post("/departments", headers=_headers(), json={
        "dept_id": "D004", "name": "孤儿", "parent_id": "NO-SUCH",
    }).status_code == 409


def test_move_rejects_cycle_and_delete_requires_empty(db):
    kernel = _kernel(db)
    kernel.post("/departments", headers=_headers(), json={"dept_id": "A", "name": "A"})
    kernel.post("/departments", headers=_headers(), json={
        "dept_id": "B", "name": "B", "parent_id": "A",
    })
    kernel.post("/departments", headers=_headers(), json={
        "dept_id": "C", "name": "C", "parent_id": "B",
    })
    # A 挂到 C 下会成环。
    assert kernel.patch("/departments/A", headers=_headers(), json={
        "parent_id": "C",
    }).status_code == 409
    assert kernel.patch("/departments/A", headers=_headers(), json={
        "parent_id": "A",
    }).status_code == 409

    # 有子部门不能删；改名/停用可用。
    assert kernel.delete("/departments/A", headers=_headers()).status_code == 409
    paused = kernel.patch("/departments/C", headers=_headers(), json={"status": "disabled"})
    assert paused.status_code == 200
    assert paused.json()["department"]["status"] == "disabled"
    assert kernel.delete("/departments/C", headers=_headers()).status_code == 200
    assert kernel.delete("/departments/C", headers=_headers()).status_code == 404


def test_import_json_and_csv_with_members(db):
    kernel = _kernel(db)
    _create_user(db, "default", "alice")
    _create_user(db, "default", "bob")

    dry = kernel.post("/departments/import", headers=_headers(), json={
        "departments": [
            {"dept_id": "D001", "name": "总部"},
            {"dept_id": "D002", "name": "研发部", "parent_id": "D001"},
        ],
        "members": [{"username": "alice", "dept_id": "D002"}],
        "dry_run": True,
    }).json()
    assert dry["departments"] == {"created": 2, "updated": 0}
    assert dry["members"] == 1
    assert kernel.get("/departments", headers=_headers()).json()["total"] == 0

    applied = kernel.post("/departments/import", headers=_headers(), json={
        "departments": [
            {"dept_id": "D001", "name": "总部"},
            {"dept_id": "D002", "name": "研发部", "parent_id": "D001"},
        ],
        "members": [{"username": "alice", "dept_id": "D002"}],
    })
    assert applied.status_code == 200, applied.text
    assert applied.json()["departments"] == {"created": 2, "updated": 0}

    # CSV 再导入：已存在则更新，新增子部门。
    csv_text = "dept_id,name,parent_id,sort_order\nD001,集团总部,,0\nD003,测试组,D002,1\n"
    result = kernel.post("/departments/import", headers=_headers(), json={
        "csv": csv_text,
        "members": [{"username": "bob", "dept_id": "D003"}],
    })
    assert result.status_code == 200, result.text
    assert result.json()["departments"] == {"created": 1, "updated": 1}

    flat = {item["dept_id"]: item for item in
            kernel.get("/departments", headers=_headers()).json()["flat"]}
    assert flat["D001"]["name"] == "集团总部"
    assert flat["D002"]["member_count"] == 1
    assert flat["D003"]["member_count"] == 1

    # 目录即时反映归属（无需重登/缓存）。
    users = {item["username"]: item for item in
             kernel.get("/auth/users", headers=_headers()).json()["items"]}
    assert users["alice"]["department_id"] == "D002"
    assert users["alice"]["department_name"] == "研发部"
    assert users["bob"]["department_name"] == "测试组"


def test_import_rejects_unknown_parent_and_unknown_member(db):
    kernel = _kernel(db)
    bad_parent = kernel.post("/departments/import", headers=_headers(), json={
        "departments": [{"dept_id": "X", "name": "X", "parent_id": "MISSING"}],
    })
    assert bad_parent.status_code == 400
    assert "上级" in bad_parent.json()["detail"]

    bad_member = kernel.post("/departments/import", headers=_headers(), json={
        "departments": [{"dept_id": "X", "name": "X"}],
        "members": [{"username": "ghost", "dept_id": "X"}],
    })
    assert bad_member.status_code == 400
    assert kernel.get("/departments", headers=_headers()).json()["total"] == 0

    bad_csv = kernel.post("/departments/import", headers=_headers(), json={
        "csv": "id,title\n1,2\n",
    })
    assert bad_csv.status_code == 400


def test_member_assign_endpoint_and_disabled_department(db):
    kernel = _kernel(db)
    _create_user(db, "default", "carol")
    kernel.post("/departments", headers=_headers(), json={"dept_id": "D1", "name": "一部"})
    kernel.post("/departments", headers=_headers(), json={"dept_id": "D2", "name": "二部"})

    assigned = kernel.post("/auth/users/carol/department", headers=_headers(), json={
        "department_id": "D1",
    })
    assert assigned.status_code == 200
    users = {item["username"]: item for item in
             kernel.get("/auth/users", headers=_headers()).json()["items"]}
    assert users["carol"]["department_id"] == "D1"

    kernel.patch("/departments/D2", headers=_headers(), json={"status": "disabled"})
    assert kernel.post("/auth/users/carol/department", headers=_headers(), json={
        "department_id": "D2",
    }).status_code == 409
    # 移出部门。
    assert kernel.post("/auth/users/carol/department", headers=_headers(), json={
        "department_id": "",
    }).status_code == 200
    # 不存在的用户。
    assert kernel.post("/auth/users/ghost/department", headers=_headers(), json={
        "department_id": "D1",
    }).status_code == 404


def test_departments_are_tenant_isolated(db):
    kernel = _kernel(db)
    kernel.post("/departments", headers=_headers("tenant-a"), json={"dept_id": "A1", "name": "A 部"})
    kernel.post("/departments", headers=_headers("tenant-b"), json={"dept_id": "B1", "name": "B 部"})
    a = kernel.get("/departments", headers=_headers("tenant-a")).json()
    b = kernel.get("/departments", headers=_headers("tenant-b")).json()
    assert [item["dept_id"] for item in a["flat"]] == ["A1"]
    assert [item["dept_id"] for item in b["flat"]] == ["B1"]


def test_member_cannot_write_departments(db):
    kernel = _kernel(db)
    member = _headers(role="member")
    assert kernel.post("/departments", headers=member, json={
        "dept_id": "A", "name": "A",
    }).status_code == 403
    assert kernel.post("/departments/import", headers=member, json={
        "departments": [],
    }).status_code == 403
    assert kernel.post("/auth/users/x/department", headers=member, json={
        "department_id": "",
    }).status_code == 403
