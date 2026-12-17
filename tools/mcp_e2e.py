"""MCP 协议层端到端验证：以 DSH 将采用的方式（stdio 子进程）连接并调用。"""
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# 以 `python tools/mcp_e2e.py` 运行时 sys.path[0] 是 tools/，补项目根才能导入 app
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.connectors import REGISTRY

PARAMS = StdioServerParameters(
    command=sys.executable,
    args=["mcp_server.py"],
    cwd=str(Path(__file__).resolve().parents[1]),
    # mcp 默认只传白名单环境变量，宿主设置的 METADATA_EMAIL 会被丢掉，
    # 导致上游请求用占位邮箱；本地自测显式继承完整环境。
    env=dict(os.environ),
)


async def main():
    async with stdio_client(PARAMS) as (read, write), \
            ClientSession(read, write) as session:
            init = await session.initialize()
            name = init.serverInfo.name
            print(f"握手 PASS: server={name}")

            tools = await session.list_tools()
            names = sorted(t.name for t in tools.tools)
            assert set(names) >= {
                "metasearch", "citations", "oa_lookup", "list_sources",
                "import_bibliography", "export_bibliography",
            }, names
            print(f"list_tools PASS: {names}")

            res = await session.call_tool("metasearch", {"q": "soil moisture sensor", "limit": 3})
            data = res.content[0].text
            d = json.loads(data)
            assert d["total"] > 0 and len(d["results"]) == d["total"]
            print(f"metasearch 调用 PASS: total={d['total']}, 首条={d['results'][0]['title'][:36]}")

            res = await session.call_tool("citations", {"id": "10.13031/2013.21723", "limit": 3})
            d = json.loads(res.content[0].text)
            assert d["work_id"] == "W2039635063"
            print(f"citations 调用 PASS: citing={len(d['citing'])}")

            res = await session.call_tool("list_sources", {})
            d = json.loads(res.content[0].text)
            # 源数量随注册表增长（曾硬编码 14，DBLP/PubMed 接入后过期）
            assert len(d["sources"]) == len(REGISTRY), (
                len(d["sources"]), len(REGISTRY))
            assert {"hal", "osti", "ntrs", "inspire", "dblp", "pubmed"} <= {
                s["name"] for s in d["sources"]
            }
            print(f"list_sources 调用 PASS: {len(d['sources'])} 源")

    print("\nMCP 协议层端到端全 PASS")


asyncio.run(main())
