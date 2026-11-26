"""Find original declarations of the datasets a paper actually used."""
from __future__ import annotations

import re
from itertools import zip_longest

from .method_relevance import REFERENCES, RELATED_WORK, _reading_text

_DATASET = re.compile(r"数据集|语料库|评测基准|\b(?:data\s?sets?|benchmarks?|corpora|corpus)\b", re.I)
_ENUMERATE = re.compile(
    r"(?:哪[些个种]|哪几[个种]?|什么|列出|列举)\s*(?:(?:主要|公开|评测|基准|实验|常用|使用的)\s*){0,3}(?:数据集|基准|语料库)|"
    r"(?:数据集|语料库|评测基准)(?:分别|具体|主要|都)?(?:有|是)(?:哪些|哪几|什么)|"
    r"\b(?:what|which|list|name|identify)\s+(?:(?:are|were|the|all|experimental|public|evaluation|training|benchmark|"
    r"test|research)\s+){0,3}(?:data\s?sets?|benchmarks?|corpora|corpus)\b", re.I)
_OTHER_FACET = re.compile(r"最高|最佳|最好|最差|优于|多少|如何划分|怎样划分|\b(?:highest|best|worst|outperform|how many)\b", re.I)
DATASET_RECALL_QUERY = "datasets dataset benchmarks corpora experiments evaluate collect construct use 数据集 评估 实验"
# Match the paper's own actions. A named corpus in a reference, performance
# comparison or figure legend alone does not establish experimental usage.
_DECLARATION = re.compile(
    r"\b(?:we|the authors|(?:this|the) (?:study|paper))\s+(?:(?:also|first|directly|specifically)\s+)?(?:use[ds]?|employ(?:ed)?|adopt(?:ed)?|"
    r"collect(?:ed)?|construct(?:ed)?|creat(?:e|ed)|evaluat(?:e|es|ed)|tests?|tested|trains?|trained|"
    r"(?:conduct(?:ed)?|perform(?:ed)?|ran|run)\s+(?:our\s+|the\s+)?experiments?)\b|"
    r"\b(?:our|the)\s+(?:experiments?|evaluation)\s+(?:(?:is|was|were|are)\s+(?:conducted|performed|run)|"
    r"uses?|employs?)\b|\b(?:the\s+)?(?:datasets?|benchmarks?)\s+used\s+in\s+(?:this|our)\s+"
    r"(?:work|study|paper|experiments?)\b|(?:我们|本文|本研究|本实验)(?:在|使用|选用|采用|收集|构建|选取)", re.I)
_EXCLUDE = re.compile(r"\b(?:do not|did not|not use[ds]?|instead of|rather than|for future|"
                      r"previous(?:ly)? (?:work|studies)|hypothetical)\b|未使用|并未|没有使用|计划在|未来工作", re.I)
_NAME = re.compile(r"(?<![\w-])(?:[A-Z][a-zA-Z0-9_-]*[A-Z0-9][a-zA-Z0-9_-]*|[A-Z][a-z]{2,})(?![\w-])")
_GENERIC_NAMES = set("A An The To We Our This These Both Model Method Results Data Dataset Datasets Table Figure "
                     "Experiments Experiment Evaluation Following Each Finally First For On In Training Test".split())


def dataset_identity_question(question):
    return bool(_DATASET.search(question) and _ENUMERATE.search(question) and not _OTHER_FACET.search(question))


def _words(value):
    # Accommodate common changes of grammatical form in paper titles, e.g.
    # "detecting rumours" and "rumor detection".
    words = re.findall(r"[a-z][a-z0-9-]*", value.casefold().replace("rumour", "rumor"))
    return {re.sub(r"(?:ions?|ing|ed|s)$", "", word) if len(word) > 4 else word for word in words}


def _matches(text, term):
    if not term:
        return False
    if term.isascii():
        return bool(re.search(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", text, re.I | re.ASCII))
    return term.casefold() in text.casefold()


def _stated_topic(question):
    """Extract an explicit research topic when the Wiki has no matching alias."""
    zh = re.search(r"([\u3400-\u9fffA-Za-z0-9 -]{2,100}?)(?:论文|研究|任务|领域)?(?:中|里|上)?"
                   r"(?:(?:常用|通常使用|主要使用|使用|采用|用到|用了|用|包含|涉及|有)(?:了|过|的)?)?"
                   r"(?:哪几[个种]?|哪些|哪个|什么)(?:评测)?(?:数据集|基准)", question)
    if not zh:
        zh = re.search(r"([\u3400-\u9fffA-Za-z0-9 -]{2,100}?)(?:中|领域|研究|任务|论文)?(?:常用|使用|采用|涉及|研究)"
                       r"(?:了|的)?(?:评测)?(?:数据集|基准|语料库)(?:有|是)(?:哪些|什么)", question)
    if not zh:
        zh = re.search(r"(?:用于|针对|关于)([\u3400-\u9fffA-Za-z0-9 -]{2,80}?)的(?:数据集|语料库|评测基准)|"
                       r"(?:哪些|什么)(?:数据集|语料库|评测基准)(?:可)?(?:用于|用在|适用于)([^？?。]{2,80})", question)
    if zh:
        phrase = next(part for part in zh.groups() if part)
        topic = re.sub(r"^(?:请问|请列出|请介绍|列出|列举|请|关于|在|针对|用于)+", "", phrase.strip())
        topic = re.sub(r"(?:这些|这篇|这些研究|这几篇|中|任务中|该|这两篇|所有|当前资料库|当前|相关|上述|各篇|论文|研究|文章)+$", "", topic)
        if len(topic) >= 2:
            return topic
    en = re.search(r"\b(?:datasets?|benchmarks?|corpora)\s+(?:are |were |have been )?(?:used|evaluated|tested)"
                   r"\s+(?:in|for|on)\s+([^?.!]+)", question, re.I)
    if not en:
        en = re.search(r"\b(?:data\s?sets?|benchmarks?|corpora)\s+(?:for|in)\s+([^?.!]+)|"
                       r"\b(?:datasets?|benchmarks?)\s+(?:do|did)\s+(.+?)\s+(?:use|employ)", question, re.I)
    if en:
        phrase = next(part for part in en.groups() if part)
        words = re.sub(r"\b(?:the|these|those|they|authors?|this|paper[s]?|stud(?:y|ies)|task|literature|experiments?|of)\b", " ", phrase, flags=re.I)
        return " ".join(words.split())
    return ""


def dataset_scope(database, question, pages, *, include_originals=False):
    """Topic aliases route to papers. The membership itself is never cited."""
    from .query import ACADEMIC_TERMS
    matched = {}
    for page in pages.values():
        if page.get("type") != "topic":
            continue
        title = str(page.get("title") or "")
        display = re.split(r"[（(]", str(page.get("display_title") or ""), 1)[0].strip()
        for alias in {title, display, *page.get("aliases", [])}:
            if len(alias) > 1 and _matches(question, alias):
                matched.setdefault(alias.casefold(), set()).update(page.get("sources") or [])
    terms = {alias for alias in matched if not any(alias != other and alias in other for other in matched)}
    ids = {sid for term in terms for sid in matched[term]}
    phrases = set(terms)
    for term, equivalents in ACADEMIC_TERMS.items():
        if _DATASET.search(term) or not any(" " in name for name in equivalents):
            continue
        if _matches(question, term) or any(_matches(question, name) for name in equivalents):
            if not terms or any(term.casefold() == alias or any(name.casefold() == alias for name in equivalents) for alias in terms):
                phrases.update(equivalents)
    if not phrases:
        subject = _stated_topic(question)
        if not subject:
            return None
        phrases.add(subject)
    for paper in database.list_papers(page_size=100000)["items"]:
        title = str(paper.get("title") or "")
        if any(_matches(title, term) or (term.isascii() and _words(term) and _words(term) <= _words(title)) for term in phrases):
            ids.add(paper["id"])
    if include_originals:
        # A topical abstract can establish scope even before its Wiki exists. A bibliography
        # or an incidental comparison mentioning the same task cannot establish membership.
        for term in sorted(phrases, key=lambda value: (-len(value), value))[:3]:
            for row in database.search_source_chunks(term, 24):
                if row["source_id"] in ids or row["page_number"] != 1:
                    continue
                sentences = re.split(r"[.!?。！？](?:\s+|$)", " ".join(row["content"].split()))
                if any(_matches(sentence, term) and re.search(
                    r"\bwe (?:propose|present|study|investigate|address|introduce|focus)|"
                    r"this (?:paper|work|study)|本文|本研究|我们提出", sentence, re.I) for sentence in sentences):
                    ids.add(row["source_id"])
    return ids


def _end_of_declaration(text, start):
    depth = 0
    for i in range(start, min(len(text), start + 680)):
        char = text[i]
        if char in "(（[":
            depth += 1
        elif char in ")）]":
            depth = max(0, depth - 1)
        elif depth == 0:
            if char in "。!?！？;；":
                return i + 1
            if char == "." and (i + 1 == len(text) or text[i + 1].isspace()):
                if not re.search(r"(?:\bet al|\bi\.e|\be\.g|\bvs)\.$", text[max(start, i - 9):i + 1], re.I):
                    return i + 1
    return min(len(text), start + 680)


def _declarations(text, hints):
    refs = REFERENCES.search(text)
    if refs:
        text = text[:refs.start()]
    for match in _DECLARATION.finditer(text):
        start, end = match.start(), _end_of_declaration(text, match.start())
        clause = _reading_text(text[start:end])
        body = clause[len(_reading_text(match.group())):]
        lead = re.split(r"[.!?。！？;；]", text[max(0, start - 60):start])[-1]
        if (_EXCLUDE.search(clause) or len(body) < 3 or
                re.search(r"\b(?:if|future work|hypothetically)\b|假设|今后|未来", lead, re.I)):
            continue
        # Exclude parenthetical citations from name detection, while preserving
        # them verbatim in the returned evidence so dataset provenance survives.
        plain = re.sub(r"\([^()]*\)|（[^（）]*）", " ", body)
        dataset = bool(_DATASET.search(clause))
        action = _reading_text(match.group()).casefold()
        evaluation = bool(re.search(r"evaluat|test|train|experiments?", action))
        if not dataset and not (evaluation and re.search(r"\bon\s+(?:the\s+)?[A-Z][\w-]*", body)):
            continue
        # "We employ a model pretrained on X" describes the model's origin.
        if re.search(r"\b(?:model|network|detector|encoder)\b.{0,100}\bpre-?trained\s+on|"
                     r"\b(?:model|method|algorithm)s?\s+(?:as follows|to )", body, re.I):
            continue
        # Once an evaluation target is introduced, names in the earlier model
        # description cannot establish the identity of the evaluation dataset.
        target = re.search(r"\b(?:on|across|against)\s+", plain, re.I)
        if target:
            plain = plain[target.end():]
        plain = re.split(r"\b(?:for|to) (?:the |our )?(?:evaluation|training|experiments?|study|test)\b", plain, flags=re.I)[0]
        names = {hint.casefold() for hint in hints if _matches(plain, hint)}
        candidates = {name.casefold() for name in _NAME.findall(plain) if name not in _GENERIC_NAMES}
        quoted = {name.casefold() for name in re.findall(r"[《“]([^》”]{1,80})[》”]", plain)}
        chinese = re.search(r"([\u3400-\u9fff、]{2,32})(?:数据集|语料库)", plain)
        if chinese:
            identities = re.sub(r"^(?:了|在|来自|名为|公开的|自建的|公开|分别)+", "", chinese[1])
            quoted.update(term for term in re.split("[、和与]", identities)
                          if term and not re.search(r"我们|本文|实验|构建|使用|采用|(?:公开|公共|不同|真实|世界|两个|多个|三个|一种|多种|一个|以下|上述|所有|该|这些|标准|大型|规模|大规模|自建|评测|评估|现有|的)+$", term))
        if not (names or candidates or quoted):
            continue
        list_intro = bool(re.search(r"datasets?\s*[:,]|i\.e\.|datasets?\s+(?:using|including)|数据集[：:]", body, re.I))
        score = (3 * dataset + 3 * list_intro + min(4, len(names)) + min(2, len(candidates)))
        yield score, start, end, names or (candidates | quoted)


def dataset_hits(row, hints):
    span = row["sources"][0]
    section = str(row.get("section") or span.get("section") or "").strip()
    if REFERENCES.match(section) or RELATED_WORK.match(section):
        return []
    quote = span["evidence_text"]
    passages = list(_declarations(quote, hints))
    if not passages:
        return []
    signals = list(dict.fromkeys([*row.get("retrieval_signals", []), "dataset_usage"]))
    if row.get("evidence_type") == "supported_claim":
        statements = list(_declarations(row["content"], hints))
        if not statements:
            return []
        # A trusted Wiki key stays tied to its statement and the actual source.
        statement_names = set().union(*(p[3] for p in statements))
        supported = [p for p in passages if p[3] & statement_names]
        if not supported:
            return []
        score, _, _, names = max(supported, key=lambda p: p[0])
        return [{**row, "dataset_relevance": score, "dataset_names": sorted(names), "retrieval_signals": signals}]
    results = []
    for score, first, last, names in passages:
        start, end = span["char_start"] + first, span["char_start"] + last
        snippet = quote[first:last]
        locator = f"page:{span['page_number']}#chars={start}-{end}"
        exact = {**span, "char_start": start, "char_end": end, "locator": locator, "evidence_text": snippet, "quote": snippet}
        results.append({**row, "retrieval_key": f"raw:{span['source_id']}:{span['page_number']}:{start}:{end}",
                        "content": snippet, "evidence_text": snippet, "excerpt": snippet, "locator": locator,
                        "sources": [exact], "char_start": start, "char_end": end, "matched_child": None,
                        "expansion": {"kind": "answer_passage", "original_chars": len(quote), "expanded_chars": len(snippet)},
                        "retrieval_signals": signals, "dataset_relevance": score, "dataset_names": sorted(names)})
    return results


def best_dataset_declarations(rows):
    """Retain additional original declarations only when they introduce a new name."""
    by_source = {}
    covered = {}
    for row in sorted(rows, key=lambda r: (-r["dataset_relevance"], r["evidence_type"] != "supported_claim")):
        sid = row["sources"][0]["source_id"]
        names = set(row["dataset_names"])
        known = covered.setdefault(sid, set())
        if names - known:
            by_source.setdefault(sid, []).append(row)
            known.update(names)
    return [row for turn in zip_longest(*by_source.values()) for row in turn if row is not None]
