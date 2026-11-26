"""Select question-relevant *located* evidence. Wiki metadata can guide ordering."""
from __future__ import annotations

import re
from collections import Counter

from .dataset_relevance import dataset_identity_question
from .evidence_needs import _facet, requested_needs
from .evidence_selection import _located
from .evidence_strategy import _has, _matching_groups, lexical_groups
from .method_relevance import DOMAINS, REFERENCES, RELATED_WORK, _reading_text, handling_target
from .retrieval import _manifest_pages


# These query-time synonyms only identify candidate subjects; they are never
# given to the answer model as evidence of a particular architecture.
_CONCEPTS = (
    r"图神经网络|图卷积|\b(?:graph (?:neural|convolutional?) networks?|GNNs?|GCNs?)\b",
    r"多模态|跨模态|图文|multi[- ]?modal|cross[- ]modal|(?:images?|visual) and (?:texts?|textual)|(?:texts?|textual) and (?:images?|visual)",
    r"注意力|attention", r"对比学习|contrastive (?:learning|training)",
)
_CONCEPTS = tuple(re.compile(p, re.I) for p in _CONCEPTS)
_ARCHITECTURE = re.compile(
    r"\b(?:neural|convolutional|recurrent|adversarial|attention|transformers?|propagation|"
    r"encoder|fusion|RNN|CNN|GCN|GNN|LSTM|SVM|graph convolution|decision tree|"
    r"logistic regression|random forests?|rule[- ]based|Bayesian|clustering|feature extraction|"
    r"contrastive learning|message passing)\b|架构|神经网络|卷积|循环网络|传播树|注意力|图文融合|分类器|规则匹配|逻辑回归", re.I)
_OPERATION = re.compile(
    r"\b(?:captur|encod|extract|aggregat|represent|fus|combin|model|propagat|learn|detect|"
    r"adopt|classif|transform|comput|introduc|propos|train|process|construct)\w*\b"
    r"|\b(?:using|uses?|used|consists?)\b|建模|表示|提取|聚合|编码|融合|构建|采用|学习|识别|检测|分类", re.I)
_LIMIT = re.compile(r"局限|不足|失效|误判|\b(?:limitation|misclassif|drawback|shortcoming|cannot|struggle|fails? to)\w*", re.I)
_FUTURE = re.compile(r"未来|未来工作|进一步研究|\b(?:future (?:work|research)|remain[s]? (?:open|unexplored)|further (?:work|research))\b", re.I)
_METHOD_QUERY = re.compile(r"方法|路线|机制|架构|如何(?:应用|用于)|\b(?:methods?|approaches|mechanisms?|architecture|how (?:is|are|does))\b", re.I)
_NON_METHOD = re.compile(r"超参数|学习率|划分|调参|显著性|\b(?:hyperparameters?|optimizer|optimiser|learning rate|splitting scheme|p-value)\b", re.I)
_GENERIC = re.compile(r"有哪些|使用了|应用于|如何用于|常用|现有|这些|哪些|有什么|怎么|如何|该领域|研究领域|技术路线|研究现状|研究综述|方法|局限|创新|核心|介绍|发展|"
                      r"\b(?:methods?|approaches?|common|used?|applied|current|overview|review|explain|define|list|main|there|involve|field)\b", re.I)
_LATIN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][a-zA-Z0-9]*(?:[-/][a-zA-Z0-9]+)*(?![a-zA-Z0-9])")
_GENERIC_NAMES = {"f1", "pdf", "how", "what", "does", "in", "which", "do", "why", "can", "compare",
                  "explain", "list", "the", "research", "study", "paper", "are", "and", "is"}
_METRICS = (
    ("准确率|accuracy", r"accuracy|acc\.?|准确率"),
    ("精确率|precision", r"precision|精确率"), ("召回率|recall", r"recall|召回率"),
    (r"f[- ]?1", r"f[- ]?1(?:[- ]score)?"),
)
_VALUE = r"(?<![\w.])(?:0?\.\d+|1\.0+|\d{1,3}(?:\.\d+)?\s*%)"


def _reports_value(question, body):
    """A figure caption, unrelated score or split alone cannot answer a metric lookup."""
    if not re.search(r"多少|几(?:分|点)|数值|得分|达到|为多少|how (?:high|much)|what (?:was|accuracy|precision|recall|f1)|what score", question, re.I):
        return True
    for trigger, metric in _METRICS:
        if re.search(trigger, question, re.I):
            pair = r"(?:" + metric + r")\s*(?:of|was|is|=|:|为|达到|达)?\s*" + _VALUE
            reverse = _VALUE + r"\s*(?:" + metric + r")"
            if not re.search(pair + "|" + reverse, body, re.I):
                return False
    return True


def wiki_navigation(config, database, question, rows, *, source_ids=None, evidence_scope="hybrid"):
    """Use only manifest pages with current index membership for owners in the frozen pool."""
    nav = {"stage": "wiki_navigation", "sources": {}, "page_count": 0}
    if evidence_scope not in {"hybrid", "wiki"}:
        return {**nav, "status": "disabled_for_scope"}
    owners = {s["source_id"] for row in rows for s in row.get("sources", []) if _located(s)}
    if source_ids is not None:
        owners.intersection_update(source_ids)
    if not owners:
        return {**nav, "status": "empty"}
    manifest = _manifest_pages(config)
    domains = [pattern for pattern in DOMAINS if pattern.search(question)]
    for sid in sorted(owners):
        pages = []
        for member in database.list_pages_for_source(sid):
            page = manifest.get(member["path"])
            if not page or sid not in (page.get("sources") or []):
                continue
            kind = page.get("type")
            if kind not in {"topic", "method", "paper", "dataset"} or kind != member["type"]:
                continue
            names = list(dict.fromkeys(n.strip() for n in (
                page.get("title"), page.get("display_title"), *(page.get("aliases") or ()))
                if isinstance(n, str) and 1 < len(n.strip()) <= 180))
            if names:
                pages.append({"kind": kind, "names": names, "on_topic": any(
                    p.search(n) for p in domains for n in names)})
        if pages:
            nav["sources"][sid] = pages
            nav["page_count"] += len(pages)
    nav["status"] = "completed"
    return nav


def _subjects(question):
    domains = [p for p in DOMAINS if p.search(question)]
    concepts = [p for p in _CONCEPTS if p.search(question)]
    names = [n for n in _LATIN.findall(question) if n.casefold() not in _GENERIC_NAMES
             and (any(ch.isupper() for ch in n[1:]) or any(ch.isdigit() for ch in n)
                  or n.casefold() in {"transformer", "bert", "pheme", "twitter", "weibo"})
             and not any(p.fullmatch(n) for p in concepts)]
    # Whole tokens distinguish Twitter15 from Twitter16 and BERT from RoBERTa.
    return domains, concepts, list(dict.fromkeys(names))


def _decide(question, row, body, pages, subjects, needs, terms, method, strict_names):
    domains, concepts, names = subjects
    current_titles = " ".join([str(row.get("title") or "")] + [
        str(s.get("title") or s.get("original_name") or "").replace("-", " ") for s in row["sources"]])
    topic_names = " ".join(n for p in pages if p["kind"] in {"topic", "paper"} for n in p["names"])
    title_body = current_titles + " " + body
    if any(not p.search(title_body + " " + topic_names) for p in domains):
        return "unrelated", "domain"
    if any(not p.search(body) for p in concepts):
        return "unrelated", "concept"
    names_hit = sum(_has(title_body, n) for n in names)
    if names and (not names_hit or (strict_names and names_hit != len(names))):
        return "unrelated", "named_entity"
    if REFERENCES.match(str(row.get("section") or "").strip()):
        return "unrelated", "bibliography"
    signals = row.get("retrieval_signals") or ()
    if dataset_identity_question(question):
        if "dataset_usage" in signals or row.get("dataset_relevance"):
            return "direct", "dataset_usage"
        return "unrelated", "dataset_usage_missing"
    if handling_target(question) and row.get("expansion", {}).get("kind") == "answer_passage":
        return "direct", "noise_handling"
    if not (domains or concepts or names) and terms and not _matching_groups(terms, title_body + " " + topic_names):
        return "unrelated", "subject_absent_from_passage"
    if not _reports_value(question, body):
        return "unrelated", "metric_value_missing"
    if method:
        named_method = any(_has(body, name) for p in pages if p["kind"] == "method" for name in p["names"])
        if (_ARCHITECTURE.search(body) or named_method) and _OPERATION.search(body):
            return "direct", "method"
        if _NON_METHOD.search(body):
            return "unrelated", "implementation_setting"
    # Other facets can independently qualify a passage in a multi-part question.
    for need in needs:
        if need == "method" and _NON_METHOD.search(body):
            continue
        if re.search(_facet(need)[2], body, re.I):
            return "direct", need
    if "limitation" in needs and _LIMIT.search(body):
        return "direct", "limitation"
    if _FUTURE.search(body) and re.search(r"创新|未来|future|research ideas", question, re.I):
        return "background", "future_work"
    if method or needs:
        return "unrelated", "requested_aspect_missing"
    if names or concepts:
        if any(_has(body, n) for n in names) or any(p.search(body) for p in concepts):
            return "background", "subject"
        return "unrelated", "subject_absent_from_passage"
    if any(p.search(body) for p in domains) or _matching_groups(terms, body):
        return "background", "subject"
    return "unrelated", "subject_absent_from_passage"


def refine_evidence(question, rows, *, intent, navigation=None):
    """Filter and order a frozen set without editing or manufacturing any evidence span."""
    subjects = _subjects(question)
    needs = [n["need"] for n in requested_needs(question, None)]
    # In "What are the limitations of existing methods?", method names alone
    # do not answer the question. Preserve both facets when explicitly joined.
    if len(needs) > 1 and "method" in needs and not re.search(r"(?:方法|机制)\s*(?:和|与|、|及)|methods? and", question, re.I):
        needs.remove("method")
    subject_question = _GENERIC.sub(" ", question)
    for need in needs:
        subject_question = re.sub(_facet(need)[1], " ", subject_question, flags=re.I)
    terms = lexical_groups(subject_question)
    method = bool(_METHOD_QUERY.search(question) and not ({"limitation", "result", "conditions", "ablation"} & set(needs)))
    strict_names = intent != "literature_comparison" and not re.search(r"比较|区别|差异|compare|versus", question, re.I)
    sources = (navigation or {}).get("sources") or {}
    decisions, accepted, keys = [], [], set()
    for row in rows:
        key, spans = row.get("retrieval_key"), row.get("sources") or []
        valid = (key and key not in keys and spans and all(_located(s) for s in spans)
                 and (row.get("evidence_type") == "raw_excerpt" or
                      (row.get("evidence_type") == "supported_claim" and row.get("verification_status") == "supported")))
        if not valid:
            decisions.append({"key": key, "role": "unrelated", "aspect": "invalid_or_duplicate"})
            continue
        keys.add(key)
        owners = tuple(dict.fromkeys(s["source_id"] for s in spans))
        pages = [p for sid in owners for p in sources.get(sid, ())]
        body = _reading_text(" ".join(s["evidence_text"] for s in spans))
        role, facet = _decide(question, row, body, pages, subjects, needs, terms, method, strict_names)
        decision = {"key": key, "role": role, "aspect": facet}
        decisions.append(decision)
        if role == "unrelated":
            continue
        # A Wiki method identifies a route only when its name actually occurs in this passage.
        routes = tuple(p["names"][0] for p in pages if p["kind"] == "method" and
                       any(_has(body, name) for name in p["names"]))
        if routes:
            decision["wiki_methods"] = list(routes)
        accepted.append((row, role, facet, owners, routes))

    chosen = []
    previous = set()
    while accepted:
        def priority(i):
            _, role, facet, owners, routes = accepted[i]
            cover = {(sid, route) for sid in owners for route in routes or (facet,)}
            diversify = intent in {"research_overview", "knowledge_inventory", "literature_comparison"}
            return role == "direct", bool(diversify and cover - previous), -i

        row, role, facet, owners, routes = accepted.pop(max(range(len(accepted)), key=priority))
        previous.update((sid, route) for sid in owners for route in routes or (facet,))
        chosen.append(row)
    counts = Counter(d["role"] for d in decisions)
    return chosen, {"stage": "evidence_refinement", "status": "completed", "research_intent": intent,
                    "candidates": len(decisions), "selected": len(chosen), "roles": dict(counts),
                    "decisions": decisions, "extra_model_calls": 0}
