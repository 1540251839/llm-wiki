"""Offline backup/restore and fixed-path workspace validation for the Docker image.

Never overwrite an existing workspace. Archives are local private artifacts,
not a public import format; reject links, special files and path traversal.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

import yaml


ROOT = Path("/workspace")
LOCK = ".researchwiki.lock"
SEED = ".rw-docker-volume"
HEADER = "researchwiki-backup.json"
DIRS = {"raw", "wiki", "data", "schema", "logs"}
FILES = {"config.yaml", "purpose.md", ".env"}
DB = Path("data/researchwiki.db")
HASH = re.compile(r"[0-9a-f]{64}\Z")


@contextlib.contextmanager
def workspace_lock(root):
    """The app and offline container maintenance commands share one lock."""
    if not root.is_dir():
        raise ValueError("The workspace volume is missing.")
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    with os.fdopen(os.open(root / LOCK, flags, 0o600), "rb+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Workspace in use; stop ResearchWiki before offline maintenance.") from exc
        yield


def _safe_path(path, logical, directory):
    base = logical / directory
    value = Path(path)
    return value.is_absolute() and ".." not in value.parts and value.is_relative_to(base)


def validate_layout(root, logical=ROOT, *, verify=False):
    """Check fixed paths before serving or installing a restored archive.

    A native workspace often contains absolute source/page paths. A raw file
    copy to /workspace must never silently create broken or new identities.
    """
    for name in (*DIRS, *FILES):
        if (root / name).is_symlink():
            raise ValueError("Workspace symlinks are not supported: " + name)
    config_path = root / "config.yaml"
    if config_path.exists():
        data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError("Invalid workspace configuration.")
        for section, key, default in (("wiki", "root", "wiki"), ("database", "path", str(DB))):
            value = Path(str((data.get(section) or {}).get(key, default)))
            effective = value if value.is_absolute() else logical / value
            if effective != logical / default:
                raise ValueError("Docker v1 requires the fixed workspace Wiki and database paths.")
    db_path = root / DB
    if db_path.is_symlink():
        raise ValueError("Workspace database must not be a symbolic link.")
    if not db_path.exists():
        if verify:
            raise ValueError("Backup is missing its database.")
        if any((root / sub).exists() and any((root / sub).iterdir())
               for sub in ("raw/papers", "wiki", "data/extractions")):
            raise ValueError("Existing data without its database; restore a complete workspace instead.")
        return
    uri = db_path.resolve().as_uri() + "?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"papers", "sources", "wiki_pages", "workspace_meta"} <= tables:
            raise ValueError("Not a supported ResearchWiki workspace database.")
        checks = [
            ("SELECT raw_path FROM papers WHERE status != 'DELETED'", "raw/papers"),
            ("SELECT raw_path FROM sources WHERE deleted_at IS NULL", "raw/papers"),
            ("SELECT path FROM wiki_pages", "wiki"),
        ]
        if "ingest_jobs" in tables:
            checks.append(("SELECT source_path FROM ingest_jobs WHERE status IN ('PENDING','RUNNING')", "."))
        for query, directory in checks:
            for (value,) in conn.execute(query):
                if value and not _safe_path(value, logical, directory):
                    raise ValueError("Workspace contains paths outside its container root. "
                                     "Native/cross-root migration is not supported by Docker v1.")
        if verify:
            if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Backup database integrity check failed.")
            if not conn.execute("SELECT value FROM workspace_meta WHERE key='library_id'").fetchone():
                raise ValueError("Backup is missing the library identity.")
            for sid, raw_path in conn.execute("SELECT id,raw_path FROM papers WHERE status='INDEXED'"):
                if not HASH.fullmatch(sid or "") or not raw_path:
                    raise ValueError("Indexed source has an invalid identity.")
                file = root / Path(raw_path).relative_to(logical)
                if not file.is_file() or file.is_symlink():
                    raise ValueError("Indexed original missing from backup: " + sid)
                sha = hashlib.sha256()
                with file.open("rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        sha.update(block)
                if sha.hexdigest() != sid:
                    raise ValueError("Indexed original hash mismatch: " + sid)


def _included(rel, include_secrets):
    parts = rel.parts
    if not parts or rel.is_absolute() or any(p in {"", ".", ".."} for p in parts):
        return False
    if parts[0] in FILES:
        return len(parts) == 1 and (parts[0] != ".env" or include_secrets)
    if parts[0] not in DIRS:
        return False
    if parts[:2] == ("data", "private"):
        return include_secrets
    return True


def _plaintext_key(value):
    if isinstance(value, dict):
        return any((str(key).casefold() in {"api_key", "password", "secret", "token"} and bool(v))
                   or _plaintext_key(v) for key, v in value.items())
    if isinstance(value, list):
        return any(_plaintext_key(item) for item in value)
    return False


def backup(root, output, *, include_secrets=False, logical=ROOT):
    """Write a gzip archive to stdout; caller must hold the offline lock."""
    validate_layout(root, logical, verify=True)
    if not (root / "config.yaml").is_file():
        raise ValueError("Workspace configuration is missing.")
    if not include_secrets and _plaintext_key(yaml.safe_load((root / "config.yaml").read_text())):
        raise ValueError("Move plaintext credentials out of config.yaml or explicitly include secrets.")
    # Verify the file inventory before starting to write an archive. Never
    # traverse a symlink, including one pointing outside the volume.
    paths = []
    def visit(path):
        rel = PurePosixPath(path.relative_to(root).as_posix())
        if not _included(rel, include_secrets):
            return
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("Unsupported workspace file: " + str(rel))
        paths.append((path, rel))
        if path.is_dir():
            for child in sorted(path.iterdir()):
                visit(child)
    for name in sorted(DIRS | FILES):
        path = root / name
        if path.exists() or path.is_symlink():
            visit(path)
    with tarfile.open(fileobj=output, mode="w|gz") as archive:
        meta = json.dumps({"format": 1, "root": str(logical), "includes_secrets": include_secrets}).encode()
        info = tarfile.TarInfo(HEADER)
        info.size = len(meta)
        info.mode = 0o600
        archive.addfile(info, io.BytesIO(meta))
        for path, rel in paths:
            archive.add(path, arcname=str(rel), recursive=False)


def restore(root, source, *, logical=ROOT):
    """Stage and validate a trusted local archive before publishing to an empty volume."""
    if any(path.name not in {LOCK, SEED} for path in root.iterdir()):
        raise ValueError("Restore requires a new, empty workspace volume; never overwrite live data.")
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=root) as temporary:
        stage = Path(temporary)
        seen = set()
        with tarfile.open(fileobj=source, mode="r|gz") as archive:
            header = archive.next()
            if header is None or header.name != HEADER or not header.isfile() or header.size > 4096:
                raise ValueError("Not a ResearchWiki Docker backup.")
            with archive.extractfile(header) as stream:
                meta = json.load(stream)
            if (not isinstance(meta, dict) or meta.get("format") != 1 or meta.get("root") != str(logical)
                    or type(meta.get("includes_secrets")) is not bool):
                raise ValueError("Unsupported backup format or workspace root.")
            while True:
                member = archive.next()
                if member is None:
                    break
                rel = PurePosixPath(member.name)
                if (not _included(rel, meta["includes_secrets"]) or rel in seen
                        or "\\" in member.name or not (member.isdir() or member.isfile())):
                    raise ValueError("Invalid or unsafe backup member.")
                seen.add(rel)
                target = stage.joinpath(*rel.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True, mode=0o700)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    with archive.extractfile(member) as contents, target.open("xb") as handle:
                        shutil.copyfileobj(contents, handle)
                    target.chmod(0o600)
        if not (stage / "config.yaml").is_file():
            raise ValueError("Backup configuration is missing.")
        validate_layout(stage, logical, verify=True)
        installed = []
        try:
            for path in sorted(stage.iterdir()):
                os.replace(path, root / path.name)
                installed.append(path.name)
        except OSError:
            for name in reversed(installed):
                os.replace(root / name, stage / name)
            raise
