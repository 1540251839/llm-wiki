// Structured experiment evidence is loaded on demand from the immutable source.
window.ResearchExperiments = (() => {
  const categories = {main:"主实验", ablation:"消融实验", robustness:"鲁棒性", sensitivity:"参数敏感性", other:"其他实验"};
  const statuses = {strict:"严格可比", partial:"部分可比", incomparable:"不可比", unknown:"条件未知"};
  const fields = {task:"任务", dataset:"数据集", dataset_version:"版本", split:"划分", metric:"指标", unit:"单位",
    backbone:"骨干", protocol:"评价协议", aggregation:"聚合方式", seed_count:"种子数", experiment_type:"实验类型",
    verified_cell:"已定位的单元格", header_context:"表头限定", notes:"脚注限定", row_qualifiers:"行条件"};
  const E = value => escapeHTML(value ?? "");
  const origin = record => record.evidence_refs[0];
  const rowConditions = record => [record.dataset,record.split,...Object.entries(record.evaluation_protocol?.row_qualifiers || {})
    .map(([name,value]) => name+" "+value)].filter(Boolean).join(" · ");
  const tableURL = (sid, ref) => "/api/documents/" + encodeURIComponent(sid) + "/experiments/" +
    encodeURIComponent(ref.table_id) + "/region";
  const numberLink = record => {
    const ref = origin(record);
    return '<a target="_blank" rel="noopener" href="' + tableURL(record.source_id, ref) +
      '?row=' + ref.row + '&column=' + ref.column + '" title="查看原文表格中的单元格">' + E(ref.quote) + ' ↗</a>';
  };
  function paperMarkup(data) {
    const grouped = Object.keys(categories).map(type => {
      const rows = data.records.filter(r => r.experiment_type === type);
      if (!rows.length) return "";
      return '<details class="experiment-group" open><summary>' + categories[type] + ' · ' + rows.length +
        '</summary><div class="experiment-scroll"><table><thead><tr><th>方法</th><th>数据与划分</th><th>列标题</th><th>原文数值</th></tr></thead><tbody>' +
        rows.map(r => '<tr><th>' + E(r.method_name) + '</th><td>' + E([rowConditions(r), r.dataset_version].filter(Boolean).join(" · ") || "未明确") +
          '</td><td>' + E(origin(r).headers.join(" / ")) + '</td><td>' + numberLink(r) +
          (r.verification_status === "located" ? "" : " · 待核验") + '</td></tr>').join("") + '</tbody></table></div></details>';
    }).join("");
    const sources = data.tables.map(t => '<li><a target="_blank" rel="noopener" href="' + tableURL(data.source_id, t) + '">' +
      E([t.caption, t.subcaption].filter(Boolean).join(" · ") || "表格原图") + ' ↗</a> · <a target="_blank" rel="noopener" href="/api/documents/' +
      encodeURIComponent(data.source_id) + '/file?inline=true#page=' + t.page + '">PDF 第 ' + t.page + ' 页 ↗</a>' + (t.status === "pending_review" ? " · 行列待核验" : "") +
      t.footnotes.map(s => '<small>' + E(s) + '</small>').join("") + '</li>').join("");
    return grouped + (sources ? '<details><summary>原始表格与脚注 · ' + data.tables.length +
      '</summary><ul>' + sources + '</ul></details>' : '<p class="muted">未定位到可读取的实验表格。</p>');
  }
  function documentPanel(host, sid) {
    if (!host || !/^[a-f0-9]{64}$/.test(sid || "")) return;
    host.innerHTML = '<details class="wiki-supplement"><summary>结构化实验与原文表格</summary><div class="experiment-body"></div></details>';
    const details = host.querySelector("details"), body = host.querySelector(".experiment-body");
    let loaded = false;
    async function load(supplement) {
      body.textContent = "正在核对论文原件…";
      try {
        const data = await api("/api/documents/" + sid + "/experiments", {method:supplement ? "POST" : "GET"});
        if (!data.is_pdf) { body.textContent = "此资料没有 PDF 原件。"; return; }
        if (data.available) { body.innerHTML = paperMarkup(data); return; }
        body.innerHTML = '<button type="button" class="secondary">离线补充实验表格</button>';
        body.querySelector("button").addEventListener("click", () => load(true));
      } catch (error) { loaded = false; body.textContent = error.message || "实验表格暂不可用"; }
    }
    details.addEventListener("toggle", () => { if (details.open && !loaded) { loaded = true; load(false); } });
  }
  function comparisonPanel(host, ids) {
    if (!host) return;
    const key = ids.join(",");
    if (host.dataset.pages === key) return;
    host.dataset.pages = key;
    host.replaceChildren();
    if (ids.length < 2) return;
    host.innerHTML = '<details class="map-comparison-sheet"><summary>方法、实验条件与结果对比</summary><div class="experiment-body"></div></details>';
    const details = host.querySelector("details"), pane = host.querySelector(".experiment-body");
    let request = 0, loaded = false;
    async function compare(choices) {
      const current = ++request;
      try {
        const data = await api("/api/experiments/compare?page_ids=" + key +
          (choices ? "&choices=" + encodeURIComponent(choices.join(",")) : ""));
        if (request !== current || !pane.isConnected) return;
        const table = (head, body) => '<div class="experiment-scroll"><table><thead><tr>' + head.map(h=>'<th>'+h+'</th>').join("") +
          '</tr></thead><tbody>'+body+'</tbody></table></div>';
        const rows = (fn) => data.papers.map((p,i)=>'<tr><th>'+E(p.title)+'</th>'+fn(p,i)+'</tr>').join("");
        const chosen = data.papers.map(p=>p.records.find(r=>r.experiment_id === data.selected[p.source_id]));
        const methods = table(["论文","研究问题","方法机制","贡献（论文解读）"],rows(p=>["research_problem","methodology","contributions"]
          .map(k=>'<td>'+E([p.interpretation[k]].flat().filter(Boolean).join("；") || "尚未提取")+'</td>').join("")));
        const conditions = table(["论文","数据集和版本","划分","骨干与评价协议","种子数"],rows((p,i)=>{
          const r=chosen[i] || {}, protocol=r.evaluation_protocol || {};
          return [[r.dataset,r.dataset_version].filter(Boolean).join(" "),r.split,[protocol.backbone, protocol.protocol, protocol.aggregation].filter(Boolean).join(" / "),r.seed_count]
            .map(v=>'<td>'+E(v || "未报告")+'</td>').join("");
        }));
        const resultRows = rows((p,i) => {
          const r=chosen[i];
          if (!r) return '<td colspan="2">暂无可定位的实验值</td>';
          return '<td><select aria-label="选择 '+E(p.title)+' 的实验">'+p.records.map(item=>'<option value="'+E(item.experiment_id)+'"'+(item===r?' selected':'')+'>'+
            E([item.method_name,rowConditions(item), origin(item).headers.join("/"),origin(item).quote].filter(Boolean).join(" · "))+'</option>').join("")+
            '</select></td><td>'+numberLink(r)+(r.verification_status==='located'?'':' · 待核验')+'</td>';
        });
        const title = id => data.papers.find(p=>p.source_id===id).title;
        const pairs = data.comparisons.map(x=>'<li>'+E(title(x.left))+' / '+E(title(x.right))+' <strong>'+statuses[x.status]+'</strong>'+
          (x.different.length?' · 不同项 '+x.different.map(k=>fields[k]||k).join("、"):"")+
          (x.missing.length?' · 缺少 '+x.missing.map(k=>fields[k]||k).join("、"):"")+'</li>').join("");
        const ranking = (data.ranking_groups || []).map(group => {
          const label = (group.source_ids.length > 1 ? "并列第 " : "第 ") + group.rank + " 名";
          return '<li><strong>' + label + '</strong> · ' + E(group.value) + ' · ' +
            group.source_ids.map(id=>E(title(id))).join("、") + '</li>';
        }).join("");
        const selection = data.papers.map(p=>data.selected[p.source_id] || "").join(",");
        const exportURL = "/api/experiments/compare?page_ids="+encodeURIComponent(key)+"&choices="+encodeURIComponent(selection);
        const matrix = table(["论文","方法","数据集 / 版本","划分","指标 / 单位","原表数值","定位"],rows((p,i)=>{
          const r=chosen[i];
          if (!r) return '<td colspan="6">缺少可定位的实验记录</td>';
          const ref=origin(r);
          return [r.method_name,[r.dataset,r.dataset_version].filter(Boolean).join(" "),r.split,[r.metric,r.unit].filter(Boolean).join(" / ")]
            .map(v=>'<td>'+E(v || "未报告")+'</td>').join("")+
            '<td>'+numberLink(r)+'</td><td>第 '+E(ref.page)+' 页 · 行 '+E(ref.row)+' / 列 '+E(ref.column)+'</td>';
        }));
        pane.innerHTML = '<div class="top-actions"><a class="secondary" href="'+E(exportURL+"&format=csv")+'">导出 CSV</a><a class="secondary" href="'+E(exportURL+"&format=latex")+'">导出 LaTeX 三线表</a></div>'+
          '<p class="muted">导出保留原表数值、实验条件与来源定位；不可比或条件未知的记录不参与排名。</p>'+
          '<details open><summary>实验对照矩阵</summary>'+matrix+'</details>'+
          '<details><summary>研究方法</summary>'+methods+'</details><details open><summary>实验条件</summary>'+
          conditions+'</details><details open><summary>实验结果</summary>'+table(["论文","选择实验","原表数值"],resultRows)+
          '<ul>'+pairs+'</ul>'+(ranking?'<h4>同条件结果排序</h4><ul>'+ranking+'</ul>':"")+'</details>';
        [...pane.querySelectorAll("select")].forEach(s=>s.addEventListener("change",()=>{
          const selectors=[...pane.querySelectorAll("tbody tr select")];
          let index=0;
          compare(data.papers.map(p=>p.records.length?selectors[index++].value:""));
        }));
      } catch(error) {
        if (request===current) { pane.textContent = error.message || "比较暂不可用"; loaded=false; }
      }
    }
    details.addEventListener("toggle",()=>{if(details.open && !loaded){loaded=true;pane.textContent="正在读取实验条件…";compare();}});
  }
  return {documentPanel, comparisonPanel};
})();
