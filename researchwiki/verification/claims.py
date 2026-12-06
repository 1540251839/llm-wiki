from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .grounding import QuoteGrounder
from .text import normalized_offsets as _normalized, quantities, numbers_covered
from ..config import Config
from ..models import ParsedDocument, StructuredPaper, claim_relation_key
from ..parsing.registry import document_parser_identity, assert_paper_parser, parse_for_paper


SCHEMA_VERSION = 1
VERIFIER_VERSION = "source-claims-v3"
STATUSES = {"supported", "contradicted", "insufficient", "pending_review"}


def content_digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def is_current_support(claim: Dict[str, Any]) -> bool:
    """Eligibility for publication; callers must independently validate the source span."""
    verification = claim.get("verification")
    if not isinstance(verification, dict) or verification.get("status") != "supported":
        return False
    if verification.get("method") == "human_review":
        evidence = claim.get("evidence")
        if not isinstance(evidence, dict):
            return False
        identity = {key: evidence.get(key) for key in ("source_id", "quote", "page_number", "char_start", "char_end")}
        return (bool(evidence.get("quote")) and verification.get("statement_hash") == content_digest(claim.get("statement"))
                and verification.get("evidence_hash") == content_digest(identity))
    return (verification.get("method") == "deterministic_extractive"
            and verification.get("verifier_version") == VERIFIER_VERSION
            and verification.get("context_integrity") == "complete"
            and verification.get("numeric_consistent") is not False)


def locate_quote(document: ParsedDocument, quote: str) -> Optional[Dict[str, Any]]:
    """Public string-only lookup never resolves ambiguous occurrences by order."""
    return QuoteGrounder(document).locate(quote)[0]


def _has_proposition(statement: str, paper_title: str = "") -> bool:
    """Conservatively distinguish a statement from a located keyword/heading.

    This is a syntax gate, not a semantic support judge. Unrecognized sentence
    forms go to review rather than being approved merely because a string occurs
    in the source. A short explicit quantitative relation can still be a fact.
    """
    text = _normalized(statement)[0].strip()
    if not text or text.rstrip(".。:：") == _normalized(paper_title)[0].strip().rstrip(".。:："):
        return False
    if text.endswith(("?", "？")):
        return False
    # A finite English predicate needs both a subject before it and an object/
    # complement after it. Infinitive/gerund phrases such as Training robustness
    # and Learning against noisy labels deliberately do not meet this rule.
    predicates = (
        r"(?:is|are|was|were|has|have|had|can|could|may|might|will|would|must|should|"
        r"reports?|shows?|demonstrates?|finds?|found|reaches?|achieves?|achieved|"
        r"improves?|improved|outperforms?|outperformed|reduces?|reduced|"
        r"increases?|increased|decreases?|decreased|uses?|used|studies|study|"
        r"evaluates?|evaluated|introduces?|introduced|proposes?|proposed|"
        r"supports?|supported|preserves?|preserved|contains?|contained|consists? of|consisted of|"
        r"builds on|includes|incorporates|integrates|unifies|extends|"
        r"requires?|required|makes?|made|limits?|limited|yields?|yielded|"
        r"performs?|performed|compares?|compared|learns?|learned|links?|linked|"
        r"combines?|combined|connects?|connected|tests?|tested|addresses?|addressed)"
    )
    for match in re.finditer(r"(?<![\w])" + predicates + r"(?=\s|\d)", text, re.I):
        subject, complement = text[:match.start()].strip(), text[match.end():].strip(" .。;；")
        if re.search(r"[a-z\u4e00-\u9fff]", subject, re.I) and re.search(r"[a-z0-9\u4e00-\u9fff]", complement, re.I):
            return True
    # Avoid noun-like Chinese role labels (自动评估/文本生成/重排序/知识库).
    # Verbs require an explicit subject and a nonempty complement; generic
    # nominalizable words such as 训练、评估、生成 are not predicates here.
    chinese = r"(?:是|为|采用|使用|达到|达到了|提升|提高|降低|减少|表明|报告|获得|包含|支持|依赖|提出|解决|优于|构建了|验证了|基于|含有|包括|结合了|组合了|融合了|集成了)"
    for match in re.finditer(chinese, text):
        subject, complement = text[:match.start()].strip(), text[match.end():].strip(" .。;；")
        if len(re.sub(r"[^\w\u4e00-\u9fff]", "", subject)) >= 2 and re.search(r"[a-z0-9\u4e00-\u9fff]", complement, re.I):
            return True
    # Metric/value statements are useful even without an English copula.
    return bool(re.match(r"^[a-z\u4e00-\u9fff][^\n=<>:：]{1,80}\s*(?:=|:|：|≥|≤|>|<)\s*[+-]?\d", text, re.I))


def legacy_claim_candidates(paper: StructuredPaper) -> List[Dict[str, Any]]:
    records = []
    def evidence(field: str) -> Dict[str, Any]:
        row = next((row for row in paper.field_evidence if row.get("field") == field and row.get("quote")), None)
        # A matched quotation is only a requested source span, never approval.
        return {"quote": row["quote"]} if row else {}
    for field, kind in (("findings", "finding"), ("contributions", "contribution"), ("limitations", "limitation")):
        records.extend({"statement": text, "claim_type": kind, "origin": "legacy_field",
                        "field": field + "." + str(index), "evidence": evidence(field + "." + str(index))}
                       for index, text in enumerate(getattr(paper, field)) if str(text).strip())
    for field, kind in (("abstract", "abstract"), ("abstract_zh", "abstract"), ("research_problem", "research_problem"),
                        ("methodology", "methodology"), ("experiment_info", "experiment_result")):
        text = getattr(paper, field)
        if text:
            records.append({"statement": str(text), "claim_type": kind, "origin": "legacy_field",
                            "field": field, "evidence": evidence(field)})
    for entity_type, entities in (("method", paper.methods), ("dataset", paper.datasets)):
        for entity in entities:
            for text in dict.fromkeys(value for value in (entity.description, entity.role, entity.principle, entity.statistics) if value):
                records.append({"statement": str(text), "claim_type": entity_type + "_usage", "origin": "legacy_entity",
                                "field": entity_type + "s:" + entity.name, "evidence": evidence(entity_type + "s:" + entity.name),
                                "entities": [{"type": entity_type, "name": entity.name}]})
    return records


_legacy_claims = legacy_claim_candidates


def _associations(paper: StructuredPaper, candidate: Dict[str, Any], quote: str = "") -> List[Dict[str, str]]:
    from ..wiki.entities import canonical_entity
    statement = _normalized(str(candidate.get("statement") or ""))[0]
    context = statement + " " + _normalized(quote)[0]
    def mentioned(kind: str, name: str) -> bool:
        entity = canonical_entity(kind, name)
        for value in [name, entity["name"], *entity.get("aliases", [])]:
            term = _normalized(value)[0]
            if term and (re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", context)
                         if re.search(r"[a-z]", term) else term in context):
                return True
        return False
    result = [{"type": "paper", "name": paper.title}]
    for value in candidate.get("entities") or []:
        if isinstance(value, str):
            value = {"type": "topic", "name": value}
        if (isinstance(value, dict) and value.get("name") and value.get("type") in {"method", "dataset", "topic"}
                and mentioned(value["type"], value["name"])):
            result.append({"type": str(value["type"]), "name": str(value["name"]).strip()})
    # Legacy links are conservative: a global finding belongs to an entity only
    # when that entity is actually named in the statement. Never copy all findings.
    for kind, names in (("method", [entity.name for entity in paper.methods]),
                        ("dataset", [entity.name for entity in paper.datasets]), ("topic", paper.topics)):
        for name in names:
            term = _normalized(name)[0]
            matched = bool(term and (re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", statement)
                                     if re.search(r"[a-z]", term) else term in statement))
            if matched:
                result.append({"type": kind, "name": name})
    return list({(item["type"], item["name"].casefold()): item for item in result}.values())


def factual_extraction_payload(paper: StructuredPaper) -> Dict[str, Any]:
    """Preserve historical review identity when only reading annotations change."""
    serial = paper.to_dict()
    serial.pop("source_path", None)
    serial.pop("knowledge_details", None)
    for mention in serial["methods"]:
        mention.pop("method_categories", None)
    # Timings/cache counters describe execution, not a new factual extraction.
    # A checkpoint resume must not revoke unchanged human decisions solely
    # because this attempt was faster or reused more completed blocks.
    metadata = dict(serial.get("extraction_meta") or {})
    for key in ("elapsed_ms", "completed_chunk_count", "cached_chunk_count", "document_entity_resolution", "chunk_entity_roles"):
        metadata.pop(key, None)
    if isinstance(metadata.get("last_supplement"), dict) and "chunk_entity_roles" in metadata["last_supplement"]:
        metadata["last_supplement"] = {key: value for key, value in metadata["last_supplement"].items()
                                       if key != "chunk_entity_roles"}
    serial["extraction_meta"] = metadata
    return serial


def verify_paper(paper: StructuredPaper, document: ParsedDocument, source_id: str,
                 existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    assert_paper_parser(document, paper)
    serial = factual_extraction_payload(paper)
    metadata = serial["extraction_meta"]
    extraction_digest = content_digest(serial)
    same_extraction = bool(existing and existing.get("source_id") == source_id
                           and existing.get("extraction_digest") == extraction_digest)
    generation_revision = paper.extraction_meta.get("generation_revision")
    supplement_compatible = bool(existing and paper.extraction_meta.get("last_supplement")
        and existing.get("source_id") == source_id
        and existing.get("generation_revision") == generation_revision)
    if existing and existing.get("source_id") != source_id:
        existing = None
    old = {item["claim_id"]: item for item in (existing or {}).get("claims", []) if isinstance(item, dict) and item.get("claim_id")}
    # Old IDs used less precise normalization. Match a changed ID by the
    # original wording and type, never by an old ID shared by opposite signs.
    old_by_wording = {}
    for record in old.values():
        raw_hash = ((record.get("correction") or {}).get("original_statement_hash")
                    or (record.get("verification") or {}).get("statement_hash"))
        old_by_wording.setdefault((record.get("claim_type"), raw_hash,
                                   claim_relation_key(record.get("attributes"))), []).append(record)
    candidates = [] if paper.extraction_mode == "basic" else list(getattr(paper, "claims", []) or []) + legacy_claim_candidates(paper)
    grounder = QuoteGrounder(document)
    chunks = [*metadata.get("chunks", []), *metadata.get("supplement_claim_chunks", []),
              *(metadata.get("last_supplement") or {}).get("chunks", [])]
    segments = {c["chunk_id"]: c.get("segments", []) for c in chunks if isinstance(c, dict) and c.get("chunk_id")}
    claims = {}
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        statement = str(candidate.get("statement") or "").strip()
        if not statement:
            continue
        kind = str(candidate.get("claim_type") or "finding")
        normalized = _normalized(statement)[0]
        numbers = quantities(statement)
        identity = [source_id, kind, normalized]
        relation_key = claim_relation_key(candidate.get("attributes"))
        if relation_key:
            identity.append(relation_key)
        if quantities(normalized) != numbers:
            # Case folding erases physically distinct SI units, e.g. mM / mm.
            identity.append([(bound, str(value), unit) for bound, value, unit in numbers])
        claim_id = "claim:" + content_digest(identity)[:24]
        if claim_id in claims:
            continue
        # A correction is bound to the original extraction version, not merely
        # its display id. Re-extraction cannot inherit a stale human approval.
        raw_hash = content_digest(statement)
        matching = old_by_wording.get((kind, raw_hash, relation_key), [])
        previous_record = old.get(claim_id, {})
        if len(matching) == 1:
            previous_record = matching[0]
        correction = previous_record.get("correction") or {}
        same_attributes = content_digest(previous_record.get("attributes") or {}) == content_digest(candidate.get("attributes") or {})
        if (same_extraction or (supplement_compatible and same_attributes)) and correction.get("original_statement_hash") == content_digest(statement):
            statement = str(correction.get("statement") or statement).strip()
            candidate = {**candidate, "statement": statement, "evidence": {"quote": correction.get("quote", "")}}
        else:
            correction = {}
        supplied = candidate.get("evidence") or {}
        if isinstance(supplied, list):
            supplied = supplied[0] if supplied else {}
        if not isinstance(supplied, dict):
            supplied = {}
        requested_quote = str(supplied.get("quote") or candidate.get("quote") or "")
        prior_verification = previous_record.get("verification") or {}
        prior_evidence = previous_record.get("evidence") or {}
        anchor = None
        if (prior_verification.get("method") == "human_review" and prior_evidence.get("source_id") == source_id
                and all(prior_evidence.get(k) == grounder.parser.get(k) for k in ("parser_id", "parser_version"))):
            anchor = tuple(prior_evidence.get(k) for k in ("page_number", "char_start", "char_end"))
        chunk_id = (candidate.get("extraction") or {}).get("chunk_id")
        located, location_result = grounder.locate(requested_quote or statement, segments.get(chunk_id), anchor)
        # LLM-supplied page/character offsets are deliberately discarded.
        evidence = {"source_id": source_id, **document_parser_identity(document), **(located or {
            "quote": requested_quote, "evidence_text": requested_quote,
            "page_number": None, "page": None, "char_start": None, "char_end": None,
            "locator": "", "paragraph": None, "located": False, "match": "not_found"})}
        context, window = grounder.assess(statement, evidence) if located else ("unavailable", {})
        extractive = context == "complete"
        proposition = _has_proposition(statement, paper.title)
        numeric_ok = bool(located) and numbers_covered(statement, evidence["quote"]) and context != "numeric_mismatch"
        status = ("supported" if extractive and numeric_ok and proposition else
                  "pending_review" if located or location_result == "ambiguous" else "insufficient")
        if status == "supported":
            reason = "陈述与原文语境一致，数值约束已复核。"
        elif location_result == "ambiguous":
            reason = "原文有多处相同引文，尚不能唯一确定出处。"
        elif not located:
            reason = "无法在原文定位完整引文；禁止作为已验证事实编译。"
        elif not proposition:
            reason = "仅关键词、裸词组或标题命中，缺少完整事实陈述。"
        elif numbers and not numeric_ok:
            reason = "引文中的数值、符号、单位或比较约束与陈述不符。"
        elif context == "paraphrase":
            reason = "已定位引文，转述的语义支持需要审核。"
        else:
            reason = "该陈述未保留原文完整语境，需复核限定、否定或归属。"
        evidence_hash = content_digest({key: evidence.get(key) for key in ("source_id", "quote", "page_number", "char_start", "char_end")})
        statement_hash = content_digest(statement)
        verification = {"status": status, "method": "deterministic_extractive" if status == "supported" else "requires_review",
                        "reason": reason, "quote_located": bool(located), "numeric_consistent": numeric_ok if numbers else None,
                        "source_grounding": location_result, "context_integrity": context,
                        "context_window": window, "semantic_support": "extractive" if status == "supported" else "unreviewed",
                        "proposition": proposition, "proposition_gate": "conservative_syntax_v1",
                        "statement_hash": statement_hash, "evidence_hash": evidence_hash, "verifier_version": VERIFIER_VERSION}
        previous = prior_verification
        old_evidence = previous_record.get("evidence") or {}
        old_parser = (str(old_evidence.get("parser_id") or ""), str(old_evidence.get("parser_version") or ""))
        new_parser = (str(evidence.get("parser_id") or ""), str(evidence.get("parser_version") or ""))
        # Historical approvals lacking parser fields are compatible only with
        # the unchanged builtin contracts, never an arbitrary plugin engine.
        legacy_builtin = new_parser in {("pymupdf", "pymupdf-text-blocks-1"),
                                        ("text", "text-paragraphs-1"), ("office-xml", "text-paragraphs-1")}
        same_parser = old_parser == new_parser or (not old_parser[0] and legacy_builtin and
                      (not old_parser[1] or old_parser[1] == new_parser[1]))
        associations = _associations(paper, candidate, evidence["quote"] if located else "")
        stable_claim = bool(supplement_compatible and same_attributes
                            and previous_record.get("subject") == str(candidate.get("subject") or paper.title)
                            and content_digest(previous_record.get("entities") or []) == content_digest(associations))
        if ((same_extraction or stable_claim) and same_parser and previous.get("method") == "human_review" and previous.get("statement_hash") == statement_hash
                and previous.get("evidence_hash") == evidence_hash and previous.get("status") in STATUSES
                and (previous.get("status") != "supported" or bool(located))):
            verification = copy.deepcopy(previous)
        claims[claim_id] = {"claim_id": claim_id, "source_id": source_id, "subject": str(candidate.get("subject") or paper.title),
                            "claim_type": kind, "statement": statement, "attributes": candidate.get("attributes") or {},
                            "entities": associations,
                            "association_verification": "explicit_source_mention", "evidence": evidence, "verification": verification,
                            "origin": str(candidate.get("origin") or "model_extraction")}
        previous_id = previous_record.get("claim_id")
        if previous_id and previous_id != claim_id:
            claims[claim_id]["previous_claim_id"] = previous_id
        elif previous_record.get("previous_claim_id"):
            claims[claim_id]["previous_claim_id"] = previous_record["previous_claim_id"]
        if correction:
            claims[claim_id]["correction"] = copy.deepcopy(correction)
    return {"schema_version": SCHEMA_VERSION, "verifier_version": VERIFIER_VERSION,
            "source_id": source_id, "source_hash": source_id, "extraction_digest": extraction_digest,
            "generation_revision": generation_revision,
            "claims": list(claims.values()), "summary": dict(Counter(item["verification"]["status"] for item in claims.values())),
            "audit": copy.deepcopy((existing or {}).get("audit", []))}


class ClaimsService:
    def __init__(self, config: Config):
        self.config = config

    def path(self, source_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{64}", source_id):
            raise ValueError("Invalid source hash")
        return self.config.root / "data" / "claims" / (source_id + ".json")

    def load(self, source_id: str) -> Dict[str, Any]:
        path = self.path(source_id)
        if not path.is_file():
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("source_id") != source_id:
            raise ValueError("Invalid claim bundle")
        if not isinstance(value.get("claims"), list) or any(not isinstance(item, dict) for item in value["claims"]):
            raise ValueError("Invalid claims array")
        return value

    @staticmethod
    def write(path: Path, value: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".claims-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2)
                stream.write("\n"); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def prepare(self, source_id: str, paper: StructuredPaper, document: ParsedDocument, persist: bool = True) -> Dict[str, Any]:
        bundle = verify_paper(paper, document, source_id, existing=self.load(source_id))
        if persist:
            self.write(self.path(source_id), bundle)
        return bundle

    def review(self, source_id: str, claim_id: str, status: str, reason: str,
               statement: Optional[str] = None, quote: Optional[str] = None) -> Dict[str, Any]:
        if status not in STATUSES or not reason.strip():
            raise ValueError("审核必须提供有效状态和理由。")
        from ..index.database import Database
        database = Database(self.config.db_path)
        try:
            paper_record = database.get_paper(source_id)
        finally:
            database.close()
        if not paper_record or paper_record.get("status") == "DELETED":
            raise FileNotFoundError("Source not found")
        raw = Path(str(paper_record.get("raw_path") or ""))
        if hashlib.sha256(raw.read_bytes()).hexdigest() != source_id:
            raise ValueError("原始文件哈希不符，不能确认事实。")
        paper = StructuredPaper.from_dict(json.loads((self.config.root / "data" / "extractions" / (source_id + ".json")).read_text(encoding="utf-8")))
        document = parse_for_paper(raw, paper)
        bundle = self.prepare(source_id, paper, document, persist=False)
        claim = next((item for item in bundle["claims"] if item["claim_id"] == claim_id), None)
        if claim is None:
            raise FileNotFoundError("Claim not found")
        before_claim = copy.deepcopy(claim)
        prior = copy.deepcopy(claim.get("verification"))
        # Corrections are applied to structured extraction, then independently
        # rebound to the source. Neither existing evidence offsets nor overrides
        # can grant support for a quote that does not exist.
        if statement is not None or quote is not None:
            if statement is not None and not statement.strip():
                raise ValueError("事实陈述不能为空。")
            fixed = {**claim, "statement": statement if statement is not None else claim["statement"],
                     "evidence": {"quote": quote if quote is not None else claim["evidence"]["quote"]}}
            corrected = verify_paper(StructuredPaper.from_dict({**paper.to_dict(), "claims": [fixed],
                "findings": [], "contributions": [], "limitations": [], "abstract": None,
                "methodology": "", "research_problem": "", "methods": [], "datasets": []}), document, source_id)["claims"][0]
            # Keep identity stable for this reviewed fact; remember the correction
            # in its extraction input for future deterministic recompilation.
            corrected["claim_id"] = claim_id
            claim.update(corrected)
        if status == "supported" and not claim["evidence"].get("located"):
            raise ValueError("证据不在原文中，无法确认 supported。")
        verification = claim["verification"]
        verification.update(status=status, method="human_review", reason=reason.strip(), semantic_support="human_review",
                            reviewed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            reviewer="local_user")
        bundle.setdefault("audit", []).append({"claim_id": claim_id, "before": prior, "after": copy.deepcopy(verification),
                                              "before_claim": before_claim, "after_claim": copy.deepcopy(claim)})
        bundle["summary"] = dict(Counter(item["verification"]["status"] for item in bundle["claims"]))
        # No corrected factual prose is written into immutable raw files.
        if statement is not None or quote is not None:
            claim["correction"] = {"statement": claim["statement"], "quote": claim["evidence"]["quote"],
                                   "original_statement_hash": content_digest(next(item["statement"] for item in verify_paper(paper, document, source_id)["claims"] if item["claim_id"] == claim_id))}
        self.write(self.path(source_id), bundle)
        return claim
