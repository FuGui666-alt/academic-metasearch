"""DataCite connector —— 数据集 / 数据论文专用源。

这是「数据论文」场景区别于普通学术检索的关键：Zenodo、Dryad、figshare、
各大科学数据中心的数据集 DOI 都注册在 DataCite 下。
"""
from __future__ import annotations

from ..models import EntityType, OaStatus, PaperRecord
from .base import BaseConnector, register

API = "https://api.datacite.org/dois"


@register
class DataCiteConnector(BaseConnector):
    name = "datacite"
    label = "DataCite（数据集）"
    entity_type = EntityType.DATASET.value
    base_url = API

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        params = {
            "query": query,
            "page[size]": min(limit, 25),
            "resource-type-id": "dataset",
        }
        r = await self.client.get(API, params=params)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, dict):
            data = {}
        items = data.get("data") or []

        out: list[PaperRecord] = []
        for i, w in enumerate(items, start=1):
            if not isinstance(w, dict):
                continue
            attr = w.get("attributes") or {}
            if not isinstance(attr, dict):
                continue
            titles = attr.get("titles") or []
            if not isinstance(titles, list):
                titles = [titles]
            raw_title = titles[0].get("title") if titles and isinstance(titles[0], dict) else ""
            title = raw_title.strip() if isinstance(raw_title, str) else ""
            if not title:
                continue

            creators = attr.get("creators") or []
            if not isinstance(creators, list):
                creators = []
            authors = []
            for c in creators:
                if not isinstance(c, dict):
                    continue
                nm = c.get("name") or " ".join(
                    p for p in [c.get("givenName"), c.get("familyName")] if p
                )
                if isinstance(nm, str) and nm.strip():
                    authors.append(nm.strip())

            year = attr.get("publicationYear")

            descs = attr.get("descriptions") or []
            if not isinstance(descs, list):
                descs = []
            abstract = None
            for d in descs:
                if not isinstance(d, dict):
                    continue
                if d.get("descriptionType") == "Abstract":
                    desc = d.get("description")
                    abstract = desc.strip() if isinstance(desc, str) and desc.strip() else None
                    break

            raw_subjects = attr.get("subjects") or []
            if not isinstance(raw_subjects, list):
                raw_subjects = []
            subjects = [s.get("subject") for s in raw_subjects
                        if isinstance(s, dict) and isinstance(s.get("subject"), str)
                        and s.get("subject")]

            url = attr.get("url")
            url = url if isinstance(url, str) else None
            doi = attr.get("doi")
            doi = doi if isinstance(doi, str) else None
            publisher = attr.get("publisher")
            publisher = publisher if isinstance(publisher, str) else None
            rights = attr.get("rightsList") or []
            if not isinstance(rights, list):
                rights = []
            oa = OaStatus.UNKNOWN
            for r in rights:
                if not isinstance(r, dict):
                    continue
                uri = r.get("rightsUri")
                uri = uri.lower() if isinstance(uri, str) else ""
                ident = r.get("rightsIdentifier")
                ident = ident.lower() if isinstance(ident, str) else ""
                if ("open" in uri
                        or "creativecommons.org/licenses/" in uri
                        or ident.startswith(("cc-", "cc0"))):
                    oa = OaStatus.OPEN
                    break

            related = attr.get("relatedIdentifiers") or []
            related_ev = []
            if isinstance(related, list):
                for rel in related:
                    if isinstance(rel, dict) and isinstance(rel.get("relatedIdentifier"), str):
                        related_ev.append({
                            "id": rel["relatedIdentifier"],
                            "type": rel.get("relatedIdentifierType"),
                            "relation": rel.get("relationType"),
                        })
            extra = {"related_identifiers": related_ev} if related_ev else {}

            out.append(
                PaperRecord(
                    source=self.name,
                    id=doi or (w.get("id") or ""),
                    title=title,
                    authors=authors,
                    year=year,
                    doi=f"https://doi.org/{doi}" if doi else None,
                    venue=publisher,
                    abstract=abstract,
                    keywords=subjects[:8],
                    type=EntityType.DATASET.value,
                    oa_status=oa.value,
                    fulltext_url=url,
                    landing_url=(f"https://doi.org/{doi}" if doi else url),
                    score=self.normalize_score(i),
                    rank=i,
                    extra=extra,
                )
            )
            if len(out) >= limit:
                break
        return out
