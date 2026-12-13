# 医保核算

纯核算器，输出可核对明细. This repository is an independent task tool for the "医疗/健康" domain, not a generic chat wrapper.

## Stage

Stage A: original repository skeleton. The runtime model path is not implemented yet. The CLI and Web entry points currently validate input, summarize deterministic facts, and emit a `model_pending` draft only. Stage B will add the real model call, confirmation, persistence, and export.

## Core model task

> 识别目录或待遇条件的资料缺口，按核算明细生成待核实报销说明

Formal artifact: 逐笔报销说明单

The model performs semantic judgement, evidence selection, attribution, routing, or generation. Amounts, ratios, thresholds, and eligibility are computed by code first and cannot be rewritten by the model. Missing model configuration, timeouts, invalid output, and unknown references keep an explicit failure state; they never fabricate success.

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
python -m insurance_claim intake --input examples/insurance-claim-case.json --out draft.json
uvicorn insurance_claim.iface.web:app --reload
```

## Author

Anastasia Wells · GitHub @wuAnastasia Wells105-jpg · VictoriaParrett@outlook.com
