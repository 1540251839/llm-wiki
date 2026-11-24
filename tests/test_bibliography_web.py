import json
import shutil
import subprocess
from pathlib import Path

import pytest

from researchwiki.config import load_config
from researchwiki.web.app import _document


def fixture(tmp_path):
    config = load_config(tmp_path)
    source_id = "a" * 64
    paper = {"id": source_id, "title": "Original Study Title", "authors": ["Alice Researcher"],
             "year": 2023, "status": "FAILED"}
    sidecar = tmp_path / "data" / "bibliography" / (source_id + ".json")
    sidecar.parent.mkdir(parents=True)
    return config, paper, sidecar


def test_failed_document_exposes_bookkeeping_but_no_extraction(tmp_path):
    config, paper, path = fixture(tmp_path)
    provenance = {"year": {"selected": {"rule": "first_submission", "value": 2023},
                           "date_history": [{"year": 2024, "quote": "Last updated: July 18, 2024"}]}}
    path.write_text(json.dumps({**paper, "source_id": paper["id"], "source_hash": paper["id"], "provenance": provenance}))
    result = _document(config, paper, include_extraction=True)
    assert result["bibliographic"] == provenance
    assert result["status"] == "FAILED" and result["extraction"] is None
    assert "bibliographic" not in _document(config, paper)


@pytest.mark.parametrize("change", [{"source_hash": "b" * 64}, {"year": 1999}, {"title": "Stale Title"}, {"authors": ["Different Author"]}])
def test_stale_sidecar_does_not_override_current_document(tmp_path, change):
    config, paper, path = fixture(tmp_path)
    path.write_text(json.dumps({**paper, "source_id": paper["id"], "source_hash": paper["id"],
                               "provenance": {"year": {"selected": {"value": 1999}}}, **change}))
    result = _document(config, paper, include_extraction=True)
    assert not result.get("bibliographic")
    assert result["year"] == 2023 and result["authors"] == ["Alice Researcher"]


def test_frontend_dates_and_quotes_are_escaped_and_never_supported():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is unavailable")
    source = Path(__file__).parents[1] / "researchwiki/web/static/app.js"
    script = r"""
const fs=require('fs'),vm=require('vm'),assert=require('assert');
const source=fs.readFileSync(process.argv[1],'utf8');
const start=source.indexOf('function renderBibliographicDetails('),end=source.indexOf('async function openDocument(',start);
const sandbox={URL,escapeHTML:value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')};
vm.createContext(sandbox);vm.runInContext(source.slice(start,end),sandbox);
const item={id:'a'.repeat(64),bibliographic:{title:{evidence:[]},authors:{evidence:[{page:1,char_start:0,char_end:10,quote:'<script>bad</script>'}]},year:{selected:{rule:'first_submission',value:2023},date_history:[{year:2024,quote:'Last updated: July 18, 2024'}]}}};
const html=sandbox.renderBibliographicDetails(item);
assert(html.includes('首次提交年份'));
assert(html.includes('版本更新年份'));
assert(html.includes('2024'));
assert(html.includes('&lt;script&gt;bad&lt;/script&gt;'));
assert(!html.includes('<script>'));
assert(html.includes('page=1&start=0&end=10'));
assert(html.includes('不表示研究论断已获支持'));
assert(!html.includes('badge ok'));
item.bibliographic.year.selected.rule='publisher_catalog';
item.bibliographic.publisher={url:'https://aclanthology.org/P11-1015/'};
assert(sandbox.renderBibliographicDetails(item).includes('出版方著录'));
assert(sandbox.renderBibliographicDetails(item).includes('href="https://aclanthology.org/P11-1015/"'));
item.bibliographic.publisher.url='javascript:alert(1)';
assert(!sandbox.renderBibliographicDetails(item).includes('查看出版记录'));
assert.strictEqual(sandbox.renderBibliographicDetails({}), '');
"""
    result = subprocess.run([node, "-e", script, str(source)], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
