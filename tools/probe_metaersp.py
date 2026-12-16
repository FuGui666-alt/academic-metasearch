"""探测皖西学院电子资源导航（超星 ersp）公开接口。

只做只读探测：
1. 取服务器时间戳
2. 复现前端 sign 算法（nonce + SHA256 链密钥流 + 循环左移 + 累加混淆 + base64）
3. getByDomainCode 换取机构信息（libraryCode）
4. 带 libraryCode 拉取本校数据库导航列表

用法: python tools/probe_metaersp.py [关键词]
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.request

BASE = "https://wxc.metaersp.cn"
DOMAIN_CODE = "wxc"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) academic-metasearch-probe"


def _req(path: str, data: dict | None = None, headers: dict | None = None) -> dict:
    url = BASE + path
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, method="POST" if body is not None else "GET")
    req.add_header("User-Agent", UA)
    req.add_header("Referer", BASE + "/databaseList")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def sign_payload(payload: str) -> str:
    """复现前端 t4()：16 字节随机 nonce，SHA256 链生成密钥流异或，
    逐字节循环左移 (3i+1)%8，再前向累加混淆，base64(nonce+data)。"""
    nonce = os.urandom(16)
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
        a[i] = ((a[i] << r) | (a[i] >> (8 - r))) & 255 if r else a[i]
    for i in range(len(a) - 1):
        a[i] = (a[i] + a[i + 1] + i) & 255
    return base64.b64encode(bytes(nonce) + bytes(a)).decode()


def main() -> None:
    ts = _req("/metaapi/meta-basics-login/edge/time/v1.5/timestamp")
    print("timestamp resp:", json.dumps(ts, ensure_ascii=False)[:200])
    d = ts.get("data")
    server_time = int(d["timestamp"] if isinstance(d, dict) else d)

    sign = sign_payload(json.dumps({"code": DOMAIN_CODE, "time": server_time}, separators=(",", ":")))
    lib = _req("/metaapi/meta-core-tenant/edge/librarySite/v1.5/getByDomainCode", {"sign": sign})
    print("library resp:", json.dumps(lib, ensure_ascii=False)[:800])
    data = lib.get("data") or {}
    code = str(data.get("libraryCode") or "")
    if not code:
        print("!! 未拿到 libraryCode")
        return
    print("libraryCode =", code, " libraryName =", data.get("libraryName"))

    hdr = {"libraryCode": code}
    lst = _req(
        "/metaapi/meta-bc-resource/edge/ldb/v1.5/getPortalDatabaseRecommendVo",
        {"currentPage": 1, "pageSize": 10},
        hdr,
    )
    out = json.dumps(lst, ensure_ascii=False)
    print("recommend list (first 3000):", out[:3000])

    kw = sys.argv[1] if len(sys.argv) > 1 else "知网"
    sr = _req(
        "/metaapi/meta-bc-resource/edge/ldb/v1.5/getPortalSearchList",
        {"searchName": kw, "searchKeyWord": "databaseName"},
        hdr,
    )
    print(f"search '{kw}' (first 2000):", json.dumps(sr, ensure_ascii=False)[:2000])


if __name__ == "__main__":
    main()