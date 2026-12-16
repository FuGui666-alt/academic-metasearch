"""DBLP / PubMed connector 离线映射测试。

PubMed fixture 为 2026-12-16 真实 esearch+esummary 响应的缩减样本
（保留原始信封与字段形状，query=grain mold detection）。
DBLP 本机联调被 Anubis 反爬验证拦截（202+HTML），按项目约定不绕过；
其 fixture 采用官方文档化的稳定 JSON 格式，非当次真实抓取。
"""
import asyncio

import pytest

from app.connectors.base import REGISTRY
from app.connectors.dblp import API as DBLP_API
from app.connectors.dblp import DblpConnector
from app.connectors.pubmed import ESEARCH, ESUMMARY, PubmedConnector

DBLP = {"result": {"hits": {"@total": "2", "hit": [
    {"@id": "1", "info": {
        "key": "journals/corr/abs-1706-03762",
        "title": "Attention Is All You Need.",
        "authors": {"author": [{"text": "Ashish Vaswani"}, {"text": "Noam Shazeer"}]},
        "venue": "CoRR", "volume": "abs/1706.03762", "year": "2017",
        "doi": "10.48550/ARXIV.1706.03762",
        "ee": "https://doi.org/10.48550/arXiv.1706.03762",
        "url": "https://dblp.org/rec/journals/corr/abs-1706-03762.html",
        "type": "Journal Articles",
    }},
    {"@id": "2", "info": {
        "key": "conf/nips/Solo17", "title": "Single Author Paper.",
        "authors": {"author": {"text": "Solo Author"}},
        "venue": "NeurIPS", "year": "2017",
        "url": "https://dblp.org/rec/conf/nips/Solo17.html",
        "type": "Conference and Workshop Papers",
    }},
]}}}

PUBMED_SEARCH = {"esearchresult": {"idlist": ["43132986", "43000001"]}}
PUBMED_SUMMARY = {"header": {"type": "esummary", "version": "0.3"}, "result": {
    "uids": ["43132986", "43000001"],
    "43132986": {
        "uid": "43132986", "pubdate": "2026 Dec 4", "source": "Theor Appl Genet",
        "authors": [{"name": "Fatima N", "authtype": "Author"}, {"name": "Wang M", "authtype": "Author"}],
        "title": "Molecular mapping and developing KASP markers for QTL.",
        "articleids": [
            {"idtype": "pubmed", "value": "43132986"},
            {"idtype": "doi", "value": "10.1007/s00122-026-05454-9"},
        ],
    },
    "43000001": {
        "uid": "43000001", "pubdate": "2025 Jan 10", "source": "BMC Plant Biol",
        "authors": [{"name": "Li S", "authtype": "Author"}],
        "title": "Open access grain study.",
        "articleids": [
            {"idtype": "pubmed", "value": "43000001"},
            {"idtype": "pmc", "value": "PMC11111111"},
        ],
    },
}}


class FakeResponse:
    def __init__(self, payload, text=None, ctype="application/json"):
        self._payload = payload
        self.text = text if text is not None else ""
        self.headers = {"content-type": ctype}

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    async def get(self, url, params=None, headers=None):
        self.calls.append((url, params))
        return self.routes[url]


def test_registered():
    assert "dblp" in REGISTRY and "pubmed" in REGISTRY


def test_dblp_mapping_and_single_author():
    client = FakeClient({DBLP_API: FakeResponse(DBLP)})
    out = asyncio.run(DblpConnector(client).search("attention", limit=20))
    assert len(out) == 2
    assert out[0].authors == ["Ashish Vaswani", "Noam Shazeer"]
    assert out[0].doi == "10.48550/arxiv.1706.03762"  # 归一化小写
    assert out[0].year == 2017 and out[0].venue == "CoRR"
    assert out[1].authors == ["Solo Author"]  # 单作者 dict 形态
    assert out[1].doi is None


def test_dblp_non_json_raises_clean_error():
    client = FakeClient({DBLP_API: FakeResponse({}, text="<html>bot check</html>", ctype="text/html")})
    with pytest.raises(ValueError, match="非 JSON"):
        asyncio.run(DblpConnector(client).search("q"))


def test_dblp_empty_hits():
    client = FakeClient({DBLP_API: FakeResponse({"result": {"hits": {"@total": "0"}}})})
    assert asyncio.run(DblpConnector(client).search("q")) == []


def test_pubmed_two_stage_mapping():
    client = FakeClient({
        ESEARCH: FakeResponse(PUBMED_SEARCH),
        ESUMMARY: FakeResponse(PUBMED_SUMMARY),
    })
    out = asyncio.run(PubmedConnector(client).search("grain mold", limit=20))
    assert len(out) == 2
    assert client.calls[0][1]["term"] == "grain mold"
    assert client.calls[1][1]["id"] == "43132986,43000001"
    a, b = out
    assert a.id == "43132986" and a.year == 2026
    assert a.doi == "10.1007/s00122-026-05454-9"
    assert a.authors == ["Fatima N", "Wang M"]
    assert a.oa_status == "unknown" and a.fulltext_url is None
    assert a.extra["ids"]["pmid"] == "43132986"
    assert b.oa_status == "open"
    assert b.fulltext_url == "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11111111/"
    assert b.landing_url == "https://pubmed.ncbi.nlm.nih.gov/43000001/"


def test_pubmed_empty_idlist_skips_esummary():
    client = FakeClient({ESEARCH: FakeResponse({"esearchresult": {"idlist": []}})})
    assert asyncio.run(PubmedConnector(client).search("q")) == []
    assert len(client.calls) == 1


def test_pubmed_api_key_optional(monkeypatch):
    monkeypatch.setenv("NCBI_API_KEY", "test-key")
    client = FakeClient({
        ESEARCH: FakeResponse(PUBMED_SEARCH),
        ESUMMARY: FakeResponse(PUBMED_SUMMARY),
    })
    asyncio.run(PubmedConnector(client).search("q"))
    assert client.calls[0][1]["api_key"] == "test-key"
    assert client.calls[1][1]["api_key"] == "test-key"