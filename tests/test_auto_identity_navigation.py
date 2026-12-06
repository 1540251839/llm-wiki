"""Navigation and user-owned links across manual and compiler-discovered aliases."""
import hashlib
import json

from fastapi.testclient import TestClient

from researchwiki.app import initialize
from researchwiki.config import load_config
from researchwiki.index.database import Database
from researchwiki.web import create_app
from researchwiki.wiki.entities import empty_entity_policy, entity_id
from researchwiki.wiki.governance import EntityGovernanceService


def test_mixed_redirects_keep_bookmarks_and_note_links(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    names = ["Previous Reader Name", "Expanded Reader Names", "Expanded Reader Name"]
    groups = [dict(type="method", canonical_id=entity_id("method", name), name=name, aliases=[name])
              for name in names]
    first, second, target = [g["canonical_id"] for g in groups]
    paths = ["wiki/methods/first.md", "wiki/methods/second.md", "wiki/methods/target.md"]
    policy = empty_entity_policy()
    policy["groups"] = groups[:2]
    policy["redirects"] = [dict(type="method", from_id=first, to_id=second, from_path=paths[0], from_page_id=101)]
    governance = EntityGovernanceService(config)
    governance.path.write_text(json.dumps(policy), encoding="utf-8")
    manifest = {
        "compiler": "researchwiki.compiler.v2",
        "pages": [dict(id=target, type="method", title=names[2], path=paths[2])],
        "entities": [dict(groups[2], aliases=names)],
        "auto_merge_inputs": groups[1:],
        "auto_merges": [dict(type="method", from_id=second, to_id=target, from_name=names[1], to_name=names[2],
                             reason="plural", from_path=paths[1], from_page_id=102)],
    }
    (config.wiki_root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    db = Database(config.db_path)
    try:
        db.conn.execute("INSERT INTO wiki_pages(id,stable_id,title,type,path) VALUES(103,?,?,'method',?)",
                        (target, names[2], str(tmp_path / paths[2])))
        note_id = "e" * 32
        db.conn.execute("""INSERT INTO research_notes
                           (id,title,content,origin,question,original_answer,evidence_refs,created_at,updated_at)
                           VALUES(?, 'Example', 'Note body', 'human', '', '', '[]', '', '')""", (note_id,))
        # The same note may already refer to multiple previous pages.
        db.conn.executemany("INSERT INTO research_note_pages(note_id,stable_id,title,type) VALUES(?,?,?,'method')",
                            [(note_id, key, name) for key, name in zip([first, second], names)])
        db.conn.commit()
        def center(path):
            return "research:" + hashlib.sha256(path.encode()).hexdigest()[:20]
        for index, old_page_id in enumerate((101, 102)):
            assert governance.redirect_page_id(old_page_id, db) == 103
            assert governance.redirect_graph_center(center(paths[index]), db) == center(paths[2])
        assert governance.redirect_page_id(999, db) == 999
        assert governance.redirect_graph_center(center("missing.md"), db) == center("missing.md")

        # Materializing an unrelated manual decision must keep inferred aliases
        # out of administrative policy, both at the target and at its neighbors.
        inventory = {target: dict(groups[2], path=paths[2], aliases=names)}
        anchored = governance._materialize(policy, inventory)
        assert next(g for g in anchored["groups"] if g["canonical_id"] == target)["aliases"] == [names[2]]

        with TestClient(create_app(tmp_path)) as client:
            for old_key in (first, second):
                lookup = client.get("/api/wiki/pages", params={"stable_id": old_key}).json()
                assert lookup["redirected_from"] == old_key
                assert [page["stable_id"] for page in lookup["items"]] == [target]
            assert "redirected_from" not in client.get("/api/wiki/pages", params={"stable_id": target}).json()
            for page_id in (101, 102, 103):
                backlinks = client.get(f"/api/wiki/pages/{page_id}/research-notes").json()
                assert backlinks["stable_id"] == target and backlinks["total"] == 1
                assert [note["id"] for note in backlinks["items"]] == [note_id]
            linked = client.get("/api/research-notes/" + note_id).json()["wiki_pages"]
            assert linked == [dict(stable_id=target, id=103, title=names[2], type="method", available=True)]
            edit = client.patch("/api/research-notes/" + note_id,
                                json={"title": "Edited", "wiki_page_keys": [target]})
            assert edit.status_code == 200, edit.text
            assert edit.json()["wiki_pages"] == linked
        assert {row[0] for row in db.conn.execute("SELECT stable_id FROM research_note_pages")} == {first, second}
        assert json.loads(governance.path.read_text(encoding="utf-8")) == policy
    finally:
        db.close()
