from researchwiki.app import initialize
from researchwiki.compilation import CompilationService
from researchwiki.config import load_config
from researchwiki.models import EntityMention
from researchwiki.wiki.attribution import dataset_statistics, research_limitation
from researchwiki.wiki.refine import scoped_item
from test_compilation_claims_v03 import source


def test_shared_dataset_facts_respect_named_variants_and_roles(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    base, variant = "SignalCheck", "Multilingual SignalCheck"
    first = "SignalCheck contains 600 examples."
    second = "We introduced Multilingual SignalCheck, a dataset of 900 examples."
    both = "We compare SignalCheck with Multilingual SignalCheck for multilingual evaluation."
    inputs = [(first, [base]), (second, [base, variant]), (both, [base, variant])]
    source(config, "Diagnostic Benchmarks\n\n" + "\n\n".join(t for t, _ in inputs),
           title="Diagnostic Benchmarks", datasets=[EntityMention(base), EntityMention(variant)],
           claims=[{"statement": t, "claim_type": "dataset", "evidence": {"quote": t},
                    "entities": [{"name": n, "type": "dataset"} for n in names]} for t, names in inputs])
    svc = CompilationService(config)
    specs = {s["title"]: s for s in svc._specs(svc._sources()[0])}
    statements = lambda s: {c["statement"] for _, c in specs[s]["claims"]}
    assert statements(base) == {first, both}
    assert statements(variant) == {second, both}
    assert statements("Diagnostic Benchmarks") == {first, second, both}
    spec = specs[base]
    sid = spec["contributors"][0][0].source_id
    refs = [{"source_id": sid, "evidence_text": t} for t in (first, second)]
    assert not scoped_item(spec, {"field": "size", "text": "900 examples."}, refs)
    assert scoped_item(spec, {"field": "size", "text": "600 examples."}, refs)
    contrast = [{"source_id": sid, "evidence_text": "SignalCheck contains 600 examples, whereas Multilingual SignalCheck contains 900."}]
    assert scoped_item(spec, {"field": "size", "text": "600 examples."}, contrast)
    assert not scoped_item(spec, {"field": "size", "text": "900 examples."}, contrast)
    assert spec["id"] in spec["name_indexes"][sid].in_text("dataset", "We use Signal-\nCheck for testing.")
    assert spec["id"] not in spec["name_indexes"][sid].in_text("dataset", "SignalCheck-v2 has more examples.")


def test_method_definition_needs_a_general_definition_and_keeps_baseline_scoped(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    baseline = "We use VectorNet as our image baseline."
    definition = "VectorNet is a pretrained language model for sequences."
    source(config, "Image Study\n\n" + baseline, title="Image Study",
           methods=[EntityMention("VectorNet", "A baseline with a special pooling token.", "单模态基线")],
           claims=[{"statement": baseline, "claim_type": "method", "evidence": {"quote": baseline}}])
    source(config, "Encoder Study\n\n" + definition, title="Encoder Study",
           methods=[EntityMention("VectorNet")],
           claims=[{"statement": definition, "claim_type": "method", "evidence": {"quote": definition}}])
    service = CompilationService(config)
    assert service.run()["status"] == "succeeded"
    entry = next(p for p in service.manifest()["pages"] if p["type"] == "method")
    text = (tmp_path / entry["path"]).read_text()
    intro, studies = text.split("## 所属论文与应用场景", 1)
    assert definition in intro and "baseline" not in intro
    assert "单模态基线" in studies and "A baseline with a special pooling token." in studies


def test_statistics_preserve_untyped_values_and_annotation_is_not_size():
    text = ("3,728 test cases; 68.8% labelled as hateful; "
            "four out of five annotators agreed on the gold label in 99.4% of cases; "
            "80/20 train/test split; average length 8.87 words")
    assert [label for label, _ in dataset_statistics(text)] == [
        "样本数量", "类别分布", "标注一致性", "数据划分", "其他统计"]
    assert not scoped_item({"type": "dataset"}, {"field": "size", "text": "标注一致性为 99.4%"}, [])
    assert [label for label, _ in dataset_statistics("29 tests; 3,728 labelled entries; 616 annotated samples")] == [
        "其他统计", "样本数量", "样本数量"]


def test_parser_diagnostics_are_not_authors_limitations():
    assert not research_limitation("参考文献[41]题名被截断，无法确认完整题名。")
    assert not research_limitation("本片段未给出具体超参数。")
    assert research_limitation("该方法依赖标注完整的参考文献列表，适用范围有限。")
    assert research_limitation("Input sequences are truncated to 512 tokens.")


def test_same_named_dataset_and_method_need_explicit_roles(tmp_path):
    config = load_config(tmp_path)
    initialize(config)
    examples = {
        "dataset": [
            "We introduced Echo, a suite of functional tests for multilingual detection.",
            "On Echo, the French classifier performs worse than the Spanish model.",
            "Upon review, experts found that disagreement in Echo stemmed from annotators applying inconsistent guidelines.",
            "Our classifier performs well on held-out test sets (Table 6) as well as Echo (Table 7).",
        ],
        "method": ["Echo is a neural model for multilingual classification."],
        "unknown": ["We use Echo for this experiment."],
    }
    sentences = [s for group in examples.values() for s in group]
    source(config, "Dual Roles\n\n" + "\n\n".join(sentences), title="Dual Roles",
           datasets=[EntityMention("Echo")], methods=[EntityMention("Echo")],
           claims=[{"statement": sentence, "claim_type": "method", "evidence": {"quote": sentence},
                    "entities": [{"name": "Echo", "type": role} for role in ("method", "dataset")]} for sentence in sentences])
    compiler = CompilationService(config)
    specs = {s["type"]: s for s in compiler._specs(compiler._sources()[0])}
    assert {c["statement"] for _, c in specs["paper"]["claims"]} == set(sentences)
    for role in ("method", "dataset"):
        assert {c["statement"] for _, c in specs[role]["claims"]} == set(examples[role])
    sid = specs["dataset"]["contributors"][0][0].source_id
    ref = {"source_id": sid, "evidence_text": examples["dataset"][0]}
    assert not scoped_item(specs["method"], {"field": "definition", "text": "Echo is a classification model."}, [ref])
    assert scoped_item(specs["dataset"], {"field": "origin", "text": examples["dataset"][0]}, [ref])
