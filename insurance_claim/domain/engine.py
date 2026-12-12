"""核算闭环：事实草稿 → 模型复核 → 行动改写 → 确认保存 → 导出。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from insurance_claim import __version__
from insurance_claim.domain.analysis import (
    ARTIFACT_KIND,
    MODEL_TASK,
    CaseValidationError,
    build_draft,
    sha256_value,
)
from insurance_claim.domain.model import (
    ModelConfigError,
    ModelOutputError,
    chat_json,
    model_config,
    model_status,
    planner_messages,
    run_model,
    validate_action_edits,
    validate_model_output,
)
from insurance_claim.domain.plan import (
    explain_trace,
    plan_summary,
    run_plan,
    validate_plan,
)
from insurance_claim.domain.render import render_markdown
from insurance_claim.domain.store import ReviewStore
from insurance_claim.domain.tools import TOOL_STEP_LIMIT, ToolRegistry

Runner = Callable[[dict[str, Any]], tuple[dict[str, Any], dict[str, Any]]]


def load_case(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise CaseValidationError("case root must be a JSON object")
    return data


def canonical_digest(case: dict[str, Any]) -> str:
    return sha256_value(case)


def make_review_bundle(case: dict[str, Any]) -> dict[str, Any]:
    draft = build_draft(case)
    facts = draft["hard_facts"]
    return {
        "status": "facts_ready",
        "case_id": draft["case_id"],
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": draft["input_sha256"],
        "hard_facts_sha256": draft["hard_facts_sha256"],
        "hard_fact_summary": {
            "claim_status": facts["claim_status"],
            "gross_total": facts["totals"]["gross_total"],
            "includable_base": facts["totals"]["includable_base"],
            "reimbursement": facts["settlement"]["reimbursement"],
            "patient_share": facts["settlement"]["patient_share"],
            "items_total": facts["counts"]["items_total"],
            "gaps_total": facts["counts"]["gaps_total"],
            "blocking_gap_ids": facts["blocking_gap_ids"],
        },
        "hard_facts": facts,
        "candidates": draft["candidates"],
        "critical_candidate_ids": draft["critical_candidate_ids"],
        "evidence": draft["evidence"],
        "source_refs": draft["source_refs"],
        "model_status": model_status(),
        "notice": draft["notice"],
    }


def review_case(case: dict[str, Any], runner: Runner | None = None) -> dict[str, Any]:
    draft = build_draft(case)
    runner = runner or run_model
    review, run = runner(draft)
    return {
        "status": "reviewed",
        "case_id": draft["case_id"],
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": draft["input_sha256"],
        "hard_facts_sha256": draft["hard_facts_sha256"],
        "model_output_sha256": sha256_value(review),
        "final_output_sha256": sha256_value(review),
        "edited": False,
        "question_edit_log": [],
        "hard_facts": draft["hard_facts"],
        "model_input": draft["model_input"],
        "model_output": json.loads(json.dumps(review, ensure_ascii=False)),
        "review": review,
        "model_run": run,
        "candidates": draft["candidates"],
        "critical_candidate_ids": draft["critical_candidate_ids"],
        "evidence": draft["evidence"],
        "source_refs": draft["source_refs"],
        "notice": draft["notice"],
    }


def run_agent_review(case: dict[str, Any]) -> dict[str, Any]:
    """Model queries tools first, then writes the claim note."""
    config = model_config()
    draft = build_draft(case)
    started = datetime.now(timezone.utc)

    def decide(state: dict[str, Any], trace: list[dict[str, Any]]) -> dict[str, Any]:
        return chat_json(planner_messages(draft, state), config=config)

    review, trace = run_plan(draft, case, decide, max_steps=TOOL_STEP_LIMIT)
    summary = plan_summary(trace)
    summary["output_sha256"] = sha256_value(review)
    capabilities = {
        "judgement": {
            "where": "item_notes 覆盖全部项目且分档等于程序基线；gap_notes 覆盖全部缺口",
            "evidence": "items + gaps + critical_candidate_ids",
        },
        "explanation": {
            "where": "summary、item_notes.note、gap_notes.impact 用白话说明金额与资料后果",
            "evidence": "policy + totals + settlement + gap_detail",
        },
        "generation": {
            "where": "actions 3-6 条，owner 限本人/医院/经办机构，阻断缺口必须被覆盖",
            "evidence": "blocking_gap_ids + gap_notes + source_refs",
        },
        "planning": {
            "where": "tool-or-final，最多 5 步，final 前至少一次成功工具",
            "evidence": "plan.trace + observation_sha256",
        },
    }
    model_run = {
        "run_id": str(uuid.uuid4()),
        "provider": "openai-compatible",
        "model": config["model"],
        "host": config["base_url"].split("//")[-1].split("/")[0],
        "endpoint_path": "/chat/completions",
        "temperature": 0,
        "response_format": "json_object",
        "created_at": started.isoformat(timespec="seconds"),
        "elapsed_ms": int((datetime.now(timezone.utc) - started).total_seconds() * 1000),
        "request_sha256": sha256_value(
            {"case_id": draft["case_id"], "steps": summary["step_count"]}
        ),
        "output_sha256": sha256_value(review),
        "status": "validated",
        "stage": "agent",
    }
    return {
        "status": "reviewed",
        "stage": "agent",
        "bundle_version": "0.3",
        "case": case,
        "case_id": draft["case_id"],
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": draft["input_sha256"],
        "hard_facts_sha256": draft["hard_facts_sha256"],
        "model_output_sha256": model_run["output_sha256"],
        "final_output_sha256": sha256_value(review),
        "edited": False,
        "question_edit_log": [],
        "hard_facts": draft["hard_facts"],
        "model_input": draft["model_input"],
        "model_output": json.loads(json.dumps(review, ensure_ascii=False)),
        "review": review,
        "model_run": model_run,
        "candidates": draft["candidates"],
        "critical_candidate_ids": draft["critical_candidate_ids"],
        "evidence": draft["evidence"],
        "source_refs": draft["source_refs"],
        "notice": draft["notice"],
        "plan": {"summary": summary, "trace": trace},
        "capabilities": capabilities,
        "explanation": explain_trace(trace),
    }


def apply_action_edits(bundle: dict[str, Any], edits: dict[str, str]) -> dict[str, Any]:
    if bundle.get("status") != "reviewed":
        raise CaseValidationError("只有已复核的结果单才能改写行动")
    draft = {
        "hard_facts": bundle["hard_facts"],
        "model_input": bundle["model_input"],
        "candidates": bundle["candidates"],
    }
    updated = validate_action_edits(edits, bundle["model_output"], draft)
    validate_model_output(updated, draft)
    log = list(bundle.get("question_edit_log") or [])
    before = {action["action_id"]: action["text"] for action in bundle["model_output"]["actions"]}
    for action_id, text in edits.items():
        log.append({"action_id": action_id, "before": before[action_id], "after": text.strip()})
    patched = json.loads(json.dumps(bundle, ensure_ascii=False))
    patched["review"] = updated
    patched["edited"] = True
    patched["question_edit_log"] = log
    patched["final_output_sha256"] = sha256_value(updated)
    return patched


def _resolve_confirm_id(bundle: dict[str, Any]) -> str:
    existing = bundle.get("review_id")
    if isinstance(existing, str) and existing:
        return existing
    return str(uuid.uuid4())


def confirm_bundle(
    case: dict[str, Any],
    bundle: dict[str, Any],
    store: ReviewStore | None = None,
) -> dict[str, Any]:
    draft = build_draft(case)
    if draft["input_sha256"] != bundle.get("input_sha256"):
        raise CaseValidationError("输入哈希不一致，案件内容在复核后被修改")
    if draft["hard_facts_sha256"] != bundle.get("hard_facts_sha256"):
        raise CaseValidationError("硬事实哈希不一致，核算基线在复核后被修改")
    run = bundle.get("model_run") or {}
    model_output = bundle.get("model_output")
    if not model_output:
        raise ModelOutputError("缺少模型原始输出，不能确认")
    if run.get("output_sha256") != sha256_value(model_output):
        raise ModelOutputError("模型输出哈希与调用记录不一致")
    final_review = bundle.get("review")
    validated = validate_model_output(final_review, draft)
    expected_final = sha256_value(validated)
    if bundle.get("final_output_sha256") not in (None, expected_final):
        raise ModelOutputError("确认版本哈希与内容不一致")

    plan_doc = None
    if bundle.get("stage") == "agent" or "plan" in bundle:
        plan_doc = bundle.get("plan")
        if not isinstance(plan_doc, dict) or not isinstance(plan_doc.get("trace"), list):
            raise CaseValidationError("agent bundle must carry plan.trace")
        try:
            validate_plan(plan_doc["trace"], bundle["review"], draft)
        except Exception as exc:  # noqa: BLE001
            raise CaseValidationError(f"plan validation failed: {exc}") from exc
        summary = plan_doc.get("summary")
        if not isinstance(summary, dict) or summary.get("output_sha256") != run["output_sha256"]:
            raise ModelOutputError("plan summary output_sha256 does not match review")
        registry = ToolRegistry(draft, case)
        for step in plan_doc["trace"]:
            if not isinstance(step, dict) or step.get("action") != "tool" or not step.get("ok"):
                continue
            replayed = registry.call(step["tool"], step["args"])
            if replayed["observation_sha256"] != step.get("observation_sha256"):
                raise CaseValidationError("plan observation_sha256 mismatch")

    record = {
        "review_id": _resolve_confirm_id(bundle),
        "case_id": draft["case_id"],
        "status": "confirmed",
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "version": __version__,
        "input_sha256": draft["input_sha256"],
        "hard_facts_sha256": draft["hard_facts_sha256"],
        "model_output_sha256": run["output_sha256"],
        "final_output_sha256": expected_final,
        "edited": bool(bundle.get("edited")),
        "edit_log": list(bundle.get("question_edit_log") or []),
        "model_run": run,
        "review": validated,
        "model_output": model_output,
        "hard_facts": draft["hard_facts"],
        "candidates": bundle.get("candidates") or draft["candidates"],
        "critical_candidate_ids": bundle.get("critical_candidate_ids")
        or draft["critical_candidate_ids"],
        "evidence": bundle.get("evidence") or draft["evidence"],
        "source_refs": draft["source_refs"],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if plan_doc is not None:
        record["stage"] = "agent"
        record["plan"] = plan_doc
        record["capabilities"] = bundle.get("capabilities", {})
        record["explanation"] = str(bundle.get("explanation", ""))
    store = store or ReviewStore()
    return store.save(record)


def export_record(record: dict[str, Any], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if fmt == "md":
        return render_markdown(record)
    raise CaseValidationError(f"未知导出格式：{fmt}")


__all__ = [
    "ModelConfigError",
    "ModelOutputError",
    "apply_action_edits",
    "canonical_digest",
    "confirm_bundle",
    "export_record",
    "load_case",
    "make_review_bundle",
    "review_case",
    "run_agent_review",
]
