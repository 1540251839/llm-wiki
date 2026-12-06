"""Serve executable workbench assets consistently across native OSes.

Windows may register .mjs as text/plain (or not register it at all).
Module loading, unlike a classic script, requires a JavaScript media type.
Keep the override scoped to our shipped static assets, never uploaded papers.
"""
from pathlib import Path

from fastapi.staticfiles import StaticFiles


_ASSET_MEDIA_TYPES = {
    ".mjs": "text/javascript; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".wasm": "application/wasm",
}


class WorkbenchStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        media_type = _ASSET_MEDIA_TYPES.get(Path(path).suffix.lower())
        if media_type and response.status_code == 200:
            response.headers["content-type"] = media_type
            response.headers["x-content-type-options"] = "nosniff"
        return response
