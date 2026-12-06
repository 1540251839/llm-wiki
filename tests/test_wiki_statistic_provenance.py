from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from researchwiki.models import Page, ParsedDocument
from researchwiki.wiki.applications import statistic_reference


def statistic(text, field, role="对比参照"):
    paper = SimpleNamespace(source_id="a" * 64, entity_aliases=(), document=ParsedDocument(
        text=text, pages=[Page(1, text)], parser_id="plain", parser_version="1"))
    return statistic_reference(paper, {"id": "dataset:test", "type": "dataset",
                                      "title": "DemoSet", "aliases": []}, None, role, field)


def test_unique_statistic_retains_context_for_secondary_report():
    quote = "four out of five annotators agreed on 99.4% of cases"
    sentence = "On the original DemoSet (Li et al., 2021), " + quote + "."
    text = "Results.\n" + sentence + " A separate question remains open."
    link = statistic(text, quote)
    assert "该论文转述" in link
    params = parse_qs(urlsplit(link.split("](")[1].rstrip(")")).query)
    assert text[int(params["start"][0]):int(params["end"][0])].strip() == sentence
    assert params["page"] == ["1"] and "parser_version" in params
    assert "该论文转述" not in statistic(text, quote, role="用于评估")
    own = "On the original DemoSet (Li et al., 2021), we observe that " + quote + "."
    own_reference = statistic(own, quote)
    assert "原文第 1 页" in own_reference and "该论文转述" not in own_reference


def test_statistic_with_ambiguous_numeric_or_missing_span_remains_pending():
    field = "230 test cases"
    assert "原文" in statistic("This corpus includes " + field + ".", field)
    assert statistic("Both use " + field + ". We selected " + field + ".", field) == " · 待核验"
    assert statistic("This corpus contains 1230 test cases.", field) == " · 待核验"
    assert statistic("The authors did not give a sample count.", field) == " · 待核验"
