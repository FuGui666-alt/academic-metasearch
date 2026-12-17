"""FastAPI 应用入口。"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    Response,
    StreamingResponse,
)
from starlette.datastructures import MutableHeaders

from . import __version__
from .aggregator import Aggregator
from .bibliography_api import router as bibliography_router
from .connectors import REGISTRY
from .redact import redact_secrets

if getattr(sys, "frozen", False):
    # PyInstaller 便携版（onedir）：web 静态文件随包解到 _MEIPASS 下
    ROOT = Path(sys._MEIPASS)
    WEB = ROOT / "web"
else:
    ROOT = Path(__file__).resolve().parent
    WEB = ROOT.parent / "web"


@asynccontextmanager
async def lifespan(_: FastAPI):
    # 服务关闭时释放共享 httpx 连接池（N2）
    from .connectors.base import close_shared_client, get_shared_client

    get_shared_client()
    yield
    await close_shared_client()


app = FastAPI(title="学术元搜索", version=__version__, lifespan=lifespan)
app.include_router(bibliography_router)
aggregator = Aggregator(timeout=15.0)

# SSE 心跳间隔（秒）：慢源（OpenAIRE）返回前的空窗期发注释行保活
SSE_HEARTBEAT_SECONDS = 10.0


class SecurityHeadersMiddleware:
    """给所有 HTTP 响应补安全头。

    刻意写成纯 ASGI 中间件而不是 `@app.middleware("http")`：
    后者基于 BaseHTTPMiddleware，会给流式响应再加一层包装，历史上
    出现过 SSE 被推迟/缓冲的问题。这里只在 response.start 阶段改头，
    不碰 body，不影响 /api/search/stream 的逐条推送。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for key, value in SECURITY_HEADERS.items():
                    headers.setdefault(key, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}

app.add_middleware(SecurityHeadersMiddleware)

@app.get("/", response_class=HTMLResponse)
async def index():
    return (WEB / "index.html").read_text(encoding="utf-8")


@app.get("/static/{filename}")
async def static_file(filename: str):
    """静态文件：自带禁缓存头，避免改了前端还要手动清浏览器缓存。

    只允许白名单文件，防目录穿越。
    """
    allowed = {"app.js", "style.css"}
    if filename not in allowed:
        raise HTTPException(status_code=404, detail="Not found")

    path = WEB / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")

    media = "text/javascript" if filename.endswith(".js") else "text/css"
    content = path.read_bytes()
    return Response(
        content=content,
        media_type=f"{media}; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.get("/api/sources")
async def api_sources():
    from .aggregator import source_health

    health = source_health()
    return {
        "sources": [
            {
                "name": c.name,
                "label": c.label,
                "entity_type": c.entity_type,
                "enabled": c.enabled,
                "last_success_at": health.get(c.name, {}).get("last_success_at"),
            }
            for c in REGISTRY.values()
        ]
    }


@app.get("/api/search")
async def api_search(
    q: str = Query(..., min_length=1, max_length=300, description="检索词"),
    limit: int = Query(20, ge=1, le=50, description="每个数据源返回条数"),
    sources: str | None = Query(None, description="逗号分隔的数据源名，省略则全部"),
    oa: bool = Query(False, description="是否用 Unpaywall 标注开放获取（会增加耗时）"),
    dedup: str = Query("strict", pattern="^(strict|work)$",
                       description="去重策略：strict 严格（默认）/ work 作品级聚类"),
    rank: str = Query("score", pattern="^(score|rrf)$",
                      description="排序方法：score 相关度+多源加成（默认）/ rrf 排名融合"),
):
    query = q.strip()
    if not query:
        raise HTTPException(status_code=400, detail="检索词不能为空")

    src_list = [s.strip() for s in sources.split(",") if s.strip()] if sources is not None else None

    outcome = await aggregator.search(
        query, limit_per_source=limit, sources=src_list, enrich_oa=oa,
        dedup_policy=dedup, rank_method=rank,
    )

    return JSONResponse(
        {
            "query": outcome.query,
            "elapsed_ms": outcome.elapsed_ms,
            "total": len(outcome.results),
            "enriched": outcome.enriched,
            "run_id": outcome.run_id,
            "sources": [
                {
                    "name": s.name,
                    "label": s.label,
                    "ok": s.ok,
                    "count": s.count,
                    "elapsed_ms": s.elapsed_ms,
                    "error": s.error,
                    "skipped": s.skipped,
                    "http_status": s.http_status,
                    "error_class": s.error_class,
                    "attempts": s.attempts,
                }
                for s in outcome.sources
            ],
            "results": [m.to_dict() for m in outcome.results],
        }
    )


@app.get("/api/search/stream")
async def api_search_stream(
    q: str = Query(..., min_length=1, max_length=300, description="检索词"),
    limit: int = Query(20, ge=1, le=50, description="每个数据源返回条数"),
    sources: str | None = Query(None, description="逗号分隔的数据源名，省略则全部"),
    oa: bool = Query(True, description="是否用 Unpaywall 标注开放获取全文"),
    dedup: str = Query("strict", pattern="^(strict|work)$",
                       description="去重策略：strict 严格（默认）/ work 作品级聚类"),
    rank: str = Query("score", pattern="^(score|rrf)$",
                      description="排序方法：score 相关度+多源加成（默认）/ rrf 排名融合"),
):
    """SSE 流式检索：哪个源先回来就先推结果，前端渐进渲染。"""
    query = q.strip()
    if not query:
        raise HTTPException(status_code=400, detail="检索词不能为空")

    src_list = [s.strip() for s in sources.split(",") if s.strip()] if sources is not None else None

    async def event_gen():
        # 用「生产者任务 + 队列」代替直接 await 源生成器：源可能 20~30s
        # 才回（OpenAIRE 实测），期间连接上一个字节都没有，nginx/公司代理
        # 会按空闲超时掐断。队列超时就发一行 SSE 注释心跳（浏览器忽略）。
        queue: asyncio.Queue = asyncio.Queue()

        async def produce():
            try:
                async for ev in aggregator.search_stream(
                    query, limit_per_source=limit, sources=src_list, enrich_oa=oa,
                    dedup_policy=dedup, rank_method=rank,
                ):
                    await queue.put(("event", ev))
            except Exception as e:  # 流中断时也给出结构化错误
                await queue.put(("error", e))
            finally:
                await queue.put(("done", None))

        task = asyncio.create_task(produce())
        try:
            while True:
                try:
                    kind, payload = await asyncio.wait_for(
                        queue.get(), timeout=SSE_HEARTBEAT_SECONDS
                    )
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if kind == "done":
                    return
                if kind == "error":
                    err = json.dumps(
                        {
                            "message": redact_secrets(
                                f"{type(payload).__name__}: {payload}"
                            )
                        },
                        ensure_ascii=False,
                    )
                    yield f"event: error\ndata: {err}\n\n"
                    return
                data = json.dumps(payload["data"], ensure_ascii=False)
                yield f"event: {payload['event']}\ndata: {data}\n\n"
        finally:
            if not task.done():
                task.cancel()
            with contextlib.suppress(BaseException):
                await task

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",   # 防 nginx 缓冲
        },
    )


@app.get("/api/health")
async def health():
    """健康检查：除了「进程活着」，还要暴露会静默降级功能的配置问题。

    只返回 status=ok 时，用户排查「为什么开放获取标记全空」得去看日志；
    这里直接把占位邮箱、无可用数据源这类问题变成可读告警。
    """
    from .aggregator import source_health
    from .cache import SEARCH_CACHE
    from .connectors.base import is_placeholder_email

    enabled = [n for n, c in REGISTRY.items() if c.enabled]
    warnings: list[dict[str, str]] = []
    if is_placeholder_email():
        warnings.append({
            "code": "placeholder_email",
            "message": (
                "未配置 METADATA_EMAIL，Unpaywall 开放获取标注会全部失效；"
                "设置该环境变量后重启即可生效"
            ),
        })
    if not enabled:
        warnings.append({
            "code": "no_enabled_sources",
            "message": "所有数据源都被禁用，检索将始终返回空结果",
        })

    return {
        "status": "ok",
        "version": __version__,
        "connectors": len(REGISTRY),
        "enabled_sources": enabled,
        "cache": SEARCH_CACHE.stats(),
        "source_health": source_health(),
        "warnings": warnings,
    }


# DOI 白名单：仅放行形如 10.xxxx/yyy 的规范 DOI。
# /api/oa/{doi:path} 用 :path 捕获整段路径，不带校验时任何字符串都会
# 被拼进 Unpaywall 请求 URL，存在注入与 SSRF 面。
DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")


@app.get("/api/oa/{doi:path}")
async def api_oa_lookup(doi: str):
    """单独查某个 DOI 的开放获取情况（调试/详情页用）。"""
    from .enrich import OaEnricher
    from .normalize import normalize_doi

    d = normalize_doi(doi)
    if not d or not DOI_RE.match(d):
        raise HTTPException(status_code=400, detail="DOI 格式不正确")

    info = await OaEnricher(budget_seconds=6.0).enrich_lookup(d)
    if not info:
        raise HTTPException(status_code=404, detail="未找到该 DOI 的信息")
    return {"doi": d, **info}


@app.get("/api/school/resources")
async def api_school_resources(
    kw: str = Query("", max_length=100, description="按名称过滤（子串，忽略大小写）"),
    tag: str = Query("", max_length=30, description="按标签精确过滤，如 中文/外文/OA"),
):
    """学校图书馆已购数据库清单（超星 ersp 导航站公开接口，只读）。

    未配置 SCHOOL_ERSP_BASE/CODE 或 SCHOOL_LIBRARY_URL 时 enabled=false，
    前端不渲染「学校资源」面板。清单缓存 1h，过滤在缓存副本上进行。
    """
    from .connectors.base import school_library_url
    from .school_resources import (
        SchoolResources,
        SchoolResourcesError,
        ersp_config,
        filter_resources,
    )

    cfg = ersp_config()
    if not cfg:
        return {"enabled": False, "resources": [], "total": 0}
    base, code = cfg
    try:
        data = await SchoolResources(base, code).fetch()
    except SchoolResourcesError as e:
        raise HTTPException(status_code=502, detail=redact_secrets(str(e)))
    items = filter_resources(data["resources"], kw, tag)
    return {
        "enabled": True,
        "library_name": data["library_name"],
        "fetched_at": data["fetched_at"],
        "nav_url": school_library_url() or f"{base}/databaseList",
        "total": len(items),
        "resources": items,
    }


@app.get("/api/campus/search")
async def api_campus_search(
    q: str = Query(..., min_length=1, max_length=300, description="知网主题检索词"),
    limit: int = Query(20, ge=1, le=20, description="条数（硬上限 20，只取第 1 页）"),
):
    """校园网内知网单次检索（app/campus/cnki.py 的 Web 入口）。

    不在校园网时 ok=False 并附 CARSI 等跳转链接，由用户自行认证；
    本端点不绕过登录/验证码，不翻页、不并发、不自动重试。
    """
    from .campus import cnki

    try:
        return await cnki.search(q, limit)
    except Exception as e:
        raise HTTPException(status_code=502, detail=redact_secrets(f"{type(e).__name__}: {e}"))


@app.get("/api/history")
async def api_history_list():
    from . import history

    return {"entries": history.list_entries()}


@app.post("/api/history")
async def api_history_save(request: Request):
    from . import history

    try:
        body = await request.json()
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "请求体必须是有效 JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(422, "请求体必须是 JSON 对象")
    query = body.get("query")
    if not isinstance(query, str) or not query.strip():
        raise HTTPException(422, "查询词不能为空")

    def _str_list(value, cap=500):
        if not isinstance(value, list):
            return []
        return [x for x in value if isinstance(x, str)][:cap]

    params = body.get("params")
    run_id = body.get("run_id")
    entry = history.add_entry(
        query,
        params if isinstance(params, dict) else {},
        _str_list(body.get("dois")),
        _str_list(body.get("openalex")),
        body.get("count") if isinstance(body.get("count"), int) else 0,
        run_id if isinstance(run_id, str) else "",
    )
    return entry


@app.delete("/api/history/{entry_id}")
async def api_history_delete(entry_id: str):
    from . import history

    return {"ok": history.delete_entry(entry_id)}


@app.delete("/api/history")
async def api_history_clear():
    from . import history

    history.clear()
    return {"ok": True}


@app.get("/api/runs")
async def api_runs_list():
    from . import runs

    return {"runs": runs.list_runs()}


@app.get("/api/runs/{run_id}")
async def api_runs_get(run_id: str):
    from . import runs

    manifest = runs.get_manifest(run_id)
    if manifest is None:
        raise HTTPException(404, "证据包不存在或已过期")
    return manifest


@app.get("/api/runs/{run_id}/zip")
async def api_runs_zip(run_id: str):
    from . import runs

    data = runs.export_zip(run_id)
    if data is None:
        raise HTTPException(404, "证据包不存在或已过期")
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="run-{run_id}.zip"'},
    )


@app.get("/api/crossref/refresh")
async def api_crossref_refresh(
    doi: str = Query(..., min_length=3, max_length=200, description="要刷新题录的 DOI"),
):
    """按 DOI 用 Crossref 刷新权威题录（卷期页/文章号/双年份）。只读，不绕过任何验证。"""
    import httpx

    from .connectors.base import get_shared_client
    from .connectors.crossref import CrossrefConnector

    try:
        conn = CrossrefConnector(get_shared_client())
        rec = await conn.fetch_doi(doi)
    except (httpx.HTTPError, ValueError) as e:
        raise HTTPException(502, redact_secrets(f"{type(e).__name__}: {e}")) from e
    if rec is None:
        raise HTTPException(404, "Crossref 未找到该 DOI 的题录")
    return rec.to_dict()


@app.get("/api/ai/config")
async def api_ai_config():
    from . import ai_score

    return ai_score.config()


@app.post("/api/ai/score")
async def api_ai_score(request: Request):
    from . import ai_score

    try:
        body = await request.json()
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, "请求体必须是有效 JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(422, "请求体必须是 JSON 对象")
    query = body.get("query")
    records = body.get("records")
    if not isinstance(query, str) or not query.strip():
        raise HTTPException(422, "查询词不能为空")
    if not isinstance(records, list) or not records:
        raise HTTPException(422, "records 必须是非空数组")
    records = [r for r in records if isinstance(r, dict)][:20]
    result = await ai_score.score(query, records)
    if not result.get("ok") and "未配置" in str(result.get("error")):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@app.get("/api/citations")
async def api_citations(
    id: str = Query(..., description="OpenAlex work id、DOI 或 OpenAlex URL"),
    limit: int = Query(25, ge=1, le=50, description="每个方向的条数"),
):
    """引文网络：同时返回「本文引用了谁」与「谁引用了本文」。"""
    from .citations import CitationClient

    client = CitationClient()
    work_id = await client.resolve_work_id(id)
    if not work_id:
        raise HTTPException(
            status_code=404,
            detail="无法解析该标识符（支持 OpenAlex work id / DOI）",
        )

    data = await client.both(work_id, limit=limit)
    return JSONResponse({"input": id, **data})
