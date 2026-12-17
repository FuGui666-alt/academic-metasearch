"""检索证据包（data/runs/<run_id>/）。

每次真实扇出检索保存一份可复核的证据包：原始记录、最终结果、各源状态、
去重分组明细、运行日志与清单。即使某个数据源下一次不可用，也能用保存的
原始记录离线重跑去重（load_raw_records + merger.merge）。

纯本地文件，不联网、不含凭据；保留最近 MAX_RUNS 次，超出按时间裁剪。
run_id 仅允许字母数字与_-，杜绝路径穿越。
"""
from __future__ import annotations

import csv
import io
import json
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from .models import MergedRecord, PaperRecord

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RUNS_DIR = DATA_DIR / "runs"
MAX_RUNS = 20
_RUN_ID_RE = re.compile(r"^[a-z0-9_-]{1,64}$")


def _safe_dir(run_id: str) -> Path | None:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        return None
    return RUNS_DIR / run_id


def _write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    # utf-8-sig 让 Excel 直接正确识别中文列名与内容
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def save_run(
    query: str,
    params: dict | None,
    raw_records: list[PaperRecord],
    results: list[MergedRecord],
    sources: list[Any],
    elapsed_ms: int,
    dedup_policy: str = "strict",
) -> str:
    """保存一次检索的证据包，返回 run_id。失败时抛 OSError 由上层降级。"""
    from . import __version__
    from .merger import merge

    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    raw_dicts = [r.to_dict() for r in raw_records]
    final_dicts = [m.to_dict() for m in results]

    # 同一份原始记录在两种策略下的条目数，便于复核「原始 N / 严格 M / 作品级 K」
    strict_count = len(merge(raw_records, "strict"))
    work_count = len(merge(raw_records, "work"))

    manifest = {
        "run_id": run_id,
        "query": query,
        "params": params or {},
        "ts": int(time.time()),
        "tool_version": __version__,
        "dedup_policy": dedup_policy,
        "elapsed_ms": int(elapsed_ms),
        "raw_count": len(raw_dicts),
        "final_count": len(final_dicts),
        "strict_count": strict_count,
        "work_count": work_count,
        "sources_ok": sum(1 for s in sources if getattr(s, "ok", False)),
        "sources_total": len(sources),
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_dir / "raw_records.json").write_text(
        json.dumps(raw_dicts, ensure_ascii=False), encoding="utf-8"
    )
    (run_dir / "final_results.json").write_text(
        json.dumps(final_dicts, ensure_ascii=False), encoding="utf-8"
    )

    _write_csv(
        run_dir / "final_results.csv",
        ["final_rank", "title", "doi", "year", "type", "sources", "merge_rule",
         "merge_similarity", "final_score", "base_score", "source_boost",
         "best_source_rank", "venue", "oa_status", "landing_url"],
        [
            [
                i + 1, d.get("title"), d.get("doi"), d.get("year"), d.get("type"),
                "|".join(d.get("sources") or []), d.get("merge_rule"),
                d.get("merge_similarity"),
                (d.get("extra") or {}).get("_final_score"),
                (d.get("extra") or {}).get("_base_score"),
                (d.get("extra") or {}).get("_source_boost"),
                (d.get("extra") or {}).get("_best_source_rank"),
                d.get("venue"), d.get("oa_status"), d.get("landing_url"),
            ]
            for i, d in enumerate(final_dicts)
        ],
    )

    _write_csv(
        run_dir / "sources.csv",
        ["name", "label", "ok", "count", "elapsed_ms", "skipped", "error"],
        [
            [getattr(s, "name", ""), getattr(s, "label", ""), getattr(s, "ok", False),
             getattr(s, "count", 0), getattr(s, "elapsed_ms", 0),
             getattr(s, "skipped", False), getattr(s, "error", "")]
            for s in sources
        ],
    )

    group_rows: list[list[Any]] = []
    for i, d in enumerate(final_dicts):
        for mem in d.get("members") or []:
            group_rows.append([
                i + 1, d.get("title"), d.get("merge_rule"),
                mem.get("source"), mem.get("id"), mem.get("doi"),
                mem.get("year"), mem.get("rank"), mem.get("score"),
            ])
    _write_csv(
        run_dir / "dedup_groups.csv",
        ["final_rank", "merged_title", "merge_rule", "member_source",
         "member_id", "member_doi", "member_year", "member_rank", "member_score"],
        group_rows,
    )

    log_lines = [
        f"run_id={run_id}",
        f"query={query}",
        f"dedup_policy={dedup_policy}",
        f"tool_version={__version__}",
        f"raw={len(raw_dicts)} strict={strict_count} work={work_count} final={len(final_dicts)}",
        f"elapsed_ms={elapsed_ms}",
    ]
    for s in sources:
        log_lines.append(
            f"source {getattr(s, 'name', '')}: ok={getattr(s, 'ok', False)} "
            f"count={getattr(s, 'count', 0)} error={getattr(s, 'error', '') or '-'}"
        )
    (run_dir / "run.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")

    _prune()
    return run_id


def _prune() -> None:
    if not RUNS_DIR.exists():
        return
    dirs = [d for d in RUNS_DIR.iterdir() if d.is_dir() and _RUN_ID_RE.fullmatch(d.name)]
    dirs.sort(key=lambda d: (d.stat().st_mtime_ns, d.name), reverse=True)
    for old in dirs[MAX_RUNS:]:
        shutil.rmtree(old, ignore_errors=True)


def list_runs() -> list[dict]:
    if not RUNS_DIR.exists():
        return []
    out = []
    dirs = [d for d in RUNS_DIR.iterdir() if d.is_dir() and _RUN_ID_RE.fullmatch(d.name)]
    for d in sorted(dirs, key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True):
        mf = d / "manifest.json"
        try:
            out.append(json.loads(mf.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def get_manifest(run_id: str) -> dict | None:
    d = _safe_dir(run_id)
    if d is None:
        return None
    mf = d / "manifest.json"
    try:
        return json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_raw_records(run_id: str) -> list[PaperRecord]:
    """读回原始记录，供离线重跑去重（某源不可用时仍可复核）。"""
    d = _safe_dir(run_id)
    if d is None:
        return []
    f = d / "raw_records.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, dict):
            try:
                out.append(PaperRecord(**item))
            except TypeError:
                continue
    return out


def export_zip(run_id: str) -> bytes | None:
    d = _safe_dir(run_id)
    if d is None or not d.is_dir():
        return None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(d.iterdir()):
            if f.is_file():
                zf.write(f, arcname=f"{run_id}/{f.name}")
    return buf.getvalue()