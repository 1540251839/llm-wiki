"""Synthetic cross-paper reading benchmark. Names and measurements are fixtures."""
import hashlib
import json

import pymupdf
import pytest
from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.extraction.experiments import read_cache
from researchwiki.graph.retrieval import retrieve_graph_experiment
from researchwiki.index.database import Database
from researchwiki.web import create_app
from test_experiment_tables import make_pdf


class FixtureReader:
    enabled = True

    def __init__(self, title, findings):
        self.title = title
        self.findings = findings

    def structured(self, *_args, **_kwargs):
        methods, datasets, claims = [], [], []
        for kind, entity, sentence in self.findings:
            (datasets if kind == "dataset" else methods).append({"name": entity})
            claims.append({"statement": sentence, "claim_type": "experiment_result",
                           "entities": [{"name": entity, "type": kind}], "evidence": {"quote": sentence}})
        return {"title": self.title, "methods": methods, "datasets": datasets, "claims": claims}


PAPERS = [
    ("Label Noise in Rumor Detection", [("dataset", "Demo", "We tested the detector on Demo."),
                                        ("method", "ProbeNet", "We use ProbeNet for label noise analysis.")]),
    ("Temporal Transfer in Rumor Detection", [("dataset", "Demo", "We tested the classifier on Demo."),
                                            ("method", "ProbeNet", "We use ProbeNet for transfer analysis.")]),
    ("A Survey of Rumor Detection", [("dataset", "Demo", "Prior work tested the detector on Demo."),
                                     ("method", "ProbeNet", "We compare against ProbeNet.")]),
    ("Rumor Detection on a New Subset", [("dataset", "Demo-Small", "We tested the detector on Demo-Small.")]),
]


@pytest.fixture
def library(tmp_path):
    config = load_config(tmp_path)
    ids = []
    for index, (title, findings) in enumerate(PAPERS):
        sentences = [s for _, _, s in findings]
        if index < 2:
            grid = tmp_path / f"original-{index}.pdf"
            make_pdf(grid, title=title)
            path = tmp_path / f"paper-{index}.pdf"
            with pymupdf.open(grid) as document:
                for i, sentence in enumerate(sentences):
                    document[0].insert_text((36, 290 + 20*i), sentence)
                stable_id = hashlib.sha256(title.encode()).hexdigest()[:32]
                document.xref_set_key(-1, "ID", f"[<{stable_id}><{stable_id}>]")
                document.save(path, no_new_id=True)
        else:
            path = tmp_path / f"paper-{index}.txt"
            path.write_text(title + "\nAbstract: We study empirical rumor detection.\n1. Introduction\n"
                            + "\n".join(sentences), encoding="utf-8")
        outcome = ingest(config, path, quality_mode="standard", llm_client=FixtureReader(title, findings))
        assert outcome["status"] == "indexed"
        ids.append(hashlib.sha256(path.read_bytes()).hexdigest())
    db = Database(config.db_path)
    try:
        yield config, ids, db
    finally:
        db.close()


def test_cross_paper_ablation_and_exact_citations(library):
    config, ids, db = library
    question = "Which papers tested on Demo?"
    results = {strategy: retrieve_graph_experiment(config, db, question, strategy=strategy)
               for strategy in ("baseline", "neighbors", "paths")}
    assert not results["baseline"]["paths"] and not results["neighbors"]["paths"]
    assert all(r["comparability"] is None for r in results.values())
    paths = results["paths"]["paths"]
    assert len(paths) == 1, paths
    assert paths[0]["bridge"]["name"] == "Demo"
    assert {leg["source_id"] for leg in paths[0]["legs"]} == set(ids[:2])
    for leg in paths[0]["legs"]:
        assert leg["relation"] == "TESTED_ON"
        assert leg["evidence"]["evidence_text"] == PAPERS[ids.index(leg["source_id"])][1][0][2]
        assert leg["evidence"]["source_hash_verified"] and "raw_path" not in leg["evidence"]
    selected_keys = {s["evidence_ref"] for row in results["paths"]["evidence"] for s in row["sources"]}
    assert all(leg["evidence"]["evidence_ref"] in selected_keys for leg in paths[0]["legs"])
    print("Synthetic paper Recall@8 by strategy:",
          {k: len(set(ids[:2]) & {s["source_id"] for row in v["evidence"] for s in row["sources"]}) / 2
           for k, v in results.items()})
    print("Verified paper pairs by strategy:", {k: len(v["paths"]) for k, v in results.items()})


@pytest.mark.parametrize(("question", "kind", "quote_index"), [
    ("Which papers tested on Demo?", "dataset", 0),
    ("Which papers used ProbeNet?", "method", 1),
])
def test_exact_evidence_recall_at_five(library, question, kind, quote_index, monkeypatch):
    config, _, db = library
    config.retrieval.update(evidence_selection=True, vector={"enabled": True}, rerank={"enabled": True})
    calls = []
    monkeypatch.setattr("researchwiki.qa.evidence_selection.select_evidence", lambda *a: calls.append("selector"))
    gold = {paper[1][quote_index][2] for paper in PAPERS[:2]}
    scores = {}
    for strategy in ("baseline", "neighbors", "paths"):
        result = retrieve_graph_experiment(config, db, question, bridge_type=kind, strategy=strategy, top_k=5)
        spans = {s["evidence_text"] for row in result["evidence"] for s in row["sources"]}
        scores[strategy] = len(spans & gold) / len(gold)
    assert not calls
    assert scores["paths"] == 1
    print("Synthetic exact-span Recall@5", kind, scores)


def test_method_paths_scope_and_nonassertions(library):
    config, ids, db = library
    query = "Which papers used the same method?"
    def run(**kwargs):
        return retrieve_graph_experiment(config, db, query, strategy="paths", bridge_type="method", **kwargs)
    assert {leg["source_id"] for leg in run()["paths"][0]["legs"]} == set(ids[:2])
    assert not run(entity="ProbeNet-v2")["paths"]
    assert not run(source_ids=[])["evidence"]
    assert not run(source_ids=ids[1:])["paths"]
    assert not retrieve_graph_experiment(config, db, "哪些论文使用 Demo 训练？", strategy="paths")["paths"]
    assert not retrieve_graph_experiment(config, db, "Demo-Small 测试结果", strategy="paths")["paths"]
    assert not retrieve_graph_experiment(config, db, "What was the training schedule?", strategy="paths")["paths"]


def test_rejected_or_stale_legs_cannot_support_a_path(library):
    config, ids, db = library
    def paths():
        return retrieve_graph_experiment(config, db, "Which papers tested on Demo?", strategy="paths")["paths"]
    assert paths()
    f = config.root / "data" / "claims" / (ids[0] + ".json")
    before = f.read_bytes()
    bundle = json.loads(before)
    for claim in bundle["claims"]:
        claim["verification"]["status"] = "rejected"
    f.write_text(json.dumps(bundle))
    assert not paths()
    stale = retrieve_graph_experiment(config, db, "Which papers tested on Demo?", strategy="paths")
    assert all(ids[0] not in [s["source_id"] for s in hit["sources"]]
               for hit in stale["evidence"] if hit["evidence_type"] == "supported_claim")
    f.write_bytes(before)
    manifest = config.wiki_root / "manifest.json"
    saved = manifest.read_bytes()
    pages = json.loads(saved)
    for page in pages["pages"]:
        for claim in page["claims"]:
            if claim["source_id"] == ids[0]:
                claim["evidence"]["char_start"] += 1
    manifest.write_text(json.dumps(pages))
    assert not paths()
    manifest.write_bytes(saved)
    raw = config.root / db.get_source(ids[0])["raw_path"]
    raw.write_bytes(raw.read_bytes() + b" changed")
    assert not paths()


def test_selected_cells_and_http_contract(library):
    config, ids, db = library
    with TestClient(create_app(config.root)) as client:
        url = "/api/graph/retrieval"
        payload = {"question": "Which papers tested on Demo?"}
        baseline = client.post(url, json=payload)
        assert baseline.status_code == 200, baseline.text
        assert baseline.json()["strategy"] == "baseline"
        payload["strategy"] = "paths"
        response = client.post(url, json=payload)
        assert response.status_code == 200, response.text
        for leg in response.json()["paths"][0]["legs"]:
            located = client.get(leg["evidence"]["evidence_url"])
            assert located.status_code == 200 and leg["evidence"]["evidence_text"] in located.text
        choices = {}
        for sid, split in zip(ids, ("Test Seen", "Test Unseen")):
            cells = read_cache(config.root, sid)["records"]
            choices[sid] = next(c["experiment_id"] for c in cells if c["split"] == split)
        compared = client.post(url, json={**payload, "measurements": choices})
        assert compared.status_code == 200, compared.text
        result = compared.json()["comparability"]
        assert result["comparisons"][0]["status"] == "incomparable" and "split" in result["comparisons"][0]["different"]
        assert result["ranking"] == []
        assert client.post(url, json={**payload, "measurements": {**choices, ids[0]: "missing"}}).status_code == 422
        assert client.post(url, json={**payload, "source_ids": ids[1:], "measurements": choices}).status_code == 422
        assert client.post(url, json={**payload, "strategy": "neighbors", "measurements": choices}).status_code == 422
        assert client.post(url, json={**payload, "source_ids": ["other"]}).status_code == 422
