from researchwiki.qa.sufficiency import assess


def packed(index, sid, text, *, section="Methods", kind="raw_excerpt", shown=None, sentences=None):
    span = {"source_id": sid, "source_hash_verified": True, "evidence_text": text, "section": section}
    if kind == "supported_claim":
        span["context_quote"] = shown
    return {"citation_index": index, "evidence_type": kind, "verification_status": "supported",
            "title": sid, "section": section, "context_excerpt": text if shown is None else shown,
            "context_sources": [span], "reading_sentences": sentences or []}


def test_sufficiency_keeps_paper_scope_and_background_separate():
    rows = [packed(1, "A", "We use a graph neural network for classification."),
            packed(2, "B", "We use a graph neural network for classification.", section="References"),
            packed(3, "C", "We use a graph neural network for classification.")]
    result = assess("What method does each paper use?", rows, source_ids=["A", "B", "D"])
    by_paper = {s["source_id"]: s for s in result["slots"] if s["facet"] == "method"}
    assert by_paper["A"]["status"] == "direct_candidate" and by_paper["A"]["citations"] == [1]
    assert by_paper["B"]["status"] != "direct_candidate"
    assert by_paper["D"]["status"] == "missing"
    assert "C" not in by_paper
    assert result["model_calls"] == 0


def test_only_actual_packed_original_sentences_are_assessed():
    a = "We use a graph neural network. We optimize a loss function."
    item = packed(1, "A", a, sentences=["We use a graph neural network."])
    result = assess("What method and loss does this paper use?", [item], source_ids=["A"])
    by_facet = {s["facet"]: s for s in result["slots"]}
    assert by_facet["method"]["status"] == "direct_candidate"
    assert by_facet["loss"]["status"] != "direct_candidate"
    claim = packed(2, "A", "We use GCN. The loss is cross entropy.", kind="supported_claim", shown="We use GCN.")
    result = assess("What is the loss?", [claim], source_ids=["A"])
    assert all(s["status"] != "direct_candidate" for s in result["slots"] if s["facet"] == "loss")


def test_semantic_batch_requires_real_quote_scope_and_ownership():
    rows = [packed(1, "A", "We use a graph neural network for classification."),
            packed(2, "B", "Smith uses graph neural networks.", section="Related Work")]
    class Model:
        enabled = True
        calls = 0

        def structured(self, *args, **kwargs):
            self.calls += 1
            assert kwargs["json_max_retries"] == 0
            return {"judgments": [
                {"slot": "N1", "status": "direct", "evidence": [
                    {"id": "E1", "quote": "We use a graph neural network", "ownership": "own"}]},
                {"slot": "N2", "status": "direct", "evidence": [
                    {"id": "E1", "quote": "We use a graph neural network", "ownership": "own"}]},
            ]}
    model = Model()
    result = assess("What method does each paper use?", rows, source_ids=["A", "B"], mode="llm", model=model)
    assert model.calls == result["model_calls"] == 1
    by_paper = {s["source_id"]: s for s in result["slots"] if s["facet"] == "method"}
    assert by_paper["A"]["model_status"] == "direct_candidate"
    assert by_paper["B"]["model_status"] == "uncertain"
    assert by_paper["B"]["status"] != "direct_candidate"


def test_model_failure_does_not_erase_rules():
    class Bad:
        enabled = True
        def structured(self, *args, **kwargs):
            raise RuntimeError("unavailable")
    rows = [packed(1, "A", "We use a graph neural network.")]
    rule = assess("What method is used?", rows, source_ids=["A"])
    judged = assess("What method is used?", rows, source_ids=["A"], mode="llm", model=Bad())
    assert judged["semantic_status"] == "failed" and judged["model_calls"] == 1
    assert rule["slots"] == judged["slots"]
