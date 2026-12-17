"""回归：一次性检索的首次请求必须返回落盘证据包的 run_id。

缺陷背景：search() 等待 singleflight 共享任务后只复制结果/统计/耗时，
漏复制 run_id——首查 run_id 恒为空，只有缓存命中路径才有值；
前端「导出证据包」与历史关联在首查时拿不到 run_id。
"""
import asyncio

from fastapi.testclient import TestClient

from app import runs
from app.aggregator import Aggregator, SourceResult
from app.cache import TTLCache
from app.main import app
from app.models import PaperRecord


def _setup(monkeypatch):
    from app import aggregator as agg_mod
    from app.connectors.base import BaseConnector

    monkeypatch.setattr(agg_mod, "SEARCH_CACHE", TTLCache(maxsize=10, ttl=60))
    monkeypatch.setattr(agg_mod, "_RUN_ID_BY_KEY", {})

    class OnlyOne(BaseConnector):
        name = "fake"
        label = "Fake"
        entity_type = "paper"

        async def search(self, query, limit):  # pragma: no cover - 被 _run_one 替身覆盖
            return []

    monkeypatch.setitem(agg_mod.REGISTRY, "fake", OnlyOne)
    record = PaperRecord(title="Run id regression", year=2024,
                         doi="10.1000/runid", source="fake", id="fake:1")

    async def fake_run_one(self, client, cls, query, limit):
        return (
            SourceResult(name=cls.name, label=cls.label, ok=True, count=1),
            [record],
        )

    monkeypatch.setattr(Aggregator, "_run_one", fake_run_one)


def test_first_search_returns_saved_run_id(monkeypatch):
    _setup(monkeypatch)
    ag = Aggregator()
    out = asyncio.run(ag.search("runid-first", 20, ["fake"]))
    assert out.run_id, "首次真实检索必须返回 run_id"
    mf = runs.get_manifest(out.run_id)
    assert mf is not None and mf["query"] == "runid-first"


def test_cache_hit_returns_same_run_id(monkeypatch):
    _setup(monkeypatch)
    ag = Aggregator()
    first = asyncio.run(ag.search("runid-cache", 20, ["fake"]))
    second = asyncio.run(ag.search("runid-cache", 20, ["fake"]))
    assert first.run_id and second.run_id == first.run_id


def test_singleflight_waiters_share_run_id(monkeypatch):
    _setup(monkeypatch)

    async def main():
        ag = Aggregator()
        return await asyncio.gather(
            ag.search("runid-conc", 20, ["fake"]),
            ag.search("runid-conc", 20, ["fake"]),
        )

    a, b = asyncio.run(main())
    assert a.run_id and b.run_id == a.run_id


def test_http_search_response_contains_run_id(monkeypatch):
    _setup(monkeypatch)
    with TestClient(app) as client:
        data = client.get(
            "/api/search",
            params={"q": "runid-http", "sources": "fake", "limit": 5},
        ).json()
        assert data["run_id"], "HTTP 首查响应必须含 run_id"
        mf = client.get(f"/api/runs/{data['run_id']}")
        assert mf.status_code == 200
        assert mf.json()["query"] == "runid-http"