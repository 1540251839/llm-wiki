"""Research notes are user-owned artifacts, separate from verified scientific facts.

The source snapshot is verified against immutable originals on creation. Editing
a note never changes the original answer, its original evidence, Wiki or indexes.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone

from .qa.retrieval import _validated_span
from .wiki.entities import load_entity_registry


NOTE_KINDS = {"literature_fact", "interpretation", "hypothesis", "experiment_proposal"}
# One citation per cell of a complete 12-paper, six-dimension comparison.
MAX_NOTE_REFS = 72


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _note(row):
    if row is None:
        return None
    value = dict(row)
    value["evidence_refs"] = json.loads(value.pop("evidence_refs"))
    value["source_ids"] = sorted({ref["source_id"] for ref in value["evidence_refs"]})
    value["edited"] = bool(value["origin"] == "ai" and value["content"] != value["original_answer"])
    # These are explicitly unreviewed research notes, not verified Wiki claims.
    value["review_status"] = "personal_note_unreviewed"
    return value


def wiki_note_redirects(config):
    registry = load_entity_registry(config.root, wiki_root=config.wiki_root)
    return {entry["from_id"]: registry.resolve_id(entry["from_id"]) for entry in registry.redirects}


def _note_filters(*, stable_id=None, query="", kind=None, redirects=None):
    clauses, params = [], []
    if stable_id is not None:
        keys = [stable_id, *(old for old, target in (redirects or {}).items() if target == stable_id)]
        linked = "id IN (SELECT note_id FROM research_note_pages WHERE stable_id IN (SELECT value FROM json_each(?)))"
        params.append(json.dumps(keys))
        if stable_id.startswith("paper:"):
            linked += """ OR EXISTS (SELECT 1 FROM json_each(research_notes.evidence_refs) AS ref
                                   WHERE json_extract(ref.value,'$.source_id')=?)"""
            params.append(stable_id.removeprefix("paper:"))
        clauses.append("(" + linked + ")")
    if query.strip():
        clauses.append("""(instr(lower(title),lower(?))>0 OR instr(lower(content),lower(?))>0
            OR instr(lower(question),lower(?))>0 OR EXISTS (
              SELECT 1 FROM json_each(research_notes.evidence_refs) AS ref
              WHERE instr(lower(json_extract(ref.value,'$.evidence_text')),lower(?))>0
                 OR instr(lower(json_extract(ref.value,'$.source_title')),lower(?))>0)
            OR EXISTS (SELECT 1 FROM research_note_pages link LEFT JOIN wiki_pages wp
              ON wp.stable_id=link.stable_id WHERE link.note_id=research_notes.id
              AND instr(lower(coalesce(wp.title,link.title)),lower(?))>0))""")
        params.extend([query.strip()] * 6)
    if kind is not None:
        if kind not in NOTE_KINDS:
            raise ValueError("笔记性质无效")
        clauses.append("note_kind=?")
        params.append(kind)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), params


def count_notes(db, *, stable_id=None, query="", kind=None, redirects=None):
    where, params = _note_filters(stable_id=stable_id, query=query, kind=kind, redirects=redirects)
    return db.conn.execute("SELECT count(*) FROM research_notes" + where, params).fetchone()[0]


def list_notes(db, limit: int = 100, *, stable_id=None, offset: int = 0, query="", kind=None, redirects=None):
    where, params = _note_filters(stable_id=stable_id, query=query, kind=kind, redirects=redirects)
    sql = "SELECT id,title,origin,research_mode,note_kind,question,created_at,updated_at,evidence_refs FROM research_notes"
    params.extend((min(max(1, limit), 200), offset))
    rows = db.conn.execute(sql + where + " ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?", params)
    items = []
    for row in rows:
        record = _note({**dict(row), "content": "", "original_answer": ""})
        items.append({key: record[key] for key in (
            "id", "title", "origin", "research_mode", "note_kind", "question", "created_at", "updated_at", "source_ids",
            "review_status"
        )} | {"evidence_count": len(record["evidence_refs"])})
    return items


def get_note(db, note_id: str, *, redirects=None):
    row = db.conn.execute("SELECT * FROM research_notes WHERE id=?", (note_id,)).fetchone()
    if row is None:
        return None
    note = _note(row)
    pages = db.conn.execute(
        """SELECT DISTINCT coalesce(wp.stable_id,link.stable_id) AS stable_id,wp.id,
                           coalesce(wp.title,link.title) AS title,link.type
           FROM research_note_pages link
           LEFT JOIN json_each(?) redirect ON redirect.key=link.stable_id
           LEFT JOIN wiki_pages wp ON wp.stable_id=coalesce(redirect.value,link.stable_id)
           WHERE link.note_id=? ORDER BY link.type,title,stable_id""", (json.dumps(redirects or {}), note_id))
    note["wiki_pages"] = [{**dict(page), "available": page["id"] is not None} for page in pages]
    rows = db.conn.execute(
        "SELECT id,status,preview_json FROM research_note_suggestions WHERE note_id=? ORDER BY created_at,id",
        (note_id,))
    note["wiki_suggestions"] = [dict(id=r["id"], status=r["status"], **json.loads(r["preview_json"])) for r in rows]
    return note


def _set_wiki_pages(db, note_id, keys, redirects=None):
    """Resolve explicit selections inside the note's write transaction.

    Keep a title/type snapshot so a withdrawn page remains identifiable.
    A snapshot can survive an edit, but cannot create a new association.
    """
    existing = {row[0] for row in db.conn.execute(
        "SELECT stable_id FROM research_note_pages WHERE note_id=?", (note_id,))}
    redirects = redirects or {}
    requested = {redirects.get(key, key) for key in keys}
    existing_targets = {redirects.get(key, key) for key in existing}
    for key in requested - existing_targets:
        rows = db.conn.execute("SELECT type,title FROM wiki_pages WHERE stable_id=?", (key,)).fetchall()
        if len(rows) != 1:
            raise ValueError("所选 Wiki 页面已失效，请刷新后重新选择")
        db.conn.execute("INSERT INTO research_note_pages(note_id,stable_id,type,title) VALUES(?,?,?,?)",
                        (note_id, key, rows[0]["type"], rows[0]["title"]))
    db.conn.executemany("DELETE FROM research_note_pages WHERE note_id=? AND stable_id=?",
                        ((note_id, key) for key in existing if redirects.get(key, key) not in requested))


def _verified_evidence(db, config, citations):
    """Accept only original page slices that can be read back from this library.

    Client-supplied citation labels and 'verified' flags are never trusted.
    No URL, filesystem path, or generated prose is accepted as provenance.
    """
    if len(citations) > MAX_NOTE_REFS:
        raise ValueError(f"引用来源不能超过 {MAX_NOTE_REFS} 组")
    cache, saved, identities = {}, [], set()
    for citation in citations:
        if not isinstance(citation, dict):
            raise ValueError("引用数据格式不正确")
        index = citation.get("citation_index")
        if type(index) is not int or index < 1 or index > 100:
            raise ValueError("引用编号无效")
        refs = citation.get("provenance") or []
        if not isinstance(refs, list) or len(refs) > 8:
            raise ValueError("引用片段数量无效")
        for ref in refs:
            if not isinstance(ref, dict):
                raise ValueError("引用原文格式不正确")
            source_id = ref.get("source_id")
            quote = ref.get("evidence_text")
            if not isinstance(source_id, str) or not re.fullmatch(r"[0-9a-f]{64}", source_id):
                raise ValueError("论文来源身份无效")
            if not isinstance(quote, str) or not quote or len(quote) > 12000:
                raise ValueError("原文片段缺失或长度超限")
            span = _validated_span(config, db, {
                "source_id": source_id,
                "parser_id": ref.get("parser_id") or "",
                "parser_version": ref.get("parser_version") or "",
                "page_number": ref.get("page_number"),
                "char_start": ref.get("char_start"),
                "char_end": ref.get("char_end"),
                "evidence_text": quote,
            }, cache)
            if not span:
                raise ValueError("来源论文已删除、原文发生变化或引用位置无效，请重新检索")
            key = (index, source_id, span["page_number"], span["char_start"], span["char_end"])
            if key in identities:
                continue
            identities.add(key)
            paper = db.get_paper(source_id) or {}
            saved.append({
                "citation_index": index, "source_id": source_id,
                "source_title": str(paper.get("title") or span["original_name"]),
                "page_number": span["page_number"],
                "char_start": span["char_start"], "char_end": span["char_end"],
                "evidence_text": span["evidence_text"],
                "parser_id": span.get("parser_id") or "",
                "parser_version": span.get("parser_version") or "",
            })
            if len(saved) > MAX_NOTE_REFS:
                raise ValueError(f"单篇研究笔记最多保留 {MAX_NOTE_REFS} 条原文位置")
    return sorted(saved, key=lambda item: (item["citation_index"], item["source_id"], item["page_number"], item["char_start"]))


def create_note(db, config, *, title: str, content: str, origin: str,
                question: str = "", citations=None, wiki_page_keys=(), research_mode="normal",
                note_kind="interpretation", selected_only=False):
    if note_kind not in NOTE_KINDS:
        raise ValueError("笔记性质无效")
    if research_mode not in {"normal","deep"}:
        raise ValueError("研究模式无效")
    if origin not in ("human", "ai"):
        raise ValueError("笔记来源类型无效")
    if not title.strip() or not content.strip():
        raise ValueError("研究笔记的标题和内容不能为空")
    if selected_only:
        used = {int(i) for i in re.findall(r"\[(\d{1,3})\]", content)}
        citations = [c for c in (citations or []) if isinstance(c, dict) and c.get("citation_index") in used]
        if used - {c.get("citation_index") for c in citations}:
            raise ValueError("选段中有缺失的原文引用")
    evidence = _verified_evidence(db, config, citations or [])
    if selected_only and used - {ref["citation_index"] for ref in evidence}:
        raise ValueError("选段中有未核对的原文引用")
    if note_kind == "literature_fact" and not evidence:
        raise ValueError("文献事实笔记需要可回查的原文引用")
    now, note_id = _now(), uuid.uuid4().hex
    with db.conn:
        db.conn.execute(
            "INSERT INTO research_notes(id,title,content,origin,question,original_answer,evidence_refs,created_at,updated_at,research_mode,note_kind) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (note_id, title.strip(), content, origin, question if origin == "ai" else "",
             content if origin == "ai" else "", json.dumps(evidence, ensure_ascii=False), now, now, research_mode, note_kind)
        )
        redirects = wiki_note_redirects(config) if wiki_page_keys else {}
        _set_wiki_pages(db, note_id, wiki_page_keys, redirects)
        return get_note(db, note_id, redirects=redirects)


def update_note(db, note_id: str, *, title=None, content=None, wiki_page_keys=None, note_kind=None, redirects=None):
    if note_kind is not None and note_kind not in NOTE_KINDS:
        raise ValueError("笔记性质无效")
    with db.conn:
        updated = db.conn.execute(
            "UPDATE research_notes SET title=coalesce(?,title),content=coalesce(?,content),note_kind=coalesce(?,note_kind),updated_at=? WHERE id=?",
            (title.strip() if title is not None else None, content, note_kind, _now(), note_id))
        if not updated.rowcount:
            return None
        if title is None and content is None and wiki_page_keys is None and note_kind is None:
            raise ValueError("没有要更新的笔记内容")
        if (title is not None and not title.strip()) or (content is not None and not content.strip()):
            raise ValueError("研究笔记的标题和内容不能为空")
        if note_kind == "literature_fact" and not get_note(db, note_id)["evidence_refs"]:
            raise ValueError("文献事实笔记需要可回查的原文引用")
        if wiki_page_keys is not None:
            _set_wiki_pages(db, note_id, wiki_page_keys, redirects)
        return get_note(db, note_id, redirects=redirects)


def delete_note(db, note_id: str):
    result = db.conn.execute("DELETE FROM research_notes WHERE id=?", (note_id,))
    db.conn.commit()
    return bool(result.rowcount)
