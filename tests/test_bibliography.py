"""Real, offline bibliography parsing/serialization and adversarial boundaries."""
import builtins
import copy
import json
import re
import socket
from unittest.mock import Mock

import pytest

from app.bibliography import (
    MAX_RECORDS,
    MAX_TEXT_BYTES,
    BibliographyError,
    export_bibliography,
    import_bibliography,
)
from app.models import PaperRecord

BIB = r'''@article{nested,
 title = {A {Nested {Unicode}} Study: G\"{o}del \& 中文 \{literal\}},
 author = {Doe, Jane and 王小明 and {World Health Organization and Partners}},
 year = {2024}, doi = {HTTPS://DOI.ORG/10.1000/ABC},
 journal = {Journal of Tests}, volume = {12}, number = {3}, pages = {e1--e9},
 publisher = {Science \& Co}, address = {北京}, abstract = {Real abstract},
 keywords = {one; 中文}, url = {https://EXAMPLE.org/paper},
}
@book{book, title={Second book}, author={李明 and Smith, John},
 year={2023}, publisher={Book Press}, address={London}, edition={2}}
'''
RIS = '''TY  - JOUR
ID  - first
TI  - First paper
AU  - 王小明
AU  - Doe, Jane
PY  - 2024/01/02
DO  - doi:10.1000/First
JO  - Journal
VL  - 10
IS  - 2
SP  - 11
EP  - 20
PB  - Press
CY  - 北京
KW  - 中文
KW  - methods
AB  - This abstract
UR  - https://example.org/first
ER  -

TY  - BOOK
TI  - 第二本书
AU  - 刘明
PY  - 2020
PB  - 大学出版社
ER  -
'''
ENDNOTE = '''%0 Journal Article
%A 王小明
%A Doe, Jane
%T First paper
%D 2024
%J Journal
%V 10
%N 2
%P 11-20
%I Press
%C 北京
%R 10.1000/First
%U https://example.org/first
%K 中文; methods
%X This abstract

%0 Book
%A 刘明
%T 第二本书
%D 2020
%I 大学出版社
'''
REFWORKS = '''RT Journal Article
A1 王小明; Doe, Jane
T1 First paper
YR 2024
JF Journal
VO 10
IS 2
SP 11
OP 20
PB Press
PP 北京
DO 10.1000/First
UL https://example.org/first
K1 中文; methods
AB This abstract
RT Book
A1 刘明
T1 第二本书
YR 2020
PB 大学出版社
'''


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """No local or remote sockets, urllib, or shared HTTP transport permitted."""
    def forbidden(*args, **kwargs):
        raise AssertionError("Bibliography must not perform network I/O")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    import urllib.request

    import httpx
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    monkeypatch.setattr(httpx.Client, "request", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "request", forbidden)


def test_bibtex_nested_braces_latex_unicode_and_corporate_authors():
    outcome = import_bibliography(BIB)
    assert set(outcome) == {"format", "input_count", "total", "duplicates", "warnings", "results"}
    assert (outcome["format"], outcome["input_count"], outcome["total"], outcome["duplicates"]) == ("bibtex", 2, 2, 0)
    first = outcome["results"][0]
    assert first["title"] == "A Nested Unicode Study: Gödel & 中文 {literal}"
    assert first["authors"] == ["Doe, Jane", "王小明", "World Health Organization and Partners"]
    assert first["doi"] == "10.1000/abc"
    assert first["landing_url"] == "https://example.org/paper"
    assert first["keywords"] == ["one", "中文"]
    metadata = first["extra"]["bibliography"]
    assert metadata["volume"] == "12"
    assert metadata["issue"] == "3"
    assert metadata["pages"] == "e1--e9"
    assert metadata["publisher"] == "Science & Co"
    assert metadata["address"] == "北京"
    assert metadata["entry_type"] == "article"
    assert metadata["author_literals"] == ["World Health Organization and Partners"]
    assert set(PaperRecord(source="x", title="x").to_dict()).issubset(first)
    assert first["sources"] and first["all_ids"]
    assert all(item["fulltext_url"] is None and item["oa_status"] == "unknown" for item in outcome["results"])


@pytest.mark.parametrize("fmt,text", [("ris", RIS), ("endnote", ENDNOTE), ("refworks", REFWORKS)])
def test_each_tagged_format_multiple_entries_and_all_primary_fields(fmt, text):
    outcome = import_bibliography(text)
    assert outcome["format"] == fmt
    assert outcome["input_count"] == outcome["total"] == 2
    first, second = outcome["results"]
    assert first["title"] == "First paper"
    assert first["authors"] == ["王小明", "Doe, Jane"]
    assert first["doi"] == "10.1000/first"
    assert first["year"] == 2024
    assert first["venue"] == "Journal"
    assert first["abstract"] == "This abstract"
    assert first["keywords"] == ["中文", "methods"]
    assert first["landing_url"] == "https://example.org/first"
    meta = first["extra"]["bibliography"]
    assert {key: meta[key] for key in ("volume", "issue", "pages", "publisher", "address", "entry_type")} == {
        "volume": "10", "issue": "2", "pages": "11-20", "publisher": "Press", "address": "北京", "entry_type": "article"}
    assert second["title"] == "第二本书" and second["authors"] == ["刘明"]
    assert import_bibliography(text, fmt)["results"] == outcome["results"]


@pytest.mark.parametrize("fmt,text", [("endnote", ENDNOTE.replace("\n\n", "\n")), ("refworks", REFWORKS.replace("RT Book", "\nRT Book"))])
def test_start_tags_and_blank_lines_split_cnki_records(fmt, text):
    assert import_bibliography(text, fmt)["total"] == 2


def test_ris_continuation_and_missing_terminators_are_recovered_with_warning():
    outcome = import_bibliography("TY  - JOUR\nTI  - One\nAB  - First\n  second part\nTY  - BOOK\nTI  - Two", "ris")
    assert outcome["input_count"] == 2
    assert outcome["results"][0]["abstract"] == "First second part"
    assert any("missing ER" in warning for warning in outcome["warnings"])


def test_doi_merge_fills_fields_keeps_order_and_every_identifier():
    text = '''@article{a,title={First},doi={10.1000/one},volume={1}}
@article{b,title={Else},author={Doe, Jane and 王明},year={2024},doi={https://doi.org/10.1000/ONE},number={2},pages={10--20},publisher={Press},url={https://example.org/a}}
@article{c,title={Last},year={2020}}'''
    outcome = import_bibliography(text)
    assert (outcome["input_count"], outcome["total"], outcome["duplicates"]) == (3, 2, 1)
    first = outcome["results"][0]
    assert [r["title"] for r in outcome["results"]] == ["First", "Last"]
    assert first["authors"] == ["Doe, Jane", "王明"] and first["year"] == 2024
    assert first["landing_url"] == "https://example.org/a"
    assert {"a", "b"} == set(first["all_ids"].values())
    assert first["extra"]["bibliography"]["volume"] == "1"
    assert first["extra"]["bibliography"]["issue"] == "2"
    assert first["extra"]["bibliography"]["pages"] == "10--20"


def _bib_record(key, *, title="Full title", authors="Doe, Jane and 王明", year="2024", doi=None, volume=None):
    fields = [f"title={{{title}}}", f"author={{{authors}}}", f"year={{{year}}}"]
    if doi:
        fields.append(f"doi={{{doi}}}")
    if volume:
        fields.append(f"volume={{{volume}}}")
    return "@article{" + key + "," + ",".join(fields) + "}\n"


@pytest.mark.parametrize("other", [
    {"title": "Full title review"}, {"title": "Full titles"},
    {"authors": "Doe, Jane and 张明"}, {"authors": "Doe, Jane"},
    {"authors": "王明 and Doe, Jane"}, {"year": "2023"},
    {"authors": ""}, {"year": ""},
])
def test_no_fuzzy_merge_or_first_author_shortcuts(other):
    outcome = import_bibliography(_bib_record("a") + _bib_record("b", **other))
    assert outcome["total"] == 2


def test_complete_identity_merges_case_width_whitespace_but_not_missing_identity():
    outcome = import_bibliography(_bib_record("a") + _bib_record("b", title="Ｆｕｌｌ   TITLE", authors="DOE, Jane and 王明"))
    assert outcome["total"] == 1 and outcome["duplicates"] == 1
    assert import_bibliography('@article{a,title={Only}}\n@article{b,title={Only}}')["total"] == 2


@pytest.mark.parametrize("order", [(0, 1, 2), (1, 0, 2), (1, 2, 0), (2, 0, 1)])
def test_conflicting_dois_are_never_bridged_by_doi_less_record(order):
    records = [_bib_record("a"), _bib_record("b", doi="10.1000/x"), _bib_record("c", doi="10.1000/y")]
    outcome = import_bibliography("".join(records[i] for i in order))
    assert outcome["total"] >= 2
    assert {r["doi"] for r in outcome["results"] if r["doi"]} == {"10.1000/x", "10.1000/y"}
    assert not any({"b", "c"}.issubset(set(r["all_ids"].values())) for r in outcome["results"])


def test_conflicting_metadata_preserved_not_overwritten():
    outcome = import_bibliography(_bib_record("a", doi="10.1000/x", volume="1") + _bib_record("b", doi="10.1000/x", volume="2"))
    meta = outcome["results"][0]["extra"]["bibliography"]
    assert meta["volume"] == "1" and meta["conflicts"]["volume"] == ["1", "2"]
    assert outcome["warnings"]


@pytest.mark.parametrize("fmt,text", [
    ("bibtex", '@article{bad,year={2020}}\n@article{good,title={Valid}}'),
    ("bibtex", '@article{broken,title={unclosed\n@article{good,title={Valid}}'),
    ("ris", 'TY  - JOUR\nAU  - No Title\nER  -\nTY  - JOUR\nTI  - Valid\nER  -'),
    ("endnote", '%0 Journal Article\n%A No Title\n\n%0 Book\n%T Valid'),
    ("refworks", 'RT Journal Article\nA1 No Title\nRT Book\nT1 Valid'),
])
def test_broken_records_skipped_with_accurate_input_count(fmt, text):
    outcome = import_bibliography(text, fmt)
    assert (outcome["input_count"], outcome["total"], outcome["duplicates"]) == (2, 1, 0)
    assert outcome["results"][0]["title"] == "Valid" and outcome["warnings"]


@pytest.mark.parametrize("text,fmt", [
    ("", "auto"), ("not a bibliography", "auto"), ("<xml/>", "xml"),
    ('@article{a,author={Nobody}}', "bibtex"),
    ("TY  - JOUR\nAU  - Nobody\nER  -", "ris"),
    ("%0 Journal Article\n%A Nobody", "endnote"),
    ("RT Journal Article\nA1 Nobody", "refworks"),
    (None, "ris"), ("text", None),
])
def test_empty_unsupported_and_all_invalid_inputs_raise(text, fmt):
    with pytest.raises(BibliographyError):
        import_bibliography(text, fmt)


def test_macros_preambles_and_code_never_execute(monkeypatch):
    evaluation = Mock(side_effect=AssertionError("eval forbidden"))
    monkeypatch.setattr(builtins, "eval", evaluation)
    text = '''@string{titlemacro="Expanded title"}
@preamble{"\\input{/etc/passwd}"}
@article{macro,title=titlemacro}
@article{literal,title={Literal \\input{/etc/passwd}}}'''
    outcome = import_bibliography(text)
    assert outcome["total"] == 1 and outcome["input_count"] == 2
    assert "Literal" in outcome["results"][0]["title"]
    assert any("macros" in w for w in outcome["warnings"])
    evaluation.assert_not_called()


@pytest.mark.parametrize("fmt,record", [
    ("bibtex", '@article{x,title={A}}\n'), ("ris", 'TY  - JOUR\nTI  - A\nER  -\n'),
    ("endnote", '%0 Journal Article\n%T A\n\n'), ("refworks", 'RT Journal Article\nT1 A\n\n'),
])
def test_record_limit_counts_duplicates_and_invalid_records(fmt, record):
    with pytest.raises(BibliographyError, match="Too many"):
        import_bibliography(record * (MAX_RECORDS + 1), fmt)


def test_text_limit_uses_utf8_bytes_and_rejects_before_parse():
    with pytest.raises(BibliographyError, match="MAX_TEXT_BYTES"):
        import_bibliography("中" * (MAX_TEXT_BYTES // 3 + 1), "ris")
    with pytest.raises(BibliographyError, match="Unicode"):
        import_bibliography("\ud800", "ris")


def test_excessive_nesting_is_skipped_without_recursion_crash():
    outcome = import_bibliography('@article{bad,title={' + '{' * 100 + 'X' + '}' * 100 + '}}\n@article{good,title={Valid}}')
    assert outcome["total"] == 1 and outcome["input_count"] == 2
    assert any("nesting" in w for w in outcome["warnings"])


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "file:///etc/passwd", "data:text/plain,hi",
    "//example.org/paper", "https://user:password@example.org/a",
    "https://user@example.org/a", "https://example.org/a\tbad", "https://example.org/a\x01bad",
    "https://example.org/a%0D%0AInjected", "https://example.org/a%00",
    "https://example.org\\@evil.org/a", "https://example.org:99999/a", "https:///missing",
    " https://example.org/a", "https://example.org/a ",
])
def test_malicious_urls_are_never_exported(url):
    raw = {"title": "Real", "landing_url": url}
    for fmt in ("bibtex", "ris", "csl-json"):
        outcome = export_bibliography([raw], fmt)
        assert url not in outcome["content"] and outcome["warnings"]
        if fmt == "csl-json":
            assert "URL" not in json.loads(outcome["content"])[0]


@pytest.mark.parametrize("url", ["https://example.org/a", "HTTP://EXAMPLE.org/path?q=1#part", "https://[::1]:8080/a"])
def test_safe_urls_retained_offline(url):
    text = 'TY  - JOUR\nTI  - A\nUR  - ' + url + '\nER  -'
    assert import_bibliography(text)["results"][0]["landing_url"] == url.replace("HTTP://EXAMPLE.org", "http://example.org")


def test_import_invalid_doi_year_url_warning_and_oa_is_always_unknown():
    outcome = import_bibliography('TY  - JOUR\nTI  - A\nDO  - https://other.example/10.1000/a\nPY  - untrue\nUR  - https://u:p@example.org/a\nER  -')
    record = outcome["results"][0]
    assert record["doi"] is None and record["year"] is None and record["landing_url"] is None
    assert record["oa_status"] == "unknown" and record["fulltext_url"] is None
    assert len(outcome["warnings"]) >= 3


def test_import_url_control_is_checked_before_sanitization():
    outcome = import_bibliography('@article{a,title={Safe},url={https://example.org/a\tbad}}')
    assert outcome["results"][0]["landing_url"] is None


@pytest.mark.parametrize("fmt,extension,media_type", [
    ("bibtex", ".bib", "application/x-bibtex"),
    ("ris", ".ris", "application/x-research-info-systems"),
    ("csl-json", ".json", "application/vnd.citationstyles.csl+json"),
])
def test_export_shape_media_types_and_input_immutability(fmt, extension, media_type):
    records = import_bibliography(BIB)["results"]
    original = copy.deepcopy(records)
    outcome = export_bibliography(records, fmt)
    assert set(outcome) == {"format", "content", "media_type", "extension", "warnings"}
    assert outcome["format"] == fmt and outcome["extension"] == extension and outcome["media_type"] == media_type
    assert records == original
    assert isinstance(outcome["warnings"], list)


def test_bibtex_export_real_readback_every_primary_field_and_literal_escapes():
    records = import_bibliography(BIB)["results"]
    outcome = export_bibliography(records)
    loaded = import_bibliography(outcome["content"], "bibtex")["results"]
    for original, readback in zip(records, loaded, strict=True):
        for field in ("title", "authors", "year", "doi", "venue", "abstract", "keywords", "landing_url"):
            assert readback[field] == original[field], field
        expected_meta = {k: v for k, v in original["extra"]["bibliography"].items() if k != "citation_key"}
        actual_meta = {k: v for k, v in readback["extra"]["bibliography"].items() if k != "citation_key"}
        assert actual_meta == expected_meta
    escaped = {"title": r"A {brace} and \slash with #$_%&~^", "authors": ["张三", "Doe, Jane"]}
    assert import_bibliography(export_bibliography([escaped])["content"])["results"][0]["title"] == escaped["title"]


def test_ris_export_real_readback_retains_primary_fields():
    records = import_bibliography(RIS)["results"]
    loaded = import_bibliography(export_bibliography(records, "ris")["content"], "ris")["results"]
    for first, second in zip(records, loaded, strict=True):
        for field in ("title", "authors", "year", "doi", "venue", "abstract", "keywords", "landing_url", "extra"):
            assert first[field] == second[field], field


def test_export_has_stable_unique_safe_keys_and_no_invented_volume_pages():
    records = [{"title": "中文 title", "authors": ["王明"]}] * 3
    first = export_bibliography(records)["content"]
    assert first == export_bibliography(records)["content"]
    keys = re.findall(r"@\w+\{([^,]+),", first)
    assert len(keys) == len(set(keys)) == 3
    assert all(re.fullmatch(r"[a-zA-Z0-9_]+", key) for key in keys)
    assert "volume =" not in first and "pages =" not in first and "year =" not in first
    assert "VL  -" not in export_bibliography(records, "ris")["content"]


def test_csl_authors_keep_chinese_and_corporate_literal_without_guessing():
    records = import_bibliography(BIB)["results"]
    item = json.loads(export_bibliography(records, "csl-json")["content"])[0]
    assert item["author"] == [{"family": "Doe", "given": "Jane"}, {"literal": "王小明"}, {"literal": "World Health Organization and Partners"}]
    assert item["issued"] == {"date-parts": [[2024]]}
    assert item["volume"] == "12" and item["issue"] == "3" and item["page"] == "e1--e9"
    assert item["publisher"] == "Science & Co" and item["publisher-place"] == "北京"
    assert item["type"] == "article-journal" and item["DOI"] == "10.1000/abc"
    item = json.loads(export_bibliography([{"title": "X", "authors": ["John Doe", "王, 小明"]}], "csl-json")["content"])[0]
    assert item["author"] == [{"literal": "John Doe"}, {"literal": "王, 小明"}]


def test_ris_field_injection_cannot_create_records_or_tags():
    raw = {"title": "Safe\nER  -\nTY  - JOUR\nTI  - Injected", "authors": ["Doe\r\nDO  - 10.1000/evil"],
           "abstract": "A\u2028UR  - javascript:evil", "extra": {"bibliography": {"publisher": "Press\x00\nAU  - Evil"}}}
    outcome = export_bibliography([raw], "ris")
    assert outcome["content"].count("\nTY  -") == 0
    assert outcome["content"].count("\nER  -") == 1
    assert outcome["content"].count("\nAU  -") == 1
    assert "\nDO  -" not in outcome["content"] and "\nUR  -" not in outcome["content"]
    assert outcome["warnings"]
    assert import_bibliography(outcome["content"])["total"] == 1


def test_bibtex_entry_type_and_title_cannot_inject_entries():
    raw = {"title": "} @article{evil,title={Injected}}", "extra": {"bibliography": {"entry_type": "article}\\n@article{evil"}}}
    outcome = export_bibliography([raw])
    assert outcome["content"].startswith("@misc{")
    assert import_bibliography(outcome["content"])["total"] == 1
    assert import_bibliography(outcome["content"])["results"][0]["title"] == raw["title"]


def test_nested_arbitrary_extra_and_unknown_fields_never_leak():
    sentinel = "DO_NOT_LEAK_SENTINEL"
    cycle = {}
    cycle["self"] = cycle
    raw = {"title": "Valid", "extra": {"tokens": sentinel, "cycle": cycle,
            "bibliography": {"volume": "1", "unsafe": {"nested": sentinel}}}, "fulltext_url": sentinel,
           "all_ids": {"secret": sentinel}, "sources": [sentinel]}
    for fmt in ("bibtex", "ris", "csl-json"):
        outcome = export_bibliography([raw], fmt)
        assert sentinel not in outcome["content"]
        assert outcome["warnings"]


@pytest.mark.parametrize("records,fmt", [([], "bibtex"), ([{"title": "A"}], "xml"),
    ([None], "bibtex"), ([{"title": []}], "ris"), ([{"title": "A", "authors": [{"name": "No"}]}], "csl-json"),
    ([{"title": "A", "extra": {"bibliography": {"volume": {"huge": "invalid"}}}}], "bibtex"),
    ([{"title": "A", "year": True, "authors": "Nobody"}], "ris"), ("not a list", "ris")])
def test_export_validation_invalid_and_unsupported_inputs(records, fmt):
    with pytest.raises(BibliographyError):
        export_bibliography(records, fmt)


def test_export_partial_invalid_records_warn_not_crash():
    outcome = export_bibliography([{"title": ""}, None, {"title": "Valid"}], "ris")
    assert import_bibliography(outcome["content"])["total"] == 1
    assert len(outcome["warnings"]) == 2


def test_export_limits_on_records_fields_and_total_output():
    with pytest.raises(BibliographyError, match="Too many"):
        export_bibliography([{"title": "A"}] * (MAX_RECORDS + 1))
    with pytest.raises(BibliographyError, match="limit"):
        export_bibliography([{"title": "x" * 65537}])
    with pytest.raises(BibliographyError, match="MAX_TEXT_BYTES"):
        export_bibliography([{"title": "A", "abstract": "x" * 65536}] * 20, "ris")
    with pytest.raises(BibliographyError, match="limit"):
        import_bibliography('@article{a,title={' + "x" * 65537 + '}}')


@pytest.mark.parametrize("fmt", ["bibtex", "ris", "csl-json"])
def test_export_surrogate_doi_is_explicit_validation_error(fmt):
    with pytest.raises(BibliographyError, match="Unicode"):
        export_bibliography([{"title": "Valid", "doi": "10.1000/\ud800"}], fmt)
    with pytest.raises(BibliographyError, match="Unicode"):
        export_bibliography([{"title": "Valid"}, {"title": "Invalid", "doi": "10.1000/\udfff"}], fmt)


def test_same_doi_conflicting_primary_fields_are_retained_and_warned():
    text = (
        "TY  - JOUR\nTI  - First\nAU  - Doe, A\nPY  - 2020\nJO  - J1\n"
        "AB  - Abstract one\nUR  - https://example.org/first\nDO  - 10.1000/x\nER  -\n"
        "TY  - JOUR\nTI  - Second\nAU  - Doe, A\nAU  - Smith, B\nPY  - 2021\nJO  - J2\n"
        "AB  - Abstract two\nUR  - https://example.org/second\nDO  - 10.1000/x\nER  -\n"
    )
    result = import_bibliography(text, "ris")
    assert result["total"] == result["duplicates"] == 1
    record = result["results"][0]
    assert record["title"] == "First" and record["authors"] == ["Doe, A"] and record["year"] == 2020
    conflicts = record["extra"]["bibliography"]["conflicts"]
    assert conflicts == {
        "title": ["First", "Second"], "authors": [["Doe, A"], ["Doe, A", "Smith, B"]],
        "year": [2020, 2021], "venue": ["J1", "J2"],
        "abstract": ["Abstract one", "Abstract two"],
        "landing_url": ["https://example.org/first", "https://example.org/second"],
    }
    assert all(any(f"conflicting {field} " in warning for warning in result["warnings"]) for field in conflicts)
    for fmt in ("bibtex", "ris", "csl-json"):
        assert any("primary values exported" in warning for warning in export_bibliography([record], fmt)["warnings"])


def test_ris_corporate_semicolon_author_roundtrips_without_splitting():
    record = {"title": "Corporate authors", "authors": ["Research; Development Group", "Doe, Jane"]}
    exported = export_bibliography([record], "ris")
    imported = import_bibliography(exported["content"], "ris")
    assert imported["results"][0]["authors"] == record["authors"]
    assert not exported["warnings"] and not imported["warnings"]


def test_all_formats_actual_calls_perform_no_file_reads(monkeypatch):
    # Dependencies are warmed by earlier tests; calls themselves need no file I/O.
    file_read = Mock(side_effect=AssertionError("file read forbidden"))
    monkeypatch.setattr(builtins, "open", file_read)
    for text in (BIB, RIS, ENDNOTE, REFWORKS):
        records = import_bibliography(text)["results"]
        for fmt in ("bibtex", "ris", "csl-json"):
            assert export_bibliography(records, fmt)["content"]
    file_read.assert_not_called()


def test_cnki_refworks_known_lowercase_volume_op_only_and_lk_fixture():
    # Explicit tag dialect observed in the CNKI/Zotero translator, kept offline.
    text = '''RT Journal Article
A1 王小明; 李明
T1 中文题录导出示例
YR 2024
JF 示例学报
vo 49
IS 8
OP 1106-1111+1117
DO 10.1000/cnki-fixture
LK https://kns.cnki.net/kcms2/article/abstract?v=fixture
K1 题录; 检索
AB 真实标签形态的离线回归夹具
'''
    outcome = import_bibliography(text, "refworks")
    assert outcome["total"] == outcome["input_count"] == 1
    record = outcome["results"][0]
    assert record["authors"] == ["王小明", "李明"]
    assert record["landing_url"] == "https://kns.cnki.net/kcms2/article/abstract?v=fixture"
    metadata = record["extra"]["bibliography"]
    assert metadata["volume"] == "49" and metadata["issue"] == "8"
    assert metadata["pages"] == "1106-1111+1117"
    assert not outcome["warnings"]
    for fmt in ("bibtex", "ris"):
        loaded = import_bibliography(export_bibliography([record], fmt)["content"], fmt)["results"][0]
        assert loaded["extra"]["bibliography"]["pages"] == "1106-1111+1117"
        assert loaded["extra"]["bibliography"]["volume"] == "49"
        assert loaded["landing_url"] == record["landing_url"]


@pytest.mark.parametrize("url", [
    "https://example.org/%E2%82%AC", "https://example.org/%E4%B8%AD%E6%96%87",
    "https://example.org/a%20b", "https://example.org/%F0%9F%93%96",
])
def test_percent_encoded_valid_unicode_paths_remain_valid(url):
    record = import_bibliography('TY  - JOUR\nTI  - Unicode URL\nUR  - ' + url + '\nER  -')["results"][0]
    assert record["landing_url"] == url
    for fmt in ("bibtex", "ris", "csl-json"):
        content = export_bibliography([record], fmt)["content"]
        if fmt == "bibtex":
            # BibTeX textual escaping is expected, but the actual URL must
            # survive a real parse rather than merely a raw substring check.
            assert url.replace("%", r"\%") in content
            assert import_bibliography(content, fmt)["results"][0]["landing_url"] == url
        elif fmt == "ris":
            assert url in content
            assert import_bibliography(content, fmt)["results"][0]["landing_url"] == url
        else:
            assert json.loads(content)[0]["URL"] == url


@pytest.mark.parametrize("url", [
    "https://example.org/%FF", "https://example.org/%80", "https://example.org/%E2%82",
    "https://example.org/%ZZ", "https://example.org/%E2%80%AE", "https://example.org/a\u202eb",
    "https://%75ser%40example.org/a",
])
def test_invalid_utf8_percent_or_hidden_control_urls_rejected(url):
    outcome = export_bibliography([{"title": "Safe", "landing_url": url}], "csl-json")
    assert "URL" not in json.loads(outcome["content"])[0]
    assert outcome["warnings"]


def test_book_number_is_collection_number_and_not_journal_issue():
    outcome = import_bibliography('@book{b,title={Collection book},year={2024},number={7},series={Collection},isbn={978-0-123456-78-9}}')
    metadata = outcome["results"][0]["extra"]["bibliography"]
    assert metadata["number"] == "7" and "issue" not in metadata
    for fmt in ("bibtex", "ris"):
        loaded = import_bibliography(export_bibliography(outcome["results"], fmt)["content"], fmt)["results"][0]
        assert loaded["extra"]["bibliography"]["number"] == "7"
        assert loaded["extra"]["bibliography"]["series"] == "Collection"
        assert loaded["extra"]["bibliography"]["isbn"] == "978-0-123456-78-9"


def test_unknown_extra_key_count_is_bounded_without_traversing_nested_values():
    with pytest.raises(BibliographyError, match="limit"):
        export_bibliography([{"title": "A", "extra": {str(i): "unused" for i in range(129)}}])


def test_parenthesized_bibtex_literal_entry():
    outcome = import_bibliography('@article(p,title="Quoted {Unicode} title",author="Doe, Jane",year=2024)')
    assert outcome["results"][0]["title"] == "Quoted Unicode title"
    assert outcome["results"][0]["year"] == 2024
