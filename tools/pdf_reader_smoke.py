"""Native HTTP + Chromium reader acceptance, deliberately with wrong OS MIME mappings.

Run with an installed Playwright Chromium:
    python -m pip install playwright
    python -m playwright install chromium
    python tools/pdf_reader_smoke.py

No real research data, credentials, or external models are used.
"""
from __future__ import annotations

import hashlib
import mimetypes
import socket
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote

import uvicorn
from playwright.sync_api import sync_playwright

from docker_smoke import MARKER, pdf_bytes
from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.web import create_app


def smoke(root):
    source = root / "reader-fixture.pdf"
    source.write_bytes(pdf_bytes())
    sid = hashlib.sha256(source.read_bytes()).hexdigest()
    assert ingest(load_config(root), source, quality_mode="basic")["status"] == "indexed"
    # Reproduce the supplied diagnostics even on Windows runners with a
    # different registry. Do not change the host's registry.
    mimetypes.add_type("text/plain", ".mjs")
    mimetypes.add_type("application/octet-stream", ".wasm")
    assert mimetypes.guess_type("pdf.min.mjs")[0] == "text/plain"
    app = create_app(root)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("Native server did not start")
                time.sleep(0.05)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                try:
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    failures = []
                    page.on("pageerror", lambda exc: failures.append(str(exc)))
                    page.on("console", lambda msg: failures.append(msg.text) if msg.type == "error" else None)
                    page.goto(f"http://127.0.0.1:{port}/#wiki/" + quote("paper:" + sid, safe=""))
                    try:
                        page.locator('[data-paper-mode="compare"]').click(timeout=30000)
                        page.locator(".paper-pdf-page canvas").first.wait_for(state="visible", timeout=30000)
                        page.wait_for_function(
                            "marker => [...document.querySelectorAll('.paper-text-layer')].some(layer => layer.textContent.includes(marker))",
                            arg=MARKER, timeout=30000,
                        )
                        assert page.locator(".paper-pdf-page").count() == 1
                        assert any("pdf.worker.min.mjs" in worker.url for worker in page.workers), "PDF.js worker not running"
                        for filename in ("pdf.min.mjs", "pdf.worker.min.mjs"):
                            response = page.request.get(f"http://127.0.0.1:{port}/assets/vendor/pdfjs/{filename}")
                            assert response.ok
                            assert response.headers["content-type"].split(";")[0] == "text/javascript"
                        print("PASS Chromium rendered the Paper Wiki PDF canvas, real module worker and selectable text layer with broken OS MIME mappings")
                    except Exception:
                        print("Browser diagnostics:", failures[-20:])
                        print("Reader text:", page.locator(".paper-pdf-pages").all_text_contents()[:1])
                        raise
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=20)
            if thread.is_alive():
                raise RuntimeError("Native server did not stop")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="rw-pdf-browser-") as directory:
        smoke(Path(directory))
