"""把已确认的核算结果渲染成可核对的 Markdown 说明单。"""

from __future__ import annotations

from typing import Any


def _money(value: Any) -> str:
    return f"{float(value):,.2f}"


def render_markdown(record: dict[str, Any]) -> str:
    facts = record["hard_facts"]
    review = record["review"]
    policy = facts["policy"]
    claim = facts["claim"]
    totals = facts["totals"]
    settlement = facts["settlement"]
    item_notes = {note["item_id"]: note for note in review["item_notes"]}
    gap_notes = {note["gap_id"]: note for note in review["gap_notes"]}

    lines: list[str] = []
    lines.append(f"# 逐笔报销说明单 · {facts['title']}")
    lines.append("")
    lines.append(f"- 案件编号：`{facts['case_id']}`")
    lines.append(f"- 就诊机构：{claim['hospital_name']}（{policy['hospital_level']}）")
    lines.append(f"- 就诊日期：{claim['service_date']}，类型：{claim['visit_type']}")
    lines.append(f"- 待遇版本：{policy['name']}")
    lines.append(f"- 核算结论：**{facts['claim_status']}**")
    if facts["synthetic"]:
        lines.append("- 数据性质：合成样例，不代表任何真实参保人记录")
    lines.append("")

    lines.append("## 一、结论摘要")
    lines.append("")
    lines.append(review["summary"])
    lines.append("")
    lines.append(
        f"本次费用合计 {_money(totals['gross_total'])} 元，计入报销基数 "
        f"{_money(totals['includable_base'])} 元，按 {settlement['ratio_percent']:.0f}% 计算可报 "
        f"{_money(settlement['reimbursement'])} 元，"
        f"个人负担 {_money(settlement['patient_share'])} 元。"
    )
    lines.append("")

    lines.append("## 二、待遇条件")
    lines.append("")
    lines.append(
        f"- 参保类型：{facts['patient']['insurance_type']}（{policy['region']}）"
    )
    lines.append(
        f"- 起付线：{policy['hospital_level']} {_money(policy['deductible'])} 元；"
        f"报销比例：{settlement['ratio_percent']:.0f}%；年度封顶：{_money(policy['annual_cap'])} 元"
    )
    lines.append(
        f"- 乙类先行自付：{policy['class_b_self_pay_percent']:.0f}%；"
        f"年内已报：{_money(claim['ytd_reimbursed'])} 元；封顶剩余："
        f"{_money(settlement['cap_remaining'])} 元"
    )
    lines.append("")

    lines.append("## 三、费用构成")
    lines.append("")
    lines.append("| 分类 | 金额（元） |")
    lines.append("| --- | ---: |")
    for label, amount in totals["class_totals"].items():
        lines.append(f"| {label} | {_money(amount)} |")
    lines.append(f"| 合计 | {_money(totals['gross_total'])} |")
    lines.append("")

    lines.append("## 四、逐笔明细")
    lines.append("")
    lines.append("| 编号 | 项目 | 分类 | 目录 | 金额（元） | 分档 | 计入基数（元） |")
    lines.append("| --- | --- | --- | --- | ---: | --- | ---: |")
    for row in facts["items"]:
        code = row["catalog_code"] or "—"
        lines.append(
            f"| {row['item_id']} | {row['name']} | {row['category']} | "
            f"{row['catalog_status']}（{code}） | {_money(row['amount'])} | "
            f"{row['band_label']} | {_money(row['includable_amount'])} |"
        )
    lines.append("")

    lines.append("## 五、结算过程")
    lines.append("")
    lines.append(
        f"1. 计入基数 = 甲类全额 + 乙类扣除先行自付 = "
        f"{_money(totals['includable_base'])} 元。"
    )
    lines.append(
        f"2. 本次应扣起付线 {_money(settlement['deductible_this_claim'])} 元"
        f"（待遇 {_money(settlement['deductible_applicable'])} 元，年内已付 "
        f"{_money(settlement['deductible_already_paid'])} 元）。"
    )
    lines.append(
        f"3. 政策范围内费用 = {_money(settlement['policy_scope_amount'])} 元，"
        f"按 {settlement['ratio_percent']:.0f}% 计得可报 "
        f"{_money(settlement['calculated_reimbursement'])} 元。"
    )
    cap_note = (
        f"本次超封顶 {_money(settlement['cap_excess'])} 元不予支付"
        if settlement["cap_limited"]
        else "本次未触及封顶"
    )
    lines.append(
        f"4. 年度封顶剩余 {_money(settlement['cap_remaining'])} 元，{cap_note}，"
        f"实报 {_money(settlement['reimbursement'])} 元。"
    )
    lines.append("")

    lines.append("## 六、个人负担拆分")
    lines.append("")
    lines.append("| 项目 | 金额（元） | 说明 |")
    lines.append("| --- | ---: | --- |")
    for entry in facts["breakdown"]:
        lines.append(f"| {entry['label']} | {_money(entry['amount'])} | {entry['note']} |")
    lines.append(f"| 合计 | {_money(settlement['patient_share'])} | 个人负担合计 |")
    lines.append("")

    lines.append("## 七、待遇条件核对")
    lines.append("")
    lines.append("| 编号 | 核对项 | 结果 | 说明 |")
    lines.append("| --- | --- | --- | --- |")
    for check in facts["checks"]:
        mark = "通过" if check["status"] == "pass" else "不通过"
        lines.append(f"| {check['check_id']} | {check['label']} | {mark} | {check['detail']} |")
    lines.append("")

    lines.append("## 八、资料与目录缺口")
    lines.append("")
    if not facts["gaps"]:
        lines.append("本轮未发现缺口。")
    else:
        lines.append("| 编号 | 类型 | 级别 | 说明 | 影响金额（元） |")
        lines.append("| --- | --- | --- | --- | ---: |")
        for gap in facts["gaps"]:
            level = "阻断" if gap["severity"] == "blocking" else "提示"
            lines.append(
                f"| {gap['gap_id']} | {gap['type_label']} | {level} | {gap['detail']} | "
                f"{_money(gap['impact_amount'])} |"
            )
    lines.append("")

    lines.append("## 九、逐笔白话说明")
    lines.append("")
    for row in facts["items"]:
        note = item_notes.get(row["item_id"])
        if not note:
            continue
        lines.append(
            f"- **{row['item_id']} {row['name']}**（{row['band_label']}，"
            f"{_money(row['amount'])} 元）：{note['note']}"
        )
    lines.append("")

    lines.append("## 十、缺口影响与补件办法")
    lines.append("")
    for gap in facts["gaps"]:
        note = gap_notes.get(gap["gap_id"])
        if not note:
            continue
        lines.append(
            f"- **{gap['gap_id']} {gap['title']}**：{note['impact']}"
            f" 补件或核实：{note['how_to_fix']}"
        )
    lines.append("")

    edited = record.get("edited") and record.get("edit_log")
    heading = "## 十一、待办行动清单（已人工改写）" if edited else "## 十一、待办行动清单"
    lines.append(heading)
    lines.append("")
    for action in review["actions"]:
        lines.append(
            f"{action['priority']}. [{action['owner']}] {action['text']}"
            f"（关联：{'、'.join(action['related_ids'])}）"
        )
    if edited:
        lines.append("")
        lines.append("改写记录：")
        lines.append("")
        lines.append("| 行动 | 原文 | 现文 |")
        lines.append("| --- | --- | --- |")
        for entry in record["edit_log"]:
            lines.append(f"| {entry['action_id']} | {entry['before']} | {entry['after']} |")
    lines.append("")

    lines.append("## 十二、来源与版本")
    lines.append("")
    for source in record["source_refs"]:
        lines.append(
            f"- {source['name']}，版本 {source['version']}，自 {source['effective_from']} 生效"
        )
    lines.append("")

    lines.append("## 十三、程序与模型分工")
    lines.append("")
    lines.append(
        "程序负责：目录归类、乙类先行自付、起付线、报销比例、年度封顶、个人负担拆分、"
        "资料与目录缺口判定、金额勾稽。模型负责：在程序结论内写逐笔白话说明、解释缺口影响、"
        "给出补件办法与行动清单。任何金额与分档都不允许模型改写，一切改写过的行动文本都会重跑门禁。"
    )
    lines.append("")

    lines.append("## 十四、边界")
    lines.append("")
    lines.append(
        "本单是核算复核工具，不构成报销资格终审或支付承诺，实际支付以经办机构核定为准。"
        "比例、起付线、封顶与目录类别全部取自输入材料标注的版本；合成样例不代表任何真实机构标准。"
    )
    lines.append("")
    lines.append(
        f"摘要：input `{record['input_sha256']}`，hard `{record['hard_facts_sha256']}`，"
        f"model `{record['model_output_sha256']}`，final `{record['final_output_sha256']}`。"
    )
    lines.append("")
    return "\n".join(lines)
