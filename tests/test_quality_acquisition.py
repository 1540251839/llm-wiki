from contextlib import closing
from unittest.mock import patch

from researchwiki.index.database import Database
from researchwiki.qa import paper_reading
from researchwiki.research.runtime import ResearchRun
from researchwiki.research.tools import ResearchTools, resolve_scope
from researchwiki.retrieval.vector import query_embedding
from test_deep_research import library


def test_discovery_uses_text_and_obeys_raw_and_wiki_authority(library):
    cfg, ids = library
    with closing(Database(cfg.db_path, readonly=True)) as db:
        cat = resolve_scope(db, "read", ids)
        run = ResearchRun(cfg)
        run.scope = frozenset(ids)
        tools = ResearchTools(cfg, db, run, cat, "raw")
        found = tools.call("search_papers", {"query": "multilingual validation"})
        assert found["papers"] and cat[found["papers"][0]["paper"]][0] == ids[1]
        assert "wiki_pages" not in found["papers"][0]
        key = next(h for h, (sid, _) in cat.items() if sid == ids[1])
        result = tools.call("search_evidence", {"query": "multilingual validation", "source_id": key})
        assert result["evidence"] and all(e["paper"] == key for e in result["evidence"])
        assert all(hit["evidence_type"] == "raw_excerpt" for hit in run.registry.values())
        with patch.object(
            db, "search_source_chunks", side_effect=AssertionError("wiki-only used raw search")
        ):
            ResearchTools(cfg, db, run, cat, "wiki").call(
                "search_evidence", {"query": "multilingual validation"}
            )
        assert run.stats()["retrieval_queries"] > 0 and run.stats()["requests"] == 0


def test_remote_retrieval_respects_final_reserve(library):
    cfg, _ = library
    run = ResearchRun(cfg, max_requests=3)
    settings = {"enabled": True, "api_key": "test-only", "_request_meter": run}
    with patch("urllib.request.urlopen") as transport:
        assert query_embedding("query", settings) == []
        transport.assert_not_called()
    assert run.stats()["requests"] == 0


def test_wiki_navigation_reads_new_headings_but_excludes_private_notes(library):
    cfg, ids = library
    sid = ids[0]
    with (
        closing(Database(cfg.db_path, readonly=True)) as db,
        patch.object(paper_reading, "_manifest_pages", return_value={"paper.md": {"sources": [sid]}}),
        patch.object(
            db, "list_pages_for_source", return_value=[{"path": "paper.md", "type": "paper", "id": 7}]
        ),
        patch.object(
            db,
            "get_wiki_page",
            return_value={
                "content": "## 核心概述\n核心问题\n## 关键机制\n双向传播\n## 局限与适用条件\n小规模\n<!-- user-notes:start -->\n## 方法框架\n私人内容"
            },
        ),
    ):
        cues = paper_reading._wiki_cues(cfg, db, sid, "detailed")
        assert set(cues) == {"核心概述", "关键机制", "局限与适用条件"}
