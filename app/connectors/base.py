"""Connector 基类与注册表。

新增数据源只需：继承 BaseConnector，实现 search()，用 @register 注册。
"""
from __future__ import annotations

import abc
import asyncio
import os
from typing import ClassVar
from urllib.parse import urlparse

import httpx

from .. import __version__
from ..models import PaperRecord

# 共享的 httpx 客户端配置：统一 UA + 合理超时
DEFAULT_HEADERS = {
    "Accept": "application/json",
}


PLACEHOLDER_EMAIL = "noreply@example.com"


def metadata_email() -> str:
    """OpenAlex / Crossref 等礼貌池（polite pool）要求的联系邮箱。

    优先读 METADATA_EMAIL 环境变量；未配置时退回项目现有占位邮箱
    （与 Unpaywall 增强、引文网络所用一致）。
    待补充：运营者真实邮箱——设置 METADATA_EMAIL 环境变量后即生效，
    无需改代码。
    """
    return (
        os.environ.get("METADATA_EMAIL", "").strip()
        or PLACEHOLDER_EMAIL
    )


def is_placeholder_email() -> bool:
    """当前是否仍在使用占位邮箱。

    占位邮箱会让 Unpaywall 的开放获取查询直接失败（上游拒收 example.com），
    前端「开放获取」标记会静默全空。健康检查把它暴露成告警，避免把
    「没配置」误读成「这批论文都不开放」。
    """
    email = metadata_email().strip().lower()
    return not email or email.endswith("@example.com")


def openalex_api_key() -> str:
    """可选 OpenAlex API key（env: OPENALEX_API_KEY）。

    OpenAlex 支持匿名调用，但有日/秒级额度；配置 key 后额度更高。
    未配置时返回空串，所有调用保持原行为，不带 api_key 参数。
    """
    return os.environ.get("OPENALEX_API_KEY", "").strip()


def user_agent() -> str:
    """构造 UA：mailto 部分动态取 metadata_email()，env 改动对新连接生效。

    站点标识默认不出现在 UA 里；自部署时可通过 METASEARCH_SITE
    环境变量注入自己的主页地址（礼貌池惯例是「项目页 + 联系邮箱」）。
    """
    ua = f"AcademicMetasearch/{__version__}"
    site = os.environ.get("METASEARCH_SITE", "").strip()
    if site:
        ua += f" ({site})"
    return f"{ua} (mailto:{metadata_email()})"


def school_library_url() -> str:
    """「学校」跳转按钮的目标图书馆主页。

    默认关闭（返回空串，前端不渲染该按钮）。自部署时通过
    SCHOOL_LIBRARY_URL 环境变量配置本单位图书馆地址，例如：
        set SCHOOL_LIBRARY_URL=https://lib.example.edu.cn/
    """
    url = os.environ.get("SCHOOL_LIBRARY_URL", "").strip()
    parsed = urlparse(url)
    return url if parsed.scheme in {"http", "https"} and parsed.netloc else ""


class BaseConnector(abc.ABC):
    name: ClassVar[str] = ""
    label: ClassVar[str] = ""          # 前端展示名
    entity_type: ClassVar[str] = "paper"
    base_url: ClassVar[str] = ""
    enabled: ClassVar[bool] = True
    timeout: ClassVar[float] = 15.0

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    @abc.abstractmethod
    async def search(self, query: str, limit: int = 20) -> list[PaperRecord]:
        """执行检索，返回归一化的 PaperRecord 列表（rank 从 1 起）。"""
        raise NotImplementedError

    def normalize_score(self, rank: int) -> float:
        """把来源侧排名映射成 0~1 的相关度。越靠前越接近 1。"""
        from math import exp
        return round(exp(-0.15 * (max(rank, 1) - 1)), 4)


REGISTRY: dict[str, type[BaseConnector]] = {}


def register(cls: type[BaseConnector]) -> type[BaseConnector]:
    if not cls.name:
        raise ValueError(f"{cls.__name__} 缺少 name")
    if cls.name in REGISTRY and REGISTRY[cls.name] is not cls:
        raise ValueError(f"数据源名称重复: {cls.name}")
    REGISTRY[cls.name] = cls
    return cls


def build_clients(timeout: float = 15.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={**DEFAULT_HEADERS, "User-Agent": user_agent()},
        timeout=httpx.Timeout(timeout, connect=8.0),
        follow_redirects=True,
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
    )


# 应用级共享客户端（N2）：整个服务生命周期复用连接池。
_SHARED_CLIENT: httpx.AsyncClient | None = None
_SHARED_CLIENT_LOCK = asyncio.Lock()


def get_shared_client() -> httpx.AsyncClient:
    """取应用级共享 httpx 客户端，惰性创建。

    此前每次检索 async with build_clients(...) 新建客户端：一次检索
    对 10 个源各做一轮 TCP+TLS 握手，连接无法跨请求复用。共享后握手
    只发生一次；per-source 超时仍由 aggregator._run_one 的 wait_for
    按 connector 自身 timeout 强制，不受共享超时影响。
    """
    global _SHARED_CLIENT
    if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
        timeout = max((c.timeout for c in REGISTRY.values()), default=15.0)
        _SHARED_CLIENT = build_clients(timeout)
    return _SHARED_CLIENT


async def close_shared_client() -> None:
    """服务关闭时释放共享连接池（FastAPI / MCP lifespan 调用）。"""
    global _SHARED_CLIENT
    async with _SHARED_CLIENT_LOCK:
        if _SHARED_CLIENT is not None and not _SHARED_CLIENT.is_closed:
            await _SHARED_CLIENT.aclose()
        _SHARED_CLIENT = None
