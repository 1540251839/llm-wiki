"""Guard stable UI routes and local assets used by the visual refresh."""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

ASSETS = Path(__file__).resolve().parents[1] / "researchwiki/web/static"


class Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.nav = []
        self.stylesheets = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.ids.append(values["id"])
        if tag == "button" and "nav-item" in values.get("class", "").split():
            self.nav.append((values.get("data-view"), values.get("aria-label")))
        if tag == "link" and values.get("rel") == "stylesheet":
            self.stylesheets.append(values["href"].split("?")[0])


def test_visual_refresh_keeps_local_routes_and_assets():
    markup = Markup()
    markup.feed((ASSETS / "index.html").read_text(encoding="utf-8"))
    assert [route for route, _ in markup.nav] == [
        "documents", "wiki", "graph", "ask", "notes", "settings",
    ]
    assert all(label and f"view-{route}" in markup.ids for route, label in markup.nav)
    counts = Counter(markup.ids)
    assert all(counts[id_] == 1 for id_ in (
        "library-stat-documents", "library-stat-wiki", "library-stat-indexed",
        "documents-body", "wiki-detail", "ask-result", "graph-canvas",
        "notes-workspace-detail", "theme-toggle", "header-upload",
    ))
    assert markup.stylesheets[-1] == "/assets/workbench.css"
    assert (ASSETS / "workbench.css").is_file()


def test_visual_refresh_retains_live_counts_and_reader_controls():
    js = (ASSETS / "app.js").read_text(encoding="utf-8")
    css = (ASSETS / "workbench.css").read_text(encoding="utf-8")
    assert '"library-stat-documents": value.documents' in js
    assert '"library-stat-wiki": value.wiki_pages' in js
    assert '"library-stat-indexed": value.statuses?.INDEXED' in js
    assert 'id="wiki-back"' in js
    assert 'id="wiki-to-graph"' in js
    assert 'id="wiki-to-ask"' in js
    assert 'data-wiki-kind=' in js
    assert 'aria-current' in js
    assert ':root[data-theme="dark"]' in css
    assert '@media (max-width: 700px)' in css
    assert '@media (prefers-reduced-motion: reduce)' in css
