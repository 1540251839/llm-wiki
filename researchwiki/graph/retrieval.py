"""Offline experiment comparing text/Wiki recall, link neighbors and typed two-hop paths."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from itertools import combinations
from pathlib import Path
from urllib.parse import urlencode

from ..extraction.experiments import checked_pdf, read_cache
from ..qa.context import assemble_context
from ..qa.query import plan_question
from ..qa.retrieval import named_paper_scope, retrieve_plan
from ..retrieval.ranking import fuse_rankings, rank_evidence
from ..verification.claims import ClaimsService
from ..wiki.entities import load_entity_registry
from .experiment_comparison import compare_measurements
from .research import _claim_relations, _dataset_role, _manifest_pages
from .roles import _affirmative_sentences, _term


DATASET_ROLES = {
    "TRAINED_ON": r"train(?:s|ed|ing)?\b|训练",
    "TESTED_ON": r"test(?:s|ed|ing)?\b|evaluat(?:e|ion|ed|ing)\b|评测|测试|评估",
    "VALIDATED_ON": r"validat(?:e|ion|ed|ing)\b|验证",
}
SPAN_KEYS = ("source_id", "parser_id", "parser_version", "page_number", "char_start", "char_end", "quote")


def _live_claims(config, sid):
    try:
        bundle = ClaimsService(config).load(sid)
    except (ValueError, OSError):
        return {}
    return {row.get("claim_id"): row for row in bundle.get("claims", [])
            if isinstance(row.get("verification"), dict) and row["verification"].get("status") == "supported"}


def _same_span(left, right):
    return (isinstance(left, dict) and isinstance(right, dict) and bool(left.get("quote"))
            and all(left.get(key) == right.get(key) for key in SPAN_KEYS))


def _current_claims(config, sid, indexed_path, compiled):
    if (compiled.get("sources") != [sid] or not compiled.get("path")
            or (config.root / indexed_path).resolve() != (config.root / compiled["path"]).resolve()):
        return []
    live = _live_claims(config, sid)
    result = []
    for row in compiled.get("claims") or []:
        if not isinstance(row, dict):
            continue
        latest = live.get(row.get("claim_id"))
        if (latest and all(latest.get(key) == row.get(key) for key in ("source_id", "statement", "entities"))
                and _same_span(latest.get("evidence"), row.get("evidence"))):
            result.append(row)
    # Prefer a single reviewed sentence over a longer supported abstract with
    # the same predicate. Tie-break deterministically across recompiles.
    return sorted(result, key=lambda c: (len(c["evidence"]["quote"]), c["claim_id"]))


def _current_hits(config, hits):
    # A reviewer may revoke a claim before the next Wiki compile. The replay
    # exposes only currently supported Wiki hits; raw locators remain usable.
    bundles, result = {}, []
    for hit in hits:
        if hit["evidence_type"] != "supported_claim":
            result.append(hit)
            continue
        for span in hit["sources"]:
            sid = span["source_id"]
            if sid not in bundles:
                bundles[sid] = _live_claims(config, sid)
            live = bundles[sid].get(hit.get("claim_id"))
            if live and live.get("statement") == hit["content"] and _same_span(live.get("evidence"), span):
                result.append(hit)
                break
    return result


def _dataset_statement(statement, quote, aliases, role):
    # Dataset predicates in the display graph can include attributed studies.
    # For cross-paper paths bind the verb to these authors and the exact entity.
    compact = " ".join(statement.split())
    if compact not in " ".join(quote.split()):
        return False
    author_action = (r"^(?:we|our (?:model|method|study|approach)|this (?:paper|study|work))\s+"
                     r"(?:(?:also|directly|separately)\s+)?"
                     r"(?:train(?:ed|s)?|test(?:ed|s)?|evaluat(?:e|ed|es)|validat(?:e|ed|es)|us(?:e|ed|es))\b"
                     r"|^(?:我们|本文|本研究)(?:在|使用|采用)")
    for sentence in _affirmative_sentences(compact):
        if not re.search(author_action, sentence, re.I):
            continue
        for alias in aliases:
            exact = re.sub(_term(alias), "RW_TARGET", sentence, flags=re.I)
            if exact != sentence and _dataset_role(exact, "RW_TARGET") == role:
                return True
    return False


def _public_span(span):
    keys = ("source_id", "parser_id", "parser_version", "page_number", "char_start", "char_end",
            "locator", "evidence_text", "source_hash_verified")
    result = {key: span[key] for key in keys if key in span}
    sid = result["source_id"]
    page, start, end = (result[key] for key in ("page_number", "char_start", "char_end"))
    query = {"page": page, "start": start, "end": end}
    query.update({key: result[key] for key in ("parser_id", "parser_version") if result.get(key)})
    return {**result, "evidence_ref": f"raw:{sid}:{page}:{start}:{end}",
            "evidence_url": f"/api/documents/{sid}/evidence?" + urlencode(query)}


def _shared_paths(config, database, question, kind, entity, scope, limit):
    registry = load_entity_registry(config.root, wiki_root=config.wiki_root)
    records = {}
    for page in database.list_wiki_pages(page_type=kind, limit=-1):
        if not page.get("stable_id"):
            continue
        try:
            record = registry.resolve(kind, page["title"])
        except ValueError:
            continue
        records[page["id"]] = {**record, "page": page}
    if entity:
        identity = entity if re.fullmatch(kind + r":[0-9a-f]{16}", entity) else registry.resolve(kind, entity)["canonical_id"]
        candidates = [pk for pk, record in records.items() if record["canonical_id"] == identity]
    else:
        candidates = [pk for pk, record in records.items()
                      if any(re.search(_term(name), question, re.I) for name in record["aliases"])]
        if not candidates and re.search(r"\b(?:same|shared|common)\b|相同|同一|共享|共同", question, re.I):
            candidates = list(records)
    wanted = set(candidates)
    if not wanted:
        return []
    rows = database.conn.execute("""
        SELECT p.stable_id AS paper_key,p.title AS paper_title,p.path AS paper_path,e.id AS entity_pk
        FROM links l JOIN wiki_pages p ON l.source_id=p.id JOIN wiki_pages e ON l.target_id=e.id
        WHERE p.type='paper' AND e.type=? AND p.stable_id IS NOT NULL AND e.stable_id IS NOT NULL
        ORDER BY p.stable_id, e.stable_id
    """, (kind,))
    papers, by_paper, by_entity = {}, defaultdict(set), defaultdict(set)
    for row in rows:
        sid = str(row["paper_key"]).removeprefix("paper:")
        pk = row["entity_pk"]
        if pk in wanted and (scope is None or sid in scope):
            papers[sid] = row
            by_paper[sid].add(pk)
            by_entity[pk].add(sid)
    shared = {pk for pk, members in by_entity.items() if len(members) >= 2}
    if not shared:
        return []
    compiled = {page.get("id"): page for page in _manifest_pages(config.wiki_root) if page.get("type") == "paper"}
    legs = defaultdict(dict)
    roles = {k for k, pattern in DATASET_ROLES.items() if re.search(pattern, question, re.I)}
    for sid, pks in by_paper.items():
        linked = [records[pk]["page"] for pk in sorted(pks & shared)]
        if not linked:
            continue
        claims = _current_claims(config, sid, papers[sid]["paper_path"], compiled.get("paper:" + sid, {}))
        statements = {c["claim_id"]: c["statement"] for c in claims}
        # The validator hashes and parses each paper once, then releases its pages.
        for origin, pk, role, support in _claim_relations(config.root, database, sid, claims, linked, registry, {}):
            if origin is not None:
                continue
            if kind == "dataset":
                if role not in (roles or DATASET_ROLES) or not _dataset_statement(
                        statements[support["claim_id"]], support["span"]["evidence_text"], records[pk]["aliases"], role):
                    continue
            elif role != "USES_METHOD":
                continue
            legs[pk].setdefault(sid, {
                "source_id": sid, "title": papers[sid]["paper_title"], "relation": role,
                "claim_id": support["claim_id"], "evidence": _public_span(support["span"]),
            })
    paths = []
    for pk in sorted(legs, key=lambda pk: records[pk]["canonical_id"]):
        record = records[pk]
        for left, right in combinations(legs[pk].values(), 2):
            paths.append({"bridge": {"stable_id": record["canonical_id"], "type": kind, "name": record["name"]},
                          "legs": [left, right]})
            if len(paths) >= limit:
                return paths
    return paths


def _compare_cells(config, database, paths, choices):
    if len(choices) != 2:
        raise ValueError("请选择两篇论文各自的一个实验单元格")
    bridges = [path["bridge"] for path in paths if set(choices) == {leg["source_id"] for leg in path["legs"]}]
    if not bridges:
        raise ValueError("所选两篇论文没有本次检索返回的已核验路径")
    registry = load_entity_registry(config.root, wiki_root=config.wiki_root)
    papers = []
    for sid, experiment_id in choices.items():
        source = database.get_source(sid)
        if not source or source.get("deleted_at"):
            raise ValueError("所选论文已失效")
        path = config.root / source["raw_path"]
        if path.suffix.lower() != ".pdf" or not path.is_file():
            raise ValueError("实验比较需要当前 PDF 原件")
        checked_pdf(path, sid)
        cache = read_cache(config.root, sid)
        record = next((r for r in cache["records"] if r.get("experiment_id") == experiment_id
                       and r.get("source_id") == sid and r.get("verification_status") == "located"), None)
        if not record:
            raise ValueError("所选实验单元格缺失或尚未定位")
        papers.append({"source_id": sid, "records": [record]})
    for bridge in bridges:
        field = "dataset" if bridge["type"] == "dataset" else "method_name"
        values = [p["records"][0].get(field) for p in papers]
        if all(v and registry.resolve(bridge["type"], v)["canonical_id"] == bridge["stable_id"] for v in values):
            return compare_measurements(papers, choices)
    raise ValueError("所选单元格与路径中的实体不一致")


def _rank_path_evidence(question, base, paths, top_k, retrieval):
    # A Wiki fact and a path may cite the same original span. Give the
    # existing validated hit both signals instead of consuming two seats.
    existing = {_public_span(span)["evidence_ref"]: row for row in base for span in row["sources"]}
    candidates = {}
    for path in paths:
        for leg in path["legs"]:
            span = leg["evidence"]
            key = span["evidence_ref"]
            candidates[key] = existing.get(key) or {"retrieval_key": key, "evidence_type": "raw_excerpt",
                               "verification_status": "raw_excerpt", "title": leg["title"], "type": "source",
                               "sources": [{**span, "verification_status": "raw_excerpt"}],
                               "content": span["evidence_text"]}
    # Both lists are ranked signals. Level the score policy for baseline and
    # path candidates before the same final top-k and one context budget.
    pool = fuse_rankings([("text_wiki", base, 1), ("verified_path", list(candidates.values()), 1)])
    ranked, _ = rank_evidence(question, pool, len(pool), retrieval)
    if top_k < 2:
        return ranked[:top_k]
    # Answering a shared-entity question requires both sides of a pair.
    # Choose the best jointly ranked pair and reserve its two citation seats.
    order = {row["retrieval_key"]: i for i, row in enumerate(ranked)}
    pairs = [[candidates[leg["evidence"]["evidence_ref"]]["retrieval_key"] for leg in p["legs"]] for p in paths]
    pair = min(pairs, key=lambda keys: (max(order[k] for k in keys), sum(order[k] for k in keys)))
    seats = set(pair)
    for row in ranked:
        if len(seats) >= top_k:
            break
        seats.add(row["retrieval_key"])
    return [row for row in ranked if row["retrieval_key"] in seats]


def retrieve_graph_experiment(config, database, question, *, strategy="baseline", bridge_type="dataset",
                              entity="", source_ids=None, top_k=8, measurements=None):
    """Read-only ablation. Normal QA never invokes this experiment."""
    question = question.strip()
    if not 1 <= top_k <= 30:
        raise ValueError("top_k 须在 1 到 30 之间")
    if not question or strategy not in {"baseline", "neighbors", "paths"} or bridge_type not in {"method", "dataset"}:
        raise ValueError("问题、检索策略或路径类型无效")
    if measurements and strategy != "paths":
        raise ValueError("实验单元格比较需要已核验的图谱路径")
    local = replace(config, retrieval={**config.retrieval, "vector": {"enabled": False},
                    "rerank": {"enabled": False}, "evidence_selection": False, "graph_expansion": strategy == "neighbors"})
    plan = plan_question(question)
    base = _current_hits(config, retrieve_plan(local, database, plan, top_k, "hybrid", source_ids))
    paths = []
    if strategy == "paths":
        named, _ = named_paper_scope(database, plan["standalone_question"])
        scope = set(source_ids) if source_ids is not None else named
        if scope is not None and named:
            scope &= named
        paths = _shared_paths(config, database, question, bridge_type, entity.strip(), scope, top_k)
    if paths:
        base = _rank_path_evidence(question, base, paths, top_k, local.retrieval)
    _, context, budget = assemble_context(question, base, {**local.retrieval, "source_ids": source_ids or []})
    evidence = [{"retrieval_key": row["retrieval_key"], "evidence_type": row["evidence_type"],
                 "citation_index": row["citation_index"], "text": row["context_excerpt"],
                 "sources": [_public_span(s) for s in row["context_sources"]]} for row in context]
    return {"strategy": strategy, "purpose": "candidate_retrieval", "paths": paths, "evidence": evidence, "context": budget,
            "comparability": _compare_cells(config, database, paths, measurements) if measurements else None}
