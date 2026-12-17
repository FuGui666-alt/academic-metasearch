"""检索证据包：落盘、清单计数、保留上限、ZIP、离线重跑、路径穿越防护。"""
import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import runs
from app.main import app
from app.merger import merge
from app.models import PaperRecord


def _rec(source, id_, doi=None, title="A reproducible dataset for catalysis",
         authors=("Li, Na",), year=2024, rank=1):
    return PaperRecord(source=source, id=id_, title=title, doi=doi,
                       authors=list(authors), year=year, rank=rank, score=0.8)


@pytest.fixture
def tmp_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(runs, "RUNS_DIR", tmp_path / "runs")
    return tmp_path / "runs"


def test_save_run_writes_files_and_counts(tmp_runs):
    raw = [
        _rec("datacite", "10.5281/zenodo.100", doi="10.5281/zenodo.100"),
        _rec("datacite", "10.5281/zenodo.200", doi="10.5281/zenodo.200"),
        _rec("crossref", "10.5281/zenodo.100", doi="10.5281/zenodo.100"),
    ]
    results = merge(raw, "strict")
    rid = runs.save_run("catalysis", {"dedup": "strict"}, raw, results, [], 123, "strict")
    d = tmp_runs / rid
    for name in ("manifest.json", "raw_records.json", "final_results.json",
                 "final_results.csv", "sources.csv", "dedup_groups.csv", "run.log"):
        assert (d / name).exists(), name
    mf = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    assert mf["raw_count"] == 3
    assert mf["strict_count"] == 2   # 两个 zenodo DOI 严格分开
    assert mf["work_count"] == 1     # 作品级聚成一件
    assert mf["final_count"] == len(results)
    assert mf["dedup_policy"] == "strict"


def test_prune_keeps_most_recent(tmp_runs, monkeypatch):
    monkeypatch.setattr(runs, "MAX_RUNS", 3)
    ids = []
    for i in range(5):
        ids.append(runs.save_run(f"q{i}", {}, [], [], [], 0, "strict"))
    remaining = {p.name for p in tmp_runs.iterdir()}
    assert len(remaining) == 3
    assert ids[-1] in remaining


def test_export_zip_contains_all_files(tmp_runs):
    raw = [_rec("crossref", "10.1234/x", doi="10.1234/x")]
    rid = runs.save_run("q", {}, raw, merge(raw), [], 0, "strict")
    data = runs.export_zip(rid)
    assert data
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
    assert f"{rid}/manifest.json" in names
    assert f"{rid}/raw_records.json" in names


def test_path_traversal_rejected(tmp_runs):
    assert runs.get_manifest("../evil") is None
    assert runs.export_zip("..") is None
    assert runs.load_raw_records("../evil") == []


def test_load_raw_records_offline_remerge(tmp_runs):
    raw = [
        _rec("datacite", "10.5281/zenodo.100", doi="10.5281/zenodo.100"),
        _rec("datacite", "10.5281/zenodo.200", doi="10.5281/zenodo.200"),
    ]
    rid = runs.save_run("q", {}, raw, merge(raw, "strict"), [], 0, "strict")
    restored = runs.load_raw_records(rid)
    assert len(restored) == 2
    assert len(merge(restored, "strict")) == 2
    assert len(merge(restored, "work")) == 1


def test_api_runs_endpoints(tmp_runs):
    raw = [_rec("crossref", "10.1234/x", doi="10.1234/x")]
    rid = runs.save_run("q", {}, raw, merge(raw), [], 0, "strict")
    with TestClient(app) as client:
        listing = client.get("/api/runs").json()
        assert any(r["run_id"] == rid for r in listing["runs"])
        mf = client.get(f"/api/runs/{rid}").json()
        assert mf["run_id"] == rid
        resp = client.get(f"/api/runs/{rid}/zip")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/zip"
        assert client.get("/api/runs/does-not-exist").status_code == 404
        assert client.get("/api/runs/..%2Fevil/zip").status_code in (404, 400)