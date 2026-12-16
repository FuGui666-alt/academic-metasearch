"""DBLP connector —— 计算机科学会议/期刊正式版元数据。

API 文档：https://dblp.org/faq/How+to+use+the+dblp+search+API.html
补 arXiv/OpenReview 的预印本缺口：DBLP 收录正式发表版本的题录最全。

2026-12-16 本机联调被 Anubis 反爬验证拦截（202 + HTML 挑战页），
按项目约定**不绕过验证**：非 JSON 响应视为该源失败，不影响其他源。
测试 fixture 采用文档化的稳定 JSON 格式（非当次真实抓取，已注明）。
"""
from __future__ import annotations

from ..models import EntityType, PaperRecord
from .base import BaseConnector, register

API = "https://dblp.org/search/publ/api"


def _authors(raw) -> list[str]:
    """DBLP 作者字段形态多变：单作者时是 dict，多作者时是 list；
    元素可能是 {"text": name} 或裸字符串。"""
    if isinstance(raw, dict):
        raw = raw.get("author")
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for a in raw:
        if isinstance(a, dict):
            a = a.get("text")
        if isinstance(a, str) and a.strip():
            out.append(a.strip())
    return out


@register
class DblpConnector(BaseConnector):
    name = "dblp"
    label = "DBLP（计算机）"
    entity_type = EntityType.PAPER.value
    timeout = 15.0

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        resp = await self.client.get(API, params={"q": query, "format": "json", "h": limit})
        resp.raise_for_status()
        ctype = resp.headers.get("content-type", "")
        if "json" not in ctype or resp.text.lstrip().startswith("<"):
            raise ValueError("DBLP 返回非 JSON（可能被反爬验证拦截）")
        data = resp.json()
        hits = ((data.get("result") or {}).get("hits") or {}).get("hit") or []
        if isinstance(hits, dict):
            hits = [hits]

        out: list[PaperRecord] = []
        for i, h in enumerate(hits, 1):
            info = h.get("info") if isinstance(h, dict) else None
            if not isinstance(info, dict):
                continue
            title = info.get("title")
            if not isinstance(title, str) or not title.strip():
                continue
            year = info.get("year")
            year = int(year) if isinstance(year, str) and year.isdigit() else None
            doi = info.get("doi")
            venue = info.get("venue")
            if isinstance(venue, list):
                venue = venue[0] if venue else None
            out.append(PaperRecord(
                source=self.name,
                id=info.get("key") or "",
                title=title.strip(),
                authors=_authors(info.get("authors")),
                year=year,
                doi=doi if isinstance(doi, str) else None,
                venue=venue if isinstance(venue, str) else None,
                type=EntityType.PAPER.value,
                landing_url=info.get("url") if isinstance(info.get("url"), str) else None,
                score=self.normalize_score(i),
                rank=i,
            ))
            if len(out) >= limit:
                break
        return out