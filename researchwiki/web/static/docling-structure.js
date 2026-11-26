// Optional sidecar. Displayed structure is never substituted for an original source.
window.ResearchStructure = (() => {
  const labels = {section_header: "章节", title: "标题", text: "正文", formula: "公式", picture: "图",
    caption: "图表题注", table: "表格", list_item: "列表", footnote: "脚注"};
  function mount(host, sid) {
    if (!host || !/^[0-9a-f]{64}$/.test(sid)) return;
    host.innerHTML = '<details class="wiki-supplement"><summary>PDF 结构与原文对齐</summary><div></div></details>';
    const details = host.querySelector("details"), body = host.querySelector("div");
    const base = "/api/documents/" + sid;
    let loaded = false, busy = false;
    function button(label, action) {
      const node = document.createElement("button");
      node.type = "button";
      node.className = "secondary";
      node.textContent = label;
      node.onclick = action;
      body.append(node);
    }
    function entry(node, row, page, data) {
      node.append(document.createTextNode(row.text || ""));
      if (row.alignment === "located") {
        const reference = document.createElement("details"), label = document.createElement("summary");
        label.textContent = "核对原文";
        reference.append(label);
        const output = document.createElement("div");
        reference.append(output);
        reference.addEventListener("toggle", async () => {
          if (!reference.open || output.textContent) return;
          output.textContent = "正在读取原文…";
          try {
            const args = new URLSearchParams({page, start:row.char_start, end:row.char_end,
              parser_id:data.parser_id, parser_version:data.parser_version});
            const source = await api(base + "/evidence?" + args);
            output.textContent = source.text;
            const link = document.createElement("a");
            link.href = base + "/file?inline=true#page=" + page;
            link.target = "_blank";
            link.rel = "noopener";
            link.textContent = " · 打开 PDF 第 " + page + " 页 ↗";
            output.append(link);
          } catch (error) { output.textContent = error.message || "暂时无法核对原文。"; }
        });
        node.append(reference);
      } else if (row.text) {
        node.append(document.createTextNode(row.alignment === "ambiguous" ? " · 同页多处匹配" : " · 未对齐"));
      }
    }
    async function load(generate = false, offset = 0) {
      if (busy) return;
      busy = true;
      body.textContent = generate ? "正在本机解析并对齐原文…" : "正在核对结构…";
      try {
        const data = await api(base + "/structure?limit=30&offset=" + offset, {method: generate ? "POST" : "GET"});
        if (!data.enabled) { body.textContent = "可在设置文件中启用 parser.docling.enabled。"; return; }
        if (!data.available) {
          body.textContent = data.stale ? "旧结构已失效，请重新生成。 " : "";
        } else {
          const mode = data.mode === "standard" ? "版面、表格与公式" : "原生文字模式";
          body.textContent = "Docling " + data.enhancer_version + " · " + mode + " · " +
            data.counts.located + " / " + data.counts.text_candidates + " 个文本项已定位";
          const list = document.createElement("ol");
          list.start = offset + 1;
          for (const item of data.items) {
            const li = document.createElement("li"), title = document.createElement("strong");
            const pages = [...new Set(item.regions.map(r => r.page_number))];
            title.textContent = (labels[item.kind] || item.kind) + (pages.length ? " · 第 " + pages.join("、") + " 页 " : " ");
            li.append(title);
            entry(li, item, item.page_number, data);
            if (item.cells?.length) {
              const table = document.createElement("details"), heading = document.createElement("summary");
              heading.textContent = item.rows + " 行 × " + item.columns + " 列";
              table.append(heading);
              for (const cell of item.cells) {
                const line = document.createElement("div");
                line.textContent = "行 " + (cell.row + 1) + " / 列 " + (cell.column + 1) + "　";
                entry(line, cell, item.page_number, data);
                table.append(line);
              }
              li.append(table);
            }
            list.append(li);
          }
          body.append(list);
          if (offset) button("上一页", () => load(false, Math.max(0, offset - 30)));
          if (offset + data.items.length < data.total) button("下一页", () => load(false, offset + data.items.length));
        }
        if (data.installed) button(data.available ? "重新生成结构" : "在本机生成结构", () => load(true));
        else if (!data.available) body.append(document.createTextNode("需要安装项目的 docling 可选依赖。"));
      } catch (error) {
        body.textContent = error.message || "结构暂不可用";
        button("重新读取", () => load());
      } finally { busy = false; }
    }
    details.addEventListener("toggle", () => { if (details.open && !loaded) { loaded = true; load(); } });
  }
  return {mount};
})();
