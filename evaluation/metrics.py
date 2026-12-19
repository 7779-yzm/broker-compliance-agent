# -*- coding: utf-8 -*-
"""评测指标：召回、精确率、命中率@K、MRR。"""


def safe_div(numerator, denominator, digits=4):
    if not denominator:
        return 0.0
    return round(numerator / denominator, digits)


def recall(matched, total):
    return safe_div(matched, total)


def precision(matched, detected):
    return safe_div(matched, detected)


def hit_at_k(ranked_ids, gold_ids, k=5):
    return 1 if set(ranked_ids[:k]) & set(gold_ids) else 0


def coverage_at_k(ranked_ids, gold_ids, k=5):
    gold = set(gold_ids)
    if not gold:
        return 0.0
    return safe_div(len(gold & set(ranked_ids[:k])), len(gold))


def reciprocal_rank(ranked_ids, gold_ids):
    gold = set(gold_ids)
    for idx, item in enumerate(ranked_ids, start=1):
        if item in gold:
            return round(1.0 / idx, 4)
    return 0.0
