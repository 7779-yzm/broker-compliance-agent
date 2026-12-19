# -*- coding: utf-8 -*-
"""平台配置：环境变量驱动，运行期阈值与降级开关集中管理。

部署形态：
  - 默认：零外部依赖启动（SQLite 存储 + 本地检索后端 + 离线推理引擎）
  - 生产：设置 LLM_BASE_URL 接入 vLLM；设置 COMPLIANCE_PG_DSN 切 PostgreSQL；
          检索后端可通过 VECTOR_BACKEND=milvus 扩展（见 tools/retrieval.py 适配接口）
"""

import os
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
WEB_DIR = os.path.join(BASE_DIR, "web")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
SQLITE_PATH = os.environ.get("COMPLIANCE_DB", os.path.join(DATA_DIR, "platform.db"))
PG_DSN = os.environ.get("COMPLIANCE_PG_DSN", "").strip()
SCHEMA_PATH = os.path.join(BASE_DIR, "storage", "schema.sql")
EVAL_RESULT_PATH = os.path.join(DATA_DIR, "eval_result.json")

HOST = os.environ.get("COMPLIANCE_HOST", "127.0.0.1")
PORT = int(os.environ.get("COMPLIANCE_PORT", "8848"))

APP_NAME = "券商合规智能体平台"
VERSION = "1.0.0"
BUILD = "2026.12"

# 接入层
AUTH_TOKEN = os.environ.get("COMPLIANCE_AUTH_TOKEN", "").strip()
RATE_LIMIT_PER_MIN = int(os.environ.get("COMPLIANCE_RATE_LIMIT", "300"))

# 推理层
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "Qwen2.5-7B-Instruct")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "EMPTY")
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "60"))
LLM_HEALTH_FAIL_LIMIT = 3            # 连续 3 次健康检查失败 → 摘除实例
LLM_INSTANCES = [x.strip() for x in os.environ.get("LLM_INSTANCES", "").split(",") if x.strip()]

# 检索层
RETRIEVAL_TIMEOUT = float(os.environ.get("RETRIEVAL_TIMEOUT", "3"))   # 3 秒超时 → FAQ 缓存
RETRIEVAL_TOP_K = int(os.environ.get("RETRIEVAL_TOP_K", "5"))
VECTOR_BACKEND = os.environ.get("VECTOR_BACKEND", "local").strip().lower()

# 审查层
REVIEW_TRACK_TIMEOUT = float(os.environ.get("REVIEW_TRACK_TIMEOUT", "120"))
NEUTRAL_TRACK_SCORE = 50             # 单轨失败 → 中性分
GATE_MAX_RETRY = int(os.environ.get("GATE_MAX_RETRY", "2"))
RELATED_PARTY_AMOUNT = 3000.0        # 万元
RELATED_PARTY_RATIO = 0.05           # 占最近一期经审计净资产

# 记忆与留存策略
SESSION_ARCHIVE_DAYS = int(os.environ.get("SESSION_ARCHIVE_DAYS", "90"))
AUDIT_RETAIN_YEARS = int(os.environ.get("AUDIT_RETAIN_YEARS", "5"))
LAW_RETAIN_POLICY = "法规知识库按版本化保留"

DEFAULT_TENANT = "TENANT-A"
TENANTS = {
    "TENANT-A": {"name": "华东证券股份有限公司", "short": "华东证券", "role": "试点券商"},
    "TENANT-B": {"name": "中原证券股份有限公司", "short": "中原证券", "role": "试点券商"},
    "TENANT-C": {"name": "南方证券股份有限公司", "short": "南方证券", "role": "试点券商"},
}

DATA_DISCLOSURE = (
    "法规条文取自中国人大网、中国政府网国务院公报、中国证监会、中国证券业协会、"
    "上海证券交易所公开渠道；审查样例材料与报送数据为脱敏构造，不代表任何真实机构的披露文件。"
)


class RuntimeConfig:
    """运行期可变配置：降级开关、阈值覆盖、模型实例健康状态。线程安全。"""

    def __init__(self):
        self._lock = threading.Lock()
        self.degrade = {
            "retrieval": False,   # 检索超时 → FAQ 缓存
            "llm": False,         # vLLM 实例不可用 → 本地降级/中性分
            "track": "",          # 指定审查轨道故障：A/B/C
        }
        self.force_gate_fail = False
        self.local_engine_latency = float(os.environ.get("LOCAL_ENGINE_LATENCY", "0.15"))
        self.retrieval_timeout = RETRIEVAL_TIMEOUT
        self.max_review_retry = GATE_MAX_RETRY
        self.review_track_timeout = REVIEW_TRACK_TIMEOUT
        self.instances = {}
        endpoints = LLM_INSTANCES or ([LLM_BASE_URL] if LLM_BASE_URL else [])
        for idx, endpoint in enumerate(endpoints):
            self.instances["vllm-%d" % idx] = {
                "endpoint": endpoint,
                "healthy": True,
                "fail": 0,
                "removed": False,
                "last_check": None,
            }
        self.llm_mode = "vllm" if endpoints else "local"
        self._reset_counters()

    def _reset_counters(self):
        self.counters = {
            "requests": 0,
            "degraded": 0,
            "llm_calls": 0,
            "retrieval_calls": 0,
            "cache_hits": 0,
        }

    def incr(self, key, value=1):
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + value

    def snapshot(self):
        with self._lock:
            return {
                "degrade": dict(self.degrade),
                "force_gate_fail": self.force_gate_fail,
                "llm_mode": self.llm_mode,
                "llm_model": LLM_MODEL,
                "llm_base_url": LLM_BASE_URL,
                "vector_backend": VECTOR_BACKEND,
                "storage_backend": "postgresql" if PG_DSN else "sqlite",
                "instances": {name: dict(inst) for name, inst in self.instances.items()},
                "counters": dict(self.counters),
                "thresholds": {
                    "retrieval_timeout": self.retrieval_timeout,
                    "review_track_timeout": self.review_track_timeout,
                    "neutral_track_score": NEUTRAL_TRACK_SCORE,
                    "gate_max_retry": self.max_review_retry,
                    "health_fail_limit": LLM_HEALTH_FAIL_LIMIT,
                    "related_party_ratio": RELATED_PARTY_RATIO,
                    "related_party_amount": RELATED_PARTY_AMOUNT,
                    "session_archive_days": SESSION_ARCHIVE_DAYS,
                    "audit_retain_years": AUDIT_RETAIN_YEARS,
                },
            }

    def update(self, payload):
        with self._lock:
            degrade = payload.get("degrade")
            if isinstance(degrade, dict):
                if "retrieval" in degrade:
                    self.degrade["retrieval"] = bool(degrade["retrieval"])
                if "llm" in degrade:
                    self.degrade["llm"] = bool(degrade["llm"])
                if "track" in degrade:
                    value = str(degrade["track"] or "").upper()
                    self.degrade["track"] = value if value in ("A", "B", "C") else ""
            if "force_gate_fail" in payload:
                self.force_gate_fail = bool(payload["force_gate_fail"])
            if "local_engine_latency" in payload:
                try:
                    self.local_engine_latency = max(0.0, min(3.0, float(payload["local_engine_latency"])))
                except (TypeError, ValueError):
                    pass
            if "max_review_retry" in payload:
                try:
                    self.max_review_retry = max(0, min(5, int(payload["max_review_retry"])))
                except (TypeError, ValueError):
                    pass
            if payload.get("reset_instances"):
                for inst in self.instances.values():
                    inst["healthy"] = True
                    inst["fail"] = 0
                    inst["removed"] = False
        return self.snapshot()


CFG = RuntimeConfig()
