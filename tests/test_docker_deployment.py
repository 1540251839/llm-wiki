"""Offline regression for Docker-only locality, backup and fixed-root safety."""
import hashlib
import importlib.util
import io
import json
import os
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchwiki.index.database import Database
from researchwiki.web import create_app
from researchwiki.web.local_access import bridge_peer, default_bridge_peer


def load_workspace():
    path = Path(__file__).resolve().parents[1] / "docker" / "workspace.py"
    spec = importlib.util.spec_from_file_location("docker_workspace_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(os.name != "posix", reason="Docker maintenance uses Linux file locking")
def test_backup_restore_preserves_identity_and_excludes_keys(tmp_path):
    ws = load_workspace()
    root, restored = tmp_path / "source", tmp_path / "restored"
    root.mkdir()
    restored.mkdir()
    (root / "config.yaml").write_text("wiki:\n  root: ./wiki\ndatabase:\n  path: ./data/researchwiki.db\n")
    payload = b"A source for Docker backup validation."
    sid = hashlib.sha256(payload).hexdigest()
    raw = root / "raw" / "papers" / (sid + ".txt")
    raw.parent.mkdir(parents=True)
    raw.write_bytes(payload)
    db = Database(root / ws.DB)
    db.register_source(sid, "/workspace/raw/papers/" + raw.name, "/workspace/raw/papers/" + raw.name,
                       "text/plain", len(payload))
    db.upsert_paper(sid, "Test Paper", [], None, "/workspace/raw/papers/" + raw.name,
                    "/workspace/raw/papers/" + raw.name, "INDEXED")
    identity = db.library_id
    db.close()
    (root / ".env").write_text("DEEPSEEK_API_KEY=fixture-private\n")
    (root / "data/private").mkdir()
    (root / "data/private/deepseek_api_key").write_text("fixture-private")
    buffer = io.BytesIO()
    with ws.workspace_lock(root):
        with pytest.raises(ValueError, match="in use"):
            with ws.workspace_lock(root):
                pass
        ws.backup(root, buffer)
    buffer.seek(0)
    with ws.workspace_lock(restored):
        ws.restore(restored, buffer)
    assert not (restored / ".env").exists()
    assert not (restored / "data/private").exists()
    assert (restored / raw.relative_to(root)).read_bytes() == payload
    db = Database(restored / ws.DB)
    try:
        assert db.library_id == identity
        assert db.get_paper(sid)["raw_path"] == "/workspace/raw/papers/" + raw.name
    finally:
        db.close()
    with pytest.raises(ValueError, match="empty"):
        ws.restore(restored, io.BytesIO(buffer.getvalue()))


@pytest.mark.skipif(os.name != "posix", reason="Docker maintenance uses Linux file locking")
def test_backup_rejects_foreign_root_and_unsafe_archive(tmp_path):
    ws = load_workspace()
    root = tmp_path / "root"
    root.mkdir()
    (root / "config.yaml").write_text("database:\n  path: /another/workspace/db.sqlite\n")
    with pytest.raises(ValueError, match="fixed workspace"):
        ws.validate_layout(root)
    (root / "config.yaml").unlink()
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        meta = json.dumps({"format": 1, "root": "/workspace", "includes_secrets": False}).encode()
        header = tarfile.TarInfo(ws.HEADER)
        header.size = len(meta)
        tar.addfile(header, io.BytesIO(meta))
        bad = tarfile.TarInfo("data/../../outside")
        bad.size = 1
        tar.addfile(bad, io.BytesIO(b"x"))
    archive.seek(0)
    with pytest.raises(ValueError, match="unsafe"):
        ws.restore(root, archive)
    assert not list(root.iterdir())
    assert not (tmp_path / "outside").exists()


def test_gateway_parser_only_accepts_exact_private_default_route(tmp_path):
    route = tmp_path / "route"
    route.write_text("Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
                     "eth0 00000000 010012AC 0003 0 0 0 00000000 0 0 0\n"
                     "eth0 000012AC 00000000 0001 0 0 0 0000FFFF 0 0 0\n")
    assert default_bridge_peer(route) == "172.18.0.1"
    for value in ("127.0.0.1", "0.0.0.0", "8.8.8.8", "172.18.0.0/16"):
        with pytest.raises(ValueError):
            bridge_peer(value)


def test_docker_local_guard_keeps_mutations_local(tmp_path, monkeypatch):
    for name in ("DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "KIMI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    app = create_app(tmp_path, docker_bridge_peer="172.18.0.1")
    headers = {"X-RW-Config-Action": "1"}
    payload = {"api_key": "fixture-key-not-real"}
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("172.18.0.1", 4321)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/health", headers={"Host": "evil.example"}).status_code == 403
        assert client.post("/api/settings/deepseek-key", json=payload).status_code == 403
        assert client.post("/api/settings/deepseek-key", json=payload,
                           headers={**headers, "Origin": "http://evil.example"}).status_code == 403
        assert client.post("/api/research-notes", json={"title": "x", "content": "y"},
                           headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert client.post("/api/settings/deepseek-key", json=payload,
                           headers={**headers, "Origin": "http://127.0.0.1:8765"}).status_code == 200
        assert client.delete("/api/settings/deepseek-key", headers=headers).status_code == 200
        assert not client.get("/api/settings").json()["credentials"]["stored_locally"]
    other = create_app(tmp_path, docker_bridge_peer="172.18.0.1")
    with TestClient(other, base_url="http://127.0.0.1:8765", client=("172.18.0.2", 4321)) as client:
        assert client.get("/health", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
        assert client.post("/api/settings/deepseek-key", json=payload, headers=headers).status_code == 403
