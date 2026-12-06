"""Deterministic compilation of cached paper extractions into a traceable Wiki.

This service never calls a model or modifies a source file.  The manifest is the
machine contract; run reports and the maintenance log carry volatile timestamps.
Existing files are adopted only when their generated section can be reproduced
by the old Wiki writer.  Personal notes never belong to the compiler.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .config import Config
from .extraction.catalog import load_catalog
from .extraction.synthesis import load_topic_synthesis
from .extraction.quality import QualityGateError, assess_paper
from .extraction.document_knowledge import (
    validated_document_aliases, resolve_paper_entity, page_entity_spellings,
)
from .index.database import Database
from .models import METHOD_CATEGORY_LABELS, ParsedDocument, StructuredPaper
from .parsing.registry import parse_for_paper, document_parser_identity
from .wiki.entities import ENTITY_TYPES, load_entity_registry
from .wiki.automatic_merges import project_automatic_merges
from .wiki.topic_comparison import render_comparison
from .wiki.routing import catalog_headings, method_category_metadata, select_wiki_entities
from .wiki import refine
from .wiki.applications import grouped_details, render_studies
from .wiki.attribution import EntityNames, entity_definition, research_limitation
from .extraction.evidence import DETAIL_FIELDS, clean_reading_text
from .wiki import synthesis as knowledge
from .wiki.markup import evidence_citation, literal_text, page_link
from .wiki.manager import (
    NOTE_END, NOTE_START, WikiManager, normalize_name, parse_frontmatter, slugify,
    wiki_links,
)


COMPILER = "researchwiki.compiler.v2"
LEGACY_COMPILER = "researchwiki.compiler.v1"
SCHEMA_VERSION = 2


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _digest(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class _Source:
    source_id: str
    paper: StructuredPaper
    raw: Path
    raw_path: str
    document: ParsedDocument
    extraction_hash: str
    claims: Dict[str, Any]
    has_catalog_headings: bool = False
    catalog_doi: str = ""
    entity_aliases: tuple = ()

    def resolve_entity(self, registry, kind, name):
        return resolve_paper_entity(registry, self.entity_aliases, kind, name)


class CompilationService:
    def __init__(self, config: Config, database: Optional[Database] = None):
        self.config = config
        self.database = database
        self.wiki = WikiManager(config.wiki_root)
        self.state_dir = config.root / "data" / "compilation"
        self.manifest_path = config.wiki_root / "manifest.json"
        self.entities = load_entity_registry(config.root, wiki_root=config.wiki_root)

    def _relative(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.config.root.resolve()).as_posix()
        except ValueError:
            return path.name

    def manifest(self) -> Dict[str, Any]:
        if not self.manifest_path.exists():
            return {}
        try:
            value = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def history(self, limit: int = 20) -> List[Dict[str, Any]]:
        reports = []
        for path in sorted((self.state_dir / "runs").glob("*.json"), reverse=True):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(value, dict):
                    reports.append(value)
            except (OSError, ValueError):
                continue
            if len(reports) >= max(1, min(limit, 100)):
                break
        return reports

    def _records(self) -> List[Dict[str, Any]]:
        if self.database is not None:
            return self.database.list_papers(page_size=100000)["items"]
        db = Database(self.config.db_path)
        try:
            return db.list_papers(page_size=100000)["items"]
        finally:
            db.close()

    def _sources(self, *, claim_report: bool = False, source_ids=None) -> Tuple[List[_Source], List[Dict[str, Any]], List[Dict[str, Any]]]:
        sources, inventory, diagnostics = [], [], []
        for record in sorted(self._records(), key=lambda item: str(item["id"])):
            source_id = str(record["id"])
            if source_ids is not None and source_id not in source_ids:
                continue
            item = {"source_id": source_id, "title": str(record["title"]), "ready": False}
            inventory.append(item)
            extraction = self.config.root / "data" / "extractions" / (source_id + ".json")
            raw = Path(str(record.get("raw_path") or ""))
            if not raw.is_absolute():
                raw = self.config.root / raw
            item["raw_path"] = self._relative(raw)
            try:
                if not extraction.is_file():
                    item["reason"] = "尚无结构化抽取缓存，请先完成资料导入。"
                    diagnostics.append({"severity": "warning", "code": "missing_extraction", "source_id": source_id, "message": item["reason"]})
                    continue
                if not raw.is_file():
                    raise ValueError("原始资料副本不存在，不能验证来源。")
                if _file_hash(raw) != source_id:
                    raise ValueError("原始资料哈希与登记身份不一致，已停止编译。")
                payload = json.loads(extraction.read_text(encoding="utf-8"))
                if not isinstance(payload, dict) or not str(payload.get("title") or "").strip():
                    raise ValueError("结构化抽取缓存缺少有效标题。")
                if str(payload.get("source_hash") or "") != source_id:
                    raise ValueError("结构化抽取缓存与来源哈希不匹配。")
                paper = StructuredPaper.from_dict(payload)
                quality = assess_paper(paper)
                if not quality["allowed"] and paper.extraction_mode != "basic":
                    item.update(reason="结构化缓存未通过质量门禁，已隔离其历史生成页面。", isolated=True, quality=quality)
                    diagnostics.append({"severity": "warning", "code": "source_quality", "source_id": source_id,
                                        "message": item["reason"], "issues": quality.get("issues", [])})
                    continue
                item["quality"] = quality
                for issue in quality.get("issues", []):
                    if issue.get("severity") == "warning":
                        diagnostics.append({"severity": "warning", "code": "source_quality_warning", "source_id": source_id,
                                            "message": issue.get("message", "结构化缓存尚不完整。"), "quality_code": issue.get("code")})
                document = parse_for_paper(raw, paper)
                if not any(page.text.strip() for page in document.pages) and paper.extraction_mode != "basic":
                    raise ValueError("原始资料没有可定位的文本，请先处理 OCR。")
                # Absolute input paths are runtime details, not content identity.
                stable_payload = dict(payload)
                stable_payload.pop("source_path", None)
                claims_path = self.config.root / "data" / "claims" / (source_id + ".json")
                existing = None
                if claims_path.is_file():
                    try:
                        existing = json.loads(claims_path.read_text(encoding="utf-8"))
                        if (not isinstance(existing, dict) or existing.get("source_id") != source_id or
                                not isinstance(existing.get("claims", []), list)):
                            raise ValueError("无效 Claim bundle")
                    except (OSError, ValueError):
                        existing = None
                        diagnostics.append({"severity": "warning", "code": "claims_cache_invalid", "source_id": source_id,
                                            "message": "Claim 缓存无法读取，已从抽取记录重新核验。"})
                # Cached status is not trust: verify again against the immutable
                # source, with human decisions bound by the verifier to digests.
                from .verification import verify_paper
                bundle = verify_paper(paper, document, source_id, existing=existing)
                if existing and (claim_report or existing.get("verifier_version") != bundle["verifier_version"]):
                    from .verification.revalidation import revalidation_report
                    item["claim_revalidation"] = revalidation_report(existing, bundle)
                headings = {}
                record = load_catalog(self.config.root, source_id, paper.title)
                bibliography = paper.extraction_meta.get("bibliographic")
                publisher = bibliography.get("publisher") if isinstance(bibliography, dict) else None
                doi = ""
                if record and isinstance(publisher, dict) and all(
                    publisher.get(key) == record.get(key) for key in ("source_hash", "url", "doi")
                ):
                    doi = record.get("doi") or ""
                if doi:
                    stable_payload["catalog_doi"] = doi
                if paper.extraction_mode == "basic":
                    bundle["claims"] = []
                    headings = catalog_headings(record, document)
                    if headings:
                        # Apply catalog terms only to this navigation projection.
                        # The extraction cache and verifier still see the original basic card.
                        paper = replace(paper, **headings)
                        stable_payload["catalog_headings"] = {
                            kind: [term if isinstance(term, str) else term.name for term in terms]
                            for kind, terms in headings.items()
                        }
                source = _Source(source_id, paper, raw, item["raw_path"], document,
                                 _digest(stable_payload), bundle, bool(headings), doi,
                                 validated_document_aliases(paper, document))
                supported = self._verified_claims(source, diagnostics)
                item.update(title=paper.title, ready=True, evidence_pages=len(document.pages),
                            supported_claims=len(supported), pending_claims=len(bundle.get("claims", [])) - len(supported),
                            reason="缓存与原件哈希验证通过；具体事实仅使用已核验 Claim。")
                sources.append(source)
            except QualityGateError as exc:
                item.update(reason=str(exc), isolated=True, quality=exc.quality)
                diagnostics.append({"severity": "warning", "code": "source_quality", "source_id": source_id,
                                    "message": str(exc), "issues": exc.issues})
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                item["reason"] = str(exc)
                diagnostics.append({"severity": "error", "code": "source_integrity", "source_id": source_id, "message": str(exc)})
        return sources, inventory, diagnostics

    @staticmethod
    def _evidence(source: _Source, terms: List[str]) -> Dict[str, Any]:
        """Return an exact excerpt; a fallback is never presented as a claim match."""
        selected = None
        for term in terms:
            if len(term.strip()) < 3:
                continue
            pattern = re.compile(r"\s+".join(re.escape(part) for part in term.split()), re.I)
            for page in source.document.pages:
                match = pattern.search(page.text)
                if match:
                    selected = (page, max(0, match.start() - 100), "keyword_hit")
                    break
            if selected:
                break
        if selected is None:
            selected = (next(page for page in source.document.pages if page.text.strip()), 0, "source_excerpt_fallback")
        page, start, confidence = selected
        end = min(len(page.text), start + 680)
        while start < end and page.text[start].isspace():
            start += 1
        while end > start and page.text[end - 1].isspace():
            end -= 1
        paragraph = len(re.findall(r"\n\s*\n", page.text[:start])) + 1
        return {
            **document_parser_identity(source.document),
            "source_id": source.source_id, "source_path": source.raw_path,
            "page_number": page.number, "paragraph": paragraph,
            "char_start": start, "char_end": end,
            "locator": f"page:{page.number}#chars={start}-{end}",
            "evidence_text": page.text[start:end], "confidence": confidence,
        }

    @staticmethod
    def _verified_claims(source: _Source, diagnostics: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        """Require both the verifier's decision and the exact current raw span."""
        if source.paper.extraction_mode == "basic":
            return []
        result = []
        for claim in source.claims.get("claims", []):
            if not isinstance(claim, dict):
                continue
            verification = claim.get("verification") or {}
            evidence = claim.get("evidence") or {}
            quote = str(evidence.get("quote") or "")
            valid = (verification.get("status") == "supported" and bool(str(claim.get("claim_id") or "").strip())
                     and bool(str(claim.get("statement") or "").strip()))
            try:
                page = next(page for page in source.document.pages if page.number == int(evidence.get("page_number")))
                start, end = int(evidence.get("char_start")), int(evidence.get("char_end"))
                valid = valid and evidence.get("source_id") == source.source_id and bool(quote.strip())
                valid = valid and 0 <= start < end <= len(page.text) and page.text[start:end] == quote
            except (StopIteration, TypeError, ValueError):
                valid = False
            if valid:
                result.append(claim)
            elif diagnostics is not None:
                diagnostics.append({"severity": "warning", "code": "claim_quarantined", "source_id": source.source_id,
                                    "claim_id": claim.get("claim_id"), "verification_status": verification.get("status", "pending_review"),
                                    "message": str(verification.get("reason") or "该 Claim 未获原文精确证据支持，已从正文与实体页面隔离。")})
        return sorted(result, key=lambda claim: str(claim.get("claim_id") or ""))

    def _specs(self, sources: List[_Source]) -> List[Dict[str, Any]]:
        """Route facts to their Paper and publish selected shared entity views."""
        specs: Dict[str, Dict[str, Any]] = {}
        shared = Counter()
        name_indexes = {}
        for source in sources:
            ids=set()
            for kind, mentions in (("method",source.paper.methods),("dataset",source.paper.datasets),("topic",source.paper.topics)):
                for item in mentions:
                    name=item if isinstance(item,str) else item.name
                    if str(name).strip():
                        ids.add(source.resolve_entity(self.entities,kind,name)["canonical_id"])
            shared.update(ids)
        for source in sources:
            paper = source.paper
            claims = self._verified_claims(source)
            names = EntityNames(source, self.entities, claims)
            name_indexes[source.source_id] = names
            paper_id = "paper:" + source.source_id
            specs[paper_id] = {"id": paper_id, "type": "paper", "title": paper.title,
                               "contributors": [(source, "", "")],
                               "claims": [(source, claim) for claim in claims]}
            # Page density only controls the navigation/aggregation projection.
            # All verified facts remain on their originating Paper page.
            selected = select_wiki_entities(
                paper, claims, lambda kind, name: source.resolve_entity(self.entities, kind, name),
                self.config.wiki_granularity, shared
            )
            if paper.extraction_mode != "basic" or source.has_catalog_headings:
                for kind, values in (("method", paper.methods), ("dataset", paper.datasets), ("topic", paper.topics)):
                    for original in values:
                        name = original if isinstance(original, str) else original.name
                        if not str(name).strip():
                            continue
                        entity = source.resolve_entity(self.entities, kind, name)
                        if entity["canonical_id"] not in selected:
                            continue
                        spec = specs.setdefault(entity["canonical_id"], {
                            "id": entity["canonical_id"], "type": kind,
                            "title": entity["name"], "aliases": entity["aliases"],
                            "contributors": [], "claims": []
                        })
                        if not any(entry[0].source_id == source.source_id for entry in spec["contributors"]):
                            spec["contributors"].append((
                                source, getattr(original, "description", ""),
                                getattr(original, "role", "")
                            ))
            for claim in claims:
                owners = {kind: names.claim_owners(kind, claim) for kind in ("method", "dataset")}
                for mention in claim.get("entities") or []:
                    if not isinstance(mention, dict):
                        continue
                    kind, name = str(mention.get("type") or ""), str(mention.get("name") or "").strip()
                    if kind not in ENTITY_TYPES or not name:
                        continue
                    entity = source.resolve_entity(self.entities, kind, name)
                    page_id = entity["canonical_id"]
                    if page_id not in selected:
                        continue
                    if kind in owners and page_id not in owners[kind]:
                        continue
                    spec = specs.setdefault(page_id, {
                        "id": page_id, "type": kind, "title": entity["name"],
                        "aliases": entity["aliases"], "contributors": [], "claims": []
                    })
                    if not any(item[0].source_id == source.source_id and item[1].get("claim_id") == claim.get("claim_id") for item in spec["claims"]):
                        spec["claims"].append((source, claim))
                    if not any(item[0].source_id == source.source_id for item in spec["contributors"]):
                        values = {"method": paper.methods, "dataset": paper.datasets, "topic": paper.topics}[kind]
                        original = next((value for value in values
                                         if source.resolve_entity(self.entities, kind, value if isinstance(value, str) else value.name)["canonical_id"] == page_id), None)
                        spec["contributors"].append((
                            source, getattr(original, "description", ""),
                            getattr(original, "role", "")
                        ))
        # Carry source-specific spellings to all downstream knowledge readers.
        # This is an in-memory projection, not a global alias registration.
        for spec in specs.values():
            if spec["type"] not in ENTITY_TYPES:
                continue
            if spec["type"] in {"method", "dataset"}:
                spec["name_indexes"] = {src.source_id: name_indexes[src.source_id] for src, _, _ in spec["contributors"]}
            base = set(page_entity_spellings(spec, ""))
            scoped = {}
            for source, _, _ in spec["contributors"]:
                names = page_entity_spellings(spec, source.source_id, source.entity_aliases, self.entities)
                extra = [name for name in names if name not in base]
                if extra:
                    scoped[source.source_id] = extra
            if scoped:
                spec["source_spellings"] = scoped
        return sorted(specs.values(), key=lambda item: item["id"])

    def _legacy_matches(self, path: Path, spec: Dict[str, Any]) -> bool:
        """Recognize legacy generated text exactly, allowing only volatile metadata."""
        old = path.read_text(encoding="utf-8")
        if NOTE_START not in old or NOTE_END not in old:
            return False
        if spec["type"] == "paper":
            declared_hash = parse_frontmatter(old).get("source_hash")
            if declared_hash and declared_hash != spec["contributors"][0][0].source_id:
                return False

        def canonical(text: str) -> Tuple[Dict[str, Any], str]:
            text = self.wiki._generated_part(text)
            front = parse_frontmatter(text)
            for key in ("updated_at", "sources", "source_hash"):
                front.pop(key, None)
            body = re.sub(r"\A---\s*\n[\s\S]*?\n---\s*\n", "", text).strip()
            return front, body

        if spec["type"] == "paper":
            source = spec["contributors"][0][0]
            with tempfile.TemporaryDirectory(prefix="researchwiki-legacy-check-") as directory:
                generated_path = WikiManager(Path(directory)).write_paper(source.paper, source.raw_path)
                generated = generated_path.read_text(encoding="utf-8")
        else:
            generated = ""
            links = wiki_links(old)
            def order(entry: Tuple[_Source, str, str]) -> Tuple[int, str]:
                title = entry[0].paper.title
                return (links.index(title) if title in links else len(links), entry[0].source_id)
            for source, description, role in sorted(spec["contributors"], key=order):
                generated = self.wiki._entity_generated(spec["type"] + "s", spec["title"], source.paper, description, role, generated)
        return canonical(old) == canonical(generated)

    def _choose_paths(self, specs: List[Dict[str, Any]], previous: Dict[str, Any], diagnostics: List[Dict[str, Any]]) -> None:
        previous_by_id = {item.get("id"): item for item in previous.get("pages", []) if isinstance(item, dict)}
        reserved: set = set()
        for spec in specs:
            old = previous_by_id.get(spec["id"], {})
            path = self.wiki.page_path(spec["type"], spec["title"])
            if old.get("path"):
                candidate = self.config.root / str(old["path"])
                # A corrupt/tampered manifest cannot cause arbitrary file writes.
                if candidate.resolve().is_relative_to(self.config.wiki_root.resolve()) and candidate.suffix == ".md":
                    path = candidate
            elif (existing := self.wiki.find_page(spec["type"], spec["title"])):
                path = existing
            if path.exists():
                current = path.read_text(encoding="utf-8")
                front = parse_frontmatter(current)
                trusted = front.get("generated_by") in {COMPILER, LEGACY_COMPILER} and front.get("id") == spec["id"]
                if trusted and old.get("generated_sha256"):
                    trusted = _digest(self.wiki._generated_part(current)) == old["generated_sha256"]
                if not trusted and not self._legacy_matches(path, spec):
                    diagnostics.append({"severity": "warning", "code": "preserved_manual_page", "path": self._relative(path), "message": "该页面含有未由当前编译器确认的内容，保留原文件并使用独立生成路径。"})
                    path = path.with_name(slugify(spec["title"]) + "--" + spec["id"].split(":")[-1][:12] + ".md")
            if path in reserved or (path.exists() and parse_frontmatter(path.read_text(encoding="utf-8")).get("id") not in (None, spec["id"])):
                path = path.with_name(slugify(spec["title"]) + "--" + spec["id"].split(":")[-1][:12] + ".md")
            # The stable fallback may itself have become a human-maintained file.
            if path.exists() and path.name.endswith("--" + spec["id"].split(":")[-1][:12] + ".md"):
                current = path.read_text(encoding="utf-8")
                front = parse_frontmatter(current)
                changed_generated = (
                    old.get("path") == self._relative(path)
                    and old.get("generated_sha256")
                    and _digest(self.wiki._generated_part(current)) != old["generated_sha256"]
                )
                if front.get("generated_by") not in {COMPILER, LEGACY_COMPILER} or front.get("id") != spec["id"] or changed_generated:
                    diagnostics.append({"severity": "error", "code": "path_conflict", "path": self._relative(path), "message": "稳定生成路径已被人工文件占用，请先人工整理该冲突。"})
            spec["path"] = path
            reserved.add(path)

    def _display_title(self, spec: Dict[str, Any]) -> str:
        name = spec["title"]
        if self.config.wiki_language != "zh-CN" or spec["type"] == "paper":
            return name
        registered = self.entities.resolve(spec["type"], name)
        preferred = registered.get("name_zh")
        if preferred:
            return name if normalize_name(preferred) == normalize_name(name) else f"{preferred}（{name}）"
        labels = []
        for source, _, _ in spec["contributors"]:
            paper = source.paper
            if spec["type"] == "topic":
                labels.extend(str(label).strip() for original, label in paper.topic_labels_zh.items()
                              if source.resolve_entity(self.entities, "topic", original)["canonical_id"] == spec["id"])
            else:
                values = paper.methods if spec["type"] == "method" else paper.datasets
                labels.extend(item.name_zh.strip() for item in values
                              if source.resolve_entity(self.entities, spec["type"], item.name)["canonical_id"] == spec["id"])
        labels = [label for label in labels if re.search(r"[\u3400-\u9fff]", label)]
        if not labels:
            return name
        counts = Counter(labels)
        preferred = sorted(counts, key=lambda label: (-counts[label], label))[0]
        return name if normalize_name(preferred) == normalize_name(name) else f"{preferred}（{name}）"

    def owns_generated_body(self, content, page):
        return page.get("generated_sha256") == _digest(self.wiki._generated_part(content))

    def _render(self, spec: Dict[str, Any], title_by_id: Dict[str, str], *, paper_readings=None) -> Tuple[str, List[Dict[str, Any]]]:
        """One owner for source-specific facts; shared pages organize references."""
        contributors = spec["contributors"]
        claims = spec["claims"]
        evidence = []
        for source, claim in claims:
            span = claim["evidence"]
            start, end = int(span["char_start"]), int(span["char_end"])
            evidence.append({**document_parser_identity(source.document),
                             "claim_id": claim["claim_id"], "source_id": source.source_id,
                             "source_path": source.raw_path, "page_number": int(span["page_number"]),
                             "paragraph": span.get("paragraph"), "char_start": start, "char_end": end,
                             "locator": f"page:{int(span['page_number'])}#chars={start}-{end}",
                             "evidence_text": span["quote"], "quote": span["quote"],
                             "confidence": "verified_quote", "verification_status": "supported"})
        source_ids = list(dict.fromkeys(source.source_id for source, _, _ in contributors))
        front = {"id": spec["id"], "type": spec["type"], "title": spec["title"],
                 "display_title": self._display_title(spec), "sources": source_ids,
                 "generated_by": COMPILER, "schema_version": SCHEMA_VERSION,
                 "claim_ids": [claim["claim_id"] for _, claim in claims],
                 "verification_status": "supported" if claims else "no_supported_claims"}
        if spec.get("aliases"):
            front.update(canonical_id=spec["id"], aliases=spec["aliases"])

        literal = literal_text

        def bullet_lines(values: List[Any]) -> List[str]:
            return ["- " + literal(value) for value in dict.fromkeys(
                str(value).strip() for value in values if str(value).strip()
            )] or ["- 暂无相关记录。"]

        def linked_entities(source: _Source, kind: str, values: List[Any]) -> List[str]:
            result = []
            for original in values:
                name = original if isinstance(original, str) else getattr(original, "name", "")
                if not str(name).strip():
                    continue
                entity = source.resolve_entity(self.entities, kind, name)
                if entity["canonical_id"] in title_by_id:
                    result.append(page_link(entity["canonical_id"], title_by_id[entity["canonical_id"]]))
            return list(dict.fromkeys(result))

        def first_entity_field(kind: str, field: str) -> str:
            for source, _, _ in contributors:
                items = source.paper.methods if kind == "method" else source.paper.datasets
                for item in items:
                    entity = source.resolve_entity(self.entities, kind, item.name)
                    if entity["canonical_id"] == spec["id"]:
                        value = clean_reading_text(getattr(item, field, ""))
                        if value:
                            return literal(value) + "（抽取来源：" + literal(source.paper.title) + "，待核验）"
            return ""

        if spec["type"] == "paper":
            source = contributors[0][0]
            paper = source.paper
            front.update(source=source.raw_path, source_hash=source.source_id,
                         authors=paper.authors, year=paper.year)
            if source.catalog_doi:
                front.update(doi=source.catalog_doi, doi_source="publisher_catalog", doi_source_hash=source.source_id)
            lines = ["# " + literal(paper.title), "", "## 基本信息", "",
                     "作者：" + (literal(", ".join(paper.authors)) or "未提供"),
                     "年份：" + str(paper.year or "未提供"), "",
                     "<!-- pending-reading:start -->", "## 中文摘要", "",
                     literal(paper.abstract_zh) if paper.abstract_zh else
                     "暂无中文摘要。基础模式不调用翻译模型；可查看原文。", ""]
            if spec.get("article"):
                lines = lines[:lines.index("<!-- pending-reading:start -->")] + ["<!-- pending-reading:start -->",
                         "综合知识 · 已逐项核对所引原文。", ""]
                article_lines, spec["refined_evidence"] = refine.render(spec["article"], "paper", len(claims), literal)
                lines.extend(article_lines)
                lines.extend(["## 实验信息", "", literal(paper.experiment_info or "暂无实验记录。"), ""])
            elif paper.extraction_mode == "basic":
                lines.extend(["当前为基础资料卡；全文已入库，深度解读需主动启动。", ""])
            else:
                for heading, value in (
                    ("研究问题", paper.research_problem),
                    ("核心方法", paper.methodology),
                    ("实验信息", paper.experiment_info),
                ):
                    lines.extend(["## " + heading, "", literal(value or "尚未提取。"), ""])
                for heading, values in (
                    ("主要贡献", paper.contributions),
                    ("模型提取的结果", paper.findings),
                    ("模型提取的局限性", [v for v in paper.limitations if research_limitation(v)]),
                    ("模型提取的评价指标", paper.metrics),
                ):
                    lines.extend(["## " + heading, "", *bullet_lines(values), ""])
            details = grouped_details(source, spec)
            if details:
                lines.extend(["## 分项阅读（待核验）", ""])
                lines.extend("- " + DETAIL_FIELDS["paper"][row["field"]] + "：" + literal(row["text"]) +
                             " · " + link for row, link in details)
                lines.append("")
            lines.extend(["## 原文摘要（Abstract）", "",
                          literal(paper.abstract or "原文未提取到摘要。"), "",
                          "## 关键词（原文）", "", *bullet_lines(paper.keywords), "",
                          "<!-- pending-reading:end -->",
                          "## 已核验事实", ""])
            headings = {"abstract": "摘要", "research_problem": "研究问题",
                        "methodology": "核心方法", "method": "方法",
                        "dataset": "数据集", "topic": "研究主题",
                        "contribution": "贡献", "contributions": "贡献",
                        "metric": "评价指标", "metrics": "评价指标",
                        "finding": "实验结论", "findings": "实验结论",
                        "result": "实验结论", "limitation": "局限性"}
            for index, (_, claim) in enumerate(claims, 1):
                heading = headings.get(str(claim.get("claim_type") or ""), "原文论断")
                lines.extend(["### " + heading, "",
                              literal(claim["statement"]) + " " + evidence_citation(index), ""])
            if not claims:
                lines.extend(["暂无可作为受支持论断发布的原文陈述；上述阅读内容尚待核验。", ""])
            if paper.extraction_mode != "basic" or source.has_catalog_headings:
                lines.extend(["<!-- pending-reading:start -->", "## 关联知识", "",
                              "按本库标引词与原文首页匹配，可由此浏览相关论文。" if source.has_catalog_headings
                              else "以下为抽取的知识导航，不代表其用途或实验结论已经通过审核。", ""])
                claim_mentions: Dict[str, List[str]] = {
                    "method": [], "dataset": [], "topic": []
                }
                for _, claim in claims:
                    for mention in claim.get("entities") or []:
                        if isinstance(mention, dict) and mention.get("type") in claim_mentions:
                            claim_mentions[mention["type"]].append(str(mention.get("name") or ""))
                for kind, heading, values in (
                    ("method", "方法", paper.methods),
                    ("dataset", "数据集", paper.datasets),
                    ("topic", "相关研究主题", paper.topics),
                ):
                    names = linked_entities(source, kind, list(values) + claim_mentions[kind])
                    lines.extend(["## " + heading, "",
                                  *(["- " + name for name in names] or ["- 暂无相关知识页。"]), ""])
                lines.extend(["<!-- pending-reading:end -->", ""])
        else:
            # Only one compact, source-attributed overview lives on the shared
            # entity page. Paper-specific experiments/findings stay on Paper.
            name = literal(self._display_title(spec))
            lines = ["# " + name, "", "<!-- pending-reading:start -->", ""]
            kind = spec["type"]
            comparison = render_comparison(self.config, spec, self.entities, literal,
                                           paper_readings if paper_readings is not None else {}) if kind == "topic" else []
            if spec.get("article"):
                article_lines, spec["refined_evidence"] = refine.render(spec["article"], kind, len(claims), literal,
                    {source.source_id:source.paper.title for source,_,_ in contributors})
                coverage = ("以下综合沿用已核对的 " + str(len(spec["article_sources"])) +
                            " 篇论文。新增论文的用途单列于「所属论文与应用场景」。"
                            if spec.get("article_sources") else "本库文献综合 · 已逐项核对所引原文。")
                lines = ["# " + name, "", "<!-- pending-reading:start -->", coverage, "", *comparison, *article_lines]
            elif kind == "method":
                definition = entity_definition(spec)
                lines.extend(["## 方法定义", "",
                              (literal(definition[1]) + " " + evidence_citation(definition[0])
                               if definition else "暂无可引用的通用定义。各篇论文对这一方法的描述见下方应用记录。"), ""])
                if len(contributors) == 1 and (principle := first_entity_field(kind, "principle")):
                    lines.extend(["## 基本原理", "", principle, ""])
            elif kind == "dataset":
                definition = entity_definition(spec)
                if definition:
                    lines.extend(["## 数据集简介", "", literal(definition[1]) + " " + evidence_citation(definition[0]), ""])
                if len(contributors) == 1:
                    for heading, key in (("数据集简介", "description"), ("统计信息", "statistics")):
                        if key == "description" and definition:
                            continue
                        if value := first_entity_field(kind, key):
                            lines.extend(["## " + heading, "", value, ""])
            else:
                lines.extend(comparison)
                for entity_kind, heading, attr in (("method", "相关方法索引", "methods"), ("dataset", "相关数据集", "datasets")):
                    links = dict.fromkeys(link for source, _, _ in contributors
                                          for link in linked_entities(source, entity_kind, getattr(source.paper, attr)))
                    if links:
                        lines.extend(["## " + heading, "", " · ".join(links), ""])
                summary = load_topic_synthesis(
                    self.config.root, spec["title"],
                    [(source.source_id, source.paper) for source, _, _ in contributors]
                )
                if summary:
                    titles = {source.source_id: source.paper.title for source, _, _ in contributors}
                    lines.extend(["## 深度跨论文综合（待人工复核）", "",
                                  "模型综合尚未经过逐句原文支持核验，不作为已支持事实。", ""])
                    if summary.get("comparison_scope") == "cross_batch":
                        lines.extend([f"已交叉比较 {len(summary.get('cross_source_ids', []))} 篇论文的分批观察；比较结果待核验。", ""])
                    elif int(summary.get("batch_count") or 1) > 1:
                        lines.extend(["该主题分批处理，仅保证各批内部比较，不能视为完整全局综述。", ""])
                    for key, heading in (("claims", "综合观点"), ("open_questions", "开放问题")):
                        points = summary.get(key) or []
                        if points:
                            lines.extend(["### " + heading, ""])
                            for point in points:
                                cited = "、".join(page_link("paper:" + source_id, titles[source_id]) for source_id in point.get("source_ids", []) if source_id in titles)
                                lines.append("- " + literal(point.get("text", "")) +
                                             (" · 来源：" + cited if cited else ""))
                            lines.append("")
            if kind == "method":
                categories = method_category_metadata(
                    {"source_id": source.source_id, "paper_title": source.paper.title,
                     "categories": mention.method_categories}
                    for source, _, _ in contributors for mention in source.paper.methods
                    if mention.method_categories and source.resolve_entity(self.entities, "method", mention.name)["canonical_id"] == spec["id"]
                )
                if categories["method_category_sources"]:
                    front.update(categories)
                    lines.extend(["## 方法类别", "", "以下为各来源的导航分类，待确认。", ""])
                    for row in categories["method_category_sources"]:
                        labels = "、".join(METHOD_CATEGORY_LABELS[key] for key in row["categories"])
                        lines.append("- " + literal(row["paper_title"]) + " · " + labels)
                    lines.append("")
            lines.extend(render_studies(spec, self.entities, literal, compared=bool(comparison)))
            if kind == "method":
                for other_kind, heading, attr in (("dataset", "关联数据集", "datasets"), ("topic", "相关研究主题", "topics"),
                                                   ("method", "相关方法", "methods")):
                    others = dict.fromkeys(title for source, _, _ in contributors
                                           for title in linked_entities(source, other_kind, getattr(source.paper, attr))
                                           if title != page_link(spec["id"], spec["title"]))
                    if others:
                        lines.extend(["## " + heading, "", "同篇论文中的知识导航。", "",
                                      *["- " + title for title in others], ""])
            lines.extend(["<!-- pending-reading:end -->", ""])
            sections, covered = knowledge.render(spec, spec["knowledge_record"], literal)
            lines.extend(sections)
            lines.extend(["## 已核验事实", ""])
            if claims:
                if covered == {claim["claim_id"] for _, claim in claims}:
                    lines.extend(["全部已核验事实已列入上方知识点。", ""])
                for index, (source, claim) in enumerate(claims, 1):
                    if claim["claim_id"] in covered:
                        continue
                    lines.extend(["- " + page_link("paper:" + source.source_id, source.paper.title) + "：" +
                                  literal(claim["statement"]) + " " + evidence_citation(index), ""])
            else:
                lines.extend(["尚无可以发布为受支持事实的关联论断。", ""])
        # The complete quote and parser-bound offsets are in the evidence
        # objects/API. Do not repeat long source quotes in Markdown a second
        # time, or store duplicate extracted experiment narratives on entities.
        lines.extend(["## 来源证据", ""])
        for index, ((source, claim), span) in enumerate(zip(claims, evidence), 1):
            lines.extend(["### " + evidence_citation(index) + " " + literal(source.paper.title), "",
                          "Claim：" + literal(claim["claim_id"]) +
                          " · 来源：" + literal(source.raw_path) +
                          f" · 第 {span['page_number']} 页 · " + literal(span["locator"]) +
                          " · 已定位原文（点击页面引用查看完整片段）", ""])
        generated = "---\n" + yaml.safe_dump(
            front, allow_unicode=True, sort_keys=False
        ).rstrip() + "\n---\n\n" + "\n".join(lines).rstrip()
        return generated, evidence

    def _append_redirect_notes(self, spec: Dict[str, Any], content: str) -> str:
        """Copy confirmed merged-page notes into the private notes area once.

        The historical page is never edited/deleted. Copies are append-only so
        subsequent compilation/undo cannot overwrite a user's newer annotation.
        This area is excluded from factual QA and graph evidence by contract.
        """
        if spec["type"] not in ENTITY_TYPES or NOTE_END not in content:
            return content
        redirects = {item["from_id"]: item["to_id"] for item in self.entities.redirects}

        def distance_to_target(item: Dict[str, Any]) -> int:
            current, distance = item["to_id"], 0
            while current in redirects and current != spec["id"]:
                current, distance = redirects[current], distance + 1
            return distance

        # Copy the immediate predecessor first. It may already contain copies
        # of ancestors' notes, whose markers then suppress separate copies.
        for redirect in sorted(self.entities.redirects,
                               key=lambda item: (distance_to_target(item), item["from_id"])):
            if self.entities.resolve_id(redirect["to_id"]) != spec["id"]:
                continue
            relative = redirect.get("from_path")
            if not relative:
                continue
            source_path = self.config.root / relative
            if (not source_path.resolve().is_relative_to(self.config.wiki_root.resolve())
                    or source_path.suffix != ".md" or source_path == spec["path"] or not source_path.is_file()):
                continue
            marker = "<!-- entity-merge-notes:" + redirect["from_id"] + ":start -->"
            if marker in content:
                continue
            original = source_path.read_text(encoding="utf-8")
            front = parse_frontmatter(original)
            if (front.get("generated_by") not in {COMPILER, LEGACY_COMPILER}
                    or front.get("id") != redirect["from_id"]
                    or front.get("type") != spec["type"]):
                continue
            notes = self.wiki._user_notes(original)
            body = notes[len(NOTE_START): -len(NOTE_END)].strip()
            # An undo/re-merge can leave a valid preserved copy in the target.
            # Remove only duplicate copied blocks in the incoming notes; never
            # edit source notes or erase newer annotations in the target.
            for identity in re.findall(r"<!-- entity-merge-notes:([^\s<>]+):start -->", content):
                block = re.escape("<!-- entity-merge-notes:" + identity + ":start -->")
                block += r"[\s\S]*?" + re.escape("<!-- entity-merge-notes:" + identity + ":end -->")
                body = re.sub(block, "", body).strip()
            if not body:
                continue
            name = str(front.get("title") or front.get("name") or source_path.stem).replace("\n", " ")
            addition = ("\n\n### 合并保留的个人笔记：" + name + "\n\n" + marker + "\n"
                        + body + "\n<!-- entity-merge-notes:" + redirect["from_id"] + ":end -->\n\n")
            content = content.replace(NOTE_END, addition + NOTE_END, 1)
        return content

    def refresh_article(self, page_id, model, *, force_refresh=False):
        scope = {page_id[6:]} if page_id.startswith("paper:") else None
        sources, _, diagnostics = self._sources(source_ids=scope)
        if any(issue["severity"]=="error" for issue in diagnostics):
            raise ValueError("来源完整性检查失败，请检查编译诊断。")
        spec = next((s for s in self._specs(sources) if s["id"] == page_id), None)
        if not spec or spec["type"] not in refine.FIELDS:
            raise ValueError("找不到当前可综合的 Wiki 页面。")
        return refine.generate(self.config, spec, model, force_refresh=force_refresh)

    def refresh_related_articles(self, source_id, model):
        """Only revisit previously generated entity articles affected by this deep read."""
        previous=self.manifest().get("pages",[])
        previous_by_id = {page["id"]: page for page in previous}
        if not any(p["type"]!="paper" and refine.has_snapshot(self.config,p["id"]) for p in previous):
            return []
        affected_before={p["id"] for p in previous if source_id in p["sources"]}
        sources,_,diagnostics=self._sources()
        if any(issue["severity"]=="error" for issue in diagnostics):
            return [{"status":"pending","reason":"source_integrity"}]
        updated=[]
        for spec in self._specs(sources):
            if spec["type"]=="paper" or not refine.has_snapshot(self.config,spec["id"]):
                continue
            if spec["id"] not in affected_before and not any(s.source_id==source_id for s,_,_ in spec["contributors"]):
                continue
            try:
                if refine.prior_method_article(self.config, spec, previous_by_id.get(spec["id"], {})):
                    updated.append({"id": spec["id"], "status": "incremental"})
                    continue
                result=refine.generate(self.config,spec,model)
                updated.append({"id":spec["id"],"status":result["status"]})
            except (ValueError,RuntimeError,OSError) as exc:
                updated.append({"id":spec["id"],"status":"failed","reason":type(exc).__name__})
        return updated

    def _knowledge_spec(self, entity_id: str) -> Dict[str, Any]:
        self.entities = load_entity_registry(self.config.root, wiki_root=self.config.wiki_root)
        sources, _, diagnostics = self._sources()
        if any(item["severity"] == "error" for item in diagnostics):
            raise ValueError("原始资料完整性检查失败，请先处理编译诊断。")
        spec = next((s for s in self._specs(sources) if s["id"] == entity_id and s["type"] in ENTITY_TYPES), None)
        if spec is None:
            raise ValueError("此知识页已失效，请刷新 Wiki。")
        return spec

    def knowledge_preview(self, entity_id: str) -> Dict[str, Any]:
        spec = self._knowledge_spec(entity_id)
        return knowledge.preview(spec, knowledge.read_record(self.config.root, entity_id), registry=self.entities)

    def knowledge_restore_preview(self, entity_id: str, revision: int) -> Dict[str, Any]:
        return knowledge.restore_preview(self._knowledge_spec(entity_id), knowledge.read_record(self.config.root, entity_id), revision)

    def _prepare(self, fusion: Optional[Tuple[str, ...]] = None, *, restore: Optional[Tuple[str, int, str]] = None, claim_report: bool = False) -> Tuple[Dict[str, Any], Dict[Path, str], Dict[str, Any], List[_Source]]:
        # A service may be reused after inputs change. Seen identities only belong
        # to this preparation, not earlier previews.
        self.entities = load_entity_registry(self.config.root, wiki_root=self.config.wiki_root, include_automatic=False)
        sources, inventory, diagnostics = self._sources(claim_report=claim_report)
        previous = self.manifest()
        previous_by_id = {page["id"]: page for page in previous.get("pages", []) if isinstance(page, dict) and page.get("id")}
        if self.manifest_path.exists() and previous.get("compiler") not in {COMPILER, LEGACY_COMPILER}:
            diagnostics.append({"severity": "error", "code": "manifest_conflict", "message": "已有 manifest.json 不是当前编译器的清单，不能覆盖。", "path": self._relative(self.manifest_path)})
        auto_merges, auto_inputs = project_automatic_merges(
            self.config, self.database, self.entities, sources, previous, self._verified_claims
        )
        specs = self._specs(sources)
        self._choose_paths(specs, previous, diagnostics)
        title_by_id = {spec["id"]: spec["title"] for spec in specs}
        titles: Dict[str, List[str]] = defaultdict(list)
        for spec in specs:
            titles[normalize_name(spec["title"])].append(spec["id"])
        for title, ids in titles.items():
            if len(ids) > 1:
                diagnostics.append({"severity": "warning", "code": "ambiguous_title", "message": "不同知识对象同名，标题内链可能存在歧义：" + title, "ids": ids})
        changes: Dict[str, List[str]] = {key: [] for key in ("created", "updated", "unchanged", "preserved", "stale")}
        planned, pages, reviewed = {}, [], {}
        paper_readings = {}
        if fusion and restore:
            raise ValueError("知识更新与历史恢复不能同时执行。")
        operation = fusion or restore
        if operation and not any(s["id"] == operation[0] and s["type"] in ENTITY_TYPES for s in specs):
            raise ValueError("此知识页已失效，请刷新 Wiki。")
        for spec in specs:
            if spec["type"] in ENTITY_TYPES:
                key = spec["id"]
                try:
                    record = knowledge.read_record(self.config.root, key)
                except (OSError, ValueError) as exc:
                    diagnostics.append({"severity": "error", "code": "knowledge_integrity", "id": key,
                                        "message": "请检查知识综合缓存：" + str(exc)})
                    record = {"entity_id": key, "revision": 0, "points": [], "sources": [], "history": []}
                if fusion and key == fusion[0]:
                    plan = knowledge.preview(spec, record, registry=self.entities)
                    record = knowledge.confirm(plan, record, fusion[1], _utc(), point_id=fusion[2] if len(fusion) == 3 else None)
                    if record["revision"]:
                        planned[knowledge.record_path(self.config.root, key)] = _json(record)
                if restore and key == restore[0]:
                    plan = knowledge.restore_preview(spec, record, restore[1])
                    record = knowledge.restore_confirm(plan, record, restore[2], _utc())
                    planned[knowledge.record_path(self.config.root, key)] = _json(record)
                spec["knowledge_record"] = record
                if record["revision"]:
                    reviewed[key] = _digest(record)
            if spec["type"] in refine.FIELDS:
                spec["article"] = refine.current(self.config, spec)
                if not spec["article"]:
                    prior = refine.prior_method_article(self.config, spec, previous_by_id.get(spec["id"], {}))
                    if prior:
                        spec["article"], spec["article_sources"] = prior
                if spec["article"]:
                    reviewed[spec["id"] + ":refine"] = _digest(spec["article"]["items"])
            path = spec["path"]
            relative = self._relative(path)
            generated, evidence = self._render(spec, title_by_id, paper_readings=paper_readings)
            content = self.wiki._compose(path, generated)
            content = self._append_redirect_notes(spec, content)
            old = path.read_text(encoding="utf-8") if path.exists() else None
            changes["created" if old is None else "unchanged" if old == content else "updated"].append(relative)
            planned[path] = content
            pages.append({"id": spec["id"], "title": spec["title"], "display_title": self._display_title(spec), "type": spec["type"], "path": relative,
                          "refinement_status":("incremental" if spec.get("article_sources") else "current" if spec.get("article") else
                                               "outdated" if refine.has_snapshot(self.config,spec["id"]) else "not_generated"),
                          "aliases": list(spec.get("aliases") or []),
                          "sources": [item[0].source_id for item in spec["contributors"]], "links": wiki_links(generated),
                          "generated_sha256": _digest(self.wiki._generated_part(content)), "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(), "evidence": evidence,
                          **({"refined_evidence":spec["refined_evidence"], "refined_items":len(spec["article"]["items"])} if spec.get("article") else {}),
                          **({"article_sources":spec["article_sources"]} if spec.get("article_sources") else {}),
                          "claim_ids": [claim["claim_id"] for _, claim in spec["claims"]],
                          "claims": [{"source_id": source.source_id, "claim_id": claim["claim_id"],
                                      "statement": claim["statement"], "claim_type": claim.get("claim_type"),
                                      "entities": claim.get("entities", []), "attributes": claim.get("attributes", {}),
                                      "evidence": span, "verification": claim.get("verification", {})}
                                     for (source, claim), span in zip(spec["claims"], evidence)]})
        planned_paths = {page["path"] for page in pages}
        for old in previous.get("pages", []):
            if old.get("path") not in planned_paths:
                changes["stale"].append(str(old.get("path")))
                diagnostics.append({"severity": "warning", "code": "stale_page", "message": "该页面已没有当前编译输入，保留现有文件和人工笔记，请在 Review 中复核。", "path": old.get("path")})
        excluded_paths = set(str(path) for path in previous.get("excluded_paths", []))
        known_sources = {str(item["source_id"]) for item in inventory}
        isolated_sources = {str(item["source_id"]) for item in inventory if item.get("isolated")}
        for path in self.wiki.all_pages():
            if path in planned:
                excluded_paths.discard(self._relative(path))
                continue
            relative = self._relative(path)
            changes["preserved"].append(relative)
            content = path.read_text(encoding="utf-8")
            front = parse_frontmatter(content)
            titles[normalize_name(str(front.get("title") or front.get("name") or path.stem))].append(relative)
            page_sources = front.get("sources") or []
            page_sources = {str(page_sources)} if isinstance(page_sources, str) else {str(value) for value in page_sources} if isinstance(page_sources, list) else set()
            if front.get("source_hash"):
                page_sources.add(str(front["source_hash"]))
            managed = str(front.get("generated_by") or "").startswith("researchwiki.compiler.")
            legacy = NOTE_START in content and NOTE_END in content and bool(page_sources & known_sources)
            if managed or legacy or page_sources & isolated_sources:
                excluded_paths.add(relative)
                diagnostics.append({"severity": "warning", "code": "historical_page_quarantined", "path": relative,
                                    "message": "保留历史页面和个人笔记；该页没有当前编译确认的事实，不进入检索、图谱和问答。"})
        for page in pages:
            for link in page["links"]:
                if link not in title_by_id and normalize_name(link) not in titles:
                    diagnostics.append({"severity": "warning", "code": "broken_link", "message": "内链缺少目标页面：" + link, "path": page["path"]})
        stable_sources = [{"id": source.source_id, "sha256": source.source_id, "title": source.paper.title,
                           "path": source.raw_path, "extraction_sha256": source.extraction_hash,
                           "claims_sha256": _digest(source.claims)} for source in sources]
        # Identity/alias policy affects the projection even when raw extraction
        # caches are unchanged. A rebuild must not silently reuse an old split.
        input_digest = _digest({"compiler": COMPILER, "sources": stable_sources,
                                "wiki_granularity": self.config.wiki_granularity,
                                "routing_policy": "source-owned-v2",
                                **({"reviewed_knowledge": reviewed} if reviewed else {}),
                                "entities": self.entities.records(),
                                "entity_policy": self.entities.policy_fingerprint})
        content_digest = _digest([{key: page[key] for key in ("id", "path", "generated_sha256")} for page in pages])
        excluded_wiki_paths = []
        for relative in sorted(excluded_paths):
            try:
                excluded_wiki_paths.append((self.config.root / relative).resolve().relative_to(self.config.wiki_root.resolve()).as_posix())
            except ValueError:
                # Historical/tampered manifest entries outside the Wiki root
                # never become an exclusion of arbitrary workspace files.
                continue
        manifest = {"schema_version": SCHEMA_VERSION, "compiler": COMPILER,
                    "wiki_granularity": self.config.wiki_granularity,
                    "input_digest": input_digest,
                    "content_digest": content_digest, "sources": stable_sources, "pages": pages,
                    "entities": self.entities.records(), "excluded_paths": sorted(excluded_paths),
                    "auto_merges": auto_merges, "auto_merge_inputs": auto_inputs,
                    "excluded_wiki_paths": excluded_wiki_paths}
        for name in ("index.md", "log.md"):
            target = self.config.wiki_root / name
            if target.exists() and not parse_frontmatter(target.read_text(encoding="utf-8")).get("compiler_auxiliary"):
                diagnostics.append({"severity": "error", "code": "auxiliary_conflict", "message": f"已有 {name} 是人工文档，不能覆盖。", "path": self._relative(target)})
        can_reconcile_empty = previous.get("compiler") in {COMPILER, LEGACY_COMPILER}
        report = {"status": "blocked" if (not sources and not isolated_sources and not can_reconcile_empty) or any(item["severity"] == "error" for item in diagnostics) else "ready",
                  "source_count": len(inventory), "ready_sources": len(sources), "skipped_sources": len(inventory) - len(sources),
                  "page_count": len(pages), "page_types": dict(Counter(page["type"] for page in pages)), "sources": inventory,
                  "changes": changes, "diagnostics": diagnostics, "input_digest": input_digest, "content_digest": content_digest,
                  "auto_merges": auto_merges,
                  "supported_claims": sum(item.get("supported_claims", 0) for item in inventory),
                  "pending_claims": sum(item.get("pending_claims", 0) for item in inventory),
                  "excluded_paths": sorted(excluded_paths),
                  "paper_paths": {page["sources"][0]: page["path"] for page in pages if page["type"] == "paper"},
                  "wiki_granularity": self.config.wiki_granularity}
        return report, planned, manifest, sources

    def inventory(self, *, claim_report: bool = False) -> Dict[str, Any]:
        return self._prepare(claim_report=claim_report)[0]

    def _index(self, manifest: Dict[str, Any]) -> str:
        lines = ["---", "compiler_auxiliary: true", "generated_by: " + COMPILER, "---", "", "# 论文知识导航", "", "按稳定研究对象浏览；每页均保留来源证据与个人笔记。", ""]
        for kind, title in (("paper", "论文"), ("method", "方法"), ("dataset", "数据集"), ("topic", "研究主题")):
            lines.extend(["## " + title, ""])
            for page in manifest["pages"]:
                if page["type"] == kind:
                    relative = (self.config.root / page["path"]).relative_to(self.config.wiki_root).as_posix()
                    lines.append(f"- [{page.get('display_title') or page['title']}]({relative}) · {len(page['sources'])} 个来源")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def run(self, source_id: Optional[str] = None, *, fusion: Optional[Tuple[str, ...]] = None, restore: Optional[Tuple[str, int, str]] = None, claim_report: bool = False) -> Dict[str, Any]:
        """Compile the corpus once for both ingestion and explicit rebuilds.

        ``source_id`` selects the returned paper path, not a partial aggregation:
        entity pages always use the same full verified corpus as a rebuild.
        """
        started = _utc()
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid.uuid4().hex[:8]
        report_path = self.state_dir / "runs" / (run_id + ".json")
        report: Dict[str, Any] = {"id": run_id, "started_at": started, "status": "failed", "raw_unchanged": False}
        try:
            inventory, planned, manifest, sources = self._prepare(fusion, restore=restore, claim_report=claim_report)
            report.update(inventory, id=run_id, started_at=started)
            if inventory["status"] != "ready":
                raise ValueError("没有可编译的资料，或检测到完整性/文件归属冲突；请查看诊断。")
            if source_id is not None and source_id not in inventory["paper_paths"]:
                raise ValueError("当前资料未通过编译质量门禁，请查看诊断。")
            if any(_file_hash(source.raw) != source.source_id for source in sources):
                raise ValueError("准备期间原始资料发生变化，未提交任何 Wiki 文件。")
            index_path = self.config.wiki_root / "index.md"
            log_path = self.config.wiki_root / "log.md"
            report.update(status="succeeded", finished_at=_utc(), raw_unchanged=True,
                          manifest_path=self._relative(self.manifest_path), index_path=self._relative(index_path), log_path=self._relative(log_path))
            if source_id is not None:
                report["paper_path"] = inventory["paper_paths"][source_id]
            old_log = log_path.read_text(encoding="utf-8") if log_path.exists() else "---\ncompiler_auxiliary: true\ngenerated_by: " + COMPILER + "\n---\n\n# 知识维护记录\n"
            log_entry = f"\n## {report['finished_at']} · {run_id}\n\n- 来源：{len(sources)}；页面：{len(manifest['pages'])}；新增：{len(inventory['changes']['created'])}；更新：{len(inventory['changes']['updated'])}；未变：{len(inventory['changes']['unchanged'])}。\n- 输入：`{manifest['input_digest']}`\n- 内容：`{manifest['content_digest']}`\n- 原始文件哈希保持不变；编译未调用语言模型。\n"
            # Reverified Claim caches share the Wiki rollback boundary: preview
            # does not mutate evidence status.
            planned.update({self.config.root / "data" / "claims" / (source.source_id + ".json"): _json(source.claims) for source in sources})
            planned.update({self.manifest_path: _json(manifest), index_path: self._index(manifest), log_path: old_log.rstrip() + "\n" + log_entry, report_path: _json(report)})
            # WikiManager restores previously replaced files on any write error.
            self.wiki._commit(planned)
            return report
        except Exception as exc:
            report.update(status="failed", finished_at=_utc(), error=str(exc))
            self.wiki._atomic_write(report_path, _json(report))
            return report


def compile_wiki(config: Config, source_id: Optional[str] = None, database: Optional[Database] = None) -> Dict[str, Any]:
    return CompilationService(config, database=database).run(source_id=source_id)


def compilation_status(config: Config) -> Dict[str, Any]:
    service = CompilationService(config)
    return {"inventory": service.inventory(), "manifest": service.manifest(), "history": service.history()}
