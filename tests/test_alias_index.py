import pytest

from researchwiki.index.database import Database
from researchwiki.wiki.manager import WikiManager, replace_frontmatter


def write_page(wiki, kind, title, *, aliases=None, display_title="", body="", filename=None):
    path = wiki.root / (kind + "s") / (filename or (title + ".md"))
    path.parent.mkdir(parents=True, exist_ok=True)
    front = {"type": kind, "title": title}
    if aliases is not None:
        front["aliases"] = aliases
    if display_title:
        front["display_title"] = display_title
    path.write_text(replace_frontmatter(body, front), encoding="utf-8")
    return path


@pytest.fixture
def index(tmp_path):
    db = Database(tmp_path / "data" / "test.db")
    wiki = WikiManager(tmp_path / "wiki")
    try:
        yield db, wiki
    finally:
        db.close()


def links(db):
    return [tuple(row) for row in db.conn.execute("SELECT source_id,target_id FROM links ORDER BY source_id,target_id")]


def test_alias_and_display_title_links_resolve_one_canonical_page(index):
    db, wiki = index
    write_page(wiki, "method", "Low-Rank Adaptation", aliases=["LoRA", "LoRA"], display_title="低秩适配（LoRA）")
    write_page(wiki, "paper", "Study", body="[[lora]] [[低秩适配 (LoRA)]] [[low rank adaptation]]")

    stats = db.rebuild(wiki)
    pages = {page["title"]: page["id"] for page in db.list_wiki_pages()}
    assert links(db) == [(pages["Study"], pages["Low-Rank Adaptation"])]
    assert stats["links"] == 1
    assert [row[0] for row in db.conn.execute("SELECT alias FROM aliases ORDER BY alias")] == ["LoRA", "低秩适配（LoRA）"]


def test_alias_list_and_count_return_each_page_once(index):
    db, wiki = index
    write_page(wiki, "topic", "Named Entity Recognition", aliases=["NER", "NER task", "ner", "NER"])
    write_page(wiki, "method", "Another Entity", display_title="NER 模型")
    db.rebuild(wiki)

    pages = db.list_wiki_pages(query="NER", page_type="topic")
    assert len(pages) == db.count_wiki_pages(query="NER", page_type="topic") == 1
    assert pages[0]["title"] == "Named Entity Recognition"
    assert len(db.list_wiki_pages(query="NER")) == db.count_wiki_pages(query="NER") == 2
    assert db.list_wiki_pages(query="ner 模型")[0]["title"] == "Another Entity"


@pytest.mark.parametrize("other_kind", ["method", "dataset"])
def test_ambiguous_alias_does_not_choose_page_or_type(index, other_kind):
    db, wiki = index
    write_page(wiki, "method", "First Entity", aliases=["Shared", "Unique Alias"])
    write_page(wiki, other_kind, "Second Entity", aliases=["shared"])
    write_page(wiki, "paper", "Study", body="[[SHARED]] [[unique-alias]]")
    db.rebuild(wiki)

    pages = {page["title"]: page["id"] for page in db.list_wiki_pages()}
    assert links(db) == [(pages["Study"], pages["First Entity"])]
    assert len(db.list_wiki_pages(query="Shared")) == 2


def test_ambiguous_canonical_titles_do_not_fall_back_to_alias(index):
    db, wiki = index
    write_page(wiki, "method", "Shared Name")
    write_page(wiki, "dataset", "Shared-Name")
    write_page(wiki, "topic", "Third Entity", aliases=["Shared Name"])
    write_page(wiki, "paper", "Study", body="[[shared name]]")
    db.rebuild(wiki)
    assert links(db) == []


def test_unique_canonical_title_takes_precedence_over_other_page_alias(index):
    db, wiki = index
    write_page(wiki, "method", "Shared Name")
    write_page(wiki, "topic", "Other Entity", aliases=["Shared Name"])
    write_page(wiki, "paper", "Study", body="[[shared-name]]")
    db.rebuild(wiki)
    pages = {page["title"]: page["id"] for page in db.list_wiki_pages()}
    assert links(db) == [(pages["Study"], pages["Shared Name"])]


def test_rebuild_removes_old_orphan_and_removed_page_aliases(index):
    db, wiki = index
    entity = write_page(wiki, "method", "Canonical", aliases=["Old Alias"])
    removed = write_page(wiki, "topic", "Removed", aliases="Removed Alias")
    write_page(wiki, "paper", "Study", body="[[Old Alias]] [[Removed Alias]]")
    db.rebuild(wiki)
    assert len(links(db)) == 2
    db.conn.execute("INSERT INTO aliases(entity_id,alias) VALUES(999999,'Orphan Alias')")
    db.conn.commit()

    write_page(wiki, "method", "Canonical", aliases=["New Alias"])
    removed.unlink()
    db.rebuild(wiki)

    assert links(db) == []
    assert [row[0] for row in db.conn.execute("SELECT alias FROM aliases")] == ["New Alias"]
    assert db.list_wiki_pages(query="Old Alias") == []
    assert db.list_wiki_pages(query="Removed Alias") == []
    assert db.list_wiki_pages(query="Orphan Alias") == []
    assert db.list_wiki_pages(query="New Alias")[0]["path"] == str(entity)


def test_alias_rebuild_reuses_unchanged_page_chunks_and_embedding(index):
    db, wiki = index
    write_page(wiki, "method", "Canonical", aliases=["Alias"])
    write_page(wiki, "paper", "Study", body="[[Alias]]")
    first = db.rebuild(wiki)
    chunks_before = [tuple(row) for row in db.conn.execute("SELECT id,page_id,content FROM chunks ORDER BY id")]
    page_id = db.list_wiki_pages(query="Alias")[0]["id"]
    db.conn.execute("""INSERT INTO embeddings(page_id,model,dimensions,vector,content_hash)
                       VALUES(?,'test',1,'[0.5]','cached')""", (page_id,))
    db.conn.commit()

    second = db.rebuild(wiki)
    assert first["changed"] == 2
    assert second["changed"] == 0
    assert second["reused"] == 2
    assert [tuple(row) for row in db.conn.execute("SELECT id,page_id,content FROM chunks ORDER BY id")] == chunks_before
    assert db.conn.execute("SELECT vector FROM embeddings WHERE page_id=?", (page_id,)).fetchone()[0] == "[0.5]"
    assert len(links(db)) == 1


def test_string_alias_and_normalized_query_are_supported(index):
    db, wiki = index
    write_page(wiki, "method", "Canonical", aliases="Low-Rank Adaptation")
    write_page(wiki, "paper", "Study", body="[[LOW RANK ADAPTATION]]")
    db.rebuild(wiki)
    assert len(links(db)) == 1
    assert len(db.list_wiki_pages(query="low rank adaptation")) == 1
    assert db.count_wiki_pages(query="LOW RANK ADAPTATION") == 1


def test_invalid_alias_values_and_self_alias_do_not_create_links(index):
    db, wiki = index
    write_page(wiki, "method", "Canonical", aliases=[None, 12, {}, "", "!!!", "Canonical"], body="[[Canonical]]")
    db.rebuild(wiki)
    assert links(db) == []
    assert [row[0] for row in db.conn.execute("SELECT alias FROM aliases")] == ["Canonical"]
