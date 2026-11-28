"""Independent Chinese/Arabic article-label parser; does not infer legal meaning."""
from __future__ import annotations

import re
import unicodedata
from typing import Tuple

_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}
_DIGITS.update(dict(zip("〇壹贰叁肆伍陆柒捌玖", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])))
_UNITS = {"十": 10, "拾": 10, "百": 100, "佰": 100, "千": 1000, "仟": 1000}
_NUM_CHAR = r"[0-9０-９零〇一二三四五六七八九十百千壹贰叁肆伍陆柒捌玖拾佰仟]"
NUMBER = _NUM_CHAR + r"(?:\s*" + _NUM_CHAR + r")*"
ARTICLE_PATTERN = r"第\s*(?P<base>" + NUMBER + r")\s*条(?:\s*之\s*(?P<suffix>" + NUMBER + r"))?"
ARTICLE_RE = re.compile(ARTICLE_PATTERN)


def _number(value: str) -> int:
    value = re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))
    if value.isascii() and value.isdigit():
        number = int(value)
    else:
        total, digit, previous_unit = 0, None, 10000
        for index, char in enumerate(value):
            if char in _DIGITS:
                d = _DIGITS[char]
                if digit is not None:
                    # 零 is a placeholder, not a decimal digit prefix.
                    if digit != 0 or d == 0:
                        raise ValueError("malformed Chinese numeral")
                digit = d
            elif char in _UNITS:
                unit = _UNITS[char]
                if unit >= previous_unit or digit == 0:
                    raise ValueError("malformed Chinese numeral units")
                if digit is None:
                    if index != 0 or unit != 10:
                        raise ValueError("missing Chinese numeral coefficient")
                    digit = 1
                total += digit * unit
                digit, previous_unit = None, unit
            else:
                raise ValueError("unsupported article numeral")
        if digit == 0:
            raise ValueError("trailing zero in Chinese numeral")
        number = total + (digit or 0)
    if not 1 <= number <= 9999:
        raise ValueError("article number must be between 1 and 9999")
    return number


def parse_article_label(label: str) -> Tuple[int, int]:
    match = ARTICLE_RE.fullmatch(label.strip())
    if match is None:
        raise ValueError("expected 第X条 or 第X条之Y")
    return _number(match.group("base")), _number(match.group("suffix")) if match.group("suffix") else 0


def canonical_article_label(label: str) -> str:
    base, suffix = parse_article_label(label)
    return f"第{base}条" + (f"之{suffix}" if suffix else "")


def extract_article_labels(text: str):
    result = []
    for match in ARTICLE_RE.finditer(text):
        try:
            label = canonical_article_label(match.group())
        except ValueError:
            continue
        if label not in result:
            result.append(label)
    return result
