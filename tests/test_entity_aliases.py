"""Entity identity must use declared, type-scoped aliases, not similarity."""
import pytest

from researchwiki.wiki.entities import DEFAULT_ALIASES, EntityRegistry, entity_id


@pytest.mark.parametrize(
    "kind, canonical, chinese, aliases",
    [
        ("method", "LoRA", "低秩适配", [
            "LoRA", "Low-Rank Adaptation", "Low-Rank Adaptation (LoRA)",
            "低秩适配", "低秩适应", "低秩适配（LoRA）",
        ]),
        ("topic", "Named Entity Recognition", "命名实体识别", [
            "Named Entity Recognition", "Named Entity Recognition (NER)", "NER", "命名实体识别",
            "命名实体识别（Named Entity Recognition (NER)）",
        ]),
        ("topic", "large language models", "大语言模型", [
            "large language models", "Large Language Models (LLMs)", "LLMs", "大语言模型",
        ]),
        ("method", "RoPE", "旋转位置编码", ["RoPE", "旋转位置编码"]),
        ("method", "SG-PL", "结构引导提示学习", [
            "SG-PL", "Structure-Guided Prompt Learning", "Structure-Guided Prompt Learning (SG-PL)",
            "结构引导提示学习",
        ]),
        ("method", "MCRF", "掩蔽条件随机场", [
            "MCRF", "Masked Conditional Random Field", "Masked Conditional Random Field (MCRF)",
            "掩蔽条件随机场",
        ]),
        ("method", "Sparse Gated Attention", "稀疏门控注意力机制", [
            "Sparse Gated Attention", "稀疏门控注意力机制", "稀疏门控注意力",
        ]),
    ],
)
def test_explicit_aliases_keep_canonical_identity_and_display_name(kind, canonical, chinese, aliases):
    registry = EntityRegistry()
    expected_id = entity_id(kind, canonical)
    for alias in aliases:
        resolved = registry.resolve(kind, alias)
        assert resolved["name"] == canonical
        assert resolved["name_zh"] == chinese
        assert resolved["canonical_id"] == expected_id
    assert len(registry.records()) == 1


@pytest.mark.parametrize(
    "kind, canonical, separate",
    [
        ("method", "LoRA", "QLoRA"),
        ("method", "LoRA", "AdaLoRA"),
        ("method", "LoRA", "LoRA++"),
        ("method", "LoRA", "Low-Rank Adaptation (quantized)"),
        ("topic", "Named Entity Recognition", "Cybersecurity Named Entity Recognition"),
        ("topic", "Named Entity Recognition", "网络安全命名实体识别"),
        ("topic", "Named Entity Recognition", "Nested Named Entity Recognition"),
        ("topic", "large language models", "大语言模型轻量化适配"),
        ("method", "SG-PL", "SGPL-1"),
        ("method", "SG-PL", "SGPL-2"),
        ("method", "SG-PL", "SG-PL without prototype"),
        ("method", "SG-PL", "结构引导提示学习模型消融"),
        ("method", "SG-PL", "试验语料生成模块"),
        ("method", "SG-PL", "实例原型构建模块"),
        ("method", "SG-PL", "提示引导预测模块"),
        ("method", "MCRF", "Conditional Random Field"),
        ("method", "MCRF", "CRF"),
        ("method", "Sparse Gated Attention", "Gated Attention"),
        ("method", "Sparse Gated Attention", "Multi-Head Attention"),
    ],
)
def test_related_variants_components_and_subtopics_remain_separate(kind, canonical, separate):
    registry = EntityRegistry()
    assert registry.resolve(kind, canonical)["canonical_id"] != registry.resolve(kind, separate)["canonical_id"]


def test_ner_is_not_merged_across_method_and_topic_types():
    registry = EntityRegistry()
    topic = registry.resolve("topic", "NER")
    method = registry.resolve("method", "NER")
    assert topic["canonical_id"] != method["canonical_id"]
    assert method["name"] == "NER"
    assert registry.resolve("method", "Named Entity Recognition")["canonical_id"] != method["canonical_id"]


def test_dataset_alias_does_not_select_method_or_topic():
    registry = EntityRegistry()
    assert registry.resolve("dataset", "LoRA")["canonical_id"] != registry.resolve("method", "LoRA")["canonical_id"]


def test_resolution_order_does_not_change_id_or_authoritative_chinese_label():
    first, second = EntityRegistry(), EntityRegistry()
    left = first.resolve("method", "低秩适应")
    first.resolve("method", "LoRA")
    second.resolve("method", "LoRA")
    right = second.resolve("method", "Low-Rank Adaptation (LoRA)")
    assert left == right
    assert first.records() == second.records()


def test_explicit_alias_conflict_is_rejected_after_normalization():
    with pytest.raises(ValueError, match="显式别名发生冲突"):
        EntityRegistry([{"type": "method", "name": "Other Technique", "aliases": ["LOW RANK ADAPTATION (LORA)"]}])


def test_declared_alias_can_be_reused_by_a_different_entity_type():
    registry = EntityRegistry([{"type": "topic", "name": "Other Topic", "aliases": ["LoRA"]}])
    assert registry.resolve("topic", "LoRA")["name"] == "Other Topic"
    assert registry.resolve("method", "LoRA")["name"] == "LoRA"


def test_repeated_declaration_extends_the_same_canonical_alias_set():
    registry = EntityRegistry([{"type": "method", "name": "LoRA", "aliases": ["Explicit Additional LoRA Alias"]}])
    canonical = registry.resolve("method", "LoRA")
    extra = registry.resolve("method", "Explicit Additional LoRA Alias")
    assert canonical == extra
    assert canonical["name_zh"] == "低秩适配"
    assert "Low-Rank Adaptation (LoRA)" in canonical["aliases"]


def test_conflicting_chinese_display_names_are_rejected():
    with pytest.raises(ValueError, match="中文展示名称发生冲突"):
        EntityRegistry([{"type": "method", "name": "LoRA", "name_zh": "另一个名称"}])


def test_existing_canonical_ids_are_not_rebased_to_long_or_translated_names():
    registry = EntityRegistry()
    assert registry.resolve("method", "低秩适配")["canonical_id"] == entity_id("method", "LoRA")
    assert registry.resolve("topic", "NER")["canonical_id"] == entity_id("topic", "Named Entity Recognition")
    for record in DEFAULT_ALIASES:
        assert registry.resolve(record["type"], record["name"])["canonical_id"] == entity_id(record["type"], record["name"])


def test_unregistered_parentheses_are_not_discarded():
    registry = EntityRegistry()
    assert registry.resolve("method", "A Method (variant one)")["canonical_id"] != registry.resolve("method", "A Method (variant two)")["canonical_id"]
