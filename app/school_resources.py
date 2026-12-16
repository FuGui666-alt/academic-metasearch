"""学校图书馆电子资源导航（超星 ersp）只读客户端。

学校导航站（如 https://wxc.metaersp.cn/databaseList）本身不是文献检索
引擎，而是「学校已购数据库清单 + 入口」。本模块调用该站前端所用的同一
组公开接口（无需登录、无需 key），把清单拉下来供前端「学校资源」面板
展示与直达跳转。只做只读列表，不抓取任何数据库内容、不绕过登录。

配置（二选一，均未配置时功能关闭）：
  1. 显式指定：SCHOOL_ERSP_BASE=https://wxc.metaersp.cn
               SCHOOL_ERSP_CODE=wxc
  2. 从 SCHOOL_LIBRARY_URL 自动推导：形如
     https://{code}.metaersp.cn/... 时取 {code} 与站点基址。

接口与签名算法来自该站公开前端 JS（index-*.js）的逆向核对，
联调记录见 tools/probe_metaersp.py。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import time
from urllib.parse import urlparse

from .cache import TTLCache
from .connectors.base import get_shared_client, school_library_url

# 机构信息变化极慢，缓存 24h；数据库清单缓存 1h（学校可能增订/停订）
LIBRARY_CACHE = TTLCache(maxsize=8, ttl=86400.0)
RESOURCES_CACHE = TTLCache(maxsize=8, ttl=3600.0)
_FETCH_LOCK = asyncio.Lock()

NONCE_LEN = 16


class SchoolResourcesError(RuntimeError):
    """上游导航站不可达 / 返回异常。"""


def ersp_config() -> tuple[str, str] | None:
    """返回 (基址, 域名码)；未配置或格式不合法时返回 None（功能关闭）。"""
    base = os.environ.get("SCHOOL_ERSP_BASE", "").strip().rstrip("/")
    code = os.environ.get("SCHOOL_ERSP_CODE", "").strip()
    if base and code:
        p = urlparse(base)
        if p.scheme in {"http", "https"} and p.netloc and re.fullmatch(r"[a-z0-9-]+", code):
            return base, code
        return None
    # 从 SCHOOL_LIBRARY_URL 推导：https://{code}.metaersp.cn/...
    lib = school_library_url()
    m = re.match(r"^(https?://([a-z0-9-]+)\.metaersp\.cn)(?:/|$)", lib)
    if m:
        return m.group(1), m.group(2)
    return None


def sign_payload(payload: str) -> str:
    """复现前端 t4()：16 字节随机 nonce，SHA256 链生成密钥流异或，
    逐字节循环左移 (3i+1)%8，再前向累加混淆，base64(nonce+data)。

    这是公开页面自身的请求签名（防君子不防小人），不是访问控制：
    接口本身匿名可用，签名仅用于换取机构信息。
    """
    nonce = os.urandom(NONCE_LEN)
    a = bytearray(payload.encode("utf-8"))
    ks = b""
    h = nonce
    while len(ks) < len(a):
        h = hashlib.sha256(h).digest()
        ks += h
    for i in range(len(a)):
        a[i] ^= ks[i]
    for i in range(len(a)):
        r = (i * 3 + 1) % 8
        if r:
            a[i] = ((a[i] << r) | (a[i] >> (8 - r))) & 255
    for i in range(len(a) - 1):
        a[i] = (a[i] + a[i + 1] + i) & 255
    return base64.b64encode(bytes(nonce) + bytes(a)).decode()


def _http_url(u) -> str:
    s = str(u or "").strip()
    if not s:
        return ""
    if re.match(r"^https?://", s, re.IGNORECASE):
        return s
    # 学校录入数据有两类常见笔误（2026-12-16 联调实测 8 条）：
    # 1) 协议拼错 httpps:// → 纠正为 https://
    if re.match(r"^httpps://", s, re.IGNORECASE):
        return "https://" + s[len("httpps://"):]
    # 2) 裸域名缺协议（如 www.oxfordjournals.org）→ 按浏览器惯例补 https
    if " " not in s and re.match(r"^[a-z0-9][a-z0-9.-]*\.[a-z]{2,}(?:[/:?#]|$)", s, re.IGNORECASE):
        return "https://" + s
    return ""


def normalize_entry(raw: dict, category: str = "") -> dict | None:
    """把导航站原始条目归一化为前端展示所需的最小字段。

    名称优先 customName（学校自定义名，如「*中国知网」）；
    链接优先 pcWebsite（display=true 时），退回 databaseUrl；
    两者都不是合法 http(s) 时丢弃该条（宁缺毋滥，不出假链接）。
    标签兼容两种接口的字段名：hotIconList / styleVoList。
    """
    if not isinstance(raw, dict):
        return None
    if raw.get("logicDelete") or raw.get("useStatus") not in (None, 1):
        return None
    if raw.get("suspensionExplain"):
        return None  # 学校已标注停用的资源不再展示
    name = str(raw.get("customName") or raw.get("databaseName") or "").strip()
    if not name:
        return None
    pc = raw.get("pcWebsite") or {}
    url = ""
    if isinstance(pc, dict) and pc.get("display"):
        url = _http_url(pc.get("url"))
    if not url:
        url = _http_url(raw.get("databaseUrl"))
    if not url:
        return None
    tags = []
    for t in (raw.get("hotIconList") or raw.get("styleVoList") or []):
        if isinstance(t, dict) and t.get("name"):
            tags.append(str(t["name"]))
    return {
        "name": name,
        "url": url,
        "tags": tags,
        "logo": _http_url(raw.get("logo")),
        "category": category,
    }


def filter_resources(resources: list[dict], kw: str = "", tag: str = "") -> list[dict]:
    """关键词（名称子串，忽略大小写）+ 标签精确过滤。"""
    k = kw.strip().lower()
    out = []
    for r in resources:
        if k and k not in r["name"].lower():
            continue
        if tag and tag not in r.get("tags", []):
            continue
        out.append(r)
    return out


class SchoolResources:
    """拉取并缓存学校数据库清单。所有请求只读、匿名。"""

    def __init__(self, base: str, code: str, client=None):
        self.base = base.rstrip("/")
        self.code = code
        self.client = client or get_shared_client()

    async def _request(self, method: str, path: str, data: dict | None = None,
                       headers: dict | None = None) -> dict:
        h = {"Referer": self.base + "/databaseList", **(headers or {})}
        try:
            if method == "GET":
                resp = await self.client.get(self.base + path, headers=h, timeout=15.0)
            else:
                resp = await self.client.post(
                    self.base + path,
                    content=json.dumps(data or {}, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                    headers={**h, "Content-Type": "application/json"},
                    timeout=15.0,
                )
            resp.raise_for_status()
            body = resp.json()
        except Exception as e:
            raise SchoolResourcesError(f"导航站请求失败：{type(e).__name__}") from e
        if not isinstance(body, dict) or not body.get("flag"):
            msg = str(body.get("message") or "返回异常") if isinstance(body, dict) else "返回异常"
            raise SchoolResourcesError(f"导航站接口报错：{msg}")
        return body

    async def resolve_library(self) -> dict:
        """域名码 → 机构信息（libraryCode / libraryName），缓存 24h。"""
        key = TTLCache.make_key(self.base, self.code)
        hit = LIBRARY_CACHE.get(key)
        if hit:
            return hit
        ts = await self._request("GET", "/metaapi/meta-basics-login/edge/time/v1.5/timestamp")
        d = ts.get("data")
        server_time = int(d["timestamp"] if isinstance(d, dict) else d)
        sign = sign_payload(json.dumps({"code": self.code, "time": server_time}, separators=(",", ":")))
        lib = await self._request(
            "POST", "/metaapi/meta-core-tenant/edge/librarySite/v1.5/getByDomainCode",
            {"sign": sign},
        )
        data = lib.get("data") or {}
        code = str(data.get("libraryCode") or "")
        if not code:
            raise SchoolResourcesError("未能解析学校机构码（域名码可能不正确）")
        info = {"libraryCode": code, "libraryName": str(data.get("libraryName") or "")}
        LIBRARY_CACHE.set(key, info)
        return info

    async def fetch(self) -> dict:
        """拉取完整数据库清单，缓存 1h。并发请求共享一次拉取。

        用导航页渲染分类清单的 portalLdbguideList（一次返回全量、稳定）。
        不用 getPortalDatabaseRecommendVo：实测其分页集合每次请求都在变
        （随机推荐位，两次拉取相差 20+ 条），会静默漏资源。
        """
        key = TTLCache.make_key(self.base, self.code)
        hit = RESOURCES_CACHE.get(key)
        if hit:
            return hit
        async with _FETCH_LOCK:
            hit = RESOURCES_CACHE.get(key)
            if hit:
                return hit
            lib = await self.resolve_library()
            headers = {"libraryCode": lib["libraryCode"]}
            body = await self._request(
                "POST", "/metaapi/meta-bc-resource/edge/ldb/v1.5/portalLdbguideList",
                {}, headers,
            )
            blocks = body.get("data") or []
            if not isinstance(blocks, list):
                raise SchoolResourcesError("导航站清单结构异常")
            resources: list[dict] = []
            seen: set[tuple[str, str]] = set()

            def add(raw, category: str) -> None:
                item = normalize_entry(raw, category)
                if item:
                    dedup_key = (item["name"], item["url"])
                    if dedup_key not in seen:
                        seen.add(dedup_key)
                        resources.append(item)
                if isinstance(raw, dict):
                    for child in raw.get("childDatabaseList") or []:
                        add(child, category)

            for block in blocks:
                if not isinstance(block, dict):
                    continue
                for tag_set in block.get("tagSet") or []:
                    if not isinstance(tag_set, dict):
                        continue
                    category = str(tag_set.get("customTagName") or "")
                    for raw in tag_set.get("portalGuideVoList") or []:
                        add(raw, category)

            if not resources:
                raise SchoolResourcesError("导航站返回了空清单")
            result = {
                "library_name": lib["libraryName"],
                "library_code": lib["libraryCode"],
                "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "resources": resources,
            }
            RESOURCES_CACHE.set(key, result)
            return result