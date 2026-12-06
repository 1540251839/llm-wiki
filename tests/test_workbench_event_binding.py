"""Guard against a frontend binding error aborting other pages' initialization."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_workbench_event_binding_continues_through_graph_and_settings():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js required for frontend regression test")
    asset = Path(__file__).parents[1] / "researchwiki/web/static/app.js"
    script = r"""
const fs = require("node:fs");
const source = fs.readFileSync(process.argv[1], "utf8");
const bindEventsSource = source.slice(source.indexOf("function bindEvents() {"),source.indexOf("\nasync function boot()"));
const harness = "\nconst elements = new Map();\nfunction element(key) {\n  if (!elements.has(key)) elements.set(key, {listeners:new Map(), dataset:{question:\"sample\"}, value:\"\",\n    addEventListener(name, handler){this.listeners.set(name, handler);},\n    focus(){this.focused=true;}, setAttribute(){}});\n  return elements.get(key);\n}\nconst $ = selector => element(selector);\nconst $$ = selector => selector === \"[data-question]\" ? [element(\"suggestion1\"),element(\"suggestion2\")] : [];\nconst document = element(\"document\"), window = element(\"window\");\nconst noop = () => {};\nconst calls = [];\nconst state = {};\nconst openUpload=noop,searchOriginalSource=noop,submitUpload=noop,loadDocuments=noop,loadWiki=noop,setWikiType=noop,\n loadEntityGovernance=noop,buildKnowledge=noop,loadCompilation=noop,askScopeControls=noop,submitQuestion=noop,\n loadClaims=noop,renderAskHistory=noop,loadReviews=noop,renderGraph=noop,enableG6ResearchGraph=noop,\n refreshGraphFilter=noop,reextractGraph=noop,searchRetrieval=noop,testModel=noop,saveDeepSeekKey=noop,clearDeepSeekKey=noop;\nconst bindGraphMapControls=()=>calls.push(\"map\"),bindGraphTools=()=>calls.push(\"tools\");\nconst graphZoom=amount=>calls.push(amount),graphFit=()=>calls.push(\"fit\");\n";
const assertions = "\nbindEvents();\nif (!element(\"suggestion1\").listeners.has(\"click\") || !element(\"suggestion2\").listeners.has(\"click\")) throw Error(\"Suggested questions not wired\");\nelement(\"suggestion2\").listeners.get(\"click\")();\nif (element(\"#ask-input\").value!==\"sample\" || !element(\"#ask-input\").focused) throw Error(\"Suggested question not restored\");\nfor(const selector of [\"#graph-global\",\"#graph-enable-g6\",\"#graph-extract\",\"#graph-zoom-in\",\"#graph-zoom-out\",\"#graph-reset\",\"#test-model\",\"#theme-toggle\"]) {\n  if(!element(selector).listeners.has(\"click\")) throw Error(\"Missing click handler: \"+selector);\n}\nif(!element(\"#graph-edge-filter\").listeners.has(\"change\")) throw Error(\"Missing graph filter\");\nelement(\"#graph-zoom-in\").listeners.get(\"click\")();\nelement(\"#graph-reset\").listeners.get(\"click\")();\nif(JSON.stringify(calls)!==JSON.stringify([\"map\",\"tools\",1.18,\"fit\"])) throw Error(\"Graph tools did not initialize\");\n";
new Function(harness + bindEventsSource + assertions)();
"""
    subprocess.run([node, "-e", script, str(asset)], check=True)
