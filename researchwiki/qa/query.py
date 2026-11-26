"""Turn conversational questions into bounded retrieval queries, never into evidence."""
from __future__ import annotations

import json
import re

from .retrieval import ALIASES
from .method_relevance import handling_target
from .dataset_relevance import dataset_identity_question


ACADEMIC_TERMS = {
    **ALIASES, "证据学习": ("evidential deep learning",), "标签噪声": ("label noise", "noisy labels"),
    "消融": ("ablation",), "损失函数": ("loss function",), "数据划分": ("dataset split",),
    "创新": ("contribution",), "谣言检测": ("rumor detection",), "仇恨言论检测": ("hate speech detection",), "情感分析": ("sentiment analysis",),
}
REFERENCE = re.compile(r"它|这(?:些|两|三|种|个|篇)|该(?:模型|文|方法|研究)|前者|后者|相比|继续|\b(?:former|latter|its?|they|their|those|these|compared (?:with|to))\b", re.I)
COMPARISON = re.compile(r"对比|比较|相比|哪些论文|异同|\b(?:compare|comparison|versus|differences?)\b", re.I)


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
    if intent == "literature_comparison" and model and model.enabled:
        try:
            prompt = json.dumps({"question": standalone, "selected_titles": list(titles)[:20]}, ensure_ascii=False)
            reply = json.loads(model.generate(
                'Rewrite the question as one concise scholarly search query. Preserve named entities. '
                'Return JSON with one string field "query". Do not answer or invent results.',
                prompt, temperature=0, json_mode=True, max_output_tokens=200))
            rewrite = reply.get("query")
            if isinstance(rewrite, str) and 2 <= len(rewrite.strip()) <= 500:
                queries.append(rewrite.strip())
                strategy = "model"
        except (ValueError, TypeError, AttributeError, RuntimeError, OSError):
            strategy = "rules_fallback"
    return {"original_question": question, "standalone_question": standalone, "intent": intent,
            "keywords_zh": zh, "keywords_en": en, "entities": anchors,
            "queries": list(dict.fromkeys(queries)), "target_sections": sections, "strategy": strategy}
