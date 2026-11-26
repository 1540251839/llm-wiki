from researchwiki.qa.engine import _snippets, answer_with_metadata


def original(text, *, section="Methods", title="An evidence study", sid="a", offset=100):
    return {"title": title, "retrieval_signals": ["original_text"], "content": text,
            "evidence_type": "raw_excerpt", "verification_status": "raw_excerpt",
            "retrieval_key": f"raw:{sid}:3:{offset}:{offset + len(text)}",
            "sources": [{"source_id": sid, "page_number": 3, "section": section,
                         "char_start": offset, "char_end": offset + len(text),
                         "locator": f"page:3#chars={offset}-{offset + len(text)}",
                         "source_hash_verified": True, "evidence_text": text}]}


def test_fallback_joins_wrapped_sentences_and_retains_the_exact_source():
    text = ("lutional approach for misinformation identification.\n"
            "The DT-Rank method uses\na set of regular expressions to classify posts. "
            "Its classifica-\ntion decisions rely on graph-\nbased rules. "
            "The last method uses")
    item = original(text)
    # The first/last fragments are physically clipped. Only complete sentences survive.
    snippets = _snippets("DT-Rank method classification", item)
    assert snippets == ["The DT-Rank method uses\na set of regular expressions to classify posts.",
                        "Its classifica-\ntion decisions rely on graph-\nbased rules."]
    result = answer_with_metadata("DT-Rank method classification", [item])
    assert result["mode"] == "local_evidence"
    assert "The DT-Rank method uses a set of regular expressions to classify posts. [1]" in result["answer"]
    assert "classification decisions rely on graph-based rules." in result["answer"]
    assert all(claim["source_quote"] in text for claim in result["claims"])
    assert result["sources"][0]["provenance"][0]["evidence_text"] == text
    assert result["sources"][0]["verification_status"] == "raw_excerpt"


def test_fallback_does_not_join_chunk_edges_or_quote_the_bibliography():
    broken = [original("The DT-Rank method uses", offset=0), original("a set of regular expressions.", offset=23)]
    refs = original("The DT-Rank method uses regular expressions.", section="References")
    noisy = original("# Findings\n\nThis paragraph discusses a different subject.\nReferences\n"
                     "The DT-Rank method uses regular expressions.\n")
    answer = answer_with_metadata("DT-Rank expressions", [*broken, refs, noisy])
    assert answer["mode"] == "no_evidence" and not answer["claims"]
    assert not _snippets("embedding results", original("How good were the embedding results?"))


def test_paragraphs_caps_and_shared_numbering():
    clipped = original("The estimator " + "scales " * 160 + "with noise.")
    assert not _snippets("estimator noise", clipped)
    chinese = original("估计器用局部权重过\n滤图结构噪声。\n\n另一个方法仅用于分词。")
    first = original("The estimator separates overlapping signals.", offset=15)
    second = original("The estimator also resolves ties.", offset=90)
    answer = answer_with_metadata("局部权重 estimator", [chinese, first, second])
    assert "局部权重过滤图结构噪声。" in answer["answer"]
    assert answer["answer"].count("**An evidence study**") == 1
    assert answer["citations"]["used"] == [1, 2, 3]


def test_generic_method_hit_in_long_parent_does_not_answer_noise_treatment():
    text = ("The DT-Rank method uses a set of regular expressions. "
            "The sampling method operates on smaller windows. "
            "We filter noisy labels by comparing annotations from independent reviewers.")
    result = answer_with_metadata("处理噪声有哪些方法", [original(text)])
    assert result["mode"] == "local_evidence"
    assert [c["text"] for c in result["claims"]] == ["We filter noisy labels by comparing annotations from independent reviewers."]


def test_complete_lowercase_identifiers_and_sentences_with_source_urls():
    text = ("word2vec represents neighboring words using vectors. "
            "Table 3 describes the vectors in our release at https://example.org/data.")
    selected = _snippets("vectors", original(text))
    assert selected == ["word2vec represents neighboring words using vectors.",
                        "Table 3 describes the vectors in our release at https://example.org/data."]


def test_offline_dataset_answer_keeps_both_names_across_a_wrapped_url():
    text = "We construct two microblog datasets using Twitter (www.\ntwitter.com) and Sina Weibo (weibo.com)."
    result = answer_with_metadata("Twitter Weibo datasets", [original(text)])
    assert result["claims"][0]["source_quote"] == text
    assert "Twitter (www.twitter.com) and Sina Weibo (weibo.com). [1]" in result["answer"]
