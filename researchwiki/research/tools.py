"""Scoped read-only views of existing paper search, section, Claim and experiment indexes."""

from __future__ import annotations

from itertools import zip_longest
import re
from ..qa.retrieval import _manifest_pages, _validated_span, _original_candidates, query_terms, weighted_rank
from ..qa.paper_reading import _named_source, paper_sections
from ..graph.retrieval import _current_claims
from ..extraction.experiments import checked_pdf, read_cache
from ..qa.paper_reading import _wiki_cues

TOOLS = {
    "search_papers": ("query", "limit"),
    "search_original": ("query", "source_id", "limit"),
    "read_sections": ("source_id", "section", "query", "limit"),
    "read_wiki": ("page_id", "query", "limit"),
    "get_claims": ("source_id", "query", "limit"),
    "get_experiments": ("source_id", "query", "limit"),
    "find_related_papers": ("source_id", "limit"),
}
SECTIONS = {"methods", "overview", "module", "experiments", "limitations", "detailed", "transfer"}


def resolve_scope(db, question, selection, history=()):
    papers = {
        p["id"]: p["title"] for p in db.list_papers(page_size=100000)["items"] if p["status"] != "DELETED"
    }
    named, _ = _named_source(db, question)
    quoted = re.findall(r"《([^》]+)》", question)
    for title in quoted:
        exact = {sid for sid, known in papers.items() if title.strip().casefold() == known.strip().casefold()}
        matched, _ = _named_source(db, title)
        if not exact and not matched:
            return {}
        named = set(named) | exact | set(matched)
    if (
        (selection is None or len(selection) != 1)
        and not named
        and history
        and re.search(r"这篇|这些论文|该文|this paper|these papers", question, re.I)
    ):
        named, _ = _named_source(db, history[-1].get("question", ""))
    singular = re.search(r"这篇论文|该篇论文|this (?:paper|study)|the selected paper", question, re.I)
    if not named and (
        (singular and (selection is None or len(selection) != 1)) or re.search(r"《[^》]+》", question)
    ):
        return {}
    allowed = set(papers) if selection is None else set(selection) & papers.keys()
    if named:
        allowed.intersection_update(named)
    return {f"P{i}": (sid, papers[sid]) for i, sid in enumerate(sorted(allowed), 1)}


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
        limit = args.get("limit", 4)
        if type(limit) is not int or not 1 <= limit <= 8:
            raise ValueError("limit 必须为 1–8")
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
        self.run.tool_slot()
        sid = self.catalog[handle][0] if handle else None
        if name != "search_original":
            self.run.read_slot()
        if name == "search_papers":
            ranks = weighted_rank(
                query, [{"title": t, "id": h, "content": t} for h, (_, t) in self.catalog.items()], limit
            )
            papers = []
            for r in ranks:
                h = r["id"]
                entry = {"paper": h, "title": r["title"]}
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
        if name == "search_original":
            batches = []
            for owner, _ in [self.catalog[handle]] if handle else self.catalog.values():
                if batches and self.run.reads >= self.run.max_reads:
                    break
                self.run.read_slot()
                rows = self.db.search_source_chunks(query, limit=limit, source_id=owner)
                batches.append(_original_candidates(self.config, self.db, rows, {owner}, self.documents))
            hits = [r for group in zip_longest(*batches) for r in group if r][:limit]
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
