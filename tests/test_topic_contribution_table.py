import re
from urllib.parse import parse_qs, urlsplit

from researchwiki.app import initialize
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.models import EntityMention
from researchwiki.qa.retrieval import factual_text
from test_compilation_claims_v03 import source


def test_comparison_needs_shared_evidence_and_preserves_source_ranges(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    originals = {}
    for name, method in [("Text Study", "SeqNet"), ("Graph Study", "TreeWalk"), ("Vision Study", "")]:
        statement = "We propose " + method + " to encode the input sequence." if method else ""
        text = name + "\n\nAbstract\n" + statement + "\n\nIntroduction\nUseful research discussion."
        paper, _ = source(config, text, title=name, topics=["Signal analysis", "Peripheral topic"],
                          methodology="A free paraphrase without located evidence.",
                          methods=[EntityMention(method or "Encoder"), EntityMention("Our Model")],
                          datasets=[EntityMention("two public real-world datasets")])
        originals[paper.source_hash] = text
    service = CompilationService(config)
    report = service.run()
    assert report["status"] == "succeeded", report
    pages = {p["title"]: p for p in service.manifest()["pages"]}
    assert "Our Model" not in pages and "two public real-world datasets" not in pages
    page = (tmp_path / pages["Signal analysis"]["path"]).read_text()
    table = page.split("## 论文路线对照")[1].split("\n## ")[0]
    assert "方法与研究设计" in table and "研究问题" not in table
    assert "SeqNet" in table and "TreeWalk" in table
    assert "Vision Study]] | — |" in table
    assert "free paraphrase" not in table
    assert "We propose" not in factual_text(page)
    assert "## 论文路线对照" not in (tmp_path / pages["Peripheral topic"]["path"]).read_text()
    links = re.findall(r"\[原文第 1 页\]\(([^)]+)\)", table)
    assert len(links) == 2
    for link in links:
        url = urlsplit(link)
        sid = url.path.split("/")[3]
        query = parse_qs(url.query)
        quoted = originals[sid][int(query["start"][0]):int(query["end"][0])]
        assert quoted in table and quoted.startswith("We propose") and query["parser_version"]
