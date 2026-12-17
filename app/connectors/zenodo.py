"""Zenodo connector —— CERN 运营的通用数据/论文仓储，DOI 齐全。

说明：实测本机网络对 zenodo.org 不可达（连接失败）。本 connector 保留完整实现，
网络恢复后即可工作；不可达时由 aggregator 标记该源失败，不影响其他源。
"""
from __future__ import annotations

from ..models import EntityType, OaStatus, PaperRecord
from .base import BaseConnector, register

API = "https://zenodo.org/api/records"


@register
class ZenodoConnector(BaseConnector):
    name = "zenodo"
    label = "Zenodo"
    entity_type = EntityType.DATASET.value
    base_url = API

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        params = {
            "q": query,
            "size": min(limit, 25),
            "sort": "bestmatch",
        }
        r = await self.client.get(API, params=params)
        r.raise_for_status()
        data = r.json()
        hits = data.get("hits") if isinstance(data, dict) else None
        items = hits.get("hits") if isinstance(hits, dict) else None
        if not isinstance(items, list):
            items = []

        out: list[PaperRecord] = []
        for i, w in enumerate(items, start=1):
            if not isinstance(w, dict):
                continue
            md = w.get("metadata") or {}
            if not isinstance(md, dict):
                md = {}
            raw_title = md.get("title")
            title = " ".join(raw_title.split()) if isinstance(raw_title, str) else ""
            if not title:
                continue

            authors = []
            creators = md.get("creators") or []
            if not isinstance(creators, list):
                creators = []
            for c in creators:
                if not isinstance(c, dict):
                    continue
                nm = c.get("name") or " ".join(
                    p for p in [c.get("givenName"), c.get("familyName")] if p
                )
                if isinstance(nm, str) and nm.strip():
                    authors.append(nm.strip())

            date = md.get("publication_date")
            date = date if isinstance(date, str) else ""
            year = int(date[:4]) if date[:4].isdigit() else None

            doi = md.get("doi")
            if not isinstance(doi, str):
                doi = None
            rtype = md.get("resource_type") or {}
            is_ds = isinstance(rtype, dict) and rtype.get("type", "") == "dataset"

            abstract = md.get("description")
            abstract = abstract if isinstance(abstract, str) else ""
            if abstract:
                import re
                from html import unescape
                abstract = unescape(re.sub(r"<[^>]+>", " ", abstract))
                abstract = re.sub(r"\s+", " ", abstract).strip() or None

            raw_keywords = md.get("keywords") or []
            keywords = ([k for k in raw_keywords if isinstance(k, str)][:8]
                        if isinstance(raw_keywords, list) else [])

            links = w.get("links") or {}
            if not isinstance(links, dict):
                links = {}
            # fulltext_url 只放真实文件下载链接；详情页（html）只作 landing_url。
            files = w.get("files") or []
            landing = links.get("self_html") or links.get("html")
            landing = landing if isinstance(landing, str) else None
            fulltext = None
            if isinstance(files, list) and files:
                f0 = files[0]
                if isinstance(f0, dict):
                    fl = f0.get("links") or {}
                    if isinstance(fl, dict):
                        candidate = fl.get("self") or fl.get("download")
                        fulltext = candidate if isinstance(candidate, str) else None

            conceptdoi = w.get("conceptdoi") or md.get("conceptdoi")
            extra = {}
            if isinstance(conceptdoi, str) and conceptdoi:
                extra["conceptdoi"] = conceptdoi

            out.append(
                PaperRecord(
                    source=self.name,
                    id=str(w.get("id") or ""),
                    title=title,
                    authors=authors,
                    year=year,
                    doi=f"https://doi.org/{doi}" if doi else None,
                    venue="Zenodo",
                    abstract=abstract,
                    keywords=keywords,
                    type=(EntityType.DATASET if is_ds else EntityType.PAPER).value,
                    oa_status=(OaStatus.OPEN if md.get("access_right") == "open"
                               else OaStatus.UNKNOWN).value,
                    fulltext_url=fulltext,
                    landing_url=landing,
                    score=self.normalize_score(i),
                    rank=i,
                    extra=extra,
                )
            )
            if len(out) >= limit:
                break
        return out
