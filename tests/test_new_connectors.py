"""Offline request/mapping tests for four documented public APIs (TDD off).

Fixtures below are REDUCED actual responses, retaining their original envelope and
selected field values, not fictional API shapes. HAL/OSTI/INSPIRE were fetched
2026-11-19 using q=quantum and rows/size=1. NTRS comes from the official PDF's IV.d
20200000325 example; the live Swagger and documented search returned HTTP 403.

Evidence:
https://api.archives-ouvertes.fr/docs/search/?schema=fields
https://api.archives-ouvertes.fr/search/?q=quantum&wt=json&rows=1&fl=docid,halId_s,title_s,authFullName_s,producedDateY_i,doiId_s,journalTitle_s,abstract_s,keyword_s,uri_s,fileMain_s,docType_s
https://www.osti.gov/api/v1/docs
https://www.osti.gov/api/v1/records?q=quantum&rows=1&page=1
https://sti.nasa.gov/docs/20221122_OpenAPI_Documentation.pdf
https://sti.nasa.gov/docs/OpenAPI-Data-Dictionary-062021.pdf
https://github.com/inspirehep/rest-api-doc/blob/master/README.md
https://inspire-schemas.readthedocs.io/en/latest/schemas/hep.html
https://inspirehep.net/api/literature?q=quantum&size=1&page=1
"""
import asyncio
import json
from copy import deepcopy

import httpx
import pytest

from app.connectors.base import REGISTRY, BaseConnector
from app.connectors.hal import API as HAL_API
from app.connectors.hal import FIELDS as HAL_FIELDS
from app.connectors.hal import HalConnector
from app.connectors.inspire import API as INSPIRE_API
from app.connectors.inspire import FIELDS as INSPIRE_FIELDS
from app.connectors.inspire import InspireConnector
from app.connectors.ntrs import API as NTRS_API
from app.connectors.ntrs import NtrsConnector
from app.connectors.osti import API as OSTI_API
from app.connectors.osti import OstiConnector
from app.connectors.public_utils import abstract, count, doi, safe_url, year

HAL = {"response": {"numFound": 54059, "start": 0, "maxScore": 4.131871,
    "numFoundExact": True, "docs": [{
        "docid": "2267125", "halId_s": "hal-02161517",
        "title_s": ["Is instantaneous quantum Internet possible?"],
        "authFullName_s": ["Mario Mastriani"], "producedDateY_i": 2019,
        "keyword_s": ["Quantum Mechanics", "Quantum Key Distribution", "Quantum Internet"],
        "uri_s": "https://hal.science/hal-02161517v4", "docType_s": "UNDEFINED",
        "fileMain_s": "https://hal.science/hal-02161517/document",
    }]}}
OSTI = [{
    "osti_id": "17356986", "title": "String-breaking dynamics in a quantum simulator",
    "doi": "10.1038/s41567-026-03422-0", "journal_name": "Nature Physics",
    "publication_date": "2026-09-23T00:00:00Z", "product_type": "Journal Article",
    "article_type": "Accepted Manuscript", "subjects": [],
    "authors": [
        "De, Arinjoy [Duke University, Durham, NC (United States); NIST and University of Maryland, College Park, MD (United States)] (ORCID:0000000191848434)",
        "Lerose, Alessio [KU Leuven (Belgium); Oxford University (United Kingdom)] (ORCID:0000000315555327)",
    ],
    "links": [
        {"rel": "citation", "href": "https://www.osti.gov/biblio/17356986"},
        {"rel": "fulltext", "href": "https://www.osti.gov/servlets/purl/17356986"},
        {"rel": "citation_doe_pages", "href": "https://www.osti.gov/pages/biblio/17356986"},
    ],
}]
NTRS = {"stats": {"took": 679, "total": 41, "estimate": False, "maxScore": 0},
    "results": [{
        "id": 20200000325,
        "title": "A Demonstration that Correcting for Completeness and Reliability Is Critical for Robust Occurrence Rates",
        "stiType": "CONFERENCE_PAPER", "distribution": "PUBLIC",
        "copyright": {"licenseType": "NO", "determinationType": "PUBLIC_USE_PERMITTED",
                      "thirdPartyContentCondition": "NOT_SET"},
        "authorAffiliations": [
            {"sequence": 0, "meta": {"author": {"name": "Bryson, S."}}, "primary": True},
            {"sequence": 1, "meta": {"author": {"name": "Coughlin, J.", "orcidId": "0000-0003-1634-9672"}}, "primary": False},
        ],
        "publications": [{"submissionId": 20200000325,
                          "publicationDate": "2020-01-04T00:00:00.0000000+00:00"}],
        "otherReportNumbers": ["ARC-E-DAA-TN75923"], "subjectCategories": ["Astronomy"],
        "onlyAbstract": True, "disseminated": "DOCUMENT_AND_METADATA",
        "downloadsAvailable": True,
        "downloads": [{"draft": False, "mimetype": "application/pdf", "name": "20200000325.pdf", "type": "STI", "links": {
            "original": "/api/citations/20200000325/downloads/20200000325.pdf",
            "pdf": "/api/citations/20200000325/downloads/20200000325.pdf",
            "fulltext": "/api/citations/20200000325/downloads/20200000325.txt",
        }}],
    }]}
INSPIRE = {"hits": {"total": 455831, "hits": [{"id": "2038955", "metadata": {
    "control_number": 2038955,
    "titles": [{"source": "APS", "title": "Relation between quantum coherence and quantum entanglement in quantum measurements"}],
    "authors": [{"full_name": "Kim, Ho-Joon"}, {"full_name": "Lee, Soojoon"}],
    "dois": [{"material": "publication", "source": "APS", "value": "10.1103/PhysRevA.106.022401"}],
    "publication_info": [{"journal_volume": "106", "artid": "022401", "material": "publication",
                          "year": 2022, "journal_title": "Phys.Rev.A"}],
    "keywords": [{"schema": "INSPIRE", "value": "entanglement: quantum"},
                 {"schema": "INSPIRE", "value": "coherence"}],
    "citation_count": 21, "document_type": ["article"],
    "earliest_date": "2022-02-25", "preprint_date": "2022-02-25",
    "arxiv_eprints": [{"categories": ["quant-ph"], "value": "2202.12656"}],
}}]}, "links": {"self": "https://inspirehep.net/api/literature/?q=quantum&size=1&page=1"}}

def test_inspire_observed_publication_fields_export_without_invented_pages():
    from app.bibliography import export_bibliography, import_bibliography

    record = fetch(InspireConnector, INSPIRE)[0][0]
    meta = record.extra["bibliography"]
    assert meta == {"volume": "106", "entry_type": "article", "note": "Article number: 022401"}
    assert record.extra["publication_info"][0]["artid"] == "022401"
    assert "pages" not in meta
    for fmt in ("bibtex", "ris", "csl-json"):
        exported = export_bibliography([record.to_dict()], fmt)
        if fmt == "csl-json":
            citation = json.loads(exported["content"])[0]
            assert citation["volume"] == "106" and citation["note"] == "Article number: 022401"
            assert "page" not in citation
        else:
            citation = import_bibliography(exported["content"], fmt)["results"][0]
            assert citation["extra"]["bibliography"]["volume"] == "106"
            assert citation["extra"]["bibliography"]["note"] == "Article number: 022401"
            assert "pages" not in citation["extra"]["bibliography"]


def test_inspire_primary_publication_metadata_is_not_mixed_with_another_edition():
    payload = deepcopy(INSPIRE)
    pubs = payload["hits"]["hits"][0]["metadata"]["publication_info"]
    pubs[0].update({"journal_issue": "2", "page_start": "12", "page_end": "19"})
    pubs.append({"journal_title": "Other journal", "journal_volume": "999", "journal_issue": "9", "year": 2024})
    record = fetch(InspireConnector, payload)[0][0]
    meta = record.extra["bibliography"]
    assert (record.venue, record.year) == ("Phys.Rev.A", 2022)
    assert (meta["volume"], meta["issue"], meta["pages"]) == ("106", "2", "12-19")
    assert "primary citation exported" in meta["note"]
    assert record.extra["publication_info"][1]["journal_volume"] == "999"


SOURCES = [HalConnector, OstiConnector, NtrsConnector, InspireConnector]
FIXTURES = {"hal": HAL, "osti": OSTI, "ntrs": NTRS, "inspire": INSPIRE}
APIS = {"hal": HAL_API, "osti": OSTI_API, "ntrs": NTRS_API, "inspire": INSPIRE_API}


def items(payload, source):
    return (payload["response"]["docs"] if source == "hal" else
            payload if source == "osti" else
            payload["results"] if source == "ntrs" else payload["hits"]["hits"])


def fetch(cls, payload, *, query="quantum", limit=20, status=200):
    requests = []
    async def run():
        def respond(request):
            requests.append(request)
            return httpx.Response(status, json=payload)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            connector = cls(client)
            assert connector.client is client
            records = await connector.search(query, limit)
            assert not client.is_closed
            return records
    return asyncio.run(run()), requests


@pytest.mark.parametrize("cls", SOURCES)
def test_registration_shared_client_and_actual_fixture(cls):
    assert issubclass(cls, BaseConnector)
    assert REGISTRY[cls.name] is cls
    records, requests = fetch(cls, FIXTURES[cls.name])
    assert len(records) == len(requests) == 1
    rec = records[0]
    assert rec.source == cls.name and rec.type == "paper"
    assert isinstance(rec.id, str) and rec.id
    assert rec.rank == 1 and rec.score == 1
    assert isinstance(rec.authors, list) and all(isinstance(v, str) for v in rec.authors)
    assert isinstance(rec.year, int)
    assert isinstance(rec.keywords, list) and all(isinstance(v, str) for v in rec.keywords)
    assert rec.oa_status == "unknown" and rec.fulltext_url is None
    assert rec.extra["document_type"]
    request = requests[0]
    assert str(request.url).split("?")[0] == APIS[cls.name]
    assert request.headers["accept"] == "application/json"
    assert all(0 < v <= 30 for v in request.extensions["timeout"].values())
    if cls is NtrsConnector:
        assert request.method == "POST"
        assert json.loads(request.content) == {"q": "quantum", "page": {"size": 20, "from": 0}}
        assert not request.url.query
    else:
        assert request.method == "GET"
        params = dict(request.url.params)
        assert params == (
            {"q": '"quantum"', "wt": "json", "fl": HAL_FIELDS, "rows": "20"} if cls is HalConnector else
            {"q": "quantum", "rows": "20", "page": "1"} if cls is OstiConnector else
            {"q": "quantum", "size": "20", "page": "1", "fields": INSPIRE_FIELDS}
        )


def test_actual_fixture_mapping_details():
    hal = fetch(HalConnector, HAL)[0][0]
    assert hal.id == "hal-02161517" and hal.year == 2019
    assert hal.title == "Is instantaneous quantum Internet possible?"
    assert hal.authors == ["Mario Mastriani"]
    osti = fetch(OstiConnector, OSTI)[0][0]
    assert osti.doi == "10.1038/s41567-026-03422-0"
    assert osti.venue == "Nature Physics" and osti.year == 2026
    nasa = fetch(NtrsConnector, NTRS)[0][0]
    assert nasa.id == "20200000325" and nasa.year == 2020
    assert nasa.authors == ["Bryson, S.", "Coughlin, J."]
    assert nasa.keywords == ["Astronomy"] and nasa.doi is None
    inspire = fetch(InspireConnector, INSPIRE)[0][0]
    assert inspire.doi == "10.1103/physreva.106.022401"
    assert inspire.venue == "Phys.Rev.A" and inspire.year == 2022
    assert inspire.authors == ["Kim, Ho-Joon", "Lee, Soojoon"]
    assert inspire.citation_count == 21
    assert inspire.extra["arxiv_eprints"] == ["2202.12656"]


@pytest.mark.parametrize("cls", SOURCES)
@pytest.mark.parametrize("limit", [1, 2, 200])
def test_limits_unicode_and_server_overresponse(cls, limit):
    payload = deepcopy(FIXTURES[cls.name])
    records = items(payload, cls.name)
    records.extend([deepcopy(records[0]) for _ in range(104)])
    output, requests = fetch(cls, payload, query="量子 é ν", limit=limit)
    size = min(limit, 100)
    assert len(output) == size
    assert [r.rank for r in output] == list(range(1, size + 1))
    request = requests[0]
    if cls is NtrsConnector:
        assert json.loads(request.content)["q"] == "量子 é ν"
        assert json.loads(request.content)["page"] == {"size": size, "from": 0}
    else:
        assert request.url.params["q"] == ('"量子" "é" "ν"' if cls is HalConnector else "量子 é ν")
        assert request.url.params["rows" if cls in [HalConnector, OstiConnector] else "size"] == str(size)


@pytest.mark.parametrize("cls", SOURCES)
@pytest.mark.parametrize("limit,query", [(0, "q"), (-1, "q"), (20, "  \t\n")])
def test_empty_or_nonpositive_search_never_requests(cls, limit, query):
    output, requests = fetch(cls, FIXTURES[cls.name], query=query, limit=limit)
    assert output == requests == []


@pytest.mark.parametrize("cls", SOURCES)
@pytest.mark.parametrize("limit,query", [(True, "q"), (1.5, "q"), ("3", "q"), (3, None)])
def test_invalid_arguments_fail_before_request(cls, limit, query):
    with pytest.raises(ValueError):
        fetch(cls, FIXTURES[cls.name], query=query, limit=limit)


def test_hal_user_input_is_literal_not_solr_syntax():
    _, requests = fetch(HalConnector, HAL, query='量子 OR *:* title:x (a+b)')
    assert requests[0].url.params["q"] == '"量子" "OR" "\\*\\:\\*" "title\\:x" "\\(a\\+b\\)"'
    _, requests = fetch(HalConnector, HAL, query='AND NOT && || ? / " \\')
    assert requests[0].url.params["q"] == '"AND" "NOT" "\\&\\&" "\\|\\|" "\\?" "\\/" "\\\"" "\\\\"'


@pytest.mark.parametrize("cls", SOURCES)
def test_bad_individual_records_are_isolated_and_ranks_preserved(cls):
    payload = deepcopy(FIXTURES[cls.name])
    records = items(payload, cls.name)
    valid = records[0]
    invalid = {"title": {"not": "text"}, "title_s": [1, None], "metadata": {"titles": [{"title": 4}]}}
    records[:] = [None, 12, invalid, valid]
    output, _ = fetch(cls, payload, limit=1)
    assert len(output) == 1 and output[0].rank == 4
    assert output[0].score == cls(None).normalize_score(4)


@pytest.mark.parametrize("cls", SOURCES)
@pytest.mark.parametrize("payload", [None, {}, [], {"error": "upstream failed"}, {"results": {}}, {"hits": {"hits": {}}}])
def test_bad_envelopes_do_not_claim_successful_zero(cls, payload):
    # [] is the documented successful empty array for OSTI only.
    if cls is OstiConnector and payload == []:
        assert fetch(cls, payload)[0] == []
    else:
        with pytest.raises(ValueError):
            fetch(cls, payload)


@pytest.mark.parametrize("cls", [HalConnector, NtrsConnector, InspireConnector])
def test_envelope_missing_or_invalid_total_fails(cls):
    payload = deepcopy(FIXTURES[cls.name])
    parent, key = ((payload["response"], "numFound") if cls is HalConnector else
                   (payload["stats"], "total") if cls is NtrsConnector else (payload["hits"], "total"))
    for value in [None, -1, True, "not-a-number", {}, []]:
        parent[key] = value
        with pytest.raises(ValueError):
            fetch(cls, payload)
    del parent[key]
    with pytest.raises(ValueError):
        fetch(cls, payload)


def test_hal_solr_error_envelope_fails_even_with_docs():
    payload = deepcopy(HAL)
    payload["responseHeader"] = {"status": 400}
    with pytest.raises(ValueError, match="Solr"):
        fetch(HalConnector, payload)


@pytest.mark.parametrize("cls", SOURCES)
def test_documented_empty_envelope_is_success(cls):
    payload = deepcopy(FIXTURES[cls.name])
    items(payload, cls.name).clear()
    assert fetch(cls, payload)[0] == []


@pytest.mark.parametrize("cls", SOURCES)
@pytest.mark.parametrize("status", [400, 403, 429, 500])
def test_http_errors_propagate_without_retry(cls, status):
    seen = []
    async def run():
        def respond(request):
            seen.append(request)
            return httpx.Response(status, json=FIXTURES[cls.name])
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            await cls(client).search("q", 1)
    with pytest.raises(httpx.HTTPStatusError) as error:
        asyncio.run(run())
    assert error.value.response.status_code == status and len(seen) == 1


@pytest.mark.parametrize("cls", SOURCES)
@pytest.mark.parametrize("exception", [httpx.ReadTimeout, httpx.ConnectTimeout])
def test_timeouts_propagate_without_retry(cls, exception):
    seen = []
    async def run():
        def respond(request):
            seen.append(request)
            raise exception("sample timed out", request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            await cls(client).search("q", 1)
    with pytest.raises(exception):
        asyncio.run(run())
    assert len(seen) == 1


@pytest.mark.parametrize("cls", SOURCES)
def test_malformed_json_is_not_empty_success(cls):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text="not json")), trust_env=False) as client:
            await cls(client).search("q", 1)
    with pytest.raises(ValueError):
        asyncio.run(run())


@pytest.mark.parametrize("cls", SOURCES)
def test_cancel_propagates_and_shared_client_remains_owned_by_caller(cls):
    async def run():
        entered = asyncio.Event()
        async def respond(request):
            entered.set()
            await asyncio.Event().wait()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
            task = asyncio.create_task(cls(client).search("q", 1))
            await entered.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not client.is_closed
    asyncio.run(run())


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "data:text/plain,hello", "ftp://example.org/a", "//example.org/a",
    "https://user:pass@example.org/a", "https://user@example.org/a", "https://example.org/a\n",
    "https://example.org/%0afoo", "https://example.org/%00foo", "https://example.org/\\evil",
    "https://example.org:bad/a", "https:///missing", "https://[invalid/a", " https://example.org/a",
    "https://example.org/a\x7f", "https://example.org/%85", 42, {"url": "https://example.org"},
])
def test_url_parser_rejects_unsafe_metadata(url):
    assert safe_url(url) is None


def test_safe_url_and_text_parsers_normalize_without_network():
    assert safe_url("https://example.org/é?q=quantum") == "https://example.org/é?q=quantum"
    assert safe_url("https://example.org/%E2%82%AC") == "https://example.org/%E2%82%AC"
    assert safe_url("https://example.org/%C2%85") is None
    assert safe_url("/api/citations/1/downloads/a.pdf", base="https://ntrs.nasa.gov/") == "https://ntrs.nasa.gov/api/citations/1/downloads/a.pdf"
    assert abstract([None, '<jats:p>量子 <italic>ν</italic> &amp; é</jats:p>']) == "量子 ν & é"
    assert abstract('&lt;p&gt;A&lt;/p&gt; <script>bad()</script> B') == "A B"
    assert abstract({"unexpected": "value"}) is None
    assert doi([None, {}, "doi:10.5555/ABC"]) == "10.5555/abc"
    assert doi("10.5555/ab\x00") is None
    assert year(True) is None and year(2024.5) is None and year("n/a") is None
    assert year("2024-01-01T00:00:00Z") == 2024 and year("2024") == 2024
    assert count(True) is None and count(1.5) is None and count(-1) is None
    assert count("12") == 12 and count("9" * 5000) is None


@pytest.mark.parametrize("cls", SOURCES)
def test_malformed_abstract_markup_cannot_abort_a_source(cls):
    payload = deepcopy(FIXTURES[cls.name])
    item = items(payload, cls.name)[0]
    bad = "<![not-a-real-section]>some text"
    if cls is HalConnector:
        item["abstract_s"] = [bad]
    elif cls is OstiConnector:
        item["description"] = bad
    elif cls is NtrsConnector:
        item["abstract"] = bad
    else:
        item["metadata"]["abstracts"] = [{"value": bad}]
    records, _ = fetch(cls, payload)
    assert len(records) == 1 and records[0].abstract is None


def test_hal_variants_open_flag_and_file_url_permissions():
    payload = deepcopy(HAL)
    item = items(payload, "hal")[0]
    item.update(title_s=[None, 12, "多语言 é ν"], authFullName_s=[None, {}, "作者"],
                keyword_s=[3, "keyword"], producedDateY_i="2024", doiId_s="https://doi.org/10.5555/ABC",
                journalTitle_s="Venue", abstract_s=["<p>摘要 &amp; text</p>"])
    record = fetch(HalConnector, payload)[0][0]
    assert record.title == "多语言 é ν" and record.authors == ["作者"]
    assert record.doi == "10.5555/abc" and record.year == 2024 and record.venue == "Venue"
    assert record.abstract == "摘要 & text" and record.keywords == ["keyword"]
    for flag in [None, False, "true", 1]:
        item["openAccess_bool"] = flag
        record = fetch(HalConnector, payload)[0][0]
        assert record.oa_status == "unknown" and record.fulltext_url is None
    item["openAccess_bool"] = True
    assert fetch(HalConnector, payload)[0][0].fulltext_url == item["fileMain_s"]
    for url in ["https://hal.science.evil.example/a", "https://evil.example/a.pdf", "https://x:y@hal.science/a"]:
        item["fileMain_s"] = url
        item["uri_s"] = "javascript:alert(1)"
        record = fetch(HalConnector, payload)[0][0]
        assert record.fulltext_url is record.landing_url is None


def test_osti_optional_bad_fields_and_fulltext_relation_never_grants_oa():
    payload = deepcopy(OSTI)
    item = payload[0]
    item.update(authors=[12, None, "作者 é"], subjects=[{}, "ν"], doi={"bad": True},
                publication_date=True, description="<p>Abstract <b>text</b></p>")
    item["links"].insert(0, {"rel": "citation", "href": "https://user:pass@example.org/a"})
    record = fetch(OstiConnector, payload)[0][0]
    assert record.authors == ["作者 é"] and record.keywords == ["ν"]
    assert record.doi is record.year is None
    assert record.abstract == "Abstract text"
    assert record.landing_url == "https://www.osti.gov/biblio/17356986"
    assert record.oa_status == "unknown" and record.fulltext_url is None
    item["links"] = [{"rel": "fulltext", "href": "https://www.osti.gov/servlets/purl/17356986"}]
    assert fetch(OstiConnector, payload)[0][0].fulltext_url is None


def test_ntrs_publications_and_nested_optional_variants():
    payload = deepcopy(NTRS)
    item = payload["results"][0]
    item.update(authorAffiliations=[None, {"meta": []}, {"meta": {"author": {"name": "作者"}}}],
                publications=[None, {"doi": {}, "publicationDate": True},
                              {"doi": "10.5555/ABC", "publicationDate": "2024-06-05", "publicationName": "Venue"}],
                keywords=[None, "ν"], abstract="<p>é &amp; 中文</p>", copyright={"determinationType": [], "licenseType": {}})
    record = fetch(NtrsConnector, payload)[0][0]
    assert record.doi == "10.5555/abc" and record.year == 2024 and record.venue == "Venue"
    assert record.authors == ["作者"] and record.keywords == ["ν", "Astronomy"]
    assert record.abstract == "é & 中文" and record.fulltext_url is None


def test_ntrs_fulltext_requires_release_permission_and_document_identity():
    payload = deepcopy(NTRS)
    item = payload["results"][0]
    item["onlyAbstract"] = False
    record = fetch(NtrsConnector, payload)[0][0]
    assert record.oa_status == "open"
    assert record.fulltext_url == "https://ntrs.nasa.gov/api/citations/20200000325/downloads/20200000325.pdf"
    for key, value in [("distribution", "PRIVATE"), ("disseminated", "METADATA_ONLY"),
                       ("downloadsAvailable", "true"), ("onlyAbstract", True),
                       ("copyright", {"determinationType": "NO_PERMISSION", "licenseType": "CCBY"}),
                       ("copyright", {})]:
        changed = deepcopy(payload)
        changed["results"][0][key] = value
        record = fetch(NtrsConnector, changed)[0][0]
        assert record.oa_status == "unknown" and record.fulltext_url is None
    for url in ["//evil.example/a.pdf", "https://evil.example/a.pdf", "/api/citations/OTHER/downloads/a.pdf",
                "https://ntrs.nasa.gov.evil.example/a.pdf", "/api/citations/20200000325/downloads/a%0a.pdf"]:
        item["downloads"][0]["links"]["pdf"] = url
        assert fetch(NtrsConnector, payload)[0][0].fulltext_url is None


def test_inspire_metadata_variants_dates_doi_and_citations():
    payload = deepcopy(INSPIRE)
    meta = payload["hits"]["hits"][0]["metadata"]
    meta.update(titles=[None, {"title": 1}, {"title": "中文 é ν"}],
                authors=[None, {"full_name": {"bad": 1}}, {"full_name": "作者"}],
                dois=[{}, {"value": {"bad": 1}}, {"value": "https://doi.org/10.5555/TEST"}],
                abstracts=[None, {"value": "<p>A <b>ν</b></p>"}],
                keywords=[None, {"value": 12}, {"value": "关键字"}],
                publication_info=[None, {"year": "bad"}], earliest_date="2020-02-03")
    record = fetch(InspireConnector, payload)[0][0]
    assert record.title == "中文 é ν" and record.authors == ["作者"]
    assert record.year == 2020 and record.doi == "10.5555/test"
    assert record.abstract == "A ν" and record.keywords == ["关键字"]
    for value in [True, -1, 1.5, {}, [], "9" * 5000]:
        meta["citation_count"] = value
        assert fetch(InspireConnector, payload)[0][0].citation_count is None


def test_inspire_document_fulltext_and_explicit_public_permission():
    payload = deepcopy(INSPIRE)
    meta = payload["hits"]["hits"][0]["metadata"]
    meta["documents"] = [{"url": "https://inspirehep.net/files/a", "key": "a"}]
    assert fetch(InspireConnector, payload)[0][0].fulltext_url is None
    meta["documents"][0].update(fulltext=True, hidden=False)
    record = fetch(InspireConnector, payload)[0][0]
    assert record.oa_status == "open" and record.fulltext_url == "https://inspirehep.net/files/a"
    for field, value in [("hidden", True), ("hidden", None), ("hidden", "false"), ("fulltext", False),
                         ("fulltext", "true"), ("url", "https://evil.example/a.pdf"),
                         ("url", "https://inspirehep.net.evil.example/files/a"),
                         ("url", "https://u:p@inspirehep.net/files/a")]:
        changed = deepcopy(payload)
        changed["hits"]["hits"][0]["metadata"]["documents"][0][field] = value
        record = fetch(InspireConnector, changed)[0][0]
        assert record.oa_status == "unknown" and record.fulltext_url is None
    meta["documents"][0]["url"] = "/api/files/bucket/key"
    assert fetch(InspireConnector, payload)[0][0].fulltext_url == "https://inspirehep.net/api/files/bucket/key"
