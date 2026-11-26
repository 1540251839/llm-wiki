import hashlib

from fastapi.testclient import TestClient

from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.qa.context import assemble_context
from researchwiki.qa.query import plan_question
from researchwiki.qa.verification import answer_body, normalize_answer_citations, verify_answer
from researchwiki.web.app import create_app


def verdict(statement, quote):
    sources = [{"citation_index": 1, "provenance": [{
        "source_hash_verified": True, "page_number": 1, "char_start": 0,
        "char_end": len(quote), "evidence_text": quote,
    }]}]
    return verify_answer(statement + " [1].", sources)[0]


def test_formatted_answer_keeps_citations_and_checks_only_research_statements():
    quote = "The method uses image features. The method uses text features."
    spans = [{"source_hash_verified": True, "page_number": 1, "char_start": 0,
              "char_end": len(quote), "evidence_text": quote}]
    sources = [{"citation_index": i, "provenance": spans} for i in (1, 2)]
    answer = ("**方法设计**\n1. **工作原理**：The method uses image features. 【１，2】\n"
              "2) 它也使用文本特征［2］。\n\n### **来源：**\n- [1] Paper A\n- [2] Paper B")
    assert "features. [1][2]" in normalize_answer_citations(answer)
    assert normalize_answer_citations("[1, 99] [2–5]") == "[1][99] [2–5]"
    assert "Paper A" not in answer_body(answer)
    checks = verify_answer(answer, sources)
    assert [(row["citation_indices"], row["status"]) for row in checks] == [
        ([1, 2], "supported"), ([2], "partial")]
    for heading in ("**Sources**", "来源：", "## 参考文献"):
        assert not verify_answer(heading + "\n[1] Paper A", sources)
    for line in ("**准确率为 95%**", "2) 模型没有提升性能", "### 不显著", "90%", "2. 90%", "[1]"):
        assert verify_answer(line, sources)[0]["status"] == "insufficient"
    assert verify_answer("由图像提供特征【1、99】。", sources)[0]["citation_exists"] is False
    sources[1]["provenance"] = []
    assert verify_answer("由图像提供特征 [1,2]。", sources)[0]["status"] == "insufficient"


def test_terminal_citation_can_cover_only_an_exact_preceding_sentence_in_same_paragraph():
    quote = "实验使用文本。模型使用图像。准确率没有提高。"
    sources = [{"citation_index": 1, "provenance": [{
        "source_hash_verified": True, "page_number": 1, "char_start": 0,
        "char_end": len(quote), "evidence_text": quote,
    }]}]
    assert [row["status"] for row in verify_answer("实验使用文本。模型使用图像 [1]。", sources)] == [
        "supported", "supported"]
    for uncited in ("从未见过的论断", "准确率提高", "准确率提高 99%"):
        checks = verify_answer(uncited + "。模型使用图像 [1]。", sources)
        assert not checks[0]["citation_exists"] and checks[0]["status"] == "insufficient"
    assert not verify_answer("实验使用文本。\n模型使用图像 [1]。", sources)[0]["citation_exists"]


def test_extractive_check_preserves_whole_values_units_and_negation():
    for statement, quote in [
        ("Test accuracy was 9", "Test accuracy was 90% on Weibo."),
        ("Test accuracy was 90", "Test accuracy was 90% on Weibo."),
        ("BiGCN improves accuracy on Weibo", "We found no evidence that BiGCN improves accuracy on Weibo."),
        ("BiGCN improves accuracy on Weibo", "BiGCN did not improve accuracy on Weibo."),
        ("该模型提高准确率", "该模型未提高准确率。"),
    ]:
        assert verdict(statement, quote)["status"] == "conflict"
    assert verdict("BiGCN improves accuracy on Weibo", "Despite no augmentation, BiGCN improves accuracy on Weibo.")["status"] == "partial"
    wrapped = "We found no evidence that\nBiGCN improves accuracy on Weibo."
    assert verdict("BiGCN improves accuracy on Weibo", wrapped)["status"] == "conflict"
    assert verdict(wrapped.replace("\n", " ").rstrip("."), wrapped)["status"] == "supported"
    assert verdict("We capture interactions", "We capture interac-\ntions.")["status"] == "supported"
    assert verdict("模型在测试集上的召回率为 90%", "Test recall was 90%.")["numerical_check"] == "matched"


def test_parallel_measurements_bind_each_value_to_its_setting():
    quote = "Weibo accuracy was 92% and PHEME accuracy was 80%."
    assert verdict("Weibo accuracy reached 80% and PHEME accuracy reached 92%", quote)["status"] == "conflict"
    assert verdict("Weibo accuracy reached 92% and PHEME accuracy reached 80%", quote)["numerical_check"] == "matched"
    assert verdict(quote.rstrip("."), "Results follow. " + quote)["status"] == "supported"
    parallel = "Weibo and PHEME accuracy was 92% and 80%, respectively."
    assert verdict("Weibo and PHEME accuracy reached 80% and 92%, respectively", parallel)["status"] == "insufficient"
    quote = "OurModel precision was 75% and recall was 83%."
    assert verdict("OurModel precision reached 83% and recall reached 75%", quote)["status"] == "conflict"
    quote = "OurModel precision was 75% and recall was 83%. Baseline recall was 89%."
    assert verdict("OurModel precision reached 75% and recall reached 89%", quote)["status"] == "conflict"


def test_tight_budget_packs_multiple_hash_checked_excerpts():
    rows = []
    for index in range(8):
        source_id = f"{index:064x}"
        content = "Valid evidence. " * 20
        rows.append({"title": f"Study {index}", "content": content, "evidence_type": "raw_excerpt",
                     "sources": [{"source_id": source_id, "original_name": "sample.pdf",
                                  "source_hash_verified": True, "verification_status": "raw_excerpt",
                                  "page_number": 1, "char_start": 0, "char_end": len(content),
                                  "locator": f"page:1#chars=0-{len(content)}", "evidence_text": content}]})
    config = {"max_context_chars": 8000, "response_reserve_chars": 4000, "prompt_overhead_chars": 1200,
              "source_ids": [r["sources"][0]["source_id"] for r in rows]}
    text, included, stats = assemble_context("results", rows, config)
    assert len(included) >= 6
    assert len(text) <= stats["used_chars"] <= 2800
    for item in included:
        span, = item["context_sources"]
        assert span["locator"] in text and span["source_id"] in text
        assert span["evidence_text"] == item["context_excerpt"] and len(span["evidence_text"]) == span["char_end"]


def test_resolve_conversation_order_and_catalogued_answer_entities():
    previous = [{"question": "比较 RGCL 和 CHARM", "answer": "SECRET_INVENTED"}]
    catalog = [("CHARM", "CHARM"), ("RGCL", "RGCL")]
    assert plan_question("前者的损失函数呢？", history=previous, aliases=catalog)["entities"] == ["RGCL"]
    assert plan_question("后者的损失函数呢？", history=previous, aliases=catalog)["entities"] == ["CHARM"]
    previous += [{"question": "后者的损失函数呢？", "answer": "模型采用了两个组件。"}]
    assert plan_question("它的结论呢？", history=previous, aliases=catalog)["entities"] == ["CHARM"]
    previous = [{"question": "哪种方法处理标签噪声？", "answer": "RGCL [1]。SECRET_INVENTED 99%。"}]
    plan = plan_question("它如何处理噪声？", history=previous, aliases=catalog)
    assert plan["entities"] == ["RGCL"] and "99" not in str(plan) and "SECRET" not in str(plan)


def test_pronoun_preserves_previously_named_paper_scope_across_http_turns(tmp_path):
    config = load_config(tmp_path)
    first_title = "Rumor Detection on Social Media"
    ids = []
    for index, title in enumerate((first_title, "Benchmarking Analysis on Other Platforms")):
        source = tmp_path / f"{index}.md"
        source.write_text(f"# {title}\n\n## Limitations\n\nThe limitations include dependence on missing labels.\n")
        ingest(config, source, quality_mode="basic")
        ids.append(hashlib.sha256(source.read_bytes()).hexdigest())
    client = TestClient(create_app(tmp_path))
    client.app.state.config.llm["api_key"] = ""
    payload = {"question": "它的局限呢？",
               "history": [{"question": f"{first_title} 的研究任务是什么？", "answer": "模型研究谣言。"}]}
    for scope in ({}, {"source_ids": ids}):
        result = client.post("/api/ask", json={**payload, **scope}).json()
        assert result["query_plan"]["entities"] == [first_title]
        assert {r["source_id"] for r in result["source_coverage"] if r["included"]} == {ids[0]}
        assert {span["source_id"] for src in result["sources"] for span in src["provenance"]} == {ids[0]}
    other = client.post("/api/ask", json={"question": f"{first_title} 的局限是什么？",
                                         "source_ids": ids[1:]}).json()
    assert other["sources"] == []
