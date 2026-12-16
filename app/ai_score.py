"""可选的 AI 相关度评分（OpenAI 兼容接口，默认关闭）。

配置三个环境变量后启用：
    AI_API_BASE   兼容 /v1/chat/completions 的服务地址（如本地反代）
    AI_API_KEY    密钥（只进请求头，不落盘、不进日志、不出现在任何响应里）
    AI_MODEL      模型名

未配置时 /api/ai/config 返回 enabled=False，前端不显示评分按钮；
评分只发送标题/摘要等公开元数据，不发送任何凭据或本地文件内容。
"""
from __future__ import annotations

import json
import os
import re

import httpx

from .redact import redact_secrets

MAX_RECORDS = 20
TIMEOUT = httpx.Timeout(60.0, connect=10.0)

SYSTEM_PROMPT = (
    "你是学术论文相关度评审。给定一个检索需求和若干论文（标题/摘要/年份/来源），"
    "为每篇论文打 0-10 的相关度分（10=完全命中需求，0=无关），并给一句中文理由。"
    '只输出 JSON 数组，格式 [{"index":0,"score":8,"reason":"..."}]，不要输出其他文字。'
)


def config() -> dict:
    base = os.environ.get("AI_API_BASE", "").strip()
    key = os.environ.get("AI_API_KEY", "").strip()
    model = os.environ.get("AI_MODEL", "").strip()
    enabled = bool(base and key and model)
    return {"enabled": enabled, "model": model if enabled else None}


def _build_payload(query: str, records: list[dict]) -> dict:
    items = []
    for i, r in enumerate(records[:MAX_RECORDS]):
        items.append({
            "index": i,
            "title": str(r.get("title") or "")[:300],
            "abstract": str(r.get("abstract") or "")[:1200],
            "year": r.get("year"),
            "venue": str(r.get("venue") or "")[:120],
        })
    user = json.dumps({"query": query[:300], "papers": items}, ensure_ascii=False)
    return {
        "model": os.environ["AI_MODEL"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user},
        ],
        "temperature": 0,
    }


def _parse_scores(text: str, count: int) -> list[dict]:
    """从模型输出里稳健地提取 JSON 数组（容忍代码块/前后缀文字）。"""
    m = re.search(r"\[[\s\S]*\]", text or "")
    if not m:
        raise ValueError("模型输出中没有 JSON 数组")
    data = json.loads(m.group(0))
    if not isinstance(data, list):
        raise TypeError("模型输出不是数组")
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        if not isinstance(idx, int) or not (0 <= idx < count):
            continue
        try:
            score = max(0.0, min(10.0, float(item.get("score"))))
        except (TypeError, ValueError):
            continue
        reason = str(item.get("reason") or "")[:200]
        out.append({"index": idx, "score": score, "reason": reason})
    return out


async def score(query: str, records: list[dict]) -> dict:
    cfg = config()
    if not cfg["enabled"]:
        return {"ok": False, "error": "未配置 AI 评分（需要 AI_API_BASE / AI_API_KEY / AI_MODEL）"}
    q = (query or "").strip()
    if not q or not records:
        return {"ok": False, "error": "查询词与结果列表不能为空"}
    url = os.environ["AI_API_BASE"].rstrip("/") + "/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.post(
                url,
                json=_build_payload(q, records),
                headers={"Authorization": f"Bearer {os.environ['AI_API_KEY']}"},
            )
    except httpx.HTTPError as exc:
        return {"ok": False, "error": redact_secrets(f"请求失败：{type(exc).__name__}")}
    if resp.status_code != 200:
        return {"ok": False, "error": redact_secrets(f"AI 服务返回 HTTP {resp.status_code}")}
    try:
        content = resp.json()["choices"][0]["message"]["content"]
        scores = _parse_scores(content, min(len(records), MAX_RECORDS))
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        return {"ok": False, "error": redact_secrets(f"解析模型输出失败：{type(exc).__name__}")}
    if not scores:
        return {"ok": False, "error": "模型未给出有效评分"}
    return {"ok": True, "model": cfg["model"], "scores": scores}