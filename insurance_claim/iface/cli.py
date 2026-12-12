"""Typer 命令行：intake / review / confirm / show / export / doctor。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from insurance_claim import __version__
from insurance_claim.domain.analysis import CaseValidationError, sha256_value
from insurance_claim.domain.engine import (
    apply_action_edits,
    confirm_bundle,
    export_record,
    load_case,
    make_review_bundle,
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

app = typer.Typer(help="医保核算：逐笔算清可报金额与资料缺口，输出可核对说明单")
console = Console()

EXIT_INPUT = 2
EXIT_MODEL = 3
EXIT_OUTPUT = 4
EXIT_STORE = 5


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _parse_edits(raw: list[str] | None) -> dict[str, str]:
    edits: dict[str, str] = {}
    for entry in raw or []:
        if "=" not in entry:
            raise CaseValidationError(f"改写必须写成 编号=文本，收到：{entry}")
        key, value = entry.split("=", 1)
        edits[key.strip()] = value.strip()
    return edits


@app.command()
def intake(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
) -> None:
    """校验输入并写出核算事实草稿（不调用模型）。"""
    try:
        bundle = make_review_bundle(load_case(input_path))
    except (CaseValidationError, json.JSONDecodeError, OSError) as exc:
        console.print(f"[red]输入无效：{exc}[/red]")
        raise typer.Exit(EXIT_INPUT) from exc
    _write(out, bundle)
    summary = bundle["hard_fact_summary"]
    console.print(f"[green]已写出核算事实：{out}[/green]")
    console.print(
        f"状态={bundle['status']} 总额={summary['gross_total']:.2f} "
        f"可报={summary['reimbursement']:.2f} 个人负担={summary['patient_share']:.2f} "
        f"缺口={summary['gaps_total']} 结论={summary['claim_status']}"
    )


@app.command()
def review(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
    edit: Annotated[list[str] | None, typer.Option("--edit", help="行动改写，形如 A1=文本")] = None,
) -> None:
    """调用运行时模型生成说明，并逐项通过门禁。"""
    try:
        case = load_case(input_path)
        bundle = review_case(case)
        edits = _parse_edits(edit)
        if edits:
            bundle = apply_action_edits(bundle, edits)
    except ModelConfigError as exc:
        console.print(f"[red]模型未配置：{exc}[/red]")
        raise typer.Exit(EXIT_MODEL) from exc
    except ModelCallError as exc:
        console.print(f"[red]模型调用失败：{exc}[/red]")
        raise typer.Exit(EXIT_MODEL) from exc
    except ModelOutputError as exc:
        console.print(f"[red]模型输出未通过门禁：{exc}[/red]")
        raise typer.Exit(EXIT_OUTPUT) from exc
    except (CaseValidationError, json.JSONDecodeError, OSError) as exc:
        console.print(f"[red]输入或改写无效：{exc}[/red]")
        raise typer.Exit(EXIT_INPUT) from exc
    _write(out, bundle)
    console.print(f"[green]已写出复核结果：{out}[/green]")
    console.print(
        f"状态={bundle['status']} 模型={bundle['model_run']['model']} "
        f"行动={len(bundle['review']['actions'])} 已改写={bundle['edited']}"
    )


@app.command()
def agent(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
) -> None:
    """运行时模型先查只读工具，再写逐笔报销说明草稿。"""
    try:
        case = load_case(input_path)
        bundle = run_agent_review(case)
    except CaseValidationError as exc:
        console.print(f"[red]输入无效：{exc}[/red]")
        raise typer.Exit(EXIT_INPUT) from exc
    except ModelConfigError as exc:
        console.print(f"[red]未配置模型，未产出说明：{exc}[/red]")
        raise typer.Exit(EXIT_MODEL) from exc
    except ModelCallError as exc:
        console.print(f"[red]模型调用失败：{exc}[/red]")
        raise typer.Exit(EXIT_OUTPUT) from exc
    except (PlanError, ModelOutputError) as exc:
        console.print(f"[red]规划或输出门禁失败：{exc}[/red]")
        raise typer.Exit(EXIT_OUTPUT) from exc
    _write(out, bundle)
    summary = bundle["plan"]["summary"]
    console.print(
        f"[green]已写出说明单草稿：{out}[/green] 步数 {summary['step_count']}，"
        f"工具调用 {summary['tool_calls']}"
    )


@app.command()
def confirm(
    input_path: Annotated[Path, typer.Option("--input", "-i", exists=True, dir_okay=False)],
    bundle_path: Annotated[Path, typer.Option("--bundle", "-b", exists=True, dir_okay=False)],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
) -> None:
    """重算硬事实、核对三段摘要后保存说明单。"""
    try:
        case = load_case(input_path)
        bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
        record = confirm_bundle(case, bundle)
        _write(out, record)
    except (ModelOutputError, CaseValidationError) as exc:
        console.print(f"[red]无法确认：{exc}[/red]")
        raise typer.Exit(EXIT_OUTPUT) from exc
    except (json.JSONDecodeError, OSError) as exc:
        console.print(f"[red]读取失败：{exc}[/red]")
        raise typer.Exit(EXIT_INPUT) from exc
    console.print(f"[green]已确认并保存：{record['review_id']}[/green]")
    console.print(
        f"input={record['input_sha256'][:12]} hard={record['hard_facts_sha256'][:12]} "
        f"final={record['final_output_sha256'][:12]}"
    )


@app.command()
def show(
    review_id: Annotated[str, typer.Option("--review-id", "-r")],
) -> None:
    """按编号回读已确认的说明单。"""
    record = ReviewStore().get(review_id)
    if not record:
        console.print(f"[red]找不到说明单：{review_id}[/red]")
        raise typer.Exit(EXIT_STORE)
    facts = record["hard_facts"]
    console.print(f"{facts['title']} / {facts['case_id']} / {facts['claim_status']}")
    console.print(
        f"可报={facts['settlement']['reimbursement']:.2f} "
        f"个人负担={facts['settlement']['patient_share']:.2f} 缺口={len(facts['gaps'])}"
    )
    console.print(f"final={record['final_output_sha256']}")


@app.command()
def export(
    review_id: Annotated[str, typer.Option("--review-id", "-r")],
    out: Annotated[Path, typer.Option("--out", "-o", dir_okay=False)],
    fmt: Annotated[str, typer.Option("--format", "-f", help="json 或 md")] = "md",
) -> None:
    """导出已确认的说明单为 JSON 或 Markdown。"""
    record = ReviewStore().get(review_id)
    if not record:
        console.print(f"[red]找不到说明单：{review_id}[/red]")
        raise typer.Exit(EXIT_STORE)
    try:
        text = export_record(record, fmt)
    except CaseValidationError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(EXIT_INPUT) from exc
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    console.print(f"[green]已导出：{out}[/green] sha256={sha256_value(record)[:12]}")


@app.command()
def doctor() -> None:
    """报告版本、样例与模型配置状态。"""
    sample = Path(__file__).resolve().parents[2] / "examples" / "insurance-claim-case.json"
    console.print(f"package=insurance_claim version={__version__}")
    console.print(f"sample={'ok' if sample.exists() else 'missing'} path={sample}")
    status = model_status()
    console.print(
        f"model={'configured' if status['configured'] else 'unconfigured'} "
        f"name={status['model']} host={status['host']}"
    )
    console.print(f"db={ReviewStore().path}")
    if not sample.exists():
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
