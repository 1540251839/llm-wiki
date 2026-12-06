"""Regression coverage for contextual PDF selection."""
from pathlib import Path
import shutil
import subprocess
import pytest


def test_floating_selection_workflow():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required")
    asset = Path(__file__).parents[1] / "researchwiki/web/static/reading-selection.js"
    script = r"""
const fs=require("node:fs");
const source=fs.readFileSync(process.argv[1],"utf8");
new Function("\nconst window={}, requests=[], notes=[];\nclass AbortController { constructor(){this.signal={};} abort(){this.signal.aborted=true;} }\nfunction check(v,msg){if(!v)throw Error(msg);}\nfunction element(){\n const children=new Map(), classes=new Set(), listeners=new Map();\n return {hidden:false,isConnected:true,clientWidth:500,clientHeight:500,clientLeft:0,clientTop:0,offsetWidth:240,offsetHeight:80,style:{removeProperty(k){delete this[k];}},dataset:{},textContent:\"\",value:\"\",scrollTop:0,open:false,\n classList:{add(k){classes.add(k);},remove(k){classes.delete(k);},contains(k){return classes.has(k);}},\n querySelector(k){if(!children.has(k)){const el=element(),m=k.match(/data-action=\"([^\"]+)\"/);if(m)el.dataset.action=m[1];children.set(k,el);}return children.get(k);},\n querySelectorAll(k){if(!k.includes(\"[data-action]\"))return [];const a=[this.querySelector('[data-action=\"translate\"]'),this.querySelector('[data-action=\"explain\"]')];return k===\"[data-action]\"?a:[...a,this.querySelector(\"[data-save]\"),this.querySelector(\"form button\")];},\n set innerHTML(v){children.clear();this.html=v;},get innerHTML(){return this.html;},addEventListener(k,fn){listeners.set(k,fn);},listeners,contains(t){return t===this||[...children.values()].includes(t);},\n append(el){el.parentElement=this;},replaceChildren(){},focus(){},scrollIntoView(){},getBoundingClientRect(){return {left:0,top:0,right:500,bottom:500,width:500,height:500};}};\n}\nconst document=element();document.querySelector=()=>null;document.createElement=element;window.addEventListener=()=>{};window.ResearchNotes={compose:x=>notes.push(x)};\nconst navigator={clipboard:{writeText:async()=>{}}},toast=()=>{},goToWikiPage=()=>{};\nlet delay=false,resolveDelayed;\nconst api=async(url,opts)=>{const p=JSON.parse(opts.body);requests.push(p);const data={evidence:{page_number:p.page,char_start:12,char_end:35,evidence_text:p.quote},terms:[],answer:p.action===\"locate\"?\"\":\"translation\"};if(delay)return new Promise(resolve=>{resolveDelayed=()=>resolve(data);});return data;};\n"+source+"\nreturn (async()=>{\n const R=window.ReadingSelection,bounds={left:0,top:0,right:500,bottom:500};\n let p=R.position(bounds,{left:50,top:50,bottom:90},240,100);check(p.left===50&&p.top===98,\"below\");\n p=R.position(bounds,{left:490,top:460,bottom:490},240,100);check(p.left===252&&p.top===352,\"clamp\");\n const original=element(),knowledge=element(),dock=element();dock.parentElement=knowledge;dock.hidden=true;\n const host=original.querySelector(\".paper-selection-float\");host.hidden=true;\n const pages=original.querySelector(\".paper-pdf-pages\"),local=R.bind(original,\"test\",{stable_id:\"paper:test\"},\"paper\",dock);\n const quote={page:2,quote:\"original text\",rect:[.2,.3,.4,.35]};local.pick(quote);\n await Promise.resolve();await Promise.resolve();\n check(!host.hidden&&!host.classList.contains(\"is-expanded\"),\"compact\");\n check(requests.length===1&&requests[0].action===\"locate\",\"explicit model action\");\n check(JSON.stringify(requests[0].rect)===JSON.stringify(quote.rect),\"evidence coordinates\");\n check(!host.querySelector(\"[data-save]\").disabled,\"verified note\");\n host.querySelector(\"[data-save]\").onclick();check(notes[0].citations[0].provenance[0].evidence_text===quote.quote,\"note evidence\");\n await host.querySelector('[data-action=\"translate\"]').onclick();check(host.classList.contains(\"is-expanded\")&&host.querySelector(\"output\").textContent===\"translation\",\"translate\");\n knowledge.scrollTop=120;host.querySelector(\"[data-dock]\").onclick();check(!dock.hidden&&host.parentElement===dock&&host.querySelector(\"output\").textContent===\"translation\",\"dock\");\n host.querySelector(\"[data-dock]\").onclick();check(dock.hidden&&host.parentElement===original&&knowledge.scrollTop===120,\"undock\");\n delay=true;const pending=host.querySelector('[data-action=\"explain\"]').onclick();local.close();resolveDelayed();await pending;check(host.hidden,\"stale response\");\n delay=false;local.pick({...quote,quote:\"new text\"});await Promise.resolve();await Promise.resolve();pages.clientHeight=10;pages.listeners.get(\"scroll\")();check(host.hidden,\"scroll dismissal\");local.destroy();\n})();\n")().catch(e=>{console.error(e);process.exitCode=1;});
"""
    subprocess.run([node, "-e", script, str(asset)], check=True)


def test_reader_wires_selection_and_region_cleanup():
    root = Path(__file__).parents[1] / "researchwiki/web/static"
    app = (root / "app.js").read_text(encoding="utf-8")
    reader = (root / "paper-reader.js").read_text(encoding="utf-8")
    region = (root / "reading-region.js").read_text(encoding="utf-8")
    assert 'class="paper-local-reading paper-selection-float" hidden' in app
    assert 'class="paper-selection-dock" hidden' in app
    assert "local.destroy(); region.destroy();" in app
    assert "local?.close(); region?.close();" in app
    assert "event?.defaultPrevented" in reader
    assert "window.ReadingSelection.place" in region
