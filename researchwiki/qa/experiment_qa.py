"""Answer cross-paper measurement comparisons using selected, located PDF cells."""
from __future__ import annotations

import re
from ..extraction.experiments import extract_tables
from ..graph.experiment_comparison import compare_measurements
from ..index.database import Database
from ..parsing.tables import METRICS
from .retrieval import named_paper_scope
from .verification import CITATION, normalize_answer_citations


_COMPARE = re.compile(r"比较|对比|可比|相比|分别|排名|孰优|差异|差值|哪个更|是否相同|有何不同|各是多少|哪(?:个|篇|种|一).{0,9}(?:高|低|好|优)|"
                      r"\b(?:compar\w*|versus|vs\.?|rank\w*|higher|lower|best|difference|outperform\w*|respectively)\b", re.I)
_MEASUREMENT = re.compile(r"实验(?:结果|条件|表现|记录)|实验表格|数值|得分|指标|准确率|召回率|精确率|"
                          r"\b(?:metrics?|scores?|measurements?|performance|experimental results?)\b", re.I)
_METRIC_NAMES = {alias.casefold(): name for name, aliases in METRICS.items() for alias in aliases}
_METRIC_NAMES.update({"准确率": "accuracy", "精确率": "precision", "召回率": "recall",
                      "宏平均f1": "macro-F1", "微平均f1": "micro-F1", "加权f1": "weighted-F1"})
_METRIC = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(s) for s in sorted(_METRIC_NAMES, key=len, reverse=True))
                     + r")(?![a-z0-9])", re.I)
_CELL_ID = re.compile(r"(?<![a-f0-9])[a-f0-9]{24}-\d+-\d+(?!\d)")
_CATEGORIES = {"main": ("主实验", "main results"), "ablation": ("消融", "ablation"),
               "robustness": ("鲁棒性实验", "robustness experiment"), "sensitivity": ("敏感性实验", "sensitivity experiment")}
_FIELDS = {"task": "任务", "dataset": "数据集", "dataset_version": "数据版本", "split": "划分",
           "metric": "指标", "unit": "单位", "protocol": "评估协议", "aggregation": "聚合方式",
           "backbone": "骨干网络", "seed_count": "种子数", "experiment_type": "实验类型",
           "header_context": "列标题", "notes": "脚注", "row_qualifiers": "行限定条件", "verified_cell": "单元格位置"}
_STATUS = {"strict": "严格可比", "partial": "部分可比", "incomparable": "不可直接比较", "unknown": "可比条件未知"}


# Descriptive comparisons are not requests to select a physical score cell.
# A metric name may occur in a protocol question; it does not override a
# request to explain conditions unless the user explicitly requests numbers.
_PROTOCOL = re.compile(
    r"实验(?:条件|设置|协议|设计|流程)|评估(?:协议|设置|方式|方法)|训练(?:与|和|及|、)?测试|"
    r"训练(?:设置|协议|方式|粒度)|测试(?:设置|协议|方式|粒度)|数据(?:集)?划分|标注(?:粒度|方式|规则)|"
    r"\b(?:experimental (?:conditions?|settings?|protocols?|design)|"
    r"(?:evaluation|training|testing|annotation) (?:protocols?|settings?|procedures?|granularit\w*|units?)|"
    r"(?:train(?:ing)?\s+(?:and|versus|vs\.?)\s+test(?:ing)?)|data(?:set)? splits?)\b", re.I)
_EXPLICIT_NUMBER = re.compile(
    r"数值|分数|得分|各是多少|分别是多少|相差多少|差值|排名|孰优|哪个更高|哪个更低|"
    r"\b(?:numerical values?|scores?|how (?:much|many)|rank\w*|higher|lower|outperform\w*)\b", re.I)


def explicit_experiment_selection(question, experiment_ids=None):
    return bool(experiment_ids or _CELL_ID.search(question))


def is_experiment_question(question, experiment_ids=None):
    if explicit_experiment_selection(question, experiment_ids):
        return True
    if _PROTOCOL.search(question) and not _EXPLICIT_NUMBER.search(question):
        return False
    return bool(_COMPARE.search(question) and (_MEASUREMENT.search(question) or _METRIC.search(question)))


def _mentions(query, value):
    if not value:
        return False
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(str(value)) + r"(?![a-z0-9])", query, re.I))


def _selectors(query, records):
    metrics = {_METRIC_NAMES[m.group().casefold()] for m in _METRIC.finditer(query)}
    fields = {}
    for key in ("dataset", "split", "method_name", "method_variant"):
        fields[key] = {r[key] for r in records if r.get(key) and _mentions(query, r[key])}
    # A missing requested metric/dataset must not silently select the only
    # available row from a different experiment.
    for pattern in (r"(?:数据集|dataset)\s*[:=：]\s*([A-Za-z][A-Za-z0-9_.-]*)",
                    r"(?:在|针对)\s*([A-Za-z][A-Za-z0-9_.-]*)\s*(?:数据集|上)",
                    r"\bon (?:the )?([A-Za-z][A-Za-z0-9_.-]*) dataset\b"):
        fields["dataset"].update(re.findall(pattern, query, re.I))
    fields["method_name"].update(re.findall(r"(?:模型|方法|method|model)\s*[:=：]\s*([a-z][a-z0-9_.-]*)", query, re.I))
    fields["method_name"].update(re.findall(r"\bModel[-_][A-Za-z0-9_-]+", query, re.I))
    for name, alias in (("Weibo", "微博"), ("Twitter", "推特"), ("PHEME", "PHEME")):
        if alias.casefold() in query.casefold() or _mentions(query, name):
            fields["dataset"].add(name)
    fields["experiment_type"] = {name for name, words in _CATEGORIES.items()
                                 if any(word.casefold() in query.casefold() for word in words)}
    fields["metric"] = metrics
    return {k: {str(v).casefold() for v in vs} for k, vs in fields.items() if vs}


def _summary(record):
    ref = record["evidence_refs"][0]
    return {**{key: record.get(key) for key in ("experiment_id", "method_name", "method_variant", "metric", "dataset",
                                                "split", "experiment_type", "value", "unit", "seed_count", "dataset_version", "task")},
            **{key: ref[key] for key in ("page", "row", "column", "table_id", "headers")},
            "qualifiers": record["evaluation_protocol"].get("row_qualifiers", {}),
            "evaluation_protocol": record["evaluation_protocol"]}


def _result(answer, mode, reason, details, sources=(), checks=()):
    return {"answer": answer, "mode": mode, "reason": reason, "provider": None, "model": None, "fallback_reason": None,
            "sources": list(sources), "checks": list(checks), "claims": [], "experiment_comparison": details,
            "context": {"pages_retrieved": len(details["candidates"]), "pages_included": len(sources), "used_chars": 0},
            "citations": {"valid": True, "used": sorted({i for c in checks for i in c["citation_indices"]}), "invalid": []}}


def _get_papers(config, db, ids):
    papers = []
    for sid in ids:
        paper = db.get_paper(sid)
        source = db.get_source(sid)
        if not paper or not source or source["deleted_at"] or paper["status"] == "DELETED":
            raise ValueError("所选论文已经失效，请重新选择。")
        path = (config.root / str(source.get("raw_path") or "")).resolve()
        if not path.is_file() or not path.is_relative_to((config.root / "raw" / "papers").resolve()):
            raise ValueError("所选论文的原件当前不可用。")
        if path.suffix.lower() != ".pdf":
            raise ValueError("实验比较需要 PDF 原件。")
        cache = extract_tables(config.root, path, sid)
        records = [r for r in cache["records"] if r["verification_status"] == "located" and r["source_id"] == sid]
        authors = paper.get("authors") or []
        surname = authors[0].split()[-1] if authors and authors[0].strip() else ""
        papers.append({"source_id": sid, "title": paper["title"], "surname": surname, "records": records})
    return papers


def _paper_clauses(query, papers):
    """Keep constraints in a distinctly named paper's clause with that paper."""
    clauses = re.split(r"[;；，,\n]", query)
    scoped = {}
    for p in papers:
        aliases = [p["title"]]
        last = p.get("surname")
        if last and sum(other.get("surname") == last for other in papers) == 1:
            aliases.append(last)
        scoped[p["source_id"]] = {i for i, clause in enumerate(clauses) if any(_mentions(clause, a) for a in aliases)}
    result = {}
    for sid, indices in scoped.items():
        others = set.union(set(), *(v for k, v in scoped.items() if k != sid))
        target = indices - others
        if target and not indices & others:
            result[sid] = " ".join(clauses[i] for i in sorted(target))
    return result


def _class_filter(query, record):
    requested = set(re.findall(r"(?:类别|[Cc]lass)\s*[:：=]?\s*([A-Z])(?![A-Za-z])", query))
    requested.update(re.findall(r"(?<![A-Za-z])([A-Z])\s*类", query))
    # Translate a class name only when the source table explicitly defines its symbol.
    names = re.findall(r"(非谣言|假谣言|真谣言|谣言)类", query)
    caption = record["evidence_refs"][0].get("caption", "")
    meanings = {"非谣言": "non[- ]rumou?r", "假谣言": "false rumou?r", "真谣言": "true rumou?r", "谣言": "rumou?r"}
    for name in names:
        found = re.findall(r"\b([A-Z])\s*[:=]\s*" + meanings[name] + r"\b", caption, re.I)
        if not found:
            return False
        requested.update(found)
    qualifiers = record["evaluation_protocol"].get("row_qualifiers") or {}
    return not requested or any(str(v).upper() in requested for k, v in qualifiers.items() if k.casefold() in {"class", "类别"})


def _compare(papers, query, explicit, details):
    records = [r for p in papers for r in p["records"]]
    mentioned = set(_CELL_ID.findall(query))
    available = {r["experiment_id"] for r in records}
    if mentioned - available:
        return _result("指定的实验单元格已失效或不在所选论文中，请重新选择。", "clarification", "invalid_experiment_id", details)
    selections = {}
    clauses = _paper_clauses(query, papers)
    for paper in papers:
        sid, title = paper["source_id"], paper["title"]
        text = clauses.get(sid, query)
        for p in papers:
            text = re.sub(re.escape(p["title"]), " ", text, flags=re.I) if p["title"] else text
        constraints = _selectors(text, records)
        choices = [r for r in paper["records"] if _class_filter(text, r) and
                   all(str(r.get(key) or "").casefold() in vs for key, vs in constraints.items())]
        own_ids = {r["experiment_id"] for r in paper["records"]}
        pinned = ({explicit[sid]} if sid in explicit else set()) | (mentioned & own_ids)
        if pinned:
            choices = [r for r in choices if r["experiment_id"] in pinned]
            if len(pinned) != 1 or len(choices) != 1:
                return _result("所选单元格与论文、指标或划分要求不一致，请重新选择。", "clarification",
                               "invalid_experiment_id", details)
        details["candidate_counts"][sid] = len(choices)
        details["candidates"][sid] = [dict(_summary(r), title=title) for r in choices[:24]]
        if len(choices) == 1:
            selections[sid] = choices[0]
            details["selected"][sid] = choices[0]["experiment_id"]
    if len(selections) != len(papers):
        missing = [p["title"] for p in papers if not details["candidate_counts"][p["source_id"]]]
        if missing:
            return _result("以下论文缺少满足所问条件且能定位到原表的实验记录：" + "、".join(missing)
                           + "。可在资料详情核对“结构化实验与原文表格”，或调整指标和划分。",
                           "no_evidence", "no_matching_experiments", details)
        return _result("部分论文有多个符合条件的实验单元格。请为每篇论文指定方法、指标、划分或实验记录编号后比较。",
                       "clarification", "ambiguous_experiments", details)
    compare = compare_measurements(papers, details["selected"])
    details.update({k: compare[k] for k in ("comparisons", "ranking", "ranking_groups")})
    lines, sources, checks = [], [], []
    def report(sentence, refs, kind):
        sentence = CITATION.sub(r"〔原文编号 \1〕", normalize_answer_citations(sentence))
        lines.append(sentence + " " + "".join(f"[{i}]" for i in refs) + "。")
        checks.append({"statement": sentence, "citation_indices": refs, "citation_exists": True, "source_located": True,
                       "status": "supported", "numerical_check": "matched" if kind == "verified_cell" else "not_applicable",
                       "semantic_check": kind})
    numbers = {p["source_id"]: i for i, p in enumerate(papers, 1)}
    for paper in papers:
        sid, title = paper["source_id"], paper["title"]
        r = selections[sid]
        ref = r["evidence_refs"][0]
        n = numbers[sid]
        span = {**ref, "source_id": sid, "source_hash_verified": True, "verification_status": "located",
                "name": title, "page_number": ref["page"], "evidence_text": ref["quote"],
                "locator": f'table:{ref["table_id"]}#row={ref["row"]}&column={ref["column"]}'}
        sources.append({"citation_index": n, "title": title, "type": "experiment_cell", "evidence_type": "experiment_cell",
                        "verification_status": "located", "retrieval_key": "cell:" + sid + ":" + r["experiment_id"],
                        "retrieval_signals": ["experiment_table"], "experiment_id": r["experiment_id"],
                        "measurement": _summary(r), "provenance": [span]})
        conditions = [str(r[f]) for f in ("dataset", "split") if r.get(f)]
        conditions.extend(f"{k} = {v}" for k, v in r["evaluation_protocol"].get("row_qualifiers", {}).items())
        data = "、".join(conditions)
        score = ref["quote"] + ("%" if r["unit"] == "percent" and "%" not in ref["quote"] else "")
        report(f"《{title}》中 {r['method_name']} 的 {r['metric']} 为 {score}" + (f"（{data}）" if data else ""),
               [n], "verified_cell")
    for pair in compare["comparisons"]:
        explanation = [_STATUS[pair["status"]]]
        for key, label in (("different", "不同项"), ("missing", "缺少条件")):
            if pair[key]:
                explanation.append(label + "：" + "、".join(_FIELDS.get(k, k) for k in pair[key]))
        report("；".join(explanation), [numbers[pair["left"]], numbers[pair["right"]]], "comparison_rules")
    if compare["ranking_groups"]:
        ranked = ["、".join(selections[sid]["method_name"] + f"（来源 {numbers[sid]}）" for sid in g["source_ids"])
                  + (" 并列" if len(g["source_ids"]) > 1 else "") for g in compare["ranking_groups"]]
        report("按上述同条件报告值排名：" + "，随后是 ".join(ranked), list(numbers.values()), "comparison_rules")
    return _result("\n\n".join(lines), "experiment_comparison", "verified_experiment_comparison", details, sources, checks)


def experiment_answer(config, question, *, source_ids=None, experiment_ids=None, history=()):
    """Return a deterministic, cited result or None for ordinary research questions."""
    if not is_experiment_question(question, experiment_ids):
        return None
    details = {"selected": {}, "candidates": {}, "candidate_counts": {}}
    explicit = dict(experiment_ids or {})
    scope = list(dict.fromkeys(source_ids or []))
    cross_paper = re.search(r"两篇|跨论文|这几篇|across papers|two papers", question, re.I)
    if len(scope) == 1 and not (explicit or cross_paper or _CELL_ID.search(question)):
        return None  # Within-paper comparisons follow the normal evidence pipeline.
    if not config.db_path.exists():
        return _result("请先导入用于比较的论文。", "no_evidence", "no_experiment_sources", details)
    db = Database(config.db_path, readonly=True)
    try:
        named, _ = named_paper_scope(db, question)
        if not named and not scope and not explicit:
            for turn in reversed(history or []):
                named, _ = named_paper_scope(db, str(turn.get("question") or ""))
                if named:
                    break
        ids = scope if source_ids is not None else sorted(named or explicit.keys())
        if named and source_ids is not None:
            ids = [sid for sid in ids if sid in named]
        if set(explicit) - set(ids):
            return _result("指定的实验超出了本轮论文范围。", "clarification", "experiment_scope_mismatch", details)
        if not 2 <= len(ids) <= 12:
            return _result("请在论文范围中选择 2 至 12 篇要比较的论文，或在问题中写出论文全名，并说明指标和划分。",
                           "clarification", "select_experiment_sources", details)
        try:
            papers = _get_papers(config, db, ids)
        except (OSError, RuntimeError, ValueError):
            return _result("所选论文原件当前无法核对，请在资料详情检查文件。", "no_evidence", "invalid_experiment_source", details)
    finally:
        db.close()
    return _compare(papers, question, explicit, details)
