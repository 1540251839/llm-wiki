import hashlib
from copy import deepcopy
from pathlib import Path

import pytest

import pymupdf as pdf
from fastapi.testclient import TestClient

from researchwiki.app import delete_source, ingest
from researchwiki.config import load_config
from researchwiki.extraction.experiments import cache_path, extract_tables
from researchwiki.graph.experiment_comparison import comparability, compare_measurements
from researchwiki.web import create_app


def make_pdf(path, title="Cell Matrix Experiment", borders=True):
    with pdf.open() as doc:
        page = doc.new_page(width=500, height=490)
        page.insert_text((36, 40), title, fontsize=17)
        page.insert_text((36, 62), "Jane Brown and James Lee")
        page.insert_text((36, 87), "Abstract: We compare two approaches to binary classification using held-out examples.")
        page.insert_text((36, 125), "Table 1. Main results; Dataset: Demo; Version: v2; Task: binary; Protocol: matched", fontsize=9)
        xs, ys = [35, 118, 185, 260, 327, 414], [137, 159, 181, 203, 225]
        if borders:
            for y in ys:
                page.draw_line((xs[0], y), (xs[-1], y))
            for c, x in enumerate(xs):
                page.draw_line((x, ys[1] if c in (2, 4) else ys[0]), (x, ys[-1]))
        rows = [["Method", "Test Seen", "", "Test Unseen", ""],
                ["", "Acc. (%)", "AUROC (%)", "Acc. (%)", "AUROC (%)"],
                ["Model-A", "77.1", "83.2", "67.6", "71.5"],
                ["Model-B", "78.2", "84.2", "66.4", "70.3"]]
        for ri, row in enumerate(rows):
            for ci, cell in enumerate(row):
                if cell:
                    page.insert_text((xs[ci]+3, ys[ri]+15), cell, fontsize=9)
        page.insert_text((36, 241), "Note: values are held-out test scores.", fontsize=9)
        doc.save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_multilevel_cell_provenance_and_cache(tmp_path):
    path = tmp_path / "paper.pdf"
    source = make_pdf(path)
    data = extract_tables(tmp_path, path, source)
    assert len(data["tables"]) == 1
    table = data["tables"][0]
    assert table["headers"][0] == ["Method","Test Seen","","Test Unseen",""]
    assert table["footnotes"] == ["Note: values are held-out test scores."]
    assert table["status"] == "located", table
    rows = data["records"]
    assert len(rows) == 8
    a = [r for r in rows if r["method_name"] == "Model-A" and r["metric"] == "AUROC"]
    assert [(r["split"],r["value"]) for r in a] == [("Test Seen",83.2),("Test Unseen",71.5)]
    assert all(r["verification_status"] == "located" for r in rows)
    assert a[1]["dataset"] == "Demo" and a[1]["dataset_version"] == "v2" and a[1]["std"] is None
    ref = a[1]["evidence_refs"][0]
    assert ref["bbox"] == table["rows"][ref["row"]][ref["column"]]["bbox"]
    assert extract_tables(tmp_path,path,source) == data


def test_table_cache_closes_handle_before_replace_and_cleans_failed_publication(tmp_path, monkeypatch):
    from researchwiki.extraction import experiments

    path = tmp_path / "paper.pdf"
    source = make_pdf(path)
    target = cache_path(tmp_path, source)
    target.parent.mkdir(parents=True)
    target.write_bytes(b"old invalid cache")
    open_temporary = experiments.tempfile.NamedTemporaryFile
    replace = experiments.os.replace
    handles = []
    def track(*args, **kwargs):
        handle = open_temporary(*args, **kwargs)
        handles.append(handle)
        return handle

    def fail_if_open(src, dst):
        assert handles and handles[-1].closed
        assert Path(src) == Path(handles[-1].name) and Path(dst) == target
        raise PermissionError("simulated publication failure")

    monkeypatch.setattr(experiments.tempfile, "NamedTemporaryFile", track)
    monkeypatch.setattr(experiments.os, "replace", fail_if_open)
    with pytest.raises(PermissionError, match="simulated publication failure"):
        extract_tables(tmp_path, path, source)
    assert target.read_bytes() == b"old invalid cache"
    assert list(target.parent.iterdir()) == [target]

    def checked_replace(src, dst):
        assert handles[-1].closed
        return replace(src, dst)
    monkeypatch.setattr(experiments.os, "replace", checked_replace)
    result = extract_tables(tmp_path, path, source)
    assert result["available"] and len(result["records"]) == 8
    assert list(target.parent.iterdir()) == [target]
    assert extract_tables(tmp_path, path, source) == result


def test_unreliable_table_shows_page_without_verified_numbers(tmp_path):
    path = tmp_path / "paper.pdf"
    source = make_pdf(path,borders=False)
    bundle = extract_tables(tmp_path,path,source)
    assert bundle["tables"] and bundle["tables"][0]["status"] == "pending_review"
    assert not bundle["records"]


def test_strict_ranking_requires_all_conditions_and_provenance(tmp_path):
    path = tmp_path / "paper.pdf"
    left = extract_tables(tmp_path,path,make_pdf(path))["records"][0]
    left["seed_count"] = 3
    left["evaluation_protocol"].update(backbone="LSTM",aggregation="seed mean")
    right=deepcopy(left)
    right.update(source_id="another",method_name="B",value=88)
    papers=[{"source_id":r["source_id"],"records":[r]} for r in (left,right)]
    assert compare_measurements(papers,{})["ranking"]==["another",left["source_id"]]
    right["seed_count"] = None
    assert comparability(left,right)["status"] == "partial"
    assert not compare_measurements(papers,{})["ranking"]
    right["split"]="Test Unseen"
    assert comparability(left,right)["status"] == "incomparable"
    right["split"]=None
    assert comparability(left,right)["status"] == "unknown"
    right["verification_status"]="pending_review"
    assert not compare_measurements(papers,{})["ranking"]


def test_normal_import_manual_supplement_region_and_deletion(tmp_path):
    config=load_config(tmp_path)
    ids=[]
    for title in ("Cell Matrix Experiment","Second Output Comparison"):
        path=tmp_path/(title+".pdf")
        ids.append(make_pdf(path,title=title))
        assert ingest(config,path,quality_mode="basic")["status"] == "indexed"
    with TestClient(create_app(tmp_path)) as client:
        one,two=ids
        pages=[next(p["id"] for p in client.get("/api/documents/"+sid).json()["wiki_pages"] if p["type"]=="paper") for sid in ids]
        url=f"/api/documents/{one}/experiments"
        before=client.get(url).json()
        assert len(before["records"]) == 8
        page = client.get(f"/api/wiki/pages/{pages[0]}").json()
        assert page["experiment_source_id"] == one
        cache_path(tmp_path,one).unlink()
        assert not client.get(url).json()["available"]
        assert client.post(url).json() == before
        r=before["records"][0]["evidence_refs"][0]
        region_url=f"{url}/{r['table_id']}/region"
        img=client.get(region_url,params={"row":r["row"],"column":r["column"]})
        assert img.status_code==200 and img.headers["content-type"]=="image/png" and img.content.startswith(b"\x89PNG")
        assert client.get(region_url,params={"row":900,"column":2}).status_code==404
        comparison=client.get("/api/experiments/compare",params={"page_ids":",".join(map(str,pages))}).json()
        assert len(comparison["papers"])==2 and not comparison["ranking"]
        params={"page_ids":",".join(map(str,pages))}
        csv=client.get("/api/experiments/compare",params={**params,"format":"csv"})
        latex=client.get("/api/experiments/compare",params={**params,"format":"latex"})
        assert csv.status_code==200 and "attachment" in csv.headers["content-disposition"]
        assert one in csv.text and "comparability" in csv.text and "source_id" in csv.text
        assert latex.status_code==200 and "\\toprule" in latex.text and "\\bottomrule" in latex.text
        assert one in latex.text and "Comparability" in latex.text
        assert client.get("/api/experiments/compare",params={"page_ids":",".join(map(str,pages)),"choices":"bad,"}).status_code==422
        raw=next((tmp_path/"raw"/"papers").glob(one[:12]+"*"))
        raw.write_bytes(b"replaced source")
        assert client.get(url).status_code==409 and client.get(region_url).status_code==409
        assert client.get("/api/experiments/compare",params={"page_ids":",".join(map(str,pages))}).status_code==409
        assert client.get("/api/experiments/compare",params={**params,"format":"csv"}).status_code==409
        raw.write_bytes((tmp_path/"Cell Matrix Experiment.pdf").read_bytes())
        delete_source(config,one)
        assert client.get(url).status_code==404
        assert not cache_path(tmp_path,one).exists()


def test_three_horizontal_rules_with_aligned_columns(tmp_path):
    path = tmp_path / "three-rule.pdf"
    with pdf.open() as doc:
        page = doc.new_page(width=410,height=420)
        page.insert_text((40,60),"Table 2. Main results")
        for y in (72,94,148):
            page.draw_line((36,y),(315,y))
        for row in [
            (88,("Method","Acc. (%)","AUROC (%)")),
            (111,("Method Alpha","80.2","85.7")),
            (136,("Method Beta","81.2","86.3")),
        ]:
            for x,t in zip((40,145,225),row[1]):
                page.insert_text((x,row[0]),t,fontsize=10)
        doc.save(path)
    data = extract_tables(tmp_path,path,hashlib.sha256(path.read_bytes()).hexdigest())
    assert [(r["method_name"],r["metric"],r["value"]) for r in data["records"]] == [
        ("Method Alpha","accuracy",80.2),("Method Alpha","AUROC",85.7),
        ("Method Beta","accuracy",81.2),("Method Beta","AUROC",86.3)]


def test_prevents_treating_unlabelled_groups_and_footnotes_as_identical(tmp_path):
    path = tmp_path / "paper.pdf"
    first=extract_tables(tmp_path,path,make_pdf(path))["records"][0]
    first.update(seed_count=3)
    first["evaluation_protocol"].update(backbone="BERT",aggregation="median")
    second=deepcopy(first)
    second["evaluation_protocol"]["row_qualifiers"]={"class":"negative"}
    assert comparability(first,second)["status"]=="partial"
    second=deepcopy(first)
    second["evidence_refs"][0]["footnotes"]=["No external data"]
    assert comparability(first,second)["status"]=="partial"


def test_publisher_grid_with_several_printed_scores_per_drawn_cell(tmp_path):
    """A faithful compact analogue of Sun et al. table 3 and its coarse PDF cells."""
    path = tmp_path / "publisher-grid.pdf"
    with pdf.open() as doc:
        page=doc.new_page(width=450,height=420)
        # Only groups and the boundaries before/after the baselines are ruled.
        for x in (34,120,205,303,400):
            page.draw_line((x,50),(x,165))
        for y in (50,84,139,165):
            page.draw_line((34,y),(400,y))
        for x0,x1 in ((120,205),(205,303),(303,400)):
            page.draw_line((x0,68),(x1,68))
        for x,t in [(56,"Method"),(142,"Modality"),(232,"Twitter"),(335,"Pheme")]:
            page.insert_text((x,63),t,fontsize=9)
        for x,t in [(124,"Text"),(146,"Image"),(181,"KG"),(210,"Acc"),(269,"F1"),(310,"Acc"),(367,"F1")]:
            page.insert_text((x,80),t,fontsize=9)
        for y,method,scores in [(98,"A",("0.83","0.815","0.81","0.765")),
                                (115,"B",("0.69","0.697","0.76","0.693")),
                                (132,"C",("0.82","0.800","0.81","0.764")),
                                (156,"Our Model",("0.92","0.918","0.846","0.809"))]:
            page.insert_text((45,y),method,fontsize=9)
            page.insert_text((131,y-2),"x",fontsize=8)
            for x,score in zip((210,267,309,365),scores):
                page.insert_text((x,y),score,fontsize=9)
        page.insert_text((40,185),"Table 3: Results of comparison among different models on Twitter and Pheme datasets.",fontsize=9)
        doc.save(path)
    bundle=extract_tables(tmp_path,path,hashlib.sha256(path.read_bytes()).hexdigest())
    assert len(bundle["records"])==16
    values={r['dataset']:r for r in bundle['records'] if r['method_name']=='Our Model' and r['metric']=='F1'}
    assert {dataset:item['value'] for dataset,item in values.items()}=={"Twitter":0.918,"Pheme":0.809}
    assert values['Pheme']['evidence_refs'][0]['headers']==['Pheme','F1']
    assert values['Pheme']['evaluation_protocol']['row_qualifiers']=={'Modality / Text':'x'}
    assert values['Pheme']['verification_status']=='located' and values['Pheme']['split'] is None
    with pdf.open(path) as doc:
        box=pdf.Rect(values['Pheme']['evidence_refs'][0]['bbox'])
        words=[w[4] for w in doc[0].get_text('words') if pdf.Point((w[0]+w[2])/2, (w[1]+w[3])/2) in box]
        assert words==["0.809"]


def test_class_specific_scores_keep_method_and_subtable_identity(tmp_path):
    path=tmp_path/"class-scores.pdf"
    with pdf.open() as doc:
        page=doc.new_page(width=400,height=430)
        page.insert_text((40,45),"Table 2: Rumor detection results")
        page.insert_text((120,64),"(b) Weibo dataset")
        for y in (69,90,130,170):
            page.draw_line((35,y),(320,y))
        for x in (35,103,153,320):
            page.draw_line((x,69),(x,170))
        for x,t in [(43,"Method"),(107,"Class"),(158,"Accuracy"),(224,"Recall"),(282,"F1")]:
            page.insert_text((x,84),t,fontsize=9)
        for y,m,acc,values in [(115,"Method A","0.91",("0.93","0.90","0.82","0.89")),
                                (155,"Method B","0.89",("0.95","0.92","0.85","0.87"))]:
            page.insert_text((43,y),m,fontsize=9); page.insert_text((163,y),acc,fontsize=9)
            for dy,c,rec,f1 in [(-7,"R",*values[:2]),(7,"N",*values[2:])]:
                for x,t in [(111,c),(225,rec),(281,f1)]:
                    page.insert_text((x,y+dy),t,fontsize=9)
        doc.save(path)
    data=extract_tables(tmp_path,path,hashlib.sha256(path.read_bytes()).hexdigest())
    assert len(data["records"])==10
    assert all(r["dataset"]=="Weibo" for r in data["records"])
    f1=[r for r in data["records"] if r["metric"]=="F1" and r["method_name"]=="Method A"]
    assert [(r["evaluation_protocol"]["row_qualifiers"]["Class"],r["value"]) for r in f1]==[("R",0.90),("N",0.89)]
    assert len([r for r in data["records"] if r["metric"]=="accuracy"])==2


def test_strict_equal_measurements_share_rank_and_similar_values_remain_distinct(tmp_path):
    path = tmp_path / "paper.pdf"
    base = extract_tables(tmp_path, path, make_pdf(path))["records"][0]
    base["seed_count"] = 3
    base["evaluation_protocol"].update(backbone="LSTM", aggregation="seed mean")
    papers = []
    for source_id, value in (("runner-up", 79.999), ("first", 80.0), ("also-first", 80.0)):
        record = dict(base, source_id=source_id, value=value)
        papers.append({"source_id": source_id, "records": [record]})
    result = compare_measurements(papers, {})
    assert result["ranking"] == ["first", "also-first", "runner-up"]
    assert result["ranking_groups"] == [
        {"rank": 1, "value": 80.0, "source_ids": ["first", "also-first"]},
        {"rank": 3, "value": 79.999, "source_ids": ["runner-up"]},
    ]
    papers[0]["records"][0]["split"] = None
    assert compare_measurements(papers, {})["ranking_groups"] == []
