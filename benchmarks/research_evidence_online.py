"""Exercise a running ResearchWiki HTTP service using its configured answer provider."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from time import monotonic
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from researchwiki.qa.verification import answer_body, normalize_answer_citations


def request_json(url):
    with urlopen(url, timeout=45) as response:
        return json.load(response)


def check_citation(base, ref):
    sid = ref.get("source_id", "")
    url = ref.get("evidence_url") or ""
    if not re.fullmatch(r"[a-f0-9]{64}", sid) or not url.startswith(f"/api/documents/{sid}/"):
        return False
    with urlopen(base + url, timeout=40) as response:
        if ref.get("table_id"):
            return response.headers.get_content_type() == "image/png" and response.read(8) == b"\x89PNG\r\n\x1a\n"
        value = json.load(response)
    return bool(value.get("source_hash_verified") and value.get("text") == ref.get("evidence_text"))


def run_case(base, case, strategy, top_k, repeat):
    prompt = case["question"]
    payload = {"question": prompt, "top_k": top_k, "evidence_strategy": strategy, "source_ids": case.get("scope")}
    request = Request(base + "/api/ask/stream", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "Accept": "text/event-stream"})
    row = {"id": case["id"], "type": case["type"], "repeat": repeat, "question": prompt}
    started = monotonic()
    stages, drafts, result = [], [""], None
    try:
        with urlopen(request, timeout=240) as response:
            for raw in response:
                line = raw.decode().strip()
                if line.startswith("event:"):
                    kind = line[6:].strip()
                elif line.startswith("data:"):
                    data = json.loads(line[5:])
                    if kind == "result":
                        result = data
                    elif kind == "error":
                        raise ValueError(data.get("message", "SSE error"))
                    elif kind == "status":
                        stages.append(data.get("stage"))
                    elif kind == "delta":
                        drafts[-1] += data.get("text", "")
                    elif kind == "reset":
                        drafts.append("")
        if not result:
            raise ValueError("SSE stream ended without a final answer")
        body = answer_body(normalize_answer_citations(result["answer"]))
        refs = sorted({int(n) for n in re.findall(r"\[(\d+)\]", body)})
        sources = {obj["citation_index"]: obj for obj in result.get("sources", [])}
        exact = {}
        for n in refs:
            provenance = sources.get(n, {}).get("provenance") or []
            exact[n] = bool(provenance) and all(check_citation(base, ref) for ref in provenance)
        row.update(mode=result["mode"], provider=result.get("provider"), model=result.get("model"),
                   reason=result.get("fallback_reason") or result.get("reason"),
                   generation_started="generation" in stages, citation_repair="citation_repair" in stages,
                   answer=body, inline_citations=refs, original_locations=exact,
                   verified_cited_answer=result["mode"] == "llm" and bool(refs) and all(exact.values()))
        if len(drafts) > 1:
            row["discarded_draft"] = drafts[0]
    except (HTTPError, OSError, ValueError) as exc:
        row["error"] = str(exc)
    row["seconds"] = round(monotonic() - started, 2)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Running service URL; uses the configured online provider")
    parser.add_argument("--fixture", type=Path, default=Path(__file__).with_name("fixtures") / "research-evidence-v1.json")
    parser.add_argument("--ids", nargs="+", required=True, help="Explicit cases for online acceptance")
    parser.add_argument("--strategy", default="A5")
    parser.add_argument("--top-k", type=int, choices=range(1, 21), default=5)
    parser.add_argument("--repeat", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    by_id = {c["id"]: c for c in json.loads(args.fixture.read_text())["cases"]}
    if set(args.ids) - set(by_id):
        parser.error("Unknown question ID")
    base = args.base_url.rstrip("/")
    health = request_json(base + "/api/health")
    if not health["llm"]["configured"]:
        parser.error("The model is not configured on this service")
    jobs = [(by_id[i], n) for i in dict.fromkeys(args.ids) for n in range(1, args.repeat + 1)]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(lambda job: run_case(base, job[0], args.strategy, args.top_k, job[1]), jobs))
    out = {"strategy": args.strategy, "top_k": args.top_k, "llm": health["llm"], "rows": rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    print(f"{len(rows)} trials, {sum(bool(row.get('verified_cited_answer')) for row in rows)} generated answers with resolvable citations")
    if any(row.get("error") for row in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
