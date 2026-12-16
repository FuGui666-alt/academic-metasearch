"""一次性诊断：完整浏览器头是否仍被知网风控拦截；学校镜像站是否可达。

2026-12-16 校园网实测结论：
- 补全 sec-ch-ua/Sec-Fetch 等整套浏览器头仍被重定向到滑块验证页
  （verify/home?captchaType=blockPuzzle）——风控认 TLS 指纹/JS 环境，不认请求头。
- 学校镜像 http://211.70.160.151/kns55/ 可达（老版 kns55 平台），
  但连接不稳、结果异步加载；经用户决定不做镜像兜底，保持浏览器跳转流程。
"""
import asyncio

import httpx

FULL = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "sec-ch-ua": '"Not/A)Brand";v="8", "Chromium";v="126", "Google Chrome";v="126"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


async def main():
    async with httpx.AsyncClient(headers=FULL, timeout=20, follow_redirects=True) as c:
        r = await c.get("https://kns.cnki.net/kns8s/defaultresult/index")
        print("full-headers GET:", r.status_code, str(r.url)[:90])
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
        try:
            r = await c.get("http://211.70.160.151/kns55/")
            print("mirror GET:", r.status_code, str(r.url)[:90], "len:", len(r.text))
        except httpx.HTTPError as e:
            print("mirror FAIL:", type(e).__name__)


asyncio.run(main())