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
    model_status,
    run_model,
    validate_action_edits,
    validate_model_output,
)
from insurance_claim.domain.render import render_markdown
from insurance_claim.domain.store import ReviewStore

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
]
