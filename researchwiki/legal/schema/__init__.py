"""V1.1 data contracts. Reviewed text, source location and legal effect are distinct.

These are application schemas, not declarations of substantive legal rules.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ReviewStatus = Literal["pending_review", "approved", "rejected", "needs_review"]
LawStatus = Literal["current", "historical", "not_yet_effective", "unknown", "draft"]
Intent = Literal["law_query", "procedure_query", "case_retrieval", "scenario_analysis"]
Collection = Literal["law", "procedure", "case"]


def stable_id(kind: str, *values: object) -> str:
    encoded = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return kind + ":" + hashlib.sha256(encoded).hexdigest()


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)


class LegalMetadata(Contract):
    law_name: str = Field(min_length=1, max_length=200)
    version_label: str = Field(min_length=1, max_length=100)
    issuer: str = Field(default="", max_length=200)
    source_url: str = Field(default="", max_length=2000)
    jurisdiction: str = Field(default="", max_length=200)
    aliases: List[str] = Field(default_factory=list, max_length=20)
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None
    status: LawStatus = "unknown"

    @model_validator(mode="after")
    def validate_metadata(self):
        if not self.law_name.strip() or not self.version_label.strip():
            raise ValueError("law name and version label must not be blank")
        if any(not x.strip() or len(x) > 200 for x in self.aliases):
            raise ValueError("aliases must be nonempty short explicit names")
        if self.effective_to is not None and self.effective_from is None:
            raise ValueError("effective_to requires effective_from")
        if self.effective_to is not None and self.effective_to <= self.effective_from:
            raise ValueError("effect interval must be nonempty; effective_to is exclusive")
        return self


class SourceSpan(Contract):
    source_span_id: str
    source_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_number: int = Field(ge=1)
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=1)
    quote: str = Field(min_length=1)
    parser_id: str = Field(min_length=1)
    parser_version: str = Field(min_length=1)

    @model_validator(mode="after")
    def valid_range(self):
        if self.char_end <= self.char_start or self.char_end - self.char_start != len(self.quote):
            raise ValueError("span range must exactly match quote length")
        return self


class LegalArticle(Contract):
    article_id: str
    law_version_id: str
    article_label: str
    article_number: int = Field(ge=1)
    article_suffix: int = Field(ge=0)
    text: str = Field(min_length=1)
    spans: List[SourceSpan] = Field(min_length=1)


class ParsedLaw(Contract):
    law_version_id: str
    source_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    parser_id: str = Field(min_length=1)
    parser_version: str = Field(min_length=1)
    metadata: LegalMetadata
    articles: List[LegalArticle] = Field(min_length=1, max_length=10000)
    warnings: List[str] = Field(default_factory=list)


class ProcedureRequirement(Contract):
    requirement_type: Literal["condition", "actor", "approval", "step", "deadline", "exception", "safeguard"]
    text: str = Field(min_length=1, max_length=4000)
    article_ids: List[str] = Field(min_length=1, max_length=20)
    source_span_ids: List[str] = Field(min_length=1, max_length=40)


class Procedure(Contract):
    procedure_id: str = Field(pattern=r"^procedure:[0-9a-f]{64}$")
    name: str = Field(min_length=1, max_length=100)
    case_domain: Literal["criminal", "administrative", "unknown"] = "unknown"
    requirements: List[ProcedureRequirement] = Field(min_length=1, max_length=100)
    # Status is stored by the review service, never taken from the request.


class Case(Contract):
    case_id: str
    title: str
    source_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    case_type: Literal["judgment", "administrative", "guiding", "other"] = "other"
    facts: str
    issues: List[str] = Field(default_factory=list)
    article_ids: List[str] = Field(default_factory=list)
    outcome: str = ""
    reasoning: str = ""
    # Contract only in the foundation release; retrieval is a later milestone.


class RetrievalTask(Contract):
    collection: Collection
    query: str = Field(min_length=1, max_length=12000)
    hard_filters: Dict[str, str] = Field(default_factory=dict)
    priority: int = Field(ge=1, le=3)


class LegalQueryPlan(Contract):
    original_query: str = Field(min_length=1, max_length=12000)
    intents: List[Intent] = Field(min_length=1, max_length=4)
    entities: Dict[str, object] = Field(default_factory=dict)
    as_of: Optional[date] = None
    missing_facts: List[str] = Field(default_factory=list, max_length=2)
    tasks: List[RetrievalTask] = Field(min_length=1, max_length=3)
    planner: Literal["rules", "validated_model", "rules_fallback"] = "rules"
    warnings: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_routes(self):
        if len(set(self.intents)) != len(self.intents):
            raise ValueError("duplicate intents")
        if len({task.collection for task in self.tasks}) != len(self.tasks):
            raise ValueError("at most one task per collection in the foundation release")
        if sorted(task.priority for task in self.tasks) != list(range(1, len(self.tasks) + 1)):
            raise ValueError("task priorities must be unique and contiguous")
        return self
