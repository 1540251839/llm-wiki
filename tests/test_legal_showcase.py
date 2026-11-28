"""Showcase tests use synthetic fixtures, not real laws or judgments."""
from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import sqlite3
from zipfile import ZipFile

import pytest

from researchwiki.legal.cases.importer import import_lecard
from researchwiki.legal.cases.store import CaseStore, case_from_lecard
from researchwiki.legal.demo_service import evidence_answer, graph, laws_search, overview
from researchwiki.legal.ingestion.legal_document_parser import parse_law_pages
from researchwiki.legal.procedure_store import ProcedureStore
from researchwiki.legal.schema import LegalMetadata, Procedure, ProcedureRequirement, stable_id
from researchwiki.legal.store import LegalStore


def candidate(identifier, title, facts):
    return {"writId": identifier, "ajId": "aj-" + identifier, "writName": title,
            "ajjbqk": facts, "pjjg": "本句是合成测试裁判结果，不是真实裁判。", "qw": facts}


def write_fixture_archive(tmp_path):
    path = tmp_path / "candidates1.zip"
    with ZipFile(path, 'w') as z:
        z.writestr('1325/a.json', json.dumps(candidate('writ-a', '样例自行车盗窃文书', '当事人取走电动自行车并归还。'),ensure_ascii=False))
        z.writestr('1325/b.json', json.dumps(candidate('writ-b', '样例合同纠纷文书', '双方争议合同条款与支付。'),ensure_ascii=False))
        z.writestr('../unsafe.json', json.dumps(candidate('bad', 'bad', 'unsafe')))
        z.writestr('1325/notes.txt','ignore')
    queries=tmp_path / 'query.json'
    queries.write_text(json.dumps({'ridx':1325,'q':'电动自行车被盗','crime':['盗窃罪']},ensure_ascii=False)+'\n',encoding='utf-8')
    return path, queries


def law_fixture(tmp_path):
    text='第一条 示例程序可以参考本条，具体情形须核验。\n第二条 测试事实不可用于执法。'
    raw=text.encode('utf-8')
    digest=hashlib.sha256(raw).hexdigest()
    path=tmp_path / (digest+'.txt');path.write_bytes(raw)
    meta=LegalMetadata(law_name='示例法规（非现行法律）',version_label='合成测试',
                       issuer='测试机关',source_url='https://example.invalid/synthetic',
                       effective_from=date(2020,1,1),status='current')
    bundle=parse_law_pages({1:text},meta,digest,'fixture','v1')
    legal=LegalStore(sqlite3.connect(':memory:'),lambda *_: True)
    legal.save_law(bundle,{1:text},path)
    return legal,bundle,path


def test_lecard_zip_import_and_retrieval(tmp_path):
    z,q=write_fixture_archive(tmp_path)
    conn=sqlite3.connect(':memory:')
    store=CaseStore(conn)
    report=import_lecard(store,z,queries=q,limit=10)
    assert report['imported_unique']==2 and store.count()==2
    assert report['queries_imported']==1
    assert report['evaluation_ready'] is False
    assert store.queries()[0]['pool_size']==2
    hits=store.search('电动自行车盗窃',query_id='1325')
    assert hits['pool_mode']=='fixed_candidate_pool'
    assert hits['items'][0]['title']=='样例自行车盗窃文书'
    assert 'score' in hits['items'][0] and 'similarity_percent' not in hits['items'][0]
    assert hits['items'][0]['is_legal_authority'] is False
    details=store.get(hits['items'][0]['case_id'])
    assert details['source_member']=='1325/a.json'
    assert details['archive_name']=='candidates1.zip'
    assert store.search('电动自行车盗窃',query_id='not-a-pool')['pool_mode']=='imported_corpus'
    assert not (tmp_path/'unsafe.json').exists()


def test_case_record_hash_ignores_archive_path():
    x=candidate('writ-x','样例','某事故事实描述')
    a=case_from_lecard(x,source_member='1/a.json',archive_name='first.zip')
    b=case_from_lecard(x,source_member='2/a.json',archive_name='second.zip')
    assert a['record_hash']==b['record_hash']
    conn=sqlite3.connect(':memory:');s=CaseStore(conn)
    assert s.add_case({**x,'_member':'1/a.json','_archive':'first.zip'})==s.add_case({**x,'_member':'2/a.json','_archive':'second.zip'})
    assert s.count()==1


def test_legal_sources_are_not_visible_without_review(tmp_path):
    legal,bundle,raw=law_fixture(tmp_path)
    proc=ProcedureStore(legal.conn,legal)
    cases=CaseStore(legal.conn)
    assert laws_search(legal,'示例法规')==[]
    assert overview(legal,proc,cases)['law_versions']==0
    legal.review_version(bundle.law_version_id,'approved','synthetic tests only',reviewer='test',verified_source=True)
    assert laws_search(legal,'示例法规')
    assert overview(legal,proc,cases)['law_versions']==1
    assert len(graph(legal,proc,cases)['nodes'])==3
    assert evidence_answer(legal,proc,cases,'《示例法规（非现行法律）》第1条')['citations']
    raw.write_text('changed',encoding='utf-8')
    assert laws_search(legal,'示例法规')==[]
    assert overview(legal,proc,cases)['law_versions']==0


def test_procedure_review_requires_source_spans_and_rechecks(tmp_path):
    legal,bundle,raw=law_fixture(tmp_path)
    first=bundle.articles[0]
    proc=Procedure(procedure_id=stable_id('procedure','测试流程'),name='测试流程',case_domain='administrative',
                   requirements=[ProcedureRequirement(requirement_type='condition',
                       text='这是合成的程序要件，不能用于执法。', article_ids=[first.article_id],
                       source_span_ids=[first.spans[0].source_span_id])])
    pstore=ProcedureStore(legal.conn,legal)
    with pytest.raises(KeyError):pstore.upsert(proc)
    legal.review_version(bundle.law_version_id,'approved','test',reviewer='test',verified_source=True)
    assert pstore.upsert(proc)['review_status']=='pending_review'
    assert pstore.list()==[]
    with pytest.raises(ValueError):pstore.review(proc.procedure_id,'approved','review',verified_source=False)
    pstore.review(proc.procedure_id,'approved','review',verified_source=True)
    assert pstore.list()[0]['name']=='测试流程'
    assert pstore.get(proc.procedure_id)['articles'][first.article_id]['article_label']=='第1条'
    assert any(edge['relation']=='GOVERNS' for edge in graph(legal,pstore,CaseStore(legal.conn))['edges'])
    raw.write_text('altered',encoding='utf-8')
    assert pstore.list()==[]
    with pytest.raises(KeyError):pstore.get(proc.procedure_id)


def test_procedure_rejects_fabricated_span(tmp_path):
    legal,bundle,raw=law_fixture(tmp_path)
    legal.review_version(bundle.law_version_id,'approved','test',reviewer='test',verified_source=True)
    first=bundle.articles[0]
    bad=Procedure(procedure_id=stable_id('procedure','bad'),name='错误引用',
        requirements=[ProcedureRequirement(requirement_type='step', text='无出处的步骤',
             article_ids=[first.article_id],source_span_ids=['span:unknown'])])
    with pytest.raises(ValueError): ProcedureStore(legal.conn,legal).upsert(bad)


def test_extract_summary_never_fabricates_when_empty():
    legal=LegalStore(sqlite3.connect(':memory:'),lambda *_:True)
    answer=evidence_answer(legal,ProcedureStore(legal.conn,legal),CaseStore(legal.conn),'行政案件口头传唤有无案例？')
    assert answer['status']=='insufficient_evidence'
    assert answer['sections']==[] and answer['citations']==[]


def test_zip_limits(tmp_path):
    path=tmp_path/'candidate.zip'
    with ZipFile(path,'w') as z:z.writestr('big.json',b'x'*256)
    s=CaseStore(sqlite3.connect(':memory:'))
    with pytest.raises(ValueError):import_lecard(s,path,limit=0)
    assert s.count()==0
