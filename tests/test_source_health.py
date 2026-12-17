"""源健康：结构化状态、仅瞬态重试一次、健康表与端点暴露。"""
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app.aggregator import _SOURCE_HEALTH, Aggregator, _is_transient, source_health
from app.main import app
from app.models import PaperRecord


@pytest.fixture(autouse=True)
def _clear_health():
    _SOURCE_HEALTH.clear()
    yield
    _SOURCE_HEALTH.clear()


def _status_error(code):
    return httpx.HTTPStatusError(
        "err", request=httpx.Request("GET", "https://x"), response=httpx.Response(code)
    )


def _make_conn(behaviors):
    state = {"i": 0}

    class Conn:
        name = "fake"
        label = "Fake"
        timeout = 5

        def __init__(self, client):
            pass

        async def search(self, query, limit):
            i = state["i"]
            state["i"] += 1
            b = behaviors[min(i, len(behaviors) - 1)]
            if b == "ok":
                return [PaperRecord(source="fake", id="1", title="T")]
            raise b

    return Conn


def _run(behaviors):
    async def go():
        agg = Aggregator(timeout=5)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200)), trust_env=False
        ) as client:
            return await agg._run_one(client, _make_conn(behaviors), "q", 5)
    return asyncio.run(go())


def test_is_transient_classification():
    assert _is_transient(_status_error(429))
    assert _is_transient(_status_error(503))
    assert _is_transient(TimeoutError())
    assert _is_transient(httpx.ConnectError("boom"))
    assert not _is_transient(_status_error(403))
    assert not _is_transient(_status_error(500))
    assert not _is_transient(ValueError("non-JSON"))


def test_retry_once_on_429_then_success():
    stat, recs = _run([_status_error(429), "ok"])
    assert stat.ok and len(recs) == 1
    assert stat.attempts == 2
    assert stat.http_status == 200


def test_no_retry_on_403():
    stat, recs = _run([_status_error(403)])
    assert not stat.ok and recs == []
    assert stat.attempts == 1
    assert stat.http_status == 403
    assert stat.error_class == "HTTPStatusError"


def test_no_retry_on_dblp_antibot_valueerror():
    stat, _ = _run([ValueError("非 JSON 响应（反爬）")])
    assert not stat.ok
    assert stat.attempts == 1
    assert stat.error_class == "ValueError"


def test_timeout_retries_once():
    stat, _ = _run([TimeoutError(), "ok"])
    assert stat.ok and stat.attempts == 2


def test_health_table_records_success_and_failure():
    _run(["ok"])
    assert source_health()["fake"]["last_success_at"] > 0
    _SOURCE_HEALTH.clear()
    _run([_status_error(403)])
    h = source_health()["fake"]
    assert "last_success_at" not in h
    assert h["http_status"] == 403 and h["error_class"] == "HTTPStatusError"


def test_health_endpoint_exposes_source_health():
    _run(["ok"])
    with TestClient(app) as client:
        data = client.get("/api/health").json()
    assert "fake" in data["source_health"]
    assert data["source_health"]["fake"]["last_success_at"] > 0


def test_sources_endpoint_exposes_last_success():
    _SOURCE_HEALTH["crossref"] = {"last_success_at": 1700000000}
    with TestClient(app) as client:
        data = client.get("/api/sources").json()
    cr = next(s for s in data["sources"] if s["name"] == "crossref")
    assert cr["last_success_at"] == 1700000000