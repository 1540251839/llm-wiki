"""Offline foundation tests. All texts are synthetic fixtures, NOT legal authority."""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from researchwiki.legal.api import create_router
from researchwiki.legal.ingestion.legal_document_parser import parse_law_pages
from researchwiki.legal.query.intent_router import analyze
from researchwiki.legal.retrieval.article_exact import canonical_article_label, parse_article_label
from researchwiki.legal.schema import LegalMetadata, LegalQueryPlan, Procedure, ProcedureRequirement, stable_id
from researchwiki.legal.store import LegalStore
from researchwiki.legal.wiki.procedure_pages import render_procedure


@pytest.mark.parametrize("label,expected", [
    ("第二百六十四条", (264, 0)), ("第264条", (264, 0)), ("第２６４条", (264, 0)),
    ("第十条", (10, 0)), ("第一千零一条", (1001, 0)), ("第一百零一条", (101, 0)),
    ("第一百三十三条之一", (133, 1)), ("第133条之1", (133, 1)),
    ("第壹佰叁拾叁条", (133, 0)), ("第 二百六十四 条", (264, 0)),
])
def test_article_labels(label, expected):
    assert parse_article_label(label) == expected


@pytest.mark.parametrize("label", ["第零条", "第10000条", "第0条", "第十百条", "第百条", "第一百零条", "第二三条", "第1条之0", "第1条删除", "264", "第-1条"])
def test_reject_bad_labels(label):
    with pytest.raises(ValueError):
        parse_article_label(label)


def metadata(**changes):
    values = dict(law_name="测试规范（非真实法律）", version_label="fixture-v1", issuer="测试发布者",
                  source_url="https://example.invalid/test-only", aliases=["测试规范"],
                  effective_from=date(2020, 1, 1), status="current")
    values.update(changes)
    return LegalMetadata(**values)


def fixture_law(tmp_path, *, text="第一条 测试条款，不可用于实际执法。\n第二条 测试例外。", meta=None, parser_version="v1"):
    content = text.encode("utf-8")
    raw = tmp_path / (hashlib.sha256(content).hexdigest() + ".txt")
    raw.write_bytes(content)
    pages = {1: text}
    parsed = parse_law_pages(pages, meta or metadata(), hashlib.sha256(content).hexdigest(), "fixture", parser_version)
    return parsed, pages, raw


def store():
    return LegalStore(sqlite3.connect(":memory:"), lambda path, name, version: name == "fixture" and version in {"v1", "v2"})


def approve(db, parsed):
    db.review_version(parsed.law_version_id, "approved", "Synthetic source checked for test only", reviewer="test", verified_source=True)


def test_cross_page_spans_and_headings():
    pages = {1: "第一章 总则\n第二百六十", 2: "四条 测试正文。\n第二章 其他\n第二百六十五条 第二段。"}
    parsed = parse_law_pages(pages, metadata(), "a" * 64, "fixture", "v1")
    assert [a.article_label for a in parsed.articles] == ["第264条", "第265条"]
    assert "第二章" not in parsed.articles[0].text
    assert len(parsed.articles[0].spans) == 2
    for article in parsed.articles:
        for span in article.spans:
            assert pages[span.page_number][span.char_start:span.char_end] == span.quote


def test_inline_references_not_headers():
    parsed = parse_law_pages({1: "第一条 应当参考第二条。\n第二条 测试。"}, metadata(), "a" * 64, "fixture", "v1")
    assert len(parsed.articles) == 2


def test_duplicate_toc_blocks_import():
    with pytest.raises(ValueError, match="duplicate"):
        parse_law_pages({1: "第一条 目录\n第一条 正文"}, metadata(), "a" * 64, "fixture", "v1")


def test_no_text_or_no_articles():
    for pages in [{1: ""}, {1: "无法识别的文本"}, {0: "第一条 测试"}]:
        with pytest.raises(ValueError):
            parse_law_pages(pages, metadata(), "a" * 64, "fixture", "v1")


def test_id_isolation_and_idempotency(tmp_path):
    law, pages, raw = fixture_law(tmp_path)
    db = store()
    first = db.save_law(law, pages, raw)
    assert first["review_status"] == "pending_review"
    assert db.exact("测试规范", "第一条")["items"] == []
    approve(db, law)
    assert db.save_law(law, pages, raw)["review_status"] == "approved"
    other = parse_law_pages(pages, metadata(version_label="fixture-v2"), law.source_id, "fixture", "v1")
    assert other.law_version_id != law.law_version_id
    assert other.articles[0].article_id != law.articles[0].article_id
    db.save_law(other, pages, raw)
    assert db.exact("测试规范", "第1条")["match_status"] == "unique"
    approve(db, other)
    assert db.exact("测试规范", "第1条")["match_status"] == "ambiguous"
    db.conn.close()


def test_parser_change_invalidates_approval(tmp_path):
    law, pages, raw = fixture_law(tmp_path)
    db = store()
    db.save_law(law, pages, raw)
    approve(db, law)
    changed = parse_law_pages(pages, law.metadata, law.source_id, "fixture", "v2")
    assert law.law_version_id == changed.law_version_id
    assert law.articles[0].spans[0].source_span_id != changed.articles[0].spans[0].source_span_id
    assert db.save_law(changed, pages, raw)["review_status"] == "needs_review"
    assert db.exact("测试规范", "第1条")["items"] == []
    db.conn.close()


def test_history_interval_and_not_effective(tmp_path):
    law, pages, raw = fixture_law(tmp_path, meta=metadata(status="historical", effective_to=date(2022, 1, 1)))
    db = store()
    db.save_law(law, pages, raw)
    approve(db, law)
    assert not db.exact("测试规范", "第1条")["items"]
    assert db.exact("测试规范", "第1条", as_of=date(2021, 12, 31))["items"]
    assert not db.exact("测试规范", "第1条", as_of=date(2022, 1, 1))["items"]
    assert not db.exact("测试规范", "第1条", as_of=date(2019, 1, 1))["items"]
    db.conn.close()


def test_changed_source_is_never_returned(tmp_path):
    law, pages, raw = fixture_law(tmp_path)
    db = store()
    db.save_law(law, pages, raw)
    approve(db, law)
    raw.write_text("modified", encoding="utf-8")
    assert not db.exact("测试规范", "第1条")["items"]
    with pytest.raises(KeyError):
        db.version(law.law_version_id)
    db.conn.close()


def test_manufactured_text_rejected(tmp_path):
    law, pages, raw = fixture_law(tmp_path)
    tampered = law.model_copy(update={"articles": [law.articles[0].model_copy(update={"text": "fabricated"})]})
    db = store()
    with pytest.raises(ValueError, match="differ"):
        db.save_law(tampered, pages, raw)
    db.conn.close()


@pytest.mark.parametrize("status", ["draft", "unknown"])
def test_no_automatic_legal_effect(tmp_path, status):
    law, pages, raw = fixture_law(tmp_path, meta=metadata(status=status))
    db = store()
    db.save_law(law, pages, raw)
    with pytest.raises(ValueError):
        approve(db, law)
    assert not db.exact("测试规范", "第1条")["items"]
    db.conn.close()


def test_approval_requires_attestation_and_audit(tmp_path):
    law, pages, raw = fixture_law(tmp_path)
    db = store()
    db.save_law(law, pages, raw)
    with pytest.raises(ValueError):
        db.review_version(law.law_version_id, "approved", "reason", reviewer="test")
    approve(db, law)
    assert db.conn.execute("SELECT count(*) FROM legal_review_events").fetchone()[0] == 2
    db.review_version(law.law_version_id, "rejected", "withdrawn", reviewer="test")
    assert not db.exact("测试规范", "第1条")["items"]
    db.conn.close()


@pytest.mark.parametrize("query,intents", [
    ("行政案件里可以直接口头传唤吗？有没有类似案例？", {"procedure_query", "case_retrieval"}),
    ("《刑法》第264条规定了什么", {"law_query"}),
    ("只查口头传唤程序，不需要案例", {"procedure_query"}),
    ("查找相似案例", {"case_retrieval"}),
    ("本案有哪些程序错误", {"procedure_query", "scenario_analysis"}),
    ("刑事拘留有什么条件，执行后要注意什么，有没有相关案例", {"procedure_query", "case_retrieval"}),
    ("什么是法律规范", {"law_query"}),
    ("查询涉嫌盗窃人员的传唤手续", {"procedure_query"}),
    ("案件发生于2015年3月4日，请查询拘留程序", {"procedure_query"}),
    ("行政与刑事传唤有什么区别", {"procedure_query"}),
])
def test_intent_smoke(query, intents):
    plan = analyze(query)
    assert set(plan.intents) == intents
    assert all(task.query == query for task in plan.tasks)
    assert len(plan.tasks) <= 3
    assert len(plan.missing_facts) <= 2
    if "procedure_query" in intents:
        assert {"law", "procedure"}.issubset({task.collection for task in plan.tasks})


def test_time_and_hypothesis_preserved():
    plan = analyze("案件发生于2015年3月4日，查询涉嫌盗窃人员的口头传唤")
    assert plan.as_of == date(2015, 3, 4)
    assert plan.entities["suspected_behavior"][0]["status"] == "hypothesis"
    assert plan.entities["case_domain"] == "unknown"
    with pytest.raises(ValueError):
        analyze("截至2020年1月1日如何处理", as_of=date(2021, 1, 1))
    assert analyze("2025年修订的规定").as_of is None


def test_generated_fact_falls_back():
    def bad(query, plan):
        plan["entities"]["established_crime"] = "盗窃罪"
        return plan
    plan = analyze("行政案件口头传唤", planner=bad)
    assert plan.planner == "rules_fallback"
    assert "established_crime" not in plan.entities
    assert analyze("测试问题", planner=lambda q, p: p).planner == "validated_model"
    assert analyze("测试问题", planner=lambda q, p: "not JSON").planner == "rules_fallback"


def test_bounded_schema_and_metadata():
    plan = analyze("口头传唤")
    with pytest.raises(ValidationError):
        LegalQueryPlan.model_validate({**plan.model_dump(), "invented": True})
    with pytest.raises(ValidationError):
        metadata(effective_to=date(2019, 1, 1))
    with pytest.raises(ValidationError):
        metadata(aliases=[""])


def test_procedure_preview_cites_real_span(tmp_path):
    law, pages, raw = fixture_law(tmp_path)
    article = law.articles[0]
    req = ProcedureRequirement(requirement_type="condition", text="待核验的测试摘要", article_ids=[article.article_id],
                               source_span_ids=[article.spans[0].source_span_id])
    procedure = Procedure(procedure_id=stable_id("procedure", "fixture"), name="测试程序", requirements=[req])
    markdown = render_procedure(procedure, {article.article_id: article})
    assert "待人工审核" in markdown and article.spans[0].quote in markdown
    with pytest.raises(ValueError):
        render_procedure(procedure, {})
    invalid = procedure.model_copy(update={"requirements": [req.model_copy(update={"source_span_ids": ["fabricated"]})]})
    with pytest.raises(ValueError):
        render_procedure(invalid, {article.article_id: article})


class TestDatabase:
    """Contract double for the previously inspected Database API; no production claims."""
    __test__ = False
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.execute("CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY,raw_path TEXT,deleted_at TEXT)")
        self.conn.commit()
    def close(self):
        self.conn.close()
    def get_source(self, source_id):
        row = self.conn.execute("SELECT raw_path,deleted_at FROM sources WHERE id=?", (source_id,)).fetchone()
        return {"raw_path": row[0], "deleted_at": row[1]} if row else None
    def register_source(self, source_id, original_path, raw_path, media_type="", size_bytes=None):
        self.conn.execute("INSERT INTO sources VALUES(?,?,NULL)", (source_id, raw_path))
        self.conn.commit()


def text_parser(path):
    return SimpleNamespace(pages=[SimpleNamespace(number=1, text=path.read_text(encoding="utf-8"))], parser_id="fixture", parser_version="v1")


def client(tmp_path, token="unit-test-token-with-at-least-24-characters"):
    app = FastAPI()
    @app.get("/research-existing")
    def existing():
        return {"unchanged": True}
    app.include_router(create_router(tmp_path, database_factory=TestDatabase, parse_file=text_parser,
                                    parser_check=lambda p, n, v: n == "fixture" and v == "v1", token=token,
                                    db_path=tmp_path / "shared.sqlite"))
    return TestClient(app), {"Authorization": "Bearer " + token}


def test_api_upload_review_exact_source_deleted(tmp_path):
    api, auth = client(tmp_path)
    assert api.get("/research-existing").status_code == 200
    assert api.get("/api/v1/legal/capabilities").status_code == 401
    data = metadata().model_dump_json()
    r = api.post("/api/v1/legal/ingest", headers=auth, data={"metadata": data},
                 files={"file": ("fixture.txt", "第一条 测试条款。".encode(), "text/plain")})
    assert r.status_code == 200, r.text
    version = r.json()["law_version_id"]
    assert r.json()["review_status"] == "pending_review"
    params = {"law_name": "测试规范", "article_label": "第一条"}
    assert api.get("/api/v1/legal/articles/exact", params=params, headers=auth).json()["match_status"] == "not_found"
    r = api.post("/api/v1/legal/review/claim", headers=auth, json={"law_version_id": version, "decision": "approved",
                                                                 "reason": "test only", "verified_source": True})
    assert r.status_code == 200, r.text
    r = api.get("/api/v1/legal/articles/exact", params=params, headers=auth)
    assert r.json()["match_status"] == "unique"
    assert api.get("/api/v1/legal/laws/" + version + "/wiki", headers=auth).json()["review_status"] == "approved"
    conn = sqlite3.connect(tmp_path / "shared.sqlite")
    conn.execute("UPDATE sources SET deleted_at='deleted'")
    conn.commit()
    conn.close()
    assert api.get("/api/v1/legal/articles/exact", params=params, headers=auth).json()["match_status"] == "not_found"


def test_api_plan_security_and_limits(tmp_path):
    api, auth = client(tmp_path)
    r = api.post("/api/v1/legal/query/analyze", headers=auth, json={"query": "行政案件口头传唤，有没有类似案例"})
    assert r.status_code == 200
    assert r.json()["planner"] == "rules"
    assert len(r.json()["tasks"]) == 3
    assert api.post("/api/v1/legal/query/analyze", headers=auth, json={"query": "", "fake": True}).status_code == 422
    assert api.post("/api/v1/legal/ingest", headers=auth, data={"metadata": metadata().model_dump_json()},
                    files={"file": ("test.py", b"x")}).status_code == 415
    bad, _ = client(tmp_path, "short")
    assert bad.get("/api/v1/legal/capabilities", headers={"Authorization": "Bearer short"}).status_code == 503
