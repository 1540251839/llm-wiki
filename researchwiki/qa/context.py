from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .retrieval import factual_text
from ..wiki.manager import parse_frontmatter
from ..wiki.markup import compiler_plain_text


def _int_config(config: Dict[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(maximum, int(config.get(key, default))))
    except (TypeError, ValueError):
        return default


def assemble_context(question: str, results: List[Dict[str, Any]],
                     config: Optional[Dict[str, Any]] = None) -> Tuple[str, List[Dict[str, Any]], Dict[str, int]]:
    """Pack typed evidence objects and provenance into one global character budget."""
    value = config or {}
    maximum = _int_config(value, "max_context_chars", 48000, 8000, 1_000_000)
    reserve = _int_config(value, "response_reserve_chars", 6000, 1000, maximum // 2)
    per_object = _int_config(value, "max_page_chars", 9000, 1000, maximum)
    overhead = _int_config(value, "prompt_overhead_chars", 1200 + len(question), 0, 10_000_000)
    budget = max(0, maximum - reserve - overhead)
    scope = set(value.get("source_ids") or ())
    unrepresented = {span.get("source_id") for item in results for span in (item.get("sources") or [])} & scope
    unread_sections = {(item["sources"][0]["source_id"], item["section"]) for item in results if item.get("sources")
                       if "paper_section" in (item.get("retrieval_signals") or ()) and item.get("section")}
    pieces, included = [], []
    used, evidence_count = 0, 0
    next_number = value.get("citation_start", 0) + 1
    existing_numbers = value.get("citation_numbers") or {}
    for item in results:
        kind = str(item.get("evidence_type") or "wiki_excerpt")
        content = str(item.get("content") or "")
        if kind != "raw_excerpt":
            content = factual_text(content)
        if parse_frontmatter(content).get("verification_status") == "no_supported_claims":
            continue
        if kind == "wiki_excerpt":
            content = compiler_plain_text(content)
        if kind == "supported_claim" and item.get("verification_status") != "supported":
            continue
        owners = {span.get("source_id") for span in (item.get("sources") or [])}
        slots = max(1, len(unrepresented) + int(bool(unrepresented) and not owners & unrepresented))
        section_key = (next(iter(owners), None), item.get("section"))
        if section_key in unread_sections:
            slots = max(slots, len(unread_sections))
        capacity = min(per_object, budget - used - 8)
        if capacity <= 0:
            break
        remaining = min(capacity, (budget - used) // slots - 8)
        child = item.get("matched_child")
        number = next_number
        label = "SUPPORTED CLAIM" if kind == "supported_claim" else "RAW EXCERPT — original-text location only, NOT independently supported" if kind == "raw_excerpt" else "WIKI EXCERPT"
        header = "SOURCE [" + str(number) + "]: [[" + str(item.get("title") or "")[:180] + "]]\n"
        if "paper_section" in (item.get("retrieval_signals") or ()) or (
                value.get("evidence_strategy") == "A0" and kind == "raw_excerpt" and item.get("section")):
            header += "Original section: " + str(item["section"])[:120] + "\n"
        header += "EVIDENCE TYPE: " + label + "\n"
        source_lines, selected = [], []
        # A fair share can be smaller than the SHA, locator and excerpt of a
        # single usable source. Borrow only its minimum cost, then recalculate
        # all remaining shares with the actual amount spent.
        content_reserve = min(80, len(content))
        fixed_cost = len(header) + len("PROVENANCE:\n") + content_reserve
        provenance_used = 0
        for source in item.get("sources") or []:
            line = "- " + str(source.get("original_name") or source.get("source_path") or "source")[:150]
            source_id = str(source.get("source_id") or "")
            line += " [sha256:" + source_id + "] @ " + str(source.get("locator") or "")[:180]
            line += " | verification_status=" + str(source.get("verification_status") or "source_locator")[:32]
            if source.get("claim_id"):
                line += " | claim_id=" + str(source["claim_id"])[:100]
            # Original slices already form the content; do not duplicate them.
            quote = str(source.get("evidence_text") or "")
            minimum_quote = min(40, len(quote)) if kind != "raw_excerpt" else 0
            quote_prefix = "\n  RAW EVIDENCE: " if minimum_quote else ""
            if not selected:
                minimum_cost = fixed_cost + len(line) + 1 + len(quote_prefix) + minimum_quote
                remaining = min(capacity, max(remaining, minimum_cost))
            provenance_limit = min(2200, remaining - fixed_cost)
            if quote and kind != "raw_excerpt":
                available = provenance_limit - provenance_used - len(line) - len(quote_prefix) - 1
                if available < minimum_quote:
                    continue
                shown_quote = quote[:min(900, available)]
                line += quote_prefix + shown_quote
                source = {**source, "context_quote": shown_quote}
            if provenance_used + len(line) + 1 > provenance_limit:
                continue
            source_lines.append(line)
            selected.append(source)
            provenance_used += len(line) + 1
        if kind in {"supported_claim", "raw_excerpt"} and not selected:
            continue
        if source_lines:
            header += "PROVENANCE:\n" + "\n".join(source_lines) + "\n"
        allowance = max(0, remaining - len(header))
        lo, hi = 0, min(len(content), allowance)
        if kind == "raw_excerpt" and len(selected) == 1 and allowance < len(content):
            from .windows import sentence_window
            original = selected[0]
            if original.get("evidence_text") == content and allowance:
                origin = original["char_start"]
                matched = (child.get("sources") or [{}])[0] if isinstance(child, dict) else {}
                first = matched.get("char_start", origin) - origin
                last = matched.get("char_end", origin + 1) - origin
                if not 0 <= first < last <= len(content):
                    first, last = 0, 1
                lo, hi = sentence_window(content, first, last, allowance, neighbors=not bool(matched))
                if matched:
                    item = {**item, "expansion": {**item.get("expansion", {}), "reason":"context_budget"}}
                first, last = origin+lo, origin+hi
                locator = f"page:{original.get('page_number')}#chars={first}-{last}"
                selected = [{**original, "evidence_text": content[lo:hi], "quote":content[lo:hi],
                             "char_start":first, "char_end":last, "locator":locator}]
                if original.get("locator"):
                    header = header.replace(original["locator"], locator, 1)
        excerpt = content[lo:hi]
        if not excerpt.strip():
            continue
        if len(selected) == 1 and existing_numbers:
            span = selected[0]
            anchor = (span.get("source_id"), span.get("page_number"), span.get("char_start"), span.get("char_end"))
            if anchor in existing_numbers:
                number = existing_numbers[anchor]
                header = header.replace(f"SOURCE [{next_number}]", f"SOURCE [{number}]", 1)
        body = excerpt
        if (value.get("reading_plan") or value.get("reading_profile")) and kind == "raw_excerpt":
            from .excerpts import display_excerpt, raw_sentences
            # Use the same complete original sentences available to the verifier.
            # The card always retains the exact canonical PDF slice.
            lines = []
            visible_sentences = []
            capacity = remaining - len(header)
            for sentence in raw_sentences(excerpt, item.get("section", "")):
                line = f"S{len(lines)+1} " + display_excerpt(sentence) + "\n"
                if len(line) <= capacity:
                    lines.append(line)
                    visible_sentences.append(display_excerpt(sentence))
                    capacity -= len(line)
            if lines:
                body = "".join(lines)
                item = {**item, "reading_sentences": visible_sentences}
        block = header + body
        if number == next_number:
            next_number += 1
        pieces.append(block)
        included.append({**item, "citation_index": number, "context_excerpt": excerpt, "context_sources": selected})
        unread_sections.discard(section_key)
        unrepresented.difference_update(span.get("source_id") for span in selected)
        evidence_count += len(selected)
        used += len(block) + 8
    return "\n\n---\n\n".join(pieces), included, {
        "max_context_chars": maximum, "response_reserve_chars": reserve,
        "prompt_overhead_chars": overhead,
        "page_budget_chars": budget, "used_chars": used, "pages_included": len(included),
        "pages_retrieved": len(results), "source_evidence_included": evidence_count,
        "supported_claims_included": sum(item.get("evidence_type") == "supported_claim" for item in included),
        "raw_excerpts_included": sum(item.get("evidence_type") == "raw_excerpt" for item in included),
    }
