"""校园网知网模块的离线测试。

全部用例都不联网：解析与校验走本地夹具，网络相关分支只测「不发请求就返回」
的前置校验路径。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.campus import cnki

FIXTURES = Path(__file__).parent / "fixtures"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class TestParseSearchHtml:
    def test_parses_rows_into_records(self):
        records = cnki.parse_search_html(_read("cnki_search.html"))

        # 第 4 行标题为空，必须被丢弃
        assert len(records) == 3

        first = records[0]
        assert first.title == "储粮霉变无损检测技术研究进展"
        assert first.authors == ["张三", "李四"]
        assert first.venue == "中国粮油学报"
        assert first.year == 2024
        assert first.source == "cnki"
        assert first.extra["filename"] == "ZGTB202401001"
        assert first.extra["dbcode"] == "CJFD"
        assert first.extra["index"] == 1
        assert first.landing_url.startswith("https://kns.cnki.net/")

    def test_splits_plain_text_authors(self):
        records = cnki.parse_search_html(_read("cnki_search.html"))
        assert records[1].authors == ["王五", "赵六"]
        assert records[1].year == 2017
        assert records[1].extra["dbcode"] == "CMFD"

    def test_keeps_absolute_href(self):
        records = cnki.parse_search_html(_read("cnki_search.html"))
        assert records[2].landing_url.startswith("https://kns.cnki.net/kcms2/")

    def test_index_is_sequential(self):
        records = cnki.parse_search_html(_read("cnki_search.html"))
        assert [r.extra["index"] for r in records] == [1, 2, 3]
        assert [r.rank for r in records] == [1, 2, 3]

    def test_empty_html_returns_no_records(self):
        assert cnki.parse_search_html("") == []
        assert cnki.parse_search_html("<html><body></body></html>") == []


class TestFindDownloadUrl:
    def test_prefers_pdf_over_caj(self):
        url = cnki.find_download_url(_read("cnki_detail.html"))
        assert url is not None
        assert "type=pdf" in url

    def test_ignores_javascript_links(self):
        html = '<div class="operate-btn"><a href="javascript:void(0)">PDF下载</a></div>'
        assert cnki.find_download_url(html) is None

    def test_returns_none_when_absent(self):
        assert cnki.find_download_url("<html><body>无下载入口</body></html>") is None


class TestDetectBlock:
    @pytest.mark.parametrize(
        "html,url",
        [
            ("<html>请登录后继续</html>", "https://kns.cnki.net/kns8s/brief/grid"),
            ("<html>验证码</html>", "https://kns.cnki.net/kns8s/brief/grid"),
            ("<html>normal</html>", "https://fsso.cnki.net/authorize"),
            ("<html>normal</html>", "https://kns.cnki.net/login.aspx"),
        ],
    )
    def test_detects_interception(self, html, url):
        assert cnki.detect_block(html, url) is not None

    def test_passes_normal_result_page(self):
        assert cnki.detect_block(_read("cnki_search.html"), cnki.CNKI_SEARCH_API) is None


class TestValidateFulltext:
    def test_accepts_pdf(self):
        assert cnki.validate_fulltext(b"%PDF-1.7" + b"0" * 20_000) == "PDF"

    def test_accepts_caj(self):
        assert cnki.validate_fulltext(b"CAJ-" + b"0" * 20_000) == "CAJ"

    def test_rejects_html_login_page(self):
        assert cnki.validate_fulltext(b"<html>login</html>" + b"0" * 20_000) is None

    def test_rejects_too_small_file(self):
        assert cnki.validate_fulltext(b"%PDF-1.7") is None

    def test_rejects_empty(self):
        assert cnki.validate_fulltext(b"") is None


class TestSafeOutputPath:
    def test_sanitizes_filename(self, tmp_path):
        out = cnki.safe_output_path(tmp_path, "ZGTB/2024..01", ".pdf")
        assert out is not None
        assert out.parent == tmp_path.resolve()
        assert out.name == "cnki_ZGTB_2024..01.pdf"

    def test_blocks_traversal(self, tmp_path):
        out = cnki.safe_output_path(tmp_path, "..\\..\\evil", ".pdf")
        assert out is not None
        assert tmp_path.resolve() in out.parents

    def test_falls_back_for_empty_name(self, tmp_path):
        out = cnki.safe_output_path(tmp_path, "", ".pdf")
        assert out is not None and out.name == "cnki_paper.pdf"


class TestClampLimit:
    @pytest.mark.parametrize("given,expected", [(1, 1), (20, 20), (500, 20), (0, 1), (-5, 1)])
    def test_clamps(self, given, expected):
        assert cnki._clamp_limit(given) == expected

    def test_invalid_value_falls_back(self):
        assert cnki._clamp_limit("abc") == cnki.MAX_PAGE_SIZE
        assert cnki._clamp_limit(None) == cnki.MAX_PAGE_SIZE


class TestIsCnkiUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "https://kns.cnki.net/kcms2/article/abstract?v=abc",
            "https://bar.cnki.net/bar/download/order?id=abc&type=pdf",
            "https://cnki.net/",
        ],
    )
    def test_accepts_cnki_hosts(self, url):
        assert cnki._is_cnki_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "http://kns.cnki.net/abc",          # 非 https
            "https://evil.com/abc",
            "https://cnki.net.evil.com/abc",    # 后缀伪装
            "https://127.0.0.1:8080/abc",       # 本机地址
            "",
        ],
    )
    def test_rejects_everything_else(self, url):
        assert cnki._is_cnki_url(url) is False


class TestNoNetworkGuards:
    """这些分支必须在发出任何请求之前就返回。"""

    def test_empty_query_returns_error(self):
        outcome = asyncio.run(cnki.search("   "))
        assert outcome["ok"] is False
        assert outcome["error"]
        assert outcome["results"] == []

    def test_download_rejects_foreign_url(self):
        outcome = asyncio.run(cnki.download("https://example.com/evil.pdf"))
        assert outcome["ok"] is False
        assert "kns.cnki.net" in outcome["error"]

    def test_download_rejects_empty_url(self):
        outcome = asyncio.run(cnki.download(""))
        assert outcome["ok"] is False
