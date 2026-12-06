"""Inline annotations emitted by the Wiki compiler."""

import re


def page_link(stable_id: str, title: str) -> str:
    # Titles are display text. A paper title may itself contain square brackets.
    label = title.replace("<!--", "&lt;!--").replace("[", "［").replace("]", "］").replace("|", "｜")
    return f"[[{stable_id}|{' '.join(label.split())}]]"


def evidence_citation(index: int) -> str:
    return f"[{index}](#rw-evidence)"


def literal_text(value) -> str:
    return (str(value).replace("<!--", "&lt;!--").replace("[[", "&#91;&#91;")
            .replace("]]", "&#93;&#93;").replace("](#rw-evidence)", "]"))


def wiki_links(content: str) -> list[str]:
    """Read targets from both [[title|label]] and [[stable_id|label]]."""
    targets = re.finditer(r"\[\[([^|\]\n]+)(?:\|[^\]\n]+)?\]\]", content)
    return list(dict.fromkeys(match.group(1).strip() for match in targets))


def compiler_plain_text(text: str) -> str:
    """Use display names and leave citation numbering to the consuming answer."""
    text = re.sub(r"\[\[(?:paper|method|dataset|topic):[a-f0-9]+\|([^\]\n]+)\]\]", r"\1", text)
    return re.sub(r"\[\d+\]\(#rw-evidence\)", "", text)
