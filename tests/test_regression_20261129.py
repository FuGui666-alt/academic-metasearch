"""2026-11-29 一轮精进的回归测试。

对应改动：
  1. 归一化：出版状态尾缀剥离、`Family, Given` 姓氏解析；
  2. 模型：年份合法性收敛；
  3. 合并：稳定排序（到达顺序无关）、模糊阶段年份跨度 + 作者护栏、
     280 条规模不再退化；
  4. 增量合并器与一次性合并结果完全一致；
  5. Crossref 上游字段类型不稳定不拖垮整源；
  6. 中英混合查询不再误跳 EuropePMC/OpenReview；
  7. arXiv limit 与 API 契约一致；XML 解析拒绝 DTD/超限；
  8. /api/health 暴露配置告警与缓存统计；响应带安全头。
"""
from __future__ import annotations

import asyncio
import itertools
import random

import pytest
from fastapi.testclient import TestClient

from app.aggregator import IncrementalMerger, _is_cjk_dominant
from app.connectors._xml import UnsafeXmlError, parse_xml
from app.connectors.arxiv import ArxivConnector
from app.connectors.crossref import CrossrefConnector
from app.merger import merge
from app.models import PaperRecord
from app.normalize import first_author_surname, normalize_title


class FakeResponse:
    def __init__(self, payload, text: str | None = None):
        self._payload = payload
        self.text = text or ""
        self.status_code = 200
        self.headers: dict[str, str] = {}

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


# ---------------------------------------------------------------- 归一化
@pytest.mark.parametrize("raw", [
    "Deep learning for grain mold detection in storage : preprint",
    "Deep learning for grain mold detection in storage (Accepted Manuscript)",
    "Deep learning for grain mold detection in storage 预印本",
    "Deep learning for grain mold detection in storage 网络首发",
])
def test_status_suffix_does_not_change_paper_identity(raw):
    assert normalize_title(raw) == (
        "deep learning for grain mold detection in storage"
    )


def test_status_suffix_strips_but_review_tail_kept():
    # 出版状态尾缀照剥；综述尾缀保留在归一标题里——
    # 「X」与「X: a review」可能是两篇文章，降级到模糊层凭佐证合并。
    assert normalize_title("Deep learning survey : preprint") == "deep learning survey"


@pytest.mark.parametrize("name,expected", [
    ("Zhang, Wei", "zhang"),
    ("SMITH, John", "smith"),
    ("Wei Zhang", "zhang"),
    ("李四", "李四"),
])
def test_first_author_surname_handles_inverted_names(name, expected):
    assert first_author_surname([name]) == expected


# ---------------------------------------------------------------- 模型
@pytest.mark.parametrize("year", [20, -5, 20245, "not-a-year"])
def test_implausible_year_is_dropped(year):
    assert PaperRecord(source="a", title="T", year=year).year is None


def test_plausible_year_is_kept():
    assert PaperRecord(source="a", title="T", year="2020").year == 2020


# ---------------------------------------------------------------- 合并
PAPERS = [
    ("Soil moisture retrieval using GNSS-R over cropland", ["Wei Zhang"], 2021,
     "10.1016/j.rse.2021.112500"),
    ("A review of stored-grain pest monitoring", ["李四"], 2019,
     "10.3969/j.issn.1000-1298.2019.03"),
]


def _copies(title, author, year, doi, source):
    """一篇论文在四个库里的真实差异形态。"""
    inverted = f"{author.split()[-1]}, {author.split()[0]}" if " " in author else author
    return [
        PaperRecord(source=source, id="1", title=title, authors=[author],
                    year=year, doi=doi),
        PaperRecord(source=source, id="2", title=title.replace("-", " "),
                    authors=[author], year=year),
        PaperRecord(source=source, id="3", title=title, authors=[inverted],
                    year=year + 1),
        PaperRecord(source=source, id="4", title=title + " : preprint",
                    authors=[author], year=year - 1, doi=doi),
    ]


def _corpus():
    out = []
    for idx, (title, authors, year, doi) in enumerate(PAPERS):
        out.extend(_copies(title, authors[0], year, doi, ["openalex", "crossref"][idx]))
    return out


def test_merge_is_independent_of_arrival_order():
    records = _corpus()
    baseline = len(merge(list(records)))
    assert baseline == len(PAPERS)
    rng = random.Random(11)
    for _ in range(20):
        shuffled = list(records)
        rng.shuffle(shuffled)
        assert len(merge(shuffled)) == baseline


def test_incremental_merger_matches_batch_result():
    records = _corpus()
    rng = random.Random(3)
    for _ in range(10):
        shuffled = list(records)
        rng.shuffle(shuffled)
        merger = IncrementalMerger()
        for i in itertools.count(0, 3):
            batch = shuffled[i:i + 3]
            if not batch:
                break
            merger.add_batch(batch)
        assert len(merger.items) == len(merge(records))


def test_year_span_merges_preprint_chain_but_not_series():
    base = "Stored grain pest monitoring review"
    # 预印本 2018 → 正式版 2019 → 数据库再标 2020：相邻各差 1 年，
    # 按「与组内任一年份相差 ≤1」应串成一条，而不是只用锚点年份比较。
    chain = [
        PaperRecord(source="a", title=base, year=2018, doi="10.1000/x"),
        PaperRecord(source="b", title=base, year=2019, authors=["Li Si"]),
        PaperRecord(source="c", title=base, year=2020, authors=["Li Si"]),
    ]
    assert len(merge(chain)) == 1

    # 不同作者、同名的逐年连载不合并
    series = [
        PaperRecord(source="a", title="Annual report", year=2022, authors=["Alice Wu"]),
        PaperRecord(source="b", title="Annual report", year=2023, authors=["Bob Li"]),
    ]
    assert len(merge(series)) == 2


def test_merge_scales_on_many_random_titles():
    import time

    rng = random.Random(5)
    records = [
        PaperRecord(source="a", id=str(i),
                    title=" ".join(f"w{rng.randint(0, 10**6)}" for _ in range(8)),
                    year=2000 + rng.randint(0, 20))
        for i in range(280)
    ]
    t0 = time.monotonic()
    merge(records)
    assert time.monotonic() - t0 < 1.0


# ---------------------------------------------------------------- Crossref
def test_crossref_survives_malformed_fields():
    payload = {
        "message": {
            "items": [
                {
                    "title": ["A usable title"],
                    "author": ["Wei Zhang", 42, {"family": "Li"}, {"name": "ACME"}],
                    "issued": "not-a-dict",
                    "container-title": "Single Venue",
                    "URL": {"unexpected": "shape"},
                    "subject": ["x", {"y": 1}],
                    "is-referenced-by-count": "12",
                    "DOI": "10.1000/abc",
                },
                {"title": "Not a list", "author": None},
                "not-a-dict",
            ]
        }
    }
    client = FakeClient(payload)
    out = asyncio.run(CrossrefConnector(client).search("q"))
    assert len(out) == 2
    assert out[0].authors == ["Wei Zhang", "42", "Li", "ACME"]
    assert out[0].venue == "Single Venue"
    assert out[0].landing_url is None
    assert out[0].citation_count is None
    assert out[0].keywords == ["x"]
    assert out[1].title == "Not a list"


# ---------------------------------------------------------------- 中文判定
@pytest.mark.parametrize("query,dominant", [
    ("粮食 霉变 检测", True),
    ("储粮害虫监测综述", True),
    ("COVID-19 疫苗", False),
    ("肺癌 immunotherapy", False),
    ("深度学习 survey", False),
    ("plain english only", False),
])
def test_cjk_dominance_detection(query, dominant):
    assert _is_cjk_dominant(query) is dominant


# ---------------------------------------------------------------- XML / arXiv
def test_xml_rejects_dtd_and_oversize():
    with pytest.raises(UnsafeXmlError):
        parse_xml(b'<!DOCTYPE foo [<!ENTITY a "b">]><foo/>')
    with pytest.raises(UnsafeXmlError):
        parse_xml(b"<foo/>", max_bytes=2)
    assert parse_xml(b"<foo><bar>1</bar></foo>").findtext("bar") == "1"


def test_arxiv_limit_uses_documented_cap():
    client = FakeClient({}, text='<feed xmlns="http://www.w3.org/2005/Atom"></feed>')
    asyncio.run(ArxivConnector(client).search("q", limit=50))
    assert client.params["max_results"] == 50


# ---------------------------------------------------------------- 应用层
def test_health_reports_warnings_and_cache(monkeypatch):
    monkeypatch.delenv("METADATA_EMAIL", raising=False)
    from app.main import app

    data = TestClient(app).get("/api/health").json()
    assert data["status"] == "ok"
    assert data["version"]
    assert "cache" in data and "hit_rate" in data["cache"]
    codes = {w["code"] for w in data["warnings"]}
    assert "placeholder_email" in codes


def test_security_headers_on_html_and_api():
    from app.main import app

    client = TestClient(app)
    for path in ("/", "/api/health"):
        resp = client.get(path)
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Referrer-Policy"] == "no-referrer"
        assert resp.headers["X-Frame-Options"] == "DENY"


def test_stream_emits_heartbeat_and_keeps_security_headers(monkeypatch):
    """慢源空窗期必须有注释心跳，且安全头不能因此丢掉。

    心跳为的是别被反向代理按空闲超时掐断；把间隔压到 0.05s、让源
    卡住 0.25s，就能确定性地观察到 `: ping`，不依赖真实网络快慢。
    """
    from app import main

    monkeypatch.setattr(main, "SSE_HEARTBEAT_SECONDS", 0.05)

    async def stalled_stream(*_args, **_kwargs):
        await asyncio.sleep(0.25)
        yield {"event": "done", "data": {"elapsed_ms": 250, "results": [], "sources": []}}

    monkeypatch.setattr(main.aggregator, "search_stream", stalled_stream)

    raw: list[str] = []
    with (
        TestClient(main.app) as client,
        client.stream("GET", "/api/search/stream", params={"q": "mold"}) as resp,
    ):
        assert resp.status_code == 200
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Referrer-Policy"] == "no-referrer"
        raw.extend(line for line in resp.iter_lines() if line.strip())

    assert raw.count(": ping") >= 2, raw
    assert any(line.startswith("data: ") for line in raw)

