"""可选 AI 评分：配置门控、输出解析、错误脱敏与 API 契约。"""
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app import ai_score
from app.main import app


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("AI_API_BASE", "AI_API_KEY", "AI_MODEL"):
        monkeypatch.delenv(k, raising=False)


def _enable(monkeypatch):
    monkeypatch.setenv("AI_API_BASE", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("AI_API_KEY", "sk-secret-123")
    monkeypatch.setenv("AI_MODEL", "test-model")


class _Resp:
    def __init__(self, status=200, content='[{"index":0,"score":8,"reason":"命中"}]'):
        self.status_code = status
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


def _fake_client(monkeypatch, resp=None, exc=None, capture=None):
    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            if capture is not None:
                capture.update(url=url, json=json, headers=headers)
            if exc:
                raise exc
            return resp

    monkeypatch.setattr(ai_score.httpx, "AsyncClient", FakeClient)


def test_config_disabled_by_default():
    assert ai_score.config() == {"enabled": False, "model": None}


def test_config_enabled(monkeypatch):
    _enable(monkeypatch)
    cfg = ai_score.config()
    assert cfg["enabled"] and cfg["model"] == "test-model"
    assert "sk-secret" not in str(cfg)  # 配置响应绝不带密钥


def test_score_disabled():
    out = asyncio.run(ai_score.score("q", [{"title": "t"}]))
    assert out["ok"] is False and "未配置" in out["error"]


def test_score_success_and_capture(monkeypatch):
    _enable(monkeypatch)
    cap = {}
    _fake_client(monkeypatch, resp=_Resp(content='```json\n[{"index":0,"score":12,"reason":"r"},{"index":9,"score":5},{"index":1,"score":"x"}]\n```'), capture=cap)
    out = asyncio.run(ai_score.score("mold", [{"title": "a"}, {"title": "b"}]))
    assert out["ok"] and out["model"] == "test-model"
    assert out["scores"] == [{"index": 0, "score": 10.0, "reason": "r"}]  # 越界截断/坏索引/坏分数被过滤
    assert cap["url"] == "http://127.0.0.1:9/v1/chat/completions"
    assert cap["headers"]["Authorization"] == "Bearer sk-secret-123"
    assert cap["json"]["model"] == "test-model"


def test_score_http_error_redacted(monkeypatch):
    _enable(monkeypatch)
    _fake_client(monkeypatch, resp=_Resp(status=401))
    out = asyncio.run(ai_score.score("q", [{"title": "t"}]))
    assert out["ok"] is False
    assert "sk-secret" not in out["error"]


def test_score_network_error(monkeypatch):
    _enable(monkeypatch)
    _fake_client(monkeypatch, exc=httpx.ConnectError("boom sk-secret-123"))
    out = asyncio.run(ai_score.score("q", [{"title": "t"}]))
    assert out["ok"] is False and "sk-secret" not in out["error"]


def test_score_bad_output(monkeypatch):
    _enable(monkeypatch)
    _fake_client(monkeypatch, resp=_Resp(content="我觉得这篇论文不错"))
    out = asyncio.run(ai_score.score("q", [{"title": "t"}]))
    assert out["ok"] is False


def test_api_config_and_gate():
    with TestClient(app) as client:
        assert client.get("/api/ai/config").json()["enabled"] is False
        r = client.post("/api/ai/score", json={"query": "q", "records": [{"title": "t"}]})
        assert r.status_code == 400 and "未配置" in r.json()["detail"]
        assert client.post("/api/ai/score", json={"query": "", "records": []}).status_code == 422
        assert client.post("/api/ai/score", json={"query": "q", "records": "x"}).status_code == 422