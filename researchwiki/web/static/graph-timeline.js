// Timeline events are dated by the publication that supplies the evidence.
window.ResearchGraphTimeline = {
  lineage(panel, history) {
    panel.hidden=!history.length;
    const events=history.slice().reverse().flatMap(version=>version.changes.map(event=>
      '<li>第 '+escapeHTML(version.revision)+' 版 · '+(event.type==='merge'?'合并':'拆分')+
      '<br>'+escapeHTML(event.before.map(graphCompactName).join('、'))+' → '+
      escapeHTML(event.after.map(graphCompactName).join('、'))+'</li>'));
    $('ul',panel).innerHTML=events.join('');
  },
  render(panel, timeline, options) {
    const items=timeline?.items||[], total=timeline?.total||0;
    const offset=timeline?.offset||0, size=timeline?.page_size||24;
    const wiki=node=>'<button class="inline-link" type="button" data-timeline-wiki="'+
      escapeHTML(node.page_id)+'">'+escapeHTML(graphCompactName(node.name))+'</button>';
    let previousYear, rows='';
    for(const paper of items){
      const year=paper.year||'年份待核实';
      if(year!==previousYear){
        rows+='<h4 class="map-timeline-year">'+escapeHTML(year)+'</h4>';
        previousYear=year;
      }
      const relations=paper.relations.map(r=>{
        const cited=r.semantic==="CITES_PAPER";
        const endpoints=(cited?'':wiki(r.source)+' ')+escapeHTML(r.label)+' '+wiki(r.target);
        return '<li>'+endpoints+'<details><summary>原文依据 · '+r.evidence_items.length+
          '</summary>'+r.evidence_items.map(graphEvidenceMarkup).join('')+'</details></li>';
      });
      rows+='<article class="map-timeline-paper"><h5>'+wiki(paper)+'</h5>'+
        (relations.length?'<ul>'+relations.join('')+'</ul>':'<span class="muted">暂无已定位的引用或方法演化关系</span>')+'</article>';
    }
    const previous=offset>0?'<button type="button" class="secondary" data-time-offset="'+Math.max(0,offset-size)+'">上一页</button>':'';
    const next=offset+size<total?'<button type="button" class="secondary" data-time-offset="'+(offset+size)+'">下一页</button>':'';
    panel.innerHTML='<h3>论文引用与方法演化</h3><p class="muted">按提供证据的论文年份排列，展开关系可核对原文。</p>'+
      (rows||'<p>当前范围没有论文。</p>')+
      (previous||next?'<nav aria-label="时间线分页">'+previous+' '+next+'</nav>':'');
    $$('[data-timeline-wiki]',panel).forEach(button=>button.addEventListener('click',()=>goToWikiPage(Number(button.dataset.timelineWiki))));
    $$('[data-time-offset]',panel).forEach(button=>button.addEventListener('click',()=>loadGraph('__all__',{
      ...options,timelineOffset:Number(button.dataset.timeOffset)
    })));
  }
};
