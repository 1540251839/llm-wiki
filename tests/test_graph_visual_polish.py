"""Visual-polish assets are scoped to the graph and preserve reader semantics."""
from pathlib import Path

ASSETS = Path(__file__).parents[1] / "researchwiki" / "web" / "static"


def test_graph_visual_polish_is_loaded_after_existing_styles():
    html = (ASSETS / "index.html").read_text(encoding="utf-8")
    assert html.index("graph-reading.css") < html.index("graph-polish.css")
    assert html.count('id="graph-zoom-indicator"') == 1
    assert 'id="graph-community-regions"' in html
    assert 'id="graph-detail"' in html


def test_graph_visual_polish_preserves_trust_and_accessibility():
    css = (ASSETS / "graph-polish.css").read_text(encoding="utf-8")
    js = (ASSETS / "app.js").read_text(encoding="utf-8")
    for selector in ("#view-graph .map-workbench", "#view-graph .map-navigation",
                     "#view-graph .map-reader", "#view-graph .graph-zoom-indicator",
                     "#view-graph .graph-edge.verified", "#view-graph .graph-edge.extracted",
                     "#view-graph .graph-edge.derived"):
        assert selector in css
    assert "@media (max-width: 850px)" in css
    assert "prefers-reduced-motion" in css
    assert 'const indicator=$("#graph-zoom-indicator")' in js
    assert "function graphCanvasHint(level)" in js
    assert 'verification_status' in js
