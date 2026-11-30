"""Short factual answers. A supported core answer survives an unsupported explanation."""
import json
import re


_YES_NO = re.compile(r"^(?:yes|no|unanswerable)$", re.I)


def _object(text):
    raw = str(text or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("Concise response did not contain a JSON object")
    value = json.loads(raw[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("Concise response was not an object")
    return value


def _evidence_text(sources, evidence_ids):
    pieces = []
    by_number = {int(source.get("citation_index") or 0): source for source in sources}
    for number in evidence_ids:
        source = by_number.get(int(number))
        if source is None:
            return None
        pieces.append(str(source.get("wiki_excerpt") or ""))
        for span in source.get("provenance") or []:
            pieces.append(str(span.get("quote") or span.get("evidence_text") or ""))
    return "\n".join(pieces)


def _contains(evidence, answer):
    folded = re.sub(r"\s+", " ", evidence.casefold())
    parts = [part.strip() for part in re.split(r",|;|\band\b|、|和", answer) if part.strip()]
    return all(re.sub(r"\s+", " ", part.casefold()) in folded for part in parts)


def verify_concise(payload, sources):
    """Keep a grounded short answer and drop only the explanation when that is unsupported."""
    answer = re.sub(r"\s+", " ", str(payload.get("answer") or "")).strip().rstrip(".")
    if _YES_NO.match(answer):
        answer = "Unanswerable" if answer.casefold() == "unanswerable" else answer.capitalize()
    explanation = re.sub(r"\s+", " ", str(payload.get("explanation") or "")).strip()
    status = str(payload.get("status") or "").strip().lower()
    try:
        evidence_ids = [int(number) for number in payload.get("evidence_ids") or []]
    except (TypeError, ValueError):
        evidence_ids = []
    valid_ids = {int(source.get("citation_index") or 0) for source in sources}
    if status == "unanswerable" or answer.casefold() == "unanswerable":
        return {"answer": "Unanswerable", "explanation": "", "evidence_ids": [], "status": "unanswerable",
                "concise_status": "unanswerable", "core_supported": False, "explanation_supported": False}
    evidence = _evidence_text(sources, evidence_ids)
    if evidence is None or not evidence_ids or any(number not in valid_ids for number in evidence_ids):
        return {"answer": "Unanswerable", "explanation": "", "evidence_ids": [], "status": "unanswerable",
                "concise_status": "rejected_core", "reason": "missing_evidence", "unverified_answer": answer,
                "core_supported": False, "explanation_supported": False}
    core_ok = bool(_YES_NO.match(answer)) or _contains(evidence, answer)
    if not core_ok:
        return {"answer": "Unanswerable", "explanation": "", "evidence_ids": [], "status": "unanswerable",
                "concise_status": "rejected_core", "reason": "core_not_in_evidence", "unverified_answer": answer,
                "core_supported": False, "explanation_supported": False}
    explanation_ok = not explanation or _contains(evidence, explanation)
    return {"answer": answer, "explanation": explanation if explanation_ok else "",
            "evidence_ids": evidence_ids, "status": "answered", "core_supported": True,
            "explanation_supported": explanation_ok,
            "concise_status": "answered" if explanation_ok else "explanation_removed",
            "reason": None if explanation_ok else "explanation_not_in_evidence"}


def try_concise(question, included, sources, llm, config, stats):
    """Return a result dict, or None when the model response cannot be parsed."""
    language = "Answer in English." if not str(config.get("wiki_language") or "").lower().startswith("zh") else "用简体中文回答。"
    system = (
        "Answer one research question from the numbered evidence only. Return one JSON object with keys "
        "answer, explanation, evidence_ids, and status. answer is the short factual result: Yes or No, a number "
        "with its unit, an exact dataset or metric name, or a short list copied from the evidence. "
        "explanation is one optional sentence. status is answered or unanswerable. "
        "If the evidence does not contain the fact, set status to unanswerable and answer to Unanswerable. "
        + language
    )
    user = "Question:\n" + question + "\n\nEvidence:\n" + "\n".join(
        "[" + str(source.get("citation_index")) + "] " + str(source.get("wiki_excerpt") or "")[:1500]
        for source in sources)
    try:
        raw = llm.generate(system, user, temperature=0, json_mode=True, max_output_tokens=512)
        payload = _object(raw)
    except (ValueError, TypeError, AttributeError, RuntimeError, OSError, json.JSONDecodeError):
        return None
    checked = verify_concise(payload, sources)
    cited = set(checked["evidence_ids"])
    kept = [source for source in sources if int(source.get("citation_index") or 0) in cited]
    text = checked["answer"]
    if checked["explanation"]:
        text += "\n\n" + checked["explanation"]
    if cited:
        text += " " + " ".join("[" + str(number) + "]" for number in checked["evidence_ids"])
    return {"answer": text, "mode": "concise_answer" if checked["status"] == "answered" else "no_evidence",
            "reason": checked.get("reason"), "sources": kept or sources, "claims": [], "checks": [],
            "context": stats, "concise": checked, "fallback_reason": None,
            "included_evidence": len(included)}
