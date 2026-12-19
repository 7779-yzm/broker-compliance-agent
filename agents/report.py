# -*- coding: utf-8 -*-
"""报送 Agent：取数 → 模板化生成 → 四项硬校验 → 多格式导出 → 落库留痕。

质量闸门：任一项硬校验不通过即中断退回，不生成下游文件、不进入导出环节。
所有取数按 tenant_id 过滤，多租户之间不串数据。
"""

import time

from config import SESSION_ARCHIVE_DAYS, TENANTS
from graph.state import add_degrade, add_error
from tools import exporters, reports_data, rules
from tools.llm import LLMUnavailable, get_llm


class ReportAgent:
    def __init__(self, repository):
        self.repo = repository
        self.llm = get_llm()

    def node_pipeline(self, state):
        request = state.get("request", {})
        tenant_id = state["tenant_id"]
        report_type = request.get("report_type")
        variant = request.get("variant") or "normal"
        steps = []
        state["report"] = {"report_type": report_type, "variant": variant, "steps": steps}

        # ① 业务系统取数（tenant_id 隔离）
        begin = time.time()
        template = reports_data.get_template(report_type)
        dataset = reports_data.get_dataset(tenant_id, report_type, variant)
        if not template or not dataset:
            state["status"] = "halted"
            state["report"]["error"] = "当前租户未配置该报送类型的数据（tenant_id=%s, type=%s）" % (tenant_id, report_type)
            add_error(state, "report_fetch", state["report"]["error"])
            self.repo.add_audit(tenant_id, state["thread_id"], "report.fetch_failed", {"report_type": report_type})
            steps.append({"name": "业务系统取数", "status": "failed", "ms": int((time.time() - begin) * 1000),
                          "detail": state["report"]["error"]})
            return state
        steps.append({
            "name": "业务系统取数",
            "status": "ok",
            "ms": int((time.time() - begin) * 1000),
            "detail": "取数完成：%d 条明细，租户隔离 tenant_id=%s" % (len(dataset.get("details", [])), tenant_id),
        })

        # ② 模板化生成（LLM 结构化草稿）
        begin = time.time()
        try:
            draft = self.llm.draft_report(template["name"], template, dataset)
            engine = draft.get("engine", "local")
        except LLMUnavailable as exc:
            draft = {
                "fields": dict(dataset.get("fields", {})),
                "details": [dict(item) for item in dataset.get("details", [])],
                "notes": ["vLLM 不可用，已按模板直接填充。"],
                "engine": "local",
            }
            engine = "local"
            add_degrade(state, "LLM_FALLBACK", "vLLM 不可用（%s），报送草稿由模板填充兜底" % exc)
        if engine != "vllm" and self.llm.mode == "vllm":
            add_degrade(state, "LLM_FALLBACK", "vLLM 未返回有效草稿，已使用模板填充兜底")
        fields = draft.get("fields") or {}
        details = draft.get("details") or []
        steps.append({
            "name": "模板化生成草稿",
            "status": "ok",
            "ms": int((time.time() - begin) * 1000),
            "detail": "生成 %d 个字段、%d 条明细（推理引擎：%s）" % (len(fields), len(details), engine),
        })

        # ③ 四项硬校验
        begin = time.time()
        checks = rules.check_report(template, fields, details)
        failed = [check["name"] for check in checks["checks"] if not check["passed"]]
        steps.append({
            "name": "四项硬校验",
            "status": "ok" if checks["passed"] else "failed",
            "ms": int((time.time() - begin) * 1000),
            "detail": "全部通过" if checks["passed"] else "未通过：%s" % "、".join(failed),
        })
        state["report"].update({
            "template": template,
            "fields": fields,
            "details": details,
            "notes": draft.get("notes", []),
            "engine": engine,
            "checks": checks,
        })

        if not checks["passed"]:
            state["status"] = "halted"
            state["report"]["status"] = "halted"
            add_degrade(
                state, "REPORT_CHECK_FAILED",
                "四项硬校验未通过（%s），已中断退回修改，未生成任何对外报送文件" % "、".join(failed),
            )
            self.repo.save_report(
                tenant_id, state["user_id"], state["thread_id"], report_type,
                template["name"], fields.get("报告期间", ""), "halted", checks, [],
            )
            self.repo.add_audit(tenant_id, state["thread_id"], "report.halted", {
                "report_type": report_type, "dataset_id": dataset["dataset_id"], "failed": failed,
            })
            steps.append({"name": "多格式导出", "status": "skipped", "ms": 0, "detail": "校验未通过，未进入导出"})
            steps.append({"name": "落库留痕", "status": "ok", "ms": 0, "detail": "已记录校验失败与审计事件"})
            return state

        # ④ 多格式导出
        begin = time.time()
        try:
            tenant_name = TENANTS.get(tenant_id, {}).get("name", tenant_id)
            artifacts = exporters.build_report_artifacts(
                tenant_id, tenant_name, report_type, template["name"], template,
                fields, details, checks, state["thread_id"],
            )
        except Exception as exc:
            state["status"] = "failed"
            state["report"]["status"] = "export_failed"
            add_error(state, "report_export", str(exc))
            add_degrade(state, "EXPORT_FAILED", "报送文件生成失败：%s" % exc)
            steps.append({"name": "多格式导出", "status": "failed", "ms": int((time.time() - begin) * 1000),
                          "detail": str(exc)})
            self.repo.add_audit(tenant_id, state["thread_id"], "report.export_failed", {"error": str(exc)})
            return state
        steps.append({
            "name": "多格式导出",
            "status": "ok",
            "ms": int((time.time() - begin) * 1000),
            "detail": "生成 %d 个文件：%s" % (len(artifacts), "、".join(a["type"].upper() for a in artifacts)),
        })
        state["report"].update({"status": "exported", "artifacts": artifacts})

        # ⑤ 落库留痕
        begin = time.time()
        record_id = self.repo.save_report(
            tenant_id, state["user_id"], state["thread_id"], report_type,
            template["name"], fields.get("报告期间", ""), "exported", checks, artifacts,
        )
        self.repo.add_audit(tenant_id, state["thread_id"], "report.exported", {
            "report_type": report_type,
            "dataset_id": dataset["dataset_id"],
            "record_id": record_id,
            "artifacts": [a["file"] for a in artifacts],
            "checks_passed": checks["passed"],
        })
        steps.append({
            "name": "落库留痕",
            "status": "ok",
            "ms": int((time.time() - begin) * 1000),
            "detail": "报送记录 #%s 已归档，会话与文件可追溯" % record_id,
        })
        state["report"]["record_id"] = record_id
        state["report"]["retention"] = {
            "session_archive_days": SESSION_ARCHIVE_DAYS,
            "audit_retention": "按券商合规要求保留 5 年",
        }
        state["metrics"]["report_ms"] = sum(step["ms"] for step in steps)
        return state
