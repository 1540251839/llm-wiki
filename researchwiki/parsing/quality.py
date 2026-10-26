"""Offline document readability checks, independent of knowledge extraction."""
from __future__ import annotations

import unicodedata
from typing import Any, Dict, List
from ..models import ParsedDocument


def _issue(code: str, message: str, severity: str = "error") -> Dict[str, str]:
    return {"code": code, "message": message, "severity": severity}


def assess_document(document: ParsedDocument, source_kind: str = "text") -> Dict[str, Any]:
    pages = document.pages
    text = document.text
    nonspace = [value for value in text if not value.isspace()]
    bad_count = sum(value == "\ufffd" or unicodedata.category(value) in {"Co", "Cn", "Cc"} for value in nonspace)
    ratio = bad_count / max(1, len(nonspace))
    empty_pages = [page.number for page in pages if not page.text.strip()]
    issues: List[Dict[str, str]] = []
    if not nonspace:
        issues.append(_issue("ocr_required", "文档没有可读文字层；请先 OCR，再导入可检索的文本 PDF。"))
    if ratio > 0.02:
        issues.append(_issue("corrupt_text", "文档含大量替换字符或无效字形；请使用 OCR 或增强解析后重试。"))
    elif ratio > 0.005:
        issues.append(_issue("text_artifacts", "文档存在少量无效字符，证据审核时请核对原文。", "warning"))
    if source_kind == "pdf" and pages and len(empty_pages) / len(pages) > 0.35:
        issues.append(_issue("partial_text_layer", "超过 35% 的 PDF 页面没有文字层，可能是部分扫描件；需 OCR 后再抽取。"))
    elif empty_pages:
        issues.append(_issue("empty_pages", "部分页面没有可读文字，请确认不是扫描正文。", "warning"))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Broken one-glyph-per-line text can locate a quote mechanically while
    # destroying its meaning; stop before paying for a model extraction.
    fragmented = sum(len(line) <= 1 for line in lines) / max(1, len(lines))
    if len(lines) >= 30 and fragmented > 0.6:
        issues.append(_issue("fragmented_text", "正文大部分由单字断行组成，阅读顺序或文字层异常；请增强解析后重试。"))
    allowed = not any(value["severity"] == "error" for value in issues)
    return {"version": "document-quality-1", "allowed": allowed,
            "status": "passed" if allowed else "failed", "source_kind": source_kind,
            "issues": issues, "signals": {"pages": len(pages), "characters": len(text),
                "invalid_character_ratio": round(ratio, 6), "empty_pages": empty_pages,
                "one_character_line_ratio": round(fragmented, 6)}}
