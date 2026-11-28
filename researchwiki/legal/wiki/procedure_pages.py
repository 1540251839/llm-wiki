"""Evidence-linked Markdown previews, not automatically certified procedure rules."""
from __future__ import annotations

from typing import Mapping

from ..schema import LegalArticle, ParsedLaw, Procedure

_NAMES = {"condition": "适用条件", "actor": "执行主体", "approval": "审批权限", "step": "办理步骤",
          "deadline": "期限", "exception": "例外", "safeguard": "权利保障"}


def _display(text: str) -> str:
    # Do not let imported markup inject HTML, remote images or links into previews.
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("[", "\\[").replace("]", "\\]")


def render_procedure(procedure: Procedure, articles: Mapping[str, LegalArticle]) -> str:
    lines = ["# " + _display(procedure.name), "", "**候选程序知识 · 待人工审核，不作为已确认的办理指令。**", ""]
    for item in procedure.requirements:
        relevant = []
        for article_id in item.article_ids:
            if article_id not in articles:
                raise ValueError("unknown or unavailable evidence article")
            relevant.extend(articles[article_id].spans)
        allowed = {span.source_span_id: span for span in relevant}
        if not set(item.source_span_ids).issubset(allowed):
            raise ValueError("source span is not part of a cited article")
        # Every referenced article must actually contribute a selected span.
        if any(not {s.source_span_id for s in articles[aid].spans}.intersection(item.source_span_ids)
               for aid in item.article_ids):
            raise ValueError("each cited article requires at least one selected source span")
        lines.extend(["## " + _NAMES[item.requirement_type], "", _display(item.text), "", "原文证据："])
        for span_id in dict.fromkeys(item.source_span_ids):
            span = allowed[span_id]
            lines.extend(["", "> " + _display(span.quote).replace("\n", "\n> "), "",
                          f"来源 `{span.source_id}`；第{span.page_number}页；字符区间 [{span.char_start}, {span.char_end})；`{span_id}`。"])
    lines.extend(["", "引文可定位不等于解释已获得语义支持；期限、条件与例外须由具备相应职责的人员审核。"])
    return "\n".join(lines)


def render_law(law: ParsedLaw, review_status: str) -> str:
    lines = ["# " + _display(law.metadata.law_name), "", "版本：" + _display(law.metadata.version_label),
             "审核状态：" + review_status, "", "效力元数据须人工核验；此页面不构成个案适用结论。"]
    for article in law.articles:
        lines.extend(["", "## " + article.article_label, "", _display(article.text), "",
                      "条款 ID：`" + article.article_id + "`"])
        for span in article.spans:
            lines.append(f"原文：第{span.page_number}页 [{span.char_start}, {span.char_end})；`{span.source_span_id}`")
    return "\n".join(lines)
