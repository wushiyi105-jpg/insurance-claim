"""FastAPI 工作台：三步走完核算、模型说明与确认导出。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.templating import Jinja2Templates

from insurance_claim import __version__
from insurance_claim.domain.analysis import CaseValidationError
from insurance_claim.domain.engine import (
    apply_action_edits,
    confirm_bundle,
    export_record,
    make_review_bundle,
    review_case,
)
from insurance_claim.domain.model import (
    ModelCallError,
    ModelConfigError,
    ModelOutputError,
    model_status,
)
from insurance_claim.domain.store import ReviewStore

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PATH = ROOT / "examples" / "insurance-claim-case.json"

app = FastAPI(title="医保核算", version=__version__)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "title": "医保核算",
            "difference": "纯核算器，输出逐笔可核对明细与资料缺口",
            "model_task": "识别目录或待遇条件的资料缺口，按核算明细生成待核实报销说明",
            "artifact": "逐笔报销说明单",
            "version": __version__,
        },
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/api/sample")
def sample() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


@app.get("/api/model-status")
def api_model_status() -> dict[str, Any]:
    return model_status()


@app.post("/api/intake")
def api_intake(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return make_review_bundle(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/review")
def api_review(payload: dict[str, Any]) -> dict[str, Any]:
    case = payload.get("case")
    if not isinstance(case, dict):
        raise HTTPException(status_code=422, detail="请求体必须包含 case 对象")
    try:
        return review_case(case)
    except ModelConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ModelCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ModelOutputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/confirm")
def api_confirm(payload: dict[str, Any]) -> dict[str, Any]:
    case = payload.get("case")
    bundle = payload.get("bundle")
    if not isinstance(case, dict) or not isinstance(bundle, dict):
        raise HTTPException(status_code=422, detail="请求体必须包含 case 与 bundle 对象")
    edits = payload.get("edits") or {}
    if edits and not isinstance(edits, dict):
        raise HTTPException(status_code=422, detail="edits 必须是对象")
    try:
        prepared = bundle
        if edits:
            prepared = apply_action_edits(bundle, {str(k): str(v) for k, v in edits.items()})
        return confirm_bundle(case, prepared)
    except (ModelOutputError, CaseValidationError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/reviews/{review_id}")
def api_review_detail(review_id: str) -> dict[str, Any]:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="找不到说明单")
    return record


def _load_record(review_id: str) -> dict[str, Any]:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="找不到说明单")
    return record


@app.get("/export.json")
def export_json(review_id: str) -> Response:
    record = _load_record(review_id)
    return Response(
        content=export_record(record, "json"),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{review_id}.json"'},
    )


@app.get("/export.md", response_class=PlainTextResponse)
def export_md(review_id: str) -> PlainTextResponse:
    record = _load_record(review_id)
    return PlainTextResponse(
        export_record(record, "md"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{review_id}.md"'},
    )
