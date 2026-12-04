"""Per-run coverage of requested papers and research needs, grounded in original passages."""

import re

from ..qa.evidence_needs import coverage_selection, need_query, states_facet
from ..qa.verification import is_evidence_gap
from ..qa.evidence_selection import select_evidence
from ..qa.evidence_strategy import lexical_groups, _matching_groups
from ..qa.query import plan_question
from ..retrieval.ranking import redundancy


def assess(question, tasks, hits, owners, limit):
    plan = plan_question(question)
    _, needs = coverage_selection(plan, hits, len(hits), owners or None)
    direct = {key for need in needs if need["status"] == "direct" for key in need["evidence_keys"]}
    # A candidate that merely shares its paper's identity cannot earn a coverage slot.
    queries = {
        sid: [t["query"] for t in tasks if sid in {s for s, _ in t["catalog"].values()}]
        for sid in {h["sources"][0]["source_id"] for h in hits}
    }
    terms = {sid: lexical_groups(" ".join([question, *words])) for sid, words in queries.items()}
    relevant = []
    for hit in hits:
        span = hit["sources"][0]
        if hit["retrieval_key"] in direct or _matching_groups(
            terms[span["source_id"]], span["evidence_text"]
        ):
            relevant.append(hit)
    ranked, _ = select_evidence(plan, relevant, len(relevant), owners or None)
    # Reserve the first round for distinct requested papers, then fill missing facets before MMR order.
    chosen, seen = [], set()
    if owners:
        for row in ranked:
            sid = row["sources"][0]["source_id"]
            if sid in owners and sid not in seen:
                chosen.append(row)
                seen.add(sid)

    def add(row):
        if len(chosen) < limit and all(row["retrieval_key"] != x["retrieval_key"] for x in chosen):
            chosen.append(row)

    for need in needs:
        if need["status"] == "direct" and not any(
            x["retrieval_key"] in need["evidence_keys"] for x in chosen
        ):
            match = next((r for r in ranked if r["retrieval_key"] in need["evidence_keys"]), None)
            if match:
                add(match)
    for row in ranked:
        add(row)
    return chosen[:limit], needs


def gap_target(tasks, outcomes, owners, hits, needs, *, excluded=()):
    represented = {h["sources"][0]["source_id"] for h in hits}
    candidates = [(sid, None) for sid in owners if sid not in represented]
    candidates += [(n["source_id"], n) for n in needs if n["status"] != "direct"]
    for task, outcome in zip(tasks, outcomes):
        if not outcome["evidence_ids"]:
            candidates.append((next(iter(task["catalog"].values()))[0], None))
    if not candidates:
        for sid in owners:
            rows = [h for h in hits if h["sources"][0]["source_id"] == sid]
            if len(rows) > 1 and all(redundancy(rows[0], r) >= 0.8 for r in rows[1:]):
                candidates.append((sid, None))
    for owner, need in candidates:
        for t in tasks:
            handles = [h for h, (sid, _) in t["catalog"].items() if not owner or owner == sid]
            if handles:
                label = need["need"] if need else "paper"
                if (t["catalog"][handles[0]][0], label) in excluded:
                    continue
                return (
                    t,
                    handles[0],
                    label,
                    (" ".join([t["query"], need_query(need)])[:500] if need else t["query"]),
                )
    return None


_GAP = re.compile(
    r"(?:所给|当前|已有|现有|可用|这些)(?:的)?(?:证据|原文|片段|材料).{0,18}(?:不足|未提供|未给出|缺少|无法)"
    r"|(?:缺少|无法).{0,12}(?:原文|证据|据此|据这些)|(?:所给证据中|在可用证据中).{0,18}仅有"
    r"|(?:available|provided|retrieved) (?:evidence|passages?|excerpts?).{0,22}(?:insufficient|not|lack)"
    r"|(?:cannot|unable to) (?:determine|confirm|establish|conclude) from",
    re.I,
)


def _attributed_clauses(result):
    """Credit only the source-specific clause accepted by the answer verifier."""
    joint = {}
    for check in result.get("checks", []):
        att = check.get("citation_attribution") or {}
        if att.get("basis") == "joint_entailment" and check.get("source_located"):
            key = (check["statement"].strip(" 。.!！；;"), frozenset(check["citation_indices"]))
            joint[key] = att.get("components") or []
    clauses = []
    for fact in result.get("statements", []):
        if fact.get("kind") != "source_fact" or fact.get("verification") not in {
            "model_entailment",
            "extractive",
            "model",
        }:
            continue
        refs = fact.get("evidence_ids") or []
        text = fact["text"]
        if len(refs) == 1:
            parts = [(refs[0], text)]
        else:
            components = joint.get((text.strip(" 。.!！；;"), frozenset(refs)), [])
            parts = [
                (c["source"], c["part"]) for c in components if c.get("source") in refs and c.get("part")
            ]
        for ref, part in parts:
            if not is_evidence_gap(part) and not _GAP.search(part):
                clauses.append((ref, part))
    return clauses


def coverage_record(question, owners, hits, needs, context, result, catalog, outcomes, registry):
    retrieved = {r["retrieval_key"]: r["sources"][0]["source_id"] for r in hits}
    packed = {r["citation_index"]: r for r in context}
    facts = _attributed_clauses(result)

    _, packed_needs = coverage_selection(plan_question(question), context, len(context), owners or None)
    packed_slots = {(n["source_id"], n["need"]): n for n in packed_needs}

    def entry(sid, need=None):
        keys = {k for k, s in retrieved.items() if not sid or sid == s}
        if need:
            keys.intersection_update(need["evidence_keys"])
        refs = [n for n, r in packed.items() if r["retrieval_key"] in keys]
        if need:
            packed_need = packed_slots.get((sid, need["need"]), {})
            still_direct = packed_need.get("status") == "direct" or need["status"] != "direct"
            refs = [
                n
                for n in refs
                if still_direct and packed[n]["retrieval_key"] in packed_need.get("evidence_keys", [])
            ]
        joined = list(
            dict.fromkeys(
                text
                for ref, text in facts
                if ref in refs
                and (not need or (need["status"] == "direct" and states_facet(text, need["need"])))
            )
        )
        stage = (
            "cited_finding"
            if joined
            else "evidence_only"
            if result.get("mode") in {"local_evidence", "no_evidence"} and refs
            else "generation_omission"
            if refs
            else "context_omission"
            if keys
            else "retrieval_gap"
        )
        return {
            "source_id": sid,
            "evidence_keys": sorted(keys),
            "context_citations": refs,
            "findings": joined,
            "stage": stage,
        }

    task_rows = []
    for outcome in outcomes:
        keys = {registry[e]["retrieval_key"] for e in outcome["evidence_ids"] if e in registry} & set(
            retrieved
        )
        refs = [n for n, row in packed.items() if row["retrieval_key"] in keys]
        task_rows.append(
            {
                "goal": outcome["goal"],
                "deliverable": outcome["deliverable"],
                "evidence_keys": sorted(keys),
                "context_citations": refs,
                "cited_findings": list(dict.fromkeys(text for ref, text in facts if ref in refs)),
            }
        )
    titles = dict(catalog.values())
    return {
        "task_evidence": task_rows,
        "papers": [{**entry(sid), "title": titles.get(sid, "")} for sid in owners],
        "needs": [
            {
                **entry(n["source_id"], n),
                "need": n["need"],
                "label": n["label"],
                "candidate_strength": n["status"],
            }
            for n in needs
        ],
    }
