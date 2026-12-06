"""A personal note can nominate a live Claim for an explicit, single-point Wiki review."""
from __future__ import annotations

import json

from .app import rebuild
from .compilation import CompilationService
from .notes import _now, get_note, wiki_note_redirects
from .qa.retrieval import _validated_span
from .wiki.synthesis import REVIEWABLE_ADDITIONS, digest, read_record


def _context(db, config, note_id, entity_id):
    note = get_note(db, note_id, redirects=wiki_note_redirects(config))
    if note is None:
        raise LookupError("研究笔记不存在")
    if note["note_kind"] != "literature_fact":
        raise ValueError("只有附有原文的文献事实笔记可提出更新建议")
    if not any(p["available"] and p["stable_id"] == entity_id and p["type"] in {"method", "topic", "dataset"}
               for p in note["wiki_pages"]):
        raise ValueError("请先在笔记中关联此方法、数据集或主题页")
    fingerprint = digest([note["content"], note["note_kind"], note["evidence_refs"],
                          sorted(p["stable_id"] for p in note["wiki_pages"])])
    cache = {}
    refs = [_validated_span(config, db, ref, cache) for ref in note["evidence_refs"]]
    if not refs or not all(refs):
        raise ValueError("笔记原文已改变或无法定位，请重新取证")
    return fingerprint, refs


def _matches(point, refs):
    # A paragraph may contain several unrelated findings. Require the same
    # verified passage as the Claim to suggest an automatic association.
    def same_span(outer, inner):
        return (all(outer[k] == inner[k] for k in ("source_id", "page_number", "parser_id", "parser_version"))
                and (outer["char_start"], outer["char_end"]) == (inner["char_start"], inner["char_end"]))
    return bool(point["evidence_refs"]) and all(any(same_span(ref, span) for ref in refs)
                                                for span in point["evidence_refs"])


def propose(db, config, note_id, entity_id):
    fingerprint, refs = _context(db, config, note_id, entity_id)
    plan = CompilationService(config).knowledge_preview(entity_id)
    old = {p["knowledge_id"] for p in read_record(config.root, entity_id)["points"]}
    result = []
    with db.conn:
        db.conn.execute("""UPDATE research_note_suggestions SET status='stale'
            WHERE note_id=? AND entity_id=? AND status='pending' AND (note_digest!=? OR preview_token!=?)""",
                        (note_id, entity_id, fingerprint, plan["preview_token"]))
        for entry in plan["operations"]:
            point = entry["point"]
            pid = point["knowledge_id"]
            if pid in old or entry["operation"] not in REVIEWABLE_ADDITIONS or not _matches(point, refs):
                continue
            token = plan["preview_token"]
            key = digest([note_id, fingerprint, entity_id, pid, token])
            preview = {"entity_id": entity_id, "entity_title": plan["title"], "point_id": pid,
                       "statement": point["statement"], "evidence_refs": point["evidence_refs"]}
            db.conn.execute(
                """INSERT INTO research_note_suggestions
                (id,note_id,entity_id,point_id,preview_token,note_digest,preview_json,created_at)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status='pending'
                WHERE research_note_suggestions.status='stale'""",
                (key, note_id, entity_id, pid, token, fingerprint, json.dumps(preview, ensure_ascii=False), _now()))
            result.append(dict(id=key, status="pending", **preview))
    return result


def accept(db, config, note_id, key):
    row = db.conn.execute("SELECT * FROM research_note_suggestions WHERE id=? AND note_id=?", (key, note_id)).fetchone()
    if row is None:
        raise LookupError("更新建议不存在")
    entity, pid, token = row["entity_id"], row["point_id"], row["preview_token"]
    fingerprint, refs = _context(db, config, note_id, entity)
    if fingerprint != row["note_digest"]:
        raise ValueError("笔记内容或关联已变化，请重新生成更新建议")
    service = CompilationService(config)
    plan = service.knowledge_preview(entity)
    current = next((op["point"] for op in plan["operations"] if op["point"]["knowledge_id"] == pid), None)
    expected_refs = json.loads(row["preview_json"])["evidence_refs"]
    if (not current or not _matches(current, refs)
            or current["evidence_refs"] != expected_refs):
        raise ValueError("原文或支持此建议的 Claim 已变化，请重新核对")
    reviewed = any(h.get("point_review") == digest([token, pid]) for h in plan["history"])
    if not reviewed and token != plan["preview_token"]:
        raise ValueError("Wiki 预览已过期，请重新生成建议")
    if reviewed and row["status"] == "accepted":
        return {"status": "accepted", "entity_id": entity, "point_id": pid}
    if not reviewed:
        report = service.run(fusion=(entity, token, pid))
        if report["status"] != "succeeded":
            raise ValueError(report.get("error") or "Wiki 更新失败，可在修正后重试")
    if rebuild(config).get("compiled_pages_paused"):
        raise ValueError("Wiki 索引待同步，请刷新资料状态后重试")
    with db.conn:
        db.conn.execute("UPDATE research_note_suggestions SET status='accepted' WHERE id=?", (key,))
    return {"status": "accepted", "entity_id": entity, "point_id": pid}
