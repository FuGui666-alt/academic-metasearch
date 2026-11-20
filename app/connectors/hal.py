"""HAL public Solr search API: https://api.archives-ouvertes.fr/docs/search.

Selected fields checked against ?schema=fields. Ordinary words are quoted and
Solr metacharacters escaped; user input is not interpreted as a Solr expression.
"""
from __future__ import annotations

import re

from ..models import PaperRecord
from .base import BaseConnector, register
from .public_utils import (
    abstract,
    doi,
    envelope_items,
    first_text,
    hosted_url,
    safe_url,
    search_size,
    source_id,
    strings,
    year,
)

API = "https://api.archives-ouvertes.fr/search/"
FIELDS = (
    "docid,halId_s,title_s,authFullName_s,producedDateY_i,doiId_s,"
    "journalTitle_s,abstract_s,keyword_s,uri_s,fileMain_s,docType_s,openAccess_bool"
)


def _literal_query(query: str) -> str:
    return " ".join(
        '"' + re.sub(r'([+\-!(){}\[\]^"~*?:\\/&|])', r'\\\1', word) + '"'
        for word in query.split()
    )


@register
class HalConnector(BaseConnector):
    name = "hal"
    label = "HAL"
    base_url = API
    timeout = 20.0

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        size = search_size(query, limit)
        if not size:
            return []
        response = await self.client.get(
            API, params={"q": _literal_query(query), "wt": "json", "fl": FIELDS, "rows": size},
            headers={"Accept": "application/json"}, timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            header = data.get("responseHeader")
            if isinstance(header, dict) and header.get("status", 0) != 0:
                raise ValueError("hal: upstream Solr error status")
        items = envelope_items(data, ("response", "docs"), self.name, ("response", "numFound"))
        out = []
        for rank, item in enumerate(items, 1):
            if not isinstance(item, dict) or not (title := first_text(item.get("title_s"))):
                continue
            ident = source_id(item.get("halId_s")) or source_id(item.get("docid"))
            landing = safe_url(item.get("uri_s"))
            # A file URL alone is not evidence of open access (notices/embargoes).
            declared_open = item.get("openAccess_bool") is True
            fulltext = hosted_url(item.get("fileMain_s"), ("hal.science", "archives-ouvertes.fr")) if declared_open else None
            out.append(PaperRecord(
                source=self.name, id=ident, title=title,
                authors=strings(item.get("authFullName_s")),
                year=year(item.get("producedDateY_i")), doi=doi(item.get("doiId_s")),
                venue=first_text(item.get("journalTitle_s")),
                abstract=abstract(item.get("abstract_s")), keywords=strings(item.get("keyword_s")),
                oa_status="open" if declared_open else "unknown",
                fulltext_url=fulltext, landing_url=landing,
                rank=rank, score=self.normalize_score(rank),
                extra={"document_type": first_text(item.get("docType_s"))},
            ))
            if len(out) >= size:
                break
        return out
