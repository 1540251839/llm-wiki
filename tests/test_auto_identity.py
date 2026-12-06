import pytest

from researchwiki.wiki.auto_identity import auto_identity_blocks, auto_identity_reason


@pytest.mark.parametrize(("kind", "left", "right"), [
    ("method", "Attentive Graph Encoder", "ＡＴＴＥＮＴＩＶＥ Graph Encoder"),
    ("method", "Graph-based Ranker", "graph based ranker"),
    ("topic", "图 文融合", "图文融合"),
    ("dataset", "BridgeCheck", "Bridge Check"),
    ("topic", "Multi-modal Rumour Detection", "Multimodal rumor detection"),
    ("method", "Data Set Encoders", "dataset encoder"),
    ("method", "Graph Convolutional Network", "Graph Convolutional Networks"),
    ("method", "Graph Convolutional Network (GCN)", "Graph Convolutional Networks"),
    ("topic", "Named Entity Recognition", "Named Entity Recognition (NER)"),
    ("method", "Low-Rank Adaptation", "Low-Rank Adaptation (LoRA)"),
    ("method", "Cross-modal Redundancy Reduction", "Cross-modal Redundancy Reduction (CRR)"),
    ("method", "Chain-of-Description (CoD) prompting", "chain-of-description prompting"),
    ("topic", "Hateful Memes Classification", "Hateful meme classification"),
    ("method", "Temporal Convolutonal Network", "Temporal Convolutional Network"),
    ("method", "Temporal Representaiton Network", "Temporal Representation Network"),
    ("method", "Ocnvolutional Encoder", "Convolutional Encoder"),
])
def test_safe_name_differences_are_symmetric(kind, left, right):
    reason = auto_identity_reason(kind, left, right)
    assert reason and auto_identity_reason(kind, right, left) == reason
    assert set(auto_identity_blocks(left)).intersection(auto_identity_blocks(right))


@pytest.mark.parametrize(("kind", "left", "right"), [
    ("dataset", "MHC", "MULTILINGUAL HATECHECK (MHC)"),
    ("dataset", "mhc", "MHC (Multilingual HateCheck)"),
    ("method", "KGAT", "Knowledge Guided Attention Transformer"),
    ("method", "LoRA", "Low-Rank Adaptation (LoRA)"),
])
def test_standalone_short_form_requires_scoped_proof(kind, left, right):
    assert not auto_identity_reason(kind, left, right)
    assert auto_identity_reason(kind, left, right, explicit_alias=True)
    assert auto_identity_reason(kind, right, left, explicit_alias=True)
    assert set(auto_identity_blocks(left)).intersection(auto_identity_blocks(right))


@pytest.mark.parametrize(("kind", "left", "right"), [
    ("dataset", "HateCheck", "MULTILINGUAL HATECHECK (MHC)"),
    ("dataset", "HATECHECK", "MULTILINGUAL HATECHECK"),
    ("dataset", "TweetEval", "TweetEval (irony)"),
    ("dataset", "Benchmark v1.1", "Benchmark v1-1"),
    ("dataset", "Twitter15", "Twitter16"),
    ("dataset", "English Benchmark", "Spanish Benchmark"),
    ("dataset", "Evaluation Network (EN)", "Evaluation Network"),
    ("dataset", "Standard Tweets", "Standard Tweet"),
    ("method", "Text Encoder", "Text Encoder Base"),
    ("method", "Text Encoder", "Text Encoder w/o context"),
    ("method", "Atomic Recurrent Network (ARN)", "Adaptive Reasoning Network (ARN)"),
    ("method", "ALFUS-CA", "ALFUS-SA"),
    ("method", "ALFUS-CA", "ALFUS SA"),
    ("method", "BERT", "RoBERTa"),
    ("method", "CNN", "CNN-based method"),
    ("method", "Plain Method+", "Plain Method"),
    ("topic", "Causal Discovery Network", "Casual Discovery Network"),
    ("topic", "Modality-independent features", "Modality-dependent features"),
    ("topic", "Signal Suppression", "Signal Expression"),
    ("paper", "Paper Title", "PAPER TITLE"),
])
def test_identity_cannot_discard_qualifiers_or_infer_arbitrary_aliases(kind, left, right):
    for first, second in [(left, right), (right, left)]:
        assert not auto_identity_reason(kind, first, second, explicit_alias=True)
