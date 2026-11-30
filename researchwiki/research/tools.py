"""Scoped read-only views of existing paper search, section, Claim and experiment indexes."""

from __future__ import annotations

from dataclasses import replace
from ..qa.acquisition import acquire_evidence
import re
from ..qa.retrieval import _manifest_pages, _validated_span, _original_candidates, query_terms, weighted_rank
from ..qa.paper_reading import _named_source, paper_sections
from ..graph.retrieval import _current_claims, _current_hits
from ..extraction.experiments import checked_pdf, read_cache
from ..qa.paper_reading import _wiki_cues

TOOLS = {
    "search_papers": ("query", "limit"),
    "search_evidence": ("query", "source_id", "limit"),
    "search_original": ("query", "source_id", "limit"),
    "read_sections": ("source_id", "section", "query", "limit"),
    "read_wiki": ("page_id", "query", "limit"),
    "get_claims": ("source_id", "query", "limit"),
    "get_experiments": ("source_id", "query", "limit"),
    "find_related_papers": ("source_id", "limit"),
}
SECTIONS = {"methods", "overview", "module", "experiments", "limitations", "detailed", "transfer"}


_SINGULAR_PAPER = re.compile(
    r"这(?:一)?篇|那(?:一)?篇|该(?:篇?论文|研究|文)|这项研究|\b(?:this|that|the selected) (?:paper|study|article)\b",
    re.I,
)
_PAPER_REFERENCE = re.compile(
    r"这些(?:论文|文章|研究)|这[两二三几]篇|上述(?:论文|研究|文章)|它们|这几个研究"
    r"|\b(?:these|those|the selected) (?:papers|studies|articles)\b|^\s*(?:they|their)\b",
    re.I,
)


def resolve_scope(db, question, selection, history=()):
    return resolve_scope_with_origin(db, question, selection, history)[0]


def resolve_scope_with_origin(db, question, selection, history=()):
    """A named selection remains a hard boundary through consecutive paper references."""
    papers = {
        p["id"]: p["title"] for p in db.list_papers(page_size=100000)["items"] if p["status"] != "DELETED"
    }

    def titles_in(text):
        named, _ = _named_source(db, text)
        named = set(named or ())
        for title in re.findall(r"《([^》]+)》", text):
            exact = {
                sid for sid, known in papers.items() if title.strip().casefold() == known.strip().casefold()
            }
            matched, _ = _named_source(db, title)
            if not exact and not matched:
                return None
            named.update(exact or matched)
        return named

    named = titles_in(question)
    if named is None:
        return {}, "unresolved"
    origin = "selected" if selection is not None else "named" if named else "library"
    singular = _SINGULAR_PAPER.search(question)
    if not named and (singular or _PAPER_REFERENCE.search(question)):
        if selection is None:
            for turn in reversed(history):
                prior = turn.get("question", "")
                named = titles_in(prior)
                if named:
                    origin = "history"
                    break
                if named is None or not (_SINGULAR_PAPER.search(prior) or _PAPER_REFERENCE.search(prior)):
                    break
            if not named or (singular and len(named) != 1):
                return {}, "unresolved"
        elif singular and len(selection) != 1:
            return {}, "unresolved"
    allowed = set(papers) if selection is None else set(selection) & papers.keys()
    if named:
        allowed.intersection_update(named)
    catalog = {f"P{i}": (sid, papers[sid]) for i, sid in enumerate(sorted(allowed), 1)}
    return catalog, origin


class ResearchTools:
    def __init__(self, config, db, run, catalog, scope):
        self.config, self.db, self.run, self.catalog, self.scope = config, db, run, catalog, scope
        self.documents = {}
        self.manifest = None
        self.allowed = set(TOOLS)
        if scope == "wiki":
            self.allowed -= {"search_original", "read_sections", "get_experiments"}
        if scope == "raw":
            self.allowed -= {"read_wiki", "get_claims", "find_related_papers"}

    def acquire(self, query, scope, ids, limit, *, expand=True, meter=None):
        if ids == []:
            return []
        # A direct discovery (the pre-plan library shortlist) also consumes
        # one of the existing tool slots.
        if meter is None:
            meter = self.run.tool_slot()
        self.run.read_slot(len(ids) if ids is not None else 1)
        cfg = self.config
        retrieval = {**cfg.retrieval, "evidence_strategy": "A2"}
        for key in ("vector", "rerank"):
            retrieval[key] = {**(retrieval.get(key) or {}), "_request_meter": meter}
        if str(retrieval["rerank"].get("provider") or "").lower() == "llm":
            # Grading passages with the chat model would spend this run's few model requests on every tool call.
            retrieval["rerank"] = {"enabled": False}

        def trace(event):
            self.run.check()
            if event["stage"] == "parallel_retrieval" and event["status"] == "running":
                with self.run.lock:
                    self.run.queries += 1

        hits = acquire_evidence(
            # Deep-analysis tools keep their pinned retrieval. Automatic routing applies to ordinary questions only.
            replace(cfg, retrieval=retrieval, qa={**cfg.qa, "knowledge_route": False}),
            self.db,
            query,
            limit,
            scope,
            trace,
            source_ids=ids,
            documents=self.documents,
            expand=expand,
            source_only_terms=True,
        )
        self.run.check()
        return _current_hits(cfg, hits)

    def discover(self, query, limit, *, whole_library=False, meter=None):
        """Rank papers using evidence in originals (including abstracts), Wiki and title hits."""
        ids = [sid for sid, _ in self.catalog.values()]
        if not ids:
            return []
        by_id = {sid: h for h, (sid, _) in self.catalog.items()}
        hits = self.acquire(query, self.scope, None if whole_library else ids, max(limit, 8), expand=False, meter=meter)
        ranks = {
            r["id"]: 1 / (4 + rank)
            for rank, r in enumerate(
                weighted_rank(
                    query, [{"id": h, "title": t, "content": t} for h, (_, t) in self.catalog.items()], limit
                )
            )
        }
        seen = set()
        for rank, row in enumerate(hits):
            handle = by_id.get(row["sources"][0]["source_id"])
            if handle and handle not in seen:
                ranks[handle] = ranks.get(handle, 0) + 1 / (2 + rank)
                seen.add(handle)
        return sorted(ranks, key=ranks.get, reverse=True)[:limit]

    def menu(self):
        return {k: list(TOOLS[k]) for k in sorted(self.allowed)}

    def call(self, name, args):
        self.run.check()
        if (
            not isinstance(name, str)
            or name not in self.allowed
            or not isinstance(args, dict)
            or args.keys() - set(TOOLS[name])
        ):
            raise ValueError("工具或参数未获授权")
        limit = args.get("limit", 8)
        if type(limit) is not int or not 1 <= limit <= 8:
            limit = 8
        query = args.get("query", "")
        if (
            not isinstance(query, str)
            or len(query) > 500
            or (name.startswith("search") and not query.strip())
        ):
            raise ValueError("检索词为空或过长")
        handle = args.get("source_id")
        if handle is not None and (not isinstance(handle, str) or handle not in self.catalog):
            raise ValueError("论文不在子任务的授权范围")
        if name in {"read_sections", "get_claims", "get_experiments", "find_related_papers"} and not handle:
            raise ValueError("工具需要一个有效论文编号")
        if name == "read_sections" and (
            not isinstance(args.get("section"), str) or args["section"] not in SECTIONS
        ):
            raise ValueError("未知章节类型")
        if name == "read_wiki" and (not isinstance(args.get("page_id"), str) or len(args["page_id"]) > 80):
            raise ValueError("无效的 Wiki 稳定编号")
        key = (
            self.scope,
            tuple(sorted((h, sid) for h, (sid, _) in self.catalog.items())),
            name,
            handle,
            args.get("page_id"),
            args.get("section"),
            query.strip(),
            limit,
        )
        out = self.run.read_once(key, lambda: self._execute(name, args, query, handle, limit))
        if out.get("reused") and out.get("evidence"):
            # A reviewer or importer can change sources between two worker calls.
            entries = out["evidence"]
            hits = _current_hits(self.config, [self.run.registry[e["id"]] for e in entries])
            live = {h["retrieval_key"] for h in hits}
            documents = {}
            valid = []
            for entry in entries:
                item = self.run.registry[entry["id"]]
                if item["retrieval_key"] in live and _validated_span(
                    self.config, self.db, item["sources"][0], documents
                ):
                    valid.append(entry)
            if len(valid) != len(entries):
                return {"reused": True, "evidence": valid}
        return out

    def _execute(self, name, args, query, handle, limit):
        meter = self.run.tool_slot()
        sid = self.catalog[handle][0] if handle else None
        if name not in {"search_original", "search_papers", "search_evidence"}:
            self.run.read_slot()
        if name == "search_papers":
            handles = self.discover(query, limit, meter=meter)
            papers = []
            for h in handles:
                entry = {"paper": h, "title": self.catalog[h][1]}
                if self.scope != "raw":
                    pages = self.db.list_pages_for_source(self.catalog[h][0])
                    entry["wiki_pages"] = [
                        {"id": p["stable_id"], "title": p["title"]} for p in pages if p.get("stable_id")
                    ][:8]
                papers.append(entry)
            return {"papers": papers}
        if name == "find_related_papers":
            page = self.db.conn.execute(
                "SELECT id FROM wiki_pages WHERE stable_id=?", ("paper:" + sid,)
            ).fetchone()
            peers = self.db.related_pages(page["id"], limit=100) if page else []
            related_ids = {
                p["id"] for p in peers if p["type"] == "paper" and set(p["reasons"]) - {"same_type"}
            }
            papers = []
            for h, (owner, title) in self.catalog.items():
                target = self.db.conn.execute(
                    "SELECT id FROM wiki_pages WHERE stable_id=?", ("paper:" + owner,)
                ).fetchone()
                if target and target["id"] in related_ids:
                    papers.append({"paper": h, "title": title})
            return {"papers": papers[:limit]}
        if name in {"search_original", "search_evidence"}:
            ids = [sid] if sid else [owner for owner, _ in self.catalog.values()]
            hits = self.acquire(query, "raw" if name == "search_original" else self.scope, ids, limit, meter=meter)
        elif name == "read_sections":
            result = paper_sections(
                self.config,
                self.db,
                {"source_id": sid, "intent": args["section"], "query": query},
                "raw",
                limit=limit,
                documents=self.documents,
            )
            hits = result[0] if result else []
        elif name == "get_experiments":
            # Records guide discovery. Only independently located original text is citable.
            source = self.db.get_source(sid) or {}
            if source.get("deleted_at") or not source.get("raw_path"):
                return {"evidence": []}
            raw = self.config.root / source["raw_path"]
            if raw.suffix.lower() != ".pdf":
                return {"evidence": [], "experiment_guides": []}
            records = read_cache(self.config.root, sid, pdf_content=checked_pdf(raw, sid))["records"]
            terms = set(query_terms(query))
            keys = ("method_name", "dataset", "dataset_version", "split", "metric", "value")

            def score(row):
                return sum(t in " ".join(str(row.get(k, "")) for k in keys).lower() for t in terms)

            rows = sorted(records, key=score, reverse=True)[:limit]
            guides = [{k: r.get(k) for k in keys} for r in rows]
            query = " ".join(
                [query, *[str(r.get("dataset") or "") + " " + str(r.get("metric") or "") for r in rows[:2]]]
            )
            self.run.read_slot()
            indexed = self.db.search_source_chunks(query, limit=limit, source_id=sid)
            return {
                **self.expose(_original_candidates(self.config, self.db, indexed, {sid}, self.documents)),
                "experiment_guides": guides,
            }
        else:
            if self.manifest is None:
                self.manifest = {p["id"]: p for p in _manifest_pages(self.config).values()}
            key = args.get("page_id")
            if key in self.catalog:
                key = "paper:" + self.catalog[key][0]
            if key and not re.fullmatch(r"paper:[a-f0-9]{64}|(?:method|topic|dataset):[a-f0-9]{16}", key):
                raise ValueError("Wiki 页面编号无效")
            page = self.manifest.get("paper:" + sid if name == "get_claims" else key, {})
            owners = {s for s, _ in self.catalog.values()}
            if (
                not owners.intersection(page.get("sources", []))
                or not self.db.conn.execute(
                    "SELECT 1 FROM wiki_pages WHERE stable_id=?", (page["id"],)
                ).fetchone()
            ):
                return {"evidence": []}
            hits = []
            for owner in sorted(owners.intersection(page["sources"])):
                origin = self.manifest.get("paper:" + owner, {})
                if not origin:
                    continue
                allowed = {c.get("claim_id") for c in page.get("claims", []) if c.get("source_id") == owner}
                for claim in _current_claims(self.config, owner, origin["path"], origin):
                    cid = claim["claim_id"]
                    if cid not in allowed:
                        continue
                    ref = {
                        **claim["evidence"],
                        "claim_id": cid,
                        "source_id": owner,
                        "verification_status": "supported",
                    }
                    hits.append(
                        {
                            "title": origin["title"],
                            "path": origin["path"],
                            "type": "paper",
                            "retrieval_key": "wiki:" + owner + ":" + cid,
                            "evidence_type": "supported_claim",
                            "verification_status": "supported",
                            "claim_id": cid,
                            "content": claim["statement"],
                            "sources": [ref],
                            "retrieval_signals": ["wiki_claim"],
                        }
                    )
            if query:
                hits = weighted_rank(query, hits, limit) or hits[:limit]
            hits = hits[:limit]
            if name == "read_wiki" and page.get("type") == "paper" and len(page["sources"]) == 1:
                # Paper-only guidance excludes personal notes and cannot enter the evidence registry.
                cues = _wiki_cues(self.config, self.db, page["sources"][0], "detailed")
                return {**self.expose(hits), "wiki_guides": {k: v[:450] for k, v in list(cues.items())[:4]}}
        return self.expose(hits)

    def expose(self, hits):
        result = []
        owners = {sid: h for h, (sid, _) in self.catalog.items()}
        for item in hits:
            s = item["sources"][0]
            if s.get("source_id") not in owners or not s.get("parser_id") or not s.get("parser_version"):
                continue
            span = _validated_span(self.config, self.db, s, self.documents)
            if not span:
                continue
            eid = self.run.register({**item, "sources": [span]})
            result.append(
                {
                    "id": eid,
                    "paper": owners[span["source_id"]],
                    "section": span.get("section", ""),
                    "page": span["page_number"],
                    "quote": span["evidence_text"][:850],
                }
            )
        return {"evidence": result}
