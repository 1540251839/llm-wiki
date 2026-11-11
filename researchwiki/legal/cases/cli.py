"""Offline LeCaRD import command. Example: python -m researchwiki.legal.cases.cli ..."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .importer import import_lecard
from .store import CaseStore


def main(argv=None):
    p = argparse.ArgumentParser(description="Import local official LeCaRD candidates into the existing Wiki database")
    p.add_argument("--root", type=Path, default=Path("."), help="existing ResearchWiki workspace")
    p.add_argument("--candidates", type=Path, required=True, help="LeCaRD candidates ZIP or extracted directory")
    p.add_argument("--queries", type=Path, default=None, help="optional LeCaRD data/query/query.json")
    p.add_argument("--limit", type=int, default=500, help="maximum unique candidates 1..1500")
    args = p.parse_args(argv)
    from ...config import load_config
    from ...index.database import Database
    db = Database(load_config(args.root).db_path)
    try:
        report = import_lecard(CaseStore(db.conn), args.candidates, queries=args.queries, limit=args.limit)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    main()
