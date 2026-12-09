"""MCP stdio 生命周期与工具参数边界的离线测试。"""
import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_mcp_stdio_lifecycle_and_tool_list():
    async def run():
        params = StdioServerParameters(command=sys.executable, args=["mcp_server.py"])
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools = await session.list_tools()
            assert {t.name for t in tools.tools} == {
                "metasearch", "citations", "oa_lookup", "list_sources",
                "import_bibliography", "export_bibliography",
                "campus_search", "campus_download"
            }
            response = await session.call_tool(
                "oa_lookup", {"doi": "https://example.com/not-a-doi"}
            )
            payload = json.loads(response.content[0].text)
            assert "格式不正确" in payload["error"]
            imported = await session.call_tool("import_bibliography", {
                "text": "TY  - JOUR\nTI  - 中文题录\nAU  - 张三\nPY  - 2024\nER  -\n",
                "format": "ris",
            })
            records = json.loads(imported.content[0].text)
            assert records["total"] == 1
            exported = await session.call_tool("export_bibliography", {
                "records": records["results"], "format": "csl-json",
            })
            result = json.loads(exported.content[0].text)
            assert json.loads(result["content"])[0]["title"] == "中文题录"
            # 未经检索就下载必须被拒绝，且不发出任何网络请求
            no_search = await session.call_tool("campus_download", {"pick": 1})
            payload = json.loads(no_search.content[0].text)
            assert payload["ok"] is False
            assert "campus_search" in payload["error"]
    asyncio.run(run())
