"""本轮优化项的针对性回归测试。

覆盖：OpenAIRE 全文契约、arXiv 查询字面化、OpenAlex 可选 key、
单条坏记录防御、MCP limit 校验、DOI 路径编码、跳过源的语义标记。
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.aggregator import Aggregator, SourceResult
from app.cache import SEARCH_CACHE, TTLCache
from app.citations import CitationClient
from app.connectors.arxiv import ArxivConnector
from app.connectors.datacite import DataCiteConnector
from app.connectors.openaire import OpenAireConnector
from app.connectors.openalex import OpenAlexConnector
from app.connectors.semanticscholar import SemanticScholarConnector
from app.connectors.zenodo import ZenodoConnector
from app.enrich import OaEnricher, _doi_path
from app.redact import redact_secrets


class FakeResponse:
    def __init__(self, payload, text: str | None = None):
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload)
        self.headers: dict[str, str] = {}
        self.status_code = 200

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


class FakeClient:
    def __init__(self, payload, text: str | None = None):
        self.payload = payload
        self.text = text
        self.params = None

    async def get(self, url, params=None, headers=None):
        self.params = params
        return FakeResponse(self.payload, self.text)


def test_openaire_unknown_oa_never_labels_first_url_as_fulltext():
    xml = """<r><results><result>
      <title>Landing only</title>
      <url>https://example.org/article</url>
    </result></results></r>"""
    record = asyncio.run(OpenAireConnector(FakeClient({}, text=xml)).search("q"))[0]
    assert record.oa_status == "unknown"
    assert record.fulltext_url is None
    assert record.landing_url == "https://example.org/article"


def test_arxiv_query_is_literal_terms_not_lucene_syntax():
    empty = """<feed xmlns="http://www.w3.org/2005/Atom"></feed>"""
    client = FakeClient({}, text=empty)
    asyncio.run(ArxivConnector(client).search('soil AND water (test) "x"'))
    assert client.params["search_query"] == (
        'all:"soil" AND all:"water" AND all:"test" AND all:"x"'
    )


def test_arxiv_quoted_phrase_is_preserved():
    empty = """<feed xmlns="http://www.w3.org/2005/Atom"></feed>"""
    client = FakeClient({}, text=empty)
    asyncio.run(ArxivConnector(client).search('"soil water" AND test'))
    assert client.params["search_query"] == 'all:"soil water" AND all:"test"'


def test_openalex_api_key_is_optional(monkeypatch):
    monkeypatch.setenv("OPENALEX_API_KEY", "secret-key")
    client = FakeClient({"results": []})
    asyncio.run(OpenAlexConnector(client).search("q"))
    assert client.params["api_key"] == "secret-key"

    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    client = FakeClient({"results": []})
    asyncio.run(OpenAlexConnector(client).search("q"))
    assert "api_key" not in client.params


def test_datacite_skips_non_dict_elements_instead_of_crashing():
    payload = {"data": [{
        "id": "10.1000/ds",
        "attributes": {
            "titles": [{"title": "Dataset"}],
            "creators": ["bad", None, {"name": "Good Author"}],
            "descriptions": ["bad", {"descriptionType": "Abstract", "description": "A"}],
            "subjects": ["bad", {"subject": "soil"}],
            "rightsList": [None, {"rightsUri": "https://creativecommons.org/licenses/by/4.0/"}],
        },
    }]}
    record = asyncio.run(DataCiteConnector(FakeClient(payload)).search("q"))[0]
    assert record.title == "Dataset"
    assert record.authors == ["Good Author"]
    assert record.keywords == ["soil"]
    assert record.abstract == "A"
    assert record.oa_status == "open"


def test_zenodo_skips_non_dict_items_and_links():
    payload = {"hits": {"hits": [
        {"metadata": "bad"},
        {
            "id": 1,
            "metadata": {
                "title": "Record",
                "creators": ["bad", {"name": "A"}],
                "keywords": "not-a-list",
                "publication_date": "2024-01-01",
            },
            "links": "bad",
            "files": [None],
        },
    ]}}
    records = asyncio.run(ZenodoConnector(FakeClient(payload)).search("q"))
    assert len(records) == 1
    assert records[0].authors == ["A"]
    assert records[0].keywords == []
    assert records[0].landing_url is None


def test_semanticscholar_skips_non_dict_elements():
    payload = {"data": [{
        "title": "Paper",
        "authors": ["bad", None, {"name": "A"}],
        "externalIds": "bad",
        "openAccessPdf": "bad",
        "fieldsOfStudy": ["F", {"x": 1}],
        "year": 2024,
    }]}
    record = asyncio.run(SemanticScholarConnector(FakeClient(payload)).search("q"))[0]
    assert record.authors == ["A"]
    assert record.keywords == ["F"]
    assert record.doi is None
    assert record.fulltext_url is None


def test_datacite_non_dict_payload_is_treated_as_empty():
    # 上游若返回 JSON 数组/字符串，不能对非 dict 调 .get() 而整源失败。
    assert asyncio.run(DataCiteConnector(FakeClient(["bad"])).search("q")) == []


def test_semanticscholar_non_list_authors_does_not_crash():
    payload = {"data": [{"title": "Paper", "authors": "bad"}]}
    record = asyncio.run(SemanticScholarConnector(FakeClient(payload)).search("q"))[0]
    assert record.authors == []


def test_redact_secrets_hides_query_values():
    text = (
        "HTTPStatusError: Client error '403 Forbidden' for url "
        "'https://api.openalex.org/works?api_key=sk-live&mailto=a@b.com&per-page=10'"
    )
    out = redact_secrets(text)
    assert "sk-live" not in out
    assert "a@b.com" not in out
    assert "api_key=***" in out
    assert "mailto=***" in out
    assert "per-page=10" in out


def test_source_error_is_redacted_before_reaching_clients():
    class BoomConnector:
        name = "boom"
        label = "Boom"
        timeout = 1.0

        def __init__(self, client):
            self.client = client

        async def search(self, query, limit=20):
            raise RuntimeError("GET https://api.example/x?api_key=secret&mailto=a@b.com")

    stat, records = asyncio.run(
        Aggregator()._run_one(None, BoomConnector, "q", 20)
    )
    assert records == []
    assert stat.ok is False
    assert "secret" not in (stat.error or "")
    assert "a@b.com" not in (stat.error or "")


def test_citation_client_enforces_its_timeout():
    class SlowClient:
        async def get(self, *args, **kwargs):
            await asyncio.sleep(0.05)

    with pytest.raises(httpx.TimeoutException):
        asyncio.run(CitationClient(timeout=0.01)._get(SlowClient(), "https://x", {}))


def test_mcp_citations_rejects_non_numeric_limit():
    import mcp_server

    data = asyncio.run(mcp_server.citations("W1", limit="abc"))
    assert data == {"error": "limit 必须是 1~50 的整数"}


def test_enrich_lookup_applies_per_request_timeout(monkeypatch):
    class SlowClient:
        async def get(self, *args, **kwargs):
            await asyncio.sleep(0.05)

    monkeypatch.setattr(
        "app.connectors.base.get_shared_client", lambda: SlowClient()
    )
    result = asyncio.run(
        OaEnricher(per_request_timeout=0.01, budget_seconds=0.1).enrich_lookup(
            "10.1000/x"
        )
    )
    assert result is None


def test_mcp_limit_rejects_non_numeric_with_structured_error():
    import mcp_server

    data = asyncio.run(mcp_server.metasearch("q", limit="abc"))
    assert data == {"error": "limit 必须是 1~50 的整数"}


def test_doi_path_encodes_query_and_fragment_but_keeps_slashes():
    assert _doi_path("10.1000/a?x=1#frag") == "10.1000/a%3Fx%3D1%23frag"


def test_skipped_sources_are_tagged_and_not_counted_as_failures(monkeypatch):
    import app.aggregator as module

    registry = {
        name: SimpleNamespace(name=name, label=name, enabled=True)
        for name in ("europepmc", "openreview")
    }
    monkeypatch.setattr(module, "REGISTRY", registry)
    monkeypatch.setattr(module, "SEARCH_CACHE", TTLCache())

    async def run():
        return [e async for e in Aggregator().search_stream("图书馆", sources=None)]

    events = asyncio.run(run())
    sources = [e["data"] for e in events if e["event"] == "source"]
    assert all(item["skipped"] is True for item in sources)
    assert all(item["ok"] is False for item in sources)
    done = next(e["data"] for e in events if e["event"] == "done")
    assert all(item["skipped"] is True for item in done["sources"])
    assert done["total"] == 0


def test_source_result_defaults_to_not_skipped():
    assert SourceResult("x", "X", ok=True).skipped is False
    # 保证缓存键独立，避免与其它测试互相污染（这里只是防御性清理）
    SEARCH_CACHE._d.clear()
