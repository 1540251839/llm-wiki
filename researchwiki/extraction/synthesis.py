"""Explicit, cached cross-paper synthesis for Topic pages.

The model never runs during ordinary ingestion/compilation. Claims retain
their contributing paper IDs; a compiler labels them as unverified synthesis.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..config import Config
from ..index.database import Database
from ..llm.client import LLMClient
from ..models import StructuredPaper
from .prompts import answer_language_rules
from .checkpoints import ChunkCheckpoints, digest as checkpoint_digest, safe_response_meta
from ..wiki.manager import normalize_name

SYNTHESIS_SYSTEM = """Create a careful, source-bounded comparison of multiple research papers.
You receive structured extractions, NOT verified full paper contents.
Never add outside facts, new datasets, invented experiments or numeric results.
Return JSON:
{
  "claims": [
    {"text": "a brief comparative statement", "source_ids": ["exact source ID", "exact source ID"]}
  ],
  "open_questions": [
    {"text": "an evidence-based research gap or disagreement", "source_ids": ["exact source ID"]}
  ]
}
Each source_ids array MUST be non-empty and contain only IDs supplied in the input.
Avoid conflating different experimental settings or metrics.
If there is insufficient evidence, return empty arrays.
Do not imply that summaries have been independently verified against original PDFs."""


def topic_key(title: str) -> str:
    return hashlib.sha256(normalize_name(title).encode("utf-8")).hexdigest()[:16]


def source_digest(papers: Iterable[Tuple[str, StructuredPaper]]) -> str:
    pairs = sorted((key, paper.to_dict()) for key, paper in papers)
    value = json.dumps(pairs, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def load_topic_synthesis(
    root: Path,
    title: str,
    papers: Iterable[Tuple[str, StructuredPaper]],
    language: str = "zh-CN",
) -> Optional[Dict[str, Any]]:
    path = root / "data" / "syntheses" / (topic_key(title) + ".json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if (not isinstance(data, dict) or data.get("topic") != normalize_name(title)
            or data.get("source_digest") != source_digest(papers)
            or data.get("language", "zh-CN") != language):
        return None
    return data


def _clean_points(value: Any, valid_source_ids: set[str]) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    accepted = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        claim = str(entry.get("text") or "").strip()
        cited = entry.get("source_ids")
        if not claim or len(claim) > 1500 or not isinstance(cited, list):
            continue
        ids = list(dict.fromkeys(str(v) for v in cited if str(v) in valid_source_ids))
        # Drop uncited or partially invalid source attribution, not just malformed JSON.
        if not ids or len(ids) != len(cited):
            continue
        accepted.append({"text": claim, "source_ids": ids})
    return accepted


def _context_batches(context: List[Dict[str, Any]], budget: int) -> List[List[Dict[str, Any]]]:
    """Keep every field/character, subdividing oversized records explicitly."""
    fragments: List[Dict[str, Any]] = []
    for item in context:
        encoded = json.dumps(item, ensure_ascii=False)
        if len(encoded) + 2 <= budget:
            fragments.append(item)
            continue
        payload = json.dumps({key: value for key, value in item.items() if key not in {"source_id", "title"}}, ensure_ascii=False)
        offset = 0
        while offset < len(payload):
            # Account for escaped strings and metadata in the wire JSON itself.
            end = min(len(payload), offset + max(256, budget // 2))
            fragment = {"source_id": item["source_id"], "title": item["title"],
                        "fragment_start": offset, "structured_fragment": payload[offset:end]}
            while len(json.dumps(fragment, ensure_ascii=False)) + 2 > budget and end > offset:
                end = offset + (end - offset) // 2
                fragment["structured_fragment"] = payload[offset:end]
            if end <= offset:
                raise ValueError("Synthesis source labels exceed input budget")
            fragment["fragment_end"] = end
            # Extra locator digits can push a near-boundary item over its limit.
            while len(json.dumps(fragment, ensure_ascii=False)) + 2 > budget:
                end -= 1
                if end <= offset:
                    raise ValueError("Synthesis fragment metadata exceeds input budget")
                fragment.update({"fragment_end": end, "structured_fragment": payload[offset:end]})
            fragments.append(fragment)
            offset = end
    batches, batch = [], []
    for item in fragments:
        if batch and len(json.dumps(batch + [item], ensure_ascii=False)) > budget:
            batches.append(batch)
            batch = []
        batch.append(item)
    if batch:
        batches.append(batch)
    return batches


def _comparison_windows(batch_points, budget):
    """Mix complete provisional statements from different map batches in bounded windows."""
    if len(batch_points) < 2:
        return []
    # Round-robin keeps a long first batch from monopolising the comparisons.
    notes = []
    seen = set()
    for i in range(max((len(batch) for batch in batch_points), default=0)):
        for batch_no, batch in enumerate(batch_points):
            if i < len(batch):
                point = batch[i]
                key = (point["text"], tuple(sorted(point["source_ids"])))
                if key not in seen:
                    notes.append((batch_no, point))
                    seen.add(key)

    def fits(window):
        return len(json.dumps([p for _, p in window], ensure_ascii=False)) <= budget

    windows = []
    window = []
    for note in notes:
        if not fits([note]):
            continue  # Its full text is still present in the map result.
        if window and not fits(window + [note]):
            windows.append(window)
            tail = window[-1:]
            window = tail if fits(tail + [note]) else []
        window.append(note)
    if window:
        windows.append(window)
    return [w for w in windows if len({i for i, _ in w}) > 1
            and len({sid for _, p in w for sid in p["source_ids"]}) > 1]


def synthesize_topic(config: Config, title: str, llm: Optional[LLMClient] = None,
                     force_refresh: bool = False) -> Dict[str, Any]:
    client = llm or LLMClient(config.llm)
    if not client.enabled:
        raise RuntimeError("跨论文深度汇总需要先配置模型 API Key")
    database = Database(config.db_path)
    try:
        records = database.list_papers(page=1, page_size=100000)["items"]
    finally:
        database.close()
    papers: List[Tuple[str, StructuredPaper]] = []
    for entry in records:
        if entry["status"] != "INDEXED":
            continue
        source_id = str(entry["id"])
        cache = config.root / "data" / "extractions" / (source_id + ".json")
        try:
            item = StructuredPaper.from_dict(json.loads(cache.read_text(encoding="utf-8")))
        except (FileNotFoundError, OSError, ValueError, TypeError):
            continue
        if item.source_hash == source_id and any(normalize_name(t) == normalize_name(title) for t in item.topics):
            papers.append((source_id, item))
    papers.sort(key=lambda item: item[0])
    if len(papers) < 2:
        raise ValueError("当前主题少于两篇论文，无法进行跨论文综合")
    if sum(p.extraction_mode != "basic" for _, p in papers) < 2:
        raise ValueError("请先对至少两篇相关论文进行深度抽取，再生成跨论文综合")

    digest = source_digest(papers)
    context = [{
        "source_id": source_id,
        "title": paper.title,
        "abstract": paper.abstract,
        "abstract_zh": paper.abstract_zh,
        "research_problem": paper.research_problem,
        "methodology": paper.methodology,
        "methods": [method.__dict__ for method in paper.methods],
        "datasets": [dataset.__dict__ for dataset in paper.datasets],
        "experiment_info": paper.experiment_info,
        "findings": paper.findings,
        "limitations": paper.limitations,
        "contributions": paper.contributions,
        "metrics": paper.metrics,
        "claims": paper.claims,
    } for source_id, paper in papers]
    valid = {source_id for source_id, _ in papers}
    try:
        budget = max(512, min(12000, int(config.ingestion.get("max_chunk_chars", 12000))))
    except (TypeError, ValueError):
        budget = 12000
    batches = _context_batches(context, budget)
    claims, questions = [], []
    checkpoints = ChunkCheckpoints(config.root / "data" / "synthesis_checkpoints" / topic_key(title))
    cached = 0
    def sample(batch, phase, instruction):
        nonlocal cached
        system = SYNTHESIS_SYSTEM + answer_language_rules(config.wiki_language) + "\n" + instruction
        user = "Research topic: " + title + "\n\n" + json.dumps(batch, ensure_ascii=False)
        identity = {"stage": "extraction", "operation": "synthesis", "version": "source-batches-2",
                    "phase": phase, "topic": normalize_name(title),
                    "language": config.wiki_language, "system_digest": checkpoint_digest(system),
                    "user_digest": checkpoint_digest(user),
                    "client_type": type(client).__module__ + "." + type(client).__qualname__,
                    "client": {name: getattr(client, name, None) for name in (
                        "provider", "model", "max_output_tokens", "json_max_retries", "max_retries", "timeout_seconds")},
                    "base_url_digest": checkpoint_digest(str(getattr(client, "base_url", "")))}

        def valid_entry(entry):
            payload = entry.get("payload")
            return (entry.get("type") == "result" and isinstance(payload, dict)
                    and isinstance(payload.get("claims", []), list) and isinstance(payload.get("open_questions", []), list))

        entry, _ = checkpoints.read("extraction", identity, valid_entry) if not force_refresh else (None, "miss")
        if entry is not None:
            cached += 1
            return entry["payload"]
        response = client.structured(system, user)
        if not valid_entry({"type": "result", "payload": response}):
            raise ValueError("跨论文总结响应必须包含 JSON 数组")
        checkpoints.write("extraction", identity, {"type": "result", "payload": response,
            "response_meta": safe_response_meta(getattr(client, "last_response_meta", {}))})
        return response

    batch_points = []
    for batch in batches:
        response = sample(batch, "map", "Read all structured fields in this bounded batch, "
                          "including explicit structured_fragment ranges. Only cite papers in this batch.")
        ids = {item["source_id"] for item in batch}
        facts = _clean_points(response.get("claims"), ids)
        claims.extend(facts)
        questions.extend(_clean_points(response.get("open_questions"), ids))
        batch_points.append(facts)

    cross_batches = _comparison_windows(batch_points, budget)
    cross_count = 0
    cross_sources = set()
    for window in cross_batches:
        response = sample([point for _, point in window], "compare", "Compare the attributed provisional observations across papers. "
                          "The source_ids on each observation must travel together. Only return comparisons "
                          "supported by at least two different papers. State any differences in conditions.")
        ids = {source for _, point in window for source in point["source_ids"]}
        for field, accepted in (("claims", claims), ("open_questions", questions)):
            for point in _clean_points(response.get(field), ids):
                # A comparison can only draw from complete input attributions.
                # A response that drops a co-authoring source from a passed-in
                # observation must not count that observation as its support.
                used = set(point["source_ids"])
                from_batches = {}
                for batch_index, input_point in window:
                    mentioned = set(input_point["source_ids"])
                    if mentioned <= used:
                        from_batches.setdefault(batch_index, set()).update(mentioned)
                # Statements confined to one map-batch must retain that scope.
                if (len(from_batches) >= 2 and used == set().union(*from_batches.values())
                        and all(sources < used for sources in from_batches.values())):
                    accepted.append(point)
                    cross_sources.update(used)
                    cross_count += 1

    def unique(points: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return list({json.dumps(point, ensure_ascii=False, sort_keys=True): point for point in points}.values())
    claims, questions = unique(claims), unique(questions)
    if not claims and not questions:
        raise ValueError("模型未产生含有效来源编号的跨论文总结，不保存不可信内容")

    result = {
        "topic": normalize_name(title), "source_ids": sorted(valid),
        "source_digest": digest, "claims": claims, "open_questions": questions,
        "review_status": "needs_review",
        "language": config.wiki_language,
        "batch_count": len(batches) + len(cross_batches), "map_batch_count": len(batches),
        "cross_batch_count": len(cross_batches), "cross_source_ids": sorted(cross_sources), "input_source_ids": sorted(valid),
        "cached_batch_count": cached,
        "comparison_scope": "cross_batch" if cross_count else ("within_batches" if len(batches) > 1 else "all_sources"),
    }
    folder = config.root / "data" / "syntheses"
    folder.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=str(folder), delete=False) as out:
            temporary = Path(out.name)
            json.dump(result, out, ensure_ascii=False, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, folder / (topic_key(title) + ".json"))
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return result


def refine_topic_batches(config, spec, model, run, trace=None, *, force_refresh=False):
    """Map source pairs, resume verified batches, then compare their cited originals."""
    from ..wiki import refine

    owners = spec["contributors"]
    checkpoint = ChunkCheckpoints(refine.cache_dir(config, spec["id"]) / "batches")
    traces, calls, rejected = [], [], 0

    def sample(part, inputs, phase):
        nonlocal rejected
        payload, refs = inputs
        key = {
            "stage": "analysis",
            "phase": phase,
            "input": checkpoint_digest(payload),
            "spans": checkpoint_digest(refs),
            "context": refine.identity(config, part),
        }
        entry = None
        if not force_refresh:
            entry, _ = checkpoint.read(
                "analysis", key, lambda e: isinstance(e.get("items"), list) and bool(e["items"])
            )
        if entry is None:
            details = {} if trace is not None else None
            entry = run(config, part, model, inputs, details)
            calls.extend(entry["calls"])
            checkpoint.write(
                "analysis",
                key,
                {
                    "type": "result",
                    "items": entry["items"],
                    "rejected": entry["rejected"],
                },
            )
            if details is not None:
                traces.append(details)
        rejected += entry["rejected"]
        return entry["items"]

    maps = []
    for start in range(0, len(owners), 2):
        subset = owners[start : start + 2]
        ids = {s.source_id for s, _, _ in subset}
        part = {
            **spec,
            "contributors": subset,
            "claims": [(s, c) for s, c in spec["claims"] if s.source_id in ids],
        }
        try:
            maps.append(sample(part, refine.material(config, part), "map"))
        except refine.NoSupportedItems:
            maps.append([])
    if not any(maps):
        raise refine.NoSupportedItems("主题的所有批次都缺少可核对的综述要点。")

    comparisons = []
    titles = {s.source_id: s.paper.title for s, _, _ in owners}
    groups = {src.source_id: n // 2 for n, (src, _, _) in enumerate(owners)}
    route_maps = [
        [p for p in batch if p["field"] in {"routes", "differences"}] for batch in maps
    ]
    for window in _comparison_windows(route_maps, refine.BUDGET // 2):
        refs, numbers, guides = [], {}, []
        for batch_id, point in window:
            ids = []
            for r in point["refs"]:
                key = refine.ref_key(r)
                if key not in numbers:
                    refs.append(r)
                    numbers[key] = len(refs)
                ids.append(numbers[key])
            guides.append({"group": batch_id + 1, "text": point["text"], "refs": ids})
        data = {
            "title": spec["title"],
            "type": "topic",
            "language": config.wiki_language,
            "fields": ["differences"],
            "phase": "Return at most three direct two-study contrasts. EVERY item MUST compare one route from "
            "group 1 with a route from another group (or any two DIFFERENT group numbers), "
            "naming both studies or models. Cite at least one original from EACH group in each item.",
            "guides": guides,
            "originals": [
                {
                    "id": i,
                    "group": groups[r["source_id"]] + 1,
                    "paper": titles[r["source_id"]],
                    "section": r["section"],
                    "text": r["evidence_text"],
                }
                for i, r in enumerate(refs, 1)
            ],
        }
        if len(refine.wire(data)) > refine.BUDGET:
            continue
        # A legitimate comparison may find no cross-paper difference.
        try:
            cross = sample(spec, (data, refs), "compare")
        except refine.NoSupportedItems:
            continue
        comparisons.extend(
            p
            for p in cross
            if p["field"] == "differences"
            and len({groups[s] for s in p["source_ids"]}) > 1
        )

    seen = set()
    reviewed = []
    for p in [*comparisons, *(p for batch in maps for p in batch)]:
        key = (p["field"], p["text"], tuple(sorted(p["source_ids"])))
        if key not in seen:
            reviewed.append(p)
            seen.add(key)
    if trace is not None:
        trace.update(batches=traces)
    return {
        "items": reviewed,
        "rejected": rejected,
        "calls": calls,
        "source_batches": len(maps),
        "cross_items": len(comparisons),
    }


def synthesize_compiled_topic(config, title):
    """Use the same verified article and cache as the interactive Wiki reader."""
    from ..compilation import CompilationService

    service = CompilationService(config)
    page = next(
        (
            p
            for p in service.manifest().get("pages", [])
            if p["type"] == "topic"
            and normalize_name(p["title"]) == normalize_name(title)
        ),
        None,
    )
    if page is None:
        raise ValueError("找不到当前主题页面，请先编译 Wiki。")
    article = service.refresh_article(page["id"], LLMClient(config.llm))
    return {
        "claims": [p for p in article["items"] if p["field"] != "open_questions"],
        "open_questions": [
            p for p in article["items"] if p["field"] == "open_questions"
        ],
        "review_status": "derived_attribution",
        "status": article["status"],
    }
