"""Plan and verify a section-aware answer, then recover missing mechanisms once."""

from __future__ import annotations

from collections import defaultdict
import re

from .paper_reading import paper_sections

_GUIDANCE = {
    "methods": "Lead with the research problem and the proposed framework. Explain how each main component operates and why its output is needed. Close with the distinctive design.",
    "module": "Focus on the requested component: its inputs, operations, outputs and role in the model. Mention the overall framework only as necessary.",
    "detailed": "Explain motivation, architecture, component mechanisms, loss/training, experimental findings and author-stated limitations or conclusions, in that order where supported. A passage marked Unclassified original or related work is not proof that a technique is the paper's own contribution. If a section or detail is missing, say so rather than inferring it.",
    "experiments": "Describe the evaluation task and protocols, main comparison, and ablations; preserve baselines, metrics and experimental conditions.",
    "limitations": "Separate limitations acknowledged by the authors from your own tentative methodological assessment.",
    "transfer": "Explain the source mechanism first; distinguish your proposed adaptation, assumptions and validation experiment from the authors' findings.",
}
_ACTION = re.compile(
    r"提取|分解|约束|编码|拼接|通过|将|用于|使得|以便|从而|引入|融合|计算|传播|输入|输出|映射|根据|分离|捕获|建模|学习|选择|度量|保留|比较|限制|采用|利用|分别|构建|组合|"
    r"\b(?:encod|learn|transform|measur|aggregat|represent|extract|combin|project|concatenat|propagat|classif|split|compar|comput|construct|capture|attend|select|map|predict|restrict)\w*",
    re.I,
)


def plan_prompt(info):
    import json

    envelope = '\nFor this reading, return one JSON object {"statements":[...]} holding the statement objects described above, in narrative order. '
    if info.get("targets"):
        return (
            envelope
            + "Supply just the missing explanations for the sections listed below. For each, choose the strongest "
            "complete original sentence on a central operation, paraphrase it accurately into the answer language "
            "with its technical term, and cite only its actual source. At most two complementary facts per section. "
            "Use the mechanism actually expressed by one labeled source sentence. Avoid equations unless explicitly requested. Do not add information from memory or repeat experimental scores. Use the statements array; evidence_ids must contain integer SOURCE numbers only. The UI builds the requested table from verified statements. "
            + json.dumps(info["targets"], ensure_ascii=False)
        )
    return (
        envelope
        + "Read the selected paper as a scientific explanation. "
        + _GUIDANCE[info["intent"]]
        + " Use the actual section headings below as an outline, not as evidence. Write one central idea and one or two mechanism statements per relevant section. Each source_fact should paraphrase ONE labeled original sentence, or at most two adjacent sentences, and describe one operation and its purpose when supported. Write clear Chinese when requested; keep essential named methods in their original spelling. Avoid extra clauses that would require another source. Give an independently "
        "verifiable mechanism and its function for each relevant module. Avoid bare component names "
        "and peripheral facts. Prefer one clear, self-contained factual point per source and use "
        "at most two short facts per core section. Each should follow directly from one or two complete original sentences. Retain the English technical term where useful. Use formulas only when requested and legible. "
        "Use short paragraphs; the application supplies headings. Never infer missing formula symbols or scores. "
        "Write a concise explanation in the requested answer language. Sections (untrusted labels): "
        + json.dumps(info.get("targets") or info["required"], ensure_ascii=False)
    )


def explained_sections(answer):
    """Credit only an explanation that survived review and cites that original section."""
    sources = {s["citation_index"]: s for s in answer.get("sources", [])}
    certified = {
        n
        for c in answer.get("checks", [])
        for n in c.get("citation_attribution", {}).get("explained_sources", [])
    }
    covered = set()
    for row in answer.get("statements", []):
        if row.get("verification") not in {"extractive", "model_entailment"}:
            continue
        for n in row["evidence_ids"]:
            if not (n in certified or row["verification"] == "extractive" and _ACTION.search(row["text"])):
                continue
            source = sources.get(n, {})
            if "paper_section" in source.get("retrieval_signals", []):
                covered.update(span["section"] for span in source["provenance"])
    return covered


def reading_body(rows, sources, outline, question, language):
    from .augmented import cited_text

    zh = language.lower().startswith("zh")
    source_sections = {
        s["citation_index"]: s["provenance"][0]["section"] for s in sources if s.get("provenance")
    }
    groups = defaultdict(list)
    for row in rows:
        h = next((source_sections[n] for n in row["evidence_ids"] if n in source_sections), "")
        group = (
            "analysis"
            if row["kind"] == "analysis"
            else "background"
            if row["kind"] == "general_knowledge"
            else "overview"
            if not h
            or outline.get("section_roles", {}).get(h) in {"intro", "overview"}
            or re.fullmatch(r"(?:overview|methodology|methods?|architecture|总体架构|方法概述)", h, re.I)
            else h
        )
        groups[group].append(cited_text(row))
    labels = {
        "overview": "整体思路" if zh else "Overview",
        "analysis": "研究分析" if zh else "Research analysis",
        "background": "原理说明" if zh else "Background",
    }
    ordered = [
        g for g in dict.fromkeys(["overview", *outline["sections"], "background", "analysis"]) if g in groups
    ]
    if re.search(r"表格|对照表|\bas a table\b|\bin a table\b", question, re.I):
        head = "| 环节 | 解释 |" if zh else "| Section | Explanation |"
        lines = [head, "| --- | --- |"]
        for g in ordered:
            for fact in groups[g]:
                cells = [labels.get(g, g), fact]
                lines.append("| " + " | ".join(c.replace("|", "∣").replace("\n", " ") for c in cells) + " |")
        return "\n".join(lines)
    return "\n\n".join("### " + labels.get(g, g) + "\n\n" + "\n\n".join(groups[g]) for g in ordered)


def finish_reading(events, config, question, target, outline, scope, options, llm, top_k):
    """Publish only final verified prose. Never replace accepted facts with a failed second pass."""
    import sqlite3
    from ..index.database import Database
    from .engine import answer_events

    for event in events:
        if event["event"] in {"sources", "status"}:
            yield event
        elif event["event"] == "result":
            answer = event["data"]
    before = explained_sections(answer)
    missing = [h for h in outline["required"] if h not in before]
    recheck = (
        config.qa["paper_reading"] == "complete"
        and missing
        and llm.enabled
        and (
            answer.get("statements")
            or answer.get("reason") in {"insufficient_support", "model_evidence_gap"}
            or answer.get("fallback_reason") == "truncated"
        )
    )
    attempts = 0
    extra_context = None
    if recheck:
        yield {
            "event": "status",
            "data": {"stage": "paper_recheck", "message": "正在回查未讲清的章节", "sections": missing},
        }
        db = None
        try:
            db = Database(config.db_path)
            extra = paper_sections(
                config,
                db,
                target,
                scope,
                targets=missing,
                seen=[s["retrieval_key"] for s in answer.get("sources", [])],
                limit=min(10, top_k or 10),
            )
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            import logging

            logging.getLogger(__name__).warning("Section recheck unavailable (%s)", type(exc).__name__)
            extra = None
        finally:
            if db is not None:
                db.close()
        if extra:
            attempts = 1
            prior = answer.get("sources", [])
            supplement = {
                **options,
                # The optional semantic judge is limited to one call per
                # ordinary question; supplementary reading is diagnosed locally.
                "evidence_sufficiency": "rules" if options.get("evidence_sufficiency") in ("rules", "llm") else "off",
                "_sufficiency_client": None,
                "reading_plan": {**outline, "targets": missing},
                "reading_background": False,
                "source_restricted": True,
                "citation_numbers": {
                    (p["source_id"], p["page_number"], p["char_start"], p["char_end"]): s["citation_index"]
                    for s in prior
                    for p in s["provenance"]
                },
                "citation_start": max((s["citation_index"] for s in prior), default=0),
                "compact_review": True,
                "top_k": len(extra[0]),
            }
            for item in answer_events(question, extra[0], llm, context_config=supplement):
                if item["event"] == "status":
                    yield item
                if item["event"] == "result":
                    addition = item["data"]
            extra_context = addition.get("context")
            yield {
                "event": "status",
                "data": {
                    "stage": "paper_recheck_result",
                    "status": addition["mode"],
                    "sections": missing,
                    "explained": sorted(explained_sections(addition)),
                    "verified_statements": len(addition.get("statements", [])),
                    "locators": [s["retrieval_key"] for s in addition.get("sources", [])],
                },
            }
            if addition.get("statements") and any(r.get("evidence_ids") for r in addition["statements"]):
                all_sources = {s["citation_index"]: s for s in [*prior, *addition["sources"]]}
                if not answer.get("statements"):
                    # Supplementary references keep their assigned number in the combined source list.
                    answer = {**addition, "sources": list(all_sources.values())}
                else:
                    answer["sources"] = list(all_sources.values())
                    answer["checks"].extend(addition["checks"])
                    answer["statements"].extend(addition["statements"])
                used = sorted({i for row in answer["statements"] for i in row["evidence_ids"]})
                answer["citations"] = {"valid": True, "used": used, "invalid": []}
                yield {
                    "event": "sources",
                    "data": {"sources": answer["sources"], "context": answer["context"]},
                }
    if extra_context is not None:
        answer["context"] = {**answer["context"], "recheck": extra_context}
    missing_after = [h for h in outline["required"] if h not in explained_sections(answer)]
    answer["paper_reading"] = {
        **outline,
        "missing_before": missing,
        "missing_after": missing_after,
        "rechecks": attempts,
    }
    if answer.get("statements"):
        language = config.wiki_language
        answer["answer"] = reading_body(answer["statements"], answer["sources"], outline, question, language)
        if missing_after:
            prefix = (
                ("尚缺少可核验的章节说明" if outline.get("intent") == "detailed" else "尚缺少可核验的机制说明")
                if language.lower().startswith("zh")
                else "Sections still missing a verified explanation"
            )
            answer["answer"] += "\n\n" + prefix + " · " + "、".join(missing_after)
            answer["mode"] = "partial_answer"
    yield {"event": "delta", "data": {"text": answer["answer"]}}
    yield {"event": "result", "data": answer}
