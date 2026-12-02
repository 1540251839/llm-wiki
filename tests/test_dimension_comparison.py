import csv
import io
import sqlite3

from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.web import create_app


def test_dimension_matrix_quotes_scope_absence_export_and_note(tmp_path):
    config = load_config(tmp_path)
    for name, body in [("Alpha", "We minimize the cross-entropy loss of the classifier. "
                                 "Our optimizer uses cosine scheduling."),
                       ("Beta", "The optimizer uses a fixed learning rate in every run.")]:
        path = tmp_path / (name + ".md")
        path.write_text(f"# {name} Evaluation\n\n## Method\n\n{body}\n\n## References\n\n"
                        "The missingprobe property appears in an unrelated paper.\n")
        assert ingest(config, path, quality_mode="basic")["status"] == "indexed"
    with TestClient(create_app(tmp_path)) as client:
        base = "/api/experiments/compare/dimensions"
        pages = sorted(client.get("/api/wiki/pages", params={"type": "paper"}).json()["items"], key=lambda p:p["title"])
        ids = [page["id"] for page in pages]
        payload = {"page_ids": ids, "dimensions": ["训练目标", "优化器 (optimizer)", "=missingprobe"]}
        response = client.post(base, json=payload)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["dimensions"] == payload["dimensions"]
        assert len(data["papers"]) == 2
        for paper in data["papers"]:
            loss, optimizer, absent = paper["evidence"]
            assert bool(loss) == ("Alpha" in paper["title"])
            assert "optimizer" in optimizer["evidence_text"].lower() and absent is None
            assert optimizer["source_id"] == paper["source_id"]
            fragment = client.get(f"/api/documents/{paper['source_id']}/evidence", params={
                "page":optimizer["page_number"], "start":optimizer["char_start"], "end":optimizer["char_end"],
                "parser_id":optimizer["parser_id"], "parser_version":optimizer["parser_version"]})
            assert optimizer["evidence_text"] in fragment.text
        records = list(csv.reader(io.StringIO(data["csv"])))
        assert len(records) == 7 and records[3][1:4] == ["'=missingprobe", "证据不足", ""]
        citations = [{"citation_index": i, "provenance": [ref]}
                     for i, ref in enumerate((r for paper in data["papers"] for r in paper["evidence"] if r), 1)]
        saved = client.post("/api/research-notes", json={
            "title":"Alpha vs Beta", "content":"Comparison [1] [2] [3]", "citations":citations,
            "wiki_page_keys":[p["stable_id"] for p in pages]})
        assert saved.status_code == 201 and len(saved.json()["evidence_refs"]) == 3
        for page in pages:
            assert client.get(f"/api/wiki/pages/{page['id']}/research-notes").json()["total"] == 1
        assert client.post(base, json={**payload, "dimensions":["（）"]}).status_code == 422
        only_refs = client.post(base, json={**payload, "dimensions":["missingprobe"]}).json()
        assert all(p["evidence"] == [None] for p in only_refs["papers"])
        assert client.post(base, json={**payload, "dimensions":["loss", " LOSS "]}).status_code == 422
        assert client.post(base, json={**payload, "page_ids":[ids[0], ids[0]]}).status_code == 422
        assert client.post(base, json={**payload, "page_ids":[ids[0], 999999]}).status_code == 404
        changed = data["papers"][0]["source_id"]
        with sqlite3.connect(config.db_path) as conn:
            conn.execute("UPDATE source_chunk_index_state SET parser_version='stale' WHERE source_id=?", (changed,))
        check = client.post(base, json=payload).json()["papers"]
        assert check[0]["evidence"] == [None] * 3 and check[1]["evidence"][1]


def test_both_generations_of_field_evidence_require_current_source_positions(tmp_path):
    import hashlib
    import json
    from researchwiki.extraction.evidence import locate_quote
    from researchwiki.graph.dimension_comparison import compare_dimensions
    from researchwiki.index.database import Database
    from researchwiki.parsing.pdf import parse_file

    config = load_config(tmp_path)
    path = tmp_path / "fields.md"
    old = "our model consists of three passage encoders"
    new = "we use token features for supervised learning"
    # These labels are fragments without a full sentence. Only their separately
    # recorded field anchors can populate the two cells.
    path.write_text(f"# Architecture notes\n\n## Method\n\n{old}\n\n{new}\n")
    assert ingest(config, path, quality_mode="basic")["status"] == "indexed"
    sid = hashlib.sha256(path.read_bytes()).hexdigest()
    doc = parse_file(path)
    extraction = config.root / "data" / "extractions" / (sid + ".json")
    payload = json.loads(extraction.read_text())
    payload["field_evidence"] = [dict(field="methodology", **locate_quote(doc, old))]
    payload["knowledge_details"] = [dict(kind="paper", field="workflow", evidence=locate_quote(doc, new))]
    extraction.write_text(json.dumps(payload))
    db = Database(config.db_path)
    try:
        dims = ["模型架构", "技术机制"]
        cells = compare_dimensions(config, db, [sid], dims)["papers"][0]["evidence"]
        assert [ref["evidence_text"] for ref in cells] == [old, new]
        payload["knowledge_details"][0]["evidence"]["char_start"] += 1
        extraction.write_text(json.dumps(payload))
        assert compare_dimensions(config, db, [sid], dims)["papers"][0]["evidence"][1] is None
    finally:
        db.close()
