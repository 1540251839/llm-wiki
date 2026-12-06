"""Exercise the actual running Docker service, with no paid model requests.

This host-side smoke test uses only the Python standard library. The seed
phase uploads a minimal PDF, stores a note, and verifies guarded settings.
The check phase runs after container recreation and after offline restore.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


MARKER = "ContainerPersistenceMarker"
NOTE = "Docker smoke: evidence-linked personal research note."
FAKE_KEY = "fixture-docker-key-not-real"


def pdf_bytes():
    content = (
        "BT /F1 18 Tf 50 760 Td (A Traceable Container Research Study) Tj "
        "/F1 11 Tf 0 -36 Td (Ada Researcher and Alex Chen) Tj "
        "0 -28 Td (Abstract: We investigate a research evidence system.) Tj "
        "0 -18 Td (The " + MARKER + " identifies a reproducible research observation.) Tj "
        "0 -18 Td (The approach preserves original text and exact evidence references.) Tj ET"
    ).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(str(n).encode() + b" 0 obj\n" + obj + b"\nendobj\n")
    start = len(output)
    output.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for value in offsets:
        output.extend(f"{value:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(output)


class Client:
    def __init__(self, base):
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, path, method="GET", *, value=None, body=None, headers=None, status=200):
        supplied = dict(headers or {})
        if value is not None:
            body = json.dumps(value).encode("utf-8")
            supplied["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=body, headers=supplied, method=method)
        try:
            with self.opener.open(request, timeout=40) as response:
                result, actual = response.read(), response.status
        except urllib.error.HTTPError as exc:
            result, actual = exc.read(), exc.code
        assert actual == status, f"{method} {path}: expected {status}, got {actual}: {result[:300]!r}"
        return result

    def json(self, path, method="GET", **kwargs):
        return json.loads(self.request(path, method, **kwargs))


def health(client):
    value = client.json("/health")
    assert value["status"] == "ok" and value["storage"]["ready"]
    assert value["retrieval"]["vector_enabled"] is False
    assert not client.json("/api/settings")["retrieval"]["rerank_enabled"]
    return value["storage"]["library_id"]


def seed(client):
    library = health(client)
    assert not client.json("/health")["llm"]["configured"]
    assert "ResearchWiki" in client.request("/").decode("utf-8")
    for asset, media in (
        ("app.js", "text/javascript"), ("workbench.css", "text/css"),
        ("vendor/pdfjs/pdf.min.mjs", "text/javascript"),
        ("vendor/pdfjs/pdf.worker.min.mjs", "text/javascript"),
        ("vendor/pdfjs/wasm/openjpeg.wasm", "application/wasm"),
    ):
        with client.opener.open(client.base + "/assets/" + asset, timeout=10) as response:
            assert response.status == 200 and len(response.read()) > 100
            assert response.headers.get_content_type() == media, asset
            assert response.headers["X-Content-Type-Options"] == "nosniff", asset
    client.request("/health", headers={"Host": "evil.example"}, status=403)
    key = {"api_key": FAKE_KEY}
    path = "/api/settings/deepseek-key"
    client.json(path, "POST", value=key, status=403)
    client.json(path, "POST", value=key, headers={"X-RW-Config-Action": "1", "Origin": "https://evil.example"}, status=403)
    client.json("/api/research-notes", "POST", value={"title": "blocked", "content": "blocked"},
                headers={"Origin": "https://evil.example"}, status=403)

    pdf = pdf_bytes()
    sid = hashlib.sha256(pdf).hexdigest()
    boundary = "rw-smoke-boundary"
    body = (
        b"--" + boundary.encode() + b'\r\nContent-Disposition: form-data; name="quality_mode"\r\n\r\nbasic\r\n'
        + b"--" + boundary.encode() + b'\r\nContent-Disposition: form-data; name="file"; filename="docker-smoke.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
        + pdf + b"\r\n--" + boundary.encode() + b"--\r\n"
    )
    uploaded = client.json("/api/documents", "POST", body=body,
                           headers={"Content-Type": "multipart/form-data; boundary=" + boundary}, status=202)
    assert uploaded["document"]["id"] == sid
    deadline = time.monotonic() + 120
    while True:
        document = client.json("/api/documents/" + sid)
        if document["status"] == "INDEXED" and document.get("job", {}).get("status") not in {"PENDING", "RUNNING"}:
            break
        assert document["status"] != "FAILED" and time.monotonic() < deadline, document.get("error_message")
        time.sleep(.5)
    assert document["original_text_indexed"]
    reading = client.json("/api/documents/" + sid + "/reading")
    assert reading["original"] == "verified" and reading["paper_page"]
    page = reading["paper_page"]
    assert page["stable_id"] == "paper:" + sid
    assert client.request("/api/documents/" + sid + "/file") == pdf
    hits = client.json("/api/source-search?" + urllib.parse.urlencode({"q": MARKER, "source_id": sid}))["items"]
    hit = next(h for h in hits if MARKER in h["excerpt"] and h["source_hash_verified"])
    evidence = client.json(hit["evidence_url"])
    assert evidence["source_hash_verified"] and MARKER in evidence["text"]
    assert evidence["source_id"] == sid
    assert any(n["type"] == "PAPER" for n in client.json("/api/graph/research?center=__all__")["nodes"])
    note = client.json("/api/research-notes", "POST", status=201, value={
        "title": "Docker persistence fixture", "content": NOTE, "origin": "human",
        "note_kind": "interpretation", "wiki_page_keys": [page["stable_id"]],
        "citations": [{"citation_index": 1, "provenance": [{
            "source_id": sid, "page_number": evidence["page_number"], "char_start": evidence["char_start"],
            "char_end": evidence["char_end"], "evidence_text": evidence["text"],
            "parser_id": evidence["parser_id"], "parser_version": evidence["parser_version"],
        }]}],
    })
    assert note["evidence_refs"][0]["source_id"] == sid
    client.json("/api/library/papers", "PATCH", value={"source_ids": [sid], "favorite": True, "add_tags": ["docker-smoke"]})
    saved = client.json(path, "POST", value=key, headers={"X-RW-Config-Action": "1", "Origin": client.base})
    assert saved["stored_locally"]
    assert FAKE_KEY.encode() not in client.request("/api/settings")
    assert client.json("/health")["llm"]["configured"]
    print("PASS actual HTTP upload, PDF reader assets, index, original evidence, Wiki/graph, note, tag, guarded settings")
    return {"library_id": library, "source_id": sid, "note_id": note["id"], "page_id": page["stable_id"],
            "evidence_url": hit["evidence_url"], "evidence_text": evidence["text"]}


def check(client, state, restored):
    sid = state["source_id"]
    assert health(client) == state["library_id"]
    doc = client.json("/api/documents/" + sid)
    assert doc["status"] == "INDEXED" and doc["original_text_indexed"]
    assert doc["library"]["favorite"] and "docker-smoke" in doc["library"]["tags"]
    assert client.json("/api/documents/" + sid + "/reading")["paper_page"]["stable_id"] == state["page_id"]
    assert hashlib.sha256(client.request("/api/documents/" + sid + "/file")).hexdigest() == sid
    evidence = client.json(state["evidence_url"])
    assert evidence["source_hash_verified"] and evidence["text"] == state["evidence_text"]
    note = client.json("/api/research-notes/" + state["note_id"])
    assert note["content"] == NOTE and note["evidence_refs"][0]["source_available"]
    assert note["wiki_pages"][0]["stable_id"] == state["page_id"]
    assert client.json("/health")["llm"]["configured"] is not restored
    assert client.json("/api/settings")["credentials"]["stored_locally"] is not restored
    print("PASS " + ("restored backup, stable identities, original PDF, Wiki, note/evidence, tag; key excluded"
                     if restored else "container recreation, stable identities, original PDF, Wiki, note/evidence, tag and private key"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("seed", "recreated", "restored"))
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    client = Client(args.url)
    if args.phase == "seed":
        args.state.write_text(json.dumps(seed(client)), encoding="utf-8")
    else:
        check(client, json.loads(args.state.read_text()), args.phase == "restored")


if __name__ == "__main__":
    main()
