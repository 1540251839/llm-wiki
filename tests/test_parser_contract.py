"""Adapter contracts preserve original evidence independently of display data."""
import zipfile

import pytest

from researchwiki.models import DocumentBlock, Page, ParsedDocument
from researchwiki.parsing import ParserAdapter, parse_file, register_parser
from researchwiki.parsing import registry


def test_text_parser_keeps_original_offsets_and_separate_markdown(tmp_path):
    original = "Introduction\nA paragraph about scholarly evidence.\n\n2 Methods\nA second paragraph."
    path = tmp_path / "paper.txt"
    path.write_text(original)
    document = parse_file(path)
    assert document.parser_id == "text"
    assert document.parser_version == "text-paragraphs-1"
    assert document.text == original == document.pages[0].text
    assert "## Introduction" in document.markdown
    assert document.enhancements == []
    for block in document.blocks:
        assert original[block.char_start:block.char_end] == block.text


def test_explicit_parser_adapter_is_replaceable_without_changing_consumers(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "_PARSERS", {})
    path = tmp_path / "paper.txt"
    path.write_text("Original evidence.")
    def parse(source):
        original = source.read_text()
        return ParsedDocument(original, [Page(1, original)], enhancements=[
            {"kind": "caption", "text": "Generated description is not source evidence."}])
    register_parser(ParserAdapter("alternative", "alternative-v1", (".txt",), parse))
    document = parse_file(path, backend="alternative")
    assert document.parser_id == "alternative"
    assert document.parser_version == "alternative-v1"
    assert document.enhancements[0]["kind"] == "caption"
    assert "Generated" not in document.text + document.markdown
    # Explicit selection does not silently replace the normal default.
    assert parse_file(path).parser_id == "text"
    with pytest.raises(ValueError):
        parse_file(path, backend="missing-engine")


def test_invalid_parser_offsets_and_generated_source_text_are_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "_PARSERS", {})
    path = tmp_path / "paper.txt"
    path.write_text("Original evidence.")
    for name, result in (
        ("bad-span", ParsedDocument("Original evidence.", [Page(1, "Original evidence.")],
            [DocumentBlock("b", 1, "", "text", "invented", char_start=0, char_end=7)])),
        ("bad-text", ParsedDocument("A generated conclusion.", [Page(1, "Original evidence.")])),
    ):
        register_parser(ParserAdapter(name, "v1", (".txt",), lambda _, result=result: result))
        with pytest.raises(ValueError):
            parse_file(path, backend=name)


def test_docx_assets_are_embedded_references_not_model_text(tmp_path):
    path = tmp_path / "paper.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Original document text.</w:t></w:r></w:p></w:body></w:document>')
        archive.writestr("word/media/image1.png", b"embedded image bytes")
    document = parse_file(path)
    assert document.parser_id == "office-xml"
    assert document.text == "Original document text."
    assert document.assets[0].uri == "zip-member:word/media/image1.png"
    assert "zip-member:word/media/image1.png" in document.markdown
    assert not document.enhancements


def test_custom_parser_identity_survives_extract_review_compile_and_qa(tmp_path, monkeypatch):
    import hashlib
    import json
    from researchwiki.app import ingest
    from researchwiki.compilation import CompilationService
    from researchwiki.config import load_config
    from researchwiki.index.database import Database
    from researchwiki.qa.retrieval import retrieve_hybrid
    from researchwiki.verification import ClaimsService

    monkeypatch.setattr(registry, "_PARSERS", {})
    statement = "Adapter Method uses ExactSet for testing."
    def custom_layout(source):
        text = source.read_text().replace("LAYOUT HEADER\n", "")
        return ParsedDocument(text, [Page(1, text)])
    # Deliberately share the builtin text version: identity needs BOTH id and version.
    register_parser(ParserAdapter("test-layout", "text-paragraphs-1", (".txt",), custom_layout))
    config = load_config(tmp_path)
    config.parser["backend"] = "test-layout"
    original = tmp_path / "paper.txt"
    original.write_text("LAYOUT HEADER\nA Study of Adapter Evidence\nAbstract: We study evidence provenance.\n" + statement)
    source_id = hashlib.sha256(original.read_bytes()).hexdigest()
    class Model:
        enabled = True
        def structured(self, *_args, **_kwargs):
            return {"title": "A Study of Adapter Evidence", "abstract": "We study evidence provenance.",
                    "methods": [{"name": "Adapter Method"}], "datasets": [{"name": "ExactSet"}],
                    "claims": [{"statement": statement, "claim_type": "experiment_result",
                                "evidence": {"quote": statement, "parser_id": "forged-model-parser"}}]}
    result = ingest(config, original, quality_mode="standard", llm_client=Model())
    assert result["status"] == "indexed", result
    payload = json.loads((tmp_path / "data" / "extractions" / (source_id + ".json")).read_text())
    assert payload["extraction_meta"]["parser_id"] == "test-layout"
    assert payload["claims"][0]["evidence"]["parser_id"] == "test-layout"
    config.parser["backend"] = "auto"  # Existing facts retain their original engine.
    claims = ClaimsService(config)
    claim = next(item for item in claims.load(source_id)["claims"] if item["statement"] == statement)
    checked = claims.review(source_id, claim["claim_id"], "supported", "Checked original source")
    assert checked["evidence"]["parser_id"] == "test-layout"
    assert checked["evidence"]["char_start"] == original.read_text().replace("LAYOUT HEADER\n", "").index(statement)
    assert CompilationService(config).run()["status"] == "succeeded"
    from researchwiki.extraction.metadata_refresh import refresh_bibliography
    refresh_bibliography(config, [source_id], apply=True)
    sidecar = json.loads((tmp_path / "data" / "bibliography" / (source_id + ".json")).read_text())
    assert sidecar["parser_id"] == "test-layout"
    preserved = next(item for item in claims.load(source_id)["claims"] if item["claim_id"] == claim["claim_id"])
    assert preserved["verification"]["method"] == "human_review"
    database = Database(config.db_path)
    try:
        evidence = retrieve_hybrid(config, database, "Adapter Method ExactSet", evidence_scope="wiki")
        assert evidence
        assert all(item["sources"][0]["parser_id"] == "test-layout" for item in evidence)
        # Updating an adapter invalidates historical offsets; do not quietly
        # revalidate them with a different parser or the current UI default.
        register_parser(ParserAdapter("test-layout", "layout-v2", (".txt",), custom_layout), replace=True)
        assert retrieve_hybrid(config, database, "Adapter Method ExactSet", evidence_scope="wiki") == []
        with pytest.raises(ValueError, match="parser identity/version"):
            claims.review(source_id, claim["claim_id"], "supported", "Must fail closed")
        assert CompilationService(config).run()["status"] == "failed"
    finally:
        database.close()


def test_parser_identity_invalidates_generation_checkpoint_even_when_text_and_version_match(tmp_path):
    from researchwiki.extraction.paper import extract_paper
    text = "A Study of Evidence\nThe MethodX model improves retrieval accuracy."
    class Model:
        enabled = True
        calls = 0
        def structured(self, *_args, **_kwargs):
            self.calls += 1
            return {"title": "A Study of Evidence", "abstract": "The MethodX model improves retrieval accuracy."}
    model = Model()
    first = ParsedDocument(text, [Page(1, text)], parser_id="layout-one", parser_version="shared-version")
    second = ParsedDocument(text, [Page(1, text)], parser_id="layout-two", parser_version="shared-version")
    extract_paper(first, model, checkpoint_dir=tmp_path / "checkpoints")
    extract_paper(first, model, checkpoint_dir=tmp_path / "checkpoints")
    assert model.calls == 1
    extract_paper(second, model, checkpoint_dir=tmp_path / "checkpoints")
    assert model.calls == 2


def test_human_review_cannot_transfer_to_a_different_parser_identity():
    from researchwiki.models import StructuredPaper
    from researchwiki.verification.claims import verify_paper
    sentence = "MethodA improves retrieval accuracy."
    paper = StructuredPaper("A Study of Methods", claims=[{"statement": sentence}])
    first = ParsedDocument(sentence, [Page(1, sentence)], parser_id="adapter-one", parser_version="v1")
    second = ParsedDocument(sentence, [Page(1, sentence)], parser_id="adapter-two", parser_version="v1")
    prior = verify_paper(paper, first, "a" * 64)
    prior["claims"][0]["verification"].update(method="human_review", status="contradicted")
    same = verify_paper(paper, first, "a" * 64, existing=prior)
    assert same["claims"][0]["verification"]["status"] == "contradicted"
    changed = verify_paper(paper, second, "a" * 64, existing=prior)
    assert changed["claims"][0]["verification"]["method"] == "deterministic_extractive"
    assert changed["claims"][0]["evidence"]["parser_id"] == "adapter-two"


def test_version_only_legacy_metadata_rejects_an_upgraded_builtin(tmp_path, monkeypatch):
    from researchwiki.models import StructuredPaper
    from researchwiki.parsing.registry import parse_for_paper
    from researchwiki.verification.claims import verify_paper
    monkeypatch.setattr(registry, "_PARSERS", {})
    path = tmp_path / "paper.txt"
    path.write_text("MethodA improves retrieval accuracy.")
    old_paper = StructuredPaper("A Study of Methods", quality={"parser_version": "text-paragraphs-1"})
    assert parse_for_paper(path, old_paper).parser_version == "text-paragraphs-1"
    register_parser(ParserAdapter("text", "text-paragraphs-2", (".txt",),
                                 lambda source: ParsedDocument(source.read_text(), [Page(1, source.read_text())])), replace=True)
    with pytest.raises(ValueError, match="parser identity/version"):
        parse_for_paper(path, old_paper)
    with pytest.raises(ValueError, match="parser identity/version"):
        verify_paper(old_paper, parse_file(path), "a" * 64)
