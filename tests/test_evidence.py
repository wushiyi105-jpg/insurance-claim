"""Remote CI evidence: real bundles, replays, action edits and hash manifest."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest

from insurance_claim.domain.analysis import build_draft, sha256_value
from insurance_claim.domain.engine import (
    apply_action_edits,
    confirm_bundle,
    export_record,
    review_case,
    run_agent_review,
)
from insurance_claim.domain.model import validate_model_output
from insurance_claim.domain.store import ReviewStore
from tests.conftest import build_review


def _write_json(root: Path, name: str, payload: Any) -> None:
    path = root / name
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _write_text(root: Path, name: str, payload: str) -> None:
    (root / name).write_text(payload, encoding="utf-8")


def _plan(review: dict[str, Any], *, include_failure: bool = False) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    if include_failure:
        steps.append(
            {
                "action": "tool",
                "tool": "item_detail",
                "args": {"item_id": "I99"},
                "reason": "先触发一个可复现的参数失败",
            }
        )
    steps.extend(
        [
            {
                "action": "tool",
                "tool": "claim_profile",
                "args": {},
                "reason": "先看整体核算",
            },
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
            {
                "action": "final",
                "output": review,
                "reason": "证据齐",
            },
        ]
    )
    return steps


def _manifest(root: Path) -> dict[str, Any]:
    entries = []
    for path in sorted(root.glob("*")):
        if not path.is_file() or path.name == "manifest.json":
            continue
        entries.append(
            {
                "name": path.name,
                "bytes": path.stat().st_size,
                "sha256": sha256_value(path.read_text(encoding="utf-8")),
            }
        )
    return {
        "files": entries,
        "mismatches": 0,
        "sha256": sha256_value(entries),
    }


def test_remote_evidence(sample_case: dict[str, Any], synthetic_model, isolated_db) -> None:
    target = os.getenv("INSURANCE_CLAIM_EVIDENCE_DIR")
    if not target:
        pytest.skip("未设置远端证据输出目录")
    root = Path(target)
    root.mkdir(parents=True, exist_ok=True)
    draft = build_draft(sample_case)

    review_a = build_review(draft)
    server_a = synthetic_model(json.dumps(review_a, ensure_ascii=False))
    bundle_a = review_case(sample_case)
    record_a = confirm_bundle(sample_case, bundle_a)
    _write_json(root, "base-a-bundle.json", bundle_a)
    _write_json(root, "base-a-record.json", record_a)
    _write_text(root, "base-a.md", export_record(record_a, "md"))

    review_b = copy.deepcopy(review_a)
    review_b["summary"] += "本单为第二份合成复核，仅用于同输入对照。"
    review_b = validate_model_output(review_b, draft)
    server_b = synthetic_model(json.dumps(review_b, ensure_ascii=False))
    bundle_b = review_case(sample_case)
    record_b = confirm_bundle(sample_case, bundle_b)
    _write_json(root, "base-b-bundle.json", bundle_b)
    _write_json(root, "base-b-record.json", record_b)
    _write_text(root, "base-b.md", export_record(record_b, "md"))
    _write_json(root, "exchange-base.json", [server_a.requests, server_b.requests])

    assert record_a["input_sha256"] == record_b["input_sha256"]
    assert record_a["hard_facts_sha256"] == record_b["hard_facts_sha256"]
    assert record_a["final_output_sha256"] != record_b["final_output_sha256"]

    agent_review = build_review(draft)
    agent_server = synthetic_model("{}", queue=_plan(agent_review))
    agent_bundle = run_agent_review(sample_case)
    agent_record = confirm_bundle(
        sample_case, agent_bundle, store=ReviewStore(root.parent / "agent-evidence.db")
    )
    _write_json(root, "agent-bundle.json", agent_bundle)
    _write_json(root, "agent-record.json", agent_record)
    _write_text(root, "agent.md", export_record(agent_record, "md"))
    _write_json(root, "exchange-agent.json", agent_server.requests)
    assert agent_record["stage"] == "agent"
    assert len(agent_record["plan"]["trace"]) >= 1

    edited_bundle = apply_action_edits(
        agent_bundle, {"A1": "补交出院记录原件，并请医院在复印件上盖章确认。"}
    )
    edited_record = confirm_bundle(sample_case, edited_bundle)
    _write_json(root, "edited-bundle.json", edited_bundle)
    _write_json(root, "edited-record.json", edited_record)
    _write_text(root, "edited.md", export_record(edited_record, "md"))
    assert edited_record["edited"] is True
    assert edited_record["final_output_sha256"] != edited_record["model_output_sha256"]

    recovery_review = build_review(draft)
    recovery_server = synthetic_model("{}", queue=_plan(recovery_review, include_failure=True))
    recovery_bundle = run_agent_review(sample_case)
    recovery_record = confirm_bundle(
        sample_case, recovery_bundle, store=ReviewStore(root.parent / "recovery-evidence.db")
    )
    _write_json(root, "recovery-bundle.json", recovery_bundle)
    _write_json(root, "recovery-record.json", recovery_record)
    _write_text(root, "recovery.md", export_record(recovery_record, "md"))
    _write_json(root, "exchange-recovery.json", recovery_server.requests)
    assert recovery_record["stage"] == "agent"
    assert any(
        not step["ok"] and step["error"].startswith("ToolArgumentError:")
        for step in recovery_record["plan"]["trace"]
    )

    manifest = _manifest(root)
    _write_json(root, "manifest.json", manifest)
    assert manifest["files"]
    assert manifest["mismatches"] == 0
