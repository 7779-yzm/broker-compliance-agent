/* 券商合规智能体平台 · 工作台脚本（原生 JS，无外部依赖） */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const LEVEL_CLASS = { High: "high", Medium: "medium", Low: "low" };
const LEVEL_LABEL = { High: "高风险", Medium: "中风险", Low: "低风险" };
const INTENT_LABEL = { qa: "合规咨询", review: "文档审查", report: "监管报送", chat: "闲聊", null: "未识别" };
const STATUS_LABEL = { completed: "已完成", running: "执行中", halted: "校验中断", failed: "失败", interrupted: "已中断" };
const NODE_FALLBACK = {
  route: "入口路由", qa_retrieve: "法规检索", qa_generate: "答案生成",
  review_scan: "解析与三轨", review_merge: "汇合研判", review_gate: "核验门控",
  report_pipeline: "报送流水线", finalize: "收口与审计",
};

const S = {
  tenant: localStorage.getItem("compliance.tenant") || "TENANT-A",
  token: localStorage.getItem("compliance.token") || "",
  view: "workbench",
  tab: "chat",
  health: null,
  config: null,
  arch: null,
  docs: [],
  reportOptions: null,
  stats: null,
  selectedDoc: null,
  chat: { threadId: null, messages: [], last: null, events: [], running: false, draft: "", error: null },
  review: { selectedDoc: null, running: false, events: [], result: null, error: null },
  report: { type: null, variant: "normal", running: false, events: [], result: null, error: null },
  audit: { items: [], filters: { intent: "", status: "", q: "" }, loading: false },
  evaluation: null,
};

function esc(value) {
  return String(value === null || value === undefined ? "" : value).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

function pct(value) {
  if (value === null || value === undefined) return "--";
  return (Number(value) * 100).toFixed(1) + "%";
}

function fmtMs(ms) {
  if (!ms && ms !== 0) return "";
  return ms >= 1000 ? (ms / 1000).toFixed(2) + "s" : ms + "ms";
}

function fmtSize(bytes) {
  if (!bytes) return "";
  return bytes > 1024 * 1024 ? (bytes / 1024 / 1024).toFixed(1) + "MB" : Math.round(bytes / 1024) + "KB";
}

function nodeName(key) {
  if (S.arch && S.arch.nodes) {
    const hit = S.arch.nodes.find((item) => item.key === key);
    if (hit) return hit.name;
  }
  return NODE_FALLBACK[key] || key;
}

function toast(message, type) {
  const el = $("#toast");
  el.textContent = message;
  el.className = "toast" + (type === "error" ? " error" : "");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(path, options = {}) {
  const headers = Object.assign({ "Content-Type": "application/json", "X-Tenant-Id": S.tenant }, options.headers || {});
  if (S.token) headers["X-Auth-Token"] = S.token;
  const res = await fetch(path, {
    method: options.method || "GET",
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  if (!res.ok) {
    let message = "请求失败（" + res.status + "）";
    try {
      const data = await res.json();
      if (data.error && data.error.message) message = data.error.message;
    } catch (err) { /* ignore */ }
    throw new Error(message);
  }
  return res.json();
}

async function streamRun(payload, onEvent) {
  const headers = { "Content-Type": "application/json", "X-Tenant-Id": S.tenant };
  if (S.token) headers["X-Auth-Token"] = S.token;
  const res = await fetch("/api/run/stream", { method: "POST", headers, body: JSON.stringify(payload) });
  if (!res.ok) {
    let message = "请求失败（" + res.status + "）";
    try { const data = await res.json(); if (data.error) message = data.error.message; } catch (err) { /* ignore */ }
    throw new Error(message);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let result = null;
  let error = null;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index;
    while ((index = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      const line = chunk.split("\n").find((item) => item.startsWith("data: "));
      if (!line) continue;
      let event;
      try { event = JSON.parse(line.slice(6)); } catch (err) { continue; }
      if (event.type === "result") result = event;
      else if (event.type === "error") error = event.error;
      else onEvent(event);
    }
  }
  if (error) throw new Error(error.message || "执行失败");
  if (!result) throw new Error("连接中断，未收到执行结果");
  return result;
}

/* ------------------------------------------------------------ 基础渲染 */

const PAGE_META = {
  workbench: ["工作台", "合规咨询、文档审查与监管报送的统一入口"],
  audit: ["会话审计", "按租户逐会话回溯节点快照、降级事件与最终结论"],
  architecture: ["系统架构", "8 节点编排、4 个 Agent、工具分层与降级策略"],
  evaluation: ["效果评测", "本地可复现的审查召回、检索命中率与消融对比"],
  settings: ["运行设置", "阈值、降级压测开关与推理接入状态"],
};

function renderChrome() {
  $$(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === S.view));
  const meta = PAGE_META[S.view] || PAGE_META.workbench;
  $("#pageTitle").textContent = meta[0];
  $("#pageSubtitle").textContent = meta[1];
  document.title = meta[0] + " · 券商合规智能体平台";
}

function renderStatus() {
  const health = S.health;
  const chipStorage = $("#chipStorage");
  const chipLLM = $("#chipLLM");
  const chipRetrieval = $("#chipRetrieval");
  if (!health) {
    chipStorage.textContent = "状态加载中";
    chipStorage.className = "status-chip";
    return;
  }
  chipStorage.className = "status-chip ok";
  chipStorage.innerHTML = '<span class="dot"></span>存储 · ' + esc(health.storage.backend);
  const llmOk = health.llm && health.llm.healthy;
  chipLLM.className = "status-chip " + (llmOk ? "ok" : "warn");
  chipLLM.innerHTML = '<span class="dot"></span>推理 · ' + esc(health.llm.mode) + (health.llm.mode === "vllm" ? " · " + (llmOk ? "可用" : "降级") : "");
  const degrade = health.degrade || {};
  const active = [];
  if (degrade.retrieval) active.push("检索降级");
  if (degrade.llm) active.push("推理降级");
  if (degrade.track) active.push("单轨故障 " + degrade.track);
  chipRetrieval.className = "status-chip " + (active.length ? "warn" : "ok");
  chipRetrieval.innerHTML = '<span class="dot"></span>检索 · ' + esc(health.retrieval.backend) + (active.length ? " · " + esc(active.join(" / ")) : "");
}

function renderTenants() {
  const select = $("#tenantSelect");
  const tenants = (S.health && S.health.tenants) || [{ id: S.tenant, name: S.tenant, short: S.tenant }];
  select.innerHTML = tenants.map((item) => '<option value="' + esc(item.id) + '">' + esc(item.name) + "</option>").join("");
  if (!tenants.some((item) => item.id === S.tenant)) S.tenant = tenants[0].id;
  select.value = S.tenant;
  const current = tenants.find((item) => item.id === S.tenant);
  $("#tenantMeta").textContent = current ? current.id : "";
}

function render() {
  renderChrome();
  const view = $("#view");
  if (S.view === "workbench") renderWorkbench(view);
  else if (S.view === "audit") renderAudit(view);
  else if (S.view === "architecture") renderArchitecture(view);
  else if (S.view === "evaluation") renderEvaluation(view);
  else renderSettings(view);
}

/* ------------------------------------------------------------ 工作台 */

function renderWorkbench(root) {
  root.innerHTML = `
    <div class="tabs mb-12">
      <button class="tab ${S.tab === "chat" ? "active" : ""}" data-tab="chat">合规咨询</button>
      <button class="tab ${S.tab === "review" ? "active" : ""}" data-tab="review">文档审查</button>
      <button class="tab ${S.tab === "report" ? "active" : ""}" data-tab="report">监管报送</button>
    </div>
    <div id="tabBody"></div>`;
  $$(".tab", root).forEach((tab) => tab.addEventListener("click", () => {
    S.tab = tab.dataset.tab;
    render();
  }));
  const body = $("#tabBody", root);
  if (S.tab === "chat") renderChat(body);
  else if (S.tab === "review") renderReview(body);
  else renderReport(body);
}

/* ---------------- 合规咨询 ---------------- */

function renderChat(root) {
  root.innerHTML = `
    <div class="grid grid-2">
      <div class="card">
        <div class="card-head">
          <h3>合规咨询</h3>
          <div class="form-row">
            <span class="hint" id="chatThread">${S.chat.threadId ? "会话 " + esc(S.chat.threadId) : "新会话"}</span>
            <button class="ghost-btn" id="chatNew">新会话</button>
          </div>
        </div>
        <div class="card-body">
          <div class="suggestions" id="chatSuggestions"></div>
          <div class="chat-shell">
            <div class="chat-log" id="chatLog"></div>
            <div class="chat-input">
              <textarea class="textarea" id="chatInput" placeholder="描述你的合规问题，例如：新产品宣传材料里写“稳赚不赔”，可以吗？（Ctrl + Enter 发送）"></textarea>
              <button class="btn" id="chatSend">发送</button>
            </div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><h3>推理链与依据</h3><span class="hint">节点级实时回传</span></div>
        <div class="card-body" id="chatSide"></div>
      </div>
    </div>`;

  const suggestions = [
    "宣传材料里写“稳赚不赔”可以吗？",
    "关联交易多少钱需要提交股东会审议？",
    "客户身份识别有哪些要求？",
    "年报必须披露哪些内容？",
  ];
  $("#chatSuggestions").innerHTML = suggestions
    .map((item) => '<button class="suggestion" data-q="' + esc(item) + '">' + esc(item) + "</button>").join("");
  $$("#chatSuggestions .suggestion").forEach((btn) => btn.addEventListener("click", () => {
    S.chat.draft = btn.dataset.q;
    $("#chatInput").value = S.chat.draft;
    sendChat();
  }));

  const input = $("#chatInput");
  input.value = S.chat.draft || "";
  input.addEventListener("input", () => { S.chat.draft = input.value; });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); sendChat(); }
  });
  $("#chatSend").addEventListener("click", sendChat);
  $("#chatNew").addEventListener("click", () => {
    S.chat = { threadId: null, messages: [], last: null, events: [], running: false, draft: "", error: null };
    render();
  });
  renderChatLog();
  renderChatSide();
}

function renderChatLog() {
  const log = $("#chatLog");
  if (!log) return;
  if (!S.chat.messages.length) {
    log.innerHTML = '<div class="empty">可咨询适当性、信息披露、关联交易、反洗钱、研究报告等合规问题。<br/>回答会给出条款依据、出处与置信度，检索或推理降级时会明确标注。</div>';
    return;
  }
  log.innerHTML = S.chat.messages.map((message) => {
    if (message.role === "user") {
      return '<div class="message user"><div class="bubble">' + esc(message.content) + '</div><div class="meta">' + esc(message.time || "") + "</div></div>";
    }
    return '<div class="message"><div class="bubble">' + esc(message.content) + '</div><div class="meta">' +
      (message.confidence !== undefined && message.confidence !== null ? "置信度 " + pct(message.confidence) + " · " : "") +
      esc(message.time || "") + "</div></div>";
  }).join("");
  log.scrollTop = log.scrollHeight;
}

function renderChatSide() {
  const side = $("#chatSide");
  if (!side) return;
  const view = S.chat.last;
  const events = S.chat.events;
  let html = "";

  if (S.chat.running) {
    html += '<div class="callout info mb-12"><span class="spin"></span>正在执行：' + esc(events.length ? nodeName(events[events.length - 1].step.node) : "入口路由") + " 之后……</div>";
  }
  if (S.chat.error) {
    html += '<div class="callout bad mb-12">' + esc(S.chat.error) + "</div>";
  }

  const trace = (view && view.trace) || events.map((item) => item.step);
  if (trace && trace.length) {
    html += '<div class="section-title">执行链路</div><div class="timeline">';
    html += trace.map((step) => `
      <div class="tl-item ${step.status === "error" ? "error" : "done"}">
        <div class="tl-dot"></div>
        <div class="tl-body">
          <div class="tl-title"><span class="name">${esc(nodeName(step.node))}</span>
            <span class="badge plain">${esc(step.node)}</span>
            <span class="muted tiny">${fmtMs(step.ms)}</span></div>
          <div class="tl-note">${esc(step.at || "")}</div>
        </div>
      </div>`).join("");
    html += "</div>";
  }

  if (view) {
    const degraded = view.degraded || [];
    if (degraded.length) {
      html += '<div class="section-title">降级与风险提示</div>';
      html += degraded.map((item) => '<div class="callout warn mb-8"><strong>' + esc(item.code) + "</strong> · " + esc(item.message) + "</div>").join("");
    }
    if ((view.citations || []).length) {
      html += '<div class="section-title">引用依据（' + view.citations.length + "）</div>";
      html += '<div class="table-wrap"><table class="table"><thead><tr><th>条款</th><th>状态</th><th>相关度</th></tr></thead><tbody>';
      html += view.citations.map((item) => `
        <tr>
          <td><div>${esc(item.doc_title)}${esc(item.clause_no)}</div><div class="tiny muted">${esc(item.reg_id)}</div></td>
          <td><span class="badge ${item.status === "现行有效" ? "ok" : "bad"}">${esc(item.status)}</span></td>
          <td class="num">${item.score === null || item.score === undefined ? "--" : pct(item.score)}</td>
        </tr>`).join("");
      html += "</tbody></table></div>";
    }
    if (view.answer) {
      html += '<div class="section-title">结论</div><div class="callout">' + esc(view.answer) + "</div>";
    }
    if (view.route) {
      html += '<div class="section-title">路由结果</div><div class="kv">' +
        '<div class="k">意图</div><div class="v">' + esc(INTENT_LABEL[view.intent] || view.intent) + "</div>" +
        '<div class="k">置信度</div><div class="v">' + pct(view.route.confidence) + "</div>" +
        '<div class="k">命中线索</div><div class="v">' + esc((view.route.cues || []).join("、") || "无") + "</div>" +
        "</div>";
    }
  }
  if (!html) html = '<div class="empty">发送问题后，这里展示节点执行链路、引用条款与降级提示。</div>';
  side.innerHTML = html;
}

async function sendChat() {
  if (S.chat.running) return;
  const input = $("#chatInput");
  const text = (input && input.value || "").trim();
  if (!text) { toast("请输入问题"); return; }
  S.chat.messages.push({ role: "user", content: text, time: new Date().toLocaleTimeString("zh-CN") });
  S.chat.draft = "";
  if (input) input.value = "";
  S.chat.running = true;
  S.chat.events = [];
  S.chat.error = null;
  renderChatLog();
  renderChatSide();

  try {
    const payload = { kind: "chat", text };
    if (S.chat.threadId) payload.thread_id = S.chat.threadId;
    const result = await streamRun(payload, (event) => {
      if (event.type === "node") {
        S.chat.events.push(event);
        renderChatSide();
      }
    });
    S.chat.threadId = result.view.thread_id;
    S.chat.last = result.view;
    S.chat.messages.push({
      role: "assistant",
      content: result.view.answer || result.summary || "（无回答）",
      confidence: result.view.confidence,
      time: new Date().toLocaleTimeString("zh-CN"),
    });
  } catch (error) {
    S.chat.error = error.message;
    S.chat.messages.push({ role: "assistant", content: "执行失败：" + error.message, time: new Date().toLocaleTimeString("zh-CN") });
  } finally {
    S.chat.running = false;
    renderChatLog();
    renderChatSide();
    $("#chatThread").textContent = S.chat.threadId ? "会话 " + S.chat.threadId : "新会话";
  }
}

/* ---------------- 文档审查 ---------------- */

function renderReview(root) {
  const review = S.review;
  root.innerHTML = `
    <div class="grid grid-2">
      <div class="card">
        <div class="card-head"><h3>待审文件</h3><span class="hint">页级解析 · 三轨并行</span></div>
        <div class="card-body">
          <div class="doc-list" id="docList"></div>
          <div class="divider"></div>
          <div class="form-row">
            <input type="file" id="reviewUpload" class="input" accept=".pdf,.txt,.md" style="flex:1" />
            <button class="btn ghost" id="reviewUploadBtn">上传并解析</button>
          </div>
          <div class="tiny muted mt-8">支持 PDF（PyMuPDF 抽取文本层）与 TXT/MD；扫描件页会标记为低质量并提示人工复核。</div>
          <div class="divider"></div>
          <button class="btn" id="reviewStart" style="width:100%">开始审查</button>
          <div class="tiny muted mt-8" id="reviewHint">规则轨检查硬红线，模型轨做六维评分，交叉验证轨核对法规时效；任一轨失败会降级为中性分。</div>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><h3>审查结果</h3><span class="hint" id="reviewElapsed"></span></div>
        <div class="card-body" id="reviewResult"></div>
      </div>
    </div>`;

  const docs = S.docs || [];
  if (!S.review.selectedDoc && docs.length) S.review.selectedDoc = docs[0].doc_id;
  $("#docList").innerHTML = docs.length ? docs.map((doc) => `
    <div class="doc-item ${doc.doc_id === S.review.selectedDoc ? "active" : ""}" data-doc="${esc(doc.doc_id)}">
      <div class="doc-icon">${doc.source === "upload" ? "UP" : "PDF"}</div>
      <div>
        <div class="doc-title">${esc(doc.title)}</div>
        <div class="doc-meta">${esc(doc.doc_type)} · ${doc.page_count} 页 · ${doc.source === "upload" ? "上传文档" : "内置样例"}</div>
      </div>
    </div>`).join("") : '<div class="empty">暂无文档，请上传 PDF/TXT 文件。</div>';

  $$("#docList .doc-item").forEach((item) => item.addEventListener("click", () => {
    S.review.selectedDoc = item.dataset.doc;
    renderReview(root);
  }));
  $("#reviewStart").addEventListener("click", runReview);
  $("#reviewUploadBtn").addEventListener("click", uploadReviewDoc);
  renderReviewResult();
}

function renderReviewResult() {
  const box = $("#reviewResult");
  if (!box) return;
  const state = S.review;
  if (state.running) {
    const last = state.events.length ? state.events[state.events.length - 1].step : null;
    box.innerHTML = '<div class="callout info"><span class="spin"></span>审查执行中：' + esc(last ? nodeName(last.node) : "文档解析") +
      "（三轨并行阶段通常最耗时）</div>" + progressTimeline(state.events);
    return;
  }
  if (state.error) { box.innerHTML = '<div class="callout bad">' + esc(state.error) + "</div>"; return; }
  if (!state.result) {
    box.innerHTML = '<div class="empty">选择文件后点击“开始审查”。<br/>结果包含综合评分、六维评分、五元组诊断、法规依据、页码定位与核验记录。</div>';
    return;
  }
  box.innerHTML = reviewResultHtml(state.result);
}

function progressTimeline(events) {
  if (!events.length) return "";
  return '<div class="timeline mt-12">' + events.map((event) => `
    <div class="tl-item done"><div class="tl-dot"></div><div class="tl-body">
      <div class="tl-title"><span class="name">${esc(nodeName(event.step.node))}</span>
      <span class="badge plain">${esc(event.step.node)}</span>
      <span class="muted tiny">${fmtMs(event.step.ms)}</span></div>
    </div></div>`).join("") + "</div>";
}

function scoreRing(score) {
  const safe = Number(score || 0);
  const radius = 46;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference * (1 - Math.max(0, Math.min(100, safe)) / 100);
  const color = safe >= 80 ? "#2f6b4f" : safe >= 60 ? "#a9761d" : "#b2433c";
  return `<div class="score-ring">
    <svg width="112" height="112">
      <circle cx="56" cy="56" r="${radius}" stroke="#e8efea" stroke-width="9" fill="none"></circle>
      <circle cx="56" cy="56" r="${radius}" stroke="${color}" stroke-width="9" fill="none"
        stroke-linecap="round" stroke-dasharray="${circumference}" stroke-dashoffset="${offset}"></circle>
    </svg>
    <div class="value"><div class="num" style="color:${color}">${score === null || score === undefined ? "--" : score}</div><div class="unit">综合评分</div></div>
  </div>`;
}

function dimsHtml(dimensions) {
  if (!dimensions) return "";
  return '<div class="dim-list">' + Object.entries(dimensions).map(([name, value]) => `
    <div class="dim"><span class="muted">${esc(name)}</span>
      <div class="track"><div class="fill" style="width:${Math.max(0, Math.min(100, Number(value)))}%"></div></div>
      <span class="num">${Math.round(Number(value))}</span></div>`).join("") + "</div>";
}

function diagnosesHtml(diagnoses) {
  if (!diagnoses || !diagnoses.length) return '<div class="callout ok">未发现规则或模型可判定的问题。</div>';
  return diagnoses.map((item) => `
    <div class="diagnosis ${LEVEL_CLASS[item.level] || "low"}">
      <div class="diag-head">
        <span class="badge ${LEVEL_CLASS[item.level] || "low"}">${esc(LEVEL_LABEL[item.level] || item.level)}</span>
        <span class="diag-title">${esc(item.title || item.type)}</span>
        <span class="badge plain">第 ${item.page} 页</span>
        <span class="badge plain">${esc(item.diagnosis_id)}</span>
        <span class="badge plain">轨道 ${esc((item.tracks || [item.source_track]).join("+"))}</span>
      </div>
      <div class="diag-detail">${esc(item.detail)}</div>
      <div class="diag-basis">${(item.basis || []).map((basis) => '<div class="basis-item">依据：' +
        esc(basis.doc_title) + esc(basis.clause_no) + "（" + esc(basis.status) + "，" + esc(basis.version || "") + "）</div>").join("")}</div>
      <div class="diag-suggestion">建议：${esc(item.suggestion)}</div>
      <div class="diag-scope">影响范围：${esc(item.scope)}</div>
      ${item.evidence ? '<div class="diag-foot"><span>原文：' + esc(item.evidence) + "</span></div>" : ""}
      ${item.resolution ? '<div class="diag-foot"><span class="badge ok">回退重审</span><span>' + esc(item.resolution) + "</span></div>" : ""}
    </div>`).join("");
}

function tracksHtml(tracks) {
  if (!tracks) return "";
  return '<div class="grid grid-3">' + tracks.map((track) => `
    <div class="arch-item">
      <h4>轨道 ${esc(track.track)} · ${esc(track.label || "")}</h4>
      <p>${track.ok ? esc(track.summary || "") : '<span class="badge bad">失败</span> ' + esc(track.note || "")}</p>
      <div class="pill-list">
        <span class="pill">耗时 ${fmtMs(track.ms)}</span>
        <span class="pill">评分 ${track.score}</span>
        <span class="pill">${track.ok ? "已完成" : "已降级"}</span>
      </div>
      ${track.reasoning ? '<p class="mt-8">' + esc(track.reasoning) + "</p>" : ""}
    </div>`).join("") + "</div>";
}

function degradedHtml(degraded) {
  if (!degraded || !degraded.length) return "";
  return '<div class="section-title">降级与提示</div>' + degraded
    .map((item) => '<div class="callout warn mb-8"><strong>' + esc(item.code) + "</strong> · " + esc(item.message) + "</div>").join("");
}

function reviewResultHtml(view) {
  const review = view.review || {};
  const doc = review.doc || {};
  const gate = review.gate || {};
  const levels = review.level_distribution || {};
  let html = "";
  html += '<div class="result-head">' + scoreRing(review.overall_score) +
    '<div style="flex:1;min-width:0">' + dimsHtml(review.dimensions) + "</div></div>";
  html += '<div class="kv mt-12">' +
    '<div class="k">文件</div><div class="v">' + esc(doc.title) + "</div>" +
    '<div class="k">类型 / 页数</div><div class="v">' + esc(doc.doc_type) + " · " + esc(doc.page_count) + " 页 · " + esc((doc.total_chars || 0).toLocaleString()) + " 字符</div>" +
    '<div class="k">解析引擎</div><div class="v">' + esc((review.parse || {}).engine || "") + "</div>" +
    '<div class="k">风险分布</div><div class="v"><span class="badge high">高 ' + (levels.High || 0) + '</span> <span class="badge medium">中 ' + (levels.Medium || 0) + '</span> <span class="badge low">低 ' + (levels.Low || 0) + "</span></div>" +
    "</div>";
  if (review.summary) html += '<div class="callout info mt-12">' + esc(review.summary) + "</div>";
  html += '<div class="section-title">核验门控</div>';
  html += '<div class="callout ' + (gate.passed ? "ok" : "bad") + '">' +
    (gate.passed ? "核验通过" : "核验未通过") + " · 第 " + (gate.attempts || 1) + " 次 · 校验 " + (gate.checked || 0) + " 条" +
    (gate.override ? " · 已达最大重审次数，转人工复核" : "") +
    (gate.failures && gate.failures.length ? "<br/>" + gate.failures.slice(0, 4).map((item) => esc(item.reason)).join("<br/>") : "") +
    "</div>";
  html += '<div class="section-title">三轨执行</div>' + tracksHtml(review.tracks);
  html += '<div class="section-title">链式研判（CoT）</div><div class="callout">' + (review.cot || []).map((line) => esc(line)).join("<br/>") + "</div>";
  html += '<div class="section-title">诊断清单（' + (review.diagnoses || []).length + "）</div>" + diagnosesHtml(review.diagnoses);
  html += degradedHtml(view.degraded);
  return html;
}

async function runReview() {
  if (S.review.running) return;
  if (!S.review.selectedDoc) { toast("请选择待审文件"); return; }
  S.review.running = true;
  S.review.events = [];
  S.review.result = null;
  S.review.error = null;
  renderReviewResult();
  try {
    const result = await streamRun({ kind: "review", doc_id: S.review.selectedDoc }, (event) => {
      if (event.type === "node") { S.review.events.push(event); renderReviewResult(); }
    });
    S.review.result = result.view;
    const elapsed = $("#reviewElapsed");
    if (elapsed && result.view.review) elapsed.textContent = "总耗时 " + fmtMs(result.view.review.review_ms);
  } catch (error) {
    S.review.error = error.message;
    toast(error.message, "error");
  } finally {
    S.review.running = false;
    renderReviewResult();
  }
}

async function uploadReviewDoc() {
  const input = $("#reviewUpload");
  if (!input.files || !input.files[0]) { toast("请选择文件"); return; }
  const file = input.files[0];
  try {
    const buffer = await file.arrayBuffer();
    let binary = "";
    const bytes = new Uint8Array(buffer);
    for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
    const payload = { filename: file.name, content_base64: btoa(binary) };
    const result = await api("/api/documents/upload", { method: "POST", body: payload });
    toast("已解析 " + result.title + "（" + result.page_count + " 页）");
    S.review.selectedDoc = result.doc_id;
    await loadBase();
    render();
  } catch (error) {
    toast(error.message, "error");
  }
}

/* ---------------- 监管报送 ---------------- */

function availableDatasets(type) {
  const options = (S.reportOptions && S.reportOptions.datasets) || [];
  return options.filter((item) => item.report_type === type);
}

function renderReport(root) {
  const options = S.reportOptions || { templates: [], datasets: [] };
  if (!S.report.type && options.templates.length) S.report.type = options.templates[0].type;
  const datasets = availableDatasets(S.report.type);
  if (datasets.length && !datasets.some((item) => item.variant === S.report.variant)) S.report.variant = datasets[0].variant;
  root.innerHTML = `
    <div class="grid grid-2">
      <div class="card">
        <div class="card-head"><h3>报送任务</h3><span class="hint">按租户隔离取数</span></div>
        <div class="card-body">
          <div class="form-field mb-12">
            <label>报送类型</label>
            <select class="input" id="reportType">
              ${options.templates.map((item) => '<option value="' + esc(item.type) + '" ' + (item.type === S.report.type ? "selected" : "") + ">" + esc(item.name) + " · " + esc(item.target) + "</option>").join("")}
            </select>
          </div>
          <div class="form-field mb-12">
            <label>数据版本</label>
            <select class="input" id="reportVariant">
              ${datasets.map((item) => '<option value="' + esc(item.variant) + '" ' + (item.variant === S.report.variant ? "selected" : "") + ">" + esc(item.variant_label) + "</option>").join("") || '<option value="">当前租户未配置</option>'}
            </select>
          </div>
          <div class="tiny muted mb-12">流程：取数 → 模板化生成 → 四项硬校验 → 多格式导出 → 落库留痕。任一项校验不通过即中断退回。</div>
          <button class="btn" id="reportStart" style="width:100%">生成并校验</button>
          <div class="divider"></div>
          <div class="kv">
            <div class="k">校验项</div><div class="v">必填字段 / 数值区间 / 明细合计≡汇总 / 法规格式</div>
            <div class="k">导出格式</div><div class="v">Excel（交易所）· XML（反洗钱）· PDF（巨潮/归档）</div>
          </div>
        </div>
      </div>
      <div class="card">
        <div class="card-head"><h3>报送结果</h3><span class="hint">草稿与校验留痕</span></div>
        <div class="card-body" id="reportResult"></div>
      </div>
    </div>`;
  $("#reportType").addEventListener("change", (event) => {
    S.report.type = event.target.value;
    S.report.variant = "normal";
    S.report.result = null;
    S.report.error = null;
    render();
  });
  $("#reportVariant").addEventListener("change", (event) => { S.report.variant = event.target.value; });
  $("#reportStart").addEventListener("click", runReport);
  renderReportResult();
}

function reportResultHtml(view) {
  const report = view.report || {};
  const template = report.template || {};
  const checks = report.checks || { checks: [] };
  const fields = report.fields || {};
  const details = report.details || [];
  const artifacts = report.artifacts || [];
  const steps = report.steps || [];
  let html = "";

  html += '<div class="section-title">五步流水线</div><div class="step-grid">';
  html += steps.map((step, index) => {
    const cls = step.status === "failed" ? "failed" : step.status === "skipped" ? "skip" : "done";
    return '<div class="step-row ' + cls + '"><div class="step-index">' + (index + 1) + "</div><div><div>" + esc(step.name) +
      '</div><div class="detail">' + esc(step.detail) + "</div></div><div class=\"tiny muted\">" + fmtMs(step.ms) + "</div></div>";
  }).join("") + "</div>";

  if (report.error) {
    html += '<div class="callout bad mt-12">' + esc(report.error) + "</div>";
  }

  html += '<div class="section-title">四项硬校验</div>';
  html += checks.checks.map((check) => '<div class="check-item"><div class="check-mark ' + (check.passed ? "ok" : "bad") + '">' +
    (check.passed ? "✓" : "!") + "</div><div><div>" + esc(check.name) + "</div><div class=\"tiny muted\">" + esc(check.detail) + "</div></div></div>").join("");

  if (Object.keys(fields).length) {
    html += '<div class="section-title">报送草稿</div><div class="table-wrap"><table class="table"><tbody>';
    html += Object.entries(fields).map(([key, value]) => "<tr><td class=\"muted\" style=\"width:150px\">" + esc(key) + '</td><td class="num">' + esc(value) + "</td></tr>").join("");
    html += "</tbody></table></div>";
  }

  if (details.length) {
    const columns = template.detail_columns || Object.keys(details[0] || {});
    html += '<div class="section-title">明细数据（' + details.length + " 条）</div><div class=\"table-wrap\"><table class=\"table\"><thead><tr>" +
      columns.map((name) => "<th>" + esc(name) + "</th>").join("") + "</tr></thead><tbody>";
    html += details.map((row) => "<tr>" + columns.map((name) => {
      const value = row[name];
      return "<td" + (typeof value === "number" ? ' class="num"' : "") + ">" + esc(value) + "</td>";
    }).join("") + "</tr>").join("");
    html += "</tbody></table></div>";
  }

  if (artifacts.length) {
    html += '<div class="section-title">导出文件</div><div class="form-row">';
    html += artifacts.map((item) => '<a class="btn subtle small" href="' + esc(item.url) + '?download=1" target="_blank" rel="noopener">' +
      esc(item.label) + " · " + fmtSize(item.size) + "</a>").join("");
    html += "</div>";
  }
  if (report.notes && report.notes.length) {
    html += '<div class="section-title">编制说明</div><div class="callout">' + report.notes.map((note) => esc(note)).join("<br/>") + "</div>";
  }
  if (report.retention) {
    html += '<div class="tiny muted mt-8">留存策略：会话归档 ' + esc(report.retention.session_archive_days) + " 天 · 审计留痕 " + esc(report.retention.audit_retention) + "</div>";
  }
  html += degradedHtml(view.degraded);
  return html;
}

function renderReportResult() {
  const box = $("#reportResult");
  if (!box) return;
  if (S.report.running) {
    const last = S.report.events.length ? S.report.events[S.report.events.length - 1].step : null;
    box.innerHTML = '<div class="callout info"><span class="spin"></span>报送流水线执行中：' + esc(last ? nodeName(last.node) : "业务系统取数") + "</div>" + progressTimeline(S.report.events);
    return;
  }
  if (S.report.error) { box.innerHTML = '<div class="callout bad">' + esc(S.report.error) + "</div>"; return; }
  if (!S.report.result) {
    box.innerHTML = '<div class="empty">选择报送类型与数据版本后点击“生成并校验”。<br/>问题数据会触发硬校验中断与退回说明，正常数据可下载三种格式文件。</div>';
    return;
  }
  box.innerHTML = reportResultHtml(S.report.result);
}

async function runReport() {
  if (S.report.running) return;
  if (!S.report.type) { toast("请选择报送类型"); return; }
  S.report.running = true;
  S.report.events = [];
  S.report.result = null;
  S.report.error = null;
  renderReportResult();
  try {
    const result = await streamRun({ kind: "report", report_type: S.report.type, variant: S.report.variant }, (event) => {
      if (event.type === "node") { S.report.events.push(event); renderReportResult(); }
    });
    S.report.result = result.view;
  } catch (error) {
    S.report.error = error.message;
    toast(error.message, "error");
  } finally {
    S.report.running = false;
    renderReportResult();
  }
}

/* ------------------------------------------------------------ 会话审计 */

async function loadAudit() {
  const params = new URLSearchParams();
  if (S.audit.filters.intent) params.set("intent", S.audit.filters.intent);
  if (S.audit.filters.status) params.set("status", S.audit.filters.status);
  if (S.audit.filters.q) params.set("q", S.audit.filters.q);
  params.set("limit", "100");
  const data = await api("/api/sessions?" + params.toString());
  S.audit.items = data.items || [];
  return data;
}

function renderAudit(root) {
  root.innerHTML = `
    <div class="card">
      <div class="card-head"><h3>会话列表</h3><span class="hint">按租户隔离 · 仅展示当前租户</span></div>
      <div class="card-body">
        <div class="toolbar">
          <select class="select" id="auditIntent">
            <option value="">全部意图</option>
            ${Object.entries(INTENT_LABEL).filter(([key]) => key && key !== "chat").map(([key, label]) => '<option value="' + key + '">' + label + "</option>").join("")}
          </select>
          <select class="select" id="auditStatus">
            <option value="">全部状态</option>
            <option value="completed">已完成</option>
            <option value="halted">校验中断</option>
            <option value="failed">失败</option>
          </select>
          <input class="input" id="auditKeyword" placeholder="搜索会话号 / 摘要 / 用户" />
          <button class="btn ghost" id="auditSearch">查询</button>
          <span class="hint" id="auditCount"></span>
        </div>
        <div class="table-wrap" id="auditTable"><div class="empty">加载中……</div></div>
        <div class="tiny muted mt-12" id="auditRetention"></div>
      </div>
    </div>`;

  $("#auditIntent").value = S.audit.filters.intent;
  $("#auditStatus").value = S.audit.filters.status;
  $("#auditKeyword").value = S.audit.filters.q;
  $("#auditSearch").addEventListener("click", () => {
    S.audit.filters.intent = $("#auditIntent").value;
    S.audit.filters.status = $("#auditStatus").value;
    S.audit.filters.q = $("#auditKeyword").value.trim();
    refreshAudit();
  });
  $("#auditKeyword").addEventListener("keydown", (event) => { if (event.key === "Enter") $("#auditSearch").click(); });
  refreshAudit();
}

async function refreshAudit() {
  const table = $("#auditTable");
  if (!table) return;
  table.innerHTML = '<div class="empty">加载中……</div>';
  try {
    const data = await loadAudit();
    if (!S.audit.items.length) {
      table.innerHTML = '<div class="empty">暂无会话记录。完成一次咨询、审查或报送后即可回溯。</div>';
    } else {
      table.innerHTML = '<table class="table"><thead><tr><th>会话号</th><th>意图</th><th>状态</th><th>摘要</th><th>降级</th><th>创建时间</th></tr></thead><tbody>' +
        S.audit.items.map((item) => '<tr class="row-link" data-thread="' + esc(item.thread_id) + '">' +
          '<td class="mono tiny">' + esc(item.thread_id) + "</td>" +
          "<td>" + esc(INTENT_LABEL[item.intent] || item.intent || "-") + "</td>" +
          '<td><span class="badge ' + (item.status === "completed" ? "ok" : item.status === "halted" ? "warn" : item.status === "failed" ? "bad" : "plain") + '">' +
            esc(STATUS_LABEL[item.status] || item.status) + "</span></td>" +
          '<td class="small">' + esc((item.summary || "").slice(0, 60)) + "</td>" +
          "<td>" + ((item.degraded || []).length ? '<span class="badge warn">' + (item.degraded || []).length + " 项</span>" : '<span class="muted tiny">无</span>') + "</td>" +
          '<td class="tiny muted">' + esc(item.created_at) + "</td></tr>").join("") + "</tbody></table>";
      $$("#auditTable tr[data-thread]").forEach((row) => row.addEventListener("click", () => openSession(row.dataset.thread)));
    }
    $("#auditCount").textContent = "共 " + data.total + " 个会话";
    $("#auditRetention").textContent = "留存策略：会话归档 " + data.retention.session_archive_days + " 天 · 审计留痕 " + data.retention.audit_retention_years + " 年";
  } catch (error) {
    table.innerHTML = '<div class="callout bad">' + esc(error.message) + "</div>";
  }
}

async function openSession(threadId) {
  openModal("会话回溯 · " + threadId, '<div class="empty">加载中……</div>');
  try {
    const data = await api("/api/sessions/" + encodeURIComponent(threadId));
    const steps = data.steps || [];
    let html = '<div class="kv mb-12">' +
      '<div class="k">意图</div><div class="v">' + esc(INTENT_LABEL[data.session.intent] || data.session.intent) + "</div>" +
      '<div class="k">状态</div><div class="v">' + esc(STATUS_LABEL[data.session.status] || data.session.status) + "</div>" +
      '<div class="k">用户</div><div class="v">' + esc(data.session.user_id) + "</div>" +
      '<div class="k">摘要</div><div class="v">' + esc(data.session.summary) + "</div>" +
      '<div class="k">时间</div><div class="v">' + esc(data.session.created_at) + " → " + esc(data.session.updated_at) + "</div>" +
      "</div>";
    html += '<div class="section-title">节点快照（' + steps.length + "）</div><div class=\"timeline\">";
    html += steps.map((step) => '<div class="tl-item ' + (step.status === "error" ? "error" : "done") + '"><div class="tl-dot"></div><div class="tl-body">' +
      '<div class="tl-title"><span class="name">' + esc(nodeName(step.node)) + '</span><span class="badge plain">#' + step.seq + " " + esc(step.node) +
      '</span><span class="muted tiny">' + fmtMs(step.ms) + " · " + esc(step.created_at) + "</span></div>" +
      '<div class="tl-note">' + esc(JSON.stringify(step.digest)) + "</div></div></div>").join("");
    html += "</div>";
    if (data.final) {
      html += '<div class="section-title">最终状态</div><div class="json-view">' + esc(JSON.stringify(data.final, null, 2)) + "</div>";
    }
    if (data.audits && data.audits.length) {
      html += '<div class="section-title">审计事件</div><div class="table-wrap"><table class="table"><thead><tr><th>动作</th><th>时间</th><th>详情</th></tr></thead><tbody>' +
        data.audits.map((item) => '<tr><td class="small">' + esc(item.action) + '</td><td class="tiny muted">' + esc(item.created_at) + '</td><td class="tiny">' + esc(JSON.stringify(item.detail)) + "</td></tr>").join("") +
        "</tbody></table></div>";
    }
    openModal("会话回溯 · " + threadId, html);
  } catch (error) {
    openModal("会话回溯", '<div class="callout bad">' + esc(error.message) + "</div>");
  }
}

/* ------------------------------------------------------------ 系统架构 */

async function renderArchitecture(root) {
  root.innerHTML = '<div class="empty">加载架构信息……</div>';
  try {
    if (!S.arch) S.arch = await api("/api/architecture");
    if (!S.health) await loadHealth();
    const arch = S.arch;
    const nodes = arch.nodes || [];
    const health = S.health || {};
    root.innerHTML = `
      <div class="grid grid-4 mb-12">
        <div class="kpi"><div class="label">编排节点</div><div class="value">${nodes.length}</div><div class="foot">条件边 + 检查点 + 回退闭环</div></div>
        <div class="kpi"><div class="label">法规条款</div><div class="value">${health.retrieval ? health.retrieval.clause_count : "-"}</div><div class="foot">${esc(arch.storage_backend)} 存储 · ${esc(health.retrieval ? health.retrieval.backend : "")}</div></div>
        <div class="kpi"><div class="label">推理接入</div><div class="value" style="font-size:18px">${esc(arch.llm.mode)}</div><div class="foot">${esc(arch.llm.model)}</div></div>
        <div class="kpi"><div class="label">核验重试上限</div><div class="value">${(health.thresholds || {}).gate_max_retry ?? "-"}</div><div class="foot">超过后转人工复核</div></div>
      </div>

      <div class="card mb-12"><div class="card-head"><h3>状态图执行链路</h3><span class="hint">${esc(arch.app)} v${esc(arch.version)}</span></div>
        <div class="card-body"><div class="flow">${nodes.map((node, index) => '<div class="flow-node"><div class="idx">0' + (index + 1) + '</div><div class="name">' + esc(node.name) + '</div><div class="desc">' + esc(node.group) + ' · ' + esc(node.desc) + "</div></div>").join("")}</div></div>
      </div>

      <div class="grid grid-2 mb-12">
        <div class="card"><div class="card-head"><h3>四个 Agent</h3><span class="hint">职责边界清晰</span></div><div class="card-body arch-grid">
          ${(arch.agents || []).map((agent) => '<div class="arch-item"><h4>' + esc(agent.name) + '</h4><p>' + esc(agent.role) + '</p><div class="pill-list">' + (agent.tools || []).map((tool) => '<span class="pill">' + esc(tool) + "</span>").join("") + "</div></div>").join("")}
        </div></div>
        <div class="card"><div class="card-head"><h3>工具分层</h3><span class="hint">确定性优先，模型兜底</span></div><div class="card-body arch-grid">
          ${(arch.tool_layers || []).map((layer) => '<div class="arch-item"><h4>' + esc(layer.name) + '</h4><p>' + esc(layer.desc) + "</p></div>").join("")}
        </div></div>
      </div>

      <div class="card mb-12"><div class="card-head"><h3>存储与审计</h3><span class="hint">会话状态 / 长期记忆 / 报送 / 审计</span></div><div class="card-body">
        <div class="table-wrap"><table class="table"><thead><tr><th>对象</th><th>说明</th><th>表</th></tr></thead><tbody>
          ${(arch.storage || []).map((item) => "<tr><td>" + esc(item.name) + "</td><td class=\"small\">" + esc(item.desc) + '</td><td class="mono tiny">' + esc(item.table) + "</td></tr>").join("")}
        </tbody></table></div>
      </div></div>

      <div class="grid grid-2 mb-12">
        <div class="card"><div class="card-head"><h3>降级策略</h3><span class="hint">故障必须可见、可追溯</span></div><div class="card-body">
          ${(arch.degradation || []).map((item) => '<div class="check-item"><div class="check-mark ok">✓</div><div><div><strong>' + esc(item.component) + '</strong> <span class="badge plain">' + esc(item.code) + '</span></div><div class="tiny muted">' + esc(item.rule) + "</div></div></div>").join("")}
        </div></div>
        <div class="card"><div class="card-head"><h3>接入与替换关系</h3><span class="hint">当前实现 / 生产建议</span></div><div class="card-body">
          <div class="table-wrap"><table class="table"><thead><tr><th>层</th><th>当前</th><th>生产</th></tr></thead><tbody>
            ${(arch.adapters || []).map((item) => "<tr><td>" + esc(item.component) + '</td><td class="small">' + esc(item.current) + '</td><td class="small">' + esc(item.production) + "</td></tr>").join("")}
          </tbody></table></div>
        </div></div>
      </div>

      <div class="card"><div class="card-head"><h3>数据来源与留存</h3><span class="hint">合规口径</span></div><div class="card-body">
        <div class="callout">${esc(arch.data_sources || "")}</div>
        <div class="kv mt-12">
          <div class="k">会话归档</div><div class="v">${esc(arch.retention.session_archive_days)} 天后归档，可审计回溯</div>
          <div class="k">审计留存</div><div class="v">${esc(arch.retention.audit_retention_years)} 年</div>
          <div class="k">法规版本</div><div class="v">按版本化保留，失效条款参与交叉验证但不作为依据</div>
        </div>
      </div></div>`;
  } catch (error) {
    root.innerHTML = '<div class="callout bad">' + esc(error.message) + "</div>";
  }
}

/* ------------------------------------------------------------ 效果评测 */

async function renderEvaluation(root) {
  root.innerHTML = '<div class="empty">加载评测结果……</div>';
  try {
    if (!S.evaluation) S.evaluation = await api("/api/eval");
    const data = S.evaluation;
    if (data.status === "not_run") {
      root.innerHTML = '<div class="card"><div class="card-body"><div class="empty">' + esc(data.message) +
        '</div><div class="form-row mt-12"><button class="btn" id="evalRun">运行评测</button></div></div></div>';
      $("#evalRun").addEventListener("click", runEvaluation);
      return;
    }
    const review = data.review || {};
    const retrieval = data.retrieval || {};
    const baseline = review.baseline || {};
    root.innerHTML = `
      <div class="form-row mb-12">
        <button class="btn" id="evalRun">重新运行评测</button>
        <span class="hint">生成时间 ${esc(data.generated_at)} · 种子 ${esc(data.seed)} · 语料 ${esc((data.corpus || {}).clause_count)} 条条款</span>
      </div>
      <div class="grid grid-4">
        <div class="kpi"><div class="label">审查召回率</div><div class="value">${pct(review.recall)}</div><div class="foot">金标 ${review.gold_total} 条 · 命中 ${review.matched} 条</div></div>
        <div class="kpi"><div class="label">审查精确率</div><div class="value">${pct(review.precision)}</div><div class="foot">输出 ${review.detected} 条 · 误报 ${review.detected - review.matched} 条</div></div>
        <div class="kpi"><div class="label">关键词基线召回</div><div class="value">${pct(baseline.recall)}</div><div class="foot">精确率 ${pct(baseline.precision)} · <span class="delta">提升 ${pct(review.recall - baseline.recall)}</span></div></div>
        <div class="kpi"><div class="label">检索命中率@5</div><div class="value">${pct(retrieval.hit_rate)}</div><div class="foot">覆盖率 ${pct(retrieval.coverage)} · MRR ${esc(retrieval.mrr)}</div></div>
      </div>

      <div class="grid grid-2 mt-12">
        <div class="card"><div class="card-head"><h3>审查消融</h3><span class="hint">样本 ${review.dataset_size} 份 · 含问题 ${review.with_issues} 份</span></div><div class="card-body">
          <div class="table-wrap"><table class="table"><thead><tr><th>配置</th><th class="num">召回</th><th class="num">精确率</th></tr></thead><tbody>
            ${(review.ablation || []).map((item) => "<tr><td>" + esc(item.name) + '</td><td class="num">' + pct(item.recall) + '</td><td class="num">' + pct(item.precision) + "</td></tr>").join("")}
            <tr><td>纯关键词匹配（基线）</td><td class="num">${pct(baseline.recall)}</td><td class="num">${pct(baseline.precision)}</td></tr>
          </tbody></table></div>
        </div></div>
        <div class="card"><div class="card-head"><h3>检索消融</h3><span class="hint">12 条口语化问题 · top5</span></div><div class="card-body">
          <div class="table-wrap"><table class="table"><thead><tr><th>配置</th><th class="num">命中率</th><th class="num">覆盖率</th><th class="num">MRR</th></tr></thead><tbody>
            ${(retrieval.ablation || []).map((item) => "<tr><td>" + esc(item.name) + '</td><td class="num">' + pct(item.hit_rate) + '</td><td class="num">' + pct(item.coverage) + '</td><td class="num">' + esc(item.mrr) + "</td></tr>").join("")}
          </tbody></table></div>
        </div></div>
      </div>

      <div class="card mt-12"><div class="card-head"><h3>按问题类型</h3><span class="hint">暴露能力边界</span></div><div class="card-body">
        <div class="table-wrap"><table class="table"><thead><tr><th>问题类型</th><th class="num">金标</th><th class="num">命中</th><th class="num">召回</th></tr></thead><tbody>
          ${(review.by_type || []).map((item) => "<tr><td>" + esc(item.type) + '</td><td class="num">' + item.gold + '</td><td class="num">' + item.matched + '</td><td class="num">' + pct(item.recall) + "</td></tr>").join("")}
        </tbody></table></div>
        <div class="tiny muted mt-12">${(data.notes || []).map((note) => esc(note)).join("<br/>")}</div>
      </div></div>`;
    $("#evalRun").addEventListener("click", runEvaluation);
  } catch (error) {
    root.innerHTML = '<div class="callout bad">' + esc(error.message) + "</div>";
  }
}

async function runEvaluation() {
  const buttons = $$("#evalRun");
  buttons.forEach((btn) => { btn.disabled = true; btn.innerHTML = '<span class="spin"></span>评测中'; });
  try {
    S.evaluation = await api("/api/eval/run", { method: "POST", body: { seed: 42 } });
    render();
    toast("评测完成");
  } catch (error) {
    toast(error.message, "error");
    buttons.forEach((btn) => { btn.disabled = false; btn.textContent = "重新运行评测"; });
  }
}

/* ------------------------------------------------------------ 运行设置 */

function renderSettings(root) {
  const config = S.config || { degrade: {}, thresholds: {}, instances: {} };
  const degrade = config.degrade || {};
  const thresholds = config.thresholds || {};
  root.innerHTML = `
    <div class="grid grid-2">
      <div class="card">
        <div class="card-head"><h3>降级与压测开关</h3><span class="hint">改动立即生效，并写入审计</span></div>
        <div class="card-body">
          <div class="switch">
            <div><div>法规检索超时降级</div><div class="desc">开启后检索等待 ${esc(thresholds.retrieval_timeout)} 秒并抛超时，问答转 FAQ 缓存</div></div>
            <label class="toggle"><input type="checkbox" id="degradeRetrieval" ${degrade.retrieval ? "checked" : ""}/><span></span></label>
          </div>
          <div class="switch">
            <div><div>vLLM 实例不可用</div><div class="desc">开启后推理调用失败，问答转抽取式答案、审查 B 轨给中性 50 分</div></div>
            <label class="toggle"><input type="checkbox" id="degradeLLM" ${degrade.llm ? "checked" : ""}/><span></span></label>
          </div>
          <div class="switch">
            <div><div>审查单轨故障</div><div class="desc">指定 A / B / C 轨故障，验证中性分与人工复核提示</div></div>
            <select class="select" id="degradeTrack" style="width:110px;margin:0;background:#fff">
              <option value="" ${!degrade.track ? "selected" : ""}>关闭</option>
              <option value="A" ${degrade.track === "A" ? "selected" : ""}>轨道 A</option>
              <option value="B" ${degrade.track === "B" ? "selected" : ""}>轨道 B</option>
              <option value="C" ${degrade.track === "C" ? "selected" : ""}>轨道 C</option>
            </select>
          </div>
          <div class="switch">
            <div><div>强制首轮核验不通过</div><div class="desc">验证“审查 → 核验 → 回退重审”闭环，最多重试 ${esc(thresholds.gate_max_retry)} 次</div></div>
            <label class="toggle"><input type="checkbox" id="forceGate" ${config.force_gate_fail ? "checked" : ""}/><span></span></label>
          </div>
          <div class="form-row mt-12">
            <button class="btn" id="saveConfig">保存设置</button>
            <button class="btn ghost" id="resetInstances">重置实例健康状态</button>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h3>运行参数</h3><span class="hint">只读 · 来自环境变量与配置</span></div>
        <div class="card-body">
          <div class="kv">
            <div class="k">推理模式</div><div class="v">${esc(config.llm_mode)} · ${esc(config.llm_model)}</div>
            <div class="k">检索后端</div><div class="v">${esc(config.vector_backend)}</div>
            <div class="k">存储后端</div><div class="v">${esc(config.storage_backend)}</div>
            <div class="k">检索超时</div><div class="v">${esc(thresholds.retrieval_timeout)} 秒</div>
            <div class="k">单轨超时</div><div class="v">${esc(thresholds.review_track_timeout)} 秒</div>
            <div class="k">中性分</div><div class="v">${esc(thresholds.neutral_track_score)}</div>
            <div class="k">核验重试</div><div class="v">最多 ${esc(thresholds.gate_max_retry)} 次</div>
            <div class="k">关联交易阈值</div><div class="v">≥ ${esc(thresholds.related_party_amount)} 万元且 ≥ ${pct(thresholds.related_party_ratio)} 净资产</div>
            <div class="k">会话归档</div><div class="v">${esc(thresholds.session_archive_days)} 天</div>
            <div class="k">审计留存</div><div class="v">${esc(thresholds.audit_retain_years)} 年</div>
          </div>
          <div class="divider"></div>
          <div class="form-row">
            <input class="input" id="tokenInput" placeholder="接入令牌（可选，设置后所有 API 需携带）" value="${esc(S.token)}" />
            <button class="btn ghost" id="saveToken">保存令牌</button>
          </div>
          <div class="tiny muted mt-8">令牌仅保存在本浏览器 localStorage；生产环境由网关统一鉴权。</div>
          <div class="divider"></div>
          <div class="tiny muted">vLLM 实例：${Object.entries(config.instances || {}).map(([name, inst]) => esc(name) + "（" + (inst.removed ? "已摘除" : inst.healthy ? "健康" : "异常") + "，失败 " + inst.fail + " 次）").join("；") || "当前为本地确定性引擎"}</div>
        </div>
      </div>
    </div>`;

  $("#saveConfig").addEventListener("click", saveConfig);
  $("#resetInstances").addEventListener("click", async () => {
    try { S.config = await api("/api/config", { method: "POST", body: { reset_instances: true } }); toast("实例状态已重置"); render(); }
    catch (error) { toast(error.message, "error"); }
  });
  $("#saveToken").addEventListener("click", () => {
    S.token = $("#tokenInput").value.trim();
    localStorage.setItem("compliance.token", S.token);
    toast("令牌已保存");
  });
}

async function saveConfig() {
  const payload = {
    degrade: {
      retrieval: $("#degradeRetrieval").checked,
      llm: $("#degradeLLM").checked,
      track: $("#degradeTrack").value,
    },
    force_gate_fail: $("#forceGate").checked,
  };
  try {
    S.config = await api("/api/config", { method: "POST", body: payload });
    await loadHealth();
    toast("设置已保存并生效");
    render();
  } catch (error) {
    toast(error.message, "error");
  }
}

/* ------------------------------------------------------------ 模态框与初始化 */

function openModal(title, html) {
  $("#modalTitle").textContent = title;
  $("#modalBody").innerHTML = html;
  $("#modal").classList.remove("hidden");
}

function closeModal() { $("#modal").classList.add("hidden"); }

async function loadHealth() {
  S.health = await api("/api/health");
  renderStatus();
  renderTenants();
}

async function loadBase() {
  const tasks = [
    api("/api/documents"),
    api("/api/report-options"),
    api("/api/config"),
    api("/api/stats"),
  ];
  const [docs, reportOptions, config, stats] = await Promise.all(tasks);
  S.docs = docs.items || [];
  S.reportOptions = reportOptions;
  S.config = config;
  S.stats = stats;
}

async function switchTenant(tenantId) {
  S.tenant = tenantId;
  localStorage.setItem("compliance.tenant", tenantId);
  S.chat = { threadId: null, messages: [], last: null, events: [], running: false, draft: "", error: null };
  S.review = { selectedDoc: null, running: false, events: [], result: null, error: null };
  S.report = { type: null, variant: "normal", running: false, events: [], result: null, error: null };
  S.evaluation = null;
  try {
    await loadBase();
    render();
    toast("已切换到 " + (S.health.tenants.find((item) => item.id === tenantId) || {}).name);
  } catch (error) {
    toast(error.message, "error");
  }
}

function routeFromHash() {
  const hash = (location.hash || "#workbench").replace("#", "");
  S.view = PAGE_META[hash] ? hash : "workbench";
}

async function boot() {
  $("#modalClose").addEventListener("click", closeModal);
  $("#modal").addEventListener("click", (event) => { if (event.target.id === "modal") closeModal(); });
  $$(".nav-item").forEach((item) => item.addEventListener("click", () => {
    location.hash = item.dataset.view;
  }));
  $("#tenantSelect").addEventListener("change", (event) => switchTenant(event.target.value));
  $("#refreshBtn").addEventListener("click", async () => {
    try { await loadHealth(); await loadBase(); render(); toast("状态已刷新"); }
    catch (error) { toast(error.message, "error"); }
  });
  window.addEventListener("hashchange", () => {
    routeFromHash();
    render();
  });
  routeFromHash();
  try {
    await loadHealth();
    await loadBase();
    if (!S.arch) {
      try { S.arch = await api("/api/architecture"); } catch (error) { /* 架构页再加载 */ }
    }
    render();
  } catch (error) {
    toast("初始化失败：" + error.message, "error");
    $("#view").innerHTML = '<div class="callout bad">初始化失败：' + esc(error.message) + "</div>";
  }
}

document.addEventListener("DOMContentLoaded", boot);
