"""One non-root local service, or explicitly offline maintenance."""
from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from workspace import ROOT, backup, restore, validate_layout, workspace_lock


TEMPLATES = Path(__file__).resolve().parent


def seed(root):
    """Copy only missing defaults; preserve user configuration and schemas."""
    def copy(source, target):
        if target.is_symlink():
            raise ValueError("Workspace template path is a symbolic link.")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with source.open("rb") as inp, target.open("xb") as out:
                shutil.copyfileobj(inp, out)
    copy(TEMPLATES / "config.docker.yaml", root / "config.yaml")
    copy(TEMPLATES / "purpose.md", root / "purpose.md")
    for source in sorted((TEMPLATES / "schema").glob("*.md")):
        copy(source, root / "schema" / source.name)


def main(args):
    os.umask(0o077)
    if os.getuid() == 0:
        raise ValueError("ResearchWiki must run as the unprivileged image user.")
    os.chdir(ROOT)
    command, *rest = args or ["serve"]
    with workspace_lock(ROOT):
        if command == "restore" and not rest:
            restore(ROOT, sys.stdin.buffer)
            return
        if command == "backup" and rest in ([], ["--include-secrets"]):
            backup(ROOT, sys.stdout.buffer, include_secrets=bool(rest))
            return
        validate_layout(ROOT)
        seed(ROOT)
        if command == "serve" and not rest:
            import uvicorn
            from researchwiki.web import create_app
            from researchwiki.web.local_access import default_bridge_peer
            # No proxy header can impersonate a local client. The bridge
            # gateway is read from the kernel, not HTTP or a user input.
            gateway = default_bridge_peer()
            app = create_app(ROOT, docker_bridge_peer=gateway)
            uvicorn.run(app, host="0.0.0.0", port=8765, workers=1, proxy_headers=False)
            return
        if command == "set-key" and not rest:
            from researchwiki.secrets import save_deepseek_key
            key = getpass.getpass("DeepSeek API key: ").strip() if sys.stdin.isatty() else sys.stdin.readline().strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]{8,512}", key):
                raise ValueError("Invalid API key format.")
            save_deepseek_key(ROOT, key)
            return
        if command == "clear-key" and not rest:
            from researchwiki.secrets import delete_deepseek_key
            delete_deepseek_key(ROOT)
            return
        if command == "cli" and rest and rest[0] in {
            "init", "parse", "chunk-preview", "ingest", "search", "ask", "synthesize",
            "build", "compile", "graph", "jobs", "reviews", "delete"
        }:
            raise SystemExit(subprocess.call(["rw", "--root", str(ROOT), *rest]))
        raise ValueError("Use serve, backup [--include-secrets], restore, set-key, clear-key, or cli <rw-command>.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, RuntimeError) as exc:
        print("ResearchWiki Docker: " + str(exc), file=sys.stderr)
        raise SystemExit(1)
