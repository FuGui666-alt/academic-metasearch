"""校园网知网 Web 端点契约测试（不打真实知网）。"""
from fastapi.testclient import TestClient

from app.campus import cnki
from app.main import app


def test_campus_search_ok(monkeypatch):
    async def fake_search(q, limit=20):
        return {"ok": True, "query": q, "count": 1,
                "results": [{"index": 1, "title": "土壤水分遥感", "authors": ["张三"],
                             "venue": "遥感学报", "year": 2024,
                             "url": "https://kns.cnki.net/kcms2/article/abstract?v=x"}],
                "error": None, "links": {}}

    monkeypatch.setattr(cnki, "search", fake_search)
    with TestClient(app) as client:
        data = client.get("/api/campus/search", params={"q": "土壤水分"}).json()
    assert data["ok"] and data["count"] == 1
    assert data["results"][0]["title"] == "土壤水分遥感"


def test_campus_search_offcampus_returns_links(monkeypatch):
    async def fake_search(q, limit=20):
        return {"ok": False, "query": q, "count": 0, "results": [],
                "error": "被重定向到登录或验证页；可能不在校园网内",
                "links": {"carsi": "https://fsso.cnki.net/", "cnki_search": "https://kns.cnki.net/x"}}

    monkeypatch.setattr(cnki, "search", fake_search)
    with TestClient(app) as client:
        resp = client.get("/api/campus/search", params={"q": "土壤水分"})
    assert resp.status_code == 200  # 校外不是 HTTP 错误，是结构化降级
    data = resp.json()
    assert data["ok"] is False
    assert data["links"]["carsi"] == "https://fsso.cnki.net/"


def test_campus_search_unexpected_error_502(monkeypatch):
    async def fake_search(q, limit=20):
        raise RuntimeError("boom")

    monkeypatch.setattr(cnki, "search", fake_search)
    with TestClient(app) as client:
        resp = client.get("/api/campus/search", params={"q": "x"})
    assert resp.status_code == 502


def test_campus_search_validates_query():
    with TestClient(app) as client:
        assert client.get("/api/campus/search", params={"q": ""}).status_code == 422
        assert client.get("/api/campus/search", params={"q": "x", "limit": 99}).status_code == 422