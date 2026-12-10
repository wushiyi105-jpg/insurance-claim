"""FastAPI entry point for insurance_claim."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from insurance_claim import __version__
from insurance_claim.domain.engine import CaseValidationError, build_draft

app = FastAPI(title="医保核算", version=__version__)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))


@app.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "title": "医保核算",
            "difference": "纯核算器，输出可核对明细",
            "model_task": "识别目录或待遇条件的资料缺口，按核算明细生成待核实报销说明",
            "artifact": "逐笔报销说明单",
            "stage": "A · 原创骨架，模型路径待实现",
        },
    )


@app.post("/intake")
def intake(case: dict[str, Any]) -> dict[str, Any]:
    try:
        return build_draft(case)
    except CaseValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}
