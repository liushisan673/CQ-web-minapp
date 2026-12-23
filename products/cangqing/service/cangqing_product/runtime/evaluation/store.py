"""评测集、样本、运行与报告（docs/44 §4 / G4）。

判定方式：
- 规则断言（默认）：must_include / must_not_include / equals / regex / min_len，
  或 rubric.checks 列表；通过率与得分由规则命中比例计算；
- 模型判定（可选）：rubric.type == "model" 时调用当前配置模型打分（0~1）；
- 可注入 ``answer_fn`` / ``judge_fn`` / ``retriever`` 便于测试与外部执行器复用。

RAG 指标：rubric 含 ``expected_source``（或为 ``type=rag``）时，按 ``k`` 检索知识库，
计算 ``recall@k``、``citation_acc``；judge 结果里给出 ``faithfulness`` 时一并汇总。
基线对比：同数据集上一条已完成运行为默认基线，输出通过率/分数/延迟/成本 diff 与
回归用例清单；按数据集门禁（gate_min_pass_rate）与可选阈值给出 gate 结论。
"""

from __future__ import annotations

import inspect
import json
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from cangqing_product.runtime.storage.db import Database
from cangqing_product.runtime.storage.jsonutil import json_load
from cangqing_product.runtime.storage.tenant import resolve_tenant_id


class EvaluationError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


def rule_judge(output: str, expected: str, rubric: dict[str, Any]) -> dict[str, Any]:
    """规则判定：输出不依赖模型，可重复回归。"""
    checks: list[dict[str, Any]] = []
    text = str(output or "")
    rubric = rubric if isinstance(rubric, dict) else {}
    must_include = rubric.get("must_include")
    if isinstance(must_include, str):
        must_include = [must_include]
    if isinstance(must_include, list):
        for item in must_include:
            checks.append({"op": "contains", "value": str(item)})
    must_not = rubric.get("must_not_include")
    if isinstance(must_not, str):
        must_not = [must_not]
    if isinstance(must_not, list):
        for item in must_not:
            checks.append({"op": "not_contains", "value": str(item)})
    if "equals" in rubric:
        checks.append({"op": "equals", "value": str(rubric.get("equals") or "")})
    if "regex" in rubric:
        checks.append({"op": "regex", "value": str(rubric.get("regex") or "")})
    if "min_len" in rubric:
        checks.append({"op": "min_len", "value": int(rubric.get("min_len") or 0)})
    for extra in rubric.get("checks") or []:
        if isinstance(extra, dict) and extra.get("op"):
            checks.append({"op": str(extra["op"]), "value": extra.get("value", "")})
    if not checks:
        if expected:
            checks.append({"op": "contains", "value": str(expected)})
        else:
            checks.append({"op": "min_len", "value": 1})
    results: list[dict[str, Any]] = []
    for check in checks:
        op, value = check["op"], check["value"]
        if op == "contains":
            ok = str(value).lower() in text.lower()
        elif op == "not_contains":
            ok = str(value).lower() not in text.lower()
        elif op == "equals":
            ok = text.strip() == str(value).strip()
        elif op == "regex":
            try:
                ok = re.search(str(value), text, re.S) is not None
            except re.error:
                ok = False
        elif op == "min_len":
            try:
                ok = len(text.strip()) >= int(value or 0)
            except (TypeError, ValueError):
                ok = False
        else:
            ok = False
        results.append({"op": op, "value": value, "ok": ok})
    passed_count = sum(1 for item in results if item["ok"])
    score = round(passed_count / len(results), 4) if results else 0.0
    return {
        "passed": passed_count == len(results),
        "score": score,
        "judge": "rule",
        "checks": results,
    }


def _extract_tokens(usage: Any) -> tuple[int, int]:
    if not isinstance(usage, dict):
        return 0, 0
    def pick(*keys: str) -> int:
        for key in keys:
            try:
                value = int(usage.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            if value:
                return value
        return 0
    return pick("prompt_tokens", "input_tokens"), pick("completion_tokens", "output_tokens")


class EvaluationStore:
    def __init__(self, db: Database, tenant_id: str | None = None) -> None:
        self.db = db
        self.tenant_id = resolve_tenant_id(tenant_id, db)

    # ------------------------------------------------------------ datasets
    def _dataset_row(self, row: tuple) -> dict[str, Any]:
        return {
            "id": row[0],
            "name": row[1],
            "description": row[2],
            "target_type": row[3],
            "target_id": row[4],
            "gate_min_pass_rate": float(row[5] or 0),
            "created_by": row[6] or "",
            "created_at": str(row[7] or ""),
            "updated_at": str(row[8] or ""),
        }

    _DATASET_COLUMNS = (
        "id, name, description, target_type, target_id, gate_min_pass_rate, "
        "created_by, created_at, updated_at"
    )

    def create_dataset(
        self, *, name: str, description: str = "", target_type: str = "employee",
        target_id: str = "", gate_min_pass_rate: float = 0.0,
        created_by: str = "admin",
    ) -> dict[str, Any]:
        if not str(name or "").strip():
            raise EvaluationError("评测集名称不能为空")
        if target_type not in ("employee", "skill", "workflow", "rag"):
            raise EvaluationError("target_type 只能是 employee/skill/workflow/rag")
        dataset_id = uuid.uuid4().hex
        now = _now()
        self.db.execute(
            "INSERT INTO eval_dataset (id, tenant_id, name, description, target_type, "
            "target_id, gate_min_pass_rate, created_by, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                dataset_id, self.tenant_id, name.strip(), description or "",
                target_type, target_id or "", float(gate_min_pass_rate or 0),
                created_by or "", now, now,
            ),
        )
        return self.get_dataset(dataset_id) or {}

    def get_dataset(self, dataset_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"SELECT {self._DATASET_COLUMNS} FROM eval_dataset WHERE tenant_id = ? AND id = ?",
            (self.tenant_id, dataset_id),
        )
        return self._dataset_row(rows[0]) if rows else None

    def list_datasets(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            f"SELECT {self._DATASET_COLUMNS} FROM eval_dataset WHERE tenant_id = ? "
            "ORDER BY created_at DESC",
            (self.tenant_id,),
        )
        return [self._dataset_row(row) for row in rows]

    def delete_dataset(self, dataset_id: str) -> None:
        if self.get_dataset(dataset_id) is None:
            raise EvaluationError("评测集不存在")
        with self.db.transaction():
            self.db.execute(
                "DELETE FROM eval_result WHERE tenant_id = ? AND eval_run_id IN "
                "(SELECT id FROM eval_run WHERE tenant_id = ? AND dataset_id = ?)",
                (self.tenant_id, self.tenant_id, dataset_id),
            )
            self.db.execute(
                "DELETE FROM eval_run WHERE tenant_id = ? AND dataset_id = ?",
                (self.tenant_id, dataset_id),
            )
            self.db.execute(
                "DELETE FROM eval_case WHERE tenant_id = ? AND dataset_id = ?",
                (self.tenant_id, dataset_id),
            )
            self.db.execute(
                "DELETE FROM eval_dataset WHERE tenant_id = ? AND id = ?",
                (self.tenant_id, dataset_id),
            )

    # --------------------------------------------------------------- cases
    def _case_row(self, row: tuple) -> dict[str, Any]:
        return {
            "id": row[0],
            "dataset_id": row[1],
            "name": row[2],
            "input": row[3],
            "expected": row[4],
            "rubric": json_load(row[5], {}),
            "tags": json_load(row[6], []),
            "source": row[7] or "",
            "created_at": str(row[8] or ""),
        }

    _CASE_COLUMNS = (
        "id, dataset_id, name, input, expected, rubric, tags, source, created_at"
    )

    def add_case(
        self, dataset_id: str, *, name: str = "", input: str = "", expected: str = "",
        rubric: dict[str, Any] | None = None, tags: list[str] | None = None,
        source: str = "",
    ) -> dict[str, Any]:
        if self.get_dataset(dataset_id) is None:
            raise EvaluationError("评测集不存在")
        if not str(input or "").strip():
            raise EvaluationError("样本 input 不能为空")
        case_id = uuid.uuid4().hex
        self.db.execute(
            "INSERT INTO eval_case (id, tenant_id, dataset_id, name, input, expected, "
            "rubric, tags, source, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                case_id, self.tenant_id, dataset_id, name or input[:40], input,
                expected or "", json.dumps(rubric or {}, ensure_ascii=False),
                json.dumps(tags or [], ensure_ascii=False), source or "", _now(),
            ),
        )
        return self.get_case(dataset_id, case_id) or {}

    def get_case(self, dataset_id: str, case_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"SELECT {self._CASE_COLUMNS} FROM eval_case "
            "WHERE tenant_id = ? AND dataset_id = ? AND id = ?",
            (self.tenant_id, dataset_id, case_id),
        )
        return self._case_row(rows[0]) if rows else None

    def list_cases(self, dataset_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            f"SELECT {self._CASE_COLUMNS} FROM eval_case "
            "WHERE tenant_id = ? AND dataset_id = ? ORDER BY created_at",
            (self.tenant_id, dataset_id),
        )
        return [self._case_row(r) for r in rows]

    def delete_case(self, dataset_id: str, case_id: str) -> None:
        if self.get_case(dataset_id, case_id) is None:
            raise EvaluationError("样本不存在")
        self.db.execute(
            "DELETE FROM eval_case WHERE tenant_id = ? AND dataset_id = ? AND id = ?",
            (self.tenant_id, dataset_id, case_id),
        )

    # ---------------------------------------------------------------- runs
    def _run_row(self, row: tuple, *, with_results: bool = False) -> dict[str, Any]:
        item = {
            "id": row[0],
            "dataset_id": row[1],
            "model": row[2] or "",
            "prompt_version": row[3] or "",
            "kb_version": row[4] or "",
            "status": row[5],
            "total": int(row[6] or 0),
            "passed": int(row[7] or 0),
            "pass_rate": float(row[8] or 0),
            "avg_score": float(row[9] or 0),
            "avg_latency_ms": int(row[10] or 0),
            "total_cost": float(row[11] or 0),
            "baseline_run_id": row[12] or "",
            "gate_passed": bool(row[13]),
            "gate_reason": row[14] or "",
            "summary": json_load(row[15], {}),
            "created_by": row[16] or "",
            "created_at": str(row[17] or ""),
            "finished_at": str(row[18] or "") if row[18] else "",
        }
        if with_results:
            item["results"] = self._results(item["id"])
        return item

    _RUN_COLUMNS = (
        "id, dataset_id, model, prompt_version, kb_version, status, total, passed, "
        "pass_rate, avg_score, avg_latency_ms, total_cost, baseline_run_id, gate_passed, "
        "gate_reason, summary, created_by, created_at, finished_at"
    )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            f"SELECT {self._RUN_COLUMNS} FROM eval_run WHERE tenant_id = ? AND id = ?",
            (self.tenant_id, run_id),
        )
        return self._run_row(rows[0], with_results=True) if rows else None

    def list_runs(self, dataset_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        conds, params = ["tenant_id = ?"], [self.tenant_id]
        if dataset_id:
            conds.append("dataset_id = ?")
            params.append(dataset_id)
        sql = (
            f"SELECT {self._RUN_COLUMNS} FROM eval_run WHERE "
            + " AND ".join(conds)
            + " ORDER BY created_at DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit or 50), 200)))
        return [self._run_row(r) for r in self.db.query(sql, tuple(params))]

    def _results(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, case_id, case_name, status, score, passed, latency_ms, cost, "
            "output, judge_detail, metrics, created_at FROM eval_result "
            "WHERE tenant_id = ? AND eval_run_id = ? ORDER BY created_at",
            (self.tenant_id, run_id),
        )
        return [
            {
                "id": r[0], "case_id": r[1], "case_name": r[2], "status": r[3],
                "score": float(r[4] or 0), "passed": bool(r[5]),
                "latency_ms": int(r[6] or 0), "cost": float(r[7] or 0),
                "output": r[8] or "", "judge_detail": json_load(r[9], {}),
                "metrics": json_load(r[10], {}), "created_at": str(r[11] or ""),
            }
            for r in rows
        ]

    def _latest_baseline(self, dataset_id: str, before_run_id: str) -> dict[str, Any] | None:
        rows = self.db.query(
            "SELECT id FROM eval_run WHERE tenant_id = ? AND dataset_id = ? "
            "AND status = 'completed' AND id != ? ORDER BY created_at DESC LIMIT 1",
            (self.tenant_id, dataset_id, before_run_id),
        )
        if not rows:
            return None
        return self.get_run(rows[0][0])

    async def _default_answer(self, case: dict[str, Any], dataset: dict[str, Any]) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm import get_model

        prompt = case["input"]
        if dataset.get("target_type") == "rag" and dataset.get("target_id"):
            base = _default_rag_context(self.db, self.tenant_id, dataset["target_id"], prompt, 5)
            if base:
                prompt = (
                    "请仅依据以下知识库片段回答问题，并标注来源：\n\n"
                    f"{base}\n\n问题：{case['input']}"
                )
        model = get_model(db=self.db, tenant_id=self.tenant_id)
        started = time.perf_counter()
        reply = await model.ainvoke([{"role": "user", "content": prompt}], tools=[])
        latency_ms = int((time.perf_counter() - started) * 1000)
        tokens_in, tokens_out = _extract_tokens(getattr(reply, "usage", None))
        return {
            "output": str(reply.text or ""),
            "latency_ms": latency_ms,
            "model": str(getattr(reply, "model", "") or ""),
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost": 0.0,
        }

    async def _model_judge(self, case: dict[str, Any], output: str, rubric: dict[str, Any]) -> dict[str, Any]:
        from cangqing_product.runtime.kernel.llm import get_model

        criteria = str(rubric.get("criteria") or rubric.get("rubric") or "")
        prompt = (
            "你是评测裁判。请根据评分标准判断模型输出是否合格，只输出 JSON："
            '{"score":0~1,"passed":true/false,"reason":"简要理由"}。\n'
            f"输入：{case['input']}\n"
            f"期望：{case.get('expected') or ''}\n"
            f"评分标准：{criteria}\n"
            f"模型输出：{output}"
        )
        reply = await get_model(db=self.db, tenant_id=self.tenant_id).ainvoke(
            [{"role": "user", "content": prompt}], tools=[]
        )
        raw = str(getattr(reply, "text", "") or "").strip()
        if raw.startswith("```"):
            raw = raw.strip("`").removeprefix("json").strip()
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return {"passed": False, "score": 0.0, "judge": "model", "error": "裁判输出非 JSON"}
        score = max(0.0, min(1.0, float(data.get("score") or 0)))
        passed = bool(data.get("passed")) if "passed" in data else score >= 0.6
        return {
            "passed": passed, "score": round(score, 4), "judge": "model",
            "reason": str(data.get("reason") or ""),
            "faithfulness": data.get("faithfulness"),
        }

    async def run(
        self,
        dataset_id: str,
        *,
        actor: str = "admin",
        model: str = "",
        prompt_version: str = "",
        kb_version: str = "",
        baseline_run_id: str = "",
        answer_fn: Callable[[dict[str, Any], dict[str, Any]], Any] | None = None,
        judge_fn: Callable[[dict[str, Any], str, dict[str, Any]], Any] | None = None,
        retriever: Callable[[str, int], Any] | None = None,
        gate_max_latency_ms: int | None = None,
        gate_max_cost: float | None = None,
    ) -> dict[str, Any]:
        dataset = self.get_dataset(dataset_id)
        if dataset is None:
            raise EvaluationError("评测集不存在")
        cases = self.list_cases(dataset_id)
        if not cases:
            raise EvaluationError("评测集没有样本，请先添加 case")
        run_id = uuid.uuid4().hex
        now = _now()
        self.db.execute(
            "INSERT INTO eval_run (id, tenant_id, dataset_id, model, prompt_version, "
            "kb_version, status, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                run_id, self.tenant_id, dataset_id, model or "", prompt_version or "",
                kb_version or "", "running", actor or "", now,
            ),
        )
        baseline = (
            self.get_run(baseline_run_id)
            if baseline_run_id
            else self._latest_baseline(dataset_id, run_id)
        )
        baseline_map = {
            r["case_id"]: r for r in (baseline.get("results") or [])
        } if baseline else {}

        passed_count = 0
        score_total = 0.0
        latency_total = 0
        cost_total = 0.0
        metric_totals: dict[str, float] = {}
        metric_counts: dict[str, int] = {}
        used_model = model

        for case in cases:
            started = time.perf_counter()
            try:
                if answer_fn is not None:
                    answered = await _call(answer_fn, case, dataset)
                else:
                    answered = await self._default_answer(case, dataset)
                if isinstance(answered, str):
                    answered = {"output": answered}
                output = str((answered or {}).get("output") or "")
                latency_ms = int((answered or {}).get("latency_ms") or 0) or int(
                    (time.perf_counter() - started) * 1000
                )
                cost = float((answered or {}).get("cost") or 0.0)
                used_model = used_model or str((answered or {}).get("model") or "")
                rubric = case.get("rubric") if isinstance(case.get("rubric"), dict) else {}
                if judge_fn is not None:
                    judged = await _call(judge_fn, case, output, rubric)
                    if isinstance(judged, bool):
                        judged = {"passed": judged, "score": 1.0 if judged else 0.0}
                    elif isinstance(judged, (int, float)):
                        judged = {"passed": float(judged) >= 0.6, "score": float(judged)}
                    elif not isinstance(judged, dict):
                        judged = {"passed": False, "score": 0.0}
                    judged.setdefault("judge", "custom")
                elif rubric.get("type") == "model":
                    judged = await self._model_judge(case, output, rubric)
                else:
                    judged = rule_judge(output, str(case.get("expected") or ""), rubric)
                metrics: dict[str, float] = {}
                if rubric.get("type") == "rag" or rubric.get("expected_source"):
                    metrics = await self._rag_metrics(
                        case, output, rubric, retriever, dataset, judged,
                    )
                if judged.get("faithfulness") is not None:
                    try:
                        metrics.setdefault("faithfulness", float(judged["faithfulness"]))
                    except (TypeError, ValueError):
                        pass
                passed = bool(judged.get("passed"))
                score = max(0.0, min(1.0, float(judged.get("score") or 0.0)))
                status = "passed" if passed else "failed"
                judge_detail = judged
            except Exception as exc:  # noqa: BLE001 - 单条失败不终止整批评测
                output = ""
                latency_ms = int((time.perf_counter() - started) * 1000)
                cost = 0.0
                passed = False
                score = 0.0
                status = "error"
                metrics = {}
                judge_detail = {"passed": False, "score": 0.0, "error": f"{type(exc).__name__}: {exc}"}
            self.db.execute(
                "INSERT INTO eval_result (id, tenant_id, eval_run_id, case_id, case_name, "
                "status, score, passed, latency_ms, cost, output, judge_detail, metrics, "
                "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex, self.tenant_id, run_id, case["id"], case["name"],
                    status, score, int(passed), latency_ms, cost, output[:8000],
                    json.dumps(judge_detail, ensure_ascii=False),
                    json.dumps(metrics, ensure_ascii=False), _now(),
                ),
            )
            if passed:
                passed_count += 1
            score_total += score
            latency_total += latency_ms
            cost_total += cost
            for key, value in metrics.items():
                try:
                    metric_totals[key] = metric_totals.get(key, 0.0) + float(value)
                    metric_counts[key] = metric_counts.get(key, 0) + 1
                except (TypeError, ValueError):
                    continue
        total = len(cases)
        pass_rate = round(passed_count / total, 4) if total else 0.0
        avg_score = round(score_total / total, 4) if total else 0.0
        avg_latency = int(latency_total / total) if total else 0
        total_cost = round(cost_total, 6)
        metrics_summary = {
            key: round(metric_totals[key] / metric_counts[key], 4)
            for key in metric_totals
            if metric_counts.get(key)
        }

        diff: dict[str, Any] = {}
        regressions: list[str] = []
        improvements: list[str] = []
        if baseline:
            current_map = {r_case["case_id"]: r_case for r_case in self._results(run_id)}
            for case_id, old in baseline_map.items():
                now_result = current_map.get(case_id)
                if now_result is None:
                    continue
                if old.get("passed") and not now_result.get("passed"):
                    regressions.append(old.get("case_name") or case_id)
                elif not old.get("passed") and now_result.get("passed"):
                    improvements.append(old.get("case_name") or case_id)
            old_summary = baseline.get("summary") or {}
            old_metrics = old_summary.get("metrics") or {}
            metric_diffs = {
                key: round(metrics_summary[key] - float(old_metrics.get(key) or 0), 4)
                for key in metrics_summary
                if key in old_metrics
            }
            diff = {
                "baseline_run_id": baseline["id"],
                "pass_rate_delta": round(pass_rate - baseline["pass_rate"], 4),
                "avg_score_delta": round(avg_score - baseline["avg_score"], 4),
                "avg_latency_ms_delta": avg_latency - int(baseline.get("avg_latency_ms") or 0),
                "total_cost_delta": round(total_cost - float(baseline.get("total_cost") or 0), 6),
                "regressions": regressions,
                "improvements": improvements,
                "metrics_delta": metric_diffs,
            }

        gate_reasons: list[str] = []
        min_pass = float(dataset.get("gate_min_pass_rate") or 0)
        if min_pass > 0 and pass_rate < min_pass:
            gate_reasons.append(f"通过率 {pass_rate:.2%} 低于门禁 {min_pass:.2%}")
        if baseline and pass_rate < float(baseline.get("pass_rate") or 0):
            gate_reasons.append(
                f"通过率 {pass_rate:.2%} 低于基线 {float(baseline.get('pass_rate') or 0):.2%}"
            )
        if gate_max_latency_ms is not None and avg_latency > int(gate_max_latency_ms):
            gate_reasons.append(f"平均延迟 {avg_latency}ms 超过阈值 {int(gate_max_latency_ms)}ms")
        if gate_max_cost is not None and total_cost > float(gate_max_cost):
            gate_reasons.append(f"总成本 {total_cost} 超过阈值 {float(gate_max_cost)}")
        gate_passed = not gate_reasons
        summary = {
            "metrics": metrics_summary,
            "baseline_diff": diff,
            "gate": {
                "passed": gate_passed,
                "min_pass_rate": min_pass,
                "max_latency_ms": gate_max_latency_ms,
                "max_cost": gate_max_cost,
                "reasons": gate_reasons,
            },
            "case_count": total,
            "model": used_model,
            "prompt_version": prompt_version,
            "kb_version": kb_version,
        }
        self.db.execute(
            "UPDATE eval_run SET model = ?, status = 'completed', total = ?, passed = ?, "
            "pass_rate = ?, avg_score = ?, avg_latency_ms = ?, total_cost = ?, "
            "baseline_run_id = ?, gate_passed = ?, gate_reason = ?, summary = ?, "
            "finished_at = ? WHERE tenant_id = ? AND id = ?",
            (
                used_model, total, passed_count, pass_rate, avg_score, avg_latency,
                total_cost, (baseline or {}).get("id", "") if baseline else "",
                int(gate_passed), "; ".join(gate_reasons), json.dumps(summary, ensure_ascii=False),
                _now(), self.tenant_id, run_id,
            ),
        )
        try:
            from cangqing_product.runtime.audit.admin import record_admin_action

            record_admin_action(
                self.db, actor=actor, action="eval_run", target=run_id,
                detail={
                    "dataset_id": dataset_id, "pass_rate": pass_rate,
                    "gate_passed": gate_passed, "total": total,
                },
            )
        except Exception:  # noqa: BLE001 - 评测结果已落库
            pass
        return self.get_run(run_id) or {}

    async def _rag_metrics(
        self,
        case: dict[str, Any],
        output: str,
        rubric: dict[str, Any],
        retriever: Callable[[str, int], Any] | None,
        dataset: dict[str, Any],
        judged: dict[str, Any],
    ) -> dict[str, float]:
        expected = str(rubric.get("expected_source") or case.get("expected") or "").strip()
        k = max(1, min(int(rubric.get("k") or 5), 50))
        hits: list[dict[str, Any]] = []
        try:
            if retriever is not None:
                raw = await _call(retriever, case["input"], k)
            else:
                employee_id = str(dataset.get("target_id") or "")
                if not employee_id:
                    return {}
                raw = await _call(_default_retriever, self.db, self.tenant_id, employee_id, case["input"], k)
            if isinstance(raw, list):
                hits = [item if isinstance(item, dict) else {"text": str(item)} for item in raw]
        except Exception:  # noqa: BLE001 - 检索失败不阻断判定
            hits = []
        metrics: dict[str, float] = {}
        if expected:
            def _haystack(hit: dict[str, Any]) -> str:
                meta = hit.get("metadata") if isinstance(hit.get("metadata"), dict) else {}
                return " ".join(
                    str(x or "") for x in (
                        hit.get("text"), hit.get("source"), hit.get("file"),
                        hit.get("title"), meta.get("file"), meta.get("source"), meta.get("title"),
                    )
                ).lower()

            found = any(expected.lower() in _haystack(hit) for hit in hits[:k])
            metrics[f"recall@{k}"] = 1.0 if found else 0.0
            metrics["citation_acc"] = 1.0 if expected.lower() in output.lower() else 0.0
        if judged.get("faithfulness") is not None:
            try:
                metrics["faithfulness"] = float(judged["faithfulness"])
            except (TypeError, ValueError):
                pass
        return metrics


def _default_retriever(
    db: Database, tenant_id: str, employee_id: str, query: str, top_k: int,
) -> list[dict[str, Any]]:
    from cangqing_product.runtime.kernel.knowledge import KnowledgeStore

    store = KnowledgeStore(db, tenant_id=tenant_id)
    return store.search(employee_id, query, top_k=top_k)


def _default_rag_context(
    db: Database, tenant_id: str, employee_id: str, query: str, top_k: int,
) -> str:
    try:
        hits = _default_retriever(db, tenant_id, employee_id, query, top_k)
    except Exception:  # noqa: BLE001
        return ""
    parts = []
    for hit in hits[:top_k]:
        text = str(hit.get("text") or "").strip()
        if text:
            source = hit.get("source") or (hit.get("metadata") or {}).get("file") or ""
            parts.append(f"[{source}] {text[:1200]}")
    return "\n\n".join(parts)
