# Changelog

## 0.4.0 - 2026-12-12

- 只读工具 7 个，观测 SHA；tool-or-final 规划最多 5 步，确认时重跑规划并重放工具。
- `run_agent_review` 四能力落位，返回 stage=agent、plan、capabilities、explanation。
- BYOK 设置（`INSURANCE_CLAIM_DB`、Key 尾四位、探测/清除）、7 页 UI、CLI `agent`。
- 新增 `/api/agent`、`/api/stats`、settings 端点；旧 `/api/review` 与 index 兼容。
- 版本 0.4.0，测试新增 agent 路径 4 例。


## 0.2.0 - 2026-12-10

- 程序侧：目录归类（甲/乙/丙/不在目录/待确认）、乙类先行自付、按级别起付线与年内已付抵扣、报销比例、年度封顶、个人负担六项拆分并强制闭合。
- 待遇条件核对 K1–K8 与缺口 G：必需资料缺失、目录待确认、目录编码缺失、发票与明细不一致、非定点机构，带阻断/提示级别与影响金额。
- 候选 18 个（14 项 + 4 缺口）、证据 21 条，每个候选带授权证据子集。
- 运行时 OpenAI 兼容模型生成 summary / item_notes / gap_notes / actions，七类门禁：键集、逐笔覆盖、分档不下调、缺口全覆盖、行动结构与阻断覆盖、数字逐字回溯、承诺/越权/造假措辞拦截。
- 行动文本可改写，改后重跑同一套门禁，`edit_log` 留痕；确认时重算硬事实并核对输入/硬事实/模型输出三段摘要，SQLite 按 (case_id, input_sha256) 幂等。
- CLI 六命令与三步 Web 工作台，JSON/Markdown 导出。
- CI 双版本矩阵、wheel 外置安装冒烟、未配置模型显式失败、Web 启动冒烟与合成证据上传。

## 0.1.0 - 2026-12-10

- 阶段 A 原创骨架、输入样例、契约测试与基础 CI。
