"""FastAPI 界面：落地、工作台、说明单库、详情、模型对照、BYOK 与帮助。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.templating import Jinja2Templates

from insurance_claim import __version__
from insurance_claim.domain.ai_settings import (
    clear_key,
    probe_saved,
    save_settings,
    settings_view,
)
from insurance_claim.domain.analysis import BAND_LABELS, CaseValidationError, build_draft
from insurance_claim.domain.engine import (
    apply_action_edits,
    confirm_bundle,
    export_record,
    review_case,
    run_agent_review,
)
from insurance_claim.domain.model import (
    ModelCallError,
    ModelConfigError,
    ModelOutputError,
    model_status,
)
from insurance_claim.domain.plan import PlanError
from insurance_claim.domain.store import ReviewStore

ROOT = Path(__file__).resolve().parents[2]
SAMPLE_PATH = ROOT / "examples" / "insurance-claim-case.json"

app = FastAPI(title="医保核算", version=__version__)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))


def page(request: Request, name: str, context: dict[str, Any]) -> HTMLResponse:
    payload = {"title": "医保核算", "active": "", "version": __version__}
    payload.update(context)
    return templates.TemplateResponse(request=request, name=name, context=payload)


def _enrich(record: dict[str, Any]) -> dict[str, Any]:
    data = json.loads(json.dumps(record, ensure_ascii=False))
    data["band_labels"] = BAND_LABELS
    data["item_names"] = {i["item_id"]: i["name"] for i in data["hard_facts"]["items"]}
    data["gap_titles"] = {g["gap_id"]: g["title"] for g in data["hard_facts"]["gaps"]}
    return data


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return page(request, "landing.html", {})


@app.get("/app", response_class=HTMLResponse)
def app_home(request: Request) -> HTMLResponse:
    return page(request, "app_home.html", {"active": "app", "record_count": ReviewStore().count()})


@app.get("/records", response_class=HTMLResponse)
def records(request: Request) -> HTMLResponse:
    rows = []
    for record in ReviewStore().list():
        rows.append(
            {
                "review_id": record["review_id"],
                "case_id": record["case_id"],
                "title": record["hard_facts"]["title"],
                "claim_date": record["hard_facts"]["claim_date"],
                "claim_status": record["hard_facts"]["claim_status"],
                "actions": len(record["review"]["actions"]),
            }
        )
    return page(request, "records.html", {"active": "records", "records": rows})


@app.get("/records/{review_id}", response_class=HTMLResponse)
def record_detail(request: Request, review_id: str) -> HTMLResponse:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到说明单")
    return page(request, "record_detail.html", {"active": "records", "record": _enrich(record)})


@app.get("/assistant", response_class=HTMLResponse)
def assistant(request: Request) -> HTMLResponse:
    return page(request, "assistant.html", {"active": "assistant"})


@app.get("/settings/ai", response_class=HTMLResponse)
def settings_ai(request: Request) -> HTMLResponse:
    return page(
        request,
        "settings_ai.html",
        {"active": "settings", "view": settings_view()},
    )


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request) -> HTMLResponse:
    return page(request, "help.html", {"active": "help"})


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@app.get("/api/sample")
def sample() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


@app.get("/api/model-status")
def api_model_status() -> dict[str, Any]:
    return model_status()


@app.get("/api/stats")
def api_stats() -> dict[str, Any]:
    records = ReviewStore().list()
    return {
        "records": len(records),
        "agent_records": sum(1 for item in records if item.get("stage") == "agent"),
    }


@app.post("/api/intake")
def api_intake(case: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    try:
        draft = build_draft(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        **draft,
        "counts": draft["hard_facts"]["counts"],
        "candidate_count": len(draft["candidates"]),
    }


@app.post("/api/agent")
def api_agent(case: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    try:
        return run_agent_review(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelConfigError as exc:
        raise HTTPException(status_code=503, detail=f"模型未配置：{exc}") from exc
    except ModelCallError as exc:
        raise HTTPException(status_code=502, detail=f"模型调用失败：{exc}") from exc
    except (PlanError, ModelOutputError) as exc:
        raise HTTPException(status_code=422, detail=f"模型输出不合规：{exc}") from exc


@app.post("/api/review")
def api_review(payload: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    case = payload.get("case", payload)
    try:
        return review_case(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ModelCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ModelOutputError as exc:
        raise HTTPException(status_code=422, detail=f"模型输出未通过校验：{exc}") from exc


@app.post("/api/confirm")
def api_confirm(payload: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    case = payload.get("case")
    bundle = payload.get("bundle") or payload
    edits = payload.get("action_edits") or payload.get("edits") or {}
    if not isinstance(case, dict) or not isinstance(bundle, dict):
        raise HTTPException(status_code=422, detail="case 与 bundle 必须是对象")
    if not isinstance(edits, dict):
        raise HTTPException(status_code=422, detail="action_edits 必须是对象")
    try:
        if bundle.get("status") == "reviewed" and edits:
            bundle = apply_action_edits(bundle, edits)
        return confirm_bundle(case, bundle)
    except (CaseValidationError, ModelOutputError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/reviews/{review_id}")
def api_review_detail(review_id: str) -> dict[str, Any]:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到说明单")
    return record


@app.get("/api/settings")
def api_settings() -> dict[str, Any]:
    return settings_view()


@app.post("/api/settings")
def api_settings_save(payload: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
    try:
        return save_settings(
            str(payload.get("base_url", "")),
            str(payload.get("model", "")),
            payload.get("api_key"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/settings/probe")
def probe_settings() -> dict[str, Any]:
    try:
        return probe_saved()
    except ModelConfigError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ModelCallError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/settings/clear")
def clear_settings() -> dict[str, Any]:
    return clear_key()


@app.get("/export.json")
def export_json(review_id: str) -> Response:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到说明单")
    return Response(
        export_record(record, "json"),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="claim-{review_id}.json"'},
    )


@app.get("/export.md", response_class=PlainTextResponse)
def export_md(review_id: str) -> PlainTextResponse:
    record = ReviewStore().get(review_id)
    if not record:
        raise HTTPException(status_code=404, detail="未找到说明单")
    return PlainTextResponse(
        export_record(record, "md"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="claim-{review_id}.md"'},
    )

