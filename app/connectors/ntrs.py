"""NASA NTRS's documented public OpenAPI, not an inferred website endpoint.

https://sti.nasa.gov/docs/20221122_OpenAPI_Documentation.pdf (III/IV):
POST /api/citations/search, q, page={size<=100, from}; response stats/results.
keyword is a separate, potentially case-sensitive filter, NOT free-text q.
The same document specifies 500 requests/15 minutes and a 10,000-record query cap.
One bounded request per search; errors/429 propagate without retries or fallback.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from ..models import PaperRecord
from .base import BaseConnector, register
from .public_utils import (
    abstract,
    doi,
    envelope_items,
    first_text,
    hosted_url,
    objects,
    search_size,
    source_id,
    strings,
    year,
)

API = "https://ntrs.nasa.gov/api/citations/search"
_OPEN_LICENSES = {"OPEN_ACCESS", "CCBY", "CCBYSA", "CCBYND", "CCBYNC", "CCBYNCSA", "CCBYNCND"}
_PUBLIC_RIGHTS = {"PUBLIC_USE_PERMITTED", "GOV_PUBLIC_USE_PERMITTED"}


def _fulltext(item: dict, ident: str) -> str | None:
    rights = item.get("copyright")
    rights = rights if isinstance(rights, dict) else {}
    determination = first_text(rights.get("determinationType"))
    license_type = first_text(rights.get("licenseType"))
    if not (
        item.get("distribution") == "PUBLIC"
        and item.get("disseminated") == "DOCUMENT_AND_METADATA"
        and item.get("downloadsAvailable") is True
        and item.get("onlyAbstract") is False
        and determination != "NO_PERMISSION"
        and (determination in _PUBLIC_RIGHTS or license_type in _OPEN_LICENSES)
    ):
        return None
    for download in objects(item.get("downloads")):
        if download.get("draft") is not False or download.get("type") != "STI":
            continue
        links = download.get("links")
        if not isinstance(links, dict):
            continue
        url = hosted_url(links.get("pdf"), ("ntrs.nasa.gov",), base="https://ntrs.nasa.gov/")
        if url and ident.isdecimal() and urlsplit(url).path.startswith(f"/api/citations/{ident}/downloads/"):
            return url
    return None


@register
class NtrsConnector(BaseConnector):
    name = "ntrs"
    label = "NASA NTRS"
    base_url = API
    timeout = 20.0

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        size = search_size(query, limit)
        if not size:
            return []
        response = await self.client.post(
            API, json={"q": query, "page": {"size": size, "from": 0}},
            headers={"Accept": "application/json"}, timeout=self.timeout,
        )
        response.raise_for_status()
        items = envelope_items(response.json(), ("results",), self.name, ("stats", "total"))
        out = []
        for rank, item in enumerate(items, 1):
            if not isinstance(item, dict) or not (title := first_text(item.get("title"))):
                continue
            ident = source_id(item.get("id"))
            authors = []
            for affiliation in objects(item.get("authorAffiliations")):
                meta = affiliation.get("meta")
                author = meta.get("author") if isinstance(meta, dict) else None
                if isinstance(author, dict) and (name := first_text(author.get("name"))):
                    authors.append(name)
            publications = objects(item.get("publications"))
            publication_year = next((y for p in publications if (y := year(p.get("publicationDate")))), None)
            publication_doi = next((d for p in publications if (d := doi(p.get("doi")))), None)
            venue = next((v for p in publications if (v := first_text(p.get("publicationName")))), None)
            identifiers = objects(item.get("sourceIdentifiers"))
            if not publication_doi:
                publication_doi = next((d for p in identifiers if p.get("type") == "DOI" and (d := doi(p.get("number")))), None)
            fulltext = _fulltext(item, ident)
            out.append(PaperRecord(
                source=self.name, id=ident, title=title, authors=authors,
                year=publication_year, doi=publication_doi, venue=venue,
                abstract=abstract(item.get("abstract")),
                keywords=strings(item.get("keywords")) + strings(item.get("subjectCategories")),
                landing_url=f"https://ntrs.nasa.gov/citations/{ident}" if ident.isdecimal() else None,
                oa_status="open" if fulltext else "unknown", fulltext_url=fulltext,
                rank=rank, score=self.normalize_score(rank),
                extra={"document_type": first_text(item.get("stiType")),
                       "report_numbers": strings(item.get("otherReportNumbers")),
                       "attribution": "NASA Scientific and Technical Information Program"},
            ))
            if len(out) >= size:
                break
        return out
