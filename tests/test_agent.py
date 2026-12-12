"""Agent path: tools first, plan trace, confirm replay and pages."""

from __future__ import annotations

import copy

import pytest
from conftest import build_review
from fastapi.testclient import TestClient

from insurance_claim.domain.analysis import CaseValidationError, build_draft
from insurance_claim.domain.engine import confirm_bundle, run_agent_review
from insurance_claim.domain.plan import PlanError
from insurance_claim.iface.web import app as web_app


def _plan(review):
    return [
        {"action": "tool", "tool": "claim_profile", "args": {}, "reason": "先看整体核算"},
        {
            "action": "tool",
            "tool": "item_detail",
            "args": {"item_id": "I01"},
            "reason": "核对逐笔分档",
        },
        {
            "action": "tool",
            "tool": "gap_detail",
            "args": {"gap_id": "G01"},
            "reason": "核对阻断缺口",
        },
        {"action": "final", "output": review, "reason": "证据齐"},
    ]


def test_agent_review_runs_tools_first(sample_case, synthetic_model):
    review = build_review(build_draft(sample_case))
    server = synthetic_model("{}", queue=_plan(review))
    bundle = run_agent_review(sample_case)
    assert bundle["stage"] == "agent"
    assert bundle["plan"]["summary"]["step_count"] == 4
    assert bundle["plan"]["summary"]["tool_calls"] == 3
    assert len(server.requests) == 4
    assert bundle["plan"]["trace"][0]["observation_sha256"]
    assert bundle["plan"]["summary"]["output_sha256"] == bundle["model_run"]["output_sha256"]


def test_agent_review_rejects_final_before_tool(sample_case, synthetic_model):
    review = build_review(build_draft(sample_case))
    synthetic_model("{}", queue=[{"action": "final", "output": review, "reason": "直接给"}])
    with pytest.raises(PlanError):
        run_agent_review(sample_case)


def test_confirmed_agent_bundle_rechecks_plan(sample_case, synthetic_model, isolated_db):
    review = build_review(build_draft(sample_case))
    synthetic_model("{}", queue=_plan(review))
    bundle = run_agent_review(sample_case)
    record = confirm_bundle(sample_case, bundle)
    assert record["stage"] == "agent"

    tampered = copy.deepcopy(bundle)
    tampered["plan"]["trace"][0]["observation_sha256"] = "0" * 64
    with pytest.raises(CaseValidationError):
        confirm_bundle(sample_case, tampered)


def test_pages_render():
    client = TestClient(web_app)
    for path in ("/", "/app", "/records", "/assistant", "/settings/ai", "/help"):
        response = client.get(path)
        assert response.status_code == 200
        assert "医保核算" in response.text
    assert client.get("/healthz").json()["status"] == "ok"
