// Selection is explicit. Only stable IDs enter history or cross the request boundary.
window.ResearchAskMaterials = (() => {
  const selected = {wiki: new Set(), note: new Set()};
  let sequence = 0;
  let panel;
  const get = id => document.getElementById(id);
  function count() {
    if (panel) get("ask-material-count").textContent = String(selected.wiki.size + selected.note.size);
  }
  async function refresh() {
    const turn = ++sequence;
    if (!panel?.open) return;
    const kind = get("ask-material-kind").value;
    const query = get("ask-material-search").value.trim();
    const path = kind === "wiki" ? "/api/wiki/pages" : "/api/research-notes";
    const host = get("ask-material-list");
    try {
      const response = await fetch(path + "?" + new URLSearchParams({q: query, limit: "40"}));
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (turn !== sequence) return;
      const rows = (data.items || []).filter(row => kind === "note" || row.stable_id);
      host.replaceChildren();
      for (const row of rows) {
        const id = kind === "wiki" ? row.stable_id : row.id;
        const label = document.createElement("label"), input = document.createElement("input");
        input.type = "checkbox"; input.checked = selected[kind].has(id);
        input.onchange = () => {
          if (input.checked && selected[kind].size >= 4) {
            input.checked = false; get("ask-material-status").textContent = "每类最多选择四项。"; return;
          }
          if (input.checked) selected[kind].add(id); else selected[kind].delete(id);
          count();
        };
        label.append(input, document.createTextNode(row.display_title || row.title));
        host.append(label);
      }
      get("ask-material-status").textContent = !rows.length ? "没有匹配的材料。" :
        (data.total > rows.length ? "仅显示前 40 项，可搜索题名缩小范围。" : "");
    } catch {
      if (turn === sequence) { host.replaceChildren(); get("ask-material-status").textContent = "读取失败，请重新展开或搜索。"; }
    }
  }
  function restore(options = {}) {
    selected.wiki = new Set(options.context_wiki_keys || []);
    selected.note = new Set(options.context_note_ids || []);
    count(); refresh();
  }
  function init() {
    panel = get("ask-materials");
    panel.addEventListener("toggle", refresh);
    get("ask-material-kind").addEventListener("change", refresh);
    let timer;
    get("ask-material-search").addEventListener("input", () => { ++sequence; clearTimeout(timer); timer = setTimeout(refresh, 180); });
    get("ask-material-clear").addEventListener("click", () => restore());
  }
  function payload() {
    return {...(selected.wiki.size ? {context_wiki_keys: [...selected.wiki]} : {}),
      ...(selected.note.size ? {context_note_ids: [...selected.note]} : {})};
  }
  return {init, restore, payload};
})();
