"""学校资源模块离线测试：签名可逆性、配置推导、归一化、过滤、分页与 HTTP 契约。

fixture 为 2026-12-16 对 wxc.metaersp.cn 真实联调响应的缩减样本
（完整探测脚本见 tools/probe_metaersp.py），保留原始信封与字段形状。
全部测试不打真实网络。
"""
import base64
import hashlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import school_resources as sr
from app.main import app

# 真实 getPortalDatabaseRecommendVo 单条缩减样本（中国知网）
CNKI_RAW = {
    "id": 19778, "libraryCode": "041017", "whetherProxy": True,
    "databaseNum": "DB_c87051b988764662b36096d494a49049",
    "databaseName": "中国知网", "customName": "*中国知网",
    "logo": "https://meta-meta.oss-cn-qingdao.aliyuncs.com/db-big-logo/cnki.png",
    "useStatus": 1, "logicDelete": 0,
    "databaseUrl": "https://www.cnki.net/",
    "hotIconList": [{"id": 502, "name": "中文", "styleVo": {"color": "#60F4FF"}}],
    "pcWebsite": {"display": True, "name": "访问地址", "url": "https://www.cnki.net/"},
    "mobileWebsite": {"display": True, "name": "访问地址", "url": "https://www.cnki.net/"},
}


@pytest.fixture(autouse=True)
def _clean_caches():
    sr.LIBRARY_CACHE._d.clear()
    sr.RESOURCES_CACHE._d.clear()
    yield
    sr.LIBRARY_CACHE._d.clear()
    sr.RESOURCES_CACHE._d.clear()


# ---------- 签名 ----------

def _unsign(sign: str) -> str:
    """sign_payload 的逆运算，用于验证签名结构正确（独立实现）。"""
    raw = base64.b64decode(sign)
    nonce, a = raw[:16], bytearray(raw[16:])
    for i in range(len(a) - 2, -1, -1):
        a[i] = (a[i] - a[i + 1] - i) & 255
    for i in range(len(a)):
        r = (i * 3 + 1) % 8
        if r:
            a[i] = ((a[i] >> r) | (a[i] << (8 - r))) & 255
    ks, h = b"", nonce
    while len(ks) < len(a):
        h = hashlib.sha256(h).digest()
        ks += h
    return bytes(x ^ y for x, y in zip(a, ks)).decode("utf-8")


@pytest.mark.parametrize("payload", [
    '{"code":"wxc","time":1797409953}',
    '{"code":"abc-123","time":1}',
    json.dumps({"code": "wxc", "note": "中文与长文本" * 30}, ensure_ascii=False),
])
def test_sign_roundtrip(payload):
    assert _unsign(sr.sign_payload(payload)) == payload


def test_sign_uses_fresh_nonce():
    assert sr.sign_payload("x") != sr.sign_payload("x")


# ---------- 配置 ----------

def test_config_explicit(monkeypatch):
    monkeypatch.setenv("SCHOOL_ERSP_BASE", "https://wxc.metaersp.cn/")
    monkeypatch.setenv("SCHOOL_ERSP_CODE", "wxc")
    assert sr.ersp_config() == ("https://wxc.metaersp.cn", "wxc")


def test_config_derived_from_school_library_url(monkeypatch):
    monkeypatch.delenv("SCHOOL_ERSP_BASE", raising=False)
    monkeypatch.delenv("SCHOOL_ERSP_CODE", raising=False)
    monkeypatch.setenv("SCHOOL_LIBRARY_URL", "https://wxc.metaersp.cn/databaseList")
    assert sr.ersp_config() == ("https://wxc.metaersp.cn", "wxc")


def test_config_disabled(monkeypatch):
    monkeypatch.delenv("SCHOOL_ERSP_BASE", raising=False)
    monkeypatch.delenv("SCHOOL_ERSP_CODE", raising=False)
    monkeypatch.setenv("SCHOOL_LIBRARY_URL", "https://lib.example.edu.cn/")
    assert sr.ersp_config() is None
    monkeypatch.setenv("SCHOOL_ERSP_BASE", "javascript:alert(1)")
    monkeypatch.setenv("SCHOOL_ERSP_CODE", "wxc")
    assert sr.ersp_config() is None


# ---------- 归一化与过滤 ----------

def test_normalize_real_entry():
    item = sr.normalize_entry(CNKI_RAW, "中文数字资源")
    assert item == {
        "name": "*中国知网", "url": "https://www.cnki.net/",
        "tags": ["中文"],
        "logo": "https://meta-meta.oss-cn-qingdao.aliyuncs.com/db-big-logo/cnki.png",
        "category": "中文数字资源",
    }


def test_normalize_guide_list_shape():
    # portalLdbguideList 条目用 styleVoList 而非 hotIconList，且带停用说明字段
    raw = {**CNKI_RAW, "hotIconList": None,
           "styleVoList": [{"color": "#60F4FF", "name": "中文"}],
           "suspensionExplain": None}
    assert sr.normalize_entry(raw)["tags"] == ["中文"]
    assert sr.normalize_entry({**raw, "suspensionExplain": "已停订"}) is None


def test_normalize_fallback_and_reject():
    raw = {**CNKI_RAW, "pcWebsite": {"display": False, "url": "https://x.test/"}}
    assert sr.normalize_entry(raw)["url"] == "https://www.cnki.net/"
    # 伪协议 / 缺失链接 / 已删除 / 停用 / 无名条目一律丢弃
    assert sr.normalize_entry({**CNKI_RAW, "databaseUrl": "javascript:x", "pcWebsite": None}) is None
    assert sr.normalize_entry({**CNKI_RAW, "databaseUrl": "", "pcWebsite": None}) is None
    assert sr.normalize_entry({**CNKI_RAW, "logicDelete": 1}) is None
    assert sr.normalize_entry({**CNKI_RAW, "useStatus": 0}) is None
    assert sr.normalize_entry({**CNKI_RAW, "customName": "", "databaseName": ""}) is None
    assert sr.normalize_entry(None) is None


def test_normalize_salvages_sloppy_school_urls():
    # 联调实测的学校录入笔误：裸域名缺协议、httpps:// 拼错
    raw = {**CNKI_RAW, "pcWebsite": None, "databaseUrl": "www.oxfordjournals.org"}
    assert sr.normalize_entry(raw)["url"] == "https://www.oxfordjournals.org"
    raw = {**CNKI_RAW, "pcWebsite": None, "databaseUrl": "httpps://cdnsciencepub.com"}
    assert sr.normalize_entry(raw)["url"] == "https://cdnsciencepub.com"
    raw = {**CNKI_RAW, "pcWebsite": None, "databaseUrl": "connectsci.au"}
    assert sr.normalize_entry(raw)["url"] == "https://connectsci.au"
    # 含空格 / 非域名文本不猜测
    assert sr.normalize_entry({**CNKI_RAW, "pcWebsite": None, "databaseUrl": "见校园网通知"}) is None


def test_filter_resources():
    items = [
        {"name": "*中国知网", "url": "https://a", "tags": ["中文"]},
        {"name": "IEEE-ASPP", "url": "https://b", "tags": ["外文"]},
        {"name": "Springer电子期刊", "url": "https://c", "tags": ["外文", "共享"]},
    ]
    assert [r["name"] for r in sr.filter_resources(items, "ieee")] == ["IEEE-ASPP"]
    assert [r["name"] for r in sr.filter_resources(items, "", "外文")] == ["IEEE-ASPP", "Springer电子期刊"]
    assert sr.filter_resources(items, "知网", "外文") == []
    assert len(sr.filter_resources(items)) == 3


# ---------- 清单拉取（MockTransport，无真实网络） ----------

def _mock_client(guide_blocks: list[dict]):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if path.endswith("/edge/time/v1.5/timestamp"):
            return httpx.Response(200, json={"flag": True, "code": 200, "data": {"timestamp": 1797409953}})
        if path.endswith("/edge/librarySite/v1.5/getByDomainCode"):
            body = json.loads(request.content)
            assert _unsign(body["sign"]).startswith('{"code":"wxc"')
            return httpx.Response(200, json={"flag": True, "code": 200, "data": {
                "libraryCode": "041017", "libraryName": "皖西学院", "domainCode": "wxc"}})
        if path.endswith("/edge/ldb/v1.5/portalLdbguideList"):
            assert request.headers.get("libraryCode") == "041017"
            return httpx.Response(200, json={"flag": True, "code": 200, "data": guide_blocks})
        raise AssertionError(f"unexpected path {path}")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), calls


def test_fetch_guide_list_dedup_children_and_cache():
    import asyncio

    ieee = {**CNKI_RAW, "customName": "IEEE-ASPP", "databaseName": "IEEE-ASPP",
            "databaseUrl": "https://ieeexplore.ieee.org/", "pcWebsite": None,
            "hotIconList": [{"name": "外文"}]}
    child = {**CNKI_RAW, "customName": "中国知网（镜像）",
             "databaseUrl": "http://211.70.160.151/kns55/brief/result.aspx", "pcWebsite": None}
    blocks = [
        {"layout": "left", "tagSet": [
            {"customTagName": "中文数字资源",
             "portalGuideVoList": [CNKI_RAW, {**CNKI_RAW, "childDatabaseList": [child]}, CNKI_RAW]},
        ]},
        {"layout": "right", "tagSet": [
            {"customTagName": "外文数字资源", "portalGuideVoList": [ieee]},
        ]},
    ]
    client, calls = _mock_client(blocks)
    inst = sr.SchoolResources("https://wxc.metaersp.cn", "wxc", client=client)

    async def run():
        first = await inst.fetch()
        second = await inst.fetch()  # 命中缓存，不再打接口
        await client.aclose()
        return first, second

    first, second = asyncio.run(run())
    assert first["library_name"] == "皖西学院"
    names = [r["name"] for r in first["resources"]]
    assert names == ["*中国知网", "中国知网（镜像）", "IEEE-ASPP"]  # 重复登记去重、子库展开
    assert first["resources"][0]["category"] == "中文数字资源"
    assert first["resources"][2]["category"] == "外文数字资源"
    assert second == first
    assert sum(p.endswith("portalLdbguideList") for p in calls) == 1


def test_fetch_upstream_error(monkeypatch):
    import asyncio

    def handler(request):
        return httpx.Response(200, json={"flag": False, "message": "机构不存在"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    inst = sr.SchoolResources("https://wxc.metaersp.cn", "wxc", client=client)

    async def run():
        try:
            await inst.fetch()
        finally:
            await client.aclose()

    with pytest.raises(sr.SchoolResourcesError, match="机构不存在"):
        asyncio.run(run())


# ---------- HTTP 契约 ----------

def test_endpoint_disabled(monkeypatch):
    monkeypatch.delenv("SCHOOL_ERSP_BASE", raising=False)
    monkeypatch.delenv("SCHOOL_ERSP_CODE", raising=False)
    monkeypatch.setenv("SCHOOL_LIBRARY_URL", "")
    with TestClient(app) as client:
        data = client.get("/api/school/resources").json()
    assert data == {"enabled": False, "resources": [], "total": 0}


def test_endpoint_enabled_with_filter(monkeypatch):
    monkeypatch.setenv("SCHOOL_ERSP_BASE", "https://wxc.metaersp.cn")
    monkeypatch.setenv("SCHOOL_ERSP_CODE", "wxc")

    async def fake_fetch(self):
        return {
            "library_name": "皖西学院", "library_code": "041017",
            "fetched_at": "2026-12-16T12:00:00+0800",
            "resources": [
                {"name": "*中国知网", "url": "https://www.cnki.net/", "tags": ["中文"], "logo": ""},
                {"name": "IEEE-ASPP", "url": "https://ieeexplore.ieee.org/", "tags": ["外文"], "logo": ""},
            ],
        }

    monkeypatch.setattr(sr.SchoolResources, "fetch", fake_fetch)
    with TestClient(app) as client:
        data = client.get("/api/school/resources", params={"kw": "ieee"}).json()
        assert data["enabled"] and data["library_name"] == "皖西学院"
        assert data["total"] == 1 and data["resources"][0]["name"] == "IEEE-ASPP"
        assert data["nav_url"] == "https://wxc.metaersp.cn/databaseList"
        all_data = client.get("/api/school/resources").json()
        assert all_data["total"] == 2


def test_endpoint_upstream_failure(monkeypatch):
    monkeypatch.setenv("SCHOOL_ERSP_BASE", "https://wxc.metaersp.cn")
    monkeypatch.setenv("SCHOOL_ERSP_CODE", "wxc")

    async def fake_fetch(self):
        raise sr.SchoolResourcesError("导航站请求失败：ConnectTimeout")

    monkeypatch.setattr(sr.SchoolResources, "fetch", fake_fetch)
    with TestClient(app) as client:
        resp = client.get("/api/school/resources")
    assert resp.status_code == 502
    assert "导航站" in resp.json()["detail"]