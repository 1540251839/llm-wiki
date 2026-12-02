"""Conservative predicate binding for reviewed, source-located atomic claims."""
from __future__ import annotations

import re

from ..models import ENTITY_RELATION_TYPES, claim_relation_key
from ..verification.claims import is_current_support
from ..verification.text import normalized_offsets


LABELS = {
    "STUDIES_TOPIC": "研究主题",
    "REFERENCES_METHOD": "关联方法",
    "PROPOSES_METHOD": "提出方法",
    "USES_METHOD": "采用方法",
    "COMPARES_METHOD": "比较方法",
    "IMPROVES_METHOD": "改进方法",
    "BASED_ON": "基于",
    "HAS_COMPONENT": "包含机制",
    "COMBINES_METHOD": "组合技术",
    "VARIANT_OF": "方法变体",
    "SUBTOPIC_OF": "是其子主题",
    "CITES_PAPER": "引用论文",
    "MENTIONS_DATASET": "提及数据集",
    "TESTED_ON": "已核验测试用途",
    "TRAINED_ON": "已核验训练用途",
    "VALIDATED_ON": "已核验验证用途",
    "RELATED": "相关研究",
    "EXTRACTED_ASSOCIATION": "抽取关联（待核验）",
}


def _dataset_role(quote: str, name: str) -> str:
    """Project only affirmative, non-modal uses in the target's own clause.

    A supported quotation can faithfully report a negation or a future plan.
    Such text proves a mention, not a completed experimental use. These guards
    are deliberately conservative lexical filters, not semantic entailment.
    """
    term = _term(name)
    # PDF soft line wraps do not end the scope of a negation or future plan.
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", quote.replace("\r\n", "\n").replace("’", "'"))
    # Keep conjunctions such as "not train on A and test on B" together: the
    # negation may govern both. Explicit contrast starts a separate clause.
    text = re.sub(r"\bet al\.(?=\s)", "et al", text, flags=re.I)
    clauses = re.split(r"[.;。；\n]|\b(?:but|however|whereas|instead)\b|(?:但是|然而|而是|不过|，但|，而)",
                       text, flags=re.I)
    non_assertive = (
        r"\b(?:no|not|never|neither|nor|without|cannot|can't|couldn't|didn't|doesn't|don't|"
        r"isn't|wasn't|weren't|aren't|hasn't|haven't|hadn't|won't|wouldn't|shouldn't|"
        r"will|would|could|might|may|should|must|can|if|unless|whether|assuming|hypothetical|future)\b"
        r"|\b(?:plan(?:s|ned|ning)?|intend(?:s|ed|ing)?|aim(?:s|ed|ing)?|propos(?:e|es|ed|ing)|"
        r"expect(?:s|ed|ing)?|hop(?:e|es|ed|ing))\s+(?:to|on)\b"
        r"|\b(?:fail(?:s|ed|ing)?|attempt(?:s|ed|ing)?)\s+to\b|\bunable\s+to\b"
        r"|\b(?:planned|proposed|potential|prospective)\s+(?:experiments?|evaluations?|tests?|training|validation)\b"
        r"|(?:尚未|并未|从未|未曾|未能|没有|不曾|不再|不会|不能|无法|无需|无须|避免|拒绝)"
        r"|(?:不|未)(?:使用|采用|进行|在|训练|测试|评测|评估|验证|用于|用作)"
        r"|(?:计划|打算|准备|未来|后续|有待|预期|希望|假如|如果|假设|可能|可以|能够|建议|将要)"
        r"|(?:拟|将|若|应)(?:在|使用|采用|进行|对|用于)"
        r"|[?？]"
    )
    for clause in clauses:
        attributed = re.search(r"\b(?:earlier|prior|previous|other) (?:work|studies|research)|"
                               r"\b(?:according to|et al|cited work)\b|先前研究|此前研究|已有研究|据报道", clause, re.I)
        if attributed or re.search(non_assertive, clause, re.I):
            continue
        for relation, verb in (("TRAINED_ON", r"train(?:ed|ing|s)?"),
                               ("TESTED_ON", r"(?:test(?:ed|ing|s)?|evaluat(?:e|ed|es|ion))"),
                               ("VALIDATED_ON", r"validat(?:e|ed|es|ion)")):
            patterns = (
                r"\b" + verb + r"\b[^.;\n]{0,55}?\b(?:on|using|with)\s+(?:the\s+)?" + term + r"(?!\w)",
                r"(?<!\w)" + term + r"\s+(?:is|was|were|are)\s+used\s+(?:for|in)\s+" + verb + r"\b",
                r"\b(?:uses?|used)\s+(?:the\s+)?" + term + r"\s+(?:for|in)\s+" + verb + r"\b",
            )
            for pattern in patterns:
                for match in re.finditer(pattern, clause, re.I):
                    # Do not bind another explicit role's target to this one.
                    if not re.search(r"\band\s+(?:train|test|evaluat|validat)", match.group(), re.I):
                        return relation
        for relation, verb in (("TRAINED_ON", "训练"), ("TESTED_ON", "测试|评测|评估"), ("VALIDATED_ON", "验证")):
            if re.search(r"(?:在|使用|采用)\s*" + term + r"[^，。；\n]{0,12}(?:" + verb + ")", clause):
                return relation
            if re.search(term + r"\s*(?:数据集)?\s*(?:用于|用作)(?:" + verb + ")", clause):
                return relation
    return ""


def _affirmative_sentences(quote: str):
    # Keep conditionals, attributions and negation in scope, even across soft
    # line wraps and conjunctions. Missing a relation is preferable to
    # publishing the opposite of the authors' statement.
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", quote.replace("\r\n", "\n").replace("’", "'"))
    text = re.sub(r"\bet al\.(?=\s|\))", "et al", text, flags=re.I)
    excluded = (r"\b(?:not|no|never|neither|nor|without|cannot|may|might|could|should|would|"
                r"will|can|if|unless|whether|hypothetical|future|assuming|plan|planned|intend|hope)\b"
                r"|\b(?:according to|et al|prior (?:work|research)|previous (?:work|studies)|reported by|as (?:reported|claimed|suggested) by|they claim)\b"
                r"|[“”\"!?？]|n't\b|据报道|前人|以往研究|相关工作|已有研究|他人(?:认为|指出)|据.{1,20}(?:所述|介绍)|(?:未曾|没有|从未|不曾|无法|并非|计划|拟议|未来|可能|如果|假设|将要|尚未|并不|并未|未必)")
    for sentence in re.split(r"(?<=[.!?])\s+|(?<=[。！？])|[；;\n]", text):
        if sentence.strip() and not re.search(excluded, sentence, re.I):
            yield sentence.strip()


def _term(name: str) -> str:
    # Do not turn a claim about BERT-base, BERT++ or BERT v2 into one
    # about BERT. Aliases are resolved separately against typed Wiki pages.
    literal = r"\s+".join(re.escape(part) for part in name.strip().split())
    return (r"(?<![A-Za-z0-9_+\-])" + literal +
            r"(?![A-Za-z0-9_+\-]|\.\d|\s+(?:v\d|version\s+\d|variants?\b))")


def paper_roles(quote: str, kind: str, name: str, other_methods=()) -> set[str]:
    term = _term(name)
    author = (r"^(?:(?:in this (?:paper|study|work)|here)[,，]\s*)?"
              r"(?:we|this (?:paper|study|work)|our (?:paper|study|work|approach|method|model))\s+")
    zh = r"^(?:本文|本研究|本工作|我们)(?:中)?\s*"
    roles = set()
    for clause in _affirmative_sentences(quote):
        if kind == "topic":
            en = r"(?:study|studies|studied|investigat(?:e|es|ed)|examin(?:e|es|ed)|focus(?:es|ed)? on|address(?:es|ed)?)\s+(?:the (?:task|problem) of\s+)?"
            if (re.search(author + en + term, clause, re.I)
                    or re.search(zh + r"(?:研究|探讨|分析|聚焦于)(?:了)?\s*" + term, clause, re.I)):
                roles.add("STUDIES_TOPIC")
            continue
        for role, en, cn in (
            ("PROPOSES_METHOD", r"(?:propos(?:e|es|ed)|introduc(?:e|es|ed)|develop(?:s|ed)?)"
             r"(?:\s+(?:a|an|our) (?:new |novel )?(?:method|model|approach|algorithm) (?:called|named))?",
             r"(?:提出|开发|引入)"),
            ("USES_METHOD", r"(?:us(?:e|es|ed)|employ(?:s|ed)?|adopt(?:s|ed)?|appl(?:y|ies|ied))",
             r"(?:使用|采用|应用)"),
            ("COMPARES_METHOD", r"compar(?:e|es|ed)(?:\s+(?:(?:our|the proposed) (?:approach|method|model)\s+)?(?:against|with|to))?",
             r"(?:比较|对比)"),
        ):
            # "We propose ModelX as a baseline" concerns the experimental
            # design, not the invention of ModelX. Accept only direct objects.
            suffix = r"(?=\s*[,，.。:：;；(（]|\s*$)" if role == "PROPOSES_METHOD" else ""
            if (re.search(author + en + r"\s+(?:the\s+)?" + term + suffix, clause, re.I)
                    or re.search(zh + cn + r"(?:了)?\s*" + term + suffix, clause, re.I)):
                roles.add(role)
        for other in other_methods:
            if re.search(author + r"compar(?:e|es|ed)\s+(?:the\s+)?" + _term(other)
                         + r"\s+(?:with|against|to|and)\s+(?:the\s+)?" + term, clause, re.I):
                roles.add("COMPARES_METHOD")
    return roles


_METHODOLOGY = {
    "BASED_ON": (r"(?:is (?:based|built) on|builds on|is derived from)", r"(?:是基于|基于)"),
    "HAS_COMPONENT": (r"(?:contains|includes|consists of|is composed of|incorporates)", r"(?:包含|含有|包括)"),
    "COMBINES_METHOD": (r"(?:combines|integrates|unifies)", r"(?:结合|组合|融合|集成)"),
    "IMPROVES_METHOD": (r"(?:extends|improves (?:upon|on)|is an (?:extension|improved version) of|is an improvement over)", r"(?:扩展|改进)"),
}


def entity_relation(quote: str, kind: str, subject: str, target: str, peers=()) -> str:
    for clause in _affirmative_sentences(quote):
        relation = _clause_relation(clause, kind, subject, target, peers)
        if relation:
            return relation
    return ""


def _clause_relation(clause, kind, subject, target, peers):
    """Read the predicate's grammatical arguments in one affirmative sentence."""
    start, end = r"^(?:(?:our|the proposed)\s+)?" + _term(subject), _term(target)
    # A target must be a whole argument, not e.g. “BERT embeddings” or “BERT results”.
    stop = r"(?=\s*(?:$|[.,，。;；:(（)]|(?:and|with|for|to|which|as|in|by|during)\b|的?(?:架构|模型)?(?:作为基础|为基础|组成)|以及|并|和|与))"
    if kind == "topic":
        if (re.search(start + r"\s+is (?:a|an) (?:subtopic|subfield|subarea|subtask) of (?:the )?" + end + stop, clause, re.I)
                or re.search(start + r"\s*是\s*" + end + r"\s*的(?:一个)?子(?:主题|领域|任务)", clause, re.I)):
            return "SUBTOPIC_OF"
        return ""
    if kind != "method":
        return ""
    # A comparison list can "include" methods without making them components.
    if re.search(r"\b(?:as (?:an? |the |our )?(?:baseline|comparator|reference)|"
                 r"for comparison|in (?:our |the |its )?(?:comparison|baseline|evaluation|experiments?)|"
                 r"in (?:table|figure) \d+)\b|(?:作为|用作)(?:基线|对照)|(?:纳入|包含在)比较", clause, re.I):
        return ""
    if (re.search(start + r"\s+is (?:a|an) (?:[\w-]+ )?variant of (?:the )?" + end + stop, clause, re.I)
            or re.search(start + r"\s*是\s*" + end + r"\s*的(?:一种)?变体", clause, re.I)):
        return "VARIANT_OF"
    # Explicit component lists often use a full name followed by an acronym.
    # Match one complete list item instead of collecting all names in the sentence.
    heading = re.match(start + r"\s+(?:consists of|contains|includes|comprises)\s+"
                       r"(?:(?:the|two|three|four|five|following|main|core|\d+)\s+)*"
                       r"(?:components|modules|mechanisms)\s*:\s*", clause, re.I)
    if heading:
        items = re.split(r",\s*(?:and\s+)?|\s+and\s+", clause[heading.end():].rstrip(". "))
        for item in items:
            item = re.sub(r"^(?:a|an|the)\s+", "", item.strip(), flags=re.I)
            if (re.fullmatch(end + r"(?:\s*\([\w+ -]{1,80}\))?", item, re.I)
                    or re.fullmatch(r"[\w -]{1,100}\s*\(" + end + r"\)", item, re.I)):
                return "HAS_COMPONENT"
    for role, (english, chinese) in _METHODOLOGY.items():
        if re.search(start + r"\s+" + english + r"\s+(?:the |an? )?" + end + stop, clause, re.I):
            return role
        # “X 以 Y 为基础” / “X 由 Y 组成” require their closing predicate.
        if re.search(start + r"\s*" + chinese + r"(?:了)?\s*" + end + stop, clause, re.I):
            return role
        if role in {"COMBINES_METHOD", "HAS_COMPONENT"}:
            # The second conjunct is only bound across another explicitly named method.
            for peer in peers:
                if peer in {subject, target}:
                    continue
                first = r"(?:the |an? )?" + _term(peer)
                if re.search(start + r"\s+" + english + r"\s+" + first + r"\s+(?:and|with)\s+(?:the |an? )?" + end + stop, clause, re.I):
                    return role
                if re.search(start + r"\s*" + chinese + r"了?\s*" + _term(peer) + r"\s*(?:和|与|以及)\s*" + end + stop, clause, re.I):
                    return role
    if (re.search(start + r"\s*以\s*" + end + r"\s*(?:为|作为)基础", clause, re.I)
            or re.search(r"^we (?:base|build) " + _term(subject) + r" on (?:the )?" + end + stop, clause, re.I)):
        return "BASED_ON"
    if re.search("^" + end + r"\s+is (?:a|an) (?:core )?component of (?:the )?" + _term(subject) + stop,
                 clause, re.I):
        return "HAS_COMPONENT"
    if re.search(start + r"\s*由\s*" + end + r"\s*(?:构成|组成)", clause, re.I):
        return "HAS_COMPONENT"
    return ""


def claim_endpoints(claim, resolve):
    """Bind only named, typed entities. Caller decides which identities are active."""
    endpoints = []
    for ref in claim.get("entities") or ():
        if not isinstance(ref, dict) or ref.get("type") not in ("topic", "method", "dataset"):
            continue
        name, kind = ref.get("name"), ref["type"]
        if not isinstance(name, str) or not name.strip():
            continue
        try:
            record = resolve(kind, name.strip())
        except ValueError:  # Unknown or ambiguous aliases do not identify an endpoint.
            continue
        for alias in dict.fromkeys([name.strip(), *record.get("aliases", ())]):
            if not isinstance(alias, str) or not alias.strip():
                continue
            try:
                if resolve(kind, alias)["canonical_id"] != record["canonical_id"]:
                    continue
            except ValueError:
                continue
            endpoint = (record["canonical_id"], kind, alias)
            if endpoint not in endpoints:
                endpoints.append(endpoint)
    return endpoints


def _predicates(text, endpoints, declared):
    facts = set()
    clauses = list(_affirmative_sentences(text))
    folded = text.casefold()
    endpoints = [e for e in endpoints if " ".join(e[2].casefold().split()) in folded]
    for key, kind, name in endpoints:
        peers = [other for other_key, other_kind, other in endpoints if key != other_key and other_kind == kind]
        if kind == "dataset":
            role = _dataset_role(text, name)
            if role:
                facts.add((None, key, role))
            continue
        facts.update((None, key, role) for role in paper_roles(text, kind, name, peers))
        for peer_key, peer_kind, peer in endpoints:
            if key == peer_key or kind != peer_kind:
                continue
            for clause in clauses:
                role = _clause_relation(clause, kind, name, peer, peers)
                if not role:
                    continue
                if declared and (key, role, peer_key) != declared:
                    continue
                facts.add((key, peer_key, role))
    return facts


def _relation_text(text):
    # Preserve hyphenated model IDs. Only known grammatical words may lose an
    # ASCII line-end hyphen during predicate recognition; evidence stays verbatim.
    if "\n" in text and ("-" in text or "\u00ad" in text):
        return normalized_offsets(text, {"components", "mechanisms", "modules", "consists"})[0]
    return " ".join(text.split())


def claim_relations(claim, quote, endpoints):
    """Both the reviewed assertion and its exact original must bind the same predicate."""
    if not is_current_support(claim) or not isinstance(quote, str) or not quote.strip() or not endpoints:
        return set()
    attributes = claim.get("attributes")
    declared = None
    if isinstance(attributes, dict) and "predicate" in attributes:
        triple = claim_relation_key(attributes)
        if not triple:
            return set()
        left, role, right = triple
        keys = {name.casefold(): key for key, kind, name in endpoints if kind == ENTITY_RELATION_TYPES[role]}
        if left not in keys or right not in keys or keys[left] == keys[right]:
            return set()
        declared = (keys[left], role, keys[right])
    original = _relation_text(quote)
    facts = _predicates(original, endpoints, declared)
    statement = claim.get("statement")
    if statement is None:  # Historical manifests could omit the statement for dataset roles.
        return {f for f in facts if f[2] in {"TRAINED_ON", "TESTED_ON", "VALIDATED_ON"}}
    if not isinstance(statement, str) or not statement.strip():
        return set()
    reviewed = _relation_text(statement)
    return facts if reviewed == original else facts & _predicates(reviewed, endpoints, declared)
