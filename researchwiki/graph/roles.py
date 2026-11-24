"""Conservative predicate binding for reviewed, source-located atomic claims."""
from __future__ import annotations

import re


def _affirmative_sentences(quote: str):
    # Keep conditionals, attributions and negation in scope, even across soft
    # line wraps and conjunctions. Missing a relation is preferable to
    # publishing the opposite of the authors' statement.
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", quote.replace("\r\n", "\n").replace("’", "'"))
    excluded = (r"\b(?:not|no|never|neither|nor|without|cannot|may|might|could|should|would|"
                r"will|can|if|unless|whether|hypothetical|future|assuming|plan|planned|intend|hope)\b"
                r"|n't\b|[?？]|(?:未曾|没有|从未|不曾|无法|并非|计划|拟议|未来|可能|如果|假设|将要|尚未)")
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
                    or re.search(zh + r"(?:研究|探讨|分析|聚焦于)(?:了)?\s*" + term, clause)):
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
                    or re.search(zh + cn + r"(?:了)?\s*" + term + suffix, clause)):
                roles.add(role)
        for other in other_methods:
            if re.search(author + r"compar(?:e|es|ed)\s+(?:the\s+)?" + _term(other)
                         + r"\s+(?:with|against|to|and)\s+(?:the\s+)?" + term, clause, re.I):
                roles.add("COMPARES_METHOD")
    return roles


def entity_relation(quote: str, kind: str, subject: str, target: str) -> str:
    start, end = "^" + _term(subject), _term(target)
    patterns = (
        ("VARIANT_OF", r"is (?:a|an) (?:[\w-]+ )?variant of",
         r"是\s*{target}\s*的(?:一种)?变体"),
        ("IMPROVES_METHOD", r"(?:extends|builds on|improves upon|is an (?:extension|improved version) of)",
         r"(?:扩展了|改进了)\s*{target}"),
    ) if kind == "method" else (
        ("SUBTOPIC_OF", r"is (?:a|an) (?:subtopic|subfield|subarea|subtask) of",
         r"是\s*{target}\s*的(?:一个)?子(?:主题|领域|任务)"),
    )
    for clause in _affirmative_sentences(quote):
        for role, en, cn in patterns:
            if re.search(start + r"\s+" + en + r"\s+(?:the\s+)?" + end, clause, re.I):
                return role
            if re.search(start + r"\s*" + cn.format(target=end), clause):
                return role
    return ""
