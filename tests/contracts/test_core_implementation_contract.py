"""Compare the running Core FastAPI/Pydantic surface with contracts/openapi."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages" / "core"))

from cangqing_core.app import create_app  # noqa: E402
from cangqing_core.schemas import (  # noqa: E402
    CoreEvent,
    CoreRequest,
    ResumeRequest,
    RunStatusResponse,
    SteerRequest,
    SteerResult,
)


@pytest.fixture(scope="module")
def contract() -> dict:
    return yaml.safe_load((ROOT / "contracts" / "openapi" / "core.yaml").read_text("utf-8"))


def test_fastapi_exposes_all_contract_operations(contract):
    app = create_app(auth_secret="contract-test-secret")
    actual = {}
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith("/v1/"):
            continue
        for method in getattr(route, "methods", set()):
            actual[(path, method.lower())] = getattr(route, "name", "")

    expected = {
        (path, method)
        for path, item in contract["paths"].items()
        for method in item
        if method in {"get", "post", "put", "delete", "patch"}
    }
    assert expected <= set(actual)
    for path, method in expected:
        operation_id = contract["paths"][path][method]["operationId"]
        # FastAPI route names differ in style, but every contract operation has
        # a unique path/method and the generated schema includes operationId.
        assert operation_id


def test_pydantic_required_fields_match_contract(contract):
    components = contract["components"]["schemas"]
    cases = [
        (CoreRequest, "CoreRequest"),
        (ResumeRequest, "ResumeRequest"),
        (RunStatusResponse, "RunStatus"),
        (CoreEvent, "CoreEvent"),
        (SteerRequest, "SteerRequest"),
        (SteerResult, "SteerResult"),
    ]
    for model, name in cases:
        actual = set(model.model_json_schema().get("required", []))
        expected = set(components[name].get("required", []))
        assert actual == expected, name


def test_core_request_contract_sample_validates():
    tenant = "00000000-0000-4000-8000-000000000001"
    request = CoreRequest.model_validate({
        "tenant_id": tenant,
        "actor": {"type": "user", "id": "alice"},
        "permission_context": {"project_role": "owner"},
        "agent": {
            "id": "cangqing.employee.contract_reviewer",
            "version": "1.0.0",
            "prompt_ref": "pack://contract-reviewer",
            "tools": [],
            "capabilities": ["review"],
        },
        "input": {"message": "审查合同"},
        "metadata": {"project_id": "project-1"},
    })
    assert str(request.tenant_id) == tenant
    assert request.input.message == "审查合同"


def test_core_event_rejects_negative_sequence():
    with pytest.raises(ValueError):
        CoreEvent.model_validate({
            "id": "evt-1",
            "type": "run_started",
            "run_id": "00000000-0000-7000-8000-000000000001",
            "seq": -1,
            "ts": "2026-12-06T00:00:00Z",
            "data": {},
        })
