"""Per-field source quote checks; never treat a page citation as claim verification."""
from __future__ import annotations

from collections import defaultdict
import re
from typing import Any, Dict, List

from ..models import ENTITY_RELATION_TYPES, Page, ParsedDocument
from ..parsing.registry import document_parser_identity

# These describe a paper's own treatment of an entity, never a new Wiki type.
DETAIL_FIELDS = {
    "paper": {"background": "研究背景", "problem": "研究问题", "idea": "核心思想", "workflow": "方法流程",
              "innovation": "创新点", "result": "实验结果", "limitation": "局限性"},
    "method": {"definition": "方法定义", "principle": "基本原理", "mechanism": "关键机制",
               "workflow": "实现流程", "scenario": "适用场景", "application": "具体应用",
               "strength": "优势", "limitation": "局限性"},
    "dataset": {"origin": "数据来源", "task": "任务", "size": "规模", "composition": "样本构成",
                "construction": "构造方式", "annotation": "标注规则", "usage": "实验用途"},
    "topic": {"background": "研究背景", "problem": "研究问题", "route": "技术路线",
              "study": "代表性研究", "challenge": "研究挑战"},
}

ALLOWED_FIELDS = re.compile(
    r"^(?:title|abstract|abstract_zh|keywords|research_problem|methodology|"
    r"experiment_info|metrics(?:[.:]\d+)?|contributions(?:[.:]\d+)?|"
    r"findings(?:[.:]\d+)?|limitations(?:[.:]\d+)?|"
    r"methods[.:][^\n]{1,120}|datasets[.:][^\n]{1,120})$"
)


def locate_quote(document: ParsedDocument, quote: str, *, ranges=None) -> Dict[str, Any]:
    quote = quote.strip()
    if len(quote) < 12 or len(quote) > 1400:
        return {"status": "unverified", "reason": "quote_missing_or_invalid"}
    # Whitespace-normalized matching, preserving original offsets and quotes.
    parts = quote.split()
    if not parts:
        return {"status": "unverified", "reason": "quote_missing_or_invalid"}
    expr = re.compile(r"\s+".join(re.escape(part) for part in parts), re.I)
    for page in document.pages or [Page(1, document.text)]:
        for low, high in ([(0, len(page.text))] if ranges is None else ranges.get(page.number, ())):
            found = expr.search(page.text, low, high)
            if not found:
                continue
            a,b = found.span()
            return {
                "status": "quote_matched", "page": page.number,
                **document_parser_identity(document),
                "char_start": a, "char_end": b,
                "quote": page.text[a:b],
                "locator": f"page:{page.number}#chars={a}-{b}",
            }
    return {"status": "unverified", "reason": "quote_not_found_in_source"}


def _chunk_ranges(chunk):
    ranges = defaultdict(list)
    for part in chunk.segments:
        spans = ranges[part["page"]]
        start, end = part["char_start"], part["char_end"]
        if spans and spans[-1][1] == start:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    return ranges


def claim_attributes(raw, entities, quote, document, chunk):
    """Retain a typed relation hint only for two declared endpoints and an in-chunk quote."""
    attrs = dict(raw) if isinstance(raw, dict) else {}
    if "predicate" not in attrs:
        return attrs
    predicate = attrs.pop("predicate")
    subject, obj = attrs.pop("subject", None), attrs.pop("object", None)
    for key in ("source_id", "source_hash", "sha256", "page", "page_number", "char_start",
                "char_end", "locator", "parser_id", "parser_version", "verification_status"):
        attrs.pop(key, None)
    if not all(isinstance(v, str) for v in (subject, predicate, obj)):
        return attrs
    kind = ENTITY_RELATION_TYPES.get(predicate)
    allowed = {e["name"].casefold(): e["name"] for e in entities if e["type"] == kind}
    subject, obj = allowed.get(subject.strip().casefold()), allowed.get(obj.strip().casefold())
    if not subject or not obj or subject == obj or document is None:
        return attrs
    if locate_quote(document, quote, ranges=_chunk_ranges(chunk))["status"] == "quote_matched":
        attrs.update(subject=subject, predicate=predicate, object=obj)
    return attrs


# Match standalone placeholders only, not valid sentences containing these words.
_READING_PLACEHOLDERS = frozenset({
    "application", "explicit mechanism", "principle", "role", "description",
    "statistics", "definition", "mechanism", "workflow", "scenario", "usage",
    "experiment usage or mention", "explicit source numbers only",
    "definition from the paper", "string", "unknown", "none", "null", "n/a",
    "not specified", "not provided", "待补充", "暂无", "未知", "未提供",
    "具体应用", "基本原理", "方法定义", "实验用途", "研究问题",
})

def clean_reading_text(value):
    """Filter whole placeholder paragraphs, preserving actual explanatory prose."""
    if not isinstance(value, str):
        return ""
    return "\n\n".join(part.strip() for part in re.split(r"\n\s*\n", value)
                       if part.strip() and " ".join(part.strip().casefold().strip(" .:：。").split())
                       not in _READING_PLACEHOLDERS)


def verified_details(document, rows, chunk):
    """Accept only attributes with a quote in the actual input to this worker."""
    if not isinstance(rows, list):
        return []
    ranges = _chunk_ranges(chunk)
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind, field = row.get("kind"), row.get("field")
        if not isinstance(kind, str) or not isinstance(field, str) or field not in DETAIL_FIELDS.get(kind, {}):
            continue
        text, name, quote = row.get("text"), row.get("entity", ""), row.get("quote")
        text = clean_reading_text(text)
        if not text or not isinstance(quote, str):
            continue
        if kind != "paper" and (not isinstance(name, str) or not name.strip()):
            continue
        evidence = locate_quote(document, quote, ranges=ranges)
        if evidence["status"] == "quote_matched":
            result.append({"kind": kind, "field": field, "entity": "" if kind == "paper" else name.strip(),
                           "text": text.strip(), "chunk_id": chunk.chunk_id, "evidence": evidence})
    return result


def verify_field_evidence(document: ParsedDocument, payload: Any, *, chunk=None) -> List[Dict[str, Any]]:
    """Validate claimed support spans without asserting semantic entailment."""
    records = []
    if not isinstance(payload, list):
        return records
    ranges = _chunk_ranges(chunk) if chunk else None
    for item in payload[:80]:
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or "").strip()
        quote = str(item.get("quote") or "").strip()
        if not ALLOWED_FIELDS.fullmatch(field):
            continue
        span = locate_quote(document, quote, ranges=ranges)
        if chunk and span["status"] == "quote_matched":
            span["chunk_id"] = chunk.chunk_id
        records.append({"field": field, **span})
    return records


def evidence_for_field(records: List[Dict[str, Any]], field: str) -> List[Dict[str, Any]]:
    return [row for row in records if row.get("field") == field]
