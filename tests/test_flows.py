"""全链路：复核、改写、确认、导出与 Web 工作台。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from insurance_claim.domain.analysis import CaseValidationError, build_draft, sha256_value
from insurance_claim.domain.engine import (
    apply_action_edits,
    confirm_bundle,
    export_record,
    make_review_bundle,
    review_case,
)
from insurance_claim.domain.model import ModelOutputError
from insurance_claim.domain.store import ReviewStore
from insurance_claim.iface.web import app as web_app
from tests.conftest import build_model_run, build_review

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "insurance-claim-case.json"


def review_with_runner(case: dict[str, Any]) -> dict[str, Any]:
    def runner(draft: dict[str, Any]):
        review = build_review(draft)
        return review, build_model_run(review, draft)

    return review_case(case, runner=runner)


def test_make_review_bundle_is_facts_ready() -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = make_review_bundle(case)
    assert bundle["status"] == "facts_ready"
    assert bundle["hard_fact_summary"]["claim_status"] == "待补件"
    assert bundle["hard_fact_summary"]["blocking_gap_ids"] == ["G01", "G02", "G03"]
    assert bundle["model_status"]["configured"] is False


def test_review_case_records_digests() -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    assert bundle["status"] == "reviewed"
    assert bundle["model_run"]["status"] == "validated"
    assert bundle["model_output_sha256"] == sha256_value(bundle["model_output"])
    assert bundle["final_output_sha256"] == bundle["model_output_sha256"]
    assert bundle["edited"] is False
    draft = build_draft(case)
    assert bundle["input_sha256"] == draft["input_sha256"]
    assert bundle["hard_facts_sha256"] == draft["hard_facts_sha256"]


def test_review_case_with_synthetic_http(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    server = synthetic_model(json.dumps(review, ensure_ascii=False))
    bundle = review_case(sample_case)
    assert bundle["status"] == "reviewed"
    assert bundle["review"] == review
    assert len(server.requests) == 1


def test_apply_edits_keeps_model_digest(sample_case: dict[str, Any]) -> None:
    bundle = review_with_runner(sample_case)
    edited = apply_action_edits(
        bundle, {"A1": "补交出院记录原件，并请医院在复印件上盖章确认。"}
    )
    assert edited["edited"] is True
    assert edited["model_output_sha256"] == bundle["model_output_sha256"]
    assert edited["final_output_sha256"] != edited["model_output_sha256"]
    assert edited["question_edit_log"][0]["action_id"] == "A1"
    assert edited["review"]["actions"][0]["text"] == (
        "补交出院记录原件，并请医院在复印件上盖章确认。"
    )


def test_edit_banned_phrase_rejected(sample_case: dict[str, Any]) -> None:
    bundle = review_with_runner(sample_case)
    with pytest.raises(ModelOutputError, match="不能出现"):
        apply_action_edits(bundle, {"A1": "无需补件，资料已经齐全可以直接提交。"})


def test_edit_unknown_action_rejected(sample_case: dict[str, Any]) -> None:
    bundle = review_with_runner(sample_case)
    with pytest.raises(CaseValidationError, match="未知的行动编号"):
        apply_action_edits(bundle, {"A9": "补交材料后重新核对。"})


def test_confirm_saves_and_reads(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    record = confirm_bundle(case, bundle)
    assert record["status"] == "confirmed"
    assert record["final_output_sha256"] == bundle["final_output_sha256"]
    store = ReviewStore()
    assert store.count() == 1
    assert store.get(record["review_id"])["review_id"] == record["review_id"]
    assert store.find(case["case_id"], bundle["input_sha256"]) is not None


def test_confirm_is_idempotent(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    first = confirm_bundle(case, bundle)
    second = confirm_bundle(case, bundle)
    assert first["review_id"] == second["review_id"]
    assert ReviewStore().count() == 1


def test_confirm_detects_case_change(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    changed = copy.deepcopy(case)
    changed["claim"]["invoice_total"] = 48000.0
    with pytest.raises(CaseValidationError, match="哈希不一致"):
        confirm_bundle(changed, bundle)


def test_confirm_detects_model_hash_tamper(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    bundle["model_run"]["output_sha256"] = "0" * 64
    with pytest.raises(ModelOutputError, match="模型输出哈希"):
        confirm_bundle(case, bundle)


def test_confirm_detects_final_hash_tamper(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    bundle["final_output_sha256"] = "1" * 64
    with pytest.raises(ModelOutputError, match="确认版本哈希"):
        confirm_bundle(case, bundle)


def test_confirm_rejects_unvalidated_edit(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    bundle["model_output"]["actions"][0]["text"] = "无需补件，直接提交。"
    with pytest.raises(ModelOutputError, match="长度必须为|不能出现"):
        confirm_bundle(case, bundle)


def test_export_markdown_sections(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    record = confirm_bundle(case, bundle)
    text = export_record(record, "md")
    for heading in (
        "逐笔报销说明单",
        "一、结论摘要",
        "四、逐笔明细",
        "六、个人负担拆分",
        "七、待遇条件核对",
        "八、资料与目录缺口",
        "十一、待办行动清单",
        "十四、边界",
    ):
        assert heading in text
    assert "22,027.00" in text
    assert "26,333.00" in text
    assert "待办行动清单（已人工改写）" not in text


def test_export_markdown_marks_edits(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    edited = apply_action_edits(bundle, {"A2": "补交转诊备案单，并确认备案医院与本次一致。"})
    record = confirm_bundle(case, edited)
    text = export_record(record, "md")
    assert "待办行动清单（已人工改写）" in text
    assert "改写记录" in text


def test_export_json_roundtrip(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    record = confirm_bundle(case, bundle)
    payload = json.loads(export_record(record, "json"))
    assert payload["review_id"] == record["review_id"]
    assert payload["hard_facts"]["settlement"]["reimbursement"] == 26333.0


def test_export_unknown_format(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    bundle = review_with_runner(case)
    record = confirm_bundle(case, bundle)
    with pytest.raises(CaseValidationError, match="未知导出格式"):
        export_record(record, "pdf")


def test_web_review_requires_model(isolated_db) -> None:
    case = json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))
    client = TestClient(web_app)
    response = client.post("/api/review", json={"case": case})
    assert response.status_code == 503
    assert "未配置" in response.json()["detail"]


def test_web_review_rejects_invalid_output(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    review["item_notes"][0]["band"] = "pending"
    synthetic_model(json.dumps(review, ensure_ascii=False))
    client = TestClient(web_app)
    response = client.post("/api/review", json={"case": sample_case})
    assert response.status_code == 422
    assert "必须等于程序基线" in response.json()["detail"]


def test_web_full_flow(sample_case: dict[str, Any], synthetic_model, isolated_db) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    synthetic_model(json.dumps(review, ensure_ascii=False))
    client = TestClient(web_app)

    reviewed = client.post("/api/review", json={"case": sample_case})
    assert reviewed.status_code == 200
    bundle = reviewed.json()
    assert bundle["status"] == "reviewed"

    confirmed = client.post(
        "/api/confirm",
        json={
            "case": sample_case,
            "bundle": bundle,
            "edits": {"A2": "补交转诊备案单并核对备案医院。"},
        },
    )
    assert confirmed.status_code == 200
    record = confirmed.json()
    assert record["edited"] is True

    detail = client.get(f"/api/reviews/{record['review_id']}")
    assert detail.status_code == 200
    assert detail.json()["final_output_sha256"] == record["final_output_sha256"]

    exported_json = client.get("/export.json", params={"review_id": record["review_id"]})
    assert exported_json.status_code == 200
    assert json.loads(exported_json.text)["case_id"] == sample_case["case_id"]

    exported_md = client.get("/export.md", params={"review_id": record["review_id"]})
    assert exported_md.status_code == 200
    assert "逐笔报销说明单" in exported_md.text

    missing = client.get("/api/reviews/not-a-real-id")
    assert missing.status_code == 404


def test_web_confirm_rejects_bad_bundle(sample_case: dict[str, Any], isolated_db) -> None:
    client = TestClient(web_app)
    response = client.post("/api/confirm", json={"case": sample_case, "bundle": {"status": "x"}})
    assert response.status_code == 422


def test_web_index_contains_workbench() -> None:
    client = TestClient(web_app)
    page = client.get("/app")
    assert page.status_code == 200
    assert "医保核算" in page.text
    assert "载入合成案件" in page.text


def test_synthetic_evidence(sample_case: dict[str, Any], synthetic_model, isolated_db) -> None:
    target = os.getenv("INSURANCE_CLAIM_SYNTHETIC_EVIDENCE")
    if not target:
        pytest.skip("未设置合成证据输出路径")
    draft = build_draft(sample_case)
    review = build_review(draft)
    server = synthetic_model(json.dumps(review, ensure_ascii=False))
    bundle = review_case(sample_case)
    record = confirm_bundle(sample_case, bundle)
    evidence = {
        "case_id": sample_case["case_id"],
        "input_sha256": record["input_sha256"],
        "hard_facts_sha256": record["hard_facts_sha256"],
        "model_output_sha256": record["model_output_sha256"],
        "final_output_sha256": record["final_output_sha256"],
        "model_run_status": record["model_run"]["status"],
        "transport": "synthetic-http-local",
        "http_requests": len(server.requests),
        "claim_status": record["hard_facts"]["claim_status"],
        "items_total": record["hard_facts"]["counts"]["items_total"],
        "gaps_total": record["hard_facts"]["counts"]["gaps_total"],
        "reimbursement": record["hard_facts"]["settlement"]["reimbursement"],
        "patient_share": record["hard_facts"]["settlement"]["patient_share"],
        "actions_total": len(record["review"]["actions"]),
        "edited": record["edited"],
    }
    Path(target).write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    assert evidence["http_requests"] == 1
    assert evidence["model_output_sha256"] == sha256_value(review)

