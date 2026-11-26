/* Indexed chunks and answer-level retrieval diagnostics. All views are read-only. */
window.ResearchDiagnostics = (() => {
  const channels = {fts:"BM25", raw_fts:"原文 BM25", weighted_lexical:"词项", lexical:"词项",
    vector:"向量", raw_vector:"原文向量", source_vector:"原文向量", graph:"图邻居", original_text:"原文关键词", source:"原文",
    dataset_usage:"论文说明了所用数据集"};
  const expansions = {parent:"已扩展父块", neighbors:"已扩展相邻块", matched_child:"按预算保留子块", answer_passage:"已定位到相关原句"};

  function chunkMarkup(item, parent, sourceId, pageLabel) {
    const query = new URLSearchParams({page:item.page_number, start:item.char_start, end:item.char_end,
      parser_id:item.parser_id, parser_version:item.parser_version});
    const href = "/api/documents/" + encodeURIComponent(sourceId) + "/evidence?" + query;
    let paragraph = "<mark>" + escapeHTML(item.content) + "</mark>";
    if (parent) {
      // Backend offsets count Unicode code points; JS string offsets count UTF-16 code units.
      const chars = Array.from(parent.text);
      const start = item.char_start - parent.char_start, end = item.char_end - parent.char_start;
      paragraph = escapeHTML(chars.slice(0, start).join("")) + paragraph + escapeHTML(chars.slice(end).join(""));
    }
    const location = pageLabel + item.page_number + " · 字符 " + item.char_start + "–" + item.char_end;
    const pdf = pageLabel === "PDF 页 " ? ' · <a target="_blank" rel="noopener" href="/api/documents/' +
      encodeURIComponent(sourceId) + '/file?inline=true#page=' + Number(item.page_number) + '">打开本页 PDF ↗</a>' : "";
    return '<details class="chunk-item"><summary><strong>块 ' + (item.chunk_index + 1) +
      '</strong> ' + escapeHTML(item.section || "") + '<small>' + location + '</small></summary>' +
      '<small>' + (parent ? "父块 " + parent.char_start + "–" + parent.char_end + " · 高亮为子块" : "仅显示已核验子块") +
      ' · ' + escapeHTML(item.parser_id) + ' / ' + escapeHTML(item.splitter_tier) + '</small>' +
      '<pre>' + paragraph + '</pre><a target="_blank" rel="noopener" href="' + escapeHTML(href) +
      '">核对精确片段 ↗</a>' + pdf + '</details>';
  }

  function mount(container, sourceId) {
    container.innerHTML = '<details class="wiki-supplement chunk-browser"><summary>原文检索分块</summary><div aria-live="polite"></div></details>';
    const details = container.querySelector("details"), body = container.querySelector("div");
    let requested = false;
    async function load(offset) {
      body.textContent = "正在核对原文位置…";
      try {
        const data = await api("/api/documents/" + encodeURIComponent(sourceId) + "/chunks?limit=8&offset=" + offset);
        if (!body.isConnected) return;
        const end = offset + data.items.length;
        const pageLabel = data.pagination === "physical" ? "PDF 页 " : "文本页 ";
        body.innerHTML = data.items.map(item => chunkMarkup(item, data.parents[item.parent_chunk_id], sourceId, pageLabel)).join("") ||
          '<p>当前没有已索引的分块。</p>';
        if (data.total) {
          body.insertAdjacentHTML("beforeend", '<nav class="chunk-pages" aria-label="分块分页"><button type="button" class="secondary" data-prev' +
            (offset ? "" : " disabled") + '>上一页</button><span>' + (offset + 1) + '–' + end + ' / ' + data.total +
            '</span><button type="button" class="secondary" data-next' + (end < data.total ? "" : " disabled") + '>下一页</button></nav>');
          body.querySelector("[data-prev]").onclick = () => load(Math.max(0, offset - data.limit));
          body.querySelector("[data-next]").onclick = () => load(end);
        }
      } catch (error) {
        if (body.isConnected) {
          body.textContent = error.message || "分块预览暂不可用。";
          requested = false;
        }
      }
    }
    details.addEventListener("toggle", () => {
      if (details.open && !requested) {
        requested = true;
        load(0);
      }
    });
  }

  function trace(stages) {
    const flow = stages.find(stage => stage.stage === "evidence_flow");
    const selection = stages.find(stage => stage.stage === "evidence_selection");
    const relevance = stages.find(stage => stage.stage === "question_relevance");
    const needs = stages.find(s => s.stage === "evidence_needs");
    const labels = {direct: "有直接证据", background: "仅有背景材料", missing: "缺少依据"};
    let html = "";
    if (needs?.items?.length) {
      html += '<p>研究要点 · 补查 ' + Number(needs.retry_count || 0) + ' 次</p><ul>' +
        needs.items.map(r => '<li>' + escapeHTML(r.label || r.need) + ' · ' +
          escapeHTML(labels[r.status] || r.status) + (r.source_id ? ' · ' + escapeHTML(r.source_id.slice(0, 10)) : '') +
          '</li>').join("") + '</ul>';
    }
    if (relevance && Number.isInteger(relevance.selected)) {
      const label = relevance.facet === "dataset_usage" ? "直接说明所用数据集的证据" : "直接说明处理方法的证据";
      html += '<p>' + label + ' · ' + relevance.selected + ' 条</p>';
    }
    if (selection?.status === "fallback") {
      html += '<p>研究要点筛选暂不可用，本轮沿用已核对证据的候选顺序。</p>';
    } else if (selection && Number.isFinite(selection.selected)) {
      const facets = {method:"方法", experiments:"实验", limitations:"局限"};
      const covered = (selection.covered_sections || []).map(key => escapeHTML(facets[key] || key));
      html += '<p>研究要点筛选 · ' + Number(selection.candidates) + ' 条候选中保留 ' +
        selection.selected + ' 条 · 新增模型请求 ' + Number(selection.extra_model_calls || 0) + ' 次' +
        (covered.length ? ' · 涉及' + covered.join("、") : '') + '</p>';
    }
    if (!flow?.items?.length) return html;
    return html + '<p>送入上下文组装的候选证据</p><ol class="evidence-flow">' + flow.items.map(row => {
      const ranks = Object.entries(row.rrf_ranks || {}).map(([key, rank]) =>
        escapeHTML(channels[key] || key) + " #" + escapeHTML(rank));
      const signals = (row.signals || []).map(key => escapeHTML(channels[key] || key)).join("、");
      const verdict = row.cited ? "正文已引 [" + Number(row.citation_index) + "]" :
        row.in_context ? "已入上下文，正文未引" : "已召回，未入上下文";
      const location = /^page:(\d+)#chars=(\d+)-(\d+)$/.exec(row.locator || "");
      const span = location ? "第 " + location[1] + " 页 · 字符 " + location[2] + "–" + location[3] : "";
      return '<li><strong>' + escapeHTML(row.title) + '</strong> · ' + verdict +
        '<small>' + [span, row.claim_id ? "论断 " + escapeHTML(row.claim_id) : "", signals,
          ranks.length ? "RRF 各路名次 " + ranks.join("、") : "", expansions[row.expansion]].filter(Boolean).join(" · ") +
        '</small></li>';
    }).join("") + '</ol>';
  }
  return {mount, trace};
})();
