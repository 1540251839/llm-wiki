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


def _validated_span(config: Any, database: Any, span: Dict[str, Any], documents: Dict[Any, Any]) -> Dict[str, Any]:
    """Check the current immutable file and parser slice, never a model locator."""
    from ..parsing.pdf import parse_file
    source_id = str(span.get("source_id") or span.get("sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", source_id):
        return {}
    parser_id = str(span.get("parser_id") or "")
    cache_key = (source_id, parser_id)
    if cache_key not in documents:
        record = database.get_source(source_id) or {}
        if not record or record.get("deleted_at"):
            documents[cache_key] = None
        else:
            raw_path = Path(str(record.get("raw_path") or span.get("raw_path") or ""))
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
    cached = documents[cache_key]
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


def _manifest_claims(config):
    try:
        manifest = json.loads((config.wiki_root / "manifest.json").read_text(encoding="utf-8"))
        return {str((config.root / page["path"]).resolve()): page.get("claims", [])
                          for page in manifest.get("pages", []) if isinstance(page, dict)}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def retrieve_hybrid(config: Any, database: Any, question: str, top_k: int = 8,
                    evidence_scope: str = "hybrid",
                    on_stage: Optional[Callable[[Dict[str, Any]], None]] = None,
                    source_id: str = "", validated_documents: Optional[dict] = None,
                    query_vectors: Optional[dict] = None, local_rank_only: bool = False,
                    claims_by_path: Optional[dict] = None, candidate_limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """Recall supported Wiki claims and exact original-text spans in one pass.

    A retrieval identity names an evidence object, never a shared SQLite integer
    or just its source document. This list is already ranked for QA consumption.
    """
    if evidence_scope not in {"hybrid", "wiki"}:
        raise ValueError("evidence_scope must be hybrid or wiki")
    if not question.strip() or top_k <= 0:
        return []
    from ..retrieval.search import search, fusion_settings
    from ..retrieval.vector import source_vector_search
    from ..retrieval.ranking import fuse_rankings, rank_evidence
    def emit(stage: str, status: str = "completed", **detail: Any) -> None:
        if on_stage:
            on_stage({"stage": stage, "status": status, **detail})
    top_k = min(int(top_k), 100)
    recall_k = min(100, max(top_k * 4, 24))
    named_ids, residual_question = named_paper_scope(database, question)
    source_scope = {source_id} if source_id else named_ids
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
                        fusion_config=fusion, embedding_context=vector_context, **scope_args)
    if query_vectors is not None:
        query_vectors[question] = dict(vector_context)
    if claims_by_path is None:
        claims_by_path = _manifest_claims(config)
    documents = validated_documents if validated_documents is not None else {}
    supported, seen = [], set()
    for page in wiki_pages:
        path = Path(str(page.get("path") or ""))
        if not path.is_absolute():
            path = config.root / path
        for claim in claims_by_path.get(str(path.resolve()), []):
            if not isinstance(claim, dict) or (claim.get("verification") or {}).get("status") != "supported":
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
            # A match elsewhere in the page cannot make an unrelated claim relevant.
            matched = weighted_rank(question, [candidate], top_k=1)
            if not matched and not any(signal in page.get("retrieval_signals", []) for signal in ("vector", "graph")):
                continue
            seen.add(key)
            supported.append(candidate)
    supported.sort(key=lambda value: (-float(value.get("hybrid_score") or 0),
                   -float(next(iter(weighted_rank(question, [value], top_k=1)), {}).get("score") or 0), value["retrieval_key"]))
    original = []
    if evidence_scope == "hybrid":
        if source_scope is None:
            raw_rows = database.search_source_chunks(question, limit=min(40, recall_k))
        else:
            raw_rows = [row for source_id in sorted(source_scope)
                        for row in database.search_source_chunks(residual_question or question,
                                   limit=min(40, recall_k), source_id=source_id)]
        vectors = source_vector_search(database, question, config.retrieval.get("vector", {}), recall_k,
                                       query_vector=vector_context.get("query_vector", []), source_scope=source_scope)
        raw_rows = fuse_rankings([("original_text", raw_rows, fusion["keyword_weight"]),
                                  ("source_vector", vectors, fusion["vector_weight"])], fusion["rank_constant"])
        for row in raw_rows:
            if source_scope is not None and str(row.get("source_id") or "") not in source_scope:
                continue
            span = _validated_span(config, database, row, documents)
            if not span:
                continue
            key = "raw:" + span["source_id"] + ":" + str(span["page_number"]) + ":" + str(span["char_start"]) + ":" + str(span["char_end"])
            if key in seen:
                continue
            seen.add(key)
            span.update(confidence="raw_excerpt", verification_status="raw_excerpt", evidence_type="raw_excerpt")
            row.pop("id", None)
            row.pop("page_id", None)
            original.append({**row, "retrieval_key": key, "evidence_type": "raw_excerpt", "verification_status": "raw_excerpt",
                             "title": str(row.get("title") or span["original_name"]), "type": "source",
                             "path": span["raw_path"], "content": span["evidence_text"], "sources": [span],
                             "retrieval_signals": row.get("retrieval_signals") or ["original_text"],
                             "score": float(row.get("score") or 0)})
    emit("parallel_retrieval", wiki_pages=len(wiki_pages), raw_candidates=len(original),
         vector_status=vector_context.get("vector_status", "disabled"),
         parallel_embedding=bool(vector_context.get("parallel_embedding")))
    emit("evidence_validation", supported_claims=len(supported), valid_raw_excerpts=len(original))
    # Bound both channels before expensive reranking/MMR, and retain both kinds.
    candidates = supported[:recall_k] + original[:recall_k]
    candidates.sort(key=lambda item: -float(item.get("normalized_retrieval_score") or 0))
    emit("rerank", "running", candidates=len(candidates))
    rank_options = {**config.retrieval, "rerank": {"enabled": False}} if local_rank_only else config.retrieval
    ranked, ranking_stats = rank_evidence(question, candidates, recall_k, rank_options)
    emit("rerank", **ranking_stats)
    expanded, expanded_keys = [], set()
    for item in ranked:
        item = _expand_raw_context(config, database, item, documents)
        if item["retrieval_key"] in expanded_keys:
            continue
        expanded_keys.add(item["retrieval_key"])
        expanded.append(item)
    selected = expanded[:candidate_limit or top_k]
    if top_k >= 2 and selected:
        for kind in ("supported_claim", "raw_excerpt"):
            if not any(item.get("evidence_type") == kind for item in selected):
                alternate = next((item for item in expanded[top_k:] if item.get("evidence_type") == kind), None)
                if alternate:
                    selected[-1] = alternate
    emit("context_expansion", selected=len(selected), expanded=sum(bool(item.get("expansion")) for item in selected))
    return selected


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
        if valid and valid["char_start"] <= start and end <= valid["char_end"] and len(valid["evidence_text"]) <= maximum:
            start, end, kind = valid["char_start"], valid["char_end"], "parent"
    for adjacent in list(context.get("neighbors") or [])[:neighbor_count * 2]:
        neighbor = _validated_span(config, database, {**adjacent, "source_id": source_id}, documents)
        if not neighbor or neighbor["page_number"] != page_number:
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


def retrieve_plan(config, database, plan, top_k, evidence_scope, source_ids, on_stage=None):
    """Fuse each paper's query variants before allocating seats in one final context."""
    from ..retrieval.ranking import rank_evidence
    from ..retrieval.search import fusion_settings
    from .method_relevance import distinct_method_hits, handling_target, method_hits, requested_subjects
    queries = plan["queries"]
    named, _ = named_paper_scope(database, plan["standalone_question"])
    target = handling_target(plan["standalone_question"])
    subjects = requested_subjects(plan["standalone_question"]) if target else []
    if named:
        # A selected library subset is a hard upper bound. Explicitly named
        # papers (including resolved follow-ups) may narrow it further.
        source_ids = sorted(named) if source_ids is None else [sid for sid in source_ids if sid in named]
    scopes = source_ids if source_ids is not None else [""]
    focused = config.retrieval.get("evidence_selection") is True
    pool_size = min(100, top_k * 3) if focused else top_k
    candidate_limit = pool_size if focused else None
    if target:
        candidate_limit = max(32, pool_size)
    documents, vectors, pools = {}, {}, {}
    checked = {}
    multiple = len(scopes) * len(queries) > 1
    constant = fusion_settings(config.retrieval.get("fusion"))["rank_constant"]
    claims_by_path = _manifest_claims(config)
    for sid in scopes:
        if sid:
            source = database.get_source(sid)
            if not source or source.get("deleted_at"):
                pools[sid] = []
                continue
        scores, items = {}, {}
        for query in queries:
            rows = retrieve_hybrid(config, database, query, max(top_k, 8) if multiple else top_k,
                                   evidence_scope, on_stage, source_id=sid, validated_documents=documents,
                                   query_vectors=vectors, local_rank_only=multiple, claims_by_path=claims_by_path,
                                   candidate_limit=candidate_limit)
            seen_in_query = set()
            for rank, candidate in enumerate(rows, 1):
                key = candidate["retrieval_key"]
                matches = [candidate]
                if target:
                    if key not in checked:
                        checked[key] = method_hits(candidate, target, subjects)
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
        pools[sid] = [items[k] for k in sorted(items, key=lambda k: -scores[k])]
        if target:
            pools[sid] = distinct_method_hits(pools[sid])
    if not multiple:
        selected = next(iter(pools.values()), [])[:pool_size]
    else:
        # Interleave candidates before the bounded reranker so a prolific paper cannot starve others.
        from itertools import zip_longest
        candidates = [row for turn in zip_longest(*pools.values()) for row in turn if row is not None]
        ranked, _ = rank_evidence(plan["standalone_question"], candidates, max(pool_size, len(scopes)), config.retrieval)
        if source_ids is None:
            selected = ranked[:pool_size]
        else:
            ranked_keys = {row["retrieval_key"]: i for i,row in enumerate(ranked)}
            for pool in pools.values():
                pool.sort(key=lambda r: ranked_keys.get(r["retrieval_key"], len(ranked)))
            selected = [row for turn in zip_longest(*pools.values()) for row in turn if row is not None][:pool_size]
    plan["coverage"] = [{"source_id": sid, "has_candidate": bool(pool)} for sid,pool in pools.items() if sid]
    if focused:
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
    if target and on_stage:
        on_stage({"stage": "question_relevance", "status": "completed" if selected else "insufficient",
                  "checked": len(checked), "selected": len(selected),
                  "reason": None if selected else "no_method_evidence"})
    return selected
