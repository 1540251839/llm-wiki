"""Controlled, local retrieval variants; Wiki navigation is never itself answer evidence."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from ..retrieval.ranking import finite_number
from ..verification.claims import is_current_support


EVIDENCE_STRATEGIES = ("A0", "A1", "A2", "A3", "A4", "A5", "A5-no-independent", "A5-no-retry", "A5-untargeted", "A6")
_GUIDED = {"A4", "A5", "A5-no-independent", "A5-no-retry", "A5-untargeted"}
PRESERVATION_MODES = ("extend", "protect_top3", "fuse")


def candidate_budget(settings, strategy, top_k):
    """An explicit number freezes the comparison pool across all strategies."""
    default = 40 if strategy in _GUIDED or strategy == "A3" else 0
    configured = int(finite_number(settings.get("evidence_candidate_budget"), default, 0, 100))
    return max(top_k, configured) if configured else 0


_WORDS = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*|[\u3400-\u9fff]+", re.I)
_STOP = set("a an the it is are was were be been does did do how what which why in on to at from of and or "
            "than for with more many much this these that those their its could would please papers paper "
            "study studies research report reported reports".split())

# Semantic variants stay within the lexical path. Add aliases as a group so a
# Chinese question cannot win several independent votes for one synonym set.
_LEXICON = (
    ("降低权重", "降权", "下调权重", "downweight", "downweights", "downweighted", "downweighting", "down-weight", "reweight", "reweighted"),
    ("错标", "误标", "错误标签", "标注错误", "误标记", "mislabeled", "mislabelled", "noisy labels"),
    ("对比学习", "contrastive learning", "contrastive"), ("标签噪声", "label noise", "noisy labels"),
    ("损失函数", "损失", "loss", "objective"), ("显著性", "significance", "significant"),
    ("局限", "局限性", "限制", "limitation", "limitations"), ("消融", "ablation", "ablations"),
    ("标注者", "标注员", "annotators", "annotator"), ("母语", "native speaker", "native speakers"),
    ("随机划分", "random split", "randomly split"), ("事件划分", "event split", "event-based"),
    ("数据集", "dataset", "datasets", "benchmark"), ("阈值", "threshold", "thresholds"),
    ("公式", "equation", "formula"), ("超参数", "hyperparameter", "hyperparameters"),
    ("准确率", "accuracy"), ("鲁棒性", "robustness"), ("误差", "error"),
    ("权重", "weight", "weights"), ("采样", "sampling", "sampled"), ("样本", "samples", "examples"),
    ("预训练", "pretraining", "pre-trained", "pre-training"),
    ("训练", "training", "train"), ("验证集", "validation", "development set"),
    ("功能测试", "functional tests", "functional test"),
    ("测试", "test", "testing", "tests"), ("划分", "split", "splits", "partition"),
    ("基线", "baseline", "baselines"), ("分类器", "classifier", "classifiers"),
    ("类别", "classes", "categories"),
    ("特征", "features", "feature"), ("融合", "fusion", "fuse", "combine"),
    ("不同模态", "modalities", "modality"), ("实体", "entity", "entities"),
    ("注意力", "attention"), ("语言", "language", "languages"),
    ("标注", "annotation", "annotated", "annotations"), ("一致性", "agreement", "consistency"),
    ("比较", "comparison", "compare"), ("比例", "ratio", "proportion"),
    ("占比", "proportion", "percentage"), ("英语", "english"),
)
_CJK_GENERIC = re.compile(r"这篇论文|这篇文章|这些论文|论文中|论文|是如何|如何|为什么|有哪些|是什么|什么|请问|请说明|是否|本文|使用了|采用了|研究者")
_ROLE_WORDS = re.compile(r"方法|机制|使用|采用|提出|作者|实验|结果|局限|限制|怎样|"
                         r"\b(?:authors?|models?|methods?|mechanisms?|experiments?|results?|limitations?|"
                         r"used?|uses|using|propose[ds]?|employ(?:ed)?|adopt(?:ed)?|work[s]?)\b", re.I)
_BACKGROUND = re.compile(r"\b(?:prior|previous) (?:work|studies)|\bet al\.|related work|future work|"
                         r"previously reported|could potentially|we (?:plan to|may|might|could)|no evidence that|"
                         r"相关工作|以往研究|已有研究|未来工作|计划采用|尚无证据", re.I)


def _has(text, token):
    if token.isascii() and token[:1].isalnum():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])", text, re.I))
    return token.casefold() in text.casefold()


def lexical_groups(question):
    """A list of useful query concepts, each counted once regardless of aliases."""
    text = _CJK_GENERIC.sub(" ", question.casefold())
    groups = []
    for aliases in _LEXICON:
        if any(_has(text, alias) for alias in aliases):
            groups.append(aliases)
            for alias in aliases:
                text = text.replace(alias, " ")
    for word in _WORDS.findall(text):
        if len(word) < 2 or word in _STOP:
            continue
        terms = (word,) if word.isascii() or len(word) <= 3 else tuple(
            dict.fromkeys([word] + [word[i:i + 2] for i in range(len(word) - 1)]))
        if terms not in groups:
            groups.append(terms)
    return groups


def _matching_groups(groups, text):
    return sum(any(_has(text, alias) for alias in aliases) for aliases in groups)


def _entity_names(claim):
    return [str(entity["name"]) for entity in claim.get("entities") or []
            if isinstance(entity, dict) and entity.get("name")]


def claim_score(claim, paper_prior, run, heading, weights):
    """Score the claim's own statement, section and entity mentions; keep a bounded page prior."""
    groups = run.terms
    question = run.content_question
    text = str(claim.get("statement") or "")
    hit_count = _matching_groups(groups, text)
    content = hit_count / len(groups) if groups else 0.0
    section_match = float(any(s.casefold().rstrip("s") in heading.casefold() for s in run.sections))
    names = _entity_names(claim)
    named_entity_match = any(_has(question, name) and _has(text, name) for name in names)
    entity_match = float(named_entity_match)
    requested_use = re.search(r"采用|使用|处理|evaluat|\buse[ds]?\b|\btest(?:ed)?\b", question, re.I)
    other_role = bool(requested_use and _BACKGROUND.search(text))
    desired_roles = {"method": ("method", "method_usage"), "experiments": ("experiment_result", "dataset_usage"),
                     "limitations": ("limitation",)}
    role_match = any(claim.get("claim_type") in desired_roles.get(section, ()) for section in run.sections)
    if role_match and not other_role:
        entity_match = max(0.5, entity_match)
    components = {"content": content, "section": section_match, "entity": entity_match,
                  "paper": finite_number(paper_prior, 0.0)}
    defaults = {"content": 0.55, "section": 0.2, "entity": 0.15, "paper": 0.1}
    weights = weights if isinstance(weights, dict) else {}
    chosen = {k: finite_number(weights.get(k), v) for k, v in defaults.items()}
    if not sum(chosen.values()):
        chosen = defaults
    score = sum(chosen[k] * value for k, value in components.items()) / sum(chosen.values())
    if other_role:
        score *= 0.35
    on_subject = named_entity_match or bool(_matching_groups(run.subject_terms, text))
    return score, {**components, "role_discount": other_role, "body_hits": hit_count,
                   "subject_match": on_subject}


@dataclass
class StrategyRun:
    name: str
    content_question: str
    sections: tuple
    budget: int
    guides: dict = field(default_factory=dict)
    counts: Counter = field(default_factory=Counter)
    candidates_ranked: int = 0
    extra_queries: int = 0

    def __post_init__(self):
        self.terms = lexical_groups(self.content_question)
        self.subject_terms = lexical_groups(_ROLE_WORDS.sub(" ", self.content_question))
        if self.name not in EVIDENCE_STRATEGIES:
            raise ValueError("unknown evidence_strategy: " + str(self.name))

    @property
    def independent_scores(self):
        return self.name in _GUIDED or self.name == "A3"

    @property
    def guided(self):
        return self.name in _GUIDED

    @property
    def covers_needs(self):
        return self.name.startswith("A5")

    def record(self, channel, count):
        self.counts[channel + "_queries"] += 1
        self.counts[channel + "_candidates"] += count

    def snapshot(self):
        return {"stage": "retrieval_strategy", "status": "completed", "strategy": self.name, "candidate_budget": self.budget,
                "candidates_ranked": self.candidates_ranked, "channels": dict(self.counts),
                "guided_sources": list(self.guides), "retry_count": self.extra_queries}


def evidence_span_key(item):
    span = (item.get("sources") or [{}])[0]
    start, end = span.get("char_start"), span.get("char_end")
    return (str(span.get("source_id") or ""), int(span.get("page_number") or 0),
            -1 if start is None else int(start), -1 if end is None else int(end))


def _same_span(left, right):
    if left[0] != right[0] or left[1] != right[1] or left[2] < 0 or right[2] < 0:
        return False
    if left == right:
        return True
    overlap = min(left[3], right[3]) - max(left[2], right[2])
    shortest = min(left[3] - left[2], right[3] - right[2])
    return shortest > 0 and overlap >= 0.8 * shortest


def preserve_original_evidence(base, wiki, top_k, mode, extra=0):
    """Combine raw retrieval's own result with original passages found through the Wiki.

    `base` is already in raw retrieval's order. Every item carries `a6_score`
    from one shared judge. A Wiki-found passage needs a positive score, and it
    replaces a base passage only with a strictly higher one.

    extend        the base result, then up to `extra` Wiki-found passages
    protect_top3  the first three base passages stay; the other seats go by score
    fuse          every seat goes by score
    """
    if mode not in PRESERVATION_MODES:
        raise ValueError("a6_preservation must be extend, protect_top3 or fuse")
    if top_k < 1:
        return []

    def score(item):
        return float(item.get("a6_score") or 0)

    head = list(base[:top_k])
    relevant = [item for item in wiki if score(item) > 0]
    ranked_wiki = [item for _, item in sorted(enumerate(relevant), key=lambda pair: (-score(pair[1]), pair[0]))]
    if mode == "extend":
        return head + ranked_wiki[:max(0, int(extra))]
    locked = head[:3] if mode == "protect_top3" else []
    contenders = [(-score(item), 0, position, item) for position, item in enumerate(head[len(locked):])]
    contenders += [(-score(item), 1, position, item) for position, item in enumerate(ranked_wiki)]
    return (locked + [item for *_, item in sorted(contenders, key=lambda entry: entry[:3])])[:top_k]


def relevance_gate(rows, threshold, keep=3):
    """Drop passages the reranker judged irrelevant to this question, keeping at least `keep`.

    Only an applied rerank score is a relevance judgement. Without one for every
    passage the rows pass unchanged. Kept rows retain their retrieval order.
    """
    value = finite_number(threshold, 0.0, 0.0, 1.0)
    if not value or not rows:
        return rows, None
    scores = [(row.get("ranking_details") or {}).get("rerank") for row in rows]
    if any(isinstance(score, bool) or not isinstance(score, (int, float)) for score in scores):
        return rows, {"stage": "evidence_relevance", "status": "skipped", "reason": "no_rerank_scores",
                      "threshold": value, "kept": len(rows), "dropped": 0}
    chosen = {index for index, score in enumerate(scores) if score >= value}
    for index in range(len(rows)):
        if len(chosen) >= keep:
            break
        chosen.add(index)
    kept = [row for index, row in enumerate(rows) if index in chosen]
    dropped = [round(float(score), 4) for index, score in enumerate(scores) if index not in chosen]
    return kept, {"stage": "evidence_relevance", "status": "completed", "threshold": value,
                  "kept": len(kept), "dropped": len(dropped), "dropped_scores": dropped}


def navigation_queries(wiki_hits, scope, run):
    """Read only canonical names/aliases/source membership from compiled, indexed Wiki hits."""
    candidates = {}
    groups = run.terms
    for hit, page in wiki_hits:
        names = [page.get("title"), page.get("display_title"), *(page.get("aliases") or [])]
        names = list(dict.fromkeys(str(n).strip() for n in names if n and 1 < len(str(n)) <= 120))
        matched = [n for n in names if _has(run.content_question, n)]
        entity_page = page.get("type") in {"method", "dataset", "topic"}
        # A paper title can identify the source. Only matching/actually mentioned
        # entity names can disambiguate its original passages.
        if not entity_page:
            # A selected or explicitly named paper can route a bilingual question
            # even if its Wiki has not extracted the detail being requested.
            source_ids = page.get("sources") or []
            paper_scoped = any(sid in scope for sid in source_ids) if scope is not None else False
            paper_named = any(n and _has(run.content_question, n) for n in names)
            names = []
            for claim in page.get("claims") or []:
                if not is_current_support(claim):
                    continue
                statement = str(claim.get("statement") or "")
                body_match = _matching_groups(groups, statement)
                names.extend(n for n in _entity_names(claim) if _has(run.content_question, n)
                             or (body_match and _has(statement, n) and not _BACKGROUND.search(statement)))
            matched = list(dict.fromkeys(names))
        elif not matched and not _matching_groups(groups, " ".join(names)):
            continue
        if not entity_page and not (matched or ((paper_scoped or paper_named) and page.get("claims"))):
            continue
        hints = list(dict.fromkeys([*matched, *names]))[:5]
        for sid in page.get("sources") or []:
            if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-f]{64}", sid):
                continue
            if scope is not None and sid not in scope:
                continue
            if sid in run.guides:
                continue
            priority = (bool(matched), entity_page, finite_number(hit.get("normalized_retrieval_score"), 0))
            if sid not in candidates or priority > candidates[sid][0]:
                candidates[sid] = (priority, hints)
    for sid, (_, hints) in sorted(candidates.items(), key=lambda p: (p[1][0], p[0]), reverse=True):
        if len(run.guides) >= 4:
            break
        run.guides[sid] = hints
        # SQLite uses a bounded OR query. Reserve space for question terms so
        # a long list of aliases cannot displace the actual scientific question.
        translations = [a for group in groups for a in [t for t in group if t.isascii()][:2]]
        targeted = list(dict.fromkeys([*translations, *hints, *run.sections]))
        yield sid, " ".join(targeted)[:650] or run.content_question[:650]


def rank_navigation_rows(rows, question, sections, names):
    groups = lexical_groups(question)
    def priority(row):
        text = str(row.get("content") or "")
        section = str(row.get("section") or "").casefold()
        return (_matching_groups(groups, text)
                + int(any(_has(text, n) for n in names))
                + int(any(s.rstrip("s") in section for s in sections))
                - int(bool(_BACKGROUND.search(text))))
    return sorted(rows, key=priority, reverse=True)


def calibrate_channel_ranks(rows, rank_constant):
    """Put disjoint evidence types on the same RRF scale before combining them.

    A raw passage's RRF score is normalized against other raw signals. A
    claim's weighted content score measures a fraction of query features.
    Neither absolute value is comparable across the two candidate lists.
    """
    for rank, row in enumerate(rows, 1):
        row["channel_rank"] = rank
        row["within_channel_score"] = row.get("normalized_retrieval_score")
        row["normalized_retrieval_score"] = (rank_constant + 1) / (rank_constant + rank)
