"""Turn conversational questions into bounded retrieval queries, never into evidence."""
from __future__ import annotations

import json
import re

from .retrieval import ALIASES
from .method_relevance import handling_target
from .dataset_relevance import dataset_identity_question


ACADEMIC_TERMS = {
    **ALIASES, "知识图谱": ("knowledge graph", "knowledge-guided"), "准确率": ("accuracy",), "证据学习": ("evidential deep learning",), "标签噪声": ("label noise", "noisy labels"),
    "消融": ("ablation",), "损失函数": ("loss function",), "数据划分": ("dataset split",),
    "创新": ("contribution",), "谣言检测": ("rumor detection",), "仇恨言论检测": ("hate speech detection",), "情感分析": ("sentiment analysis",),
}
REFERENCE = re.compile(r"它|这(?:些|两|三|种|个|篇)|该(?:模型|文|方法|研究)|前者|后者|相比|继续|\b(?:former|latter|its?|they|their|those|these|compared (?:with|to))\b", re.I)
COMPARISON = re.compile(r"对比|比较|相比|哪些论文|异同|\b(?:compare|comparison|versus|differences?)\b", re.I)


# These labels organise evidence. They never expand the scope of a paper fact.
_RESEARCH_INTENTS = (
    ("research_ideation", r"研究方向|如何创新|创新(?:思路|建议|方向)|未来.{0,6}(?:方向|工作|研究)|还能.{0,6}(?:做|改进)|\b(?:future (?:work|directions?)|research ideas?|suggest (?:a |new )?research)\b"),
    ("experiment_analysis", r"实验(?:结果|指标|设置|分析|条件)|消融|准确率|精确率|召回率|分数|显著性|超参数|数据.{0,2}划分|\b(?:accuracy|precision|recall|f1|ablation|hyperparameters?|train.test split|experiment(?:al)? results?)\b"),
    ("literature_comparison", r"相比|对比|比较|异同|区别|差异|\b(?:compar(?:e|ed|ing|ison)|versus|differ(?:ent|ences?)?)\b"),
    ("paper_analysis", r"这篇|该篇|这项|本文|作者|(?:论文|文章)(?:中|的|用|提出)|\b(?:this (?:paper|study)|the authors?|paper.s (?:core|main))\b"),
    ("concept_explanation", r"什么是|含义|概念|解释|定义|原理|如何(?:应用|用于)|\b(?:what is|explain|define|definition|how does)\b"),
    ("knowledge_inventory", r"数据集|基准库|基准测试|有哪些.{0,3}(?:方法|模型|算法)|哪些论文|\b(?:datasets?|benchmarks?|list (?:the )?(?:papers|models|methods))\b"),
)
_RESEARCH_INTENTS = tuple((name, re.compile(pattern, re.I)) for name, pattern in _RESEARCH_INTENTS)
_RESEARCH_NAMES = frozenset(name for name, _ in _RESEARCH_INTENTS) | {"research_overview"}


def classify_research_intent(question):
    for name, pattern in _RESEARCH_INTENTS:
        if pattern.search(question):
            return name
    return "research_overview"


# Whole-paper requests are navigation commands once their source is bound,
# not topical queries. Keep this deliberately narrow so questions about one
# metric, dataset, or mechanism retain their existing retrieval path.
_PAPER_COMMAND = r"(?:请|帮我|给我|为我|麻烦)?\s*(?:详细|全面|系统|简要)?\s*(?:分析|解读|介绍|总结|概述|讲解|梳理|精读)(?:一下)?"
_PAPER_OBJECT = r"(?:这(?:一)?篇|该(?:篇)?|本|这份|所选|当前)(?:论文|文章|文献|研究)"
_EN_PAPER_COMMAND = r"(?:please\s+)?(?:analy[sz]e|summari[sz]e|explain|review|read|describe|give (?:me )?an overview of)"
_EN_PAPER_OBJECT = r"(?:this|the selected|the current|the)\s+(?:paper|article|study)"


def whole_paper_question(question, *, allow_implicit=False):
    text = question.strip().strip("。！？?!.,，；;：:《》\"' \t")
    if re.fullmatch(_PAPER_COMMAND + r"\s*" + _PAPER_OBJECT, text, re.I):
        return True
    if re.fullmatch(_PAPER_OBJECT + r"(?:主要)?(?:讲了什么|研究了什么|讲的是什么|做了什么|的主要内容是什么)", text, re.I):
        return True
    if re.fullmatch(_EN_PAPER_COMMAND + r"\s+" + _EN_PAPER_OBJECT, text, re.I):
        return True
    return bool(allow_implicit and (re.fullmatch(_PAPER_COMMAND, text, re.I)
                or re.fullmatch(_EN_PAPER_COMMAND, text, re.I)))


def reading_depth(question, intent):
    if whole_paper_question(question):
        return "section"
    if re.search(r"多少|数值|准确率|哪一年|几小时|哪(?:个|种)数据集|作者(?:是谁|是哪些)|发表于|发表年份|样本量|\b(?:how many|how much|who (?:wrote|authored)|what accuracy|what year)\b", question, re.I):
        return "sentence"
    if re.search(r"模块|具体机制|损失函数|编码器|什么是|定义|\b(?:module|encoder|definition)\b", question, re.I):
        return "passage"
    if intent in {"literature_comparison", "research_ideation"} or re.search(
        r"方法|架构|模型(?:框架|结构)|怎么做|如何利用|综述|总结这篇|全面解读|局限|不足|创新|详细|实验分析|主要贡献|"
        r"\b(?:architecture|methods?|survey|overview|limitations?|framework|in detail)\b", question, re.I
    ):
        return "section"
    return "passage"


_PRECISE_FACT = re.compile(
    r"多少|几篇|几条|数值|准确率|是否|是不是|基线|指标|超参数|样本量|平均|哪一年|数据集名称|"
    r"\b(?:how many|how much|how large|how long|what size|size of|average|baseline|baselines|"
    r"hyper-?parameters?|do (?:they|the authors)|does the|is it|are they|which dataset|"
    r"dataset (?:was|is) used|benchmark dataset|evaluation metric|what metric|accuracy)\b|"
    r"how is .{0,48} measured",
    re.I)
_MECHANISM = re.compile(r"how does|how do|如何|怎样", re.I)
_EXPLICIT_COMPARE = re.compile(r"compare|comparison|versus|相比|对比|比较", re.I)
_PER_PAPER_FACT = re.compile(r"各自|每篇|分别|each paper|respective|per paper|sample sizes?", re.I)


def knowledge_route(question, plan=None, *, evidence_scope="hybrid", explicit_strategy=None):
    """Say how a question will use knowledge, without replacing an explicit scope or strategy.

    The class chooses the answer style: only a question recognised as a precise
    fact gets the short answer. Retrieval for every unlocked question is
    `original_plus_wiki` (A6), which keeps raw retrieval's own leading passages.
    """
    intent = (plan or {}).get("research_intent") or classify_research_intent(question)
    depth = (plan or {}).get("reading_depth") or reading_depth(question, intent)
    if _PRECISE_FACT.search(question) or _PER_PAPER_FACT.search(question) or depth == "sentence":
        use, reason = "precise_fact", "precise_fact"
    elif _MECHANISM.search(question) and not _EXPLICIT_COMPARE.search(question):
        use, reason = "knowledge_explanation", "mechanism"
    elif intent in {"literature_comparison", "research_ideation"}:
        use, reason = "research_synthesis", intent
    elif intent in {"concept_explanation", "knowledge_inventory"}:
        use, reason = "knowledge_explanation", intent
    else:
        use, reason = "unclassified", "uncertain"
    if evidence_scope in {"wiki", "raw"}:
        return {"knowledge_use": use, "path": evidence_scope, "reason": "explicit_" + evidence_scope, "locked": True}
    if explicit_strategy not in (None, "", "A2"):
        return {"knowledge_use": use, "path": "explicit", "reason": "explicit_strategy", "locked": True,
                "strategy": explicit_strategy}
    return {"knowledge_use": use, "path": "original_plus_wiki", "reason": reason, "locked": False}


def answer_profile(question, plan):
    intent = plan.get("research_intent")
    if plan.get("reading_depth") == "sentence":
        return "number"
    if intent == "literature_comparison":
        return "compare"
    if re.search(r"局限|不足|limitations?|weakness", question, re.I):
        return "limitations"
    if intent == "research_ideation":
        return "innovation"
    if intent == "knowledge_inventory" or re.search(r"综述|概览|\b(?:survey|overview)\b", question, re.I):
        return "overview"
    return "methods"


def _anchors(text, aliases, *, catalog_only=False):
    # Resolve in the order of mention. A paper title takes precedence over its
    # embedded acronym, so "former/latter" refer to distinct named objects.
    matches = []
    for name, canonical in aliases:
        if not name or len(name) < 2:
            continue
        pattern = re.escape(name)
        if name.isascii():
            pattern = r"(?<![A-Za-z0-9])" + pattern + r"(?![A-Za-z0-9])"
        for match in re.finditer(pattern, text, re.I):
            matches.append((match.start(), match.end(), canonical))
    if not catalog_only:
        for match in re.finditer(r"[A-Za-z][A-Za-z0-9-]+", text):
            word = match.group()
            if word.isupper() or any(c.isupper() for c in word[1:]):
                matches.append((match.start(), match.end(), word))
    names, last_end = [], 0
    for start, end, name in sorted(matches, key=lambda item: (item[0], -item[1])):
        if start >= last_end:
            last_end = end
            if name not in names:
                names.append(name)
    return names[:8]


def _referents(question, previous):
    if len(previous) >= 2:
        if re.search(r"前者|\bformer\b", question, re.I):
            return previous[:1]
        if re.search(r"后者|\blatter\b", question, re.I):
            return previous[-1:]
    return previous


def plan_question(question, *, history=(), titles=(), aliases=(), catalog_titles=(), model=None):
    catalog = [(title, title) for title in catalog_titles if title] + list(aliases)
    current = _anchors(question, catalog)
    previous = []
    if REFERENCE.search(question):
        for turn in history:
            turn_question = turn["question"]
            names = _anchors(turn_question, catalog)
            if REFERENCE.search(turn_question):
                names = list(dict.fromkeys([*_referents(turn_question, previous), *names]))
            if not names:
                # A previous answer can identify a locally known subject. Its
                # wording, numbers and uncatalogued tokens never enter retrieval.
                names = _anchors(turn.get("answer") or "", catalog, catalog_only=True)
            previous = names
        # The caller already passes every selected source as a hard scope.
        # Naming an arbitrary subset in a plural inventory query would narrow it.
        plural_inventory = dataset_identity_question(question) and re.search(r"这些|\b(?:these|those|their)\b", question, re.I)
        previous = _referents(question, previous or ([] if plural_inventory else list(titles)[:4]))
    anchors = list(dict.fromkeys([*current, *previous]))
    subject = "、".join(a for a in anchors if a.casefold() not in question.casefold())
    standalone = (subject + " — " if subject else "") + question
    whole_paper = whole_paper_question(question, allow_implicit=len(titles) == 1)
    # Short commands such as "总结一下" are resolvable when the user has
    # already selected a single paper; bind its title for the answer guard.
    if whole_paper and len(titles) == 1 and titles[0].casefold() not in standalone.casefold():
        standalone = titles[0] + " — " + standalone
    intent = "literature_comparison" if COMPARISON.search(question) else "paper_question"
    zh = [word for word in ACADEMIC_TERMS if word in question]
    en = list(dict.fromkeys(term for word in zh for term in ACADEMIC_TERMS[word]))
    sections = [name for name, pat in (("method", r"方法|机制|损失|method|loss"), ("experiments", r"实验|指标|数据|结果|metric|result|ablation"),
                                       ("limitations", r"局限|不足|限制|limitation")) if re.search(pat, question, re.I)]
    if intent == "literature_comparison" and not sections:
        sections = ["method", "experiments", "limitations"]
    queries = [question, standalone]
    if en:
        queries.append(" ".join([*anchors, *en])[:800])
    if handling_target(standalone):
        # Keep generic method/approach terms out of this additional recall channel.
        queries.append("noise noisy denoising mislabeled")
    strategy = "rules"
    research_intent = classify_research_intent(question)
    research_facets = []
    if intent == "literature_comparison" and model and model.enabled:
        try:
            prompt = json.dumps({"question": standalone, "selected_titles": list(titles)[:20]}, ensure_ascii=False)
            reply = json.loads(model.generate(
                'Rewrite the question as one concise scholarly search query. Preserve named entities. '
                'Return JSON with a string "query", optional "research_intent" from '
                + ", ".join(sorted(_RESEARCH_NAMES)) + ' and optional "facets" (up to four '
                'short research aspects). Do not answer or invent results.',
                prompt, temperature=0, json_mode=True, max_output_tokens=200))
            rewrite = reply.get("query")
            if isinstance(rewrite, str) and 2 <= len(rewrite.strip()) <= 500:
                queries.append(rewrite.strip())
                strategy = "model"
                suggested = reply.get("research_intent")
                if research_intent == "research_overview" and isinstance(suggested, str) and suggested in _RESEARCH_NAMES:
                    research_intent = suggested
                facets = reply.get("facets")
                if isinstance(facets, list):
                    research_facets = [f.strip() for f in facets if isinstance(f, str) and 0 < len(f.strip()) <= 60][:4]
        except (ValueError, TypeError, AttributeError, RuntimeError, OSError):
            strategy = "rules_fallback"
    return {"original_question": question, "standalone_question": standalone, "intent": intent,
            "research_intent": "paper_analysis" if whole_paper else research_intent,
            "reading_depth": "section" if whole_paper else reading_depth(question, research_intent), "research_facets": research_facets,
            "keywords_zh": zh, "keywords_en": en, "entities": anchors,
            "queries": list(dict.fromkeys(queries)), "target_sections": sections, "strategy": strategy}
