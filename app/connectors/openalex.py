"""OpenAlex connector —— 主力数据源，覆盖最广。

OpenAlex 支持匿名调用，但官方有日/秒级额度限制；配置
OPENALEX_API_KEY 后可通过 api_key 参数获得更高额度（可选）。
"""
from __future__ import annotations

from ..models import EntityType, OaStatus, PaperRecord
from .base import BaseConnector, metadata_email, openalex_api_key, register

API = "https://api.openalex.org/works"


@register
class OpenAlexConnector(BaseConnector):
    name = "openalex"
    label = "OpenAlex"
    entity_type = EntityType.PAPER.value
    base_url = API

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        params = {
            "search": query,
            "per-page": min(limit, 50),
            "mailto": metadata_email(),
        }
        key = openalex_api_key()
        if key:
            params["api_key"] = key
        r = await self.client.get(API, params=params)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            data = {}

        out: list[PaperRecord] = []
        for i, w in enumerate(data.get("results", []), start=1):
            if not isinstance(w, dict):
                continue
            raw_title = w.get("title") or w.get("display_name")
            title = raw_title.strip() if isinstance(raw_title, str) else ""
            if not title:
                continue

            authorships = w.get("authorships")
            if not isinstance(authorships, list):
                authorships = []
            authors = [
                (a.get("author") or {}).get("display_name", "")
                for a in authorships
                if isinstance(a, dict) and isinstance(a.get("author"), dict)
            ]
            authors = [a for a in authors if isinstance(a, str) and a]

            venue = None
            loc = w.get("primary_location") or {}
            src = loc.get("source") if isinstance(loc, dict) else None
            if not isinstance(src, dict):
                src = {}
            if src.get("display_name"):
                venue = src["display_name"]

            oa = w.get("open_access") or {}
            if not isinstance(oa, dict):
                oa = {}
            oa_url = oa.get("oa_url")
            if not isinstance(oa_url, str):
                oa_url = None
            oa_status = (OaStatus.OPEN if oa.get("is_oa")
                         else OaStatus.CLOSED if oa.get("is_oa") is False
                         else OaStatus.UNKNOWN)

            keyword_items = w.get("keywords")
            if not isinstance(keyword_items, list):
                keyword_items = []
            keywords = [
                k.get("display_name", "")
                for k in keyword_items
                if isinstance(k, dict) and k.get("display_name")
            ]

            abstract = None
            inv = w.get("abstract_inverted_index")
            if isinstance(inv, dict):
                abstract = _inv_to_text(inv)

            doi = w.get("doi")
            if not isinstance(doi, str):
                doi = None
            landing = w.get("id")
            if not isinstance(landing, str):
                landing = None
            # 跨源标识符：OpenAlex 原生 id + PMID（ids.pmid 是 URL 形式）
            cross: dict[str, str] = {"openalex": (landing or "").rsplit("/", 1)[-1]}
            raw_ids = w.get("ids")
            if isinstance(raw_ids, dict):
                pm = raw_ids.get("pmid")
                if isinstance(pm, str):
                    pm = pm.rsplit("/", 1)[-1]
                    if pm.isdigit():
                        cross["pmid"] = pm

            out.append(
                PaperRecord(
                    source=self.name,
                    id=(w.get("id") or "").rsplit("/", 1)[-1],
                    title=title,
                    authors=authors,
                    year=w.get("publication_year"),
                    doi=doi,
                    venue=venue,
                    abstract=abstract,
                    keywords=keywords[:8],
                    type=EntityType.PAPER.value,
                    oa_status=oa_status.value,
                    fulltext_url=oa_url,
                    landing_url=landing,
                    citation_count=w.get("cited_by_count"),
                    score=self.normalize_score(i),
                    rank=i,
                    extra={"ids": cross},
                )
            )
            if len(out) >= limit:
                break
        return out


def _inv_to_text(inv: dict[str, list[int]]) -> str | None:
    """OpenAlex 的倒排摘要还原成普通文本。"""
    if not isinstance(inv, dict) or not inv:
        return None
    # 防御：上游异常结构（非 str 词 / 非 int 位置列表）不导致整源失败
    pairs: list[tuple[int, str]] = [
        (p, word)
        for word, positions in inv.items()
        if isinstance(word, str) and isinstance(positions, list)
        for p in positions
        if isinstance(p, int)
    ]
    if not pairs:
        return None
    pairs.sort(key=lambda x: x[0])
    return " ".join(w for _, w in pairs)
