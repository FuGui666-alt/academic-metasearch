"""End-to-end HTTP and MCP bibliography contracts without third-party calls."""
import asyncio
import inspect
import json
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.bibliography import MAX_TEXT_BYTES
from app.bibliography_api import MAX_REQUEST_BYTES
from app.main import app

SAMPLE = """TY  - JOUR
TI  - 土壤水分研究
AU  - 张三
AU  - Li, Mei
PY  - 2024
JO  - 测试期刊
VL  - 12
IS  - 3
SP  - 7
EP  - 15
DO  - 10.1000/test
UR  - https://example.org/paper
ER  -
"""


def test_http_import_and_export_roundtrip_no_network():
    with (
        patch.object(httpx.AsyncClient, "request", side_effect=AssertionError("no upstream")),
        TestClient(app) as client,
    ):
        response = client.post("/api/bibliography/import", json={"text": SAMPLE * 2})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["format"] == "ris"
        assert (payload["input_count"], payload["total"], payload["duplicates"]) == (2, 1, 1)
        record = payload["results"][0]
        assert record["doi"] == "10.1000/test"
        assert record["authors"] == ["张三", "Li, Mei"]
        assert record["oa_status"] == "unknown" and record["fulltext_url"] is None
        for fmt in ("bibtex", "ris", "csl-json"):
            exported = client.post("/api/bibliography/export", json={"records": [record], "format": fmt})
            assert exported.status_code == 200, exported.text
            data = exported.json()
            assert data["format"] == fmt and data["content"]
            if fmt != "csl-json":
                reread = client.post("/api/bibliography/import", json={"text": data["content"], "format": fmt})
                assert reread.status_code == 200, reread.text
                assert reread.json()["results"][0]["title"] == record["title"]
            else:
                csl = json.loads(data["content"])[0]
                assert csl["volume"] == "12" and csl["issue"] == "3"
                assert csl["page"] in {"7-15", "7--15"}


@pytest.mark.parametrize("path,payload", [
    ("import", {}), ("import", {"text": 123}), ("import", {"text": SAMPLE, "format": []}),
    ("import", {"text": ""}), ("import", {"text": SAMPLE, "format": "pdf"}),
    ("export", {"records": "arbitrary/path"}), ("export", {"records": [], "format": 1}),
    ("export", {"records": [{"title": "T"}], "format": "html"}),
])
def test_bibliography_validation(path, payload):
    with TestClient(app) as client:
        assert client.post(f"/api/bibliography/{path}", json=payload).status_code == 422


@pytest.mark.parametrize("body", [b"{", b"[]", b"null", b"\xff", b"[" * 1500])
def test_invalid_json_is_client_error(body):
    with TestClient(app) as client:
        response = client.post("/api/bibliography/import", content=body, headers={"Content-Type": "application/json"})
        assert response.status_code in {400, 422}


@pytest.mark.parametrize("fmt", ["bibtex", "ris", "csl-json"])
def test_export_invalid_unicode_doi_is_validation_error(fmt):
    payload = {"records": [{"title": "Valid title", "doi": "10.1000/\ud800"}], "format": fmt}
    # Deliberately use ensure_ascii: a valid JSON body can carry a lone surrogate.
    with TestClient(app) as client:
        response = client.post("/api/bibliography/export", content=json.dumps(payload), headers={
            "Content-Type": "application/json",
        })
        assert response.status_code == 422
        assert "Unicode" in response.json()["detail"]


def test_mcp_export_invalid_unicode_doi_is_explained_error():
    import mcp_server

    async def run():
        for fmt in ("bibtex", "ris", "csl-json"):
            response = await mcp_server.export_bibliography([
                {"title": "Valid title", "doi": "10.1000/\ud800"},
            ], fmt)
            assert "Unicode" in response["error"]
    asyncio.run(run())


def test_bibliography_transport_and_size_limits():
    with TestClient(app) as client:
        assert client.post("/api/bibliography/import", content=SAMPLE).status_code == 415
        assert client.post("/api/bibliography/import", json={"text": "x" * (MAX_TEXT_BYTES + 1)}).status_code == 422
        assert client.post("/api/bibliography/import", content=b"x", headers={
            "Content-Type": "application/json", "Content-Length": str(MAX_REQUEST_BYTES + 1),
        }).status_code == 413


def test_streaming_body_limit_without_content_length():
    async def run():
        async def body():
            for _ in range(9):
                yield b"x" * (1024 * 1024)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/bibliography/import", content=body(), headers={"Content-Type": "application/json"})
            assert response.status_code == 413
    asyncio.run(run())


def test_mcp_functions_match_http_contract_and_preserve_old_signatures():
    import mcp_server

    assert list(inspect.signature(mcp_server.metasearch).parameters) == ["q", "limit", "sources", "oa"]
    assert list(inspect.signature(mcp_server.citations).parameters) == ["id", "limit"]
    assert list(inspect.signature(mcp_server.oa_lookup).parameters) == ["doi"]
    assert not inspect.signature(mcp_server.list_sources).parameters

    async def run():
        with patch.object(httpx.AsyncClient, "request", side_effect=AssertionError("no upstream")):
            payload = await mcp_server.import_bibliography(SAMPLE)
            assert payload["total"] == 1
            result = await mcp_server.export_bibliography(payload["results"], "ris")
            assert "土壤水分研究" in result["content"]
            assert "error" in await mcp_server.import_bibliography("not a bibliography")
            assert "error" in await mcp_server.export_bibliography([], "invalid")
    asyncio.run(run())


def test_real_cnki_refworks_dialect_over_http():
    text = (
        "RT Journal Article\nA1 张三\nT1 知网标准题录\nJF 测试期刊\n"
        "YR 2020\nIS 12\nOP 1106-1111+1117\nvo 49\n"
        "LK https://example.org/cnki/record\n"
    )
    with TestClient(app) as client:
        response = client.post("/api/bibliography/import", json={"text": text})
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["format"] == "refworks" and data["total"] == 1
        record = data["results"][0]
        assert record["extra"]["bibliography"]["volume"] == "49"
        assert record["extra"]["bibliography"]["pages"] == "1106-1111+1117"
        assert record["landing_url"] == "https://example.org/cnki/record"
        for fmt in ("bibtex", "ris", "csl-json"):
            exported = client.post("/api/bibliography/export", json={"records": [record], "format": fmt})
            assert exported.status_code == 200, exported.text
            content = exported.json()["content"]
            if fmt == "csl-json":
                assert json.loads(content)[0]["page"] == "1106-1111+1117"
            else:
                reread = client.post("/api/bibliography/import", json={"text": content, "format": fmt})
                assert reread.status_code == 200, reread.text
                assert reread.json()["results"][0]["extra"]["bibliography"]["pages"].replace("--", "-") == "1106-1111+1117"


def test_frontend_new_controls_and_source_discovery_contract():
    with TestClient(app) as client:
        html = client.get("/").text
        for control in ("bibliographyFile", "bibliographyText", "bibliographyImport", "bibliographyExport", "bibliographyStatus"):
            assert f'id="{control}"' in html
        assert "远程部署" in html
        sources = client.get("/api/sources").json()["sources"]
        assert {"hal", "osti", "ntrs", "inspire", "dblp", "pubmed"} <= {s["name"] for s in sources}
        assert len(sources) == 16
