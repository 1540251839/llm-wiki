"""Select bounded, contiguous original offsets. Never normalize the cited source text."""
import re
from bisect import bisect_left, bisect_right

_END = re.compile(r"[。！？]|[.!?](?=\s|$)|\n[ \t]*\n")
_ABBREVIATION = re.compile(r"(?:\b(?:et al|mr|dr|sec|fig|eq|no|vs)|e\.g|i\.e)\.$", re.I)


def sentence_window(text, start, end, maximum, *, neighbors=True):
    """Cover the anchor first, then spend spare room on adjacent complete sentences."""
    if maximum <= 0:
        return start, start
    boundaries = [0]
    for match in _END.finditer(text):
        if match[0] == "." and _ABBREVIATION.search(text[max(0, match.start()-12):match.end()]):
            continue
        at = match.end()
        while at < len(text) and text[at].isspace():
            at += 1
        if at > boundaries[-1]:
            boundaries.append(at)
    if boundaries[-1] != len(text):
        boundaries.append(len(text))
    left = max(0, bisect_right(boundaries, start)-1)
    right = bisect_left(boundaries, end)
    if boundaries[right]-boundaries[left] > maximum:
        if end-start > maximum:
            # A sentence or formula can exceed the entire allowance.
            last = bisect_right(boundaries, start+maximum)-1
            return start, boundaries[last] if boundaries[last] > start else min(len(text), start+maximum)
        first = max(0, min(start, end-maximum))
        last = min(len(text), first+maximum)
        inside = bisect_left(boundaries, first)
        if boundaries[inside] <= start:
            first = boundaries[inside]
        inside = bisect_right(boundaries, last)-1
        return first, boundaries[inside] if boundaries[inside] >= end else last
    if neighbors:
        while True:
            can_left = left > 0 and boundaries[right]-boundaries[left-1] <= maximum
            can_right = right+1 < len(boundaries) and boundaries[right+1]-boundaries[left] <= maximum
            if not can_left and not can_right:
                break
            if can_left and (not can_right or start-boundaries[left] <= boundaries[right]-end):
                left -= 1
            else:
                right += 1
    return boundaries[left], boundaries[right]
