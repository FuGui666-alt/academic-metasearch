"""校园网内知网（CNKI）单次检索与单篇下载。

实现来源
--------
检索与下载流程改写自 ShZhao27208/Aut_Sci_Write 的
``skills/sci-download/cnki_download.py``（MIT License），原实现基于
requests + BeautifulSoup 的同步写法；本文件改为 httpx 异步实现，
并把结果映射成本项目的 ``PaperRecord`` 模型。原始版权声明保留在
仓库根目录的 ``THIRD_PARTY_NOTICES.md``。

硬限制（改动本文件时请勿放宽）
------------------------------
1. 只请求第 1 页，每页不超过 ``MAX_PAGE_SIZE`` 条；不翻页、不并发、不自动重试。
2. 检索与下载是两个独立动作；下载必须由调用方显式指定条目，检索不会顺带下载。
3. 会话 Cookie 只存在于单次调用创建的 ``httpx.AsyncClient`` 内存中，
   调用结束即随对象丢弃；不写盘、不导出、不进日志。
4. 遇到登录页、验证码页、机构授权缺失时立即停止，返回可点击的深链，
   由用户在自己的浏览器里完成；本模块不绕过、不重试、不打码。
5. 下载结果必须通过文件头魔数校验，不通过则不落盘。

校园网前提
----------
本模块依赖调用方所在网络已处于学校出口 IP（机构授权）内。校外网络下
知网会返回登录页，此时本模块按第 4 条降级为返回 CARSI 入口链接。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx

from ..connectors.base import school_library_url
from ..models import PaperRecord

CNKI_BASE = "https://kns.cnki.net"
CNKI_SEARCH_PAGE = f"{CNKI_BASE}/kns8s/defaultresult/index"
CNKI_SEARCH_API = f"{CNKI_BASE}/kns8s/brief/grid"
CNKI_CARSI = "https://fsso.cnki.net/"

# 单页硬上限：即使调用方传入更大的 limit 也会被压回这个值。
MAX_PAGE_SIZE = 20

# 跨库检索范围代码（期刊/学位论文/会议/报纸等总库）。
DEFAULT_KUAKUCODE = (
    "YSTT4HG0,LSTPFY1C,JUP3MUPD,MPMFIG1A,EMRPGLPA,WQ0UVIAA,"
    "BLZOG7CK,PWFIRAGL,NN3FJMUV,NLBO1Z6R"
)
DEFAULT_PRODUCTSTR = (
    "YSTT4HG0,LSTPFY1C,RMJLXHZ3,JQIRZIYA,JUP3MUPD,1UR4K4HZ,BPBAFJ5S,"
    "R79MZMCB,MPMFIG1A,EMRPGLPA,J708GVCE,ML4DRIDX,WQ0UVIAA,NB3BWEHK,"
    "XVLO76FD,HR1YT1Z9,BLZOG7CK,PWFIRAGL,NN3FJMUV,NLBO1Z6R,"
)

# 知网对非浏览器 UA 会直接拒绝，这里使用与主流桌面浏览器一致的 UA。
# 请求本身仍然来自用户自己的校园网出口与本人会话。
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
BASE_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

REQUEST_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
DOWNLOAD_TIMEOUT = httpx.Timeout(90.0, connect=10.0)

# 下载文件最小体积：低于此值几乎必然是错误页而非正文。
MIN_FILE_BYTES = 10_000

_YEAR_RE = re.compile(r"(1[89]\d{2}|20\d{2})")
_FILENAME_RE = re.compile(r"[?&](?:filename|FileName)=([^&]+)", re.IGNORECASE)
_DBCODE_RE = re.compile(r"[?&](?:dbcode|dbname)=([^&]+)", re.IGNORECASE)
_UNSAFE_NAME_RE = re.compile(r"[^\w\-.]")

# 登录 / 验证码 / 风控页的特征串。命中任一即视为被拦截。
_BLOCK_MARKERS = (
    "fsso.cnki.net",
    "captcha",
    "验证码",
    "请登录",
    "用户登录",
    "login.aspx",
    "risk",
    "访问过于频繁",
)


def _clamp_limit(limit: int) -> int:
    try:
        n = int(limit)
    except (TypeError, ValueError):
        return MAX_PAGE_SIZE
    return max(1, min(n, MAX_PAGE_SIZE))


def detect_block(html: str, final_url: str = "") -> str | None:
    """判断响应是否为登录/验证码/风控页；是则返回原因，否则返回 None。"""
    lowered_url = (final_url or "").lower()
    if any(k in lowered_url for k in ("fsso", "login", "cas", "captcha")):
        return "被重定向到登录或验证页"
    head = (html or "")[:4000]
    lowered = head.lower()
    for marker in _BLOCK_MARKERS:
        if marker.lower() in lowered:
            return f"响应包含拦截特征：{marker}"
    return None


def parse_search_html(html: str) -> list[PaperRecord]:
    """把知网检索结果页 HTML 解析成 PaperRecord 列表（纯函数，不联网）。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    rows = soup.select("table.result-table-list tbody tr")
    if not rows:
        rows = soup.select(".result-table-list tr.odd, .result-table-list tr.even")

    records: list[PaperRecord] = []
    for row in rows:
        title_tag = row.select_one("td.name a.fz14") or row.select_one("td.name a")
        if not title_tag:
            continue
        title = title_tag.get_text(strip=True)
        if not title:
            continue

        href = title_tag.get("href", "") or ""
        if href and not href.startswith("http"):
            href = f"{CNKI_BASE}{href}"

        author_tag = row.select_one("td.author")
        authors: list[str] = []
        if author_tag:
            for a_tag in author_tag.select("a"):
                name = a_tag.get_text(strip=True)
                if name:
                    authors.append(name)
            if not authors:
                raw = author_tag.get_text(strip=True)
                authors = [p.strip() for p in re.split(r"[;；,，]", raw) if p.strip()]

        source_tag = row.select_one("td.source a") or row.select_one("td.source")
        venue = source_tag.get_text(strip=True) if source_tag else ""

        year: int | None = None
        date_tag = row.select_one("td.date")
        if date_tag:
            m = _YEAR_RE.search(date_tag.get_text(strip=True))
            if m:
                year = int(m.group(1))

        filename = ""
        m = _FILENAME_RE.search(href)
        if m:
            filename = m.group(1)
        m = _DBCODE_RE.search(href)
        dbcode = m.group(1) if m else "CJFD"

        records.append(
            PaperRecord(
                source="cnki",
                title=title,
                id=filename or href,
                authors=authors,
                year=year,
                venue=venue or None,
                landing_url=href or None,
                rank=len(records) + 1,
                extra={
                    "filename": filename,
                    "dbcode": dbcode,
                    "access": "campus",
                    "index": len(records) + 1,
                },
            )
        )
    return records


def find_download_url(html: str) -> str | None:
    """从文献详情页 HTML 中找出全文下载链接（纯函数，不联网）。

    优先 PDF，其次 CAJ；找不到返回 None，不猜测、不拼接。
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")

    def usable(href: str) -> bool:
        return bool(href) and not href.startswith("javascript") and "ai.cnki.net" not in href

    def absolute(href: str) -> str:
        return f"{CNKI_BASE}{href}" if href.startswith("/") else href

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "bar.cnki.net" in href and "order" in href and "pdf" in a.get_text(strip=True).lower():
            return href

    pdf_link = soup.select_one("a#pdfDown, a.btn-dlpdf")
    if pdf_link:
        href = pdf_link.get("href", "")
        if usable(href):
            return absolute(href)

    for a in soup.select(".operate-btn a[href]"):
        href = a.get("href", "")
        if "pdf" in a.get_text(strip=True).lower() and usable(href):
            return absolute(href)

    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "bar.cnki.net" in href and "order" in href and "caj" in a.get_text(strip=True).lower():
            return href

    caj_link = soup.select_one("a#cajDown")
    if caj_link:
        href = caj_link.get("href", "")
        if usable(href):
            return absolute(href)

    return None


def validate_fulltext(content: bytes) -> str | None:
    """校验下载内容是否为 PDF 或 CAJ；通过返回格式名，否则返回 None。"""
    if not content or len(content) < MIN_FILE_BYTES:
        return None
    if content[:5] == b"%PDF-":
        return "PDF"
    if content[:4] in (b"CAJ-", b"\xc8\xaf\xc8\xaf"):
        return "CAJ"
    return None


def safe_output_path(target_dir: Path, filename: str, ext: str) -> Path | None:
    """把知网 filename 变成目标目录内的安全文件名；越界返回 None。"""
    stem = _UNSAFE_NAME_RE.sub("_", (filename or "paper")[:80]) or "paper"
    candidate = (target_dir / f"cnki_{stem}{ext}").resolve()
    try:
        candidate.relative_to(target_dir.resolve())
    except ValueError:
        return None
    return candidate


def _is_cnki_url(url: str) -> bool:
    """只接受知网自有域名下的地址。

    下载链接来自详情页内容，属于不可信输入；不校验就等于允许页面
    诱导本进程去请求任意地址（含本机内网地址）。
    """
    from urllib.parse import urlparse

    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host == "cnki.net" or host.endswith(".cnki.net")


def _fallback_links(query: str) -> dict[str, str]:
    """被拦截或不在校园网时，给用户可点击的继续检索入口。"""
    from ..connectors.cnki_links import cnki_search_url

    links = {"cnki_search": cnki_search_url(query), "carsi": CNKI_CARSI}
    school = school_library_url()
    if school:
        links["school"] = school
    return links


def _build_query_json(keyword: str) -> str:
    import json

    return json.dumps(
        {
            "Platform": "NZKPT",
            "Resource": "CROSSDB",
            "Classid": "WD0FTY92",
            "Products": "",
            "QNode": {
                "QGroup": [
                    {
                        "Key": "Subject",
                        "Title": "",
                        "Logic": 0,
                        "Items": [
                            {
                                "Field": "SU",
                                "Value": keyword,
                                "Operator": "TOPRANK",
                                "Logic": 0,
                                "Title": "主题",
                            }
                        ],
                        "ChildItems": [],
                    }
                ]
            },
            "ExScope": 1,
            "SearchType": 2,
            "Rlang": "CHINESE",
            "KuaKuCode": DEFAULT_KUAKUCODE,
            "Expands": {},
            "View": "changeDBCh",
            "SearchFrom": 1,
        },
        ensure_ascii=False,
    )


async def search(query: str, limit: int = MAX_PAGE_SIZE) -> dict[str, Any]:
    """在知网做一次主题检索，只取第 1 页。

    返回结构固定为 ``{ok, query, count, results, error, links}``；
    无论成功失败都带 ``links``，便于调用方把继续检索的入口交给用户。
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "query": "", "count": 0, "results": [], "error": "检索词不能为空", "links": {}}

    q = q[:300]
    page_size = _clamp_limit(limit)
    links = _fallback_links(q)

    post_data = {
        "boolSearch": "true",
        "QueryJson": _build_query_json(q),
        "pageNum": "1",
        "pageSize": str(page_size),
        "dstyle": "listmode",
        "boolSortSearch": "false",
        "productStr": DEFAULT_PRODUCTSTR,
        "aside": f"(主题：{q})",
        "searchFrom": "资源范围：总库",
        "subject": "",
        "turnpage": "",
        "language": "CHS",
        "uniplatform": "NZKPT",
        "CurPage": "1",
    }
    headers = {
        **BASE_HEADERS,
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Referer": CNKI_SEARCH_PAGE,
        "X-Requested-With": "XMLHttpRequest",
    }

    try:
        async with httpx.AsyncClient(
            headers=BASE_HEADERS, timeout=REQUEST_TIMEOUT, follow_redirects=True
        ) as client:
            # 第 1 次请求：建立会话，校园网内会自动获得机构授权 Cookie。
            # 若风控直接返回验证页，按硬限制第 4 条立即停止，不发第 2 次请求。
            first = await client.get(CNKI_SEARCH_PAGE)
            first_block = detect_block(first.text, str(first.url))
            if first_block:
                return {
                    "ok": False,
                    "query": q,
                    "count": 0,
                    "results": [],
                    "error": (
                        f"{first_block}；知网要求在你的浏览器里完成验证"
                        "（校园网内程序请求也可能被风控拦截），请点下方链接检索"
                    ),
                    "links": links,
                }
            # 第 2 次请求：检索接口，只取第 1 页。
            resp = await client.post(CNKI_SEARCH_API, data=post_data, headers=headers)
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "query": q,
            "count": 0,
            "results": [],
            "error": f"网络请求失败：{type(exc).__name__}",
            "links": links,
        }

    if resp.status_code != 200:
        body_head = (resp.text or "")[:2000].lower()
        if "verify" in body_head or "captcha" in body_head:
            err = (
                "知网风控要求浏览器滑块验证（程序请求不被接受，校园网内也一样）；"
                "请点下方链接在你自己的浏览器里检索"
            )
        else:
            err = f"知网返回 HTTP {resp.status_code}"
        return {
            "ok": False,
            "query": q,
            "count": 0,
            "results": [],
            "error": err,
            "links": links,
        }

    block = detect_block(resp.text, str(resp.url))
    if block:
        return {
            "ok": False,
            "query": q,
            "count": 0,
            "results": [],
            "error": f"{block}；可能不在校园网内，或需要人工完成验证",
            "links": links,
        }

    records = parse_search_html(resp.text)[:page_size]
    if not records:
        return {
            "ok": False,
            "query": q,
            "count": 0,
            "results": [],
            "error": "未解析到结果（可能无匹配文献，或结果页结构已变化）",
            "links": links,
        }

    return {
        "ok": True,
        "query": q,
        "count": len(records),
        "results": [
            {
                "index": r.extra.get("index"),
                "title": r.title,
                "authors": r.authors,
                "venue": r.venue,
                "year": r.year,
                "url": r.landing_url,
                "filename": r.extra.get("filename"),
                "dbcode": r.extra.get("dbcode"),
            }
            for r in records
        ],
        "error": None,
        "links": links,
    }


async def download(
    detail_url: str,
    filename: str = "",
    dbcode: str = "CJFD",
    output_dir: str | None = None,
) -> dict[str, Any]:
    """下载单篇知网全文。

    ``detail_url`` 必须是检索结果给出的详情页地址；不接受任意地址拼接，
    避免把用户输入直接变成请求目标。
    """
    url = (detail_url or "").strip()
    if not url.startswith(f"{CNKI_BASE}/"):
        return {"ok": False, "error": "detail_url 必须是 kns.cnki.net 下的详情页地址"}
    if not _is_cnki_url(url):
        return {"ok": False, "error": "detail_url 必须使用 https 协议"}

    target_dir = Path(output_dir).expanduser() if output_dir else Path.home() / "Downloads" / "cnki"
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "error": f"无法创建输出目录：{type(exc).__name__}"}

    headers = {**BASE_HEADERS, "Referer": url}
    try:
        async with httpx.AsyncClient(
            headers=BASE_HEADERS, timeout=DOWNLOAD_TIMEOUT, follow_redirects=True
        ) as client:
            resp = await client.get(url)
            block = detect_block(resp.text, str(resp.url))
            if resp.status_code != 200 or block:
                return {
                    "ok": False,
                    "error": block or f"详情页返回 HTTP {resp.status_code}",
                    "links": {"carsi": CNKI_CARSI},
                }

            file_url = find_download_url(resp.text)
            if not file_url:
                return {"ok": False, "error": "详情页未找到全文下载链接", "links": {"detail": url}}
            if not _is_cnki_url(file_url):
                return {
                    "ok": False,
                    "error": "详情页给出的下载链接不在知网域名下，已拒绝请求",
                    "links": {"detail": url},
                }

            file_resp = await client.get(file_url, headers={**headers, "Referer": url})
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"网络请求失败：{type(exc).__name__}"}

    fmt = validate_fulltext(file_resp.content)
    if fmt is None:
        return {
            "ok": False,
            "error": "下载内容不是有效的 PDF 或 CAJ，已丢弃，未写盘",
            "links": {"detail": url},
        }

    out = safe_output_path(target_dir, filename or "paper", ".pdf" if fmt == "PDF" else ".caj")
    if out is None:
        return {"ok": False, "error": "输出路径越界，已拒绝写入"}

    try:
        out.write_bytes(file_resp.content)
    except OSError as exc:
        return {"ok": False, "error": f"写入文件失败：{type(exc).__name__}"}

    return {
        "ok": True,
        "format": fmt,
        "file": str(out),
        "size_bytes": len(file_resp.content),
        "source": "cnki",
    }
