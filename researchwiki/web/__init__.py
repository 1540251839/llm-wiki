"""HTTP API and browser workbench for ResearchWiki."""
from __future__ import annotations

import os

from .app import create_app as _create_research_app


def create_app(root="."):
    """Preserve research routes; opt in to V1.1 legal adapters via environment."""
    app = _create_research_app(root)
    if os.environ.get("RESEARCHWIKI_ENABLE_LEGAL", "") == "1":
        from ..legal.api import attach_legal_routes
        attach_legal_routes(app, root)
    return app


__all__ = ["create_app"]
