"""Narrow ambiguous noise-treatment questions to verifiable descriptions of an intervention."""
from __future__ import annotations

import re
import unicodedata


NOISE = re.compile(r"\b(?:nois(?:e|es|y|ier)|de-?nois\w*|mislabell?ed)\b|噪[声音]|[去降抗]噪", re.I)
NOISE_TYPES = [
    re.compile(r"\b(?:(?:label|annotation)s?[- ]noise|noisy[- ](?:labels?|annotations?)|"
               r"mislabell?ed|(?:incorrect|corrupt(?:ed)?) labels?|labels? (?:are|were) noisy)\b|(?:标签|标注)噪[声音]|噪[声音](?:标签|标注)|错标", re.I),
    re.compile(r"\b(?:(?:graph|structural?|edge)[- ]noise|noisy[- ](?:graphs?|edges?))\b|"
               r"(?:图结构|图|边)噪[声音]|噪[声音](?:边|图结构)", re.I),
    re.compile(r"\b(?:(?:input|feature)[- ]noise|noisy[- ](?:inputs?|features?))\b|(?:输入|特征)噪[声音]", re.I),
    re.compile(r"\bgaussian[- ]noise\b|高斯噪[声音]", re.I),
    re.compile(r"\b(?:(?:acoustic|audio|background)[- ]noise|noisy[- ](?:audio|speech))\b|(?:声学|音频|背景)噪[声音]", re.I),
]
METHOD_QUESTION = re.compile(
    r"处理|应对|抑制|减轻|缓解|过滤|去除|抗噪|降噪|去噪|噪[声音].{0,8}(?:用什么方法|解决办法)|"
    r"\b(?:handl\w*|address\w*|deals? with|mitigat\w*|tackl\w*|combat\w*|filter\w*|remov\w*|"
    r"reduc\w*|de-?nois\w*|robust(?:ness)? (?:against|to))\b", re.I)
DOMAINS = [
    re.compile(r"谣言检测|(?:rumou?r|misinformation) detection|detect(?:ing|ion of)? rumou?rs", re.I),
    re.compile(r"情感分析|sentiment (?:analysis|classification)|aspect.based sentiment", re.I),
    re.compile(r"仇恨言论|hate speech|hateful (?:speech|content)", re.I),
    re.compile(r"机器翻译|machine translation", re.I),
]
MITIGATION = re.compile(
    r"\b(?:redu[cs]\w*|remov\w*|filter\w*|mitigat\w*|suppress\w*|"
    r"overcom\w*|correct\w*|down[- ]?weight\w*|re[- ]?weight\w*|discard\w*|"
    r"attenuat\w*|eliminat\w*|exclud\w*|de-?nois\w*|smooth\w*|"
    r"handl\w*|address\w*|combat\w*|tackl\w*|deal(?:s|ing)? with)\b|"
    r"过滤|抑制|降权|重加权|去除|去噪|降噪|纠正|校正|削弱|减轻|缓解|剔除|筛除|消除|克服|处理", re.I)
AUGMENT = re.compile(r"\b(?:inject\w*|add(?:ed|ing|s)?|perturb\w*|introduc\w*)\b|添加|加入|注入|引入", re.I)
TRAINING = re.compile(r"\b(?:train\w*|augment\w*|regulariz\w*)\b|训练|增强|正则化", re.I)
STRESS_TEST = re.compile(r"\b(?:stress[- ]test\w*|at test time|(?:test|held[- ]out) (?:set|data|inputs?)|"
                         r"(?:test\w*|evaluat\w*|measur\w*) (?:the )?robustness)\b|压力测试|测试时|测试集", re.I)
NON_ACTION = re.compile(r"\b(?:not(?! only)|never|without|cannot|can't|couldn't|failed to|future work|remains? unclear|"
                        r"plan(?:s|ned)? to|unable to|will|would|should|need(?:s|ed)? to|is needed|necessary to|"
                        r"(?:prior|previous|earlier) (?:work|studies|research))\b|\bet al\.|"
                        r"没有采用|并未|尚未|未能|不能|未来工作|计划采用|已有研究|先前研究", re.I)
REFERENCES = re.compile(r"^[ \t]*(?:#{1,6}[ \t]*)?(?:[\d.]+[ \t]+)?(?:references?|bibliography|参考文献)"
                        r"[ \t：:.]*$", re.I | re.M)
RELATED_WORK = re.compile(r"^(?:[\d.]+\s+)?(?:related work|prior work|相关工作)", re.I)
SENTENCE_BOUNDARY = re.compile(r"(?<=[。！？])\s*|(?<=[.!?])\s+|\n[ \t]*\n")


def handling_target(question):
    if not METHOD_QUESTION.search(question):
        return None
    specific = [pattern for pattern in NOISE_TYPES if pattern.search(question)]
    if not specific and not NOISE.search(question):
        return None
    if len(specific) > 1:
        return re.compile("|".join(pattern.pattern for pattern in specific), re.I)
    return specific[0] if specific else NOISE


def _reading_text(value):
    text = unicodedata.normalize("NFKC", value)
    text = re.sub(r"(?<=[A-Za-z])-[ \t]*\n\s*(?=[a-z])", "", text)
    return " ".join(text.split())


def _sentences(text):
    start = 0
    for boundary in SENTENCE_BOUNDARY.finditer(text):
        if re.search(r"\b(?:et al|e\.g|i\.e)\.$", text[max(0, boundary.start() - 8):boundary.start()], re.I):
            continue
        if start < boundary.start():
            yield start, boundary.start()
        start = boundary.end()
    if start < len(text):
        yield start, len(text)


# Allow only grammatical links between the operation and its target. For
# example, "reduce the learning rate on noisy data" has a different object.
_OBJECT_LINK = re.compile(
    r"(?:(?:all|any|out|the|this|these|their|such|of|from|to|in|on|with|for|against|"
    r"examples?|samples?|tokens?|instances?|observations?|data|effects?|influence|impact|"
    r"sensitivity|exposure|amount|levels?|training|random|synthetic|gaussian|label|annotation|"
    r"input|graph|edge|background|structural|feature|audio|acoustic)\b[\s-]*)*|"
    r"(?:了|掉|其中|训练|数据|样本|中的|中|的|潜在|可能|这类|该|影响|标签|标注|高斯|图结构|背景)*",
    re.I)
_PASSIVE_LINK = re.compile(
    r"(?:(?:samples?|examples?|labels?|edges?|is|are|was|were|can|be|being|gets?|"
    r"then|first|automatically|directly)\b[\s-]*)+|(?:的|样本|标签|会|将|被|通过|可|得到)*", re.I)
_MEANS = re.compile(r"\b(?:by|using|via|through|with|layer|network|loss|threshold|classifier|weighting|"
                    r"regulariz\w*|augment\w*)\b|利用|采用|通过|阈值|加权|神经网络|隐藏层|损失", re.I)


def _targets_noise(operation, topic, clause):
    if operation.end() <= topic.start():
        between = clause[operation.end():topic.start()].strip()
        return len(between) < 90 and _OBJECT_LINK.fullmatch(between) is not None
    if topic.end() <= operation.start():
        between = clause[topic.end():operation.start()].strip()
        if (len(between) < 90 and re.search(r"[，,]", between)
                and re.match(r"^(?:for\b|to (?:mitigate|address|handle)\b|针对|面对|为应对)", clause.lstrip(), re.I)
                and re.search(r"label|sample|examples?|edges?|标签|标注|样本|噪声边", clause[topic.end():], re.I)):
            return True
        return len(between) < 75 and _PASSIVE_LINK.fullmatch(between) is not None
    return True


def handling_passages(target, text):
    """Return original character ranges; normalisation is only used to test the wording."""
    found = []
    previous = None
    references = REFERENCES.search(text)
    body = text[:references.start()] if references else text
    for start, end in _sentences(body):
        sentence = _reading_text(text[start:end])
        for clause in re.split(r"[;；]|\bbut\b|然而|但是", sentence, flags=re.I):
            topics = list(target.finditer(clause))
            if not topics or NON_ACTION.search(clause) or "?" in clause or "？" in clause:
                continue
            if "→" in clause or re.search(r"\b(?:in proceedings of|doi:\s*10\.)", clause, re.I):
                continue
            operations = [op for op in MITIGATION.finditer(clause)
                          if not re.match(r"handl|overcom|reduc|address|tackl|combat|deal|处理|缓解|减轻|克服", op[0], re.I)
                          or _MEANS.search(clause)]
            if TRAINING.search(clause) and not STRESS_TEST.search(clause):
                operations.extend(AUGMENT.finditer(clause))
            if not any(_targets_noise(op, topic, clause) for topic in topics for op in operations):
                continue
            first = start
            if (previous and target.search(previous[2]) and "\n\n" not in text[previous[1]:start]
                    and re.search(r"\b(?:the|this|such) noise\b|(?:这类|该)噪声", sentence, re.I)):
                first = previous[0]
            found.append((first, end))
            break
        previous = (start, end, sentence)
    return found


def requested_subjects(question):
    required = [pattern for pattern in DOMAINS if pattern.search(question)]
    names = [name for name in re.findall(r"\b[A-Z][A-Z0-9-]{1,}\b", question, flags=re.ASCII)
             if name not in {"PDF", "DO", "HOW", "WHAT", "NOISE"}]
    if names:
        required.append(re.compile(r"(?<![a-zA-Z0-9])(?:" + "|".join(re.escape(s) for s in names)
                                   + r")(?![a-zA-Z0-9])", re.I))
    return required


def method_hits(row, target, subjects):
    span = row["sources"][0]
    section = str(row.get("section") or span.get("section") or "").strip()
    if REFERENCES.match(section) or RELATED_WORK.match(section):
        return []
    quote = span["evidence_text"]
    if any(not requirement.search(str(row.get("title") or "") + " " + _reading_text(quote)) for requirement in subjects):
        return []
    if row.get("evidence_type") == "supported_claim":
        return [row] if handling_passages(target, row["content"]) and handling_passages(target, quote) else []
    # Return each actual passage. A single expanded parent may describe several
    # interventions separated by unrelated material.
    hits = []
    for first, last in handling_passages(target, quote):
        start, end = span["char_start"] + first, span["char_start"] + last
        content = quote[first:last]
        locator = f"page:{span['page_number']}#chars={start}-{end}"
        source = {**span, "char_start": start, "char_end": end, "locator": locator,
                  "evidence_text": content, "quote": content}
        hits.append({**row, "retrieval_key": f"raw:{source['source_id']}:{source['page_number']}:{start}:{end}",
                     "content": content, "evidence_text": content, "excerpt": content, "locator": locator,
                     "char_start": start, "char_end": end, "sources": [source], "matched_child": None,
                     "expansion": {"kind": "answer_passage", "original_chars": len(quote), "expanded_chars": len(content)}})
    return hits


def distinct_method_hits(rows):
    """One finding can be both a Wiki fact and its enclosing raw original."""
    selected = []
    for row in rows:
        span = row["sources"][0]
        for previous in selected:
            other = previous["sources"][0]
            if ((row["evidence_type"] == previous["evidence_type"])
                    or (span["source_id"], span["page_number"]) != (other["source_id"], other["page_number"])):
                continue
            fact, raw = (row, previous) if row["evidence_type"] == "supported_claim" else (previous, row)
            source = raw["sources"][0]
            claim = fact["sources"][0]
            statement = _reading_text(fact["content"]).casefold().rstrip(".。 ")
            if (source["char_start"] <= claim["char_start"] and claim["char_end"] <= source["char_end"]
                    and statement in _reading_text(source["evidence_text"]).casefold()):
                # Preserve the original identity of the ranked representative.
                break
        else:
            selected.append(row)
    return selected
