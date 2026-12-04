"""Answer policy for academic explanation, separately from retrieval scope."""
from __future__ import annotations

import re

from .verification import CITATION, normalize_answer_citations


# This gate is deliberately separate from the model's own statement labels.
# A reference to a paper or a measured result always goes through source checks.
_PAPER_FACT = re.compile(
    r"《[^》]+》|这[篇项]|该[文项]|本(?:文|论文|研究)|论文(?:中|表明|指出|提出|采用|使用|认为|发现)|"
    r"(?:研究|实证|结果|实验|消融)(?:表明|发现|显示|证实|证明)|作者(?:提出|发现|使用|指出|认为)|"
    r"(?:得分|达到|提升了|提高了|准确率为|结果为)|(?:19|20)\d{2}\s*年|"
    r"\b(?:the (?:authors|paper|study)|our (?:paper|experiments?)|et al\.?|"
    r"(?:experiments?|results?|authors?) (?:show|demonstrate|report|find)|achiev(?:ed|es)|outperformed)\b|"
    r"(?<![\w.])\d+(?:\.\d+)?\s*[%％]|\b(?:doi:|arxiv:)\s*\d",
    re.I,
)
_SOURCE_REQUEST = re.compile(
    r"(?:仅|只|限于|严格)(?:能|可|用|从|依据|根据|参考|使用|基于|以|讨论|结合|看|阅读|依照|限于){1,3}"
    r".{0,18}(?:论文|文献|资料|原文|证据|文章|库)|(?:根据|依据|按照|结合|阅读|参照|基于).{0,8}"
    r"(?:这篇|这两篇|这些论文|所选论文|该论文|当前资料库|本地(?:知识|论文|资料)库)|"
    r"(?:仅限|只限|限定).{0,14}(?:资料|论文|文献)|(?:只|仅)(?:谈|讲|说|分析).{0,8}(?:论文|原文)|"
    r"\b(?:only|solely|strictly) (?:from|using|based|on|according|use|rely)|\baccording to (?:the|this|these) (?:paper|study|article)",
    re.I,
)
_SPECIFIC_QUESTION = re.compile(
    r"这篇|这两篇|这些论文|该(?:论文|文|研究)|论文(?:中|里|的)|作者|实验(?:结果|数值|设置)|"
    r"表\s*\d|(?:准确率|召回率|精确率|样本量|得分|规模).{0,12}(?:多少|是多少|结果)|"
    r"(?:使用了|用了|采用了).{0,12}(?:方法|模型|数据集)|数据(?:划分|集规模)|"
    r"\b(?:reported|this paper|the authors?|what was (?:the )?(?:accuracy|macro.f1|precision|recall|sample size))\b",
    re.I,
)
_ADVICE = re.compile(r"建议|可以尝试|可尝试|可设计|值得(?:探索|验证)|一种假设|一个假设|"
                     r"\b(?:we suggest|one could|hypothes(?:is|ize)|future work could)\b", re.I)


def paper_only(question, config):
    return bool(config.get("source_restricted") or _SOURCE_REQUEST.search(question))


def permits_background(question, config):
    if (config.get("answer_policy") != "augmented" or config.get("allow_general_knowledge") is False
            or config.get("qa_variant") == "B0" or paper_only(question, config)
            or _SPECIFIC_QUESTION.search(question) or requires_source(question)):
        return False
    if config.get("research_intent") in {"paper_analysis", "experiment_analysis", "literature_comparison"}:
        return False
    # A general academic inventory may discuss familiar resources. Attribution to a
    # named paper/implementation must be sourced even without an explicit paper title.
    return not re.search(r"(?:[A-Za-z0-9]+[-_][A-Za-z0-9-]+|[A-Z][a-z]+[A-Z][A-Za-z0-9]*)"
                         r".{0,22}(?:使用|采用|引入|设计|包含|构成|提出|如何训练)", question)


def requires_source(text):
    attributed_method = re.search(r"(?<![A-Za-z])(?:[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+|"
                                  r"[A-Z][a-z]+[A-Z][A-Za-z0-9]*).{0,28}"
                                  r"(?:包含|使用|采用|提出|设计|引入|构建|取得|受益于|consists of|introduces|uses)", text)
    return bool(attributed_method or _PAPER_FACT.search(text) or _MEASURED.search(text) or CITATION.search(normalize_answer_citations(text)))


def model_paragraphs(model, system, user):
    """Stream only completed paragraph boundaries; keep unfinished provider output private."""
    stream = getattr(model, "stream_generate", None)
    chunks = stream(system, user, temperature=0.2) if callable(stream) else [model.generate(system, user, temperature=0.2)]
    pending = ""
    for chunk in chunks:
        pending += chunk
        parts = re.split(r"\r?\n[ \t]*\r?\n", pending)
        pending = parts.pop()
        yield from (part.strip() for part in parts if part.strip())
    if pending.strip():
        yield pending.strip()


def general_events(question, llm, system, stats, config):
    from .engine import FALLBACK_MESSAGES, _empty_result
    from ..llm.client import StructuredOutputError
    yield {"event": "status", "data": {"stage": "generation", "message": "正在用通用学术知识回答"}}
    statements, paragraphs = [], []
    try:
        for part in model_paragraphs(llm, system, question):
            if requires_source(part):
                continue
            is_analysis = config.get("research_intent") == "research_ideation" or _ADVICE.search(part)
            kind = "analysis" if is_analysis else "general_knowledge"
            statements.append({"text": part, "kind": kind, "evidence_ids": [], "verification": "model_only"})
            text = ("\n\n" if paragraphs else "") + part
            paragraphs.append(text)
            yield {"event": "delta", "data": {"text": text}}
    except Exception as exc:
        reason = exc.reason if isinstance(exc, StructuredOutputError) and exc.reason in FALLBACK_MESSAGES else "generation_failed"
        yield {"event": "reset", "data": {"reason": reason, "message": FALLBACK_MESSAGES[reason]}}
        result = _empty_result(FALLBACK_MESSAGES[reason], "no_evidence", reason, stats)
        result.update(fallback_reason=reason, fallback_message=FALLBACK_MESSAGES[reason], statements=[])
    else:
        if statements:
            result = _empty_result("".join(paragraphs), "model_knowledge", "no_local_evidence", stats)
            result.update(statements=statements, provider=llm.provider, model=llm.model)
        else:
            result = _empty_result("本轮没有可核实的论文依据。", "no_evidence", "insufficient_evidence", stats)
            result["statements"] = []
    yield {"event": "result", "data": result}


_MEASURED = re.compile(
    r"(?:在.{1,38}(?:数据集|基准|语料库|测试集|上训练|上评估)|在.{0,22}(?:上达到|上取得)|"
    r"(?:采用|使用|构建|评估|训练).{0,32}(?:数据集|语料库)|相较.{0,45}(?:更优|提升)|"
    r"(?:据|根据).{0,16}(?:报告|研究|文献)|优于|显著(?:提升|提高)|"
    r"\b(?:trained|evaluated|tested) on|\b(?:reports?|obtained|introduced by|proposed by|outperforms?)\b|"
    r"(?:准确率|精确率|召回率|得分|accuracy|macro.f1).{0,6}\d+[.，,]\d+|"
    r"\b(?:19|20)\d{2}\b.{0,18}(?:提出|发表|developed)|\b[A-Z][\w.-]+ (?:et al|and colleagues))", re.I,
)
_DEPENDENT = re.compile(r"^(?:由此|因此|这(?:表明|说明|意味着)|所以|综上|相较之下|相比之下|"
                        r"this (?:means|implies|suggests)|therefore|consequently|hence|两者均|前者比后者)", re.I)
_KINDS = {"source_fact", "general_knowledge", "analysis"}


def read_statements(draft, *, numeric_strings=False):
    """Decode NDJSON and its common single-document JSON equivalents. Fail closed on partial JSON."""
    import json
    text = re.sub(r"^\s*```(?:jsonl?|ndjson)?\s*|\s*```\s*$", "", draft.strip(), flags=re.I)
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("statements", [data])
    except ValueError:
        data = [json.loads(line) for line in text.splitlines() if line.strip()]
    if not isinstance(data, list) or not 1 <= len(data) <= 48:
        raise ValueError("invalid statement count")
    rows = []
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict) or item.get("kind") not in _KINDS:
            raise ValueError("invalid statement kind")
        text = item.get("text")
        ids = item.get("evidence_ids")
        if numeric_strings and isinstance(ids, list):
            # A JSON string containing the canonical decimal SOURCE number denotes the same object.
            # Do not interpret ranges, sentence IDs or free-form citation text.
            ids = [int(n) if isinstance(n, str) and re.fullmatch(r"[1-9][0-9]{0,5}", n) else n for n in ids]
        depends = item.get("depends_on", [])
        if (not isinstance(text, str) or not text.strip() or not isinstance(ids, list)
                or not all(type(n) is int and n > 0 for n in ids)
                or not isinstance(depends, list) or not all(type(n) is int and 0 < n < index for n in depends)):
            raise ValueError("invalid statement")
        text = normalize_answer_citations(text.strip())
        inline_ids = [int(n) for n in CITATION.findall(text)]
        rows.append({"text": CITATION.sub("", text).strip(), "kind": item["kind"],
                     "evidence_ids": list(dict.fromkeys([*ids, *inline_ids])), "depends_on": depends})
    return rows


def cited_text(row):
    text = row["text"]
    markers = "".join(f"[{n}]" for n in row["evidence_ids"])
    if not markers:
        return text
    body = text.rstrip(".。！？!?")
    return f"{body} {markers}{text[len(body):]}"


def checked_rows(row, sources):
    from .verification import statement_sentences, verify_answer
    # A statement object's evidence ids cover every sentence in it, not only the last one.
    markers = "".join(f"[{n}]" for n in row["evidence_ids"])
    text = " ".join(sentence.rstrip("。.!！？?；; ") + " " + markers + "。"
                    for sentence in statement_sentences(row["text"])) if markers else cited_text(row)
    checks = verify_answer(text, sources)
    return checks if checks and all(c["status"] in {"partial", "supported"}
                                    and c["source_located"] for c in checks) else []


def organize_answer(question, rows, included, sources, stats, config, llm):
    """Keep checked source claims separate from ungrounded explanations and research proposals."""
    from .citation_repair import review_source_statements
    from .engine import _empty_result
    independent_explanation = re.compile(
        r"^(?:从原理上|一般(?:而言|来说)|通常|作为(?:一种)?(?:假设|建议)|建议|可以考虑|可尝试|一种假设|in general|typically|one could|we suggest)", re.I)
    paper_reference = re.compile(r"该(?:模型|方法|网络|模块)|本文|在该研究中|作者|the proposed|their (?:model|method)", re.I)
    reading_background = config.get("reading_background") and config.get("allow_general_knowledge") is not False
    regular_facts_only = not permits_background(question, config) and not reading_background
    originals = {s["citation_index"]: s for s in sources}
    accepted, pending = {}, []
    for i, row in enumerate(rows, 1):
        text, refs = row["text"], row["evidence_ids"]
        is_fact = (regular_facts_only or refs or row["kind"] == "source_fact"
                   or requires_source(text)
                   or (reading_background and (not independent_explanation.search(text) or paper_reference.search(text))))
        if not is_fact:
            accepted[i] = ({**row, "verification": "model_only"}, [])
            continue
        row = {**row, "kind": "source_fact"}
        checks = checked_rows(row, sources)
        if len(row["evidence_ids"]) == 1 and checks and all(c["semantic_check"] == "extractive" for c in checks):
            accepted[i] = ({**row, "verification": "extractive"}, checks)
            continue
        pending.append((i, {**row, "repairable": not checks}))
    relink = config.get("qa_variant", "B3") in {"B3", "B4", "B5"} and config.get("citation_repair_attempts", 1) != 0
    repairs = []
    audit = {}
    if pending:
        yield {"event": "status", "data": {"stage": "citation_review", "message": "正在逐项核对论文陈述与原文"}}
        try:
            reviewed = review_source_statements(llm, question, included, [row for _, row in pending], stats,
                                                relink=relink, audit=audit, reading=bool(config.get("reading_plan")), compact=bool(config.get("reading_plan") or config.get("reading_profile") or config.get("compact_review")))
        except (ValueError, TypeError, RuntimeError, OSError, AttributeError):
            reviewed = {}
        for j, (i, row) in enumerate(pending, 1):
            patch = reviewed.get(j)
            if not patch:
                continue
            adjusted = {**row, "text": patch["text"], "evidence_ids": patch["evidence_ids"]}
            checks = checked_rows(adjusted, sources)
            if not checks or not set(adjusted["evidence_ids"]) <= originals.keys():
                continue
            for check in checks:
                check["semantic_check"] = "model"
                check["citation_attribution"] = patch["attribution"]
            accepted[i] = ({**adjusted, "verification": "model_entailment"}, checks)
            if adjusted["evidence_ids"] != row["evidence_ids"] or adjusted["text"] != row["text"]:
                repairs.append(i)
    if len(accepted) != len(rows) and not relink and config.get("qa_variant") == "B2":
        accepted.clear()
    ordered, all_checks, paragraphs, prev_kind = [], [], [], None
    zh = str(config.get("wiki_language") or "zh-CN").lower().startswith("zh")
    seen_ids = set()
    intact_premises = set()
    for i, original in enumerate(rows, 1):
        if i not in accepted:
            continue
        row, checks = accepted[i]
        deps = original["depends_on"]
        if not set(deps) <= intact_premises or (i > 1 and _DEPENDENT.search(row["text"]) and not set(range(1, i)) <= intact_premises):
            continue
        seen_ids.add(i)
        if row["text"] == original["text"]:
            intact_premises.add(i)
        row = {k: row[k] for k in ("text", "kind", "evidence_ids", "verification")}
        kind = row["kind"]
        if kind != prev_kind:
            if kind == "analysis":
                paragraphs.append("**研究分析与建议**" if zh else "**Research analysis and suggestions**")
            elif kind == "general_knowledge" and (seen_ids != {i} or any(r[0]["kind"] == "source_fact" for r in accepted.values())):
                paragraphs.append("**一般知识**" if zh else "**General background**")
            elif kind == "source_fact" and prev_kind is not None:
                paragraphs.append("**论文依据**" if zh else "**Paper evidence**")
        paragraphs.append(cited_text(row))
        ordered.append(row)
        all_checks.extend(checks)
        prev_kind = kind
    revision = None
    if config.get("research_revision") and config.get("evidence_needs"):
        from .research_revision import repair_missing_facets

        extra_rows, extra_checks, revision = repair_missing_facets(
            question, ordered, all_checks, included, sources, stats, config, llm
        )
        if extra_rows:
            if paragraphs:
                paragraphs.append("**补充原文支持的研究要点**" if zh else "**Additional supported findings**")
            paragraphs.extend(cited_text(row) for row in extra_rows)
            ordered.extend(extra_rows)
            all_checks.extend(extra_checks)
    omitted = sorted(set(range(1, len(rows) + 1)) - seen_ids)
    if not ordered:
        answer = "本轮资料未能支持对这个问题的具体结论。" if zh else "The available sources do not support a specific conclusion."
        result = _empty_result(answer, "no_evidence", "insufficient_support", stats)
    else:
        used = sorted({n for row in ordered for n in row["evidence_ids"]})
        if omitted:
            paragraphs.append("部分具体陈述缺少充分的原文依据，暂无法确认。" if zh else
                              "Some specific claims could not be confirmed from the available evidence.")
        mode = "partial_answer" if omitted else "augmented_answer" if used else "model_knowledge"
        result = {"answer": "\n\n".join(paragraphs), "mode": mode, "reason": None if used else "no_relevant_evidence",
                  "context": stats, "claims": [], "fallback_reason": None,
                  "citations": {"valid": True, "used": used, "invalid": []}}
    result.update(statements=ordered, checks=all_checks, sources=sources, provider=llm.provider, model=llm.model)
    if audit:
        result["citation_review"] = audit
    if revision is not None:
        result["research_revision"] = revision
    if config.get("evidence_needs"):
        result["evidence_needs"] = config["evidence_needs"]
    if repairs or omitted:
        result["citation_repair"] = {"attempts": audit.get("calls", 0) if relink else 0, "status": "partial" if omitted else "accepted",
                                     "repaired_statement_ids": repairs, "omitted_statement_ids": omitted}
    for paragraph in result["answer"].splitlines(keepends=True):
        yield {"event": "delta", "data": {"text": paragraph}}
    yield {"event": "result", "data": result}
