"""M1 任务5 控制台后端回归：员工导入/上下岗、知识检索、license/模型状态、网关代理与静态托管。"""

from __future__ import annotations

import asyncio
import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.kernel.graph import (
    EmployeeInactive,
    import_pack,
    parse_pack_file,
)
from cangqing_product.runtime.audit import AuditQuery
from cangqing_product.runtime.kernel.license import LicenseFacade
from cangqing_product.runtime.kernel.llm.base import ModelReply, ToolCall
from cangqing_product.runtime.kernel.llm.mock import MockChatModel
from cangqing_product.runtime.kernel.llm.registry import register_model_factory
from cangqing_product.runtime.kernel.runner.executor import KernelRunner
from cangqing_product.runtime.services.app import build_component_app, reset_channel_runtime
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/console.db")
    monkeypatch.setenv("CQ_MASTER_KEY", "ab" * 32)
    monkeypatch.setenv("CQ_LLM_PROVIDER", "mock")
    database = Database()
    database.init()
    return database


@pytest.fixture
def kernel(db):
    return TestClient(build_component_app("kernel"))


def _pack_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path in FIXTURE.rglob("*"):
            if path.is_file():
                zf.write(path, "contract-reviewer/" + path.relative_to(FIXTURE).as_posix())
    return buf.getvalue()


def _import_via_api(kernel: TestClient) -> dict:
    resp = kernel.post(
        "/employees/import",
        files={"file": ("pack.zip", _pack_zip(), "application/zip")},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _seed_employee(db: Database) -> None:
    data = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(data, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())


class TestEmployeeApi:
    def test_import_list_detail_and_license(self, db, kernel):
        assert kernel.get("/employees").json()["total"] == 0

        imported = _import_via_api(kernel)
        emp = imported["employee"]
        assert emp["employee_id"] == "contract-reviewer"
        assert emp["status"] == "active"
        assert emp["industry"] == "legal"
        assert emp["created_at"].endswith("+00:00")  # SQLite UTC 补时区，控制台按本地展示
        assert "admin_action" in {row[0] for row in db.query("SELECT event_type FROM audit_event")}
        assert set(imported["official_keys"]) == {
            "persona.name",
            "persona.system_prompt",
            "knowledge.onboarding",
            "skills",
        }

        listing = kernel.get("/employees").json()
        assert listing["total"] == 1

        detail = kernel.get("/employees/contract-reviewer").json()
        assert detail["employee"]["display_name"] == "合同审查员（简化版）"
        assert "不给法律结论只给风险提示" in detail["pack"]["persona"]["taboos"]
        assert "企业合同审查" in detail["official"]["persona.system_prompt"]

        lic = kernel.get("/license").json()
        assert lic["sku"] == "agent"
        assert lic["max_employees"] == 1
        assert lic["employee_count"] == 1
        assert lic["remaining_seats"] == 0
        assert lic["modules"] == {"matrix": False, "factory": False, "governance": False}

        dup = kernel.post(
            "/employees/import",
            files={"file": ("pack.zip", _pack_zip(), "application/zip")},
        )
        assert dup.status_code == 409

    def test_license_seats_exclude_offboarded_employees(self, db, kernel):
        _import_via_api(kernel)
        assert kernel.get("/license").json()["employee_count"] == 1

        resp = kernel.post(
            "/employees/contract-reviewer/status", json={"status": "offboarded"}
        )
        assert resp.status_code == 200
        lic = kernel.get("/license").json()
        # 员工位限制可上岗员工数量：下岗员工不占席位。
        assert lic["employee_count"] == 0
        assert lic["remaining_seats"] == 1

    def test_import_demo_endpoint(self, db, kernel):
        first = kernel.post("/employees/import-demo")
        assert first.status_code == 200, first.text
        assert first.json()["employee"]["employee_id"] == "general-assistant"
        second = kernel.post("/employees/import-demo")
        assert second.status_code == 409

    def test_import_invalid_payload_and_traversal(self, db, kernel):
        bad = kernel.post("/employees/import", files={"file": ("x.txt", b"not a pack", "text/plain")})
        assert bad.status_code == 400

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../evil.txt", "x")
            zf.writestr("pack.yaml", "pack: {}")
        evil = kernel.post(
            "/employees/import",
            files={"file": ("evil.zip", buf.getvalue(), "application/zip")},
        )
        assert evil.status_code == 400
        assert "非法路径" in evil.text or "越界" in evil.text

    def test_create_employee_and_edit_prompt(self, db, kernel, tmp_path, monkeypatch):
        monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
        payload = {
            "employee_id": "research-assistant",
            "name": "调研助手",
            "industry": "研究",
            "capability": "资料检索与调研报告",
            "system_prompt": "你是调研助手，输出结构化报告。",
            "onboarding": "优先使用公开资料。",
            "taboos": ["不得编造来源"],
        }
        resp = kernel.post("/employees", json=payload)
        assert resp.status_code == 200, resp.text
        emp = resp.json()["employee"]
        assert emp["employee_id"] == "research-assistant"
        assert emp["display_name"] == "调研助手"
        assert emp["status"] == "active"

        detail = kernel.get("/employees/research-assistant").json()
        assert detail["official"]["persona.system_prompt"].startswith("你是调研助手")
        assert detail["employee"]["capability"] == "资料检索与调研报告"

        updated = kernel.put(
            "/employees/research-assistant/prompt",
            json={"system_prompt": "你是资深调研助手，先给结论。", "onboarding": "引用必须标注来源。"},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["official"]["persona.system_prompt"] == "你是资深调研助手，先给结论。"
        assert (
            kernel.get("/employees/research-assistant").json()["official"]["knowledge.onboarding"]
            == "引用必须标注来源。"
        )
        capability = kernel.patch(
            "/employees/research-assistant", json={"capability": "合同风险复核"}
        )
        assert capability.status_code == 200, capability.text
        assert capability.json()["employee"]["capability"] == "合同风险复核"

    def test_employee_capability_cross_tenant_same_id(self, db, kernel, monkeypatch):
        monkeypatch.setenv("CQ_TRUST_GATEWAY_HEADERS", "1")
        monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
        headers_a = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "tenant-a"}
        headers_b = {"x-cq-user": "admin", "x-cq-role": "admin", "x-cq-tenant-id": "tenant-b"}
        payload = {
            "employee_id": "shared-employee", "name": "共享 ID 员工",
            "system_prompt": "你是租户隔离验收员工。",
        }
        assert kernel.post("/employees", headers=headers_a, json=payload).status_code == 200
        assert kernel.post("/employees", headers=headers_b, json=payload).status_code == 200
        denied = kernel.patch(
            "/employees/shared-employee", headers={"x-cq-user": "u", "x-cq-role": "member"},
            json={"capability": "x"},
        )
        assert denied.status_code == 403
        assert kernel.patch(
            "/employees/shared-employee", headers=headers_b,
            json={"capability": "B 租户能力"},
        ).status_code == 200
        rows = db.query(
            "SELECT tenant_id, capability FROM employee WHERE id = ? ORDER BY tenant_id",
            ("shared-employee",),
        )
        assert rows == [("tenant-a", ""), ("tenant-b", "B 租户能力")]

    def test_create_employee_rejects_duplicate_and_bad_id(self, db, kernel, tmp_path, monkeypatch):
        monkeypatch.setenv("CQ_SKILLS_DIR", str(tmp_path / "skills"))
        payload = {
            "employee_id": "research-assistant",
            "name": "调研助手",
            "system_prompt": "你是调研助手。",
        }
        assert kernel.post("/employees", json=payload).status_code == 200
        assert kernel.post("/employees", json=payload).status_code == 400
        bad = kernel.post("/employees", json={**payload, "employee_id": "Bad ID"})
        assert bad.status_code == 422
        assert kernel.put(
            "/employees/missing/prompt", json={"system_prompt": "x", "onboarding": ""}
        ).status_code == 404

    def test_offboarded_employee_cannot_chat(self, db, kernel):
        _import_via_api(kernel)
        resp = kernel.post(
            "/employees/contract-reviewer/status", json={"status": "offboarded"}
        )
        assert resp.status_code == 200
        assert resp.json()["employee"]["status"] == "offboarded"
        actions = [row[0] for row in db.query("SELECT payload FROM audit_event WHERE event_type='admin_action'")]
        assert any("employee_offboard" in str(a) for a in actions)

        runner = KernelRunner(db, model=MockChatModel())
        with pytest.raises(EmployeeInactive, match="未上岗"):
            asyncio.run(
                runner.run(
                    "contract-reviewer",
                    "你好",
                    channel="web",
                    chat_id="c",
                    user_id="u",
                )
            )
        asyncio.run(runner.aclose())

        again = kernel.post(
            "/employees/contract-reviewer/status", json={"status": "active"}
        )
        assert again.status_code == 200
        assert again.json()["employee"]["status"] == "active"

    def test_status_unknown_employee_404(self, db, kernel):
        resp = kernel.post("/employees/nope/status", json={"status": "active"})
        assert resp.status_code == 404
        detail = kernel.get("/employees/nope")
        assert detail.status_code == 404


class TestKnowledgeAndStatus:
    def test_knowledge_search_uses_imported_library(self, db, kernel):
        _import_via_api(kernel)
        sources = kernel.get("/knowledge/sources", params={"employee_id": "contract-reviewer"}).json()
        assert sources["library"] == "knowledge/library/"

        resp = kernel.post(
            "/knowledge/search",
            json={"employee_id": "contract-reviewer", "query": "付款条款", "top_k": 3},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["backend"] in ("chroma", "local", "in-memory", "qdrant")
        assert body["total"] >= 1
        assert any("clause-payment" in (i["file"] or "") for i in body["items"])
        assert body["items"][0]["excerpt"]

    def test_model_status_never_leaks_key(self, db, kernel):
        body = kernel.get("/model/status").json()
        text = json.dumps(body)
        assert "active_provider" in body
        assert body.get("configured") in (True, False)
        assert "api_key_set" in body or body.get("configured") is False
        assert "sk-" not in text

    def test_audit_event_types_and_time_filter(self, db, kernel):
        types = kernel.get("/audit/event-types").json()["items"]
        for name in ("message_in", "message_out", "model_call", "tool_call", "permission_denied"):
            assert name in types
        page = kernel.get(
            "/audit/events",
            params={"ts_from": "2000-01-01T00:00:00+00:00", "ts_to": "2100-01-01T00:00:00+00:00"},
        )
        assert page.status_code == 200
        assert page.json()["total"] == 0


class TestChannelConsoleFlow:
    def test_disabled_web_channel_blocks_chat(self, db):
        _seed_employee(db)
        reset_channel_runtime()
        client = TestClient(build_component_app("channel"))
        put = client.put("/channels/web/config", json={"enabled": False})
        assert put.status_code == 200
        assert put.json()["config"]["enabled"] is False
        resp = client.post(
            "/channels/web/message",
            json={
                "employee_id": "contract-reviewer",
                "chat_id": "c-disabled",
                "user_id": "u",
                "text": "你好",
            },
        )
        assert resp.status_code == 403
        assert "停用" in resp.json()["detail"]

    def test_resume_after_interrupt_via_http(self, db, monkeypatch):
        """控制台人工确认：interrupted → resume → completed（同一 TestClient 事件循环）。"""
        _seed_employee(db)
        provider = "console_resume_test"
        scripted = MockChatModel(
            script=[
                ModelReply(
                    tool_calls=[
                        ToolCall(
                            id="c1",
                            name="contract.confirm",
                            args={"risk_summary": "测试风险摘要"},
                        )
                    ]
                ),
                ModelReply(text="已确认，输出结论。"),
            ]
        )
        register_model_factory(provider, lambda: scripted)
        monkeypatch.setenv("CQ_LLM_PROVIDER", provider)
        reset_channel_runtime()
        with TestClient(build_component_app("channel")) as client:
            first = client.post(
                "/channels/web/message",
                json={
                    "employee_id": "contract-reviewer",
                    "chat_id": "c-interrupt",
                    "user_id": "u",
                    "text": "审查合同",
                },
            )
            assert first.status_code == 200
            body = first.json()
            assert body["status"] == "interrupted"
            assert body["interrupts"][0]["tool"] == "contract.confirm"
            session_id = body["session_id"]

            second = client.post(
                "/channels/web/resume",
                json={"session_id": session_id, "resume_value": "确认"},
            )
            assert second.status_code == 200, second.text
            resumed = second.json()
            assert resumed["status"] == "completed"
            assert "已确认" in resumed["final_text"]
            types = {event["event_type"] for event in AuditQuery(db).by_session(session_id)}
            assert "tool_call" in types and "message_out" in types


class TestUserDirectory:
    def test_crud_tenant_isolation_and_audit_without_password(self, db, kernel, monkeypatch):
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({
            "root": {"password": "root-pass", "role": "admin", "tenant_id": "default"},
        }))
        monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
        admin = {"x-cq-user": "root", "x-cq-role": "admin"}
        assert kernel.get("/auth/users", headers=admin).status_code == 200

        created = kernel.post("/auth/users", headers=admin, json={
            "username": "alice", "password": "password-a", "role": "member",
        })
        assert created.status_code == 200, created.text
        assert created.json()["user"]["source"] == "database"
        assert kernel.post("/auth/users", headers=admin, json={
            "username": "alice", "password": "password-a", "role": "member",
        }).status_code == 409
        assert kernel.post("/auth/users", headers=admin, json={
            "username": "bob", "password": "short", "role": "member",
        }).status_code == 422
        assert kernel.delete("/auth/users/root", headers=admin).status_code == 409

        tenant_admin = {**admin, "x-cq-tenant-id": "tenant-b"}
        other = kernel.post("/auth/users", headers=tenant_admin, json={
            "username": "alice", "password": "password-b", "role": "admin",
        })
        assert other.status_code == 200, other.text
        default_users = kernel.get("/auth/users", headers=admin).json()["items"]
        tenant_users = kernel.get("/auth/users", headers=tenant_admin).json()["items"]
        assert {item["username"] for item in default_users} == {"root", "alice"}
        assert [item["username"] for item in tenant_users] == ["alice"]

        from cangqing_product.runtime.services.auth import authenticate

        assert authenticate("alice", "password-a", "default").role == "member"
        assert authenticate("alice", "password-b", "tenant-b").role == "admin"
        assert authenticate("alice", "password-b", "default") is None
        assert authenticate("alice", "wrong", "default") is None

        audit = "\n".join(str(row[0]) for row in db.query(
            "SELECT payload FROM audit_event WHERE event_type = 'admin_action' "
            "AND payload LIKE '%auth_user_%'",
        ))
        assert "password-a" not in audit and "password_hash" not in audit
        stored = db.query(
            "SELECT password_hash FROM auth_user WHERE tenant_id='default' AND username='alice'",
        )[0][0]
        assert "password-a" not in stored and stored.startswith("pbkdf2_sha256$")

        updated = kernel.patch("/auth/users/alice", headers=admin, json={
            "role": "admin", "password": "new-password",
        })
        assert updated.status_code == 200, updated.text
        assert authenticate("alice", "new-password", "default").role == "admin"
        assert authenticate("alice", "password-a", "default") is None
        assert kernel.patch("/auth/users/alice", headers=tenant_admin, json={
            "role": "member",
        }).status_code == 409  # tenant-b 唯一管理员不能降级
        assert kernel.post("/auth/users", headers=tenant_admin, json={
            "username": "second", "password": "password-2", "role": "admin",
        }).status_code == 200
        assert kernel.patch("/auth/users/alice", headers=tenant_admin, json={
            "role": "member",
        }).status_code == 200
        assert kernel.delete("/auth/users/alice", headers=tenant_admin).status_code == 200
        assert authenticate("alice", "password-b", "tenant-b") is None
        # default 租户的同名用户不受 tenant-b 删除影响。
        assert authenticate("alice", "new-password", "default") is not None

    def test_member_cannot_manage_users(self, db, kernel, monkeypatch):
        monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
        member = {"x-cq-user": "alice", "x-cq-role": "member"}
        directory = kernel.get("/auth/users", headers=member)
        assert directory.status_code == 200
        assert "password_hash" not in directory.text and "password" not in directory.text
        assert kernel.post("/auth/users", headers=member, json={
            "username": "bob", "password": "password-b", "role": "member",
        }).status_code == 403

    def test_admin_unlock_clears_only_target_account_and_delete_cleans_attempts(
        self, db, kernel, monkeypatch,
    ):
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({}))
        monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
        monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
        admin = {"x-cq-user": "root", "x-cq-role": "admin"}
        member = {"x-cq-user": "alice", "x-cq-role": "member"}
        for username in ("alice", "bob"):
            assert kernel.post("/auth/users", headers=admin, json={
                "username": username, "password": "password-1", "role": "member",
            }).status_code == 200
        rows = [
            ("default", "alice", "source-a"),
            ("default", "alice", "source-b"),
            ("default", "bob", "source-a"),
            ("tenant-b", "alice", "source-a"),
        ]
        for tenant_id, username, source in rows:
            db.execute(
                "INSERT INTO auth_login_attempt (tenant_id, username, source_key, attempted_at) "
                "VALUES (?,?,?,'2026-12-07T00:00:00+00:00')",
                (tenant_id, username, source),
            )
        assert kernel.post("/auth/users/alice/unlock-login", headers=member).status_code == 403
        unlocked = kernel.post("/auth/users/alice/unlock-login", headers=admin)
        assert unlocked.status_code == 200, unlocked.text
        assert unlocked.json()["deleted_attempts"] == 2
        assert db.query(
            "SELECT tenant_id, username, source_key FROM auth_login_attempt "
            "ORDER BY tenant_id, username"
        ) == [("default", "bob", "source-a"), ("tenant-b", "alice", "source-a")]
        audit = "\n".join(str(row[0]) for row in db.query(
            "SELECT payload FROM audit_event WHERE payload LIKE '%auth_login_unlock%'"
        ))
        assert "deleted_attempts" in audit and "source-a" not in audit

        assert kernel.delete("/auth/users/bob", headers=admin).status_code == 200
        assert db.query(
            "SELECT COUNT(*) FROM auth_login_attempt WHERE username='bob'"
        ) == [(0,)]

    def test_last_active_admin_is_protected(self, db, kernel, monkeypatch):
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({
            "root": {"password": "root-pass", "role": "member"},
        }))
        monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
        # 本用例聚焦最后管理员约束；开发模式下直接携带管理角色调用组件。
        admin = {"x-cq-user": "root", "x-cq-role": "admin"}
        assert kernel.post("/auth/users", headers=admin, json={
            "username": "solo", "password": "password-s", "role": "admin",
        }).status_code == 200
        assert kernel.patch("/auth/users/solo", headers=admin, json={
            "status": "disabled",
        }).status_code == 409
        assert kernel.patch("/auth/users/solo", headers=admin, json={
            "role": "member",
        }).status_code == 409
        assert kernel.delete("/auth/users/solo", headers=admin).status_code == 409

        assert kernel.post("/auth/users", headers=admin, json={
            "username": "second", "password": "password-2", "role": "admin",
        }).status_code == 200
        assert kernel.patch("/auth/users/solo", headers=admin, json={
            "status": "disabled",
        }).status_code == 200

    def test_non_default_database_login_sets_signed_tenant_cookie(self, db, monkeypatch):
        from cangqing_product.runtime.services.auth import hash_password

        monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
        monkeypatch.setenv("CQ_SECRET_KEY", "user-directory-secret")
        monkeypatch.setenv("CQ_AUTH_USERS", "{}")
        now = "2026-12-07T00:00:00+00:00"
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at) VALUES ('tenant-b', 'bob', ?, 'admin', 'active', ?, ?)",
            (hash_password("tenant-pass"), now, now),
        )
        client = TestClient(build_component_app("gateway"))
        login = client.post("/api/auth/login", json={
            "username": "bob", "password": "tenant-pass", "tenant_id": "tenant-b",
        })
        assert login.status_code == 200, login.text
        assert login.json()["user"]["tenant_id"] == "tenant-b"
        assert client.get("/api/auth/me").json()["user"]["tenant_id"] == "tenant-b"
        # 未提供租户时查 default，不应跨租户找到 bob。
        assert client.post("/api/auth/login", json={
            "username": "bob", "password": "tenant-pass",
        }).status_code == 401

    def test_database_role_and_disable_apply_to_existing_cookie(self, db, monkeypatch):
        from cangqing_product.runtime.services.auth import hash_password

        monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
        monkeypatch.setenv("CQ_SECRET_KEY", "user-directory-secret")
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({
            "root": {"password": "root-pass", "role": "admin"},
        }))
        now = "2026-12-07T00:00:00+00:00"
        db.execute(
            "INSERT INTO auth_user (tenant_id, username, password_hash, role, status, "
            "created_at, updated_at) VALUES ('default', 'cookie-user', ?, 'member', 'active', ?, ?)",
            (hash_password("cookie-pass"), now, now),
        )
        client = TestClient(build_component_app("gateway"))
        login = client.post("/api/auth/login", json={
            "username": "cookie-user", "password": "cookie-pass",
        })
        assert login.status_code == 200, login.text
        assert client.get("/api/auth/me").json()["user"]["role"] == "member"

        db.execute("UPDATE auth_user SET role='admin' WHERE username='cookie-user'")
        assert client.get("/api/auth/me").json()["user"]["role"] == "admin"
        db.execute("UPDATE auth_user SET status='disabled' WHERE username='cookie-user'")
        me = client.get("/api/auth/me").json()
        assert me["authenticated"] is False
        assert client.post("/api/auth/login", json={
            "username": "cookie-user", "password": "cookie-pass",
        }).status_code == 401


class TestLoginRateLimit:
    def _client(self, monkeypatch, **env: str) -> TestClient:
        monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
        monkeypatch.setenv("CQ_SECRET_KEY", "login-rate-limit-secret")
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({
            "alice": {"password": "correct-pass", "role": "member"},
        }))
        monkeypatch.setenv("CQ_TRUST_FORWARDED_FOR", "1")
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        return TestClient(build_component_app("gateway"))

    def test_account_source_lockout_expiry_and_success_clear(self, db, monkeypatch):
        monkeypatch.setenv("CQ_LOGIN_MAX_FAILURES", "3")
        client = self._client(monkeypatch)
        source = {"X-Forwarded-For": "203.0.113.10"}
        for _ in range(3):
            assert client.post("/api/auth/login", json={
                "username": "alice", "password": "wrong-pass",
            }, headers=source).status_code == 401

        locked = client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }, headers=source)
        assert locked.status_code == 429
        assert locked.json()["code"] == "account_locked"
        # 持久锁定（默认 900 秒）与滑动窗口取较晚的释放时间。
        assert 1 <= int(locked.headers["Retry-After"]) <= 900
        assert "wrong-pass" not in locked.text

        # 不同来源不受该账号+来源组合影响。
        other = client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }, headers={"X-Forwarded-For": "203.0.113.11"})
        assert other.status_code == 200, other.text
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }, headers=source).status_code == 429

        # 滑动窗口外的记录不再阻止登录；持久锁定过期后恢复，成功后清除失败明细。
        db.execute(
            "UPDATE auth_login_attempt SET attempted_at = '2000-01-01T00:00:00+00:00' "
            "WHERE tenant_id = 'default' AND username = 'alice'"
        )
        db.execute(
            "UPDATE auth_account_lock SET locked_until = '2000-01-01T00:00:00+00:00' "
            "WHERE tenant_id = 'default' AND username = 'alice'"
        )
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }, headers=source).status_code == 200
        assert db.query(
            "SELECT COUNT(*) FROM auth_login_attempt "
            "WHERE tenant_id='default' AND username='alice'"
        ) == [(0,)]
        audit = "\n".join(str(row[0]) for row in db.query(
            "SELECT payload FROM audit_event WHERE event_type='admin_action'"
        ))
        assert "auth_failed" in audit and "auth_rate_limited" in audit
        assert "wrong-pass" not in audit and "correct-pass" not in audit

    def test_forwarded_for_is_not_trusted_by_default(self, db, monkeypatch):
        monkeypatch.setenv("CQ_LOGIN_MAX_FAILURES", "2")
        client = self._client(monkeypatch)
        monkeypatch.setenv("CQ_TRUST_FORWARDED_FOR", "0")
        for ip in ("203.0.113.41", "203.0.113.42"):
            assert client.post("/api/auth/login", json={
                "username": "alice", "password": "wrong-pass",
            }, headers={"X-Forwarded-For": ip}).status_code == 401
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }, headers={"X-Forwarded-For": "203.0.113.43"}).status_code == 429

    def test_source_limit_blocks_password_spray_across_usernames(self, db, monkeypatch):
        client = self._client(
            monkeypatch,
            CQ_LOGIN_MAX_FAILURES="100",
            CQ_LOGIN_SOURCE_MAX_FAILURES="3",
        )
        source = {"X-Forwarded-For": "198.51.100.20"}
        for index in range(3):
            assert client.post("/api/auth/login", json={
                "username": f"unknown-{index}", "password": "spray-pass",
            }, headers=source).status_code == 401
        # 即使密码正确，来源维度达到上限后也暂时拒绝，避免继续喷洒。
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }, headers=source).status_code == 429
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }, headers={"X-Forwarded-For": "198.51.100.21"}).status_code == 200

    def test_failures_are_isolated_by_tenant(self, db, monkeypatch):
        client = self._client(monkeypatch, CQ_LOGIN_MAX_FAILURES="2")
        source = {"X-Forwarded-For": "192.0.2.30"}
        users = {"alice": {
            "password": "correct-pass", "role": "member", "tenant_id": "tenant-a",
        }}
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps(users))
        for _ in range(2):
            assert client.post("/api/auth/login", json={
                "username": "alice", "password": "wrong-pass", "tenant_id": "tenant-a",
            }, headers=source).status_code == 401
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass", "tenant_id": "tenant-a",
        }, headers=source).status_code == 429
        # 同名用户在 tenant-b 的计数独立；静态绑定不匹配只算一次普通失败。
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "wrong-pass", "tenant_id": "tenant-b",
        }, headers=source).status_code == 401
        assert db.query(
            "SELECT tenant_id, COUNT(*) FROM auth_login_attempt GROUP BY tenant_id ORDER BY tenant_id"
        ) == [("tenant-a", 2), ("tenant-b", 1)]

    def test_source_limit_cannot_be_bypassed_by_rotating_tenants(self, db, monkeypatch):
        client = self._client(
            monkeypatch,
            CQ_LOGIN_MAX_FAILURES="100",
            CQ_LOGIN_SOURCE_MAX_FAILURES="2",
        )
        source = {"X-Forwarded-For": "198.51.100.60"}
        for index, tenant_id in enumerate(("tenant-a", "tenant-b")):
            assert client.post("/api/auth/login", json={
                "username": "alice", "password": "wrong-pass", "tenant_id": tenant_id,
            }, headers=source).status_code == 401
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "wrong-pass", "tenant_id": "tenant-c",
        }, headers=source).status_code == 429

    def test_storage_failure_fails_closed_unless_explicitly_disabled(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/unmigrated.db")
        client = self._client(monkeypatch)
        response = client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        })
        assert response.status_code == 503
        monkeypatch.setenv("CQ_LOGIN_RATE_LIMIT_ENABLED", "0")
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }).status_code == 200

    def test_invalid_tenant_still_counts_toward_source_limit(self, db, monkeypatch):
        client = self._client(monkeypatch, CQ_LOGIN_MAX_FAILURES="2")
        source = {"X-Forwarded-For": "192.0.2.50"}
        for index in range(2):
            assert client.post("/api/auth/login", json={
                "username": "alice", "password": "wrong-pass",
                "tenant_id": f"bad tenant {index}",
            }, headers=source).status_code == 401
        assert client.post("/api/auth/login", json={
            "username": "alice", "password": "correct-pass",
        }, headers=source).status_code == 429

    def test_retry_after_waits_for_both_limit_scopes(self, db, monkeypatch):
        from datetime import datetime, timedelta, timezone

        from cangqing_product.runtime.services.auth import login_retry_after

        monkeypatch.setenv("CQ_LOGIN_MAX_FAILURES", "2")
        monkeypatch.setenv("CQ_LOGIN_SOURCE_MAX_FAILURES", "2")
        now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        # 账号维度最老记录还有 200 秒解除；来源维度因 bob 的更早记录只剩 100 秒。
        for username, attempted_at in (
            ("alice", now - timedelta(seconds=100)),
            ("alice", now - timedelta(seconds=10)),
            ("bob", now - timedelta(seconds=200)),
        ):
            db.execute(
                "INSERT INTO auth_login_attempt (tenant_id, username, source_key, attempted_at) "
                "VALUES ('default', ?, 'source', ?)",
                (username, attempted_at.isoformat()),
            )
        retry = login_retry_after(
            db, tenant_id="default", username="alice", source_key="source", now=now,
        )
        assert retry == 201

    def test_concurrent_failures_cannot_exceed_threshold(self, db, monkeypatch):
        from concurrent.futures import ThreadPoolExecutor

        from cangqing_product.runtime.services.auth import (
            login_attempt_transaction,
            login_retry_after,
            record_login_failure,
        )
        from cangqing_product.runtime.storage.tenant import normalize_tenant_id

        monkeypatch.setenv("CQ_LOGIN_MAX_FAILURES", "5")
        tenant_id = normalize_tenant_id("default")
        source_key = "concurrent-source"

        def attempt(_: int) -> str:
            database = Database(tenant_id=tenant_id)
            try:
                with login_attempt_transaction(
                    database, tenant_id=tenant_id, source_key=source_key,
                ):
                    if login_retry_after(
                        database, tenant_id=tenant_id,
                        username="alice", source_key=source_key,
                    ):
                        return "blocked"
                    record_login_failure(
                        database, tenant_id=tenant_id,
                        username="alice", source_key=source_key,
                    )
                    return "recorded"
            finally:
                database.close()

        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(attempt, range(10)))
        assert results.count("recorded") == 5, results
        assert results.count("blocked") == 5, results
        assert db.query(
            "SELECT COUNT(*) FROM auth_login_attempt WHERE username='alice'"
        ) == [(5,)]


# --------------------------------------------------------------- gateway
class _UpstreamHandler(BaseHTTPRequestHandler):
    last_path = ""
    last_body = b""
    last_tenant = ""

    def _reply(self, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        type(self).last_path = self.path
        type(self).last_tenant = self.headers.get("x-cq-tenant-id", "")
        self._reply({"items": [{"employee_id": "from-upstream"}], "total": 1})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        type(self).last_body = self.rfile.read(length)
        type(self).last_path = self.path
        type(self).last_tenant = self.headers.get("x-cq-tenant-id", "")
        self._reply({"ok": True})

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def upstream():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


class TestGatewayConsole:
    def test_static_spa_and_assets(self, tmp_path, monkeypatch):
        dist = tmp_path / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("<html>cangqing console</html>", encoding="utf-8")
        (dist / "assets" / "app.js").write_text("console.log('cq')", encoding="utf-8")
        monkeypatch.setenv("CQ_CONSOLE_DIST", str(dist))
        client = TestClient(build_component_app("gateway"))

        root = client.get("/")
        assert root.status_code == 200
        assert "cangqing console" in root.text
        deep = client.get("/employees")
        assert deep.status_code == 200
        assert "cangqing console" in deep.text
        js = client.get("/assets/app.js")
        assert js.status_code == 200
        assert "cq" in js.text
        assert "javascript" in js.headers["content-type"]

    def test_legacy_paths_forward_to_product(self, upstream, monkeypatch):
        """W9：/api/kernel、/api/channel 旧路径统一转产品服务。"""
        monkeypatch.setenv("CQ_PRODUCT_URL", upstream)
        client = TestClient(build_component_app("gateway"))

        resp = client.get("/api/kernel/employees")
        assert resp.status_code == 200
        assert resp.json()["items"][0]["employee_id"] == "from-upstream"
        assert _UpstreamHandler.last_path == "/api/employees"

        post = client.post("/api/channel/channels/web/message", json={"text": "hi"})
        assert post.status_code == 200
        assert _UpstreamHandler.last_path == "/api/chat/message"
        assert json.loads(_UpstreamHandler.last_body) == {"text": "hi"}

    def test_run_proxy_forwards_to_product_bff(self, upstream, monkeypatch):
        monkeypatch.setenv("CQ_PRODUCT_URL", upstream)
        client = TestClient(build_component_app("gateway"))
        post = client.post("/api/runs", json={
            "project_id": "p1", "session_id": "s1",
            "employee_id": "e1", "message": "hi",
        })
        assert post.status_code == 200
        assert _UpstreamHandler.last_path == "/api/runs"
        assert json.loads(_UpstreamHandler.last_body)["message"] == "hi"

        get = client.get("/api/runs/run-1")
        assert get.status_code == 200
        assert _UpstreamHandler.last_path == "/api/runs/run-1"

    def test_run_proxy_requires_console_login(self, upstream, monkeypatch):
        monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
        monkeypatch.setenv("CQ_SECRET_KEY", "test-secret-key")
        monkeypatch.setenv("CQ_PRODUCT_URL", upstream)
        client = TestClient(build_component_app("gateway"))
        assert client.post("/api/runs", json={}).status_code == 401
        assert client.get("/api/runs/run-1").status_code == 401

    def test_proxy_upstream_down_returns_502(self, monkeypatch):
        monkeypatch.setenv("CQ_PRODUCT_URL", "http://127.0.0.1:1")
        client = TestClient(build_component_app("gateway"))
        resp = client.get("/api/kernel/employees")
        assert resp.status_code == 502
        assert "上游组件不可用" in resp.json()["detail"]


class TestSkillRevisions:
    def test_admin_lists_and_rolls_back_skill_revision(self, db, kernel):
        _seed_employee(db)
        created = kernel.post(
            "/employees/contract-reviewer/skills",
            json={"name": "测试技能", "instruction": "第一版指令"},
        )
        assert created.status_code == 200, created.text
        skill_id = created.json()["skill"]["id"]
        updated = kernel.put(
            f"/employees/contract-reviewer/skills/{skill_id}",
            json={"instruction": "第二版指令"},
        )
        assert updated.status_code == 200, updated.text
        revisions = kernel.get(
            f"/employees/contract-reviewer/skills/{skill_id}/revisions"
        )
        assert revisions.status_code == 200, revisions.text
        items = revisions.json()["items"]
        assert [(item["version"], item["instruction"]) for item in items] == [
            ("2", "第二版指令"), ("1", "第一版指令"),
        ]
        rolled = kernel.post(
            f"/employees/contract-reviewer/skills/{skill_id}/rollback",
            json={"revision_id": items[1]["id"]},
        )
        assert rolled.status_code == 200, rolled.text
        assert rolled.json()["skill"]["version"] == "3"
        assert rolled.json()["skill"]["instruction"] == "第一版指令"
        after = kernel.get(
            f"/employees/contract-reviewer/skills/{skill_id}/revisions"
        ).json()["items"]
        assert [(item["version"], item["instruction"]) for item in after] == [
            ("3", "第一版指令"), ("2", "第二版指令"), ("1", "第一版指令"),
        ]
        assert db.query(
            "SELECT COUNT(*) FROM audit_event WHERE event_type='admin_action' "
            "AND payload LIKE '%skill_rollback%'"
        )[0][0] == 1

    def test_override_and_test_execution_complete_lifecycle(self, db, kernel, monkeypatch):
        from cangqing_product.runtime.kernel.skills import SkillStore

        _seed_employee(db)
        created = kernel.post(
            "/employees/contract-reviewer/skills",
            json={"name": "可执行测试技能", "instruction": "第一版指令"},
        )
        skill_id = created.json()["skill"]["id"]
        updated = kernel.put(
            f"/employees/contract-reviewer/skills/{skill_id}",
            json={"instruction": "第二版指令"},
        )
        assert updated.status_code == 200

        override = kernel.put(
            f"/employees/contract-reviewer/skills/{skill_id}/overrides",
            json={"user_id": "alice", "enabled": True, "instruction": "只对 alice 生效"},
        )
        assert override.status_code == 200, override.text
        listed = kernel.get(
            f"/employees/contract-reviewer/skills/{skill_id}/overrides"
        ).json()["items"]
        assert any(item["user_id"] == "alice" and item["instruction"] == "只对 alice 生效"
                   for item in listed)
        effective = SkillStore(db).effective_skills("contract-reviewer", "alice")
        assert any(item["id"] == skill_id and item["instruction"] == "只对 alice 生效"
                   for item in effective)
        other = SkillStore(db).effective_skills("contract-reviewer", "bob")
        assert any(item["id"] == skill_id and item["instruction"] == "第二版指令"
                   for item in other)

        from cangqing_product.runtime.kernel.llm.registry import register_model_factory

        class TestSkillModel:
            provider = "skill-test"

            async def ainvoke(self, messages, tools=None):
                from types import SimpleNamespace

                return SimpleNamespace(text="技能测试完成", tool_calls=[])

        register_model_factory("skill-test", TestSkillModel)
        monkeypatch.setenv("CQ_LLM_PROVIDER", "skill-test")
        tested = kernel.post(
            f"/employees/contract-reviewer/skills/{skill_id}/test",
            json={"input": "执行一次验收"},
        )
        assert tested.status_code == 200, tested.text
        assert tested.json()["run"]["status"] == "completed"
        assert tested.json()["run"]["output"] == "技能测试完成"
        runs = kernel.get(
            f"/employees/contract-reviewer/skills/{skill_id}/test-runs"
        )
        assert runs.status_code == 200
        assert runs.json()["items"][0]["output"] == "技能测试完成"


def test_audit_http_query_is_tenant_scoped(db, monkeypatch):
    from cangqing_product.runtime.kernel.runner.audit import AuditRecorder

    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    kernel = TestClient(build_component_app("kernel"))
    for tenant in ("tenant-a", "tenant-b"):
        AuditRecorder(db, tenant).emit(
            employee_id="emp-same", event_type="message_in", actor="human:tester",
            session_id="same-session", payload={"tenant": tenant},
        )

    response = kernel.get(
        "/audit/events", headers={"X-CQ-Tenant-ID": "tenant-a"},
        params={"session_id": "same-session"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["tenant_id"] == "tenant-a"
    assert body["items"][0]["payload"]["tenant"] == "tenant-a"

    other = kernel.get(
        "/audit/events", headers={"X-CQ-Tenant-ID": "tenant-b"},
        params={"session_id": "same-session"},
    ).json()
    assert other["total"] == 1
    assert other["items"][0]["tenant_id"] == "tenant-b"


class TestConsoleAuth:
    def test_login_roles_and_proxy_guard(self, db, upstream, monkeypatch):
        monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
        monkeypatch.setenv("CQ_SECRET_KEY", "test-secret-key")
        monkeypatch.setenv(
            "CQ_AUTH_USERS",
            json.dumps(
                {
                    "admin": {"password": "admin-pass", "role": "admin"},
                    "member": {"password": "member-pass", "role": "member"},
                }
            ),
        )
        monkeypatch.setenv("CQ_PRODUCT_URL", upstream)
        client = TestClient(build_component_app("gateway"))

        me = client.get("/api/auth/me").json()
        assert me["auth_enabled"] is True
        assert me["authenticated"] is False

        assert client.get("/api/kernel/employees").status_code == 401
        assert client.post(
            "/api/auth/login", json={"username": "admin", "password": "wrong"}
        ).status_code == 401

        login = client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin-pass"}
        )
        assert login.status_code == 200
        assert login.json()["user"]["role"] == "admin"
        assert db.query("SELECT COUNT(*) FROM audit_event WHERE event_type='admin_action'")[0][0] >= 1
        assert client.get("/api/kernel/employees").status_code == 200
        assert client.get(
            "/api/auth/me", headers={"X-CQ-Tenant-ID": "attacker-tenant"},
        ).json()["user"]["tenant_id"] == "default"
        assert client.post("/api/kernel/employees/import").status_code == 200
        assert client.post("/api/kernel/models/providers", json={}).status_code == 200

        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/kernel/employees").status_code == 401

        login_member = client.post(
            "/api/auth/login", json={"username": "member", "password": "member-pass"}
        )
        assert login_member.status_code == 200
        assert client.get("/api/kernel/employees").status_code == 200
        # member：可对话/检索，不能导入员工/改渠道
        assert client.post(
            "/api/channel/channels/web/message", json={"text": "hi"}
        ).status_code == 200
        assert client.post("/api/kernel/employees/import").status_code == 403
        assert client.post("/api/kernel/models/providers", json={}).status_code == 403
        assert client.get(
            "/api/kernel/employees/contract-reviewer/skills"
        ).status_code == 200
        assert client.post(
            "/api/kernel/employees/contract-reviewer/skills/skill-id/rollback",
            json={"revision_id": "revision-id"},
        ).status_code == 403
        assert client.post(
            "/api/channel/channels/weixin/connect/start", json={}
        ).status_code == 403
        assert client.put(
            "/api/channel/channels/web/config", json={"enabled": True}
        ).status_code == 403

    def test_existing_session_tracks_disable_role_and_tenant_changes(
        self, db, upstream, monkeypatch
    ):
        monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
        monkeypatch.setenv("CQ_SECRET_KEY", "test-secret-key")
        monkeypatch.setenv("CQ_PRODUCT_URL", upstream)
        users = {
            "alice": {
                "password": "pass", "role": "admin", "tenant_id": "tenant-a",
                "status": "active",
            },
        }
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps(users))
        client = TestClient(build_component_app("gateway"))
        login = client.post("/api/auth/login", json={"username": "alice", "password": "pass"})
        assert login.status_code == 200, login.text

        assert client.post("/api/kernel/employees/import").status_code == 200
        users["alice"]["role"] = "member"
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps(users))
        assert client.post("/api/kernel/employees/import").status_code == 403
        assert client.get("/api/auth/me").json()["user"]["role"] == "member"

        users["alice"]["tenant_id"] = "tenant-b"
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps(users))
        assert client.get("/api/kernel/employees").status_code == 200
        assert _UpstreamHandler.last_tenant == "tenant-b"
        assert client.get("/api/auth/me").json()["user"]["tenant_id"] == "tenant-b"

        users["alice"]["status"] = "disabled"
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps(users))
        assert client.get("/api/auth/me").json()["authenticated"] is False
        assert client.get("/api/kernel/employees").status_code == 401

        users["alice"]["status"] = "active"
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps(users))
        assert client.get("/api/kernel/employees").status_code == 200

        users["bob"] = {"password": "other-pass", "role": "member"}
        del users["alice"]
        monkeypatch.setenv("CQ_AUTH_USERS", json.dumps(users))
        assert client.get("/api/kernel/employees").status_code == 401

        deleted_login = client.post(
            "/api/auth/login", json={"username": "alice", "password": "pass"}
        )
        assert deleted_login.status_code == 401


def test_gateway_signed_tenant_overrides_spoofed_header(monkeypatch, tmp_path):
    import httpx

    from cangqing_product.runtime.services import console_gateway

    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    upstream = "http://kernel.test"
    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    monkeypatch.setenv("CQ_SECRET_KEY", "gateway-tenant-secret")
    monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({
        "alice": {"password": "pass", "role": "member", "tenant_id": "tenant-a"},
    }))
    monkeypatch.setenv("CQ_PRODUCT_URL", upstream)
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'gateway-tenant.db'}")
    Database().init()  # 登录限速与认证审计需要已迁移的 auth_login_attempt 表。
    monkeypatch.setattr(console_gateway, "_proxy_client", None, raising=False)
    app = build_component_app("gateway")
    # _proxy 按目标 URL 创建 client；通过 transport 注入避免真实网络。
    transport = httpx.MockTransport(handler)
    original_async_client = httpx.AsyncClient

    class ProxiedClient(original_async_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", ProxiedClient)
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": "alice", "password": "pass"})
        assert login.status_code == 200, login.text
        assert login.json()["user"]["tenant_id"] == "tenant-a"
        wrong_tenant = client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "pass", "tenant_id": "tenant-b"},
        )
        assert wrong_tenant.status_code == 401
        response = client.get(
            "/api/kernel/projects", headers={"X-CQ-Tenant-ID": "tenant-b"},
        )
    assert response.status_code == 200
    assert seen[-1].headers["x-cq-tenant-id"] == "tenant-a"


def test_strict_secrets_requires_master_key(monkeypatch):
    """P0-5：严格模式不允许回退开发主密钥。"""
    from cangqing_product.runtime.channels.config import CredentialCipher

    monkeypatch.setenv("CQ_STRICT_SECRETS", "1")
    monkeypatch.delenv("CQ_MASTER_KEY", raising=False)
    with pytest.raises(RuntimeError, match="CQ_MASTER_KEY"):
        CredentialCipher()


def test_strict_auth_rejects_empty_auth_users(monkeypatch):
    """严格模式不能把空 CQ_AUTH_USERS 当成开发默认账号 admin/admin。"""
    from cangqing_product.runtime.services import auth

    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_STRICT_SECRETS", "1")
    monkeypatch.delenv("CQ_AUTH_USERS", raising=False)
    monkeypatch.delenv("CQ_ALLOW_DEV_DEFAULTS", raising=False)
    with pytest.raises(RuntimeError, match="CQ_AUTH_USERS 为空"):
        auth._load_users()

    # 本地开发必须显式开启；生产应配置 JSON 或显式 {} 使用数据库目录。
    monkeypatch.setenv("CQ_ALLOW_DEV_DEFAULTS", "1")
    assert auth._load_users()["admin"]["role"] == "admin"
    monkeypatch.setenv("CQ_AUTH_USERS", "{}")
    assert auth._load_users() == {}


def test_console_dist_defaults_to_product_console(monkeypatch):
    """W7：gateway 默认托管 products/cangqing/console/dist，不再默认旧控制台。"""
    from cangqing_product.runtime.services import console_gateway

    monkeypatch.delenv("CQ_CONSOLE_DIST", raising=False)
    dist = console_gateway._console_dist()
    assert dist.parts[-4:] == ("products", "cangqing", "console", "dist")


def test_gateway_proxies_api_to_product_service(monkeypatch):
    """W7：/api/* 走产品服务，网关注入签名身份并覆盖伪造租户头。"""
    import httpx

    from cangqing_product.runtime.services import console_gateway

    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"items": [], "total": 0})

    monkeypatch.setenv("CQ_AUTH_ENABLED", "0")
    monkeypatch.setenv("CQ_PRODUCT_URL", "http://product.test")
    app = build_component_app("gateway")
    transport = httpx.MockTransport(handler)
    original_async_client = httpx.AsyncClient

    class ProxiedClient(original_async_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", ProxiedClient)
    with TestClient(app) as client:
        response = client.get(
            "/api/projects", headers={"X-CQ-Tenant-ID": "tenant-b"},
        )
        # 网关原生的认证入口不能被反代到产品服务。
        me = client.get("/api/auth/me")
    assert response.status_code == 200, response.text
    assert seen[-1].url.path == "/api/projects"
    assert seen[-1].headers["x-cq-user"] == "dev"
    assert seen[-1].headers["x-cq-role"] == "admin"
    assert seen[-1].headers["x-cq-tenant-id"] == "default"
    assert me.status_code == 200
    assert len(seen) == 1


def test_gateway_product_proxy_requires_admin_for_management_writes(monkeypatch, tmp_path):
    """W7：产品入口复用网关管理面权限矩阵，member 写管理接口 403 且不打上游。"""
    import httpx

    from cangqing_product.runtime.services import console_gateway

    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setenv("CQ_AUTH_ENABLED", "1")
    monkeypatch.setenv("CQ_REQUIRE_PROXY_AUTH", "1")
    monkeypatch.setenv("CQ_SECRET_KEY", "gateway-product-proxy-secret")
    monkeypatch.setenv("CQ_AUTH_USERS", json.dumps({
        "bob": {"password": "pass", "role": "member", "tenant_id": "default"},
    }))
    monkeypatch.setenv("CQ_PRODUCT_URL", "http://product.test")
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path / 'gateway-proxy.db'}")
    Database().init()
    app = build_component_app("gateway")
    transport = httpx.MockTransport(handler)
    original_async_client = httpx.AsyncClient

    class ProxiedClient(original_async_client):
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", ProxiedClient)
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": "bob", "password": "pass"})
        assert login.status_code == 200, login.text
        blocked = client.post("/api/employees/import")
        allowed = client.get("/api/projects")
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "forbidden"
    assert allowed.status_code == 200
    assert [request.url.path for request in seen] == ["/api/projects"]
