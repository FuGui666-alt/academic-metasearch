"""聚合器：并发扇出 + 流式产出。

两种用法：
  - search()         一次性等所有源返回（原有行为，供内部/测试使用）
  - search_stream()  流式：哪个源先回来就先推哪一部分，前端渐进渲染

流式协议（SSE 事件）：
  event: source   每个源完成时推送一次，含该源的原始结果数
  event: partial  每次有新结果并入时推送（含本轮新增的合并结果）
  event: done     全部结束，含最终统计
  event: error    整体异常

去重合并策略（流式下）：
  已合并结果内部维护一份去重索引。新源返回后与已有结果做合并：
  命中已有键 → 合并来源标签、补齐字段；未命中 → 作为新结果追加。
"""
from __future__ import annotations

import asyncio
import copy
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx

from . import runs
from .cache import SEARCH_CACHE, TTLCache
from .connectors import REGISTRY
from .connectors.base import get_shared_client
from .merger import _should_fuzzy_merge, merge, rank_results
from .models import MergedRecord, PaperRecord
from .redact import redact_secrets

# 中文查询下默认跳过的数据源：
#   - Europe PMC 按英文词干拆分匹配，中文查询会返回完全无关的条目
#     （验收实测搜「粮食 霉变 检测」返回 carbazole 聚合物论文）；
#   - OpenReview 的 /notes/search 是全文搜索，混入审稿意见，且以英文
#     会议论文为主，中文查询命中质量差（实测返回 "Metamorphic testing
#     as a test case selection strategy"）。
# 用户显式指定 sources 时完全遵从，不受此规则影响；跳过的源以
# skipped=True 出现在 source 事件里，前端单独展示原因，不算失败。
SKIP_FOR_CJK = ("europepmc", "openreview", "pubmed", "dblp")

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _has_cjk(text: str) -> bool:
    """查询词是否含中日韩表意文字（只要出现即真，供展示/兼容判断用）。"""
    return bool(_CJK_RE.search(text or ""))


def _is_cjk_dominant(text: str, threshold: float = 0.5) -> bool:
    """查询是否以中文为主，用于决定要不要跳过英文为主的源。

    旧实现「只要出现一个汉字就跳过 EuropePMC/OpenReview」，会把
    「COVID-19 疫苗」「肺癌 immunotherapy」这类中英混合的高价值查询
    误判成纯中文，正好丢掉最相关的两个源。现在按汉字占字母/汉字总数
    的比例判定：纯中文查询比例接近 1，混合查询通常低于 0.5。
    """
    text = text or ""
    cjk = len(_CJK_RE.findall(text))
    if not cjk:
        return False
    latin = len(_LATIN_RE.findall(text))
    return cjk / (cjk + latin) >= threshold


@dataclass
class SourceResult:
    name: str
    label: str
    ok: bool
    count: int = 0
    elapsed_ms: int = 0
    error: str | None = None
    # 中文查询下按规则主动跳过（不是失败）。前端单独展示，不计入失败数。
    skipped: bool = False
    # 结构化失败状态：HTTP 状态码、错误类别、尝试次数（含有限重试）
    http_status: int | None = None
    error_class: str = ""
    attempts: int = 1


# 各源最近一次健康状态（内存表，进程级）：last_success_at 用于解释
# 「为什么本次是 11 个成功源而不是 12 个」，不伪造成功。
_SOURCE_HEALTH: dict[str, dict] = {}


def _record_health(name: str, ok: bool, attempts: int = 1,
                   http_status: int | None = None, error_class: str = "",
                   error: str = "") -> None:
    import time as _t
    h = _SOURCE_HEALTH.setdefault(name, {})
    h["attempts"] = attempts
    h["http_status"] = http_status
    h["error_class"] = error_class
    h["error"] = error
    h["last_attempt_at"] = int(_t.time())
    if ok:
        h["last_success_at"] = int(_t.time())
        h["error"] = ""
        h["error_class"] = ""


def source_health() -> dict[str, dict]:
    return {k: dict(v) for k, v in _SOURCE_HEALTH.items()}


def _is_transient(exc: Exception) -> bool:
    """仅瞬态错误值得重试：429/503、超时、传输层错误。

    403、DBLP 反爬（非 JSON 的 ValueError）等不重试——重试无意义且增加上游压力。
    """
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (429, 503)
    return isinstance(exc, httpx.TransportError)


@dataclass
class SearchOutcome:
    query: str
    results: list[MergedRecord] = field(default_factory=list)
    sources: list[SourceResult] = field(default_factory=list)
    elapsed_ms: int = 0
    enriched: int = 0
    run_id: str = ""


# cache_key → run_id：缓存命中时复用同一次检索的证据包，不重复落盘。
_RUN_ID_BY_KEY: dict[str, str] = {}


def _remember_run(cache_key: str, run_id: str) -> None:
    _RUN_ID_BY_KEY[cache_key] = run_id
    if len(_RUN_ID_BY_KEY) > runs.MAX_RUNS * 4:
        for k in list(_RUN_ID_BY_KEY)[: runs.MAX_RUNS]:
            _RUN_ID_BY_KEY.pop(k, None)


class IncrementalMerger:
    """流式场景下的增量去重合并器。

    实现要点（2026-11 修订）：每次并入新批次后，对「至今收到的全部记录」
    重新跑一遍与一次性路径相同的 merge()，而不是把新记录逐条贴到已有条目
    上。原因：

      - 逐条贴合时，一条新记录可能同时匹配两个已有条目，旧实现只并入第一个，
        另一条就永久重复；反过来，带 DOI 的记录被模糊并进别的条目后，
        DOI 精确键会指向错误的条目，后续同 DOI 记录被拖进错误的组（误合并）。
        实测同一批 20 条记录，200 种到达顺序得到 5~10 个不同分组数。
      - 重新合并后，结果只由「收到的记录集合」决定，与源返回顺序无关，
        刷新缓存也不会让同一查询变成另一批结果。

    代价是每批 O(n²) 的模糊比较；n ≤ 源数×每源条数（默认 14×20），
    实测 280 条高相似记录 < 0.1s，可接受。
    """

    def __init__(self, policy: str = "strict", rank_method: str = "score"):
        self._policy = policy
        self._rank_method = rank_method
        self._records: list[PaperRecord] = []
        self._items: list[MergedRecord] = []
        # 以下索引由 _rebuild_indexes 派生，供 _find_match / 调试使用
        self._by_key: dict[str, int] = {}
        self._by_year: dict[int | None, set[int]] = {}
        self._seen: set[tuple[str, str]] = set()

    def add_batch(self, records: list[PaperRecord]) -> tuple[int, int]:
        """并入一批新结果，返回 (新增条目数, 并入已有条目的更新数)。

        流式侧据此决定是否推送快照：两者皆 0（本批全部被过滤）时
        跳过推送，省一次全量序列化。
        """
        if not records:
            return 0, 0

        old_members = {self._members(m) for m in self._items}
        seen_before = set(self._seen)

        self._records.extend(records)
        self._items = merge(self._records, self._policy)
        self._rebuild_indexes()

        new_members = [self._members(m) for m in self._items]
        changed = [s for s in new_members if s not in old_members]
        added = sum(
            1 for s in changed
            if not any((src, ident) in seen_before for src, ident in s)
        )
        updated = len(changed) - added
        self._seen |= {(r.source, r.id) for r in records}
        return added, updated

    @staticmethod
    def _members(item: MergedRecord) -> frozenset[tuple[str, str]]:
        return frozenset(item.all_ids.items())

    def _rebuild_indexes(self) -> None:
        from .normalize import dedup_key

        owner: dict[tuple[str, str], int] = {}
        for idx, item in enumerate(self._items):
            for src, ident in item.all_ids.items():
                owner.setdefault((src, ident), idx)

        self._by_key = {}
        self._by_year = {}
        for idx, item in enumerate(self._items):
            self._by_year.setdefault(item.record.year, set()).add(idx)
        for rec in self._records:
            idx = owner.get((rec.source, rec.id))
            if idx is None:
                continue
            key = dedup_key(rec)
            if key:
                self._by_key[key] = idx

    def _find_match(self, rec: PaperRecord) -> int | None:
        """在已有结果里找可合并的条目，返回下标或 None（调试/兼容用）。"""
        from .normalize import dedup_key

        key = dedup_key(rec)
        if key and key in self._by_key:
            return self._by_key[key]
        for idx, item in enumerate(self._items):
            if _should_fuzzy_merge(item.record, rec):
                return idx
        return None

    @property
    def items(self) -> list[MergedRecord]:
        return self._items

    def ranked(self) -> list[MergedRecord]:
        # rank_results 原地排序；内部顺序必须稳定，才能保持下标索引有效。
        return rank_results(list(self._items), method=self._rank_method)


# 并发护栏（N9）：同时进行的全量扇出上限。多标签页/多用户并发时
# 限制对上游 API 的瞬时压力（礼貌池 / 429 风险），多余的查询排队等待。
_FANOUT_SEM = asyncio.Semaphore(4)


class Aggregator:
    """元搜索聚合器。"""

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout
        # 进行中的检索任务（N2 singleflight）：同 key 并发请求共享同一个扇出
        self._inflight: dict[str, asyncio.Task] = {}

    # ---------- 一次性返回（原有行为） ----------
    @staticmethod
    def _cache_key(
        query: str, limit_per_source: int, names: list[str], enrich_oa: bool,
        dedup_policy: str = "strict", rank_method: str = "score",
    ) -> str:
        """缓存键：参数不同不得串味，OA 是否增强、去重策略、排序方法也必须算进键里。

        工具版本号也入键：升级改了归一化/去重/排序规则后，旧缓存不得继续命中。
        """
        from . import __version__
        return TTLCache.make_key(
            query, limit_per_source, ",".join(names), bool(enrich_oa),
            dedup_policy, rank_method, __version__,
        )

    async def search(
        self,
        query: str,
        limit_per_source: int = 20,
        sources: list[str] | None = None,
        enrich_oa: bool = False,
        dedup_policy: str = "strict",
        rank_method: str = "score",
    ) -> SearchOutcome:
        names, unknown, skipped = self._resolve_sources(query, sources)
        outcome = SearchOutcome(query=query)
        for n in unknown:
            outcome.sources.append(
                SourceResult(name=n, label=n, ok=False, error="未知数据源")
            )
        for n in skipped:
            outcome.sources.append(
                SourceResult(
                    name=n, label=REGISTRY[n].label, ok=False, count=0,
                    elapsed_ms=0, error="中文查询已跳过（相关度低）",
                    skipped=True,
                )
            )

        # 缓存命中：直接复用上次的全量结果（深拷贝，避免污染缓存）
        cache_key = self._cache_key(query, limit_per_source, names, enrich_oa, dedup_policy, rank_method)
        cached = SEARCH_CACHE.get(cache_key)
        if cached is not None:
            results, src_stats, elapsed_ms, enriched = cached
            outcome.results = results
            outcome.sources.extend(src_stats)
            outcome.elapsed_ms = elapsed_ms
            outcome.enriched = enriched
            outcome.run_id = _RUN_ID_BY_KEY.get(cache_key, "")
            return outcome

        # singleflight（N2）：并发相同查询共享同一个扇出任务。缓存只在
        # 任务完成时写入，进行中的任务此前不共享——双击/多标签页会各自
        # 全量打 10 个上游。
        task = self._inflight.get(cache_key)
        if task is None:
            task = asyncio.create_task(
                self._search_uncached(
                    cache_key, query, limit_per_source, names, enrich_oa, dedup_policy, rank_method
                ),
                name="search:" + cache_key,
            )
            self._inflight[cache_key] = task
        # 某个 HTTP 等待方断开时，不能取消其他请求正在共享的检索任务。
        res = await asyncio.shield(task)
        # 每个等待方拿到独立对象，避免 OA 增强和排序互相污染。
        shared = copy.deepcopy(res)
        outcome.results = shared.results
        outcome.sources.extend(shared.sources)
        outcome.elapsed_ms = shared.elapsed_ms
        outcome.enriched = shared.enriched
        # 首次请求（创建共享任务的一方）也要带回证据包 run_id；
        # 此前只有缓存命中路径回填，导致 /api/search 首查 run_id 恒为空。
        outcome.run_id = shared.run_id
        # 完成回调也应有移除自己的机会，避免任务表在 asyncio.run 结束前残留。
        if self._inflight.get(cache_key) is task and task.done():
            self._inflight.pop(cache_key, None)
        return outcome

    async def _base_outcome(
        self,
        query: str,
        limit_per_source: int,
        names: list[str],
        dedup_policy: str = "strict",
        rank_method: str = "score",
    ) -> SearchOutcome:
        """未增强的基础结果（oa=false 键），带自己的缓存与 singleflight。

        OA 增强版本复用这里的结果：无论先请求 oa=true 还是 oa=false，14 个
        上游都只打一遍。
        """
        base_key = self._cache_key(query, limit_per_source, names, False, dedup_policy, rank_method)
        cached = SEARCH_CACHE.get(base_key)
        if cached is not None:
            results, src_stats, elapsed_ms, _ = cached
            return SearchOutcome(
                query=query, results=results, sources=list(src_stats),
                elapsed_ms=elapsed_ms, run_id=_RUN_ID_BY_KEY.get(base_key, ""),
            )

        task = self._inflight.get(base_key)
        if task is None:
            task = asyncio.create_task(
                self._search_uncached(
                    base_key, query, limit_per_source, names, False, dedup_policy, rank_method
                ),
                name="search:" + base_key,
            )
            self._inflight[base_key] = task
        res = await asyncio.shield(task)
        return copy.deepcopy(res)

    async def _search_uncached(
        self,
        cache_key: str,
        query: str,
        limit_per_source: int,
        names: list[str],
        enrich_oa: bool = False,
        dedup_policy: str = "strict",
        rank_method: str = "score",
    ) -> SearchOutcome:
        """真正的全量扇出（singleflight 的飞行任务本体）。

        inflight 表项由本任务结束时自行清理：创建方中途取消不影响其他
        等待者，任务继续跑完并写缓存。

        enrich_oa=True 时先取基础结果（自身也走缓存/singleflight），再补
        Unpaywall 标注；增强后的结果写进带 oa=true 的键，重复的
        `/api/search?oa=true` 才不会每次都重新查一遍 DOI。
        """
        try:
            t0 = time.perf_counter()
            raw_for_run: list[PaperRecord] = []
            if enrich_oa:
                outcome = await self._base_outcome(
                    query, limit_per_source, names, dedup_policy, rank_method
                )
            else:
                # 共享任务和缓存只包含实际查询源；未知/跳过源由各请求自行构造。
                outcome = SearchOutcome(query=query)
                all_records: list[PaperRecord] = []
                if names:
                    async with _FANOUT_SEM:
                        client = get_shared_client()
                        tasks = [
                            self._run_one(
                                client, REGISTRY[n], query, limit_per_source
                            )
                            for n in names
                        ]
                        for res in await asyncio.gather(*tasks):
                            outcome.sources.append(res[0])
                            all_records.extend(res[1])
                outcome.results = rank_results(merge(all_records, dedup_policy), method=rank_method)
                raw_for_run = all_records

            if enrich_oa and outcome.results:
                from .enrich import OaEnricher, apply_enrichment

                info = await OaEnricher().enrich(
                    [m.record for m in outcome.results]
                )
                if info:
                    outcome.enriched = apply_enrichment(outcome.results, info)
                    # OA 状态可能从 unknown 变成 open，重排保持顺序一致
                    outcome.results = rank_results(outcome.results, method=rank_method)

            outcome.elapsed_ms = int((time.perf_counter() - t0) * 1000)
            # 证据包只在真实扇出（非 OA 复用）时落盘；OA 请求复用基础结果的 run_id
            if not enrich_oa:
                try:
                    rid = runs.save_run(
                        query,
                        {"limit_per_source": limit_per_source, "sources": names,
                         "oa": enrich_oa, "dedup": dedup_policy},
                        raw_for_run, outcome.results, outcome.sources,
                        outcome.elapsed_ms, dedup_policy,
                    )
                    outcome.run_id = rid
                    _remember_run(cache_key, rid)
                except OSError:
                    pass
            SEARCH_CACHE.set(
                cache_key,
                (
                    outcome.results,
                    list(outcome.sources),
                    outcome.elapsed_ms,
                    outcome.enriched,
                ),
            )
            return outcome
        finally:
            # 旧任务清理时同 key 可能已有新任务，只能移除自己。
            if self._inflight.get(cache_key) is asyncio.current_task():
                self._inflight.pop(cache_key, None)

    # ---------- 流式：先返回的先推送 ----------
    async def search_stream(
        self,
        query: str,
        limit_per_source: int = 20,
        sources: list[str] | None = None,
        enrich_oa: bool = True,
        dedup_policy: str = "strict",
        rank_method: str = "score",
    ) -> AsyncIterator[dict]:
        """逐个产出事件字典，由上层转成 SSE。"""
        from .enrich import OaEnricher, apply_enrichment

        names, unknown, skipped = self._resolve_sources(query, sources)
        t0 = time.perf_counter()

        # 缓存命中：直接把上次的最终结果当 done 事件推出（含各源统计），
        # elapsed_ms 沿用原始检索耗时，保持状态栏数字有意义。
        cache_key = self._cache_key(
            query, limit_per_source, names, enrich_oa, dedup_policy, rank_method
        )
        cached = SEARCH_CACHE.get(cache_key)
        if cached is not None:
            results, src_stats, elapsed_ms, enriched = cached
            src_stats = [
                SourceResult(name=n, label=n, ok=False, error="未知数据源")
                for n in unknown
            ] + [
                SourceResult(
                    name=n, label=REGISTRY[n].label, ok=False, count=0,
                    elapsed_ms=0, error="中文查询已跳过（相关度低）",
                    skipped=True,
                )
                for n in skipped
            ] + src_stats
            yield {
                "event": "done",
                "data": {
                    "query": query,
                    "total": len(results),
                    "enriched": enriched,
                    "elapsed_ms": elapsed_ms,
                    "cached": True,
                    "run_id": _RUN_ID_BY_KEY.get(cache_key, ""),
                    "results": [m.to_dict() for m in results],
                    "sources": [
                        {"name": s.name, "label": s.label, "ok": s.ok,
                         "count": s.count, "elapsed_ms": s.elapsed_ms,
                         "error": s.error, "skipped": s.skipped,
                         "http_status": s.http_status, "error_class": s.error_class,
                         "attempts": s.attempts}
                        for s in src_stats
                    ],
                },
            }
            # 缓存结果已带 OA 标注，补发一个 oa 事件让状态栏显示篇数，
            # 与未命中路径的交互保持一致。
            if enrich_oa and results:
                yield {
                    "event": "oa",
                    "data": {
                        "annotated": 0,
                        "open_count": sum(
                            1 for m in results
                            if m.record.oa_status == "open"
                        ),
                        "results": [m.to_dict() for m in results],
                    },
                }
            return

        for n in unknown:
            yield {
                "event": "source",
                "data": {"name": n, "label": n, "ok": False, "count": 0,
                         "elapsed_ms": 0, "error": "未知数据源", "skipped": False},
            }

        # 中文查询跳过的源：单独标记 skipped，前端不计入失败（不静默）
        for n in skipped:
            yield {
                "event": "source",
                "data": {
                    "name": n, "label": REGISTRY[n].label, "ok": False,
                    "count": 0, "elapsed_ms": 0,
                    "error": "中文查询已跳过（相关度低）",
                    "skipped": True,
                },
            }

        merger = IncrementalMerger(dedup_policy, rank_method)
        raw_all: list[PaperRecord] = []
        source_stats: list[SourceResult] = [
            SourceResult(name=n, label=n, ok=False, error="未知数据源")
            for n in unknown
        ]

        # 跳过的源也计入最终统计，保证 done 事件的状态栏与实际一致
        source_stats.extend(
            SourceResult(
                name=n, label=REGISTRY[n].label, ok=False, count=0,
                elapsed_ms=0, error="中文查询已跳过（该源以英文文献为主）",
                skipped=True,
            )
            for n in skipped
        )

        # 仅实际查询源可进入共享缓存；source_stats 保留本次请求的完整统计。
        queried_stats: list[SourceResult] = []
        if names:
            async with _FANOUT_SEM:
                client = get_shared_client()
                tasks = [
                    asyncio.create_task(
                        self._run_one(client, REGISTRY[n], query, limit_per_source),
                        name=n,
                    )
                    for n in names
                ]

                try:
                    for coro in asyncio.as_completed(tasks):
                        stat, records = await coro
                        source_stats.append(stat)
                        queried_stats.append(stat)
                        yield {"event": "source", "data": {
                            "name": stat.name, "label": stat.label, "ok": stat.ok,
                            "count": stat.count, "elapsed_ms": stat.elapsed_ms,
                            "error": stat.error, "skipped": stat.skipped,
                            "http_status": stat.http_status, "error_class": stat.error_class,
                            "attempts": stat.attempts,
                        }}

                        if records:
                            raw_all.extend(records)
                            added, updated = merger.add_batch(records)
                            if added or updated:
                                # 有新增或已有条目被补充时推快照（前端可增量替换）
                                snapshot = merger.ranked()
                                yield {
                                    "event": "partial",
                                    "data": {
                                        "total": len(snapshot),
                                        "added": added,
                                        "results": [m.to_dict() for m in snapshot],
                                    },
                                }
                finally:
                    # 客户端断开 / 生成器被关闭时，as_completed 循环中途退出，
                    # 未消费完的任务会继续跑完并向已关闭的连接写数据，产生
                    # "Task exception was never retrieved" 噪音。这里统一
                    # 取消并回收，保证 SSE 断开后不再有遗留任务。
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    if tasks:
                        await asyncio.gather(*tasks, return_exceptions=True)

        # 先推最终结果：OA 增强（Unpaywall 逐条查询，预算最坏 8s）不再
        # 阻塞 done 事件。此前 OpenAIRE 一个源 20s + OA 增强 8s，用户要等
        # 26s 才看到"完成"；现在卡片立即可见，开放获取标注随后增量到达。
        final = merger.ranked()
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        run_id = ""
        try:
            run_id = runs.save_run(
                query,
                {"limit_per_source": limit_per_source, "sources": names,
                 "oa": enrich_oa, "dedup": dedup_policy},
                raw_all, final, source_stats, elapsed_ms, dedup_policy,
            )
            _remember_run(cache_key, run_id)
        except OSError:
            pass
        SEARCH_CACHE.set(
            cache_key, (final, list(queried_stats), elapsed_ms, 0)
        )
        yield {
            "event": "done",
            "data": {
                "query": query,
                "total": len(final),
                "enriched": 0,
                "elapsed_ms": elapsed_ms,
                "cached": False,
                "run_id": run_id,
                "results": [m.to_dict() for m in final],
                "sources": [
                    {"name": s.name, "label": s.label, "ok": s.ok,
                     "count": s.count, "elapsed_ms": s.elapsed_ms,
                     "error": s.error, "skipped": s.skipped}
                    for s in source_stats
                ],
            },
        }

        # OA 增强：done 之后增量推送。事件携带增强后的全量结果，
        # 前端据此重渲染卡片（补上「开放获取」标签与全文链接）。
        enriched = 0
        if enrich_oa and merger.items:
            snapshot = merger.ranked()
            enricher = OaEnricher()
            info = await enricher.enrich([m.record for m in snapshot])
            if info:
                enriched = apply_enrichment(snapshot, info)
            # 增强后的结果覆盖缓存，使后续命中缓存的查询也带 OA 标注
            SEARCH_CACHE.set(
                cache_key,
                (snapshot, list(queried_stats), elapsed_ms, enriched),
            )
            yield {
                "event": "oa",
                "data": {
                    "annotated": enriched,
                    "open_count": sum(
                        1 for m in snapshot
                        if m.record.oa_status == "open"
                    ),
                    "results": [m.to_dict() for m in snapshot],
                },
            }

    # ---------- 内部 ----------
    def _resolve_sources(
        self, query: str, sources: list[str] | None
    ) -> tuple[list[str], list[str], list[str]]:
        """解析本次检索实际要查的数据源。

        返回 (known, unknown, skipped)：
          - unknown：不在 REGISTRY 里的名字（含用户拼错），标记为失败；
          - skipped：中文查询下按 SKIP_FOR_CJK 规则跳过的源，
            仅在用户未显式指定 sources 时生效。
        """
        # None 使用默认源；显式空名单不查询，重复名称只保留首次出现。
        names = (
            [n for n, c in REGISTRY.items() if c.enabled]
            if sources is None else list(dict.fromkeys(sources))
        )
        unknown = [n for n in names if n not in REGISTRY]
        known = [n for n in names if n in REGISTRY]
        skipped: list[str] = []
        if sources is None and _is_cjk_dominant(query):
            skipped = [n for n in known if n in SKIP_FOR_CJK]
            known = [n for n in known if n not in SKIP_FOR_CJK]
        return known, unknown, skipped

    async def _run_one(
        self,
        client: httpx.AsyncClient,
        cls,
        query: str,
        limit: int,
    ) -> tuple[SourceResult, list[PaperRecord]]:
        t0 = time.perf_counter()
        eff_timeout = getattr(cls, "timeout", self.timeout) or self.timeout
        attempts = 0
        while True:
            attempts += 1
            try:
                conn = cls(client)
                records = await asyncio.wait_for(conn.search(query, limit), timeout=eff_timeout)
                elapsed = int((time.perf_counter() - t0) * 1000)
                _record_health(cls.name, ok=True, attempts=attempts, http_status=200)
                return (
                    SourceResult(name=cls.name, label=cls.label, ok=True,
                                 count=len(records), elapsed_ms=elapsed,
                                 attempts=attempts, http_status=200),
                    records,
                )
            except Exception as e:  # noqa: BLE001 - 连接器异常异构，须统一降级为结构化状态而非整次失败
                error_class = type(e).__name__
                http_status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else None
                if isinstance(e, TimeoutError):
                    error = f"超时（>{eff_timeout:.0f}s）"
                else:
                    error = redact_secrets(f"{error_class}: {e}")
                # 仅瞬态错误退避重试一次；403/反爬/其它 4xx 不重试
                if attempts < 2 and _is_transient(e):
                    await asyncio.sleep(0.5)
                    continue
                elapsed = int((time.perf_counter() - t0) * 1000)
                _record_health(cls.name, ok=False, attempts=attempts,
                               http_status=http_status, error_class=error_class, error=error)
                return (
                    SourceResult(name=cls.name, label=cls.label, ok=False,
                                 elapsed_ms=elapsed, error=error, attempts=attempts,
                                 http_status=http_status, error_class=error_class),
                    [],
                )
