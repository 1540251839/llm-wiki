"""Opt-in public PDF bibliography comparison; no model calls or private library writes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request

PAPERS = [
    ("ddef", "https://hpc.ec.tuwien.ac.at/files/Dual-level_Deep_Evidential_Fusion_1-s2.0-S1566253523004293-main.pdf",
     "Dual-level Deep Evidential Fusion: Integrating multimodal information for enhanced reliable decision-making in deep learning"),
    ("icu", "https://repository.essex.ac.uk/43515/1/main.pdf",
     "Advancing ICU decision making through multimodal data fusion in predicting cardiovascular disorders"),
    ("umr", "https://aclanthology.org/2024.acl-long.239.pdf",
     "Uncertainty-Guided Modal Rebalance for Hateful Memes Detection"),
    ("uca", "https://aclanthology.org/2024.lrec-main.1475.pdf",
     "Uncertainty-Aware Cross-Modal Alignment for Hate Speech Detection"),
]
PROBE = r"""
import json
from pathlib import Path
import sys
from researchwiki.extraction.basic import extract_basic
from researchwiki.parsing.pdf import parse_file
p = Path(sys.argv[1])
doc = parse_file(p)
paper = extract_basic(doc, p)
provenance = paper.extraction_meta.get("bibliographic", {}).get("title", {})
print(json.dumps({"title": paper.title, "pages": len(doc.pages), "author_count": len(paper.authors),
                  "year": paper.year, "title_rule": provenance.get("rule"),
                  "title_evidence_count": len([e for e in provenance.get("evidence", []) if e])}, ensure_ascii=False))
"""

def normalize(value):
    return re.sub(r"\s+", " ", value).strip().casefold()

def probe(repo, path):
    env = {**os.environ, "PYTHONPATH": str(repo)}
    out = subprocess.check_output([sys.executable, "-c", PROBE, str(path)], cwd=repo, env=env, text=True, timeout=60)
    return json.loads(out.strip().splitlines()[-1])

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path, required=True)
    args = parser.parse_args()
    current = Path(__file__).resolve().parents[1]
    baseline = args.baseline.resolve()
    results = []
    with tempfile.TemporaryDirectory(prefix="rw-public-pdf-") as directory:
        for key, url, expected in PAPERS:
            row = {"paper": key, "expected": expected, "url": url}
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "ResearchWiki public PDF metadata verification"})
                with urllib.request.urlopen(req, timeout=25) as response:
                    content = response.read(30_000_001)
                if not content.startswith(b"%PDF-") or len(content) > 30_000_000:
                    raise ValueError("download is not a PDF within the size limit")
                path = Path(directory) / (key + ".pdf")
                path.write_bytes(content)
                row.update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
                row["before"] = probe(baseline, path)
                row["after"] = probe(current, path)
                for version in ("before", "after"):
                    row[version]["title_match"] = normalize(row[version]["title"]) == normalize(expected)
            except Exception as error:
                row["error"] = str(error)
            results.append(row)
            print("REAL_PDF_RESULT " + json.dumps(row, ensure_ascii=False), flush=True)
    completed = [row for row in results if "after" in row]
    print("REAL_PDF_SUMMARY " + json.dumps({"downloaded_and_tested": len(completed), "requested": len(PAPERS),
          "before_title_matches": sum(r["before"]["title_match"] for r in completed),
          "after_title_matches": sum(r["after"]["title_match"] for r in completed)}), flush=True)
    if len(completed) != len(PAPERS) or not all(row["after"]["title_match"] for row in completed):
        sys.exit(1)

if __name__ == "__main__":
    main()
