/* Standalone, framework-free showcase UI. Untrusted source text always uses textContent. */
(() => {
  'use strict';
  const ROOT = '/api/v1/legal';
  const PAGES = ['home','laws','procedures','cases','graph','chat','settings'];
  const TITLES = {home:'首页总览',laws:'法律知识库',procedures:'执法程序指引',cases:'相似案例检索',graph:'知识图谱',chat:'智能问答',settings:'系统设置'};
  const $ = (s) => document.querySelector(s);
  let token = '';
  let current = 'home';
  let lastCaseQuery = '';
  let recent = [];
  let pendingSearch = '';
  let activeCaseId = '';
  const TYPES = {condition:'适用条件',actor:'执行主体',approval:'审批权限',step:'办理步骤',deadline:'期限要求',exception:'例外情形',safeguard:'权利保障'};
  const COLORS = {law:'#745ee4',article:'#4b88df',procedure:'#0ba4bb',case:'#2daf82'};

  function el(tag, opts={}, ...children) {
    const node = document.createElement(tag);
    for (const [name, value] of Object.entries(opts)) {
      if (value == null) continue;
      if (name === 'class') node.className = value;
      else if (name === 'text') node.textContent = value;
      else if (name === 'onclick') node.addEventListener('click', value);
      else if (name === 'onchange') node.addEventListener('change', value);
      else if (name === 'onsubmit') node.addEventListener('submit', value);
      else if (name === 'style') Object.assign(node.style, value);
      else if (name === 'value') node.value = value;
      else if (name === 'checked') node.checked = !!value;
      else node.setAttribute(name, String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }
  function btn(name, fn, style='secondary') {return el('button',{class:'btn '+style,type:'button',onclick:fn},name);}
  function panel(title, ...content) {return el('section',{class:'panel'},el('div',{class:'panel-title'},title),el('div',{class:'panel-body'},...content));}
  function tag(name, cls='') {return el('span',{class:'pill '+cls},name);}
  function div(cls,...content) {return el('div',{class:cls},...content);}
  function p(text,cls='') {return el('p',{class:cls,text});}
  function h2(text) {return el('h2',{class:'page-heading'},text);}
  function field(label, control) {return el('div',{class:'field'},el('label',{},label),control);}
  function textInput(placeholder='',value='') {return el('input',{type:'search',placeholder,value});}
  function smallNote(text,kind='info') {return div('note '+kind,text);}
  function empty(title, detail, action) {return div('empty',el('strong',{text:title}),p(detail),action||'');}
  function status(msg, problem=false) {
    const box=$('#toast'); box.textContent=msg; box.style.background=problem?'#a53e40':'#254f87'; box.hidden=false;
    clearTimeout(status.timer); status.timer=setTimeout(()=>box.hidden=true,4100);
  }
  function actionLog(message) {recent.unshift({at:new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}),message});recent=recent.slice(0,8);}
  function route(page,query) {if(query) pendingSearch=query; if(location.hash==='#'+page) render();else location.hash=page;}
  function promptToken() {$('#token-input').value=''; $('#token-dialog').showModal();}
  function connected() {if(!token) throw new Error('请先配置本地法律服务访问令牌。');}
  async function api(path, options={}) {
    connected();
    const headers={Authorization:'Bearer '+token};
    if(!(options.body instanceof FormData)) headers['Content-Type']='application/json';
    const response=await fetch(ROOT+path,{...options,headers:{...headers,...(options.headers||{})}});
    let payload=null;
    try{payload=await response.json();}catch{}
    if(!response.ok) throw new Error((payload&&payload.detail)||`服务返回 HTTP ${response.status}`);
    return payload;
  }
  async function loadPage(doRender) {
    try{await doRender();}catch(e){$('#view').append(empty('暂时无法读取数据',e.message,btn('配置连接',promptToken,'outline')));}
  }
  function renderFrame(page,title,description,compact=true) {
    const main=$('#main');main.replaceChildren();
    main.append(el('section',{class:'hero'+(compact?' compact':'')},el('h1',{text:title}),p(description)));
    const area=div('stack');area.id='view';main.append(area);
    for(const link of document.querySelectorAll('#nav a')){
      const active=link.getAttribute('data-page')===page;
      link.classList.toggle('active',active);
      if(active) link.setAttribute('aria-current','page'); else link.removeAttribute('aria-current');
    }
    return area;
  }
  function getPage() {const n=location.hash.slice(1).split('?')[0];return PAGES.includes(n)?n:'home';}
  async function render() {
    const page=getPage(); current=page;
    document.title=`${TITLES[page]} · 公安执法法律知识与案例检索系统`;
    const handlers={home:renderHome,laws:renderLaws,procedures:renderProcedures,cases:renderCases,graph:renderGraph,chat:renderChat,settings:renderSettings};
    await handlers[page]();
  }
  const overviewStat = (icon,name,value,unit,sub) => div('panel stat-card',div('stat-icon',icon),div('',el('h3',{text:name}),div('stat-number',(value??'—')+' ',el('span',{class:'small'},unit)),p(sub,'muted small')));
  function homeQuestion(text,target='chat') {return btn(text,()=>route(target,text),'outline sm');}
  async function renderHome() {
    const area=renderFrame('home','服务公安执法实务的法律知识与案例智能检索平台',
      '查法规　 |　 明程序　 |　 找案例　 |　 问问题　 |　 构知识',false);
    const hero=$('.hero');
    const bar=div('hero-search');
    const input=el('input',{placeholder:'请输入法律问题、程序问题或案件描述','aria-label':'全局检索'});
    input.addEventListener('keydown',e=>{if(e.key==='Enter')route('chat',input.value.trim());});
    bar.append(el('span',{style:{fontSize:'24px',padding:'8px 7px',color:'#7393c4'}},'⌕'),input,btn('检　索',()=>route('chat',input.value.trim()),'primary'));hero.append(bar);
    const row=div('grid grid-3',overviewStat('▤','法律法规','—','个版本','审核后可检索的法规'),overviewStat('▣','执法程序','—','项','经过审核的程序事项'),overviewStat('▱','典型案例','—','件','本地导入的 LeCaRD 候选'));
    area.append(row);
    const quick=div('quick-grid');
    [['▤','法规查询','laws'],['▣','程序查询','procedures'],['⌕','案例检索','cases'],['▥','综合问答','chat']].forEach(([ico,label,page])=>quick.append(el('button',{class:'quick-card',type:'button',onclick:()=>route(page)},el('span',{class:'quick-icon'},ico),label)));
    const scen=div('scenes');
    [['⚖','治安类案件执法参考','查询相关法律依据、程序与案例','在什么情况下可以进行口头传唤？'],
     ['▤','法律条款精确定位','按法规名称与条号查看原文','治安管理处罚法 传唤'],
     ['◈','刑事类案检索场景','使用本地导入的 LeCaRD 数据','盗窃电动自行车案件 事实争点']]
     .forEach(([ico,title,desc,query],idx)=>scen.append(el('button',{class:'scene',onclick:()=>route(idx===2?'cases':'chat',query)},div('scene-icon',ico),div('',el('strong',{text:title}),el('span',{class:'desc',text:desc})),el('span',{class:'chev'},'›'))));
    const act=div('activity');
    const refreshRecent=()=>{act.replaceChildren();if(!recent.length)act.append(p('尚无本次会话操作记录。页面不会显示虚构的最近动态。','muted small'));
      else recent.forEach(r=>act.append(div('activity-line',div('activity-mark','•'),el('span',{style:{flex:1},text:r.message}),el('span',{class:'muted small',text:r.at}))));};
    refreshRecent();
    area.append(div('grid grid-2',div('stack',panel('⚡　快速入口',quick),panel('◷　最近动态',act)),panel('▣　推荐演示场景',scen)));
    if(token){try{const data=await api('/demo/overview');if(current!=='home')return;
      row.replaceChildren(overviewStat('▤','法律法规',data.law_versions,'个版本','审核后可检索的法规'),
       overviewStat('▣','执法程序',data.procedures,'项','经过审核的程序事项'),
       overviewStat('▱','典型案例',data.cases,'件','本地导入的 LeCaRD 候选'));
      }catch(e){area.append(smallNote(e.message));}}
    else area.prepend(smallNote('尚未连接本地 API。连接后统计数字将读取实际数据库，不使用设计图中的示例数字。'));
  }

  async function renderLaws(){
    const area=renderFrame('laws','法律知识库','整理经核验的法规原文、条款和版本；提供条号定位与来源回查。');
    const search=textInput('法规名称、法条或关键词');search.value=pendingSearch||'';pendingSearch='';
    const dateFilter=el('input',{type:'date','aria-label':'历史法律生效时点（选填）'});
    const form=div('panel filters',field('法规或条文关键词',search),field('历史法律时点（可选）',dateFilter),btn('⌕  检索',()=>searchLaws(search.value.trim()),'primary'),btn('重置',()=>{search.value='';dateFilter.value='';searchLaws('');}));
    area.append(form);
    const results=div('panel');const detail=div('panel');area.append(div('split',results,detail));
    async function searchLaws(query){
      results.replaceChildren(el('div',{class:'panel-title',text:'法律法规与条款列表'}),div('panel-body',p('正在检索…','muted')));detail.replaceChildren();
      try{
        const data=await api('/laws/search?query='+encodeURIComponent(query)+'&top_k=30'+(dateFilter.value?'&as_of='+encodeURIComponent(dateFilter.value):''));
        const hits=data.items||[];
        results.replaceChildren(el('div',{class:'panel-title'},'法律法规与条款列表',tag('共 '+hits.length+' 条','grey')));
        const list=div('panel-body scroll-panel');results.append(list);
        if(!hits.length){list.append(empty('尚无符合条件的已审核条款', '请先在「系统设置」导入法规原文并人工审核，再执行查询。'));return;}
        function pick(hit,card){for(const n of list.querySelectorAll('.doc-row'))n.classList.remove('selected');card.classList.add('selected');
          detail.replaceChildren(el('div',{class:'panel-title'},'条文内容与出处'),div('panel-body',el('h2',{text:hit.law_name}),
            div('badge-row',tag('已审核','green'),tag(hit.version,'purple'),tag(hit.article_label)),
            el('p',{class:'metadata',text:'施行日期：'+hit.effective_from+'　|　来源指纹：'+hit.source_id.slice(0,12)+'…'}),
            el('h3',{class:'section-caption',text:hit.article_label+' 原文'}),div('sourcequote',hit.text),
            el('h3',{class:'section-caption',text:'原文定位'}),...
            hit.source_spans.map(s=>div('details-row',el('strong',{text:'第'+s.page_number+'页 · 字符 '+s.char_start+'–'+s.char_end}),
              el('span',{text:s.quote.slice(0,350)}))),
            hit.source_url&&/^https:\/\//.test(hit.source_url)?el('a',{class:'btn outline',href:hit.source_url,target:'_blank',rel:'noopener noreferrer'},'查看权威来源网站 ↗'):smallNote('暂无可用 HTTPS 来源链接。')));
        }
        hits.forEach((hit,i)=>{const card=div('doc-row',div('row between',el('h3',{text:hit.law_name}),tag(hit.article_label)),
          div('badge-row',tag(hit.version,'purple'),tag('已审核','green')),
          p(hit.text.slice(0,130)+(hit.text.length>130?'…':''),'muted small'));
          card.tabIndex=0;card.role='button';card.addEventListener('click',()=>pick(hit,card));
          card.addEventListener('keydown',ev=>{if(ev.key==='Enter')pick(hit,card);});list.append(card);if(i===0)pick(hit,card);});
        actionLog('检索了法规条文：'+(query||'全部'));
      }catch(e){results.append(empty('法规检索未完成',e.message,btn('连接服务',promptToken)));}
    }
    await searchLaws(search.value.trim());
  }

  async function renderProcedures(){
    const area=renderFrame('procedures','执法程序指引','按适用条件、审批权限、办理步骤和期限展示经过审核的程序要求。');
    const input=textInput('请输入程序名称（例如：传唤）');input.value=pendingSearch||'';pendingSearch='';
    area.append(div('panel filters',field('程序查询',input),btn('⌕  检索',()=>load(input.value.trim()),'primary')));
    const list=div('panel');const right=div('panel');area.append(div('split',list,right));
    async function load(query){list.replaceChildren(el('div',{class:'panel-title',text:'程序事项列表'}));right.replaceChildren();
      try{const {items}=await api('/procedures?query='+encodeURIComponent(query));
        const box=div('panel-body');list.append(box);
        if(!items.length){box.append(empty('尚无已审核的程序知识','需要先导入有出处的法律条文，再录入并审核程序要求。'));return;}
        async function show(procedure_id){try{const data=await api('/procedures/'+encodeURIComponent(procedure_id));const p=data.procedure;
          const stages=div('procedure-stage');['condition','approval','step','deadline','safeguard'].forEach(t=>stages.append(div('stage',TYPES[t])));
          const reqs=div('requirements');p.requirements.forEach(r=>{const card=div('requirement',el('h4',{text:TYPES[r.requirement_type]}),pText(r.text),
            div('sources-inline',...r.article_ids.map(id=>tag('条文依据 '+id.slice(0,11)+'…','grey'))));reqs.append(card);});
          right.replaceChildren(el('div',{class:'panel-title',text:p.name+' · 办理指引'}),stages,
            div('panel-body',smallNote('以下字段经人工审核，仍须结合具体事实、法条版本与现行规定核验。'),reqs,
             el('h3',{class:'section-caption',text:'关联条文原文'}),...
             Object.entries(data.articles).map(([id,a])=>div('requirement',el('strong',{text:a.article_label+'（'+id.slice(0,12)+'…）'}),div('sourcequote',a.text.slice(0,800))))));
        }catch(e){right.replaceChildren(empty('程序内容不可读取',e.message));}}
        items.forEach((item,i)=>{const row=div('doc-row',el('h3',{text:item.name}),
          div('badge-row',tag(item.case_domain==='criminal'?'刑事':'行政','purple'),tag('已审核','green'),tag(item.requirement_count+' 项要求')));
          row.tabIndex=0;row.role='button';row.addEventListener('click',()=>show(item.procedure_id));box.append(row);if(i===0)show(item.procedure_id);});
        actionLog('查询了执法程序：'+(query||'全部'));
      }catch(e){list.append(empty('程序查询未完成',e.message,btn('连接服务',promptToken)));}}
    await load(input.value.trim());
  }
  function pText(text){return el('p',{style:{whiteSpace:'pre-wrap',lineHeight:'1.8',fontSize:'13px'},text});}

  async function renderCases(){
    const area=renderFrame('cases','相似案例检索','基于 LeCaRD 刑事司法案例进行可解释的本地检索与事实对比。结果仅供参考。');
    const query=el('textarea',{placeholder:'输入案件基本事实、争议焦点等；或者从官方 LeCaRD 查询示例中选择。'});
    query.value=pendingSearch||lastCaseQuery;pendingSearch='';
    const example=el('select',{},el('option',{value:''},'— 选择已导入的 LeCaRD 查询 —'));
    let chosenQueryId='';
    example.addEventListener('change',()=>{const opt=example.selectedOptions[0];query.value=opt.dataset.question||query.value;chosenQueryId=opt.value;});
    const searchBar=div('panel padded stack',div('row wrap between',el('h2',{class:'page-heading',text:'案件描述 / 检索要求'}),tag('刑事司法类案','purple')),
      field('案件事实',query),div('row wrap',field('官方查询示例',example),btn('⌕ 检索',()=>run(query.value.trim(),chosenQueryId),'primary'),
      btn('清空',()=>{query.value='';chosenQueryId='';example.value='';},'secondary')),
      smallNote('本页显示 BM25 字符 N-gram 相关性得分，并非 96% 相似概率，也不是公安行政处罚事实认定。'));
    area.append(searchBar);
    const left=div('panel'),right=div('panel');area.append(div('split case-split',left,right));
    function reset(){left.replaceChildren(el('div',{class:'panel-title',text:'相似案例检索结果'}));right.replaceChildren(el('div',{class:'panel-title',text:'候选案例详情与来源'}));}
    reset();
    if(!token){left.append(empty('尚未连接案例数据库','请先输入本地服务令牌。',btn('连接服务',promptToken)));return;}
    try{const data=await api('/cases/queries?limit=50');(data.items||[]).forEach(item=>{
      const opt=el('option',{value:item.pool_size?item.query_id:'',text:'LeCaRD 查询 '+item.query_id+(item.pool_size?'（候选池 '+item.pool_size+'）':'（已导入全库搜索）')});opt.dataset.question=item.query_text;example.append(opt);});}
    catch(e){left.append(empty('无法加载查询示例',e.message));}
    async function run(text,queryId){reset();if(!text){left.append(empty('请输入案件事实','系统将匹配已导入的 LeCaRD 刑事司法候选案例。'));return;}
      lastCaseQuery=text;left.append(div('loading','正在检索案例…'));
      try{const result=await api('/cases/search',{method:'POST',body:JSON.stringify({query:text,top_k:12,query_id:queryId||''})});
        const items=result.items||[];if(result.note && result.pool_mode==='imported_corpus')status('已使用导入库进行相关性检索');reset();left.firstChild.append(tag(items.length+' 条匹配 / 扫描 '+result.total_scanned+' 篇','grey'));
        const list=div('panel-body result-list');left.append(list);
        if(!items.length){list.append(empty('没有找到可匹配的候选案例',result.total_scanned?'试试更具体的案件事实关键词。':'请在本地执行 LeCaRD ZIP 导入命令。'));return;}
        async function show(item,card){for(const c of list.children)c.classList.remove('selected');card.classList.add('selected');activeCaseId=item.case_id;
          try{const detail=await api('/cases/'+encodeURIComponent(item.case_id));
            right.replaceChildren(el('div',{class:'panel-title',text:'当前查询 vs 候选案例'}),div('panel-body',
              el('h2',{text:detail.title}),div('badge-row',tag('LeCaRD','purple'),tag('BM25 匹配得分 '+item.score)),
              el('h3',{class:'section-caption',text:'候选案例基本事实'}),div('sourcequote',detail.facts.slice(0,2400)),
              el('h3',{class:'section-caption',text:'检索关键词重叠'}),
              div('badge-row',...item.matched_terms.map(x=>tag(x))),
              el('h3',{class:'section-caption',text:'裁判结果（原数据字段）'}),pText(detail.outcome||'原记录未提供该字段。'),
              el('h3',{class:'section-caption',text:'来源与回查'}),
              div('details-row',el('strong',{text:'数据集'}),el('span',{text:detail.source_label})),
              div('details-row',el('strong',{text:'候选文件位置'}),el('span',{text:detail.archive_name+' / '+detail.source_member})),
              div('details-row',el('strong',{text:'内容 SHA-256'}),el('span',{class:'mono',text:detail.record_hash})),
              el('details',{},el('summary',{text:'展开源文书正文片段（qw）'}),div('sourcequote',detail.full_text.slice(0,3500))),
              smallNote('原始候选文书不自带争点标注；此界面不将系统关键词匹配解释为人工确认的法定相似性。')));
          }catch(e){right.replaceChildren(empty('案例详情不可用',e.message));}}
        items.forEach((item,index)=>{const card=div('case-result',div('row between',div('row',div('rank',index+1),
          el('h3',{text:item.title})),el('span',{class:'score',text:item.score+' 分'})),
          p(item.facts.slice(0,180)+(item.facts.length>180?'…':''),'case-snippet'),
          div('badge-row',tag('LeCaRD','purple'),tag('BM25 字符 N-gram'),...
          item.matched_terms.slice(0,3).map(t=>tag(t,'grey'))));
          card.tabIndex=0;card.role='button';card.addEventListener('click',()=>show(item,card));
          card.addEventListener('keydown',ev=>{if(ev.key==='Enter')show(item,card);});list.append(card);if(index===0)show(item,card);});
        actionLog('检索了相似案例：'+text.slice(0,26));
      }catch(e){reset();left.append(empty('案例检索未完成',e.message));}}
    if(query.value.trim())await run(query.value.trim(),chosenQueryId);
    else left.append(empty('输入案情即可查询','也可选择已导入的 LeCaRD 官方查询样本进行演示。'));
  }

  async function renderGraph(){
    const area=renderFrame('graph','法律知识图谱','以法规、条文和程序事项构建具有来源依据的关系图谱。');
    const legend=div('graph-legend',...Object.entries(COLORS).map(([kind,color])=>div('',el('span',{class:'legend-dot',style:{background:color}}),({law:'法规版本',article:'法条',procedure:'程序事项',case:'案例'}[kind]))));
    const graphBox=div('panel padded stack',div('row between',el('h2',{class:'page-heading',text:'关联知识图谱'}),legend),div('graph-area'));
    const detail=div('panel graph-right',el('div',{class:'panel-title',text:'实体详情'}));
    area.append(div('split case-split',graphBox,detail));
    try{const result=await api('/graph');const nodes=result.nodes||[],edges=result.edges||[];
      if(!nodes.length){graphBox.lastChild.append(empty('知识图谱暂为空','导入并审核法规后即可显示法规—条文关系；进一步审核程序要求后出现程序关联。'));return;}
      const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 760 520');
      svg.setAttribute('role','img');svg.setAttribute('aria-label','已审核法律知识节点关系');graphBox.lastChild.append(svg);
      const shown=nodes.slice(0,48),edgeSet=new Set(shown.map(n=>n.id));
      const coords=new Map();shown.forEach((n,i)=>{const a=(i*2.399963)+.45;const r=35+Math.sqrt(i/Math.max(1,shown.length))*206;
        coords.set(n.id,{x:380+Math.cos(a)*r*1.45,y:260+Math.sin(a)*r});});
      const NS='http://www.w3.org/2000/svg';
      function S(tag,attrs={},text=''){const n=document.createElementNS(NS,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,String(v)));if(text)n.textContent=text;return n;}
      edges.filter(e=>edgeSet.has(e.source)&&edgeSet.has(e.target)).forEach(e=>{
        const a=coords.get(e.source),b=coords.get(e.target);svg.append(S('line',{x1:a.x,y1:a.y,x2:b.x,y2:b.y,class:'graph-edge'}));});
      function select(n){const related=edges.filter(e=>e.source===n.id||e.target===n.id);
        detail.replaceChildren(el('div',{class:'panel-title',text:'实体详情 · 已审核来源'}),div('panel-body',
          el('h2',{text:n.label}),div('badge-row',tag({law:'法律法规',article:'法律条文',procedure:'程序事项',case:'案例'}[n.kind]||'实体')),
          el('h3',{class:'section-caption',text:'关联关系 ('+related.length+')'}),...
          related.slice(0,18).map(e=>div('details-row',el('strong',{text:e.relation}),
            el('span',{text:shown.find(x=>x.id===(e.source===n.id?e.target:e.source))?.label||'另一实体'}))),
          smallNote('图谱中只显示人工审核的来源关系；未审核候选关系不会自动作为法律事实。')));
      }
      shown.forEach((n,i)=>{const c=coords.get(n.id);const g=S('g',{class:'graph-node','tabindex':0,'role':'button','aria-label':n.label});
        const circle=S('circle',{cx:c.x,cy:c.y,r:n.kind==='law'?39:n.kind==='procedure'?34:29,fill:COLORS[n.kind]||'#6b8ab6'});
        const label=(n.label.length>8?n.label.slice(0,8)+'…':n.label);
        g.append(circle,S('text',{x:c.x,y:c.y+4,'text-anchor':'middle'},label));
        g.addEventListener('click',()=>{svg.querySelectorAll('.graph-node').forEach(a=>a.classList.remove('selected'));g.classList.add('selected');select(n);});
        g.addEventListener('keydown',ev=>{if(ev.key==='Enter')g.dispatchEvent(new Event('click'));});svg.append(g);if(i===0){g.classList.add('selected');select(n);}});
      actionLog('浏览了知识图谱');
    }catch(e){graphBox.lastChild.append(empty('图谱暂时不可用',e.message));}
  }

  async function renderChat(){
    const area=renderFrame('chat','智能问答','基于已审核法规、程序与 LeCaRD 类案返回可回查的证据摘要，不编造法律结论。');
    const thread=div('panel'),sources=div('panel');
    thread.append(el('div',{class:'panel-title',text:'法律知识助手 · 证据检索模式'}));
    const chat=div('chat-thread');thread.append(chat);
    const input=el('textarea',{placeholder:'请输入法律问题、程序问题，或描述案件事实…','aria-label':'法律问题'});
    const form=div('chat-input',input,btn('发送',()=>send(input.value.trim()),'primary'));thread.append(form);
    sources.append(el('div',{class:'panel-title',text:'来源与参考'}));const references=div('refs');sources.append(references);
    area.append(div('chat-layout',thread,sources));
    const suggestions=div('row wrap',el('span',{class:'muted small',text:'示范提问：'}),
      ...['什么情况下可以口头传唤？','传唤有哪些程序要求和参考案例？','检索盗窃电动车相关刑事案例'].map(t=>homeQuestion(t,'chat')));
    area.append(suggestions);
    chat.append(smallNote('只对真实入库的已审核法律、程序和案例提供证据摘要；没有可靠来源时会明确提示证据不足。'));
    async function send(text){if(!text)return;input.value='';chat.append(div('bubble user',text),div('loading','检索已审核证据中…'));
      references.replaceChildren();chat.scrollTop=chat.scrollHeight;
      try{const result=await api('/qa/ask',{method:'POST',body:JSON.stringify({query:text})});chat.lastChild.remove();
        const reply=div('bubble assistant',el('div',{class:'badge-row'},tag(result.status==='answerable'?'多源证据已检索':'证据不足或部分可用','orange'),...
         result.intents.map(it=>tag(({law_query:'法规',procedure_query:'程序',case_retrieval:'案例',scenario_analysis:'情景分析'})[it]))));
        if(!result.sections.length) reply.append(empty('现有数据不足以回答','请先导入法规或 LeCaRD 候选案例；当前不会生成无依据的法律条文和案例。'));
        result.sections.forEach(s=>reply.append(div('answer-section',el('h4',{text:s.title}),p(s.text),
          div('sources-inline',...s.citation_ids.map(id=>tag('来源 '+id,'grey'))))));
        if(result.missing_facts.length)reply.append(div('note',el('strong',{text:'需要核实的关键条件'}),...
          result.missing_facts.map(t=>p(t,'small'))));
        reply.append(smallNote(result.warning));chat.append(reply);
        if(!result.citations.length)references.append(empty('暂无来源记录','没有实际检索到符合条件的证据。'));
        result.citations.forEach(c=>{const row=div('ref-item',el('h4',{text:c.id+' · '+c.title}),
          p(c.type==='law'?('版本：'+c.version+'\n'+c.text.slice(0,320)):c.type==='case'?('LeCaRD · '+c.source_member):'程序要求依据：'+(c.article_ids||[]).join(', ')),
          c.source_url&&/^https:\/\//.test(c.source_url)?el('a',{href:c.source_url,target:'_blank',rel:'noopener noreferrer'},'查看发布机关来源 ↗'):'');
          references.append(row);});
        actionLog('进行了检索问答：'+text.slice(0,25));
      }catch(e){chat.lastChild.remove();chat.append(empty('智能问答未完成',e.message,btn('配置连接',promptToken)));}
      chat.scrollTop=chat.scrollHeight;
    }
    input.addEventListener('keydown',ev=>{if(ev.key==='Enter'&&!ev.shiftKey){ev.preventDefault();send(input.value.trim());}});
    if(pendingSearch){input.value=pendingSearch;pendingSearch='';await send(input.value);}
  }

  async function renderSettings(){
    const area=renderFrame('settings','系统设置与数据导入','本地演示管理：连接令牌、法规原文导入、来源审核与 LeCaRD 离线导入指引。');
    const tokenStatus=panel('①　服务连接',p(token?'已在本页面连接本地 API。令牌只保存在当前页面运行内存。':'尚未连接。请填写 RESEARCHWIKI_LEGAL_API_TOKEN 环境变量对应的令牌。','muted'),btn('连接 / 修改令牌',promptToken,'primary'));
    const file=el('input',{type:'file',accept:'.txt,.md,.docx,.pdf'});
    const lawName=el('input',{placeholder:'与原件一致的法规全称'});
    const lawVer=el('input',{placeholder:'版本标签，例如：经核验的修订年份'});
    const lawIssuer=el('input',{placeholder:'核验后的发布机关'});
    const lawUrl=el('input',{type:'url',placeholder:'https:// 权威原文链接'});
    const lawDate=el('input',{type:'date'});
    const lawStatus=el('select',{},el('option',{value:'unknown'},'状态待核实'),el('option',{value:'current'},'现行（需要人工核验）'),
       el('option',{value:'historical'},'历史版本（需配置终止日期）'));
    const uploadBox=panel('②　导入法规原文（待审核）',
      div('grid grid-2-even',field('法规原件',file),field('法律名称',lawName),field('版本说明',lawVer),field('发布机关',lawIssuer),
       field('发布机关原文链接',lawUrl),field('生效日期',lawDate),field('时效标记',lawStatus)),
      div('row',btn('上传待审核法规',async()=>{
        if(!file.files[0])return status('请选择原始文件',true);
        const metadata={law_name:lawName.value.trim(),version_label:lawVer.value.trim(),issuer:lawIssuer.value.trim(),
          source_url:lawUrl.value.trim(),effective_from:lawDate.value||null,status:lawStatus.value};
        const data=new FormData();data.append('file',file.files[0]);data.append('metadata',JSON.stringify(metadata));
        try{const result=await api('/ingest',{method:'POST',body:data});status('已导入待审核法规，条文 '+result.article_count+' 条');loadReviews();}
        catch(e){status(e.message,true);}
      },'primary')),
      smallNote('本操作只上传和解析，不能自动宣称现行有效。审批前必须亲自比对权威原文、实施日期和条号。'));
    const pendingBox=div('panel');
    async function loadReviews(){pendingBox.replaceChildren(el('div',{class:'panel-title',text:'③　法规来源审核队列'}));
      try{const data=await api('/laws?include_pending=true&limit=100');const box=div('panel-body stack');pendingBox.append(box);
        if(!data.items.length){box.append(p('暂无已导入法规。','muted'));return;}
        data.items.forEach(item=>{const row=div('doc-row',div('row between',el('h3',{text:item.metadata.law_name}),tag(item.review_status,item.review_status==='approved'?'green':'orange')),
          p(item.metadata.version_label+' · '+item.metadata.issuer,'metadata'),
          p(item.source_valid?'原文与解析器状态正常':'原文失效 / 无法定位','metadata'));
          if(item.review_status!=='approved'){
            const checkbox=el('input',{type:'checkbox','aria-label':'已经人工核对该法规原文及生效信息'});
            row.append(div('checkrow',checkbox,el('span',{text:'我已逐项核对原文来源、法条及生效日期'})),
              btn('审核通过',async()=>{if(!checkbox.checked){status('请先核对并勾选原文审核确认',true);return;}
                try{await api('/review/claim',{method:'POST',body:JSON.stringify({law_version_id:item.law_version_id,
                  decision:'approved',reason:'人工确认原文来源、效力日期及条款准确',verified_source:true})});status('审核记录已保存');loadReviews();}
                catch(e){status(e.message,true);}},'primary sm'));}
          box.append(row);});
      }catch(e){pendingBox.append(div('panel-body',smallNote(e.message)));}}
    // Lightweight curated Procedure Wiki editor: never auto-approves generated rules.
    const procName=el('input',{placeholder:'例：某执法程序（人工命名）'});
    const procDomain=el('select',{},el('option',{value:'administrative'},'行政程序'),el('option',{value:'criminal'},'刑事程序'));
    const procType=el('select',{},...Object.entries(TYPES).map(([value,name])=>el('option',{value,text:name})));
    const procText=el('textarea',{placeholder:'根据所选法律原文人工编写要求；请保持适用条件、主体、期限和例外的准确性。'});
    const procArticle=el('select',{},el('option',{value:''},'请先检索已审核条文'));
    const articleQuery=el('input',{placeholder:'搜索已审核法规或条文'});
    let availableArticles=[];
    async function loadArticles(){
      procArticle.replaceChildren(el('option',{value:''},'请选择已审核条文'));
      try{const data=await api('/laws/search?query='+encodeURIComponent(articleQuery.value.trim())+'&top_k=30');
        availableArticles=data.items||[];
        availableArticles.forEach((item,index)=>procArticle.append(el('option',{value:String(index),text:item.law_name+' '+item.article_label+' · '+item.version})));
        if(!availableArticles.length)status('没有可用的已审核条文，请先完成法规审核',true);
      }catch(e){status(e.message,true);}
    }
    async function saveProcedure(){
      const name=procName.value.trim(),rule=procText.value.trim(),idx=procArticle.value;
      if(!name||!rule||idx==='')return status('请填写名称、要件文本并选择来源条文',true);
      const article=availableArticles[Number(idx)];
      if(!article||!article.source_spans?.length)return status('所选条文缺少可回查的原文跨度',true);
      const buf=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(name+'\0'+procDomain.value));
      const key='procedure:'+Array.from(new Uint8Array(buf)).map(n=>n.toString(16).padStart(2,'0')).join('');
      const payload={procedure_id:key,name,case_domain:procDomain.value,
        requirements:[{requirement_type:procType.value,text:rule,
          article_ids:[article.article_id],source_span_ids:article.source_spans.map(s=>s.source_span_id)}]};
      try{await api('/procedures',{method:'POST',body:JSON.stringify(payload)});
        status('程序知识已保存为待审核；不会进入默认查询。');loadProcedureReviews();
      }catch(e){status(e.message,true);}
    }
    const procReviewBox=div('stack');
    async function loadProcedureReviews(){procReviewBox.replaceChildren();
      try{const result=await api('/procedures?include_pending=true');
        if(!result.items.length){procReviewBox.append(p('暂无程序知识记录。','muted'));return;}
        result.items.forEach(item=>{const row=div('doc-row',div('row between',el('strong',{text:item.name}),tag(item.review_status,item.review_status==='approved'?'green':'orange')),
          p(item.requirement_count+' 项已关联来源条文的要求','small muted'));
          if(item.review_status!=='approved'){
            const checked=el('input',{type:'checkbox','aria-label':'已核对程序要求和原文支持关系'});
            row.append(div('checkrow',checked,'我已核验这项程序要求与所引条文一致'),
            btn('确认发布',async()=>{if(!checked.checked)return status('必须先核对来源',true);
              try{await api('/procedures/'+encodeURIComponent(item.procedure_id)+'/review',{
                method:'POST',body:JSON.stringify({decision:'approved',reason:'人工对照原文确认程序要求与适用范围',verified_source:true})});
                status('程序知识审核已记录');loadProcedureReviews();}
              catch(e){status(e.message,true);}},'primary sm'));}
          procReviewBox.append(row);});
      }catch(e){procReviewBox.append(smallNote(e.message));}
    }
    const procedureEditor=panel('④　建立 Procedure Wiki（人工核验）',
      div('grid grid-2-even',field('程序名称',procName),field('所属领域',procDomain),field('程序要求类型',procType),
        field('法律条款检索',div('row',articleQuery,btn('查询条文',loadArticles,'outline sm'))),field('引用条文',procArticle)),
      field('程序要求（只填写可被原文支持的内容）',procText),
      btn('保存待审核程序知识',saveProcedure,'primary'),
      smallNote('新建知识先进入待审核；没有经过来源检查的条件、审批和期限不得作为正式指引展示。'),
      div('section-caption','现有程序知识审核队列'),procReviewBox);
    if(token){loadArticles();loadProcedureReviews();}
    const code='python -m researchwiki.legal.cases.cli \\\n  --root ./legal-workspace \\\n  --candidates /path/to/LeCaRD/data/candidates \\\n  --queries /path/to/LeCaRD/data/query/query.json \\\n  --limit 500';
    const lecardBox=panel('⑤　LeCaRD 案例离线导入',p('先从官方仓库取得候选 ZIP 文件，解压与否均可。导入保留文书字段与原始文件路径，不自动生成真实相关性标签。','muted'),
      div('code-box',code),div('row wrap',el('a',{href:'https://github.com/myx666/LeCaRD',target:'_blank',rel:'noopener noreferrer'},'LeCaRD 官方数据说明 ↗'),
        btn('复制导入命令',()=>{navigator.clipboard?.writeText(code).then(()=>status('已复制命令')).catch(()=>status('复制失败，请手动选中',true));},'outline')),
      smallNote('若候选 ZIP 较大，请使用离线 CLI 而不是浏览器上传。LeCaRD 是刑事司法案例基准，不包含经过审核的公安程序知识。'));
    area.append(tokenStatus,uploadBox,pendingBox,procedureEditor,lecardBox);
    if(token)await loadReviews();else pendingBox.append(div('panel-body',p('连接后可以查看审核队列。','muted')));
  }

  window.addEventListener('hashchange',render);
  $('#connect-top').addEventListener('click',promptToken);
  $('#token-form').addEventListener('submit',event=>{
    if(event.submitter?.value==='cancel')return;
    event.preventDefault();const value=$('#token-input').value.trim();
    if(value.length<24)return status('令牌至少需要24个字符',true);
    token=value;$('#token-dialog').close();$('#connection-label').textContent='本地服务已配置';
    $('.side-dot').classList.add('connected');status('令牌已配置，正在加载数据');render();
  });
  $('#forget-token').addEventListener('click',()=>{token='';$('#token-dialog').close();$('#connection-label').textContent='尚未连接';$('.side-dot').classList.remove('connected');status('已清除当前页面令牌');render();});
  render();
})();
