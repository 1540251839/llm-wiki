"""Source-owned Paper facts, deterministic entity density, and rebuild safety."""
import hashlib
import json

from researchwiki.app import initialize
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.models import EntityMention, StructuredPaper
from researchwiki.qa.retrieval import factual_text
from researchwiki.wiki.entities import EntityRegistry
from researchwiki.wiki.manager import NOTE_START
from researchwiki.wiki.routing import select_wiki_entities


def test_routing_density_and_claim_priority():
    paper = StructuredPaper(
        title="Evidence Study",
        methods=[EntityMention("Method " + str(i), description="Method description") for i in range(16)],
        datasets=[EntityMention("Data " + str(i), description="Benchmark description") for i in range(8)],
        topics=["Topic " + str(i) for i in range(8)] + ["method"],
    )
    registry = EntityRegistry()
    claims = [{"claim_id": "claim-1", "entities": [{"type": "method", "name": "Critical Method"}]}]
    focused = select_wiki_entities(paper, claims, registry.resolve, "focused")
    standard = select_wiki_entities(paper, claims, registry.resolve, "standard")
    exhaustive = select_wiki_entities(paper, claims, registry.resolve, "exhaustive")
    target = registry.resolve("method", "Critical Method")["canonical_id"]
    generic = registry.resolve("topic", "method")["canonical_id"]
    assert target in focused and target in standard and target in exhaustive
    assert generic not in exhaustive
    assert len(focused) <= 5
    assert len(standard) <= 12
    assert len(exhaustive) == 33
    assert len(focused) < len(standard) < len(exhaustive)
    assert focused == select_wiki_entities(paper, claims, registry.resolve, "focused")


def register_paper(config, title, shared=True, suffix="A"):
    content = title + "\n\n" + "The Shared Method processes legal queries. " * 3
    digest = hashlib.sha256(content.encode()).hexdigest()
    raw = config.root / "raw" / "papers" / (digest + ".txt")
    raw.write_text(content, encoding="utf-8")
    methods = [EntityMention("Shared Method", description="A method", role="Retrieval",
                             principle="Combines evidence.")]
    methods += [EntityMention("Method " + str(i), description="A separate method") for i in range(10)]
    paper = StructuredPaper(
        title=title, source_hash=digest, source_path=str(raw),
        methods=methods, datasets=[EntityMention("DemoSet", description="Dataset overview",
                                                 role="Benchmark", statistics="100 queries")],
        topics=["Retrieval", "Robustness"],
        research_problem="How can retrieval become reliable?",
        findings=["Scores vary across setups."],
    )
    extraction = config.root / "data" / "extractions" / (digest + ".json")
    extraction.parent.mkdir(parents=True, exist_ok=True)
    extraction.write_text(json.dumps(paper.to_dict()), encoding="utf-8")
    db = Database(config.db_path)
    try:
        db.register_source(digest, str(raw), str(raw), "text/plain", raw.stat().st_size)
        db.upsert_paper(digest, title, [], None, str(raw), str(raw), "EXTRACTED")
    finally:
        db.close()
    return paper


def test_compiler_reuses_papers_aggregates_entities_and_preserves_notes(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    first = register_paper(config, "Study Alpha")
    second = register_paper(config, "Study Beta")
    compiler = CompilationService(config)
    assert config.wiki_granularity == "standard"
    first_run = compiler.run()
    assert first_run["status"] == "succeeded", first_run
    manifest = compiler.manifest()
    papers = [page for page in manifest["pages"] if page["type"] == "paper"]
    assert len(papers) == 2
    shared = [page for page in manifest["pages"] if page["type"] == "method" and page["title"] == "Shared Method"]
    assert len(shared) == 1
    assert set(shared[0]["sources"]) == {first.source_hash, second.source_hash}
    path = config.root / shared[0]["path"]
    text = path.read_text(encoding="utf-8")
    assert text.count("A method") == 1  # shared definition not repeated per paper
    assert text.count("[[Study Alpha]]") == 1 and text.count("[[Study Beta]]") == 1
    assert "Scores vary across setups." not in text  # Paper-specific findings
    assert "抽取来源：" in text
    topic = next(page for page in manifest["pages"] if page["type"] == "topic" and page["title"] == "Retrieval")
    topic_text = (config.root / topic["path"]).read_text(encoding="utf-8")
    assert "[[DemoSet]]" in topic_text
    assert first_run["wiki_granularity"] == "standard"

    paper_path = config.root / papers[0]["path"]
    paper_path.write_text(paper_path.read_text().replace(
        NOTE_START + "\n\n", NOTE_START + "\n人工科研笔记\n"
    ), encoding="utf-8")
    config.wiki["extraction_granularity"] = "focused"
    switched = compiler.run()
    assert switched["status"] == "succeeded", switched
    assert len([page for page in compiler.manifest()["pages"] if page["type"] == "paper"]) == 2
    assert "人工科研笔记" in paper_path.read_text()
    assert compiler.manifest()["wiki_granularity"] == "focused"
    assert any(row["code"] == "stale_page" for row in switched["diagnostics"])
    assert "Scores vary across setups." not in factual_text(path.read_text())
    rerun = compiler.run()
    assert rerun["status"] == "succeeded"
    assert rerun["changes"]["updated"] == []


def test_wiki_granularity_validated_separately_from_ingestion(tmp_path):
    config = load_config(tmp_path)
    config.ingestion["quality_mode"] = "high"
    config.wiki["extraction_granularity"] = "exhaustive"
    assert config.wiki_granularity == "exhaustive"
    assert config.quality_mode == "high"
    config.wiki["extraction_granularity"] = "invalid"
    try:
        _ = config.wiki_granularity
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid granularity must not be silently accepted")


def test_claim_only_entity_still_links_from_paper(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    statement = "Named Selector supports reliable query evidence."
    raw_text = "Claim-only Study\n\n" + statement
    digest = hashlib.sha256(raw_text.encode()).hexdigest()
    raw = tmp_path / "raw" / "papers" / (digest + ".txt")
    raw.write_text(raw_text)
    paper = StructuredPaper(
        title="Claim-only Study", source_hash=digest, source_path=str(raw),
        claims=[{"statement": statement, "claim_type": "method_usage",
                 "entities": [{"type": "method", "name": "Named Selector"}],
                 "evidence": {"quote": statement}}],
    )
    cached = tmp_path / "data" / "extractions" / (digest + ".json")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_text(json.dumps(paper.to_dict()))
    db = Database(config.db_path)
    try:
        db.register_source(digest, str(raw), str(raw), "text/plain", raw.stat().st_size)
        db.upsert_paper(digest, paper.title, [], None, str(raw), str(raw), "EXTRACTED")
    finally:
        db.close()
    compiler = CompilationService(config)
    assert compiler.run()["status"] == "succeeded"
    manifest = compiler.manifest()
    assert any(x["title"] == "Named Selector" and x["type"] == "method" for x in manifest["pages"])
    paper_page = next(x for x in manifest["pages"] if x["type"] == "paper")
    markdown = (tmp_path / paper_page["path"]).read_text()
    assert "[[Named Selector]]" in markdown
    assert statement in factual_text(markdown)
    assert paper_page["evidence"][0]["evidence_text"] == statement
