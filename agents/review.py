# -*- coding: utf-8 -*-
"""审查 Agent：解析 → 三轨并行（asyncio.gather）→ CoT 汇合 → 五元组诊断 → 规则核验门控（回退闭环）。

可靠性契约：
  - 三条轨道独立执行，单轨失败给中性 50 分并标注“建议人工复核”，其余两轨照常产出
  - 诊断必须带法规依据与 PDF 页码；核验不通过则回退重审，最多 GATE_MAX_RETRY 次
  - 回退时自动将失效引用替换为现行有效条款，形成“审查 → 核验 → 回退”闭环
"""

import asyncio
import time

from config import CFG, NEUTRAL_TRACK_SCORE
from graph.state import add_degrade
from tools import documents, rules
from tools.llm import LLMError, LLMUnavailable, get_llm

TRACK_LABEL = {
    "A": "规则引擎硬红线",
    "B": "LLM 六维评分",
    "C": "法规交叉验证",
}
LEVELS = ("High", "Medium", "Low")


def _empty_dims(score=NEUTRAL_TRACK_SCORE):
    return {name: score for name in ("披露完整性", "表述准确性", "风险揭示充分性", "数据一致性", "法规引用合规性", "投资者保护")}


class ReviewAgent:
    def __init__(self, repository):
        self.repo = repository
        self.llm = get_llm()

    # ------------------------------------------------------------ 文档装配
    def _resolve_doc(self, state):
        request = state.get("request", {})
        doc_id = request.get("doc_id") or request.get("upload_id")
        doc = documents.get_doc(doc_id)
        if doc:
            return doc, "builtin"
        upload = self.repo.get_upload(doc_id, state["tenant_id"])
        if not upload:
            raise ValueError("待审文件不存在或不属于当前租户：%s" % doc_id)
        doc = {
            "doc_id": upload["doc_id"],
            "title": upload["title"],
            "doc_type": upload.get("doc_type", "披露文件"),
            "issuer": "",
            "period": "",
            "pages": upload["pages"],
            "meta": upload.get("meta") or {},
        }
        meta = doc["meta"]
        if not meta.get("cited_regs"):
            meta["cited_regs"] = documents.guess_citations(doc)
        return doc, "upload"

    # ------------------------------------------------------------ 节点：三轨审查
    def node_scan(self, state):
        state.setdefault("review", {})
        review = state["review"]
        review["started_ts"] = review.get("started_ts") or time.time()
        review["attempt"] = int(review.get("attempt", 0)) + 1

        started = time.time()
        doc, source = self._resolve_doc(state)
        parsed = documents.parse_document(doc)
        review["doc"] = {
            "doc_id": doc["doc_id"],
            "title": doc["title"],
            "doc_type": doc.get("doc_type", ""),
            "issuer": doc.get("issuer", ""),
            "period": doc.get("period", ""),
            "page_count": parsed["page_count"],
            "total_chars": parsed["total_chars"],
            "ocr_pages": parsed.get("low_quality_pages", []),
            "source": source,
        }
        review["parse"] = {
            "engine": parsed["engine"],
            "page_count": parsed["page_count"],
            "total_chars": parsed["total_chars"],
            "low_quality_pages": parsed.get("low_quality_pages", []),
        }
        if parsed.get("low_quality_pages"):
            add_degrade(
                state, "OCR_LOW_QUALITY",
                "第 %s 页文本层质量偏低，页码定位可能不稳定，建议人工复核"
                % "、".join(str(p) for p in parsed["low_quality_pages"][:5]),
            )

        tracks = self._run_tracks(doc, parsed, state)
        review["tracks"] = tracks
        review["track_ms"] = int((time.time() - started) * 1000)
        review["level_distribution"] = {}
        return state

    def _run_tracks(self, doc, parsed, state):
        forced = CFG.degrade.get("track") or ""

        async def run_one(code):
            begin = time.time()

            def work():
                if forced == code:
                    raise RuntimeError("压测开关：轨道 %s 故障注入" % code)
                if code == "A":
                    return self._track_a(doc, parsed)
                if code == "B":
                    return self._track_b(doc, parsed)
                return self._track_c(doc, parsed)

            try:
                loop = asyncio.get_running_loop()
                payload = await asyncio.wait_for(loop.run_in_executor(None, work), timeout=CFG.review_track_timeout)
                payload.update({"track": code, "ok": True, "ms": int((time.time() - begin) * 1000)})
                return payload
            except asyncio.TimeoutError:
                return self._failed_track(code, begin, "轨道超时（>%.0fs）" % CFG.review_track_timeout)
            except Exception as exc:
                return self._failed_track(code, begin, "%s: %s" % (type(exc).__name__, exc))

        async def gather():
            return await asyncio.gather(*(run_one(code) for code in ("A", "B", "C")))

        results = asyncio.run(gather())
        for item in results:
            if not item["ok"]:
                add_degrade(
                    state, "TRACK_%s_FAILED" % item["track"],
                    "轨道 %s（%s）执行失败：%s；已给中性 %d 分并标注“建议人工复核”，其余轨道结果继续采用"
                    % (item["track"], TRACK_LABEL[item["track"]], item.get("note", ""), NEUTRAL_TRACK_SCORE),
                )
        return results

    def _failed_track(self, code, begin, note):
        return {
            "track": code,
            "ok": False,
            "ms": int((time.time() - begin) * 1000),
            "findings": [],
            "score": NEUTRAL_TRACK_SCORE,
            "note": "建议人工复核",
            "error": note,
            "label": TRACK_LABEL[code],
        }

    def _track_a(self, doc, parsed):
        findings = rules.scan_document_rules(doc, parsed)
        high = sum(1 for f in findings if f["level"] == "High")
        medium = sum(1 for f in findings if f["level"] == "Medium")
        return {
            "label": TRACK_LABEL["A"],
            "findings": findings,
            "score": max(30, 100 - 20 * high - 8 * medium),
            "summary": "命中 %d 项硬红线（高 %d / 中 %d）" % (len(findings), high, medium),
        }

    def _track_b(self, doc, parsed):
        payload = self.llm.rubric_review(doc, parsed)
        dimensions = payload.get("dimensions") or _empty_dims()
        findings = []
        for idx, issue in enumerate(payload.get("issues", []), start=1):
            basis = rules._basis(issue.get("basis_reg_ids", []))
            level = issue.get("level") if issue.get("level") in LEVELS else "Medium"
            findings.append({
                "finding_id": "F-B-%02d" % idx,
                "source_track": "B",
                "type": issue.get("type", "语义合规问题"),
                "level": level,
                "page": int(issue.get("page") or 1),
                "title": issue.get("title", "语义合规问题"),
                "detail": issue.get("detail", ""),
                "basis": basis,
                "suggestion": issue.get("suggestion") or "补充披露并复核相关表述。",
                "scope": issue.get("scope") or "影响披露文件相关章节的表述充分性。",
                "evidence": issue.get("evidence", ""),
            })
        score = round(sum(float(v) for v in dimensions.values()) / max(1, len(dimensions)))
        return {
            "label": TRACK_LABEL["B"],
            "findings": findings,
            "score": score,
            "dimensions": dimensions,
            "reasoning": payload.get("reasoning", ""),
            "engine": payload.get("engine", "local"),
            "summary": "六维均分 %d，语义问题 %d 项" % (score, len(findings)),
        }

    def _track_c(self, doc, parsed):
        findings = rules.cross_validate_citations(doc)
        return {
            "label": TRACK_LABEL["C"],
            "findings": findings,
            "score": max(30, 100 - 25 * len(findings)),
            "summary": "发现 %d 处引用条款时效问题" % len(findings),
        }

    # ------------------------------------------------------------ 节点：汇合研判
    def node_merge(self, state):
        review = state["review"]
        started = time.time()
        tracks = review.get("tracks", [])
        merged = {}
        for track in sorted(tracks, key=lambda item: {"A": 0, "C": 1, "B": 2}.get(item["track"], 3)):
            for finding in track.get("findings", []):
                key = (finding.get("type"), finding.get("page"))
                if key not in merged:
                    merged[key] = dict(finding)
                    merged[key]["tracks"] = [finding.get("source_track")]
                else:
                    merged[key]["tracks"].append(finding.get("source_track"))

        rework = state.get("retries", 0) > 0
        diagnoses = []
        for idx, finding in enumerate(merged.values(), start=1):
            basis = [dict(item) for item in finding.get("basis", [])]
            resolution = ""
            if rework:
                updated = []
                for item in basis:
                    clause = None
                    try:
                        from tools import retrieval
                        clause = retrieval.regs_map().get(item.get("reg_id"))
                    except Exception:
                        clause = None
                    if clause and clause.get("status") == "现行有效":
                        updated.append(item)
                        continue
                    replacement_id = finding.get("replace_with") or (clause or {}).get("replaced_by")
                    if replacement_id:
                        replacement = rules._basis([replacement_id])
                        if replacement:
                            updated.extend(replacement)
                            resolution = "重审：依据已更新为现行有效条款 %s%s" % (
                                replacement[0]["doc_title"], replacement[0]["clause_no"])
                            continue
                    updated.append(item)
                basis = updated
                if not basis:
                    basis = rules._basis(["LAW-SEC-2019-0078"])
            diagnoses.append({
                "diagnosis_id": "D-%02d" % idx,
                "type": finding.get("type", "合规问题"),
                "level": finding.get("level", "Medium"),
                "page": int(finding.get("page") or 1),
                "title": finding.get("title", finding.get("type", "合规问题")),
                "detail": finding.get("detail", ""),
                "basis": basis,
                "suggestion": finding.get("suggestion") or "补充披露并复核。",
                "scope": finding.get("scope") or "影响披露文件相关章节。",
                "evidence": finding.get("evidence", ""),
                "source_track": finding.get("source_track", "A"),
                "tracks": finding.get("tracks", []),
                "resolution": resolution,
            })

        track_scores = {item["track"]: item.get("score", NEUTRAL_TRACK_SCORE) for item in tracks}
        weights = {"A": 0.4, "B": 0.35, "C": 0.25}
        weighted = sum(track_scores.get(code, NEUTRAL_TRACK_SCORE) * weight for code, weight in weights.items())
        high = sum(1 for d in diagnoses if d["level"] == "High")
        medium = sum(1 for d in diagnoses if d["level"] == "Medium")
        low = sum(1 for d in diagnoses if d["level"] == "Low")
        # 综合评分取三轨加权分，并按风险等级设置上限，避免同一问题被重复扣分
        severity_cap = 100 - 10 * high - 4 * medium - 2 * low
        overall = max(0, min(100, round(min(weighted, severity_cap))))

        dims = _empty_dims()
        for track in tracks:
            if track["track"] == "B" and track.get("dimensions"):
                dims = track["dimensions"]

        conflicts = self._detect_conflicts(diagnoses, tracks)
        track_failures = [item["track"] for item in tracks if not item.get("ok")]
        cot = [
            "解析完成：%d 页，%d 字符，低质量页 %s"
            % (review["doc"]["page_count"], review["doc"]["total_chars"], review["doc"]["ocr_pages"] or "无"),
            "三轨完成：%s" % "；".join(
                "%s=%s" % (item["track"], item.get("summary", "失败")) for item in tracks),
            "冲突处理：%s" % ("规则优先、模型补充；" + conflicts if conflicts else "未发现轨道冲突"),
            "诊断生成：%d 条（高 %d / 中 %d / 低 %d），整体评分 %d" % (len(diagnoses), high, medium, low, overall),
        ]
        if track_failures:
            cot.append("降级说明：轨道 %s 失败，已给中性分并建议人工复核" % "、".join(track_failures))

        try:
            summary_payload = self.llm.coalesce_review(doc=self._doc_stub(review), track_results=tracks,
                                                       diagnoses=diagnoses, retries=state.get("retries", 0))
            summary = summary_payload["summary"]
            summary_engine = summary_payload.get("engine", "local")
        except (LLMUnavailable, LLMError) as exc:
            summary = "主审研判生成失败（%s），请以规则轨道结论为准并人工复核。" % exc
            summary_engine = "none"
            add_degrade(state, "MERGE_LLM_FALLBACK", "汇合研判模型不可用，已使用规则化摘要")

        review.update({
            "diagnoses": diagnoses,
            "dimensions": dims,
            "overall_score": overall,
            "summary": summary,
            "summary_engine": summary_engine,
            "track_scores": track_scores,
            "level_distribution": {"High": high, "Medium": medium, "Low": low},
            "conflicts": conflicts,
            "cot": cot,
            "merge_ms": int((time.time() - started) * 1000),
            "track_failures": track_failures,
        })
        return state

    def _doc_stub(self, review):
        doc = review.get("doc", {})
        return {"title": doc.get("title", ""), "doc_type": doc.get("doc_type", "")}

    def _detect_conflicts(self, diagnoses, tracks):
        rule_high = any(d["level"] == "High" and d["source_track"] == "A" for d in diagnoses)
        dims = {}
        for track in tracks:
            if track["track"] == "B" and track.get("dimensions"):
                dims = track["dimensions"]
        notes = []
        if rule_high and dims and sum(dims.values()) / len(dims) >= 85:
            notes.append("规则判定高风险但模型六维均分偏高，按规则优先处理")
        if any(not track.get("ok") for track in tracks):
            notes.append("存在失败轨道，结论完整性受影响")
        return "；".join(notes)

    # ------------------------------------------------------------ 节点：核验门控
    def node_gate(self, state):
        review = state["review"]
        page_count = int(review.get("doc", {}).get("page_count") or 1)
        parsed_stub = {"pages": [{"page": idx, "text": ""} for idx in range(1, page_count + 1)]}
        diagnoses = review.get("diagnoses", [])

        gate = rules.verify_diagnosis(diagnoses, parsed_stub)
        if CFG.force_gate_fail and state.get("retries", 0) == 0:
            gate["passed"] = False
            gate["failures"].append({
                "diagnosis_id": "D-ALL",
                "reason": "压测开关：强制首轮核验不通过，用于验证回退闭环",
            })

        started = review.get("started_ts", time.time())
        history = review.setdefault("gate_history", [])
        history.append({
            "attempt": len(history) + 1,
            "passed": gate["passed"],
            "failures": gate["failures"],
            "checked": gate["checked"],
            "at": time.strftime("%H:%M:%S"),
        })
        gate["attempts"] = len(history)
        review["gate"] = gate
        review["review_ms"] = int((time.time() - started) * 1000)
        state["metrics"]["review_ms"] = review["review_ms"]
        state["metrics"]["gate"] = {"passed": gate["passed"], "attempts": gate["attempts"]}

        if gate["passed"]:
            state["need_rework"] = False
            state["rework"] = False
            review["status"] = "passed"
            return state

        if state.get("retries", 0) < CFG.max_review_retry:
            state["retries"] = int(state.get("retries", 0)) + 1
            state["rework"] = True
            state["need_rework"] = True
            review["status"] = "rework"
            add_degrade(
                state, "GATE_RETRY",
                "规则核验未通过（第 %d 次），已打回重审：%s"
                % (state["retries"], "；".join(item["reason"] for item in gate["failures"][:2])),
            )
            return state

        # 达到最大重审次数：不再死循环，放行但强制标注人工复核
        gate["passed"] = True
        gate["override"] = True
        review["status"] = "override"
        state["need_rework"] = False
        add_degrade(
            state, "GATE_OVERRIDE",
            "已达最大重审次数 %d，仍有 %d 项核验未通过，结论转人工复核后方可对外使用"
            % (CFG.max_review_retry, len(gate["failures"])),
        )
        return state
