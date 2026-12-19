# -*- coding: utf-8 -*-
"""评测执行器：审查链路召回/误报、检索命中率与消融、耗时。

口径说明：
  - 召回率 = 命中的金标问题数 / 金标问题总数
  - 精确率 = 命中数 / 系统输出问题数（用于观察误报）
  - 检索命中率@5 = 任一金标条款进入 top5 的用例占比
  - 检索覆盖率@5 = top5 覆盖的金标条款数 / 金标条款总数
评测集为确定性合成集（含 2 条能力边界样本，用于暴露语义理解缺口），可在本地复现，
不代表线上全量效果。
"""

import json
import os
import time
from datetime import datetime

from config import CFG, EVAL_RESULT_PATH
from evaluation import dataset, metrics
from tools import documents, retrieval, rules
from tools.llm import LLMClient


def _local_llm():
    client = LLMClient()
    client.mode = "local"  # 评测固定使用本地确定性引擎，保证可复现
    return client


def _review_once(doc, use_rules=True, use_cross=True, use_llm=True, client=None):
    parsed = documents.parse_document(doc)
    findings = []
    if use_rules:
        findings.extend(rules.scan_document_rules(doc, parsed))
    if use_cross:
        findings.extend(rules.cross_validate_citations(doc))
    if use_llm:
        payload = (client or _local_llm())._local_rubric(doc, parsed)
        for issue in payload.get("issues", []):
            findings.append({"type": issue.get("type"), "page": int(issue.get("page") or 1)})
    keys = {(item["type"], item["page"]) for item in findings}
    return keys, len(findings)


def _baseline(doc):
    """纯关键词基线：不做阈值计算、不做结构比对。"""
    findings = []
    full_text = "\n".join(page["text"] for page in doc["pages"])
    for page in doc["pages"]:
        text = page["text"]
        if dataset.BLACKLIST_PARTY in text:
            findings.append((dataset.ISSUE_TYPES["aml"], page["page"]))
        if "第六十三条" in text:
            findings.append((dataset.ISSUE_TYPES["citation"], page["page"]))
        if "关联方" in text and "交易" in text:
            findings.append((dataset.ISSUE_TYPES["related_party"], page["page"]))
        if "营业收入合计" in text:
            findings.append((dataset.ISSUE_TYPES["sums"], page["page"]))
    if "管理层讨论与分析" not in full_text:
        findings.append((dataset.ISSUE_TYPES["missing"], 2))
    return set(findings)


def _evaluate_review(docs):
    client = _local_llm()
    gold_total = 0
    matched = 0
    detected_total = 0
    elapsed = 0.0
    with_issues = 0
    by_type = {}

    for doc in docs:
        gold = set(doc["_gold"])
        gold_total += len(gold)
        if gold:
            with_issues += 1
        for item in gold:
            entry = by_type.setdefault(item[0], {"gold": 0, "matched": 0})
            entry["gold"] += 1
        started = time.perf_counter()
        keys, detected = _review_once(doc, client=client)
        elapsed += time.perf_counter() - started
        detected_total += detected
        hits = keys & gold
        matched += len(hits)
        for item in hits:
            by_type.setdefault(item[0], {"gold": 0, "matched": 0})["matched"] += 1

    baseline_matched = 0
    baseline_detected = 0
    for doc in docs:
        gold = set(doc["_gold"])
        base = _baseline(doc)
        baseline_matched += len(base & gold)
        baseline_detected += len(base)

    ablation = []
    for name, use_rules, use_cross, use_llm in (
        ("完整（规则 + 模型评分 + 交叉验证）", True, True, True),
        ("关闭模型评分轨 B", True, True, False),
        ("关闭规则轨 A", False, True, True),
        ("仅交叉验证 C", False, True, False),
    ):
        hit = 0
        out = 0
        for doc in docs:
            gold = set(doc["_gold"])
            keys, detected = _review_once(doc, use_rules=use_rules, use_cross=use_cross, use_llm=use_llm, client=client)
            hit += len(keys & gold)
            out += detected
        ablation.append({
            "name": name,
            "recall": metrics.recall(hit, gold_total),
            "precision": metrics.precision(hit, out),
        })

    return {
        "dataset_size": len(docs),
        "with_issues": with_issues,
        "clean_docs": len(docs) - with_issues,
        "gold_total": gold_total,
        "matched": matched,
        "detected": detected_total,
        "recall": metrics.recall(matched, gold_total),
        "precision": metrics.precision(matched, detected_total),
        "avg_ms": round(elapsed / max(1, len(docs)) * 1000, 2),
        "by_type": [
            {"type": key, "gold": value["gold"], "matched": value["matched"],
             "recall": metrics.recall(value["matched"], value["gold"])}
            for key, value in sorted(by_type.items(), key=lambda pair: -pair[1]["gold"])
        ],
        "baseline": {
            "name": "纯关键词匹配",
            "matched": baseline_matched,
            "detected": baseline_detected,
            "recall": metrics.recall(baseline_matched, gold_total),
            "precision": metrics.precision(baseline_matched, baseline_detected),
        },
        "ablation": ablation,
    }


def _evaluate_retrieval(cases, top_k=5):
    def run(use_sparse, use_dense, use_rerank):
        hit = 0
        coverage_sum = 0.0
        mrr_sum = 0.0
        elapsed = 0.0
        for case in cases:
            started = time.perf_counter()
            results = retrieval.search(
                case["q"], top_k=top_k, use_sparse=use_sparse, use_dense=use_dense, use_rerank=use_rerank,
            )
            elapsed += time.perf_counter() - started
            ranked = [item["clause"]["reg_id"] for item in results]
            hit += metrics.hit_at_k(ranked, case["gold"], top_k)
            coverage_sum += metrics.coverage_at_k(ranked, case["gold"], top_k)
            mrr_sum += metrics.reciprocal_rank(ranked, case["gold"])
        total = max(1, len(cases))
        return {
            "hit_rate": round(hit / total, 4),
            "coverage": round(coverage_sum / total, 4),
            "mrr": round(mrr_sum / total, 4),
            "avg_ms": round(elapsed / total * 1000, 2),
        }

    full = run(True, True, True)
    return {
        "dataset_size": len(cases),
        "k": top_k,
        **full,
        "ablation": [
            {"name": "完整（双路 + 精排）", **full},
            {"name": "关闭稀疏召回", **run(False, True, True)},
            {"name": "关闭稠密召回", **run(True, False, True)},
            {"name": "关闭精排", **run(True, True, False)},
        ],
    }


def run_evaluation(seed=42):
    latency = CFG.local_engine_latency
    CFG.local_engine_latency = 0.0
    try:
        docs = dataset.build_documents(seed=seed)
        review = _evaluate_review(docs)
        retrieval_result = _evaluate_retrieval(dataset.RETRIEVAL_CASES)
    finally:
        CFG.local_engine_latency = latency

    result = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "seed": seed,
        "review": review,
        "retrieval": retrieval_result,
        "corpus": retrieval.index_stats(),
        "notes": [
            "审查集为确定性合成样本（问题类型 + 页码金标），含 8 条无问题样本（其中 5 条为困难负样本）。",
            "其中 2 条为语义能力边界样本：需要更强的模型理解，当前规则 + 本地引擎未覆盖，因此召回率未达 100%。",
            "召回率分母为金标问题总数；精确率分子为命中的金标问题数、分母为系统输出问题数。",
            "检索集为 12 条口语化业务问题，金标为应命中的现行有效条款。",
            "本结果用于回归与消融对比，不代表线上全量效果。",
        ],
    }
    os.makedirs(os.path.dirname(EVAL_RESULT_PATH), exist_ok=True)
    temp_path = EVAL_RESULT_PATH + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=2)
    os.replace(temp_path, EVAL_RESULT_PATH)
    return result


def load_result():
    if not os.path.exists(EVAL_RESULT_PATH):
        return {"status": "not_run", "message": "尚未运行评测，点击“运行评测”生成结果。"}
    with open(EVAL_RESULT_PATH, "r", encoding="utf-8") as fp:
        return json.load(fp)
