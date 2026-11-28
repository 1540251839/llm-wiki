"""Bounded query planning inspired by TrustRAG, independently implemented.

The default is an honest deterministic baseline, not a trained legal classifier.
An optional server-owned planner may supply intents, but may not manufacture facts.
"""
from __future__ import annotations

from datetime import date
import re
from typing import Callable, Optional

from ..retrieval.article_exact import extract_article_labels
from ..schema import LegalQueryPlan, RetrievalTask

_PROCEDURES = ("暂缓执行行政拘留", "口头传唤", "强制传唤", "刑事拘留", "行政拘留", "取保候审", "监视居住", "传唤", "逮捕", "扣押", "检查", "辨认", "回避", "受案", "立案")
_CASE = re.compile(r"(?:类似|相似|相关|典型|指导|参考|检索|查询|查找|有没有|有无|找|搜).{0,8}(?:案例|判例|类案)|(?:案例|判例|类案).{0,6}(?:检索|查询|参考)")
_NO_CASE = re.compile(r"(?:不要|无需|不用|不需要|不查|不找).{0,8}(?:案例|判例|类案)")
_DATE = re.compile(r"(?:截至|案发(?:时间)?(?:是|为|于)?|发生(?:时间)?(?:在|是|为|于)?|按|以)\s*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})日?")
_LAW_HINTS = ("中华人民共和国刑事诉讼法", "中华人民共和国行政处罚法", "中华人民共和国治安管理处罚法", "中华人民共和国刑法", "刑事诉讼法", "治安管理处罚法", "行政处罚法", "刑法")


def analyze(query: str, *, as_of: Optional[date] = None,
            planner: Optional[Callable[[str, dict], dict]] = None) -> LegalQueryPlan:
    if not isinstance(query, str) or not query.strip() or len(query) > 12000:
        raise ValueError("query must contain 1..12000 characters")
    law_names = list(dict.fromkeys(re.findall(r"《([^》]{1,200})》", query)))
    for name in _LAW_HINTS:
        if name in query and not any(name in value for value in law_names):
            law_names.append(name)
    procedures = []
    for name in _PROCEDURES:
        if name in query and not any(name in value for value in procedures):
            procedures.append(name)
    criminal = bool(re.search(r"刑事|犯罪嫌疑人|取保候审|逮捕", query))
    administrative = bool(re.search(r"行政|治安案件|违反治安管理", query))
    domain = "criminal" if criminal and not administrative else "administrative" if administrative and not criminal else "unknown"
    intents = []
    if law_names or extract_article_labels(query):
        intents.append("law_query")
    if procedures or re.search(r"程序|手续|审批|期限|通知家属|办理要求", query):
        intents.append("procedure_query")
    if _CASE.search(query) and not _NO_CASE.search(query):
        intents.append("case_retrieval")
    if re.search(r"本案|该案|案情|这种情况|这个情况|是否构成|是否合法|有哪些错误|存在哪些错误", query):
        intents.append("scenario_analysis")
    intents = intents or ["law_query"]
    missing, warnings = [], ["意图与涉嫌行为仅用于检索；不构成法律认定。"]
    date_match = _DATE.search(query)
    parsed_date = None
    if date_match:
        try:
            parsed_date = date(*(int(value) for value in date_match.groups()))
        except ValueError:
            missing.append("请核实事项发生的具体日期。")
    if as_of and parsed_date and as_of != parsed_date:
        raise ValueError("as_of conflicts with the explicit date in query")
    as_of = as_of or parsed_date
    if domain == "unknown" and "procedure_query" in intents:
        missing.append("请明确咨询刑事程序、行政程序，还是比较两者。")
    if "口头传唤" in procedures and not re.search(r"现场|当场|巡逻|执勤|接到举报", query):
        missing.append("请说明有关人员是如何被发现的；该信息可能影响适用条件检索。")
    entities = {"law_names": law_names, "article_labels": extract_article_labels(query),
                "procedures": procedures, "case_domain": domain,
                "suspected_behavior": [{"text": term, "status": "hypothesis"}
                                       for term in ("涉嫌盗窃", "涉嫌诈骗", "涉嫌抢劫", "涉嫌故意伤害") if term in query]}
    collections = []
    if "procedure_query" in intents:
        collections.extend(["procedure", "law"])
    if "law_query" in intents or "scenario_analysis" in intents:
        if "law" not in collections:
            collections.append("law")
    if "case_retrieval" in intents:
        collections.append("case")
    filters = {"review_status": "approved"}
    if as_of:
        filters["as_of"] = as_of.isoformat()
    plan = LegalQueryPlan(original_query=query, intents=intents, entities=entities, as_of=as_of,
                          missing_facts=missing[:2], warnings=warnings,
                          tasks=[RetrievalTask(collection=name, query=query, hard_filters=filters, priority=i+1)
                                 for i, name in enumerate(collections)])
    if planner is None:
        return plan
    # The callback is supplied by trusted server code; it is never a request parameter.
    try:
        generated = LegalQueryPlan.model_validate(planner(query, plan.model_dump(mode="json")))
        if generated.original_query != query or generated.as_of != plan.as_of or generated.entities != plan.entities:
            raise ValueError("model changed grounded facts or date")
        if generated.missing_facts != plan.missing_facts:
            raise ValueError("ungrounded follow-up questions")
        if generated.intents != plan.intents or generated.tasks != plan.tasks:
            # Until a reviewed domain query-expansion policy exists, no generated rewrite is released.
            raise ValueError("unreviewed route or rewrite")
        return generated.model_copy(update={"planner": "validated_model", "warnings": plan.warnings})
    except Exception:
        return plan.model_copy(update={"planner": "rules_fallback",
                                       "warnings": plan.warnings + ["模型计划未通过保守契约检查，已回退原始问题检索。"]})
