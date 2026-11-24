"""Optional, offline publisher records bound to an immutable source and its title."""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit


_DOI = re.compile(r"10\.[0-9]{4,9}/[-._;()/:a-z0-9]+", re.I | re.ASCII)
_SHA = re.compile(r"[a-f0-9]{64}")


def _title_key(title):
    if not isinstance(title, str):
        return ""
    value = unicodedata.normalize("NFKC", title).casefold()
    # Keep semantic symbols such as '+' and '#', while tolerating PDF line
    # wraps, discretionary hyphens, curly quotes, ligatures and punctuation.
    return "".join(ch for ch in value if ch.isalnum() or ch in "+#")


def load_catalog(root: Path, source_hash: str, extracted_title: str) -> dict:
    """Load a local record only after comparing the complete extracted title."""
    if not isinstance(source_hash, str) or not _SHA.fullmatch(source_hash):
        return {}
    key = _title_key(extracted_title)
    if not key or key == "untitledpaper":
        return {}
    try:
        path = Path(root) / "data" / "catalog" / (source_hash + ".json")
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("source_hash") != source_hash:
            return {}
        url = record["url"]
        if not isinstance(url, str) or any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in url):
            return {}
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None
                or parsed.port == 0):
            return {}
        title, authors, year = (record.get(k) for k in ("title", "authors", "year"))
        doi = record.get("doi", "")
        if (_title_key(title) != key or not isinstance(authors, list) or not authors
                or not all(isinstance(a, str) and a.strip() and a.isprintable() for a in authors)
                or type(year) is not int or not 1600 <= year <= 2200
                or not isinstance(doi, str) or (doi and not _DOI.fullmatch(doi))):
            return {}
        return {**record, "title": title.strip(), "authors": [a.strip() for a in authors], "doi": doi.lower()}
    except (OSError, ValueError, KeyError, RecursionError):
        return {}


def catalog_bibliography(root, source_hash, bibliography):
    record = load_catalog(root, source_hash, bibliography["title"])
    if not record:
        return bibliography
    original = bibliography["provenance"]
    publisher = {key: record[key] for key in ("url", "doi", "source_hash")}
    rule = {"rule": "publisher_catalog", "confidence": "high"}
    year = {"value": record["year"], **rule}
    provenance = {
        **original, "publisher": publisher, "pdf": bibliography,
        "title": {"status": "identified", **rule, "evidence": []},
        "authors": {"status": "identified", **rule, "evidence": []},
        "year": {"status": "identified", "selected": year,
                 "candidates": [year, *original.get("year", {}).get("candidates", [])],
                 "date_history": original.get("year", {}).get("date_history", [])},
    }
    return {key: record[key] for key in ("title", "authors", "year")} | {"provenance": provenance}
