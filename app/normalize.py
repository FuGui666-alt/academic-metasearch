"""字段规范化与去重键计算。"""
from __future__ import annotations

import re
import unicodedata

_PUNCT = re.compile(r"[^\w\s\u4e00-\u9fff]", re.UNICODE)
_WS = re.compile(r"\s+")
# 常见的标题尾部噪声（中英）
_TAIL_NOISE = re.compile(
    r"(\s*[\(（]?(?:研究综述|综述|评论|研究进展|研究现状|"
    r"a\s+review|review|survey|a\s+survey)[\)）]?\s*)$",
    re.IGNORECASE,
)
# 出版状态尾缀：同一篇论文在不同库里的标题常写成
# 「Title: preprint」「Title (Accepted Manuscript)」「Title 预印本」。
# 这类尾缀不改变论文身份，归一化后去掉，才能与正式版命中同一条。
_STATUS_SUFFIX = re.compile(
    r"\s*(?:preprint|accepted\s+manuscript|supplementary\s+material|"
    r"预印本|网络首发|优先出版)\s*$",
    re.IGNORECASE,
)
_CN_NUM = str.maketrans("０１２３４５６７８９", "0123456789")
_DOI = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)


def clean_text(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = s.translate(_CN_NUM)
    s = _PUNCT.sub(" ", s)
    return _WS.sub(" ", s).strip().lower()


def normalize_title(title: str | None) -> str:
    """标题归一化：去标点、去出版状态尾缀、小写、压空白。

    注意：「review / survey / 综述」这类尾缀**不在此处剥离**——
    「X」与「X: a review」可能是两篇不同的文章，直接剥掉会在精确键层
    无条件合并。该信号降级到模糊层，需作者/年份佐证才合并（见 merger）。
    """
    t = clean_text(title)
    if not t:
        return ""
    t = _STATUS_SUFFIX.sub("", t)
    return _WS.sub(" ", t).strip()


def strip_review_tail(title: str) -> str:
    """剥掉标题尾部的综述类噪声（仅供模糊层在有佐证时使用）。"""
    return _WS.sub(" ", _TAIL_NOISE.sub("", title)).strip()


def normalize_doi(doi: str | None) -> str | None:
    """DOI 归一化：去前缀 URL、去空白、统一小写。"""
    if not doi:
        return None
    d = doi.strip()
    for prefix in ("https://doi.org/", "http://doi.org/",
                   "https://dx.doi.org/", "http://dx.doi.org/",
                   "doi:"):
        if d.lower().startswith(prefix):
            d = d[len(prefix):]
            break
    d = d.strip().lower()
    return d if _DOI.fullmatch(d) else None


# Mendeley Data（10.17632）同一数据集的版本号后缀：10.17632/xxxx.1 / .2 …
_DOI_VERSION_RE = re.compile(r"^(10\.17632/[a-z0-9]+)\.\d{1,2}$")
# ACS（10.1021）增补材料 DOI：10.1021/xxxx.s001 …，是同一论文的组件
_DOI_SUPP_RE = re.compile(r"^(10\.1021/.+)\.s\d{1,3}$")


def doi_family(doi: str | None) -> str | None:
    """DOI 的「作品家族」键：把版本/增补材料后缀归并到主 DOI。

    仅用于去重冲突守卫——两个 DOI 家族相同视为同一作品的不同版本/组件，
    允许在标题等佐证下合并；家族不同仍视为两篇。显示与导出保留原始 DOI。
    """
    d = normalize_doi(doi)
    if not d:
        return None
    m = _DOI_VERSION_RE.match(d) or _DOI_SUPP_RE.match(d)
    return m.group(1) if m else d


def first_author_surname(authors: list[str]) -> str:
    """首作者姓氏：英文取末词，中文取前两字。

    防御性处理：上游数据源的 authors 元素偶尔是 dict/None，统一转成字符串。
    """
    if not authors:
        return ""
    first = authors[0]
    if isinstance(first, dict):
        first = first.get("value") or first.get("name") or ""
    if not isinstance(first, str):
        return ""
    name = first.strip()
    if not name:
        return ""
    # 「Family, Given」是 BibTeX/RIS/EndNote 的标准倒装写法，姓氏在逗号前。
    # 旧实现按空格取末词，会把 "Zhang, Wei" 的姓氏解析成 "wei"，使同一篇
    # 论文在不同库里的去重键不同（只能靠模糊兜底，标题有差异就漏合并）。
    if "," in name:
        family = name.split(",", 1)[0].strip()
        if family:
            return family.lower()
    if all("\u4e00" <= ch <= "\u9fff" for ch in name if ch.isalpha()) and name:
        # 中文名取前两个汉字：先把空格去掉，「张 三」与「张三」必须得到同一个姓。
        han = "".join(ch for ch in name if ch.isalpha())
        return han[:2]
    parts = name.replace(",", " ").split()
    return parts[-1].lower() if parts else ""


def dedup_key(rec) -> str:
    """去重键：DOI 优先，其次「归一标题 + 首作者姓 + 年份」。"""
    doi = normalize_doi(rec.doi)
    if doi:
        return f"doi:{doi}"
    title = normalize_title(rec.title)
    if title:
        surname = first_author_surname(rec.authors)
        year = rec.year or ""
        return f"tsu:{title}|{surname}|{year}"
    return f"raw:{rec.source}:{rec.id}"


_ARXIV_ID = re.compile(r"^(?:\d{4}\.\d{4,5}|[a-z-]+/\d{7})$")
_OPENALEX_ID = re.compile(r"^W\d+$")


def normalize_arxiv_id(s) -> str:
    """arXiv ID 归一化：去 URL 前缀、去版本号、去 .pdf、小写。"""
    if not isinstance(s, str) or not s.strip():
        return ""
    a = s.strip()
    for prefix in ("https://arxiv.org/abs/", "http://arxiv.org/abs/",
                   "https://arxiv.org/pdf/", "http://arxiv.org/pdf/",
                   "arxiv:"):
        if a.lower().startswith(prefix):
            a = a[len(prefix):]
            break
    a = a.lower().removesuffix(".pdf")
    a = re.sub(r"v\d+$", "", a)
    return a if _ARXIV_ID.fullmatch(a) else ""


def cross_ids(rec) -> set[str]:
    """跨源标识符集合（arxiv / pmid / openalex），用于精确键之外的合并。

    优先读 connector 写入的 extra["ids"]；对 arXiv / Europe PMC / OpenAlex
    三个源补充原生 id 兜底，保证旧数据或未写 extra 的记录也能参与。
    DOI 不在此列——它已是 dedup_key 的一级键，且冲突守卫另行处理。
    """
    out: set[str] = set()
    extra = rec.extra if isinstance(rec.extra, dict) else {}
    ids = extra.get("ids")
    if isinstance(ids, dict):
        ax = normalize_arxiv_id(ids.get("arxiv"))
        if ax:
            out.add(f"arxiv:{ax}")
        pm = re.sub(r"\D", "", str(ids.get("pmid") or ""))
        if pm:
            out.add(f"pmid:{pm}")
        oa = str(ids.get("openalex") or "").strip()
        if _OPENALEX_ID.fullmatch(oa):
            out.add(f"openalex:{oa}")
    if rec.source == "arxiv":
        ax = normalize_arxiv_id(rec.id)
        if ax:
            out.add(f"arxiv:{ax}")
    elif rec.source == "europepmc" and str(rec.id).isdigit():
        out.add(f"pmid:{rec.id}")
    elif rec.source == "openalex" and _OPENALEX_ID.fullmatch(str(rec.id)):
        out.add(f"openalex:{rec.id}")
    return out
