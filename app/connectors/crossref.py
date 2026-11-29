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
                       "abstract,type,is-referenced-by-count,URL,subject"),
            "mailto": metadata_email(),
        }
        r = await self.client.get(API, params=params)
        r.raise_for_status()
        items = ((r.json() or {}).get("message") or {}).get("items") or []

        out: list[PaperRecord] = []
        for i, w in enumerate(items, start=1):
            if not isinstance(w, dict):
                continue
            title = _as_text(_as_list(w.get("title"))[0] if w.get("title") else "")
            if not title:
                continue

            authors = []
            for a in _as_list(w.get("author")):
                nm = _author_name(a)
                if nm:
                    authors.append(nm)

            year = None
            issued = w.get("issued")
            if isinstance(issued, dict):
                date_parts = _as_list(issued.get("date-parts"))
                if date_parts and isinstance(date_parts[0], (list, tuple)) and date_parts[0]:
                    year = date_parts[0][0]

            ct = _as_list(w.get("container-title"))
            venue = _as_text(ct[0]) if ct else None

            doi = _as_text(w.get("DOI"))
            citation_count = w.get("is-referenced-by-count")
            if not isinstance(citation_count, int) or isinstance(citation_count, bool):
                citation_count = None

            out.append(
                PaperRecord(
                    source=self.name,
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
                    score=self.normalize_score(i),
                    rank=i,
                )
            )
            if len(out) >= limit:
                break
        return out


def _strip_jats(abstract: str | None) -> str | None:
    """Crossref 摘要常带 JATS XML 标签，去掉。"""
    if not abstract:
        return None
    import re
    from html import unescape
    txt = unescape(re.sub(r"<[^>]+>", " ", abstract))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt or None
