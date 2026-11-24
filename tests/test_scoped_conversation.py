import hashlib
import json

from fastapi.testclient import TestClient
from researchwiki.app import ingest
from researchwiki.config import load_config
from researchwiki.qa.query import plan_question
from researchwiki.qa.verification import verify_answer
from researchwiki.web.app import create_app


def test_followup_and_complex_rewrite_are_queries_only():
    class Rewrite:
        enabled = True
        calls = 0

        def generate(self, system, prompt, **kwargs):
            self.calls += 1
            return '{"query":"RGCL CHARM limitations"}'

    history = [{"question": "RGCL 的创新是什么？", "answer": "FABRICATED 99%"}]
    plan = plan_question("它的损失函数呢？", history=history)
    assert "RGCL" in plan["standalone_question"] and plan["queries"][0] == "它的损失函数呢？"
    model = Rewrite()
    plan = plan_question("与 CHARM 相比有什么不足？", history=[*history, {"question":"它的损失函数呢？"}], model=model)
    assert set(plan["entities"]) == {"RGCL","CHARM"} and model.calls == 1
    assert plan["intent"] == "literature_comparison" and "FABRICATED" not in json.dumps(plan)


def test_http_scope_conversation_coverage_and_stream(tmp_path):
    config = load_config(tmp_path)
    ids = []
    for i,name in enumerate(("AlphaModel","BetaModel","Distractor")):
        source = tmp_path / (name + ".md")
        source.write_text(f"# Paper About {name} Benchmarks\n\n## Results\n\n{name} uses DatasetExample for testing.\n",
                          encoding="utf-8")
        ingest(config, source, quality_mode="basic")
        ids.append(hashlib.sha256(source.read_bytes()).hexdigest())
    client = TestClient(create_app(tmp_path))
    client.app.state.config.llm['api_key'] = ''
    payload = {"question":"哪些论文使用 DatasetExample？","source_ids":ids[:2], "conversation_id":"chat-a"}
    first = client.post("/api/ask",json=payload).json()
    assert first['conversation_id'] == "chat-a" and {r['source_id'] for r in first['source_coverage'] if r['included']} == set(ids[:2])
    assert {e['source_id'] for r in first['sources'] for e in r['provenance']} == set(ids[:2])
    assert first["checks"] and all(r["source_located"] for r in first["checks"])
    payload.update(question="它的实验结果呢？", history=[{"question":"AlphaModel 用什么数据集？","answer":"SECRET_INVENTED"}],source_ids=[ids[0]])
    streamed=client.post("/api/ask/stream",json=payload).text
    assert ids[1] not in streamed and ids[2] not in streamed and "SECRET_INVENTED" not in streamed
    assert "event: result" in streamed
    missing=client.post("/api/ask",json={"question":"DatasetExample?","source_ids":["f"*64]}).json()
    assert not missing["sources"] and not missing["source_coverage"][0]["has_candidate"]
    assert client.post("/api/ask",json={"question":"DatasetExample?","source_ids":[]}).json()["sources"] == []


def test_conclusion_numbers_require_same_metric_split_and_source():
    quote="OurModel test accuracy on Weibo is 92%. Baseline test accuracy on Weibo is 81%."
    sources=[{"citation_index":1,"provenance":[{"page_number":2,"char_start":0,"char_end":len(quote),
              "source_hash_verified":True,"evidence_text":quote}]}]
    check=lambda answer:verify_answer(answer,sources)[0]
    assert check("OurModel test accuracy on Weibo is 92% [1].")["status"] == "supported"
    assert check("OurModel test accuracy on Weibo is 81% [1].")["status"] == "conflict"
    assert check("OurModel test accuracy on PHEME is 92% [1].")["status"] == "insufficient"
    assert check("OurModel F1 on Weibo is 92% [1].")["status"] == "insufficient"
    assert check("OurModel test accuracy reached 92% [7].")["citation_exists"] is False
    assert check("OurModel test accuracy on Weibo is 0.92 [1].")["numerical_check"] != "matched"
    assert check("OurModel test accuracy on Weibo is 92% [1].")["source_located"]
    sources[0]['provenance'][0]['source_hash_verified'] = False
    assert check("OurModel test accuracy on Weibo is 92% [1].")['status'] == 'insufficient'


def test_semantic_check_cannot_upgrade_wrong_numeric_or_missing_citation():
    class Judge:
        enabled = True

        def generate(self, system, prompt, **kwargs):
            rows=json.loads(prompt)
            assert [r["index"] for r in rows] == [0]
            return '{"checks":[{"index":0,"status":"conflict"},{"index":1,"status":"supported"}]}'

    sources=[{"citation_index":1,"provenance":[{"page_number":1,"char_start":0,"char_end":29,
              "source_hash_verified":True,"evidence_text":"F1 on PHEME is 82%."}]}]
    checks=verify_answer("该实验覆盖了所有事件 [1]。\nF1 on PHEME is 99% [1].", sources, semantic_model=Judge())
    assert checks[0]["status"] == "conflict" and checks[0]["semantic_check"] == "model"
    assert checks[1]["status"] == "conflict" and checks[1]["semantic_check"] == "not_run"
