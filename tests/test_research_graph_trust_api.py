"""Relation evidence remains usable through the public graph and source APIs."""
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.web import create_app


class ControlledModel:
    enabled = True

    def structured(self, *_args, **_kwargs):
        return {
            "title": "A Controlled Evidence Graph Study",
            "datasets": [{"name": "DemoSet", "role": "Testing benchmark"}],
            "topics": ["Evidence retrieval"],
            "claims": [{
                "statement": "We tested on DemoSet.",
                "claim_type": "experiment_result",
                "entities": [{"type": "dataset", "name": "DemoSet"}],
                "evidence": {"quote": "We tested on DemoSet."},
            }],
        }


def test_public_graph_evidence_opens_exact_parser_bound_source(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    config = load_config(tmp_path)
    source = tmp_path / "controlled.txt"
    source.write_text("A Controlled Evidence Graph Study\n\nWe tested on DemoSet.", encoding="utf-8")
    imported = ingest(config, source, quality_mode="standard", llm_client=ControlledModel())
    assert imported["status"] == "indexed"

    with TestClient(create_app(tmp_path)) as client:
        result = client.get("/api/graph/research", params={"center": "__all__"})
        assert result.status_code == 200
        graph = result.json()
        edge = next(item for item in graph["edges"] if item["semantic"] == "TESTED_ON")
        assert edge["verification_status"] == "supported"
        assert edge["trust_level"] == "verified"
        assert edge["relation_origin"] == "verified_claim"
        assert edge["claim_ids"] and edge["evidence_refs"]
        evidence = edge["evidence_items"][0]
        assert str(tmp_path) not in result.text
        query = parse_qs(urlparse(evidence["evidence_url"]).query)
        assert query["parser_id"] == [evidence["parser_id"]]
        assert query["parser_version"] == [evidence["parser_version"]]

        located = client.get(evidence["evidence_url"])
        assert located.status_code == 200, located.text
        assert located.json()["text"] == "We tested on DemoSet."
        assert located.json()["source_hash_verified"] is True
        assert client.get(evidence["file_url"].split("#")[0]).status_code == 200

        # A changed raw source cannot retain a verified edge or a working quote.
        raw_path = tmp_path / "raw" / "papers" / (evidence["source_id"] + ".txt")
        raw_path.write_text("Changed fixture source.", encoding="utf-8")
        degraded = client.get("/api/graph/research", params={"center": "__all__"}).json()
        dataset_id = next(node["id"] for node in degraded["nodes"] if node["type"] == "DATASET")
        pending = next(item for item in degraded["edges"] if item["target"] == dataset_id)
        assert pending["trust_level"] == "extracted"
        assert pending["verification_status"] == "pending_review"
        assert not pending["claim_ids"] and not pending["evidence_refs"]
        assert client.get(evidence["evidence_url"]).status_code == 409
