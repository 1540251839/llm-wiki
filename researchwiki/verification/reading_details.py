"""Source-bound semantic review of extracted reading notes, separate from Claim approval."""
import json
from collections import Counter

from ..extraction.checkpoints import digest, safe_response_meta
from ..extraction.evidence import DETAIL_FIELDS, clean_reading_text, current_detail_span
from ..extraction.prompts import WIKI_ATTRIBUTION
from ..parsing.registry import assert_paper_parser, document_parser_identity
from ..qa.verification import statement_support
from ..wiki.refine import numbers_supported

BATCH_SIZE = 8
INPUT_CHARS = 18_000
PRIORITY = {"mechanism", "workflow", "principle", "usage", "result", "application", "innovation"}
STATES = {"model_supported", "conflict", "insufficient"}
# Reuse the Wiki attribution policy, narrowing its citation scope to one original per field.
PROMPT = WIKI_ATTRIBUTION + """
For this task return one review for EVERY input item, including negative decisions:
{"reviews":[{"item":1,"refs":[1],"verdict":"supported|conflict|insufficient"}]}.
Each item has exactly ONE permissible original, the one with the same number. Evaluate the
field, named entity, study ownership, and the entire statement against that original alone.
A named comparison baseline is not the proposed model. A change in polarity, number, unit,
conditions or subject is conflict. An unstated property is insufficient. No outside knowledge.
Optionally return "equivalent_pairs":[[i,j]] for two supported interpretations of the SAME
entity and field. The two originals must EACH support BOTH readings in full: preserve every
condition, variant, attribution and numerical result. Distinct steps and complementary facts
are not equivalent. When uncertain, leave the pair separate.
"""


def review_key(row, source_id):
    span = row["evidence"]
    return digest([source_id, row["kind"], row.get("entity", ""), row["field"], row["text"],
                   *[span.get(k) for k in ("parser_id", "parser_version", "page", "char_start", "char_end", "quote")]])


def _compatible_readings(a, b):
    if (a["kind"], a["entity"], a["field"]) != (b["kind"], b["entity"], b["field"]):
        return False
    for statement, other in [(a["text"], b), (b["text"], a)]:
        quote = other["evidence"]["quote"]
        state, _, _ = statement_support(statement, [quote])
        if state not in {"partial", "supported"} or not numbers_supported(statement, [quote]):
            return False
    return True


def review_batch(paper, document, llm, previous=None, *, generate=True):
    """Rebind cached decisions to current text and model; run at most one structured generation."""
    assert_paper_parser(document, paper)
    sid = paper.source_hash
    parser = document_parser_identity(document)
    policy = digest([PROMPT, "reading-detail-v1", llm.provider, llm.model])
    previous = previous if isinstance(previous, dict) else {}
    saved = previous.get("decisions") if previous.get("policy") == policy and previous.get("source_id") == sid else {}
    saved = saved if isinstance(saved, dict) else {}
    pages = {p.number: p.text for p in document.pages}
    rows = {}
    invalid = 0
    for row in paper.knowledge_details:
        kind, field = row.get("kind"), row.get("field")
        text = clean_reading_text(row.get("text"))
        span = row.get("evidence")
        if (not isinstance(kind, str) or not isinstance(field, str) or field not in DETAIL_FIELDS.get(kind, {})
                or not isinstance(row.get("entity", ""), str) or (kind != "paper" and not row.get("entity", "").strip())
                or not text or not current_detail_span(span, pages, parser)):
            invalid += 1
            continue
        key = review_key(row, sid)
        if key in rows:
            continue
        state = saved.get(key, "pending")
        if not isinstance(state, str) or state not in STATES:
            state = "pending"
        quote = span["quote"]
        check, numeric, _ = statement_support(text, [quote])
        if check == "conflict" or not numbers_supported(text, [quote]):
            state = "rule_conflict"
        elif check == "insufficient" or numeric == "unconfirmed":
            state = "rule_insufficient"
        item = {"id": key, "kind": kind, "field": field, "entity": row.get("entity", ""),
                "text": text, "evidence": span, "state": state}
        rows[key] = item
    pending = sorted((row for row in rows.values() if row["state"] == "pending"),
                     key=lambda row: (row["field"] not in PRIORITY, row["kind"], row["entity"], row["field"]))
    batch, size = [], 0
    for row in pending:
        cost = len(row["text"]) + len(row["evidence"]["quote"]) + len(row["entity"]) + 120
        if cost > INPUT_CHARS:
            row["state"] = "oversize"
        elif len(batch) < BATCH_SIZE and size + cost <= INPUT_CHARS:
            batch.append(row)
            size += cost
    prior_pairs = previous.get("equivalent_pairs", []) if isinstance(previous.get("decisions"), dict) and saved else []
    pairs = set()
    # Never take the transitive closure; each displayed pair needs its own double attribution.
    for pair in prior_pairs if isinstance(prior_pairs, list) else ():
        if (isinstance(pair, list) and len(pair) == 2 and all(isinstance(k, str) and k in rows for k in pair)
                and pair[0] != pair[1] and all(rows[k]["state"] == "model_supported" for k in pair)
                and _compatible_readings(rows[pair[0]], rows[pair[1]])):
            pairs.add(tuple(sorted(pair)))
    usage = {}
    if generate and batch:
        if not llm.enabled:
            raise ValueError("请先配置模型密钥。")
        items, originals = [], []
        for i, row in enumerate(batch, 1):
            items.append({"item": i, "entity": row["entity"], "kind": row["kind"],
                          "field": row["field"], "text": row["text"], "refs": [i]})
            originals.append({"id": i, "text": row["evidence"]["quote"]})
        payload = json.dumps({"items": items, "originals": originals}, ensure_ascii=False)
        result = llm.structured(PROMPT, payload, max_output_tokens=1200, json_max_retries=0)
        reviews = result.get("reviews")
        if not isinstance(reviews, list):
            raise ValueError("模型未返回逐项复核结果，请重试。")
        usage = safe_response_meta(llm.last_response_meta)
        counts = Counter(v["item"] for v in reviews if isinstance(v, dict) and type(v.get("item")) is int)
        for v in reviews:
            if not isinstance(v, dict):
                continue
            i = v.get("item")
            refs = v.get("refs")
            verdict = v.get("verdict")
            if (type(i) is int and 1 <= i <= len(batch) and counts[i] == 1 and isinstance(refs, list)
                    and len(refs) == 1 and type(refs[0]) is int and refs[0] == i
                    and verdict in ("supported", "conflict", "insufficient")):
                batch[i - 1]["state"] = "model_supported" if verdict == "supported" else verdict
        if not any(row["state"] in STATES for row in batch):
            raise ValueError("模型返回的编号或复核状态无效，本批结果未保存。")
        proposed = result.get("equivalent_pairs", [])
        for pair in proposed if isinstance(proposed, list) else ():
            if (isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
                    and all(type(i) is int and 1 <= i <= len(batch) for i in pair)):
                a, b = [batch[i-1] for i in pair]
                if a["state"] == b["state"] == "model_supported" and _compatible_readings(a, b):
                    pairs.add(tuple(sorted([a["id"], b["id"]])))
    counts = Counter(row["state"] for row in rows.values())
    return {"source_id": sid, "policy": policy, "model": llm.model, "provider": llm.provider,
            "items": list(rows.values()), "counts": dict(counts), "invalid_anchors": invalid,
            "remaining": counts["pending"], "usage": usage, "equivalent_pairs": sorted(map(list, pairs)),
            "decisions": {key: row["state"] for key, row in rows.items() if row["state"] in STATES}}
