"""Rules for publishing a source-specific observation on a shared Wiki page."""
import re
import unicodedata
from collections import defaultdict

from ..verification.text import normalized_offsets

def _normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _named_role(text, match):
    """Use the noun or predicate attached to this occurrence, not the claim's global type."""
    left, right = text[:match.start()][-120:], text[match.end():][:150]
    dataset = r"(?:data\s?set|corpus|benchmark(?: data)?set|test (?:set|suite)|suite of (?:functional )?tests|collection of (?:examples|samples))"
    method = r"(?:method|model|framework|algorithm|architecture|classifier|encoder|learning strategy)"
    roles = set()
    for kind, en, zh in (("dataset", dataset, "数据集|测试集|测试套件|语料库"),
                         ("method", method, "方法|模型|算法|分类器|框架")):
        if (re.search(r"\b" + en + r"(?: (?:called|named))?\s+$", left)
                or re.match(r"\s*(?:,|\bis\b|\bwas\b|\bas\b|\()?\s*(?:an? |the )?(?:pretrained |pre-trained |neural |new |baseline )?" + en + r"\b", right)
                or re.match(r"\s*(?:(?:是|作为|用作)(?:一种|一套|一个)?)?(?:" + zh + ")", right)
                or re.search(r"(?:" + zh + r")\s*$", left)):
            roles.add(kind)
    if (re.search(r"\b(?:evaluat(?:ed?|ion)|test(?:ed|ing)?|train(?:ed|ing)?|validat(?:ed?|ion)|compared)\s+(?:\w+\s+){0,3}on\s+(?:the\s+)?$", left)
            or (re.search(r"(?:^|[.;]\s*)on\s+(?:the\s+)?$", left)
                and re.search(r"\b(?:perform\w*|achiev\w*|accurac\w*|scores?|outperform\w*|f1)\b", right))
            or re.search(r"\b(?:test|validation|training) sets?\b[^.;]{0,45}\b(?:as well as|and)\s+$", left)
            or (re.search(r"\b(?:disagreement|agreement) (?:in|on)\s+$", left)
                and re.search(r"\b(?:annotators?|annotations?|labels?)\b", right))
            or (re.search(r"(?:在|使用)\s*$", left) and re.match(r"(?:上|中)(?:进行)?(?:评估|评测|部署测试|测试|训练)", right))):
        roles.add("dataset")
    if (re.search(r"\b(?:fine[- ]tun(?:e|ed|ing)|pre[- ]?train(?:ed|ing)?)\s+$", left)
            or re.match(r"\s+(?:predicts|classifies|encodes)\b", right)
            or re.search(r"微调\s*$", left)):
        roles.add("method")
    return roles


class EntityNames:
    """Find complete typed names used in this paper, preferring the longer mention."""

    def __init__(self, source, registry, claims):
        names = defaultdict(set)
        for kind, items in (("method", source.paper.methods), ("dataset", source.paper.datasets)):
            names[kind].update(item.name for item in items if item.name)
        for claim in claims:
            for mention in claim.get("entities") or ():
                if (isinstance(mention, dict) and mention.get("type") in ("method", "dataset")
                        and isinstance(mention.get("name"), str) and mention["name"].strip()):
                    names[mention["type"]].add(mention["name"])
        self.owners = {}
        self.patterns = {}
        self.vocabulary = set()
        for kind, mentions in names.items():
            owners = defaultdict(set)
            expansions = defaultdict(set)
            for name in sorted(mentions):
                entity = source.resolve_entity(registry, kind, name)
                for alias in (name, entity["name"], *entity.get("aliases", ()), *entity.get("local_aliases", ())):
                    spelling = _normalized(alias)
                    if not spelling:
                        continue
                    owners[spelling].add(entity["canonical_id"])
                    # Keep parenthesized versions and subsets intact. A written
                    # long form may also occur without its introductory acronym.
                    expanded = re.fullmatch(r"(.+\s.+?)\s*[（(]([A-Z][A-Z0-9+\-]{1,14})[）)]", alias)
                    if expanded and not re.fullmatch(r"V\d+|BASE|LARGE|SMALL|TEST|TRAIN|DEV", expanded[2]):
                        expansions[_normalized(expanded[1])].add(entity["canonical_id"])
            for spelling, ids in expansions.items():
                owners.setdefault(spelling, ids)
            self.owners[kind] = owners
            self.vocabulary.update(word for spelling in owners for word in re.findall("[a-z]+", spelling))
            alternatives = "|".join(re.escape(s) for s in sorted(owners, key=lambda s: (-len(s), s)))
            self.patterns[kind] = re.compile(
                r"(?<![a-z0-9_+#\-])(?:" + alternatives +
                r")(?![a-z0-9_+#\-]|\.\d|\s+(?:v\d|version\s+\d))"
            )
        self.ambiguous = self.owners.get("method", {}).keys() & self.owners.get("dataset", {}).keys()

    def in_text(self, kind, text):
        pattern = self.patterns.get(kind)
        if not pattern or not isinstance(text, str):
            return set()
        result = set()
        if "\n" in text and ("-" in text or "\u00ad" in text):
            text = normalized_offsets(text, self.vocabulary)[0]
        text = _normalized(text)
        for found in pattern.finditer(text):
            if found.group() in self.ambiguous and _named_role(text, found) != {kind}:
                continue
            ids = self.owners[kind][found.group()]
            if len(ids) == 1:
                result.update(ids)
        return result

    def claim_owners(self, kind, claim):
        statement = self.in_text(kind, claim["statement"])
        return statement & self.in_text(kind, claim["evidence"]["quote"])

    def needs_role(self, kind, entity_id):
        return any(entity_id in self.owners[kind][name] for name in self.ambiguous)


_EXTRACTION_NOTE = re.compile(
    r"(?:本|该|当前|所给|所提供的)(?:文本)?(?:片段|分块|摘录)(?:中|内)?(?:仅|只|未|不含|缺少|无法|没有)"
    r"|参考文献\s*\[\d+\][^。\n]{0,20}(?:被截断|著录不完整|题名缺失)"
    r"|\b(?:this|the provided) (?:excerpt|chunk|fragment) (?:only |does not |lacks |contains no )"
    r"|\b(?:bibliographic entry|reference)\s*\[\d+\][^.;\n]{0,35}\b(?:truncated|incomplete)\b",
    re.I,
)


def research_limitation(value):
    """Keep extraction-coverage diagnostics in the extraction record only."""
    return not _EXTRACTION_NOTE.search(value)


def entity_definition(spec):
    """Select a supported definition or the authors' explicit dataset introduction."""
    from ..extraction.document_knowledge import page_entity_spellings
    for i, (source, claim) in enumerate(spec["claims"], 1):
        text = " ".join(claim["statement"].split())
        if re.search(r"\bbaseline\b|\bin (?:our|this) (?:work|paper|study)\b|基线|本文|本研究", text, re.I):
            continue
        names = "|".join(re.escape(name) for name in page_entity_spellings(spec, source.source_id) if name)
        subject = r"(?:(?:" + names + r")(?:\s*[（(][^()（）]{1,150}[）)])?|[^()（）.;]{1,150}[（(](?:" + names + r")[）)])"
        nouns = ("model|method|algorithm|architecture|framework|technique|approach|encoder|network|strategy"
                 if spec["type"] == "method" else "dataset|corpus|collection|suite|benchmark")
        definition = r"(?:(?:\s+is (?:a|an|the)\s+)[^.;]{0,100}\b(?:" + nouns + r")\b|\s*是(?:一种|一个|一类|用于))"
        introduction = (r"^(?:(?:in this (?:article|paper|study)|here),?\s+)?we (?:introduce[d]?|present(?:ed)?)\s+"
                        + subject + r",\s+(?:a|an)\s+[^.;]{0,80}\b(?:" + nouns + r")\b")
        if re.match(subject + definition, text, re.I) or (spec["type"] == "dataset" and re.match(introduction, text, re.I)):
            return i, text
    return None


_STAT_FIELDS = (
    ("标注一致性", r"\b(?:kappa|agreement|annotators? agreed|inter[ -]rater|inter[ -]annotator)\b|标注(?:者|员)?(?:间的?)?一致|一致性系数"),
    ("数据划分", r"\b(?:splits?|partition(?:ed|s)?|train/dev|train/test)\b|划分|训练集|测试集占"),
    ("类别分布", r"[%％].*(?:label|class|hate|positive|negative)|(?:hateful|non-hateful|positive|negative).*[%％]|类别分布|仇恨.{0,12}[%％]"),
    ("样本数量", r"\d[\d,]*\s*(?:个|条|份|篇|张)?\s*(?:(?:labelled|labeled|annotated|标注的?|已标注的?)\s*)?(?:test cases?|entries|examples?|instances?|samples?|queries|tweets?|posts?|images?|documents?|样本|测试用例|推文|数据条目)"),
)


def dataset_statistics(value):
    """Split explicit independent statistics. Keep mixed or unknown quantities untyped."""
    for part in re.split(r"[；;]\s*|\n+", value):
        part = part.strip()
        if not part:
            continue
        fields = [label for label, pattern in _STAT_FIELDS if re.search(pattern, part, re.I)]
        yield (fields[0] if len(fields) == 1 else "其他统计"), part
