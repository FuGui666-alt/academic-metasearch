"""Opt-in live HTTP acceptance of a running local source backend (no upstreams).

Run the local server first, then: python -B tests/live_bibliography_acceptance.py
Uses only the loopback bibliography API. No files, cookies or credentials read.
"""
import json

import httpx

CNKI = (
    "RT Journal Article\nA1 张三\nT1 知网标准题录\nJF 测试期刊\n"
    "YR 2020\nIS 12\nOP 1106-1111+1117\nvo 49\n"
    "LK https://example.org/cnki/record\n"
)


def main():
    with httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False, timeout=10) as client:
        response = client.post("/api/bibliography/import", json={"text": CNKI * 2})
        response.raise_for_status()
        data = response.json()
        assert (data["input_count"], data["total"], data["duplicates"]) == (2, 1, 1)
        record = data["results"][0]
        assert record["authors"] == ["张三"]
        assert record["extra"]["bibliography"]["volume"] == "49"
        assert record["extra"]["bibliography"]["pages"] == "1106-1111+1117"
        assert record["oa_status"] == "unknown" and record["fulltext_url"] is None
        print("HTTP CNKI RefWorks import PASS: 2 -> 1; volume49/pages preserved")
        for fmt in ("bibtex", "ris", "csl-json"):
            exported = client.post("/api/bibliography/export", json={"records": [record], "format": fmt})
            exported.raise_for_status()
            content = exported.json()["content"]
            if fmt == "csl-json":
                entry = json.loads(content)[0]
                assert entry["page"] == "1106-1111+1117" and entry["volume"] == "49"
            else:
                imported = client.post("/api/bibliography/import", json={"text": content, "format": fmt})
                imported.raise_for_status()
                entry = imported.json()["results"][0]
                assert entry["title"] == record["title"] and entry["authors"] == record["authors"]
                assert entry["extra"]["bibliography"]["pages"].replace("--", "-") == "1106-1111+1117"
            print(f"HTTP {fmt} export/readback PASS")
        bad = client.post("/api/bibliography/import", json={"text": "not bibliography"})
        assert bad.status_code == 422
        unsafe = client.post("/api/bibliography/import", json={"text": (
            "TY  - JOUR\nTI  - <img src=x onerror=alert(1)>\nUR  - javascript:alert(1)\nER  -\n"
        )})
        unsafe.raise_for_status()
        assert unsafe.json()["results"][0]["landing_url"] is None
        assert unsafe.json()["results"][0]["title"] == "<img src=x onerror=alert(1)>"
        for fmt in ("bibtex", "ris", "csl-json"):
            invalid_unicode = client.post("/api/bibliography/export", content=json.dumps({
                "records": [{"title": "Valid title", "doi": "10.1000/\ud800"}], "format": fmt,
            }), headers={"Content-Type": "application/json"})
            assert invalid_unicode.status_code == 422
            assert "Unicode" in invalid_unicode.json()["detail"]
        corporate = {"title": "Corporate authors", "authors": ["Research; Development Group", "Doe, Jane"]}
        corporate_export = client.post("/api/bibliography/export", json={"records": [corporate], "format": "ris"})
        corporate_export.raise_for_status()
        corporate_import = client.post("/api/bibliography/import", json={"text": corporate_export.json()["content"]})
        corporate_import.raise_for_status()
        assert corporate_import.json()["results"][0]["authors"] == corporate["authors"]
        print("HTTP Unicode422 / RIS corporate-author roundtrip PASS")
        sources = client.get("/api/sources")
        sources.raise_for_status()
        assert len(sources.json()["sources"]) == 14
        print("HTTP invalid422 / unsafeURL rejected / 14sources PASS")


if __name__ == "__main__":
    main()
