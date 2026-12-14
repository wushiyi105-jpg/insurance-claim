"""核算闭环：事实草稿 → 模型复核 → 行动改写 → 确认保存 → 导出。"""

from __future__ import annotations

import copy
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
    base_request_sha256,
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
    planner_request_sha256,
    run_plan,
    validate_plan,
)
from insurance_claim.domain.render import render_markdown
from insurance_claim.domain.store import ReviewStore
from insurance_claim.domain.tools import TOOL_STEP_LIMIT

Runner = Callable[[dict[str, Any]], tuple[dict[str, Any], dict[str, Any]]]


def load_case(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise CaseValidationError("case root must be a JSON object")
    return data


def canonical_digest(case: dict[str, Any]) -> str:
    return sha256_value(case)


def _base_bundle(case: dict[str, Any]) -> dict[str, Any]:
    draft = build_draft(case)
    facts = draft["hard_facts"]
    return {
        "status": "facts_ready",
        "stage": "base",
        "bundle_version": "0.2",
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
        "model_input": draft["model_input"],
        "model_output": None,
        "review": None,
        "model_run": None,
        "model_status": model_status(),
        "notice": draft["notice"],
        "draft": draft,
    }


def make_review_bundle(case: dict[str, Any]) -> dict[str, Any]:
    return _base_bundle(case)


def _reviewed_base_bundle(
    case: dict[str, Any], review: dict[str, Any], run: dict[str, Any]
) -> dict[str, Any]:
    draft = build_draft(case)
    bundle = _base_bundle(case)
    bundle.update(
        {
            "status": "reviewed",
            "model_output_sha256": sha256_value(review),
            "final_output_sha256": sha256_value(review),
            "edited": False,
            "question_edit_log": [],
            "model_output": json.loads(json.dumps(review, ensure_ascii=False)),
            "review": review,
            "model_run": run,
            "model_input": draft["model_input"],
        }
    )
    return bundle


def review_case(case: dict[str, Any], runner: Runner | None = None) -> dict[str, Any]:
    draft = build_draft(case)
    runner = runner or run_model
    review, run = runner(draft)
    return _reviewed_base_bundle(case, review, run)


def build_capabilities(
    review: dict[str, Any], trace: list[dict[str, Any]], summary: dict[str, Any]
) -> dict[str, Any]:
    return {
        "judgement": {
            "where": "item_notes 覆盖全部项目且分档等于程序基线；gap_notes 覆盖全部缺口",
            "evidence": "items + gaps + critical_candidate_ids",
        },
        "explanation": {
            "where": "summary、item_notes.note、gap_notes.impact 用白话说明金额与资料后果",
            "evidence": "policy + totals + settlement + gap_detail",
        },
        "generation": {
            "where": (
                f"actions {len(review['actions'])} 条，owner 限本人/医院/经办机构，"
                "阻断缺口必须被覆盖"
            ),
            "evidence": "blocking_gap_ids + gap_notes + source_refs",
        },
        "planning": {
            "where": (
                f"tool-or-final，最多 {summary['step_limit']} 步，"
                f"final 前至少一次成功工具；本单 {summary['tool_calls']} 次成功工具"
            ),
            "evidence": "plan.trace + observation_sha256",
        },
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
    capabilities = build_capabilities(review, trace, summary)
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
        "request_sha256": planner_request_sha256(draft, case),
        "output_sha256": sha256_value(review),
        "status": "validated",
        "stage": "agent",
        "decisions": len(trace),
    }
    bundle = _base_bundle(case)
    bundle.update(
        {
            "status": "reviewed",
            "stage": "agent",
            "bundle_version": "0.3",
            "case": case,
            "model_output_sha256": model_run["output_sha256"],
            "final_output_sha256": sha256_value(review),
            "edited": False,
            "question_edit_log": [],
            "model_input": draft["model_input"],
            "model_output": json.loads(json.dumps(review, ensure_ascii=False)),
            "review": review,
            "model_run": model_run,
            "plan": {"summary": summary, "trace": trace},
            "capabilities": capabilities,
            "explanation": explain_trace(trace),
        }
    )
    return bundle


def apply_action_edits(bundle: dict[str, Any], edits: dict[str, str]) -> dict[str, Any]:
    if bundle.get("status") != "reviewed":
        raise CaseValidationError("只有已复核的结果单才能改写行动")
    draft = bundle.get("draft")
    if not isinstance(draft, dict):
        raise CaseValidationError("bundle 缺少可信 draft，不能改写行动")
    updated = validate_action_edits(edits, bundle["model_output"], draft)
    validate_model_output(updated, draft)
    log = list(bundle.get("question_edit_log") or [])
    before = {action["action_id"]: action["text"] for action in bundle["model_output"]["actions"]}
    for action_id, text in edits.items():
        log.append({"action_id": action_id, "before": before[action_id], "after": text.strip()})
    patched = copy.deepcopy(bundle)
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


def _validate_model_run(run: Any) -> dict[str, Any]:
    if not isinstance(run, dict):
        raise ModelOutputError("model_run 必须是对象")
    for field in ("run_id", "provider", "model", "request_sha256", "output_sha256", "status"):
        if not isinstance(run.get(field), str) or not run[field].strip():
            raise ModelOutputError(f"model_run.{field} 必须是非空字符串")
    if run["status"] != "validated":
        raise ModelOutputError("model_run.status 必须是 validated")
    return run


def _apply_edit_log(
    model_review: dict[str, Any], log: Any, draft: dict[str, Any]
) -> dict[str, Any]:
    if not isinstance(log, list):
        raise CaseValidationError("question_edit_log 必须是数组")
    reconstructed = copy.deepcopy(model_review)
    actions = {item["action_id"]: item for item in reconstructed["actions"]}
    for index, entry in enumerate(log):
        if not isinstance(entry, dict) or set(entry) != {"action_id", "before", "after"}:
            raise CaseValidationError(f"edit_log[{index}] 字段必须只有 action_id/before/after")
        action_id = entry["action_id"]
        if action_id not in actions:
            raise CaseValidationError(f"edit_log[{index}] 引用了未知行动 {action_id}")
        action = actions[action_id]
        if action["text"] != entry["before"]:
            raise CaseValidationError(f"edit_log[{index}] before 与模型原稿不一致")
        if not isinstance(entry["after"], str) or not entry["after"].strip():
            raise CaseValidationError(f"edit_log[{index}] after 必须是非空字符串")
        action["text"] = entry["after"]
    return validate_model_output(reconstructed, draft)


def confirm_bundle(
    case: dict[str, Any],
    bundle: dict[str, Any],
    store: ReviewStore | None = None,
) -> dict[str, Any]:
    if not isinstance(bundle, dict):
        raise CaseValidationError("bundle 必须是对象")
    draft = build_draft(case)
    if draft["input_sha256"] != bundle.get("input_sha256"):
        raise CaseValidationError("输入哈希不一致，案件内容在复核后被修改")
    if draft["hard_facts_sha256"] != bundle.get("hard_facts_sha256"):
        raise CaseValidationError("硬事实哈希不一致，核算基线在复核后被修改")
    if bundle.get("draft") != draft:
        raise CaseValidationError("bundle draft 与重建 draft 不一致")
    if bundle.get("artifact_kind") != ARTIFACT_KIND or bundle.get("model_task") != MODEL_TASK:
        raise CaseValidationError("artifact_kind 或 model_task 不一致")

    run = _validate_model_run(bundle.get("model_run"))
    model_output = bundle.get("model_output")
    if not isinstance(model_output, dict):
        raise ModelOutputError("缺少模型原始输出，不能确认")
    model_review = validate_model_output(model_output, draft)
    model_sha = sha256_value(model_review)
    if run["output_sha256"] != model_sha:
        raise ModelOutputError("模型输出哈希与调用记录不一致")
    if bundle.get("model_output_sha256") not in (None, model_sha):
        raise ModelOutputError("bundle.model_output_sha256 与模型输出不一致")

    stage = bundle.get("stage")
    version = bundle.get("bundle_version")
    if stage is None:
        stage = "agent" if "plan" in bundle else "base"
        version = "0.3" if stage == "agent" else "0.2"
    run_stage = run.get("stage")
    if stage == "base":
        if version != "0.2":
            raise CaseValidationError("base bundle bundle_version must be 0.2")
        if run_stage not in (None, "base"):
            raise CaseValidationError("base bundle must not carry agent model_run")
        for field in ("plan", "capabilities", "explanation"):
            if field in bundle:
                raise CaseValidationError(f"base bundle must not carry {field}")
        if run["request_sha256"] != base_request_sha256(draft, run["model"]):
            raise CaseValidationError("model_run.request_sha256 does not match base request")
        plan_doc = None
    elif stage == "agent":
        if version != "0.3":
            raise CaseValidationError("agent bundle bundle_version must be 0.3")
        if run_stage != "agent":
            raise CaseValidationError("agent bundle model_run.stage must be agent")
        plan_doc = bundle.get("plan")
        if not isinstance(plan_doc, dict) or not isinstance(plan_doc.get("trace"), list):
            raise CaseValidationError("agent bundle must carry plan.trace")
        try:
            validate_plan(plan_doc["trace"], model_review, draft, case)
        except Exception as exc:  # noqa: BLE001
            raise CaseValidationError(f"plan validation failed: {exc}") from exc
        expected_summary = plan_summary(plan_doc["trace"])
        expected_summary["output_sha256"] = model_sha
        if plan_doc.get("summary") != expected_summary:
            raise CaseValidationError("plan summary does not match the trusted trace")
        expected_capabilities = build_capabilities(
            model_review, plan_doc["trace"], expected_summary
        )
        if bundle.get("capabilities") != expected_capabilities:
            raise CaseValidationError("capabilities do not match the trusted trace")
        if bundle.get("explanation") != explain_trace(plan_doc["trace"]):
            raise CaseValidationError("explanation does not match the trusted trace")
        if run.get("decisions") != len(plan_doc["trace"]):
            raise CaseValidationError("model_run.decisions does not match trace length")
        if run["request_sha256"] != planner_request_sha256(draft, case):
            raise CaseValidationError("model_run.request_sha256 does not match planner request")
    else:
        raise CaseValidationError("bundle.stage must be base or agent")

    log = bundle.get("question_edit_log") or []
    edited = bool(bundle.get("edited"))
    if edited != bool(log):
        raise CaseValidationError("edited 与 question_edit_log 不一致")
    final_review = _apply_edit_log(model_review, log, draft) if log else model_review
    final_sha = sha256_value(final_review)
    if bundle.get("final_output_sha256") != final_sha:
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
        "model_output_sha256": model_sha,
        "final_output_sha256": final_sha,
        "edited": edited,
        "edit_log": list(log),
        "question_edit_log": list(log),
        "model_run": run,
        "model_output": model_review,
        "model_review": model_review,
        "review": final_review,
        "hard_facts": draft["hard_facts"],
        "candidates": draft["candidates"],
        "critical_candidate_ids": draft["critical_candidate_ids"],
        "evidence": draft["evidence"],
        "source_refs": draft["source_refs"],
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stage": stage,
    }
    if plan_doc is not None:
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
