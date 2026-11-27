"""Conservative coverage of explicitly requested research facets, before answer generation."""
from __future__ import annotations

import re

from .evidence_strategy import _BACKGROUND, _matching_groups, lexical_groups
from .excerpts import display_excerpt


# A section title or a matching word can suggest where to look. A direct
# match additionally needs a source sentence with a corresponding predicate.
_NEEDS = {
    "method": ("方法机制", r"方法|机制|实现|架构|\b(?:how (?:do|does|did)|mechanism|methods?|architecture|approach)\b",
               r"\b(?:we|our (?:model|method)|the (?:model|method)|this (?:study|approach))\s+(?:\w+[ -]){0,3}(?:us(?:es?|ed)|adopt\w*|propos\w*|introduc\w*|filter\w*|weight\w*|learn\w*|combin\w*|employ\w*|encod\w*)\b|"
               r"\b(?:layer|mechanism|method) (?:can |is used to |uses? )|(?:本文|我们|该模型|该方法).{0,12}(?:使用|采用|引入|过滤|降权|结合)",
               "method mechanism architecture proposed use"),
    "loss": ("损失或目标函数", r"损失|目标函数|\bloss\b|objective function",
             r"(?:loss|objective) (?:function )?(?:is|was|consists|combines|uses|includes|minimi[sz])|"
             r"(?:minimi[sz]\w*|optimi[sz]\w*|we use) .{0,45}(?:loss|objective)|"
             r"(?:损失|目标函数).{0,20}(?:定义为|计算为|包括|优化|=)", "loss objective minimize equation"),
    "conditions": ("实验条件", r"实验设置|实验条件|划分|协议|种子|\bsplits?\b|protocol|seeds?|experimental (?:settings|conditions)",
                   r"\b(?:split|divid\w*|partition\w*|seed[s]?|protocol)\b.{0,75}(?:\d|train|test|valid|event|random)|"
                   r"(?:training|random|event.based|temporal) split|(?:划分|种子|协议).{0,35}(?:\d|训练|测试|事件|随机)",
                   "experiment split protocol seeds dataset"),
    "result": ("实验结果", r"实验结果|结果|准确率|指标|表现|(?:提高|提升|改善).{0,6}(?:性能|鲁棒性)|\b(?:results?|performance|accuracy|f1|scores?)\b",
               r"(?:achiev\w*|obtain\w*|reach\w*|scor\w*|accuracy|F1|precision|recall|rank\w*)[^.!?]{0,65}\d|"
               r"\b(?:outperform\w*|underperform\w*)\b|(?:达到|准确率|提升|得分|下降).{0,24}\d",
               "results accuracy evaluation score experiment"),
    "cause": ("作者给出的原因", r"为什么|原因|为何|\bwhy\b|causal explanation",
              r"\b(?:we (?:attribute|ascribe)|this is (?:because|due to)|because|attribut(?:e|ed) to)\b|"
              r"我们(?:将.{0,25})?归因|这是因为|原因为", "because attribute explanation ablation"),
    "limitation": ("局限及适用范围", r"局限|限制|不足|limitation|shortcoming|weakness",
                   r"\b(?:our|this|the (?:model|method))\b[^.!?]{0,75}\b(?:limited|limitation|fails?|cannot|unable)\b|"
                   r"\b(?:a|one|the) limitation\b|(?:本文|我们|该方法).{0,18}(?:局限|不足|无法|仅适用)",
                   "limitations drawback fails remaining"),
    "ablation": ("消融依据", r"消融|ablation", r"(?:remov\w*|without|ablat\w*)[^.!?]{0,90}(?:\d|drop\w*|decreas\w*)|"
               r"(?:移除|去掉|消融).{0,40}(?:下降|\d)", "ablation removing without drops"),
    "dataset": ("数据集及其用途", r"数据集|语料库|datasets?|corpora|benchmarks?",
                r"(?:test\w*|train\w*|evaluat\w*|experiment\w*|validat\w*) (?:\w+ ){0,3}on\b|"
                r"\b(?:dataset|corpus|benchmark) (?:contains?|consists?|includes?)\b|(?:在.{1,24}(?:数据集|语料).{0,12}(?:训练|测试|评估))",
                "dataset benchmark tested trained evaluated"),
}
_SENTENCES = re.compile(r"(?<=[。！？])|(?<=[.!?])\s+|\n\s*\n")
_BACKGROUND_SECTION = re.compile(r"related work|reference|bibliography|相关工作|参考文献", re.I)
_NOT_USED = re.compile(r"\b(?:do|did|does) not (?:use|adopt|employ|test|evaluate)|未(?:使用|采用|评估|测试)", re.I)
_HOW_MANY = re.compile(r"多少|几(?:项|类|种|个|条|轮|组|篇)|how many|number of", re.I)
# A number must be paired with the requested unit. A year, F1 score, or a
# sample count in the same paragraph cannot stand in for a class count.
_COUNT_UNITS = {
    "classes": ("类别数", r"类别|多少类|classes|categories", r"类(?:别)?|classes|categories"),
    "tests": ("测试项数", r"(?:功能|项)测试|functional tests?|how many tests", r"(?:项|种|个)?(?:功能)?测试|(?:functional )?tests?"),
    "samples": ("样本数", r"样本|样例|samples|examples|instances", r"(?:个|条)?(?:样本|样例)|samples?|examples?|instances?"),
    "languages": ("语言数", r"语言|languages", r"(?:种)?语言|languages?"),
    "rounds": ("轮次", r"几轮|多少轮|rounds", r"轮|rounds?"),
}
_COUNT_NUMBER = r"(?<![\d.,])(?:\d[\d,]*|one|two|three|four|five|six|seven|eight|nine|ten|[一二三四五六七八九十百]+)"


def _facet(key):
    if key.startswith("count_"):
        unit = key.removeprefix("count_")
        label, trigger, counted = _COUNT_UNITS[unit]
        marker = _COUNT_NUMBER + r"\s*(?:" + counted + r")(?![a-z])"
        return label, trigger, marker, unit + " number total contains comprises"
    return _NEEDS[key]


def states_facet(text, need):
    """Require a predicate or quantity, beyond merely naming a research facet."""
    if need in {"method", "dataset", "loss"} and _NOT_USED.search(text):
        return False
    if re.search(_facet(need)[2], text, re.I):
        return True
    # A verified paraphrase commonly names the author rather than saying "we".
    return need == "method" and bool(re.search(
        r"\b(?:uses?|used|encodes?|combines?|adopts?|applies|processes|aggregates?)\s+\S+"
        r"|(?:使用|采用|编码|聚合|引入|融合|卷积|取最大值).{2,}", text, re.I
    ))


def requested_needs(question, source_ids):
    facets = [key for key, (_, trigger, _, _) in _NEEDS.items() if re.search(trigger, question, re.I)]
    if _HOW_MANY.search(question):
        facets += ["count_" + k for k, (_, trigger, _) in _COUNT_UNITS.items() if re.search(trigger, question, re.I)]
    # Per-paper slots are needed for explicitly scoped cross-paper questions.
    owners = source_ids if source_ids is not None else [None]
    return [{"need": facet, "label": _facet(facet)[0], "source_id": sid}
            for sid in owners for facet in facets]


def _need_matches(row, slots, groups, anchors):
    spans = row.get("sources") or row.get("provenance") or []
    if not spans or not all(p.get("source_hash_verified") and p.get("evidence_text") for p in spans):
        return {}
    owners = {p["source_id"] for p in spans}
    body = "\n\n".join(str(p["evidence_text"]) for p in spans)
    sentences = [display_excerpt(s) for s in _SENTENCES.split(body) if s.strip()]
    section = str(row.get("section") or spans[0].get("section") or "")
    section_background = bool(_BACKGROUND_SECTION.search(section))
    title = str(row.get("title") or "")
    def subject_match(sentence):
        # Literal entity names in the question also count when they identify the paper.
        if anchors and not any(a.casefold() in (title + " " + sentence).casefold() for a in anchors):
            return False
        return not groups or bool(_matching_groups(groups, sentence))
    matched = {}
    for i, slot in enumerate(slots):
        if slot["source_id"] is not None and slot["source_id"] not in owners:
            continue
        _, trigger, marker, _ = _facet(slot["need"])
        use_facet = slot["need"] in {"method", "dataset", "loss"}
        if any(not section_background and not _BACKGROUND.search(s) and not s.endswith(("?", "？"))
               and not (use_facet and _NOT_USED.search(s)) and subject_match(s)
               and re.search(marker, s, re.I) for s in sentences):
            matched[i] = "direct"
        elif re.search(trigger, section + " " + body, re.I):
            matched[i] = "background"
    return matched


def coverage_selection(plan, candidates, top_k, source_ids):
    slots = requested_needs(plan["standalone_question"], source_ids)
    question = plan.get("evidence_question", plan["standalone_question"])
    # Strip the facet itself so a paper mentioning any result is not direct
    # evidence about an unrelated named concept. Keep explicit entity anchors.
    subject = question
    for _, trigger, _, _ in _NEEDS.values():
        subject = re.sub(trigger, " ", subject, flags=re.I)
    groups = lexical_groups(subject)
    anchors = [a for a in plan.get("entities", []) if a.casefold() in question.casefold()]
    matches = [_need_matches(r, slots, groups, anchors) for r in candidates]
    remaining, chosen, covered = list(range(len(candidates))), [], set()
    while remaining and len(chosen) < top_k:
        def priority(i):
            new = {slot for slot, state in matches[i].items() if state == "direct"} - covered
            return len(new), -i
        index = max(remaining, key=priority)
        chosen.append(index)
        remaining.remove(index)
        covered.update(slot for slot, state in matches[index].items() if state == "direct")
    result = []
    for i, slot in enumerate(slots):
        direct = [candidates[j]["retrieval_key"] for j in chosen if matches[j].get(i) == "direct"]
        background = [candidates[j]["retrieval_key"] for j in chosen if matches[j].get(i) == "background"]
        result.append({**slot, "status": "direct" if direct else "background" if background else "missing",
                       "evidence_keys": direct or background})
    return [candidates[j] for j in chosen], result


def need_query(slot):
    return _facet(slot["need"])[3]
