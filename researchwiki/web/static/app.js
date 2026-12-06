const state = {
  health: null,
  overview: null,
  activeView: "documents",
  modelConfigured: false,
  pollTimer: null,
  askRequestId: 0,
  documentPage: 1,
  documentPageSize: 12,
  documentRequest: 0,
  wiki: {listRequest: 0, detailRequest: 0, selectedId: "", linkedSearch: false, searchTimer: null},
  askController: null,
  askHistory: [],
  askSources: new Set(), askPapers: [], askScopeLoad: 0, askConversation: "", askAnchor: "",
  libraryId: null,
  currentAnswer: null,
  compilationBusy: false,
  entities: { revision: null, requestId: 0, detailRequestId: 0, busy: false, selected: null, preview: null, pendingUndo: null, pendingReject: null, data: null },
  graph: { nodes: [], edges: [], visibleTypes: new Set(), scale: 1, panX: 0, panY: 0, dragging: false, center: "", renderer: "svg", g6: null },
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const escapeHTML = (value) => String(value ?? "")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#039;");

async function api(path, options = {}) {
  if (path.startsWith("/api/entities/") && String(options.method || "GET").toUpperCase() !== "GET") {
    const headers = new Headers(options.headers || {});
    headers.set("X-RW-Config-Action", "1");
    options = {...options, headers};
  }
  const response = await fetch(path, options);
  const type = response.headers.get("content-type") || "";
  const payload = type.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    let detail = typeof payload === "object" ? payload.detail : payload;
    if (Array.isArray(detail)) detail = detail.map((item) => item?.msg || JSON.stringify(item)).join("；");
    else if (detail && typeof detail === "object") detail = JSON.stringify(detail);
    const error = new Error(detail || `HTTP ${response.status}`);
    error.status = response.status;
    error.payload = payload;
    throw error;
  }
  return payload;
}

function toast(message) {
  const node = $("#toast");
  node.textContent = message;
  node.classList.add("show");
  window.setTimeout(() => node.classList.remove("show"), 2800);
}

function formatDate(value) {
  if (!value) return "—";
  const text = String(value).replace(" ", "T");
  const date = new Date(/Z$|[+-]\d\d:\d\d$/.test(text) ? text : text + "Z");
  return Number.isNaN(date.valueOf()) ? value : new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(date);
}

const statusLabels = {
  INDEXED: "已索引",
  UPLOADED: "已上传",
  EXTRACTING: "抽取中",
  EXTRACTED: "已抽取",
  WIKI_CREATED: "编译中",
  FAILED: "处理失败",
};

function statusClass(status) {
  if (status === "INDEXED") return "ok";
  if (status === "FAILED") return "error";
  return "processing";
}

function showView(name, target, options = {}) {
  const saved = options.restore ? history.state?.rwRoute : null;
  if (saved?.hash === location.hash && name.startsWith("wiki")) {
    state.wiki.paperMode = saved.paperMode || "knowledge";
  }
  if (name.startsWith("wiki/")) {
    const [encodedKey, query] = name.slice(5).split("?");
    let key;
    try { key = decodeURIComponent(encodedKey); } catch { key = ""; }
    target = {stableId: key};
    if (query && /^paper:[a-f0-9]{64}$/.test(key)) {
      const params = new URLSearchParams(query), clean = new URLSearchParams();
      for (const field of ["page", "start", "end", "parser_id", "parser_version"]) {
        if (params.has(field)) clean.set(field, params.get(field));
      }
      const numbers = ["page", "start", "end"].map(k => /^\d{1,12}$/.test(clean.get(k) || "") ? Number(clean.get(k)) : NaN);
      if (numbers[0] > 0 && numbers[1] >= 0 && numbers[2] > numbers[1]) {
        target.query = clean.toString();
        target.evidence = {source_id:key.slice(6), page_number:numbers[0], char_start:numbers[1], char_end:numbers[2],
          evidence_url:"/api/documents/"+key.slice(6)+"/evidence?"+target.query};
        state.wiki.paperMode = "compare";
      }
    }
    name = "wiki";
    $("#wiki-search").value = "";
    syncWikiType("");
  }
  if (!document.getElementById(`view-${name}`)) name = "documents";
  if(state.activeView==="graph" && name!=="graph")graphStopMotion();
  if (name !== "wiki") {
    ++state.wiki.listRequest;
    ++state.wiki.detailRequest;
    state.wiki.paperViewer?.destroy();
    state.wiki.paperViewer = null;
    setPaperShell(false);
  }
  state.activeView = name;
  writeViewRoute(name === "wiki" && target?.stableId
    ? "#wiki/" + encodeURIComponent(target.stableId) + (target.query ? "?" + target.query : "") : `#${name}`, {
      ...options, forcePush: name === "wiki" && Boolean(target?.id || target?.title),
    });
  $$(".nav-item").forEach((node) => {
    const active = node.dataset.view === (name === "entities" ? "wiki" : name);
    node.classList.toggle("active", active);
    node.setAttribute?.("aria-current", active ? "page" : "false");
  });
  $$(".view").forEach((node) => node.classList.toggle("active", node.id === `view-${name}`));
  const labels = {
    dashboard: ["科研工作空间", "知识工作台"],
    documents: ["科研工作空间", "论文资料库"],
    compilation: ["知识管理", "知识编译"],
    wiki: ["科研知识组织", "知识 Wiki"],
    graph: ["科研知识探索", "知识图谱"],
    ask: ["循证科研分析", "研究问答"],
    notes: ["个人知识积累", "研究笔记"],
    reviews: ["知识质量管理", "待核对事项"],
    settings: ["本地工作空间", "系统设置"],
    entities: ["知识质量管理", "实体去重审核"],
  };
  const label = labels[name] || labels.documents;
  $("#view-eyebrow").textContent = label[0];
  $("#view-title").textContent = label[1];
  if (name === "documents") loadDocuments();
  if (name === "compilation") loadCompilation();
  if (name === "wiki") return loadWiki(target || {directory: true});
  if (name === "graph") {
    // Keep the last graph exploration when returning from a Wiki/evidence link.
    const restoringGraph = options.restore && !target && state.graph.center;
    loadGraph(restoringGraph || target || "__all__", restoringGraph ? state.graph.mapOptions || {} : {});
  }
  if (name === "reviews") loadReviews();
  if (name === "settings") loadSettings();
  if (name === "ask") { renderAskHistory(); loadAskPapers(); window.ResearchNotes?.refresh(); }
  if (name === "entities") loadEntityGovernance();
  if (name === "notes") window.ResearchNotes?.refreshWorkspace();
}

// User navigation creates history entries; restoring a URL must never push another.
function writeViewRoute(hash, {restore = false, replace = false, forcePush = false} = {}) {
  const entry = history.state?.rwRoute;
  const saved = entry?.hash === location.hash ? entry : null;
  const previousDepth = Number.isInteger(saved?.depth) ? saved.depth
    : Number.isInteger(state.routeDepth) ? state.routeDepth : 0;
  const push = !restore && !replace && (location.hash !== hash || forcePush);
  // Native evidence links create their own hash entries without a history state.
  const nativeEntry = restore && !saved && Number.isInteger(state.routeDepth)
    && state.routeHash !== location.hash;
  const depth = previousDepth + Number(push || nativeEntry);
  const route = {hash, depth, paperMode: state.wiki.paperMode || "knowledge"};
  const payload = {...history.state, rwRoute: route};
  if (push) history.pushState(payload, "", hash);
  else history.replaceState(payload, "", hash);
  state.routeDepth = depth;
  state.routeHash = hash;
}

function returnFromWiki() {
  if ((history.state?.rwRoute?.depth || 0) > 0) {
    history.back();
  } else {
    state.wiki.paperMode = "knowledge";
    showView("documents", undefined, {replace: true});
  }
}

async function loadHealth() {
  try {
    const health = await api("/api/health");
    state.health = health;
    const policy = $("#ask-policy");
    if (policy && !policy.dataset.changed) policy.value = health.qa?.answer_policy || "augmented";
    const selector = $("#ask-evidence-selection");
    if (selector && !selector.dataset.changed) selector.checked = health.retrieval?.evidence_selection === true;
    syncLibraryIdentity(health.storage?.library_id);
    state.modelConfigured = Boolean(health.llm?.configured);
    $("#api-dot").className = "system-dot online";
    $("#api-status").textContent = "本地 API 正常";
    $("#version-label").textContent = `v${health.version}`;
    const modelLabel = `${health.llm.provider} · ${health.llm.model}`;
    $("#model-chip").textContent = `${modelLabel} · ${state.modelConfigured ? "已配置" : "未配置 Key"}`;
    $("#hero-provider").textContent = health.llm.provider.toUpperCase();
    $("#hero-model").textContent = health.llm.model;
  } catch (error) {
    $("#api-dot").className = "system-dot offline";
    $("#api-status").textContent = "API 不可达";
    $("#model-chip").textContent = "无法读取模型状态";
  }
}

function renderMetric(icon, value, label) {
  return `<article class="panel metric"><span class="metric-icon">${icon}</span><strong>${escapeHTML(value)}</strong><small>${escapeHTML(label)}</small></article>`;
}

function qualityBadge(quality) {
  const level = quality?.level || "warning";
  const labels = { ok: "正常", warning: "需核对", error: "异常", processing: "处理中" };
  const title = (quality?.reasons || []).join("；");
  return `<span class="badge ${escapeHTML(level)}" title="${escapeHTML(title)}">${labels[level] || level}</span>`;
}

async function loadOverview() {
  try {
    const value = await api("/api/overview");
    state.overview = value;
    const libraryStats = {
      "library-stat-documents": value.documents,
      "library-stat-wiki": value.wiki_pages,
      "library-stat-indexed": value.statuses?.INDEXED ?? 0,
    };
    Object.entries(libraryStats).forEach(([id, count]) => {
      const node = $("#" + id);
      if (node) node.textContent = Number.isFinite(count) ? String(count) : "—";
    });
    const processing = ["PENDING", "RUNNING", "PAUSED"].reduce((sum, key) => sum + Number(value.queue?.[key] || 0), 0);
    $("#metric-grid").innerHTML = [
      renderMetric("SOURCE / 01", value.documents, "资料总数（以数据库为准）"),
      renderMetric("WIKI / 02", value.wiki_pages, "持久 Wiki 页面"),
      renderMetric("LINK / 03", value.links, "页面内部关系"),
      renderMetric("QUEUE / 04", processing, "当前处理中"),
    ].join("");
    $("#dataflow").innerHTML = (value.dataflow || []).map((step, index) => `
      <div class="flow-step"><span>0${index + 1}</span><strong>${escapeHTML(step.label)}</strong><small>${escapeHTML(step.detail)}</small></div>
    `).join("");
    $("#quality-summary").innerHTML = `
      <div class="quality-row"><span>资料质量警告</span><strong>${value.quality.documents_with_warnings}</strong></div>
      <div class="quality-row"><span>待审核条目</span><strong>${value.open_reviews || 0}</strong></div>
      <div class="quality-row"><span>孤立论文页面</span><strong>${value.quality.orphan_paper_pages}</strong></div>
      <div class="quality-row"><span>已索引资料</span><strong>${value.statuses.INDEXED || 0}</strong></div>
      <p class="quality-note">“已索引”只表示流水线完成；质量警告会另外显示，不把处理成功等同于内容正确。</p>
    `;
    renderRecent(value.recent_documents || []);
  } catch (error) {
    $("#metric-grid").innerHTML = `<div class="empty-state">工作台加载失败：${escapeHTML(error.message)}</div>`;
  }
}

function renderRecent(items) {
  const root = $("#recent-documents");
  if (!items.length) {
    root.innerHTML = `<div class="empty-state">尚未导入资料。</div>`;
    return;
  }
  root.innerHTML = items.map((item) => `
    <div class="compact-item">
      <div><strong>${escapeHTML(item.title)}</strong><small>${escapeHTML(item.source_name || item.raw_name)}</small></div>
      <span class="badge ${statusClass(item.status)}">${statusLabels[item.status] || escapeHTML(item.status)}</span>
      <time>${escapeHTML(formatDate(item.updated_at))}</time>
    </div>
  `).join("");
}

let documentSearchTimer;
async function loadDocuments() {
  const requestId = ++state.documentRequest;
  const q = $("#document-search").value.trim();
  const status = $("#status-filter").value;
  const type = $("#type-filter").value;
  try {
    const value = await api(`/api/documents?q=${encodeURIComponent(q)}&status=${encodeURIComponent(status)}&file_type=${encodeURIComponent(type)}&page=${state.documentPage}&page_size=${state.documentPageSize}&${window.LibraryReader?.filters() || ""}`);
    if (requestId !== state.documentRequest) return;
    if (!value.items.length && state.documentPage > 1) { state.documentPage -= 1; return loadDocuments(); }
    $("#document-count").textContent = `${value.total} 条资料`;
    const pages = Math.max(1, Math.ceil(value.total / state.documentPageSize));
    $("#documents-page-info").textContent = `第 ${state.documentPage} / ${pages} 页 · 每页 ${state.documentPageSize} 条`;
    $("#documents-prev").disabled = state.documentPage <= 1;
    $("#documents-next").disabled = state.documentPage >= pages;
    const body = $("#documents-body");
    $("#documents-empty").classList.toggle("hidden", value.items.length > 0);
    body.innerHTML = value.items.map((item) => {
      const authors = item.authors?.length ? item.authors.slice(0, 2).join("、")+(item.authors.length>2?` 等 ${item.authors.length} 人`:"") : "待核对";
      return `<tr>
        <td>${window.LibraryReader?.row(item) || ""}<span class="doc-title">${escapeHTML(item.title)}</span><span class="doc-file">${escapeHTML(item.source_name || item.raw_name || item.id.slice(0, 12))}${item.job?.stage ? ` · ${escapeHTML(item.job.stage)}` : ""}</span></td>
        <td><span class="badge ${statusClass(item.status)}">${statusLabels[item.status] || escapeHTML(item.status)}</span></td>
        <td>${qualityBadge(item.quality)}</td>
        <td>${escapeHTML(authors)}${item.year ? ` · ${escapeHTML(item.year)}` : ""}</td>
        <td>${escapeHTML(formatDate(item.updated_at))}</td>
        <td class="row-actions">${item.paper_page_id ? `<button class="row-action primary-action" data-read-paper="${escapeHTML(item.id)}" data-read-mode="${item.file_type === "pdf" ? "compare" : "knowledge"}">论文精读</button>` : ""}<button class="row-action" data-document-id="${escapeHTML(item.id)}">详情</button></td>
      </tr>`;
    }).join("");
    window.LibraryReader?.sync();
    $$('[data-document-id]', body).forEach((button) => button.addEventListener("click", () => openDocument(button.dataset.documentId)));
    $$('[data-read-paper]', body).forEach((button) => button.addEventListener("click", () => openPaperReading(button.dataset.readPaper, button.dataset.readMode)));
  } catch (error) {
    $("#documents-body").innerHTML = `<tr><td colspan="6"><div class="error-state">资料加载失败：${escapeHTML(error.message)}</div></td></tr>`;
  }
}

function renderJobProgress(job) {
  const progress = job.progress && typeof job.progress === "object" ? job.progress : {}, model = progress.model || {}, usage = model.usage || {};
  const stageLabels = { COPY_SOURCE: "保存原件", PARSE: "解析文档", ANALYZE: "深度分析", EXTRACT: "结构化抽取", VERIFY_EVIDENCE: "证据定位", COMMIT_WIKI: "编译知识页", REBUILD_INDEX: "建立索引", total_seconds: "本次总耗时" };
  const statusLabels = { started: "等待模型响应", completed: "已完成", cached: "已复用断点", failed: "失败", split: "拆小后继续", resuming_split: "从子块断点继续", cache_invalid: "旧断点无效" };
  const elapsed = { ...(job.stage_timings && typeof job.stage_timings === "object" ? job.stage_timings : {}) };
  const updated = String(job.updated_at || "").replace(" ", "T");
  const updatedEpoch = Date.parse(/Z$|[+-]\d\d:\d\d$/.test(updated) ? updated : updated + "Z");
  if (job.status === "RUNNING" && Number.isFinite(updatedEpoch)) {
    const waiting = Math.max(0, (Date.now() - updatedEpoch) / 1000);
    elapsed.total_seconds = Number(elapsed.total_seconds || 0) + waiting;
    if (job.stage) elapsed[job.stage] = Number(elapsed[job.stage] || 0) + waiting;
  }
  const timing = Object.entries(elapsed).map(([stage, seconds]) => `<span>${escapeHTML(stageLabels[stage] || stage)} ${Number(seconds).toFixed(2)} 秒</span>`).join(" · ");
  if (!progress.total && !timing) return '<p class="aside-note">该历史任务没有逐块计时记录。新一轮处理会显示当前块、断点复用和阶段耗时。</p>';
  const totals = Object.entries(progress.model_totals || {}).map(([stage, stats]) => `${stage === "analysis" ? "分析" : "抽取"}本次请求 ${Number(stats.requests || 0)} 次 · 累计输出 ${Number(stats.completion_tokens || 0)} tokens`).join("；");
  return `<div class="detail-section"><h3>处理进度与耗时</h3>${progress.total ? `<p>${progress.stage === "analysis" ? "分析" : "抽取"} · 当前第 ${escapeHTML(progress.current || 0)}/${escapeHTML(progress.total)} 块 · 已完成 ${escapeHTML(progress.completed || 0)} · 本次复用 ${escapeHTML(progress.cached || 0)}</p><p>${escapeHTML(statusLabels[progress.status] || progress.status || "处理中")}${progress.split_depth ? ` · 拆分层数 ${escapeHTML(progress.split_depth)}` : ""}</p><small>${escapeHTML(progress.chunk_id || "")}</small>` : ""}${Object.keys(model).length && progress.status !== "started" ? `<p>模型结束原因 ${escapeHTML(model.finish_reason || "未提供")} · 输出 ${escapeHTML(usage.completion_tokens ?? "—")} tokens${progress.status === "cached" ? "（历史缓存，本次未调用模型）" : ` · 请求尝试 ${escapeHTML(model.requests ?? model.request_count ?? model.request_attempts ?? model.http_attempts ?? "—")}`}</p>` : ""}${totals ? `<p>${escapeHTML(totals)}</p>` : ""}${timing ? `<p class="aside-note">${timing}</p>` : ""}</div>`;
}

function renderBibliographicDetails(item) {
  const metadata=item.bibliographic || item.extraction?.extraction_meta?.bibliographic;
  if(!metadata || typeof metadata!=="object")return "";
  const year=metadata.year||{}, labels={publisher_catalog:"出版方著录",publication_header:"明确的出版/会议记录",publication_date:"出版日期",explicit_publication_year:"明确标注的出版年份",arxiv_first_submission:"arXiv 首次提交年份",first_submission:"首次提交年份",copyright:"版权年份（可进一步核对）"};
  let publisherRecord="";
  try {
    const url=new URL(metadata.publisher?.url);
    if(url.protocol==="https:"&&!url.username&&!url.password)publisherRecord='<p><a href="'+escapeHTML(url.href)+'" target="_blank" rel="noopener noreferrer">查看出版记录 ↗</a></p>';
  } catch {}
  const history=Array.isArray(year.date_history)?year.date_history:[];
  const sources=[...(metadata.title?.evidence||[]),...(metadata.authors?.evidence||[]),...(year.selected?[year.selected]:[])];
  const unique=[...new Map(sources.filter(row=>row?.quote&&Number.isInteger(row.char_start)&&Number.isInteger(row.char_end)).map(row=>[`${row.page}:${row.char_start}:${row.char_end}`,row])).values()];
  const dateLabel=row=>/last updated|更新/i.test(row.quote||"")?"版本更新年份":/received|收稿/i.test(row.quote||"")?"收稿年份":/accepted|录用/i.test(row.quote||"")?"录用年份":row.kind==="arxiv_version_date"?"arXiv 版本年份":"修订或编辑年份";
  return `<details class="advanced-details bibliographic-details"><summary>著录依据与日期区分（离线识别）</summary><p class="muted">${escapeHTML((labels[year.selected?.rule]||"缺失或冲突的著录字段保持待核对；不采用文件名、创建日期或参考文献年份。")+(year.selected?.value?` · ${year.selected.value}`:""))}</p>`+
    publisherRecord+history.map(row=>`<p><strong>${escapeHTML(dateLabel(row))}：</strong>${escapeHTML(row.year)} <small>${escapeHTML(row.quote||"")}</small></p>`).join("")+
    unique.map(row=>`<div class="evidence-item"><p>${escapeHTML(row.quote)}</p><a href="/api/documents/${encodeURIComponent(item.id)}/evidence?page=${Number(row.page)||1}&start=${row.char_start}&end=${row.char_end}" target="_blank" rel="noopener">第 ${Number(row.page)||1} 页 · 字符 ${row.char_start}–${row.char_end} ↗</a></div>`).join("")+
    '<p class="muted">这些定位用于核对书目信息，不表示研究论断已获支持。</p></details>';
}

// The library and the Wiki open the same Paper page through the source hash, never a title.
function openPaperReading(sourceId, mode = "compare") {
  if (!/^[0-9a-f]{64}$/.test(String(sourceId || ""))) return;
  $("#document-dialog")?.close();
  state.wiki.paperMode = mode;
  return showView("wiki/" + encodeURIComponent("paper:" + sourceId));
}

function renderKnowledgeDiagnostics(item, idle) {
  const report = item.knowledge_diagnostics;
  if (!report || report.mode === "unavailable") return "";
  if (report.mode === "basic") return '<details class="wiki-supplement"><summary>知识抽取覆盖</summary><p class="muted">当前为快速导入。尚未开展完整知识抽取，不评价知识缺失；可主动发起深度解读。</p></details>';
  const labels = {recorded:"已有字段与核验记录", pending:"记录不完整或待核验", unrecorded:"尚无记录"};
  const canSupplement = item.original_text_indexed && state.modelConfigured && idle;
  const items = Array.isArray(report.items) ? report.items : [];
  const rows = items.map(row => {
    const focus = ["overview","method","experiment"].includes(row.focus) ? row.focus : "";
    const action = canSupplement && focus && row.state !== "recorded"
      ? `<button type="button" class="secondary" data-supplement-focus="${focus}">按需补充</button>` : "";
    return `<div class="review-item"><div><strong>${escapeHTML(row.label || "")}</strong>
      <p><span class="badge ${row.state === "recorded" ? "ok" : "neutral"}">${escapeHTML(labels[row.state] || "待检查")}</span>
      · 候选 ${Number(row.candidate_count) || 0} · 核验记录 ${Number(row.supported_count) || 0}</p>
      <p class="muted">${escapeHTML(row.hint || "")}</p></div>${action}</div>`;
  }).join("");
  const aliases = (Array.isArray(report.alias_candidates) ? report.alias_candidates : []).map(row => {
    const evidence = row.evidence || {};
    return `<div class="review-item"><div><strong>${escapeHTML(row.short || "")} → ${escapeHTML(row.long || "")}</strong>
      <p class="muted">${escapeHTML(row.kind || "")} · 原文第 ${escapeHTML(evidence.page || "—")} 页 · 论文内候选（不自动修改全库别名）</p>
      <blockquote>${escapeHTML(evidence.quote || "")}</blockquote></div></div>`;
  }).join("");
  return `<details class="wiki-supplement document-knowledge-diagnostics"><summary>知识抽取覆盖 · ${items.filter(row=>row.state==="recorded").length}/${items.length} 项有字段及核验记录</summary>
    <p class="muted">依据抽取缓存与当前审核记录诊断；缺少记录不代表论文存在该知识，也不等同于完整性或科学真实性。补充须主动确认，并遵循原有原文核验。</p>
    <div class="review-list">${rows}</div>
    ${aliases ? '<h4>论文内显式简称</h4><p class="muted">编译时重新核对原文定义及实体治理限制。</p><div class="review-list">'+aliases+'</div>' : ""}
  </details>`;
}

function readingReviewPanel() {
  const panel = document.createElement("details");
  panel.className = "wiki-supplement";
  panel.innerHTML = '<summary>中文解读与原文复核</summary><p role="status"></p><ol></ol><button class="secondary" hidden>用模型复核下一批（最多 8 项）</button>';
  return panel;
}

function mountReadingReviews(panel, sourceId) {
  if (!panel) return;
  const status = panel.querySelector("[role=status]");
  const list = panel.querySelector("ol");
  const button = panel.querySelector("button");
  const labels = {pending:"待复核", model_supported:"模型判定原文支持", insufficient:"依据不足",
    conflict:"与原文冲突", rule_conflict:"数值或方向冲突", rule_insufficient:"条件或数值待核对", oversize:"超出单项复核预算"};
  let loaded = false;
  const load = async (generate) => {
    button.disabled = true;
    status.textContent = generate ? "正在核对原文…" : "正在读取已定位的知识属性…";
    try {
      const result = await api(`/api/documents/${encodeURIComponent(sourceId)}/reading-reviews`,
        generate ? {method:"POST", headers:{"X-RW-Config-Action":"1"}} : {});
      loaded = true;
      status.textContent = result.items.length
        ? `共 ${result.items.length} 条已定位属性，${result.remaining} 条待模型复核。模型判定单独记录，人工审核请查看论断。`
        : "此论文缺少带原文定位的分项解读。可先按需补充方法或实验。";
      if (result.invalid_anchors) status.textContent += ` 另有 ${result.invalid_anchors} 项缺少有效定位。`;
      // Display disjoint reviewed pairs only. Similarity is not transitive across conditions.
      const items = new Map(result.items.map(row => [row.id, row]));
      const paired = new Map(), folded = new Set();
      for (const [a,b] of result.equivalent_pairs || []) {
        if (!items.has(a) || !items.has(b) || paired.has(a) || paired.has(b) || folded.has(a) || folded.has(b)) continue;
        paired.set(a,items.get(b)); folded.add(b);
      }
      const original = row => {
        const e = row.evidence;
        const params = new URLSearchParams({page:e.page, start:e.char_start, end:e.char_end,
          parser_id:e.parser_id, parser_version:e.parser_version});
        const url = `/api/documents/${encodeURIComponent(sourceId)}/evidence?${params.toString()}`;
        return `<a target="_blank" rel="noopener" href="${escapeHTML(paperEvidenceHref(url))}">原文第 ${Number(e.page)} 页 ↗</a>`;
      };
      list.innerHTML = result.items.filter(row => !folded.has(row.id)).map(row => {
        const other = paired.get(row.id);
        const parallel = other ? `<details><summary>同义表述与依据</summary>${escapeHTML(other.text)} · ${original(other)}</details>` : "";
        return `<li><strong>${escapeHTML(labels[row.state] || row.state)}</strong> · ${escapeHTML(row.text)} ${original(row)}${parallel}</li>`;
      }).join("");
      button.hidden = !result.remaining || !state.modelConfigured;
    } catch (error) {
      status.textContent = error.message;
    } finally { button.disabled = false; }
  };
  panel.addEventListener("toggle", () => { if (panel.open && !loaded && !button.disabled) load(false); });
  button.addEventListener("click", () => load(true));
}

function mountPaperKnowledge(root, item, idle) {
  const panel = $("#paper-knowledge", root);
  if (!panel) return;
  const body = $(".paper-knowledge-content", panel);
  const source = encodeURIComponent(item.id);
  const label = {missing:"待补查", located:"已定位解读", supported:"已核验论断"};
  const link = (span) => {
    const query = new URLSearchParams({page:span.page, start:span.char_start, end:span.char_end});
    if (span.parser_id) query.set("parser_id", span.parser_id);
    if (span.parser_version) query.set("parser_version", span.parser_version);
    const fragment = `/api/documents/${source}/evidence?${query.toString()}`;
    return `<a href="${escapeHTML(paperEvidenceHref(fragment))}" target="_blank" rel="noopener">原文第 ${Number(span.page)} 页 ↗</a>`;
  };
  panel.addEventListener("toggle", async () => {
    if (!panel.open || panel.dataset.loaded) return;
    panel.dataset.loaded = "true";
    body.textContent = "正在核对原文…";
    try {
      const report = await api(`/api/documents/${source}/knowledge`);
      const groups = report.entities.map(entity => {
        const roles = [...new Set(entity.roles.map(row => row.role))];
        const points = entity.points.map(point =>
          `<li>${escapeHTML(point.text)} · ${point.status === "supported" ? "已核验论断" : "原文已定位，解读待核验"} ${point.evidence.map(link).join(" · ")}</li>`).join("");
        return `<details><summary>${escapeHTML(entity.entity)} · ${entity.points.length} 项</summary>
          ${roles.length ? `<p>逐块抽取的用途（待核验） · ${escapeHTML(roles.join("、"))}</p>` : ""}
          ${points ? `<ul>${points}</ul>` : ""}</details>`;
      }).join("");
      const steps = kind => report.mechanisms.filter(row => row.kind === kind).map(row => {
        const action = (row.state === "missing" && idle && state.modelConfigured && /^[a-f0-9]{24}$/.test(row.id))
          ? `<button type="button" class="secondary" data-supplement-focus="gap:${row.id}">补查这一步</button>` : "";
        return `<div class="review-item"><div><strong>${escapeHTML(row.section)}</strong>
          <span class="badge neutral">${escapeHTML(label[row.state] || "")}</span>
          <blockquote>${escapeHTML(row.label)}</blockquote>${link(row.evidence)}</div>${action}</div>`;
      }).join("");
      body.innerHTML = `<h4>论文内知识归并</h4>${groups || '<p>尚无可定位的知识属性。</p>'}
        <h4>方法步骤</h4>${steps("method") || '<p>未定位到候选方法步骤。</p>'}
        <h4>数据构造与标注</h4>${steps("dataset") || '<p>未定位到候选数据处理步骤。</p>'}`;
    } catch (error) { body.textContent = error.message; delete panel.dataset.loaded; }
  });
}

async function openDocument(id) {
  state.documentDetailId = id;
  const dialog = $("#document-dialog");
  const root = $("#document-detail");
  root.innerHTML = `<div class="empty-state">正在读取…</div>`;
  if (!dialog.open) dialog.showModal();
  try {
    const item = await api(`/api/documents/${encodeURIComponent(id)}`);
    if (state.documentDetailId !== id) return;
    $("#detail-title").textContent = item.title;
    const extraction = item.extraction || {};
    const reasons = item.quality?.reasons || [];
    const job = item.job || {};
    const reviews = item.reviews || [];
    const supplementChanges = extraction.extraction_meta?.last_supplement?.claim_changes;
    const supplementConflicts = Object.values(extraction.extraction_meta?.supplement_conflicts || {});
    const linkedPages = (item.wiki_pages || []).map((page) => `<button class="source-card" type="button" data-related-page="${page.id}" data-related-title="${escapeHTML(page.title)}"><strong>${escapeHTML(page.title)}</strong><br>${escapeHTML(page.type)} · ${escapeHTML(page.path)}</button>`).join("");
    const paperPage = (item.wiki_pages || []).find((page) => page.stable_id === "paper:" + item.id);
    const idle = !["PENDING", "RUNNING"].includes(job.status);
    const basicOnly = !extraction.extraction_mode || extraction.extraction_mode === "basic";
    const canEnrich = item.status === "INDEXED" && state.modelConfigured && idle;
    const retryBasic = item.retryable && !job.focus && !["enrich", "supplement"].includes(job.operation);
    // Preserve the failed mode. Never turn an offline import into a paid retry.
    const retryMode = ["basic", "standard", "high"].includes(job.quality_mode) ? job.quality_mode : "basic";
    const retryPrimary = retryBasic && (!state.modelConfigured || retryMode === "basic") ? "basic" : retryMode;
    const retryAllowed = item.retryable && idle && (retryPrimary === "basic" ? retryBasic : state.modelConfigured);
    const retryLabels = {basic:"快速重试（离线）", standard:"标准重试", high:"高质量重试"};
    root.innerHTML = `
      <div class="document-reading-entry">
        ${paperPage ? `<button class="primary" type="button" id="read-paper">论文精读</button><small>打开这篇论文的 Paper Wiki：${item.file_type === "pdf" ? "左侧原文 PDF，右侧结构化解读" : "结构化解读与核对后的原文片段"}。与 Wiki 中的同一页面内容一致。</small>` : '<small>这篇资料还没有 Paper Wiki，导入并编译完成后即可精读。</small>'}
        ${basicOnly && canEnrich ? '<button class="secondary" type="button" id="enrich-document">使用模型深度分析</button>' : ""}
        ${basicOnly && item.status === "INDEXED" && !state.modelConfigured ? '<small>尚未深度解读。配置模型密钥后可在这里发起深度解读。</small>' : ""}
        ${basicOnly && !idle ? '<small>深度解读正在队列中。</small>' : ""}
      </div>
      ${supplementChanges ? `<details class="ranking-detail"><summary>最近补充 · 新增 ${supplementChanges.added.length} 条论断 · 待核对差异 ${supplementConflicts.length} 项</summary>${supplementConflicts.map(c => `<p><strong>${escapeHTML(c.statement)}</strong></p><blockquote>${escapeHTML(c.previous.quote || "原记录未提供引文")}</blockquote><blockquote>${escapeHTML(c.candidate.quote || "候选未提供引文")}</blockquote>`).join("") || "<p>本轮补充未发现同一论断的证据冲突。</p>"}</details>` : ""}
      <div class="detail-grid">
        <div class="detail-cell"><span>处理状态</span><strong>${escapeHTML(statusLabels[item.status] || item.status)}</strong></div>
        <div class="detail-cell"><span>内容质量</span>${qualityBadge(item.quality)}</div>
        <div class="detail-cell"><span>作者（按原文顺序）</span><strong>${escapeHTML((item.authors||[]).join("、")||"待核对")}</strong></div>
        <div class="detail-cell"><span>著录年份</span><strong>${escapeHTML(item.year||"待核对")}</strong></div>
        <div class="detail-cell"><span>原始文件</span><strong>${escapeHTML(item.raw_name || item.source_name || "—")}</strong></div>
        <div class="detail-cell"><span>文档 ID</span><strong title="${escapeHTML(item.id)}">${escapeHTML(item.id.slice(0, 16))}…</strong></div>
        <div class="detail-cell"><span>队列阶段</span><strong>${escapeHTML(job.stage || "—")}</strong></div>
        <div class="detail-cell"><span>处理模式 / 尝试</span><strong>${escapeHTML(extraction.extraction_mode || job.quality_mode || "basic")} · ${escapeHTML(job.attempts || 0)}/${escapeHTML(job.max_attempts || 0)}</strong></div>
        <div class="detail-cell"><span>原文检索</span><strong>${item.original_text_indexed ? `已索引 · ${item.original_text_chunks} 个片段` : "未建立索引"}</strong></div>
      </div>
      ${renderBibliographicDetails(item)}
      ${renderKnowledgeDiagnostics(item, idle)}
      ${!basicOnly ? '<details class="wiki-supplement" id="paper-knowledge"><summary>论文级知识与机制缺口</summary><div class="paper-knowledge-content"></div></details>' : ""}
      <div id="document-experiments"></div>
      <div id="ingest-progress">${renderJobProgress(job)}</div>
      ${reasons.length ? `<div class="notice">${reasons.map(escapeHTML).join("；")}</div>` : ""}
      ${item.error_message || job.error_message || job.last_error ? `<div class="detail-section"><h3>失败日志</h3><pre class="failure-log">${escapeHTML(item.error_message || job.error_message || job.last_error)}</pre></div>` : ""}
      <details class="wiki-supplement"><summary>抽取结果摘要（与 Paper Wiki 共用同一份抽取缓存）</summary>
        <p>${escapeHTML(extraction.abstract || "暂无摘要")}</p>
        <p><strong>关键词：</strong>${escapeHTML((extraction.keywords || []).join("、") || "—")}</p>
        <p><strong>方法：</strong>${escapeHTML((extraction.methods || []).map((x) => x.name || x).join("、") || "—")}</p>
        <p><strong>数据集：</strong>${escapeHTML((extraction.datasets || []).map((x) => x.name || x).join("、") || "—")}</p>
        <p><strong>主题：</strong>${escapeHTML((extraction.topics || []).join("、") || "—")}</p>
      </details>
      ${linkedPages ? `<div class="detail-section"><h3>关联 Wiki</h3><div class="source-list">${linkedPages}</div></div>` : ""}
      ${reviews.length ? `<div class="detail-section"><h3>待审核</h3><div class="review-list">${reviews.map((review) => `<div class="review-item"><div><span class="badge ${review.severity === "error" ? "error" : "warning"}">${escapeHTML(review.kind)}</span><p>${escapeHTML(review.message)}</p></div><button class="row-action" data-resolve-review="${review.id}">标为已处理</button></div>`).join("")}</div></div>` : ""}
      <div class="dialog-actions">
        ${item.raw_name ? `<a class="secondary" target="_blank" rel="noopener" href="/api/documents/${encodeURIComponent(item.id)}/file">查看原始资料 ↗</a>` : ""}
        ${retryAllowed ? `<button class="primary" id="retry-document" data-retry-mode="${retryPrimary}">${retryLabels[retryPrimary]}</button>` : ""}
        ${item.retryable && !state.modelConfigured && retryMode !== "basic" ? '<small>深度重试需要先配置模型密钥；快速重试仅处理基础资料与原文索引。</small>' : ""}
        <details class="more-actions"><summary class="secondary">更多操作</summary><div class="more-actions-menu">
          ${!basicOnly && canEnrich ? '<button class="secondary" id="enrich-document">继续深度分析（复用断点）</button>' : ""}
          ${item.original_text_indexed && state.modelConfigured && idle ? `<button class="secondary" data-supplement-focus="method">只补方法</button><button class="secondary" data-supplement-focus="experiment">只补实验</button><button class="secondary" data-supplement-focus="overview">只补研究概览</button><button class="secondary" id="reextract-document">重新完整抽取（标准）</button><button class="secondary" id="reextract-document-high">重新完整抽取（高质量）</button>` : ""}
          ${item.retryable && idle && retryBasic && retryPrimary !== "basic" ? '<button class="secondary" data-retry-mode="basic">快速重试（离线）</button>' : ""}
          ${item.retryable && idle && state.modelConfigured ? ["standard","high"].filter(mode=>mode!==retryPrimary).map(mode=>`<button class="secondary" data-retry-mode="${mode}">${retryLabels[mode]}</button>`).join("") : ""}
          <button class="secondary" type="button" id="document-compilation">知识编译管理</button>
          <button class="danger" id="delete-document">移到回收区</button>
        </div></details>
      </div>
      ${item.file_type === "pdf" || (item.chunk_preview_enabled && item.original_text_indexed) ? '<details class="wiki-supplement document-diagnostics"><summary>分块诊断与解析结构</summary><div id="document-chunks"></div><div id="document-structure"></div></details>' : ""}`;
    if (Array.isArray(extraction.knowledge_details) && extraction.knowledge_details.length) {
      const panel = readingReviewPanel();
      root.append(panel);
      mountReadingReviews(panel, id);
    }
    window.LibraryReader?.details(root, item);
    mountPaperKnowledge(root, item, idle);
    $("#read-paper", root)?.addEventListener("click", () => openPaperReading(item.id, item.file_type === "pdf" ? "compare" : "knowledge"));
    $("#document-compilation", root)?.addEventListener("click", () => { dialog.close(); showView("compilation"); });
    if (item.file_type === "pdf") window.ResearchExperiments?.documentPanel($("#document-experiments"), item.id);
    if (item.file_type === "pdf") window.ResearchStructure?.mount($("#document-structure"), item.id);
    if (item.chunk_preview_enabled && item.original_text_indexed) window.ResearchDiagnostics?.mount($("#document-chunks"), item.id);
    $$('[data-related-page]', root).forEach((button) => button.addEventListener("click", () => goToWikiPage(button.dataset.relatedPage, button.dataset.relatedTitle)));
    $("#enrich-document")?.addEventListener("click", async () => {
      if (!window.confirm("将调用模型更新自动生成的知识内容；原始英文和人工笔记会保留。继续吗？")) return;
      try {
        await api(`/api/documents/${encodeURIComponent(id)}/enrich?quality_mode=standard`, { method: "POST" });
        toast("已加入深度分析队列，将复用有效断点");
        startPolling(id);
        await openDocument(id);
      } catch (error) { toast(error.message); }
    });
    ["standard", "high"].forEach((mode) => $(mode === "high" ? "#reextract-document-high" : "#reextract-document")?.addEventListener("click", async () => {
      if (!window.confirm(`将完整重新读取论文并发送到当前模型 API，跳过旧断点，可能产生费用；旧人工批准将失效。${mode === "high" ? "高质量模式会逐块先分析再抽取。" : "标准模式每块直接抽取。"}是否继续？`)) return;
      try {
        await api(`/api/documents/${encodeURIComponent(id)}/enrich?force_refresh=true&confirm=true&quality_mode=${mode}`, { method: "POST" });
        toast("完整分块抽取已进入队列"); startPolling(id); await openDocument(id);
      } catch (error) { toast(error.message); }
    }));
    root.onclick = async event => {
      const control = event.target.closest("[data-supplement-focus]");
      if (!control || !root.contains(control)) return;
      const focus=control.dataset.supplementFocus;
      if(!window.confirm("只更新所选知识字段，其余论文内容保持不变。此操作会调用已配置的模型。继续吗？"))return;
      const old=control.textContent;control.disabled=true;control.textContent="正在补充…";
      try{
        await api(`/api/documents/${encodeURIComponent(id)}/supplement?focus=${encodeURIComponent(focus)}`,{
          method:"POST",headers:{"X-RW-Config-Action":"1"}
        });
        toast("字段补充已加入持久队列，将复用有效断点");
        startPolling(id);
        await openDocument(id);
      }catch(error){toast(`补充失败：${error.message}`);}
      finally{control.disabled=false;control.textContent=old;}
    };
    $$("[data-retry-mode]", root).forEach(button=>button.addEventListener("click", async () => {
      const mode = button.dataset.retryMode;
      if (!["basic","standard","high"].includes(mode)) return;
      if (mode !== "basic" && !state.modelConfigured) { toast("请先在系统设置中配置模型密钥"); return; }
      button.disabled = true;
      try {
        await api(`/api/documents/${encodeURIComponent(id)}/retry?quality_mode=${mode}`, { method: "POST" });
        toast(mode === "basic" ? "已加入快速重试队列，不调用回答模型" : "已重新加入深度解读队列，将复用有效断点");
        startPolling(id);
        await openDocument(id);
      } catch (error) { toast(error.message); }
      finally { button.disabled = false; }
    }));
    $$('[data-resolve-review]', root).forEach((button) => button.addEventListener("click", async () => {
      try {
        await api(`/api/reviews/${button.dataset.resolveReview}/resolve`, { method: "POST" });
        toast("审核项已处理");
        await openDocument(id);
      } catch (error) { toast(error.message); }
    }));
    $("#delete-document")?.addEventListener("click", async () => {
      if (!window.confirm("资料、原始副本和仅由它生成的页面将移到工作区 data/trash，可手动恢复。继续吗？")) return;
      try {
        const value = await api(`/api/documents/${encodeURIComponent(id)}?confirm=true`, { method: "DELETE" });
        toast(`已移到 ${value.recoverable_from}`);
        dialog.close();
        await Promise.all([loadDocuments(), loadOverview()]);
      } catch (error) { toast(error.message); }
    });
  } catch (error) {
    if (state.documentDetailId !== id) return;
    root.innerHTML = `<div class="empty-state">读取失败：${escapeHTML(error.message)}</div>`;
  }
}

const wikiTypeLabels = {paper: "论文", topic: "主题", method: "方法", dataset: "数据集"};

function setWikiDirectoryExpanded(open) {
  const toggle = $("#wiki-directory-toggle");
  if (!toggle) return;
  toggle.setAttribute("aria-expanded", String(open));
  toggle.textContent = open ? "收起目录" : "展开目录";
}

function renderWikiDirectoryHome(root, items) {
  const topics = items.filter(p => p.type === "topic" && p.source_count > 1)
    .sort((a, b) => b.source_count - a.source_count);
  const papers = items.filter(p => p.type === "paper");
  const groups = [["跨论文主题", topics], ["论文解读", papers]].filter(([, pages]) => pages.length);
  if (!groups.length) groups.push(["知识页", items]);
  root.innerHTML = groups.map(([label, pages]) => `<section class="wiki-entry-group"><h2>${label}</h2>${pages.slice(0, 4).map(p =>
    `<button type="button" class="wiki-entry-row" data-entry-id="${p.id}"><strong>${escapeHTML(p.display_title || p.title)}</strong><small>${p.type === "topic" ? p.source_count + " 篇来源" : escapeHTML(wikiTypeLabels[p.type] || p.type)}</small></button>`).join("")}</section>`).join("");
  $$("[data-entry-id]", root).forEach(button => button.addEventListener("click", () => {
    const item = items.find(p => String(p.id) === button.dataset.entryId);
    if (item?.stable_id) return showView("wiki/" + encodeURIComponent(item.stable_id));
    if (item) return goToWikiPage(item.id);
  }));
}

function syncWikiType(type) {
  $("#wiki-type-filter").value = type;
  $$(".wiki-type-tab").forEach((button) => {
    const selected = button.dataset.wikiType === type;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  });
}

function setWikiType(type) {
  if (state.wiki.linkedSearch) {
    $("#wiki-search").value = "";
    state.wiki.linkedSearch = false;
  }
  syncWikiType(type);
  return loadWiki();
}

async function loadWiki(target = {}) {
  if (state.wiki.searchTimer) {
    window.clearTimeout(state.wiki.searchTimer);
    state.wiki.searchTimer = null;
  }
  const request = ++state.wiki.listRequest;
  const initialDetail = ++state.wiki.detailRequest;
  const q = $("#wiki-search").value.trim();
  const root = $("#wiki-list");
  const detail = $("#wiki-detail");
  root.innerHTML = '<div class="empty-state">正在读取目录…</div>';
  try {
    const exactLink = target.stableId !== undefined;
    const value = await api(`/api/wiki/pages?q=${encodeURIComponent(q)}&type=${encodeURIComponent($("#wiki-type-filter").value)}&limit=500`);
    if (request !== state.wiki.listRequest) return;
    $("#wiki-count").textContent = value.items.length < value.total ? `${value.items.length} / ${value.total} 页` : `${value.total} 页`;
    const empty = q ? "当前筛选没有匹配的 Wiki 页面。" : "当前类型尚无 Wiki 页面。";
    root.innerHTML = value.items.map((item) => {
      const summary = [wikiTypeLabels[item.type] || item.type];
      if (item.source_count > 1) summary.push(`${item.source_count} 篇来源`);
      if (item.supported_claim_count === 0) summary.push("尚无已核验论断");
      return `<button class="wiki-item" data-page-id="${item.id}" data-page-title="${escapeHTML(item.title)}" data-wiki-kind="${escapeHTML(item.type)}" title="${escapeHTML(item.path || "")}"><span class="wiki-entry-title">${escapeHTML(item.display_title || item.title)}</span><small>${escapeHTML(summary.join(" · "))}</small></button>`;
    }).join("") || `<div class="empty-state">${empty}</div>`;
    const buttons = $$('[data-page-id]', root);
    buttons.forEach((button) => button.addEventListener("click", () => {
      setWikiDirectoryExpanded(false);
      detail.focus?.({preventScroll: true});
      return openWikiPage(button, undefined, undefined, "push");
    }));
    let selected;
    if (exactLink) {
      let match = value.items.find(item => item.stable_id && item.stable_id === target.stableId);
      if (!match && target.stableId) {
        const found = await api("/api/wiki/pages?limit=1&stable_id=" + encodeURIComponent(target.stableId));
        if (request !== state.wiki.listRequest || initialDetail !== state.wiki.detailRequest) return;
        match = found.items.find(item => item.stable_id === target.stableId);
        if (!match && found.redirected_from === target.stableId && found.items.length === 1) {
          match = found.items[0];
          target = {...target, stableId: match.stable_id};
          writeViewRoute("#wiki/" + encodeURIComponent(match.stable_id), {replace: true});
        }
      }
      if (!match) {
        state.wiki.selectedId = "";
        detail.textContent = "关联的知识页已不可用。";
        return;
      }
      selected = buttons.find(b => b.dataset.pageId === String(match.id)) || {dataset: {pageId: String(match.id)}};
    } else if (target.id) {
      selected = buttons.find(b => b.dataset.pageId === String(target.id)) || {dataset:{pageId:String(target.id)}};
    } else if (target.title) {
      const exactMatches = buttons.filter(b => b.dataset.pageTitle === target.title);
      if (exactMatches.length === 1) selected = exactMatches[0];
    } else if (target.directory && !q && !$("#wiki-type-filter").value && value.items.length) {
      let entries = value.items;
      if (value.total > entries.length) {
        const [papers, topics] = await Promise.all(["paper", "topic"].map(type =>
          api("/api/wiki/pages?type=" + type + "&limit=" + (type === "paper" ? 4 : 500))));
        if (request !== state.wiki.listRequest || initialDetail !== state.wiki.detailRequest) return;
        entries = [...papers.items, ...topics.items];
      }
      state.wiki.selectedId = "";
      state.wiki.paperViewer?.destroy();
      state.wiki.paperViewer = null;
      setPaperShell(false);
      renderWikiDirectoryHome(detail, entries.length ? entries : value.items);
      return;
    } else {
      selected = buttons.find(b => b.dataset.pageId === state.wiki.selectedId) || buttons[0];
    }
    if (selected) return openWikiPage(selected, target.stableId, target.evidence,
      target.id || target.title ? "replace" : "automatic");
    state.wiki.selectedId = "";
    if (target.title && buttons.length) setWikiDirectoryExpanded(true);
    detail.innerHTML = `<div class="empty-state">${target.title && buttons.length ? "请选择要阅读的同名或相关页面。" : empty}</div>`;
  } catch (error) {
    if (request !== state.wiki.listRequest || initialDetail !== state.wiki.detailRequest) return;
    $("#wiki-count").textContent = "—";
    root.innerHTML = detail.innerHTML = `<div class="empty-state">Wiki 加载失败：${escapeHTML(error.message)}</div>`;
  }
}

async function goToWikiPage(id, title = "") {
  $("#document-dialog")?.close();
  $("#wiki-search").value = title.slice(0, 200);
  state.wiki.linkedSearch = Boolean(title);
  syncWikiType("");
  return showView("wiki", {id});
}

async function goToWikiTitle(title) {
  $("#wiki-search").value = title.slice(0, 200);
  state.wiki.linkedSearch = true;
  syncWikiType("");
  return showView("wiki", {title});
}

const entityTypeLabels = {method: "方法", topic: "主题", dataset: "数据集", paper: "论文"};
const entityActionLabels = {merge: "合并实体", reject: "保持独立", separate: "恢复独立", alias: "登记别名", undo: "回滚"};

function entityId(entity) { return String(entity?.canonical_id || entity?.entity_id || entity?.id || ""); }
function entityName(entity) { return String(entity?.display_name || entity?.name_zh || entity?.name || entity?.title || entityId(entity)); }
function entityMessages(items) {
  return (Array.isArray(items) ? items : []).map(item => typeof item === "string" ? item : item?.message || item?.code || "").filter(Boolean);
}
function entityScoreLabel(score) {
  const value = Number(score);
  if (!Number.isFinite(value)) return "相似度未提供";
  return `相似度 ${Math.round(Math.max(0, Math.min(100, value <= 1 ? value * 100 : value)))}%`;
}
function entityStatus(message, error = false) {
  const node = $("#entity-governance-status");
  node.textContent = message;
  node.classList.toggle("error", error);
}
function entitySetBusy(busy) {
  state.entities.busy = busy;
  $$("[data-entity-mutation], [data-entity-pair], #entity-refresh, #entity-type-filter, #entity-search, .entity-review-pane input, .entity-review-pane textarea, .entity-alias-form input", $("#view-entities")).forEach(node => { node.disabled = busy; });
  const confirm = $("#entity-confirm-merge");
  if (confirm) confirm.disabled = busy || !$("#entity-confirm-check")?.checked;
}

function renderEntityCandidates(value) {
  const root = $("#entity-candidate-list");
  const items = value.candidates?.items || [];
  $("#entity-candidate-count").textContent = `${Number(value.candidates?.total ?? items.length)} 组`;
  root.innerHTML = items.map(candidate => {
    const reasons = entityMessages(candidate.reasons);
    const warnings = entityMessages(candidate.warnings);
    return `<button type="button" class="entity-candidate${state.entities.selected?.pair_id === candidate.pair_id ? " active" : ""}" data-entity-pair="${escapeHTML(candidate.pair_id)}" aria-pressed="${state.entities.selected?.pair_id === candidate.pair_id}"><span class="entity-candidate-type">${escapeHTML(entityTypeLabels[candidate.type] || candidate.type || "知识对象")}</span><strong>${escapeHTML(entityName(candidate.left))}</strong><span class="entity-pair-connector" aria-hidden="true">↔</span><strong>${escapeHTML(entityName(candidate.right))}</strong><small>${escapeHTML(entityScoreLabel(candidate.score))} · 仅匹配线索</small>${reasons.length ? `<span class="entity-candidate-reason">${escapeHTML(reasons.slice(0, 2).join("；"))}</span>` : ""}${warnings.length || candidate.decision_stale ? `<span class="entity-warning">${escapeHTML(warnings[0] || "此前审核后实体已变更，请重新核对")}</span>` : ""}</button>`;
  }).join("") || '<div class="empty-state"><strong>当前没有待审核候选</strong><p>未发现相似写法不代表已经完成语义去重；已登记别名仍可在下方查阅。</p></div>';
  $$('[data-entity-pair]', root).forEach(button => button.addEventListener("click", () => openEntityCandidate(button.dataset.entityPair)));
}

function renderEntityGroups(groups) {
  const root = $("#entity-group-list");
  $("#entity-group-count").textContent = `(${groups.length})`;
  root.innerHTML = groups.map(group => `<details class="entity-group"><summary><span class="entity-candidate-type">${escapeHTML(entityTypeLabels[group.type] || group.type)}</span>${escapeHTML(entityName(group))}<small>${(group.aliases || []).length} 个别名</small></summary><div class="entity-group-body"><code>${escapeHTML(entityId(group))}</code><div class="entity-aliases">${(group.aliases || []).map(alias => `<span>${escapeHTML(alias)}</span>`).join("") || '<small>暂无别名</small>'}</div><form class="entity-alias-form" data-entity-alias-form="${escapeHTML(entityId(group))}"><label>登记确认过的别名<input type="text" name="alias" maxlength="200" required placeholder="例如简称、全称或译名" aria-label="${escapeHTML(entityName(group))}的新别名" /></label><button class="secondary" type="submit" data-entity-mutation>预览登记</button></form><small>不会凭输入自动合并。已属于其他实体的别名需要先审核冲突。</small></div></details>`).join("") || '<div class="empty-state">当前没有登记实体。</div>';
  $$('[data-entity-alias-form]', root).forEach(form => form.addEventListener("submit", event => previewEntityAlias(event, form)));
}

function renderEntityHistory(items) {
  const root = $("#entity-operation-history");
  root.innerHTML = items.map(item => `<article class="entity-history-item"><div><span class="entity-candidate-type">${escapeHTML(entityActionLabels[item.action] || item.action)}</span><strong>${escapeHTML(item.label || item.target_id || item.pair_id || item.id)}</strong><small>${escapeHTML(formatDate(item.at))}${item.reason ? ` · ${escapeHTML(item.reason)}` : ""}</small>${item.undo_unavailable_reason ? `<small>${escapeHTML(item.undo_unavailable_reason)}</small>` : ""}</div>${item.can_undo ? `<button class="secondary" type="button" data-entity-undo="${escapeHTML(item.id)}" data-entity-mutation>回滚</button>` : '<span class="entity-history-state">已记录</span>'}</article>`).join("") || '<div class="empty-state">尚无人工审核或合并记录。</div>';
  $$('[data-entity-undo]', root).forEach(button => button.addEventListener("click", () => confirmEntityUndo(button.dataset.entityUndo)));
}

function renderAutomaticEntityMerges(items) {
  const root = $("#entity-auto-list");
  $("#entity-auto-count").textContent = `(${items.length})`;
  root.innerHTML = items.map((item, index) => {
    const label = entityTypeLabels[item.type] || item.type;
    const links = (item.evidence || []).map(row => {
      const {source_id: id, page_number: page, char_start: start, char_end: end} = row;
      if (!id || !Number.isInteger(page) || page < 1 || !Number.isInteger(start) || start < 0 || !Number.isInteger(end) || end <= start) return "";
      const url = `/api/documents/${encodeURIComponent(id)}/evidence?page=${page}&start=${start}&end=${end}`;
      return `<a href="${paperEvidenceHref(url)}" target="_blank" rel="noopener">${escapeHTML(row.source_title || "原文")} · 第 ${page} 页 ↗</a>`;
    }).filter(Boolean);
    return `<article class="entity-history-item"><div><span class="entity-candidate-type">${escapeHTML(label)}</span><strong>${escapeHTML(item.from_name)} → ${escapeHTML(item.to_name)}</strong><small>${escapeHTML(item.reason)}</small>${links.length ? `<div class="evidence-actions">${links.join(" ")}</div>` : ""}</div><button class="secondary" type="button" data-entity-separate="${index}" data-entity-mutation>恢复独立</button></article>`;
  }).join("") || '<div class="empty-state">当前范围没有自动合并记录。</div>';
  $$("[data-entity-separate]", root).forEach(button => {
    const item = items[Number(button.dataset.entitySeparate)];
    button.addEventListener("click", () => separateAutomaticEntities(item));
  });
}

async function separateAutomaticEntities(item) {
  if (state.entities.busy || !state.entities.data?.auto_merges?.includes(item)) return;
  entitySetBusy(true);
  try {
    const body = {from_id: item.from_id, to_id: item.to_id, revision: state.entities.revision};
    await api("/api/entities/separate-automatic", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    await loadEntityGovernance({afterMutation: true});
    await loadOverview();
    entityStatus(`已恢复独立：${item.from_name} 和 ${item.to_name}。`);
  } catch (error) { await entityMutationError(error); }
  finally { entitySetBusy(false); }
}

async function loadEntityGovernance(options = {}) {
  if (state.entities.busy && !options.afterMutation) return;
  const requestId = ++state.entities.requestId;
  ++state.entities.detailRequestId;
  state.entities.preview = null;
  state.entities.pendingReject = null;
  state.entities.pendingUndo = null;
  const undoPanel = $("#entity-undo-confirmation");
  if (undoPanel) undoPanel.innerHTML = "";
  state.entities.selected = null;
  entityStatus("正在离线计算候选与读取别名记录…");
  $("#entity-candidate-list").innerHTML = '<div class="empty-state">正在读取…</div>';
  $("#entity-review-detail").innerHTML = '<div class="empty-state"><strong>核对疑似重复实体</strong><p>选择左侧候选，比较两侧定义和来源。</p></div>';
  $("#entity-auto-list").innerHTML = "";
  $("#entity-auto-count").textContent = "";
  try {
    const type = $("#entity-type-filter").value, q = $("#entity-search").value.trim();
    const value = await api(`/api/entities/governance?type=${encodeURIComponent(type)}&q=${encodeURIComponent(q)}&limit=100`);
    if (requestId !== state.entities.requestId) return;
    state.entities.revision = value.revision;
    state.entities.data = value;
    renderEntityCandidates(value);
    renderEntityGroups(value.groups || []);
    renderEntityHistory(value.history || []);
    const automatic = value.auto_merges || [];
    renderAutomaticEntityMerges(automatic);
    const count = Number(value.candidates?.total ?? value.candidates?.items?.length ?? 0);
    entityStatus(`${count} 组待核对 · ${automatic.length ? `已自动合并 ${automatic.length} 组` : "当前范围没有自动合并记录"}`);
    entitySetBusy(state.entities.busy);
  } catch (error) {
    if (requestId !== state.entities.requestId) return;
    state.entities.data = null;
    $("#entity-candidate-list").innerHTML = '<div class="empty-state">未能加载候选，请刷新重试。</div>';
    $("#entity-group-list").innerHTML = "";
    $("#entity-operation-history").innerHTML = "";
    $("#entity-candidate-count").textContent = "—";
    $("#entity-group-count").textContent = "";
    entityStatus(`读取失败：${error.message}`, true);
  }
}

function entityEvidenceMarkup(evidence) {
  if (!Array.isArray(evidence) || !evidence.length) return '<div class="entity-no-evidence">暂无可核验片段。不要仅凭名称判断为同一实体。</div>';
  return evidence.map(item => {
    const verified = item.source_hash_verified === true;
    const supported = item.kind === "supported";
    const page = Number(item.page || item.page_number), start = Number(item.char_start), end = Number(item.char_end);
    const source = item.source_id ? encodeURIComponent(item.source_id) : "";
    const parserQuery = `${item.parser_id ? `&parser_id=${encodeURIComponent(item.parser_id)}` : ""}${item.parser_version ? `&parser_version=${encodeURIComponent(item.parser_version)}` : ""}`;
    const fileURL = source && verified ? `/api/documents/${source}/file?inline=true${Number.isFinite(page) && page > 0 ? `#page=${page}` : ""}` : "";
    const exactURL = fileURL && Number.isFinite(page) && page > 0 && Number.isFinite(start) && start >= 0 && Number.isFinite(end) && end > start ? `/api/documents/${source}/evidence?page=${page}&start=${start}&end=${end}${parserQuery}` : "";
    return `<article class="entity-evidence"><div class="entity-evidence-head"><span class="badge ${supported && verified ? "ok" : "warning"}">${supported ? "已支持论断" : "原文摘录 · 不等于已支持"}</span>${!verified ? '<span class="badge error">来源哈希未核验</span>' : ""}</div><strong>${escapeHTML(item.source_title || item.source_id || "原始资料")}</strong><small>${Number.isFinite(page) && page > 0 ? `第 ${page} 页` : "未提供页码"}${Number.isFinite(start) && Number.isFinite(end) && end > start ? ` · 字符 ${start}–${end}` : ""}</small><blockquote>${escapeHTML(item.text || item.excerpt || "未提供证据文本")}</blockquote><div class="evidence-actions">${fileURL ? `<a href="${fileURL}" target="_blank" rel="noopener">查看原文 ↗</a>` : ""}${exactURL ? `<a href="${exactURL}" target="_blank" rel="noopener">定位精确片段 ↗</a>` : ""}</div></article>`;
  }).join("");
}

function entityComparisonMarkup(entity, evidence, side) {
  const definitions = (entity?.definitions || []).map(def => {
    const e = def.evidence;
    const params = new URLSearchParams({page:e.page, start:e.char_start, end:e.char_end,
      parser_id:e.parser_id, parser_version:e.parser_version});
    const link = `/api/documents/${encodeURIComponent(def.source_id)}/evidence?${params.toString()}`;
    return `<li>${escapeHTML(def.short)} · ${escapeHTML(def.long)} <a target="_blank" rel="noopener" href="${escapeHTML(paperEvidenceHref(link))}">定义原文第 ${Number(e.page)} 页 ↗</a></li>`;
  }).join("");
  return `<section class="entity-comparison-side"><p class="eyebrow">${side === "left" ? "LEFT ENTITY" : "RIGHT ENTITY"}</p><h4>${escapeHTML(entityName(entity))}</h4><small>${escapeHTML(entityTypeLabels[entity?.type] || entity?.type || "知识对象")} · ${(entity?.sources || []).length} 篇来源 · ${Number(entity?.claims_count || 0)} 条论断（已支持 ${Number(entity?.supported_claims_count || 0)}）</small><div class="entity-aliases">${(entity?.aliases || []).map(alias => `<span>${escapeHTML(alias)}</span>`).join("")}</div>${entity?.wiki_page_id ? `<button type="button" class="text-button" data-entity-page="${escapeHTML(entity.wiki_page_id)}">阅读 Wiki ↗</button>` : ""}${definitions ? `<ul>${definitions}</ul>` : ""}${entityEvidenceMarkup(evidence)}</section>`;
}

async function openEntityCandidate(pairId) {
  if (state.entities.busy) return;
  state.entities.pendingReject = null;
  state.entities.pendingUndo = null;
  const undoPanel = $("#entity-undo-confirmation");
  if (undoPanel) undoPanel.innerHTML = "";
  const requestId = ++state.entities.detailRequestId;
  state.entities.preview = null;
  state.entities.selected = null;
  const root = $("#entity-review-detail");
  root.innerHTML = '<div class="empty-state">正在读取两侧原文证据…</div>';
  try {
    const value = await api(`/api/entities/candidates/${encodeURIComponent(pairId)}`);
    if (requestId !== state.entities.detailRequestId) return;
    const candidate = value.candidate;
    if (!candidate?.left || !candidate?.right) throw new Error("候选详情格式不完整");
    state.entities.selected = candidate;
    state.entities.revision = value.revision;
    renderEntityCandidates(state.entities.data || {candidates: {items: [candidate]}});
    const messages = [...entityMessages(candidate.reasons), ...entityMessages(candidate.warnings)];
    root.innerHTML = `<div class="section-head"><div><p class="eyebrow">COMPARE THE EVIDENCE</p><h3>核对是否为同一实体</h3></div><span class="truth-label">${escapeHTML(entityScoreLabel(candidate.score))}</span></div><p class="aside-note">相似度是匹配线索，不是同一实体的概率。方法变体、数据集版本及跨类型同名项应保持独立。</p>${messages.length ? `<ul class="entity-reasons">${messages.map(message => `<li>${escapeHTML(message)}</li>`).join("")}</ul>` : ""}<div class="entity-comparison">${entityComparisonMarkup(candidate.left, value.left_evidence, "left")}${entityComparisonMarkup(candidate.right, value.right_evidence, "right")}</div><form id="entity-review-form"><fieldset><legend>如果确认相同，保留哪个主名？</legend><label><input type="radio" name="entity-target" value="${escapeHTML(entityId(candidate.left))}" checked />${escapeHTML(entityName(candidate.left))}</label><label><input type="radio" name="entity-target" value="${escapeHTML(entityId(candidate.right))}" />${escapeHTML(entityName(candidate.right))}</label></fieldset><label class="entity-reason-field">审核说明（可选）<textarea id="entity-decision-reason" maxlength="500" rows="2" placeholder="记录定义、版本或合并依据"></textarea></label><div class="settings-actions"><button class="primary" type="submit" data-entity-mutation>预览合并影响</button><button class="secondary" type="button" id="entity-reject" data-entity-mutation>不是同一实体 · 保持独立</button></div></form><div id="entity-preview-panel" aria-live="polite"></div>`;
    $("#entity-review-form").addEventListener("submit", previewEntityMerge);
    $("#entity-reject").addEventListener("click", rejectEntityCandidate);
    $$('[data-entity-page]', root).forEach(button => button.addEventListener("click", () => goToWikiPage(button.dataset.entityPage)));
    $$('input[name="entity-target"]', root).forEach(input => input.addEventListener("change", () => { state.entities.preview = null; $("#entity-preview-panel").innerHTML = ""; }));
    const heading = $("h3", root);
    if (heading) { heading.tabIndex = -1; heading.focus?.(); }
  } catch (error) {
    if (requestId !== state.entities.detailRequestId) return;
    if (error.status === 409) return entityMutationError(error);
    root.innerHTML = `<div class="empty-state">详情读取失败：${escapeHTML(error.message)}</div>`;
  }
}

function renderEntityPreview(preview, reason = "") {
  state.entities.pendingReject = null;
  state.entities.pendingUndo = null;
  const undoPanel = $("#entity-undo-confirmation");
  if (undoPanel) undoPanel.innerHTML = "";
  const root = $("#entity-preview-panel") || $("#entity-review-detail");
  const impact = preview.impact || {}, alias = preview.action === "alias" || Boolean(preview.alias);
  const warnings = entityMessages(preview.warnings);
  state.entities.preview = preview;
  root.innerHTML = `<section class="entity-preview"><p class="eyebrow">${alias ? "ALIAS PREVIEW" : "MERGE PREVIEW"}</p><h4>${alias ? "确认登记别名" : "确认合并影响"}</h4><p>主名：<strong>${escapeHTML(entityName(preview.target || preview.left))}</strong>${alias ? ` · 新别名：${escapeHTML(preview.alias || "")}` : ""}</p><div class="entity-impact"><span>知识页 <strong>${escapeHTML(impact.pages_before ?? "—")} → ${escapeHTML(impact.pages_after ?? "—")}</strong></span><span>来源 <strong>${escapeHTML(impact.source_count ?? "—")}</strong></span><span>论断 <strong>${escapeHTML(impact.claim_count ?? "—")}</strong></span><span>手工笔记 <strong>${escapeHTML(impact.notes_count ?? "—")}</strong></span></div>${warnings.length ? `<ul class="entity-reasons">${warnings.map(message => `<li>${escapeHTML(message)}</li>`).join("")}</ul>` : ""}<p class="aside-note">费用 0 · 不调用模型 · 原始名称保留为别名 · 不改变论断、数值或审核状态。后续数据改变可能使回滚需要人工处理。</p><label class="entity-reason-field">确认说明（可选）<textarea id="entity-confirm-reason" maxlength="500" rows="2">${escapeHTML(reason)}</textarea></label><label class="entity-confirm-check"><input type="checkbox" id="entity-confirm-check" />我已核对原文、定义与版本，确认${alias ? "该别名属于此实体" : "两者是同一实体"}，并了解上述影响</label><div class="settings-actions"><button class="primary" id="entity-confirm-merge" type="button" data-entity-mutation disabled>${alias ? "确认登记别名" : "确认合并"}</button><button class="secondary" id="entity-cancel-preview" type="button" data-entity-mutation>取消</button></div></section>`;
  $("#entity-confirm-check").addEventListener("change", () => { $("#entity-confirm-merge").disabled = state.entities.busy || !$("#entity-confirm-check").checked; });
  $("#entity-confirm-merge").addEventListener("click", commitEntityPreview);
  $("#entity-cancel-preview").addEventListener("click", () => { state.entities.preview = null; root.innerHTML = alias ? '<div class="empty-state">已取消登记，可以继续选择候选。</div>' : ""; });
  const heading = $("h4", root);
  if (heading) { heading.tabIndex = -1; heading.focus?.(); }
}

async function entityMutationError(error) {
  state.entities.preview = null;
  state.entities.pendingReject = null;
  state.entities.pendingUndo = null;
  const undoPanel = $("#entity-undo-confirmation");
  if (undoPanel) undoPanel.innerHTML = "";
  if (error.status === 409) {
    await loadEntityGovernance({afterMutation: true});
    entityStatus("资料或实体已改变，旧预览已失效。已重新读取，请重新核对再操作。", true);
  } else {
    const panel = $("#entity-preview-panel");
    if (panel) panel.innerHTML = '<div class="entity-no-evidence">旧预览已清除，请刷新记录后重新核对。</div>';
    entityStatus(`操作未确认成功：${error.message}。请刷新记录核对结果，不要重复提交。`, true);
  }
}

async function previewEntityMerge(event) {
  event.preventDefault();
  const candidate = state.entities.selected;
  if (state.entities.busy || !candidate) return;
  entitySetBusy(true);
  entityStatus("正在计算合并影响，尚未修改资料…");
  try {
    const reason = $("#entity-decision-reason").value.trim();
    const value = await api("/api/entities/preview", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({left_id: entityId(candidate.left), right_id: entityId(candidate.right), target_id: $('input[name="entity-target"]:checked').value, revision: state.entities.revision, fingerprint: candidate.fingerprint, reason})});
    if (!value.preview_token) throw new Error("后端未返回有效预览令牌");
    renderEntityPreview(value, reason);
    entityStatus("预览已就绪。没有修改资料；只有明确确认后才会合并。");
  } catch (error) { await entityMutationError(error); }
  finally { entitySetBusy(false); }
}

async function previewEntityAlias(event, form) {
  event.preventDefault();
  if (state.entities.busy) return;
  const alias = $('[name="alias"]', form).value.trim();
  if (!alias) return;
  ++state.entities.detailRequestId;
  state.entities.selected = null;
  state.entities.preview = null;
  entitySetBusy(true);
  entityStatus("正在检查别名冲突，尚未登记…");
  $("#entity-review-detail").innerHTML = '<div id="entity-preview-panel"><div class="empty-state">正在检查别名与预览影响…</div></div>';
  try {
    const value = await api("/api/entities/aliases/preview", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({canonical_id: form.dataset.entityAliasForm, alias, revision: state.entities.revision})});
    if (!value.preview_token) throw new Error("后端未返回有效预览令牌");
    renderEntityPreview({...value, action: "alias", alias});
    entityStatus("别名预览已就绪，核对后可明确确认。");
  } catch (error) { await entityMutationError(error); }
  finally { entitySetBusy(false); }
}

async function commitEntityPreview() {
  const preview = state.entities.preview;
  if (state.entities.busy || !preview?.preview_token || !$("#entity-confirm-check")?.checked) return;
  entitySetBusy(true);
  entityStatus("正在原子提交审核结果，请勿重复提交…");
  try {
    await api("/api/entities/merge", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({preview_token: preview.preview_token, reason: $("#entity-confirm-reason").value.trim(), confirm: true})});
    state.entities.preview = null;
    await loadEntityGovernance({afterMutation: true});
    await loadOverview();
    entityStatus("已保存审核结果。原文、研究论断及审核状态保持不变；可在记录中检查回滚条件。");
  } catch (error) { await entityMutationError(error); }
  finally { entitySetBusy(false); }
}

async function rejectEntityCandidate() {
  const candidate = state.entities.selected;
  if (state.entities.busy || !candidate) return;
  state.entities.pendingReject = {pairId: candidate.pair_id, fingerprint: candidate.fingerprint, revision: state.entities.revision};
  state.entities.preview = null;
  state.entities.pendingUndo = null;
  const undoPanel = $("#entity-undo-confirmation");
  if (undoPanel) undoPanel.innerHTML = "";
  const panel = $("#entity-preview-panel"), reason = $("#entity-decision-reason").value.trim();
  panel.innerHTML = `<section class="entity-preview" role="alertdialog" aria-labelledby="entity-reject-title" aria-describedby="entity-reject-description"><p class="eyebrow">KEEP ENTITIES DISTINCT</p><h4 id="entity-reject-title" tabindex="-1">确认保持两个实体独立</h4><p>${escapeHTML(entityName(candidate.left))} ↔ ${escapeHTML(entityName(candidate.right))}</p><p id="entity-reject-description" class="aside-note">此操作只记录人工审核决定，不删除、合并或改写任何知识页、原文和研究结论。当前定义及证据未变化时，这一对不再提示；可在记录中撤销。请说明版本、范围或定义差异，方便后续复核。</p><label class="entity-reason-field">审核说明（可选）<textarea id="entity-confirm-reject-reason" maxlength="500" rows="2">${escapeHTML(reason)}</textarea></label><div class="settings-actions"><button class="primary" type="button" id="entity-confirm-reject" data-entity-mutation>确认保持独立</button><button class="secondary" type="button" id="entity-cancel-reject" data-entity-mutation>取消</button></div></section>`;
  $("#entity-confirm-reject").addEventListener("click", commitEntityRejection);
  $("#entity-cancel-reject").addEventListener("click", () => { state.entities.pendingReject = null; panel.innerHTML = ""; });
  $("#entity-reject-title")?.focus?.();
}

async function commitEntityRejection() {
  const pending = state.entities.pendingReject, candidate = state.entities.selected;
  if (state.entities.busy || !pending) return;
  if (!candidate || candidate.pair_id !== pending.pairId || candidate.fingerprint !== pending.fingerprint || state.entities.revision !== pending.revision) {
    state.entities.pendingReject = null;
    $("#entity-preview-panel").innerHTML = "";
    return entityStatus("保持独立的确认已失效，请刷新候选后重新核对。", true);
  }
  entitySetBusy(true);
  try {
    await api("/api/entities/reject", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({pair_id: pending.pairId, revision: pending.revision, fingerprint: pending.fingerprint, reason: $("#entity-confirm-reject-reason").value.trim()})});
    state.entities.pendingReject = null;
    await loadEntityGovernance({afterMutation: true});
    entityStatus("已记录保持独立。当前证据未变化时，这一对不会再提示。");
  } catch (error) { await entityMutationError(error); }
  finally { entitySetBusy(false); }
}

async function confirmEntityUndo(operationId) {
  if (state.entities.busy) return;
  const operation = (state.entities.data?.history || []).find(item => item.id === operationId);
  if (!operation?.can_undo) return;
  state.entities.pendingUndo = {operationId, revision: state.entities.revision};
  state.entities.pendingReject = null;
  state.entities.preview = null;
  const previewPanel = $("#entity-preview-panel");
  if (previewPanel) previewPanel.innerHTML = "";
  const panel = $("#entity-undo-confirmation");
  panel.innerHTML = `<section class="entity-preview" role="alertdialog" aria-labelledby="entity-undo-title" aria-describedby="entity-undo-description"><p class="eyebrow">CONFIRM IDENTITY UNDO</p><h4 id="entity-undo-title" tabindex="-1">确认撤销实体操作</h4><p>${escapeHTML(operation.label || entityActionLabels[operation.action] || operation.id)}</p><p id="entity-undo-description" class="aside-note">只撤销最近一项仍可安全恢复的实体身份或审核规则，不删除新导入的资料，不还原旧资料快照。已复制及合并后新增的个人笔记会保留；原始研究论断及审核状态不变。后端会再次检查版本与依赖，条件失效时拒绝操作。</p><div class="settings-actions"><button class="primary" type="button" id="entity-confirm-undo" data-entity-mutation>确认撤销</button><button class="secondary" type="button" id="entity-cancel-undo" data-entity-mutation>取消</button></div></section>`;
  $("#entity-confirm-undo").addEventListener("click", commitEntityUndo);
  $("#entity-cancel-undo").addEventListener("click", () => { state.entities.pendingUndo = null; panel.innerHTML = ""; });
  $("#entity-undo-title")?.focus?.();
}

async function commitEntityUndo() {
  const pending = state.entities.pendingUndo;
  if (state.entities.busy || !pending) return;
  const operation = (state.entities.data?.history || []).find(item => item.id === pending.operationId);
  if (!operation?.can_undo || pending.revision !== state.entities.revision) {
    state.entities.pendingUndo = null;
    $("#entity-undo-confirmation").innerHTML = "";
    return entityStatus("撤销确认已失效，请刷新记录后重新核对。", true);
  }
  entitySetBusy(true);
  entityStatus("正在检查回滚条件与恢复记录…");
  try {
    await api("/api/entities/undo", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({operation_id: pending.operationId, revision: pending.revision, confirm: true})});
    state.entities.pendingUndo = null;
    await loadEntityGovernance({afterMutation: true});
    await loadOverview();
    entityStatus("已回滚并保存恢复记录。");
  } catch (error) { await entityMutationError(error); }
  finally { entitySetBusy(false); }
}

function paperEvidenceHref(apiPath) {
  return apiPath.replace(/^\/api\/documents\/([a-f0-9]{64})\/evidence\?/, "/#wiki/paper%3A$1?");
}

function inlineMarkdown(text, citations = false, citationScope = "qa") {
  let value = escapeHTML(text);
  value = value.replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  value = value.replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, target, label) => {
    if (/^(?:paper:[a-f0-9]{64}|(?:method|dataset|topic):[a-f0-9]{16})$/.test(target)) {
      return `<a class="inline-link" href="#wiki/${encodeURIComponent(target)}">${label || target}</a>`;
    }
    return `<button class="inline-link" data-wiki-title="${target}">${label || target}</button>`;
  });
  value = value.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1 ↗</a>');
  value = value.replace(/\[(原文第 \d+ 页)\]\((\/api\/documents\/[a-f0-9]{64}\/evidence\?page=\d+&amp;start=\d+&amp;end=\d+(?:&amp;parser_id=[\w.%+-]+)?(?:&amp;parser_version=[\w.%+-]+)?)\)/g,
    (_, label, path) => `<a href="${paperEvidenceHref(path)}">${label}</a>`);
  if (citationScope === "wiki") {
    value = value.replace(/\[(\d+)\]\(#rw-evidence\)/g, (_, n) =>
      Array.isArray(citations) && citations.includes(Number(n))
        ? `<button class="citation-link" data-wiki-citation="${n}" aria-label="查看引用 ${n}">[${n}]</button>` : `[${n}]`);
  } else if (citations) {
    value = value.replace(/\[(\d+)\]/g, '<button class="citation-link" data-citation="$1" aria-label="查看引用 $1">[$1]</button>');
  }
  return value;
}

function renderMarkdown(text, citations = false, citationScope = "qa") {
  const body = String(text || "").replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, "").replace(/<!--[\s\S]*?-->/g, "");
  let code = false;
  let list = false;
  let quote = false;
  const output = [];
  const lines = body.split(/\r?\n/);
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!code && /^\s*\|.+\|\s*$/.test(line) && /^\s*\|(?:\s*:?-{3,}:?\s*\|)+\s*$/.test(lines[i+1] || "")) {
      if (list) { output.push("</ul>"); list = false; }
      if (quote) { output.push("</blockquote>"); quote = false; }
      const cells = row => {
        const result = [""];
        for (const part of row.trim().slice(1, -1).match(/\[\[[^\]\n]*\]\]|[^|[]+|\[|\|/g) || []) {
          if (part === "|") result.push("");
          else result[result.length - 1] += part;
        }
        return result;
      };
      const tableRow = (row, tag) => "<tr>" + cells(row).map(cell =>
        "<" + tag + ">" + inlineMarkdown(cell.trim(), citations, citationScope) + "</" + tag + ">").join("") + "</tr>";
      output.push('<div class="reading-table"><table><thead>', tableRow(line, "th"), "</thead><tbody>");
      i++;
      while (i+1 < lines.length && /^\s*\|.+\|\s*$/.test(lines[i+1])) output.push(tableRow(lines[++i], "td"));
      output.push("</tbody></table></div>");
      continue;
    }
    if (quote && !/^>\s?/.test(line)) { output.push("</blockquote>"); quote = false; }
    if (line.startsWith("```")) {
      if (list) { output.push("</ul>"); list = false; }
      output.push(code ? "</code></pre>" : '<pre class="code-block"><code>'); code = !code; continue;
    }
    if (code) { output.push(escapeHTML(line) + "\n"); continue; }
    const li = line.match(/^\s*(?:[-*]|\d+\.)\s+(.+)/);
    if (li) { if (!list) output.push("<ul>"); list = true; output.push(`<li>${inlineMarkdown(li[1], citations, citationScope)}</li>`); continue; }
    if (list) { output.push("</ul>"); list = false; }
    const heading = line.match(/^(#{1,6})\s+(.+)/);
    if (heading) { const level = Math.min(4, heading[1].length + 1); output.push(`<h${level}>${inlineMarkdown(heading[2], citations, citationScope)}</h${level}>`); }
    else if (/^>\s?/.test(line)) { if (!quote) { output.push("<blockquote>"); quote = true; } output.push(`${inlineMarkdown(line.replace(/^>\s?/, ""), false, citationScope)}<br>`); }
    else if (/^---+$/.test(line)) output.push("<hr>");
    else if (line.trim()) output.push(`<p>${inlineMarkdown(line, citations, citationScope)}</p>`);
  }
  if (list) output.push("</ul>");
  if (quote) output.push("</blockquote>");
  if (code) output.push("</code></pre>");
  return output.join("");
}

function renderWikiReading(markdown, type, granularity = "standard", citations = []) {
  const primary = {
    paper: /^(核心概述|方法原理|局限与适用范围|研究问题|核心思想|方法框架|关键机制|局限与适用条件|核心方法|主要贡献|关键发现|模型提取的结果|模型提取的局限性|局限性?|Research Questions?|Core Methods?|Contributions?|Key Findings|Results|Limitations)$/i,
    method: /^(知识概览|核心知识点?|方法定义|基本原理|方法来源|论文应用|改进与变体|评价与适用条件|文献分歧|经确认的跨论文知识|所属论文与应用场景|代表论文|Overview|Definition|Principles?|Representative Papers)$/i,
    dataset: /^(知识概览|核心知识点?|数据集简介|来源与任务|版本与子集|规模、类别与模态|各研究的数据划分|评价指标|论文中的实际用途|文献记录的局限|任务|统计信息|关联论文与用途记录|代表论文|Overview|Description|Tasks?|Statistics|Representative Papers)$/i,
    topic: /^(知识概览|核心知识点?|本库研究概述|核心研究问题|技术路线与代表论文|路线对照|论文路线对照|文献明确指出的局限|待验证的开放问题|研究方向分类|相关论文|代表论文|Overview|Research Directions|Related Papers|Representative Papers)$/i,
  };
  const compact = ["standard", "focused"].includes(granularity) && primary[type];
  const body = String(markdown || "").replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, "");
  const matches = [...body.matchAll(/^##\s+(.+)$/gm)];
  if (!matches.length) return renderMarkdown(body, citations, "wiki");
  return matches.map((match, index) => {
    const name = match[1].trim();
    const start = match.index + match[0].length;
    const end = matches[index + 1]?.index ?? body.length;
    const section = body.slice(start, end).trim();
    const content = renderMarkdown(section, citations, "wiki");
    const supplementary = /^(更多已核对知识|原文摘要|字段级出处|原文来源|来源证据|证据说明|关键词)/.test(name);
    return supplementary || (compact && !primary[type].test(name))
      ? `<details class="wiki-supplement"><summary>${escapeHTML(name)}</summary><div class="prose">${content}</div></details>`
      : `<section class="wiki-section"><h3>${escapeHTML(name)}</h3><div class="prose">${content}</div></section>`;
  }).join("");
}

const paperTabs = [["overview", "论文概览"], ["method", "方法原理"], ["experiment", "实验分析"], ["limitation", "研究局限"], ["notes", "研究笔记"]];

function paperSectionTab(name, parent = "") {
  if (/^我的笔记/.test(name)) return "notes";
  if (/局限|Limitations?/i.test(name)) return "limitation";
  if (/实验|关键发现|结果|Results|Key Findings|Experiments?/i.test(name)) return "experiment";
  if (/方法原理|方法框架|关键机制|核心方法|Core Methods?|Methodology/i.test(name) || (parent && /^方法$/.test(name))) return "method";
  return "overview";
}

// Every heading lands in exactly one tab; unrecognised headings stay in the overview.
function renderPaperTabs(markdown, granularity = "standard", citations = []) {
  const body = String(markdown || "").replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, "");
  const groups = Object.fromEntries(paperTabs.map(([key]) => [key, []]));
  const headings = [...body.matchAll(/^##\s+(.+)$/gm)];
  if (!headings.length && body.trim()) groups.overview.push(body);
  headings.forEach((match, index) => {
    const name = match[1].trim();
    const section = body.slice(match.index + match[0].length, headings[index + 1]?.index ?? body.length);
    const parts = /^(已核验事实|更多已核对知识)/.test(name) ? [...section.matchAll(/^###\s+(.+)$/gm)] : [];
    if (!parts.length) return groups[paperSectionTab(name)].push(`## ${name}\n${section.trim()}`);
    const lead = section.slice(0, parts[0].index).trim();
    if (lead) groups.overview.push(`## ${name}\n${lead}`);
    parts.forEach((part, i) => {
      const text = section.slice(part.index + part[0].length, parts[i + 1]?.index ?? section.length).trim();
      groups[paperSectionTab(part[1].trim(), name)].push(`## ${name} · ${part[1].trim()}\n${text}`);
    });
  });
  return Object.fromEntries(paperTabs.map(([key]) => [key, groups[key].length ? renderWikiReading(groups[key].join("\n\n"), "paper", granularity, citations) : ""]));
}

function sourceFileURL(source) {
  const rawURL = source.file_url || (source.source_id ? `/api/documents/${encodeURIComponent(source.source_id)}/file?inline=true` : "");
  if (!rawURL || !rawURL.startsWith("/api/documents/")) return "";
  return `${rawURL.split("#")[0]}${source.page_number ? `#page=${encodeURIComponent(source.page_number)}` : ""}`;
}

function wikiSourceCount(sources) {
  return new Set(sources.map(source=>source.source_id||source.sha256||source.source_path||
    source.source_ref||source.path||String(source.file_url||"").split("#")[0]).filter(Boolean)).size;
}

function evidenceMarkup(source) {
  const fileURL = sourceFileURL(source);
  const fragmentURL = String(source.evidence_url || "").startsWith("/api/documents/") ? source.evidence_url : "";
  const fallback = /fallback/i.test(String(source.confidence || "") + String(source.section || ""));
  const location = source.page_number ? `第 ${escapeHTML(source.page_number)} 页` : "来源级引用";
  return `<div class="evidence-snippet"><div class="evidence-meta"><strong>${escapeHTML(source.name || source.original_name || "原始资料")}</strong><span>${location}${source.paragraph ? ` · 第 ${escapeHTML(source.paragraph)} 段` : ""}</span></div>${source.section ? `<small>${escapeHTML(source.section)}</small>` : ""}${fallback ? '<small class="badge warning">背景片段，尚未精确匹配论断</small>' : ""}${source.confidence === "keyword_hit" ? '<small class="badge warning">关键词命中，不表示论断支持</small>' : ""}<blockquote>${escapeHTML(source.evidence_text || source.quote || source.excerpt || "当前来源暂无片段级证据，请打开原文核对。")}</blockquote><div class="evidence-actions">${fileURL ? `<a href="${escapeHTML(fileURL)}" target="_blank" rel="noopener">查看原文${source.page_number ? `第 ${escapeHTML(source.page_number)} 页` : ""} ↗</a>` : ""}${fragmentURL ? `<a href="${escapeHTML(fragmentURL)}" target="_blank" rel="noopener">${source.table_id ? "查看原表单元格" : "查看精确片段"} ↗</a>` : ""}${source.locator ? `<code title="${escapeHTML(source.locator)}">${escapeHTML(source.locator)}</code>` : ""}</div></div>`;
}

function bindWikiLinks(root) {
  $$('[data-related-page]', root).forEach((related) => related.addEventListener("click", () => goToWikiPage(related.dataset.relatedPage, related.dataset.relatedTitle)));
  $$('[data-wiki-title]', root).forEach((button) => button.addEventListener("click", () => goToWikiTitle(button.dataset.wikiTitle)));
}

function bindRelatedNotes(panel, page) {
  const list = panel.querySelector("div");
  const summary = panel.querySelector("summary");
  const limit = 12;
  let request = 0;
  async function show(offset = 0) {
    const current = ++request;
    list.textContent = "正在读取相关笔记…";
    try {
      const response = await api(`/api/wiki/pages/${page.id}/research-notes?offset=${offset}&limit=${limit}`);
      if (request !== current || !panel.isConnected) return;
      if (response.stable_id !== page.stable_id) throw new Error("知识页已变更，请刷新后重试。");
      summary.textContent = "相关研究笔记 · " + response.total;
      if (!response.total) {
        list.textContent = "暂无关联笔记。可在研究笔记编辑器中关联此页。";
        return;
      }
      if (offset >= response.total) return show(0);
      list.innerHTML = response.items.map(note =>
        `<button class="research-note-entry" type="button" data-open-note="${escapeHTML(note.id)}"><strong>${escapeHTML(note.title)}</strong><small>${page.type === "paper" && note.source_ids?.includes(page.stable_id.slice(6)) ? "引用本文原文" : "已关联知识页"} · ${note.origin === "ai" ? "AI 草稿" : "人工笔记"} · ${escapeHTML(formatDate(note.updated_at))}</small></button>`
      ).join("") + (offset > 0 ? `<button class="secondary" type="button" data-offset="${offset-limit}">上一页</button>` : "") +
        (offset + limit < response.total ? `<button class="secondary" type="button" data-offset="${offset+limit}">下一页</button>` : "");
    } catch (error) {
      if (request === current && panel.isConnected) {
        summary.textContent = "相关研究笔记";
        list.innerHTML = `<p>${escapeHTML(error.message)}</p><button class="secondary" type="button" data-offset="0">重新读取</button>`;
      }
    }
  }
  list.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (button?.dataset.openNote) window.ResearchNotes.openExisting(button.dataset.openNote);
    else if (button?.dataset.offset !== undefined) show(Number(button.dataset.offset));
  });
  panel.addEventListener("toggle", () => { if (panel.open) show(); });
  panel.addEventListener("refresh-notes", () => { if (panel.open) show(); });
}

async function openWikiPage(button, expectedKey, evidence, navigation = "refresh") {
  const request = ++state.wiki.detailRequest;
  state.wiki.paperViewer?.destroy();
  state.wiki.paperViewer = null;
  state.wiki.selectedId = String(button.dataset.pageId);
  $$(".wiki-item").forEach((node) => node.classList.toggle("active", node === button));
  const root = $("#wiki-detail");
  root.innerHTML = `<div class="empty-state">正在读取…</div>`;
  try {
    const page = await api(`/api/wiki/pages/${button.dataset.pageId}`);
    if (request !== state.wiki.detailRequest) return;
    if (expectedKey && expectedKey !== page.stable_id) {
      root.textContent = "关联的知识页已变更，请刷新后重试。";
      return;
    }
    if (!expectedKey && page.stable_id && typeof location !== "undefined") {
      const hash = "#wiki/" + encodeURIComponent(page.stable_id);
      if (navigation === "push" || navigation === "replace") {
        writeViewRoute(hash, {replace: navigation === "replace"});
      } else if (navigation === "automatic" && location.hash.startsWith("#wiki/")
          && location.hash.split("?")[0] !== hash) {
        // A filter may select another page. This is not a new navigation action.
        writeViewRoute("#wiki", {replace: true});
      }
    }
    const sourceCards = (page.sources || []).map((source, index) => { const citationIndex = Number(source.citation_index || index + 1); return `<article class="citation-card wiki-source-card" id="wiki-source-${citationIndex}" tabindex="-1"><span class="citation-number">${citationIndex}</span>${evidenceMarkup(source)}</article>`; }).join("");
    const relatedCards = (page.related || []).map((item) => `<button class="source-card" type="button" data-related-page="${item.id}" data-related-title="${escapeHTML(item.title)}"><strong>${escapeHTML(item.title)}</strong><br>${escapeHTML(item.type)} · score ${Number(item.score || 0).toFixed(1)}</button>`).join("");
    const backlinks = (page.backlinks || []).map((item) => `<button class="inline-link" data-related-page="${item.id}" data-related-title="${escapeHTML(item.title)}">↶ ${escapeHTML(item.title)}</button>`).join("");
    const displayTitle = page.display_title || page.title;
    const sourceCount = page.source_count || wikiSourceCount(page.sources || []);
    const forceRefine = page.refinement_status === "current";
    const synthesisName = page.type === "topic" && state.modelConfigured && sourceCount >= 2 ? "跨论文综述" : "知识综合";
    const refineLabel = forceRefine ? `重新生成${synthesisName}（调用模型）` : `生成${synthesisName}`;
    const nativeTitle = displayTitle !== page.title ? `<p class="wiki-original-title">原始名称：${escapeHTML(page.title)}</p>` : "";
    const paper = page.type === "paper" && /^[0-9a-f]{64}$/.test(String(page.experiment_source_id || ""));
    const header = `
      <header class="wiki-reading-header">
        <div class="wiki-header-top">
          <button class="secondary" id="wiki-back" type="button" aria-label="返回上一页">← 返回</button>
          <p class="eyebrow">${escapeHTML(wikiTypeLabels[page.type] || page.type)} · ${sourceCount} 篇来源${Number.isInteger(page.supported_claim_count) ? " · " + page.supported_claim_count + " 条已核验论断" : ""}</p>
        </div>
        <h2>${escapeHTML(displayTitle)}</h2>
        ${nativeTitle}
        ${page.refined_items ? '<p class="wiki-original-title">文献综合解读 · 引用编号可定位到原文</p>' : ""}
        ${page.refinement_status === "outdated" ? '<p class="wiki-original-title">来源或综合配置已变化，可重新生成本页综合。</p>' : ""}
        ${paper ? paperModeSwitch() : ""}
        <div class="wiki-reading-actions">
        <button class="secondary" id="wiki-to-graph" type="button">在图谱中定位 ↗</button>
        ${sourceCount ? `<button class="secondary" id="wiki-to-ask" type="button">${paper ? "针对本篇论文提问" : "用本页来源论文提问"}</button>` : ''}
        ${paper ? '<button class="secondary" id="wiki-paper-note" type="button">＋ 写本篇研究笔记</button>' : ""}
        <details class="wiki-more-actions"><summary>更多操作</summary><div>
        ${paper ? '<button class="secondary" id="wiki-paper-document" type="button">资料详情</button>' : ""}
        ${["paper","method","dataset","topic"].includes(page.type) && state.modelConfigured ? '<button type="button" class="secondary" id="wiki-refine">' + refineLabel + '</button>' : ""}
        ${["method","dataset","topic"].includes(page.type) ? '<button type="button" class="secondary" id="wiki-knowledge-preview">预览知识更新</button><button type="button" class="secondary" id="wiki-history-open">知识版本历史</button>' : ""}
        </div></details></div>
      </header>`;
    const notes = page.stable_id ? `<details class="wiki-supplement" id="wiki-related-notes"${paper ? " open" : ""}><summary>相关研究笔记</summary><div aria-live="polite"></div></details>` : "";
    const trailer = `
      <details class="wiki-supplement">
        <summary>查看来源、原文定位与证据片段（${(page.sources || []).length}）</summary>
        <div class="evidence-strip">${sourceCards || '<p class="muted">尚无可回查来源，请先审核。</p>'}</div>
      </details>
      <details class="wiki-supplement">
        <summary>引用它的页面与相关知识</summary>
        <div class="backlink-list">${backlinks || '<p class="muted">暂无反向链接。</p>'}</div>
        ${relatedCards ? `<div class="source-list">${relatedCards}</div>` : ""}
      </details>
      <details class="wiki-supplement"><summary>高级信息：路径与 Markdown</summary>
        <p class="wiki-location">${escapeHTML(page.path)}</p>
        <pre class="markdown">${escapeHTML(page.content)}</pre>
      </details>`;
    const readingPage = wikiReadingPage(page);
    setPaperShell(paper && state.wiki.paperMode === "compare");
    root.innerHTML = paper ? paperReaderMarkup(readingPage, header, notes, trailer) : `${header}
      <section id="wiki-knowledge-review" hidden aria-live="polite"></section>
      <section id="wiki-history-panel" hidden aria-live="polite"></section>
      <div id="wiki-experiments"></div>
      ${notes}
      <article class="wiki-reading-body">${renderWikiReading(readingPage.content, page.type, page.extraction_granularity, page.wiki_citation_indices)}</article>
      ${trailer}`;
    if (page.type === "paper") window.ResearchExperiments?.documentPanel($("#wiki-experiments"), page.experiment_source_id);
    const notesPanel = $("#wiki-related-notes", root);
    if (notesPanel) bindRelatedNotes(notesPanel, page);
    if (paper) {
      const panel = readingReviewPanel();
      root.append(panel);
      mountReadingReviews(panel, page.experiment_source_id);
    }
    bindWikiLinks(root);
    $("#wiki-back", root)?.addEventListener("click", returnFromWiki);
    $("#wiki-to-ask", root)?.addEventListener("click", () => {
      if (state.askController) return toast("请先等待当前问答完成");
      askFromKnowledge(page);
    });
    $("#wiki-to-graph", root)?.addEventListener("click", () => showView("graph", "page:" + page.id));
    $("#wiki-knowledge-preview", root)?.addEventListener("click", async (event) => {
      const control = event.currentTarget, panel = $("#wiki-knowledge-review", root);
      control.disabled = true;
      try {
        const path = "/api/wiki/pages/" + encodeURIComponent(page.id) + "/knowledge";
        const plan = await api(path + "/preview");
        const labels = {ADD:"新增",EXTEND:"补充或调整",MERGE:"合并来源",CONFLICT:"待辨析差异",IMPROVEMENT:"方法改进",CONDITION:"实验条件差异",UNCHANGED:"已确认"};
        const entries = plan.operations.filter(entry => entry.operation !== "UNCHANGED");
        const names = new Map(plan.operations.map(entry => [entry.point.knowledge_id, entry.point.statement]));
        const rows = entries.map(({operation,point,related_ids}) => {
          const evidence = point.evidence_refs.map(ref => {
            const url = "/api/documents/" + encodeURIComponent(ref.source_id) + "/file?inline=true#page=" + Number(ref.page_number);
            const span = new URLSearchParams({page: ref.page_number, start: ref.char_start, end: ref.char_end,
              parser_id: ref.parser_id, parser_version: ref.parser_version});
            const fragment = "/api/documents/" + encodeURIComponent(ref.source_id) + "/evidence?" + span.toString();
            return '<li><a href="' + url + '" target="_blank" rel="noopener">' + escapeHTML(ref.source_title) + " · 第 " +
              Number(ref.page_number) + ' 页</a> · <a href="'+escapeHTML(fragment)+'" target="_blank" rel="noopener">核对片段</a><br>' +
              escapeHTML(ref.quote) + "</li>";
          }).join("");
          const related = related_ids.map(id => names.get(id)).filter(Boolean).map(t => '<p>' + escapeHTML(t) + '</p>').join("");
          const conditions = Object.entries(point.conditions || {}).map(([k,v]) => escapeHTML(k+" · "+v.join("、"))).join(" / ");
          return '<details class="wiki-supplement"><summary>' + escapeHTML(labels[operation]+" · "+point.category) + '</summary><p>' +
            escapeHTML(point.statement) + '</p>' + (conditions ? '<p>'+conditions+'</p>' : "") + related + '<ul>'+evidence+'</ul></details>';
        }).join("");
        const changes = [["added","新增来源"],["removed","移除来源"]].filter(([key]) => plan.source_changes[key].length)
          .map(([key,label]) => '<p>'+label+' · '+plan.source_changes[key].map(id=>escapeHTML(plan.source_titles[id]||id)).join("、")+'</p>').join("");
        panel.hidden = false;
        panel.innerHTML = '<h3>知识更新预览</h3><p>' + entries.length + ' 项新增或变化，' + plan.withdrawn_ids.length +
          ' 项失去依据。新增 ' + plan.source_changes.added.length + ' 篇来源，移除 ' + plan.source_changes.removed.length +
          ' 篇来源。</p>' + changes + rows + (plan.changed ? '<button class="primary" type="button">确认本次更新</button>' : '<p>此页已经是最新版本。</p>');
        $("button", panel)?.addEventListener("click", async (event) => {
          const apply = event.currentTarget; apply.disabled = true;
          try {
            await api(path + "/confirm", {method:"POST", headers:{"Content-Type":"application/json"},
              body:JSON.stringify({preview_token:plan.preview_token,confirm:true})});
            toast("知识点、来源和索引已更新");
            if (panel.isConnected) await openWikiPage(button);
          } catch (err) { toast(err.message); apply.disabled = false; }
        });
      } catch (err) { toast(err.message); }
      finally { control.disabled = false; }
    });
    window.WikiHistory?.bind(root, page, () => request === state.wiki.detailRequest, () => openWikiPage(button, page.stable_id));
    $("#wiki-refine", root)?.addEventListener("click", async event => {
      const buttonRef = event.currentTarget;
      buttonRef.disabled = true;
      buttonRef.textContent = "正在综合并核对原文…";
      try {
        const result = await api(`/api/wiki/pages/${encodeURIComponent(page.id)}/refine`, {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({force_refresh: forceRefine})});
        toast(`${result.status === "cached" ? "已复用综合" : "已更新综合"} · ${result.items} 项已核对`);
        if (request === state.wiki.detailRequest) await openWikiPage(button);
      } catch (err) { toast(err.message); }
      finally { buttonRef.disabled = false; buttonRef.textContent = refineLabel; }
    });
    const reader = paper ? bindPaperReader(root, page, request, evidence) : null;
    $$('[data-wiki-citation]', root).forEach((citation) => citation.addEventListener("click", () => {
      if (reader?.comparing()) return reader.focus(Number(citation.dataset.wikiCitation));
      const card = $(`#wiki-source-${citation.dataset.wikiCitation}`, root);
      if (!card) return toast("该编号没有对应的来源证据");
      const panel = card.closest("details");
      if (panel) panel.open = true;
      $$(".wiki-source-card", root).forEach((item) => item.classList.remove("highlight"));
      card.classList.add("highlight");
      card.scrollIntoView({behavior:"smooth", block:"center"});
      card.focus({preventScroll:true});
    }));
  } catch (error) {
    if (request === state.wiki.detailRequest) root.innerHTML = `<div class="empty-state">读取失败：${escapeHTML(error.message)}</div>`;
  }
}

function wikiReadingPage(page) {
  // Only the compiler-owned prefix may issue citations. Notes may contain
  // pasted Markdown copied from the generated page.
  return {...page, content: String(page.content || "").replace(/(?:<!-- user-notes:start -->|\n## 我的笔记)[\s\S]*$/,
    notes => notes.replaceAll("](#rw-evidence)", "]"))};
}

function paperModeSwitch() {
  const mode = state.wiki.paperMode === "compare" ? "compare" : "knowledge";
  return `<div class="paper-mode-switch" role="group" aria-label="阅读模式">${[["knowledge", "知识阅读"], ["compare", "原文对照"]]
    .map(([key, label]) => `<button type="button" data-paper-mode="${key}" aria-pressed="${key === mode}">${label}</button>`).join("")}</div>`;
}

// Original-text mode folds the app navigation and the Wiki directory away.
function setPaperShell(compare) {
  $(".shell")?.classList.toggle("reader-focus", Boolean(compare));
  $("#view-wiki")?.classList.toggle("paper-compare", Boolean(compare));
}

function paperReaderMarkup(page, header, notes, trailer) {
  const tabs = renderPaperTabs(page.content, page.extraction_granularity, page.wiki_citation_indices);
  const current = paperTabs.some(([key]) => key === state.wiki.paperTab) ? state.wiki.paperTab : "overview";
  const empty = '<p class="muted paper-tab-empty">本篇 Wiki 暂无这一栏的内容。</p>';
  const panel = (key, body) => `<section class="paper-tab-panel" id="paper-tab-${key}" role="tabpanel" aria-labelledby="paper-tab-button-${key}"${key === current ? "" : " hidden"}>${body}</section>`;
  return `<div class="paper-reader" data-mode="${state.wiki.paperMode === "compare" ? "compare" : "knowledge"}">
    <section class="paper-original" aria-label="论文原文">
      <div class="paper-original-bar">
        <strong class="paper-page-indicator" aria-live="polite">原文</strong>
        <div class="paper-original-tools">
          <button type="button" class="secondary" data-pdf-step="-1" aria-label="上一页">‹</button>
          <button type="button" class="secondary" data-pdf-step="1" aria-label="下一页">›</button>
          <button type="button" class="secondary" data-pdf-zoom="-1" aria-label="缩小">−</button>
          <button type="button" class="secondary" data-pdf-zoom="1" aria-label="放大">＋</button>
          <button type="button" class="secondary" data-reader-marks>本页标注</button>
          <button type="button" class="secondary" data-region-draw aria-pressed="false">框选图表 / 公式</button>
          <a class="secondary paper-original-open" target="_blank" rel="noopener" hidden>新窗口打开 ↗</a>
        </div>
      </div>
      <div class="paper-local-reading paper-selection-float" hidden></div>
      <div class="paper-local-reading paper-region-reading" hidden></div>
      <div class="paper-evidence-focus" aria-live="polite" hidden></div>
      <div class="paper-pdf-pages"><div class="empty-state">正在核对论文原件…</div></div>
    </section>
    <div class="paper-knowledge">
      <div class="paper-selection-dock" hidden></div>
      ${header}
      <div class="paper-state" aria-live="polite"></div>
      <section id="wiki-knowledge-review" hidden aria-live="polite"></section>
      <div class="paper-tabs" role="tablist" aria-label="论文解读栏目">${paperTabs.map(([key, label]) =>
        `<button type="button" role="tab" id="paper-tab-button-${key}" data-paper-tab="${key}" aria-controls="paper-tab-${key}" aria-selected="${key === current}">${label}</button>`).join("")}</div>
      <article class="wiki-reading-body paper-tab-body">
        ${panel("overview", tabs.overview || empty)}
        ${panel("method", tabs.method || empty)}
        ${panel("experiment", (tabs.experiment || empty) + '<div id="wiki-experiments"></div>')}
        ${panel("limitation", tabs.limitation || empty)}
        ${panel("notes", `<p class="muted paper-note-rule">研究笔记保存在本机，不进入正式知识区。文献事实笔记只有在方法、数据集或主题页逐条确认后，才会写入 Wiki。</p>${notes}${tabs.notes}`)}
      </article>
      ${trailer}
    </div>
  </div>`;
}

function codePointOffset(text, units) { return Array.from(String(text).slice(0, units)).length; }

function bindPaperReader(root, page, request, initialEvidence) {
  const sid = String(page.experiment_source_id);
  const reader = $(".paper-reader", root), original = $(".paper-original", root);
  const pages = $(".paper-pdf-pages", root), focusBox = $(".paper-evidence-focus", root);
  const indicator = $(".paper-page-indicator", root), openLink = $(".paper-original-open", root);
  const title = page.display_title || page.title;
  const pageRef = {stable_id: page.stable_id, type: "paper", title: page.title, display_title: title};
  let reading = null, viewer = null, local = null, region = null, focusRequest = 0, readingReady;
  const live = () => request === state.wiki.detailRequest && root.contains(reader);
  const comparing = () => reader.dataset.mode === "compare";
  const pdfReady = () => reading?.original === "verified" && reading.file_type === "pdf";

  function showState() {
    const notices = [];
    if (reading.original !== "verified") notices.push(`<div class="notice paper-notice-error">原文已失效：${reading.original === "changed" ? "文件内容与登记的哈希不一致" : "原始文件缺失"}。原文对照不显示 PDF，也不跳转页码；引用片段只是编译时保存的摘录，不能当作已核对的原文。</div>`);
    else if (reading.file_type !== "pdf") notices.push(`<div class="notice">这份资料是 ${escapeHTML(reading.file_type.toUpperCase() || "非 PDF")} 文件。原文对照显示经过核对的原文片段，不提供分页阅读。</div>`);
    if (!reading.deep_read) notices.push(`<div class="notice paper-notice-basic">本篇只完成了快速导入，方法原理、实验分析和研究局限需要深度解读后才会生成。${["PENDING", "RUNNING"].includes(reading.job_status) ? "深度解读正在队列中。" : '<button type="button" class="secondary" data-paper-extract>前往深度解读</button>'}</div>`);
    $(".paper-state", root).innerHTML = notices.join("");
    $(".paper-state [data-paper-extract]", root)?.addEventListener("click", () => openDocument(sid));
    if (!reading.deep_read) ["method", "experiment", "limitation"].forEach(key => {
      const hint = $(`#paper-tab-${key} .paper-tab-empty`, root);
      if (hint) hint.textContent = "尚未深度解读，这一栏需要深度解读后生成。";
    });
    if (pdfReady()) { openLink.href = reading.file_url; openLink.hidden = false; }
    else {
      $$("[data-pdf-step], [data-pdf-zoom]", original).forEach(button => { button.disabled = true; });
      const download = reading.original === "verified" ? `<a href="/api/documents/${encodeURIComponent(sid)}/file" target="_blank" rel="noopener">下载原件 ↗</a>` : "";
      pages.innerHTML = `<div class="empty-state">${reading.original === "verified" ? "非 PDF 资料：点击正文中的引用编号，可在上方查看核对后的原文片段。" : "原文已失效，无法显示原件。"} ${download}</div>`;
    }
  }

  function startViewer() {
    if (viewer || !pdfReady() || !comparing()) return;
    if (!window.PaperReader) { pages.innerHTML = '<div class="empty-state">PDF 阅读器未加载。</div>'; return; }
    local = window.ReadingSelection.bind(original, sid, pageRef, title, $(".paper-selection-dock", root));
    region = window.ReadingRegion.bind(original, sid, () => viewer, () => local.close());
    viewer = window.PaperReader.mount(pages, reading.file_url, {
      initialPage: reading.library?.last_page || 1,
      onPage: (number, total) => { indicator.textContent = `原文 · 第 ${number} / ${total} 页`; local.progress(number,total); region.page(number); },
      onSelect: value => { region.close(); local.pick(value); },
      onDestroy: () => { local.destroy(); region.destroy(); },

    });
    state.wiki.paperViewer = viewer;
  }

  function setMode(mode) {
    state.wiki.paperMode = mode;
    if (typeof location !== "undefined" && location.hash.startsWith("#wiki")) {
      writeViewRoute(location.hash, {replace: true});
    }
    reader.dataset.mode = mode;
    if (mode !== "compare") { ++focusRequest; viewer?.clearHighlight(); local?.close(); region?.close(); }
    $$("[data-paper-mode]", root).forEach(button => button.setAttribute("aria-pressed", String(button.dataset.paperMode === mode)));
    setPaperShell(mode === "compare");
    if (mode === "compare") startViewer();
  }

  function showFocus(html) {
    focusBox.hidden = false;
    focusBox.innerHTML = `<button type="button" class="text-button paper-focus-close" aria-label="收起原文片段">收起</button>${html}`;
    $(".paper-focus-close", focusBox).addEventListener("click", () => { ++focusRequest; focusBox.hidden = true; viewer?.clearHighlight(); });
  }

  async function focus(index, externalSource) {
    const source = externalSource || (page.sources || []).find(item => Number(item.citation_index) === index);
    if (!source) return toast("该编号没有对应的来源证据");
    const ticket = ++focusRequest;
    viewer?.clearHighlight();
    const heading = `<p class="paper-focus-meta">${index ? `<span class="citation-number">${index}</span>` : ""}${source.page_number ? `第 ${escapeHTML(source.page_number)} 页` : "来源级引用"}</p>`;
    await readingReady;
    if (ticket !== focusRequest || !live() || !comparing()) return;
    if (source.source_id !== sid) {
      return showFocus(heading + `<p>这条引用来自另一篇论文。</p>${evidenceMarkup(source)}`);
    }
    if (source.table_id && String(source.evidence_url || "").startsWith("/api/documents/")) {
      if (!pdfReady()) return showFocus(heading + '<p class="badge warning">原文未通过核对，不显示原表区域。</p>');
      showFocus(heading + `<p class="muted">原文表格单元格（按表格坐标裁切）</p><img class="paper-table-region" alt="原文表格区域" src="${escapeHTML(source.evidence_url)}">`);
      if (source.page_number) viewer?.goTo(Number(source.page_number));
      return;
    }
    const url = String(source.evidence_url || "");
    if (!url.startsWith("/api/documents/") || !source.page_number) {
      return showFocus(heading + `<p class="badge warning">这条引用没有精确的原文位置，只能阅读编译时保存的摘录。</p><blockquote>${escapeHTML(source.evidence_text || source.quote || "")}</blockquote>`);
    }
    showFocus(heading + '<p class="muted">正在核对原件…</p>');
    try {
      const evidence = await api(url + (url.includes("?") ? "&" : "?") + "highlight=true");
      if (ticket !== focusRequest || !live()) return;
      if (!evidence.source_hash_verified || evidence.source_id !== sid) throw new Error("来源身份未通过核对");
      if (externalSource && ["page_number", "char_start", "char_end"].some(key => evidence[key] !== externalSource[key])) {
        throw new Error("返回的原文范围与链接位置不一致");
      }
      showFocus(`${heading.replace("</p>", ` · 字符 ${Number(evidence.char_start)}–${Number(evidence.char_end)} · <span class="badge ok">已核对原件</span></p>`)}
        <blockquote class="paper-focus-text"></blockquote>
        <div class="evidence-actions"><button type="button" class="secondary" data-paper-excerpt>摘入研究笔记</button><small>可先在片段中选中一部分文字。</small></div>`);
      const text = $(".paper-focus-text", focusBox);
      text.textContent = evidence.text;
      if (externalSource) focusBox.scrollIntoView({block:"nearest"});
      $("[data-paper-excerpt]", focusBox).addEventListener("click", () => excerpt(index || 1, evidence, text));
      if (evidence.pagination === "physical") {
        const location = evidence.highlight || {};
        const label = {text:"已精确定位文字",block:"已定位版面块（非逐字）",page:"仅能可靠定位页码"}[location.granularity] || "仅定位页码";
        const hint = document.createElement("small");
        hint.className = "paper-highlight-label";
        hint.textContent = label;
        $(".evidence-actions", focusBox)?.append(hint);
        if (pdfReady()) {
          const pdf = document.createElement("a");
          pdf.href = reading.file_url.split("#")[0] + "#page=" + evidence.page_number;
          pdf.target = "_blank"; pdf.rel = "noopener";
          pdf.textContent = "打开 PDF 第 " + evidence.page_number + " 页 ↗";
          $(".evidence-actions", focusBox)?.append(pdf);
        }
        viewer?.highlight(Number(evidence.page_number), location.rects, location.granularity);
      }
    } catch (error) {
      if (ticket !== focusRequest || !live()) return;
      const cached = source.evidence_text || source.quote;
      showFocus(heading + `<p class="badge warning">原文核对未通过：${escapeHTML(error.message)}</p>` +
        (cached ? `<p class="muted">编译时保存的摘录</p><blockquote>${escapeHTML(cached)}</blockquote>` : ""));
    }
  }

  function excerpt(index, evidence, node) {
    const full = String(evidence.text || "");
    let start = 0, end = full.length;
    const selection = typeof window.getSelection === "function" ? window.getSelection() : null;
    if (selection && !selection.isCollapsed && node.contains(selection.anchorNode) && node.contains(selection.focusNode)) {
      const range = selection.getRangeAt(0), prefix = range.cloneRange();
      prefix.selectNodeContents(node);
      prefix.setEnd(range.startContainer, range.startOffset);
      start = prefix.toString().length;
      end = start + range.toString().length;
    }
    while (start < end && /\s/.test(full[start])) start++;
    while (end > start && /\s/.test(full[end - 1])) end--;
    const quote = full.slice(start, end);
    if (!quote) return toast("请选择原文片段中的文字");
    const offset = Number(evidence.char_start);
    window.ResearchNotes?.compose({
      origin: "human", note_kind: "literature_fact",
      title: `${title} · 第 ${evidence.page_number} 页摘录`.slice(0, 200),
      content: `${quote} [${index}]`,
      wiki_pages: [pageRef],
      citations: [{citation_index: index, title, provenance: [{
        source_id: sid, page_number: Number(evidence.page_number),
        char_start: offset + codePointOffset(full, start), char_end: offset + codePointOffset(full, end),
        parser_id: evidence.parser_id || "", parser_version: evidence.parser_version || "", evidence_text: quote,
      }]}],
    });
  }

  $$("[data-paper-mode]", root).forEach(button => button.addEventListener("click", () => setMode(button.dataset.paperMode)));
  $$("[data-paper-tab]", root).forEach(button => button.addEventListener("click", () => {
    state.wiki.paperTab = button.dataset.paperTab;
    $$("[data-paper-tab]", root).forEach(tab => tab.setAttribute("aria-selected", String(tab === button)));
    $$(".paper-tab-panel", root).forEach(panel => { panel.hidden = panel.id !== `paper-tab-${button.dataset.paperTab}`; });
    if (button.dataset.paperTab === "notes") $("#wiki-related-notes", root)?.dispatchEvent(new Event("refresh-notes"));
  }));
  $$("[data-pdf-step]", original).forEach(button => button.addEventListener("click", () => viewer?.step(Number(button.dataset.pdfStep))));
  $$("[data-pdf-zoom]", original).forEach(button => button.addEventListener("click", () => viewer?.zoom(Number(button.dataset.pdfZoom))));
  $$(".wiki-source-card", root).forEach(card => {
    const index = Number(card.id.replace("wiki-source-", ""));
    const actions = $(".evidence-actions", card);
    if (!actions) return;
    const locate = Object.assign(document.createElement("button"), {type: "button", className: "text-button", textContent: "在原文中定位"});
    locate.addEventListener("click", () => { setMode("compare"); focus(index); });
    actions.prepend(locate);
  });
  $("#wiki-experiments", root)?.addEventListener("click", event => {
    const link = event.target.closest("a[href^='/api/documents/']");
    if (!link || !comparing() || !pdfReady()) return;
    const href = link.getAttribute("href");
    const pageMatch = href.match(/\/file\?inline=true#page=(\d+)$/);
    if (pageMatch) { event.preventDefault(); viewer?.goTo(Number(pageMatch[1])); }
    else if (href.includes("/experiments/") && href.includes("/region")) {
      event.preventDefault();
      showFocus(`<p class="muted">原文表格区域（按表格坐标裁切）</p><img class="paper-table-region" alt="原文表格区域" src="${escapeHTML(href)}">`);
    }
  });
  $("#wiki-paper-note", root)?.addEventListener("click", () => window.ResearchNotes?.compose({origin: "human", note_kind: "interpretation", title: "", content: "", citations: [], wiki_pages: [pageRef]}));
  $("#wiki-paper-document", root)?.addEventListener("click", () => openDocument(sid));
  readingReady = api(`/api/documents/${encodeURIComponent(sid)}/reading`).then(value => {
    if (!live()) return;
    if (value.paper_page?.stable_id !== page.stable_id) throw new Error("论文身份与知识页不一致");
    reading = value;
    showState();
    startViewer();
  }).catch(error => {
    if (!live()) return;
    reading = {original: "missing", file_type: "", deep_read: true};
    $(".paper-state", root).innerHTML = `<div class="notice paper-notice-error">无法读取论文原件状态：${escapeHTML(error.message)}</div>`;
    pages.innerHTML = '<div class="empty-state">论文原件状态未知，不显示 PDF。</div>';
  });
  if (initialEvidence?.source_id === sid) void focus(null, initialEvidence);
  return {comparing, focus};
}

function openUpload() {
  const message = $("#upload-message");
  const submit = $("#upload-submit");
  const offline = $("#quality-mode").value === "basic";
  message.textContent = offline ? "快速导入将在本机建立全文索引，不调用模型。" : state.modelConfigured ? "深度解读将完整分块调用模型，支持 JSON 重试与断点恢复。" : "未配置模型密钥，请改用快速导入。";
  submit.disabled = !offline && !state.modelConfigured;
  $("#upload-dialog").showModal();
}

async function submitUpload(event) {
  event.preventDefault();
  if (!state.modelConfigured && $("#quality-mode").value !== "basic") return;
  const file = $("#file-input").files[0];
  if (!file) return;
  const button = $("#upload-submit");
  const message = $("#upload-message");
  button.disabled = true;
  message.textContent = "正在保存资料并创建处理任务…";
  const data = new FormData();
  data.append("file", file);
  data.append("quality_mode", $("#quality-mode").value);
  try {
    const value = await api("/api/documents", { method: "POST", body: data });
    $("#upload-dialog").close();
    $("#upload-form").reset();
    $("#drop-label").textContent = "拖入文件，或点击选择";
    showView("documents");
    if (value.action === "retry_required") {
      toast("该资料已有失败记录，请在详情中重试");
      await openDocument(value.document.id);
    } else if (value.action === "already_indexed") {
      toast("该资料已完成索引，没有重复处理");
    } else {
      toast(value.action === "already_processing" ? "该资料已在处理队列中" : "资料已进入处理队列");
      startPolling(value.document.id);
    }
  } catch (error) {
    message.textContent = `上传失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
}

function startPolling(id) {
  window.clearTimeout(state.pollTimer);
  let attempts = 0;
  const startedAt = Date.now();
  const poll = async () => {
    attempts += 1;
    try {
      const item = await api(`/api/documents/${encodeURIComponent(id)}`);
      if ($("#document-dialog").open && state.documentDetailId === id && $("#ingest-progress")) $("#ingest-progress").innerHTML = renderJobProgress(item.job || {});
      await Promise.all([loadDocuments(), loadOverview()]);
      const jobStatus = item.job?.status || "";
      if (jobStatus === "FAILED") { toast(item.status === "INDEXED" ? "深度分析失败；已有 Wiki 已保留" : "资料处理失败，请查看详情"); return; }
      if (jobStatus === "SUCCEEDED" || (!jobStatus && ["INDEXED", "FAILED"].includes(item.status))) {
        toast(item.status === "INDEXED" ? "资料处理完成" : "资料处理失败，请查看详情");
        return;
      }
    } catch (_) { /* A later poll may recover from a transient local error. */ }
    if (Date.now() - startedAt >= 15 * 60 * 1000) {
      toast("处理仍未结束，列表保留当前状态；可稍后手动查看");
      return;
    }
    const delay = attempts < 24 ? 2500 : 5000;
    state.pollTimer = window.setTimeout(poll, delay);
  };
  state.pollTimer = window.setTimeout(poll, 1000);
}

async function loadCompilation() {
  try {
    const [value, jobs] = await Promise.all([api("/api/compilation"), api("/api/jobs?limit=20")]);
    const inventory = value.inventory || {};
    const manifest = value.manifest || {};
    state.compilationBusy = Boolean(value.busy);
    $("#compile-build").disabled = state.compilationBusy;
    $("#compilation-metrics").innerHTML = [renderMetric("SOURCE", inventory.source_count ?? 0, "不可变原始资料"), renderMetric("READY", inventory.ready_sources ?? 0, "可参与编译"), renderMetric("PAGE", inventory.page_count ?? 0, "计划主题页"), renderMetric("CHANGE", (inventory.changes?.created?.length || 0) + (inventory.changes?.updated?.length || 0), "待创建或更新")].join("");
    const diagnostics = inventory.diagnostics || [];
    $("#compilation-progress").innerHTML = `<span class="badge ${value.busy ? "processing" : inventory.status === "blocked" ? "error" : "ok"}">${value.busy ? "正在处理" : inventory.status === "blocked" ? "需要处理问题" : "可编译"}</span><span>${value.busy ? "资料流水线或知识编译正在执行，请稍后刷新。" : `${inventory.ready_sources ?? 0} 份资料已具备抽取结果，${inventory.skipped_sources ?? 0} 份暂不参与。`}</span>${diagnostics.length ? `<details><summary>${diagnostics.length} 条诊断</summary>${diagnostics.map((item) => `<p class="diagnostic ${escapeHTML(item.severity)}">${escapeHTML(item.message)}</p>`).join("")}</details>` : ""}`;
    const changes = inventory.changes || {};
    const changeLabels = { created: "新建", updated: "更新", unchanged: "未变化", preserved: "保留手工内容", stale: "历史产物" };
    const pages = manifest.pages || [];
    $("#manifest-label").textContent = pages.length ? `${pages.length} 项已编译` : "尚无已提交清单";
    $("#compilation-manifest").innerHTML = `<div class="change-summary">${Object.entries(changeLabels).map(([key, label]) => `<span>${label} <strong>${changes[key]?.length || 0}</strong></span>`).join("")}</div><div class="manifest-list">${(inventory.sources || []).map((item) => `<div class="manifest-item"><span class="badge ${item.ready ? "ok" : "warning"}">${item.ready ? "就绪" : "跳过"}</span><div><strong>${escapeHTML(item.title)}</strong><small>${escapeHTML(item.reason || `${item.evidence_pages ?? 0} 个证据页面`)} · ${escapeHTML(item.raw_path || "")}</small></div></div>`).join("") || '<div class="empty-state">先在资料中心导入论文。</div>'}</div>${pages.length ? `<details class="raw-details"><summary>查看已提交页面清单（${pages.length}）</summary><div class="manifest-list">${pages.map((page) => `<div class="manifest-item"><div><strong>${escapeHTML(page.title || page.path)}</strong><small>${escapeHTML(page.type)} · ${escapeHTML(page.path)}</small></div></div>`).join("")}</div></details>` : ""}`;
    const queue = jobs.items || [];
    $("#compilation-jobs").innerHTML = queue.map((job) => `<div class="queue-item"><div><span class="badge ${job.status === "SUCCEEDED" ? "ok" : job.status === "FAILED" ? "error" : "processing"}">${escapeHTML(job.status)}</span><small>${escapeHTML(job.stage || "等待处理")}</small></div><code>${escapeHTML((job.source_id || "").slice(0, 16))}</code>${job.last_error || job.error_message ? `<details><summary>失败日志</summary><pre class="failure-log">${escapeHTML(job.last_error || job.error_message)}</pre></details>` : ""}</div>`).join("") || '<div class="empty-state">当前没有导入任务。</div>';
    $("#compilation-history").innerHTML = (value.history || []).map((run) => `<div class="build-record"><span class="badge ${run.status === "succeeded" ? "ok" : "error"}">${run.status === "succeeded" ? "已完成" : "失败"}</span><div><strong>${escapeHTML(run.page_count ?? run.pages ?? "—")} 页 · ${run.raw_unchanged === true ? "原件哈希未改变" : "查看诊断"}</strong><small>${escapeHTML(formatDate(run.finished_at || run.started_at))} · ${escapeHTML(String(run.content_digest || run.input_digest || "").slice(0, 16))}</small>${run.error ? `<p>${escapeHTML(run.error)}</p>` : ""}</div></div>`).join("") || '<div class="empty-state">尚无正式编译记录。点击“重建知识层”生成可回放产物。</div>';
  } catch (error) {
    $("#compilation-progress").innerHTML = `<div class="error-state">读取编译状态失败：${escapeHTML(error.message)}</div>`;
  }
}

async function buildKnowledge() {
  const button = $("#compile-build");
  button.disabled = true;
  button.textContent = "正在编译…";
  $("#compilation-progress").innerHTML = '<span class="badge processing">编译进行中</span><span>检查来源 → 编译主题页 → 更新证据索引与图谱 → 保存清单和日志</span>';
  try {
    const value = await api("/api/compilation/build", { method: "POST" });
    if (value.status === "failed") throw new Error(value.error || "编译失败，请检查诊断记录");
    toast("知识层已完成重建");
    await Promise.all([loadCompilation(), loadOverview()]);
  } catch (error) {
    $("#compilation-progress").innerHTML = `<div class="error-state">编译失败：${escapeHTML(error.message)}</div>`;
  } finally { button.disabled = false; button.textContent = "重建知识层"; }
}

async function loadReviews() {
  loadClaims();
  const root = $("#review-list");
  root.innerHTML = `<div class="empty-state">正在读取…</div>`;
  try {
    const value = await api("/api/reviews?status=OPEN&limit=500");
    $("#review-count").textContent = `${value.total} 条`;
    root.innerHTML = value.items.map((item) => `
      <article class="review-item">
        <div>
          <div class="review-meta"><span class="badge ${item.severity === "error" ? "error" : "warning"}">${escapeHTML(item.severity)}</span><code>${escapeHTML(item.kind)}</code></div>
          <strong>${escapeHTML(item.message)}</strong>
          <small>${escapeHTML(item.source_id ? `来源 ${item.source_id.slice(0, 12)}` : item.page_path || "全局")}</small>
        </div>
        <button class="row-action" data-resolve-review="${item.id}">标为已处理</button>
      </article>`).join("") || `<div class="empty-state">当前没有待审核问题。</div>`;
    $$('[data-resolve-review]', root).forEach((button) => button.addEventListener("click", async () => {
      try {
        await api(`/api/reviews/${button.dataset.resolveReview}/resolve`, { method: "POST" });
        toast("审核项已处理");
        await Promise.all([loadReviews(), loadOverview()]);
      } catch (error) { toast(error.message); }
    }));
  } catch (error) {
    root.innerHTML = `<div class="empty-state">Review 加载失败：${escapeHTML(error.message)}</div>`;
  }
}

const claimStatusLabels = { supported: "原文支持", contradicted: "原文矛盾", insufficient: "证据不足", pending_review: "待语义审核" };
async function loadClaims() {
  const root = $("#claim-list");
  root.innerHTML = '<div class="empty-state">正在读取事实与原文定位…</div>';
  try {
    const value = await api(`/api/claims?limit=200&status=${encodeURIComponent($("#claim-status").value)}`);
    $("#claim-summary").textContent = Object.entries(claimStatusLabels).map(([key, label]) => `${label} ${value.summary[key] || 0}`).join(" · ");
    root.innerHTML = value.items.map((item) => `<details class="claim-card"><summary><span class="badge ${item.verification.status === "supported" ? "ok" : "warning"}">${escapeHTML(claimStatusLabels[item.verification.status])}</span> ${escapeHTML(item.statement)}</summary><div class="claim-body"><strong>${escapeHTML(item.source_title)}</strong><small>${escapeHTML(item.claim_id)} · ${escapeHTML(item.verification.method)}</small><p>${escapeHTML(item.verification.reason || "")}</p><div class="notice">关联对象：${(item.entities || []).map((entity) => escapeHTML(`${entity.type}: ${entity.name}`)).join("；")}</div>${evidenceMarkup({ ...item.evidence, evidence_text: item.evidence.quote, file_url: item.file_url, original_name: item.source_title, confidence: item.evidence.located ? "located_quote" : "source_excerpt_fallback" })}<div class="case-sources">${(item.wiki_pages || []).map((page) => `<button class="inline-link" data-wiki-title="${escapeHTML(page.title)}">${escapeHTML(page.title)} →</button>`).join("") || '<small>尚未编入 Wiki</small>'}</div><label>事实陈述<textarea data-claim-statement rows="3">${escapeHTML(item.statement)}</textarea></label><label>原文引文<textarea data-claim-quote rows="4">${escapeHTML(item.evidence.quote || "")}</textarea></label><label>审核结论<select data-claim-decision>${Object.entries(claimStatusLabels).map(([status, label]) => `<option value="${status}" ${status === item.verification.status ? "selected" : ""}>${label}</option>`).join("")}</select></label><label>审核理由<input data-claim-reason maxlength="2000" placeholder="说明该引文如何支持或不支持此陈述" /></label><button class="secondary" data-review-claim="${escapeHTML(item.claim_id)}" data-source="${escapeHTML(item.source_id)}">保存审核并重编译</button></div></details>`).join("") || '<div class="empty-state">没有此状态的论断；可离线导入资料后按需深度抽取。</div>';
    if (value.truncated) root.insertAdjacentHTML("beforeend", '<p class="notice">仅显示前 200 条；请按状态筛选。</p>');
    bindWikiLinks(root);
    $$('[data-review-claim]', root).forEach((button) => button.addEventListener("click", async () => {
      const card = button.closest(".claim-card");
      const reason = $("[data-claim-reason]", card).value.trim();
      if (!reason) return toast("请输入审核理由");
      button.disabled = true;
      try {
        const value = await api(`/api/documents/${encodeURIComponent(button.dataset.source)}/claims/${encodeURIComponent(button.dataset.reviewClaim)}/review`, { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ status: $("[data-claim-decision]", card).value, reason, statement: $("[data-claim-statement]", card).value, quote: $("[data-claim-quote]", card).value }) });
        toast(value.reindex_error ? value.message : "事实审核已保存，知识层已重编译");
        await Promise.all([loadClaims(), loadOverview()]);
      } catch (error) { toast(error.message); } finally { button.disabled = false; }
    }));
  } catch (error) { root.innerHTML = `<div class="error-state">事实读取失败：${escapeHTML(error.message)}</div>`; }
}

const ragStageLabels = {
  query_understanding: "分析问题与论文范围", parallel_retrieval: "检索关键词与语义候选",
  evidence_validation: "核对原文与证据状态", rerank: "重排与去除重复",
  context_expansion: "补充上下文", context_assembly: "整理证据与引用",
  evidence_selection: "按研究要点筛选证据", evidence_sufficiency: "科研证据充分性诊断", evidence_flow: "核对召回、上下文与引用",
  paper_reading: "按论文结构读取原文", paper_recheck: "回查缺失的核心章节", paper_recheck_result: "核对补查结果",
  wiki_navigation: "定位相关 Wiki 页面", evidence_refinement: "筛选与问题相关的原文",
  citation_review: "核验陈述与引文",
  question_relevance: "核对原文能否回答问题", generation: "根据证据组织回答", evidence: "整理本地证据摘录",
  citation_repair: "正在修订正文引用", retrieval_strategy: "选择检索路径", evidence_needs: "检查要点覆盖",
};

function rankingMarkup(source) {
  const scores = source.ranking_details;
  if (!scores || !Number.isFinite(scores.composite)) return "";
  const signals = {weighted_lexical: "词项", fts: "BM25", vector: "语义", graph: "图谱邻居", original_text: "原文", raw_fts: "原文关键词", raw_vector: "原文语义", source_vector: "原文语义"};
  const signalText = (source.retrieval_signals || []).map(value => signals[value] || value).join("、");
  const expansions = {parent: "已补充所在段落", neighbors: "已补充邻近片段", matched_child: "按预算保留命中片段", answer_passage: "已定位到相关原句"};
  const expansion = expansions[source.expansion?.kind] || "";
  const fallback = ["unavailable_fallback", "not_configured"].includes(scores.rerank_status) ? " · 模型重排未使用，采用检索与多样性排序" : "";
  return `<details class="ranking-detail"><summary>检索依据${expansion ? ` · ${escapeHTML(expansion)}` : ""}</summary><p>${escapeHTML(signalText || "关键词检索")} · 排序得分 ${scores.composite.toFixed(3)}${escapeHTML(fallback)}</p><small>得分表示相关性，不表示结论正确的概率。事实审核状态见证据标记。</small></details>`;
}

function answerPresentation(value) {
  const repair = value.citation_repair?.status;
  if (value.reason === "retrieval_error") return {mode: "检索失败", badge: "资料库暂不可用", tone: "warning"};
  if (value.mode === "model_knowledge") return {mode: "通用学术知识", badge: "通用学术知识", tone: ""};
  if (value.mode === "augmented_answer") return {mode: "智能科研问答", badge: "科研回答已完成", tone: "ok"};
  if (value.mode === "partial_answer") return {mode: "智能科研问答", badge: "部分陈述缺少支持", tone: "warning"};
  if (value.mode === "llm") {
    const mode = [value.provider, value.model].filter(Boolean).join(" · ") || "模型回答";
    return {mode, badge: repair === "accepted" ? "回答已完成 · 引用已修订" : "回答已完成", tone: "ok"};
  }
  const repairPrefix = repair === "failed" ? "引用修订未通过 · " : "";
  const fallback = value.fallback_reason ? (value.fallback_message ||
    "本次模型回答未能通过生成或引用检查。") : "";
  if (value.mode === "local_evidence") {
    if (fallback) return {mode: "本地证据摘录", badge: repairPrefix + "已切换为证据摘录", tone: "warning", notice: fallback};
    return {mode: "本地证据摘录", badge: "离线摘录", tone: "", notice: "当前使用离线问答。可在「系统设置」配置模型后重新提问。"};
  }
  if (value.mode === "experiment_comparison") return {mode: "实验表格对照", badge: "已定位原表单元格", tone: "ok"};
  if (value.mode === "clarification") return {mode: "问题澄清", badge: "请补充问题", tone: ""};
  if (value.reason === "model_evidence_gap") return {mode: "证据不足", badge: "模型未找到作答依据", tone: "warning"};
  return {mode: "本轮未生成回答", badge: repairPrefix + "没有足够证据", tone: "warning", notice: fallback};
}

function experimentPicker(value, result) {
  if (value.reason !== "ambiguous_experiments") return;
  const details = value.experiment_comparison;
  const entries = Object.entries(details.candidates || {});
  const options = entries.map(([sid, rows]) => {
    const choices = rows.map(row => {
      const parts = [row.method_name, row.dataset, row.split, row.metric, row.value,
        ...Object.values(row.qualifiers || {}), `第 ${row.page} 页 · 行 ${row.row + 1} 列 ${row.column + 1}`];
      return `<option value="${escapeHTML(row.experiment_id)}">${parts.filter(v => v != null && v !== "").map(escapeHTML).join(" · ")}</option>`;
    }).join("");
    const overflow = details.candidate_counts?.[sid] > rows.length ? "（候选较多，可在问题中指定指标或方法）" : "";
    return `<label>${escapeHTML(rows[0]?.title || sid)}${overflow}<select required data-paper="${escapeHTML(sid)}">${rows.length === 1 ? "" : '<option value="">选择要比较的实验行</option>'}${choices}</select></label>`;
  }).join("");
  result.insertAdjacentHTML("beforeend", `<form class="ask-scope" data-experiment-picker>${options}<button class="secondary" type="submit">比较所选单元格</button></form>`);
  const form = result.querySelector("[data-experiment-picker]");
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (state.askController) return;
    const ids = Object.fromEntries(Array.from(form.querySelectorAll("select"), el => [el.dataset.paper, el.value]));
    const question = $("#ask-question").textContent;
    submitQuestion(event, {question, source_ids: Object.keys(ids), experiment_ids: ids, evidence_scope: "hybrid"});
  });
}

function renderAnswer(value, result, mode, historical = false, turn = null) {
  const presentation = answerPresentation(value);
  mode.textContent = presentation.mode;
  $("#ask-phases").innerHTML = `<span class="badge ${presentation.tone}">${historical ? "历史记录 · " : ""}${presentation.badge}</span>`;
  result.className = "answer ready";
  const context = value.context || {};
  const meter = value.experiment_comparison || !context.used_chars ? "" : `<div class="context-meter">模型收到 ${escapeHTML(context.pages_included ?? value.sources?.length ?? 0)} 个证据对象 · 上下文 ${escapeHTML(context.used_chars)} 字符</div>`;
  const excerpts = value.mode === "local_evidence" && Boolean(value.fallback_reason);
  const answer = `<div class="answer-text prose">${renderMarkdown(value.answer, true)}</div>`;
  const retry = turn && (historical || value.mode === "partial_answer" || value.reason === "retrieval_error" || excerpts || value.reason === "model_evidence_gap" || (value.mode === "local_evidence" && state.modelConfigured));
  const notice = presentation.notice ? `<div class="notice">${escapeHTML(presentation.notice)}</div>` : "";
  result.innerHTML = notice + (excerpts ? `<details class="ranking-detail"><summary>查看本轮原文摘录</summary>${answer}</details>` : answer) + meter;
  if (retry) {
    result.insertAdjacentHTML("beforeend", '<button type="button" class="secondary" data-retry-answer>重新回答本题</button>');
    result.querySelector("[data-retry-answer]").addEventListener("click", event => submitQuestion(event, {}, turn));
  }
  if (value.retrieval_trace?.length) {
    const steps = [...new Set(value.retrieval_trace.map(item => ragStageLabels[item.stage]).filter(Boolean))];
    const filter = value.retrieval_trace.find(item => item.stage === "evidence_refinement");
    const selection = filter ? `<p>${Number(filter.candidates)} 条候选中选入 ${Number(filter.selected)} 条，直接相关 ${Number(filter.roles?.direct || 0)} 条，背景材料 ${Number(filter.roles?.background || 0)} 条。</p>` : "";
    result.insertAdjacentHTML("beforeend", `<details class="ranking-detail"><summary>查看检索过程</summary><p>${steps.map(escapeHTML).join(" → ")}</p>${selection}${window.ResearchDiagnostics?.trace(value.retrieval_trace) || ""}</details>`);
  }
  result.insertAdjacentHTML("beforeend", sufficiencyMarkup(value) + verificationMarkup(value));
  if (value.reason === "ambiguous_experiments") experimentPicker(value, result);
  renderEvidence(value.sources || [], value);
  bindCitations(result);
  bindWikiLinks(result);
  state.currentAnswer = value;
  window.ResearchNotes?.answerAction(value, result);
}

function renderEvidence(sources, answer = null) {
  const used = answer ? answerCitationIds(answer) : null;
  const cited = [], candidates = [];
  sources.forEach((source, index) => {
    const number = Number(source.citation_index || index + 1);
    const raw = ["original_text", "raw", "raw_excerpt"].includes(source.evidence_type) || source.type === "original_text" || !source.page_id;
    const provenance = source.provenance?.length ? source.provenance : raw ? [source] : [];
    const card = `<article class="citation-card" id="citation-${number}" tabindex="-1"><div class="citation-heading"><span class="citation-number">${number}</span><div><strong>${escapeHTML(source.title)}</strong><small>${source.evidence_type === "experiment_cell" ? "实验原表单元格" : raw ? "原文定位（未自动审核）" : "已支持 Wiki 证据"} · ${escapeHTML(source.match_type || "检索来源")}</small></div></div>${provenance.map(evidenceMarkup).join("") || '<p class="muted">暂无原文片段，请核查来源。</p>'}${rankingMarkup(source)}${raw ? "" : `<button class="text-button" data-wiki-title="${escapeHTML(source.title)}">阅读 Wiki 主题 →</button>`}</article>`;
    (used?.has(number) ? cited : candidates).push(card);
  });
  $("#evidence-count").textContent = used ? `${cited.length} 条引用` : `${sources.length} 个候选`;
  const remaining = used && candidates.length ? `<details class="citation-candidates"><summary>未引用的检索候选（${candidates.length}）</summary>${candidates.join("")}</details>` : candidates.join("");
  const notice = answer?.mode === "model_knowledge" ? '<p class="empty-state">当前回答使用通用学术知识。资料库未提供支持本轮回答的原文引用。</p>' : "";
  $("#ask-evidence-list").innerHTML = (notice + cited.join("") + remaining) || '<div class="empty-state">本轮没有可定位的原文引用。</div>';
  bindWikiLinks($("#ask-evidence-list"));
}

function bindCitations(root) {
  $$('[data-citation]', root).forEach((button) => button.addEventListener("click", () => {
    const card = document.getElementById(`citation-${button.dataset.citation}`);
    if (!card) { toast("这个引用编号没有对应证据，请核对回答"); return; }
    $$(".citation-card").forEach((node) => node.classList.remove("highlight"));
    card.classList.add("highlight");
    const group = card.closest("details");
    if (group) group.open = true;
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    card.focus({ preventScroll: true });
  }));
}

function drawPaperScope() {
  const box = $("#ask-source-list"), filter = $("#ask-source-filter").value.trim().toLowerCase();
  $("#ask-source-caption").textContent = state.askSources.size ? "已选 " + state.askSources.size + " 篇论文" : "全库论文";
  const docs = state.askPapers.filter(p => !filter || p.title.toLowerCase().includes(filter));
  box.innerHTML = docs.map(p => '<label><input type="checkbox" value="' + escapeHTML(p.id) + '"' +
    (state.askSources.has(p.id) ? ' checked' : '') + '> <span>' + escapeHTML(p.title) + '</span></label>').join("") ||
    '<p class="muted">没有匹配的论文。</p>';
}

async function loadAskPapers() {
  const load = ++state.askScopeLoad;
  try {
    const papers = [];
    for (let page = 1; ; page++) {
      const data = await api("/api/documents?status=INDEXED&page_size=100&page=" + page);
      if (load !== state.askScopeLoad) return;
      papers.push(...data.items);
      if (!data.items.length || papers.length >= data.total) break;
    }
    state.askPapers = papers;
    drawPaperScope();
  } catch (error) {
    if (load === state.askScopeLoad) $("#ask-source-list").textContent = "无法读取论文列表：" + error.message;
  }
}

function askScopeControls() {
  $("#ask-policy").addEventListener("change", event => { event.target.dataset.changed = "true"; });
  $("#ask-evidence-selection").addEventListener("change", event => { event.target.dataset.changed = "true"; });
  $("#ask-evidence-scope").addEventListener("change", event => { $("#ask-strategy").disabled = event.target.value !== "hybrid"; });
  $("#ask-source-filter").addEventListener("input", drawPaperScope);
  $("#ask-source-clear").addEventListener("click", () => { state.askSources.clear(); drawPaperScope(); });
  $("#ask-source-list").addEventListener("change", event => {
    const input = event.target.closest('input[type="checkbox"]');
    if (!input) return;
    if (input.checked) {
      if (state.askSources.size >= 20) { input.checked = false; toast("每轮最多选择 20 篇论文"); return; }
      state.askSources.add(input.value);
    } else state.askSources.delete(input.value);
    drawPaperScope();
  });
}

function askPayload(question) {
  if (!state.askConversation) state.askConversation = crypto.randomUUID();
  const turns = state.askHistory.filter(item => item.conversation_id === state.askConversation &&
    (!state.askAnchor || item.created_at <= state.askAnchor)).slice(0, 6).reverse();
  const stored = turns.map(item => ({question: item.question}));
  const prior = state.askHistory.find(item => item.conversation_id === state.askConversation && (!state.askAnchor || item.created_at <= state.askAnchor));
  const history = prior?.turn_history ? [...prior.turn_history, {question: prior.question}].slice(-6) : stored;
  if (state.askAnchor && state.askHistory.some(item => item.conversation_id === state.askConversation && item.created_at > state.askAnchor))
    state.askConversation = crypto.randomUUID();
  return {question, research_mode: "auto", answer_policy: $("#ask-policy").value, evidence_scope: $("#ask-evidence-scope").value,
    ...($("#ask-evidence-scope").value === "hybrid" && $("#ask-strategy")?.value ? {evidence_strategy: $("#ask-strategy").value} : {}),
    ...($("#ask-evidence-selection")?.dataset.changed ? {evidence_selection: $("#ask-evidence-selection").checked} : {}),
    ...($("#ask-sufficiency")?.value ? {evidence_sufficiency: $("#ask-sufficiency").value} : {}),
    source_ids: state.askSources.size ? [...state.askSources] : null,
    ...globalThis.ResearchAskMaterials?.payload(),
    conversation_id: state.askConversation, history,
    semantic_verification: $("#ask-semantic").checked};
}

function sufficiencyMarkup(value) {
  const reports = value.evidence_sufficiency_passes?.length ? value.evidence_sufficiency_passes : (value.evidence_sufficiency ? [value.evidence_sufficiency] : []);
  if (!reports.length) return "";
  const labels = {direct_candidate:"有直接候选",partial:"部分依据",missing:"缺少依据",uncertain:"待判断",not_supported:"模型未找到直接依据"};
  const semantic = {not_requested:"规则判断",completed:"规则与模型判断",failed:"模型判断失败，保留规则诊断",invalid_format:"模型结果格式无效",unavailable:"模型不可用，保留规则诊断",disabled_for_deep_budget:"智能体协同沿用规则，不增加模型请求",no_evidence:"无可评估原文",diagnostic_unavailable:"诊断不可用"};
  const valid = new Set((value.sources || []).map(s=>Number(s.citation_index)));
  const parts = reports.map((report,i)=>{
    const rows=(report.slots||[]).map(s=>{
      const title=s.source_title || state.askPapers.find(p=>p.id===s.source_id)?.title || (s.source_id ? s.source_id.slice(0,12) : "当前问题");
      const refs=(s.citations||[]).filter(n=>Number.isInteger(n)).map(n=>valid.has(n)?
        '<button type="button" class="text-button" data-citation="'+n+'">['+n+']</button>': '['+n+']（回查）').join(" ");
      const quotes=(s.model_evidence||[]).map(r=>'<blockquote>'+escapeHTML(r.quote)+'</blockquote>').join("");
      const model=s.model_status ? '<small>模型：'+escapeHTML(labels[s.model_status] || s.model_status)+'</small>' : "";
      return '<tr><td>'+escapeHTML(title)+'</td><td>'+escapeHTML(s.label)+'</td><td><span class="sufficiency-state">'+
        escapeHTML(labels[s.status] || s.status)+'</span>'+model+'</td><td>'+refs+
        (quotes?'<details><summary>模型匹配的原句</summary>'+quotes+'</details>':'')+'</td></tr>';
    }).join("");
    const counts=report.counts||{};
    return (reports.length>1?'<h4>'+(i===0?"初次上下文":"补查上下文 "+i)+'</h4>':"")+
      '<p>'+escapeHTML(semantic[report.semantic_status]||"规则诊断")+' · 直接候选 '+Number(counts.direct_candidate||0)+
      ' / '+Number((report.slots||[]).length)+' 项'+(report.semantic_limited?' · 模型仅检查有界候选':"")+'</p>'+
      (rows?'<div class="sufficiency-scroll"><table><thead><tr><th>论文</th><th>研究要点</th><th>判断</th><th>候选原文</th></tr></thead><tbody>'+rows+'</tbody></table></div>':
      '<p class="muted">当前无可显示的证据判断。</p>');
  }).join("");
  return '<details class="ranking-detail"><summary>科研证据充分性诊断</summary><p class="muted">仅评价送入回答的原文依据，不代表事实已被核验；不会改变排序、删除候选或自动补查。</p>'+parts+'</details>';
}

function verificationMarkup(value) {
  const labels = {supported: "有原文支持", partial: "部分支持", insufficient: "证据不足", conflict: "存在冲突"};
  const checks = (value.checks || []).map(row => {
    const refs = (row.citation_indices || []).map(i => '<button type="button" class="text-button" data-citation="' +
      Number(i) + '">[' + Number(i) + ']</button>').join(' ');
    const attribution = row.citation_attribution;
    const quotes = attribution?.quotes?.map(q => '<blockquote>' + escapeHTML(q) + '</blockquote>').join('') || '';
    const label = attribution?.basis === 'verbatim' ? '补引原句 · 逐字匹配' : '补引原句 · 模型核对转述';
    const components = (attribution?.components || []).map(part =>
      '<li>' + escapeHTML(part.part || part.statement || "") + ' [' + Number(part.source) + '] ' +
      (part.quotes || []).map(escapeHTML).join(" / ") + '</li>').join("");
    const detail = components ? '<details><summary>分项核对多篇论文的证据</summary><ol>' + components + '</ol></details>' : quotes ? '<details><summary>' + label + '</summary>' + quotes + '</details>' : '';
    const semantic = {extractive: "与原句一致", model: "模型已复核语义", not_run: "语义未复核"}[row.semantic_check];
    const provenance = [row.source_located ? "原文位置已核对" : "", semantic].filter(Boolean).join(" · ");
    return '<li><strong>' + escapeHTML(labels[row.status] || row.status) + '</strong> ' +
      escapeHTML(row.statement) + ' ' + refs + (provenance ? '<small>' + escapeHTML(provenance) + '</small>' : '') + detail + '</li>';
  }).join("");
  const covered = value.source_coverage || [];
  const rows = covered.map(r => {
    const title = state.askPapers.find(p => p.id === r.source_id)?.title || r.source_id.slice(0,12);
    if (r.cited) {
      const refs = (r.citation_indices || []).filter(Number.isInteger).map(i =>
        '<button type="button" class="text-button" data-citation="' + i + '">[' + i + ']</button>').join(" ");
      return '<li>' + escapeHTML(title) + ' · 正文已引用 ' + refs + '</li>';
    }
    const status = r.in_context ? '已入上下文，正文未引用' : r.has_candidate ?
      (r.in_context === false ? '已召回，未入上下文' : '本轮答案未引用') : '未找到相关证据';
    return '<li>' + escapeHTML(title) + ' · ' + status + '</li>';
  }).join("");
  const repair = value.citation_repair;
  const review = {no_reviewable_sentences:"在上下文预算内未找到可复核的完整原句。",
    review_unavailable:"本轮语义复核未完成。", invalid_review_format:"模型返回的复核格式无效。"}[value.citation_review?.status] || "";
  const counts = repair?.omitted_statement_ids || repair?.repaired_statement_ids ?
    '<details class="ranking-detail"><summary>查看本轮引用修订</summary><p>已修订 ' +
    (repair.repaired_statement_ids?.length || 0) + ' 条，未能确认 ' + (repair.omitted_statement_ids?.length || 0) + ' 条。' + review + '</p></details>' : '';
  const nCited = covered.filter(r => r.cited ?? r.included).length;
  const coverage = rows ? '<details class="ranking-detail"' + (nCited < covered.length ? ' open' : '') +
    '><summary>选定论文的证据覆盖 · 正文引用 ' + nCited + '/' + covered.length + ' 篇</summary><ul>' + rows + '</ul></details>' : '';
  return counts + coverage +
    (checks ? '<details class="ranking-detail"><summary>逐条核对结论与原文</summary><ol class="qa-verdicts">' + checks + '</ol></details>' : '');
}

function persistAskHistory() {
  try { if (state.libraryId) localStorage.setItem("researchwiki.askHistory", JSON.stringify({library_id: state.libraryId, items: state.askHistory})); }
  catch (_) { toast("浏览器存储空间不足，本次历史仅保留在当前会话"); }
}

function askHistoryGroup(value, now = new Date()) {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "更早";
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const yesterday = new Date(today); yesterday.setDate(today.getDate() - 1);
  const week = new Date(today); week.setDate(today.getDate() - 6);
  return day >= today ? "今天" : day >= yesterday ? "昨天" : day >= week ? "最近 7 天" : "更早";
}

function renderAskHistory() {
  const list = $("#ask-history-list");
  const scroll = list.scrollTop;
  const expanded = new Set([...list.querySelectorAll("details[open]")].map(el => el.dataset.thread));
  const query = $("#ask-history-search").value.trim().toLocaleLowerCase();
  const conversations = new Map();
  state.askHistory.forEach((item, index) => {
    const id = item.conversation_id || "legacy-" + index;
    if (!conversations.has(id)) conversations.set(id, []);
    conversations.get(id).push({item, index});
  });
  const groups = new Map(["今天", "昨天", "最近 7 天", "更早"].map(label => [label, []]));
  for (const [id, turns] of conversations) {
    const latest = turns[0], first = turns[turns.length - 1];
    const title = turns.find(({item}) => item.conversation_title)?.item.conversation_title || first.item.question;
    if (query && ![title, ...turns.map(({item}) => item.question)].some(value => value.toLocaleLowerCase().includes(query))) continue;
    const active = id === state.askConversation;
    const selected = ({item,index}) => active && (state.askAnchor ? state.askAnchor === item.created_at : index === latest.index);
    const rows = turns.map(turn => `<button type="button" class="history-question${selected(turn) ? " is-current" : ""}" data-history-index="${turn.index}" ${selected(turn) ? 'aria-current="true"' : ""}><strong>${escapeHTML(turn.item.question)}</strong><small>${escapeHTML(formatDate(turn.item.created_at))} · ${turn.item.result.sources?.length || 0} 条证据</small></button>`).join("");
    groups.get(askHistoryGroup(latest.item.created_at)).push(`<div class="ask-thread-card${active ? " is-active" : ""}">
      <div class="ask-thread-main"><button type="button" class="ask-thread-title" data-history-index="${latest.index}" title="${escapeHTML(title)}" ${active ? 'aria-current="true"' : ""}><strong>${escapeHTML(title)}</strong><small>${escapeHTML(formatDate(latest.item.created_at))} · ${turns.length} 轮</small></button>
      <details class="ask-thread-menu"><summary aria-label="会话操作" title="会话操作">⋯</summary><div class="ask-thread-actions"><button type="button" data-history-rename="${latest.index}">重命名</button><button type="button" data-history-delete="${latest.index}">删除</button></div></details></div>
      ${turns.length > 1 ? `<details class="ask-thread-turns" data-thread="${escapeHTML(id)}" ${expanded.has(id) || (query && turns.some(({item}) => item.question.toLocaleLowerCase().includes(query))) ? "open" : ""}><summary>查看 ${turns.length} 轮提问</summary>${rows}</details>` : ""}
      </div>`);
  }
  list.innerHTML = [...groups].filter(([, rows]) => rows.length).map(([label, rows]) => `<section class="ask-history-group"><h4>${label}</h4>${rows.join("")}</section>`).join("") || `<div class="empty-state">${query ? "没有匹配的研究对话。" : "你的研究问题会保存在这里。"}</div>`;
  list.scrollTop = scroll;
  const getTurns = index => {
    const item = state.askHistory[index];
    return item ? state.askHistory.filter(turn => item.conversation_id ? turn.conversation_id === item.conversation_id : turn === item) : [];
  };
  list.querySelectorAll("[data-history-rename]").forEach(button => button.addEventListener("click", () => {
    if (state.askController) return toast("请先停止当前回答");
    const turns = getTurns(Number(button.dataset.historyRename));
    if (!turns.length) return;
    const title = turns.find(turn => turn.conversation_title)?.conversation_title || turns[turns.length - 1].question;
    const name = window.prompt("修改研究对话名称", title);
    if (name === null || !name.trim()) return;
    turns.forEach(turn => { turn.conversation_title = name.trim().slice(0, 120); });
    persistAskHistory(); renderAskHistory();
  }));
  list.querySelectorAll("[data-history-delete]").forEach(button => button.addEventListener("click", () => {
    if (state.askController) return toast("请先停止当前回答");
    const turns = getTurns(Number(button.dataset.historyDelete));
    if (!turns.length || !window.confirm("删除这段研究对话及其历史问答？已保存的研究笔记不受影响。")) return;
    if (turns.some(turn => turn.conversation_id && turn.conversation_id === state.askConversation)) $("#new-question").click();
    state.askHistory = state.askHistory.filter(turn => !turns.includes(turn));
    persistAskHistory(); renderAskHistory();
  }));
  $$('[data-history-index]').forEach((button) => button.addEventListener("click", () => {
    if (state.askController) return toast("请先等待当前回答完成，或点击停止");
    const item = state.askHistory[Number(button.dataset.historyIndex)];
    state.askConversation = item.conversation_id || crypto.randomUUID();
    if (!item.conversation_id) item.conversation_id = state.askConversation;
    state.askAnchor = item.created_at;
    state.askSources = new Set(item.source_ids || []);
    globalThis.ResearchAskMaterials?.restore(item.request_options);
    showResearchProgress(item.result);
    $("#ask-policy").value = item.request_options?.answer_policy || item.result.answer_policy || "grounded";
    $("#ask-policy").dataset.changed = "true";
    drawPaperScope();
    $("#ask-question").textContent = item.question; $("#ask-question").classList.remove("hidden");
    $("#ask-input").value = ""; $("#ask-input").placeholder = "继续追问这篇论文或这个方法…";
    renderAnswer(item.result, $("#ask-result"), $("#ask-mode"), true, item);
    renderAskHistory();
  }));
}

function syncLibraryIdentity(identity) {
  if (typeof identity !== "string" || !/^[a-f0-9]{32}$/.test(identity) || state.libraryId === identity) return;
  state.askController?.abort();
  state.askRequestId += 1;
  state.askController = null;
  state.currentAnswer = null;
  globalThis.ResearchAskMaterials?.restore();
  if (typeof window !== "undefined") window.ResearchNotes?.reset();
  state.askHistory = [];
  $("#ask-history-search").value = "";
  state.askConversation = ""; state.askAnchor = ""; state.askSources = new Set(); state.askPapers = [];
  state.libraryId = identity;
  try {
    const previousIdentity = localStorage.getItem("researchwiki.libraryId");
    if (previousIdentity !== identity) localStorage.removeItem("researchwiki.askHistory");
    localStorage.setItem("researchwiki.libraryId", identity);
    const saved = JSON.parse(localStorage.getItem("researchwiki.askHistory") || "null");
    if (saved?.library_id === identity && Array.isArray(saved.items)) {
      state.askHistory = saved.items.filter((item) => item && typeof item.question === "string" && item.result && typeof item.result.answer === "string").slice(0, 25);
    } else {
      // Never carry unscoped legacy answers into a new/emptied library.
      localStorage.removeItem("researchwiki.askHistory");
    }
  } catch (_) { state.askHistory = []; }
  $("#ask-result").className = "answer empty-state";
  $("#ask-result").textContent = "当前资料库尚未提问；旧库回答不会混入这里。";
  $("#ask-question").textContent = "";
  $("#ask-question").classList.add("hidden");
  $("#ask-phases").innerHTML = "";
  $("#ask-evidence-list").innerHTML = '<div class="empty-state">检索后显示当前资料库的来源与定位。</div>';
  $("#evidence-count").textContent = "0";
  $("#ask-submit").disabled = false;
  $("#ask-stop").classList.add("hidden");
  renderAskHistory();
}

function saveAnswer(question, result, request, retried = null) {
  const {conversation_id, source_ids, history} = request;
  const options = {research_mode:request.research_mode || "normal", answer_policy: request.answer_policy || result.answer_policy || "grounded"};
  for (const key of ["evidence_scope", "evidence_strategy", "evidence_selection", "semantic_verification", "evidence_sufficiency", "experiment_ids", "top_k", "context_wiki_keys", "context_note_ids"]) {
    if (request[key] != null) options[key] = request[key];
  }
  const priorTurns = state.askHistory.filter(item => item.conversation_id === conversation_id);
  const conversation_title = priorTurns.find(item => item.conversation_title)?.conversation_title || priorTurns[priorTurns.length - 1]?.question || question;
  const turn = {question, result, conversation_id, conversation_title, source_ids, turn_history: history,
    request_options: options, created_at: retried?.created_at || new Date().toISOString()};
  const index = retried ? state.askHistory.indexOf(retried) : -1;
  if (index >= 0) {
    state.askHistory[index] = turn;
    state.askAnchor = turn.created_at;
  } else {
    state.askHistory.unshift(turn);
    state.askAnchor = "";
  }
  state.askHistory = state.askHistory.slice(0, 25);
  persistAskHistory();
  renderAskHistory();
  return turn;
}

async function submitQuestion(event, overrides = {}, retried = null) {
  event.preventDefault();
  const input = $("#ask-input");
  const result = $("#ask-result");
  const mode = $("#ask-mode");
  const submit = $("#ask-submit");
  const question = retried?.question || overrides.question || input.value.trim();
  if (!question || state.askController) return;
  if (!retried && state.askSources.size > 20) return toast("请在论文范围内选取至多 20 篇，再提交问题");
  // Opening history only renders the saved response. An explicit retry uses
  // the questions preceding that turn, even if newer turns exist.
  const request = retried ? {answer_policy: retried.result?.answer_policy || "grounded", ...(retried.request_options || {}), question, conversation_id: retried.conversation_id,
    source_ids: retried.source_ids ?? null, history: retried.turn_history || []} : {...askPayload(question), ...overrides};
  let deep = request.research_mode === "deep";
  const auto = request.research_mode === "auto";
  const progress = {research_mode:deep ? "deep" : "normal", research_tasks:[]};
  showResearchProgress(progress);
  if (deep || auto) request.run_id = crypto.randomUUID();
  state.researchRun = request.run_id || null;
  const requestId = ++state.askRequestId;
  const controller = new AbortController();
  state.askController = controller;
  submit.disabled = true;
  $("#ask-stop").classList.remove("hidden");
  $("#ask-question").textContent = question; $("#ask-question").classList.remove("hidden");
  $("#ask-phases").innerHTML = '<span class="badge processing">检索证据</span>';
  $("#ask-evidence-list").innerHTML = '<div class="empty-state">正在检索可追溯来源…</div>';
  $("#evidence-count").textContent = "…";
  mode.textContent = "正在检索证据…";
  result.className = "answer empty-state";
  result.textContent = "正在判断科研任务、选择取证工具并组织答案…";
  try {
    const response = await fetch("/api/ask/stream", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request), signal: controller.signal });
    if (!response.ok) { const payload = await response.json().catch(() => ({})); throw new Error(typeof payload.detail === "string" ? payload.detail : `HTTP ${response.status}`); }
    if (!response.body) throw new Error("当前浏览器不支持响应流");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let streamedText = "";
    let awaitingRepair = false;
    let completed = false;
    const consumeBlock = (block) => {
      const eventName = block.match(/^event:\s*(.+)$/m)?.[1]?.trim();
      const dataLines = block.split("\n").filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trimStart()).join("\n");
      if (!dataLines || requestId !== state.askRequestId) return;
      const payload = JSON.parse(dataLines);
      if (eventName === "status") {
        if (auto && payload.stage === "research_route") {
          deep = payload.route === "agents";
          progress.research_mode = deep ? "deep" : "normal";
          if (!deep) state.researchRun = null;
          showResearchProgress(progress);
        }
        if (deep) {
          if (payload.plan) progress.research_plan = payload.plan;
          if (payload.task) {
            let task = progress.research_tasks.find(t=>t.task===payload.task);
            if (!task) { task={task:payload.task}; progress.research_tasks.push(task); }
            Object.assign(task,{stage:payload.stage,status:payload.status,tool:payload.tool,read_papers:payload.read_papers || []});
          }
          progress.evidence_count=payload.evidence_count ?? progress.evidence_count;
          showResearchProgress(progress);
        }
        const label = payload.message || ragStageLabels[payload.stage] || "正在检索证据";
        mode.textContent = label;
        $("#ask-phases").innerHTML = `<span class="badge processing">${escapeHTML(label)}</span>`;
      }
      if (eventName === "sources") renderEvidence(Array.isArray(payload) ? payload : payload.sources || payload.items || []);
      if (eventName === "reset") {
        streamedText = "";
        awaitingRepair = payload.reason === "citation_repair";
        result.className = "answer empty-state";
        result.textContent = payload.message || (awaitingRepair ? "正在修订正文引用…" : "正在切换回答方式…");
      }
      if (eventName === "delta" && !awaitingRepair) { streamedText += payload.text || payload.delta || ""; result.className = "answer ready streaming"; result.innerHTML = `<div class="answer-text prose">${renderMarkdown(streamedText, true)}</div>`; bindCitations(result); }
      if (eventName === "error") throw new Error(payload.message);
      if (eventName === "result") {
        if (controller.signal.aborted) return;
        completed = true;
        if (deep || auto) showResearchProgress(payload);
        const turn = saveAnswer(question, payload, request, retried);
        renderAnswer(payload, result, mode, false, turn);
        if (!retried && input.value.trim() === question) input.value = "";
        input.placeholder = "继续追问论文、实验或研究局限…";
      }
    };
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      buffer = buffer.replaceAll("\r\n", "\n");
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() || "";
      for (const block of blocks) consumeBlock(block);
      if (done) { if (buffer.trim()) consumeBlock(buffer); break; }
    }
    if (!completed) throw new Error("连接在回答完成前中断。已显示内容未完成，请重新提交问题。");
  } catch (error) {
    if (requestId !== state.askRequestId) return;
    const message = error.name === "AbortError" ? "已停止回答" : error.message;
    mode.textContent = message;
    $("#ask-phases").innerHTML = '<span class="badge warning">未完成</span>';
    result.className = "answer empty-state";
    result.textContent = `${message}。已清除未完成回答；右侧保留可核对的原文证据，不作为研究结论。`;
  } finally {
    if (requestId === state.askRequestId) { submit.disabled = false; state.askController = null; state.researchRun = null; $("#ask-stop").classList.add("hidden"); }
  }
}

function showResearchProgress(value) {
  const panel=$("#research-progress");
  if (!panel) return;
  panel.hidden=value.research_mode!=="deep";
  if (panel.hidden) { panel.textContent = ""; return; }
  const plan=value.research_plan || {};
  const count=value.evidence_count ?? (value.sources || []).length;
  const labels={task_started:"研究中",tool_completed:"已调用工具",completed:"完成",insufficient:"证据不足",failed:"失败",partial:"部分完成"};
  const rows=(plan.tasks || []).map(t=>{
    const outcome=(value.research_tasks || []).find(v=>v.task===t.id) || {};
    const phase=outcome.stage==="tool_completed" ? (outcome.status==="failed" ? "工具失败" : "已调用工具") : labels[outcome.status] || labels[outcome.stage] || "已规划";
    const read=(outcome.read_papers || []).map(id=>escapeHTML(plan.source_titles?.[id] || id.slice(0,10)));
    const gaps=(outcome.gaps || []).map(escapeHTML).join(" · ");
    return '<li><strong>'+escapeHTML(t.goal)+'</strong> · '+phase+' · 已读 '+(outcome.read_papers || []).length+' 篇'+
      (outcome.tool ? ' · '+escapeHTML(outcome.tool) : '')+(read.length ? '<details><summary>已读论文</summary>'+read.join('<br>')+'</details>' : '')+(gaps ? '<br>'+gaps : '')+'</li>';
  });
  const coverageLabels={cited_finding:"回答已引用", generation_omission:"原文已送入模型，回答未留下相关论断", context_omission:"已检索到，未进入最终上下文", retrieval_gap:"尚缺相关原文", evidence_only:"仅有证据摘录"};
  const papers=value.research_coverage?.papers || [];
  const coverage=papers.map(p=>'<li>'+escapeHTML(p.title)+' · '+escapeHTML(coverageLabels[p.stage] || p.stage)+'</li>').join("");
  const explained = papers.filter(p => p.stage === "cited_finding").length;
  const coveragePanel = coverage
    ? `<details ${explained < papers.length ? "open" : ""}><summary>逐篇证据与回答覆盖 · ${explained}/${papers.length} 篇有核验结论</summary><ul>${coverage}</ul></details>`
    : "";
  panel.innerHTML='<strong>多智能体协同分析</strong> · '+Number(count)+' 条证据'+(rows.length ? '<ul>'+rows.join('')+'</ul>' : '') + coveragePanel;
}

const graphColors = {
  PAPER: "#397d78", METHOD: "#5d78bb", DATASET: "#b58b44", TOPIC: "#9276b8"
};
const graphSoftColors = {PAPER:"#eaf5f2", METHOD:"#eef2fc", DATASET:"#faf3e7", TOPIC:"#f4eef9"};
const graphTypeNames = {PAPER:"论文", TOPIC:"主题", METHOD:"方法", DATASET:"数据集"};
const graphRelationNames = {
  EXTRACTED_ASSOCIATION: "抽取关联（待核验）",
  STUDIES_TOPIC: "研究主题", REFERENCES_METHOD: "关联方法",
  MENTIONS_DATASET: "提及数据集", TESTED_ON: "已支持测试用途",
  TRAINED_ON: "已支持训练用途", VALIDATED_ON: "已支持验证用途", RELATED: "相关研究",
  BASED_ON: "基于", HAS_COMPONENT: "包含组件", COMBINES_METHOD: "结合技术",
  IMPROVES_METHOD: "改进", VARIANT_OF: "变体归属"
};

const graphMethodCategories={model:"具体模型",architecture:"模型架构",algorithm:"算法",mechanism:"技术机制",
  learning_strategy:"学习策略",theory:"理论方法",other:"其他",unclassified:"未分类",conflict:"类别待确认"};

function graphMethodCategory(node) {
  if(node.method_category_status==="conflict")return "conflict";
  if(node.method_category_status!=="suggested" || !Object.hasOwn(graphMethodCategories,node.method_category))return "unclassified";
  return node.method_category;
}

function graphMethodChoices(catalog,category) {
  return (catalog||[]).filter(method=>!category||graphMethodCategory(method)===category);
}

function graphTransform() {
  const graph = state.graph;
  const {width=1000, height=680} = graph.dimensions || {};
  return `translate(${graph.panX} ${graph.panY}) translate(${width/2} ${height/2}) scale(${graph.scale}) translate(${-width/2} ${-height/2})`;
}

function stableHash(value) {
  let h = 2166136261;
  for (const char of String(value)) { h ^= char.charCodeAt(0); h = Math.imul(h, 16777619); }
  return h >>> 0;
}

function graphLabelLines(value, width, maxLines=2) {
  const limit=Math.max(6,(width-26)/13);
  const lines=[]; let line="", units=0;
  const measure=text=>Array.from(text).reduce((sum,char)=>sum+(/[^\u0000-\u00ff]/.test(char)?1:.56),0);
  // Keep short English terms intact while still wrapping Chinese titles.
  const tokens=(String(value).match(/[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*|[\s\S]/gu)||[])
    .flatMap(token=>measure(token)>limit?Array.from(token):[token]);
  for(const token of tokens){
    const cost=measure(token);
    if(units+cost>limit && line){
      lines.push(line.trim());line="";units=0;
      if(lines.length===maxLines){
        let last=lines[maxLines-1];
        while(last&&measure(last)+1>limit)last=last.replace(/.$/u,"");
        lines[maxLines-1]=last.trimEnd()+"…";return lines;
      }
    }
    if(!line&&/^\s+$/.test(token))continue;
    line+=token;units+=cost;
  }
  if(line.trim())lines.push(line.trim());
  return lines.length?lines:["未命名对象"];
}

function graphCompactName(value) {
  // Keep meaningful short acronyms, but reserve bilingual expansions for the inspector.
  return String(value).replace(/[（(]([^）)]*)[）)]/gu,(whole,inner,index)=>{
    const repeated=String(value).slice(0,index).toLowerCase().includes(inner.toLowerCase());
    return /[\u3400-\u9fff]/u.test(value)&&(repeated||/[A-Za-z]+\s+[A-Za-z]+/.test(inner)||inner.length>14)?"":whole;
  }).trim();
}

// One interaction model for SVG and G6. All coordinates are graph-world units.
function graphState() {
  const g=state.graph;
  g.selection ||= new Set();g.pinned ||= new Set();g.hidden ||= new Set();
  g.undo ||= [];g.redo ||= [];g.mode ||= "pan";
  return g;
}

function graphEvidenceItems(edge) {
  const legacy=!Array.isArray(edge.evidence_items);
  const claimIds=new Set([...(Array.isArray(edge.claim_ids)?edge.claim_ids:[]),edge.claim_id].filter(id=>typeof id==="string"&&id.trim()));
  const values=!legacy?edge.evidence_items:
    edge.verification_status==="supported"?[{...edge,evidence_text:edge.evidence}]:[];
  const spans=new Map(),conflicts=new Set();
  const reference=edge.semantic==="CITES_PAPER"&&edge.relation_origin==="reference_match"&&["doi","exact_title"].includes(edge.citation_basis);
  for(const item of values){
    const itemClaims=[...new Set([...(Array.isArray(item?.claim_ids)?item.claim_ids:[]),item?.claim_id].filter(id=>typeof id==="string"&&claimIds.has(id)))];
    const referenceSpan=reference&&!legacy&&item?.source_id===edge.source_id&&item?.parser_id&&item.parser_version&&
      ["doi","exact_title"].includes(item.citation_basis);
    if(!item||(reference?!referenceSpan:!itemClaims.length)||!(/^[a-f0-9]{64}$/.test(String(item.source_id||"")))||
      (edge.source_id&&edge.source_id!==item.source_id)||(!legacy&&item.source_hash_verified!==true)||
      !Number.isInteger(item.page_number)||item.page_number<1||!Number.isInteger(item.char_start)||item.char_start<0||
      !Number.isInteger(item.char_end)||item.char_end<=item.char_start||
      typeof item.evidence_text!=="string"||!item.evidence_text.trim()||item.source_hash_verified===false)continue;
    const key=[item.source_id,item.page_number,item.char_start,item.char_end,item.parser_id||"",item.parser_version||""].join(":");
    if(conflicts.has(key))continue;
    const prior=spans.get(key);
    if(prior&&prior.evidence_text!==item.evidence_text){spans.delete(key);conflicts.add(key);continue;}
    const claims=[...new Set([...(prior?.claim_ids||[]),...itemClaims])];
    spans.set(key,{...item,claim_id:claims[0],claim_ids:claims});
  }
  return [...spans.values()];
}

function graphEdgeTrust(edge) {
  if(edge.trust_level==="derived"||edge.verification_status==="derived")return "derived";
  // A declared status alone cannot turn a Wiki hyperlink into an experiment.
  if(edge.verification_status!=="supported")return "extracted";
  const datasetRole=["TESTED_ON","TRAINED_ON","VALIDATED_ON"].includes(edge.semantic);
  const explicitClaim=edge.relation_origin==="verified_claim"&&["PROPOSES_METHOD","USES_METHOD","COMPARES_METHOD","STUDIES_TOPIC","IMPROVES_METHOD","VARIANT_OF","SUBTOPIC_OF","BASED_ON","HAS_COMPONENT","COMBINES_METHOD"].includes(edge.semantic);
  const reference=edge.semantic==="CITES_PAPER"&&edge.relation_origin==="reference_match"&&["doi","exact_title"].includes(edge.citation_basis);
  if((datasetRole||explicitClaim||reference)&&graphEvidenceItems(edge).length)return "verified";
  return "extracted";
}

const graphTrustLabels={verified:"原文支持关系",extracted:"待核验抽取关联",derived:"派生导航关系"};
const graphOriginLabels={verified_claim:"受支持 Claim 与精确原文",wiki_link:"Wiki 内链",compiler_manifest:"编译来源关联",shared_topic:"共享主题导航",shared_knowledge:"论文的共同知识对象",reference_match:"参考文献条目匹配"};

function graphTopicGroups() {
  const g=graphState(),known=new Map(g.nodes.map(node=>[node.id,node]));
  const cached=g.topicCache;
  if(cached&&cached.nodes===g.nodes&&cached.edges===g.edges&&cached.groups===g.topicGroups)return cached.value;
  const supplied=Array.isArray(g.topicGroups)?g.topicGroups:[];
  const groups=g.nodes.filter(node=>node.type==="TOPIC").map(topic=>{
    const item=supplied.find(group=>group.topic_id===topic.id||group.id===topic.id);
    let ids=new Set(Array.isArray(item?.node_ids)?item.node_ids.filter(id=>known.has(id)):[]);
    const papers=new Set();
    for(const edge of g.edges){const peer=edge.source===topic.id?edge.target:edge.target===topic.id?edge.source:"";
      if(known.get(peer)?.type==="PAPER")papers.add(peer);}
    // The fallback uses observed Topic-Paper links, never generated categories.
    if(!item){ids=new Set([topic.id,...papers]);for(const edge of g.edges){
      if(papers.has(edge.source)&&["METHOD","DATASET"].includes(known.get(edge.target)?.type))ids.add(edge.target);
      if(papers.has(edge.target)&&["METHOD","DATASET"].includes(known.get(edge.source)?.type))ids.add(edge.source);
    }}
    ids.add(topic.id);
    return {id:topic.id,name:topic.name,node_ids:[...ids],paper_count:[...ids].filter(id=>known.get(id)?.type==="PAPER").length,
      total_count:Array.isArray(item?.node_ids)?new Set(item.node_ids).size:ids.size};
  });
  const assigned=new Set(groups.flatMap(group=>group.node_ids));
  const rest=g.nodes.filter(node=>!assigned.has(node.id));
  if(rest.length)groups.push({id:"__unclassified__",name:"当前未分组对象",node_ids:rest.map(node=>node.id),paper_count:rest.filter(node=>node.type==="PAPER").length,total_count:rest.length});
  g.topicCache={nodes:g.nodes,edges:g.edges,groups:g.topicGroups,value:groups};
  return groups;
}

function renderGraphTopics() {
  const g=graphState(),groups=graphTopicGroups(),root=$("#graph-topic-groups");
  if(root){root.innerHTML='<button class="graph-topic-chip '+(!g.topicId?'active':'')+'" data-graph-topic-focus="" aria-pressed="'+String(!g.topicId)+'"><strong>全部对象</strong><span>'+g.nodes.length+' 已加载</span></button>'+
    groups.map(group=>'<button class="graph-topic-chip '+(g.topicId===group.id?'active':'')+'" data-graph-topic-focus="'+escapeHTML(group.id)+'" aria-pressed="'+String(g.topicId===group.id)+'"><strong>'+escapeHTML(group.name)+'</strong><span>'+group.paper_count+' 篇论文 · '+group.node_ids.length+(group.total_count>group.node_ids.length?'/'+group.total_count:'')+' 个对象</span></button>').join('');
    $$('[data-graph-topic-focus]',root).forEach(button=>button.addEventListener("click",()=>focusGraphTopic(button.dataset.graphTopicFocus)));
  }
}

function focusGraphTopic(id) {
  const g=graphState(),group=graphTopicGroups().find(item=>item.id===id);
  if(g.mapOptions&&(g.mapOptions.community||g.mapOptions.topic||g.scopeNodes>g.nodes.length||!group&&id)){
    return loadGraph("__all__",{...g.mapOptions,mode:"global",community:"",topic:id});
  }
  g.topicId=group?group.id:"";$("#graph-topic-filter").value=g.topicId;
  g.selectedEdgeId="";g.selectedId="";g.selection.clear();renderGraph();graphUpdateDetails();graphFit(false);
}

function graphEvidenceFragmentURL(item) {
  const query='page='+item.page_number+'&start='+item.char_start+'&end='+item.char_end+
    (item.parser_id?'&parser_id='+encodeURIComponent(item.parser_id):'')+
    (item.parser_version?'&parser_version='+encodeURIComponent(item.parser_version):'');
  return '/api/documents/'+item.source_id+'/evidence?'+query;
}

function graphEvidenceMarkup(item) {
  const base='/api/documents/'+item.source_id, fragment=graphEvidenceFragmentURL(item);
  const claimIds=[...new Set([...(Array.isArray(item.claim_ids)?item.claim_ids:[]),item.claim_id].filter(id=>typeof id==="string"&&id.trim()))];
  return '<article class="graph-relation-evidence"><div class="evidence-meta"><strong>'+escapeHTML(item.filename||'来源论文')+'</strong><span>第 '+item.page_number+' 页 · 字符 '+item.char_start+'–'+item.char_end+'</span></div><blockquote>'+escapeHTML(item.evidence_text)+'</blockquote><small>'+(claimIds.length?'Claim：'+escapeHTML(claimIds.join("、")):'参考文献原文')+'</small><div class="evidence-actions"><a href="'+escapeHTML(paperEvidenceHref(fragment))+'">在精读中定位 ↗</a><a href="'+escapeHTML(fragment)+'" target="_blank" rel="noopener">查看精确片段 ↗</a><a href="'+base+'/file?inline=true#page='+item.page_number+'" target="_blank" rel="noopener">查看原文 ↗</a></div></article>';
}

function selectGraphEdge(id) {
  const g=graphState(),edge=visibleResearchGraph().edges.find(item=>item.id===id);if(!edge)return;
  g.selectedEdgeId=id;g.selection.clear();g.selectedId="";renderGraph();renderGraphEdgeDetails(edge);
}

function renderGraphEdgeDetails(edge) {
  const g=graphState(),source=g.nodes.find(node=>node.id===edge.source),target=g.nodes.find(node=>node.id===edge.target);
  const trust=graphEdgeTrust(edge),items=trust==="verified"?graphEvidenceItems(edge):[];
  $("#graph-detail").innerHTML='<p class="eyebrow">RELATION INSPECTOR · 关系详情</p><span class="graph-trust-badge '+trust+'">'+graphTrustLabels[trust]+'</span><h3>'+escapeHTML(edge.label||graphRelationNames[edge.semantic]||edge.semantic)+'</h3><div class="graph-relation-endpoints"><span>'+escapeHTML(source?.name||edge.source)+'</span><span aria-hidden="true">↓</span><span>'+escapeHTML(target?.name||edge.target)+'</span></div><p class="muted">关系来源：'+escapeHTML(graphOriginLabels[edge.relation_origin]||'Wiki 导航关联')+'<br>核验状态：'+(trust==="verified"?'supported · 已核对来源与定位':trust==="derived"?'derived · 仅供导航':'pending_review · 不作为已核验事实')+'</p>'+
    (trust==="derived"?'<p class="graph-extracted-note">按共同知识对象计算的导航关系。'+escapeHTML((edge.shared_entities||[]).map(entity=>entity.name).join("、"))+'</p>':trust==="extracted"?'<p class="graph-extracted-note">尚无可核验来源。该连线不证明论文实际采用此方法、完成实验或存在因果关系。</p>':edge.relation_origin==="reference_match"?'<p class="muted">引用依据为参考文献中的'+(edge.citation_basis==="doi"?' DOI':'完整题名')+'匹配。</p>':'<p class="muted">可点击片段核查论文的表述与上下文。</p>')+
    '<div class="detail-section"><h3>关系的原文证据 <small>'+items.length+'</small></h3>'+(items.map(graphEvidenceMarkup).join('')||'<p class="muted">没有可发布的关系级证据，不补造引文。</p>')+'</div><div class="settings-actions">'+
    (source?'<button class="secondary" data-relation-node="'+escapeHTML(source.id)+'">查看来源对象</button>':'')+
    (target?'<button class="secondary" data-relation-node="'+escapeHTML(target.id)+'">查看目标对象</button>':'')+
    (source?.page_id?'<button class="secondary" data-relation-wiki="'+source.page_id+'">打开来源 Wiki ↗</button>':'')+'</div>';
  $$('[data-relation-node]',$("#graph-detail")).forEach(button=>button.addEventListener("click",()=>selectGraphNode(button.dataset.relationNode)));
  $$('[data-relation-wiki]',$("#graph-detail")).forEach(button=>button.addEventListener("click",()=>goToWikiPage(Number(button.dataset.relationWiki),source?.original_name||source?.name||'')));
}

function graphViewport(host=$("#graph-canvas")) {
  const d=state.graph.dimensions,box=host.getBoundingClientRect();
  const factor=Math.min((box.width||d.viewportWidth||d.width)/d.width,(box.height||d.viewportHeight||d.height)/d.height);
  return {box,factor,left:((box.width||d.width)-d.width*factor)/2,top:((box.height||d.height)-d.height*factor)/2};
}

function graphWorldPoint(event) {
  const g=state.graph,d=g.dimensions,v=graphViewport(event.currentTarget);
  return {x:((event.clientX-v.box.left-v.left)/v.factor-g.panX-d.width/2)/g.scale+d.width/2,
    y:((event.clientY-v.box.top-v.top)/v.factor-g.panY-d.height/2)/g.scale+d.height/2};
}

function graphPixelPoint(p,host=$("#graph-g6")) {
  const g=state.graph,d=g.dimensions,v=graphViewport(host);
  return {x:v.left+(g.panX+d.width/2+(p.x-d.width/2)*g.scale)*v.factor,
    y:v.top+(g.panY+d.height/2+(p.y-d.height/2)*g.scale)*v.factor,k:v.factor*g.scale};
}

function graphMotionEnabled() {
  const g=state.graph;
  return g.motionPreference!=="fixed" && !g.motionMedia?.matches;
}

function graphDisplayPositions() {
  const g=state.graph;
  return g.motion?.positions() || g.positions;
}

function graphStopMotion() {
  const g=graphState();
  if(g.pointer)graphPointerUp({pointerId:g.pointer.pointerId,currentTarget:g.pointer.host,type:"pointercancel"});
  g.motion?.cancel();
  graphResetHover();
}

function bindGraphMotion() {
  const g=graphState(),button=$("#graph-motion-toggle");
  g.motionMedia=window.matchMedia?.("(prefers-reduced-motion: reduce)");
  const key="researchwiki.map.motion";
  try{g.motionPreference=localStorage.getItem(key);}catch(_){}
  function apply() {
    const enabled=graphMotionEnabled();
    $("#graph-workbench").setAttribute("data-motion",enabled?"dynamic":"fixed");
    if(button){
      button.setAttribute("aria-pressed",String(enabled));
      button.textContent=enabled?"动态布局":"固定布局";
      button.disabled=Boolean(g.motionMedia?.matches);
      button.title=button.disabled?"已跟随系统的减少动态效果设置":enabled?"切换到固定布局":"启用弹性布局过渡";
    }
    g.motion?.setEnabled(enabled);
    if(g.positions && state.activeView==="graph")renderGraph();
  }
  button?.addEventListener("click",()=>{
    g.motionPreference=graphMotionEnabled()?"fixed":"dynamic";
    try{localStorage.setItem(key,g.motionPreference);}catch(_){}
    apply();
  });
  g.motionMedia?.addEventListener?.("change",apply);
  document.addEventListener("visibilitychange",()=>{
    if(document.hidden)graphStopMotion();
    else if(state.activeView==="graph" && g.positions)renderGraph();
  });
  apply();
}

function graphSyncMotion(nodes,edges) {
  const g=graphState();
  if(!window.ResearchMapMotion)return;
  if(!g.motion){
    g.motion=window.ResearchMapMotion.create({onFrame:refreshGraphGeometry});
    g.motion.setEnabled(graphMotionEnabled());
  }
  // Full renders may change filters without changing the saved layout.
  const key=g.layoutLibrary+":"+g.layoutScope,previous=g.motionView;
  if(!previous || previous.base!==g.positions || previous.key!==key ||
     previous.pins!==g.pinned || previous.edges.length!==edges.length || edges.some((e,i)=>e!==previous.edges[i]) ||
     previous.nodes.length!==nodes.length || nodes.some((n,i)=>n!==previous.nodes[i])){
    const view={key,base:g.positions,pins:g.pinned,nodes,edges};
    g.motionView=view;
    const active=(!state.activeView || state.activeView==="graph") && !document.hidden && nodes.length>0 && !g.motionRestore;
    g.motion.scene({key,positions:g.positions,edges:edges.filter(e=>graphEdgeTrust(e)!=="derived"),
      communities:g.communities,center:g.center,pinned:g.pinned,visibleIds:new Set(nodes.map(n=>n.id)),animate:Boolean(active)});
    g.motionRestore=false;
  }
}

function graphSnapshot() {
  const g=graphState();
  return {positions:[...(g.positions||new Map())].map(([id,p])=>[id,{...p}]),pinned:[...g.pinned],hidden:[...g.hidden],dimensions:{...g.dimensions}};
}

function graphRecord(before) {
  const g=graphState();if(JSON.stringify(before)===JSON.stringify(graphSnapshot()))return;
  g.undo.push(before);if(g.undo.length>40)g.undo.shift();g.redo=[];graphSave();
}

function graphHistory(redo=false) {
  const g=graphState(),from=redo?g.redo:g.undo,to=redo?g.undo:g.redo;
  if(!from.length)return;
  g.motion?.cancel();g.motionRestore=true;
  to.push(graphSnapshot());const value=from.pop();
  g.positions=new Map(value.positions);g.dimensions=value.dimensions;g.pinned=new Set(value.pinned);g.hidden=new Set(value.hidden);
  g.layout=null;renderGraph();graphUpdateDetails();graphSave();
}

function graphSave() {
  const g=graphState();if(!g.storageKey||!g.positions)return;
  try {localStorage.setItem(g.storageKey,JSON.stringify({scope:g.layoutScope,signature:g.topology,dimensions:{width:g.dimensions.width,height:g.dimensions.height},positions:[...g.positions],pinned:[...g.pinned]}));}catch(_){}
}

function graphSelect(ids,add=false) {
  const g=graphState(),visible=new Set(visibleResearchGraph().nodes.map(n=>n.id));
  g.selectedEdgeId="";
  if(!add)g.selection.clear();
  ids.forEach(id=>{if(visible.has(id))g.selection.add(id);});
  g.selectedId=g.selection.size===1?[...g.selection][0]:"";
  renderGraph();graphUpdateDetails();
}

function graphNeighbors() {
  const g=graphState(),ids=new Set(g.selection),{edges}=visibleResearchGraph();
  if(!ids.size&&g.selectedId)ids.add(g.selectedId);
  // Expand the original selection once, never recursively through shared nodes.
  const result=new Set(ids);
  edges.forEach(e=>{if(ids.has(e.source)||ids.has(e.target)){result.add(e.source);result.add(e.target);}});
  graphSelect([...result]);
}

function graphUpdateDetails() {
  const g=graphState();
  if(g.selectedEdgeId){const edge=visibleResearchGraph().edges.find(item=>item.id===g.selectedEdgeId);if(edge){renderGraphEdgeDetails(edge);return;}g.selectedEdgeId="";}
  if(g.selection.size===1){selectGraphNode([...g.selection][0],true);return;}
  if(!g.selection.size)return;
  const selected=visibleResearchGraph().nodes.filter(n=>g.selection.has(n.id));
  const counts=Object.entries(graphTypeNames).map(([type,name])=>`${name} ${selected.filter(n=>n.type===type).length}`).join(" · ");
  $("#graph-detail").innerHTML=`<p class="eyebrow">多选操作</p><h3>已选 ${selected.length} 个对象</h3><p class="muted">${escapeHTML(counts)}</p><p class="muted">拖动任意已选节点，整组选区一起移动。固定节点保持原位。</p><div class="graph-selected-list">${selected.map(n=>`<p>${escapeHTML(n.name)}${g.pinned.has(n.id)?" · 已固定":""}</p>`).join("")}</div>`;
}

function graphAction(action) {
  const g=graphState();
  if(action==="undo"||action==="redo"){graphHistory(action==="redo");return;}
  if(action==="pan"||action==="box"){g.mode=action;renderGraph();return;}
  if(action==="clear"){graphSelect([]);return;}
  if(action==="neighbors"){graphNeighbors();return;}
  if(action==="fit"||action==="focus"){graphFit(action==="focus");return;}
  if(action==="restore"){
    const before=graphSnapshot();g.hidden.clear();renderGraph();graphRecord(before);return;
  }
  if(action==="layout"){
    const before=graphSnapshot();g.relayout=true;g.relayoutPrevious=g.positions;g.positions=null;g.layout=null;
    renderGraph();graphFit(false);graphRecord(before);return;
  }
  if(!g.selection.size)return toast("请先选择节点，可按 Ctrl/Cmd 多选或按 Shift 框选");
  const before=graphSnapshot();
  if(action==="pin"){
    g.motion?.cancel();
    g.pinned=new Set(g.pinned);
    const release=[...g.selection].every(id=>g.pinned.has(id));
    g.selection.forEach(id=>release?g.pinned.delete(id):g.pinned.add(id));
  }
  if(action==="hide"){g.selection.forEach(id=>g.hidden.add(id));g.selection.clear();g.selectedId="";}
  renderGraph();graphUpdateDetails();graphRecord(before);
}

function graphFit(selected=false) {
  const g=graphState(),nodes=visibleResearchGraph().nodes.filter(n=>!selected||g.selection.has(n.id));
  if(!nodes.length)return toast(selected?"请先选择节点":"当前没有可显示的节点");
  const ps=nodes.map(n=>g.positions.get(n.id)),d=g.dimensions;
  const left=Math.min(...ps.map(p=>p.x-p.w/2))-35,right=Math.max(...ps.map(p=>p.x+p.w/2))+35;
  const top=Math.min(...ps.map(p=>p.y-p.r))-35,bottom=Math.max(...ps.map(p=>p.y+p.r+36))+35;
  const bounds=graphScaleBounds();
  g.scale=Math.max(bounds.min,Math.min(selected?bounds.focusMax:bounds.fitMax,Math.min(d.width/(right-left),d.height/(bottom-top))*.9));
  g.panX=(d.width/2-(left+right)/2)*g.scale;g.panY=(d.height/2-(top+bottom)/2)*g.scale;renderGraph();
}

function graphScaleBounds() {
  const g=graphState(),d=g.dimensions||{},host=g.renderer==="g6"?$("#graph-g6"):$("#graph-canvas");
  const width=d.viewportWidth||host.clientWidth||d.width||1,height=d.viewportHeight||host.clientHeight||d.height||1;
  // A large cached world is scaled down by the SVG viewport before our zoom.
  // Keep limits in screen-space so a focused subset remains readable.
  const worldFactor=Math.max(1,(d.width||width)/width,(d.height||height)/height);
  return {min:.08,max:8*worldFactor,fitMax:1.8*worldFactor,focusMax:3*worldFactor};
}

function graphZoom(multiplier,event) {
  const g=graphState(),d=g.dimensions;
  const anchor=event?graphWorldPoint(event):{x:d.width/2-g.panX/g.scale,y:d.height/2-g.panY/g.scale};
  const bounds=graphScaleBounds(),next=Math.max(bounds.min,Math.min(bounds.max,g.scale*multiplier));
  g.panX+=(anchor.x-d.width/2)*(g.scale-next);g.panY+=(anchor.y-d.height/2)*(g.scale-next);g.scale=next;
  renderGraph();
}

function graphHit(event,point) {
  const dom=event.target.closest?.('[data-graph-node]');if(dom)return dom.dataset.graphNode;
  if(state.graph.renderer!=="g6")return "";
  const nodes=visibleResearchGraph().nodes,positions=graphDisplayPositions();
  for(let i=nodes.length-1;i>=0;i--){
    const p=positions.get(nodes[i].id),dx=point.x-p.x,dy=point.y-p.y,distance=Math.hypot(dx,dy);
    if(!distance||distance<=graphNodeBoundary(p,dx/distance,dy/distance)+3)return nodes[i].id;
  }
  return "";
}

function graphPointerDown(event) {
  if(event.button!==undefined&&event.button!==0)return;
  const g=graphState();if(g.pointer)return;
  const point=graphWorldPoint(event),id=graphHit(event,point),add=!!(event.ctrlKey||event.metaKey);
  const edgeId=!id&&!g.space&&!event.shiftKey?graphEdgeHit(event,point):"";
  const box=!id&&!edgeId&&!g.space&&(event.shiftKey||g.mode==="box");
  g.pointer={pointerId:event.pointerId,nodeId:id,edgeId,startX:event.clientX,startY:event.clientY,lastX:event.clientX,lastY:event.clientY,
    start:point,last:point,box,add,pan:!!g.space||(!id&&!box),moved:false,before:graphSnapshot(),initialSelection:new Set(g.selection),host:event.currentTarget};
  if(id && !g.space && !g.pinned.has(id)){
    const shown=graphDisplayPositions();
    const group=g.selection.has(id)||add?new Set([...g.selection,id]):[id];
    g.pointer.origins=new Map();
    for(const member of group){
      const pos=shown.get(member);
      if(pos && !g.pinned.has(member))g.pointer.origins.set(member,{x:pos.x,y:pos.y});
    }
  }
  g.dragging=true;event.currentTarget.setPointerCapture?.(event.pointerId);event.currentTarget.focus?.({preventScroll:true});
  if(id&&g.pinned.has(id))toast("此节点已固定，可先解除固定");
}

function graphPointerMove(event) {
  const g=graphState(),p=g.pointer;if(!p||event.pointerId!==p.pointerId)return;
  if(Math.hypot(event.clientX-p.startX,event.clientY-p.startY)>4)p.moved=true;
  if(!p.moved)return;
  const point=graphWorldPoint(event),v=graphViewport(event.currentTarget);
  if(p.box){
    p.end=point;
    const overlay=$("#graph-brush");
    if(overlay){const a=graphPixelPoint(p.start,event.currentTarget),b=graphPixelPoint(point,event.currentTarget);
      overlay.classList.remove("hidden");Object.assign(overlay.style,{left:Math.min(a.x,b.x)+"px",top:Math.min(a.y,b.y)+"px",width:Math.abs(a.x-b.x)+"px",height:Math.abs(a.y-b.y)+"px"});}
  }else if(p.nodeId&&!p.pan){
    if(g.pinned.has(p.nodeId)||!p.origins)return;
    if(!g.selection.has(p.nodeId)){g.selection=p.add?new Set([...g.selection,p.nodeId]):new Set([p.nodeId]);g.selectedId=p.nodeId;renderGraph();}
    if(!p.dragStarted){g.motion?.beginDrag(p.origins.keys(),g.pinned);p.dragStarted=true;}
    const dx=point.x-p.start.x,dy=point.y-p.start.y;
    for(const [id,origin] of p.origins){
      if(g.pinned.has(id))continue;
      const pos=g.positions.get(id);pos.x=origin.x+dx;pos.y=origin.y+dy;
    }
    g.motion?.drag(p.origins.keys(),dx,dy,g.pinned);
    p.last=point;refreshGraphGeometry();
  }else{
    g.panX+=(event.clientX-p.lastX)/v.factor;g.panY+=(event.clientY-p.lastY)/v.factor;
    if(g.renderer==="g6")graphG6Paint();else $("#graph-stage")?.setAttribute("transform",graphTransform());
    $("#graph-region-stage")?.setAttribute("transform",graphTransform());
  }
  p.lastX=event.clientX;p.lastY=event.clientY;graphMiniMap();
}

function graphPointerUp(event) {
  const g=graphState(),p=g.pointer;if(!p||event.pointerId!==p.pointerId)return;
  g.pointer=null;g.dragging=false;event.currentTarget.releasePointerCapture?.(event.pointerId);
  $("#graph-brush")?.classList.add("hidden");
  if(event.type==="pointercancel"){
    g.motion?.cancel();g.motionRestore=true;
    g.positions=new Map(p.before.positions);g.selection=p.initialSelection;g.selectedId=g.selection.size===1?[...g.selection][0]:"";g.layout=null;renderGraph();graphUpdateDetails();return;
  }
  if(p.box&&p.moved){
    const end=p.end||p.start,l=Math.min(p.start.x,end.x),r=Math.max(p.start.x,end.x),t=Math.min(p.start.y,end.y),b=Math.max(p.start.y,end.y);
    const shown=graphDisplayPositions();
    graphSelect(visibleResearchGraph().nodes.filter(n=>{const q=shown.get(n.id);return q.x>=l&&q.x<=r&&q.y>=t&&q.y<=b;}).map(n=>n.id),p.add);
  }else if(p.moved){
    if(p.dragStarted){g.motion?.release();graphRecord(p.before);}
    renderGraph();graphUpdateDetails();
  }else if(p.nodeId){
    if(p.add){const ids=new Set(g.selection);ids.has(p.nodeId)?ids.delete(p.nodeId):ids.add(p.nodeId);graphSelect([...ids]);}
    else graphSelect([p.nodeId]);
  }else if(p.edgeId)selectGraphEdge(p.edgeId);
  else graphSelect([]);
}

function graphMiniMap() {
  const g=graphState(),el=$("#graph-minimap");if(!el||!g.positions||!g.dimensions)return;
  const {nodes}=visibleResearchGraph();if(!nodes.length){el.innerHTML="";return;}
  const d=g.dimensions,ps=nodes.map(n=>g.positions.get(n.id));
  if(ps.some(p=>!p))return;
  const left=Math.min(0,...ps.map(p=>p.x-30)),top=Math.min(0,...ps.map(p=>p.y-30));
  const width=Math.max(d.width,...ps.map(p=>p.x+30))-left,height=Math.max(d.height,...ps.map(p=>p.y+50))-top;
  const vx=d.width/2-d.width/(2*g.scale)-g.panX/g.scale,vy=d.height/2-d.height/(2*g.scale)-g.panY/g.scale;
  el.setAttribute("viewBox",`${left} ${top} ${width} ${height}`);
  el.innerHTML=nodes.map(n=>{const p=g.positions.get(n.id);return `<circle cx="${p.x}" cy="${p.y}" r="${Math.max(8,width/130)}" fill="${graphColors[n.type]||'#8796a5'}"/>`;}).join("")+`<rect x="${vx}" y="${vy}" width="${d.width/g.scale}" height="${d.height/g.scale}" fill="#397d7815" stroke="#397d78" stroke-width="${width/160}"/>`;
  g.miniBounds={left,top,width,height};
}

function graphToolbar() {
  const g=graphState();
  $("#graph-selection-count")?.replaceChildren?.(`已选 ${g.selection.size} 个对象`);
  const count=$("#graph-selection-count");if(count)count.textContent=`已选 ${g.selection.size} 个对象`;
  $$('[data-graph-action]').forEach(el=>{const a=el.dataset.graphAction;
    if(a==="pan"||a==="box"){el.classList.toggle("active",g.mode===a);el.setAttribute("aria-pressed",String(g.mode===a));}
    if(a==="undo")el.disabled=!g.undo.length;if(a==="redo")el.disabled=!g.redo.length;
    if(["focus","pin","hide","neighbors","clear"].includes(a))el.disabled=!g.selection.size;
    if(a==="pin")el.textContent=g.selection.size&&[...g.selection].every(id=>g.pinned.has(id))?"解除固定":"固定选中";
  });
  graphMiniMap();
}

function graphKeyboard(event) {
  if(state.graph.mapOptions?.mode==="timeline")return;
  const target=event.target;if(target?.matches?.('input,textarea,select,[contenteditable="true"]'))return;
  const root=$("#view-graph");if(root?.contains&&!root.contains(target))return;
  const g=graphState(),key=event.key.toLowerCase(),mod=event.ctrlKey||event.metaKey;
  if(key===" "){event.preventDefault();g.space=event.type!=="keyup";return;}
  if(event.type==="keyup")return;
  if(key==="escape"){
    if(g.pointer){graphPointerUp({...g.pointer, pointerId:g.pointer.pointerId,currentTarget:g.pointer.host,type:"pointercancel"});}
    else graphSelect([]);event.preventDefault();return;
  }
  if(mod&&key==="a"){event.preventDefault();graphSelect(visibleResearchGraph().nodes.map(n=>n.id));}
  if(mod&&(key==="z"||key==="y")){event.preventDefault();graphHistory(key==="y"||event.shiftKey);}
  if(!mod&&key==="v")graphAction("pan");if(!mod&&key==="b")graphAction("box");
}

// Hover previews use the visible topology; the reader and persistent selection stay independent.
function graphHoverNeighborhood(id,nodes,edges) {
  if(!id||!nodes.some(n=>n.id===id))return null;
  const peers=new Set(),incident=new Set();
  for(const edge of edges){
    if(edge.source!==id&&edge.target!==id)continue;
    incident.add(edge.id);peers.add(edge.source===id?edge.target:edge.source);
  }
  const ranked=nodes.filter(n=>peers.has(n.id)).sort((a,b)=>
    Number(b.type==="PAPER")-Number(a.type==="PAPER")||a.id.localeCompare(b.id));
  const captions=new Set([id,...ranked.slice(0,10).map(n=>n.id)]);
  return {id,peers,incident,captions};
}

function graphPaintSvgHover(svg,focus) {
  for(const el of $$('[data-graph-node]',svg)){
    const id=el.dataset.graphNode;
    el.classList.toggle("peek-center",focus?.id===id);
    el.classList.toggle("peek-peer",!!focus?.peers.has(id));
    el.classList.toggle("peek-caption",!!focus?.captions.has(id));
    el.classList.toggle("peek-muted",!!focus&&focus.id!==id&&!focus.peers.has(id));
  }
  for(const el of $$('[data-graph-edge]',svg)){
    el.classList.toggle("peek-edge",!!focus?.incident.has(el.dataset.graphEdge));
    el.classList.toggle("peek-muted",!!focus&&!focus.incident.has(el.dataset.graphEdge)&&el.dataset.graphEdge!==graphState().selectedEdgeId);
  }
}

function graphResetHover() {
  const g=graphState();
  g.hoverId="";g.focusNodeId="";g.pointerNodeId="";
  if(g.renderer==="g6")graphPaintG6Hover(g.g6,null,false);
  else graphPaintSvgHover($("#graph-canvas"),null);
}

function graphPreviewNode(id,keyboard=false) {
  const g=graphState();
  if(g.pointer&&id)return;
  if(keyboard)g.focusNodeId=id;else g.pointerNodeId=id;
  const next=g.focusNodeId||g.pointerNodeId||"";
  if(next===g.hoverId)return;
  g.hoverId=next;
  const {nodes,edges}=visibleResearchGraph(),focus=graphHoverNeighborhood(next,nodes,edges);
  if(g.renderer==="g6")graphPaintG6Hover(g.g6,focus,true);
  else graphPaintSvgHover($("#graph-canvas"),focus);
}

function bindGraphPreview() {
  const svg=$("#graph-canvas"),host=$("#graph-g6");
  const idOf=el=>el?.closest?.("[data-graph-node]")?.dataset?.graphNode||"";
  svg.addEventListener("pointerover",e=>{if(e.pointerType!=="touch")graphPreviewNode(idOf(e.target));});
  svg.addEventListener("pointerout",e=>{if(e.pointerType!=="touch")graphPreviewNode(idOf(e.relatedTarget));});
  svg.addEventListener("focusin",e=>graphPreviewNode(idOf(e.target),true));
  svg.addEventListener("focusout",e=>graphPreviewNode(idOf(e.relatedTarget),true));
  host.addEventListener("pointerleave",()=>graphPreviewNode(""));
  host.addEventListener("blur",()=>graphPreviewNode("",true));
  host.setAttribute("aria-label","G6 科研关系图，左右方向键浏览节点，回车阅读");
  host.addEventListener("keydown",event=>{
    if(event.altKey||event.ctrlKey||event.metaKey||event.shiftKey)return;
    const g=graphState();
    if(event.key==="Enter"&&g.focusNodeId){
      event.preventDefault();graphSelect([g.focusNodeId]);return;
    }
    if(!["ArrowLeft","ArrowRight"].includes(event.key))return;
    const {nodes}=visibleResearchGraph();if(!nodes.length)return;
    event.preventDefault();
    const direction=event.key==="ArrowRight"?1:-1,index=nodes.findIndex(n=>n.id===g.focusNodeId);
    const next=nodes[index<0?(direction>0?0:nodes.length-1):(index+direction+nodes.length)%nodes.length];
    graphPreviewNode(next.id,true);
    host.setAttribute("aria-label",(graphTypeNames[next.type]||next.type)+" "+next.name+"，左右键切换，回车阅读");
  });
}

function bindGraphTools() {
  bindGraphPreview();
  bindGraphMotion();
  for(const host of [$("#graph-canvas"),$("#graph-g6")]){
    host.addEventListener("pointerdown",graphPointerDown);host.addEventListener("pointermove",graphPointerMove);
    host.addEventListener("pointerup",graphPointerUp);host.addEventListener("pointercancel",graphPointerUp);
    host.addEventListener("wheel",event=>{if(!event.ctrlKey&&!event.metaKey)return;event.preventDefault();graphZoom(event.deltaY<0?1.12:1/1.12,event);},{passive:false});
  }
  $$('[data-graph-action]').forEach(el=>el.addEventListener("click",()=>graphAction(el.dataset.graphAction)));
  $("#graph-fullscreen")?.addEventListener("click",async()=>{
    try {
      if(document.fullscreenElement)await document.exitFullscreen();
      else await $("#graph-workbench").requestFullscreen();
      $(".graph-layout-tools").open=false;
    } catch { toast("当前浏览器不支持全屏"); }
  });
  document.addEventListener("fullscreenchange",()=>{state.graph.g6?.resize?.();renderGraph();});
  document.addEventListener("keydown",graphKeyboard);document.addEventListener("keyup",graphKeyboard);
  window.addEventListener("blur",()=>{graphState().space=false;const p=state.graph.pointer;if(p)graphPointerUp({pointerId:p.pointerId,currentTarget:p.host,type:"pointercancel"});});
  $("#graph-minimap")?.addEventListener("click",event=>{
    const g=graphState(),b=g.miniBounds;if(!b)return;
    const box=event.currentTarget.getBoundingClientRect(),k=Math.min(box.width/b.width,box.height/b.height);
    const x=b.left+(event.clientX-box.left-(box.width-b.width*k)/2)/k,y=b.top+(event.clientY-box.top-(box.height-b.height*k)/2)/k;
    g.panX=(g.dimensions.width/2-x)*g.scale;g.panY=(g.dimensions.height/2-y)*g.scale;renderGraph();
  });
  $("#graph-search")?.addEventListener("keydown",event=>{if(event.key!=="Enter")return;event.preventDefault();const q=event.currentTarget.value.trim().toLocaleLowerCase();if(!q)return;
    const nodes=visibleResearchGraph().nodes.filter(n=>graphNodeMatches(n,q));if(!nodes.length)return toast("当前筛选下未找到对象；可调整类型与关系筛选");graphSelect(nodes.map(n=>n.id));graphFit(true);});
}

function graphLayoutBounds(points) {
  let left=Infinity, right=-Infinity, top=Infinity, bottom=-Infinity;
  for(const p of points){
    left=Math.min(left,p.x-p.w/2); right=Math.max(right,p.x+p.w/2);
    top=Math.min(top,p.y-p.h/2); bottom=Math.max(bottom,p.y+p.h/2);
  }
  return left===Infinity?{left:0,right:0,top:0,bottom:0}:{left,right,top,bottom};
}

// Place the label and glyph together. The spatial buckets keep collision tests local.
function graphLayoutSlots() {
  const buckets=new Map(),cell=128;
  function visit(p,fn){
    for(let i=Math.floor((p.x-p.w/2-3)/cell);i<=Math.floor((p.x+p.w/2+3)/cell);i++){
      for(let j=Math.floor((p.y-p.h/2-3)/cell);j<=Math.floor((p.y+p.h/2+3)/cell);j++){
        fn(i+","+j);
      }
    }
  }
  function occupy(p){
    visit(p,key=>{
      if(!buckets.has(key))buckets.set(key,[]);
      buckets.get(key).push(p);
    });
  }
  function free(p){
    let available=true;
    visit(p,key=>{
      if(available && (buckets.get(key)||[]).some(other=>
        Math.abs(p.x-other.x)<(p.w+other.w)/2+4 && Math.abs(p.y-other.y)<(p.h+other.h)/2+4))available=false;
    });
    return available;
  }
  return {occupy,place(p,x,y,inView=false){
    const test=(dx,dy)=>{
      p.x=inView?Math.max(p.w/2+12,x+dx):x+dx;
      p.y=inView?Math.max(p.h/2+12,y+dy):y+dy;
      if(!free(p))return false;
      occupy(p);return true;
    };
    if(test(0,0))return;
    for(let ring=1;;ring++){
      const steps=ring*8;
      for(let i=0;i<steps;i++){
        const angle=i*2*Math.PI/steps+ring*2.39996;
        if(test(Math.cos(angle)*ring*54,Math.sin(angle)*ring*45))return;
      }
    }
  }};
}

function graphCommunityPositions(points,neighbors,communities,viewport) {
  const owners=new Map(), groups=[], bridges=[], assigned=new Set();
  const stableOrder=communities.slice().sort((a,b)=>(a.layout_slot??0)-(b.layout_slot??0));
  for(const c of stableOrder){
    const ids=(c.node_ids||[]).filter(id=>points.has(id));
    if(!ids.length)continue;
    const group={id:c.id,points:[],center:null};
    for(const id of ids){
      if(!owners.has(id))owners.set(id,[]);
      owners.get(id).push(group);
    }
    groups.push(group);
  }
  for(const [id,members] of owners){
    const p=points.get(id);
    p.communityCount=members.length;
    p.communityKey=members.map(group=>group.id).sort().join("|");
    if(members.length===1)members[0].points.push(p);
    else bridges.push(p);
    assigned.add(id);
  }
  // Compute real connected components for papers outside the community partition.
  const isolated=[];
  for(const id of points.keys()){
    if(assigned.has(id))continue;
    const ids=[id];assigned.add(id);
    for(let i=0;i<ids.length;i++)for(const peer of neighbors.get(ids[i])){
      if(!assigned.has(peer)){assigned.add(peer);ids.push(peer);}
    }
    if(ids.length===1)isolated.push(points.get(id));
    else groups.push({points:ids.map(key=>points.get(key))});
  }
  if(isolated.length)groups.push({points:isolated});

  function sizeGroup(group){
    const ordered=group.points.sort((a,b)=>a.id.localeCompare(b.id));
    const papers=ordered.filter(p=>p.type==="PAPER");
    const spread=Math.max(72,Math.sqrt(ordered.length)*30);
    const slots=graphLayoutSlots(),placed=new Map();
    const rotation=papers.length ? (stableHash(papers[0].id)%110-55)*Math.PI/180 : 0;
    const maxDegree=Math.max(1,...papers.map(p=>neighbors.get(p.id).size));
    papers.forEach((p,i)=>{
      const angle=rotation+i*2*Math.PI/papers.length;
      // Leave more room for a paper with a dense local neighbourhood.
      const radius=papers.length>1 ? spread*(.88+.18*neighbors.get(p.id).size/maxDegree) : 0;
      slots.place(p,Math.cos(angle)*radius,Math.sin(angle)*radius);placed.set(p.id,p);
    });
    const counts=new Map();
    for(const p of ordered){
      if(placed.has(p.id))continue;
      const linked=[...neighbors.get(p.id)].filter(id=>placed.get(id)?.type==="PAPER").sort();
      const owner=linked.join("|"),i=counts.get(owner)||0;counts.set(owner,i+1);
      const x=linked.reduce((sum,id)=>sum+placed.get(id).x,0)/(linked.length||1);
      const y=linked.reduce((sum,id)=>sum+placed.get(id).y,0)/(linked.length||1);
      const phase=owner?stableHash(owner)%360*Math.PI/180:0;
      const angle=i*2.399963+phase,radius=linked.length===1?64+16*Math.sqrt(i):38*Math.sqrt(i);
      slots.place(p,x+Math.cos(angle)*radius,y+Math.sin(angle)*radius);
    }
    const b=graphLayoutBounds(ordered);
    Object.assign(group,{b,width:b.right-b.left+48,height:b.bottom-b.top+60});
  }
  const packed=groups.filter(group=>group.points.length);
  packed.forEach(sizeGroup);
  function rowsFor(shelf){
    const rows=[];
    for(const group of packed){
      let row=rows.at(-1);
      if(!row || row.width+group.width>shelf+0.01){
        row={items:[],width:0,height:0};rows.push(row);
      }
      row.items.push(group);row.width+=group.width;row.height=Math.max(row.height,group.height);
    }
    return rows;
  }
  // Try the actual single row, single column and intermediate shelves against this canvas.
  // An area estimate alone often stacks two comparable communities on a wide screen.
  const widest=Math.max(1,...packed.map(c=>c.width));
  const fullWidth=packed.reduce((sum,c)=>sum+c.width,0);
  let rows=[],best=Infinity;
  for(let i=0;i<=12;i++){
    const candidate=rowsFor(widest+(fullWidth-widest)*i/12);
    const width=Math.max(0,...candidate.map(row=>row.width))/viewport.width;
    const height=candidate.reduce((sum,row)=>sum+row.height,0)/viewport.height;
    const cost=Math.max(width,height);
    if(cost<=best){best=cost;rows=candidate;}
  }
  const occupied=graphLayoutSlots();
  let y=0;
  for(const row of rows){
    let x=-row.width/2;
    for(const group of row.items){
      const cx=x+group.width/2,cy=y+row.height/2;
      group.center={x:cx,y:cy};
      for(const p of group.points){
        p.x+=cx-(group.b.left+group.b.right)/2;p.y+=cy-(group.b.top+group.b.bottom)/2;
        occupied.occupy(p);
      }
      x+=group.width;
    }
    y+=row.height;
  }
  for(const p of bridges.sort((a,b)=>a.id.localeCompare(b.id))){
    const centers=owners.get(p.id).map(group=>group.center).filter(Boolean);
    const x=centers.reduce((sum,c)=>sum+c.x,0)/(centers.length||1);
    const y=centers.reduce((sum,c)=>sum+c.y,0)/(centers.length||1);
    occupied.place(p,x,y);
  }
}

function graphPaperPositions(points,neighbors,center) {
  const focus=points.get(center);
  if(!focus)return;
  focus.x=0;focus.y=0;
  const sectors=["METHOD","DATASET","TOPIC","PAPER"];
  const all=[...points.values()].filter(p=>p!==focus);
  let innerRadius=114;
  for(const direct of [true,false]){
    let outerRadius=innerRadius;
    sectors.forEach((type,sector)=>{
      const items=all.filter(p=>(p.type===type || (sector===2&&!sectors.includes(p.type))) &&
        (p.hop!=null?p.hop===1:neighbors.get(center).has(p.id))===direct);
      for(let offset=0,r=innerRadius;offset<items.length;r+=88){
        const capacity=Math.max(1,Math.floor(r*1.18/86));
        const row=items.slice(offset,offset+capacity);
        row.forEach((p,i)=>{
          const angle=sector*Math.PI/2+(i-(row.length-1)/2)*1.18/Math.max(1,row.length-1);
          p.x=Math.cos(angle)*r;p.y=Math.sin(angle)*r;
        });
        offset+=row.length;outerRadius=Math.max(outerRadius,r);
      }
    });
    innerRadius=outerRadius+110;
  }
}

function graphComparisonOwners(comparison) {
  const owners=new Map();
  for(const item of [...(comparison?.shared||[]),...(comparison?.partial||[]),...Object.values(comparison?.unique||{}).flat()]){
    owners.set(item.id,item.paper_ids);
  }
  return owners;
}

function graphComparePositions(points,neighbors,ownership,paperIds) {
  const papers=paperIds.filter(id=>points.has(id)),columns=new Map();
  const two=papers.length===2,step=172,rowLimit=9,columnGap=94;
  const sharedCount=[...ownership].filter(([id,owners])=>points.has(id)&&owners?.length===papers.length).length;
  const sharedColumns=Math.max(1,Math.ceil(sharedCount/rowLimit));
  const paperX=i=>(i-(papers.length-1)/2)*(two?264+(sharedColumns-1)*columnGap:step);
  papers.forEach((id,i)=>Object.assign(points.get(id),{x:paperX(i),y:0}));
  for(const p of points.values()){
    if(papers.includes(p.id))continue;
    const owners=(ownership.get(p.id)||[...neighbors.get(p.id)]).filter(id=>papers.includes(id));
    p.comparisonOwners=JSON.stringify(owners.slice().sort());
    let x=owners.reduce((v,id)=>v+paperX(papers.indexOf(id)),0)/(owners.length||1);
    if(two&&owners.length===1)x+=Math.sign(x)*136;
    if(!two)x=Math.round(x/(step/2))*step/2;
    const key=x+":"+(owners.length===1?"unique":"shared");
    if(!columns.has(key))columns.set(key,{x,unique:owners.length===1,items:[]});
    columns.get(key).items.push(p);
  }
  for(const {x,items,unique} of columns.values()){
    items.forEach((p,i)=>{
      if(two){
        const col=Math.floor(i/rowLimit),rows=Math.min(rowLimit,items.length-col*rowLimit);
        const offset=unique?Math.sign(x)*col:col-(Math.ceil(items.length/rowLimit)-1)/2;
        p.x=x+offset*columnGap;p.y=(i%rowLimit-(rows-1)/2)*55;
      }else{
        p.x=x;p.y=(unique?1:-1)*(72+i*54);
      }
    });
  }
}

function graphReadLayout(key,scope) {
  if(!key)return null;
  try{
    const saved=JSON.parse(localStorage.getItem(key));
    if(saved?.scope!==scope || !Number.isFinite(saved.dimensions?.width) || saved.dimensions.width<=0 ||
      !Number.isFinite(saved.dimensions?.height) || saved.dimensions.height<=0 ||
      !Array.isArray(saved.positions) || !Array.isArray(saved.pinned))return null;
    const entries=new Map(saved.positions);
    if(entries.size!==saved.positions.length || [...entries.values()].some(p=>
      !p || !["x","y","r","w","h"].every(key=>Number.isFinite(p[key]))))return null;
    return {signature:saved.signature,positions:entries,dimensions:saved.dimensions,pinned:new Set(saved.pinned)};
  }catch(_){return null;}
}

// Each pair is relative to the selected method: outgoing first, incoming second.
const methodRoles={
  BASED_ON:["基础架构与理论","以此为基础的方法"],
  HAS_COMPONENT:["组成机制","包含此组件的方法"],
  COMBINES_METHOD:["组合使用的技术","采用此技术的组合"],
  IMPROVES_METHOD:["改进的原方法","改进此方法的研究"],
  VARIANT_OF:["变体所属的方法","此方法的变体"],
  PROPOSES_METHOD:["提出的方法","提出该方法的论文"],
  USES_METHOD:["使用的方法","使用该方法的论文"],
  COMPARES_METHOD:["比较的方法","将其作为对照的论文"]
};

function graphMethodRole(edge,center) {
  const trust=graphEdgeTrust(edge);
  if(trust==="extracted")return "待核验关联";
  if(trust==="derived")return "派生导航";
  return methodRoles[edge.semantic]?.[edge.source===center?0:1] || edge.label || graphRelationNames[edge.semantic] || "其他原文关系";
}

function graphMethodPositions(points,links,center,viewport) {
  const slots=graphLayoutSlots(),roles=new Map();
  slots.occupy(points.get(center));
  for(const edge of links){
    if(edge.source!==center && edge.target!==center)continue;
    const peer=edge.source===center?edge.target:edge.source;
    if(!roles.has(peer))roles.set(peer,new Set());
    roles.get(peer).add(graphMethodRole(edge,center));
  }
  const order=["基础架构与理论","改进的原方法","变体所属的方法","组成机制","组合使用的技术",
    "提出该方法的论文","使用该方法的论文","将其作为对照的论文","以此为基础的方法","改进此方法的研究",
    "此方法的变体","包含此组件的方法","采用此技术的组合"];
  const groups=new Map();
  for(const point of points.values()){
    if(point.id===center)continue;
    const entries=roles.get(point.id);
    const group=order.find(key=>entries?.has(key))||[...(entries||[])].sort()[0]||"两跳邻居";
    point.methodGroup=group;
    if(!groups.has(group))groups.set(group,[]);
    groups.get(group).push(point);
  }
  const keys=[...order.filter(key=>groups.has(key)),...[...groups.keys()].filter(key=>!order.includes(key)).sort()];
  // Allocate adjacent angular sectors by group size. Neighbours of the same role stay together.
  const gap=groups.size>1?1:0;
  const total=[...groups.values()].reduce((sum,items)=>sum+items.length+gap,0);
  const spread=Math.min(340,Math.sqrt(total)*48);
  const rx=Math.max(125,spread,Math.min(viewport.width*.32,340));
  const ry=Math.max(105,spread*.77,Math.min(viewport.height*.25,240));
  let cursor=0;
  for(const key of keys){
    const group=groups.get(key);
    group.forEach((point,i)=>{
      const angle=-Math.PI+2*Math.PI*(cursor+i)/total;
      const extra=key==="两跳邻居"?80:0;
      slots.place(point,(rx+extra)*Math.cos(angle),(ry+extra)*Math.sin(angle));
    });
    cursor+=group.length+gap;
  }
}

function graphPositions(visible, edges) {
  const g=graphState(),svg=$("#graph-canvas"),host=g.renderer==="g6"?$("#graph-g6"):svg;
  const viewportWidth=Math.max(1,host.clientWidth||svg.clientWidth||920),mobile=viewportWidth<680;
  const viewportHeight=host.clientHeight||(mobile?460:600);
  const all=g.nodes.length?g.nodes:visible,links=(g.edges.length?g.edges:edges).filter(e=>graphEdgeTrust(e)!=="derived");
  const opts=g.mapOptions||{}, mode=opts.mode||(g.center==="__all__"?"global":"paper");
  const communities=mode==="global"?(g.communities||[]):[],papers=opts.papers||[];
  const ownership=mode==="compare"?graphComparisonOwners(g.comparison):new Map();
  const aspect=mode==="global"?(viewportWidth>=viewportHeight?"wide":"tall"):null;
  const scope=JSON.stringify([mode,g.center,opts.depth,opts.topic,opts.community,opts.yearMin,opts.yearMax,papers,aspect]);
  const topology=JSON.stringify([scope,all.map(n=>[n.id,n.type,n.linked_paper_count,n.hop]).sort(),links.map(e=>mode==="method"?[e.source,e.target,e.semantic,graphEdgeTrust(e)]:[e.source,e.target]).sort(),
    communities.map(c=>[c.id,c.node_ids]),[...ownership].sort(),
    ...(mode==="method"?[Math.round(viewportWidth/80),Math.round(viewportHeight/80)]:[])]);
  const library=state.libraryId||"session",sameScope=g.layoutLibrary===library&&g.layoutScope===scope;
  if(g.layoutLibrary!==undefined && g.layoutLibrary!==library){
    g.hidden.clear();g.selection.clear();g.selectedId="";
  }
  const key=state.libraryId?`researchwiki.map.v1:${state.libraryId}:${stableHash(scope)}`:null;
  if(!sameScope || g.topology!==topology || !g.positions){
    const previous=sameScope&&(g.positions||g.relayoutPrevious)?
      {signature:g.topology,positions:g.positions||g.relayoutPrevious,pinned:g.pinned,dimensions:g.dimensions}:graphReadLayout(key,scope);
    if(g.topology!==topology || !sameScope){g.undo=[];g.redo=[];}
    g.layoutLibrary=library;g.layoutScope=scope;g.storageKey=key;g.topology=topology;
    const ordered=all.slice().sort((a,b)=>a.id.localeCompare(b.id));
    const byId=new Map(ordered.map(n=>[n.id,n])),neighbors=new Map(ordered.map(n=>[n.id,new Set()]));
    for(const {source,target} of links)if(byId.has(source)&&byId.has(target)){
      neighbors.get(source).add(target);neighbors.get(target).add(source);
    }
    const points=new Map(ordered.map(n=>{
      const count=Number.isInteger(n.linked_paper_count)&&n.linked_paper_count>=0?n.linked_paper_count:
        [...neighbors.get(n.id)].filter(id=>byId.get(id).type==="PAPER").length;
      const paper=n.type==="PAPER",r=(paper?16:9)+Math.min(paper?3:5,Math.sqrt(count)*1.8);
      return [n.id,{id:n.id,type:n.type,hop:n.hop,r,w:paper?104:78,h:paper?46:40,x:0,y:0}];
    }));
    const exact=previous?.signature===topology && previous.positions.size===points.size &&
      [...previous.positions.keys()].every(id=>points.has(id));
    const growing=previous?.positions.size>0 && previous.positions.size<points.size &&
      [...previous.positions].every(([id,p])=>points.get(id)?.type===p.type);
    // At the overview cap, a newly imported paper can replace a visible object.
    // Keep the surviving community landmarks even when the page size is unchanged.
    const sharedPositions=previous ? [...previous.positions].filter(([id,p])=>points.get(id)?.type===p.type) : [];
    const preserve=growing || (mode==="global" && sharedPositions.length>0 &&
      (sharedPositions.length!==points.size || sharedPositions.length!==previous.positions.size) &&
      sharedPositions.length>=Math.min(points.size,previous.positions.size)*.5);
    g.pinned=new Set(exact||preserve||(mode==="method"&&previous)?[...previous.pinned].filter(id=>points.has(id)):[]);
    if(exact && !g.relayout){
      g.positions=previous.positions;g.dimensions={...previous.dimensions};
    }else{
      if(mode==="method" && points.has(g.center))graphMethodPositions(points,links,g.center,{width:viewportWidth,height:viewportHeight});
      else if(mode==="paper" && points.has(g.center))graphPaperPositions(points,neighbors,g.center);
      else if(mode==="compare")graphComparePositions(points,neighbors,ownership,papers);
      else graphCommunityPositions(points,neighbors,communities,{width:viewportWidth,height:viewportHeight});
      const b=graphLayoutBounds(points.values());
      const centered=mode==="paper"||mode==="compare"||mode==="method";
      const width=centered?2*Math.max(-b.left,b.right):b.right-b.left;
      const height=centered?2*Math.max(-b.top,b.bottom):b.bottom-b.top;
      const factor=Math.max(1,(width+64)/viewportWidth,(height+(communities.length?130:64))/viewportHeight);
      const d={width:Math.ceil(viewportWidth*factor),height:Math.ceil(viewportHeight*factor)};
      for(const p of points.values()){
        p.x+=d.width/2-(centered?0:(b.left+b.right)/2);
        p.y+=d.height/2-(centered?0:(b.top+b.bottom)/2);
      }
      // Append new knowledge around the existing reading map, including manually moved nodes.
      if(preserve || ((g.relayout||mode==="method")&&g.pinned.size)){
        const retained=new Set(g.pinned);
        if(preserve&&!g.relayout)for(const [id,old] of sharedPositions){
          const p=points.get(id);
          // A former single-community member can become a bridge when a new paper arrives.
          if((!old.communityKey || p.communityKey===old.communityKey) &&
            p.communityCount===old.communityCount && p.comparisonOwners===old.comparisonOwners &&
            p.hop===old.hop && p.methodGroup===old.methodGroup)retained.add(id);
        }
        const slots=graphLayoutSlots(),offsets=new Map();
        for(const id of retained){
          const p=points.get(id),old=previous.positions.get(id);
          offsets.set(id,{x:old.x-p.x,y:old.y-p.y});
          p.x=old.x;p.y=old.y;slots.occupy(p);
        }
        for(const p of points.values()){
          if(retained.has(p.id))continue;
          const peers=[...neighbors.get(p.id)].filter(id=>offsets.has(id));
          const dx=peers.reduce((n,id)=>n+offsets.get(id).x,0)/(peers.length||1);
          const dy=peers.reduce((n,id)=>n+offsets.get(id).y,0)/(peers.length||1);
          slots.place(p,p.x+dx,p.y+dy,true);
        }
        const bounds=graphLayoutBounds(points.values());
        d.width=Math.max(d.width,bounds.right+24);d.height=Math.max(d.height,bounds.bottom+27);
      }
      g.positions=points;g.dimensions=d;
    }
    g.relayout=false;g.relayoutPrevious=null;graphSave();
  }
  Object.assign(g.dimensions,{viewportWidth,viewportHeight,mobile,compact:visible.length>30});
  svg.setAttribute("viewBox",`0 0 ${g.dimensions.width} ${g.dimensions.height}`);
  g.layout={key:topology,positions:g.positions};return g.positions;
}

function visibleResearchGraph() {
  const graph=state.graph;
  const group=graphTopicGroups().find(item=>item.id===graph.topicId),members=group?new Set(group.node_ids):null;
  const category=graph.mapOptions?.mode!=="compare"&&graph.mapOptions?.methodCategory;
  const nodes=graph.nodes.filter(n=>graph.visibleTypes.has(n.type)&&!graphState().hidden.has(n.id)&&(!members||members.has(n.id))&&
    (!category||n.type!=="METHOD"||graphMethodCategory(n)===category));
  const ids=new Set(nodes.map(n=>n.id));
  const kind=$("#graph-edge-filter").value;
  const trustFilter=$("#graph-trust-filter")?.value||"";
  const includeExtracted=$("#graph-show-extracted")?.checked!==false;
  const includeDerived=$("#graph-show-derived")?.checked===true||trustFilter==="derived";
  const edges=graph.edges.filter(e=>{const trust=graphEdgeTrust(e);return ids.has(e.source)&&ids.has(e.target)&&(!kind||e.semantic===kind)&&
    (!trustFilter||trust===trustFilter)&&(includeExtracted||trust!=="extracted")&&(includeDerived||trust!=="derived");});
  // In the existing-relations view, keep only endpoints of visible edges.
  // Apply type/relation filters first so they cannot leave orphan nodes behind.
  const connected=new Set(edges.flatMap(edge=>[edge.source,edge.target]));
  return {nodes:includeExtracted?nodes:nodes.filter(node=>connected.has(node.id)),edges};
}

function refreshGraphFilter() {
  renderGraph();
  graphUpdateDetails();
}

function graphMessage(title, description, error=false) {
  const box=$("#graph-empty-status"); if(!box)return;
  box.innerHTML='<span class="graph-empty-symbol" aria-hidden="true">'+(error?"!":"↗")+'</span><strong>'+escapeHTML(title)+'</strong><p>'+escapeHTML(description)+'</p>';
  box.classList.remove("hidden");
}

function graphEdgeLanes(edges) {
  const pairs=new Map(),lanes=new Map();
  for(const edge of edges){
    const pair=JSON.stringify([edge.source,edge.target].sort());
    if(!pairs.has(pair))pairs.set(pair,[]);
    pairs.get(pair).push(edge);
  }
  for(const group of pairs.values()){
    group.sort((a,b)=>a.id.localeCompare(b.id));
    group.forEach((edge,index)=>{
      const direction=edge.source<=edge.target?1:-1;
      lanes.set(edge.id,(index-(group.length-1)/2)*direction*46);
    });
  }
  return lanes;
}

const graphGlyphShapes={PAPER:"rect",METHOD:"diamond",DATASET:"hexagon",TOPIC:"circle"};

function graphNodeBoundary(position,ux,uy) {
  const x=Math.abs(ux),y=Math.abs(uy),r=position.r;
  if(position.type==="METHOD")return r/(x+y||1);
  if(position.type==="PAPER")return r/Math.max(x,y,.001);
  if(position.type==="DATASET")return r/Math.max(2*x/Math.sqrt(3),y+x/Math.sqrt(3),.001);
  return r;
}

function graphEdgeGeometry(a,b,offset=0) {
  const dx=b.x-a.x,dy=b.y-a.y,len=Math.hypot(dx,dy)||1;
  const ux=dx/len,uy=dy/len;
  const source=graphNodeBoundary(a,ux,uy),target=graphNodeBoundary(b,ux,uy);
  const s={x:a.x+ux*source,y:a.y+uy*source},t={x:b.x-ux*target,y:b.y-uy*target};
  const cx=(s.x+t.x)/2-uy*offset,cy=(s.y+t.y)/2+ux*offset;
  return {path:`M ${s.x} ${s.y} Q ${cx} ${cy} ${t.x} ${t.y}`,x:(s.x+2*cx+t.x)/4,y:(s.y+2*cy+t.y)/4-6,s,t,c:{x:cx,y:cy}};
}

function graphDrawEdgeGeometry(edge,positions,lanes) {
  const a=positions.get(edge.source),b=positions.get(edge.target);
  const bend=state.graph.motion?.bend(edge,a,b)||0;
  return graphEdgeGeometry(a,b,(lanes.get(edge.id)||0)+bend);
}

function graphEdgeHit(event,point) {
  const dom=event.target.closest?.('[data-graph-edge]'),hitId=dom?.dataset?.graphEdge||"";
  const g=graphState();if(!g.positions||(!hitId&&g.renderer!=="g6"))return "";
  let {edges}=visibleResearchGraph();
  if(hitId){
    const hit=edges.find(e=>e.id===hitId);if(!hit)return "";
    edges=edges.filter(e=>(e.source===hit.source&&e.target===hit.target)||(e.source===hit.target&&e.target===hit.source));
    if(edges.length===1)return hitId;
  }
  const threshold=8/(graphViewport(event.currentTarget).factor*g.scale);
  const lanes=graphEdgeLanes(edges),positions=graphDisplayPositions();
  let closest=hitId,best=threshold;
  for(const edge of edges){
    const {s,c,t}=graphDrawEdgeGeometry(edge,positions,lanes);
    if(point.x<Math.min(s.x,c.x,t.x)-best||point.x>Math.max(s.x,c.x,t.x)+best||
       point.y<Math.min(s.y,c.y,t.y)-best||point.y>Math.max(s.y,c.y,t.y)+best)continue;
    const bent=Math.hypot(c.x-(s.x+t.x)/2,c.y-(s.y+t.y)/2)>.1;
    const steps=bent?24:1;
    let previous=s;
    for(let i=1;i<=steps;i++){
      const v=i/steps,u=1-v;
      const x=u*u*s.x+2*u*v*c.x+v*v*t.x,y=u*u*s.y+2*u*v*c.y+v*v*t.y;
      const dx=x-previous.x,dy=y-previous.y;
      const ratio=Math.max(0,Math.min(1,((point.x-previous.x)*dx+(point.y-previous.y)*dy)/(dx*dx+dy*dy||1)));
      const distance=Math.hypot(point.x-previous.x-ratio*dx,point.y-previous.y-ratio*dy);
      if(distance<best){best=distance;closest=edge.id;}
      previous={x,y};
    }
  }
  return closest;
}

function refreshGraphGeometry() {
  const g=state.graph,frame=g.geometryView,positions=graphDisplayPositions();
  if(!frame || !positions || (state.activeView && state.activeView!=="graph"))return;
  frame.lanes ||= graphEdgeLanes(frame.edges);
  if(g.renderer==="g6"){
    const instance=g.g6;if(!instance||!g.g6Ready)return;
    const origin=graphPixelPoint({x:0,y:0});
    instance.updateNodeData?.(frame.nodes.map(({id})=>{
      const p=positions.get(id);
      return {id,style:{x:origin.x+p.x*origin.k,y:origin.y+p.y*origin.k}};
    }));
    instance.updateEdgeData?.(frame.edges.map(edge=>{
      const {c}=graphDrawEdgeGeometry(edge,positions,frame.lanes);
      return {id:edge.id,style:{controlPoint:[origin.x+c.x*origin.k,origin.y+c.y*origin.k]}};
    }));
    graphRequestG6Draw(instance);
    return;
  }
  // Reuse the same SVG elements for the whole gesture or entrance, including keyboard focus.
  if(!frame.elements){
    const svg=$("#graph-canvas");
    frame.elements=$$('[data-graph-node]',svg);
    frame.edgeElements=new Map();
    for(const el of $$('[data-graph-edge]',svg)){
      const id=el.dataset.graphEdge;
      if(!frame.edgeElements.has(id))frame.edgeElements.set(id,[]);
      frame.edgeElements.get(id).push(el);
    }
  }
  for(const el of frame.elements){
    const p=positions.get(el.dataset.graphNode);if(!p)continue;
    const transform=`translate(${p.x} ${p.y})`;
    if(el.getAttribute("transform")!==transform)el.setAttribute("transform",transform);
  }
  for(const edge of frame.edges){
    const geometry=graphDrawEdgeGeometry(edge,positions,frame.lanes);
    for(const el of frame.edgeElements.get(edge.id)||[]){
      const path=el.tagName.toLowerCase()==="path",attribute=path?"d":"transform";
      const value=path?geometry.path:`translate(${geometry.x} ${geometry.y})`;
      if(el.getAttribute(attribute)!==value)el.setAttribute(attribute,value);
    }
  }
}

function graphNodeMatches(node, query) {
  const aliases=Array.isArray(node.aliases)?node.aliases:[];
  return [node.name,node.original_name,...aliases].some(value=>String(value||"").toLocaleLowerCase().includes(query));
}

function graphGlyph(type,r) {
  if(type==="PAPER")return `<rect class="graph-node-core" x="${-r}" y="${-r}" width="${2*r}" height="${2*r}" rx="${r*.3}"/>`;
  if(type==="METHOD")return `<path class="graph-node-core" d="M 0 ${-r} L ${r} 0 0 ${r} ${-r} 0 Z"/>`;
  if(type==="DATASET"){
    const w=r*Math.sqrt(3)/2;
    return `<polygon class="graph-node-core" points="0,${-r} ${w},${-r/2} ${w},${r/2} 0,${r} ${-w},${r/2} ${-w},${-r/2}"/>`;
  }
  return `<circle class="graph-node-core" r="${r}"/>`;
}

// Dots sit just above the glyph. Measures are in screen pixels so small nodes retain their shape.
function graphCommunityDots(groups,radius) {
  if(!groups?.length)return [];
  const r=Math.min(2.7,Math.max(1.8,radius*.23));
  const dots=groups.slice(0,3).map(group=>({id:group.id,color:group.color}));
  if(groups.length>3)dots.push({more:true});
  return dots.map((dot,i)=>({...dot,r,x:(i-(dots.length-1)/2)*(2*r+1.3),y:-radius-r-1}));
}

function graphSvgCommunityDots(dots,scale) {
  return dots.map(dot=>dot.more?
    `<text class="graph-community-more" aria-hidden="true" pointer-events="none" x="${dot.x/scale}" y="${dot.y/scale}" text-anchor="middle" dominant-baseline="central" fill="var(--muted)" style="font-size:${3.6*dot.r/scale}px">+</text>`:
    `<circle class="graph-community-dot" aria-hidden="true" pointer-events="none" data-community="${escapeHTML(dot.id)}" cx="${dot.x/scale}" cy="${dot.y/scale}" r="${dot.r/scale}" fill="${escapeHTML(dot.color)}"/>`
  ).join("");
}

function graphTextWidth(text,size) {
  return Array.from(text).reduce((sum,ch)=>sum+size*(ch.charCodeAt(0)>255?1:.58),0);
}

function graphVisualLabels(nodes,edges,host) {
  const g=graphState(),k=graphViewport(host).factor*g.scale;
  const level=k<.56?"overview":k<1.2?"community":"detail";
  const query=$("#graph-search").value.trim().toLocaleLowerCase(),degree=new Map();
  const representatives=new Set(),featured=new Set(),neighbors=new Set(),visible=new Set(nodes.map(n=>n.id));
  for(const c of g.communities||[]){
    const paper=(c.paper_ids||[]).find(id=>visible.has(id));
    if(paper)featured.add(paper);
    const entities=(c.representative_entities||[]).filter(n=>visible.has(n.id));
    // Prefer an example that adds a name beyond the community heading itself.
    const example=entities.find(n=>!c.name.includes(n.name))||entities[0];
    if(example)featured.add(example.id);
    for(const n of entities.slice(0,3))representatives.add(n.id);
  }
  for(const e of edges){
    degree.set(e.source,(degree.get(e.source)||0)+1);
    degree.set(e.target,(degree.get(e.target)||0)+1);
    if(g.selection.has(e.source))neighbors.add(e.target);
    if(g.selection.has(e.target))neighbors.add(e.source);
  }
  const byPriority=nodes.map(node=>{
    const forced=featured.has(node.id)||g.selection.has(node.id)||node.id===g.center||Boolean(query&&graphNodeMatches(node,query));
    const paper=node.type==="PAPER",representative=representatives.has(node.id),links=degree.get(node.id)||0;
    const eligible=forced||level==="detail"||neighbors.has(node.id)||representative||
      (level==="community"&&(nodes.length<=16||paper||links>=2))||
      (paper&&!featured.size);
    const priority=Number(forced)*1000+Number(neighbors.has(node.id))*200+Number(featured.has(node.id))*120+
      Number(paper)*80+Number(representative)*60+Math.min(links,30);
    return {node,eligible,priority,forced};
  }).sort((a,b)=>b.priority-a.priority||a.node.id.localeCompare(b.node.id));

  // Arrange labels in screen pixels so fitting a big world onto a narrow canvas also changes detail.
  const labels=new Map(),cells=new Map(),cellSize=64;
  const origin=graphPixelPoint({x:0,y:0},host),viewport=host.getBoundingClientRect();
  function occupiedCells(box){
    const result=[];
    for(let x=Math.floor(box.left/cellSize);x<=Math.floor(box.right/cellSize);x++)
      for(let y=Math.floor(box.top/cellSize);y<=Math.floor(box.bottom/cellSize);y++)result.push(x+","+y);
    return result;
  }
  function reserve(box){
    for(const key of occupiedCells(box)){
      if(!cells.has(key))cells.set(key,[]);
      cells.get(key).push(box);
    }
  }
  for(const {node} of byPriority){
    const p=g.positions.get(node.id),r=p.r*k;
    reserve({left:p.x*k-r,right:p.x*k+r,top:p.y*k-r,bottom:p.y*k+r});
  }
  for(const box of g.regionLabelBoxes||[])reserve(box);
  for(const {node,eligible,forced} of byPriority){
    const p=g.positions.get(node.id),px=node.type==="PAPER"?12:11;
    const lines=graphLabelLines(graphCompactName(node.name),node.type==="PAPER"?(level==="overview"?225:174):138,level==="overview"?1:2);
    const advance=px+3,width=Math.max(...lines.map(line=>graphTextWidth(line,px)))+6,height=advance*lines.length;
    const x=p.x*k,y=p.y*k,gap=p.r*k+5;
    const options=[
      {placement:"bottom",left:x-width/2,top:y+gap},
      {placement:"top",left:x-width/2,top:y-gap-height},
      {placement:"right",left:x+gap,top:y-height/2},
      {placement:"left",left:x-gap-width,top:y-height/2}
    ];
    let best=null,bestOverlap=Infinity;
    for(const candidate of options){
      const box={...candidate,right:candidate.left+width,bottom:candidate.top+height};
      const nearby=new Set(occupiedCells(box).flatMap(key=>cells.get(key)||[]));
      let overlap=0;
      if(x+origin.x>=0&&y+origin.y>=0&&x+origin.x<=viewport.width&&y+origin.y<=viewport.height){
        const visibleWidth=Math.max(0,Math.min(viewport.width-3,box.right+origin.x)-Math.max(3,box.left+origin.x));
        const visibleHeight=Math.max(0,Math.min(viewport.height-3,box.bottom+origin.y)-Math.max(3,box.top+origin.y));
        overlap+=Math.max(0,width*height-visibleWidth*visibleHeight-0.001)*10;
      }
      for(const b of nearby)overlap+=Math.max(0,Math.min(box.right,b.right)-Math.max(box.left,b.left))*
        Math.max(0,Math.min(box.bottom,b.bottom)-Math.max(box.top,b.top));
      if(overlap<bestOverlap){best=box;bestOverlap=overlap;}
      if(!overlap)break;
    }
    const show=forced||(eligible&&!bestOverlap);
    if(show)reserve(best);
    labels.set(node.id,{show,primary:eligible,lines,px,placement:best.placement,
      x:(best.left+width/2-x)/k,baseline:(best.top+px-y)/k,advance:advance/k});
  }
  return {labels,level,k};
}

function renderCommunityRegions(nodes) {
  const g=graphState(),svg=$("#graph-community-regions"),groups=g.communities||[];
  g.regionLabelBoxes=[];
  if(!g.dimensions||!g.positions||g.mapOptions?.mode!=="global"||!groups.length||!nodes.length){
    svg.innerHTML="";return;
  }
  const host=g.renderer==="g6"?$("#graph-g6"):$("#graph-canvas");
  const origin=graphPixelPoint({x:0,y:0},host),k=origin.k;
  const viewport=host.getBoundingClientRect();
  // Use screen-pixel dimensions in graph space, the same convention as graphVisualLabels.
  const left=5-origin.x,right=viewport.width-5-origin.x,top=5-origin.y,bottom=viewport.height-5-origin.y;
  const visible=new Set(nodes.map(n=>n.id)),ownership=graphCommunityMembership();
  const points=nodes.map(n=>g.positions.get(n.id)).filter(Boolean);
  const privateOwner=id=>{
    const groups=ownership.get(id);
    return groups?.length===1?groups[0].id:null;
  };
  const occupied=points.map(p=>{
    const radius=p.r*k+4;
    return {left:p.x*k-radius,right:p.x*k+radius,top:p.y*k-radius,bottom:p.y*k+radius};
  });
  const gradients=[],fields=[],captions=[];
  groups.forEach((c,index)=>{
    const members=points.filter(p=>privateOwner(p.id)===c.id);
    if(!members.length)return;
    const bounds=graphLayoutBounds(members);
    if(bounds.right*k<left||bounds.left*k>right||bounds.bottom*k<top||bounds.top*k>bottom)return;
    const color=graphCommunityColor(c.id), gradient="graph-community-wash-"+index;
    gradients.push('<radialGradient id="'+gradient+'"><stop offset="0" stop-color="'+color+'"/><stop offset=".42" stop-color="'+color+'" stop-opacity=".78"/><stop offset="1" stop-color="'+color+'" stop-opacity="0"/></radialGradient>');
    // Marks diffuse out from real members. Even after a manual drag, stop before an
    // unrelated or shared glyph so it never appears to belong to just one community.
    const outside=points.filter(p=>privateOwner(p.id)!==c.id);
    const wash=members.map(p=>{
      let r=Math.min(p.type==="PAPER"?145:100,100/k);
      for(const other of outside){
        const gap=other.r+3/k, dx=p.x-other.x,dy=p.y-other.y;
        if(dx*dx+dy*dy<(r+gap)**2)r=Math.max(0,Math.hypot(dx,dy)-gap);
      }
      return r>p.r?'<circle cx="'+p.x+'" cy="'+p.y+'" r="'+r+'"/>':"";
    }).join("");
    fields.push('<g class="graph-community-field" data-community="'+escapeHTML(c.id)+'" fill="url(#'+gradient+')">'+wash+'</g>');
    const total=new Set(c.paper_ids).size,shown=c.paper_ids.filter(id=>visible.has(id)).length;
    const count=(shown===total?total:shown+'/'+total)+' 篇论文';
    const countWidth=graphTextWidth(count,11);
    const narrow=viewport.width<450,stacked=viewport.width<320;
    const available=Math.min(narrow?viewport.width*.38:246,viewport.width-54-countWidth);
    const name=graphCompactName(c.name);
    const caption=graphLabelLines(narrow?name.split(" · ")[0]:name,available+18,1)[0];
    const nameWidth=graphTextWidth(caption,13);
    const width=stacked?Math.max(nameWidth,countWidth)+26:nameWidth+countWidth+40,height=stacked?36:25;
    const middle=members.reduce((sum,p)=>sum+p.x,0)*k/members.length;
    const roof=Math.min(...members.map(p=>(p.y-p.r)*k))-9-height;
    const floor=Math.max(...members.map(p=>(p.y+p.r)*k))+9;
    const centerY=(floor+roof)/2;
    for(const candidateY of [roof,roof-height-4,floor,floor+height+4,roof+height,floor-height,centerY-height,centerY,centerY+height]){
      const y=Math.max(top,Math.min(bottom-height,candidateY));
      const centerX=middle-width/2;
      for(const candidateX of [centerX,centerX-width*.55,centerX+width*.55,bounds.left*k-width,bounds.right*k]){
        const x=Math.max(left,Math.min(right-width,candidateX));
        if(x+width>right||y+height>bottom)continue;
        const box={left:x,right:x+width,top:y,bottom:y+height};
        if(occupied.some(b=>x<b.right && box.right>b.left && y<b.bottom && box.bottom>b.top))continue;
        g.regionLabelBoxes.push(box);occupied.push(box);
        captions.push('<g class="graph-community-caption" data-community="'+escapeHTML(c.id)+'" style="--community-color:'+color+'" transform="translate('+x/k+' '+y/k+') scale('+1/k+')">'+
          '<title>'+escapeHTML(c.name)+' · '+count+'</title><rect class="graph-community-tag" width="'+width+'" height="'+height+'" rx="6"/>'+
          '<path class="graph-community-mark" d="M 8 8 V 17"/>'+
          '<text class="graph-region-caption" x="17" y="17">'+escapeHTML(caption)+'</text>'+
          '<text class="graph-community-paper-count" x="'+(stacked?17:width-8)+'" y="'+(stacked?30:16.5)+'" text-anchor="'+(stacked?"start":"end")+'">'+count+'</text></g>');
        return;
      }
    }
  });
  svg.setAttribute("viewBox","0 0 "+g.dimensions.width+" "+g.dimensions.height);
  svg.innerHTML='<defs>'+gradients.join("")+'</defs><g id="graph-region-stage" transform="'+graphTransform()+'">'+fields.join("")+captions.join("")+'</g>';
}

function renderGraphMetrics(nodes, edges) {
  const graph=state.graph, summary=graph.libraryStats;
  const opts=graph.mapOptions||{}, community=(graph.communities||[]).find(c=>c.id===opts.community);
  const group=graphTopicGroups().find(item=>item.id===(opts.topic||graph.topicId));
  const depthLabel=opts.depth===2?"局部 · 两跳":"局部 · 一跳";
  if(opts.mode==="method"){
    const center=nodes.find(n=>n.id===graph.center), groups=new Map();
    $("#graph-stage-title").textContent=center?.name||"方法探索";
    $("#graph-view-badge").textContent="方法探索 · "+(opts.depth===2?"两跳":"一跳");
    $("#graph-stage-subtitle").textContent="围绕方法按关系分组。选择连线可核对方向、来源论文与原文。";
    for(const edge of edges){
      if(edge.source!==graph.center && edge.target!==graph.center)continue;
      const role=graphMethodRole(edge,graph.center);
      groups.set(role,(groups.get(role)||0)+1);
    }
    $("#graph-method-directions").innerHTML=[...groups].map(([role,count])=>
      '<span>'+escapeHTML(role)+' <b>'+count+'</b></span>').join("");
  }else if(group){
    if($("#graph-view-badge"))$("#graph-view-badge").textContent="主题聚焦 · "+group.name;
    if($("#graph-stage-title"))$("#graph-stage-title").textContent=group.name;
    if($("#graph-stage-subtitle"))$("#graph-stage-subtitle").textContent="按已有论文关联聚焦这个主题。一个对象可以属于多个主题。";
  }else if(opts.community||opts.mode==="compare"){
    $("#graph-view-badge").textContent=opts.mode==="compare"?"跨论文比较":"社区聚焦";
    $("#graph-stage-title").textContent=opts.mode==="compare"?"跨论文知识对照":(community?.name||"未形成社区的论文");
    $("#graph-stage-subtitle").textContent=opts.mode==="compare"?(opts.papers.length>2?"按论文对照每个知识对象的收录情况。":"共有关联置于论文之间，独有关联分列外侧。"):"社区内可沿连线追踪相关论文与知识对象。";
  }else{
    const globalBadge=opts.yearMin||opts.yearMax?"全局 · 年份筛选":graph.totalNodes>graph.nodes.length?"全局 · 部分已加载":"全局 · 全部对象";
    if($("#graph-view-badge"))$("#graph-view-badge").textContent=graph.center==="__all__"?globalBadge:depthLabel;
    if($("#graph-stage-title"))$("#graph-stage-title").textContent=graph.center==="__all__"?"研究知识全景":(nodes.find(n=>n.id===graph.center)?.name||"论文关联");
    if($("#graph-stage-subtitle"))$("#graph-stage-subtitle").textContent=graph.center==="__all__"?
      (graph.communities?.length?"按共享知识聚类。节点上方的色点表示所属社区，多色表示跨社区共享。":"按共享知识聚合论文，放大可读节点名称。"):
      "围绕中心对象按类型排列，点击连线可读原文依据。";
  }
  const inView=nodes.filter(node=>node.type==="PAPER").length;
  const allPapers=summary?.page_types?.paper ?? (graph.center==="__all__"?graph.nodes.filter(node=>node.type==="PAPER").length:"—");
  $("#graph-stats").innerHTML=[
    renderMetric("SOURCES",summary?.documents??"—","已上传资料"),
    renderMetric("ALL PAPERS",allPapers,"全库论文节点"),
    renderMetric("IN VIEW",inView,"当前视图论文"),
    renderMetric("RELATIONS",edges.length,"当前视图关系")
  ].join("");
  const note=$("#graph-library-note");
  if(note){
    const failed=summary?.statuses?.FAILED||0;
    const total=graph.totalNodes??graph.nodes.length;
    note.innerHTML='<strong>'+(graph.topicId||opts.topic?"主题聚焦":opts.community?"社区聚焦":opts.mode==="compare"?"跨论文比较":graph.center==="__all__"?"全局视图":depthLabel)+'</strong> · 当前 '+nodes.length+' / 已加载 '+graph.nodes.length+' / 全库 '+total+' 个对象。'+
      (graph.scopeNodes>graph.nodes.length?" 当前范围共 "+graph.scopeNodes+" 个对象。选取社区、主题或单篇论文可继续探索。":total>graph.nodes.length?" 当前范围显示部分知识对象。":"")+
      (failed?' <span class="graph-import-warning">'+failed+' 份资料处理失败，未完成的知识编译可能尚未入图。</span>':"")+
      ' <a href="#documents">查看资料库与任务 ↗</a>';
  }
  const list=$("#graph-paper-list");
  if(list){
    const papers=graph.nodes.filter(node=>node.type==="PAPER");
    list.classList.toggle("hidden",graph.center!=="__all__"||opts.mode==="compare"||!papers.length);
    const open=list.querySelector?.('details')?.open||false;
    list.innerHTML='<details'+(open?' open':'')+'><summary class="graph-paper-head"><strong>论文导航 <small>已加载 '+papers.length+' / 全库 '+escapeHTML(allPapers)+'</small></strong><span>展开目录 · 点击论文查看关联</span></summary><div class="graph-paper-grid">'+
      papers.map(node=>'<button class="graph-paper-entry" data-graph-paper="'+escapeHTML(node.id)+'"><span class="graph-paper-icon" aria-hidden="true">P</span><span>'+escapeHTML(node.name)+'</span><span class="graph-paper-arrow" aria-hidden="true">↗</span></button>').join("")+'</div></details>';
    $$('[data-graph-paper]',list).forEach(button=>button.addEventListener("click",()=>loadGraph(button.dataset.graphPaper,{mode:"paper",yearMin:opts.yearMin,yearMax:opts.yearMax})));
  }
}

function graphOverviewReading(graph,nodes,edges) {
  if(graph.selection.size || graph.selectedId || graph.selectedEdgeId)return;
  const reader=$("#graph-detail");
  const pending=graph.mapOptions?.mode==="compare" && graph.mapOptions.papers.length<2;
  const sample=pending?null:edges.find(edge=>graphEdgeTrust(edge)==="verified");
  if(!sample){
    if(graph.emptyDetailHTML!==undefined && reader.innerHTML!==graph.emptyDetailHTML)reader.innerHTML=graph.emptyDetailHTML;
    return;
  }
  if(reader.firstElementChild?.dataset.previewEdge===sample.id)return;
  const span=graphEvidenceItems(sample)[0],source=nodes.find(n=>n.id===sample.source),target=nodes.find(n=>n.id===sample.target);
  reader.innerHTML='<section class="map-overview-reading" data-preview-edge="'+escapeHTML(sample.id)+'"><p class="eyebrow">当前视图 · 原文支持关系</p><h3>'+escapeHTML(graphCompactName(source.name))+'</h3><p class="map-reading-predicate">'+escapeHTML(sample.label||graphRelationNames[sample.semantic])+' ↓</p><h4>'+escapeHTML(graphCompactName(target.name))+'</h4><section class="map-reading-section map-reading-quote"><h4>原文摘录</h4><blockquote>'+escapeHTML(span.evidence_text.length>240?span.evidence_text.slice(0,239)+"…":span.evidence_text)+'</blockquote><a href="'+escapeHTML(graphEvidenceFragmentURL(span))+'" target="_blank" rel="noopener">第 '+span.page_number+' 页 · 查看上下文 ↗</a></section></section>';
}

function renderGraph() {
  if(state.graph.mapOptions?.mode==="timeline")return;
  const graph=graphState(), {nodes,edges}=visibleResearchGraph();
  graph.geometryView={nodes,edges};
  const visibleIds=new Set(nodes.map(n=>n.id));
  if(graph.previewRequest!==graph.requestId || graph.previewRenderer!==graph.renderer || !visibleIds.has(graph.hoverId)){
    graph.hoverId="";graph.pointerNodeId="";graph.focusNodeId="";
  }
  graph.previewRequest=graph.requestId;graph.previewRenderer=graph.renderer;
  graph.selection=new Set([...graph.selection].filter(id=>visibleIds.has(id)));
  if(graph.selectedId&&!nodes.some(node=>node.id===graph.selectedId)){
    graph.selectedId="";
    if(graph.emptyDetailHTML!==undefined)$("#graph-detail").innerHTML=graph.emptyDetailHTML;
  }
  if(graph.selectedEdgeId&&!edges.some(edge=>edge.id===graph.selectedEdgeId)){
    graph.selectedEdgeId="";if(graph.emptyDetailHTML!==undefined)$("#graph-detail").innerHTML=graph.emptyDetailHTML;
  }
  renderGraphCommunitySummary(graph,nodes);
  graphOverviewReading(graph,nodes,edges);
  graphToolbar();
  renderGraphMetrics(nodes,edges);
  renderGraphTopics();
  const query=$("#graph-search").value.trim().toLocaleLowerCase();
  $("#graph-visible-count").textContent=nodes.length+" 个对象 · "+edges.length+" 条关系 · "+edges.filter(edge=>graphEdgeTrust(edge)==="verified").length+" 条原文支持";
  const matches=new Set(nodes.filter(n=>graphNodeMatches(n,query)).map(n=>n.id));
  const peers=new Set(edges.filter(e=>graph.selection.has(e.source)||graph.selection.has(e.target)).flatMap(e=>[e.source,e.target]));
  const selectedEdgeCount=edges.filter(e=>graph.selection.has(e.source)||graph.selection.has(e.target)).length;
  const status=$("#graph-status");
  if(status)status.textContent=query?(matches.size+" 个匹配对象"):(edges.length?"点击节点读知识 · 点击连线查证据":"当前对象尚未形成符合筛选的关系");
  if(graph.renderer==="g6" && window.G6?.Graph && nodes.length){
    $("#graph-empty-status")?.classList.add("hidden");
    renderG6ResearchGraph(nodes,edges);graphToolbar();return;
  }
  $("#graph-canvas").classList.remove("hidden");$("#graph-g6").classList.add("hidden");
  const svg=$("#graph-canvas");
  graphPositions(nodes,edges);graphSyncMotion(nodes,edges);
  const positions=graphDisplayPositions();
  renderCommunityRegions(nodes);
  $("#graph-empty-status")?.classList.add("hidden");
  if(!nodes.length){
    if(graph.g6){try{graph.g6.destroy();}catch(_){}graph.g6=null;}
    svg.innerHTML="";
    if(graph.mapOptions?.mode==="method"&&!graph.center){
      graphMessage("当前范围没有可探索的方法","可更换方法类别、社区或年份，或返回全局地图。");
      return;
    }
    if(graph.nodes.length&&$("#graph-show-extracted")?.checked===false){
      graphMessage("当前筛选没有原文支持关系","已隐藏待核验关联及无连线节点；可调整证据筛选，或勾选显示待核验关联。");
      return;
    }
    if(graph.mapOptions?.methodCategory){
      graphMessage("当前范围没有匹配的方法关系","可更换方法类别或中心论文，查看其他知识对象。");
      return;
    }
    graphMessage(graph.nodes.length?"当前筛选没有对象":"还没有知识对象",graph.nodes.length?"勾选对象类型，或返回全局图查看。":"先导入论文，完成知识编译后即可查看关系。");
    return;
  }
  const {labels,level,k}=graphVisualLabels(nodes,edges,svg),lanes=graphEdgeLanes(edges);
  const membership=graph.mapOptions?.mode==="global"?graphCommunityMembership():null;
  const edgeMarkup=edges.map(edge=>{
    const g=graphDrawEdgeGeometry(edge,positions,lanes);
    const active=graph.selectedEdgeId===edge.id||graph.selection.has(edge.source)||graph.selection.has(edge.target);
    const dim=(query&&!matches.has(edge.source)&&!matches.has(edge.target))||((graph.selection.size||graph.selectedEdgeId)&&!active);
    const label=edge.label||graphRelationNames[edge.semantic]||edge.semantic;
    const labelWidth=Math.max(52,Array.from(label).reduce((sum,c)=>sum+(/[^\u0000-\u00ff]/.test(c)?9:5),0)+16);
    const trust=graphEdgeTrust(edge),dash=trust==="extracted"?' stroke-dasharray="6 5"':trust==="derived"?' stroke-dasharray="2 5"':' marker-end="url(#graph-arrow)"';
    const data=' data-graph-edge="'+escapeHTML(edge.id)+'" data-source="'+escapeHTML(edge.source)+'" data-target="'+escapeHTML(edge.target)+'"';
    return '<path class="graph-edge '+trust+' '+(active?"selected ":"")+(dim?"dim":"")+'"'+data+dash+' d="'+g.path+'"><title>'+escapeHTML(label+' · '+graphTrustLabels[trust])+'</title></path>'+
      '<path class="graph-edge-hit"'+data+' d="'+g.path+'" role="button" tabindex="0" aria-label="查看关系证据：'+escapeHTML(label+' · '+graphTrustLabels[trust])+'"/>'+
      ((active&&(graph.selectedEdgeId===edge.id||selectedEdgeCount<=5))||(level==="detail"&&trust==="verified"&&!dim)?'<g class="graph-edge-label '+(active?'selected ':'')+trust+' '+(dim?"dim":"")+'"'+data+' transform="translate('+g.x+' '+g.y+')"><rect x="'+(-labelWidth/2)+'" y="-11" width="'+labelWidth+'" height="21" rx="6"/><text text-anchor="middle" y="3">'+escapeHTML(label)+'</text></g>':"");
  }).join("");
  const nodeMarkup=nodes.map(node=>{
    const p=positions.get(node.id),selected=graph.selection.has(node.id),central=node.id===graph.center;
    const label=labels.get(node.id);
    const groups=membership?.get(node.id), dots=graphCommunityDots(groups,p.r*k);
    const muted=query?!matches.has(node.id)&&!graph.selection.has(node.id):(graph.selection.size&&!graph.selection.has(node.id)&&!peers.has(node.id));
    return '<g class="graph-node graph-force-node '+(selected?"selected ":"")+(graph.pinned.has(node.id)?"pinned ":"")+(central?"center ":"")+(query&&matches.has(node.id)?"search-match ":"")+(peers.has(node.id)&&!selected?"neighbor ":"")+(muted?"dim":"match")+(label.primary?"":" secondary-symbol")+'" data-type="'+escapeHTML(node.type.toLowerCase())+'" data-graph-node="'+escapeHTML(node.id)+'" role="button" tabindex="0" aria-label="'+escapeHTML((graphTypeNames[node.type]||node.type)+" "+node.name)+'" transform="translate('+p.x+' '+p.y+')">'+
      '<circle class="graph-node-halo" r="'+(p.r+5)+'"/>'+
      graphGlyph(node.type,p.r)+
      graphSvgCommunityDots(dots,k)+
      '<text class="graph-node-icon-label" text-anchor="middle" dominant-baseline="central" style="font-size:'+Math.min(p.r*1.05,(node.type==="PAPER"?12:9)/k)+'px">'+escapeHTML({PAPER:"P",METHOD:"M",DATASET:"D",TOPIC:"T"}[node.type]||"·")+'</text>'+
      '<g class="graph-node-caption" data-label-visible="'+label.show+'" style="font-size:'+label.px/k+'px">'+
      label.lines.map((line,i)=>'<text class="graph-force-label" text-anchor="middle" x="'+label.x+'" y="'+(label.baseline+i*label.advance)+'">'+escapeHTML(line)+'</text>').join("")+'</g>'+
      '<title>'+escapeHTML(node.name+(groups?.length?" · "+groups.map(group=>group.name).join(" / "):""))+'</title></g>';
  }).join("");
  svg.innerHTML='<defs><marker id="graph-arrow" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto"><path d="M 0 0 L 6 3 L 0 6 Z" fill="var(--graph-paper)"/></marker></defs><g id="graph-stage" data-detail="'+level+'" transform="'+graphTransform()+'">'+edgeMarkup+nodeMarkup+'</g>';
  if(graph.hoverId)graphPaintSvgHover(svg,graphHoverNeighborhood(graph.hoverId,nodes,edges));
  graphCanvasHint(level);
  $$('[data-graph-node]',svg).forEach(node=>{
    node.addEventListener("keydown",e=>{if(e.key==="Enter"||e.key===" "){
      e.preventDefault();const id=node.dataset.graphNode;graphSelect([id]);
      $$('[data-graph-node]',svg).find(el=>el.dataset.graphNode===id)?.focus?.({preventScroll:true});
    }});
  });
  $$('[data-graph-edge]',svg).forEach(edge=>{
    edge.addEventListener("keydown",event=>{if(event.key==="Enter"||event.key===" "){event.preventDefault();event.stopPropagation?.();selectGraphEdge(edge.dataset.graphEdge);}});
  });
  graphToolbar();
}

function graphCanvasHint(level) {
  const caption={overview:"全局概览",community:"主要对象",detail:"节点细节"}[level];
  $(".graph-canvas-hint").textContent=caption+" · 拖拽平移 · Ctrl / ⌘ + 滚轮缩放";
}

function graphG6Data(nodes,edges) {
  const host=$("#graph-g6"),g=graphState(),positions=graphDisplayPositions(),{labels,level}=graphVisualLabels(nodes,edges,host);
  const query=$("#graph-search").value.trim().toLocaleLowerCase(),focus=g.selection;
  const neighbors=new Set(edges.filter(e=>focus.has(e.source)||focus.has(e.target)).flatMap(e=>[e.source,e.target]));
  const css=window.getComputedStyle?.(host);
  const color=(key,fallback)=>css?.getPropertyValue(key)?.trim()||fallback;
  const mutedColor=color("--muted","#81909a"),textColor=color("--text","#35444a"),accent=color("--graph-paper",graphColors.PAPER);
  const states={},lanes=graphEdgeLanes(edges),nodesById=new Map(nodes.map(n=>[n.id,n]));
  const membership=g.mapOptions?.mode==="global"?graphCommunityMembership():null;
  const nodeData=nodes.map(n=>{
    const p=positions.get(n.id),q=graphPixelPoint(p,host),hit=query&&graphNodeMatches(n,query),label=labels.get(n.id);
    const selected=focus.has(n.id)||g.center===n.id;
    const muted=(query&&!hit&&!selected)||(focus.size&&!selected&&!neighbors.has(n.id));
    const variable="--graph-"+n.type.toLowerCase(),stroke=color(variable,graphColors[n.type]),soft=color(variable+"-soft",graphSoftColors[n.type]);
    const badges=graphCommunityDots(membership?.get(n.id),p.r*q.k).map(dot=>({
      text:dot.more?"+":"●",placement:"center",offsetX:dot.x,offsetY:dot.y,
      fill:dot.color||mutedColor,fontSize:dot.r*(dot.more?3.6:2.55),padding:0,background:false
    }));
    states[n.id]=selected?["selected"]:[];
    return {id:n.id,type:graphGlyphShapes[n.type]||"circle",style:{
      x:q.x,y:q.y,size:p.r*2*q.k,radius:p.r*.3*q.k,badge:badges.length>0,badges,opacity:muted ? .17 : level==="overview"&&!label.primary ? .52 : 1,
      stroke:g.pinned.has(n.id)?"#bb8532":stroke,fill:selected?stroke:soft,lineWidth:selected?2.5:1.5,
      lineDash:g.pinned.has(n.id)?[3,2]:[],icon:level!=="overview"||n.type==="PAPER"||selected,iconText:n.type[0],iconFill:selected?soft:stroke,
      iconFontSize:Math.min(p.r*1.05*q.k,n.type==="PAPER"?12:9),
      labelText:label.lines.join("\n"),labelPlacement:label.placement,labelFontSize:label.px,labelLineHeight:label.px+3,
      labelFill:textColor,labelOffsetY:{bottom:5,top:-5}[label.placement]||0,labelOffsetX:{right:5,left:-5}[label.placement]||0,labelOpacity:label.show?1:0
    }};
  });
  const activeCount=edges.filter(e=>focus.has(e.source)||focus.has(e.target)).length;
  const edgeData=edges.map(e=>{
    const active=e.id===g.selectedEdgeId||focus.has(e.source)||focus.has(e.target),trust=graphEdgeTrust(e);
    const dim=(query&&!graphNodeMatches(nodesById.get(e.source),query)&&
      !graphNodeMatches(nodesById.get(e.target),query))||((focus.size||g.selectedEdgeId)&&!active);
    const geometry=graphDrawEdgeGeometry(e,positions,lanes);
    const c=graphPixelPoint(geometry.c,host);
    states[e.id]=e.id===g.selectedEdgeId?["active"]:[];
    return {id:e.id,type:"quadratic",source:e.source,target:e.target,style:{
      controlPoint:[c.x,c.y],stroke:active||trust==="verified"?accent:mutedColor,lineWidth:active?2:trust==="verified"?1.6:1,
      opacity:dim?.08:active?.95:trust==="verified"?.8:.35,endArrow:trust==="verified",
      lineDash:trust==="extracted"?[6,5]:trust==="derived"?[2,5]:[],endArrowSize:4,
      labelText:e.label||graphRelationNames[e.semantic]||e.semantic,labelFontSize:10,labelFill:textColor,
      labelOpacity:(active&&(e.id===g.selectedEdgeId||activeCount<=5))||(level==="detail"&&trust==="verified"&&!dim)?1:0
    }};
  });
  graphCanvasHint(level);
  return {nodes:nodeData,edges:edgeData,states};
}

// Geometry and focus updates share one in-flight draw. Only the newest requested state needs painting.
function graphRequestG6Draw(instance,states) {
  if(!instance||graphState().g6!==instance)return;
  if(states)instance.rwNextStates=states;
  if(instance.rwDrawing){instance.rwDrawAgain=true;return;}
  instance.rwDrawing=true;
  const next=instance.rwNextStates;instance.rwNextStates=null;
  Promise.resolve(next?instance.setElementState?.(next,false):null).then(()=>{
    if(graphState().g6===instance)return instance.draw?.();
  }).catch(()=>{}).finally(()=>{
    instance.rwDrawing=false;
    if(instance.rwDrawAgain&&graphState().g6===instance){instance.rwDrawAgain=false;graphRequestG6Draw(instance);}
  });
}

function graphCacheG6Appearance(instance,data) {
  instance.rwAppearance=[...data.nodes.map(n=>[n,false]),...data.edges.map(e=>[e,true])].map(([el,edge])=>{
    const {opacity,labelOpacity,lineWidth}=el.style;
    return {id:el.id,edge,base:[opacity,labelOpacity,lineWidth],current:[opacity,labelOpacity,lineWidth]};
  });
}

function graphPaintG6Hover(instance,focus,animate) {
  if(!instance?.rwAppearance || graphState().g6!==instance)return;
  if(instance.rwHoverFrame)window.cancelAnimationFrame?.(instance.rwHoverFrame);
  instance.rwHoverFrame=0;
  const graph=graphState(),tracks=[];
  for(const item of instance.rwAppearance){
    const [opacity,labelOpacity,lineWidth]=item.base;
    let to=item.base;
    if(focus){
      const linked=item.edge?focus.incident.has(item.id):focus.id===item.id||focus.peers.has(item.id);
      const selected=item.edge?graph.selectedEdgeId===item.id:graph.selection.has(item.id);
      if(linked)to=[1,focus.captions.has(item.id)?1:labelOpacity,Math.max(lineWidth,item.edge?1.9:2)];
      else if(!selected)to=[Math.min(opacity,item.edge ? 0.06 : 0.17),labelOpacity,lineWidth];
    }
    if(item.current.some((value,i)=>value!==to[i]))tracks.push({item,from:item.current,to});
  }
  if(!tracks.length)return;
  const duration=animate&&graphMotionEnabled()&&window.requestAnimationFrame?180:0;
  const begin=duration?window.performance.now():0;
  const paint=now=>{
    if(graphState().g6!==instance)return;
    const time=duration?Math.max(0,Math.min(1,(now-begin)/duration)):1;
    const blend=time*time*(3-2*time);
    const nodes=[],edges=[];
    for(const {item,from,to} of tracks){
      item.current=time===1?to:to.map((value,i)=>from[i]+(value-from[i])*blend);
      const [opacity,labelOpacity,lineWidth]=item.current;
      (item.edge?edges:nodes).push({id:item.id,style:{opacity,labelOpacity,lineWidth}});
    }
    if(nodes.length)instance.updateNodeData?.(nodes);
    if(edges.length)instance.updateEdgeData?.(edges);
    graphRequestG6Draw(instance);
    instance.rwHoverFrame=time<1?window.requestAnimationFrame(paint):0;
  };
  if(duration)instance.rwHoverFrame=window.requestAnimationFrame(paint);
  else paint(0);
}

function graphG6Paint() {
  const g=graphState(),instance=g.g6;if(!instance||!g.g6Ready)return;
  const {nodes,edges}=visibleResearchGraph(),data=graphG6Data(nodes,edges);
  instance.updateNodeData?.(data.nodes);instance.updateEdgeData?.(data.edges);
  graphCacheG6Appearance(instance,data);
  graphPaintG6Hover(instance,graphHoverNeighborhood(g.hoverId,nodes,edges),false);
  graphRequestG6Draw(instance,data.states);
}

function renderG6ResearchGraph(nodes,edges) {
  const g=graphState(),host=$("#graph-g6");$("#graph-canvas").classList.add("hidden");host.classList.remove("hidden");
  graphPositions(nodes,edges);graphSyncMotion(nodes,edges);
  renderCommunityRegions(nodes);
  const key=JSON.stringify([g.requestId,nodes.map(n=>n.id),edges.map(e=>e.id)]);
  if(g.g6&&g.g6Key===key){g.g6.resize?.();graphG6Paint();return;}
  if(g.g6){g.g6.destroy();g.g6=null;}g.g6Ready=false;
  try{
    const data=graphG6Data(nodes,edges);
    const instance=new window.G6.Graph({container:host,animation:false,padding:0,
      node:{type:d=>d.type,state:{selected:{lineWidth:2.5}}},
      edge:{type:"quadratic",state:{active:{lineWidth:2}}},
      data:{nodes:data.nodes,edges:data.edges},
      // Native canvas/node gestures are replaced by the shared pointer handler.
      behaviors:[]});
    g.g6=instance;g.g6Key=key;graphCacheG6Appearance(instance,data);
    instance.on?.("node:pointerenter",event=>{if(g.g6===instance&&event.pointerType!=="touch")graphPreviewNode(event.target.id);});
    instance.on?.("node:pointerleave",()=>{if(g.g6===instance)graphPreviewNode("");});
    const fail=()=>{if(g.g6!==instance)return;try{instance.destroy();}catch(_){}g.g6=null;g.g6Ready=false;g.renderer="svg";$("#graph-enable-g6").textContent="G6 增强引擎";renderGraph();toast("G6 暂不可用，已切换本地布局");};
    Promise.resolve(instance.render()).then(()=>{if(g.g6!==instance)return;g.g6Ready=true;graphG6Paint();}).catch(fail);
  }catch(_){g.g6=null;g.renderer="svg";renderGraph();toast("G6 暂不可用，已切换本地布局");}
}

async function enableG6ResearchGraph() {
  const btn=$("#graph-enable-g6");
  if(state.graph.renderer==="g6"){
    if(state.graph.g6){state.graph.g6.destroy();state.graph.g6=null;}
    state.graph.renderer="svg";btn.textContent="G6 增强引擎";renderGraph();return;
  }
  if(!window.G6?.Graph){
    btn.disabled=true;btn.textContent="正在加载 G6…";
    try{
      await new Promise((resolve,reject)=>{
        const tag=document.createElement("script");
        const timer=window.setTimeout(()=>{tag.remove();reject(new Error("G6 load timeout"));},12000);
        tag.src="https://cdn.jsdelivr.net/npm/@antv/g6@5.1.1/dist/g6.min.js";tag.async=true;
        tag.onload=()=>{window.clearTimeout(timer);resolve();};tag.onerror=()=>{window.clearTimeout(timer);tag.remove();reject(new Error("G6 unavailable"));};
        document.head.appendChild(tag);
      });
    }catch{toast("无法加载 G6，当前使用离线地图");btn.disabled=false;btn.textContent="G6 增强引擎";return;}
    btn.disabled=false;
  }
  state.graph.renderer="g6";btn.textContent="返回离线地图";renderGraph();
}

function graphWikiPreview(page) {
  const body=String(page.content||"").split(/^## (?:我的笔记|个人笔记)\s*$/m)[0];
  const section=(text,heading)=>{
    const match=new RegExp("^## "+heading+"[ \\t]*\\r?$","m").exec(text);
    return match?text.slice(match.index+match[0].length).split(/^## |^<!--/m)[0].trim():"";
  };
  const info=section(body,"基本信息");
  const author=info.match(/^作者[：:]\s*(.+)$/m)?.[1];
  const pending=body.match(/<!-- pending-reading:start -->([\s\S]*?)<!-- pending-reading:end -->/);
  const headings={paper:["核心概述","方法原理","中文摘要","核心方法","研究问题"],
    method:["方法定义","基本原理","论文应用"],dataset:["数据集简介","来源与任务","任务","论文中的实际用途"],
    topic:["本库研究概述","技术路线与代表论文","核心研究问题","主题简介","研究问题"]};
  const sections=[];
  for(const heading of headings[page.type]||[]){
    const paragraph=(section(pending?.[1]||"",heading).split(/\n\s*\n/).find(p=>p&&!/^\*\*.+\*\*$/.test(p))||"")
      .replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, target, label) => label || target)
      .replace(/\[(\d+)\]\(#rw-evidence\)/g, "[$1]").replace(/\s+/g," ").trim();
    if(paragraph&&!/^(?:尚无|暂无|尚未|未提取)/.test(paragraph)){
      const sourceType=/(?:^|\n)(?:综合知识|本库文献综合) · 已逐项核对所引原文。/.test(pending[1])?"Wiki 综合":"待核验解读";
      sections.push('<section class="map-reading-section"><h4>'+escapeHTML(heading)+' <small>'+sourceType+'</small></h4><p>'+escapeHTML(paragraph.length>260?paragraph.slice(0,259)+"…":paragraph)+'</p></section>');
      if(sections.length===2)break;
    }
  }
  const sources=page.sources||[];
  // Anchored observations may be the only mechanism/route recorded on an older shared page.
  const detailLabels={method:["关键机制","实现流程","具体应用"],dataset:["实验用途","标注规则"],topic:["研究背景","技术路线","代表性研究"]};
  const sourceIds=new Set(sources.map(s=>s.source_id)), detailRows=[];
  for(const match of (pending?.[1]||"").matchAll(/^\s*- ([^\s：（]{1,8})（待核验）：([^\n]+?) · \[原文第 (\d+) 页\]\((\/api\/documents\/([0-9a-f]{64})\/evidence\?[^\s)]+)\)\s*$/gm)){
    const [,label,text,number,url,sid]=match;
    if(!detailLabels[page.type]?.includes(label)||!sourceIds.has(sid))continue;
    const ref=sources.find(s=>s.source_id===sid);
    detailRows.push('<p><b>'+escapeHTML(label)+'</b> · '+escapeHTML(text.length>170?text.slice(0,169)+"…":text)+'</p><small>'+
      escapeHTML(ref.paper_title||ref.original_name||"来源论文")+' · <a href="'+escapeHTML(paperEvidenceHref(url))+'">第 '+number+' 页 ↗</a></small>');
    if(detailRows.length===2)break;
  }
  if(detailRows.length)sections.push('<section class="map-reading-section"><h4>分项阅读 <small>待核验解读</small></h4>'+detailRows.join("")+'</section>');
  const located=sources.filter(source=>source.verification_status==="supported" && source.claim_id && source.evidence_text &&
    source.page_number>0 && Number.isInteger(source.char_start) && source.char_start>=0 && source.char_end>source.char_start &&
    source.evidence_url?.startsWith("/api/documents/"));
  const first=located[0];
  const quote=first?'<section class="map-reading-section map-reading-quote"><h4>原文摘录</h4><blockquote>'+escapeHTML(first.evidence_text.length>240?first.evidence_text.slice(0,239)+"…":first.evidence_text)+'</blockquote><a href="'+escapeHTML(first.evidence_url)+'" target="_blank" rel="noopener">['+Number(first.citation_index||1)+'] 第 '+Number(first.page_number)+' 页 · 查看上下文 ↗</a></section>':'';
  return (author?'<p class="map-reading-authors">'+escapeHTML(author)+'</p>':'')+sections.join("")+quote;
}

function graphMethodCategoryMarkup(node) {
  if(node.type!=="METHOD")return "";
  const category=graphMethodCategory(node), sources=node.method_category_sources||[];
  const label=graphMethodCategories[category]+(node.method_category_status==="suggested"?" · 来源建议":"");
  const badge='<span class="method-category">'+escapeHTML(label)+'</span>';
  if(!sources.length)return badge;
  return '<details class="method-category-details"><summary>'+badge+' 分类来源</summary><ul>'+
    sources.map(source=>'<li><strong>'+escapeHTML(source.paper_title||source.source_id)+'</strong> · '+
      escapeHTML((source.categories||[]).map(key=>graphMethodCategories[key]||key).join("、"))+'</li>').join("")+'</ul></details>';
}

function graphNodeConnections(node,connections,neighbors) {
  const groups=new Map();
  for(const edge of connections){
    const outgoing=edge.source===node.id, peer=outgoing?edge.target:edge.source, linked=neighbors.get(peer);
    const title=linked?.name||peer;
    let role=linked?.type?("关联"+(graphTypeNames[linked.type]||linked.type)):"其他关联";
    if(node.type==="METHOD")role=graphMethodRole(edge,node.id);
    if(node.type==="DATASET"&&graphEdgeTrust(edge)==="verified")
      role=({TRAINED_ON:"训练用途",TESTED_ON:"测试用途",VALIDATED_ON:"验证用途"})[edge.semantic]||role;
    if(!groups.has(role))groups.set(role,[]);
    const predicate=edge.label||graphRelationNames[edge.semantic]||edge.semantic;
    groups.get(role).push('<div class="graph-connection-row"><button class="graph-connection" data-inspect-graph-edge="'+escapeHTML(edge.id)+'"><code>'+
      (outgoing?"→ ":"← ")+escapeHTML(predicate)+' · '+graphTrustLabels[graphEdgeTrust(edge)]+'</code><span>'+escapeHTML(title)+'</span></button>'+
      '<button class="graph-peer-button" data-connected-node="'+escapeHTML(peer)+'" aria-label="查看对象 '+escapeHTML(title)+'">↗</button></div>');
  }
  return [...groups].map(([role,rows])=>(role?'<h4 class="graph-role-heading">'+escapeHTML(role)+'</h4>':"")+rows.join("")).join("")||
    '<p class="muted">当前视图中没有相连对象。</p>';
}

function askFromKnowledge(page, question = "") {
  if (state.askController) return toast("请等待当前问答完成");
  const ids = new Set([...page.sources.map(ref => ref.source_id), page.experiment_source_id]
    .filter(id => typeof id === "string" && /^[a-f0-9]{64}$/.test(id)));
  if (!ids.size) return toast("此节点尚未关联可提问的论文");
  $("#new-question").click();
  state.askSources = ids;
  showView("ask"); drawPaperScope();
  $("#ask-input").value = question; $("#ask-input").focus();
  if (ids.size > 20) toast("此节点关联超过 20 篇论文，请在论文范围内缩小选择");
}

async function selectGraphNode(id, preserveSelection=false) {
  const graph=graphState(),visible=visibleResearchGraph(),node=visible.nodes.find(item=>item.id===id);if(!node)return;
  if(!preserveSelection)graph.selection=new Set([id]);
  graph.selectedId=id;graph.selectedEdgeId="";
  const connections=visible.edges.filter(edge=>edge.source===id||edge.target===id);
  renderGraph();
  const name=graphTypeNames[node.type]||node.type;
  const extractedCount=connections.filter(edge=>graphEdgeTrust(edge)==="extracted").length;
  const reader=$("#graph-detail");
  reader.innerHTML='<header class="map-node-heading"><p class="eyebrow">'+escapeHTML(name)+(node.year?' · '+escapeHTML(node.year):'')+'</p><h3>'+escapeHTML(node.name)+'</h3>'+
    graphCommunityAffiliation(node)+graphMethodCategoryMarkup(node)+(node.page_id?'<button class="inline-link" data-open-graph-page="'+escapeHTML(node.page_id)+'">阅读全文 Wiki ↗</button>':'')+'</header>'+
    (node.page_id?'<div id="graph-reading-preview" aria-live="polite"><p class="muted">正在读取 Wiki…</p></div>':'')+
    '<div class="settings-actions map-node-tools"><button class="secondary" id="graph-expand-node">查看一跳</button><button class="secondary" id="graph-expand-two">探索两跳</button><button class="secondary" id="graph-select-neighbors">选中直接邻居</button></div>'+
    '<details class="advanced-details graph-node-relations"'+(graph.mapOptions?.mode==="method"?" open":"")+'><summary>'+connections.length+' 条关联</summary>'+
    (extractedCount?'<p class="muted">'+extractedCount+' 条虚线表示待核验关联，不代表已核验的科研事实。</p>':'')+
    graphNodeConnections(node,connections,new Map(graph.nodes.map(item=>[item.id,item])))+
    '</details>'+(node.page_id?'<details class="advanced-details" id="graph-node-evidence"><summary>原始证据与定位</summary></details><details class="advanced-details" id="graph-node-notes"><summary>关联研究笔记</summary><div></div></details>':'');
  $("#graph-select-neighbors")?.addEventListener("click",graphNeighbors);
  const local={...graph.mapOptions,mode:node.type==="METHOD"?"method":"paper"};
  $("#graph-expand-node")?.addEventListener("click",()=>loadGraph(id,{...local,depth:1}));
  $("#graph-expand-two")?.addEventListener("click",()=>loadGraph(id,{...local,depth:2}));
  $('[data-open-graph-page]')?.addEventListener("click",()=>goToWikiPage(node.page_id,node.original_name||node.name));
  $$('[data-connected-node]').forEach(button=>button.addEventListener("click",()=>selectGraphNode(button.dataset.connectedNode)));
  $$('[data-inspect-graph-edge]',$("#graph-detail")).forEach(button=>button.addEventListener("click",()=>selectGraphEdge(button.dataset.inspectGraphEdge)));
  if(node.page_id){
    const preview=$("#graph-reading-preview",reader),evidence=$("#graph-node-evidence",reader);
    const current=()=>graph.selectedId===id && $("#graph-reading-preview",reader)===preview;
    try{
      const page=await api("/api/wiki/pages/"+node.page_id);
      if(!current())return;
      const sources=page.sources||[], catalog=graph.paperCatalog||[];
      const allowed=new Set(catalog.filter(p=>p.in_scope!==false && p.source_id).map(p=>p.source_id));
      const restricted=!!(local.community||local.topic||local.yearMin||local.yearMax);
      const scopedSources=restricted?sources.filter(ref=>allowed.has(ref.source_id)):sources;
      const own=restricted&&!allowed.has(page.experiment_source_id)?"":page.experiment_source_id;
      const scopedPage={...page,sources:scopedSources,experiment_source_id:own};
      preview.innerHTML=graphWikiPreview(scopedPage);
      const linkedIds=new Set([...scopedSources.map(ref=>ref.source_id),own].filter(Boolean));
      const papers=catalog.filter(p=>p.in_scope!==false && linkedIds.has(p.source_id));
      const tools=reader.querySelector?.(".map-node-tools");
      function addAction(label,onClick) {
        if(!tools)return;
        const button=document.createElement("button");
        button.type="button";button.className="secondary";button.textContent=label;button.onclick=onClick;
        tools.append(button);
      }
      if(own && node.type==="PAPER")addAction("打开论文精读",()=>openPaperReading(own));
      if(linkedIds.size)addAction("围绕此节点提问",()=>askFromKnowledge(scopedPage,"相关论文如何研究或使用“"+node.name+"”？请分篇说明并引用原文。"));
      if(papers.length>=2)addAction("比较相关论文",()=>{
        const candidates=papers.map(p=>p.id);
        loadGraph("__all__",{...local,mode:"compare",candidatePapers:candidates,papers:candidates.length<=12?candidates:[]});
      });
      const notes=$("#graph-node-notes",reader);
      if(notes?.querySelector)bindRelatedNotes(notes,page);
      evidence.innerHTML='<summary>原始证据与定位 · '+scopedSources.length+'</summary>'+
        (scopedSources.map(evidenceMarkup).join("")||'<p class="muted">当前范围没有可定位的来源条目。</p>');
    }catch{
      if(current())preview.innerHTML='<p class="muted">暂时无法读取 Wiki，可打开全文重试。</p>';
    }
  }
}

function graphPaperOptions(papers, prompt) {
  return '<option value="">'+escapeHTML(prompt)+'</option>'+papers.map(paper=>'<option value="'+escapeHTML(paper.id)+'">'+escapeHTML((paper.year?paper.year+' · ':'')+paper.name)+'</option>').join('');
}

function graphMapRequest(center, options) {
  const overview=center==="__all__" && options.mode==="global" && !options.community && !options.topic;
  const params={center,depth:options.depth===2?2:1,limit:overview?120:400,include_derived:true,
    community:options.community,topic:options.topic,year_min:options.yearMin,year_max:options.yearMax};
  if(options.methodCategory && options.mode!=="compare" && options.mode!=="timeline")params.method_category=options.methodCategory;
  if(overview && !$("#graph-overview-full")?.checked) params.overview=true;
  if(options.mode==="timeline"){
    params.timeline_offset=options.timelineOffset||0;
    params.limit=1;
    params.include_derived=false;
  }
  if(options.mode==="compare"&&options.papers?.length>=2){
    params.papers=options.papers.join(",");
    params.compare=true;
  }
  return "/api/graph/research?"+Object.entries(params).filter(([key,value])=>key==="center"||value!==undefined&&value!=="").map(([key,value])=>key+"="+encodeURIComponent(value)).join("&");
}

function graphCommunityIndex() {
  const g=graphState(),groups=g.communities;
  if(g.communityIndex && g.communityIndex.groups===groups)return g.communityIndex;
  const palette=["#238992","#c47941","#8873b5","#54875c","#ad586c","#547db0","#927332","#5e8eaf"];
  const members=new Map(),byId=new Map();
  for(const [i,group] of (groups||[]).entries()){
    const slot=Number.isSafeInteger(group.layout_slot)?group.layout_slot:i;
    const color=palette[slot]||`hsl(${Math.round(slot*137.508)%360} 48% 47%)`;
    const item={id:group.id,name:group.name,color};
    byId.set(group.id,item);
    for(const id of new Set(group.node_ids)){
      if(!members.has(id))members.set(id,[]);
      members.get(id).push(item);
    }
  }
  g.communityIndex={groups,members,byId};
  return g.communityIndex;
}

function graphCommunityMembership() {
  return graphCommunityIndex().members;
}

function graphCommunityColor(id) {
  return graphCommunityIndex().byId.get(id)?.color||"#78848d";
}

function graphCommunityTag(group) {
  return '<span class="map-community-tag" style="--community-color:'+group.color+'"><i aria-hidden="true"></i>'+
    escapeHTML(graphCompactName(group.name))+'</span>';
}

function graphCommunityAffiliation(node) {
  const groups=graphCommunityMembership().get(node.id)||[];
  if(!groups.length)return node.type==="PAPER" && state.graph.ungrouped?.includes(node.id)
    ? '<p class="map-node-affiliation">未分组论文</p>' : "";
  const label=groups.length>1?"跨社区共享":"所属社区";
  return '<div class="map-node-affiliation"><span>'+label+'</span><div>'+groups.map(graphCommunityTag).join("")+'</div></div>';
}

function renderGraphCommunitySummary(graph,nodes) {
  const panel=$("#graph-community-summary");
  const show=graph.mapOptions?.mode==="global" && graph.communities?.length && nodes.length &&
    !graph.selectedId && !graph.selectedEdgeId && !graph.selection.size;
  panel.hidden=!show;
  if(!show)return;
  const index=graphCommunityIndex(),last=graph.communitySummary;
  if(last?.index===index && nodes.length===last.nodes.length && nodes.every((node,i)=>node===last.nodes[i]))return;
  graph.communitySummary={index,nodes};
  const paperIds=new Set(nodes.filter(n=>n.type==="PAPER").map(n=>n.id));
  const rows=graph.communities.map(c=>({group:index.byId.get(c.id),count:(c.paper_ids||[]).filter(id=>paperIds.has(id)).length}))
    .filter(row=>row.count);
  const ungrouped=(graph.ungrouped||[]).filter(id=>paperIds.has(id)).length;
  if(ungrouped)rows.push({group:{name:"未分组",color:graphCommunityColor("")},count:ungrouped});
  const band=rows.map(({group,count})=>'<i style="background:'+group.color+';flex-grow:'+count+'"></i>').join("");
  const list=rows.map(({group,count})=>'<li>'+graphCommunityTag(group)+'<b>'+count+' 篇</b></li>').join("");
  const bridges=nodes.filter(node=>(index.members.get(node.id)?.length||0)>1)
    .sort((a,b)=>index.members.get(b.id).length-index.members.get(a.id).length || a.name.localeCompare(b.name,"zh"));
  const bridgeLink=node=>'<button type="button" class="map-bridge-link" data-bridge-node="'+escapeHTML(node.id)+'" title="'+
    escapeHTML(index.members.get(node.id).map(group=>graphCompactName(group.name)).join(" / "))+'">'+escapeHTML(graphCompactName(node.name))+'</button>';
  const more=bridges.length>4?'<details><summary>其余 '+(bridges.length-4)+' 个</summary>'+bridges.slice(4).map(bridgeLink).join("")+'</details>':"";
  panel.innerHTML='<h4>社区划分 <small>当前画布</small></h4><p>按论文共享的主题、方法和数据集聚类。</p>'+
    (rows.length?'<div class="map-community-band" aria-hidden="true">'+band+'</div><ul aria-label="当前画布的论文分布">'+list+'</ul>':'')+
    (bridges.length?'<div class="map-bridge-list"><h5>跨社区共享 <small>'+bridges.length+' 个对象</small></h5>'+bridges.slice(0,4).map(bridgeLink).join("")+more+'</div>':'');
  $$('[data-bridge-node]',panel).forEach(el=>el.addEventListener("click",()=>selectGraphNode(el.dataset.bridgeNode)));
}

function graphComparisonMarkup(result, catalog) {
  if(!result)return '<p class="graph-map-note">选择至少两篇论文，查看它们共同和各自关联的主题、方法与数据集。</p>';
  function entities(items){
    return items?.length?items.map(item=>{
      const papers=(item.paper_ids||[]).map(id=>catalog.get(id)?.name||id);
      const label=escapeHTML(graphTypeNames[item.type]||item.type)+' · '+escapeHTML(item.name);
      return item.page_id?'<button type="button" class="graph-entity-pill" data-map-wiki="'+escapeHTML(item.page_id)+'" title="'+escapeHTML(papers.join(" / "))+'">'+label+' ↗</button>':'<span class="graph-entity-pill">'+label+'</span>';
    }).join(''):'<span class="muted">暂无关联对象</span>';
  }
  const shared=result.shared||[], partial=result.partial||[];
  const paperIds=result.paper_ids||[];
  if(paperIds.length>=3){
    const rows=[...shared.map(item=>[item,"全部共有",item.paper_ids]),...partial.map(item=>[item,"部分论文共有",item.paper_ids]),
      ...paperIds.flatMap(id=>(result.unique?.[id]||[]).map(item=>[item,"独有",[id]]))];
    const headers=paperIds.map(id=>'<th scope="col">'+escapeHTML(catalog.get(id)?.name||id)+'</th>').join("");
    const body=rows.map(([item,group,owners])=>{
      const member=new Set(owners||[]);
      return '<tr><th scope="row"><small>'+group+'</small>'+entities([item])+'</th>'+paperIds.map(id=>member.has(id)?'<td aria-label="有关联">●</td>':'<td class="matrix-absent" aria-label="未收录关联">—</td>').join("")+'</tr>';
    }).join("");
    return '<details class="map-comparison-sheet" open><summary>'+paperIds.length+' 篇论文 · 知识对照矩阵 <small>'+rows.length+' 个对象</small></summary>'+
      (rows.length?'<div class="map-matrix-scroll" tabindex="0" role="region" aria-label="论文知识对照矩阵"><table class="graph-comparison-matrix"><caption>● 表示 Wiki 收录了该论文与对象的关联</caption><thead><tr><th scope="col">知识对象</th>'+headers+'</tr></thead><tbody>'+body+'</tbody></table></div>':'<p class="graph-map-note">这些论文尚无可比较的知识对象。</p>')+'</details>';
  }
  const rows='<section class="graph-compare-row"><h4>全部共有 <small>'+shared.length+'</small></h4><div>'+entities(shared)+'</div></section>'+
    (partial.length?'<section class="graph-compare-row"><h4>部分论文共有</h4><div>'+partial.map(item=>'<div>'+entities([item])+'<small>'+escapeHTML((item.paper_ids||[]).map(id=>catalog.get(id)?.name||id).join('、'))+'</small></div>').join('')+'</div></section>':'')+
    (result.paper_ids||[]).map(id=>'<section class="graph-compare-row"><h4>'+escapeHTML(catalog.get(id)?.name||id)+'<small>独有 '+(result.unique?.[id]||[]).length+'</small></h4><div>'+entities(result.unique?.[id])+'</div></section>').join('');
  return '<details class="map-comparison-sheet"><summary>比较明细 <small>全部共有 '+shared.length+'</small></summary>'+rows+'</details>';
}

function renderGraphMapControls() {
  const g=graphState(), opts=g.mapOptions, papers=g.paperCatalog, catalog=new Map(papers.map(p=>[p.id,p]));
  const mode=opts.mode, groups=g.communities;
  $("#graph-overview-option").hidden = mode !== "global" || Boolean(opts.community || opts.topic);
  $$('[data-map-mode]').forEach(button=>button.setAttribute("aria-pressed",String(button.dataset.mapMode===mode)));
  $("#graph-community-panel").classList.toggle("hidden",mode!=="global" && mode!=="timeline");
  $("#graph-paper-panel").classList.toggle("hidden",mode!=="paper");
  $("#graph-method-panel").classList.toggle("hidden",mode!=="method");
  $("#graph-compare-panel").classList.toggle("hidden",mode!=="compare");
  const pending=mode==="compare"&&opts.papers.length<2;
  $("#view-graph .graph-layout").classList.toggle("hidden",pending);
  $("#view-graph .graph-toolbar").classList.toggle("hidden",pending);
  $("#graph-stats").classList.toggle("hidden",pending);
  $("#graph-library-note").classList.toggle("hidden",pending);
  $("#graph-topic-overview").classList.toggle("hidden",mode!=="global");
  $("#graph-topic-filter").classList.toggle("hidden",mode!=="global");
  const years=[...new Set(papers.map(p=>p.year).filter(Number.isInteger))].sort((a,b)=>a-b);
  for(const [key,id] of [["yearMin","min"],["yearMax","max"]]){
    const field=$("#graph-year-"+id);
    field.innerHTML='<option value="">不限</option>'+years.map(year=>'<option>'+year+'</option>').join('');
    field.value=opts[key]||"";
  }
  const paperChoices=papers.filter(p=>p.in_scope!==false && (!opts.yearMin||p.year&&p.year>=opts.yearMin)&&(!opts.yearMax||p.year&&p.year<=opts.yearMax));
  const methodChoices=graphMethodChoices(g.methodCatalog,opts.methodCategory);
  const methodPicker=$("#graph-center-method");
  methodPicker.innerHTML=graphPaperOptions(methodChoices,methodChoices.length?"选择方法":"当前范围没有方法");
  methodPicker.value=methodChoices.some(m=>m.id===g.center)?g.center:"";
  methodPicker.disabled=!methodChoices.length;
  const categoryPicker=$("#graph-method-category"),counts=new Map();
  for(const method of g.methodCatalog||[]){const key=graphMethodCategory(method);counts.set(key,(counts.get(key)||0)+1);}
  categoryPicker.innerHTML='<option value="">全部方法类别</option>'+Object.entries(graphMethodCategories).filter(([key])=>counts.has(key)||key===opts.methodCategory)
    .map(([key,label])=>'<option value="'+key+'">'+label+' · '+(counts.get(key)||0)+'</option>').join("");
  categoryPicker.value=opts.methodCategory||"";
  categoryPicker.classList.toggle("hidden",mode==="timeline"||mode==="compare");
  function card(id,name,description,representatives=[]) {
    const shortName=graphCompactName(name);
    const titleTerms=shortName.split(" · ");
    const entities=[...new Set(representatives.map(e=>graphCompactName(e.name)).filter(term=>!titleTerms.includes(term)))].slice(0,3);
    const hint=name+(entities.length?"\n代表对象 · "+entities.join("、"):"");
    return '<button type="button" class="graph-community-card" data-map-community="'+escapeHTML(id)+'" aria-pressed="'+String((opts.community||"")===id)+'" title="'+escapeHTML(hint)+'" style="--community-color:'+graphCommunityColor(id)+'"><strong>'+escapeHTML(shortName)+'</strong><span>'+escapeHTML(description)+'</span></button>';
  }
  $("#graph-community-count").textContent='全库 '+groups.length+' 个社区 · '+g.ungrouped.length+' 篇未分组论文';
  $("#graph-community-list").innerHTML=(groups.length?card("","全部社区","查看全库知识对象"):'')+
    groups.map(c=>card(c.id,c.name,c.paper_count+' 篇论文 · '+c.node_count+' 个对象',c.representative_entities||[])).join('')+
    (g.ungrouped.length?card("__unclassified__","未形成社区",g.ungrouped.length+' 篇论文未归入自动社区'):'')+
    (!groups.length?'<p class="graph-map-note">论文之间出现共享主题、方法或数据集后，这里会显示自动社区。</p>':'');
  $$('[data-map-community]',$("#graph-community-list")).forEach(button=>button.addEventListener("click",()=>loadGraph("__all__",{...opts,mode:mode==="timeline"?mode:"global",timelineOffset:0,topic:"",community:button.dataset.mapCommunity})));
  const picker=$("#graph-center-paper");
  picker.innerHTML=graphPaperOptions(paperChoices,"选择库内论文");
  picker.value=catalog.has(g.center)?g.center:"";
  $$('[data-map-depth]').forEach(button=>button.setAttribute("aria-pressed",String(Number(button.dataset.mapDepth)===opts.depth)));
  const related=$("#graph-related-papers");
  const eligible=new Set(paperChoices.map(p=>p.id));
  if (mode === "paper" && catalog.has(g.center)) renderRelatedPaperList(related, g, opts, eligible);
  else related.innerHTML = "";
  const available=paperChoices.filter(p=>!opts.papers.includes(p.id)&&(!opts.candidatePapers||opts.candidatePapers.includes(p.id))),compare=$("#graph-compare-paper");
  compare.innerHTML=graphPaperOptions(available,"选择论文");
  $("#graph-compare-add").disabled=!available.length||opts.papers.length>=12;
  $("#graph-compare-selected").innerHTML=opts.papers.map(id=>'<button class="graph-entity-pill" type="button" data-remove-paper="'+escapeHTML(id)+'" aria-label="移除 '+escapeHTML(catalog.get(id)?.name||id)+'">'+escapeHTML(catalog.get(id)?.name||id)+' ×</button>').join('');
  $$('[data-remove-paper]',$("#graph-compare-selected")).forEach(button=>button.addEventListener("click",()=>loadGraph("__all__",{...opts,papers:opts.papers.filter(id=>id!==button.dataset.removePaper)})));
  window.ResearchExperiments?.comparisonPanel($("#experiment-comparison"), mode==="compare" && g.comparison ? g.comparison.paper_ids.map(id=>catalog.get(id)?.page_id).filter(Boolean) : []);
  const result=$("#graph-comparison");
  result.innerHTML=mode==="compare"?graphComparisonMarkup(g.comparison,catalog):'';
  $$('[data-map-wiki]',result).forEach(button=>button.addEventListener("click",()=>goToWikiPage(Number(button.dataset.mapWiki))));
}

function renderRelatedPaperList(panel, graph, options, eligible) {
  const groups = graph.relatedPaperGroups || {};
  const names = {related:"综合相关", topic:"同主题", method:"同方法", dataset:"同数据集", references:"本文引用", cited_by:"引用本文"};
  const kind = graph.relatedKind || "related";
  const peers = (groups[kind] || (kind === "related" ? graph.relatedPapers : []) || []).filter(p => eligible.has(p.paper_id));
  const citations = kind === "references" || kind === "cited_by";
  const menu = Object.entries(names).map(([key, label]) => '<option value="' + key + '"' +
    (key === kind ? ' selected' : '') + '>' + label + '</option>').join('');
  const rows = peers.map(p => {
    const clue = (p.shared_entities || []).slice(0, 3).map(e => e.name).join(' / ');
    const original = p.evidence?.evidence_url;
    const href = original && /^\/api\/documents\/[a-f0-9]{64}\/evidence\?/.test(original) ? paperEvidenceHref(original) : "";
    return '<div class="graph-peer-entry"><button class="graph-related-paper" type="button" data-map-related="' +
      escapeHTML(p.paper_id) + '"><strong>' + escapeHTML(p.name) + '</strong><span>' +
      escapeHTML(citations ? (p.year || '年份待核实') : clue) + '</span></button>' +
      (href ? '<a class="text-button" href="' + escapeHTML(href) + '">查看引用原文 ↗</a>' : '') + '</div>';
  });
  panel.innerHTML = '<label class="graph-peer-select">探索相关论文<select aria-label="论文探索方式">' + menu + '</select></label>' +
    (rows.join('') || '<p class="graph-map-note">' + (citations ? '当前范围没有可核对的库内引用。' : '当前范围没有匹配的共享知识。') + '</p>');
  const picker = $('select', panel);
  if (picker) picker.onchange = () => { graph.relatedKind = picker.value; renderRelatedPaperList(panel, graph, options, eligible); };
  $$('[data-map-related]', panel).forEach(b => b.addEventListener("click", () => loadGraph(b.dataset.mapRelated, {...options, mode:"paper"})));
}

function bindGraphMapControls() {
  $("#graph-overview-full")?.addEventListener("change", () => loadGraph("__all__", graphState().mapOptions));
  $("#graph-reader-jump").addEventListener("click",event=>{
    event.preventDefault();
    const heading=$("#graph-reader-title");
    heading.scrollIntoView({block:"start"});
    heading.focus({preventScroll:true});
  });
  const navigation=$("#graph-navigation");
  const narrowMap=window.matchMedia?.("(max-width: 850px)");
  if(navigation&&narrowMap){
    const resizeNavigation=()=>{navigation.open=!narrowMap.matches;};
    resizeNavigation();
    narrowMap.addEventListener?.("change",resizeNavigation);
  }
  $$('[data-map-mode]').forEach(button=>button.addEventListener("click",()=>{
    const g=graphState(), mode=button.dataset.mapMode, opts=g.mapOptions||{};
    if(navigation&&narrowMap?.matches)navigation.open=mode!=="global";
    const papers=(g.paperCatalog||[]).filter(p=>p.in_scope!==false && (!opts.yearMin||p.year&&p.year>=opts.yearMin)&&(!opts.yearMax||p.year&&p.year<=opts.yearMax));
    const methods=graphMethodChoices(g.methodCatalog,opts.methodCategory);
    const choices=mode==="method"?methods:papers;
    const picked=choices.find(n=>n.id===g.selectedId)||choices.find(n=>n.id===g.center)||
      choices.find(n=>n.id===(mode==="method"?g.lastMethod:g.lastPaper))||choices[0];
    const center=mode==="paper"?(picked?.id||""):mode==="method"?(picked?.id||"__method__"):"__all__";
    loadGraph(center,{...opts,topic:opts.topic||g.topicId||"",mode,timelineOffset:0,candidatePapers:undefined});
  }));
  $("#graph-center-paper").addEventListener("change",event=>{if(event.target.value)loadGraph(event.target.value,{...graphState().mapOptions,mode:"paper"});});
  $("#graph-center-method").addEventListener("change",event=>{if(event.target.value)loadGraph(event.target.value,{...graphState().mapOptions,mode:"method"});});
  $("#graph-method-category").addEventListener("change",event=>{
    const g=graphState(), opts=g.mapOptions;
    const methodCategory=event.target.value, choices=graphMethodChoices(g.methodCatalog,methodCategory);
    if(opts.mode==="method" && !choices.some(method=>method.id===g.center))
      return loadGraph(choices[0]?.id||"__method__",{...opts,methodCategory});
    loadGraph(g.center,{...opts,methodCategory});
  });
  $$('[data-map-depth]').forEach(button=>button.addEventListener("click",()=>loadGraph(graphState().center,{...graphState().mapOptions,depth:Number(button.dataset.mapDepth)})));
  $("#graph-compare-add").addEventListener("click",()=>{
    const id=$("#graph-compare-paper").value, opts=graphState().mapOptions;
    if(!id)return toast("请先选择论文");
    if(opts&&opts.papers.length<12&&!opts.papers.includes(id))loadGraph("__all__",{...opts,papers:[...opts.papers,id]});
  });
  for(const id of ["min","max"])$("#graph-year-"+id).addEventListener("change",event=>{
    const g=graphState(), opts=g.mapOptions||{}, yearMin=$("#graph-year-min").value,yearMax=$("#graph-year-max").value;
    if(yearMin&&yearMax&&Number(yearMin)>Number(yearMax)){event.target.value=opts[id==="min"?"yearMin":"yearMax"]||"";return toast("起始年份应早于或等于截止年份");}
    const inRange=g.paperCatalog.filter(p=>(!yearMin||p.year&&p.year>=yearMin)&&(!yearMax||p.year&&p.year<=yearMax));
    const ids=new Set(inRange.map(p=>p.id)),papers=(opts.papers||[]).filter(p=>ids.has(p));
    const center=opts.mode==="paper"&&g.paperCatalog.some(p=>p.id===g.center)&&!ids.has(g.center)?(inRange[0]?.id||""):g.center;
    loadGraph(center,{...opts,papers,yearMin,yearMax,timelineOffset:0});
  });
}

async function loadGraph(center = "__all__", options = {}) {
  if(state.graph.pointer)graphStopMotion();
  graphSave();
  const graph=graphState(),svg=$("#graph-canvas"),request=graph.requestId=(graph.requestId||0)+1;
  const opts={...options,mode:options.mode||(center==="__all__"?"global":"paper"),depth:options.depth===2?2:1,papers:options.papers||[]};
  $("#graph-workbench").classList.toggle("timeline-active",opts.mode==="timeline");
  if(opts.mode==="timeline"){
    graphStopMotion();
    $("#graph-timeline").textContent="正在读取论文时间线…";
  }
  if(graph.emptyDetailHTML===undefined)graph.emptyDetailHTML=$("#graph-detail").innerHTML;
  graphMessage("正在读取图谱","加载真实知识对象与科研关系…");
  try{
    const [value,summary]=await Promise.all([
      api(graphMapRequest(center,opts)),
      api("/api/overview").catch(()=>null)
    ]);
    if(request!==graph.requestId)return;
    if(graph.pointer)graphStopMotion();
    const previousId=graph.selectedId,previousRelation=$("#graph-edge-filter").value;
    graph.libraryStats=summary;graph.hidden.clear();graph.selection.clear();graph.selectedId="";graph.selectedEdgeId="";graph.topicId="";
    graph.nodes=value.nodes||[];graph.edges=value.edges||[];graph.center=center==="__all__"?"__all__":value.center||"";
    graph.methodCatalog=value.method_catalog||graph.nodes.filter(n=>n.type==="METHOD");
    const centered=graph.nodes.find(n=>n.id===graph.center);
    if(!options.mode && centered?.type==="METHOD")opts.mode="method";
    if(opts.mode==="method"){
      const methods=graphMethodChoices(graph.methodCatalog,opts.methodCategory);
      if(!methods.length){graph.center="";graph.nodes=[];graph.edges=[];}
      else if(!methods.some(m=>m.id===graph.center)){
        if(center!==methods[0].id)return loadGraph(methods[0].id,opts);
        graph.center="";graph.nodes=[];graph.edges=[];
      }
      if(graph.center)graph.lastMethod=graph.center;
    }else if(opts.mode==="paper" && centered?.type==="PAPER")graph.lastPaper=graph.center;
    window.ResearchGraphTimeline?.lineage($("#graph-lineage"),value.community_history||[]);
    graph.mapOptions=opts;graph.communities=value.communities||[];graph.ungrouped=value.ungrouped_paper_ids||[];
    graph.paperCatalog=value.paper_catalog||graph.nodes.filter(n=>n.type==="PAPER");graph.relatedPapers=value.related_papers||[];graph.relatedPaperGroups=value.related_paper_groups||{};
    graph.comparison=value.comparison||null;
    graph.scopeNodes=value.scope_nodes??graph.nodes.length;
    graph.topicGroups=value.topic_groups||[];graph.totalNodes=value.all_nodes??value.stats?.nodes??graph.nodes.length;graph.totalEdges=value.all_edges??value.stats?.edges??graph.edges.length;
    graph.layouts=new Map();graph.layout=null;graph.pointer=null;graph.dragging=false;
    graph.disabledTypes ||= new Set();
    graph.visibleTypes=new Set(graph.nodes.map(node=>node.type).filter(type=>!graph.disabledTypes.has(type)));graph.scale=1;graph.panX=0;graph.panY=0;
    if((center!=="__all__"||options.mode) && graph.nodes.some(n=>n.id===previousId))graph.selectedId=previousId;
    if(!graph.selectedId)$("#graph-detail").innerHTML=graph.emptyDetailHTML;
    const semantics=[...new Set(graph.edges.map(edge=>edge.semantic))].sort();
    $("#graph-edge-filter").innerHTML='<option value="">全部关系</option>'+semantics.map(key=>'<option value="'+escapeHTML(key)+'">'+escapeHTML(value.relation_labels?.[key]||graphRelationNames[key]||key)+'</option>').join("");
    $("#graph-edge-filter").value=semantics.includes(previousRelation)?previousRelation:"";
    const topicMenu=new Map(graphTopicGroups().map(group=>[group.id,group.name]));
    if(opts.mode==="global")for(const group of graph.topicGroups)topicMenu.set(group.id,group.name);
    $("#graph-topic-filter").innerHTML='<option value="">全部主题与未分类对象</option>'+[...topicMenu].map(([id,name])=>'<option value="'+escapeHTML(id)+'">'+escapeHTML(name)+'</option>').join('');
    $("#graph-topic-filter").value=opts.topic||"";
    $("#graph-type-filters").innerHTML=Object.entries(value.node_types||{}).map(([type,count])=>'<label title="当前视图中的'+escapeHTML(graphTypeNames[type]||type)+'节点"><input type="checkbox" data-graph-type="'+escapeHTML(type)+'"'+(graph.visibleTypes.has(type)?" checked":"")+'>'+escapeHTML(graphTypeNames[type]||type)+' <small>'+count+'</small></label>').join("");
    $$('[data-graph-type]').forEach(input=>input.addEventListener("change",()=>{
      const type=input.dataset.graphType;
      if(input.checked){graph.visibleTypes.add(type);graph.disabledTypes.delete(type);}
      else{graph.visibleTypes.delete(type);graph.disabledTypes.add(type);}
      refreshGraphFilter();
    }));
    const global=center==="__all__";
    $("#graph-global").classList.toggle("active",global);$("#graph-global").textContent="返回全图";
    $("#graph-global").title="返回社区地图并清除筛选";
    renderGraphMapControls();
    if(opts.mode==="timeline"){
      $("#graph-status").textContent="按来源论文的发表年份排列";
      window.ResearchGraphTimeline.render($("#graph-timeline"),value.timeline,opts);
      return;
    }
    renderGraph();
    if(!global&&graph.center)await selectGraphNode(graph.center);
    else if(graph.selectedId)await selectGraphNode(graph.selectedId);
  }catch(error){
    if(request!==graph.requestId)return;
    if(opts.mode==="timeline")$("#graph-timeline").textContent=error.message||"暂时无法读取论文时间线";
    graphStopMotion();graph.geometryView=null;
    graph.nodes=[];graph.edges=[];graph.selectedId="";graph.selectedEdgeId="";graph.topicId="";graph.topicGroups=[];
    window.ResearchGraphTimeline?.lineage($("#graph-lineage"),[]);
    graph.communities=[];graph.ungrouped=[];graph.relatedPapers=[];graph.comparison=null;graph.paperCatalog=graph.paperCatalog||[];
    graph.mapOptions=opts;renderGraphMapControls();$("#graph-community-summary").hidden=true;$("#graph-community-regions").innerHTML="";$("#graph-detail").innerHTML=graph.emptyDetailHTML;
    for(const id of ["graph-stats","graph-topic-groups","graph-paper-list","graph-minimap","graph-library-note"])$("#"+id).innerHTML="";
    $("#graph-view-badge").textContent="读取失败";
    window.ResearchExperiments?.comparisonPanel($("#experiment-comparison"), []);
    $("#graph-comparison").textContent=opts.mode==="compare"?(error.message||"暂时无法读取比较结果"):"";
    if(graph.g6){try{graph.g6.destroy();}catch(_){}graph.g6=null;}
    svg.innerHTML="";$("#graph-g6").classList.add("hidden");svg.classList.remove("hidden");
    $("#graph-visible-count").textContent="图谱尚未加载";
    graphMessage("暂时无法读取图谱",error.message||"请稍后重试。",true);
    if($("#graph-status"))$("#graph-status").textContent="加载失败";
  }
}

async function searchOriginalSource(event) {
  event.preventDefault();
  const query = $("#source-search-input").value.trim();
  if (!query) return;
  const root = $("#source-search-results");
  root.innerHTML = '<div class="empty-state">正在从原始论文中查找…</div>';
  try {
    const value = await api(`/api/source-search?q=${encodeURIComponent(query)}&top_k=12`);
    root.innerHTML = (value.items || []).map(item => `
      <article class="original-result">
        <div class="original-result-head">
          <strong>${escapeHTML(item.title || item.filename)}</strong>
          <small>第 ${escapeHTML(item.page_number)} 页 · 原文直接命中</small>
        </div>
        <p>${escapeHTML(item.excerpt)}</p>
        <a href="${escapeHTML(item.file_url)}" target="_blank" rel="noopener noreferrer">打开原文核对 ↗</a>
      </article>
    `).join("") || '<div class="empty-state">没有找到原文片段。可以尝试更具体的术语；扫描型 PDF 需要先 OCR。</div>';
  } catch (error) {
    root.innerHTML = `<div class="error-state">原文检索失败：${escapeHTML(error.message)}</div>`;
  }
}

async function searchRetrieval(event) {
  event.preventDefault();
  const query = $("#retrieval-input").value.trim();
  if (!query) return;
  const root = $("#retrieval-results"); root.innerHTML = '<div class="empty-state">正在查询知识索引…</div>';
  try {
    const value = await api(`/api/search?q=${encodeURIComponent(query)}&top_k=8`);
    root.innerHTML = (value.items || []).map((item, index) => `<article class="retrieval-card"><div><span class="result-rank">${index + 1}</span><span class="badge ok">${escapeHTML(item.type || "Wiki")}</span></div><button class="inline-link" data-wiki-title="${escapeHTML(item.title)}">${escapeHTML(item.title)}</button><p>${escapeHTML(item.snippet || item.excerpt || item.content?.slice(0, 240) || "查看主题页和来源证据")}</p><small>得分 ${Number(item.score || 0).toFixed(3)} · ${escapeHTML(item.match_type || item.retrieval_method || "综合检索")}</small></article>`).join("") || '<div class="empty-state">没有命中。请尝试具体术语，或导入相关论文后重新编译。</div>';
    bindWikiLinks(root);
  } catch (error) { root.innerHTML = `<div class="error-state">检索失败：${escapeHTML(error.message)}</div>`; }
}

async function reextractGraph() {
  const button = $("#graph-extract");
  button.disabled = true;
  try { const value = await api("/api/graph/extract", { method: "POST" }); toast(`图谱已重建：${value.stats.nodes} 节点 / ${value.stats.edges} 边`); await loadGraph(); }
  catch (error) { toast(`图谱重建失败：${error.message}`); }
  finally { button.disabled = false; }
}

async function loadSettings() {
  try {
    const value = await api("/api/settings");
    const configured = Boolean(value.credentials?.configured || value.llm?.configured);
    $("#settings-model").innerHTML = `<div><span>提供方</span><strong>${escapeHTML(value.llm.provider)}</strong></div><div><span>当前模型</span><strong>${escapeHTML(value.llm.model)}</strong></div><div><span>连接状态</span><strong>${configured ? "已配置密钥" : "未配置密钥"}</strong></div><div><span>本机保存</span><strong>${value.credentials?.stored_locally ? "已保存（不显示密钥）" : "无本地凭据文件"}</strong></div>`;
    $("#settings-retrieval").innerHTML = `<div><span>知识语言</span><strong>${value.wiki?.language === "zh-CN" ? "中文优先 · 英文原文保留" : "English"}</strong></div><div><span>索引</span><strong>SQLite FTS5</strong></div><div><span>可选向量检索</span><strong>${value.retrieval.vector_enabled ? "开启" : "关闭"}</strong></div>`;
    const chunking = value.retrieval.chunking || {};
    $("#settings-retrieval").insertAdjacentHTML("beforeend", `<div><span>结构感知分块</span><strong>${escapeHTML(chunking.max_chars || 512)} 字符 · 重叠 ${escapeHTML(chunking.overlap_chars ?? 80)}</strong></div><div><span>段落上下文补充</span><strong>${value.retrieval.parent_context_enabled ? "开启" : "关闭"}</strong></div><div><span>模型重排</span><strong>${value.retrieval.rerank_enabled && value.retrieval.rerank_configured ? "开启" : "关闭或未配置"}</strong></div><div><span>结果去重与多样性</span><strong>开启</strong></div>`);
  } catch (error) { toast(`设置读取失败：${error.message}`); }
}

async function saveDeepSeekKey(event) {
  event.preventDefault();
  const input = $("#deepseek-key");
  const control = $("#save-model-key");
  const result = $("#test-model-result");
  control.disabled = true;
  result.textContent = "正在保存本地密钥…";
  try {
    await api("/api/settings/deepseek-key", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-RW-Config-Action": "1"},
      body: JSON.stringify({api_key: input.value.trim()}),
    });
    input.value = "";
    result.textContent = "已保存在本机。可点击“测试连接”验证有效性。";
    await Promise.all([loadSettings(), loadHealth()]);
  } catch (error) { result.textContent = `保存失败：${error.message}`; }
  finally { control.disabled = false; }
}

async function clearDeepSeekKey() {
  if (!window.confirm("确定删除这台电脑上保存的 DeepSeek Key 吗？这不会在 DeepSeek 平台撤销该密钥。")) return;
  const result = $("#test-model-result");
  try {
    await api("/api/settings/deepseek-key", {method: "DELETE", headers: {"X-RW-Config-Action": "1"}});
    $("#deepseek-key").value = "";
    result.textContent = "本地密钥已清除。如果环境变量中仍有 Key，模型仍可能已配置。";
    await Promise.all([loadSettings(), loadHealth()]);
  } catch (error) { result.textContent = `删除失败：${error.message}`; }
}

async function testModel() {
  const button = $("#test-model"); const result = $("#test-model-result"); button.disabled = true; result.textContent = "正在发起真实最小请求…";
  try { const value = await api("/api/settings/test", { method: "POST" }); result.textContent = `连接成功：${value.provider} / ${value.model} · ${value.latency_ms} ms · ${value.response}`; }
  catch (error) { result.textContent = `连接失败：${error.message}`; }
  finally { button.disabled = false; }
}

function bindEvents() {
  $$(".nav-item").forEach((button) => button.addEventListener("click", () => showView(button.dataset.view)));
  $$('[data-jump]').forEach((button) => button.addEventListener("click", () => showView(button.dataset.jump)));
  $("#header-upload").addEventListener("click", openUpload);
  $("#documents-upload").addEventListener("click", openUpload);
  $("#source-search-form").addEventListener("submit", searchOriginalSource);
  $("#upload-form").addEventListener("submit", submitUpload);
  $("#quality-mode").addEventListener("change", () => { if ($("#upload-dialog").open) { const selected = $("#quality-mode").value, offline = selected === "basic"; $("#upload-submit").disabled = !offline && !state.modelConfigured; $("#upload-message").textContent = offline ? "快速导入在本机执行，不调用模型。" : state.modelConfigured ? selected === "high" ? "高质量模式逐块先分析再抽取，步骤更多；支持完整分块与断点恢复。" : "标准深读完整分块，支持截断检测、JSON 重试和断点恢复。" : "未配置模型密钥，请选择快速导入。"; } });
  $("#upload-close").addEventListener("click", () => $("#upload-dialog").close());
  $("#upload-cancel").addEventListener("click", () => $("#upload-dialog").close());
  $("#detail-close").addEventListener("click", () => $("#document-dialog").close());
  $("#status-filter").addEventListener("change", () => { state.documentPage = 1; loadDocuments(); });
  $("#type-filter").addEventListener("change", () => { state.documentPage = 1; loadDocuments(); });
  $("#documents-prev").addEventListener("click", () => { state.documentPage = Math.max(1, state.documentPage - 1); loadDocuments(); });
  $("#documents-next").addEventListener("click", () => { state.documentPage += 1; loadDocuments(); });
  $("#document-search").addEventListener("input", () => {
    state.documentPage = 1;
    window.clearTimeout(documentSearchTimer);
    documentSearchTimer = window.setTimeout(loadDocuments, 250);
  });
  $("#wiki-directory-toggle").addEventListener("click", event => {
    setWikiDirectoryExpanded(event.currentTarget.getAttribute("aria-expanded") !== "true");
  });
  $("#wiki-search").addEventListener("input", () => {
    state.wiki.linkedSearch = false;
    window.clearTimeout(state.wiki.searchTimer);
    state.wiki.searchTimer = window.setTimeout(loadWiki, 250);
  });
  $$(".wiki-type-tab").forEach((button) => button.addEventListener("click", () => setWikiType(button.dataset.wikiType)));
  $("#wiki-type-filter").addEventListener("change", () => setWikiType($("#wiki-type-filter").value));
  $("#entity-filter-form").addEventListener("submit", (event) => { event.preventDefault(); loadEntityGovernance(); });
  $("#entity-type-filter").addEventListener("change", () => loadEntityGovernance());
  $("#compile-build").addEventListener("click", buildKnowledge);
  $("#compilation-refresh").addEventListener("click", loadCompilation);
  askScopeControls();
  window.ResearchAskMaterials?.init();
  window.ResearchNotes?.bind();
  document.addEventListener("research-notes-changed", () => {
    $("#wiki-related-notes")?.dispatchEvent(new Event("refresh-notes"));
  });
  $("#ask-form").addEventListener("submit", submitQuestion);
  $("#claim-status").addEventListener("change", loadClaims);
  $("#ask-stop").addEventListener("click", () => {
    if (state.researchRun) fetch("/api/ask/runs/"+encodeURIComponent(state.researchRun)+"/cancel",{method:"POST",keepalive:true}).catch(()=>{});
    state.askController?.abort();
  });
  $("#ask-history-search").addEventListener("input", renderAskHistory);
  $("#ask-history-toggle").addEventListener("click", () => {
    const toggle = $("#ask-history-toggle");
    const collapsed = $("#view-ask").classList.toggle("ask-history-collapsed");
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.textContent = collapsed ? "展开" : "收起";
    $("#ask-history-body").hidden = collapsed;
  });
  $("#new-question").addEventListener("click", () => { if (state.askController) return toast("请先停止当前回答"); state.askConversation = ""; state.askAnchor = ""; state.askSources.clear(); globalThis.ResearchAskMaterials?.restore(); showResearchProgress({}); $("#ask-policy").value = state.health?.qa?.answer_policy || "augmented"; delete $("#ask-policy").dataset.changed; $("#ask-mode").textContent = ""; drawPaperScope(); $("#ask-input").value = ""; $("#ask-input").focus(); $("#ask-question").classList.add("hidden"); $("#ask-phases").innerHTML = ""; $("#ask-result").className = "answer empty-state"; $("#ask-result").textContent = "开始一个新的研究问题。"; $("#ask-evidence-list").innerHTML = '<div class="empty-state">下一次检索的证据会显示在这里。</div>'; $("#evidence-count").textContent = "0"; state.currentAnswer = null; renderAskHistory(); });
  $$('[data-question]').forEach((button) => button.addEventListener("click", () => { $("#ask-input").value = button.dataset.question; $("#ask-input").focus(); }));
  $("#refresh-reviews").addEventListener("click", loadReviews);
  $("#graph-search").addEventListener("input", renderGraph);
  $("#graph-global").addEventListener("click",()=>{
    $("#graph-search").value="";$("#graph-trust-filter").value="";$("#graph-edge-filter").value="";$("#graph-show-extracted").checked=true;$("#graph-show-derived").checked=false;
    graphState().disabledTypes?.clear();graphState().selectedId="";
    return loadGraph("__all__");
  });
  $("#graph-enable-g6").addEventListener("click",enableG6ResearchGraph);
  $("#graph-edge-filter").addEventListener("change", refreshGraphFilter);
  $("#graph-trust-filter")?.addEventListener("change",refreshGraphFilter);
  $("#graph-topic-filter")?.addEventListener("change",event=>focusGraphTopic(event.currentTarget.value));
  $("#graph-show-extracted")?.addEventListener("change",refreshGraphFilter);
  $("#graph-show-derived")?.addEventListener("change",refreshGraphFilter);
  $("#graph-extract").addEventListener("click", reextractGraph);
  bindGraphMapControls();
  $("#graph-zoom-in").addEventListener("click",()=>graphZoom(1.18));
  $("#graph-zoom-out").addEventListener("click",()=>graphZoom(1/1.18));
  $("#graph-reset").addEventListener("click",()=>graphFit(false));
  bindGraphTools();
  $("#retrieval-form").addEventListener("submit", searchRetrieval);
  $("#test-model").addEventListener("click", testModel);
  $("#deepseek-key-form").addEventListener("submit", saveDeepSeekKey);
  $("#delete-model-key").addEventListener("click", clearDeepSeekKey);
  $("#theme-toggle").addEventListener("click", () => { const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark"; document.documentElement.dataset.theme = theme; try { localStorage.setItem("researchwiki.theme", theme); } catch (_) {} });
  $("#file-input").addEventListener("change", () => { $("#drop-label").textContent = $("#file-input").files[0]?.name || "拖入文件，或点击选择"; });
  const zone = $("#drop-zone");
  ["dragenter", "dragover"].forEach((name) => zone.addEventListener(name, (event) => { event.preventDefault(); zone.classList.add("drag-active"); }));
  ["dragleave", "drop"].forEach((name) => zone.addEventListener(name, (event) => { event.preventDefault(); zone.classList.remove("drag-active"); }));
  zone.addEventListener("drop", (event) => { const file = event.dataTransfer?.files[0]; if (!file) return; if (!/\.(pdf|docx|txt|md|markdown)$/i.test(file.name)) { toast("请选择 PDF、Word、TXT 或 Markdown 文件"); return; } if (file.size > 50 * 1024 * 1024) { toast("单个文件不能超过 50 MiB"); return; } const transfer = new DataTransfer(); transfer.items.add(file); $("#file-input").files = transfer.files; $("#drop-label").textContent = file.name; });
  let graphResizeTimer;
  window.addEventListener("resize",()=>{window.clearTimeout(graphResizeTimer);graphResizeTimer=window.setTimeout(()=>{if(state.activeView==="graph")renderGraph();},150);});
  window.addEventListener("popstate", () => {
    // Hash changes are restored below. Handle only same-URL history entries here.
    if (location.hash === state.routeHash) showView(location.hash.slice(1), undefined, {restore: true});
  });
  window.addEventListener("hashchange", () => showView(location.hash.slice(1), undefined, {restore: true}));
}

async function boot() {
  try { document.documentElement.dataset.theme = localStorage.getItem("researchwiki.theme") || "light"; } catch (_) { document.documentElement.dataset.theme = "light"; }
  bindEvents();
  await loadHealth();
  await loadOverview();
  showView(location.hash ? location.hash.slice(1) : "documents", undefined, {restore: true});
  renderAskHistory();
}

boot();
