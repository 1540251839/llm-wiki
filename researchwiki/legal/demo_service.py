"""Read-only, evidence-bounded demo endpoints over reviewed legal knowledge.

No unsupported legal assertions, no invented case labels, and no production
legal decision automation. The answer is an extractive evidence digest.
"""
from __future__ import annotations

from datetime import date
import hashlib
import re
from typing import Optional

from .cases.store import CaseStore, tokens
from .procedure_store import ProcedureStore
from .query.intent_router import analyze
from .schema import ParsedLaw


def laws_search(legal, query: str = "", *, as_of: Optional[date] = None,
                top_k: int = 12) -> list[dict]:
    q_terms = set(tokens(query)) if query else set()
    when = as_of or date.today()
    rows = legal._rows("SELECT * FROM legal_versions WHERE review_status='approved'")
    found = []
    for row in rows:
        if not legal.source_valid(row):
            continue
        law = ParsedLaw.model_validate_json(row["payload"])
        meta = law.metadata
        if (meta.status not in ({"historical", "current"} if as_of else {"current"}) or
                not meta.effective_from or when < meta.effective_from or
                meta.effective_to is not None and when >= meta.effective_to):
            continue
        title_terms = set(tokens(" ".join([meta.law_name] + meta.aliases)))
        for article in law.articles:
            content_terms = set(tokens(article.text[:4500]))
            matched_title = len(q_terms & title_terms)
            matched_body = len(q_terms & content_terms)
            if query and not matched_title and not matched_body and query not in article.article_label:
                continue
            score = matched_title * 2.2 + matched_body + (8 if article.article_label in query and len(article.article_label) > 2 else 0)
            found.append({"article_id": article.article_id,
                          "law_version_id": law.law_version_id,
                          "law_name": meta.law_name, "version": meta.version_label,
                          "article_label": article.article_label,
                          "text": article.text[:2000],
                          "source_spans": [s.model_dump(mode="json") for s in article.spans],
                          "source_url": meta.source_url,
                          "source_id": law.source_id,
                          "review_status": "approved",
                          "score": round(score, 2),
                          "effective_from": meta.effective_from.isoformat(),
                          "effective_to": meta.effective_to.isoformat() if meta.effective_to else None})
    found.sort(key=lambda d: (-d["score"], d["law_name"], d["article_label"]))
    return found[:max(1, min(top_k, 30))]


def overview(legal, procedures: ProcedureStore, cases: CaseStore) -> dict:
    valid_laws = [x for x in legal.list_laws(limit=200) if x["source_valid"]]
    return {"law_versions": len(valid_laws), "procedures": len(procedures.list()),
            "cases": cases.count(), "lecard_queries": cases.query_count(),
            "mode": "public_data_only", "ui": "demonstration",
            "note": "统计为实际入库并可用的数据；法律和程序须人工审核，案例仅作检索参考。"}


def graph(legal, procedures: ProcedureStore, cases: CaseStore, *, max_laws: int = 8,
          max_articles: int = 35) -> dict:
    nodes, edges, visited = [], [], set()
    def node(nid: str, title: str, kind: str):
        if nid not in visited:
            visited.add(nid)
            nodes.append({"id": nid, "label": title, "kind": kind})
    def edge(source: str, target: str, rel: str):
        eid = hashlib.sha256((source + rel + target).encode("utf-8")).hexdigest()[:16]
        edges.append({"id": "edge:" + eid, "source": source, "target": target, "relation": rel})
    law_rows = [row for row in legal.list_laws(limit=max_laws) if row["source_valid"]]
    valid_articles = set()
    for summary in law_rows:
        try:
            law = legal.version(summary["law_version_id"])["law"]
        except KeyError:
            continue
        node(law.law_version_id, law.metadata.law_name + "（" + law.metadata.version_label + "）", "law")
        for a in law.articles[:max_articles]:
            node(a.article_id, a.article_label, "article")
            edge(law.law_version_id, a.article_id, "CONTAINS")
            valid_articles.add(a.article_id)
    for item in procedures.list(limit=50):
        p = procedures.get(item["procedure_id"])["procedure"]
        if not any(aid in valid_articles for req in p["requirements"] for aid in req["article_ids"]):
            continue
        node(p["procedure_id"], p["name"], "procedure")
        for req in p["requirements"]:
            for aid in req["article_ids"]:
                if aid in valid_articles:
                    edge(aid, p["procedure_id"], "GOVERNS")
    return {"nodes": nodes, "edges": edges,
            "note": "仅含已审核法规、条款及程序来源关系；案例不能因文字相似就自动建立法条引用关系。"}


def evidence_answer(legal, procedures: ProcedureStore, cases: CaseStore,
                    query: str, *, as_of: Optional[date] = None, top_k: int = 5) -> dict:
    plan = analyze(query, as_of=as_of)
    sections = []
    citations = []
    received = set()
    if any(task.collection == "law" for task in plan.tasks):
        hits = laws_search(legal, query, as_of=plan.as_of, top_k=top_k)
        if hits:
            received.add("law")
            for hit in hits[:3]:
                key = "L" + str(len(citations) + 1)
                citations.append({"id": key, "type": "law", "title": hit["law_name"] + " " + hit["article_label"],
                                  "version": hit["version"], "text": hit["text"],
                                  "source_url": hit["source_url"], "source_id": hit["source_id"],
                                  "source_spans": hit["source_spans"]})
                sections.append({"title": "已审核法律原文", "text": hit["text"][:600], "citation_ids": [key]})
    if any(task.collection == "procedure" for task in plan.tasks):
        items = procedures.list(query="", limit=60)
        matching = [item for item in items if item["name"] in query or any(token in item["name"] for token in ("传唤", "拘留", "询问") if token in query)]
        if matching:
            received.add("procedure")
            for item in matching[:2]:
                value = procedures.get(item["procedure_id"])
                for req in value["procedure"]["requirements"][:6]:
                    key = "P" + str(len(citations) + 1)
                    citations.append({"id": key, "type": "procedure", "title": item["name"],
                                      "requirement_type": req["requirement_type"],
                                      "source_span_ids": req["source_span_ids"],
                                      "article_ids": req["article_ids"]})
                    sections.append({"title": "已审核程序要求", "text": req["text"], "citation_ids": [key]})
    if any(task.collection == "case" for task in plan.tasks):
        results = cases.search(query, top_k=top_k)
        if results["items"]:
            received.add("case")
            for hit in results["items"][:3]:
                key = "C" + str(len(citations) + 1)
                citations.append({"id": key, "type": "case", "title": hit["title"],
                                  "case_id": hit["case_id"], "dataset": hit["dataset"],
                                  "source_member": hit["source_member"]})
                sections.append({"title": "类案检索结果（非法律依据）", "text": hit["title"] + "：" + hit["facts"][:400],
                                 "citation_ids": [key]})
    desired = {task.collection for task in plan.tasks}
    status = "insufficient_evidence" if not received else "answerable" if desired <= received else "partially_answerable"
    return {"query": query, "status": status, "kind": "extractive_evidence_summary",
            "intents": plan.intents, "missing_facts": plan.missing_facts,
            "sections": sections, "citations": citations,
            "warning": "仅汇总可回查的证据片段，不代表已经形成公安执法法律结论；应核对实际案件事实、现行版本及适用条件。",
            "missing_collections": sorted(desired - received)}
