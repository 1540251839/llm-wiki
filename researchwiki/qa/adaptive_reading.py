"""Spend a shared evidence budget on original sections of the papers found by A2."""

from collections import defaultdict
from itertools import zip_longest
import re

from .paper_reading import paper_sections, reading_intent
from .retrieval import _merge_raw_windows, _original_candidates, verified_document
from .windows import sentence_window


def _owner(row):
    return row["sources"][0]["source_id"]


def _paper_order(db, rows, plan):
    """Use each paper's strongest relevant result. Duplicate hits do not vote."""
    hints = [t.casefold() for t in plan.get("keywords_en", []) if " " in t or "-" in t]
    entities = [
        e.casefold() for e in plan.get("entities", []) if e.isascii() and len(e) < 36
    ]
    best, titles = {}, {}
    for rank, row in enumerate(rows):
        sid = _owner(row)
        if sid not in titles:
            titles[sid] = str((db.get_paper(sid) or {}).get("title", "")).casefold()
        title = titles[sid]
        body = row.get("content", "").casefold()
        phrases = [*entities, *hints]
        title_hits = sum(term in title for term in phrases)
        hits = sum(term in body for term in phrases)
        score = (bool(title_hits or hits), title_hits, hits, -rank)
        best[sid] = max(score, best.get(sid, score))
    ordered = sorted(best, key=best.get, reverse=True)
    if hints or entities:
        # A title can express an inflected task ("detecting rumors" vs "rumor detection").
        def stems(text):
            return {word[:5] for word in re.findall(r"[a-z]{3,}", text)}

        topical = [
            sid
            for sid in ordered
            if all(stems(hint) <= stems(titles[sid]) for hint in hints)
        ]
        if hints and topical:
            ordered = topical
        if entities and not hints:
            matched = [
                sid
                for sid in ordered
                if any(
                    term in candidate.get("content", "").casefold()
                    for term in entities
                    for candidate in rows
                    if _owner(candidate) == sid
                )
            ]
            if matched:
                ordered = matched
    return ordered


def _timed_sentences(config, db, rows, plan, cache):
    """Find the requested time condition in the same candidate papers, in original coordinates."""
    question = plan["original_question"]
    time = re.search(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*(小时|hours?|分钟|minutes?|天|days?)",
        question,
        re.I,
    )
    if not time:
        return []
    units = {"小时": "hours?", "分钟": "minutes?", "天": "days?"}
    unit = units.get(time[2], time[2].lower().rstrip("s") + "s?")
    condition = re.compile(
        r"(?<![\d.])"
        + re.escape(time[1])
        + r"\s*[-–]?\s*(?:"
        + unit
        + "|"
        + re.escape(time[2])
        + r")(?![a-z])",
        re.I,
    )
    terms = [
        s.casefold()
        for s in re.findall(r"[A-Za-z][A-Za-z0-9-]+", question)
        if not re.fullmatch(r"hours?|minutes?|days?", s, re.I)
    ]
    scored = []
    first_hits = {}
    for row in rows:
        first_hits.setdefault(_owner(row), row)
    for sid, seed in first_hits.items():
        source = seed["sources"][0]
        opened = verified_document(config, db, sid, source.get("parser_id", ""), cache)
        if not opened:
            continue
        doc = opened[0]
        paper = db.get_paper(sid) or {}
        authors = paper.get("authors") or []
        first_author = str(authors[0]).casefold().split() if authors else []
        for page in doc.pages:
            for match in condition.finditer(page.text):
                a, b = sentence_window(page.text, *match.span(), 1050, neighbors=False)
                quote = page.text[a:b]
                if not re.search(
                    r"\d(?:\.\d+)?\s*%|\b(?:accuracy|precision|recall|f1|score)\b|准确率",
                    quote,
                    re.I,
                ):
                    continue
                score = sum(term in quote.casefold() for term in terms) + sum(
                    term in first_author for term in terms
                )
                score += bool(re.search(r"\d\s*%", quote)) + bool(
                    re.search(r"accuracy|precision|recall|准确率", quote, re.I)
                )
                scored.append(
                    (
                        score,
                        dict(
                            source_id=sid,
                            page_number=page.number,
                            char_start=a,
                            char_end=b,
                            parser_id=doc.parser_id,
                            parser_version=doc.parser_version,
                            evidence_text=quote,
                            title=paper.get("title"),
                            retrieval_signals=["time_condition"],
                        ),
                    )
                )
    ordered = [row for _, row in sorted(scored, key=lambda item: -item[0])]
    return _original_candidates(config, db, ordered[:6], set(first_hits), cache)


def expand_plan(
    config,
    db,
    rows,
    plan,
    scope,
    selected,
    target,
    limit,
    cache,
    emit,
    *,
    explicit_limit=False,
):
    depth = plan["reading_depth"]
    if scope == "wiki" or not rows and not (selected or target):
        return rows[:limit]
    if depth == "sentence":
        added = _timed_sentences(config, db, rows, plan, cache)
        return (
            _merge_raw_windows(config, db, [*added, *rows], cache)[:limit]
            if added
            else rows[:limit]
        )
    if depth != "section" and not target:
        return rows[:limit]
    question = plan["original_question"]
    intent = reading_intent(question) or "methods"
    overview = bool(
        re.search(
            r"有哪些方法|哪些(?:研究|路线)|综述|\b(?:overview|survey)\b", question, re.I
        )
    )
    if overview:
        intent = "overview"
    explicit = list(dict.fromkeys(selected or ()))
    owners = (
        [target["source_id"]]
        if target
        else explicit
        or _paper_order(db, rows, plan)[
            : 4 if overview or intent == "limitations" else 2
        ]
    )
    groups = defaultdict(list)
    for row in rows:
        groups[_owner(row)].append(row)
    from .query import ACADEMIC_TERMS

    focus_terms = [
        term.casefold()
        for term in plan.get("entities", [])
        if term.isascii() and len(term) < 36
    ]
    applied = re.search(r"如何利用|如何使用|how (?:can|do).*use", question, re.I)
    if applied:
        intent = "module"
        subject = re.split(
            r"进行|开展|实现|解决|来", question[applied.end() :], maxsplit=1
        )[0]
        focus_terms += [
            term
            for term in plan.get("keywords_en", [])
            if term in question.casefold()
            or any(
                term in names and key in subject
                for key, names in ACADEMIC_TERMS.items()
            )
        ]
    if focus_terms and not target and not explicit and not overview:
        direct = []
        for sid in owners:
            span = groups[sid][0]["sources"][0]
            opened = verified_document(
                config, db, sid, span.get("parser_id", ""), cache
            )
            if opened and opened[0].pages:
                first_page = " ".join(opened[0].pages[0].text.casefold().split())
                if any(term in first_page for term in focus_terms):
                    direct.append(sid)
        if direct:
            owners = direct
    if (
        not target
        and not explicit
        and len(owners) == 1
        and not overview
        and intent in {"methods", "module"}
    ):
        target = {
            "source_id": owners[0],
            "intent": intent,
            "query": " ".join([question, *focus_terms]),
        }
    branches, outlines = [], {}
    for sid in owners:
        request = target or {
            "source_id": sid,
            "intent": intent,
            "query": plan["standalone_question"],
        }
        detail = paper_sections(
            config,
            db,
            request,
            scope,
            documents=cache,
            limit=(limit if explicit_limit else None)
            if target
            else max(3, limit // max(1, len(owners)) + 2),
        )
        if detail:
            extras, outline = detail
            if target and not explicit_limit and len(outline["required"]) <= limit:
                extras = extras[:limit]
                outline = {**outline, "selected": len(extras)}
            outlines[sid] = outline
        else:
            sections = plan.get("target_sections") or ["method", "approach", "abstract"]
            found = db.read_source_sections(sid, sections, 5400)
            extras = _original_candidates(config, db, found, {sid}, cache)
        branches.append(_merge_raw_windows(config, db, [*extras, *groups[sid]], cache))
    seats = max(limit, len(explicit))
    if target and not explicit_limit and outlines:
        seats = max(seats, outlines[owners[0]]["selected"])
    fused = [row for turn in zip_longest(*branches) for row in turn if row is not None][
        :seats
    ]
    if emit:
        emit(
            {
                "stage": "adaptive_reading",
                "reading_depth": depth,
                "papers": owners,
                "section_counts": {sid: o["selected"] for sid, o in outlines.items()},
                "seats": seats,
            }
        )
        if target and owners[0] in outlines:
            emit({**outlines[owners[0]], "target": target})
    return fused
