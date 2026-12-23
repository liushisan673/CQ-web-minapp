"""G4 治理中心路由：运行观测 / 人工审核队列 / 评测 / 外部技能源。

挂在 kernel 组件（与 console_api 同进程）；控制台经产品 BFF 的
``/api/governance/*`` 转发访问。所有写操作先鉴权管理员再落库。
"""

from __future__ import annotations

from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field


class DatasetIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    target_type: str = "employee"
    target_id: str = ""
    gate_min_pass_rate: float = 0.0


class CaseIn(BaseModel):
    name: str = ""
    input: str = Field(min_length=1)
    expected: str = ""
    rubric: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    source: str = ""


class EvalRunIn(BaseModel):
    model: str = ""
    prompt_version: str = ""
    kb_version: str = ""
    baseline_run_id: str = ""
    gate_max_latency_ms: int | None = None
    gate_max_cost: float | None = None


class ReviewSubmitIn(BaseModel):
    selected: list[str] | str | None = None
    custom_text: str = ""
    comment: str = ""
    answers: list[dict[str, Any]] | None = None


class ReviewRejectIn(BaseModel):
    comment: str = ""


class DiscoverIn(BaseModel):
    provider: str = "skillhub"
    query: str = ""
    trending: bool = False
    limit: int = 10


class SyncIn(BaseModel):
    employee_id: str = ""


class ExternalRejectIn(BaseModel):
    reason: str = ""


class ExternalInstallIn(BaseModel):
    employee_id: str = Field(min_length=1)


def register_governance_routes(
    app: FastAPI,
    *,
    db_factory: Callable[[Request | None], Any],
    require_admin: Callable[[Request], str],
    record_admin: Callable[..., None],
) -> None:
    # ------------------------------------------------------------ 运行观测
    @app.get("/governance/traces")
    async def governance_traces(
        request: Request,
        limit: int = 50,
        session_id: str | None = None,
        employee_id: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.observability import TraceRecorder

        db = db_factory(request)
        items = TraceRecorder(db).list_traces(
            limit=limit, session_id=session_id, employee_id=employee_id, status=status,
        )
        return {"items": items, "total": len(items)}

    @app.get("/governance/traces/{trace_ref}")
    async def governance_trace_detail(request: Request, trace_ref: str) -> dict[str, Any]:
        from cangqing_product.runtime.observability import TraceRecorder

        trace = TraceRecorder(db_factory(request)).get_trace(trace_ref)
        if trace is None:
            raise HTTPException(404, "运行链路不存在")
        return {"trace": trace}

    @app.get("/governance/traces/{trace_ref}/otel")
    async def governance_trace_otel(request: Request, trace_ref: str) -> dict[str, Any]:
        from cangqing_product.runtime.observability import TraceRecorder

        payload = TraceRecorder(db_factory(request)).export_otel(trace_ref)
        if payload is None:
            raise HTTPException(404, "运行链路不存在")
        return payload

    @app.get("/governance/dashboard")
    async def governance_dashboard(request: Request, days: int = 7) -> dict[str, Any]:
        from cangqing_product.runtime.observability import TraceRecorder

        return {"dashboard": TraceRecorder(db_factory(request)).dashboard(days=days)}

    @app.get("/metrics")
    async def prometheus_metrics(request: Request) -> Response:
        """Prometheus 文本格式指标（按请求租户/默认租户聚合）。"""
        from cangqing_product.runtime.observability import TraceRecorder

        text = TraceRecorder(db_factory(request)).prometheus_text()
        return Response(content=text, media_type="text/plain; version=0.0.4; charset=utf-8")

    # ------------------------------------------------------------ 审核队列
    @app.get("/governance/reviews")
    async def governance_reviews(
        request: Request,
        status: str | None = None,
        kind: str | None = None,
        session_id: str | None = None,
        source_type: str | None = None,
        source_id: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.review import HumanReviewStore

        items = HumanReviewStore(db_factory(request)).list(
            status=status, kind=kind, session_id=session_id,
            source_type=source_type, source_id=source_id, limit=limit,
        )
        return {"items": items, "total": len(items)}

    @app.get("/governance/reviews/{review_id}")
    async def governance_review_detail(request: Request, review_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.review import HumanReviewStore

        item = HumanReviewStore(db_factory(request)).get(review_id)
        if item is None:
            raise HTTPException(404, "审核任务不存在")
        return {"review": item}

    def _apply_external_side_effect(
        db, review: dict[str, Any], *, actor: str, decision: str, comment: str = "",
    ) -> dict[str, Any] | None:
        if review.get("source_type") != "external_skill":
            return None
        from cangqing_product.runtime.kernel.skills import ExternalSkillError, ExternalSkillStore

        external = ExternalSkillStore(db)
        record_id = str(review.get("source_id") or "")
        try:
            if decision == "submitted":
                approved = external.approve(record_id, actor=actor)
                meta = review.get("source_meta") if isinstance(review.get("source_meta"), dict) else {}
                employee_id = str(meta.get("employee_id") or review.get("employee_id") or "").strip()
                if employee_id:
                    return external.install(record_id, employee_id=employee_id, actor=actor)
                return {"external": approved}
            external.reject(record_id, actor=actor, reason=comment or "审核拒绝")
            return {"external": external.get(record_id)}
        except ExternalSkillError as exc:
            raise HTTPException(409, f"审核已记录，但外部技能处理失败：{exc}") from exc

    @app.post("/governance/reviews/{review_id}/submit")
    async def governance_review_submit(
        request: Request, review_id: str, body: ReviewSubmitIn,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.review import HumanReviewStore, ReviewError

        db = db_factory(request)
        store = HumanReviewStore(db)
        try:
            item = store.decide(
                review_id, reviewer=actor, decision="submitted",
                selected=body.selected, custom_text=body.custom_text,
                comment=body.comment, answers=body.answers,
            )
        except ReviewError as exc:
            message = str(exc)
            status = 404 if "不存在" in message else 409
            raise HTTPException(status, message) from exc
        side = _apply_external_side_effect(db, item, actor=actor, decision="submitted")
        record_admin(
            db, request, action="human_review_submit", target=review_id,
            detail={
                "kind": item.get("kind"), "selected": item.get("selected"),
                "source_type": item.get("source_type"),
            },
            actor=actor,
        )
        return {"detail": "ok", "review": store.get(review_id), **({"side_effect": side} if side else {})}

    @app.post("/governance/reviews/{review_id}/reject")
    async def governance_review_reject(
        request: Request, review_id: str, body: ReviewRejectIn,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.review import HumanReviewStore, ReviewError

        db = db_factory(request)
        store = HumanReviewStore(db)
        try:
            item = store.decide(
                review_id, reviewer=actor, decision="rejected",
                comment=body.comment, require_comment=True,
            )
        except ReviewError as exc:
            message = str(exc)
            status = 404 if "不存在" in message else 409
            raise HTTPException(status, message) from exc
        side = _apply_external_side_effect(
            db, item, actor=actor, decision="rejected", comment=body.comment,
        )
        record_admin(
            db, request, action="human_review_reject", target=review_id,
            detail={"comment": body.comment, "source_type": item.get("source_type")},
            actor=actor,
        )
        return {"detail": "ok", "review": store.get(review_id), **({"side_effect": side} if side else {})}

    @app.post("/governance/reviews/expire")
    async def governance_review_expire(request: Request) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.review import HumanReviewStore

        db = db_factory(request)
        count = HumanReviewStore(db).expire_due()
        record_admin(
            db, request, action="human_review_expire", target="expired",
            detail={"count": count}, actor=actor,
        )
        return {"detail": "ok", "expired": count}

    # ------------------------------------------------------------ 评测中心
    @app.get("/governance/evaluation/datasets")
    async def governance_eval_datasets(request: Request) -> dict[str, Any]:
        from cangqing_product.runtime.evaluation import EvaluationStore

        items = EvaluationStore(db_factory(request)).list_datasets()
        return {"items": items, "total": len(items)}

    @app.post("/governance/evaluation/datasets")
    async def governance_eval_dataset_create(request: Request, body: DatasetIn) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.evaluation import EvaluationError, EvaluationStore

        db = db_factory(request)
        try:
            item = EvaluationStore(db).create_dataset(
                name=body.name, description=body.description,
                target_type=body.target_type, target_id=body.target_id,
                gate_min_pass_rate=body.gate_min_pass_rate, created_by=actor,
            )
        except EvaluationError as exc:
            raise HTTPException(400, str(exc)) from exc
        record_admin(db, request, action="eval_dataset_create", target=item["id"],
                     detail={"name": item["name"]}, actor=actor)
        return {"detail": "ok", "dataset": item}

    @app.get("/governance/evaluation/datasets/{dataset_id}")
    async def governance_eval_dataset_detail(request: Request, dataset_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.evaluation import EvaluationStore

        store = EvaluationStore(db_factory(request))
        dataset = store.get_dataset(dataset_id)
        if dataset is None:
            raise HTTPException(404, "评测集不存在")
        return {
            "dataset": dataset,
            "cases": store.list_cases(dataset_id),
            "runs": store.list_runs(dataset_id, limit=20),
        }

    @app.delete("/governance/evaluation/datasets/{dataset_id}")
    async def governance_eval_dataset_delete(request: Request, dataset_id: str) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.evaluation import EvaluationError, EvaluationStore

        db = db_factory(request)
        try:
            EvaluationStore(db).delete_dataset(dataset_id)
        except EvaluationError as exc:
            raise HTTPException(404, str(exc)) from exc
        record_admin(db, request, action="eval_dataset_delete", target=dataset_id,
                     detail={}, actor=actor)
        return {"detail": "ok"}

    @app.get("/governance/evaluation/datasets/{dataset_id}/cases")
    async def governance_eval_cases(request: Request, dataset_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.evaluation import EvaluationStore

        store = EvaluationStore(db_factory(request))
        if store.get_dataset(dataset_id) is None:
            raise HTTPException(404, "评测集不存在")
        items = store.list_cases(dataset_id)
        return {"items": items, "total": len(items)}

    @app.post("/governance/evaluation/datasets/{dataset_id}/cases")
    async def governance_eval_case_add(
        request: Request, dataset_id: str, body: CaseIn,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.evaluation import EvaluationError, EvaluationStore

        db = db_factory(request)
        try:
            item = EvaluationStore(db).add_case(
                dataset_id, name=body.name, input=body.input, expected=body.expected,
                rubric=body.rubric, tags=body.tags, source=body.source,
            )
        except EvaluationError as exc:
            raise HTTPException(404 if "不存在" in str(exc) else 400, str(exc)) from exc
        record_admin(db, request, action="eval_case_add", target=item["id"],
                     detail={"dataset_id": dataset_id}, actor=actor)
        return {"detail": "ok", "case": item}

    @app.delete("/governance/evaluation/datasets/{dataset_id}/cases/{case_id}")
    async def governance_eval_case_delete(
        request: Request, dataset_id: str, case_id: str,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.evaluation import EvaluationError, EvaluationStore

        db = db_factory(request)
        try:
            EvaluationStore(db).delete_case(dataset_id, case_id)
        except EvaluationError as exc:
            raise HTTPException(404, str(exc)) from exc
        record_admin(db, request, action="eval_case_delete", target=case_id,
                     detail={"dataset_id": dataset_id}, actor=actor)
        return {"detail": "ok"}

    @app.post("/governance/evaluation/datasets/{dataset_id}/run")
    async def governance_eval_run(
        request: Request, dataset_id: str, body: EvalRunIn,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.evaluation import EvaluationError, EvaluationStore

        db = db_factory(request)
        try:
            run = await EvaluationStore(db).run(
                dataset_id, actor=actor, model=body.model,
                prompt_version=body.prompt_version, kb_version=body.kb_version,
                baseline_run_id=body.baseline_run_id,
                gate_max_latency_ms=body.gate_max_latency_ms,
                gate_max_cost=body.gate_max_cost,
            )
        except EvaluationError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"detail": "ok", "run": run}

    @app.get("/governance/evaluation/runs")
    async def governance_eval_runs(
        request: Request, dataset_id: str | None = None, limit: int = 50,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.evaluation import EvaluationStore

        items = EvaluationStore(db_factory(request)).list_runs(dataset_id, limit=limit)
        return {"items": items, "total": len(items)}

    @app.get("/governance/evaluation/runs/{run_id}")
    async def governance_eval_run_detail(request: Request, run_id: str) -> dict[str, Any]:
        from cangqing_product.runtime.evaluation import EvaluationStore

        run = EvaluationStore(db_factory(request)).get_run(run_id)
        if run is None:
            raise HTTPException(404, "评测运行不存在")
        return {"run": run}

    # ------------------------------------------------------------ 外部技能源
    @app.get("/governance/external-skills")
    async def governance_external_list(
        request: Request, status: str | None = None, provider: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.skills import ExternalSkillStore

        items = ExternalSkillStore(db_factory(request)).list(
            status=status, provider=provider, limit=limit,
        )
        return {"items": items, "total": len(items)}

    @app.post("/governance/external-skills/discover")
    async def governance_external_discover(
        request: Request, body: DiscoverIn,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.kernel.skills import (
            ExternalSkillError,
            ExternalSkillStore,
        )

        db = db_factory(request)
        try:
            items = await ExternalSkillStore(db).discover(
                body.provider, query=body.query, trending=body.trending,
                limit=body.limit, actor=actor,
            )
        except ExternalSkillError as exc:
            raise HTTPException(502, str(exc)) from exc
        record_admin(db, request, action="external_skill_discover",
                     target=body.provider or "skillhub",
                     detail={"query": body.query, "count": len(items)}, actor=actor)
        return {"detail": "ok", "items": items, "total": len(items)}

    @app.post("/governance/external-skills/{record_id}/sync")
    async def governance_external_sync(
        request: Request, record_id: str, body: SyncIn,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.kernel.skills import (
            ExternalSkillError,
            ExternalSkillStore,
        )

        db = db_factory(request)
        try:
            result = await ExternalSkillStore(db).sync(
                record_id, actor=actor, employee_id=body.employee_id,
            )
        except ExternalSkillError as exc:
            message = str(exc)
            raise HTTPException(404 if "不存在" in message else 400, message) from exc
        record_admin(db, request, action="external_skill_sync", target=record_id,
                     detail={"status": result["external"].get("status"),
                             "review_id": result.get("review_id", "")}, actor=actor)
        return {"detail": "ok", **result}

    @app.post("/governance/external-skills/{record_id}/reject")
    async def governance_external_reject(
        request: Request, record_id: str, body: ExternalRejectIn,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.kernel.skills import (
            ExternalSkillError,
            ExternalSkillStore,
        )
        from cangqing_product.runtime.review import HumanReviewStore, ReviewError

        db = db_factory(request)
        try:
            record = ExternalSkillStore(db).reject(record_id, actor=actor, reason=body.reason)
        except ExternalSkillError as exc:
            raise HTTPException(404 if "不存在" in str(exc) else 409, str(exc)) from exc
        if record.get("review_id"):
            reviews = HumanReviewStore(db)
            review = reviews.get(record["review_id"])
            if review and review.get("status") == "pending":
                try:
                    reviews.decide(
                        review["id"], reviewer=actor, decision="rejected",
                        comment=body.reason or "管理员驳回", require_comment=False,
                    )
                except ReviewError:
                    pass
        record_admin(db, request, action="external_skill_reject", target=record_id,
                     detail={"reason": body.reason}, actor=actor)
        return {"detail": "ok", "external": record}

    @app.post("/governance/external-skills/{record_id}/install")
    async def governance_external_install(
        request: Request, record_id: str, body: ExternalInstallIn,
    ) -> dict[str, Any]:
        actor = require_admin(request)
        from cangqing_product.runtime.kernel.skills import (
            ExternalSkillError,
            ExternalSkillStore,
        )

        db = db_factory(request)
        try:
            result = ExternalSkillStore(db).install(
                record_id, employee_id=body.employee_id, actor=actor,
            )
        except ExternalSkillError as exc:
            message = str(exc)
            raise HTTPException(404 if "不存在" in message else 409, message) from exc
        record_admin(db, request, action="external_skill_install", target=record_id,
                     detail={"employee_id": body.employee_id,
                             "skill_id": result["skill"].get("id")}, actor=actor)
        return {"detail": "ok", **result}
