from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Page:
    number: int
    text: str


@dataclass
class DocumentBlock:
    """A parser-owned physical-page span, never a model-supplied locator."""
    block_id: str
    page: int
    section: str
    block_type: str
    text: str
    bbox: Optional[List[float]] = None
    char_start: int = 0
    char_end: int = 0
    parser_version: str = ""


@dataclass
class DocumentAsset:
    """Parser-owned embedded asset reference; never an OCR or model claim."""
    asset_id: str
    uri: str
    media_type: str = "application/octet-stream"
    page: Optional[int] = None
    bbox: Optional[List[float]] = None


@dataclass
class ParsedDocument:
    text: str
    pages: List[Page] = field(default_factory=list)
    blocks: List[DocumentBlock] = field(default_factory=list)
    quality: Dict[str, Any] = field(default_factory=dict)
    parser_id: str = ""
    parser_version: str = ""
    markdown: str = ""
    assets: List[DocumentAsset] = field(default_factory=list)
    # OCR/captions are sidecars. Source indexing consumes only pages, never
    # these generated annotations or the display-oriented Markdown rendering.
    enhancements: List[Dict[str, Any]] = field(default_factory=list)


METHOD_CATEGORY_LABELS = {
    "model": "模型", "architecture": "架构", "algorithm": "算法",
    "mechanism": "技术机制", "learning_strategy": "学习策略", "theory": "理论", "other": "其他",
}


def method_categories(values: Any) -> List[str]:
    if not isinstance(values, list):
        return []
    return [key for key in METHOD_CATEGORY_LABELS if key in values]


ENTITY_RELATION_TYPES = {
    "BASED_ON": "method", "HAS_COMPONENT": "method", "COMBINES_METHOD": "method",
    "IMPROVES_METHOD": "method", "VARIANT_OF": "method", "SUBTOPIC_OF": "topic",
}


def claim_relation_key(attributes):
    """Distinguish multiple named relations with identical source wording."""
    if not isinstance(attributes, dict):
        return ()
    subject, role, obj = (attributes.get(key) for key in ("subject", "predicate", "object"))
    if not all(isinstance(value, str) and value.strip() for value in (subject, role, obj)):
        return ()
    if role not in ENTITY_RELATION_TYPES:
        return ()
    return (subject.strip().casefold(), role, obj.strip().casefold())


@dataclass
class EntityMention:
    name: str
    description: str = ""
    role: str = ""
    principle: str = ""
    statistics: str = ""
    name_zh: str = ""
    usage_status: str = "mentioned"  # mentioned | training | validation | testing | benchmark
    method_categories: List[str] = field(default_factory=list)


@dataclass
class StructuredPaper:
    title: str
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    abstract: Optional[str] = None
    abstract_zh: str = ""
    keywords: List[str] = field(default_factory=list)
    experiment_info: str = ""
    extraction_mode: str = "deep"
    research_problem: str = ""
    methodology: str = ""
    methods: List[EntityMention] = field(default_factory=list)
    datasets: List[EntityMention] = field(default_factory=list)
    metrics: List[str] = field(default_factory=list)
    contributions: List[str] = field(default_factory=list)
    findings: List[str] = field(default_factory=list)
    limitations: List[str] = field(default_factory=list)
    topics: List[str] = field(default_factory=list)
    topic_labels_zh: Dict[str, str] = field(default_factory=dict)
    field_evidence: List[Dict[str, Any]] = field(default_factory=list)
    source_path: str = ""
    source_hash: str = ""
    claims: List[Dict[str, Any]] = field(default_factory=list)
    extraction_meta: Dict[str, Any] = field(default_factory=dict)
    quality: Dict[str, Any] = field(default_factory=dict)

    # Source-specific reading aids. Only reviewed claims can publish facts.
    knowledge_details: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        result = asdict(self)
        for mention in result["methods"]:
            if not mention["method_categories"]:
                del mention["method_categories"]
        for mention in result["datasets"]:
            del mention["method_categories"]
        if not result["knowledge_details"]:
            result.pop("knowledge_details")
        return result

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StructuredPaper":
        def entities(key: str) -> List[EntityMention]:
            values = data.get(key) or []
            result: List[EntityMention] = []
            for value in values:
                if isinstance(value, str):
                    result.append(EntityMention(name=value))
                elif isinstance(value, dict) and value.get("name"):
                    result.append(EntityMention(
                        name=str(value["name"]),
                        description=str(value.get("description") or ""),
                        role=str(value.get("role") or ""),
                        principle=str(value.get("principle") or ""),
                        statistics=str(value.get("statistics") or ""),
                        name_zh=str(value.get("name_zh") or ""),
                        usage_status=str(value.get("usage_status") or "mentioned"),
                        method_categories=method_categories(value.get("method_categories")) if key == "methods" else [],
                    ))
            return result

        # Bibliographic fields have a strict JSON contract.  Do not turn a
        # scalar author string into characters or stringify malformed objects.
        authors: List[str] = []
        author_values = data.get("authors")
        if isinstance(author_values, list):
            for value in author_values:
                if not isinstance(value, str):
                    continue
                author = value.strip()
                if author and author not in authors:
                    authors.append(author)

        raw_year = data.get("year")
        year: Optional[int] = None
        if isinstance(raw_year, int) and not isinstance(raw_year, bool):
            year = raw_year
        elif isinstance(raw_year, str):
            candidate = raw_year.strip()
            if len(candidate) == 4 and candidate.isascii() and candidate.isdigit():
                year = int(candidate)
        if year is not None and not 1600 <= year <= 2200:
            year = None
        return cls(
            title=str(data.get("title") or "Untitled Paper"),
            authors=authors,
            year=year,
            abstract=data.get("abstract"),
            abstract_zh=str(data.get("abstract_zh") or ""),
            keywords=[str(x).strip() for x in (data.get("keywords") or []) if str(x).strip()],
            experiment_info=str(data.get("experiment_info") or ""),
            extraction_mode=str(data.get("extraction_mode") or "deep"),
            research_problem=str(data.get("research_problem") or ""),
            methodology=str(data.get("methodology") or ""),
            methods=entities("methods"),
            datasets=entities("datasets"),
            metrics=[str(x) for x in (data.get("metrics") or [])],
            contributions=[str(x) for x in (data.get("contributions") or [])],
            findings=[str(x) for x in (data.get("findings") or [])],
            limitations=[str(x) for x in (data.get("limitations") or [])],
            topics=[str(x) for x in (data.get("topics") or [])],
            topic_labels_zh={
                str(name).strip(): str(label).strip()
                for name, label in data["topic_labels_zh"].items()
                if str(name).strip() and str(label).strip()
            } if isinstance(data.get("topic_labels_zh"), dict) else {},
            field_evidence=[dict(x) for x in (data.get("field_evidence") or []) if isinstance(x, dict)],
            knowledge_details=[dict(x) for x in (data.get("knowledge_details") or []) if isinstance(x, dict)],
            source_path=str(data.get("source_path") or ""),
            source_hash=str(data.get("source_hash") or ""),
            claims=[dict(value) for value in (data.get("claims") or []) if isinstance(value, dict)],
            extraction_meta=dict(data.get("extraction_meta") or {}) if isinstance(data.get("extraction_meta"), dict) else {},
            quality=dict(data.get("quality") or {}) if isinstance(data.get("quality"), dict) else {},
        )


@dataclass
class ExperimentRecord:
    experiment_id: str
    source_id: str
    method_name: str
    metric: str
    value: float
    task: Optional[str]
    method_variant: Optional[str]
    dataset: Optional[str]
    dataset_version: Optional[str]
    split: Optional[str]
    unit: Optional[str]
    std: Optional[float]
    seed_count: Optional[int]
    experiment_type: str
    evaluation_protocol: dict
    evidence_refs: list
    verification_status: str
