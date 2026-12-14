"""Read-only tools over deterministic insurance claim facts."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable
from typing import Any

TOOL_VERSION = "1.0"
TOOL_STEP_LIMIT = 5


class ToolError(ValueError):
    """A tool name, argument or selection is invalid."""


class ToolNotFoundError(ToolError):
    """The requested tool is not registered."""


class ToolArgumentError(ToolError):
    """The arguments do not match the tool contract."""


def _sha(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _only(args: dict[str, Any], keys: tuple[str, ...] = ()) -> None:
    extra = [key for key in args if key not in keys]
    if extra:
        raise ToolArgumentError(f"unexpected arguments: {sorted(extra)}")


def _id(args: dict[str, Any], key: str) -> str:
    if key not in args:
        raise ToolArgumentError(f"missing argument: {key}")
    value = args[key]
    if not isinstance(value, str) or not value.strip():
        raise ToolArgumentError(f"argument {key} must be a non-empty string")
    return value.strip()


class ToolRegistry:
    def __init__(self, draft: dict[str, Any], case: dict[str, Any]) -> None:
        self.draft = draft
        self.case = case
        self.facts = draft["hard_facts"]
        self._tools: dict[str, tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
            "claim_profile": (
                "案号、标题、申报日期、状态、项目/资料/缺口/勾稽计数与三笔金额",
                self._claim_profile,
            ),
            "policy_detail": (
                "险种、地区、有效期、起付线、比例、乙类先行自付、封顶与定点",
                self._policy_detail,
            ),
            "item_detail": (
                "按 I 编号读取类别、目录状态、金额、分档与是否自费/待确认",
                self._item_detail,
            ),
            "gap_detail": (
                "按 G 编号读取类型、阻断级别、标题、说明、关联编号与影响金额",
                self._gap_detail,
            ),
            "candidate_detail": (
                "按候选编号读取项目或缺口、分档、金额、重点标记与允许证据",
                self._candidate_detail,
            ),
            "evidence_lookup": ("按 E 编号读取证据类型、引用对象与原文", self._evidence_lookup),
            "source_lookup": (
                "按来源序号读取待遇表与目录来源名称、版本与生效日",
                self._source_lookup,
            ),
        }

    @property
    def names(self) -> list[str]:
        return sorted(self._tools)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "description": desc}
            for name, (desc, _) in sorted(self._tools.items())
        ]

    def call(self, name: Any, args: Any) -> dict[str, Any]:
        if not isinstance(name, str) or name not in self._tools:
            raise ToolNotFoundError(f"unknown tool: {name!r}")
        if not isinstance(args, dict):
            raise ToolArgumentError("arguments must be an object")
        _, handler = self._tools[name]
        observation = handler(copy.deepcopy(args))
        return {
            "tool": name,
            "args": copy.deepcopy(args),
            "observation": copy.deepcopy(observation),
            "observation_sha256": _sha(observation),
        }

    def _claim_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        _only(args)
        facts = self.facts
        return {
            "case_id": facts["case_id"],
            "title": facts["title"],
            "claim_date": facts["claim_date"],
            "synthetic": facts["synthetic"],
            "claim_status": facts["claim_status"],
            "counts": facts["counts"],
            "totals": facts["totals"],
            "settlement": facts["settlement"],
        }

    def _policy_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        _only(args)
        return dict(self.facts["policy"])

    def _item_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        _only(args, ("item_id",))
        item_id = _id(args, "item_id")
        for item in self.facts["items"]:
            if item["item_id"] == item_id:
                return dict(item)
        raise ToolArgumentError(f"unknown item: {item_id}")

    def _gap_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        _only(args, ("gap_id",))
        gap_id = _id(args, "gap_id")
        for gap in self.facts["gaps"]:
            if gap["gap_id"] == gap_id:
                return dict(gap)
        raise ToolArgumentError(f"unknown gap: {gap_id}")

    def _candidate_detail(self, args: dict[str, Any]) -> dict[str, Any]:
        _only(args, ("candidate_id",))
        candidate_id = _id(args, "candidate_id")
        for candidate in self.draft["candidates"]:
            if candidate["candidate_id"] == candidate_id:
                return dict(candidate)
        raise ToolArgumentError(f"unknown candidate: {candidate_id}")

    def _evidence_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        _only(args, ("evidence_id",))
        evidence_id = _id(args, "evidence_id")
        for evidence in self.draft["evidence"]:
            if evidence["evidence_id"] == evidence_id:
                return dict(evidence)
        raise ToolArgumentError(f"unknown evidence: {evidence_id}")

    def _source_lookup(self, args: dict[str, Any]) -> dict[str, Any]:
        _only(args, ("source_id",))
        source_id = _id(args, "source_id")
        for index, source in enumerate(self.draft["source_refs"], start=1):
            if str(index) == source_id:
                return {"source_id": source_id, **dict(source)}
        raise ToolArgumentError(f"unknown source: {source_id}")
