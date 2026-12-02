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
        const paperRelation=r.semantic==="CITES_PAPER" || r.semantic==="PROPOSES_METHOD";
        const endpoints=(paperRelation?'':wiki(r.source)+' ')+escapeHTML(r.label)+' '+wiki(r.target);
        const testimony=r.evidence_items[0];
        const snippet=(r.semantic==="IMPROVES_METHOD" || r.semantic==="VARIANT_OF") && testimony?.evidence_text ?
          '<blockquote class="map-evolution-quote">' + escapeHTML(testimony.evidence_text) + '</blockquote>' : '';
        return '<li>'+endpoints+snippet+'<details><summary>原文依据 · '+r.evidence_items.length+
          '</summary>'+r.evidence_items.map(graphEvidenceMarkup).join('')+'</details></li>';
      });
      rows+='<article class="map-timeline-paper"><h5>'+wiki(paper)+'</h5>'+
        (relations.length?'<ul>'+relations.join('')+'</ul>':'<span class="muted">尚无可定位的方法提出、改进、变体或引用记录</span>')+'</article>';
    }
    const previous=offset>0?'<button type="button" class="secondary" data-time-offset="'+Math.max(0,offset-size)+'">上一页</button>':'';
    const next=offset+size<total?'<button type="button" class="secondary" data-time-offset="'+(offset+size)+'">下一页</button>':'';
    panel.innerHTML='<h3>论文引用与方法演化</h3><p class="muted">年份来自提供原文的论文。方法提出、改进与变体均可展开核对。</p>'+
      (rows||'<p>当前范围没有论文。</p>')+
      (previous||next?'<nav aria-label="时间线分页">'+previous+' '+next+'</nav>':'');
    $$('[data-timeline-wiki]',panel).forEach(button=>button.addEventListener('click',()=>goToWikiPage(Number(button.dataset.timelineWiki))));
    $$('[data-time-offset]',panel).forEach(button=>button.addEventListener('click',()=>loadGraph('__all__',{
      ...options,timelineOffset:Number(button.dataset.timeOffset)
    })));
  }
};
