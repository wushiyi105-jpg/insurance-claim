"""运行时模型调用与输出门禁：金额、缺口与越权结论均由程序把关。"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any

from insurance_claim.domain.analysis import (
    ARTIFACT_KIND,
    BAND_LABELS,
    MODEL_TASK,
    OWNERS,
    CaseValidationError,
    sha256_value,
)

DEFAULT_TIMEOUT = 60.0
ENDPOINT_PATH = "/chat/completions"
REQUIRED_KEYS = {"summary", "item_notes", "gap_notes", "actions"}
ITEM_NOTE_KEYS = {"item_id", "band", "note"}
GAP_NOTE_KEYS = {"gap_id", "impact", "how_to_fix"}
ACTION_KEYS = {"action_id", "text", "owner", "related_ids", "priority"}

BANNED_PHRASES = (
    "一定能报",
    "全额报销",
    "保证能",
    "肯定能",
    "一定可以通过",
    "绝对能",
    "没问题",
    "无需补件",
    "不用补件",
    "不用补",
    "已核定",
    "最终结论",
    "包过",
    "改编码",
    "改成甲类",
    "调整为甲类",
    "虚开",
    "多开",
    "补开发票",
    "拆分发票",
    "挂靠",
)

NUMBER_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)")
THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")

SUMMARY_MIN, SUMMARY_MAX = 60, 400
NOTE_MIN, NOTE_MAX = 20, 120
IMPACT_MIN, IMPACT_MAX = 20, 140
FIX_MIN, FIX_MAX = 10, 80
ACTION_MIN, ACTION_MAX = 10, 80
ACTIONS_MIN, ACTIONS_MAX = 3, 8


class ModelConfigError(RuntimeError):
    """运行时模型未配置或配置非法。"""


class ModelCallError(RuntimeError):
    """模型端点不可用或响应外壳异常。"""


class ModelOutputError(ValueError):
    """模型输出未通过门禁。"""


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ModelConfigError(f"环境变量 {name} 必须是数字") from exc
    if value <= 0:
        raise ModelConfigError(f"环境变量 {name} 必须大于 0")
    return value


def model_config() -> dict[str, Any]:
    base_url = (os.getenv("LLM_BASE_URL") or "").strip().rstrip("/")
    model = (os.getenv("LLM_MODEL") or "").strip()
    api_key = (os.getenv("LLM_API_KEY") or "").strip()
    pairs = (("LLM_BASE_URL", base_url), ("LLM_MODEL", model), ("LLM_API_KEY", api_key))
    missing = [name for name, value in pairs if not value]
    if missing:
        raise ModelConfigError(f"运行时模型未配置：缺少 {', '.join(missing)}")
    if not base_url.startswith(("http://", "https://")):
        raise ModelConfigError("LLM_BASE_URL 必须以 http:// 或 https:// 开头")
    return {
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "timeout": _float_env("LLM_TIMEOUT", DEFAULT_TIMEOUT),
    }


def model_status() -> dict[str, Any]:
    try:
        config = model_config()
    except ModelConfigError as exc:
        return {"configured": False, "model": None, "host": None, "reason": str(exc)}
    parsed = urllib.parse.urlparse(config["base_url"])
    return {
        "configured": True,
        "model": config["model"],
        "host": parsed.hostname,
        "reason": None,
    }


def _system_prompt() -> str:
    bands = "、".join(f"{key}={label}" for key, label in BAND_LABELS.items())
    owners = "、".join(OWNERS)
    return (
        "你是一名医保报销核算复核助手。程序已经完成目录归类、起付线、比例、封顶与资料缺口的"
        "全部计算，你只能在给定事实内写说明，不得改动任何金额、比例、分档或缺口结论。\n"
        "任务：把核算结果写成逐笔可核对的待核实报销说明。\n"
        "硬性要求：\n"
        "1. 只输出一个 JSON 对象，键必须只有 summary、item_notes、gap_notes、actions。\n"
        f"2. summary：60-400 字，说明本次总额、可报金额、个人负担、待补事项，不得承诺必报。\n"
        f"3. item_notes：逐笔一条，覆盖全部项目，字段 item_id、band、note；"
        f"band 必须原样照抄给定分档（{bands}），note 20-120 字。\n"
        f"4. gap_notes：逐个缺口一条，覆盖全部缺口，字段 gap_id、impact、how_to_fix；"
        f"impact 20-140 字说明影响，how_to_fix 10-80 字说明补件或核实办法。\n"
        f"5. actions：3-8 条，字段 action_id、text、owner、related_ids、priority；"
        f"owner 只能是 {owners}，text 10-80 字，related_ids 必须引用给定 item_id 或 gap_id，"
        "priority 从 1 开始连续递增，阻断级缺口必须至少被一条 action 引用。\n"
        "6. 文中出现的任何数字都必须来自给定事实，不得自行推算新数字。\n"
        "7. 禁止承诺性、越权或造假表述：不得说能保证报销、已核定、最终结论、无需补件，"
        "不得建议改编码、改类别、虚开或多开发票。\n"
        "8. 结论仅供核对参考，是否支付以经办机构核定为准。"
    )


def build_prompt(draft: dict[str, Any]) -> list[dict[str, str]]:
    payload = json.dumps(draft["model_input"], ensure_ascii=False, sort_keys=True)
    return [
        {"role": "system", "content": _system_prompt()},
        {
            "role": "user",
            "content": "以下是程序算定的核算事实，请按系统要求输出 JSON：\n" + payload,
        },
    ]


def _collect_numbers(value: Any, out: set[str]) -> None:
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        out.add(str(value))
        out.add(f"{float(value):.2f}")
        if float(value).is_integer():
            out.add(str(int(value)))
        return
    if isinstance(value, str):
        for match in NUMBER_RE.findall(value):
            out.add(match)
        return
    if isinstance(value, dict):
        for item in value.values():
            _collect_numbers(item, out)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _collect_numbers(item, out)


def allowed_numbers(draft: dict[str, Any]) -> set[str]:
    """只收业务字段里的数字，摘要与哈希一律不进白名单。"""
    numbers: set[str] = set()
    _collect_numbers(draft["model_input"], numbers)
    return numbers


def _check_text(text: Any, field: str, low: int, high: int, numbers: set[str]) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ModelOutputError(f"{field} 必须是非空字符串")
    text = text.strip()
    size = len(text)
    if size < low or size > high:
        raise ModelOutputError(f"{field} 长度必须为 {low}-{high} 字，实际 {size} 字")
    for phrase in BANNED_PHRASES:
        if phrase in text:
            raise ModelOutputError(f"{field} 不能出现「{phrase}」这类表述")
    for token in NUMBER_RE.findall(THOUSANDS_RE.sub("", text)):
        if token not in numbers:
            raise ModelOutputError(f"{field} 出现事实中不存在的数字「{token}」")
    return text


def _expect_object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ModelOutputError(f"{field} 必须是对象")
    return value


def _expect_list(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise ModelOutputError(f"{field} 必须是数组")
    return value


def validate_model_output(review: Any, draft: dict[str, Any]) -> dict[str, Any]:
    facts = draft["hard_facts"]
    review = _expect_object(review, "模型输出")
    if set(review) != REQUIRED_KEYS:
        raise ModelOutputError(
            f"模型输出键必须只有 {sorted(REQUIRED_KEYS)}，实际 {sorted(review)}"
        )
    numbers = allowed_numbers(draft)

    summary = _check_text(review["summary"], "summary", SUMMARY_MIN, SUMMARY_MAX, numbers)

    items = facts["items"]
    baseline = {row["item_id"]: row["band"] for row in items}
    item_notes = _expect_list(review["item_notes"], "item_notes")
    if len(item_notes) != len(items):
        raise ModelOutputError(f"item_notes 应为 {len(items)} 条，实际 {len(item_notes)} 条")
    seen: set[str] = set()
    normalized_notes: list[dict[str, str]] = []
    for index, entry in enumerate(item_notes):
        entry = _expect_object(entry, f"item_notes[{index}]")
        if set(entry) != ITEM_NOTE_KEYS:
            raise ModelOutputError(f"item_notes[{index}] 字段必须只有 {sorted(ITEM_NOTE_KEYS)}")
        item_id = entry["item_id"]
        if item_id not in baseline:
            raise ModelOutputError(f"item_notes[{index}] 引用了不存在的项目 {item_id}")
        if item_id in seen:
            raise ModelOutputError(f"item_notes[{index}] 重复说明项目 {item_id}")
        seen.add(item_id)
        if entry["band"] != baseline[item_id]:
            raise ModelOutputError(
                f"item_notes[{index}] 的分档必须等于程序基线 {baseline[item_id]}，"
                f"实际 {entry['band']}"
            )
        note = _check_text(entry["note"], f"item_notes[{index}].note", NOTE_MIN, NOTE_MAX, numbers)
        normalized_notes.append({"item_id": item_id, "band": entry["band"], "note": note})

    gaps = facts["gaps"]
    gap_ids = {gap["gap_id"] for gap in gaps}
    gap_notes = _expect_list(review["gap_notes"], "gap_notes")
    if len(gap_notes) != len(gaps):
        raise ModelOutputError(f"gap_notes 应为 {len(gaps)} 条，实际 {len(gap_notes)} 条")
    seen_gaps: set[str] = set()
    normalized_gaps: list[dict[str, str]] = []
    for index, entry in enumerate(gap_notes):
        entry = _expect_object(entry, f"gap_notes[{index}]")
        if set(entry) != GAP_NOTE_KEYS:
            raise ModelOutputError(f"gap_notes[{index}] 字段必须只有 {sorted(GAP_NOTE_KEYS)}")
        gap_id = entry["gap_id"]
        if gap_id not in gap_ids:
            raise ModelOutputError(f"gap_notes[{index}] 引用了不存在的缺口 {gap_id}")
        if gap_id in seen_gaps:
            raise ModelOutputError(f"gap_notes[{index}] 重复说明缺口 {gap_id}")
        seen_gaps.add(gap_id)
        impact = _check_text(
            entry["impact"], f"gap_notes[{index}].impact", IMPACT_MIN, IMPACT_MAX, numbers
        )
        fix = _check_text(
            entry["how_to_fix"], f"gap_notes[{index}].how_to_fix", FIX_MIN, FIX_MAX, numbers
        )
        normalized_gaps.append({"gap_id": gap_id, "impact": impact, "how_to_fix": fix})

    known_ids = set(baseline) | gap_ids
    actions = _expect_list(review["actions"], "actions")
    if not ACTIONS_MIN <= len(actions) <= ACTIONS_MAX:
        raise ModelOutputError(
            f"actions 必须为 {ACTIONS_MIN}-{ACTIONS_MAX} 条，实际 {len(actions)} 条"
        )
    normalized_actions: list[dict[str, Any]] = []
    seen_actions: set[str] = set()
    for index, entry in enumerate(actions, start=1):
        entry = _expect_object(entry, f"actions[{index}]")
        if set(entry) != ACTION_KEYS:
            raise ModelOutputError(f"actions[{index}] 字段必须只有 {sorted(ACTION_KEYS)}")
        action_id = entry["action_id"]
        if not isinstance(action_id, str) or not action_id.strip():
            raise ModelOutputError(f"actions[{index}].action_id 必须是非空字符串")
        if action_id in seen_actions:
            raise ModelOutputError(f"actions[{index}].action_id 重复：{action_id}")
        seen_actions.add(action_id)
        if entry["priority"] != index:
            raise ModelOutputError(f"actions[{index}].priority 必须是连续的 {index}")
        owner = entry["owner"]
        if owner not in OWNERS:
            raise ModelOutputError(f"actions[{index}].owner 必须在 {'/'.join(OWNERS)} 之中")
        related = entry["related_ids"]
        if not isinstance(related, list) or not related:
            raise ModelOutputError(f"actions[{index}].related_ids 必须是非空数组")
        for ref in related:
            if ref not in known_ids:
                raise ModelOutputError(f"actions[{index}].related_ids 引用了未知编号 {ref}")
        text = _check_text(entry["text"], f"actions[{index}].text", ACTION_MIN, ACTION_MAX, numbers)
        normalized_actions.append(
            {
                "action_id": action_id,
                "text": text,
                "owner": owner,
                "related_ids": list(related),
                "priority": index,
            }
        )

    referenced = {ref for action in normalized_actions for ref in action["related_ids"]}
    missing = [gap_id for gap_id in facts["blocking_gap_ids"] if gap_id not in referenced]
    if missing:
        raise ModelOutputError(f"阻断级缺口未被任何行动覆盖：{', '.join(missing)}")

    return {
        "summary": summary,
        "item_notes": normalized_notes,
        "gap_notes": normalized_gaps,
        "actions": normalized_actions,
    }


def _parse_content(raw: str) -> Any:
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[: -3]
        text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ModelOutputError(f"模型输出不是合法 JSON：{exc}") from exc


def run_model(draft: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    config = model_config()
    prompt = build_prompt(draft)
    body = {
        "model": config["model"],
        "messages": prompt,
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    url = config["base_url"] + ENDPOINT_PATH
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config['api_key']}",
        },
        method="POST",
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=config["timeout"]) as response:  # noqa: S310
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise ModelCallError(f"模型端点返回 HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ModelCallError(f"模型端点不可用：{exc}") from exc
    elapsed_ms = int((time.monotonic() - started) * 1000)

    try:
        envelope = json.loads(raw)
        content = envelope["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise ModelCallError("模型响应外壳异常，缺少 choices[0].message.content") from exc
    if not isinstance(content, str):
        raise ModelCallError("模型响应 content 不是字符串")

    parsed = _parse_content(content)
    review = validate_model_output(parsed, draft)
    run = {
        "run_id": str(uuid.uuid4()),
        "provider": "openai-compatible",
        "model": config["model"],
        "host": urllib.parse.urlparse(config["base_url"]).hostname,
        "endpoint_path": ENDPOINT_PATH,
        "temperature": 0,
        "response_format": "json_object",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "elapsed_ms": elapsed_ms,
        "request_sha256": sha256_value(prompt),
        "output_sha256": sha256_value(review),
        "status": "validated",
    }
    return review, run


PLANNER_SYSTEM = (
    "你是医保核算助手。每一轮只输出一个 JSON 决定："
    '{"action":"tool","tool":"工具名","args":{...},"reason":"为什么查"} 或 '
    '{"action":"final","output":{完整复核单},"reason":"为什么可以定稿"}。'
    "final 之前必须至少成功调用一次工具；最多 5 轮。"
    "只能解释程序已算出的目录分档、金额、缺口与行动，不得改写金额、比例、起付线、封顶或缺口级别；"
    "不得承诺报销结果、不得给出医疗建议。"
    "output 必须满足既有复核单结构（summary/item_notes/gap_notes/actions）。"
)


def _endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    return base if base.endswith("/chat/completions") else base + ENDPOINT_PATH


def chat_json(
    messages: list[dict[str, str]],
    *,
    config: dict[str, Any] | None = None,
    retries: int = 0,
) -> dict[str, Any]:
    config = config or model_config()
    payload = {
        "model": config["model"],
        "messages": messages,
        "temperature": 0,
        "response_format": {"type": "json_object"},
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if config["api_key"]:
        headers["Authorization"] = f"Bearer {config['api_key']}"
    endpoint = _endpoint(config["base_url"])
    attempts = retries + 1
    raw = b""
    for attempt in range(attempts):
        request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=config["timeout"]) as response:  # noqa: S310
                raw = response.read()
            break
        except urllib.error.HTTPError as exc:
            raise ModelCallError(f"模型端点返回 HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt + 1 >= attempts:
                raise ModelCallError(f"模型端点不可用：{exc}") from exc
            time.sleep(0.5 * (attempt + 1))
    try:
        envelope = json.loads(raw.decode("utf-8", "replace"))
        content = envelope["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
        raise ModelCallError("模型响应外壳异常") from exc
    if not isinstance(content, str):
        raise ModelCallError("模型响应 content 不是字符串")
    return _parse_content(content)


def probe_model() -> dict[str, Any]:
    config = model_config()
    started = time.monotonic()
    try:
        chat_json(
            [{"role": "user", "content": '只回复 {"status":"ok"} 的 JSON。'}],
            config=config,
        )
    except (ModelCallError, ModelOutputError) as exc:
        return {"status": "failed", "detail": str(exc), "model": config["model"]}
    return {
        "status": "ok",
        "model": config["model"],
        "host": urllib.parse.urlparse(config["base_url"]).hostname,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    }


def _trace_view(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    view = []
    for item in trace[-4:]:
        observation = item.get("observation")
        if isinstance(observation, dict):
            text = json.dumps(observation, ensure_ascii=False, separators=(",", ":"))
            if len(text) > 1600:
                observation = {"truncated": text[:1600]}
        view.append(
            {
                "step": item.get("step"),
                "action": item.get("action"),
                "tool": item.get("tool"),
                "args": item.get("args"),
                "reason": item.get("reason"),
                "ok": item.get("ok"),
                "error": item.get("error"),
                "observation": observation,
                "observation_sha256": item.get("observation_sha256"),
            }
        )
    return view


def planner_messages(draft: dict[str, Any], state: dict[str, Any]) -> list[dict[str, str]]:
    facts = draft["hard_facts"]
    payload = {
        "task": MODEL_TASK,
        "artifact_kind": ARTIFACT_KIND,
        "counts": facts["counts"],
        "claim_status": facts["claim_status"],
        "totals": facts["totals"],
        "settlement": facts["settlement"],
        "items": facts["items"],
        "gaps": facts["gaps"],
        "blocking_gap_ids": facts["blocking_gap_ids"],
        "candidates": draft["candidates"],
        "critical_candidate_ids": draft["critical_candidate_ids"],
        "step": state["step"],
        "tools": state["tools"],
        "trace": _trace_view(state["trace"]),
    }
    return [
        {"role": "system", "content": PLANNER_SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
    ]


def validate_action_edits(
    edits: dict[str, str],
    review: dict[str, Any],
    draft: dict[str, Any],
) -> dict[str, Any]:
    """只允许改写 action.text，改完必须重跑同一套门禁。"""
    if not edits:
        raise CaseValidationError("没有可应用的改写")
    known = {action["action_id"]: action for action in review["actions"]}
    unknown = [key for key in edits if key not in known]
    if unknown:
        raise CaseValidationError(f"未知的行动编号：{', '.join(sorted(unknown))}")
    patched = json.loads(json.dumps(review, ensure_ascii=False))
    for action in patched["actions"]:
        if action["action_id"] in edits:
            action["text"] = edits[action["action_id"]]
    return validate_model_output(patched, draft)
