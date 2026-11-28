"""Read official LeCaRD candidate ZIPs/directory and query.json without extraction.

Accepted files are candidate records with ajId/ajName/ajjbqk/pjjg/qw/writId/writName.
No remote download, no LLM, no synthetic evaluation labels.
"""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Iterator, Mapping
from zipfile import ZipFile

from .store import CaseStore

_MAX_RECORD = 2 * 1024 * 1024
_MAX_TOTAL = 256 * 1024 * 1024
_MAX_ENTRIES = 25000


def _records(text: str) -> Iterator[dict]:
    text = text.lstrip("\ufeff \r\n\t")
    if not text:
        return
    try:
        value = json.loads(text)
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    yield item
        elif isinstance(value, dict):
            if any(k in value for k in ("ajId", "writId", "q", "ridx")):
                yield value
            else:
                # Query dictionaries keyed by ridx.
                for key, item in value.items():
                    if isinstance(item, dict):
                        yield {"ridx": key, **item}
        return
    except json.JSONDecodeError:
        pass
    for line in text.splitlines():
        if line.strip():
            item = json.loads(line)
            if isinstance(item, dict):
                yield item


def read_queries(path: Path) -> list[dict]:
    if path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError("query file too large")
    return [x for x in _records(path.read_text(encoding="utf-8-sig")) if x.get("ridx") or x.get("query_id")]


def _members(path: Path) -> Iterator[tuple[str, str, bytes]]:
    """Yield (archive, member, raw); never writes archive members to disk."""
    if path.is_dir():
        zips = sorted(p for p in path.rglob("*.zip") if p.is_file())
        if zips:
            for item in zips:
                yield from _members(item)
            return
        paths = sorted(p for p in path.rglob("*.json") if p.is_file())
        for entry in paths[:_MAX_ENTRIES]:
            if entry.stat().st_size > _MAX_RECORD:
                continue
            yield ("extracted_directory", entry.relative_to(path).as_posix(), entry.read_bytes())
        return
    if path.suffix.lower() == ".json":
        if path.stat().st_size > _MAX_RECORD:
            raise ValueError("single candidate JSON exceeds 2 MiB")
        yield (path.name, path.name, path.read_bytes())
        return
    if path.suffix.lower() != ".zip":
        raise ValueError("expected LeCaRD candidates directory, JSON, or ZIP")
    with ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > _MAX_ENTRIES:
            raise ValueError("archive contains too many entries")
        if sum(item.file_size for item in entries) > _MAX_TOTAL:
            raise ValueError("archive exceeds uncompressed size budget")
        for item in sorted(entries, key=lambda x: x.filename):
            member = PurePosixPath(item.filename)
            if (item.is_dir() or member.is_absolute() or ".." in member.parts or
                    not item.filename.lower().endswith(".json")):
                continue
            if item.file_size > _MAX_RECORD:
                continue
            # ZipFile.open reads bytes, not a filesystem extraction.
            with archive.open(item) as content:
                yield (path.name, item.filename, content.read(_MAX_RECORD + 1))


def import_lecard(store: CaseStore, candidates: Path, *, queries: Path | None = None,
                  limit: int = 500) -> dict:
    if not 1 <= limit <= 1500:
        raise ValueError("showcase import limit must be 1..1500")
    added_queries = 0
    known_queries = set()
    if queries:
        for item in read_queries(Path(queries)):
            if store.add_query(item):
                added_queries += 1
                known_queries.add(str(item.get("ridx") or item.get("query_id")))
    added, invalid, duplicate, scanned = 0, 0, 0, 0
    used = set()
    for archive_name, source_member, raw in _members(Path(candidates)):
        if added >= limit:
            break
        try:
            source_item = next(_records(raw.decode("utf-8-sig")), None)
            if not isinstance(source_item, dict) or not any(k in source_item for k in ("writId", "ajId")):
                invalid += 1
                continue
            scanned += 1
            source_item = {**source_item, "_member": source_member, "_archive": archive_name}
            # Case directories are grouped by query, but do not guess if ambiguous.
            matches = [part for part in PurePosixPath(source_member).parts[:-1] if part in known_queries]
            query_id = matches[-1] if len(matches) == 1 else ""
            item_id = store.add_case(source_item, query_id=query_id)
            if item_id in used:
                duplicate += 1
                continue
            used.add(item_id)
            added += 1
        except (ValueError, UnicodeDecodeError, TypeError):
            invalid += 1
            continue
    return {"imported_unique": added, "already_or_duplicate": duplicate,
            "invalid_or_skipped": invalid, "candidates_examined": scanned,
            "queries_imported": added_queries, "database_total": store.count(),
            "dataset": "LeCaRD", "evaluation_ready": False,
            "note": "本导入器不构造相关性真值，不自动将未标注候选判为不相关。"}
