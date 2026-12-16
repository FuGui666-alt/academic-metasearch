"""PubMed connector —— NLM E-utilities（esearch + esummary，JSON）。

生医文献主力库，补 Europe PMC 的覆盖。无 key 时限流 3 请求/秒，
一次检索固定 2 个请求（esearch 取 PMID 列表 + esummary 取题录），
不翻页、不并发；可选 NCBI_API_KEY 提升到 10 请求/秒。

2026-12-16 真实联调通过（esearch + esummary 均 200 JSON）。
"""
from __future__ import annotations

import os

from ..models import EntityType, OaStatus, PaperRecord
from .base import BaseConnector, register

ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
ESUMMARY = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"


def _ncbi_key() -> str:
    return os.environ.get("NCBI_API_KEY", "").strip()


@register
class PubmedConnector(BaseConnector):
    name = "pubmed"
    label = "PubMed"
    entity_type = EntityType.PAPER.value
    timeout = 15.0

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        key = _ncbi_key()
        p1 = {"db": "pubmed", "term": query, "retmode": "json", "retmax": limit}
        if key:
            p1["api_key"] = key
        r1 = await self.client.get(ESEARCH, params=p1)
        r1.raise_for_status()
        ids = (r1.json().get("esearchresult") or {}).get("idlist") or []
        if not ids:
            return []

        p2 = {"db": "pubmed", "id": ",".join(str(i) for i in ids), "retmode": "json"}
        if key:
            p2["api_key"] = key
        r2 = await self.client.get(ESUMMARY, params=p2)
        r2.raise_for_status()
        result = r2.json().get("result") or {}

        out: list[PaperRecord] = []
        for i, uid in enumerate(result.get("uids") or ids, 1):
            w = result.get(str(uid))
            if not isinstance(w, dict):
                continue
            title = w.get("title")
            if not isinstance(title, str) or not title.strip():
                continue
            authors = [
                a.get("name", "").strip()
                for a in (w.get("authors") or [])
                if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()
            ]
            pubdate = w.get("pubdate") or ""
            year = int(pubdate[:4]) if isinstance(pubdate, str) and pubdate[:4].isdigit() else None

            articleids = w.get("articleids") or []
            doi = pmc = None
            for a in articleids:
                if not isinstance(a, dict):
                    continue
                if a.get("idtype") == "doi" and isinstance(a.get("value"), str):
                    doi = a["value"]
                elif a.get("idtype") == "pmc" and isinstance(a.get("value"), str):
                    pmc = a["value"]

            out.append(PaperRecord(
                source=self.name,
                id=str(uid),
                title=title.strip(),
                authors=authors,
                year=year,
                doi=doi,
                venue=w.get("source") if isinstance(w.get("source"), str) else None,
                type=EntityType.PAPER.value,
                oa_status=OaStatus.OPEN.value if pmc else OaStatus.UNKNOWN.value,
                fulltext_url=f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmc}/" if pmc else None,
                landing_url=f"https://pubmed.ncbi.nlm.nih.gov/{uid}/",
                score=self.normalize_score(i),
                rank=i,
                extra={"ids": {"pmid": str(uid)}},
            ))
            if len(out) >= limit:
                break
        return out