"""Small, deterministic lexical baseline shared by QA and offline replay."""
from __future__ import annotations

import re
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Optional, Set, Tuple


ALIASES = {
    "数据集": ("dataset", "benchmark"), "基准": ("benchmark", "dataset"),
    "方法": ("method", "approach"), "局限": ("limitation", "limitations"),
    "限制": ("limitation", "limitations"), "结论": ("finding", "findings", "result"),
    "结果": ("result", "results", "finding"), "指标": ("metric", "ndcg"),
    "噪声": ("noise", "noisy"), "不确定性": ("uncertainty", "evidential"),
    "概念": ("concept",), "规则": ("rule",), "事实": ("fact",),
    "候选": ("candidate",), "查询": ("query", "queries"),
    "对比": ("compare", "comparison"), "比较": ("compare", "comparison"),
    "骨干": ("backbone",), "损失": ("loss",),
}
STOPWORDS = {"what", "which", "how", "why", "is", "are", "the", "a", "an", "in", "of", "to", "and", "or", "this", "that", "does", "do", "for", "with", "please", "paper", "papers", "source", "sources", "cite", "give", "many"}
GENERIC_ZH = ("请给出", "请说明", "请问", "告诉我", "是什么", "有哪些", "什么", "如何", "为什么", "多少", "有没有", "当前", "资料", "论文", "引用", "证据", "请", "的", "了", "和", "与", "中", "吗", "呢")


def factual_text(content: str) -> str:
    """Protected notes and unreviewed model prose are not research evidence."""
    value = str(content or "")
    for marker in ("user-notes", "pending-reading"):
        value = re.sub(r"<!--\s*" + marker + r":start\s*-->.*?(?:<!--\s*" + marker + r":end\s*-->|\Z)", "", value, flags=re.S)
    return value


def named_paper_scope(database: Any, question: str) -> Tuple[Optional[Set[str]], str]:
    """A complete known title is an explicit source constraint, not a keyword.

    Short acronyms/generic one-word labels do not scope a question. Exact title
    comparisons retain every separately named paper; nested title matches pick
    the longest title rather than accidentally admitting a different paper.
    """
    from ..wiki.manager import normalize_name
    normalized = normalize_name(question)
    records = database.list_papers(page_size=100000).get("items", [])
    matches = []
    for record in records:
        title = normalize_name(str(record.get("title") or ""))
        if not (len(re.findall(r"[\u3400-\u9fff]", title)) >= 6 or
                len(re.sub(r"\s+", "", title)) >= 12 and len(title.split()) >= 2):
            continue
        pattern = re.escape(title)
        if not re.search(r"[\u3400-\u9fff]", title):
            pattern = r"(?<!\w)" + pattern + r"(?!\w)"
        for match in re.finditer(pattern, normalized):
            matches.append((match.start(), match.end(), str(record["id"])))
    if not matches:
        return None, question
    selected, spans = set(), []
    for start, end, source_id in sorted(matches, key=lambda value: (-(value[1] - value[0]), value[0], value[2])):
        # Equal spans (duplicate paper titles) keep each source; only strict
        # shorter nested matches are excluded.
        if any(first <= start and end <= last and (first, last) != (start, end) for first, last in spans):
            continue
        selected.add(source_id)
        spans.append((start, end))
    remainder = normalized
    for start, end in sorted(set(spans), reverse=True):
        remainder = remainder[:start] + " " * (end - start) + remainder[end:]
    return selected, remainder.strip()


def query_terms(question: str, optimized: bool = True) -> List[str]:
    value = question.casefold()
    terms = [token for token in re.findall(r"[a-z0-9][a-z0-9_-]*", value) if token not in STOPWORDS and len(token) > 1]
    for generic in GENERIC_ZH:
        value = value.replace(generic, " ")
    for phrase in re.findall(r"[\u4e00-\u9fff]+", value):
        if len(phrase) >= 2:
            terms.append(phrase)
            terms.extend(phrase[index:index + 2] for index in range(len(phrase) - 1))
    if optimized:
        for key, aliases in ALIASES.items():
            if key in question:
                terms.extend(aliases)
    return sorted(set(terms))


def weighted_rank(question: str, pages: Sequence[Dict[str, Any]], top_k: int = 8, profile: str = "optimized") -> List[Dict[str, Any]]:
    """title=8, headings=3, body=1; exact acronym/name matches anchor retrieval."""
    terms = query_terms(question, optimized=profile == "optimized")
    explicit_names = [term for term in re.findall(r"[A-Za-z][A-Za-z0-9-]{2,}", question) if term.casefold() not in STOPWORDS and (term.isupper() or any(c.isupper() for c in term[1:]))]
    ranked = []
    for page in pages:
        content = factual_text(str(page.get("content") or ""))
        body = re.sub(r"\A---\s*\n.*?\n---\s*\n", "", content, flags=re.S).casefold()
        title = str(page.get("title") or "").casefold()
        headings = " ".join(re.findall(r"^#{1,6}\s+(.+)$", body, flags=re.M))
        score = sum(8 * (term in title) + 3 * (term in headings) + min(body.count(term), 3) for term in terms)
        if explicit_names and not any(term.casefold() in title + " " + body for term in explicit_names) and not (len(title) >= 4 and title in question.casefold()):
            continue
        if score <= 0 or not body.strip():
            continue
        ranked.append({**page, "score": float(score), "retrieval_signals": ["weighted_lexical", profile]})
    ranked.sort(key=lambda item: (-item["score"], str(item.get("title") or "").casefold(), str(item.get("path") or "")))
    return ranked[:top_k]


def retrieve_evidence(database: Any, question: str, top_k: int = 8, profile: str = "optimized",
                      source_id: str = "") -> List[Dict[str, Any]]:
    scope = " WHERE wp.id IN (SELECT page_id FROM page_sources WHERE source_id=?)" if source_id else ""
    rows = database.conn.execute("SELECT wp.id AS page_id,wp.title,wp.type,wp.path,c.content FROM wiki_pages wp JOIN chunks c ON c.page_id=wp.id" + scope + " ORDER BY wp.path", (source_id,) if source_id else ()).fetchall()
    pages = []
    for row in rows:
        page = dict(row)
        pages.append(page)
    ranked = weighted_rank(question, pages, top_k=top_k, profile=profile)
    for page in ranked:
        page["sources"] = database.get_page_sources(int(page["page_id"]))
    return ranked


def verified_document(config, database, source_id, parser_id, documents, raw_hint=""):
    """Open a registered original once per request, only after checking its content hash."""
    from ..parsing.pdf import parse_file
    if not re.fullmatch(r"[0-9a-f]{64}", source_id):
        return None
    cache_key = (source_id, parser_id)
    if cache_key not in documents:
        record = database.get_source(source_id) or {}
        if not record or record.get("deleted_at"):
            documents[cache_key] = None
        else:
            raw_path = Path(str(record.get("raw_path") or raw_hint or ""))
            if not raw_path.is_absolute():
                raw_path = config.root / raw_path
            try:
                digest = hashlib.sha256()
                with raw_path.open("rb") as handle:
                    for part in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(part)
                if digest.hexdigest() != source_id:
                    raise ValueError("source hash changed")
                parsed = parse_file(raw_path, backend=parser_id) if parser_id else parse_file(raw_path)
                documents[cache_key] = (parsed, record, raw_path)
            except (OSError, ValueError, RuntimeError):
                documents[cache_key] = None
    return documents[cache_key]


def _validated_span(config: Any, database: Any, span: Dict[str, Any], documents: Dict[Any, Any]) -> Dict[str, Any]:
    """Check the current immutable file and parser slice, never a model locator."""
    source_id = str(span.get("source_id") or span.get("sha256") or "")
    cached = verified_document(config, database, source_id, str(span.get("parser_id") or ""), documents, span.get("raw_path"))
    if cached is None:
        return {}
    document, record, raw_path = cached
    if span.get("parser_version") and getattr(document, "parser_version", "") and span["parser_version"] != document.parser_version:
        return {}
    try:
        page_number, start, end = int(span.get("page_number")), int(span.get("char_start")), int(span.get("char_end"))
        page = next(page for page in document.pages if page.number == page_number)
        quote = str(span.get("evidence_text") or span.get("quote") or span.get("excerpt") or span.get("content") or "")
        if not quote.strip() or not 0 <= start < end <= len(page.text) or page.text[start:end] != quote:
            return {}
    except (StopIteration, TypeError, ValueError):
        return {}
    return {**span, "source_id": source_id, "raw_path": str(raw_path),
            "original_name": record.get("original_name") or span.get("original_name") or raw_path.name,
            "page_number": page_number, "char_start": start, "char_end": end,
            "evidence_text": quote, "quote": quote,
            "locator": f"page:{page_number}#chars={start}-{end}", "source_hash_verified": True}


def _manifest_pages(config):
    try:
        manifest = json.loads((config.wiki_root / "manifest.json").read_text(encoding="utf-8"))
        return {str((config.root / page["path"]).resolve()): page
                for page in manifest.get("pages", []) if isinstance(page, dict)}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def _original_candidates(config, database, rows, scope, documents):
    """Every original channel, including Wiki routes, uses the same immutable-file checks."""
    result, seen = [], set()
    for row in rows:
        if scope is not None and row.get("source_id") not in scope:
            continue
        span = _validated_span(config, database, row, documents)
        if not span:
            continue
        key = f"raw:{span['source_id']}:{span['page_number']}:{span['char_start']}:{span['char_end']}"
        if key in seen:
            continue
        seen.add(key)
        span.update(confidence="raw_excerpt", verification_status="raw_excerpt", evidence_type="raw_excerpt")
        candidate = {k: v for k, v in row.items() if k not in {"id", "page_id"}}
        result.append({**candidate, "retrieval_key": key, "evidence_type": "raw_excerpt", "verification_status": "raw_excerpt",
                       "title": str(row.get("title") or span["original_name"]), "type": "source",
                       "path": span["raw_path"], "content": span["evidence_text"], "sources": [span],
                       "retrieval_signals": row.get("retrieval_signals") or ["original_text"],
                       "score": float(row.get("score") or 0)})
    return result


def _rank_options(config, local_only=False):
    """Ranking settings for one request. A chat reranker borrows the server-side chat settings."""
    options = config.retrieval
    if local_only:
        return {**options, "rerank": {"enabled": False}}
    rerank = options.get("rerank")
    if (isinstance(rerank, dict) and rerank.get("enabled") is True
            and str(rerank.get("provider") or "").strip().lower() == "llm"
            and "_llm" not in rerank and "_client" not in rerank):
        return {**options, "rerank": {**rerank, "_llm": config.llm}}
    return options


def _claim_anchor_rows(config, database, source_id, run, mode, limit):
    """Indexed original chunks that contain a located claim quote matching the question.

    A pending claim's wording never reaches the answer. Only the place in the
    paper that its quote was found is used, and that passage is validated as raw text.
    """
    from ..verification.claims import is_current_support
    from .evidence_strategy import _matching_groups
    if mode == "off" or not run.terms:
        return []
    try:
        bundle = json.loads((config.root / "data" / "claims" / (source_id + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    scored = []
    for position, claim in enumerate(bundle.get("claims") or []):
        if not isinstance(claim, dict) or claim.get("source_id") not in (None, source_id):
            continue
        verification, evidence = claim.get("verification") or {}, claim.get("evidence") or {}
        if mode == "supported":
            if not is_current_support(claim):
                continue
        elif verification.get("status") not in {"supported", "pending_review"} or not verification.get("quote_located"):
            continue
        try:
            span = (int(evidence["page_number"]), int(evidence["char_start"]), int(evidence["char_end"]))
        except (KeyError, TypeError, ValueError):
            continue
        hits = _matching_groups(run.terms, str(claim.get("statement") or ""))
        if hits:
            scored.append((-hits, position, span))
    spans = list(dict.fromkeys(span for _, _, span in sorted(scored)))[:limit]
    rows = database.source_chunks_covering(source_id, spans) if spans else []
    for row in rows:
        row["retrieval_signals"] = ["claim_anchor"]
    return rows


def _wiki_guided_candidates(config, database, plan, run, scope, documents, limit):
    """Original passages reached through Wiki page names, aliases and claim locations."""
    from itertools import zip_longest
    from ..retrieval.search import search, fusion_settings
    from .evidence_strategy import navigation_queries, rank_navigation_rows
    manifest = _manifest_pages(config)
    if not manifest or scope == set():
        return []
    question = plan["standalone_question"]
    options = {"vector_config": config.retrieval.get("vector", {}),
               "graph_expansion": bool(config.retrieval.get("graph_expansion", True)),
               "fusion_config": fusion_settings(config.retrieval.get("fusion"))}
    if scope is None:
        pages = search(database, question, top_k=24, **options)
    else:
        pages = [page for sid in sorted(scope)[:6] for page in search(database, question, top_k=12, source_id=sid, **options)]
    run.record("wiki", len(pages))
    hits = []
    for page in pages:
        path = Path(str(page.get("path") or ""))
        compiled = manifest.get(str((path if path.is_absolute() else config.root / path).resolve()))
        if compiled:
            hits.append((page, compiled))
    channels = []
    for sid, query in navigation_queries(hits, scope, run):
        found = database.search_source_chunks(query, limit=8, source_id=sid)
        run.record("wiki_guided", len(found))
        for row in found:
            row["retrieval_signals"] = ["wiki_guided"]
        channels.append(rank_navigation_rows(found, run.content_question, run.sections, run.guides[sid]))
    anchor_mode = str(config.retrieval.get("a6_claim_anchors") or "located")
    owners = list(dict.fromkeys([*run.guides, *sorted(scope or ())]))[:6]
    for sid in owners:
        rows = _claim_anchor_rows(config, database, sid, run, anchor_mode, 4)
        run.record("claim_anchor", len(rows))
        channels.append(rows)
    ordered = [row for turn in zip_longest(*channels) for row in turn if row is not None]
    return _original_candidates(config, database, ordered, scope, documents)[:limit]


def _retrieve_a6(config, database, plan, top_k, source_ids, on_stage, documents):
    """Run raw retrieval unchanged, then let Wiki-found original passages compete under one judge.

    Wiki claims are never ranked here. The Wiki only proposes further places
    in the papers; every returned object is a validated original passage.
    """
    from ..retrieval.ranking import finite_number, rerank_client
    from .evidence_strategy import (StrategyRun, _matching_groups, _same_span, evidence_span_key,
                                    lexical_groups, preserve_original_evidence)
    mode = str(config.retrieval.get("a6_preservation") or "protect_top3")
    extra = int(finite_number(config.retrieval.get("a6_extra"), 3, 1, 10)) if mode == "extend" else 0
    base_trace = []

    def relay(event):
        if event.get("stage") == "retrieval_strategy":
            base_trace.append(event)
        elif on_stage:
            on_stage(event)

    base = retrieve_plan(config, database, plan, top_k, "raw", source_ids, relay, strategy="A2",
                         validated_documents=documents)
    run = StrategyRun("A6", plan.get("evidence_question") or plan["standalone_question"],
                      tuple(plan.get("target_sections", [])), 0)
    for name, count in ((base_trace[0].get("channels") or {}) if base_trace else {}).items():
        run.counts[name] += count
    covered = [row["source_id"] for row in plan.get("coverage") or []]
    scope = set(covered) if covered else (set(source_ids) if source_ids is not None else None)
    occupied = [evidence_span_key(row) for row in base]
    wiki = []
    for row in _wiki_guided_candidates(config, database, plan, run, scope, documents, max(8, top_k + extra) * 2):
        key = evidence_span_key(row)
        if any(_same_span(key, other) for other in occupied):
            continue
        occupied.append(key)
        wiki.append(row)
        if len(wiki) >= max(8, top_k + extra):
            break
    judge = "none"
    if wiki:
        pool = [*base, *wiki]
        scores = None
        client = rerank_client(_rank_options(config).get("rerank"))
        if client.available and len(pool) <= client.max_candidates:
            try:
                scores, judge = client.rerank(plan["standalone_question"], pool), "rerank"
            except Exception:
                scores = None
        if scores is None:
            groups = lexical_groups(run.content_question)
            scores = [_matching_groups(groups, str((row.get("matched_child") or row).get("content") or ""))
                      / len(groups) if groups else 0.0 for row in pool]
            judge = "lexical"
        for row, score in zip(pool, scores):
            row["a6_score"] = float(score)
    selected = preserve_original_evidence(base, wiki, top_k, mode, extra)
    added, final, spans = 0, [], []
    for row in selected:
        if any(row is candidate for candidate in wiki):
            row = _expand_raw_context(config, database, row, documents)
            key = evidence_span_key(row)
            if any(_same_span(key, other) for other in spans):
                continue
            row["retrieval_signals"] = list(dict.fromkeys([*(row.get("retrieval_signals") or []), "wiki_guided_original"]))
            added += 1
        final.append(row)
        spans.append(evidence_span_key(row))
    reached = {span["source_id"] for row in final for span in row.get("sources") or []}
    for entry in plan.get("coverage") or []:
        entry["has_candidate"] = bool(entry.get("has_candidate")) or entry["source_id"] in reached
    run.candidates_ranked = len(base) + len(wiki)
    if on_stage:
        on_stage({"stage": "a6_preservation", "status": "completed", "mode": mode, "judge": judge,
                  "base": len(base), "wiki_candidates": len(wiki), "wiki_selected": added, "selected": len(final)})
        on_stage(run.snapshot())
    return final


def retrieve_hybrid(config: Any, database: Any, question: str, top_k: int = 8,
                    evidence_scope: str = "hybrid",
                    on_stage: Optional[Callable[[Dict[str, Any]], None]] = None,
                    source_id: str = "", validated_documents: Optional[dict] = None,
                    query_vectors: Optional[dict] = None, local_rank_only: bool = False,
                    claims_by_path: Optional[dict] = None, candidate_limit: Optional[int] = None,
                    manifest_pages: Optional[dict] = None, strategy_run=None) -> List[Dict[str, Any]]:
    """Recall supported Wiki claims and exact original-text spans in one pass.

    A retrieval identity names an evidence object, never a shared SQLite integer
    or just its source document. This list is already ranked for QA consumption.
    """
    if evidence_scope not in {"hybrid", "wiki", "raw"}:
        raise ValueError("evidence_scope must be hybrid, wiki or raw")
    if not question.strip() or top_k <= 0:
        return []
    from ..retrieval.search import search, fusion_settings
    from ..retrieval.vector import query_embedding, source_vector_search
    from ..retrieval.ranking import fuse_rankings, rank_evidence
    def emit(stage: str, status: str = "completed", **detail: Any) -> None:
        if on_stage:
            on_stage({"stage": stage, "status": status, **detail})
    top_k = min(int(top_k), 100)
    recall_k = min(100, max(top_k * 4, 24))
    named_ids, residual_question = named_paper_scope(database, question)
    source_scope = {source_id} if source_id else named_ids
    if named_ids is not None and source_id and source_id not in named_ids:
        return []
    from .evidence_strategy import (StrategyRun, calibrate_channel_ranks, candidate_budget, claim_score,
                                    navigation_queries, rank_navigation_rows)
    from ..verification.claims import is_current_support
    run = strategy_run
    if run is None:
        name = config.retrieval.get("evidence_strategy", "A2")
        if name == "A0" and evidence_scope == "wiki":
            name = "A2"  # An explicit Wiki scope asks for the Wiki channel that A0 leaves out.
        run = StrategyRun(name, residual_question, (), candidate_budget(config.retrieval, name, top_k))
    # A6 is composed in retrieve_plan. Reached directly, it is original text only.
    wiki_enabled = evidence_scope != "raw" and run.name not in {"A0", "A6"}
    raw_enabled = evidence_scope != "wiki" and run.name != "A1"
    rank_options = _rank_options(config, local_rank_only)
    from ..retrieval.ranking import rerank_client
    grader = rerank_client(rank_options.get("rerank"))
    if raw_enabled and getattr(grader, "deepens_pool", False) and grader.available:
        # A model that reads each passage can use the whole lexical pool, not only its first two dozen.
        recall_k = max(recall_k, min(40, grader.max_candidates))
    independent = raw_enabled and run.name != "A5-no-independent"
    emit("query_understanding", terms=len(query_terms(question)), scoped_sources=len(source_scope or []))
    emit("parallel_retrieval", "running")
    vector_context: Dict[str, Any] = {}
    fusion = fusion_settings(config.retrieval.get("fusion"))
    scope_args = {"source_id": source_id} if source_id else {}
    if query_vectors is not None and question in query_vectors:
        vector_context.update(query_vectors[question])
    wiki_pages = search(database, question, top_k=recall_k,
                        vector_config=config.retrieval.get("vector", {}),
                        graph_expansion=bool(config.retrieval.get("graph_expansion", True)),
                        fusion_config=fusion, embedding_context=vector_context, **scope_args) if wiki_enabled else []
    if wiki_enabled:
        run.record("wiki", len(wiki_pages))
    vector_options = config.retrieval.get("vector", {})
    if independent and not wiki_enabled and "query_vector" not in vector_context and (
            fusion["vector_weight"] > 0 and vector_options.get("enabled") is True
            and vector_options.get("include_sources", True) is True):
        vector_context["query_vector"] = query_embedding(question, vector_options)
        vector_context["vector_status"] = "available" if vector_context["query_vector"] else "unavailable_fallback"
    if query_vectors is not None:
        query_vectors[question] = dict(vector_context)
    if manifest_pages is None:
        manifest_pages = _manifest_pages(config) if wiki_enabled else {}
    if claims_by_path is None:
        claims_by_path = {path: p.get("claims", []) for path, p in manifest_pages.items()}
    wiki_hits = []
    paper_priors = {}
    documents = validated_documents if validated_documents is not None else {}
    supported, seen = [], set()
    ranked_pages = []
    for page in wiki_pages:
        path = Path(str(page.get("path") or ""))
        if not path.is_absolute():
            path = config.root / path
        path_key = str(path.resolve())
        ranked_pages.append((page, path_key))
        if path_key in manifest_pages:
            compiled = manifest_pages[path_key]
            wiki_hits.append((page, compiled))
            if compiled.get("type") == "paper":
                for sid in compiled.get("sources") or []:
                    paper_priors[sid] = page.get("normalized_retrieval_score", 0)
    for page, path_key in ranked_pages:
        for claim in claims_by_path.get(path_key, []):
            if not isinstance(claim, dict) or not is_current_support(claim):
                continue
            source_id, claim_id = str(claim.get("source_id") or ""), str(claim.get("claim_id") or "")
            if source_scope is not None and source_id not in source_scope:
                continue
            if not claim_id or not str(claim.get("statement") or "").strip():
                continue
            key = "wiki:" + source_id + ":" + claim_id
            if key in seen:
                continue
            span = _validated_span(config, database, {**(claim.get("evidence") or {}), "source_id": source_id,
                                   "claim_id": claim_id, "verification_status": "supported"}, documents)
            if not span:
                continue
            candidate = {**page, "retrieval_key": key, "evidence_type": "supported_claim", "claim_id": claim_id,
                         "verification_status": "supported", "content": str(claim["statement"]), "sources": [span]}
            if run.independent_scores:
                if not span.get("section"):
                    document = documents[(source_id, str(span.get("parser_id") or ""))][0]
                    labels = {b.section for b in document.blocks if b.page == span["page_number"]
                              and b.char_start < span["char_end"] and span["char_start"] < b.char_end and b.section}
                    if len(labels) == 1:
                        span["section"] = labels.pop()
                score, details = claim_score(claim, paper_priors.get(source_id, 0), run, str(span.get("section") or ""),
                                             config.retrieval.get("claim_weights", {}))
                # A title or a generic section by itself establishes only a search scope.
                if run.subject_terms and not details["subject_match"]:
                    continue
                if run.content_question.strip() and not (details["body_hits"] or details["entity"]):
                    continue
                candidate.update(normalized_retrieval_score=score, hybrid_score=score, claim_score=details)
            else:
                matched = weighted_rank(question, [candidate], top_k=1)
                if not matched and not any(signal in page.get("retrieval_signals", []) for signal in ("vector", "graph")):
                    continue
            seen.add(key)
            supported.append(candidate)
    if run.independent_scores:
        supported.sort(key=lambda item: (-item["hybrid_score"], item["retrieval_key"]))
    else:
        supported.sort(key=lambda item: (-float(item.get("hybrid_score") or 0),
                       -float(next(iter(weighted_rank(question, [item], top_k=1)), {}).get("score") or 0), item["retrieval_key"]))
    channels = []
    if independent:
        if source_scope is None:
            raw_rows = database.search_source_chunks(question, limit=min(40, recall_k))
            run.record("raw", len(raw_rows))
        else:
            raw_rows = []
            # "What is <title>?" leaves no term once the title has chosen the paper; search the paper with the question.
            scoped_query = residual_question if query_terms(residual_question or "") else question
            for sid in sorted(source_scope):
                found = database.search_source_chunks(scoped_query, limit=min(40, recall_k), source_id=sid)
                run.record("raw", len(found))
                raw_rows.extend(found)
        vectors = source_vector_search(database, question, vector_options, recall_k,
                                       query_vector=vector_context.get("query_vector", []), source_scope=source_scope)
        if vectors:
            run.record("source_vector", len(vectors))
        channels.extend([("original_text", raw_rows, fusion["keyword_weight"]),
                         ("source_vector", vectors, fusion["vector_weight"])])
    if run.guided and wiki_enabled and raw_enabled:
        guided = []
        for sid, query in navigation_queries(wiki_hits, source_scope, run):
            found = database.search_source_chunks(query, limit=min(12, recall_k), source_id=sid)
            run.record("wiki_guided", len(found))
            guided.extend(rank_navigation_rows(found, run.content_question, run.sections, run.guides[sid]))
        channels.append(("wiki_guided", guided, max(fusion["keyword_weight"], 0.3)))
    raw_rows = fuse_rankings(channels, fusion["rank_constant"])
    original = _original_candidates(config, database, raw_rows, source_scope, documents)
    emit("parallel_retrieval", wiki_pages=len(wiki_pages), raw_candidates=len(original),
         vector_status=vector_context.get("vector_status", "disabled"),
         parallel_embedding=bool(vector_context.get("parallel_embedding")))
    emit("evidence_validation", supported_claims=len(supported), valid_raw_excerpts=len(original))
    # Bound both channels before expensive reranking/MMR, and retain both kinds.
    if run.independent_scores:
        calibrate_channel_ranks(supported, fusion["rank_constant"])
        calibrate_channel_ranks(original, fusion["rank_constant"])
    candidates = supported[:recall_k] + original[:recall_k]
    candidates.sort(key=lambda item: -float(item.get("normalized_retrieval_score") or 0))
    emit("rerank", "running", candidates=len(candidates))
    if run.budget:
        candidates = candidates[:run.budget]
    ranked, ranking_stats = rank_evidence(question, candidates, recall_k, rank_options)
    run.counts["rerank_candidates_total"] += ranking_stats["candidates"]
    if local_rank_only:
        # The merged candidates of all queries are reranked once in retrieve_plan.
        ranking_stats = {**ranking_stats, "rerank_status": "deferred"}
    emit("rerank", **ranking_stats)
    expanded, expanded_keys = [], set()
    for item in ranked:
        item = _expand_raw_context(config, database, item, documents)
        if item["retrieval_key"] in expanded_keys:
            continue
        expanded_keys.add(item["retrieval_key"])
        expanded.append(item)
    expanded, repeated = drop_repeated_text(_merge_raw_windows(config, database, expanded, documents))
    run.counts["repeated_text_removed"] += repeated
    selected = expanded[:candidate_limit or top_k]
    ranking_settings = config.retrieval.get("ranking")
    type_quota = not isinstance(ranking_settings, dict) or ranking_settings.get("type_quota") is not False
    if type_quota and top_k >= 2 and selected:
        for kind in ("supported_claim", "raw_excerpt"):
            if not any(item.get("evidence_type") == kind for item in selected):
                alternate = next((item for item in expanded[top_k:] if item.get("evidence_type") == kind), None)
                if alternate:
                    selected[-1] = alternate
    emit("context_expansion", selected=len(selected), expanded=sum(bool(item.get("expansion")) for item in selected))
    return selected


def drop_repeated_text(rows):
    """Keep the first of original passages whose whole text repeats within one paper.

    Identical wording in two papers is two independent pieces of evidence, so
    the signature includes the paper. Claims and Wiki rows are left alone.
    """
    kept, seen, removed = [], set(), 0
    for row in rows:
        spans = row.get("sources") or []
        if row.get("evidence_type") == "raw_excerpt" and len(spans) == 1:
            text = " ".join(str(row.get("content") or "").casefold().split())
            signature = (spans[0].get("source_id"), hashlib.sha256(text.encode("utf-8")).hexdigest()) if text else None
            if signature in seen:
                removed += 1
                continue
            if signature:
                seen.add(signature)
        kept.append(row)
    return kept, removed


def _merge_raw_windows(config, database, ranked, documents):
    """Keep the first rank, joining only strongly overlapping, compatible original coordinates."""
    from ..retrieval.ranking import finite_number
    settings = config.retrieval.get("expansion") or {}
    maximum = int(finite_number(settings.get("max_chars"), 2400, 512, 16000))
    merged, buckets = [], {}
    for item in ranked:
        if item.get("evidence_type") == "raw_excerpt" and len(item.get("sources", [])) == 1:
            span = item["sources"][0]
            group = tuple(span.get(k) for k in ("source_id","page_number","parser_id","parser_version","section"))
            indices = buckets.setdefault(group, [])
            for i in indices:
                prior = merged[i]["sources"][0]
                a, b = prior["char_start"], prior["char_end"]
                c, d = span["char_start"], span["char_end"]
                if min(b,d)-max(a,c) < .8 * min(b-a,d-c):
                    continue
                if a <= c and d <= b:
                    break
                first, last = min(a,c), max(b,d)
                if last-first > maximum:
                    continue
                left, right = (prior,span) if a <= c else (span,prior)
                quote = left["evidence_text"] + right["evidence_text"][left["char_end"]-right["char_start"]:]
                joined = _validated_span(config, database, {**prior,"char_start":first,"char_end":last,"evidence_text":quote}, documents)
                if joined:
                    key = f"raw:{group[0]}:{group[1]}:{first}:{last}"
                    merged[i] = {**merged[i], "sources":[joined], "content":quote, "retrieval_key":key}
                    break
            else:
                indices.append(len(merged))
                merged.append(item)
            continue
        merged.append(item)
    return merged


def _expand_raw_context(config: Any, database: Any, item: Dict[str, Any],
                        documents: Dict[Any, Any]) -> Dict[str, Any]:
    """Expand exact source context only after ranking; never promote its status."""
    from ..retrieval.ranking import finite_number
    if item.get("evidence_type") != "raw_excerpt" or not item.get("sources"):
        return item
    value = config.retrieval.get("expansion")
    options = value if isinstance(value, dict) else {}
    parent_enabled = bool(options.get("parent", True))
    neighbor_count = int(finite_number(options.get("neighbors"), 0, 0, 2))
    if not parent_enabled and not neighbor_count:
        return item
    maximum = int(finite_number(options.get("max_chars"), 2400, 512, 16000))
    child = item["sources"][0]
    source_id, page_number = child["source_id"], int(child["page_number"])
    context = item
    get_context = getattr(database, "source_chunk_context", None)
    # Parent metadata already travelled with the recalled child. Reparse via
    # the database context helper only when neighbors were explicitly enabled.
    if neighbor_count and callable(get_context) and item.get("chunk_index") is not None:
        try:
            context = get_context(source_id, page_number, int(item["chunk_index"]))
        except (TypeError, ValueError, OSError, RuntimeError):
            return item
        if not context:
            return item
    start, end = int(child["char_start"]), int(child["char_end"])
    kind = "neighbors"
    if parent_enabled and context.get("parent_content"):
        # Both lexical and vector recall must agree with the independent
        # parent table. Reuse the already parsed document for the exact-slice
        # check below instead of reparsing a whole PDF for every candidate.
        try:
            parent_matches = database.source_parent_matches(context)
        except (OSError, ValueError, RuntimeError):
            return item
        if not parent_matches:
            return item
        parent = {**child, "char_start": context.get("parent_char_start"),
                  "char_end": context.get("parent_char_end"), "evidence_text": context["parent_content"]}
        valid = _validated_span(config, database, parent, documents)
        if valid and valid["char_start"] <= start and end <= valid["char_end"]:
            from ..index.source_text import _sections
            from .windows import sentence_window
            document = documents[(source_id, str(child.get("parser_id") or ""))][0]
            page = next(p for p in document.pages if p.number == page_number)
            bounds = next(((a,b) for a,b,_ in _sections(page.text, document.blocks, page_number, "")
                           if a <= start < end <= b), (start, end))
            offset, stop = bounds
            if valid["char_end"]-valid["char_start"] <= maximum:
                # Preserve small parents, completing their boundary sentences where possible.
                first, last = max(offset, valid["char_start"]), min(stop, valid["char_end"])
                lo, hi = sentence_window(page.text[offset:stop], first-offset, last-offset, maximum, neighbors=False)
            else:
                lo, hi = sentence_window(page.text[offset:stop], start-offset, end-offset, maximum)
            if offset+lo <= start and end <= offset+hi:
                start, end, kind = offset+lo, offset+hi, "parent"
    for adjacent in list(context.get("neighbors") or [])[:neighbor_count * 2]:
        neighbor = _validated_span(config, database, {**adjacent, "source_id": source_id}, documents)
        if not neighbor or neighbor["page_number"] != page_number or adjacent.get("section") != context.get("section"):
            continue
        first, last = min(start, neighbor["char_start"]), max(end, neighbor["char_end"])
        if last - first <= maximum:
            start, end = first, last
    if (start, end) == (child["char_start"], child["char_end"]):
        return item
    document = documents[(source_id, str(child.get("parser_id") or ""))][0]
    page = next(page for page in document.pages if page.number == page_number)
    quote = page.text[start:end]
    span = _validated_span(config, database, {**child, "char_start": start, "char_end": end,
                           "evidence_text": quote, "content": quote, "quote": quote}, documents)
    if not span:
        return item
    return {**item, "content": quote, "sources": [span],
            "retrieval_key": f"raw:{source_id}:{page_number}:{start}:{end}",
            "matched_child": {"content": item["content"], "sources": [child],
                              "char_start": child["char_start"], "char_end": child["char_end"],
                              "section": item.get("section", "")},
            "expansion": {"kind": kind, "original_chars": len(item["content"]), "expanded_chars": len(quote)}}


def retrieve_plan(config, database, plan, top_k, evidence_scope, source_ids, on_stage=None, *,
                  strategy=None, validated_documents=None):
    """Fuse each paper's query variants before allocating seats in one final context."""
    from ..retrieval.ranking import rank_evidence
    from ..retrieval.search import fusion_settings
    from .method_relevance import distinct_method_hits, handling_target, method_hits, requested_subjects
    from .dataset_relevance import (DATASET_RECALL_QUERY, best_dataset_declarations, dataset_hits, dataset_identity_question,
                                    dataset_scope)
    queries = plan["queries"]
    from .evidence_strategy import StrategyRun, candidate_budget
    original = plan["standalone_question"]
    strategy_name = strategy if strategy is not None else config.retrieval.get("evidence_strategy", "A2")
    if strategy_name == "A6":
        if evidence_scope == "hybrid":
            return _retrieve_a6(config, database, plan, top_k, source_ids, on_stage,
                                {} if validated_documents is None else validated_documents)
        # An explicit raw or Wiki scope leaves nothing to combine.
        strategy_name = "A2"
    if strategy_name == "A0" and evidence_scope == "wiki":
        strategy_name = "A2"
    named, residual = named_paper_scope(database, original)
    budget = candidate_budget(config.retrieval, strategy_name, top_k)
    run = StrategyRun(strategy_name, residual, tuple(plan.get("target_sections", [])), budget)
    plan["evidence_question"] = residual
    target = handling_target(plan["standalone_question"])
    subjects = requested_subjects(plan["standalone_question"]) if target else []
    manifest_pages = _manifest_pages(config) if run.name != "A0" and evidence_scope != "raw" else {}
    datasets = dataset_identity_question(original)
    dataset_names = {}
    if datasets:
        active_entities = {}
        if manifest_pages:
            paths = database.conn.execute("SELECT path FROM wiki_pages WHERE type IN ('topic','dataset')")
            for (path,) in paths:
                key = str((config.root / path).resolve())
                if key in manifest_pages:
                    active_entities[key] = manifest_pages[key]
        topic_ids = dataset_scope(database, residual, active_entities,
                                  include_originals=run.name == "A2" and evidence_scope != "wiki")
        if topic_ids is not None:
            source_ids = sorted(topic_ids) if source_ids is None else [sid for sid in source_ids if sid in topic_ids]
        queries = list(dict.fromkeys([*queries, DATASET_RECALL_QUERY]))
        for page in active_entities.values():
            if page.get("type") == "dataset":
                for sid in page.get("sources") or []:
                    dataset_names.setdefault(sid, []).append(page["title"])
    if named:
        # A selected library subset is a hard upper bound. Explicitly named
        # papers (including resolved follow-ups) may narrow it further.
        source_ids = sorted(named) if source_ids is None else [sid for sid in source_ids if sid in named]
    # Large topic communities use shared recall. Enforce the resolved scope
    # before admitting any passage, without a full retrieval for every paper.
    batched_scope = set(source_ids) if datasets and source_ids and len(source_ids) > max(12, top_k * 2) else None
    scopes = [""] if batched_scope is not None or source_ids is None else source_ids
    focused = config.retrieval.get("evidence_selection") is True
    pool_size = run.budget or (min(100, top_k * 3) if focused or run.covers_needs else top_k)
    candidate_limit = pool_size if focused or run.budget or run.covers_needs else None
    if target or datasets:
        candidate_limit = max(32, pool_size)
    documents = {} if validated_documents is None else validated_documents
    vectors, pools = {}, {}
    checked = {}
    multiple = len(scopes) * len(queries) > 1
    constant = fusion_settings(config.retrieval.get("fusion"))["rank_constant"]
    claims_by_path = {path: p.get("claims", []) for path, p in manifest_pages.items()}
    per_query = max(top_k, 8)
    if multiple:
        from ..retrieval.ranking import rerank_client
        grader = rerank_client(_rank_options(config).get("rerank"))
        if getattr(grader, "deepens_pool", False) and grader.available:
            # One grading request ranks the merged lists, so each list may run deeper.
            per_query = max(per_query, -(-grader.max_candidates // (len(scopes) * len(queries))))
    for sid in scopes:
        if sid:
            source = database.get_source(sid)
            if not source or source.get("deleted_at"):
                pools[sid] = []
                continue
        scores, items = {}, {}
        for query in queries:
            rows = retrieve_hybrid(config, database, query, per_query if multiple else top_k,
                                   evidence_scope, on_stage, source_id=sid, validated_documents=documents,
                                   query_vectors=vectors, local_rank_only=multiple, claims_by_path=claims_by_path,
                                   candidate_limit=candidate_limit, manifest_pages=manifest_pages, strategy_run=run)
            seen_in_query = set()
            for rank, candidate in enumerate(rows, 1):
                if batched_scope is not None and candidate["sources"][0]["source_id"] not in batched_scope:
                    continue
                key = candidate["retrieval_key"]
                matches = [candidate]
                if target:
                    if key not in checked:
                        checked[key] = method_hits(candidate, target, subjects)
                    matches = checked[key]
                elif datasets:
                    if key not in checked:
                        checked[key] = dataset_hits(candidate, dataset_names.get(candidate["sources"][0]["source_id"], []))
                    matches = checked[key]
                for row in matches:
                    key = row["retrieval_key"]
                    if key in seen_in_query:
                        continue
                    seen_in_query.add(key)
                    section = " ".join(str(s.get("section") or "") for s in row.get("sources") or []).casefold()
                    relevant_section = any(name in section for name in plan["target_sections"])
                    scores[key] = scores.get(key, 0) + (1.15 if relevant_section else 1) / (constant + rank)
                    items.setdefault(key, row)
        pools[sid], repeated = drop_repeated_text([items[k] for k in sorted(items, key=lambda k: -scores[k])])
        run.counts["repeated_text_removed"] += repeated
        if target:
            pools[sid] = distinct_method_hits(pools[sid])
        elif datasets:
            pools[sid] = best_dataset_declarations(pools[sid])
    if not multiple:
        selected = next(iter(pools.values()), [])[:pool_size]
    else:
        # Interleave candidates before the bounded reranker so a prolific paper cannot starve others.
        from itertools import zip_longest
        candidates = [row for turn in zip_longest(*pools.values()) for row in turn if row is not None]
        if run.budget:
            candidates = candidates[:run.budget]
        ranked, rerank = rank_evidence(plan["standalone_question"], candidates, max(pool_size, len(scopes)),
                                       _rank_options(config))
        run.counts["cross_query_rerank_candidates"] += rerank["candidates"]
        if on_stage:
            on_stage({"stage": "rerank", "status": "completed", "scope": "merged_queries", **rerank})
        if source_ids is None:
            selected = ranked[:pool_size]
        else:
            ranked_rows = {row["retrieval_key"]: row for row in ranked}
            ranked_keys = {key: i for i, key in enumerate(ranked_rows)}
            for pool in pools.values():
                pool.sort(key=lambda r: ranked_keys.get(r["retrieval_key"], len(ranked)))
                # The ranked copies carry this ranking's scores, including any rerank judgement.
                pool[:] = [ranked_rows.get(r["retrieval_key"], r) for r in pool]
            selected = [row for turn in zip_longest(*pools.values()) for row in turn if row is not None][:pool_size]
    plan["coverage"] = [{"source_id": sid, "has_candidate": bool(pool)} for sid,pool in pools.items() if sid]
    if batched_scope is not None:
        seen = {r["sources"][0]["source_id"] for r in selected}
        plan["coverage"] = [{"source_id": sid, "has_candidate": sid in seen} for sid in source_ids]
    run.candidates_ranked = len(selected)
    if run.covers_needs:
        selected, needs = _cover_requirements(config, database, run, plan, selected, top_k, pool_size,
                                             source_ids, evidence_scope, documents, target, subjects,
                                             dataset_names if datasets else None)
        plan["evidence_needs"] = needs
        selected_sources = {s["source_id"] for row in selected for s in row["sources"]}
        for item in plan["coverage"]:
            item["has_candidate"] |= item["source_id"] in selected_sources
        if on_stage:
            on_stage({"stage": "evidence_needs", "items": needs, "retry_count": run.extra_queries, "status": "completed"})
    elif focused:
        from .evidence_selection import select_evidence
        try:
            selected, selection_trace = select_evidence(plan, selected, top_k, source_ids)
        except (ArithmeticError, KeyError, TypeError, ValueError, RuntimeError):
            # Ranking features are optional. The upstream pool already passed original-source validation.
            selection_trace = {"stage": "evidence_selection", "status": "fallback", "candidates": len(selected),
                               "selected": min(top_k, len(selected)), "extra_model_calls": 0}
            selected = selected[:top_k]
        if on_stage:
            on_stage(selection_trace)
    else:
        selected = selected[:top_k]
    for row in selected:
        if row.get("claim_score"):
            row.setdefault("ranking_details", {})["claim_features"] = row["claim_score"]
    if on_stage:
        on_stage(run.snapshot())
    if datasets and on_stage:
        on_stage({"stage": "question_relevance", "status": "completed" if selected else "insufficient",
                  "facet": "dataset_usage", "checked": len(checked), "selected": len(selected),
                  "reason": None if selected else "no_dataset_usage_evidence"})
    if target and on_stage:
        on_stage({"stage": "question_relevance", "status": "completed" if selected else "insufficient",
                  "checked": len(checked), "selected": len(selected),
                  "reason": None if selected else "no_method_evidence"})
    return selected


def _cover_requirements(config, database, run, plan, pool, top_k, pool_size, source_ids,
                        evidence_scope, documents, target, subjects, dataset_names=None):
    from .evidence_needs import coverage_selection, need_query
    from .method_relevance import method_hits
    chosen, needs = coverage_selection(plan, pool, top_k, source_ids)
    gap = next((item for item in needs if item["status"] != "direct"), None)
    if gap is None or run.name == "A5-no-retry" or evidence_scope == "wiki":
        return chosen, needs
    sid = gap["source_id"] or ""
    if run.name == "A5-no-independent":
        sid = sid or next(iter(run.guides), "")
        if sid not in run.guides:
            return chosen, needs
    query = run.content_question
    if run.name != "A5-untargeted":
        query = " ".join([need_query(gap), *plan.get("entities", [])[:3], query])[:800]
    run.extra_queries += 1
    found = database.search_source_chunks(query, source_id=sid, limit=min(12, pool_size))
    run.record("need_retry", len(found))
    scope = {sid} if sid else (set(source_ids) if source_ids is not None else None)
    raw = _original_candidates(config, database, found, scope, documents)
    if target:
        raw = [match for row in raw for match in method_hits(row, target, subjects)]
    if dataset_names is not None:
        from .dataset_relevance import best_dataset_declarations, dataset_hits
        raw = best_dataset_declarations([hit for row in raw for hit in dataset_hits(row, dataset_names.get(row["sources"][0]["source_id"], []))])
    known = {r["retrieval_key"] for r in pool}
    novel = []
    for row in raw:
        key = row["retrieval_key"]
        if key not in known:
            novel.append({**row, "retrieval_signals": ["need_retry"]})
            known.add(key)
    if not novel:
        return chosen, needs
    # Put current coverage first when reserving a few slots for new candidates.
    # The final selector never sees more candidates than the specified budget.
    fresh = novel[:max(1, pool_size // 3)]
    run.counts["need_retry_novel_considered"] += len(fresh)
    old_keys = {r["retrieval_key"] for r in chosen}
    incumbents = [*chosen, *(r for r in pool if r["retrieval_key"] not in old_keys)]
    combined = incumbents[:pool_size - len(fresh)] + fresh
    improved, revised = coverage_selection(plan, combined, top_k, source_ids)
    before = {(item["source_id"], item["need"]) for item in needs if item["status"] == "direct"}
    after = {(item["source_id"], item["need"]) for item in revised if item["status"] == "direct"}
    run.candidates_ranked = max(run.candidates_ranked, len(combined))
    if after > before:
        run.counts["need_retry_direct_gained"] += len(after - before)
        return improved, revised
    return chosen, needs
