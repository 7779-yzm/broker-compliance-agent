# 券商合规智能体平台

面向证券公司合规场景的多 Agent 平台：**合规咨询（RAG）→ 文档审查（三轨并行）→ 监管报送（五步流水线）**，
全链路带状态图编排、检查点断点续跑、租户隔离、审计留痕与可复现评测。

- 编排：自研 StateGraph 执行器（节点 / 条件边 / 检查点 / 断点续跑），8 节点装配
- Agent：路由（四分类）、问答（双路召回）、审查（三轨并行 + 核验回退）、报送（五步 + 四项硬校验）
- 工具分层：规则引擎 / 检索层 / 文档解析 / 导出器 / 模型网关，各层可独立替换
- 无 GPU 也能跑通：未配置模型时自动降级为本地确定性推理引擎，降级行为在界面上显式标注
- 技术栈：Python 3.10+（标准库为主，PDF 解析用 PyMuPDF，Excel 可选 openpyxl）

## 快速开始

```bash
python run.py                 # 启动后自动打开 http://127.0.0.1:8848
python run.py --port 9000 --no-browser
```

Windows 也可直接双击 `启动.bat`。

首次启动会在 `data/` 下生成 `platform.db`（SQLite），并自动执行过期会话归档与审计清理。

## 功能入口

| 模块 | 说明 |
| --- | --- |
| 合规咨询 | RAG 问答，输出结论、条款依据、出处、置信度与节点链路；检索超时降级 FAQ，推理失败降级抽取式答案 |
| 文档审查 | 内置样例或上传 PDF/TXT，三轨并行审查后输出综合评分、六维评分、五条诊断、页码与法规依据、核验与回退记录 |
| 监管报送 | 五步流水线生成草稿并做四项硬校验；通过后导出 Excel / XML / PDF，失败则中断退回且不生成文件 |
| 会话审计 | 按租户、意图、状态、关键词检索会话，可查看逐节点快照与审计事件 |
| 效果评测 | 本地运行审查召回/精确率、检索命中率/MRR 与消融对比 |
| 运行设置 | 降级压测开关（检索超时 / 推理不可用 / 单轨故障 / 强制核验不通过） |

## 目录结构

```
config.py                 环境变量、阈值、租户、运行期降级开关
run.py                    启动入口（依赖自检 + 打开浏览器）
app/                      HTTP 接入层：路由 / 鉴权 / 限流 / SSE / 静态资源
graph/                    状态图：共享状态、执行器、检查点
agents/                   4 个 Agent 与 8 节点状态图装配
tools/                    检索、规则引擎、文档解析、导出、模型网关
storage/                  schema.sql 与仓储层（SQLite / PostgreSQL 同构）
evaluation/               可复现评测集、指标、评测与消融执行
web/                      工作台前端（原生 JS，无外部 CDN）
data/                     法规库、FAQ、样例材料、报送数据、评测结果
output/                   导出文件
tests/                    单元测试
```

## 接入真实模型

```bash
# 1) 部署 OpenAI 兼容推理服务
python -m vllm.entrypoints.openai.api_server \
  --model Qwen/Qwen2.5-7B-Instruct --served-model-name Qwen2.5-7B-Instruct \
  --port 8001 --api-key EMPTY

# 2) 设置环境变量后启动
$env:LLM_BASE_URL="http://127.0.0.1:8001"
$env:LLM_MODEL="Qwen2.5-7B-Instruct"
$env:LLM_API_KEY="EMPTY"
python run.py
```

多实例通过 `LLM_INSTANCES="http://ip1:8001,http://ip2:8001"` 配置，连续 3 次健康检查失败自动摘除。

切换 PostgreSQL：安装 `psycopg2` 后设置 `COMPLIANCE_PG_DSN`，重启即自动建表，业务代码无需改动。

## 验证方式

```bash
python -m unittest discover -s tests -t . -v
```

覆盖状态图链路、闸门回退、单轨降级、多轮记忆、租户隔离、断点续跑、规则判定、检索召回与超时、
报送校验、三格式导出、HTTP/SSE 接口。

评测接口 `POST /api/eval/run {"seed": 42}`，当前基线（32 份合成材料 / 12 条检索问题）：

| 指标 | 本平台 | 关键词基线 |
| --- | --- | --- |
| 审查召回 | 94.3% | 88.6% |
| 审查精确率 | 100% | 22.1% |
| 检索命中率@5 | 91.7% | — |
| MRR | 0.875 | — |

评测用于回归与消融对比，不代表线上全量效果。

## 生产替换清单

| 层 | 当前实现 | 生产方案 |
| --- | --- | --- |
| 编排 | StateGraph 执行器 | langgraph StateGraph + PostgreSQL Checkpointer |
| 推理 | vLLM 客户端 / 本地引擎 | vLLM + Qwen2.5-7B-Instruct 多实例 |
| 检索 | BM25 + 哈希向量 + 精排 | Milvus + BGE-M3 双路召回 + BGE-Reranker |
| 存储 | SQLite | PostgreSQL（`COMPLIANCE_PG_DSN`） |
| 缓存 | `data/faq.json` | Redis |
| 接入 | 标准库 HTTPServer | FastAPI + Uvicorn / API 网关 |

## 数据口径

- **法规库**：条文取自中国人大网、中国政府网、证监会、证券业协会、上交所公开渠道，每条含条款号、版本状态、生效日期、`replaced_by` 与 `source_url`；失效条款保留，用于引用时效交叉验证。
- **审查样例**：依据公开披露文件结构编排的脱敏材料，发行主体与交易对手均为虚构。
- **报送数据**：真实报送数据无法公开获取，按交易所 / 反洗钱 / 巨潮模板构造脱敏样例。

## 能力边界

- 扫描件 PDF 依赖 OCR：当前只抽取文本层，低质量页会打标并提示人工复核。
- 本地检索为轻量实现（21 条节选条款），适合联调演示；正式知识库请切 Milvus + BGE-M3。
- 本地推理引擎为确定性规则化生成，用于无 GPU 环境验证链路；正式答询请接 vLLM。
- 平台输出为辅助意见，对外披露或报送前须经合规负责人复核。

更完整的部署说明见 [部署与使用说明.txt](部署与使用说明.txt)。
