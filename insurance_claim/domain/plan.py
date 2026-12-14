"""Model-driven tool-or-final plan loop for insurance_claim."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from typing import Any

from insurance_claim.domain.analysis import sha256_value
from insurance_claim.domain.model import (
    ModelOutputError,
    planner_messages,
    validate_model_output,
)
from insurance_claim.domain.tools import (
    TOOL_STEP_LIMIT,
    TOOL_VERSION,
    ToolError,
    ToolRegistry,
)

ActionCallback = Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any]]

TRACE_KEYS = {
    "step",
    "action",
    "tool",
    "args",
    "reason",
    "ok",
    "observation",
    "observation_sha256",
    "error",
    "output",
}


class PlanError(ValueError):
    """The plan violates the tool-or-final protocol."""


class PlanStepLimitError(PlanError):
    """The plan exceeded the allowed number of model decisions."""


def _step_record(
    index: int,
    action: str,
    payload: dict[str, Any],
    *,
    ok: bool,
    observation: dict[str, Any] | None = None,
    error: str = "",
    observation_sha256: str = "",
    output: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "step": index,
        "action": action,
        "tool": payload.get("tool"),
        "args": copy.deepcopy(payload.get("args", {})),
        "reason": payload.get("reason", ""),
        "ok": ok,
        "observation": copy.deepcopy(observation),
        "observation_sha256": observation_sha256,
        "error": error,
        "output": copy.deepcopy(output),
    }


def _decision(step: Any, index: int) -> dict[str, Any]:
    if not isinstance(step, dict):
        raise PlanError(f"step {index} must be an object")
    action = step.get("action")
    if action not in {"tool", "final"}:
        raise PlanError(f"step {index} action must be tool or final")
    if action == "tool":
        expected = {"action", "tool", "args", "reason"}
        extra = [key for key in step if key not in expected]
        missing = [key for key in expected if key not in step]
        if missing or extra:
            raise PlanError(f"step {index} tool keys must be exactly {sorted(expected)}")
        if not isinstance(step["reason"], str) or not step["reason"].strip():
            raise PlanError(f"step {index} reason must be a non-empty string")
        if not isinstance(step["args"], dict):
            raise PlanError(f"step {index} args must be an object")
    else:
        expected = {"action", "output", "reason"}
        extra = [key for key in step if key not in expected]
        missing = [key for key in expected if key not in step]
        if missing or extra:
            raise PlanError(f"step {index} final keys must be exactly {sorted(expected)}")
        if not isinstance(step["reason"], str) or not step["reason"].strip():
            raise PlanError(f"step {index} reason must be a non-empty string")
    return step


def run_plan(
    draft: dict[str, Any],
    case: dict[str, Any],
    decide: ActionCallback,
    *,
    max_steps: int = TOOL_STEP_LIMIT,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    registry = ToolRegistry(draft, case)
    trace: list[dict[str, Any]] = []
    tool_calls = 0
    for index in range(1, max_steps + 1):
        try:
            step = decide({"step": index, "tools": registry.describe(), "trace": trace}, trace)
        except PlanStepLimitError:
            raise
        except Exception as exc:
            raise PlanError(f"model decision failed at step {index}: {exc}") from exc
        step = _decision(step, index)
        if step["action"] == "tool":
            try:
                result = registry.call(step["tool"], step["args"])
            except ToolError as exc:
                error = f"{type(exc).__name__}: {exc}"
                trace.append(_step_record(index, "tool", step, ok=False, error=error))
                continue
            tool_calls += 1
            trace.append(
                _step_record(
                    index,
                    "tool",
                    step,
                    ok=True,
                    observation=result["observation"],
                    observation_sha256=result["observation_sha256"],
                )
            )
            continue
        if tool_calls == 0:
            message = "final requires tool observation"
            trace.append(_step_record(index, "final", step, ok=False, error=message))
            raise PlanError("final before any successful tool call")
        try:
            checked = validate_model_output(step["output"], draft)
        except ModelOutputError as exc:
            trace.append(_step_record(index, "final", step, ok=False, error=str(exc)))
            raise PlanError(f"final output rejected: {exc}") from exc
        trace.append(_step_record(index, "final", step, ok=True, output=checked))
        return checked, trace
    raise PlanStepLimitError(f"plan exceeded {max_steps} steps without final")


def _validate_step_shape(step: Any, index: int) -> dict[str, Any]:
    if not isinstance(step, dict):
        raise PlanError(f"trace step {index} must be an object")
    extra = [key for key in step if key not in TRACE_KEYS]
    missing = [key for key in TRACE_KEYS if key not in step]
    if extra or missing:
        raise PlanError(f"trace step {index} keys must be exactly {sorted(TRACE_KEYS)}")
    if step["step"] != index:
        raise PlanError(f"trace step {index} number must be {index}")
    if step["action"] not in {"tool", "final"}:
        raise PlanError(f"trace step {index} action must be tool or final")
    if not isinstance(step["reason"], str) or not step["reason"].strip():
        raise PlanError(f"trace step {index} reason must be a non-empty string")
    if not isinstance(step["ok"], bool):
        raise PlanError(f"trace step {index} ok must be a boolean")
    return step


def validate_plan(
    trace: Any,
    output: Any,
    draft: dict[str, Any],
    case: dict[str, Any],
) -> dict[str, Any]:
    """Replay every step and bind the stored trace to the confirmed review."""
    if not isinstance(trace, list) or not trace:
        raise PlanError("plan trace must be a non-empty array")
    if len(trace) > TOOL_STEP_LIMIT:
        raise PlanError(f"plan trace exceeds {TOOL_STEP_LIMIT} steps")
    if not isinstance(output, dict):
        raise PlanError("plan output must be an object")
    checked_output = validate_model_output(output, draft)
    registry = ToolRegistry(draft, case)
    final_count = 0
    success_tools = 0
    for index, raw_step in enumerate(trace, start=1):
        step = _validate_step_shape(raw_step, index)
        if step["action"] == "tool":
            if final_count:
                raise PlanError("tool step after final")
            if not isinstance(step["tool"], str) or not step["tool"].strip():
                raise PlanError(f"trace step {index} tool must be a non-empty string")
            if not isinstance(step["args"], dict):
                raise PlanError(f"trace step {index} args must be an object")
            if step["output"] is not None:
                raise PlanError(f"trace step {index} tool output must be null")
            if step["ok"]:
                success_tools += 1
                observation = step["observation"]
                if not isinstance(observation, dict):
                    raise PlanError(f"trace step {index} success observation must be an object")
                digest = step["observation_sha256"]
                if not isinstance(digest, str) or not digest:
                    raise PlanError(f"trace step {index} must carry observation_sha256")
                if sha256_value(observation) != digest:
                    raise PlanError(f"trace step {index} observation_sha256 mismatch")
                if step["error"] != "":
                    raise PlanError(f"trace step {index} success must not carry error")
                try:
                    replayed = registry.call(step["tool"], step["args"])
                except Exception as exc:  # noqa: BLE001
                    raise PlanError(f"trace step {index} replay failed: {exc}") from exc
                if replayed["observation"] != observation:
                    raise PlanError(f"trace step {index} observation body mismatch")
                if replayed["observation_sha256"] != digest:
                    raise PlanError(f"trace step {index} replayed sha mismatch")
            else:
                if step["observation"] is not None:
                    raise PlanError(f"trace step {index} failed observation must be null")
                if step["observation_sha256"] != "":
                    raise PlanError(f"trace step {index} failed sha must be empty")
                if not isinstance(step["error"], str) or not step["error"].strip():
                    raise PlanError(f"trace step {index} failed error must be non-empty")
                try:
                    registry.call(step["tool"], step["args"])
                except Exception as exc:  # noqa: BLE001
                    actual = f"{type(exc).__name__}: {exc}"
                else:
                    raise PlanError(f"trace step {index} was marked failed but replay succeeded")
                if actual != step["error"]:
                    raise PlanError(f"trace step {index} replayed failure mismatch")
        else:
            final_count += 1
            if index != len(trace):
                raise PlanError("final step must be last")
            if not step["ok"]:
                raise PlanError("final step must be successful")
            if step["tool"] is not None or step["args"] != {}:
                raise PlanError("final step must not carry tool fields")
            if step["observation"] is not None or step["observation_sha256"] != "":
                raise PlanError("final step must not carry observation")
            if step["error"] != "":
                raise PlanError("final step must not carry error")
            if not isinstance(step["output"], dict):
                raise PlanError("final step must carry output")
            if sha256_value(step["output"]) != sha256_value(checked_output):
                raise PlanError("final output does not belong to the confirmed review")
    if final_count != 1:
        raise PlanError("plan trace must contain exactly one final step")
    if success_tools < 1:
        raise PlanError("plan must contain at least one successful tool call")
    return checked_output


def plan_summary(trace: list[dict[str, Any]]) -> dict[str, Any]:
    tools = [item["tool"] for item in trace if item.get("action") == "tool" and item.get("ok")]
    return {
        "tool_version": TOOL_VERSION,
        "step_limit": TOOL_STEP_LIMIT,
        "step_count": len(trace),
        "tool_calls": len(tools),
        "tools": tools,
        "output_sha256": None,
    }


def explain_trace(trace: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for item in trace:
        if item.get("action") == "tool":
            status = "成功" if item.get("ok") else "失败"
            tool = item["tool"]
            reason = item.get("reason", "")
            lines.append(f"第 {item['step']} 步：查 {tool}（{status}）；原因：{reason}")
        else:
            lines.append(f"第 {item['step']} 步：给出报销说明单")
    return "\n".join(lines)


def planner_request_sha256(draft: dict[str, Any], case: dict[str, Any]) -> str:
    state = {"step": 1, "tools": ToolRegistry(draft, case).describe(), "trace": []}
    return sha256_value(planner_messages(draft, state))


def dump_trace(trace: list[dict[str, Any]]) -> str:
    return json.dumps(trace, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
