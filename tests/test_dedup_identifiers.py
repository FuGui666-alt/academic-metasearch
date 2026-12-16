"""去重加固回归：跨源标识符精确合并、DOI 冲突守卫、综述尾缀佐证、rapidfuzz  parity。

标识符合并解决的场景：同一实体的不同源记录 DOI 一方缺失、标题略有差异，
但 arXiv ID / PMID / OpenAlex ID 相同——旧实现只能靠 0.92 模糊兜底，
标题差异稍大就漏合并。
"""
from difflib import SequenceMatcher

import pytest

from app import merger
from app.merger import merge
from app.models import PaperRecord
from app.normalize import (
    cross_ids,
    normalize_arxiv_id,
    normalize_title,
    strip_review_tail,
)


def _rec(source, title, authors=None, year=None, doi=None, ident="", ids=None):
    return PaperRecord(
        source=source, title=title, id=ident,
        authors=authors or [], year=year, doi=doi,
        extra={"ids": ids} if ids else {},
    )


# ---------------------------------------------------------------- 标识符合并

def test_same_arxiv_id_merges_across_sources_without_doi():
    a = _rec("arxiv", "Attention is all you need", ["Vaswani"], 2017,
             doi="10.48550/arXiv.1706.03762", ident="1706.03762v5")
    # S2 记录无 DOI、标题带扩展尾缀（模糊相似度 < 0.92），但 arXiv ID 相同
    b = _rec("semanticscholar", "Attention is all you need (extended technical report)",
             ["Vaswani"], 2017, ident="abc123", ids={"arxiv": "1706.03762"})
    out = merge([a, b])
    assert len(out) == 1
    assert set(out[0].sources) == {"arxiv", "semanticscholar"}


def test_conflicting_dois_block_identifier_merge():
    a = _rec("arxiv", "Some paper", ["Zhang"], 2020,
             doi="10.48550/arXiv.2001.00001", ident="2001.00001")
    b = _rec("crossref", "Some paper", ["Zhang"], 2020,
             doi="10.1000/published.2020", ident="x", ids={"arxiv": "2001.00001"})
    out = merge([a, b])
    assert len(out) == 2  # 两个不同 DOI = 两篇，标识符相同也不并


def test_pmid_merges_europepmc_and_openalex():
    a = _rec("europepmc", "Grain mold detection", ["Li"], 2021, ident="33000001")
    b = _rec("openalex", "Grain mold detection", ["Li"], 2021,
             doi="10.1000/grain.2021", ident="W123", ids={"pmid": "33000001"})
    out = merge([a, b])
    assert len(out) == 1
    assert out[0].record.doi == "10.1000/grain.2021"  # 缺失字段被补齐


def test_openalex_id_merges_when_title_differs():
    a = _rec("openalex", "Soil moisture retrieval", ["Zhang"], 2022, ident="W999")
    b = _rec("semanticscholar", "Soil moisture retrieval from GNSS-R observations",
             ["Zhang"], 2022, ident="s2id", ids={"openalex": "W999"})
    out = merge([a, b])
    assert len(out) == 1


def test_identifier_merge_is_order_independent():
    a = _rec("arxiv", "Paper X", ["Wang"], 2021, ident="2101.00002")
    b = _rec("semanticscholar", "Paper X technical report", ["Wang"], 2021,
             ident="s2", ids={"arxiv": "2101.00002"})
    assert len(merge([a, b])) == len(merge([b, a])) == 1


def test_transitive_identifier_union():
    a = _rec("arxiv", "Chain paper", ["Chen"], 2020, ident="2002.00003")
    b = _rec("semanticscholar", "Chain paper v2", ["Chen"], 2020,
             ident="s2a", ids={"arxiv": "2002.00003", "pmid": "44000002"})
    c = _rec("europepmc", "Chain paper clinical", ["Chen"], 2020, ident="44000002")
    out = merge([a, b, c])
    assert len(out) == 1
    assert set(out[0].sources) == {"arxiv", "semanticscholar", "europepmc"}


# ---------------------------------------------------------------- 归一化工具

@pytest.mark.parametrize("raw,expected", [
    ("https://arxiv.org/abs/2301.00001v2", "2301.00001"),
    ("http://arxiv.org/pdf/2301.00001v1", "2301.00001"),
    ("arXiv:2301.00001", "2301.00001"),
    ("2301.00001v10", "2301.00001"),
    ("hep-th/9901001v2", "hep-th/9901001"),
    ("2301.00001.pdf", "2301.00001"),
    ("not-an-id", ""),
    ("", ""),
    (None, ""),
])
def test_normalize_arxiv_id(raw, expected):
    assert normalize_arxiv_id(raw) == expected


def test_cross_ids_native_fallbacks():
    assert cross_ids(_rec("arxiv", "T", ident="2301.00001v3")) == {"arxiv:2301.00001"}
    assert cross_ids(_rec("europepmc", "T", ident="33000001")) == {"pmid:33000001"}
    assert cross_ids(_rec("openalex", "T", ident="W42")) == {"openalex:W42"}
    assert cross_ids(_rec("crossref", "T", ident="10.1/x")) == set()


def test_review_tail_not_stripped_in_normalize():
    assert normalize_title("Deep learning: a review") == "deep learning a review"
    assert strip_review_tail("deep learning a review") == "deep learning"
    assert strip_review_tail("储粮害虫监测综述") == "储粮害虫监测"


# ---------------------------------------------------------------- 综述尾缀佐证

def test_review_variant_different_authors_not_merged():
    a = _rec("openalex", "Deep learning", ["张三"], 2020)
    b = _rec("crossref", "Deep learning: a review", ["李四"], 2020)
    assert len(merge([a, b])) == 2


def test_review_variant_same_author_merged():
    a = _rec("openalex", "Deep learning", ["张三"], 2020)
    b = _rec("crossref", "Deep learning: a review", ["张三"], 2021)
    out = merge([a, b])
    assert len(out) == 1


def test_review_variant_same_year_no_authors_merged():
    a = _rec("openalex", "储粮害虫监测", [], 2019)
    b = _rec("crossref", "储粮害虫监测综述", [], 2019)
    assert len(merge([a, b])) == 1


def test_review_variant_different_year_no_authors_not_merged():
    a = _rec("openalex", "储粮害虫监测", [], 2019)
    b = _rec("crossref", "储粮害虫监测综述", [], 2021)
    assert len(merge([a, b])) == 2


# ---------------------------------------------------------------- rapidfuzz parity

def test_rapidfuzz_matches_difflib_decisions():
    pairs = [
        ("soil moisture retrieval using gnss r", "soil moisture retrieval using gnss-r"),
        ("deep learning for grain mold", "deep learning for grain mould detection"),
        ("attention is all you need", "attention is all you need extended"),
        ("a review of stored grain pest monitoring", "stored grain pest monitoring a review"),
        ("completely unrelated title about cooking", "quantum entanglement in photon pairs"),
    ]
    for ta, tb in pairs:
        difflib_decision = SequenceMatcher(None, ta, tb).ratio() >= merger.FUZZY_THRESHOLD
        assert merger._titles_match(ta, tb) == difflib_decision, (ta, tb)


def test_rapidfuzz_optional_fallback(monkeypatch):
    monkeypatch.setattr(merger, "_rf_ratio", None)
    assert merger._titles_match(
        "soil moisture retrieval using gnss r",
        "soil moisture retrieval using gnss-r",
    )

def test_doi_family_variants():
    from app.normalize import doi_family
    assert doi_family("10.17632/bx27hg9vwd.1") == "10.17632/bx27hg9vwd"
    assert doi_family("https://doi.org/10.17632/bx27hg9vwd.2") == "10.17632/bx27hg9vwd"
    assert doi_family("10.1021/acssensors.6c01493.s001") == "10.1021/acssensors.6c01493"
    assert doi_family("10.1021/acssensors.6c01493") == "10.1021/acssensors.6c01493"
    assert doi_family("10.1234/other.1") == "10.1234/other.1"  # 非 Mendeley 不动
    assert doi_family(None) is None


def test_mendeley_version_dois_merge_with_title_evidence():
    a = _rec("datacite", "WheatVision: A Dataset of Wheat Seed Quality Assessment",
             authors=["Sayali Shinde"], year=2026, doi="10.17632/bx27hg9vwd.1", ident="d1")
    b = _rec("datacite", "WheatVision: A Dataset of Wheat Seed Quality Assessment",
             authors=["Sayali Shinde"], year=2026, doi="10.17632/bx27hg9vwd", ident="d2")
    out = merge([a, b])
    assert len(out) == 1


def test_acs_supporting_info_doi_merges():
    a = _rec("crossref", "Ultrasensitive Detection of Mold Biomarker 1-Octen-3-ol",
             year=2026, doi="10.1021/acssensors.6c01493.s001", ident="c1")
    b = _rec("openalex", "Ultrasensitive Detection of Mold Biomarker 1-Octen-3-ol",
             authors=["Dong Cheng"], year=2026, doi="10.1021/acssensors.6c01493", ident="o1")
    out = merge([a, b])
    assert len(out) == 1
    assert set(out[0].sources) == {"crossref", "openalex"}


def test_different_doi_families_still_separate():
    a = _rec("crossref", "Same Generic Title About Grain Mold",
             authors=["A Zhang"], year=2024, doi="10.1000/aaa", ident="x1")
    b = _rec("openalex", "Same Generic Title About Grain Mold",
             authors=["A Zhang"], year=2024, doi="10.1000/bbb", ident="x2")
    assert len(merge([a, b])) == 2


def test_version_suffix_different_titles_stay_separate():
    a = _rec("datacite", "Dataset Alpha Images", authors=["S Shinde"], year=2026,
             doi="10.17632/aaaa1111.1", ident="v1")
    b = _rec("datacite", "Completely Different Dataset Beta", authors=["S Shinde"], year=2026,
             doi="10.17632/aaaa1111", ident="v2")
    assert len(merge([a, b])) == 2
