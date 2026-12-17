"""Crossref 题录补全：卷期页/文章号、双年份、导出拾取、单 DOI 刷新。"""
import asyncio

import httpx
from fastapi.testclient import TestClient

from app.bibliography import export_bibliography
from app.connectors.crossref import CrossrefConnector
from app.main import app

WORK = {
    "DOI": "10.1234/demo.2027",
    "title": ["A study of online-first publishing"],
    "author": [{"given": "Na", "family": "Li"}],
    "container-title": ["Journal of Demo Studies"],
    "issued": {"date-parts": [[2026, 5]]},
    "published-online": {"date-parts": [[2026, 5, 1]]},
    "published-print": {"date-parts": [[2027, 1]]},
    "volume": "12",
    "issue": "3",
    "page": "101-110",
    "is-referenced-by-count": 4,
    "URL": "https://doi.org/10.1234/demo.2027",
    "type": "journal-article",
}


def _search(payload):
    async def run():
        def respond(request):
            return httpx.Response(200, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            return await CrossrefConnector(client).search("demo", 5)
    return asyncio.run(run())


def test_search_captures_volume_issue_page_and_dual_years():
    recs = _search({"message": {"items": [WORK]}})
    assert len(recs) == 1
    r = recs[0]
    assert r.year == 2027  # 卷期年优先于网络首发年
    bib = r.extra["bibliography"]
    assert bib["volume"] == "12" and bib["issue"] == "3" and bib["pages"] == "101-110"
    assert r.extra["year_online"] == 2026
    assert r.extra["year_print"] == 2027
    assert r.extra["year_issued"] == 2026


def test_article_number_falls_back_to_pages():
    w = {**WORK, "page": None, "article-number": "e0123456"}
    w.pop("page")
    recs = _search({"message": {"items": [w]}})
    assert recs[0].extra["bibliography"]["pages"] == "e0123456"
    assert recs[0].extra["article_number"] == "e0123456"


def test_online_only_year_used_when_no_print():
    w = {**WORK}
    w.pop("published-print")
    w.pop("issued")
    recs = _search({"message": {"items": [w]}})
    assert recs[0].year == 2026


def test_export_picks_up_crossref_volume_issue_pages():
    rec = _search({"message": {"items": [WORK]}})[0].to_dict()
    out = export_bibliography([rec], "bibtex")
    content = out["content"]
    assert "volume" in content and "12" in content
    assert "101-110" in content
    ris = export_bibliography([rec], "ris")["content"]
    assert "VL  - 12" in ris
    assert "IS  - 3" in ris


def test_fetch_doi():
    async def run():
        def respond(request):
            assert request.url.path.endswith("/10.1234/demo.2027")
            return httpx.Response(200, json={"message": WORK})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            return await CrossrefConnector(client).fetch_doi("https://doi.org/10.1234/demo.2027")
    rec = asyncio.run(run())
    assert rec is not None and rec.year == 2027
    assert rec.extra["bibliography"]["volume"] == "12"


def test_fetch_doi_invalid_returns_none():
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})), trust_env=False) as client:
            return await CrossrefConnector(client).fetch_doi("not-a-doi")
    assert asyncio.run(run()) is None


def test_refresh_endpoint(monkeypatch):
    from app.connectors import crossref as cr

    async def fake_fetch(self, doi):
        from app.models import PaperRecord
        return PaperRecord(source="crossref", id=doi, title="T", year=2027,
                           extra={"bibliography": {"volume": "12"}})

    monkeypatch.setattr(cr.CrossrefConnector, "fetch_doi", fake_fetch)
    with TestClient(app) as client:
        data = client.get("/api/crossref/refresh", params={"doi": "10.1234/demo.2027"}).json()
    assert data["year"] == 2027
    assert data["extra"]["bibliography"]["volume"] == "12"


def test_refresh_endpoint_404(monkeypatch):
    from app.connectors import crossref as cr

    async def fake_fetch(self, doi):
        return None

    monkeypatch.setattr(cr.CrossrefConnector, "fetch_doi", fake_fetch)
    with TestClient(app) as client:
        assert client.get("/api/crossref/refresh", params={"doi": "10.1234/x"}).status_code == 404


def test_title_jats_tags_and_layout_whitespace_stripped():
    # 实例：10.1088/1361-6528/abc8b2 的 Crossref 标题带 <sub> 与排版换行
    w = {**WORK, "title": [
        ("High-performance CH\n                    <sub>3</sub>\n"
         "                    NH<sub>3</sub>PbBr<sub>3</sub> <i>in situ</i> study")
    ]}
    recs = _search({"message": {"items": [w]}})
    assert recs[0].title == "High-performance CH 3 NH 3 PbBr 3 in situ study"


def test_title_only_tags_rejected():
    w = {**WORK, "title": ["<sub></sub>"]}
    assert _search({"message": {"items": [w]}}) == []