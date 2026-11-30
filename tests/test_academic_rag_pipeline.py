"""Small deterministic retrieval fixtures; no paid APIs or real papers."""
import hashlib
import io
import json
from unittest.mock import patch

import pytest

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.qa.retrieval import retrieve_hybrid
from researchwiki.retrieval.ranking import RerankClient, fuse_rankings, rank_evidence
from researchwiki.retrieval.search import fusion_settings
from researchwiki.retrieval.vector import EmbeddingClient, sync_vector_index


def candidate(key, content, relevance=1.0):
    return {"retrieval_key": key, "content": content, "title": key,
            "evidence_type": "raw_excerpt", "normalized_retrieval_score": relevance,
            "sources": [{"source_id": key, "source_hash_verified": True}]}


def test_weighted_rrf_normalizes_available_signals_and_deduplicates():
    first, second = candidate("a", "one"), candidate("b", "two")
    fused = fuse_rankings([("keyword", [first, first, second], 0.3), ("vector", [second, first], 0.7)])
    assert fused[0]["retrieval_key"] == "b"
    assert fused[1]["signal_ranks"] == {"keyword": 1, "vector": 2}
    assert all(0 < item["normalized_retrieval_score"] <= 1 for item in fused)
    one_channel = fuse_rankings([("keyword", [first], 0.3), ("vector", [], 0.7)])
    assert one_channel[0]["normalized_retrieval_score"] == pytest.approx(1)
    assert fusion_settings({"keyword_weight": float("nan"), "vector_weight": -1})["keyword_weight"] == 0.3


def test_mmr_retains_distinct_relevant_evidence_over_repeated_wording():
    candidates = [candidate("a", "The method trains with contrastive labels and improves accuracy."),
                  candidate("b", "The method trains with contrastive labels and improves accuracy significantly.", 0.99),
                  candidate("c", "Runtime and memory consumption increase on larger graphs.", 0.95)]
    result, stats = rank_evidence("method", candidates, 2)
    assert [item["retrieval_key"] for item in result] == ["a", "c"]
    assert stats["rerank_status"] == "disabled"
    assert all(item["ranking_details"]["score_is_truth_probability"] is False for item in result)


def test_rerank_requires_explicit_enable_and_provider_failure_is_sanitized():
    candidates = [candidate("a", "first"), candidate("b", "second")]
    with patch.object(RerankClient, "rerank") as remote:
        rank_evidence("question", candidates, 2, {"rerank": {"base_url": "https://example.invalid", "model": "rerank"}})
        remote.assert_not_called()
    config = {"rerank": {"enabled": True, "base_url": "https://example.invalid", "model": "rerank"}}
    with patch.object(RerankClient, "rerank", side_effect=RuntimeError("secret credential and private text")):
        result, stats = rank_evidence("question", candidates, 2, config)
    assert len(result) == 2 and stats["rerank_status"] == "unavailable_fallback"
    assert "secret" not in json.dumps([result, stats])


def test_remote_rerank_maps_indices_and_changes_order():
    client = RerankClient({"enabled": True, "base_url": "https://example.invalid/v1", "model": "rerank"})
    response = io.BytesIO(json.dumps({"results": [{"index": 1, "relevance_score": 0.95},
                                                {"index": 0, "relevance_score": 0.1}]}).encode())
    with patch("researchwiki.retrieval.ranking.urllib.request.urlopen", return_value=response) as remote:
        scores = client.rerank("question", [candidate("a", "first"), candidate("b", "second")])
    assert scores == [0.1, 0.95]
    request = remote.call_args.args[0]
    assert json.loads(request.data)["documents"] == ["first", "second"]
    assert request.full_url.endswith("/rerank")
    with patch.object(RerankClient, "rerank", return_value=scores):
        rows, stats = rank_evidence("question", [candidate("a", "first"), candidate("b", "second")], 2,
                    {"rerank": {"enabled": True, "base_url": "https://example.invalid", "model": "rerank"}})
    assert rows[0]["retrieval_key"] == "b" and stats["rerank_status"] == "applied"


@pytest.mark.parametrize("rows", [
    [{"index": 0, "relevance_score": 0.5}, {"index": 0, "relevance_score": 0.6}],
    [{"index": 0, "relevance_score": 0.5}],
    [{"index": 0, "relevance_score": 0.5}, {"index": 2, "relevance_score": 0.6}],
    [{"index": 0, "relevance_score": float("nan")}, {"index": 1, "relevance_score": 0.6}],
])
def test_malformed_rerank_scores_never_silently_replace_retrieval(rows):
    response = io.BytesIO(json.dumps({"results": rows}).encode())
    client = RerankClient({"enabled": True, "base_url": "https://example.invalid", "model": "rerank"})
    with patch("researchwiki.retrieval.ranking.urllib.request.urlopen", return_value=response):
        with pytest.raises(ValueError):
            client.rerank("query", [candidate("a", "first"), candidate("b", "second")])


def _source(tmp_path, text):
    config = load_config(tmp_path)
    path = tmp_path / "paper.txt"
    path.write_text(text, encoding="utf-8")
    assert ingest(config, path, quality_mode="basic")["status"] == "indexed"
    return config, hashlib.sha256(path.read_bytes()).hexdigest()


def test_source_vector_recall_uses_one_query_embedding_and_rejects_stale_cache(tmp_path):
    config, source_id = _source(tmp_path, "A Robust Learning Study\nAbstract: Labels are corrected before fitting the learner.\n")
    config.retrieval["vector"] = {"enabled": True, "api_key": "fixture", "model": "fixture-model", "base_url": "https://fixture.invalid"}
    config.retrieval["expansion"] = {"parent": False, "neighbors": 0}
    config.retrieval["evidence_strategy"] = "A2"  # the Wiki search embeds the question in parallel
    calls = []
    def embedding(_self, texts):
        calls.extend(texts)
        return [[1.0, 0.1] for _ in texts]
    database = Database(config.db_path)
    try:
        with patch.object(EmbeddingClient, "embed", embedding):
            indexed = sync_vector_index(database, config.vector_config)
            assert indexed["source_indexed"] > 0
            calls.clear()
            trace = []
            rows = retrieve_hybrid(config, database, "annotation corruption", on_stage=trace.append)
            assert calls == ["annotation corruption"]
            assert rows and rows[0]["sources"][0]["source_id"] == source_id
            assert "source_vector" in rows[0]["retrieval_signals"]
            assert any(event.get("parallel_embedding") for event in trace)
            database.conn.execute("UPDATE source_chunks SET content=content || ' changed'")
            database.conn.commit()
            assert not retrieve_hybrid(config, database, "annotation corruption")
    finally:
        database.close()


def test_disabled_vector_never_embeds_and_trace_has_no_private_text(tmp_path):
    config, _ = _source(tmp_path, "A Provenance Study\nAbstract: DemoSet contains 85 queries.\n")
    trace = []
    database = Database(config.db_path)
    try:
        with patch.object(EmbeddingClient, "embed", side_effect=AssertionError("must not call")):
            rows = retrieve_hybrid(config, database, "DemoSet queries", on_stage=trace.append)
        assert rows
        assert {event["stage"] for event in trace} == {"query_understanding", "parallel_retrieval", "evidence_validation", "rerank", "context_expansion"}
        assert "DemoSet" not in json.dumps(trace)
        assert "raw_path" not in json.dumps(trace)
    finally:
        database.close()


def test_parent_context_retains_exact_matched_child_and_same_evidence_status(tmp_path, monkeypatch):
    text = "A Context Study\nAbstract: " + "Neutral background. " * 50 + "DemoSet contains 85 queries. " + "Boundary discussion. " * 50
    config, source_id = _source(tmp_path, text)
    database = Database(config.db_path)
    try:
        start = text.index("DemoSet")
        end = start + len("DemoSet contains 85 queries.")
        row = {"source_id": source_id, "page_number": 1, "chunk_index": 0,
               "char_start": start, "char_end": end, "content": text[start:end],
               "parent_index": 0, "chunker_version": "fixture-parent",
               "parent_char_start": start - 100, "parent_char_end": end + 100,
               "parent_content": text[start - 100:end + 100]}
        database.conn.execute("""INSERT OR REPLACE INTO source_parent_chunks VALUES(?,?,?,?,?,?,?)""",
            (source_id, 1, 0, row["parent_char_start"], row["parent_char_end"],
             row["parent_content"], row["chunker_version"]))
        database.conn.commit()
        monkeypatch.setattr(database, "search_source_chunks", lambda *a, **kw: [row])
        monkeypatch.setattr(database, "source_chunk_context", lambda *a: row, raising=False)
        results = retrieve_hybrid(config, database, "DemoSet queries")
        assert len(results) == 1
        result = results[0]
        assert result["expansion"]["kind"] == "parent"
        assert result["matched_child"]["content"] == text[start:end]
        assert result["evidence_type"] == result["verification_status"] == "raw_excerpt"
        span = result["sources"][0]
        assert text[span["char_start"]:span["char_end"]] == result["content"]
        assert span["source_hash_verified"] is True
        row["parent_content"] = "fabricated surrounding facts"
        database.conn.execute("UPDATE source_parent_chunks SET content=? WHERE source_id=? AND page_number=1 AND parent_index=0",
                              (row["parent_content"], source_id))
        database.conn.commit()
        result = retrieve_hybrid(config, database, "DemoSet queries")[0]
        assert result["content"] == text[start:end] and not result.get("expansion")
    finally:
        database.close()


@pytest.mark.parametrize("damage", ["missing", "content", "offset", "version", "missing_table"])
def test_vector_only_hits_keep_child_when_independent_parent_is_invalid(tmp_path, damage):
    text = "A Controlled Retrieval Study\nAbstract: " + "The learner uses annotated examples. " * 35
    config, source_id = _source(tmp_path, text)
    config.retrieval["vector"] = {"enabled": True, "api_key": "fixture", "model": "fixture-model",
                                   "base_url": "https://fixture.invalid"}
    config.retrieval["expansion"] = {"parent": True, "neighbors": 0, "max_chars": 2400}
    query = "semantic_only_lookup"
    database = Database(config.db_path)
    try:
        with patch.object(EmbeddingClient, "embed", lambda _self, texts: [[1.0, 0.0] for _ in texts]):
            assert sync_vector_index(database, config.vector_config)["source_indexed"] > 0
            assert not database.search_source_chunks(query)
            before = retrieve_hybrid(config, database, query)
            assert before and all(item["retrieval_signals"] == ["source_vector"] for item in before)
            assert any(item.get("expansion", {}).get("kind") == "parent" for item in before)
            if damage == "missing":
                database.conn.execute("DELETE FROM source_parent_chunks WHERE source_id=?", (source_id,))
            elif damage == "missing_table":
                database.conn.execute("DROP TABLE source_parent_chunks")
            else:
                sql = {"content": "content='fabricated parent'", "offset": "char_start=char_start+1",
                       "version": "chunker_version='stale-version'"}[damage]
                database.conn.execute("UPDATE source_parent_chunks SET " + sql + " WHERE source_id=?", (source_id,))
            database.conn.commit()
            after = retrieve_hybrid(config, database, query)
        assert after and all(item["retrieval_signals"] == ["source_vector"] for item in after)
        assert all(not item.get("expansion") for item in after)
        for item in after:
            span = item["sources"][0]
            assert span["source_id"] == source_id and span["source_hash_verified"]
            assert text[span["char_start"]:span["char_end"]] == item["content"]
            assert item["evidence_type"] == item["verification_status"] == "raw_excerpt"
    finally:
        database.close()


def test_vector_index_identity_changes_with_provider_and_endpoint():
    base = {"enabled": True, "api_key": "fixture", "model": "shared-model", "base_url": "https://one.invalid"}
    first = EmbeddingClient(base).index_identity
    assert first != EmbeddingClient({**base, "base_url": "https://two.invalid"}).index_identity
    assert first != EmbeddingClient({**base, "provider": "other"}).index_identity


def test_embedding_outage_keeps_keyword_evidence_and_source_delete_removes_vectors(tmp_path):
    config, source_id = _source(tmp_path, "A Search Reliability Study\nAbstract: DemoSet contains 85 queries.\n")
    config.retrieval["vector"] = {"enabled": True, "api_key": "fixture", "model": "fixture-model", "base_url": "https://fixture.invalid"}
    database = Database(config.db_path)
    try:
        with patch.object(EmbeddingClient, "embed", lambda _self, texts: [[1.0, 0.0] for _ in texts]):
            assert sync_vector_index(database, config.vector_config)["source_indexed"] > 0
        trace = []
        with patch.object(EmbeddingClient, "embed", side_effect=RuntimeError("private vendor secret")) as remote:
            rows = retrieve_hybrid(config, database, "DemoSet queries", on_stage=trace.append)
        assert remote.call_count == 1 and rows
        assert "private vendor" not in json.dumps(trace)
        assert any(event.get("vector_status") == "unavailable_fallback" for event in trace)
        database.mark_source_deleted(source_id)
        database.delete_source_chunks(source_id)
        assert database.conn.execute("SELECT COUNT(*) FROM source_embeddings WHERE source_id=?", (source_id,)).fetchone()[0] == 0
        with patch.object(EmbeddingClient, "embed", lambda _self, texts: [[1.0, 0.0] for _ in texts]):
            assert not retrieve_hybrid(config, database, "DemoSet queries")
    finally:
        database.close()


def test_named_paper_scope_applies_to_semantic_original_candidates(tmp_path):
    config, target_id = _source(tmp_path, "A Scoped Retrieval Study\nAbstract: The target experiment records 17 observations.\n")
    other = tmp_path / "other.txt"
    other.write_text("A Different Retrieval Study\nAbstract: The distractor records 99 observations.\n")
    assert ingest(config, other, quality_mode="basic")["status"] == "indexed"
    config.retrieval["vector"] = {"enabled": True, "api_key": "fixture", "model": "fixture-model", "base_url": "https://fixture.invalid"}
    database = Database(config.db_path)
    try:
        with patch.object(EmbeddingClient, "embed", lambda _self, texts: [[1.0, 0.0] for _ in texts]):
            sync_vector_index(database, config.vector_config)
            rows = retrieve_hybrid(config, database, "How many observations does A Scoped Retrieval Study report?")
        assert rows and all(span["source_id"] == target_id for item in rows for span in item["sources"])
        assert all("99 observations" not in item["content"] for item in rows)
    finally:
        database.close()


def test_source_embedding_batches_resume_only_completed_batches(tmp_path):
    text = "A Batch Indexing Study\nAbstract: " + "\n\n".join(
        f"Observation {index} records a distinct controlled result. " + "Detailed evidence. " * 10
        for index in range(15))
    config, source_id = _source(tmp_path, text)
    settings = {"enabled": True, "api_key": "fixture", "model": "fixture-model", "base_url": "https://fixture.invalid", "batch_size": 2}
    database = Database(config.db_path)
    source_batches = []
    def interrupted(_self, texts):
        if len(texts) == 2:
            source_batches.append(list(texts))
            if len(source_batches) == 2:
                raise RuntimeError("provider busy")
        return [[1.0, 0.0] for _ in texts]
    try:
        total = database.count_source_chunks(source_id)
        assert total >= 4
        with patch.object(EmbeddingClient, "embed", interrupted):
            partial = sync_vector_index(database, settings)
        assert partial["source_indexed"] == 2 and partial["error"] == "embedding_index_incomplete"
        assert len(source_batches) == 2  # No implicit request retry.
        with patch.object(EmbeddingClient, "embed", lambda _self, texts: [[1.0, 0.0] for _ in texts]):
            resumed = sync_vector_index(database, settings)
        assert resumed["source_indexed"] == total - 2
        assert database.conn.execute("SELECT COUNT(*) FROM source_embeddings").fetchone()[0] == total
    finally:
        database.close()


def test_independent_studies_are_not_treated_as_duplicate_windows():
    from researchwiki.retrieval.ranking import redundancy
    first = candidate("a", "The independent experiment reports a statistically significant improvement.")
    duplicate = candidate("b", first["content"])
    duplicate["sources"] = first["sources"]
    independent = candidate("c", first["content"])
    assert redundancy(first, duplicate) == 1.0
    assert redundancy(first, independent) == 0.5


def test_string_false_and_malformed_optional_settings_cannot_enable_network():
    assert not EmbeddingClient({"enabled": "false", "api_key": "fixture"}).available
    assert not RerankClient({"enabled": "false", "base_url": "https://fixture.invalid", "model": "rerank"}).available
    assert not RerankClient("invalid").available
    with patch.object(RerankClient, "rerank", side_effect=AssertionError("must stay offline")):
        values, stats = rank_evidence("question", [candidate("a", "evidence")], 1,
                                     {"ranking": "invalid", "rerank": "invalid"})
    assert values and stats["rerank_status"] == "disabled"
