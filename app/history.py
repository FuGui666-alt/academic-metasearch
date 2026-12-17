"""本地检索历史（data/history.json）。

记录每次检索的查询词、参数与结果标识符集合（DOI / OpenAlex id），
用于「重跑并对比新论文」。纯本地文件，不联网、不含任何凭据；
原子写入（临时文件 + replace），损坏时按空历史处理。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
HISTORY_FILE = DATA_DIR / "history.json"
MAX_ENTRIES = 50
MAX_IDS = 500


def _load() -> list[dict]:
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


def _save(entries: list[dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = HISTORY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries[:MAX_ENTRIES], ensure_ascii=False), encoding="utf-8")
    tmp.replace(HISTORY_FILE)


def list_entries() -> list[dict]:
    return _load()


def _norm_doi(d: Any) -> str:
    s = str(d or "").strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "http://dx.doi.org/", "https://dx.doi.org/"):
        if s.startswith(prefix):
            return s[len(prefix):]
    return s


def add_entry(query: str, params: dict | None, dois: list, openalex_ids: list, count: int,
              run_id: str = "") -> dict | None:
    q = (query or "").strip()[:300]
    if not q:
        return None
    params = params if isinstance(params, dict) else {}
    entry = {
        "id": uuid.uuid4().hex[:12],
        "ts": int(time.time()),
        "query": q,
        "params": params,
        "dois": sorted({_norm_doi(d) for d in dois if _norm_doi(d)})[:MAX_IDS],
        "openalex": sorted({str(i) for i in openalex_ids if i})[:MAX_IDS],
        "count": int(count or 0),
        "run_id": run_id if isinstance(run_id, str) else "",
    }
    entries = _load()
    # 同查询同参数：刷新时间与标识符并置顶，不产生重复条目
    entries = [e for e in entries if not (e.get("query") == q and e.get("params") == params)]
    entries.insert(0, entry)
    _save(entries)
    return entry


def delete_entry(entry_id: str) -> bool:
    entries = _load()
    kept = [e for e in entries if e.get("id") != entry_id]
    if len(kept) == len(entries):
        return False
    _save(kept)
    return True


def clear() -> None:
    _save([])