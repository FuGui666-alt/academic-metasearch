"""OSTI public records API: https://www.osti.gov/api/v1/docs.

Responses are JSON arrays, not a guessed results/items envelope. OSTI's rel=fulltext
indicates a link relation, not a license or an open-access declaration; no download
is advertised solely from that metadata. External metadata URLs are never fetched.
"""
from __future__ import annotations

from ..models import PaperRecord
from .base import BaseConnector, register
from .public_utils import (
    abstract,
    doi,
    envelope_items,
    first_text,
    objects,
    safe_url,
    search_size,
    source_id,
    strings,
    year,
)

API = "https://www.osti.gov/api/v1/records"


@register
class OstiConnector(BaseConnector):
    name = "osti"
    label = "OSTI.GOV"
    base_url = API
    timeout = 20.0

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        size = search_size(query, limit)
        if not size:
            return []
        response = await self.client.get(
            API, params={"q": query, "rows": size, "page": 1},
            headers={"Accept": "application/json"}, timeout=self.timeout,
        )
        response.raise_for_status()
        items = envelope_items(response.json(), (), self.name)
        out = []
        for rank, item in enumerate(items, 1):
            if not isinstance(item, dict) or not (title := first_text(item.get("title"))):
                continue
            ident = source_id(item.get("osti_id"))
            landing = next((url for link in objects(item.get("links"))
                            if link.get("rel") == "citation" and (url := safe_url(link.get("href")))), None)
            if landing is None and ident.isdecimal():
                landing = f"https://www.osti.gov/biblio/{ident}"
            out.append(PaperRecord(
                source=self.name, id=ident, title=title,
                authors=strings(item.get("authors")), year=year(item.get("publication_date")),
                doi=doi(item.get("doi")), venue=first_text(item.get("journal_name")),
                abstract=abstract(item.get("description")), keywords=strings(item.get("subjects")),
                landing_url=landing, rank=rank, score=self.normalize_score(rank),
                extra={"document_type": first_text(item.get("product_type")),
                       "article_type": first_text(item.get("article_type")),
                       "report_number": first_text(item.get("report_number"))},
            ))
            if len(out) >= size:
                break
        return out
