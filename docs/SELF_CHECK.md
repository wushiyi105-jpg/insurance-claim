# 阶段 C 自检（v0.4.0）

- 批次 `next40-20261210`；第 8 项 `insurance-claim`
- 自评 **85/100**；扣分见文末
- 同 SHA CI 与最终 SHA 见交付报告

## 一、模型真实参与核心任务

- `run_agent_review` → `plan.run_plan`：模型每轮只决定查一个只读工具或 final，最多 5 步。
- 合成 HTTP 实测 4 步 3 工具：`claim_profile` → `item_detail(I01)` → `gap_detail(G01)` → final。
- 模型不能改写金额、分档、起付线与缺口级别；final 仍走 `validate_model_output`。

## 二、独立接任务/执行/返回

- CLI `agent` 一单一返回；Web `/api/agent` 返回 `review_ready`，确认时重算核算、重跑规划、重放工具观测、核对三段 SHA。
- 合成 HTTP：7 路由 200；intake 14 项/3 自费/4 缺口（3 阻断）；agent 4 步 3 工具；confirm 200；JSON 42,379B、MD 10,546B；坏输入 422。

## 三、多页 UI 与 BYOK

- 7 页：`/`、`/app`、`/records`、`/records/{id}`、`/assistant`、`/settings/ai`、`/help`。
- CDP 实测 1280 与 390：工作台 390/390，详情 390/390，无横向溢出。
- BYOK `••••9999`、探测 502、清除成功。

## 四、可靠性与门禁

- 工具参数严格；未知工具、缺参、多参、非字符串拒绝并记失败步。
- final 先行拒绝；确认重放每个成功工具并比对观测 SHA，篡改即拒绝。
- 网络错误重试 1 次；HTTP 错误、外壳缺失、非 JSON、非对象分别报错；未配置模型 503。

## 五、文档与证据

- README、CHANGELOG、AI_CAPABILITIES、BUILD_STATUS、PAGES、SELF_CHECK。
- 7 张截图；证据目录含 JUnit 与合成 HTTP 证据。

## 扣分

- 未做真实模型人工抽查（仅合成 HTTP，−5）。
- 未截图演示行动文本编辑（−5）。
- 桌面详情 `scrollWidth=1265`（小于 1280），无溢出但非整宽（−5）。

## 复现

```powershell
ruff check .
py -3.12 -m compileall -q insurance_claim tests
py -3.12 D:\agent-portfolio\.tmp\ic_smoke.py
```
