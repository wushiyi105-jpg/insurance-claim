"""输入契约与确定性核算测试。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from insurance_claim.domain.analysis import (
    CaseValidationError,
    build_candidates,
    build_draft,
    sha256_value,
    validate_case,
)
from insurance_claim.iface.cli import app
from insurance_claim.iface.web import app as web_app

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "insurance-claim-case.json"
runner = CliRunner()


def sample() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def clean_case() -> dict[str, Any]:
    """把所有必需资料补齐、目录依据补全的可提交样例。"""
    case = sample()
    for doc in case["documents"]:
        doc["present"] = True
    items = {item["item_id"]: item for item in case["items"]}
    items["I08"]["catalog_code"] = "B004"
    items["I11"]["catalog_status"] = "在目录"
    items["I11"]["catalog_code"] = "B005"
    return case


def test_sample_is_synthetic_and_complete() -> None:
    case = sample()
    assert case["case_id"] == "insurance-claim-synthetic-001"
    assert case["synthetic"] is True
    assert len(case["items"]) == 14
    assert len(case["documents"]) == 7
    assert len(case["sources"]) == 2


def test_draft_is_facts_ready() -> None:
    draft = build_draft(sample())
    assert draft["status"] == "facts_ready"
    assert draft["artifact_kind"] == "逐笔报销说明单"
    assert len(draft["input_sha256"]) == 64
    assert len(draft["hard_facts_sha256"]) == 64


def test_totals_match_expected() -> None:
    totals = build_draft(sample())["hard_facts"]["totals"]
    assert totals["gross_total"] == 48360.0
    assert totals["invoice_total"] == 48360.0
    assert totals["totals_match"] is True
    assert totals["includable_base"] == 32180.0
    assert totals["class_b_self_pay"] == 1320.0
    assert totals["self_pay_total"] == 11600.0
    assert totals["pending_total"] == 3260.0
    assert totals["class_totals"] == {
        "甲类": 20300.0,
        "乙类": 13200.0,
        "丙类": 11600.0,
        "待确认": 3260.0,
    }
    assert sum(totals["class_totals"].values()) == totals["gross_total"]


def test_settlement_matches_expected() -> None:
    settlement = build_draft(sample())["hard_facts"]["settlement"]
    assert settlement["deductible_applicable"] == 1200.0
    assert settlement["deductible_already_paid"] == 0.0
    assert settlement["deductible_this_claim"] == 1200.0
    assert settlement["policy_scope_amount"] == 30980.0
    assert settlement["ratio_percent"] == 85.0
    assert settlement["calculated_reimbursement"] == 26333.0
    assert settlement["reimbursement"] == 26333.0
    assert settlement["coinsurance_self_pay"] == 4647.0
    assert settlement["patient_share"] == 22027.0
    assert settlement["cap_limited"] is False


def test_breakdown_closes() -> None:
    facts = build_draft(sample())["hard_facts"]
    total = sum(entry["amount"] for entry in facts["breakdown"])
    assert round(total, 2) == facts["settlement"]["patient_share"]


def test_bands_per_item() -> None:
    rows = {row["item_id"]: row for row in build_draft(sample())["hard_facts"]["items"]}
    assert rows["I01"]["band"] == "full"
    assert rows["I06"]["band"] == "partial"
    assert rows["I06"]["self_pay_amount"] == 360.0
    assert rows["I06"]["includable_amount"] == 3240.0
    assert rows["I09"]["band"] == "self_pay"
    assert rows["I11"]["band"] == "pending"
    assert rows["I12"]["band"] == "self_pay"
    assert rows["I11"]["includable_amount"] == 0.0


def test_gaps_detected() -> None:
    facts = build_draft(sample())["hard_facts"]
    assert [gap["gap_id"] for gap in facts["gaps"]] == ["G01", "G02", "G03", "G04"]
    assert facts["blocking_gap_ids"] == ["G01", "G02", "G03"]
    assert facts["counts"]["gaps_blocking"] == 3
    assert [gap["type"] for gap in facts["gaps"]] == [
        "document",
        "document",
        "catalog_pending",
        "catalog_code",
    ]
    assert facts["claim_status"] == "待补件"


def test_checks_fail_as_expected() -> None:
    facts = build_draft(sample())["hard_facts"]
    failed = [check["check_id"] for check in facts["checks"] if check["status"] == "fail"]
    assert failed == ["K7", "K8"]
    assert len(facts["checks"]) == 8


def test_candidates_and_critical() -> None:
    draft = build_draft(sample())
    assert len(draft["candidates"]) == 18
    assert len(draft["critical_candidate_ids"]) == 9
    items = [entry for entry in draft["candidates"] if entry["kind"] == "item"]
    gaps = [entry for entry in draft["candidates"] if entry["kind"] == "gap"]
    assert len(items) == 14
    assert len(gaps) == 4
    assert all(entry["allowed_evidence_ids"] for entry in draft["candidates"])


def test_evidence_covers_case_items_gaps_sources() -> None:
    draft = build_draft(sample())
    kinds = [entry["kind"] for entry in draft["evidence"]]
    assert kinds.count("case") == 1
    assert kinds.count("item") == 14
    assert kinds.count("gap") == 4
    assert kinds.count("source") == 2
    assert len({entry["evidence_id"] for entry in draft["evidence"]}) == 21


def test_digest_is_stable() -> None:
    assert sha256_value(validate_case(sample())) == sha256_value(validate_case(sample()))
    assert build_draft(sample())["input_sha256"] == build_draft(sample())["input_sha256"]


def test_missing_sources_rejected() -> None:
    case = sample()
    case["sources"] = []
    with pytest.raises(CaseValidationError, match="sources"):
        build_draft(case)


def test_unknown_category_rejected() -> None:
    case = sample()
    case["items"][0]["category"] = "甲"
    with pytest.raises(CaseValidationError, match="category"):
        build_draft(case)


def test_duplicate_item_rejected() -> None:
    case = sample()
    case["items"][1]["item_id"] = "I01"
    with pytest.raises(CaseValidationError, match="重复"):
        build_draft(case)


def test_hospital_level_must_exist_in_policy() -> None:
    case = sample()
    case["claim"]["hospital_level"] = "特级"
    with pytest.raises(CaseValidationError, match="医院级别"):
        build_draft(case)


def test_negative_amount_rejected() -> None:
    case = sample()
    case["items"][0]["amount"] = -1
    with pytest.raises(CaseValidationError, match="不能为负"):
        build_draft(case)


def test_invoice_mismatch_creates_blocking_gap() -> None:
    case = sample()
    case["claim"]["invoice_total"] = 48000.0
    facts = build_draft(case)["hard_facts"]
    totals_gap = [gap for gap in facts["gaps"] if gap["type"] == "totals"]
    assert totals_gap and totals_gap[0]["severity"] == "blocking"
    assert totals_gap[0]["impact_amount"] == 360.0
    assert facts["claim_status"] == "待补件"


def test_deductible_unmet_scenario() -> None:
    case = sample()
    case["policy"]["deductible_by_level"]["三级"] = 40000.0
    facts = build_draft(case)["hard_facts"]
    assert facts["settlement"]["deductible_unmet"] is True
    assert facts["settlement"]["policy_scope_amount"] == 0.0
    assert facts["settlement"]["reimbursement"] == 0.0
    assert facts["settlement"]["deductible_charged"] == 32180.0
    assert facts["settlement"]["patient_share"] == 48360.0


def test_deductible_unmet_status_without_gaps() -> None:
    case = clean_case()
    case["policy"]["deductible_by_level"]["三级"] = 40000.0
    facts = build_draft(case)["hard_facts"]
    assert facts["blocking_gap_ids"] == []
    assert facts["claim_status"] == "未达起付线"


def test_clean_case_is_submittable() -> None:
    facts = build_draft(clean_case())["hard_facts"]
    assert facts["gaps"] == []
    assert facts["claim_status"] == "可提交"
    assert facts["settlement"]["reimbursement"] == 28826.9


def test_deductible_already_paid_offsets() -> None:
    case = sample()
    case["claim"]["ytd_deductible_paid"]["三级"] = 1200.0
    settlement = build_draft(case)["hard_facts"]["settlement"]
    assert settlement["deductible_this_claim"] == 0.0
    assert settlement["policy_scope_amount"] == 32180.0
    assert settlement["reimbursement"] == 27353.0


def test_cap_limits_reimbursement() -> None:
    case = sample()
    case["claim"]["ytd_reimbursed"] = 299000.0
    settlement = build_draft(case)["hard_facts"]["settlement"]
    assert settlement["cap_remaining"] == 1000.0
    assert settlement["cap_limited"] is True
    assert settlement["reimbursement"] == 1000.0
    assert settlement["cap_excess"] == 25333.0
    assert settlement["patient_share"] == 47360.0


def test_candidates_include_every_item_and_gap() -> None:
    draft = build_draft(sample())
    ids = {entry.get("item_id") or entry.get("gap_id") for entry in draft["candidates"]}
    assert "I14" in ids
    assert "G04" in ids
    assert build_candidates(draft["hard_facts"])[0]["kind"] == "item"


def test_cli_intake_writes_facts(tmp_path: Path) -> None:
    out = tmp_path / "facts.json"
    result = runner.invoke(app, ["intake", "--input", str(SAMPLE_PATH), "--out", str(out)])
    assert result.exit_code == 0, result.output
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "facts_ready"
    assert payload["hard_fact_summary"]["claim_status"] == "待补件"


def test_cli_intake_rejects_bad_case(tmp_path: Path) -> None:
    broken = sample()
    broken["items"] = []
    source = tmp_path / "broken.json"
    source.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    result = runner.invoke(
        app, ["intake", "--input", str(source), "--out", str(tmp_path / "o.json")]
    )
    assert result.exit_code == 2
    assert "输入无效" in result.output


def test_cli_doctor(isolated_db) -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "sample=ok" in result.output
    assert "model=unconfigured" in result.output


def test_web_intake_returns_facts() -> None:
    client = TestClient(web_app)
    response = client.post("/api/intake", json=sample())
    assert response.status_code == 200
    assert response.json()["status"] == "facts_ready"


def test_web_intake_rejects_invalid() -> None:
    client = TestClient(web_app)
    case = sample()
    case["items"] = []
    response = client.post("/api/intake", json=case)
    assert response.status_code == 422


def test_web_sample_and_health() -> None:
    client = TestClient(web_app)
    assert client.get("/healthz").json()["status"] == "ok"
    payload = client.get("/api/sample").json()
    assert payload["synthetic"] is True
