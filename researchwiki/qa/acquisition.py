"""Read-only paper evidence acquisition shared by regular questions and research tools."""

import json
from dataclasses import replace

from .query import REFERENCE, knowledge_route, plan_question, whole_paper_question
from .retrieval import retrieve_plan


def acquire_evidence(
    config,
    db,
    question,
    top_k,
    evidence_scope,
    on_stage=None,
    *,
    source_ids=None,
    history=(),
    model=None,
    documents=None,
    expand=True,
    source_only_terms=False,
):
    """Return verified candidates without generating an answer or opening another connection."""
    if evidence_scope not in {"hybrid", "wiki", "raw"}:
        raise ValueError("Unknown evidence scope")
    configured_strategy = str(config.retrieval.get("evidence_strategy") or "A2")
    if configured_strategy == "A0" and evidence_scope == "wiki":
        # Original-text retrieval has no Wiki channel; an explicit Wiki scope keeps the parallel strategy.
        configured_strategy = "A2"
        config = replace(config, retrieval={**config.retrieval, "evidence_strategy": "A2"})
    alias_sql = "SELECT a.alias,p.title FROM aliases a JOIN wiki_pages p ON p.id=a.entity_id WHERE p.type<>'paper'"
    if configured_strategy == "A0" or source_only_terms and (evidence_scope == "raw" or source_ids == []):
        # Entity aliases come from the Wiki; original-text retrieval plans from the question and paper titles.
        aliases = ()
    elif source_only_terms and source_ids is not None:
        aliases = db.conn.execute(
            alias_sql + """ AND EXISTS (
              SELECT 1 FROM page_sources ps WHERE ps.page_id=p.id
              AND ps.source_id IN (SELECT value FROM json_each(?)))""",
            (json.dumps(source_ids),),
        )
    else:
        aliases = db.conn.execute(alias_sql)
    titles = []
    for sid in source_ids or ():
        paper = db.get_paper(sid)
        if paper and paper.get("status") != "DELETED":
            titles.append(paper["title"])
    catalog_titles = titles
    if history and source_ids is None and REFERENCE.search(question):
        catalog_titles = [
            row[0] for row in db.conn.execute("SELECT title FROM papers WHERE status <> 'DELETED'")
        ]
    plan = plan_question(
        question,
        history=history,
        titles=titles,
        aliases=list(aliases),
        catalog_titles=catalog_titles,
        model=model,
    )
    if config.qa.get("knowledge_route"):
        route = knowledge_route(question, plan, evidence_scope=evidence_scope, explicit_strategy=configured_strategy)
        plan["knowledge_route"] = route
        if not route["locked"]:
            config = replace(config, retrieval={**config.retrieval, "evidence_strategy": "A6"})
        if on_stage:
            on_stage({"stage": "knowledge_route", "status": "completed",
                      **{key: route[key] for key in ("knowledge_use", "path", "reason", "locked")}})
    if on_stage:
        on_stage({"stage": "query_understanding", "status": "completed", "query_plan": plan.copy()})
    from .paper_reading import resolve_reading_scope, paper_sections
    from .adaptive_reading import expand_plan
    from .method_relevance import handling_target
    from .dataset_relevance import dataset_identity_question

    limit = top_k or config.top_k
    # A0 is original-only even when a legacy UI calls it "hybrid".
    # Restore section reading without admitting Wiki cues or claims.
    original_only = configured_strategy == "A0"
    reading_scope = "raw" if original_only else evidence_scope
    section_question = (
        plan["reading_depth"] == "section"
        and knowledge_route(question, plan)["knowledge_use"] != "precise_fact"
    )
    adaptive = (
        expand
        and config.qa.get("paper_reading") != "off"
        and evidence_scope != "wiki"
        # Routing changes where passages come from, not whether a paper is read section by section.
        and (configured_strategy == "A2" or original_only and section_question)
        and not handling_target(question)
        and not dataset_identity_question(question)
    )
    target, ambiguous = resolve_reading_scope(db, plan, source_ids, history) if adaptive else (None, False)
    if ambiguous:
        if on_stage:
            on_stage({"stage": "paper_clarification", "message": "请选择或写出要解读的论文。"})
        return []
    adaptive = adaptive and (target is not None or config.qa.get("augmented_variant") == "B3")
    scope = [target["source_id"]] if target else source_ids
    if original_only and adaptive and not target:
        from .retrieval import named_paper_scope
        named, _ = named_paper_scope(db, plan["standalone_question"])
        if named:
            scope = sorted(named) if scope is None else [sid for sid in scope if sid in named]
    cache = documents if documents is not None else {}
    pool = max(limit, min(24, limit * 2)) if adaptive and plan["reading_depth"] == "section" else limit
    direct_read = bool(original_only and adaptive and target and target["intent"] == "detailed"
                       and whole_paper_question(question, allow_implicit=True))
    # A bound whole-paper command does not require a successful semantic or
    # lexical search first. Use the current, hash-verified original directly.
    # This still uses the ordinary context budget and never widens source scope.
    if direct_read:
        detail = paper_sections(config, db, target, reading_scope, documents=cache,
                                limit=limit if top_k is not None else None)
        rows, outline = detail if detail else ([], None)
        if outline and top_k is None and len(outline["required"]) <= limit:
            rows = rows[:limit]
            outline = {**outline, "selected": len(rows)}
        if on_stage:
            on_stage({"stage": "adaptive_reading", "reading_depth": "section",
                      "papers": [target["source_id"]], "section_counts": {target["source_id"]: len(rows)},
                      "seats": len(rows)})
            if outline:
                on_stage({**outline, "target": target})
        plan["coverage"] = [{"source_id": target["source_id"], "has_candidate": bool(rows)}]
    else:
        rows = retrieve_plan(config, db, plan, pool, evidence_scope, scope, on_stage, validated_documents=cache)
    if adaptive and not direct_read:
        if history and not target and REFERENCE.search(question) and len(plan.get("entities", [])) == 1:
            prior_scope = [entry["source_id"] for entry in plan.get("coverage", [])]
            if prior_scope:
                scope = prior_scope if scope is None else [sid for sid in scope if sid in prior_scope]
        rows = expand_plan(
            config,
            db,
            rows,
            plan,
            reading_scope,
            scope,
            target,
            limit,
            cache,
            on_stage,
            explicit_limit=top_k is not None,
        )
    if configured_strategy == "A0":
        from .evidence_strategy import relevance_gate
        rows, gate = relevance_gate(rows, config.qa.get("evidence_min_relevance"))
        if on_stage and gate:
            on_stage(gate)
    if on_stage:
        owners = {row["sources"][0]["source_id"] for row in rows}
        coverage = (
            [{"source_id": sid, "has_candidate": sid in owners} for sid in source_ids]
            if source_ids is not None
            else plan["coverage"]
        )
        on_stage({"stage": "source_coverage", "coverage": coverage})
    return rows
