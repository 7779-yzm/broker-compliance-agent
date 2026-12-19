# -*- coding: utf-8 -*-
"""推理层：vLLM（OpenAI 兼容协议）客户端 + 本地确定性推理引擎。

生产：设置 LLM_BASE_URL 指向自建 vLLM 集群，模型 Qwen2.5-7B-Instruct；
      实例连续 3 次健康检查失败即摘除，调用失败按熔断策略降级。
离线：本地引擎用规则化生成/评分算法兜底，输出结构一致，便于无 GPU 环境验证链路。
"""

import json
import re
import time
import urllib.error
import urllib.request

from config import CFG, LLM_API_KEY, LLM_HEALTH_FAIL_LIMIT, LLM_MODEL, LLM_TIMEOUT


class LLMError(RuntimeError):
    pass


class LLMUnavailable(LLMError):
    pass


def _extract_json(text):
    if not text:
        raise LLMError("模型返回为空")
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"```\s*$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        candidate = text[start:end + 1]
        try:
            return json.loads(candidate)
        except json.JSONDecodeError as exc:
            raise LLMError("模型返回不是合法 JSON：%s" % exc)
    raise LLMError("模型返回中未找到 JSON 结构")


class LLMClient:
    def __init__(self):
        self.mode = CFG.llm_mode
        self.model = LLM_MODEL
        self.instances = CFG.instances
        self._last_health = None

    # ------------------------------------------------------------ 实例与健康
    def _pick_instance(self):
        if self.mode != "vllm":
            return None
        for name, inst in self.instances.items():
            if inst["healthy"] and not inst["removed"]:
                return name, inst
        raise LLMUnavailable("vLLM 实例全部不可用（已摘除）")

    def _mark_fail(self, name, inst):
        inst["fail"] += 1
        if inst["fail"] >= LLM_HEALTH_FAIL_LIMIT:
            inst["healthy"] = False
            inst["removed"] = True

    def _mark_ok(self, name, inst):
        inst["fail"] = 0
        inst["healthy"] = True

    def health(self, force=False):
        if self.mode != "vllm":
            return {"mode": "local", "healthy": True, "instances": {}, "checked_at": time.strftime("%H:%M:%S")}
        if self._last_health and not force:
            return self._last_health
        results = {}
        for name, inst in self.instances.items():
            try:
                req = urllib.request.Request(inst["endpoint"] + "/v1/models", headers=self._headers())
                with urllib.request.urlopen(req, timeout=3) as resp:
                    ok = resp.status == 200
                if ok:
                    self._mark_ok(name, inst)
                else:
                    self._mark_fail(name, inst)
            except Exception:
                self._mark_fail(name, inst)
            results[name] = {
                "healthy": inst["healthy"],
                "removed": inst["removed"],
                "fail": inst["fail"],
                "endpoint": inst["endpoint"],
            }
        self._last_health = {
            "mode": "vllm",
            "healthy": any(item["healthy"] for item in results.values()),
            "instances": results,
            "checked_at": time.strftime("%H:%M:%S"),
        }
        return self._last_health

    def _headers(self):
        return {"Content-Type": "application/json", "Authorization": "Bearer %s" % (LLM_API_KEY or "EMPTY")}

    # ------------------------------------------------------------ 基础调用
    def chat(self, system, user, temperature=0.2, max_tokens=1200, json_mode=False):
        if CFG.degrade.get("llm"):
            raise LLMUnavailable("vLLM 实例不可用（压测开关已开启）")
        picked = self._pick_instance()
        if not picked:
            time.sleep(CFG.local_engine_latency)
            return None  # 由调用方走本地引擎
        name, inst = picked
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(inst["endpoint"] + "/v1/chat/completions", data=data, headers=self._headers(), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=LLM_TIMEOUT) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self._mark_ok(name, inst)
            CFG.incr("llm_calls")
            return body["choices"][0]["message"]["content"]
        except Exception as exc:
            self._mark_fail(name, inst)
            raise LLMUnavailable("vLLM 调用失败（%s）：%s" % (name, exc))

    # ------------------------------------------------------------ 问答生成
    def generate_answer(self, question, clauses, history=None):
        system = (
            "你是券商合规部的问答助手。只能依据给定法规条款回答，不得编造条款；"
            "回答要给出明确结论、处理建议，并逐条引用条款。"
        )
        clause_text = "\n".join(
            "[%s] %s%s：%s（%s）" % (c["reg_id"], c["doc_title"], c["clause_no"], c["text"], c["status"])
            for c in clauses
        )
        user = "问题：%s\n\n可用法规条款：\n%s" % (question, clause_text)
        try:
            content = self.chat(system, user, temperature=0.2, max_tokens=900)
            if content:
                return {"answer": content.strip(), "engine": "vllm"}
        except LLMUnavailable:
            pass
        return {"answer": self._local_answer(question, clauses), "engine": "local"}

    def _local_answer(self, question, clauses):
        if not clauses:
            return "未在现行法规库中检索到直接依据。建议补充检索关键词，或提交合规部门人工确认后再对外答复。"
        top = clauses[:3]
        requirement_lines = []
        for clause in top:
            requirement_lines.append("- %s%s（%s）：%s" % (clause["doc_title"], clause["clause_no"], clause["status"], clause["text"]))
        advice = self._advice_by_tags(top)
        return (
            "结论：%s\n\n"
            "依据条款：\n%s\n\n"
            "处理建议：%s"
            % (self._conclusion_by_tags(top), "\n".join(requirement_lines), advice)
        )

    def _conclusion_by_tags(self, clauses):
        tags = set()
        for clause in clauses:
            tags.update(clause.get("tags", []))
        if tags & {"承诺收益", "保本保收益", "确定性判断", "稳赚不赔"}:
            return "宣传推介材料不得出现“稳赚不赔”“保本保收益”等承诺收益或确定性判断的表述，应向投资者充分揭示风险，并经合规审查后方可使用。"
        if tags & {"关联交易", "股东会审议", "净资产百分之五"}:
            return "与关联方发生的交易金额达到 3000 万元以上、且占最近一期经审计净资产绝对值 5% 以上的，应履行相应审议程序并及时披露。"
        if tags & {"反洗钱", "客户身份识别", "可疑交易", "黑名单"}:
            return "应执行客户身份识别、受益所有人识别与风险等级划分，持续开展尽职调查；身份资料与交易记录自业务关系结束起至少保存 5 年。"
        if tags & {"年度报告", "年报", "披露内容"}:
            return "年度报告应按格式准则完整披露必备要素，保证财务数据与审计报告一致，缺失章节须补齐后再披露。"
        if tags & {"内幕信息", "知情人", "内幕交易"}:
            return "内幕信息知情人应登记并履行保密义务，信息披露前不得泄露或据此从事交易。"
        return "该问题在现行有效法规中有明确要求，应按下列条款逐项核对业务事实，并留存执行记录。"

    def _advice_by_tags(self, clauses):
        tags = set()
        for clause in clauses:
            tags.update(clause.get("tags", []))
        if tags & {"承诺收益", "保本保收益", "确定性判断", "稳赚不赔"}:
            return "删除承诺收益、保本保收益及确定性判断类表述，补充风险揭示，宣传材料经合规审查后方可使用。"
        if tags & {"关联交易", "股东会审议", "净资产百分之五"}:
            return "核对交易金额与最近一期经审计净资产比例；达到标准的，补充审计/评估报告、提交股东会审议并披露。"
        if tags & {"反洗钱", "客户身份识别", "可疑交易", "黑名单"}:
            return "完成客户身份识别与名单筛查，命中名单的开展强化尽职调查；涉嫌洗钱的在 10 个工作日内提交可疑交易报告。"
        if tags & {"年度报告", "年报", "披露内容"}:
            return "按年度报告必备要素逐项核对，补齐缺失章节，确保财务数据与审计报告一致后披露。"
        if tags & {"内幕信息", "知情人", "内幕交易"}:
            return "严格控制知悉范围，完成内幕信息知情人登记与保密提醒，披露前不得泄露或利用该信息交易。"
        return "按上述条款逐项核对业务事实与材料表述，形成合规审查记录并留存依据。"

    # ------------------------------------------------------------ 审查评分
    def rubric_review(self, doc, parsed):
        """轨道 B：六维评分与语义问题。vLLM 不可用时抛异常，由上层给中性分。"""
        system = (
            "你是券商合规审查专家。请依据给定 Rubric 对披露文件做六维评分（0-100），"
            "并只输出 JSON：{\"dimensions\":{\"披露完整性\":..,\"表述准确性\":..,\"风险揭示充分性\":..,"
            "\"数据一致性\":..,\"法规引用合规性\":..,\"投资者保护\":..},\"issues\":[{\"type\":\"..\","
            "\"level\":\"High|Medium|Low\",\"page\":1,\"title\":\"..\",\"detail\":\"..\",\"suggestion\":\"..\","
            "\"basis_reg_ids\":[\"..\"]}],\"reasoning\":\"..\"}。只报告材料中确实存在的问题。"
        )
        user = "文件：%s（%s，共 %d 页）\n\n%s" % (
            doc["title"], doc.get("doc_type", ""), parsed["page_count"],
            "\n".join("[第%d页] %s" % (p["page"], p["text"]) for p in parsed["pages"]),
        )[:12000]
        try:
            content = self.chat(system, user, temperature=0.1, max_tokens=1400, json_mode=True)
            if content:
                result = _extract_json(content)
                CFG.incr("llm_calls")
                result["engine"] = "vllm"
                return result
        except LLMUnavailable:
            raise
        except LLMError:
            raise
        return self._local_rubric(doc, parsed)

    def _local_rubric(self, doc, parsed):
        meta = doc.get("meta", {})
        pages = parsed["pages"]
        issues = []
        penalty = {"披露完整性": 0, "表述准确性": 0, "风险揭示充分性": 0, "数据一致性": 0, "法规引用合规性": 0, "投资者保护": 0}

        required = meta.get("required_items") or []
        disclosed = set(meta.get("disclosed_items") or [])
        if required:
            missing = [item for item in required if item not in disclosed]
            if missing:
                penalty["披露完整性"] += min(30, 8 * len(missing))

        forbidden = ["稳赚不赔", "保本保收益", "保证收益", "收益有保障", "无风险", "零风险", "锁定稳定回报"]
        for page in pages:
            text = page["text"]
            hits = [word for word in forbidden if word in text]
            if hits:
                penalty["表述准确性"] += 12
                penalty["投资者保护"] += 8
            if "适合所有投资者" in text or ("无需" in text and "风险测评" in text):
                penalty["投资者保护"] += 15
                issues.append({
                    "type": "适当性管理表述不当",
                    "level": "Medium",
                    "page": page["page"],
                    "title": "宣传材料弱化投资者适当性要求",
                    "detail": "材料出现“适合所有投资者”“无需风险测评”等表述，弱化了适当性匹配与风险测评要求。",
                    "suggestion": "删除相关表述，补充投资者分类、风险测评与适当性匹配说明。",
                    "basis_reg_ids": ["CSRC-PROPER-2017-022", "LAW-SEC-2019-0088"],
                })

        # 风险因素定量分析检查
        for page in pages:
            text = page["text"]
            if ("风险" in text) and ("可能" in text):
                has_quant = bool(re.search(r"(敏感性|最不利|影响金额|预计减少|下降\s*\d|上升\s*\d|定量)", text))
                if not has_quant:
                    penalty["风险揭示充分性"] += 14
                    issues.append({
                        "type": "风险揭示缺少定量分析",
                        "level": "Medium",
                        "page": page["page"],
                        "title": "风险因素仅有定性描述，未作定量分析",
                        "detail": "该页风险表述使用“可能产生影响”等定性描述，未给出敏感性分析或最不利情形测算。",
                        "suggestion": "补充风险因素的定量分析或敏感性分析；无法定量的，明确说明最不利情形及影响路径。",
                        "basis_reg_ids": ["CSRC-PROSPECT-2023-026"],
                    })
                    break

        # 回购义务等重大事项的量化披露检查
        for page in pages:
            for sentence in re.split(r"[。；\n]", page["text"]):
                if "回购义务" in sentence and not re.search(r"(万元|亿元|%|比例|金额)", sentence):
                    penalty["披露完整性"] += 10
                    issues.append({
                        "type": "重大事项披露不充分",
                        "level": "Medium",
                        "page": page["page"],
                        "title": "回购义务未量化披露",
                        "detail": "材料提及可能承担回购义务，但未披露触发条件对应的金额、比例或测算依据。",
                        "suggestion": "补充回购义务的触发条件、金额上限、资金来源及对财务报表的影响。",
                        "basis_reg_ids": ["CSRC-INFO-2021-003", "LAW-SEC-2019-0078"],
                    })
                    break

        sums = meta.get("sums")
        if sums:
            detail_total = sum(float(d.get("value") or 0) for d in sums.get("details", []))
            total_value = float((sums.get("total") or {}).get("value") or 0)
            if abs(detail_total - total_value) > 0.01:
                penalty["数据一致性"] += 22

        for cite in meta.get("cited_regs", []):
            if cite.get("reg_id", "").startswith("LAW-SEC-2014"):
                penalty["法规引用合规性"] += 18

        concern = 0
        text_all = "".join(p["text"] for p in pages)
        if len(text_all) < 1500:
            concern += 4
        penalty["投资者保护"] += concern

        dims = {
            "披露完整性": max(40, 92 - penalty["披露完整性"]),
            "表述准确性": max(40, 94 - penalty["表述准确性"]),
            "风险揭示充分性": max(40, 90 - penalty["风险揭示充分性"]),
            "数据一致性": max(40, 96 - penalty["数据一致性"]),
            "法规引用合规性": max(40, 95 - penalty["法规引用合规性"]),
            "投资者保护": max(40, 93 - penalty["投资者保护"]),
        }
        reasoning = (
            "本地引擎按 Rubric 规则计算六维得分：披露完整性依据必备要素覆盖情况；表述准确性、投资者保护依据禁用表述扫描；"
            "风险揭示充分性依据是否包含敏感性分析或最不利情形；数据一致性依据明细与汇总勾稽；法规引用合规性依据引用版本时效。"
        )
        return {"dimensions": dims, "issues": issues, "reasoning": reasoning, "engine": "local"}

    # ------------------------------------------------------------ 汇合研判
    def coalesce_review(self, doc, track_results, diagnoses, retries):
        system = (
            "你是合规审查的主审。请综合规则轨道、模型评分轨道、法规交叉验证轨道的结果做宏观研判，"
            "说明各轨结论是否冲突、冲突时为何以规则为准，并给出整体风险判断。只输出 120 字以内的研判意见。"
        )
        summary_input = {
            "file": doc["title"],
            "tracks": [
                {"track": item["track"], "ok": item["ok"], "score": item.get("score"), "findings": len(item.get("findings", []))}
                for item in track_results
            ],
            "diagnosis_count": len(diagnoses),
            "levels": {level: sum(1 for d in diagnoses if d["level"] == level) for level in ("High", "Medium", "Low")},
            "retries": retries,
        }
        user = json.dumps(summary_input, ensure_ascii=False)
        try:
            content = self.chat(system, user, temperature=0.2, max_tokens=260)
            if content:
                return {"summary": content.strip(), "engine": "vllm"}
        except LLMUnavailable:
            pass
        high = sum(1 for d in diagnoses if d["level"] == "High")
        medium = sum(1 for d in diagnoses if d["level"] == "Medium")
        failed = [item["track"] for item in track_results if not item.get("ok")]
        conflict = "；".join(item.get("note") for item in track_results if item.get("note")) or "无"
        summary = (
            "三轨结果已汇合：规则轨道命中 %d 项硬红线，模型评分与法规交叉验证补充语义与时效判断，"
            "共形成 %d 条诊断（高 %d / 中 %d）。冲突处理原则为规则优先、模型补充，降级轨道：%s。%s"
            % (
                sum(len(item.get("findings", [])) for item in track_results if item["track"] == "A"),
                len(diagnoses), high, medium,
                "、".join(failed) if failed else "无",
                ("已执行 %d 次回退重审。" % retries) if retries else "",
            )
        )
        return {"summary": summary, "engine": "local"}

    # ------------------------------------------------------------ 报送草稿
    def draft_report(self, template_name, template, dataset):
        fields = dict(dataset.get("fields") or {})
        details = [dict(item) for item in dataset.get("details") or []]
        system = (
            "你是监管报送编制助手。请按给定模板把数据填入正确字段，不得修改数值，"
            "输出 JSON：{\"fields\":{...},\"details\":[...],\"notes\":[\"...\"]}。"
        )
        user = json.dumps({
            "template": template_name,
            "fields": fields,
            "details": details,
            "required_fields": template.get("required_fields", []),
        }, ensure_ascii=False)
        try:
            content = self.chat(system, user, temperature=0.0, max_tokens=1200, json_mode=True)
            if content:
                payload = _extract_json(content)
                return {
                    "fields": payload.get("fields") or fields,
                    "details": payload.get("details") or details,
                    "notes": payload.get("notes") or [],
                    "engine": "vllm",
                }
        except (LLMUnavailable, LLMError):
            pass
        notes = [
            "字段与明细取自业务系统，数值未做二次加工。",
            "报送前需经合规负责人复核并留存校验记录。",
        ]
        return {"fields": fields, "details": details, "notes": notes, "engine": "local"}


_CLIENT = None


def get_llm():
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = LLMClient()
    return _CLIENT
