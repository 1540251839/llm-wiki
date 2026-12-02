"""Compare user-selected properties using verbatim passages of each registered paper."""
import csv
import io
import json
import re
import unicodedata

from ..parsing.registry import document_parser_identity
from ..qa.excerpts import display_excerpt, raw_sentences
from ..qa.paper_reading import sections
from ..qa.query import ACADEMIC_TERMS
from ..qa.retrieval import verified_document
from .experiment_export import _csv_safe


# A field label or lexical cue proposes a passage; the cell always quotes the paper.
PROPERTIES = {
    "研究问题": ({"research_problem", "problem"}, r"we (?:study|investigate|address|concentrate on|focus on|aim)|this (?:paper|work|study) (?:addresses|investigates|studies|aims)|difficult to (?:identify|detect|assess)|研究问题|本文(?:研究|旨在)"),
    "模型架构": ({"idea", "methodology"}, r"(?:model|architecture|network) (?:consists of|comprises|is composed of|incorporates)|(?:we (?:propose|introduce|present|describe)|our approach uses) [^,;.]{0,85}\b(?:network|framework|model|architecture)\b(?: (?:for|which|that|with|to)|[.])|模型(?:架构|由)|本文提出"),
    "技术机制": ({"mechanism", "workflow"}, r"(?:we (?:employ|use|adopt|design|extract) .{0,90}?(?:features?|layers?|attention|encoding|representations?)|(?:our|the) (?:encoder|module|mechanism) (?:is|uses|can)|we (?:hand.craft|annotate|operationali[sz]e)|we introduce a method that)|我们(?:采用|利用)|该模块"),
    "训练目标": (set(), r"loss function|training objective|cross.entropy (?:loss|objective)|minimi[sz]e (?:the|our) loss|训练目标|损失函数"),
    "实验条件": ({"experiment_info"}, r"experimental setup|learning rate|batch size|train(?:ing)? (?:set|split)|train/dev/test|test split|we (?:train|evaluate) (?:on|using)|we split|学习率|训练集|实验设置"),
    "局限性": ({"limitation", "limitations"}, r"(?:our|this) (?:method|study|model|approach|work) (?:is limited|cannot|fails|relies)|(?:a|one|main) limitation|we (?:cannot|did not consider)|局限性|本文.{0,8}(?:未考虑|受限)"),
}
_PREFERRED_ROLE = {"模型架构": "methods", "技术机制": "methods", "训练目标": "methods",
                   "研究问题": "overview", "实验条件": "experiments", "局限性": "limitations"}
_OWN = re.compile(r"\b(we|our|this (?:paper|work|study))\b|本文|我们", re.I)
_OTHERS = re.compile(r"\bet al\.|prior (?:work|studies)|previous (?:work|methods)|已有研究|相关工作", re.I)


def _pattern(dimension):
    if dimension in PROPERTIES:
        return re.compile(PROPERTIES[dimension][1], re.I)
    # Also accept a user-supplied bilingual label, such as “优化器 (optimizer)”.
    names = [word.strip() for word in re.split(r"[()（）]", dimension) if any(c.isalnum() for c in word)]
    if not names:
        raise ValueError("比较维度需要包含可搜索的名称")
    for word in tuple(names):
        names.extend(ACADEMIC_TERMS.get(word, ()))
    terms = []
    for name in names:
        expr = re.escape(name)
        terms.append(r"(?<!\w)" + expr + r"(?!\w)" if name.isascii() else expr)
    return re.compile("|".join(terms), re.I)


def _indexed_fields(config, sid):
    try:
        data = json.loads((config.root / "data" / "extractions" / (sid + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or data.get("source_hash") != sid:
        return []
    rows = []
    fields = data.get("field_evidence")
    if isinstance(fields, list):
        rows.extend((row.get("field"), row) for row in fields if isinstance(row, dict))
    details = data.get("knowledge_details")
    if isinstance(details, list):
        rows.extend((row.get("field"), row.get("evidence")) for row in details
                    if isinstance(row, dict) and row.get("kind") == "paper")
    return [(field, ref) for field, ref in rows if isinstance(field, str) and isinstance(ref, dict) and ref.get("status") == "quote_matched"]


def _cells(config, db, sid, dimensions):
    missing = [None] * len(dimensions)
    state = db.conn.execute("SELECT source_hash,parser_id,parser_version FROM source_chunk_index_state WHERE source_id=?", (sid,)).fetchone()
    if not state or state["source_hash"] != sid:
        return missing
    opened = verified_document(config, db, sid, state["parser_id"], {})
    if not opened or opened[0].parser_version != state["parser_version"]:
        return missing
    doc = opened[0]
    identity = document_parser_identity(doc)
    pages = {page.number: page.text for page in doc.pages}
    patterns = [_pattern(d) for d in dimensions]
    best = [None] * len(dimensions)
    scores = [-1] * len(dimensions)

    def keep(i, score, number, start, end):
        if score > scores[i]:
            scores[i] = score
            best[i] = dict(source_id=sid, page_number=number, char_start=start, char_end=end,
                           evidence_text=pages[number][start:end], **identity)

    for field, ref in _indexed_fields(config, sid):
        number, start, end = (ref.get(k) for k in ("page", "char_start", "char_end"))
        if (type(number) is not int or number not in pages or type(start) is not int or type(end) is not int
                or not 0 <= start < end <= len(pages[number]) or pages[number][start:end] != ref.get("quote")
                or any(ref.get(k) != v for k, v in identity.items())):
            continue
        for i, dimension in enumerate(dimensions):
            if (dimension not in PROPERTIES or field in PROPERTIES[dimension][0]) and patterns[i].search(
                    unicodedata.normalize("NFKC", display_excerpt(ref["quote"]))):
                keep(i, 3, number, start, end)

    # One section pass serves every requested dimension. Bibliographies are
    # excluded by the existing reader; related work is not treated as the paper's method.
    for page, start, end, role, heading in sections(doc.pages, include_other=True):
        if re.search("related work|background|相关工作|研究背景", heading, re.I):
            continue
        for sentence in raw_sentences(page.text[start:end], heading):
            readable = unicodedata.normalize("NFKC", display_excerpt(sentence))
            if not 20 <= len(readable) <= 650 or (_OTHERS.search(readable) and not _OWN.search(readable)):
                continue
            for i, pattern in enumerate(patterns):
                limitation = (dimensions[i] == "局限性" and role == "limitations"
                              and re.search(r"only|cannot|does not|limited|局限|无法|仅", readable, re.I))
                if not limitation and not pattern.search(readable):
                    continue
                score = 1 + 3 * bool(_OWN.search(readable)) + 5 * (_PREFERRED_ROLE.get(dimensions[i]) == role)
                offset = page.text.find(sentence, start, end)
                if offset >= 0:
                    keep(i, score, page.number, offset, offset + len(sentence))
    return best


def compare_dimensions(config, db, source_ids, dimensions):
    dimensions = [s.strip() for s in dimensions]
    if any(not any(c.isalnum() for c in s) for s in dimensions):
        raise ValueError("比较维度需要包含可搜索的名称")
    if len(set(s.casefold() for s in dimensions)) != len(dimensions) or len(set(source_ids)) != len(source_ids):
        raise ValueError("请移除重复的论文或比较维度")
    papers = []
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["论文", "比较维度", "状态", "原文", "论文哈希", "页码", "字符起点", "字符终点", "解析器", "解析版本"])
    for sid in source_ids:
        paper = db.get_paper(sid)
        source = db.get_source(sid)
        if not paper or paper["status"] == "DELETED" or not source or source.get("deleted_at"):
            raise LookupError("所选论文已失效，请刷新后重选")
        title = str(paper["title"])
        refs = _cells(config, db, sid, dimensions)
        papers.append({"source_id": sid, "title": title, "evidence": refs})
        for dimension, ref in zip(dimensions, refs):
            values = [title, dimension, "已定位原文" if ref else "证据不足",
                      ref["evidence_text"] if ref else "", sid]
            values.extend((ref or {}).get(k, "") for k in ("page_number", "char_start", "char_end", "parser_id", "parser_version"))
            writer.writerow(_csv_safe(str(v)) for v in values)
    return {"dimensions": dimensions, "papers": papers, "csv": output.getvalue()}
