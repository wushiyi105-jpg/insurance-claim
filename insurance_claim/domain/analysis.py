"""医保核算的确定性计算层：目录归类、起付线、比例、封顶与资料缺口。"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

CENTS = Decimal("0.01")
SCHEMA_VERSION = "0.2"
ARTIFACT_KIND = "逐笔报销说明单"
MODEL_TASK = "识别目录或待遇条件的资料缺口，按核算明细生成待核实报销说明"

CLASS_A = "甲类"
CLASS_B = "乙类"
CLASS_C = "丙类"
CLASSES = (CLASS_A, CLASS_B, CLASS_C)
CATALOG_STATES = ("在目录", "不在目录", "待确认")
VISIT_TYPES = ("住院", "门诊", "门特")

BAND_FULL = "full"
BAND_PARTIAL = "partial"
BAND_SELF = "self_pay"
BAND_PENDING = "pending"
BAND_LABELS = {
    BAND_FULL: "全额计入",
    BAND_PARTIAL: "先行自付后计入",
    BAND_SELF: "全自费",
    BAND_PENDING: "暂不计入",
}

GAP_DOCUMENT = "document"
GAP_CATALOG_PENDING = "catalog_pending"
GAP_CATALOG_CODE = "catalog_code"
GAP_TOTALS = "totals"
GAP_DESIGNATED = "designated"
GAP_LABELS = {
    GAP_DOCUMENT: "资料缺失",
    GAP_CATALOG_PENDING: "目录归属待确认",
    GAP_CATALOG_CODE: "目录编码缺失",
    GAP_TOTALS: "金额勾稽不一致",
    GAP_DESIGNATED: "定点资格待核实",
}

SEVERITY_BLOCKING = "blocking"
SEVERITY_ADVISORY = "advisory"

STATUS_READY = "可提交"
STATUS_DOCS = "待补件"
STATUS_DEDUCTIBLE = "未达起付线"

OWNERS = ("本人", "医院", "经办机构")


class CaseValidationError(ValueError):
    """Raised when the input case is incomplete or internally inconsistent."""


def sha256_value(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def money(value: Any, field: str = "amount") -> Decimal:
    try:
        amount = Decimal(str(value))
    except Exception as exc:  # noqa: BLE001 - decimal raises several types
        raise CaseValidationError(f"{field} 必须是数字") from exc
    if amount != amount.quantize(CENTS) and abs(amount) < Decimal("1000000000"):
        if amount.as_tuple().exponent < -2:
            raise CaseValidationError(f"{field} 最多两位小数")
    return amount.quantize(CENTS, rounding=ROUND_HALF_UP)


def percent_text(ratio: Decimal) -> str:
    value = (ratio * Decimal("100")).quantize(Decimal("0.01"))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CaseValidationError(f"{field} 必须是非空字符串")
    return value.strip()


def _flag(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise CaseValidationError(f"{field} 必须是 true 或 false")
    return value


def _object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CaseValidationError(f"{field} 必须是对象")
    return value


def _array(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list) or not value:
        raise CaseValidationError(f"{field} 必须是非空数组")
    return value


def _iso_date(value: Any, field: str) -> date:
    text = _text(value, field)
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise CaseValidationError(f"{field} 必须是 YYYY-MM-DD") from exc


def _ratio(value: Any, field: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise CaseValidationError(f"{field} 必须在 0 到 1 之间")
    try:
        ratio = Decimal(str(value))
    except Exception as exc:  # noqa: BLE001 - decimal raises several types
        raise CaseValidationError(f"{field} 必须是数字") from exc
    if ratio <= 0 or ratio > 1:
        raise CaseValidationError(f"{field} 必须在 0 到 1 之间")
    return ratio


def validate_case(case: dict[str, Any]) -> dict[str, Any]:
    """校验并归一化输入，所有后续计算只看这里返回的结构。"""
    case = _object(case, "case")
    normalized: dict[str, Any] = {
        "case_id": _text(case.get("case_id"), "case_id"),
        "title": _text(case.get("title"), "title"),
        "context": _text(case.get("context"), "context"),
        "claim_date": _iso_date(case.get("claim_date"), "claim_date").isoformat(),
        "synthetic": _flag(case.get("synthetic"), "synthetic"),
    }

    policy = _object(case.get("policy"), "policy")
    deductible_raw = _object(policy.get("deductible_by_level"), "policy.deductible_by_level")
    ratio_raw = _object(policy.get("ratio_by_level"), "policy.ratio_by_level")
    if not deductible_raw or not ratio_raw:
        raise CaseValidationError("policy 的起付线与比例表不能为空")
    if set(deductible_raw) != set(ratio_raw):
        raise CaseValidationError("起付线表与比例表的医院级别必须一致")
    deductibles = {
        str(level): float(money(value, f"policy.deductible_by_level.{level}"))
        for level, value in deductible_raw.items()
    }
    if any(value < 0 for value in deductibles.values()):
        raise CaseValidationError("起付线不能为负")
    ratios = {
        str(level): str(_ratio(value, f"policy.ratio_by_level.{level}"))
        for level, value in ratio_raw.items()
    }
    normalized["policy"] = {
        "name": _text(policy.get("name"), "policy.name"),
        "insurance_type": _text(policy.get("insurance_type"), "policy.insurance_type"),
        "region": _text(policy.get("region"), "policy.region"),
        "effective_from": _iso_date(
            policy.get("effective_from"), "policy.effective_from"
        ).isoformat(),
        "effective_to": _iso_date(policy.get("effective_to"), "policy.effective_to").isoformat(),
        "annual_cap": float(money(policy.get("annual_cap"), "policy.annual_cap")),
        "class_b_self_pay_ratio": str(
            _ratio(policy.get("class_b_self_pay_ratio"), "policy.class_b_self_pay_ratio")
        ),
        "deductible_by_level": deductibles,
        "ratio_by_level": ratios,
        "designated": _flag(policy.get("designated"), "policy.designated"),
    }

    claim = _object(case.get("claim"), "claim")
    visit_type = _text(claim.get("visit_type"), "claim.visit_type")
    if visit_type not in VISIT_TYPES:
        raise CaseValidationError(f"claim.visit_type 必须是 {'/'.join(VISIT_TYPES)}")
    ytd_paid_raw = claim.get("ytd_deductible_paid", {})
    ytd_paid = _object(ytd_paid_raw, "claim.ytd_deductible_paid")
    normalized["claim"] = {
        "claim_id": _text(claim.get("claim_id"), "claim.claim_id"),
        "visit_type": visit_type,
        "hospital_level": _text(claim.get("hospital_level"), "claim.hospital_level"),
        "hospital_name": _text(claim.get("hospital_name"), "claim.hospital_name"),
        "service_date": _iso_date(claim.get("service_date"), "claim.service_date").isoformat(),
        "invoice_total": float(money(claim.get("invoice_total"), "claim.invoice_total")),
        "ytd_reimbursed": float(money(claim.get("ytd_reimbursed", 0), "claim.ytd_reimbursed")),
        "ytd_deductible_paid": {
            str(level): float(money(value, f"claim.ytd_deductible_paid.{level}"))
            for level, value in ytd_paid.items()
        },
    }
    if normalized["claim"]["hospital_level"] not in normalized["policy"]["deductible_by_level"]:
        raise CaseValidationError("claim.hospital_level 不在待遇表的医院级别中")

    patient = _object(case.get("patient"), "patient")
    normalized["patient"] = {
        "name_masked": _text(patient.get("name_masked"), "patient.name_masked"),
        "insurance_no_masked": _text(
            patient.get("insurance_no_masked"), "patient.insurance_no_masked"
        ),
        "insurance_type": _text(patient.get("insurance_type"), "patient.insurance_type"),
    }

    items: list[dict[str, Any]] = []
    seen_items: set[str] = set()
    for index, raw in enumerate(_array(case.get("items"), "items")):
        item = _object(raw, f"items[{index}]")
        item_id = _text(item.get("item_id"), f"items[{index}].item_id")
        if item_id in seen_items:
            raise CaseValidationError(f"items[{index}].item_id 重复：{item_id}")
        seen_items.add(item_id)
        category = _text(item.get("category"), f"items[{index}].category")
        if category not in CLASSES:
            raise CaseValidationError(f"items[{index}].category 必须是 {'/'.join(CLASSES)}")
        catalog_status = _text(item.get("catalog_status"), f"items[{index}].catalog_status")
        if catalog_status not in CATALOG_STATES:
            raise CaseValidationError(
                f"items[{index}].catalog_status 必须是 {'/'.join(CATALOG_STATES)}"
            )
        code = item.get("catalog_code")
        if code is not None and not isinstance(code, str):
            raise CaseValidationError(f"items[{index}].catalog_code 必须是字符串或 null")
        amount = money(item.get("amount"), f"items[{index}].amount")
        if amount < 0:
            raise CaseValidationError(f"items[{index}].amount 不能为负")
        items.append(
            {
                "item_id": item_id,
                "name": _text(item.get("name"), f"items[{index}].name"),
                "category": category,
                "catalog_status": catalog_status,
                "catalog_code": code.strip() if isinstance(code, str) and code.strip() else None,
                "amount": float(amount),
            }
        )
    normalized["items"] = items

    documents: list[dict[str, Any]] = []
    seen_docs: set[str] = set()
    for index, raw in enumerate(_array(case.get("documents"), "documents")):
        doc = _object(raw, f"documents[{index}]")
        doc_id = _text(doc.get("doc_id"), f"documents[{index}].doc_id")
        if doc_id in seen_docs:
            raise CaseValidationError(f"documents[{index}].doc_id 重复：{doc_id}")
        seen_docs.add(doc_id)
        documents.append(
            {
                "doc_id": doc_id,
                "name": _text(doc.get("name"), f"documents[{index}].name"),
                "required": _flag(doc.get("required"), f"documents[{index}].required"),
                "present": _flag(doc.get("present"), f"documents[{index}].present"),
            }
        )
    normalized["documents"] = documents

    sources: list[dict[str, Any]] = []
    for index, raw in enumerate(_array(case.get("sources"), "sources")):
        source = _object(raw, f"sources[{index}]")
        sources.append(
            {
                "name": _text(source.get("name"), f"sources[{index}].name"),
                "version": _text(source.get("version"), f"sources[{index}].version"),
                "effective_from": _iso_date(
                    source.get("effective_from"), f"sources[{index}].effective_from"
                ).isoformat(),
                "note": str(source.get("note", "")).strip(),
            }
        )
    normalized["sources"] = sources
    return normalized


def _band(category: str, catalog_status: str) -> str:
    if catalog_status == "待确认":
        return BAND_PENDING
    if catalog_status == "不在目录":
        return BAND_SELF
    if category == CLASS_A:
        return BAND_FULL
    if category == CLASS_B:
        return BAND_PARTIAL
    return BAND_SELF


def _item_row(item: dict[str, Any], class_b_ratio: Decimal) -> dict[str, Any]:
    amount = Decimal(str(item["amount"]))
    band = _band(item["category"], item["catalog_status"])
    if band == BAND_FULL:
        includable, self_pay = amount, Decimal("0.00")
        reason = "属于甲类且在目录内，全额计入报销基数"
    elif band == BAND_PARTIAL:
        self_pay = (amount * class_b_ratio).quantize(CENTS, rounding=ROUND_HALF_UP)
        includable = amount - self_pay
        reason = (
            f"属于乙类，先自付 {percent_text(class_b_ratio)}% 即 {self_pay:.2f} 元，"
            f"余额 {includable:.2f} 元计入报销基数"
        )
    elif band == BAND_PENDING:
        includable, self_pay = Decimal("0.00"), Decimal("0.00")
        reason = "目录状态待确认，本次暂不计入报销基数，补齐目录依据后复核"
    else:
        includable, self_pay = Decimal("0.00"), amount
        reason = "属于丙类或不在目录内，全额自费，不计入报销基数"
    return {
        "item_id": item["item_id"],
        "name": item["name"],
        "category": item["category"],
        "catalog_status": item["catalog_status"],
        "catalog_code": item["catalog_code"],
        "amount": float(amount),
        "band": band,
        "band_label": BAND_LABELS[band],
        "includable_amount": float(includable),
        "self_pay_amount": float(self_pay),
        "reason": reason,
    }


def _build_gaps(
    normalized: dict[str, Any],
    rows: list[dict[str, Any]],
    totals: dict[str, Any],
) -> list[dict[str, Any]]:
    gaps: list[dict[str, Any]] = []
    for doc in normalized["documents"]:
        if doc["required"] and not doc["present"]:
            gaps.append(
                {
                    "type": GAP_DOCUMENT,
                    "severity": SEVERITY_BLOCKING,
                    "title": f"缺少{doc['name']}",
                    "detail": f"{doc['name']}是必需资料，缺件时无法完成受理与核定。",
                    "related_ids": [doc["doc_id"]],
                    "impact_amount": 0.0,
                }
            )
    for row in rows:
        if row["band"] == BAND_PENDING:
            gaps.append(
                {
                    "type": GAP_CATALOG_PENDING,
                    "severity": SEVERITY_BLOCKING,
                    "title": f"{row['name']}目录归属待确认",
                    "detail": (
                        f"该笔 {row['amount']:.2f} 元的目录归属与先行自付比例尚无依据，"
                        "本次按暂不计入处理。"
                    ),
                    "related_ids": [row["item_id"]],
                    "impact_amount": row["amount"],
                }
            )
    for row in rows:
        if row["catalog_status"] == "在目录" and not row["catalog_code"]:
            gaps.append(
                {
                    "type": GAP_CATALOG_CODE,
                    "severity": SEVERITY_ADVISORY,
                    "title": f"{row['name']}缺少目录编码",
                    "detail": (
                        f"该笔按{row['category']}在目录处理，但缺少目录编码，"
                        "无法核对类别与先行自付比例是否准确。"
                    ),
                    "related_ids": [row["item_id"]],
                    "impact_amount": 0.0,
                }
            )
    if not totals["totals_match"]:
        gaps.append(
            {
                "type": GAP_TOTALS,
                "severity": SEVERITY_BLOCKING,
                "title": "明细合计与发票金额不一致",
                "detail": (
                    f"逐笔合计 {totals['gross_total']:.2f} 元，发票金额 "
                    f"{totals['invoice_total']:.2f} 元，"
                    f"相差 {abs(totals['totals_difference']):.2f} 元。"
                ),
                "related_ids": [],
                "impact_amount": abs(totals["totals_difference"]),
            }
        )
    if not normalized["policy"]["designated"]:
        gaps.append(
            {
                "type": GAP_DESIGNATED,
                "severity": SEVERITY_BLOCKING,
                "title": "就诊机构非定点",
                "detail": "待遇表仅适用于定点医疗机构，本次需先核实定点资格。",
                "related_ids": [],
                "impact_amount": 0.0,
            }
        )
    for index, gap in enumerate(gaps, start=1):
        gap["gap_id"] = f"G{index:02d}"
        gap["type_label"] = GAP_LABELS[gap["type"]]
    return gaps


def _build_checks(
    normalized: dict[str, Any],
    totals: dict[str, Any],
    settlement: dict[str, Any],
    gaps: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    policy = normalized["policy"]
    claim = normalized["claim"]
    service_date = date.fromisoformat(claim["service_date"])
    in_period = date.fromisoformat(policy["effective_from"]) <= service_date <= date.fromisoformat(
        policy["effective_to"]
    )
    missing_docs = [gap for gap in gaps if gap["type"] == GAP_DOCUMENT]
    catalog_gaps = [gap for gap in gaps if gap["type"] in (GAP_CATALOG_PENDING, GAP_CATALOG_CODE)]

    def check(check_id: str, label: str, passed: bool, detail: str) -> dict[str, Any]:
        return {
            "check_id": check_id,
            "label": label,
            "status": "pass" if passed else "fail",
            "detail": detail,
        }

    return [
        check(
            "K1",
            "参保类型与待遇表一致",
            normalized["patient"]["insurance_type"] == policy["insurance_type"],
            f"参保类型 {normalized['patient']['insurance_type']}，待遇表适用 "
            f"{policy['insurance_type']}。",
        ),
        check(
            "K2",
            "就诊日期在待遇有效期内",
            in_period,
            f"就诊日期 {claim['service_date']}，待遇有效期 "
            f"{policy['effective_from']} 至 {policy['effective_to']}。",
        ),
        check(
            "K3",
            "定点医疗机构",
            policy["designated"],
            "待遇表要求定点机构，需按结算机构资质核对。"
            if policy["designated"]
            else "输入标注为非定点机构。",
        ),
        check(
            "K4",
            "明细与发票金额勾稽",
            totals["totals_match"],
            f"逐笔合计 {totals['gross_total']:.2f} 元，发票 {totals['invoice_total']:.2f} 元。",
        ),
        check(
            "K5",
            "本次费用达到起付线",
            settlement["policy_scope_amount"] > 0,
            f"计入基数 {totals['includable_base']:.2f} 元，本次应扣起付线 "
            f"{settlement['deductible_this_claim']:.2f} 元。",
        ),
        check(
            "K6",
            "年度封顶额度未用尽",
            not settlement["cap_limited"],
            f"年度封顶 {policy['annual_cap']:.2f} 元，已报 {claim['ytd_reimbursed']:.2f} 元，"
            f"剩余 {settlement['cap_remaining']:.2f} 元。",
        ),
        check(
            "K7",
            "必需资料齐全",
            not missing_docs,
            "必需资料全部在件。" if not missing_docs else f"缺 {len(missing_docs)} 份必需资料。",
        ),
        check(
            "K8",
            "目录依据完整",
            not catalog_gaps,
            "全部计费项目均有目录依据。"
            if not catalog_gaps
            else f"{len(catalog_gaps)} 项目录依据待补。",
        ),
    ]


def build_hard_facts(normalized: dict[str, Any]) -> dict[str, Any]:
    policy = normalized["policy"]
    claim = normalized["claim"]
    level = claim["hospital_level"]
    class_b_ratio = Decimal(policy["class_b_self_pay_ratio"])
    rows = [_item_row(item, class_b_ratio) for item in normalized["items"]]

    gross = sum((Decimal(str(row["amount"])) for row in rows), Decimal("0.00")).quantize(CENTS)
    invoice_total = Decimal(str(claim["invoice_total"]))
    difference = (gross - invoice_total).quantize(CENTS, rounding=ROUND_HALF_UP)
    includable_base = sum((Decimal(str(row["includable_amount"])) for row in rows), Decimal("0.00"))
    class_b_self_pay = sum(
        (Decimal(str(row["self_pay_amount"])) for row in rows if row["band"] == BAND_PARTIAL),
        Decimal("0.00"),
    ).quantize(CENTS)
    self_pay_total = sum(
        (Decimal(str(row["self_pay_amount"])) for row in rows if row["band"] == BAND_SELF),
        Decimal("0.00"),
    ).quantize(CENTS)
    pending_total = sum(
        (Decimal(str(row["amount"])) for row in rows if row["band"] == BAND_PENDING),
        Decimal("0.00"),
    ).quantize(CENTS)
    class_totals: dict[str, float] = {}
    for label in CLASSES:
        class_totals[label] = float(
            sum(
                (
                    Decimal(str(row["amount"]))
                    for row in rows
                    if row["category"] == label and row["band"] != BAND_PENDING
                ),
                Decimal("0.00"),
            )
        )
    class_totals["待确认"] = float(pending_total)

    totals = {
        "gross_total": float(gross),
        "invoice_total": float(invoice_total),
        "totals_difference": float(difference),
        "totals_match": abs(difference) <= CENTS,
        "class_totals": class_totals,
        "includable_base": float(includable_base),
        "class_b_self_pay": float(class_b_self_pay),
        "self_pay_total": float(self_pay_total),
        "pending_total": float(pending_total),
        "class_b_self_pay_percent": float(percent_text(class_b_ratio)),
    }

    deductible_applicable = Decimal(str(policy["deductible_by_level"][level]))
    deductible_already = Decimal(str(claim["ytd_deductible_paid"].get(level, 0)))
    deductible_this = max(
        Decimal("0.00"), deductible_applicable - deductible_already
    ).quantize(CENTS)
    deductible_charged = min(deductible_this, includable_base).quantize(CENTS)
    deductible_unmet = deductible_this > includable_base
    policy_scope = max(Decimal("0.00"), includable_base - deductible_this).quantize(CENTS)
    ratio = Decimal(policy["ratio_by_level"][level])
    calculated = (policy_scope * ratio).quantize(CENTS, rounding=ROUND_HALF_UP)
    cap = Decimal(str(policy["annual_cap"]))
    ytd_reimbursed = Decimal(str(claim["ytd_reimbursed"]))
    cap_remaining = max(Decimal("0.00"), cap - ytd_reimbursed).quantize(CENTS)
    cap_limited = calculated > cap_remaining
    reimbursement = min(calculated, cap_remaining).quantize(CENTS)
    coinsurance = (policy_scope * (Decimal("1") - ratio)).quantize(CENTS, rounding=ROUND_HALF_UP)
    cap_excess = (calculated - reimbursement).quantize(CENTS) if cap_limited else Decimal("0.00")
    patient_share = (gross - reimbursement).quantize(CENTS)

    settlement = {
        "deductible_applicable": float(deductible_applicable),
        "deductible_already_paid": float(deductible_already),
        "deductible_this_claim": float(deductible_this),
        "deductible_charged": float(deductible_charged),
        "deductible_unmet": deductible_unmet,
        "policy_scope_amount": float(policy_scope),
        "ratio_percent": float(percent_text(ratio)),
        "calculated_reimbursement": float(calculated),
        "cap_remaining": float(cap_remaining),
        "cap_limited": cap_limited,
        "cap_excess": float(cap_excess),
        "reimbursement": float(reimbursement),
        "coinsurance_self_pay": float(coinsurance),
        "patient_share": float(patient_share),
    }

    breakdown = [
        {
            "key": "deductible",
            "label": "起付线自付",
            "amount": float(deductible_charged),
            "note": f"{level}起付线 {deductible_applicable:.2f} 元，年内已付 "
            f"{deductible_already:.2f} 元，本次扣 {deductible_charged:.2f} 元。",
        },
        {
            "key": "class_b",
            "label": "乙类先行自付",
            "amount": float(class_b_self_pay),
            "note": f"乙类项目按 {percent_text(class_b_ratio)}% 先行自付。",
        },
        {
            "key": "self_pay",
            "label": "目录外与丙类自费",
            "amount": float(self_pay_total),
            "note": "丙类或不在目录内的项目全额自费。",
        },
        {
            "key": "pending",
            "label": "待确认暂不计入",
            "amount": float(pending_total),
            "note": "目录状态待确认的项目本次不参与计算，补齐依据后复核。",
        },
        {
            "key": "coinsurance",
            "label": "共付段个人自付",
            "amount": float(coinsurance),
            "note": f"政策范围内费用按 {percent_text(ratio)}% 报销后的个人承担部分。",
        },
    ]
    if cap_limited:
        breakdown.append(
            {
                "key": "cap_excess",
                "label": "超封顶未报",
                "amount": float(cap_excess),
                "note": "年度封顶剩余额度不足，超出部分本次不予支付。",
            }
        )

    gaps = _build_gaps(normalized, rows, totals)
    checks = _build_checks(normalized, totals, settlement, gaps)
    blocking = [gap["gap_id"] for gap in gaps if gap["severity"] == SEVERITY_BLOCKING]
    if blocking:
        claim_status = STATUS_DOCS
    elif deductible_unmet:
        claim_status = STATUS_DEDUCTIBLE
    else:
        claim_status = STATUS_READY

    breakdown_total = sum((Decimal(str(entry["amount"])) for entry in breakdown), Decimal("0.00"))
    if abs(breakdown_total - patient_share) > Decimal("0.02"):
        raise CaseValidationError(
            f"个人负担拆分不闭合：拆分合计 {breakdown_total:.2f}，个人负担 {patient_share:.2f}"
        )

    counts = {
        "items_total": len(rows),
        "items_full": sum(1 for row in rows if row["band"] == BAND_FULL),
        "items_partial": sum(1 for row in rows if row["band"] == BAND_PARTIAL),
        "items_self_pay": sum(1 for row in rows if row["band"] == BAND_SELF),
        "items_pending": sum(1 for row in rows if row["band"] == BAND_PENDING),
        "documents_total": len(normalized["documents"]),
        "documents_present": sum(1 for doc in normalized["documents"] if doc["present"]),
        "documents_missing": sum(
            1 for doc in normalized["documents"] if doc["required"] and not doc["present"]
        ),
        "gaps_total": len(gaps),
        "gaps_blocking": len(blocking),
        "checks_total": len(checks),
        "checks_failed": sum(1 for check in checks if check["status"] == "fail"),
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": normalized["case_id"],
        "title": normalized["title"],
        "claim_date": normalized["claim_date"],
        "synthetic": normalized["synthetic"],
        "patient": normalized["patient"],
        "policy": {
            "name": policy["name"],
            "insurance_type": policy["insurance_type"],
            "region": policy["region"],
            "effective_from": policy["effective_from"],
            "effective_to": policy["effective_to"],
            "annual_cap": policy["annual_cap"],
            "deductible": policy["deductible_by_level"][level],
            "ratio_percent": float(percent_text(Decimal(policy["ratio_by_level"][level]))),
            "class_b_self_pay_percent": float(percent_text(class_b_ratio)),
            "hospital_level": level,
            "designated": policy["designated"],
        },
        "claim": {
            "claim_id": claim["claim_id"],
            "visit_type": claim["visit_type"],
            "hospital_name": claim["hospital_name"],
            "service_date": claim["service_date"],
            "invoice_total": claim["invoice_total"],
            "ytd_reimbursed": claim["ytd_reimbursed"],
        },
        "items": rows,
        "totals": totals,
        "settlement": settlement,
        "breakdown": breakdown,
        "checks": checks,
        "gaps": gaps,
        "blocking_gap_ids": blocking,
        "claim_status": claim_status,
        "counts": counts,
    }


def build_candidates(facts: dict[str, Any]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    index = 0
    for row in facts["items"]:
        index += 1
        candidates.append(
            {
                "candidate_id": f"C{index:02d}",
                "kind": "item",
                "item_id": row["item_id"],
                "label": row["name"],
                "band": row["band"],
                "band_label": row["band_label"],
                "amount": row["amount"],
                "critical": row["amount"] >= 3000.0,
            }
        )
    for gap in facts["gaps"]:
        index += 1
        candidates.append(
            {
                "candidate_id": f"C{index:02d}",
                "kind": "gap",
                "gap_id": gap["gap_id"],
                "label": gap["title"],
                "severity": gap["severity"],
                "gap_type": gap["type"],
                "critical": gap["severity"] == SEVERITY_BLOCKING,
            }
        )
    return candidates


def build_evidence(
    normalized: dict[str, Any],
    facts: dict[str, Any],
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = [
        {
            "evidence_id": "E00",
            "kind": "case",
            "label": f"案件 {normalized['case_id']} 与参保信息",
            "value": {
                "case_id": normalized["case_id"],
                "insurance_type": normalized["patient"]["insurance_type"],
                "synthetic": normalized["synthetic"],
            },
        }
    ]
    counter = 0
    for row in facts["items"]:
        counter += 1
        evidence.append(
            {
                "evidence_id": f"E{counter:02d}",
                "kind": "item",
                "label": f"{row['name']}（{row['item_id']}）",
                "value": {
                    "amount": row["amount"],
                    "category": row["category"],
                    "catalog_status": row["catalog_status"],
                    "catalog_code": row["catalog_code"],
                    "band_label": row["band_label"],
                },
            }
        )
    item_evidence = {
        row["item_id"]: f"E{index:02d}" for index, row in enumerate(facts["items"], start=1)
    }
    for gap in facts["gaps"]:
        counter += 1
        evidence.append(
            {
                "evidence_id": f"E{counter:02d}",
                "kind": "gap",
                "label": f"{gap['gap_id']} · {gap['title']}",
                "value": {
                    "type": gap["type"],
                    "severity": gap["severity"],
                    "detail": gap["detail"],
                    "related": [
                        item_evidence[rid]
                        for rid in gap["related_ids"]
                        if rid in item_evidence
                    ],
                },
            }
        )
    gap_evidence = {
        gap["gap_id"]: f"E{index:02d}"
        for index, gap in enumerate(facts["gaps"], start=len(facts["items"]) + 1)
    }
    for source in normalized["sources"]:
        counter += 1
        evidence.append(
            {
                "evidence_id": f"E{counter:02d}",
                "kind": "source",
                "label": f"来源 {source['name']} {source['version']}",
                "value": {
                    "name": source["name"],
                    "version": source["version"],
                    "effective_from": source["effective_from"],
                },
            }
        )
    source_start = counter - len(normalized["sources"]) + 1
    source_ids = [f"E{index:02d}" for index in range(source_start, counter + 1)]

    for candidate in candidates:
        if candidate["kind"] == "item":
            allowed = [item_evidence[candidate["item_id"]], *source_ids]
        else:
            gap = next(gap for gap in facts["gaps"] if gap["gap_id"] == candidate["gap_id"])
            allowed = [gap_evidence[candidate["gap_id"]]]
            allowed += [item_evidence[rid] for rid in gap["related_ids"] if rid in item_evidence]
            allowed += source_ids
        candidate["allowed_evidence_ids"] = allowed
    return evidence


def build_model_input(facts: dict[str, Any]) -> dict[str, Any]:
    return {
        "case_id": facts["case_id"],
        "claim_status": facts["claim_status"],
        "policy": facts["policy"],
        "claim": facts["claim"],
        "totals": facts["totals"],
        "settlement": facts["settlement"],
        "breakdown": facts["breakdown"],
        "checks": facts["checks"],
        "counts": facts["counts"],
        "items": [
            {
                "item_id": row["item_id"],
                "name": row["name"],
                "category": row["category"],
                "catalog_status": row["catalog_status"],
                "amount": row["amount"],
                "band": row["band"],
                "band_label": row["band_label"],
                "includable_amount": row["includable_amount"],
                "reason": row["reason"],
            }
            for row in facts["items"]
        ],
        "gaps": [
            {
                "gap_id": gap["gap_id"],
                "type": gap["type"],
                "type_label": gap["type_label"],
                "severity": gap["severity"],
                "title": gap["title"],
                "detail": gap["detail"],
                "related_ids": gap["related_ids"],
                "impact_amount": gap["impact_amount"],
            }
            for gap in facts["gaps"]
        ],
        "blocking_gap_ids": facts["blocking_gap_ids"],
        "allowed_owners": list(OWNERS),
    }


def build_draft(case: dict[str, Any]) -> dict[str, Any]:
    normalized = validate_case(case)
    facts = build_hard_facts(normalized)
    candidates = build_candidates(facts)
    evidence = build_evidence(normalized, facts, candidates)
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": normalized["case_id"],
        "status": "facts_ready",
        "stage": "stage_b",
        "artifact_kind": ARTIFACT_KIND,
        "model_task": MODEL_TASK,
        "input_sha256": sha256_value(normalized),
        "hard_facts_sha256": sha256_value(facts),
        "hard_facts": facts,
        "candidates": candidates,
        "critical_candidate_ids": [item["candidate_id"] for item in candidates if item["critical"]],
        "evidence": evidence,
        "source_refs": [
            {
                "name": source["name"],
                "version": source["version"],
                "effective_from": source["effective_from"],
            }
            for source in normalized["sources"]
        ],
        "model_input": build_model_input(facts),
        "notice": (
            "程序已完成目录归类、起付线、比例、封顶与资料缺口核算；"
            "正式说明必须由运行时模型在上述事实内生成，并经金额回溯与越权结论门禁后由用户确认。"
        ),
    }
