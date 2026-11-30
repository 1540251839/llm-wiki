"""Read-only paper evidence acquisition shared by regular questions and research tools."""

import json
from dataclasses import replace

from .query import REFERENCE, knowledge_route, plan_question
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
    alias_sql = "SELECT a.alias,p.title FROM aliases a JOIN wiki_pages p ON p.id=a.entity_id WHERE p.type<>'paper'"
    if source_only_terms and (evidence_scope == "raw" or source_ids == []):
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
    if config.qa.get("knowledge_route") and evidence_scope == "hybrid" and str(config.retrieval.get("evidence_strategy") or "A2") == "A2":
        route = knowledge_route(question, plan, evidence_scope=evidence_scope,
                                explicit_strategy=config.retrieval.get("evidence_strategy"))
        plan["knowledge_route"] = route
        if not route["locked"] and route["path"] == "raw":
            evidence_scope = "raw"
        elif not route["locked"] and route["path"] in {"wiki_first", "collaborative"}:
            config = replace(config, retrieval={**config.retrieval, "evidence_strategy": "A6"})
        if on_stage:
            on_stage({"stage": "knowledge_route", "status": "completed", **{key: route[key] for key in ("knowledge_use", "path", "reason", "locked")}})
    if on_stage:
        on_stage({"stage": "query_understanding", "status": "completed", "query_plan": plan.copy()})
    from .paper_reading import resolve_reading_scope
    from .adaptive_reading import expand_plan
    from .method_relevance import handling_target
    from .dataset_relevance import dataset_identity_question

    limit = top_k or config.top_k
    adaptive = (
        expand
        and config.qa.get("paper_reading") != "off"
        and evidence_scope != "wiki"
        and config.retrieval.get("evidence_strategy", "A2") == "A2"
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
    cache = documents if documents is not None else {}
    pool = max(limit, min(24, limit * 2)) if adaptive and plan["reading_depth"] == "section" else limit
    rows = retrieve_plan(config, db, plan, pool, evidence_scope, scope, on_stage, validated_documents=cache)
    route = plan.get("knowledge_route") or {}
    if not rows and route.get("path") == "wiki_first" and not route.get("locked"):
        if on_stage:
            on_stage({"stage": "knowledge_route_fallback", "status": "completed", "path": "raw"})
        rows = retrieve_plan(config, db, plan, pool, "raw", scope, on_stage, validated_documents=cache)
    if adaptive:
        if history and not target and REFERENCE.search(question) and len(plan.get("entities", [])) == 1:
            prior_scope = [entry["source_id"] for entry in plan.get("coverage", [])]
            if prior_scope:
                scope = prior_scope
        rows = expand_plan(
            config,
            db,
            rows,
            plan,
            evidence_scope,
            scope,
            target,
            limit,
            cache,
            on_stage,
            explicit_limit=top_k is not None,
        )
    if on_stage:
        owners = {row["sources"][0]["source_id"] for row in rows}
        coverage = (
            [{"source_id": sid, "has_candidate": sid in owners} for sid in source_ids]
            if source_ids is not None
            else plan["coverage"]
        )
        on_stage({"stage": "source_coverage", "coverage": coverage})
    return rows
