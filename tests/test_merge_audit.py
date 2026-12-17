"""合并审计：members 成员列表、merge_rule、相似度、确定性排序。"""

from app.merger import merge, rank_results, rrf_score
from app.models import PaperRecord


def _rec(source, id_, title="Deep learning for materials discovery",
         doi=None, year=2024, authors=("Zhang, Wei",), rank=1, score=0.8):
    return PaperRecord(source=source, id=id_, title=title, doi=doi, year=year,
                       authors=list(authors), rank=rank, score=score)


def test_single_record_has_member_and_rule():
    out = merge([_rec("crossref", "10.1/x", doi="10.1/x")])
    assert len(out) == 1
    assert out[0].merge_rule == "single"
    assert len(out[0].members) == 1
    assert out[0].members[0]["source"] == "crossref"
    assert out[0].members[0]["rank"] == 1


def test_exact_doi_merge_keeps_both_members():
    out = merge([
        _rec("crossref", "10.1/x", doi="10.1/x", rank=2),
        _rec("openalex", "W1", doi="10.1/x", rank=5),
    ])
    assert len(out) == 1
    assert out[0].merge_rule == "exact_key"
    assert {m["source"] for m in out[0].members} == {"crossref", "openalex"}
    assert {m["rank"] for m in out[0].members} == {2, 5}


def test_same_source_multiple_ids_not_overwritten():
    # 同一来源（datacite）的两个版本记录：all_ids 只留一个代表，members 必须都保留
    out = merge([
        _rec("datacite", "10.5281/zenodo.100", doi="10.5281/zenodo.100", rank=1),
        _rec("datacite", "10.5281/zenodo.100", doi="10.5281/zenodo.100", rank=3),
    ])
    assert len(out) == 1
    assert len(out[0].members) == 2
    assert [m["rank"] for m in out[0].members] == [1, 3]


def test_fuzzy_merge_records_rule_and_similarity():
    out = merge([
        _rec("crossref", "A", title="Machine learning approaches to battery optimization",
             year=2023, authors=("Li, Na",)),
        _rec("openalex", "B", title="Machine learning approaches to battery optimisation",
             year=2023, authors=("Li, Na",)),
    ])
    assert len(out) == 1
    assert out[0].merge_rule == "title_fuzzy"
    assert out[0].merge_similarity is not None
    assert 0.9 <= out[0].merge_similarity <= 1.0
    assert len(out[0].members) == 2


def test_fuzzy_merge_keeps_members_of_premerged_item():
    # 单次 merge 内：crossref+openalex 共享 DOI 先成两成员组，
    # arxiv 无 DOI、标题带尾缀点，靠模糊层并入，三个成员都不能丢
    out = merge([
        _rec("crossref", "10.2/y", doi="10.2/y", title="Neural networks for catalysis design",
             authors=("Wang, Fang",), year=2022),
        _rec("openalex", "W1", doi="10.2/y", title="Neural networks for catalysis design",
             authors=("Wang, Fang",), year=2022),
        _rec("arxiv", "2201.00001", doi=None, title="Neural networks for catalysis design.",
             authors=("Wang, Fang",), year=2022),
    ])
    assert len(out) == 1
    assert len(out[0].members) == 3
    assert {m["source"] for m in out[0].members} == {"crossref", "openalex", "arxiv"}


def test_rank_deterministic_tiebreak_and_score_breakdown():
    recs = [
        _rec("openalex", "W2", title="Beta study of alloys", doi="10.9/b", score=0.5, rank=2),
        _rec("openalex", "W1", title="Alpha study of alloys", doi="10.9/a", score=0.5, rank=1),
    ]
    out1 = rank_results(merge(recs))
    out2 = rank_results(merge(list(reversed(recs))))
    assert [m.record.id for m in out1] == [m.record.id for m in out2]
    top = out1[0].record
    assert top.extra["_base_score"] == 0.5
    assert top.extra["_source_boost"] == 0.0
    assert top.extra["_final_score"] == 0.5
    assert top.extra["_best_source_rank"] is not None


def test_best_source_rank_uses_members():
    out = rank_results(merge([
        _rec("crossref", "10.1/x", doi="10.1/x", rank=7, score=0.4),
        _rec("openalex", "W1", doi="10.1/x", rank=2, score=0.9),
    ]))
    assert out[0].record.extra["_best_source_rank"] == 2
    assert out[0].record.extra["_source_boost"] == 0.08


def test_strict_keeps_different_doi_versions_separate():
    recs = [
        _rec("datacite", "10.5281/zenodo.100", doi="10.5281/zenodo.100",
             title="A reproducible dataset for catalysis", authors=("Li, Na",), year=2024),
        _rec("datacite", "10.5281/zenodo.200", doi="10.5281/zenodo.200",
             title="A reproducible dataset for catalysis", authors=("Li, Na",), year=2024),
    ]
    assert len(merge(recs, policy="strict")) == 2


def test_work_merges_same_title_author_year_across_doi():
    recs = [
        _rec("datacite", "10.5281/zenodo.100", doi="10.5281/zenodo.100",
             title="A reproducible dataset for catalysis", authors=("Li, Na",), year=2024),
        _rec("datacite", "10.5281/zenodo.200", doi="10.5281/zenodo.200",
             title="A reproducible dataset for catalysis", authors=("Li, Na",), year=2024),
    ]
    out = merge(recs, policy="work")
    assert len(out) == 1
    assert out[0].merge_rule == "work_key"
    assert {m["doi"] for m in out[0].members} == {"10.5281/zenodo.100", "10.5281/zenodo.200"}


def test_work_requires_author_and_year():
    # 缺作者或缺年份不聚类，避免误并（用合法 DOI 让 strict 先按 DOI 分开）
    recs = [
        _rec("crossref", "10.1234/a", doi="10.1234/a", title="Survey of methods", authors=(), year=2024),
        _rec("openalex", "W1", doi="10.1234/b", title="Survey of methods", authors=(), year=2024),
    ]
    assert len(merge(recs, policy="work")) == 2
    recs2 = [
        _rec("crossref", "10.1234/a", doi="10.1234/a", title="Survey of methods", authors=("Li, Na",), year=None),
        _rec("openalex", "W1", doi="10.1234/b", title="Survey of methods", authors=("Li, Na",), year=None),
    ]
    assert len(merge(recs2, policy="work")) == 2


def test_work_does_not_merge_different_authors():
    recs = [
        _rec("crossref", "10.1/a", doi="10.1/a", title="Editorial", authors=("Li, Na",), year=2024),
        _rec("openalex", "W1", doi="10.1/b", title="Editorial", authors=("Wang, Fang",), year=2024),
    ]
    assert len(merge(recs, policy="work")) == 2


def test_rrf_score_sums_reciprocal_ranks():
    members = [{"rank": 1}, {"rank": 4}, {"rank": None}]
    assert abs(rrf_score(members) - (1 / 61 + 1 / 64)) < 1e-9


def test_rank_rrf_orders_by_fusion_not_score():
    # A：单源相关度高但排名靠后；B：两源都排第 1，RRF 应胜出
    a = _rec("openalex", "W1", title="Alpha single source", doi="10.1234/a", score=0.95, rank=20)
    b1 = _rec("crossref", "10.1234/b", title="Beta multi source", doi="10.1234/b", score=0.4, rank=1)
    b2 = _rec("openalex", "W2", title="Beta multi source", doi="10.1234/b", score=0.4, rank=1)
    out = rank_results(merge([a, b1, b2]), method="rrf")
    assert out[0].record.title == "Beta multi source"
    assert out[0].record.extra["_rrf_score"] > out[1].record.extra["_rrf_score"]


def test_rank_exposes_rrf_and_breakdown():
    out = rank_results(merge([_rec("crossref", "10.1234/x", doi="10.1234/x", rank=3, score=0.5)]))
    ex = out[0].record.extra
    assert ex["_rrf_score"] == round(1 / 63, 6)
    assert ex["_base_score"] == 0.5
    assert ex["_best_source_rank"] == 3