"""检索历史存储与 API 契约测试（全部落在 tmp_path，不碰真实 data/）。"""

import pytest
from fastapi.testclient import TestClient

from app import history
from app.main import app


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "DATA_DIR", tmp_path)
    monkeypatch.setattr(history, "HISTORY_FILE", tmp_path / "history.json")
    return tmp_path


def test_add_list_delete_clear(store):
    e = history.add_entry("mold detection", {"limit": "20"}, ["10.1/a", "https://doi.org/10.1/b"], ["W1"], 2)
    assert e["dois"] == ["10.1/a", "10.1/b"]  # DOI 前缀归一
    assert history.list_entries()[0]["id"] == e["id"]
    assert history.delete_entry(e["id"]) is True
    assert history.delete_entry("nope") is False
    history.add_entry("q2", {}, [], [], 0)
    history.clear()
    assert history.list_entries() == []


def test_same_query_params_updates_not_duplicates(store):
    history.add_entry("q", {"limit": "20"}, ["10.1/a"], [], 1)
    history.add_entry("q", {"limit": "20"}, ["10.1/a", "10.1/c"], [], 2)
    entries = history.list_entries()
    assert len(entries) == 1
    assert entries[0]["dois"] == ["10.1/a", "10.1/c"]
    history.add_entry("q", {"limit": "50"}, [], [], 0)
    assert len(history.list_entries()) == 2  # 参数不同 → 新条目


def test_cap_and_corrupt_file(store):
    for i in range(history.MAX_ENTRIES + 10):
        history.add_entry(f"q{i}", {}, [], [], 0)
    assert len(history.list_entries()) == history.MAX_ENTRIES
    (store / "history.json").write_text("{corrupt", encoding="utf-8")
    assert history.list_entries() == []
    assert history.add_entry("fresh", {}, [], [], 0) is not None  # 损坏后可重建


def test_empty_query_rejected(store):
    assert history.add_entry("   ", {}, [], [], 0) is None


def test_history_api_roundtrip(store):
    with TestClient(app) as client:
        entry = client.post("/api/history", json={
            "query": "土壤水分", "params": {"limit": "20"},
            "dois": ["10.1/x"], "openalex": ["W9"], "count": 1,
        }).json()
        assert entry["query"] == "土壤水分"
        assert client.get("/api/history").json()["entries"][0]["id"] == entry["id"]
        assert client.delete(f"/api/history/{entry['id']}").json() == {"ok": True}
        assert client.get("/api/history").json()["entries"] == []
        client.post("/api/history", json={"query": "q"})
        assert client.delete("/api/history").json() == {"ok": True}


def test_history_api_validation(store):
    with TestClient(app) as client:
        assert client.post("/api/history", json={"query": ""}).status_code == 422
        assert client.post("/api/history", json=["not", "dict"]).status_code == 422
        assert client.post("/api/history", content=b"{bad", headers={"Content-Type": "application/json"}).status_code == 400
        # 非字符串标识符被过滤，不会污染存储
        e = client.post("/api/history", json={"query": "q", "dois": ["10.1/ok", 5, None], "count": "x"}).json()
        assert e["dois"] == ["10.1/ok"] and e["count"] == 0