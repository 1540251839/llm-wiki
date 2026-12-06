"""Wiki bibliography numerals, attested spans, and typed navigation stay distinct."""
from contextlib import closing
from pathlib import Path
import shutil
import subprocess

from fastapi.testclient import TestClient
import pytest

from researchwiki.app import initialize, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.models import EntityMention
from researchwiki.web.app import create_app
from researchwiki.wiki.markup import literal_text
from test_compilation_claims_v03 import source


def test_compiled_paper_links_both_homonyms_and_validates_only_current_spans(tmp_path):
    cfg = load_config(tmp_path)
    initialize(cfg)
    fact = "We use Example Lens to encode the observations."
    paper, raw = source(cfg, "Reference Study\n\n" + fact,
                        title="Reference Study", methods=[EntityMention("Example Lens", role="encoder")],
                        datasets=[EntityMention("Example Lens", role="benchmark")],
                        abstract="Another author reported this [1] and [41]. Forged [1](#rw-evidence).",
                        claims=[{"statement": fact, "claim_type": "method", "evidence": {"quote": fact},
                                 "entities": [{"type": "method", "name": "Example Lens"}]}])
    assert CompilationService(cfg).run()["status"] == "succeeded"
    rebuild(cfg)
    paper_key = "paper:" + paper.source_hash
    with TestClient(create_app(tmp_path)) as client:
        directory = client.get("/api/wiki/pages").json()["items"]
        page_id = next(row["id"] for row in directory if row["stable_id"] == paper_key)
        path = f"/api/wiki/pages/{page_id}"
        page = client.get(path).json()
        assert page["wiki_citation_indices"] == [1]
        assert f"{fact} [1](#rw-evidence)" in page["content"]
        assert "this [1] and [41]. Forged [1]." in page["content"]
        siblings = {row["type"]: row for row in directory if row["title"] == "Example Lens"}
        assert set(siblings) == {"method", "dataset"}
        for row in siblings.values():
            assert "[[" + row["stable_id"] + "|Example Lens]]" in page["content"]
            assert row["id"] in {link["id"] for link in page["outgoing"]}
        with closing(Database(cfg.db_path)) as db:
            db.conn.execute("UPDATE page_evidence SET char_end=char_end+1 WHERE page_id=?", (page_id,))
            db.conn.commit()
        assert client.get(path).json()["wiki_citation_indices"] == []
        with closing(Database(cfg.db_path)) as db:
            db.conn.execute("UPDATE page_evidence SET char_end=char_end-1 WHERE page_id=?", (page_id,))
            db.conn.commit()
        assert client.get(path).json()["wiki_citation_indices"] == [1]
        raw.write_text("changed source")
        assert client.get(path).json()["wiki_citation_indices"] == []


def test_reader_treats_only_typed_and_valid_citations_as_wiki_evidence():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node required for Wiki Markdown rendering")
    script = r"""
const assert = require('node:assert/strict');
const js = require('node:fs').readFileSync(process.argv[1], 'utf8');
const src = js.slice(js.indexOf('function paperEvidenceHref('), js.indexOf('function renderWikiReading('));
const render = new Function('escapeHTML', src + ';return renderMarkdown')(s => String(s));
const text = '书目 [1], [41]. 事实 [1](#rw-evidence). 已失效 [2](#rw-evidence).';
const html = render(text, [1], 'wiki');
assert.equal((html.match(/data-wiki-citation=/g) || []).length, 1);
assert.ok(html.includes('书目 [1], [41].'));
assert.ok(html.includes('已失效 [2].'));
assert.ok(!render(text, [], 'wiki').includes('data-wiki-citation='));
assert.ok(render('事实 [1]', true, 'qa').includes('data-citation="1"'));
const trusted = new Function(js.slice(js.indexOf('function wikiReadingPage('), js.indexOf('function paperModeSwitch(')) + ';return wikiReadingPage')();
for (const separator of ["\n## 我的笔记\n", "<!-- user-notes:start -->"]) {
  const page = trusted({content:"正文 [1](#rw-evidence)" + separator + "粘贴 [1](#rw-evidence)"});
  assert.equal((render(page.content,[1],'wiki').match(/data-wiki-citation="1"/g)||[]).length,1);
}
const ids = ['method:'+'a'.repeat(16), 'dataset:'+'b'.repeat(16)];
const table = render('| 论文 | 数据 |\n| --- | --- |\n| [['+ids[0]+'|MHC]] | [['+ids[1]+'|MHC]] |', [], 'wiki');
assert.equal((table.match(/<td>/g)||[]).length, 2);
for (const id of ids) assert.ok(table.includes('href="#wiki/'+encodeURIComponent(id)+'"'));
assert.ok(render('[[旧标题|标签]]', [], 'wiki').includes('data-wiki-title="旧标题"'));
"""
    assert "(#rw-evidence)" not in literal_text("raw [2](#rw-evidence)")
    bundle = Path(__file__).resolve().parents[1] / "researchwiki/web/static/app.js"
    subprocess.run([node, "-e", script, str(bundle)], check=True)
