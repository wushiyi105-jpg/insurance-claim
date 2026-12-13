# 医保核算

逐笔算清「能报多少、为什么、还缺什么」的报销说明工具。输入一份待遇表、一张发票的费用明细和资料清单，程序先算出可报金额、个人负担构成与资料缺口，再让运行时模型在算定事实内写逐笔说明与补件行动。

## 同一批次里的差异

纯核算器，输出可核对明细：所有金额、比例、起付线、封顶与目录归类都由程序复算，模型只负责解释与组织行动，不参与算钱。

## 核心模型任务

> 识别目录或待遇条件的资料缺口，按核算明细生成待核实报销说明

正式产物：逐笔报销说明单（JSON / Markdown）

## 程序先算什么

1. 目录归类：甲类全额计入；乙类先按比例自付，余额计入；丙类或不在目录内全额自费；目录状态待确认的暂不计入并转为缺口。
2. 起付线：按医院级别取待遇值，扣除年内已付部分；起付线高于本次计入基数时标记未达起付线。
3. 报销：政策范围内费用 × 比例，受年度封顶剩余额度约束，超封顶部分单独列出。
4. 个人负担拆分：起付线、乙类先行自付、目录外自费、待确认暂不计入、共付段自付、超封顶未报，拆分必须与总额闭合。
5. 待遇条件核对 K1–K8：参保类型、有效期、定点、金额勾稽、起付线、封顶、资料齐全、目录依据。
6. 缺口：缺失的必需资料、目录待确认、目录编码缺失、发票与明细不一致、非定点机构，每项带级别与影响金额。

合成样例结果：14 项费用、合计 48360.00 元、计入基数 32180.00 元、按 85% 可报 26333.00 元、个人负担 22027.00 元、4 个缺口（3 个阻断）。

## 模型只能做什么

- `summary`：60–400 字结论说明。
- `item_notes`：逐笔一条，覆盖全部项目，分档必须原样照抄程序结论。
- `gap_notes`：逐个缺口说明影响与补件办法。
- `actions`：3–8 条行动，责任人限本人/医院/经办机构，阻断级缺口必须被至少一条行动引用。

七类门禁：键集精确、逐笔一一对应、分档不得下调、缺口不得漏报或虚构、行动结构与优先级连续、数字逐字回溯、承诺/越权/造假措辞拦截。任何一条不过，整次生成显式失败，不写正式结果。

## 用户可改

行动文本可以在界面里逐条改写，或 CLI `--edit A1=...`。改写只换文字，提交时服务端重跑同一套门禁；改前改后写入 `edit_log`，模型原始摘要与确认版本摘要分开保存。

## 快速开始

```bash
python -m venv .venv
. .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

export LLM_BASE_URL=https://your-endpoint/v1
export LLM_MODEL=your-model
export LLM_API_KEY=your-key

insurance_claim intake  --input examples/insurance-claim-case.json --out facts.json
insurance_claim review  --input examples/insurance-claim-case.json --out bundle.json
insurance_claim confirm --input examples/insurance-claim-case.json --bundle bundle.json --out record.json
insurance_claim show    --review-id <id>
insurance_claim export  --review-id <id> --format md --out 说明单.md
insurance_claim doctor
uvicorn insurance_claim.iface.web:app --reload
```

未配置模型时 `review` 退出码 3，模型输出不合规退出码 4，输入或改写非法退出码 2，找不到说明单退出码 5。

Web：`/` 落地、`/app` 工作台、`/records` 说明单库、`/records/{id}` 详情、`/assistant` 模型对照、`/settings/ai` BYOK、`/help` 帮助；`/api/sample`、`/api/model-status`、`POST /api/intake`、`POST /api/agent`、`POST /api/review`、`POST /api/confirm`、`GET /api/reviews/{id}`、`/export.json`、`/export.md`、`/healthz`。

## 输入

`examples/insurance-claim-case.json` 是合成样例：虚构的三级医院住院费用、虚构待遇表与目录表。结构为 `case_id / title / claim_date / synthetic / context / policy / claim / patient / items / documents / sources`。请勿当作真实参保人记录或真实地区标准。

## 目录

```text
insurance_claim/
  domain/       analysis（核算与缺口）/ model（模型与门禁）/ engine（闭环）/ render / store
  iface/        Typer CLI / FastAPI Web
  templates/    7 页界面
examples/       合成输入
docs/           商用标准、AI 能力边界、构建状态
tests/          契约、门禁、全链路
```

## 开发边界

- Python 3.10+；运行时依赖与开发依赖分开见 `pyproject.toml`。
- 不在仓库内提交真实 Key；`.env.example` 只列变量名。
- CI 用本地合成 OpenAI 兼容端点验证真实模型路径，不访问外网、不使用真实 Key。
- 金额、比例、起付线与封顶全部取自输入材料标注的版本；实际支付以经办机构核定为准。
- 商用标准见 `docs/PRODUCT_STANDARD.md`，能力边界见 `docs/AI_CAPABILITIES.md`。

## 作者

Anastasia Wells · GitHub @wuAnastasia Wells105-jpg · VictoriaParrett@outlook.com
