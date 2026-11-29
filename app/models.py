"""统一数据模型：所有 connector 的输出都必须映射成 PaperRecord。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from enum import Enum
from typing import Any

# 可接受的最晚年份：留 5 年余量，既容纳「在线优先出版」的跨年标注，
# 又能挡掉 20245 这类明显脏数据。
_MAX_PLAUSIBLE_YEAR = date.today().year + 5


class EntityType(str, Enum):
    PAPER = "paper"
    DATASET = "dataset"
    DATAPAPER = "datapaper"


class OaStatus(str, Enum):
    OPEN = "open"
    CLOSED = "closed"
    UNKNOWN = "unknown"


@dataclass
class PaperRecord:
    """一条学术实体记录（论文 / 数据集 / 数据论文）。"""

    source: str                                  # 来源 connector 名
    title: str
    id: str = ""                                 # 来源侧 id
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    venue: str | None = None
    abstract: str | None = None
    keywords: list[str] = field(default_factory=list)
    type: str = EntityType.PAPER.value
    oa_status: str = OaStatus.UNKNOWN.value
    fulltext_url: str | None = None              # 仅开放获取来源填写
    landing_url: str | None = None               # 详情页
    citation_count: int | None = None
    score: float = 0.0                           # 归一化相关度 0~1
    rank: int = 0                                # 来源侧原始排名（1 起）
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        # DOI 统一归一化成裸 DOI（10.xxx/yyy）：
        # OpenAlex / Crossref / Semantic Scholar 等 connector 写入的是
        # https://doi.org/xxx 形式，而合并阶段 _fill 又会规范化成裸 DOI，
        # 导致同一字段两种格式在同一次检索结果里并存（实测 34 条 URL 形式
        # + 10 条裸形式）。构造时统一口径，展示层按需再拼完整 URL。
        if self.doi:
            from .normalize import normalize_doi
            self.doi = normalize_doi(self.doi)

        # 轻量运行时校验：上游 connector 返回异常类型时归一化为安全值，
        # 防止排序/合并阶段 TypeError。
        if self.year is not None and not isinstance(self.year, int):
            try:
                self.year = int(self.year)
            except (ValueError, TypeError):
                self.year = None
        # 年份合法性：上游偶尔给出 20、-5、20245 之类脏值；保留会让这些记录
        # 按年份排序时排到最前/最后，也会让「同标题不同年」被判成不同论文。
        if self.year is not None and not (1000 <= self.year <= _MAX_PLAUSIBLE_YEAR):
            self.year = None
        if self.citation_count is not None:
            try:
                self.citation_count = int(self.citation_count)
                if self.citation_count < 0:
                    self.citation_count = None
            except (ValueError, TypeError):
                self.citation_count = None
        if not isinstance(self.score, (int, float)):
            self.score = 0.0
        else:
            self.score = max(0.0, min(float(self.score), 1.0))
        if not isinstance(self.authors, list):
            self.authors = []
        if not isinstance(self.keywords, list):
            self.keywords = []

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MergedRecord:
    """合并后的结果：多源命中同一实体。"""

    record: PaperRecord
    sources: list[str] = field(default_factory=list)
    all_ids: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = self.record.to_dict()
        d["sources"] = self.sources
        d["all_ids"] = self.all_ids
        return d
