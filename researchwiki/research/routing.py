"""One research entry point, with bounded dispatch to established evidence tools.

The public workbench uses auto. The old explicit modes remain an API contract
for benchmarks and replay. The route is deterministic, not a new model call.
"""
from __future__ import annotations

from ..qa.engine import classify_question
from ..qa.experiment_qa import is_experiment_question
from ..qa.query import knowledge_route, whole_paper_question


def research_route(question, *, source_ids=None, evidence_scope="hybrid",
                   experiment_ids=None, evidence_strategy=None, evidence_selection=None,
                   semantic_verification=False, evidence_sufficiency=None):
    # Respect explicit original/experimental controls; the existing research
    # tools deliberately pin their retrieval policy and cannot honor every
    # normal-QA override. Never silently discard a selected experimental row.
    if classify_question(question) and not (source_ids and whole_paper_question(question, allow_implicit=True)):
        return "direct", "input_check"
    if source_ids == []:
        return "direct", "empty_scope"
    if is_experiment_question(question, experiment_ids):
        return "direct", "experiment"
    if evidence_strategy is not None or evidence_selection is not None or semantic_verification or evidence_sufficiency == "llm":
        return "direct", "explicit_evidence_controls"
    # Whole-paper commands already bind a single source. Read its original
    # sections rather than making the agent rediscover the paper by keywords.
    if len(source_ids or ()) == 1 and whole_paper_question(question, allow_implicit=True):
        return "direct", "paper_reading"
    if whole_paper_question(question):
        # The direct reader can resolve a named paper from conversation or ask
        # for a source if ambiguous; it must never invent a library-wide target.
        return "direct", "paper_reading"
    if knowledge_route(question)["knowledge_use"] == "precise_fact":
        return "direct", "precise_fact"
    return "agents", "research_synthesis"
