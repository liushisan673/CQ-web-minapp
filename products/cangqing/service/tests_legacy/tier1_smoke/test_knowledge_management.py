"""知识库上传/重建/删除回归（M2）。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cangqing_product.runtime.services.app import build_component_app
from cangqing_product.runtime.storage.db import Database

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "contract-reviewer"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("CQ_DB_URL", f"sqlite:///{tmp_path}/knowledge.db")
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


def _import(kernel: TestClient) -> None:
    resp = kernel.post(
        "/employees/import",
        files={"file": ("pack.zip", _pack_zip(), "application/zip")},
    )
    assert resp.status_code == 200, resp.text


def test_pack_docs_persisted_and_rebuild(kernel):
    _import(kernel)
    docs = kernel.get("/knowledge/documents", params={"employee_id": "contract-reviewer"})
    assert docs.status_code == 200
    items = docs.json()["items"]
    assert len(items) >= 2
    assert all(item["source"] == "pack" for item in items)

    rebuilt = kernel.post("/knowledge/rebuild", json={"employee_id": "contract-reviewer"})
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["indexed"] == len(items)


def test_upload_search_delete(kernel):
    _import(kernel)
    before = kernel.get(
        "/knowledge/documents", params={"employee_id": "contract-reviewer"}
    ).json()["items"]

    uploaded = kernel.post(
        "/knowledge/upload",
        data={"employee_id": "contract-reviewer"},
        files={"file": ("faq.md", "# 保密条款\n\n保密期限为三年。".encode("utf-8"), "text/markdown")},
    )
    assert uploaded.status_code == 200, uploaded.text
    body = uploaded.json()
    assert body["indexed"] == len(before) + 1
    assert any(doc["filename"] == "faq.md" and doc["source"] == "upload" for doc in body["documents"])
    doc_id = body["document"]["id"]
    assert body["document"]["chunk_count"] >= 1

    search = kernel.post(
        "/knowledge/search",
        json={"employee_id": "contract-reviewer", "query": "保密期限", "top_k": 5},
    )
    assert search.status_code == 200
    assert any(item["file"] == "faq.md" for item in search.json()["items"])

    rebuilt = kernel.post(
        "/knowledge/rebuild", json={"employee_id": "contract-reviewer"}
    )
    assert rebuilt.status_code == 200, rebuilt.text
    assert rebuilt.json()["indexed"] == len(before) + 1
    search_after_rebuild = kernel.post(
        "/knowledge/search",
        json={"employee_id": "contract-reviewer", "query": "保密期限", "top_k": 5},
    )
    assert search_after_rebuild.status_code == 200
    assert any(
        item["file"] == "faq.md" for item in search_after_rebuild.json()["items"]
    )

    deleted = kernel.delete(f"/knowledge/documents/{doc_id}")
    assert deleted.status_code == 200
    after = kernel.get(
        "/knowledge/documents", params={"employee_id": "contract-reviewer"}
    ).json()["items"]
    assert all(doc["filename"] != "faq.md" for doc in after)


def test_same_employee_filename_and_query_are_tenant_isolated(db, monkeypatch):
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore
    from cangqing_product.runtime.storage.tenant import tenant_scope

    for tenant, marker in (("tenant-a", "甲租户独家付款条件"), ("tenant-b", "乙租户独家交付条件")):
        tenant_db = Database(db.url, tenant_id=tenant)
        with tenant_scope(tenant):
            _seed_employee_for_tenant(tenant_db, tenant)
            store = KnowledgeStore(tenant_db, tenant_id=tenant)
            store.add_document(
                "contract-reviewer", "shared-faq.md",
                f"{marker}：保密期限与检索内容。",
            )
            store.rebuild_vectors("contract-reviewer")

    monkeypatch.setenv("CQ_TRUST_TENANT_HEADER", "1")
    client = TestClient(build_component_app("kernel"))
    for tenant, expected, forbidden in (
        ("tenant-a", "甲租户独家付款条件", "乙租户独家交付条件"),
        ("tenant-b", "乙租户独家交付条件", "甲租户独家付款条件"),
    ):
        response = client.post(
            "/knowledge/search",
            headers={"X-CQ-Tenant-ID": tenant},
            json={"employee_id": "contract-reviewer", "query": "独家", "top_k": 10},
        )
        assert response.status_code == 200, response.text
        excerpts = [item["excerpt"] for item in response.json()["items"]]
        assert any(expected in excerpt for excerpt in excerpts), (tenant, excerpts)
        assert all(forbidden not in excerpt for excerpt in excerpts)
        docs = client.get(
            "/knowledge/documents", headers={"X-CQ-Tenant-ID": tenant},
            params={"employee_id": "contract-reviewer"},
        )
        assert all(doc["filename"] != "shared-faq.md" or doc["chars"] > 0
                   for doc in docs.json()["items"])


def _seed_employee_for_tenant(db: Database, tenant: str) -> None:
    from cangqing_product.runtime.kernel.graph import import_pack, parse_pack_file
    from cangqing_product.runtime.kernel.license import LicenseFacade

    pack = parse_pack_file(FIXTURE / "pack.yaml")
    import_pack(pack, db, content_root=FIXTURE, license_facade=LicenseFacade.load_dev())
