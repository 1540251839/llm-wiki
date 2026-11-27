import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient

from researchwiki.app import ingest, rebuild
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.web import create_app
from researchwiki.wiki import refine


class PaperWriter:
    enabled = True

    def __init__(self):
        self.calls = 0

    def generate(self, system, user, **kwargs):
        self.calls += 1
        payload = json.loads(user)
        if "items" in payload:
            return json.dumps(
                {"reviews": [{"item": 1, "supported": True, "refs": [1]}]}
            )
        return json.dumps(
            {
                "items": [
                    {
                        "field": "overview",
                        "text": "The encoder combines both directions.",
                        "refs": [1],
                    },
                    {
                        "field": "limitations",
                        "text": "All datasets are identical.",
                        "refs": [1],
                    },
                ]
            }
        )


def test_derived_article_cache_raw_only_claims_notes_and_failed_refresh(tmp_path):
    doc = tmp_path / "method.md"
    doc.write_text(
        "# A Directional Encoder\n## Abstract\nThe encoder combines both directions.\n"
    )
    sid = hashlib.sha256(doc.read_bytes()).hexdigest()
    cfg = load_config(tmp_path)
    ingest(cfg, doc, quality_mode="basic")
    service = CompilationService(cfg)
    key = "paper:" + sid
    old = service.manifest()["pages"][0]
    path = tmp_path / old["path"]
    before = path.read_text()
    from researchwiki.wiki.manager import NOTE_START

    path.write_text(before.replace(NOTE_START, NOTE_START + "\nKeep my annotation."))
    model = PaperWriter()
    result = service.refresh_article(key, model)
    assert result["rejected"] == 1 and model.calls == 2
    assert (
        service.refresh_article(key, model)["status"] == "cached" and model.calls == 2
    )
    assert service.run()["status"] == "succeeded"
    assert (
        "Keep my annotation." in path.read_text()
        and "All datasets are identical." not in path.read_text()
    )
    page = service.manifest()["pages"][0]
    assert not page["claims"] and len(page["refined_evidence"]) == 1
    rebuild(cfg)
    with TestClient(create_app(tmp_path)) as client:
        index = client.get("/api/wiki/pages").json()["items"]
        detail = client.get("/api/wiki/pages/" + str(index[0]["id"])).json()
        ref = next(
            r for r in detail["sources"] if r.get("confidence") == "derived_attribution"
        )
        assert (
            ref["citation_index"] == 1
            and client.get(ref["evidence_url"]).status_code == 200
        )
    cfg.llm["model"] = "updated-model"

    class Failure(PaperWriter):
        def generate(self, *args, **kwargs):
            raise RuntimeError("unavailable")

    import pytest

    with pytest.raises(RuntimeError):
        service.refresh_article(key, Failure())
    assert (
        service.run()["status"] == "succeeded"
        and "refined_items" not in service.manifest()["pages"][0]
    )
    assert len(list(refine.cache_dir(cfg, key).glob("*.json"))) == 1


def test_corrupt_source_does_not_publish_derived_article(tmp_path):
    doc = tmp_path / "paper.md"
    doc.write_text(
        "# Test Method\n## Abstract\nThe encoder combines both directions.\n"
    )
    cfg = load_config(tmp_path)
    ingest(cfg, doc, quality_mode="basic")
    sid = hashlib.sha256(doc.read_bytes()).hexdigest()
    service = CompilationService(cfg)
    assert service.refresh_article("paper:" + sid, PaperWriter())["items"]
    src = next((tmp_path / "raw/papers").glob("*"))
    src.write_text("altered")
    assert service.run()["status"] == "failed"


def test_equivalence_cannot_join_variants_numbers_or_conflicting_conditions():
    from researchwiki.wiki.synthesis import fuse_paraphrases

    refs = [
        {"source_id": "a", "claim_id": "one"},
        {"source_id": "b", "claim_id": "two"},
    ]
    points = [
        {"field": "principle", "relation": "complementary", "text": text, "refs": [i]}
        for i, text in enumerate(
            ["The encoder reads both ways.", "Information flows in both directions."], 1
        )
    ]
    group = lambda *_: {"groups": [[1, 2]]}
    assert fuse_paraphrases(points, refs, group, {})[0]["refs"] == [1, 2]
    claims = {
        k: {
            "attributes": {"split": v},
            "evidence": {"quote": "Used the " + v + " split."},
        }
        for k, v in [("one", "train"), ("two", "test")]
    }
    assert fuse_paraphrases(points, refs, group, claims) == points
    for field, value in [
        ("relation", "improvement"),
        ("text", "Accuracy reached 90%."),
        ("field", "variants"),
    ]:
        changed = [{**p, field: value} for p in points]
        assert fuse_paraphrases(changed, refs, group, {}) == changed


def test_topic_checkpoints_and_source_changes_preserve_paper_facts(tmp_path):
    from test_incremental_knowledge import add_paper, FACT
    from researchwiki.app import initialize
    from researchwiki.index.database import Database
    from researchwiki.qa.retrieval import factual_text

    cfg = load_config(tmp_path)
    initialize(cfg)
    first, _ = add_paper(cfg, "Alpha", [FACT])
    second, _ = add_paper(cfg, "Beta", [FACT])
    service = CompilationService(cfg)
    assert service.run()["status"] == "succeeded"
    page = next(p for p in service.manifest()["pages"] if p["type"] == "topic")

    class TopicWriter(PaperWriter):
        def generate(self, system, user, **kwargs):
            self.calls += 1
            data = json.loads(user)
            if "items" in data:
                return json.dumps(
                    {
                        "reviews": [
                            {"item": i["item"], "supported": True, "refs": i["refs"]}
                            for i in data["items"]
                        ]
                    }
                )
            if data.get("phase"):
                return json.dumps({"items": []})
            per_paper = {}
            for e in data["originals"]:
                if FACT in e["text"]:
                    per_paper[e["paper"]] = e["id"]
            return json.dumps(
                {
                    "items": [
                        {
                            "field": "routes",
                            "text": name + " reports " + FACT,
                            "refs": [n],
                        }
                        for name, n in per_paper.items()
                    ]
                }
            )

    model = TopicWriter()
    record = service.refresh_article(page["id"], model)
    assert len(record["items"]) == 2 and {
        p["source_ids"][0] for p in record["items"]
    } == {first.source_hash, second.source_hash}
    last_calls = model.calls
    assert (
        service.refresh_article(page["id"], model)["status"] == "cached"
        and model.calls == last_calls
    )
    third, _ = add_paper(cfg, "Gamma", [FACT])
    after = service.refresh_article(page["id"], model)
    assert after["source_batches"] == 2 and len(after["items"]) == 3
    db = Database(cfg.db_path)
    try:
        db.mark_source_deleted(third.source_hash)
    finally:
        db.close()
    assert service.run()["status"] == "succeeded"
    topic = next(p for p in service.manifest()["pages"] if p["id"] == page["id"])
    assert {r["source_id"] for r in topic["refined_evidence"]} == {
        first.source_hash,
        second.source_hash,
    }
    assert " reports " not in factual_text((cfg.root / topic["path"]).read_text())


def test_dataset_aliases_must_locally_support_numbers_and_owner(tmp_path):
    from researchwiki.app import initialize
    from researchwiki.models import EntityMention
    from test_compilation_claims_v03 import source

    cfg = load_config(tmp_path)
    initialize(cfg)
    for title, size in [("First protocol", 60), ("Second protocol", 75)]:
        fact = f"Legal Corpus uses {size} training cases in this study."
        source(
            cfg,
            title + "\n\n" + fact,
            title=title,
            datasets=[EntityMention("Legal Corpus")],
            claims=[
                {
                    "statement": fact,
                    "claim_type": "dataset",
                    "entities": [{"type": "dataset", "name": "Legal Corpus"}],
                    "evidence": {"quote": fact},
                }
            ],
        )
    service = CompilationService(cfg)
    service.run()
    page = next(p for p in service.manifest()["pages"] if p["type"] == "dataset")

    class DatasetWriter(PaperWriter):
        def generate(self, system, user, **kwargs):
            data = json.loads(user)
            if "items" in data:
                return json.dumps(
                    {
                        "reviews": [
                            {"item": i["item"], "supported": True, "refs": i["refs"]}
                            for i in data["items"]
                        ]
                    }
                )
            examples = [
                e
                for e in data["originals"]
                if e["text"].startswith("Legal Corpus uses")
            ]
            refs = list({e["paper"]: e for e in examples}.values())
            return json.dumps(
                {
                    "items": [
                        *(
                            {"field": "splits", "text": e["text"], "refs": [e["id"]]}
                            for e in refs
                        ),
                        {
                            "field": "size",
                            "text": "Legal Corpus has 60 cases.",
                            "refs": [e["id"] for e in refs],
                        },
                        {
                            "field": "size",
                            "text": "Legal Corpus has 900 cases.",
                            "refs": [refs[0]["id"]],
                        },
                    ]
                }
            )

    record = service.refresh_article(page["id"], DatasetWriter())
    assert len(record["items"]) == 2 and record["rejected"] == 2
    assert {len(row["source_ids"]) for row in record["items"]} == {1}
    assert len({row["source_ids"][0] for row in record["items"]}) == 2


def test_page_budget_rewards_primary_roles_over_repeated_mentions():
    from researchwiki.models import EntityMention, StructuredPaper
    from researchwiki.wiki.entities import EntityRegistry
    from researchwiki.wiki.routing import select_wiki_entities

    paper = StructuredPaper(
        title="Our study of Flux",
        methods=[
            EntityMention("Encoder", role="related work"),
            EntityMention("Flux", role="our proposed method"),
        ],
        datasets=[EntityMention("Main Corpus", usage_status="testing")],
        topics=["Top " + str(i) for i in range(9)],
    )
    reg = EntityRegistry()
    noisy = [
        {"claim_id": str(i), "entities": [{"type": "method", "name": "Encoder"}]}
        for i in range(40)
    ]
    selected = select_wiki_entities(paper, noisy, reg.resolve, "focused")
    assert reg.resolve("method", "Flux")["canonical_id"] in selected
    assert reg.resolve("dataset", "Main Corpus")["canonical_id"] in selected


def test_force_refresh_replaces_only_verified_results_and_rechecks_sources(tmp_path, monkeypatch):
    import pytest

    cfg = load_config(tmp_path)
    doc = tmp_path / "study.md"
    doc.write_text(
        "# A Directional Encoder\n## Abstract\nThe encoder combines both directions.\n"
    )
    sid = hashlib.sha256(doc.read_bytes()).hexdigest()
    ingest(cfg, doc, quality_mode="basic")
    key = "paper:" + sid
    service = CompilationService(cfg)
    model = PaperWriter()
    service.refresh_article(key, model)
    file = next(refine.cache_dir(cfg, key).glob("*.json"))
    original = file.read_bytes()

    class Failure(PaperWriter):
        def generate(self, *args, **kwargs):
            raise RuntimeError("provider unavailable")

    with pytest.raises(RuntimeError):
        service.refresh_article(key, Failure(), force_refresh=True)
    assert file.read_bytes() == original
    assert service.refresh_article(key, model)["status"] == "cached" and model.calls == 2
    assert service.run()["status"] == "succeeded"
    rebuild(cfg)
    monkeypatch.setattr("researchwiki.web.app.LLMClient", lambda *_: model)
    with TestClient(create_app(tmp_path)) as api:
        pages = api.get("/api/wiki/pages").json()["items"]
        page_url = "/api/wiki/pages/" + str(pages[0]["id"])
        assert api.post(page_url + "/refine").json()["status"] == "cached"
        assert (
            api.post(page_url + "/refine", json={"force_refresh": True}).json()["status"]
            == "generated"
        )
        assert model.calls == 4
        assert api.get(page_url).status_code == 200
        src = next((cfg.root / "raw/papers").glob("*"))
        src.write_text("A changed source.")
        assert api.get(page_url).status_code == 409
        assert api.post(page_url + "/refine", json={"force_refresh": True}).status_code == 422


def test_soft_budget_keeps_method_steps_and_supplemental_evidence_reachable():
    items = []
    for i, label in enumerate(
        (
            "Input encoding",
            "Sparse projection",
            "Local pooling",
            "Global decoding",
            "Reconstruction",
            "Calibration",
            "Cross-modal matching",
        )
    ):
        quote = f"{label} computes the {label} representation"
        ref = {
            "source_id": "a",
            "parser_id": "txt",
            "parser_version": "1",
            "page_number": 1,
            "char_start": i * 100,
            "char_end": i * 100 + len(quote),
            "section": label,
            "evidence_text": quote,
        }
        items.append({"field": "method_components", "text": quote, "refs": [ref]})
    for word in ("precision", "recall", "latency", "runtime"):
        ref = {**items[0]["refs"][0], "page_number": len(items)}
        items.append(
            {"field": "key_findings", "text": "The authors measured " + word, "refs": [ref]}
        )
    items.append({**items[0], "field": "contributions"})
    record = {"items": items}
    chosen = refine.article_highlights(record, "paper")
    assert all(row in chosen for row in items[:7])
    assert items[-1] not in chosen
    lines, spans = refine.render(record, "paper", 2, lambda x: x)
    article = "\n".join(lines)
    core, extra = article.split("## 更多已核对知识")
    assert "## 方法原理" in core and "### 主要贡献" in extra
    assert len(spans) == len(items) - 1
    assert all(row["text"] in article for row in items)
    assert all(f"[{i}]" in article for i in range(3, 3 + len(spans)))


def test_forced_topic_refresh_reexecutes_verified_map_checkpoints(tmp_path):
    from test_incremental_knowledge import add_paper, FACT
    from researchwiki.app import initialize

    cfg = load_config(tmp_path)
    initialize(cfg)
    for title in ("Aero", "Terra"):
        add_paper(cfg, title, [FACT])
    service = CompilationService(cfg)
    service.run()
    page = next(p for p in service.manifest()["pages"] if p["type"] == "topic")

    class Writer(PaperWriter):
        def generate(self, sys, user, **kwargs):
            self.calls += 1
            data = json.loads(user)
            if "items" in data:
                return json.dumps(
                    {
                        "reviews": [
                            {"item": 1, "supported": True, "refs": data["items"][0]["refs"]}
                        ]
                    }
                )
            ref = next(e["id"] for e in data["originals"] if FACT in e["text"])
            return json.dumps({"items": [{"field": "routes", "text": FACT, "refs": [ref]}]})

    writer = Writer()
    first = service.refresh_article(page["id"], writer)
    assert first["items"] and writer.calls == 2
    assert service.refresh_article(page["id"], writer)["status"] == "cached"
    second = service.refresh_article(page["id"], writer, force_refresh=True)
    assert second["items"] == first["items"] and writer.calls == 4
