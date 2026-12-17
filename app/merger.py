"""归并层：去重 + 多源合并 + 排序。

去重分两级：
  一级（精确键）：DOI 优先；无 DOI 时「归一标题 + 首作者 + 年份」。
  二级（模糊兜底）：一级没配上、但标题高度相似且年份相同/缺失的，也合并。
                    用 difflib 的 SequenceMatcher 计算相似度，阈值 0.92。
"""
from __future__ import annotations

import re
from copy import deepcopy
from difflib import SequenceMatcher

from .models import MergedRecord, PaperRecord
from .normalize import (
    cross_ids,
    dedup_key,
    doi_family,
    first_author_surname,
    normalize_doi,
    normalize_title,
    strip_review_tail,
)

# 可选加速：rapidfuzz 是 C++ 实现的 Levenshtein 比率，比 difflib 快一个
# 数量级；未安装时自动回退 difflib，行为一致（阈值口径相同）。
try:
    from rapidfuzz.fuzz import ratio as _rf_ratio
except ImportError:  # pragma: no cover - 取决于运行环境是否安装
    _rf_ratio = None

# 合并时优先采用哪个源的元数据（越靠前越优先）
SOURCE_PRIORITY = [
    "crossref", "openalex", "datacite", "europepmc", "arxiv",
    "semanticscholar", "doaj", "openaire", "zenodo",
]

# 模糊合并阈值：低于此相似度不合并
FUZZY_THRESHOLD = 0.92

# 通用标题：不同论文共用同一标题（Editorial / Preface / Introduction…），
# 靠标题无法区分身份，必须再核对首作者姓。否则同年的两篇「Editorial」
# 会被合成一条（实测 4 组全部误合并，合并后只剩先到那篇的期刊名）。
_GENERIC_TITLE = re.compile(
    r"^(?:editorial|guest editorial|preface|foreword|introduction|"
    r"erratum|corrigendum|retraction|retraction note|expression of concern|"
    r"index|table of contents|front matter|cover|masthead|contents|"
    r"editorial board|in this issue|from the editor)\b"
)
# 短标题同样容易撞车（"Data Analysis"、"Review"），一并纳入作者核对
_SHORT_TITLE_CHARS = 40


def _priority(source: str) -> int:
    try:
        return SOURCE_PRIORITY.index(source)
    except ValueError:
        return len(SOURCE_PRIORITY)


def _completeness(rec: PaperRecord) -> int:
    """元数据完整度打分，用于挑选主记录。"""
    score = 0
    score += 10 if rec.abstract else 0
    score += 5 if rec.doi else 0
    score += 3 if rec.authors else 0
    score += 2 if rec.venue else 0
    score += 2 if rec.year else 0
    score += 2 if rec.keywords else 0
    return score


def merge(records: list[PaperRecord], policy: str = "strict") -> list[MergedRecord]:
    """按去重键合并多源结果。

    规则：
      1. 一级：同一 DOI / 归一标题+首作者+年份 视为同一实体；
      2. 二级：一级未命中但标题高度相似（>=FUZZY_THRESHOLD）且年份兼容的，也合并；
      3. 主记录选「元数据最完整」的那条，平局时按源优先级；
      4. 缺失字段用其它源补齐；
      5. 记录所有命中来源与各源自有 id。

    policy="work"（可选，默认 strict 不启用）：在严格合并之后再做一层
    「作品级聚类」——归一标题完全相同 + 首作者姓相同 + 年份相同的记录，
    即使 DOI 不同也合并（同一作品的不同版本/预印本与正式版）。带通用标题
    与短标题护栏，且要求标题/作者/年份三者俱全才聚类，避免误并不同作品。

    输入先按稳定键排序：同一批结果无论来自哪个源的先返回顺序，分组结果一致。
    否则「先到哪条记录，就以哪条为锚做模糊比较」，同一组数据会因到达顺序
    不同被分成不同数量的条目（实测 200 种排列出现 5~10 个不同分组数）。
    """
    ordered = sorted(records, key=_order_key)

    buckets: dict[str, list[PaperRecord]] = {}
    for rec in ordered:
        buckets.setdefault(dedup_key(rec), []).append(rec)

    groups = _identifier_union(buckets)
    merged: list[MergedRecord] = []
    for group in groups:
        if len(group) == 1:
            rule = "single"
        elif len({dedup_key(r) for r in group}) == 1:
            rule = "exact_key"
        else:
            rule = "identifier_union"
        merged.append(_combine(group, rule=rule))

    result = _fuzzy_pass(merged)
    if policy == "work":
        result = _work_pass(result)
    return result


def _work_pass(items: list[MergedRecord]) -> list[MergedRecord]:
    """作品级聚类：归一标题完全相同 + 首作者姓相同 + 年份相同则跨 DOI 合并。

    仅在 strict 合并之后运行。三者缺一不可（标题/作者/年份任一缺失就不聚类），
    通用/短标题靠「首作者姓必须相同」护栏区分。合并规则记为 work_key，
    成员明细保留各版本自己的 DOI，便于复核「为什么这几条被并成一件作品」。
    """
    buckets: dict[tuple[str, str, int], list[MergedRecord]] = {}
    unkeyed: list[MergedRecord] = []
    for it in items:
        rec = it.record
        title = normalize_title(rec.title)
        surname = _surname_key(first_author_surname(rec.authors))
        year = rec.year
        if not title or not surname or year is None:
            unkeyed.append(it)
            continue
        buckets.setdefault((title, surname, year), []).append(it)

    result: list[MergedRecord] = []
    for group in buckets.values():
        if len(group) == 1:
            result.append(group[0])
            continue
        combined = _combine([g.record for g in group], rule="work_key")
        member_list: list[dict] = []
        sources: list[str] = []
        all_ids: dict[str, str] = {}
        for g in group:
            member_list.extend(g.members or [_member(g.record)])
            for s in g.sources:
                if s not in sources:
                    sources.append(s)
            all_ids.update(g.all_ids)
        combined.members = member_list
        combined.sources = sorted(sources, key=lambda s: (_priority(s), s))
        combined.all_ids = all_ids
        result.append(combined)
    result.extend(unkeyed)
    return result


def _identifier_union(buckets: dict[str, list[PaperRecord]]) -> list[list[PaperRecord]]:
    """把共享跨源标识符（arXiv / PMID / OpenAlex ID）的桶并成一组。

    一级精确键只认 DOI 与标题+作者+年份；同一实体的不同源记录可能
    DOI 一方缺失、标题略有差异，但 arXiv ID / PMID / OpenAlex ID 相同。
    这里用并查集按标识符合并，**尊重 DOI 冲突守卫**：两组都有 DOI 且
    家族不同则不并（版本/增补材料后缀归一到主 DOI，见 doi_family）。
    """
    keys = list(buckets)
    parent = {k: k for k in keys}
    group_doi: dict[str, str | None] = {}
    for k in keys:
        group_doi[k] = next(
            (doi_family(r.doi) for r in buckets[k] if doi_family(r.doi)), None
        )

    def find(k: str) -> str:
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    index: dict[str, str] = {}
    for k in keys:
        idents: set[str] = set()
        for r in buckets[k]:
            idents |= cross_ids(r)
        for ident in sorted(idents):
            if ident not in index:
                index[ident] = k
                continue
            ra, rb = find(index[ident]), find(k)
            if ra == rb:
                continue
            da, db = group_doi[ra], group_doi[rb]
            if da and db and da != db:
                continue  # DOI 冲突：确认为两篇，不并
            parent[rb] = ra
            group_doi[ra] = da or db

    grouped: dict[str, list[PaperRecord]] = {}
    for k in keys:
        grouped.setdefault(find(k), []).extend(buckets[k])
    return list(grouped.values())


def _order_key(rec: PaperRecord):
    """稳定排序键：只由记录自身字段决定，与输入顺序无关。"""
    return (
        dedup_key(rec),
        rec.source,
        str(rec.id or ""),
        normalize_title(rec.title),
        rec.year if rec.year is not None else -1,
    )


def _member(r: PaperRecord) -> dict:
    """成员明细：保留每条原始记录的可复核字段（含同源多版本）。"""
    return {
        "source": r.source,
        "id": r.id,
        "doi": normalize_doi(r.doi),
        "title": r.title,
        "year": r.year,
        "rank": r.rank,
        "score": r.score,
    }


def _combine(group: list[PaperRecord], rule: str = "exact_key",
             similarity: float | None = None) -> MergedRecord:
    """把一组已确认同源的记录合成一条。"""
    if len(group) == 1:
        rec = group[0]
        return MergedRecord(
            record=rec, sources=[rec.source], all_ids={rec.source: rec.id},
            members=[_member(rec)], merge_rule=rule,
        )

    group_sorted = sorted(
        group,
        key=lambda r: (
            -_completeness(r),
            # 完整度打平时优先更短、更干净的标题：
            # 「Title: preprint」「Title (Accepted Manuscript)」这类带尾缀的
            # 副本标题更长，不该抢占主记录的位置。
            len(normalize_title(r.title)),
            _priority(r.source),
            r.source,
        ),
    )
    # 合并不得回写 connector 或调用方持有的原始记录。
    primary = deepcopy(group_sorted[0])

    for other in group_sorted[1:]:
        _fill(primary, other)

    sources: list[str] = []
    all_ids: dict[str, str] = {}
    for r in group:
        if r.source not in sources:
            sources.append(r.source)
        all_ids[r.source] = r.id
    # 展示用的来源顺序按源优先级固定，避免受到达顺序影响
    sources.sort(key=lambda s: (_priority(s), s))

    members = [_member(r) for r in group_sorted]
    return MergedRecord(record=primary, sources=sources, all_ids=all_ids,
                        members=members, merge_rule=rule, merge_similarity=similarity)


def _needs_author_guard(title: str) -> bool:
    """该标题是否必须核对首作者才能判定同一篇。"""
    return len(title) <= _SHORT_TITLE_CHARS or bool(_GENERIC_TITLE.match(title))


def _surname_key(name: str) -> str:
    """姓氏比较键：去空格、统一小写，避免「张 三」与「张三」被当成两个人。"""
    return "".join(name.split()).lower()


def _fuzzy_pass(items: list[MergedRecord]) -> list[MergedRecord]:
    """二级模糊去重：标题高度相似且年份兼容的合并。

    DOI 冲突守卫按「家族」比较：Mendeley 版本号（.1/.2）与 ACS 增补材料
    （.s001）后缀归一到主 DOI，同一作品的版本/组件可在标题佐证下合并；
    家族不同仍视为两篇。

    性能：先按年份分桶（只比较 ±1 年与无年份条目），归一化标题与长度只算
    一次，再交给 difflib。280 条随机标题原先约 2.3s，优化后降到几十毫秒。
    """
    total = len(items)
    if total < 2:
        return items

    years = [it.record.year for it in items]
    titles = [normalize_title(it.record.title) for it in items]
    by_year: dict[int | None, list[int]] = {}
    for idx, y in enumerate(years):
        by_year.setdefault(y, []).append(idx)

    result: list[MergedRecord] = []
    used = [False] * total

    for i, item in enumerate(items):
        if used[i]:
            continue
        group = [item.record]
        group_doi = doi_family(item.record.doi)
        group_years = [years[i]] if years[i] is not None else []
        anchor_surname = first_author_surname(item.record.authors)
        meta_sources = list(item.sources)
        meta_ids = dict(item.all_ids)
        merged_items: list[MergedRecord] = []
        fuzzy_rule: str | None = None
        fuzzy_sim: float | None = None

        while True:
            # 候选池随组内年份跨度扩展：组里有 2018/2019 时，
            # 2020 仍应被视为相差 1 年，而不是只认锚点年份的 ±1。
            candidates = _year_candidates(by_year, group_years, i, total)
            merged_any = False
            for j in candidates:
                if used[j]:
                    continue
                other = items[j]
                other_doi = doi_family(other.record.doi)
                # 检查整个组已接受的 DOI，避免无 DOI 的首条记录桥接不同 DOI。
                if group_doi and other_doi and group_doi != other_doi:
                    continue
                if years[j] is not None and group_years:
                    nearest = min(abs(years[j] - y) for y in group_years)
                    if nearest > 1:
                        continue
                # 作者护栏：年份不同时核对首作者，避免把「Annual report」
                # 这类逐年连载串成一条；通用/短标题无论年份是否相同都要核对，
                # 否则同年两篇不同作者的「Editorial」会被误合并。
                other_surname = first_author_surname(other.record.authors)
                year_differs = bool(group_years) and years[j] != group_years[0]
                if (
                    anchor_surname
                    and other_surname
                    and (
                        year_differs
                        or _needs_author_guard(titles[i])
                        or _needs_author_guard(titles[j])
                    )
                    and _surname_key(anchor_surname) != _surname_key(other_surname)
                ):
                    continue
                review_variant = _review_variant_match(
                    titles[i], titles[j],
                    anchor_surname, other_surname,
                    years[i], years[j],
                )
                if not _titles_match(titles[i], titles[j]) and not review_variant:
                    continue
                sim = _title_ratio(titles[i], titles[j])
                if fuzzy_rule is None:
                    fuzzy_rule = "review_variant" if review_variant else "title_fuzzy"
                    fuzzy_sim = sim
                else:
                    fuzzy_sim = min(fuzzy_sim, sim)
                used[j] = True
                group.append(other.record)
                merged_items.append(other)
                group_doi = group_doi or other_doi
                if years[j] is not None:
                    group_years.append(years[j])
                for s in other.sources:
                    if s not in meta_sources:
                        meta_sources.append(s)
                meta_ids.update(other.all_ids)
                merged_any = True
            # 组内年份扩展后可能出现新的可并条目，继续扫一轮直到稳定
            if not merged_any:
                break

        if len(group) == 1:
            result.append(item)
        else:
            combined = _combine(group, rule=fuzzy_rule or "title_fuzzy", similarity=fuzzy_sim)
            # 成员明细要包含被并入条目自身的全部成员（它们可能早已是多源合并体）
            member_list: list[dict] = []
            for it in [item, *merged_items]:
                member_list.extend(it.members or [_member(it.record)])
            combined.members = member_list
            # 保留模糊合并阶段累积到的完整来源/ID 集合
            for s in meta_sources:
                if s not in combined.sources:
                    combined.sources.append(s)
            combined.sources.sort(key=lambda s: (_priority(s), s))
            combined.all_ids.update(meta_ids)
            result.append(combined)

    return result


def _year_candidates(
    by_year: dict[int | None, list[int]],
    group_years: list[int],
    i: int,
    total: int,
) -> list[int]:
    """按组内年份跨度收集后序候选下标。"""
    if not group_years:
        # 无年份无法预筛，只能全量比较（这类条目通常很少）
        return list(range(i + 1, total))
    lo, hi = min(group_years) - 1, max(group_years) + 1
    pool: set[int] = set()
    for y in range(lo, hi + 1):
        bucket = by_year.get(y)
        if bucket:
            pool.update(bucket)
    bucket = by_year.get(None)
    if bucket:
        pool.update(bucket)
    return sorted(j for j in pool if j > i)


def _titles_match(ta: str, tb: str) -> bool:
    """归一标题是否可视为同一篇（已去标点/状态尾缀）。"""
    if not ta or not tb:
        return False
    if ta == tb:
        return True
    # 长度差太大直接跳过，省算力
    if min(len(ta), len(tb)) / max(len(ta), len(tb)) < 0.8:
        return False
    if _rf_ratio is not None:
        return _rf_ratio(ta, tb) / 100.0 >= FUZZY_THRESHOLD
    matcher = SequenceMatcher(None, ta, tb)
    # quick_ratio 是 O(n) 的上界，先挡掉明显不相似的，再算精确 O(n*m)。
    if matcher.quick_ratio() < FUZZY_THRESHOLD:
        return False
    return matcher.ratio() >= FUZZY_THRESHOLD


def _title_ratio(ta: str, tb: str) -> float:
    """标题相似度（0~1），与 _titles_match 同一口径，供合并审计记录。"""
    if not ta or not tb:
        return 0.0
    if ta == tb:
        return 1.0
    if _rf_ratio is not None:
        return round(_rf_ratio(ta, tb) / 100.0, 4)
    return round(SequenceMatcher(None, ta, tb).ratio(), 4)


def _review_variant_match(
    ta: str, tb: str,
    surname_a: str, surname_b: str,
    year_a: int | None, year_b: int | None,
) -> bool:
    """综述尾缀变体：剥掉「review/survey/综述」后标题相同，且有佐证。

    「X」与「X: a review」可能是两篇不同文章，不能无条件合并。
    佐证 = 首作者姓相同（双方都有时），或年份相同（双方都有时）。
    """
    sa, sb = strip_review_tail(ta), strip_review_tail(tb)
    if not sa or sa != sb or sa == ta and sb == tb:
        return False
    if surname_a and surname_b:
        return _surname_key(surname_a) == _surname_key(surname_b)
    return year_a is not None and year_a == year_b


def _should_fuzzy_merge(a: PaperRecord, b: PaperRecord) -> bool:
    """判断两条记录是否应因标题高度相似而合并。"""
    doi_a = doi_family(a.doi)
    doi_b = doi_family(b.doi)
    # 两边 DOI 家族都有且不同 → 确认是两篇，不合并（版本/增补后缀已归一）
    if doi_a and doi_b and doi_a != doi_b:
        return False

    # 年份兼容：都缺失，或相差不超过 1 年（预印本与正式发表常差 1 年）
    if a.year and b.year and abs(a.year - b.year) > 1:
        return False

    return _titles_match(normalize_title(a.title), normalize_title(b.title))


def _fill(target: PaperRecord, src: PaperRecord) -> None:
    """用 src 补齐 target 的空字段。"""
    if not target.abstract and src.abstract:
        target.abstract = src.abstract
    if not target.doi and src.doi:
        target.doi = src.doi
    if not target.authors and src.authors:
        target.authors = src.authors
    if not target.venue and src.venue:
        target.venue = src.venue
    if not target.year and src.year:
        target.year = src.year
    if not target.keywords and src.keywords:
        target.keywords = list(src.keywords)
    if not target.fulltext_url and src.fulltext_url:
        target.fulltext_url = src.fulltext_url
    if not target.landing_url and src.landing_url:
        target.landing_url = src.landing_url
    if target.citation_count is None and src.citation_count is not None:
        target.citation_count = src.citation_count
    # OA 状态：只要有一个源说是开放，就标为开放
    if src.oa_status == "open" and target.oa_status != "open":
        target.oa_status = "open"
    # DOI 统一规范化
    target.doi = normalize_doi(target.doi)


RRF_K = 60


def rrf_score(members: list[dict], k: int = RRF_K) -> float:
    """Reciprocal Rank Fusion：对各源原始排名取 1/(k+rank) 求和。

    不依赖各源不可比的相关度分值，只按「在各源里排第几」融合，
    多源都靠前的实体得分高。k=60 是 RRF 原论文的常用常数。
    """
    total = 0.0
    for mem in members:
        rank = mem.get("rank")
        if isinstance(rank, int) and rank >= 1:
            total += 1.0 / (k + rank)
    return total


def rank_results(merged: list[MergedRecord], boost_per_extra_source: float = 0.08,
                 method: str = "score") -> list[MergedRecord]:
    """综合排序：默认「平均相关度 + 多源共现加成」，可选 method="rrf" 按排名融合。

    多源同时命中的实体更可信，给一点加成。最终分数裁剪到 0~1。
    分数构成（_base_score/_source_boost/_final_score/_rrf_score/_best_source_rank）
    全部写进 extra，排序依据可复核；并列时按归一标题/DOI/id 固定顺序。
    同时为每条结果注入「去别处继续找」的外链（知网/学校入口/DOI），
    这只是链接生成，不做任何抓取。
    """
    from .connectors.cnki_links import build_links

    for m in merged:
        base = m.record.score or 0.0
        extra = max(len(m.sources) - 1, 0) * boost_per_extra_source
        m.record.extra["_base_score"] = round(base, 4)
        m.record.extra["_source_boost"] = round(extra, 4)
        m.record.extra["_final_score"] = round(min(base + extra, 1.0), 4)
        m.record.extra["_rrf_score"] = round(rrf_score(m.members), 6)
        ranks = [mem.get("rank") for mem in m.members if isinstance(mem.get("rank"), int)]
        m.record.extra["_best_source_rank"] = min(ranks) if ranks else None
        m.record.extra["links"] = build_links(m.record.title, m.record.doi)

    def primary(m: MergedRecord) -> float:
        if method == "rrf":
            return -m.record.extra["_rrf_score"]
        return -m.record.extra["_final_score"]

    # 并列时按归一标题/DOI/id 固定顺序，保证同一批数据多次运行排序一致
    merged.sort(
        key=lambda m: (
            primary(m),
            -(m.record.year or 0),
            normalize_title(m.record.title),
            m.record.doi or "",
            str(m.record.id or ""),
        )
    )
    return merged
