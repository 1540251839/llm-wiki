"""Read a single identified paper by section. Wiki text supplies search cues only."""

from __future__ import annotations

from collections import defaultdict
from itertools import zip_longest
import re
import unicodedata

from .retrieval import _manifest_pages, _original_candidates, named_paper_scope, verified_document
from .query import whole_paper_question

_READ = (
    ("transfer", r"借鉴|迁移|应用到|adapt .* to|transfer to"),
    ("limitations", r"不足|局限|缺陷|limitations?|weakness"),
    (
        "detailed",
        r"详细(?:解读|讲解|介绍|解释)|精读|全面解读|研究什么.{0,12}怎么做|walk.{0,8}through|in detail",
    ),
    (
        "experiments",
        r"效果怎么样|实验(?:分析|结果|效果)|消融|实验表现|how (?:well|effective)|experimental results|ablation",
    ),
    (
        "module",
        r"(?:模块|机制|损失|注意力|编码器|module|mechanism|loss|encoder).{0,16}(?:怎么|如何|原理|作用|work)|(?:如何|怎么).{0,12}(?:计算|建模)|how does .+ work",
    ),
    (
        "methods",
        r"方法|架构|框架|原理|创新|主要贡献|核心思想|设计思路|模型.{0,4}(?:怎么|如何)工作|怎么做|what model|method|architecture|framework|novelt|contribution|how (?:does|did|do)",
    ),
)
_ROLE = {
    "overview": r"abstract|摘要",
    "intro": r"introduction|引言|绪论",
    "other": r"(?:related work|background|preliminaries|参考背景|相关工作)",
    "methods": r"(?:the |our |proposed )?(?:methods?|methodology|approach|framework|architecture|model)|.{2,62} (?:detection model|architecture|framework)|研究方法|方法(?:设计)?|模型(?:架构|设计)?",
    "experiments": r"(?:experimental? (?:setup|evaluation|results)|experiments?(?: and results)?|evaluation|results(?: and discussion)?|实验(?:设置|结果|分析)?|评估)",
    "limitations": r"limitations?|局限性?|不足",
    "conclusion": r"conclusions?(?: and future work)?|discussion|结论|讨论",
    "end": r"references|bibliography|appendi(?:x|ces)(?:\s+[A-Z])?|acknowledge?ments?|参考文献|附录",
}
_NUMBER = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*|[IVX]{1,4})[.)．]?(?:\s+(.+))?$")


def reading_intent(question):
    if whole_paper_question(question):
        return "detailed"
    return next((name for name, pattern in _READ if re.search(pattern, question, re.I)), None)


def _title_line(line):
    if not line or len(line) > 95 or re.search(r"[=,;:。！？：；]|[.!?]$", line):
        return False
    words = re.findall(r"[A-Za-z][\w-]*", line)
    return bool(
        re.search(r"[\u3400-\u9fff]", line)
        or any(len(w) > 2 for w in words)
        and line[0].isupper()
        and sum(w[0].isupper() for w in words) >= len(words) * 0.5
    )


def sections(pages, *, include_other=False):
    """Carry the heading across page breaks, keeping every slice in canonical page coordinates."""
    role, title = "other", ""
    for page in pages:
        inherited = (role, title)
        lines = page.text.splitlines(keepends=True)
        boundaries = []
        offset = 0
        skip = 0
        for i, raw in enumerate(lines):
            start = offset
            offset += len(raw)
            if i < skip or role == "end":
                continue
            label = unicodedata.normalize("NFKC", raw.strip())
            markdown = re.match(r"^(#{1,6})\s+(.*)$", label)
            if markdown and re.match(r"^of\b|^(?:items?|users?|posts?|samples?)\s*[/=]", markdown[2], re.I):
                continue  # Count columns such as "# of posts" in a PDF table.
            label = markdown[2] if markdown else label
            number = _NUMBER.fullmatch(label)
            name = (number[2] or "").strip() if number else label
            if number and not name and i + 1 < len(lines):
                name = unicodedata.normalize("NFKC", lines[i + 1].strip())
                if not _title_line(name):
                    continue
                skip = i + 2
                if skip < len(lines) and re.fullmatch(
                    r"(?:Network|Subnetwork|Architecture|Model|Detection|Learning|Analysis|Mechanism)",
                    lines[skip].strip(),
                ):
                    name += " " + lines[skip].strip()
                    skip += 1
            if number and not _title_line(name):
                continue
            if not name:
                continue
            kind = next((k for k, pattern in _ROLE.items() if re.fullmatch(pattern, name, re.I)), None)
            if not kind and re.fullmatch(r"(?:references(?: cited)?|bibliography|literature cited|参考文献)[\s:：.。]*", name, re.I):
                kind = "end"
            # Authors often name the approach directly instead of using "Methods".
            if (
                not kind
                and number
                and "." not in number[1]
                and role in {"other", "intro"}
                and re.search(r"(?:-based |proposed |using |network|algorithm|建模|模型|算法)", name, re.I)
                and re.search(
                    r"\b(?:we (?:propose|present|describe)|our (?:method|model))|我们(?:提出|介绍)",
                    "".join(lines[i + 1 : i + 12]),
                    re.I,
                )
            ):
                kind = "methods"
            if kind and (kind == "end" or not number or "." not in number[1]):
                # A table header named "Method" is common in an experiment section.
                if (
                    kind == "methods"
                    and role in {"experiments", "conclusion", "end"}
                    and not (number or markdown)
                ):
                    continue
                role, title = kind, name
            elif (number or markdown) and role in {"methods", "experiments", "limitations"}:
                title = name
            elif include_other and (number or markdown) and (not number or "." not in number[1]) and role in {"other", "intro", "overview", "conclusion"}:
                # Keep unfamiliar top-level sections as unclassified original
                # text, not as an invented method or introduction.
                role, title = "other", name
            else:
                continue
            content_start = offset + sum(len(line) for line in lines[i + 1 : skip])
            boundaries.append((start, content_start, role, title))
        # Headings at the end of this page apply to the start of the next one.
        parts = [(0, 0, *inherited), *boundaries]
        for j, (_, start, category, heading) in enumerate(parts):
            end = parts[j + 1][0] if j + 1 < len(parts) else len(page.text)
            if end > start and category != "end" and (category != "other" or include_other):
                yield page, start, end, category, heading or "Unclassified original"


def _windows(page, start, end):
    """Read every part, preferring sentence boundaries over cutting a formula or sentence."""
    while start < end:
        stop = min(end, start + 2700)
        if stop < end:
            boundary = list(re.finditer(r"[.。!?][ \t\n]+", page.text[start + 1350 : stop]))
            if boundary:
                stop = start + 1350 + boundary[-1].end()
        if page.text[start:stop].strip():
            yield start, stop
        start = stop


def _wiki_cues(config, db, sid, intent):
    manifest = _manifest_pages(config)
    headings = {"核心方法", "研究问题", "主要贡献", "方法", "Methods", "Contributions"}
    headings.update({"核心概述", "核心思想", "方法框架", "关键机制", "方法原理", "Overall idea", "Method framework",
                     "Key mechanisms", "Core idea", "Research question", "Main contributions"})
    if intent in {"experiments", "detailed", "limitations"}:
        headings.update({"实验信息", "模型提取的局限性", "实验结论", "关键发现", "局限与适用范围", "局限与适用条件",
                         "Key findings", "Limitations and scope"})
    for row in db.list_pages_for_source(sid):
        entry = manifest.get(row["path"], {})
        if row["type"] != "paper" or sid not in entry.get("sources", []):
            continue
        page = db.get_wiki_page(row["id"]) or {}
        body = (page.get("content") or "").split("<!-- user-notes:start -->")[0]
        parts = re.split(r"(?m)^#{2,3} (.+?)\s*$", body)
        cues = {h: text[:850] for h, text in zip(parts[1::2], parts[2::2]) if h in headings and text.strip()}
        return cues
    return {}


def _terms(text):
    return set(re.findall(r"[a-z][a-z0-9-]{2,}|[\u3400-\u9fff]{2,8}", text.casefold()))


def _named_source(db, text):
    named, residual = named_paper_scope(db, text)
    if named:
        return named, residual
    # A subtitle can be omitted when the distinctive title before the colon matches.
    found = set()
    for paper in db.list_papers(page_size=100000)["items"]:
        parts = re.split(r"[:：]", paper["title"], maxsplit=1)
        if len(parts) < 2:
            continue
        title = parts[0].strip()
        if len(title.strip()) < 9 or len(title.split()) < 2 and not re.search(r"[\u3400-\u9fff]{6}", title):
            continue
        if re.search(r"(?<![A-Za-z0-9])" + re.escape(title.strip()) + r"(?![A-Za-z0-9])", text, re.I):
            found.add(paper["id"])
    return found, text


def resolve_reading_scope(db, plan, selected, history):
    question = plan["original_question"]
    named, residual = _named_source(db, question)
    singular = re.search(r"这篇|该论文|本文|这项研究|\bthis (?:paper|study|article)\b", question, re.I)
    explicit_named = named
    if not named and history and singular and (selected is None or len(selected) != 1):
        for turn in reversed(history):
            named, _ = _named_source(db, turn["question"])
            if named:
                break
            if not re.search(r"这篇|该论文|this paper", turn["question"], re.I):
                break
        if not named:
            named, _ = named_paper_scope(db, plan["standalone_question"])
    scope = set(selected) if selected is not None else named or set()
    if named:
        scope.intersection_update(named)
    intent = "detailed" if whole_paper_question(residual, allow_implicit=bool(named or len(scope) == 1)) else reading_intent(residual)
    if len(scope) == 1 and intent:
        return {"source_id": next(iter(scope)), "intent": intent, "query": residual}, False
    return None, bool(intent and (singular or explicit_named and not scope))


def paper_sections(config, db, target, scope, *, targets=(), seen=(), limit=None, documents=None):
    if scope == "wiki":
        return None
    sid, intent, residual = target["source_id"], target["intent"], target["query"]
    paper = db.get_paper(sid) or {}
    state = db.conn.execute(
        "SELECT parser_id,parser_version FROM source_chunk_index_state WHERE source_id=?", (sid,)
    ).fetchone()
    if not state or paper.get("status") == "DELETED":
        return None
    cache = {} if documents is None else documents
    opened = verified_document(config, db, sid, state["parser_id"], cache)
    if not opened or opened[0].parser_version != state["parser_version"]:
        return None
    doc = opened[0]
    cues = _wiki_cues(config, db, sid, intent) if scope == "hybrid" else {}
    cue_terms = _terms(" ".join(cues.values()))
    query_terms = _terms(residual)
    groups = defaultdict(list)
    roles = {}
    for page, start, end, role, heading in sections(doc.pages, include_other=intent == "detailed"):
        for a, b in _windows(page, start, end):
            body = page.text[a:b]
            words = _terms(body)
            score = (
                min(6, len(cue_terms & words)) * 0.3
                + len(query_terms & words) * 2
                + min(
                    5,
                    len(
                        re.findall(
                            r"\b(?:we |our |to (?:learn|capture|obtain)|propose|consists? of|contributions?)",
                            body,
                            re.I,
                        )
                    ),
                )
                + min(3, len(body) / 650)
            )
            groups[heading].append((score, page.number, a, b, body))
            roles[heading] = role
    order = {
        "methods": ["methods", "overview", "intro"],
        "overview": ["overview", "methods", "intro"],
        "module": ["methods", "overview"],
        "experiments": ["experiments", "overview"],
        "limitations": ["limitations", "conclusion", "methods"],
        "detailed": ["overview", "intro", "methods", "experiments", "limitations", "conclusion"],
        "transfer": ["methods", "overview", "limitations", "conclusion"],
    }[intent]
    if intent == "detailed" and not any(role == "methods" for role in roles.values()):
        # Some publishers name the approach itself as a section, or have
        # unrecognized layouts. Retain verified body passages as unclassified,
        # not invented method sections. Reference sections are still excluded.
        order = [*order, "other"]
    applicable = [h for h in groups if roles[h] in order]
    if not applicable or (
        intent != "detailed"
        and not any(roles[h] == order[0] for h in applicable)
        and not (intent == "limitations" and any(roles[h] == "conclusion" for h in applicable))
    ):
        return None
    headings = sorted(applicable, key=lambda h: order.index(roles[h]))
    if intent == "module":
        terms = query_terms | {
            en
            for zh, en in (
                ("注意力", "attention"),
                ("正交", "orthogonal"),
                ("损失", "loss"),
                ("编码", "encoder"),
                ("传播", "propagation"),
                ("知识图谱", "kg"),
            )
            if zh in residual
        }

        generic = {"the", "how", "does", "work", "module", "this", "paper", "model", "mechanism"}
        terms -= generic
        weights = {}
        for heading in headings:
            heading_terms = _terms(heading) | set(re.findall(r"[a-z]+", heading.casefold()))
            # A long chapter should not win simply because it mentions a neighboring module
            # many times. Rank its strongest window and the words in the actual heading.
            def density(window):
                body = window[-1]
                hits = sum(min(6, len(re.findall(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", body, re.I)))
                           for term in terms)
                return hits * 1000 / max(700, len(body))

            best = max(density(window) for window in groups[heading])
            weights[heading] = 8 * len(heading_terms & terms) + best
        strongest = max(weights.values())
        headings = [h for h in sorted(headings, key=weights.get, reverse=True)
                    if not strongest or weights[h] >= max(1, strongest * 0.20)][:3]
    required = [h for h in headings if roles[h] == order[0]]
    # For broad reading reserve evidence for motivation, mechanisms and
    # evaluation, rather than requiring a recognized Methods heading first.
    if intent == "detailed":
        required = [h for h in headings if roles[h] in
                    {"overview", "intro", "methods", "experiments", "limitations", "conclusion"}]
    if not required:
        required = headings[:1]
    if targets:
        headings = [h for h in headings if h in targets]
    rows = []
    seen = set(seen)
    for turn in zip_longest(*(sorted(groups[h], key=lambda w: -w[0]) for h in headings)):
        for heading, window in zip(headings, turn):
            if not window:
                continue
            _, page, a, b, body = window
            key = f"raw:{sid}:{page}:{a}:{b}"
            rows.append(
                dict(
                    source_id=sid,
                    page_number=page,
                    char_start=a,
                    char_end=b,
                    evidence_text=body,
                    section=heading,
                    title=paper["title"],
                    parser_id=doc.parser_id,
                    parser_version=doc.parser_version,
                    retrieval_signals=["paper_section"],
                    previously_read=key in seen,
                )
            )
    if targets:
        # Reserve a seat for each missing section before adding a second passage.
        pending = {
            h: sorted((r for r in rows if r["section"] == h), key=lambda r: r["previously_read"])
            for h in headings
        }
        rows = [r for turn in zip_longest(*pending.values()) for r in turn if r]
    seats = limit if limit is not None else min(32, max(config.top_k, len(headings) + 3))
    selected = _original_candidates(config, db, rows[:seats], {sid}, cache)
    if not selected:
        return None
    return selected, {
        "stage": "paper_reading",
        "source_id": sid,
        "intent": intent,
        "required": required,
        "sections": headings,
        "windows_scanned": sum(map(len, groups.values())),
        "wiki_sections": list(cues),
        "section_roles": {h: roles[h] for h in headings},
        "selected": len(selected),
    }
