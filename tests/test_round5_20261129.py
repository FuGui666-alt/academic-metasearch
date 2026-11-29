"""2026-11-29 第 5 轮复核的回归测试。

覆盖四类真实缺陷：
  1. 通用标题（Editorial/Preface…）同年不同作者被误合并；
  2. XML 的 DTD 检查只扫前 4 KB，前置填充可绕过；
  3. /api/search?oa=true 的增强结果从不进缓存，重复请求重复打 Unpaywall；
  4. citations 的联系邮箱在 import 期固化，运行期配置不生效。
另含标题类型/长度无界输入的收敛测试。
"""
from __future__ import annotations

import asyncio

import pytest

from app import citations
from app.aggregator import Aggregator, SourceResult
from app.cache import TTLCache
from app.connectors import _xml
from app.merger import merge
from app.models import MAX_TITLE_CHARS, PaperRecord


def _rec(title, year, authors, venue="V", doi=None, source="crossref"):
    return PaperRecord(
        title=title, year=year, authors=authors, venue=venue, doi=doi,
        source=source, id=f"{source}:{title[:6]}:{year}",
    )


# ---------- 1. 通用标题不再跨作者误合并 ----------
@pytest.mark.parametrize(
    "title,year",
    [
        ("Editorial", 2021),
        ("Introduction", 2020),
        ("Preface", 2019),
        ("Guest Editorial", 2022),
        ("Contents", 2018),
    ],
)
def test_generic_title_same_year_different_authors_not_merged(title, year):
    out = merge([
        _rec(title, year, ["Smith, John"], venue="Journal A"),
        _rec(title, year, ["Chen, Li"], venue="Journal B", source="openalex"),
    ])
    assert len(out) == 2, f"{title} 被误合并：{out}"


def test_generic_title_same_year_same_author_still_merged():
    out = merge([
        _rec("Editorial", 2021, ["Smith, John"], venue="Journal A"),
        _rec("Editorial", 2021, ["Smith, John"], venue="Journal A", source="openalex"),
    ])
    assert len(out) == 1
    assert out[0].sources == ["crossref", "openalex"]


def test_generic_title_author_missing_still_merged():
    """一侧没有作者时无从核对，维持合并（宁合不拆）。"""
    out = merge([
        _rec("Editorial", 2021, ["Smith, John"]),
        _rec("Editorial", 2021, [], source="openalex"),
    ])
    assert len(out) == 1


def test_specific_long_title_cross_source_still_merged():
    title = "Optical fiber humidity sensor for grain storage mold detection"
    out = merge([
        _rec(title, 2024, ["Zhang, Wei"], venue="Sensors"),
        _rec(title + ".", 2024, ["Zhang, Wei"], venue="Sensors", source="openalex"),
    ])
    assert len(out) == 1


def test_cjk_surname_with_space_matches_without_space():
    out = merge([
        _rec("储粮霉变光电检测方法", 2023, ["张 三"]),
        _rec("储粮霉变光电检测方法", 2023, ["张三"], source="openalex"),
    ])
    assert len(out) == 1


# ---------- 2. XML 闸门扫全文 ----------
def _payload_with_doctype_after_4kb() -> bytes:
    return (
        b"<?xml version='1.0'?>\n<!--"
        + b"x" * 5000
        + b"-->\n<!DOCTYPE r [<!ENTITY a 'boom'>]>\n<r>&a;</r>"
    )


def test_doctype_after_4kb_rejected_even_without_defusedxml(monkeypatch):
    monkeypatch.setattr(_xml, "_SafeET", None)
    with pytest.raises(_xml.UnsafeXmlError, match="DTD"):
        _xml.parse_xml(_payload_with_doctype_after_4kb())


def test_doctype_after_4kb_rejected_with_defusedxml():
    with pytest.raises(_xml.UnsafeXmlError, match="DTD"):
        _xml.parse_xml(_payload_with_doctype_after_4kb())


def test_lowercase_entity_after_4kb_rejected(monkeypatch):
    monkeypatch.setattr(_xml, "_SafeET", None)
    payload = b"<r>" + b"y" * 5000 + b"<!entity x 'y'></r>"
    with pytest.raises(_xml.UnsafeXmlError):
        _xml.parse_xml(payload)


def test_clean_xml_still_parses():
    root = _xml.parse_xml(b"<?xml version='1.0'?><r><a>1</a></r>")
    assert root.tag == "r"


# ---------- 3. OA 增强结果进缓存 ----------
def _isolate_cache(monkeypatch):
    monkeypatch.setattr("app.aggregator.SEARCH_CACHE", TTLCache(maxsize=10, ttl=60))


def _fake_run_one(record, counter):
    async def run(self, client, cls, query, limit):
        counter["fanout"] += 1
        return (
            SourceResult(name=cls.name, label=cls.label, ok=True, count=1),
            [record],
        )

    return run


def _patch_registry_single(monkeypatch):
    from app.aggregator import REGISTRY
    from app.connectors.base import BaseConnector

    class OnlyOne(BaseConnector):
        name = "fake"
        label = "Fake"
        entity_type = "paper"

        async def search(self, query, limit):  # pragma: no cover - 被 _run_one 替身覆盖
            return []

    monkeypatch.setitem(REGISTRY, "fake", OnlyOne)
    return OnlyOne


def test_oa_search_result_is_cached(monkeypatch):
    _isolate_cache(monkeypatch)
    _patch_registry_single(monkeypatch)
    counters = {"fanout": 0, "enrich": 0}

    record = PaperRecord(title="T", year=2024, doi="10.1000/a", source="fake")
    monkeypatch.setattr(
        Aggregator, "_run_one", _fake_run_one(record, counters)
    )

    from app.enrich import OaEnricher

    async def fake_enrich(self, records):
        counters["enrich"] += 1
        return {}

    monkeypatch.setattr(OaEnricher, "enrich", fake_enrich)

    ag = Aggregator()
    first = asyncio.run(ag.search("q", 20, ["fake"], enrich_oa=True))
    second = asyncio.run(ag.search("q", 20, ["fake"], enrich_oa=True))

    assert counters["enrich"] == 1, "第二次相同 OA 请求不应再打 Unpaywall"
    assert counters["fanout"] == 1, "第二次相同请求不应再扇出上游"
    assert len(first.results) == 1
    assert len(second.results) == 1
    assert "fake" in second.results[0].sources


def test_plain_then_oa_shares_single_fanout(monkeypatch):
    _isolate_cache(monkeypatch)
    _patch_registry_single(monkeypatch)
    counters = {"fanout": 0, "enrich": 0}
    record = PaperRecord(title="T2", year=2023, doi="10.1000/b", source="fake")
    monkeypatch.setattr(Aggregator, "_run_one", _fake_run_one(record, counters))

    from app.enrich import OaEnricher

    async def fake_enrich(self, records):
        counters["enrich"] += 1
        return {}

    monkeypatch.setattr(OaEnricher, "enrich", fake_enrich)

    ag = Aggregator()
    base = asyncio.run(ag.search("q2", 20, ["fake"], enrich_oa=False))
    oa = asyncio.run(ag.search("q2", 20, ["fake"], enrich_oa=True))

    assert len(base.results) == len(oa.results) == 1
    assert counters["fanout"] == 1, "OA 版本应复用基础结果，不该重复扇出"
    assert counters["enrich"] == 1


def test_oa_false_key_does_not_expose_enriched_results(monkeypatch):
    """oa=false 的缓存不能返回带 OA 标注的副本。"""
    _isolate_cache(monkeypatch)
    _patch_registry_single(monkeypatch)
    record = PaperRecord(title="T3", year=2022, doi="10.1000/c", source="fake")
    monkeypatch.setattr(
        Aggregator, "_run_one", _fake_run_one(record, {"fanout": 0})
    )

    from app.enrich import OaEnricher

    async def fake_enrich(self, records):
        return {
            "10.1000/c": {
                "is_oa": True,
                "oa_status": "gold",
                "pdf_url": "https://example.org/a.pdf",
                "landing_url": None,
                "license": "cc-by",
                "version": "vor",
                "host_type": "repository",
                "in_doaj": True,
            }
        }

    monkeypatch.setattr(OaEnricher, "enrich", fake_enrich)

    ag = Aggregator()
    oa = asyncio.run(ag.search("q3", 20, ["fake"], enrich_oa=True))
    plain = asyncio.run(ag.search("q3", 20, ["fake"], enrich_oa=False))

    assert oa.results[0].record.oa_status == "open"
    assert plain.results[0].record.oa_status != "open"


# ---------- 4. 邮箱跟随运行期配置 ----------
def test_citation_mailto_follows_runtime_env(monkeypatch):
    monkeypatch.setenv("METADATA_EMAIL", "someone@example.edu")
    assert citations._mailto() == "someone@example.edu"
    monkeypatch.setenv("METADATA_EMAIL", "other@example.edu")
    assert citations._mailto() == "other@example.edu"


# ---------- 5. 标题/摘要边界 ----------
def test_title_is_coerced_and_bounded():
    rec = PaperRecord(title=12345, source="s")
    assert rec.title == "12345"
    long_title = "x" * (MAX_TITLE_CHARS + 500)
    rec = PaperRecord(title=long_title, source="s")
    assert len(rec.title) == MAX_TITLE_CHARS


def test_abstract_is_coerced_and_bounded():
    rec = PaperRecord(title="t", source="s", abstract={"a": "b"})
    assert isinstance(rec.abstract, str)
    rec = PaperRecord(title="t", source="s", abstract="y" * 70000)
    assert len(rec.abstract) == 65536
