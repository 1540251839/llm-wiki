"""Explicit reading aids for answer synthesis. Only the evidence pack issues citations."""
from __future__ import annotations

import json
import re
from contextlib import closing

from ..index.database import Database
from ..notes import get_note
from ..wiki.markup import compiler_plain_text


def _excerpt(text):
    text = re.sub(r"\A---\s*\n.*?\n---\s*\n", "", text, flags=re.S)
    text = re.sub(r"<!--\s*user-notes:start\s*-->.*?(?:<!--\s*user-notes:end\s*-->|\Z)", "", text, flags=re.S)
    text = re.split(r"(?m)^## (?:我的笔记|My Notes|来源证据)\s*$", text, maxsplit=1)[0]
    text = re.sub(r"<!--.*?-->|\[\d+(?:[,， –-]+\d+)*\]", "", text, flags=re.S)
    return " ".join(text.split())


def resolve_materials(config, wiki_keys, note_ids, source_ids, get_wiki_page):
    """Look up live, stable identities. A mixed-scope summary only supplies its title."""
    scope = set(source_ids) if source_ids is not None else None
    records = []
    with closing(Database(config.db_path, readonly=True)) as db:
        for key in dict.fromkeys(wiki_keys):
            row = db.conn.execute("SELECT id FROM wiki_pages WHERE stable_id=?", (key,)).fetchone()
            if row is None:
                raise ValueError("所选 Wiki 页面已失效，请重新选择")
            page = get_wiki_page(row["id"])
            if page.get("stable_id") != key:
                raise ValueError("Wiki 索引已更新，请重新选择辅助页面")
            owners = {ref["source_id"] for ref in page["sources"] if ref.get("source_id")}
            body = page["content"] if scope is None or (owners and owners <= scope) else ""
            records.append(("wiki_overview", page.get("display_title") or page["title"], compiler_plain_text(body)))
        for key in dict.fromkeys(note_ids):
            note = get_note(db, key)
            if not note:
                raise ValueError("所选笔记已删除，请重新选择")
            owners = set(note["source_ids"])
            body = note["content"] if scope is None or owners <= scope else ""
            records.append(("personal_note/" + note["note_kind"], note["title"], body))
    limit = min(900, 3000 // max(1, len(records)))
    return json.dumps([{"kind": kind, "title": title[:110], "text": _excerpt(body)[:limit]}
                       for kind, title, body in records], ensure_ascii=False) if records else ""
