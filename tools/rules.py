# -*- coding: utf-8 -*-
"""规则引擎与质量闸门。

职责边界：
  1) scan_document_rules  —— 轨道 A：可穷举的硬红线（关联交易、名单、必备要素、勾稽、禁用表述）
  2) cross_validate_citations —— 轨道 C：引用条款版本时效交叉验证
  3) verify_diagnosis    —— 审查侧闸门：五元组完整性 + 依据可核验 + 条款现行有效 + 页码可定位
  4) check_report        —— 报送侧闸门：必填 / 数值区间 / 明细合计≡汇总 / 格式

规则只做确定性判断，不对“合规结论”承担语义判断职责。
"""

import re

from config import RELATED_PARTY_AMOUNT, RELATED_PARTY_RATIO
from tools import retrieval


def _basis(reg_ids):
    mapping = retrieval.regs_map()
    basis = []
    for reg_id in reg_ids:
        clause = mapping.get(reg_id)
        if not clause:
            continue
        basis.append({
            "reg_id": clause["reg_id"],
            "doc_title": clause["doc_title"],
            "clause_no": clause["clause_no"],
            "status": clause["status"],
            "version": clause.get("version", ""),
        })
    return basis


def _finding(idx, track, ftype, level, page, title, detail, reg_ids, suggestion, scope, evidence=""):
    return {
        "finding_id": "F-%s-%02d" % (track, idx),
        "source_track": track,
        "type": ftype,
        "level": level,
        "page": page,
        "title": title,
        "detail": detail,
        "basis": _basis(reg_ids),
        "suggestion": suggestion,
        "scope": scope,
        "evidence": evidence,
    }


def _pages_map(parsed):
    return {int(page["page"]): page.get("text", "") for page in parsed.get("pages", [])}


def _snippet(text, keyword, width=42):
    pos = text.find(keyword)
    if pos < 0:
        return text[:width * 2].replace("\n", " ")
    start = max(0, pos - width)
    end = min(len(text), pos + len(keyword) + width)
    return ("……" if start > 0 else "") + text[start:end].replace("\n", " ") + ("……" if end < len(text) else "")


def scan_document_rules(doc, parsed):
    findings = []
    meta = doc.get("meta", {})
    pages = _pages_map(parsed)
    page_count = max(pages) if pages else 1
    idx = 1

    # A1 关联交易披露与审议程序
    net_assets = float(meta.get("net_assets") or 0)
    for trans in meta.get("transactions", []):
        amount = float(trans.get("amount") or 0)
        ratio = (amount / net_assets) if net_assets > 0 else 0.0
        if amount >= RELATED_PARTY_AMOUNT and ratio >= RELATED_PARTY_RATIO:
            missing = []
            if not trans.get("separate_disclosure"):
                missing.append("未单独披露审计报告或评估报告")
            if not trans.get("shareholder_meeting"):
                missing.append("未提交股东会审议")
            if missing:
                page = int(trans.get("page") or 1)
                findings.append(_finding(
                    idx, "A", "关联交易审议与披露程序缺失", "High", page,
                    "关联交易达到 5% 标准但程序不完整",
                    "与关联方「%s」的「%s」交易金额 %.2f 万元，占最近一期经审计净资产 %.2f%%，"
                    "已达到 3000 万元且 5%% 的双重标准；%s。"
                    % (trans.get("counterparty", "未知关联方"), trans.get("desc", "交易"), amount, ratio * 100, "、".join(missing)),
                    ["SSE-LIST-2026-0637", "CSRC-INFO-2021-041"],
                    "补充披露审计报告或评估报告，并将该关联交易提交股东会审议，同时完善关联人名单与回避表决记录。",
                    "影响披露文件第 %d 页关联交易章节，可能引发交易所问询并要求补充披露。" % page,
                    _snippet(pages.get(page, ""), "关联方"),
                ))
                idx += 1

    # A2 反洗钱名单命中
    from tools import documents
    blacklist = set(documents.get_blacklist())
    for party in meta.get("counterparties", []):
        name = party.get("name", "")
        if name and name in blacklist:
            page = int(party.get("page") or 1)
            findings.append(_finding(
                idx, "A", "交易对手命中反洗钱监控名单", "High", page,
                "交易对手命中监控名单未强化尽调",
                "交易对手「%s」命中我国发布或承认的反洗钱监控名单，涉及金额 %.2f 万元，"
                "材料中未见强化尽职调查与可疑交易报告处理记录。"
                % (name, float(party.get("amount") or 0)),
                ["AML-SAC-2014-013", "AML-SAC-2014-017"],
                "立即对交易对手开展回溯排查与强化尽职调查，评估是否需在 10 个工作日内提交可疑交易报告，并留存处理记录。",
                "影响客户/交易对手准入与反洗钱报送义务，属于高风险合规事项。",
                _snippet(pages.get(page, ""), name),
            ))
            idx += 1

    # A3 信息披露必备要素
    required = meta.get("required_items") or []
    disclosed = set(meta.get("disclosed_items") or [])
    missing_items = [item for item in required if item not in disclosed]
    if missing_items:
        doc_type = doc.get("doc_type", "")
        if doc_type == "年度报告":
            reg_ids = ["CSRC-INFO-2021-014"]
        elif doc_type == "宣传推介材料":
            reg_ids = ["CSRC-COMPLY-2020-011", "CSRC-PROPER-2017-024"]
        else:
            reg_ids = ["CSRC-INFO-2021-003"]
        page = 2 if page_count >= 2 else 1
        findings.append(_finding(
            idx, "A", "信息披露必备要素缺失", "Medium", page,
            "披露文件缺少必备章节：%s" % "、".join(missing_items),
            "按%s要求，材料应包含%s；当前材料未见上述内容，属于披露要素不完整。"
            % (doc.get("doc_type", "披露文件"), "、".join(missing_items)),
            reg_ids,
            "补充%s章节，或在材料中说明未披露的理由，经合规审查后重新提交。" % "、".join(missing_items),
            "影响披露文件完整性，可能导致监管问询或补充披露。",
            "目录与章节结构核对结果：缺少 %s。" % "、".join(missing_items),
        ))
        idx += 1

    # A4 数据勾稽
    sums = meta.get("sums")
    if sums:
        detail_total = round(sum(float(d.get("value") or 0) for d in sums.get("details", [])), 2)
        total_value = round(float((sums.get("total") or {}).get("value") or 0), 2)
        if abs(detail_total - total_value) > 0.01:
            page = int((sums.get("total") or {}).get("page") or 1)
            findings.append(_finding(
                idx, "A", "财务数据勾稽不一致", "High", page,
                "%s明细合计与汇总数不一致" % sums.get("name", "数据"),
                "%s明细合计 %.2f 万元，汇总数 %.2f 万元，差异 %.2f 万元，数据勾稽不成立。"
                % (sums.get("name", "数据"), detail_total, total_value, detail_total - total_value),
                ["LAW-SEC-2019-0078", "CSRC-INFO-2021-003"],
                "核对明细表与汇总表，查明差异原因并更正披露数据；更正后重新执行勾稽校验。",
                "影响财务数据真实、准确、完整，属于披露数据错误，可能构成重大遗漏。",
                "明细：%s；合计：%.2f。" % (
                    "、".join("%s %.2f" % (d.get("item"), float(d.get("value") or 0)) for d in sums.get("details", [])),
                    total_value,
                ),
            ))
            idx += 1

    # A5 宣传推介禁用表述
    forbidden = [
        "稳赚不赔", "保本保收益", "保证收益", "保证投资收益", "收益有保障",
        "无风险", "零风险", "锁定稳定回报", "承诺收益", "适合所有投资者",
    ]
    for page_no, text in sorted(pages.items()):
        hits = [word for word in forbidden if word in text]
        if "无需" in text and "风险测评" in text:
            hits.append("无需风险测评")
        if not hits:
            continue
        findings.append(_finding(
            idx, "A", "宣传推介材料违规表述", "High", page_no,
            "宣传材料出现承诺收益/误导性表述",
            "第 %d 页出现违规表述：%s。此类表述可能使投资者误认为产品保本保收益，或弱化适当性管理要求。"
            % (page_no, "、".join(hits)),
            ["CSRC-PROPER-2017-022", "CSRC-PROPER-2017-024"],
            "删除全部承诺收益、确定性判断与“适合所有投资者”等表述，补充风险揭示与适当性匹配说明，并履行合规审查。",
            "影响宣传材料合规性与投资者适当性管理，存在误导投资者风险。",
            _snippet(text, hits[0], 46),
        ))
        idx += 1

    return findings


def cross_validate_citations(doc):
    findings = []
    mapping = retrieval.regs_map()
    idx = 1
    for cite in doc.get("meta", {}).get("cited_regs", []):
        reg_id = cite.get("reg_id")
        clause = mapping.get(reg_id)
        if not clause or clause.get("status") == "现行有效":
            continue
        page = int(cite.get("page") or 1)
        replacement = mapping.get(clause.get("replaced_by", ""))
        suggestion = "更新引用为现行有效条款"
        if replacement:
            suggestion = "将引用更新为%s%s（%s），并同步核对正文表述。" % (
                replacement["doc_title"], replacement["clause_no"], replacement.get("version", "现行有效版本")
            )
        findings.append({
            "finding_id": "F-C-%02d" % idx,
            "source_track": "C",
            "type": "引用非现行有效法规条款",
            "level": "High",
            "page": page,
            "title": "引用了已废止或已失效的法规条款",
            "detail": "第 %d 页引用%s%s（%s），该版本状态为「%s」，不能作为现行披露依据。"
            % (page, clause["doc_title"], clause["clause_no"], clause.get("version", ""), clause.get("status", "")),
            "basis": _basis([reg_id]),
            "suggestion": suggestion,
            "scope": "影响全文法规依据的时效性与对外披露的合规性。",
            "evidence": cite.get("quote", ""),
            "replace_with": clause.get("replaced_by", ""),
        })
        idx += 1
    return findings


def verify_diagnosis(diagnoses, parsed):
    failures = []
    mapping = retrieval.regs_map()
    pages = _pages_map(parsed)
    page_count = max(pages) if pages else 1
    seen = set()

    for diag in diagnoses:
        did = diag.get("diagnosis_id", "UNKNOWN")
        missing_fields = [key for key in ("type", "level", "basis", "suggestion", "scope") if not diag.get(key)]
        if missing_fields:
            failures.append({"diagnosis_id": did, "reason": "五元组字段缺失：%s" % "、".join(missing_fields)})
            continue
        if diag.get("level") not in ("High", "Medium", "Low"):
            failures.append({"diagnosis_id": did, "reason": "严重等级不在允许枚举内"})
        page = diag.get("page")
        if not isinstance(page, int) or page < 1 or page > page_count:
            failures.append({"diagnosis_id": did, "reason": "页码无法在原文中定位：%s" % page})
        for basis in diag.get("basis", []):
            reg_id = basis.get("reg_id")
            clause = mapping.get(reg_id)
            if not clause:
                failures.append({"diagnosis_id": did, "reason": "依据条款不在法规库中：%s" % reg_id})
                continue
            if clause.get("status") != "现行有效":
                failures.append({
                    "diagnosis_id": did,
                    "reason": "依据条款非现行有效：%s%s（%s）" % (
                        clause["doc_title"], clause["clause_no"], clause.get("status")),
                })
        fingerprint = (diag.get("type"), diag.get("page"), diag.get("title"))
        if fingerprint in seen:
            failures.append({"diagnosis_id": did, "reason": "诊断条目重复"})
        seen.add(fingerprint)

    return {"passed": len(failures) == 0, "checked": len(diagnoses), "failures": failures}


def check_report(template, fields, details):
    checks = []

    missing = []
    for name in template.get("required_fields", []):
        value = fields.get(name)
        if value is None or (isinstance(value, str) and value.strip() == ""):
            missing.append(name)
    checks.append({
        "name": "必填字段完整性",
        "passed": len(missing) == 0,
        "detail": "全部必填字段已填写" if not missing else "缺失字段：%s" % "、".join(missing),
        "items": missing,
    })

    range_errors = []
    for name, (low, high) in template.get("numeric_rules", {}).items():
        value = fields.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            range_errors.append("%s 不是数值（%s）" % (name, value))
            continue
        if value < low or value > high:
            range_errors.append("%s = %s，超出合理区间 [%s, %s]" % (name, value, low, high))
    checks.append({
        "name": "数值合理区间",
        "passed": len(range_errors) == 0,
        "detail": "数值均在合理区间内" if not range_errors else "；".join(range_errors),
        "items": range_errors,
    })

    value_field = template.get("detail_value_field", "金额")
    total_field = template.get("total_field")
    detail_sum = round(sum(float(d.get(value_field) or 0) for d in details), 2)
    total_value = fields.get(total_field)
    mismatch = None
    if not details:
        mismatch = "明细为空，无法勾稽"
    elif isinstance(total_value, bool) or not isinstance(total_value, (int, float)):
        mismatch = "汇总字段 %s 缺失或非数值" % total_field
    elif abs(detail_sum - float(total_value)) > 0.01:
        mismatch = "明细合计 %.2f ≠ 汇总 %s %.2f，差异 %.2f" % (
            detail_sum, total_field, float(total_value), detail_sum - float(total_value))
    checks.append({
        "name": "明细合计等于汇总",
        "passed": mismatch is None,
        "detail": "明细合计 %.2f 与汇总一致" % detail_sum if mismatch is None else mismatch,
        "items": [] if mismatch is None else [mismatch],
    })

    format_errors = []
    for name, pattern in template.get("format_rules", {}).items():
        value = fields.get(name)
        if value is None:
            continue
        if not re.fullmatch(pattern, str(value)):
            format_errors.append("%s「%s」不符合格式要求 %s" % (name, value, pattern))
    checks.append({
        "name": "法规格式匹配",
        "passed": len(format_errors) == 0,
        "detail": "字段格式与报送模板一致" if not format_errors else "；".join(format_errors),
        "items": format_errors,
    })

    return {"passed": all(check["passed"] for check in checks), "checks": checks}
