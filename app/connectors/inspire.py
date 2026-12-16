"""INSPIRE's documented, keyless literature API.

https://github.com/inspirehep/rest-api-doc and its linked hep schema:
metadata.titles is an array of objects (NOT metadata.title). documents.fulltext
only describes content; hidden=false explicitly says public distribution is allowed.
Missing permission flags and arXiv IDs alone do not authorize a file download here.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from ..models import PaperRecord
from .base import BaseConnector, register
from .public_utils import (
    abstract,
    count,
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

API = "https://inspirehep.net/api/literature"
FIELDS = (
    "titles,authors,dois,publication_info,abstracts,documents,arxiv_eprints,"
    "keywords,earliest_date,preprint_date,document_type,citation_count"
)


def _fulltext(metadata: dict) -> str | None:
    for document in objects(metadata.get("documents")):
        if document.get("fulltext") is not True or document.get("hidden") is not False:
            continue
        url = hosted_url(document.get("url"), ("inspirehep.net",), base="https://inspirehep.net/")
        if url and urlsplit(url).path.startswith(("/files/", "/api/files/")):
            return url
    return None


@register
class InspireConnector(BaseConnector):
    name = "inspire"
    label = "INSPIRE"
    base_url = API
    timeout = 20.0

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        size = search_size(query, limit)
        if not size:
            return []
        response = await self.client.get(
            API, params={"q": query, "size": size, "page": 1, "fields": FIELDS},
            headers={"Accept": "application/json"}, timeout=self.timeout,
        )
        response.raise_for_status()
        items = envelope_items(response.json(), ("hits", "hits"), self.name, ("hits", "total"))
        out = []
        for rank, item in enumerate(items, 1):
            if not isinstance(item, dict) or not isinstance(metadata := item.get("metadata"), dict):
                continue
            titles = objects(metadata.get("titles"))
            title = next((s for t in titles if (s := first_text(t.get("title")))), None)
            if not title:
                continue
            ident = source_id(item.get("id")) or source_id(metadata.get("control_number"))
            authors = [s for a in objects(metadata.get("authors")) if (s := first_text(a.get("full_name")))]
            publications = objects(metadata.get("publication_info"))
            # Keep volume/issue/pages from one publication, never mix editions.
            primary = next((p for p in publications if first_text(p.get("journal_title"))), {})
            publication_year = year(primary.get("year")) or next((y for p in publications if (y := year(p.get("year")))), None)
            publication_year = publication_year or year(metadata.get("earliest_date")) or year(metadata.get("preprint_date"))
            venue = first_text(primary.get("journal_title"))
            bibliography = {}
            for source, target in (("journal_volume", "volume"), ("journal_issue", "issue")):
                if value := first_text(primary.get(source)):
                    bibliography[target] = value
            start, end = first_text(primary.get("page_start")), first_text(primary.get("page_end"))
            if start:
                bibliography["pages"] = start + ("-" + end if end and end != start else "")
            if venue and "article" in strings(metadata.get("document_type")):
                bibliography["entry_type"] = "article"
            # Article numbers are identifiers, not inferred page ranges.
            if artid := first_text(primary.get("artid")):
                bibliography["note"] = "Article number: " + artid
            publication_details = [
                {key: value for key in ("journal_title", "journal_volume", "journal_issue", "page_start", "page_end", "artid", "material")
                 if (value := first_text(publication.get(key)))}
                | ({"year": y} if (y := year(publication.get("year"))) else {})
                for publication in publications
            ]
            if len(publication_details) > 1:
                note = "Additional publication entries retained in source metadata; primary citation exported"
                bibliography["note"] = "; ".join(filter(None, (bibliography.get("note"), note)))
            paper_doi = next((d for p in objects(metadata.get("dois")) if (d := doi(p.get("value")))), None)
            paper_abstract = next((a for p in objects(metadata.get("abstracts")) if (a := abstract(p.get("value")))), None)
            keywords = [s for k in objects(metadata.get("keywords")) if (s := first_text(k.get("value")))]
            fulltext = _fulltext(metadata)
            eprints = [s for e in objects(metadata.get("arxiv_eprints")) if (s := first_text(e.get("value")))]
            out.append(PaperRecord(
                source=self.name, id=ident, title=title, authors=authors,
                year=publication_year, doi=paper_doi, venue=venue,
                abstract=paper_abstract, keywords=keywords,
                citation_count=count(metadata.get("citation_count")),
                oa_status="open" if fulltext else "unknown", fulltext_url=fulltext,
                landing_url=f"https://inspirehep.net/literature/{ident}" if ident.isdecimal() else None,
                rank=rank, score=self.normalize_score(rank),
                extra={"document_type": strings(metadata.get("document_type")),
                       "bibliography": bibliography, "publication_info": publication_details,
                       "arxiv_eprints": eprints,
                       "ids": {"arxiv": eprints[0]} if eprints else {}},
            ))
            if len(out) >= size:
                break
        return out
