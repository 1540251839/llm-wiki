"""Shared scientific relation contract.

The model may suggest only the explicitly listed named-entity predicates.
Paper roles and local citations still require the existing source-owned
recognizers. A valid schema entry is not evidence of a relationship.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RelationSpec:
    source: str
    target: str
    label: str
    hint: str = ""


RELATION_SCHEMA = {
    "STUDIES_TOPIC": RelationSpec("paper", "topic", "研究主题"),
    "REFERENCES_METHOD": RelationSpec("paper", "method", "关联方法"),
    "PROPOSES_METHOD": RelationSpec("paper", "method", "提出方法"),
    "USES_METHOD": RelationSpec("paper", "method", "采用方法"),
    "COMPARES_METHOD": RelationSpec("paper", "method", "比较方法"),
    "IMPROVES_METHOD": RelationSpec("method", "method", "改进方法", "improvement IMPROVES_METHOD baseline"),
    "BASED_ON": RelationSpec("method", "method", "基于", "subject BASED_ON foundation"),
    "HAS_COMPONENT": RelationSpec("method", "method", "包含机制", "subject HAS_COMPONENT part"),
    "COMBINES_METHOD": RelationSpec("method", "method", "组合技术", "subject COMBINES_METHOD technique"),
    "VARIANT_OF": RelationSpec("method", "method", "方法变体", "variant VARIANT_OF parent"),
    "SUBTOPIC_OF": RelationSpec("topic", "topic", "是其子主题", "subtopic SUBTOPIC_OF topic"),
    "CITES_PAPER": RelationSpec("paper", "paper", "引用论文"),
    "MENTIONS_DATASET": RelationSpec("paper", "dataset", "提及数据集"),
    "TESTED_ON": RelationSpec("paper", "dataset", "已核验测试用途"),
    "TRAINED_ON": RelationSpec("paper", "dataset", "已核验训练用途"),
    "VALIDATED_ON": RelationSpec("paper", "dataset", "已核验验证用途"),
}
ENTITY_RELATION_TYPES = {
    key: spec.source for key, spec in RELATION_SCHEMA.items() if spec.hint
}
RELATION_LABELS = {
    **{key: spec.label for key, spec in RELATION_SCHEMA.items()},
    "RELATED": "相关研究",
    "EXTRACTED_ASSOCIATION": "抽取关联（待核验）",
}


def allowed_relation(role, source_kind, target_kind):
    spec = RELATION_SCHEMA.get(role)
    return bool(spec and (spec.source, spec.target) == (source_kind, target_kind))


def named_relation_directions():
    order = ("BASED_ON", "HAS_COMPONENT", "COMBINES_METHOD", "IMPROVES_METHOD",
             "VARIANT_OF", "SUBTOPIC_OF")
    return ", ".join(RELATION_SCHEMA[key].hint for key in order)
