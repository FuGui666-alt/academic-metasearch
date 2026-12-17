"""Crossref connector —— DOI 元数据权威源，补出版物类型与出版社信息。

上游字段类型不稳定：`author` 元素偶尔是字符串、`container-title`/`title`
可能是单个字符串而不是列表、`URL` 可能缺失。任何一处按 dict 处理都会抛
AttributeError 让整次检索失败（不是丢一条，而是该源 0 条 + 错误提示），
因此这里对每个字段都做类型收敛。
"""
from __future__ import annotations

from ..models import EntityType, OaStatus, PaperRecord
from .base import BaseConnector, metadata_email, register

API = "https://api.crossref.org/works"


def _as_text(value) -> str:
    """把上游可能是 str/int/dict/None 的字段收敛成干净字符串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        for key in ("value", "name", "title"):
            if key in value:
                return _as_text(value[key])
        return ""
    if isinstance(value, (list, tuple)):
        return _as_text(value[0]) if value else ""
    return ""


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _author_name(a) -> str:
    """author 元素可能是 {"given","family"}、{"name":...}，也可能是裸字符串。"""
    if isinstance(a, str):
        return a.strip()
    if not isinstance(a, dict):
        return _as_text(a)
    parts = [_as_text(a.get("given")), _as_text(a.get("family"))]
    nm = " ".join(p for p in parts if p)
    return nm or _as_text(a.get("name"))


@register
class CrossrefConnector(BaseConnector):
    name = "crossref"
    label = "Crossref"
    entity_type = EntityType.PAPER.value
    base_url = API

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        params = {
            "query": query,
            "rows": min(limit, 50),
            "select": ("DOI,title,author,issued,container-title,"
                       "abstract,type,is-referenced-by-count,URL,subject,"
                       "volume,issue,page,article-number,"
                       "published-print,published-online"),
            "mailto": metadata_email(),
        }
        r = await self.client.get(API, params=params)
        r.raise_for_status()
        items = ((r.json() or {}).get("message") or {}).get("items") or []

        out: list[PaperRecord] = []
        for i, w in enumerate(items, start=1):
            if not isinstance(w, dict):
                continue
            rec = _parse_work(w, i, self.normalize_score(i))
            if rec is None:
                continue
            out.append(rec)
            if len(out) >= limit:
                break
        return out

    async def fetch_doi(self, doi: str) -> PaperRecord | None:
        """按单个 DOI 取权威题录（卷期页/文章号/双年份），供「刷新题录」用。"""
        from ..normalize import normalize_doi
        bare = normalize_doi(doi)
        if not bare:
            return None
        r = await self.client.get(f"{API}/{bare}", params={"mailto": metadata_email()})
        r.raise_for_status()
        w = (r.json() or {}).get("message") or {}
        if not isinstance(w, dict):
            return None
        return _parse_work(w, 1, 1.0)


def _date_year(w: dict, key: str) -> int | None:
    """从 issued / published-print / published-online 取年份。"""
    node = w.get(key)
    if isinstance(node, dict):
        dp = _as_list(node.get("date-parts"))
        if dp and isinstance(dp[0], (list, tuple)) and dp[0]:
            y = dp[0][0]
            if isinstance(y, int) and not isinstance(y, bool):
                return y
    return None


def _parse_work(w: dict, rank: int, score: float) -> PaperRecord | None:
    raw_title = _as_text(_as_list(w.get("title"))[0] if w.get("title") else "")
    # 标题同样可能带 JATS 标签（<sub>/<i> 等）与排版换行，按摘要同一口径清洗，
    # 否则标签进入去重键与卡片显示（实例：10.1088/1361-6528/abc8b2）。
    title = _strip_jats(raw_title) or ""
    if not title:
        return None

    authors = []
    for a in _as_list(w.get("author")):
        nm = _author_name(a)
        if nm:
            authors.append(nm)

    # 区分「网络首发年」与「卷期年」：优先卷期年（正式出版），其次 issued，
    # 最后网络首发年。三个年份都留在 extra 里供复核，避免 2026 首发/2027 卷期误判。
    issued_year = _date_year(w, "issued")
    online_year = _date_year(w, "published-online")
    print_year = _date_year(w, "published-print")
    year = print_year or issued_year or online_year

    ct = _as_list(w.get("container-title"))
    venue = _as_text(ct[0]) if ct else None

    doi = _as_text(w.get("DOI"))
    citation_count = w.get("is-referenced-by-count")
    if not isinstance(citation_count, int) or isinstance(citation_count, bool):
        citation_count = None

    volume = _as_text(w.get("volume")) or None
    issue = _as_text(w.get("issue")) or None
    page = _as_text(w.get("page")) or None
    article_number = _as_text(w.get("article-number")) or None

    # 卷期页/文章号放进 extra.bibliography，导出层（BibTeX/RIS/CSL）按白名单读取
    bib: dict = {}
    if volume:
        bib["volume"] = volume
    if issue:
        bib["issue"] = issue
    if page:
        bib["pages"] = page
    elif article_number:
        bib["pages"] = article_number
    extra: dict = {}
    if bib:
        extra["bibliography"] = bib
    if online_year:
        extra["year_online"] = online_year
    if print_year:
        extra["year_print"] = print_year
    if issued_year:
        extra["year_issued"] = issued_year
    if article_number:
        extra["article_number"] = article_number

    return PaperRecord(
        source="crossref",
        id=doi or "",
        title=title,
        authors=authors,
        year=year,
        doi=f"https://doi.org/{doi}" if doi else None,
        venue=venue,
        abstract=_strip_jats(_as_text(w.get("abstract"))),
        keywords=[k for k in map(_as_text, _as_list(w.get("subject"))) if k][:8],
        type=EntityType.PAPER.value,
        oa_status=OaStatus.UNKNOWN.value,
        landing_url=_as_text(w.get("URL")) or None,
        citation_count=citation_count,
        score=score,
        rank=rank,
        extra=extra,
    )


def _strip_jats(abstract: str | None) -> str | None:
    """Crossref 摘要常带 JATS XML 标签，去掉。"""
    if not abstract:
        return None
    import re
    from html import unescape
    txt = unescape(re.sub(r"<[^>]+>", " ", abstract))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt or None
