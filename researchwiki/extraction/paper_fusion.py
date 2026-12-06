"""Paper-scoped reading projections and source-derived candidates for a targeted reread."""
from __future__ import annotations

from collections import defaultdict
import re
import unicodedata

from ..models import Page
from ..parsing.registry import assert_paper_parser, document_parser_identity
from ..verification.text import sentence_boundaries
from .checkpoints import digest
from .document_knowledge import resolve_paper_entity, validated_document_aliases
from .evidence import DETAIL_FIELDS, clean_reading_text

# These lexical substitutions preserve the order, arguments, qualifiers, negation,
# and numbers in the assertion. More distant paraphrases stay separate for review.
_PARAPHRASE = re.compile(r"利用|使用|运用|采用|使得|能够|\buses?\b|\butili[sz]es?\b", re.I)
_FORMS = {"利用": "采用", "使用": "采用", "运用": "采用", "采用": "采用", "使得": "使", "能够": "能"}
_PROCESS = re.compile(
    r"\b(?:we (?:first |then |finally )?(?:apply|compute|construct|combine|encode|aggregate|"
    r"concatenate|feed|pass|learn|project|train|optimi[sz]e|classify|perform|extract|use|employ|"
    r"implement|represent|assign|generate|annotate|sample|estimate)|"
    r"(?:representations?|features?|embeddings?|outputs?|vectors?) (?:are|is) (?:fed|passed|"
    r"combined|computed|aggregated|concatenated|projected|pooled)|(?:first|next|then|finally),? we|"
    r"(?:architecture|model|network|algorithm) consists of|(?:first|next|then|finally) (?:apply|compute|combine|pass|use))\b"
    r"|首先|接下来|最后|我们(?:采用|计算|构建|拼接|融合|训练|提取)|(?:模型|架构)由.{1,60}组成", re.I)
_DATA_HEADING = re.compile(
    r"(?:(?:data(?:set)?|corpus|benchmark|test(?: cases?)?) (?:collection|construction|generation|formation|"
    r"annotation|labels|creation|curation|sampling|validation)(?: (?:and|&) (?:annotation|statistics|validation))?|"
    r"(?:generating|constructing|validating|annotating|sampling|collecting|creating) "
    r"(?:test (?:cases?|sets?)|(?:the |our )?(?:data(?:sets?)?|corpus|benchmarks?|examples?|samples?))|"
    r"annotations?(?: (?:process|procedure|protocol|workflow|guidelines|setup))?|"
    r"数据(?:集)?(?:收集|构建|标注|生成|采样)(?:与标注)?|标注(?:流程|过程|方法|协议)?)", re.I)
_DATA_ACTION = re.compile(
    r"\b(?:we|annotators?|authors?|participants?|reviewers?|coders?)\s+"
    r"(?:(?:then|also|further|first|next|subsequently|manually|independently|automatically|randomly|"
    r"were|are|have|had|each|all|were asked to|were instructed to)\s+){0,4}"
    r"(?:creat|generat|collect|sampl|select|annotat|label|rank|classif|assign|revis|replac|writ|wrote|"
    r"review|validat|verif|filter|remov|discard|retain|construct|combin|group|resolv|reconcil|"
    r"recruit|adapt|extend|ask|instruct|given|guid|direct|adjudicat)\w*\b|"
    r"\b(?:texts?|data(?:sets?)?|test cases?|samples?|items?|examples?|sentences?|labels?|annotations?|"
    r"disagreements?|reviews?|posts?|tweets?|templates?)\b.{0,95}?\b(?:are|were|was|is)\s+(?:(?:manually|"
    r"independently|automatically|randomly|then|also|subsequently|first|jointly)\s+){0,3}"
    r"(?:generated|collected|sampled|constructed|created|extended|filtered|annotated|labeled|labelled|"
    r"validated|adjudicated|resolved|assigned|removed|drawn|written|instantiated|replaced|selected)|"
    r"(?:我们|标注员|研究者|数据|样本|标签|测试用例).{0,45}(?:生成|采样|收集|标注|标记|筛选|过滤|复核|改写|替换|解决分歧)", re.I)
_DATA_OBJECT = re.compile(r"\b(?:data(?:sets?)?|corpus|labels?|annotators?|samples?|examples?|entries|test cases?)\b|样本|数据|标签|标注", re.I)
_DATA_TRANSFORM = re.compile(r"\b(?:manipulat|modif|transform|replac|relabel|rewrit|label|annotat|generat|filter|sampl|discard|curat|assign|augment|creat|chang)\w*\b|标注|筛选|生成|采样|改写|更改", re.I)
_DATA_OWNER = re.compile(r"\b(?:we|our|this (?:study|dataset)|(?:creat|label|annotat)ed.{0,35} by annotators?)\b|本研究|本文|我们", re.I)
_CAPTION = re.compile(r"^(?:figure|fig\.|图)\s*\d+[.：:\s-]*", re.I)
_HEADING_NUMBER = re.compile(r"^(?:#{1,6}\s+|\d{1,2}(?:\.\d{1,2})*[.)]?\s+)")
_PREDICATE = re.compile(
    r"\b(?:we|our|is|are|consists?|combines?|applies|calculates?|encodes?|learns?|"
    r"assigns?|extracts?|generates?|aims?|can|estimates?|enables?)\b|进行|用于|构成|通过|计算|提取", re.I)
_GAP_FOCUS = re.compile(r"gap:[a-f0-9]{24}\Z")


def valid_focus(value):
    return value in {"method", "experiment", "overview"} or bool(_GAP_FOCUS.fullmatch(value))


def chunk_roles(papers, chunks):
    roles = []
    for paper, chunk in zip(papers, chunks):
        for kind, mentions in (("method", paper.methods), ("dataset", paper.datasets)):
            for mention in mentions:
                for role in dict.fromkeys([mention.role, mention.usage_status if kind == "dataset" else ""]):
                    if clean_reading_text(role) and role != "mentioned":
                        row = {"kind": kind, "entity": mention.name, "role": role.strip(), "chunk_id": chunk.chunk_id}
                        if row not in roles:
                            roles.append(row)
    return roles


def _anchor(raw, pages, parser, source_id):
    if not isinstance(raw, dict) or any(raw.get(k) != v for k, v in parser.items()):
        return None
    page = raw.get("page") or raw.get("page_number")
    a, b, quote = (raw.get(k) for k in ("char_start", "char_end", "quote"))
    if (type(page) is not int or page not in pages or type(a) is not int or type(b) is not int
            or not 0 <= a < b <= len(pages[page]) or not quote or pages[page][a:b] != quote):
        return None
    return {"source_id": source_id, "page": page, "char_start": a, "char_end": b, "quote": quote, **parser}


def reading_key(text):
    text = unicodedata.normalize("NFC", text).strip().rstrip(".。")
    return " ".join(_PARAPHRASE.sub(lambda m: _FORMS.get(m[0], "use"), text).split())


def _entities(paper, doc, registry, pages, parser):
    from ..wiki.entities import EntityRegistry

    registry = registry or EntityRegistry()
    aliases = validated_document_aliases(paper, doc)
    entries, grouped = {}, {}

    def entity(kind, name):
        if kind == "paper":
            key, display = paper.source_hash, paper.title
        else:
            resolved = resolve_paper_entity(registry, aliases, kind, name)
            key, display = resolved["canonical_id"], resolved["name"]
        return entries.setdefault((kind, key), {"kind": kind, "entity": display, "roles": [], "points": []})

    for role in paper.extraction_meta.get("chunk_entity_roles", []):
        if not isinstance(role, dict) or role.get("kind") not in {"method", "dataset"}:
            continue
        if all(isinstance(role.get(k), str) and role[k].strip() for k in ("entity", "role", "chunk_id")):
            item = entity(role["kind"], role["entity"])
            value = {"role": role["role"], "chunk_id": role["chunk_id"]}
            if value not in item["roles"]:
                item["roles"].append(value)
    # Historical caches have at most a single structured usage status per entity.
    # Expose what survives; absence of chunk identity must remain explicit.
    for kind, mentions in (("method", paper.methods), ("dataset", paper.datasets)):
        for mention in mentions:
            for role in [*mention.role.split("\n\n"), mention.usage_status if kind == "dataset" else ""]:
                if clean_reading_text(role) and role != "mentioned":
                    item = entity(kind, mention.name)
                    if not any(previous["role"] == role for previous in item["roles"]):
                        item["roles"].append({"role": role, "chunk_id": ""})
    for row in paper.knowledge_details:
        kind, field, name, text = (row.get(k) for k in ("kind", "field", "entity", "text"))
        if (field not in DETAIL_FIELDS.get(kind, {}) or not isinstance(text, str) or not text.strip()
                or kind != "paper" and (not isinstance(name, str) or not name.strip())):
            continue
        anchor = _anchor(row.get("evidence"), pages, parser, paper.source_hash)
        if not anchor:
            continue
        item = entity(kind, name)
        # Different quoted conditions must remain visible even for the same rendering.
        # Exact/known surface paraphrases can share a point only within one source scope.
        key = (kind, item["entity"], field, reading_key(text), reading_key(anchor["quote"]))
        point = grouped.get(key)
        if point is None:
            point = {"field": field, "text": text, "readings": [], "evidence": [], "status": "located"}
            grouped[key] = point
            item["points"].append(point)
        if text not in point["readings"]:
            point["readings"].append(text)
        if anchor not in point["evidence"]:
            point["evidence"].append(anchor)
    return list(entries.values())


def _candidate_ranges(page, low, high, role, heading):
    """Subheadings inside 'other' sections are not always emitted by the QA outline."""
    if re.search(r"related work|prior work|background|bibliography|references|相关工作|参考文献", heading, re.I):
        return
    data_heading = heading if _DATA_HEADING.fullmatch(heading) else ""
    method_heading = heading if role == "methods" else ""
    if method_heading[:1].islower() and not re.fullmatch(r"methods?|methodology|approach|framework|model", heading, re.I):
        method_heading = ""
    spans = []
    start, title, kind = low, data_heading or method_heading, "dataset" if data_heading else "method"
    cursor = low
    for raw_line in page.text[low:high].splitlines(keepends=True):
        line_start = cursor
        cursor += len(raw_line)
        line = raw_line.strip()
        name = _HEADING_NUMBER.sub("", line).strip()
        caption = _CAPTION.match(name)
        caption_title = re.split(r"[.:：。]", name[caption.end():], maxsplit=1)[0].strip() if caption else ""
        if caption and _DATA_HEADING.fullmatch(caption_title):
            if start < line_start and title:
                spans.append((start, line_start, kind, title))
            # Limit a caption to its paragraph, never relabel the rest of the methods page.
            end = re.search(r"\n\s*\n", page.text[line_start:high])
            cap_end = line_start + end.start() if end else min(high, cursor)
            sentence_start = line_start + raw_line.index(caption_title) + len(caption_title)
            while sentence_start < cap_end and page.text[sentence_start] in ".:：。 \t\r\n":
                sentence_start += 1
            if sentence_start < cap_end:
                spans.append((sentence_start, cap_end, "dataset", caption_title))
            start = cap_end
        elif _DATA_HEADING.fullmatch(name):
            if start < line_start and title:
                spans.append((start, line_start, kind, title))
            start, title, kind = cursor, name, "dataset"
        elif kind == "dataset" and title and line_start >= start and (
            re.fullmatch(r"\d{1,2}(?:\.\d{1,2})*", line)
            or _HEADING_NUMBER.match(line) and len(name) < 90 and not re.search(r"[。!?.,;]", name)
        ):
            if start < line_start:
                spans.append((start, line_start, kind, title))
            start, title = cursor, ""
    if start < high and title:
        spans.append((start, high, kind, title))
    yield from spans


def _dataset_ranges(document):
    """Carry an explicit numbered data heading through nested steps and across page tables."""
    from ..parsing.pdf import build_document_blocks

    by_page = defaultdict(list)
    pages = document.pages or [Page(1, document.text)]
    for block in document.blocks or build_document_blocks(pages):
        if block.block_type in {"formula", "table", "caption"}:
            continue
        lines = block.text.strip().splitlines()
        if not lines:
            continue
        first = lines[0].strip()
        if re.fullmatch(r"\d{1,2}(?:\.\d{1,2})*", first) and len(lines) >= 2:
            first += " " + lines[1].strip()
            heading_end = block.text.index(lines[1]) + len(lines[1])
        else:
            heading_end = block.text.index(lines[0]) + len(lines[0])
        prefix = _HEADING_NUMBER.match(first)
        name = first[prefix.end():].strip() if prefix else first
        if (not name or len(name) > 88 or name[0].isdigit() or not re.search(r"[a-zA-Z\u3400-\u9fff]", name)
                or re.search(r"[.:。,;!?]$", name)
                or re.fullmatch(r"total|all|accuracy|label|type|train|test", name, re.I)):
            continue
        data = bool(_DATA_HEADING.fullmatch(name))
        boundary = re.fullmatch(r"abstract|introduction|related work|background|experiments?|results?|discussion|"
                                r"conclusions?|references|bibliography|appendix|参考文献|结果|讨论", name, re.I)
        if not (data or boundary or prefix):
            continue
        token = prefix[0].strip() if prefix else ""
        depth = token.count("#") if token.startswith("#") else len(re.findall(r"\d+", token)) or 1
        by_page[block.page].append((block.char_start, block.char_start + heading_end, name, depth, data, bool(boundary)))
    active = ""
    level = 0
    excluded_level = None
    for page in pages:
        start = 0
        for a, b, name, depth, is_data, stop in sorted(by_page[page.number]):
            if active and a > start:
                yield page, start, a, "dataset", active
            if excluded_level is not None and depth <= excluded_level:
                excluded_level = None
            if re.fullmatch(r"related work|background|references|bibliography|参考文献", name, re.I):
                excluded_level = depth
            if is_data and excluded_level is None:
                active, level = name, depth
            elif depth <= level or stop or excluded_level is not None:
                active = ""
            start = b
        if active and start < len(page.text):
            yield page, start, len(page.text), "dataset", active


def mechanism_candidates(paper, document):
    """Read author-described procedures before consulting extraction or claim predictions."""
    from ..qa.paper_reading import sections

    parser = document_parser_identity(document)
    rows = {}
    tables = defaultdict(list)
    for block in document.blocks:
        if block.block_type == "table":
            tables[block.page].append((block.char_start, block.char_end))
    data_ranges = list(_dataset_ranges(document))
    candidates = list(data_ranges)
    for page, low, high, role, parent in sections(document.pages or [Page(1, document.text)], include_other=True):
        if role in {"intro", "overview"}:
            candidates.append((page, low, high, "dataset_overview", parent))
        candidates.extend((page, a, b, kind, heading) for a, b, kind, heading in
                          _candidate_ranges(page, low, high, role, parent))
    for page, left, right, kind, heading in candidates:
        text = page.text[left:right]
        bounds = sentence_boundaries(text)
        first_subsection = not re.fullmatch(r"(?:methods?|methodology|approach|framework|模型|方法|研究方法)", heading, re.I)
        for start, end in zip(bounds, bounds[1:]):
            excerpt = text[start:end]
            quote = re.sub(r"^[(（]\d+[)）]\s+(?=[A-Z])", "", excerpt.strip())
            if (not 24 <= len(quote) <= 650 or quote[0].islower()
                    or not quote.endswith((".", "!", "?", "。", "！", "？"))):
                continue
            a = left + start + excerpt.index(quote)
            b = a + len(quote)
            if any(lo < b and a < hi for lo, hi in tables[page.number]):
                continue
            if kind == "method" and any(p.number == page.number and lo <= a < b <= hi
                                        for p, lo, hi, _, _ in data_ranges):
                continue
            prose = re.sub(r"(?<=[a-z])-\s*\n\s*(?=[a-z])", "", unicodedata.normalize("NFKC", quote))
            prose = " ".join(prose.split())
            if re.search(r"^(?:As we know|In this section,? we (?:propose|present|describe))\b", prose, re.I):
                continue
            if kind.startswith("dataset"):
                # References after a complete clause may credit an approach. A cited
                # author as the subject cannot establish ownership by this paper.
                body = re.sub(r"\([^()]*\bet al\.[^()]*\)[.。]?\s*$", "", prose, flags=re.I)
                if re.search(r"\bet al\.|prior work|previous stud|future work|\b(?:could|might)\b|前人研究|未来", body, re.I):
                    continue
                if kind == "dataset_overview":
                    context = unicodedata.normalize("NFKC", page.text[max(left,a-420):a] + body)
                    if not (_DATA_OWNER.search(" ".join(context.split())) and _DATA_OBJECT.search(body)
                            and _DATA_TRANSFORM.search(body) and (_DATA_ACTION.search(body)
                            or re.search(r"\b(?:which|to|thereby|by)\b|从而|通过", body, re.I))):
                        continue
                elif not _DATA_ACTION.search(body):
                    continue
                explicit = True
            else:
                explicit = bool(_PROCESS.search(prose))
                if not explicit and (_CAPTION.match(prose) or not first_subsection or not _PREDICATE.search(prose)):
                    continue
            first_subsection = False
            evidence = {"source_id": paper.source_hash, "page": page.number, "char_start": a, "char_end": b,
                        "quote": quote, **parser}
            family = "method" if kind == "method" else "dataset"
            namespace = "mechanism-1" if family == "method" else "dataset-procedure-1"
            identifier = digest([namespace, evidence])[:24]
            rows[identifier] = {"id": identifier, "explicit": explicit, "kind": family, "section": heading,
                                "label": " ".join(quote.split()), "evidence": evidence}
    return sorted(rows.values(), key=lambda row: not row["explicit"])


def _covers(span, expected):
    """A located item must actually cover this source sentence, not just the same page."""
    return (span["page"] == expected["page"] and span["char_start"] <= expected["char_start"] + 2
            and span["char_end"] >= expected["char_end"] - 2
            and span["char_end"] - span["char_start"] <= 2 * len(expected["quote"]))


def _supports_target(entry, expected):
    # A supported claim citing a long paragraph can concern a different sentence.
    span, claim = entry
    if not _covers(span, expected):
        return False
    return (reading_key(claim.get("statement", "")) == reading_key(expected["quote"])
            or claim["verification"].get("method") == "human_review"
            and span["quote"].strip() == expected["quote"].strip())


def paper_knowledge(paper, document, bundle=None, registry=None):
    from ..verification.claims import content_digest, factual_extraction_payload, is_current_support

    assert_paper_parser(document, paper)
    pages = {p.number: p.text for p in document.pages or [Page(1, document.text)]}
    parser = document_parser_identity(document)
    result = {"source_id": paper.source_hash, "entities": [], "mechanisms": [], **parser}
    if paper.extraction_mode == "basic":
        return result
    result["entities"] = _entities(paper, document, registry, pages, parser)
    spans = {"method": [], "dataset": []}
    for entity in result["entities"]:
        for point in entity["points"]:
            if entity["kind"] in {"method", "paper"} and point["field"] in {"mechanism","workflow","principle","idea","application"}:
                spans["method"].extend(point["evidence"])
            if ((entity["kind"] == "dataset" and point["field"] in {"annotation","construction","origin","composition"})
                    or entity["kind"] == "paper" and point["field"] == "workflow"):
                spans["dataset"].extend(point["evidence"])
    approved = {"method": [], "dataset": []}
    claim_fields = {"method": "workflow", "method_usage":"workflow", "contribution":"innovation",
                    "research_problem":"problem", "finding":"result", "experiment_result":"result",
                    "limitation":"limitation", "dataset_usage":"application"}
    paper_group = next((r for r in result["entities"] if r["kind"] == "paper"), None)
    if (bundle and bundle.get("source_id") == paper.source_hash
            and bundle.get("extraction_digest") == content_digest(factual_extraction_payload(paper))):
        for claim in bundle.get("claims", []):
            field = claim_fields.get(claim.get("claim_type"))
            verification = claim.get("verification") or {}
            if not field or verification.get("status") not in {"supported", "pending_review"}:
                continue
            evidence = claim.get("evidence") or {}
            if evidence.get("source_id") != paper.source_hash:
                continue
            anchor = _anchor(evidence, pages, parser, paper.source_hash)
            if not anchor or not evidence.get("located"):
                continue
            supported = is_current_support(claim)
            owner = {"method":"method", "method_usage":"method", "contribution":"method",
                     "dataset_usage":"dataset"}.get(claim.get("claim_type"))
            if owner:
                spans[owner].append(anchor)
                if supported:
                    approved[owner].append((anchor, claim))
            # Historical caches may only contain Claims. Preserve their paper-specific
            # ownership instead of attributing a multi-entity statement to each named method.
            if paper_group is None:
                paper_group = {"kind":"paper", "entity":paper.title, "roles":[], "points":[]}
                result["entities"].append(paper_group)
            statement = claim["statement"]
            if any(point["text"] == statement and anchor in point["evidence"] for point in paper_group["points"]):
                continue
            paper_group["points"].append({"field":field, "text":statement, "readings":[statement], "evidence":[anchor],
                                         "claim_id":claim["claim_id"], "status":"supported" if supported else "located"})

    for item in mechanism_candidates(paper, document):
        expected = item["evidence"]
        state = ("supported" if any(_supports_target(entry, expected) for entry in approved[item["kind"]]) else
                 "located" if any(_covers(s, expected) for s in spans[item["kind"]]) else "missing")
        result["mechanisms"].append({**item, "state": state})
    return result
