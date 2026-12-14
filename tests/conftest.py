"""测试公共夹具：样例、合法模型输出、合成 HTTP 模型、隔离数据库。"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from insurance_claim.domain.analysis import sha256_value
from insurance_claim.domain.model import base_request_sha256, validate_model_output

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PATH = ROOT / "examples" / "insurance-claim-case.json"


@pytest.fixture
def sample_case() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    db = tmp_path / "reviews.db"
    monkeypatch.setenv("INSURANCE_CLAIM_DB", str(db))
    for key in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "LLM_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    return db


def _how_to_fix(gap_type: str) -> str:
    mapping = {
        "document": "向出具机构补打原件或加盖公章的复印件后重新提交。",
        "catalog_pending": "请提供该项目的目录编码与类别依据，交经办机构核对。",
        "catalog_code": "请医院在费用明细清单上补注目录编码后重新提交。",
        "totals": "请医院重打明细清单并与发票金额核对一致后再提交。",
        "designated": "请核实机构定点资质并补充定点协议编号。",
    }
    return mapping.get(gap_type, "请补充材料后重新提交核对。")


def _action_refs(facts: dict[str, Any]) -> list[list[str]]:
    blocking = list(facts["blocking_gap_ids"])
    all_gaps = [gap["gap_id"] for gap in facts["gaps"]]
    catalog = [
        gap["gap_id"]
        for gap in facts["gaps"]
        if gap["type"] in ("catalog_pending", "catalog_code")
    ]
    fallback = all_gaps[:1] or [facts["items"][0]["item_id"]]
    first = blocking[0:2] or fallback
    second = blocking[2:4] or all_gaps[1:2] or fallback
    third = catalog[0:1] or all_gaps[2:3] or fallback
    fourth = catalog[1:2] or all_gaps[3:4] or fallback
    return [first, second, third, fourth]


def build_review(draft: dict[str, Any]) -> dict[str, Any]:
    """按程序事实构造一份合法模型输出。"""
    facts = draft["hard_facts"]
    item_notes = [
        {
            "item_id": row["item_id"],
            "band": row["band"],
            "note": f"{row['name']}：{row['reason']}，可对照发票逐笔核对。",
        }
        for row in facts["items"]
    ]
    gap_notes = [
        {
            "gap_id": gap["gap_id"],
            "impact": f"{gap['detail']}该项不处理会影响本次结论的可核对性。",
            "how_to_fix": _how_to_fix(gap["type"]),
        }
        for gap in facts["gaps"]
    ]
    texts = [
        ("A1", "补交出院记录原件，并在明细清单上标注住院天数。", "医院"),
        ("A2", "补交转诊备案单，确认备案有效期覆盖本次就诊。", "本人"),
        ("A3", "向医院索取待确认项目的目录编码与类别依据。", "医院"),
        ("A4", "按个人负担金额准备自费部分，并向经办机构确认支付进度。", "经办机构"),
    ]
    refs = _action_refs(facts)
    actions = [
        {
            "action_id": action_id,
            "text": text,
            "owner": owner,
            "related_ids": refs[index],
            "priority": index + 1,
        }
        for index, (action_id, text, owner) in enumerate(texts)
    ]
    summary = (
        f"本次核算共 {facts['counts']['items_total']} 项费用，合计 "
        f"{facts['totals']['gross_total']:.2f} 元，其中计入报销基数 "
        f"{facts['totals']['includable_base']:.2f} 元，按 "
        f"{facts['settlement']['ratio_percent']:.0f}% 计得可报 "
        f"{facts['settlement']['reimbursement']:.2f} 元，个人负担 "
        f"{facts['settlement']['patient_share']:.2f} 元；因存在资料或目录缺口，"
        "结论为待补件，补齐材料并确认目录依据后需要重新核对，实际支付以经办机构核定为准。"
    )
    review = {
        "summary": summary,
        "item_notes": item_notes,
        "gap_notes": gap_notes,
        "actions": actions,
    }
    return validate_model_output(review, draft)


def build_model_run(review: dict[str, Any], draft: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": "synthetic-run-0001",
        "provider": "openai-compatible",
        "model": "synthetic-insurance",
        "host": "127.0.0.1",
        "endpoint_path": "/chat/completions",
        "temperature": 0,
        "response_format": "json_object",
        "created_at": "2026-12-10T11:00:00+00:00",
        "elapsed_ms": 14,
        "request_sha256": base_request_sha256(draft, "synthetic-insurance"),
        "output_sha256": sha256_value(review),
        "status": "validated",
    }


class SyntheticModel:
    """本地合成 OpenAI 兼容端点，只回放预置内容，不访问外网。"""

    def __init__(
        self,
        content: str,
        *,
        status: int = 200,
        envelope: bool = True,
        queue: list[dict[str, Any]] | None = None,
    ) -> None:
        self.content = content
        self.status = status
        self.envelope = envelope
        self.queue: list[dict[str, Any]] = list(queue or [])
        self.requests: list[dict[str, Any]] = []
        self.authorization: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b"{}"
                outer.authorization.append(self.headers.get("Authorization", ""))
                try:
                    outer.requests.append(json.loads(raw.decode("utf-8")))
                except json.JSONDecodeError:
                    outer.requests.append({"raw": raw.decode("utf-8", "replace")})
                if outer.status != 200:
                    self.send_response(outer.status)
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if outer.queue:
                    body = {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": json.dumps(outer.queue.pop(0), ensure_ascii=False),
                                }
                            }
                        ]
                    }
                elif outer.envelope:
                    body = {
                        "choices": [{"message": {"role": "assistant", "content": outer.content}}]
                    }
                else:
                    body = {"choices": []}
                payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> SyntheticModel:
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def synthetic_model(monkeypatch):
    servers: list[SyntheticModel] = []

    def _start(
        content: str,
        *,
        status: int = 200,
        envelope: bool = True,
        queue: list[dict[str, Any]] | None = None,
    ) -> SyntheticModel:
        server = SyntheticModel(
            content, status=status, envelope=envelope, queue=queue
        ).__enter__()
        servers.append(server)
        monkeypatch.setenv("LLM_BASE_URL", server.base_url)
        monkeypatch.setenv("LLM_MODEL", "synthetic-insurance")
        monkeypatch.setenv("LLM_API_KEY", "synthetic-not-a-real-key")
        monkeypatch.setenv("LLM_TIMEOUT", "5")
        return server

    yield _start

    for server in servers:
        server.__exit__()
