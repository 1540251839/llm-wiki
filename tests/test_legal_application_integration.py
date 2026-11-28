"""Real host-app regression tests, executed only with the complete repository.

A partial source checkout used by an offline editing environment may skip these;
the complete repository and CI MUST run them with real Database and text parser.
"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

if not (Path(__file__).parents[1] / "researchwiki/web/app.py").is_file():
    pytest.skip("partial-source test environment; full host-app integration not run", allow_module_level=True)

from researchwiki.web import create_app

TOKEN = "integration-test-token-not-a-production-secret"


def test_legal_feature_disabled_preserves_host(tmp_path, monkeypatch):
    monkeypatch.delenv("RESEARCHWIKI_ENABLE_LEGAL", raising=False)
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/api/v1/legal/capabilities").status_code == 404
        assert client.get("/").status_code == 200


def test_real_database_parser_and_opt_in_api(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCHWIKI_ENABLE_LEGAL", "1")
    monkeypatch.setenv("RESEARCHWIKI_LEGAL_API_TOKEN", TOKEN)
    auth = {"Authorization": "Bearer " + TOKEN}
    metadata = ('{"law_name":"集成测试规范（非法律）","version_label":"fixture-v1",'
                '"issuer":"测试机构","source_url":"https://example.invalid/fixture",'
                '"effective_from":"2020-01-01","status":"current"}')
    with TestClient(create_app(tmp_path)) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/v1/legal/capabilities").status_code == 401
        assert client.get("/api/v1/legal/capabilities", headers=auth).status_code == 200
        response = client.post("/api/v1/legal/ingest", headers=auth, data={"metadata": metadata},
                               files={"file": ("fixture.txt", "第一条 集成测试文本，不是法律依据。\n第二条 测试用。".encode(), "text/plain")})
        assert response.status_code == 200, response.text
        version = response.json()["law_version_id"]
        assert response.json()["review_status"] == "pending_review"
        params = {"law_name": "集成测试规范（非法律）", "article_label": "第1条"}
        assert not client.get("/api/v1/legal/articles/exact", headers=auth, params=params).json()["items"]
        response = client.post("/api/v1/legal/review/claim", headers=auth,
                               json={"law_version_id": version, "decision": "approved", "verified_source": True,
                                     "reason": "仅验证测试数据的工程审核链路"})
        assert response.status_code == 200, response.text
        response = client.get("/api/v1/legal/articles/exact", headers=auth, params=params)
        assert response.json()["match_status"] == "unique"
        assert "集成测试文本" in response.json()["items"][0]["article"]["text"]


def test_showcase_ui_and_empty_dataset_are_truthful(tmp_path, monkeypatch):
    monkeypatch.setenv("RESEARCHWIKI_ENABLE_LEGAL", "1")
    monkeypatch.setenv("RESEARCHWIKI_LEGAL_API_TOKEN", TOKEN)
    auth = {"Authorization": "Bearer " + TOKEN}
    with TestClient(create_app(tmp_path)) as client:
        ui = client.get("/legal-demo")
        assert ui.status_code == 200
        assert "相似案例检索" in ui.text and "智能问答" in ui.text
        assert client.get("/legal-demo/assets/app.js").status_code == 200
        assert client.get("/legal-demo/assets/styles.css").status_code == 200
        assert client.get("/api/v1/legal/demo/overview").status_code == 401
        summary = client.get("/api/v1/legal/demo/overview", headers=auth)
        assert summary.status_code == 200
        assert summary.json()["cases"] == 0
        assert summary.json()["law_versions"] == 0
        assert client.get("/api/v1/legal/graph", headers=auth).json()["nodes"] == []
        matches = client.post("/api/v1/legal/cases/search", headers=auth,
                              json={"query": "盗窃电动自行车"})
        assert matches.status_code == 200 and matches.json()["items"] == []
        result = client.post("/api/v1/legal/qa/ask", headers=auth,
                             json={"query": "口头传唤有哪些程序要求和相关案例？"})
        assert result.status_code == 200 and result.json()["status"] == "insufficient_evidence"
