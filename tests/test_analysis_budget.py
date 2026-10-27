"""Short high-mode notes retain complete input and exact legacy resume safety."""
import json

import pytest

import researchwiki.extraction.paper as extraction
from researchwiki.config import load_config
from researchwiki.extraction.prompts import extraction_language_rules, paper_analysis_prompt
from researchwiki.llm.client import StructuredOutputError
from researchwiki.models import Page, ParsedDocument


OPTIONS = {"max_chunk_chars": 8000, "min_chunk_chars": 512, "max_split_depth": 2}


class BudgetClient:
    enabled = True
    provider = "test"
    model = "analysis-budget-unit-test"
    max_output_tokens = 8192

    def __init__(self):
        self.calls = []
        self.structured_calls = []
        self.last_response_meta = {}

    def generate(self, system, user, temperature=0.1, *, max_output_tokens=None):
        self.calls.append({"system": system, "user": user, "temperature": temperature,
                           "max_output_tokens": max_output_tokens})
        self.last_response_meta = {"finish_reason": "stop"}
        return "Compact source-backed notes."

    def structured(self, system, user):
        self.structured_calls.append((system, user))
        self.last_response_meta = {"finish_reason": "stop"}
        return {"title": "Analysis Budget Paper", "methods": [{"name": "Complete Reader"}]}


def document():
    text = "Title: Analysis Budget Paper\n\n1 Introduction\n" + "Complete original source text. " * 90
    return ParsedDocument(text, [Page(1, text)])


def legacy_runner(document, client, directory, options=None):
    options = extraction._run_options(options or OPTIONS)
    chunks = extraction.document_chunks(document, options["max_chunk_chars"])
    return extraction._ChunkRunner(document, client, "analysis", "", directory, options, None, len(chunks)), chunks


def write_legacy(runner, chunk, entry):
    system = extraction.PAPER_ANALYSIS_SYSTEM + extraction_language_rules(runner.language)
    user = paper_analysis_prompt(chunk.text, runner.purpose)
    identity = runner.identity(chunk, system, user, "")
    runner.checkpoints.write("analysis", identity, entry)
    return runner.checkpoints.path("analysis", runner.checkpoints.key(identity))


def test_new_analysis_has_independent_output_cap_and_complete_source(tmp_path):
    source, client = document(), BudgetClient()
    original_system, original_version = extraction.PAPER_ANALYSIS_SYSTEM, extraction.EXTRACTION_VERSION
    chunks = extraction.document_chunks(source, OPTIONS["max_chunk_chars"])
    extraction.analyze_paper(source, client, checkpoint_dir=tmp_path, options=OPTIONS)
    assert len(client.calls) == len(chunks)
    assert client.max_output_tokens == 8192
    for call, chunk in zip(client.calls, chunks):
        assert call["max_output_tokens"] == 4096
        assert chunk.text in call["user"]
        assert extraction.ANALYSIS_NOTE_POLICY in call["system"]
        assert "1,800" in call["system"] and "8–12" in call["system"]
    for path in tmp_path.glob("analysis_*.json"):
        envelope = json.loads(path.read_text())
        assert envelope["identity"]["analysis_max_output_tokens"] == 4096
    assert extraction.PAPER_ANALYSIS_SYSTEM == original_system and extraction.EXTRACTION_VERSION == original_version
    assert extraction.document_chunks(source, OPTIONS["max_chunk_chars"]) == chunks


@pytest.mark.parametrize("configured,expected", [(None, 4096), (2048, 2048)])
def test_workspace_budget_default_and_explicit_override_reach_the_model(tmp_path, configured, expected):
    if configured is not None:
        (tmp_path / "config.yaml").write_text(
            f"ingestion:\n  analysis_max_output_tokens: {configured}\n", encoding="utf-8")
    config = load_config(tmp_path)
    client = BudgetClient()
    extraction.analyze_paper(document(), client, checkpoint_dir=tmp_path / "checkpoints",
                             options={**config.ingestion, **OPTIONS})
    assert client.calls and all(call["max_output_tokens"] == expected for call in client.calls)
    assert client.max_output_tokens == 8192


def test_completed_legacy_analysis_is_reused_without_request_or_rewrite(tmp_path):
    source, client = document(), BudgetClient()
    runner, chunks = legacy_runner(source, client, tmp_path)
    old = {}
    for chunk in chunks:
        path = write_legacy(runner, chunk, {"type": "result", "payload": "Long but completed historical notes.",
                                           "response_meta": {"finish_reason": "stop"}})
        old[path] = path.read_bytes()
    notes = extraction.analyze_paper(source, client, checkpoint_dir=tmp_path,
                                     options={**OPTIONS, "analysis_max_output_tokens": 1024})
    assert client.calls == [] and "Long but completed historical notes." in notes
    assert {path: path.read_bytes() for path in old} == old
    assert len(list(tmp_path.glob("analysis_*.json"))) == len(old)


@pytest.mark.parametrize("completed_children", [1, 2])
def test_legacy_split_resumes_only_missing_children_with_new_budget(tmp_path, completed_children):
    source, client = document(), BudgetClient()
    runner, roots = legacy_runner(source, client, tmp_path)
    assert len(roots) == 1
    children = extraction._split_chunk(source, roots[0], 512)
    assert len(children) == 2
    old_split = write_legacy(runner, roots[0], {"type": "split", "children": [value.chunk_id for value in children],
                                              "reason": "truncated"})
    old = {old_split: old_split.read_bytes()}
    for child in children[:completed_children]:
        path = write_legacy(runner, child, {"type": "result", "payload": "Historical child notes.",
                                           "response_meta": {"finish_reason": "stop"}})
        old[path] = path.read_bytes()
    notes = extraction.analyze_paper(source, client, checkpoint_dir=tmp_path, options=OPTIONS)
    assert len(client.calls) == 2 - completed_children
    if client.calls:
        assert children[-1].text in client.calls[0]["user"]
        assert client.calls[0]["max_output_tokens"] == 4096
    assert notes.startswith("<!-- " + roots[0].chunk_id + " -->")
    assert notes.count("Historical child notes.") == completed_children
    assert {path: path.read_bytes() for path in old} == old
    resumed = BudgetClient()
    assert extraction.analyze_paper(source, resumed, checkpoint_dir=tmp_path, options=OPTIONS) == notes
    assert resumed.calls == []


def test_analysis_budget_changes_new_identity_but_not_extraction_identity(tmp_path):
    source, client = document(), BudgetClient()
    extraction.analyze_paper(source, client, checkpoint_dir=tmp_path, options=OPTIONS)
    first_count = len(client.calls)
    extraction.analyze_paper(source, client, checkpoint_dir=tmp_path,
                             options={**OPTIONS, "analysis_max_output_tokens": 1024})
    assert len(client.calls) == first_count * 2
    assert client.calls[-1]["max_output_tokens"] == 1024
    budgets = {json.loads(path.read_text())["identity"]["analysis_max_output_tokens"] for path in tmp_path.glob("analysis_*.json")}
    assert budgets == {1024, 4096}
    extraction.extract_paper(source, client, checkpoint_dir=tmp_path, options=OPTIONS)
    completed = len(client.structured_calls)
    extraction.extract_paper(source, client, checkpoint_dir=tmp_path,
                             options={**OPTIONS, "analysis_max_output_tokens": 512})
    assert len(client.structured_calls) == completed
    assert all("analysis_max_output_tokens" not in json.loads(path.read_text())["identity"]
               for path in tmp_path.glob("extraction_*.json"))


def test_force_refresh_skips_both_namespaces_without_overwriting_legacy(tmp_path):
    source, client = document(), BudgetClient()
    runner, roots = legacy_runner(source, client, tmp_path)
    path = write_legacy(runner, roots[0], {"type": "result", "payload": "Legacy completed notes."})
    legacy_bytes = path.read_bytes()
    fresh = extraction.analyze_paper(source, client, checkpoint_dir=tmp_path,
                                     options={**OPTIONS, "force_refresh": True})
    assert len(client.calls) == 1 and "Compact source-backed notes." in fresh
    assert path.read_bytes() == legacy_bytes
    extraction.analyze_paper(source, client, checkpoint_dir=tmp_path,
                             options={**OPTIONS, "force_refresh": True})
    assert len(client.calls) == 2 and path.read_bytes() == legacy_bytes


def test_old_client_without_budget_keyword_remains_supported(tmp_path):
    class OldClient(BudgetClient):
        def generate(self, system, user, temperature=0.1):
            self.calls.append((system, user, temperature))
            return "Old custom-client notes."

    client = OldClient()
    notes = extraction.analyze_paper(document(), client, checkpoint_dir=tmp_path, options=OPTIONS)
    assert len(client.calls) == 1 and "Old custom-client notes." in notes
    assert extraction.ANALYSIS_NOTE_POLICY in client.calls[0][0]


def test_legacy_explicitly_truncated_notes_are_not_a_completed_cache(tmp_path):
    source, client = document(), BudgetClient()
    runner, roots = legacy_runner(source, client, tmp_path)
    path = write_legacy(runner, roots[0], {"type": "result", "payload": "Truncated historical output",
                                         "response_meta": {"finish_reason": "length"}})
    before = path.read_bytes()
    events = []
    notes = extraction.analyze_paper(source, client, checkpoint_dir=tmp_path, options=OPTIONS,
                                     progress_callback=events.append)
    assert len(client.calls) == 1 and "Truncated historical output" not in notes
    assert any(value["status"] == "cache_invalid" for value in events)
    assert path.read_bytes() == before


def test_returned_truncation_flag_and_thrown_truncation_are_never_cached(tmp_path):
    class FlaggedClient(BudgetClient):
        def generate(self, system, user, temperature=0.1, *, max_output_tokens=None):
            self.calls.append((system, user, max_output_tokens))
            self.last_response_meta = {"finish_reason": "length"}
            return "An unfinished note."

    class ThrowingClient(BudgetClient):
        def generate(self, system, user, temperature=0.1, *, max_output_tokens=None):
            self.calls.append((system, user, max_output_tokens))
            raise StructuredOutputError("output was truncated", reason="truncated", retryable=True)

    for client_type in (FlaggedClient, ThrowingClient):
        directory = tmp_path / client_type.__name__
        with pytest.raises(RuntimeError):
            extraction.analyze_paper(document(), client_type(), checkpoint_dir=directory,
                                     options={**OPTIONS, "max_split_depth": 0})
        assert not list(directory.glob("analysis_*.json"))
