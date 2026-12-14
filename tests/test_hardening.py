"""Regression gates for replay binding, live settings and action-edit logs."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from insurance_claim.domain.ai_settings import (
    clear_key,
    effective_config,
    save_settings,
    settings_view,
)
from insurance_claim.domain.analysis import CaseValidationError, build_draft, sha256_value
from insurance_claim.domain.engine import (
    apply_action_edits,
    confirm_bundle,
    review_case,
    run_agent_review,
)
from insurance_claim.domain.model import ModelConfigError
from insurance_claim.domain.plan import PlanError
from tests.conftest import build_model_run, build_review

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "insurance-claim-case.json"


def _case() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def _base_bundle() -> dict[str, Any]:
    case = _case()
    draft = build_draft(case)
    review = build_review(draft)
    run = build_model_run(review, draft)
    return review_case(case, runner=lambda _: (review, run))


def _agent_plan(review: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"action": "tool", "tool": "claim_profile", "args": {}, "reason": "整体"},
        {"action": "tool", "tool": "item_detail", "args": {"item_id": "I01"}, "reason": "明细"},
        {"action": "final", "output": review, "reason": "定稿"},
    ]


def test_base_request_hash_tamper_rejected(isolated_db) -> None:
    case = _case()
    bundle = _base_bundle()
    bundle["model_run"]["request_sha256"] = "0" * 64
    with pytest.raises(CaseValidationError, match="request_sha256"):
        confirm_bundle(case, bundle)


def test_agent_stage_downgrade_rejected(sample_case, synthetic_model, isolated_db) -> None:
    review = build_review(build_draft(sample_case))
    synthetic_model("{}", queue=_agent_plan(review))
    bundle = run_agent_review(sample_case)
    bundle["stage"] = "base"
    bundle["bundle_version"] = "0.2"
    with pytest.raises(CaseValidationError, match="agent model_run"):
        confirm_bundle(sample_case, bundle)


def test_agent_trace_body_tamper_rejected(sample_case, synthetic_model, isolated_db) -> None:
    review = build_review(build_draft(sample_case))
    synthetic_model("{}", queue=_agent_plan(review))
    bundle = run_agent_review(sample_case)
    changed = copy.deepcopy(bundle)
    step = changed["plan"]["trace"][0]
    step["observation"]["case_id"] = "X"
    step["observation_sha256"] = sha256_value(step["observation"])
    with pytest.raises(CaseValidationError, match="observation body"):
        confirm_bundle(sample_case, changed)


def test_agent_trace_final_other_output_rejected(sample_case, synthetic_model, isolated_db) -> None:
    review = build_review(build_draft(sample_case))
    synthetic_model("{}", queue=_agent_plan(review))
    bundle = run_agent_review(sample_case)
    changed = copy.deepcopy(bundle)
    changed["plan"]["trace"][-1]["output"]["summary"] += "另一份不同结论。"
    with pytest.raises(CaseValidationError, match="final output"):
        confirm_bundle(sample_case, changed)


def test_edit_log_before_tamper_rejected(sample_case) -> None:
    case = sample_case
    bundle = review_case(
        case,
        runner=lambda d: (build_review(d), build_model_run(build_review(d), d)),
    )
    edited = apply_action_edits(bundle, {"A1": "补交出院记录原件，并请医院在复印件上盖章确认。"})
    edited["question_edit_log"][0]["before"] = "伪造的前值"
    with pytest.raises(CaseValidationError, match="before"):
        confirm_bundle(case, edited)


def test_live_config_env_overrides_saved_and_clear(isolated_db, monkeypatch) -> None:
    save_settings("https://app.example/v1", "app-model", "app-key")
    monkeypatch.setenv("LLM_MODEL", "env-model")
    config = effective_config()
    assert config["model"] == "env-model"
    assert config["base_url"] == "https://app.example/v1"
    view = settings_view()
    assert view["saved_model"] == "app-model"
    assert view["effective_model"] == "env-model"
    assert view["effective_source"] == "mixed"
    assert "LLM_MODEL" in view["env_fields"]
    monkeypatch.delenv("LLM_MODEL")
    clear_key()
    with pytest.raises(ModelConfigError, match="LLM_API_KEY"):
        effective_config()
    assert settings_view()["has_key"] is False
    assert settings_view()["saved_model"] == "app-model"


def test_agent_edit_replays_original_and_logs(sample_case, synthetic_model, isolated_db) -> None:
    review = build_review(build_draft(sample_case))
    synthetic_model("{}", queue=_agent_plan(review))
    bundle = run_agent_review(sample_case)
    edited = apply_action_edits(bundle, {"A1": "补交出院记录原件，并请医院在复印件上盖章确认。"})
    record = confirm_bundle(sample_case, edited)
    assert record["edited"] is True
    assert record["question_edit_log"][0]["before"] == review["actions"][0]["text"]
    assert record["final_output_sha256"] != record["model_output_sha256"]


def test_agent_final_before_tool_rejected(sample_case, synthetic_model) -> None:
    review = build_review(build_draft(sample_case))
    synthetic_model("{}", queue=[{"action": "final", "output": review, "reason": "直接"}])
    with pytest.raises(PlanError):
        run_agent_review(sample_case)
