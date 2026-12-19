# -*- coding: utf-8 -*-
"""检索层：法规知识库混合检索。

默认 LocalBackend：BM25 稀疏召回 + 哈希稠密向量召回 + 规则精排，纯标准库实现；
生产 MilvusBackend：pymilvus 连接向量库，embedding 由 vLLM /v1/embeddings 提供。
两种后端共用同一返回结构，上层（问答 / 审查交叉验证）不感知后端差异。
"""

import hashlib
import json
import math
import os
import re
import time

from config import CFG, DATA_DIR, RETRIEVAL_TOP_K, VECTOR_BACKEND

_CACHE = {}


def _load_json(name):
    with open(os.path.join(DATA_DIR, name), "r", encoding="utf-8") as fp:
        return json.load(fp)


def load_regulations():
    if "regs" not in _CACHE:
        clauses = _load_json("regulations.json")["clauses"]
        _CACHE["regs"] = clauses
        _CACHE["regs_map"] = {clause["reg_id"]: clause for clause in clauses}
        _CACHE["bm25"] = _build_bm25(clauses)
    return _CACHE["regs"]


def regs_map():
    load_regulations()
    return _CACHE["regs_map"]


def load_faq():
    if "faq" not in _CACHE:
        _CACHE["faq"] = _load_json("faq.json")["items"]
    return _CACHE["faq"]


# ---------------------------------------------------------------- 分词与查询扩展
_SYNONYMS = {
    "稳赚不赔": ["承诺收益", "保本保收益", "确定性判断"],
    "保本": ["保本保收益", "本金不受损失"],
    "收益有保障": ["承诺收益", "保证投资收益"],
    "宣传语": ["宣传材料", "宣传推介材料", "推介"],
    "宣传": ["宣传材料", "推介材料"],
    "黑名单": ["监控名单", "制裁名单", "高风险客户"],
    "关联交易": ["关联人", "关联方", "审议程序"],
    "年报": ["年度报告"],
    "反洗钱": ["客户身份识别", "可疑交易", "尽职调查"],
    "研究报告": ["证券研究报告", "证券分析师"],
    "内幕": ["内幕信息", "知情人", "内幕交易"],
    "招股书": ["招股说明书"],
    "净资产": ["净资产绝对值", "经审计净资产"],
    "5%": ["百分之五", "净资产绝对值百分之五以上"],
    "不会亏": ["本金不受损失", "承诺收益", "保本保收益"],
    "有保障": ["保证收益", "承诺收益"],
    "制裁名单": ["监控名单", "黑名单", "高风险客户"],
    "老板的公司": ["关联方", "关联交易"],
    "大买卖": ["重大交易", "关联交易"],
    "股东会": ["股东会审议", "股东大会"],
    "开户": ["客户身份识别", "实名制"],
    "定期报告": ["年度报告", "中期报告"],
    "签字审查": ["合规负责人", "合规审查"],
    "风险怎么写": ["风险因素", "定量分析"],
    "大合同": ["重要合同", "临时报告"],
    "自有资金": ["客户资产", "独立存管", "分别管理"],
    "造假": ["虚假记载", "赔偿责任"],
    "索赔": ["赔偿责任", "投资者损失"],
}

_ASCII_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9\.\-]*")
_CN_RE = re.compile(r"[\u4e00-\u9fa5]")


def tokenize(text):
    text = (text or "").lower()
    tokens = list(_ASCII_RE.findall(text))
    chars = _CN_RE.findall(text)
    tokens.extend(chars)
    for idx in range(len(chars) - 1):
        tokens.append(chars[idx] + chars[idx + 1])
    return tokens


def expand_query(query):
    additions = []
    for key, values in _SYNONYMS.items():
        if key in query:
            additions.extend(values)
    return query + (" " + " ".join(additions) if additions else "")


def _build_bm25(clauses):
    docs_tokens = [tokenize(c["doc_title"] + c["title"] + c["text"] + " ".join(c.get("tags", []))) for c in clauses]
    df = {}
    for tokens in docs_tokens:
        for token in set(tokens):
            df[token] = df.get(token, 0) + 1
    total = len(docs_tokens)
    avgdl = sum(len(t) for t in docs_tokens) / max(1, total)
    return {"df": df, "avgdl": avgdl, "N": total, "tokens": docs_tokens}


def _bm25_score(query_tokens, doc_index, k1=1.5, b=0.75):
    info = _CACHE["bm25"]
    tokens = info["tokens"][doc_index]
    if not tokens:
        return 0.0
    tf = {}
    for token in tokens:
        tf[token] = tf.get(token, 0) + 1
    dl = len(tokens)
    score = 0.0
    for token in set(query_tokens):
        freq = tf.get(token)
        if not freq:
            continue
        df = info["df"].get(token, 0)
        idf = math.log(1 + (info["N"] - df + 0.5) / (df + 0.5))
        score += idf * (freq * (k1 + 1)) / (freq + k1 * (1 - b + b * dl / info["avgdl"]))
    return score


def _dense_vector(tokens, dim=512):
    vec = [0.0] * dim
    for token in tokens:
        idx = int(hashlib.md5(token.encode("utf-8")).hexdigest()[:8], 16) % dim
        vec[idx] += 1.0
    norm = math.sqrt(sum(value * value for value in vec)) or 1.0
    return [value / norm for value in vec]


def _cosine(a, b):
    return sum(x * y for x, y in zip(a, b))


class RetrievalTimeout(Exception):
    pass


class RetrievalError(RuntimeError):
    pass


# ---------------------------------------------------------------- 后端接口
class LocalBackend:
    name = "local-hybrid"

    def search(self, query, top_k, use_sparse=True, use_dense=True, use_rerank=True):
        clauses = load_regulations()
        expanded = expand_query(query)
        q_tokens = tokenize(expanded)
        if not q_tokens:
            return []
        dense_q = _dense_vector(q_tokens)
        scored = []
        for idx, clause in enumerate(clauses):
            sparse = _bm25_score(q_tokens, idx) if use_sparse else 0.0
            dense = 0.0
            if use_dense:
                doc_tokens = tokenize(clause["doc_title"] + clause["title"] + clause["text"] + " ".join(clause.get("tags", [])))
                dense = max(0.0, _cosine(dense_q, _dense_vector(doc_tokens)))
            scored.append({"clause": clause, "sparse": sparse, "dense": dense})

        max_sparse = max((item["sparse"] for item in scored), default=0.0) or 1.0
        max_dense = max((item["dense"] for item in scored), default=0.0) or 1.0
        # 绝对相关性门槛：稀疏与稠密都过低时视为无召回，避免把无关问题硬套法规
        if max((item["sparse"] for item in scored), default=0.0) < 0.5 and max((item["dense"] for item in scored), default=0.0) < 0.2:
            return []
        results = []
        for item in scored:
            if use_sparse and use_dense:
                base = 0.55 * (item["sparse"] / max_sparse) + 0.45 * (item["dense"] / max_dense)
            elif use_sparse:
                base = item["sparse"] / max_sparse
            elif use_dense:
                base = item["dense"] / max_dense
            else:
                base = 0.0
            results.append({
                "clause": item["clause"],
                "score": base,
                "channels": {"sparse": round(item["sparse"], 4), "dense": round(item["dense"], 4), "rerank": 0.0},
            })

        if use_rerank:
            for item in results:
                clause = item["clause"]
                boost = 0.0
                clause_no = clause.get("clause_no", "")
                if clause_no and (clause_no in query or clause_no.replace(" ", "") in query.replace(" ", "")):
                    boost += 0.45
                for tag in clause.get("tags", []):
                    if tag and tag in query:
                        boost += 0.08
                title_hit = sum(1 for token in set(q_tokens) if token in clause.get("title", ""))
                boost += min(0.12, 0.01 * title_hit)
                item["channels"]["rerank"] = round(boost, 4)
                item["score"] = item["score"] + boost

        results.sort(key=lambda item: item["score"], reverse=True)
        max_score = results[0]["score"] if results else 1.0
        for item in results:
            item["final"] = round(min(1.0, item["score"] / max_score), 4) if max_score else 0.0
            item["snippet"] = item["clause"]["text"][:120] + ("……" if len(item["clause"]["text"]) > 120 else "")
            item["backend"] = self.name
        # 精排后过滤低相关噪声：保留 final >= 0.22 的条款，至少返回 3 条
        filtered = [item for item in results if item["final"] >= 0.22]
        if len(filtered) < min(3, len(results)):
            filtered = results[:3]
        return filtered[:max(1, top_k)]


class MilvusBackend:
    """Milvus 后端：需安装 pymilvus 且配置 embedding 服务，否则显式报错（不静默伪造结果）。"""

    name = "milvus-bge-m3"

    def __init__(self):
        try:
            from pymilvus import Collection, connections
        except ImportError as exc:  # pragma: no cover
            raise RetrievalError("VECTOR_BACKEND=milvus 但未安装 pymilvus：%s" % exc)
        host = os.environ.get("MILVUS_HOST", "127.0.0.1")
        port = os.environ.get("MILVUS_PORT", "19530")
        connections.connect(alias="default", host=host, port=port)
        self.collection = Collection(os.environ.get("MILVUS_COLLECTION", "compliance_regulations"))
        self.collection.load()

    def _embed(self, text):  # pragma: no cover
        import urllib.request
        payload = json.dumps({"model": os.environ.get("EMBED_MODEL", "BAAI/bge-m3"), "input": [text]}).encode("utf-8")
        req = urllib.request.Request(
            os.environ.get("EMBED_BASE_URL", "http://127.0.0.1:8001") + "/v1/embeddings",
            data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))["data"][0]["embedding"]

    def search(self, query, top_k, use_sparse=True, use_dense=True, use_rerank=True):  # pragma: no cover
        vector = self._embed(query)
        hits = self.collection.search(
            data=[vector], anns_field="embedding", param={"metric_type": "IP", "params": {"nprobe": 16}},
            limit=max(top_k * 3, 10), output_fields=["reg_id", "doc_title", "clause_no", "text", "status", "tags"],
        )
        clauses = regs_map()
        results = []
        for hit in hits[0]:
            reg_id = hit.entity.get("reg_id")
            clause = clauses.get(reg_id)
            if not clause:
                continue
            results.append({
                "clause": clause,
                "score": float(hit.score),
                "channels": {"sparse": 0.0, "dense": round(float(hit.score), 4), "rerank": 0.0},
                "final": round(float(hit.score), 4),
                "snippet": clause["text"][:120] + "……",
                "backend": self.name,
            })
        return results[:top_k]


_BACKEND = None


def get_backend():
    global _BACKEND
    if _BACKEND is None:
        if VECTOR_BACKEND == "milvus":
            try:
                _BACKEND = MilvusBackend()
            except Exception:
                _BACKEND = LocalBackend()
        else:
            _BACKEND = LocalBackend()
    return _BACKEND


def search(query, top_k=None, use_sparse=True, use_dense=True, use_rerank=True):
    top_k = top_k or RETRIEVAL_TOP_K
    if CFG.degrade.get("retrieval"):
        time.sleep(CFG.retrieval_timeout)
        raise RetrievalTimeout("Milvus 检索超时 %.1fs" % CFG.retrieval_timeout)
    started = time.time()
    results = get_backend().search(query, top_k, use_sparse=use_sparse, use_dense=use_dense, use_rerank=use_rerank)
    CFG.incr("retrieval_calls")
    _CACHE["last_elapsed_ms"] = int((time.time() - started) * 1000)
    return results


def last_elapsed_ms():
    return _CACHE.get("last_elapsed_ms", 0)


def search_faq(query, top_k=2):
    items = load_faq()
    q_tokens = set(tokenize(expand_query(query)))
    scored = []
    for item in items:
        hit = sum(1 for tag in item.get("tags", []) if tag in query)
        overlap = len(q_tokens & set(tokenize(item["question"] + " ".join(item.get("tags", [])) + item["answer"])))
        scored.append((hit * 3 + overlap, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    picked = [item for score, item in scored[:top_k] if score > 0]
    if picked:
        CFG.incr("cache_hits")
    return picked


def find_clause_by_id(reg_id):
    return regs_map().get(reg_id)


def index_stats():
    clauses = load_regulations()
    versions = {}
    for clause in clauses:
        versions[clause.get("status", "未知")] = versions.get(clause.get("status", "未知"), 0) + 1
    return {
        "backend": get_backend().name,
        "clause_count": len(clauses),
        "doc_count": len({clause["doc_title"] for clause in clauses}),
        "status_distribution": versions,
        "avg_text_length": round(sum(len(clause["text"]) for clause in clauses) / max(1, len(clauses))),
        "vector_dim": 512 if get_backend().name == "local-hybrid" else None,
    }
