"""模型输出门禁与运行时调用测试。"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from insurance_claim.domain.analysis import build_draft, sha256_value
from insurance_claim.domain.model import (
    ModelCallError,
    ModelConfigError,
    ModelOutputError,
    model_config,
    model_status,
    run_model,
    validate_model_output,
)
from tests.conftest import build_review


def make_broken(draft: dict[str, Any], mutate) -> dict[str, Any]:
    review = copy.deepcopy(build_review(draft))
    mutate(review)
    return review


def test_valid_review_passes(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    assert set(review) == {"summary", "item_notes", "gap_notes", "actions"}
    assert validate_model_output(review, draft) == review


def test_extra_top_level_key(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review.update(verdict="可报"))
    with pytest.raises(ModelOutputError, match="键必须只有"):
        validate_model_output(broken, draft)


def test_summary_too_short(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review.update(summary="可以报销"))
    with pytest.raises(ModelOutputError, match="长度必须为"):
        validate_model_output(broken, draft)


def test_summary_with_promise_word(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(
        draft, lambda review: review.update(summary=review["summary"] + "这笔一定能报。")
    )
    with pytest.raises(ModelOutputError, match="不能出现"):
        validate_model_output(broken, draft)


def test_item_notes_count_mismatch(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["item_notes"].pop())
    with pytest.raises(ModelOutputError, match="应为 14 条"):
        validate_model_output(broken, draft)


def test_item_notes_unknown_item(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["item_notes"][0].update(item_id="I99"))
    with pytest.raises(ModelOutputError, match="不存在的项目"):
        validate_model_output(broken, draft)


def test_item_notes_duplicate(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["item_notes"][1]["item_id"] = review["item_notes"][0]["item_id"]

    with pytest.raises(ModelOutputError, match="重复说明"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_band_must_equal_baseline(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        index = [entry["item_id"] for entry in review["item_notes"]].index("I09")
        review["item_notes"][index]["band"] = "partial"

    with pytest.raises(ModelOutputError, match="必须等于程序基线"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_item_note_too_short(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["item_notes"][0].update(note="全额计入"))
    with pytest.raises(ModelOutputError, match="长度必须为 20-120"):
        validate_model_output(broken, draft)


def test_gap_notes_count_mismatch(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["gap_notes"].pop())
    with pytest.raises(ModelOutputError, match="应为 4 条"):
        validate_model_output(broken, draft)


def test_gap_notes_unknown_gap(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["gap_notes"][0].update(gap_id="G09"))
    with pytest.raises(ModelOutputError, match="不存在的缺口"):
        validate_model_output(broken, draft)


def test_gap_impact_too_short(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["gap_notes"][0].update(impact="影响很大"))
    with pytest.raises(ModelOutputError, match="长度必须为 20-140"):
        validate_model_output(broken, draft)


def test_gap_fix_too_short(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["gap_notes"][0].update(how_to_fix="补件"))
    with pytest.raises(ModelOutputError, match="长度必须为 10-80"):
        validate_model_output(broken, draft)


def test_actions_too_few(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review.update(actions=review["actions"][:2]))
    with pytest.raises(ModelOutputError, match="3-8 条"):
        validate_model_output(broken, draft)


def test_actions_too_many(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        for offset in range(1, 6):
            extra = copy.deepcopy(review["actions"][0])
            extra["action_id"] = f"A9{offset}"
            extra["priority"] = len(review["actions"]) + offset
            review["actions"].append(extra)

    with pytest.raises(ModelOutputError, match="3-8 条"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_priority_must_be_contiguous(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["actions"][1].update(priority=1))
    with pytest.raises(ModelOutputError, match="priority"):
        validate_model_output(broken, draft)


def test_owner_outside_whitelist(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["actions"][0].update(owner="保险公司"))
    with pytest.raises(ModelOutputError, match="owner"):
        validate_model_output(broken, draft)


def test_related_id_unknown(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)
    broken = make_broken(draft, lambda review: review["actions"][0].update(related_ids=["X99"]))
    with pytest.raises(ModelOutputError, match="未知编号"):
        validate_model_output(broken, draft)


def test_blocking_gap_must_be_covered(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        for index, action in enumerate(review["actions"], start=1):
            action["related_ids"] = [f"I0{index}"]

    with pytest.raises(ModelOutputError, match="阻断级缺口未被任何行动覆盖"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_fabricated_number_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["item_notes"][0]["note"] = "这项费用大约 99.99 元，需要逐笔核对。" + "请对照发票。"

    with pytest.raises(ModelOutputError, match="不存在的数字"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_extra_fee_word_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["gap_notes"][0]["how_to_fix"] = "无需补件，直接提交即可通过。"

    with pytest.raises(ModelOutputError, match="不能出现"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_falsify_catalog_word_rejected(sample_case: dict[str, Any]) -> None:
    draft = build_draft(sample_case)

    def mutate(review: dict[str, Any]) -> None:
        review["gap_notes"][0]["how_to_fix"] = "请医院把该项目改编码，改成甲类后重新提交。"

    with pytest.raises(ModelOutputError, match="不能出现"):
        validate_model_output(make_broken(draft, mutate), draft)


def test_model_config_missing(isolated_db) -> None:
    with pytest.raises(ModelConfigError, match="未配置"):
        model_config()
    status = model_status()
    assert status["configured"] is False
    assert status["model"] is None


def test_model_config_invalid_timeout(isolated_db, monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("LLM_MODEL", "synthetic")
    monkeypatch.setenv("LLM_API_KEY", "synthetic")
    monkeypatch.setenv("LLM_TIMEOUT", "abc")
    with pytest.raises(ModelConfigError, match="LLM_TIMEOUT"):
        model_config()


def test_model_status_configured(sample_case: dict[str, Any], synthetic_model) -> None:
    synthetic_model("{}")
    status = model_status()
    assert status["configured"] is True
    assert status["model"] == "synthetic-insurance"
    assert status["host"] == "127.0.0.1"


def test_run_model_success(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    server = synthetic_model(json.dumps(review, ensure_ascii=False))
    result, run = run_model(draft)
    assert result == review
    assert run["status"] == "validated"
    assert run["output_sha256"] == sha256_value(review)
    assert server.requests
    payload = server.requests[0]
    assert run["request_sha256"] == sha256_value(payload["messages"])
    assert payload["temperature"] == 0
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["messages"][0]["role"] == "system"
    assert "不得改动任何金额" in payload["messages"][0]["content"]


def test_run_model_http_error(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    synthetic_model("{}", status=500)
    with pytest.raises(ModelCallError, match="HTTP"):
        run_model(draft)


def test_run_model_bad_envelope(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    synthetic_model("{}", envelope=False)
    with pytest.raises(ModelCallError, match="外壳"):
        run_model(draft)


def test_run_model_non_json(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    synthetic_model("这不是 JSON，只是借口。")
    with pytest.raises(ModelOutputError, match="不是合法 JSON"):
        run_model(draft)


def test_run_model_invalid_output(sample_case: dict[str, Any], synthetic_model) -> None:
    draft = build_draft(sample_case)
    review = build_review(draft)
    review["item_notes"][0]["band"] = "pending"
    synthetic_model(json.dumps(review, ensure_ascii=False))
    with pytest.raises(ModelOutputError, match="必须等于程序基线"):
        run_model(draft)
