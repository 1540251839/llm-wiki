"""Diff an existing published Claim bundle against a new offline verification."""
from collections import Counter


def revalidation_report(old, new):
    previous = {r["claim_id"]: r for r in old.get("claims", []) if isinstance(r, dict) and r.get("claim_id")}
    current = {r["claim_id"]: r for r in new.get("claims", [])}
    changed_ids = {}
    for record in current.values():
        if record.get("previous_claim_id"):
            changed_ids.setdefault(record["previous_claim_id"], []).append(record)
    rows = []
    for old_id, record in previous.items():
        before = record.get("verification") or {}
        if before.get("status") != "supported" and before.get("method") != "human_review":
            continue
        candidates = changed_ids.get(old_id, [])
        if old_id in current:
            candidates = [current[old_id], *candidates]
        # If a legacy ID split, only its genuine original wording can inherit a
        # decision; list all successor IDs so the split remains inspectable.
        matches = [r for r in candidates if r["statement"] == record.get("statement")]
        successor = matches[0] if len(matches) == 1 else candidates[0] if len(candidates) == 1 else None
        after = successor["verification"] if successor else {}
        retained = before.get("status") == after.get("status") and before.get("method") == after.get("method")
        outcome = "retained" if retained else "changed" if successor else "missing_or_ambiguous"
        rows.append({"old_id": old_id, "new_ids": [r["claim_id"] for r in candidates],
                     "statement": record.get("statement"), "outcome": outcome, "old_status": before.get("status"),
                     "old_method": before.get("method"), "new_status": after.get("status"),
                     "new_method": after.get("method"), "location": after.get("source_grounding"),
                     "context": after.get("context_integrity"), "context_window": after.get("context_window"),
                     "numeric_consistent": after.get("numeric_consistent"), "semantic_support": after.get("semantic_support"),
                     "reason": after.get("reason"), "old_locator": (record.get("evidence") or {}).get("locator"),
                     "locator": successor["evidence"].get("locator") if successor else None})
    return {"source_id": new["source_id"], "old_version": old.get("verifier_version"),
            "new_version": new["verifier_version"], "counts": dict(Counter(r["outcome"] for r in rows)), "rows": rows}
