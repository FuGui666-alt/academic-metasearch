"""arXiv connector —— 预印本，全文开放，ATOM XML 接口。"""
from __future__ import annotations

import re

from ..models import EntityType, OaStatus, PaperRecord
from ._xml import parse_xml, response_bytes
from .base import BaseConnector, register

API = "https://export.arxiv.org/api/query"

NS = {
    "a": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
}

# 用户输入直接进 Lucene 语法时，AND/OR/括号/引号会改变检索语义，
# 甚至让整个请求 400。这里把输入当“词袋”处理：普通词和引号短语都按字面
# 加引号后按 AND 组合，既保留普通多词查询和显式短语的含义，也不再解释
# 任何查询语法。
_ARXIV_MAX_TERMS = 12
_ARXIV_BOOLEAN = {"AND", "OR", "ANDNOT"}
_ARXIV_TOKEN = re.compile(r'"([^"]*)"|(\S+)')


def _arxiv_search_query(query: str) -> str:
    """把自由文本转成安全的 arXiv 查询串（每个词/短语按字面匹配）。

    双引号包裹的内容保留为短语（如 ``"soil water"`` → ``all:"soil water"``），
    不再拆成两个独立的 AND 词；未加引号的 AND/OR/ANDNOT 视为语法噪声剔除。
    """
    terms: list[str] = []

    def add(token: str) -> None:
        token = token.strip().strip("()").strip()
        token = token.replace("\\", "")
        if token:
            terms.append(token)

    for match in _ARXIV_TOKEN.finditer((query or "").strip()):
        quoted, bare = match.group(1), match.group(2)
        if quoted is not None:
            add(quoted)
            continue
        token = (bare or "").strip().strip("()").strip()
        if not token or token.upper() in _ARXIV_BOOLEAN:
            continue
        add(token.replace('"', ""))

    if not terms:
        # 纯运算符/标点输入：退化成一个字面词，避免生成非法查询。
        fallback = re.sub(r'["\\()]', " ", query or "").strip()
        if not fallback:
            raise ValueError("arXiv 检索词不含有效字符")
        terms = [fallback]
    return " AND ".join(f'all:"{t}"' for t in terms[:_ARXIV_MAX_TERMS])


@register
class ArxivConnector(BaseConnector):
    name = "arxiv"
    label = "arXiv"
    entity_type = EntityType.PAPER.value
    base_url = API

    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        params = {
            "search_query": _arxiv_search_query(query),
            "start": 0,
            # arXiv 单次最多 2000 条；这里与 API/README 的 limit 上限（50）
            # 对齐。旧实现静默截到 30，用户选 50 时只回 30 条却没有任何提示。
            "max_results": min(limit, 50),
            "sortBy": "relevance",
        }
        r = await self.client.get(API, params=params)
        r.raise_for_status()

        root = parse_xml(response_bytes(r))
        entries = root.findall("a:entry", NS)

        out: list[PaperRecord] = []
        for i, e in enumerate(entries, start=1):
            title = _txt(e.find("a:title", NS)).strip()
            if not title:
                continue
            title = " ".join(title.split())

            authors = [
                _txt(a.find("a:name", NS)).strip()
                for a in e.findall("a:author", NS)
            ]
            authors = [a for a in authors if a]

            published = _txt(e.find("a:published", NS))  # 2024-01-02T...
            year = int(published[:4]) if published[:4].isdigit() else None

            link = ""
            pdf_url = None
            for ln in e.findall("a:link", NS):
                if ln.get("title") == "pdf" or ln.get("type") == "application/pdf":
                    pdf_url = ln.get("href")
                elif ln.get("rel") == "alternate":
                    link = ln.get("href")

            summary = _txt(e.find("a:summary", NS)).strip() or None

            doi = None
            de = e.find("arxiv:doi", NS)
            if de is not None and de.text:
                doi = f"https://doi.org/{de.text.strip()}"

            journal = e.find("arxiv:journal_ref", NS)

            aid = _txt(e.find("a:id", NS)).rsplit("/", 1)[-1]
            out.append(
                PaperRecord(
                    source=self.name,
                    id=aid,
                    title=title,
                    authors=authors,
                    year=year,
                    doi=doi,
                    venue=(_txt(journal).strip() if journal is not None else "arXiv"),
                    abstract=summary,
                    keywords=[],
                    type=EntityType.PAPER.value,
                    oa_status=OaStatus.OPEN.value,
                    fulltext_url=pdf_url,
                    landing_url=link,
                    score=self.normalize_score(i),
                    rank=i,
                    extra={"ids": {"arxiv": aid}},
                )
            )
            if len(out) >= limit:
                break
        return out


def _txt(node) -> str:
    if node is None or node.text is None:
        return ""
    return node.text
