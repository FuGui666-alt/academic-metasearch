"""缓存键须含去重策略、排序方法与工具版本，规则升级后不得命中旧缓存。"""
import app
from app.aggregator import Aggregator


def _key(**kw):
    base = {"query": "q", "limit_per_source": 20, "names": ["crossref"], "enrich_oa": False}
    base.update(kw)
    return Aggregator._cache_key(**base)


def test_cache_key_varies_by_dedup_policy():
    assert _key(dedup_policy="strict") != _key(dedup_policy="work")


def test_cache_key_varies_by_rank_method():
    assert _key(rank_method="score") != _key(rank_method="rrf")


def test_cache_key_varies_by_version(monkeypatch):
    k1 = _key()
    monkeypatch.setattr(app, "__version__", "99.99.99")
    k2 = _key()
    assert k1 != k2


def test_cache_key_varies_by_oa():
    assert _key(enrich_oa=False) != _key(enrich_oa=True)