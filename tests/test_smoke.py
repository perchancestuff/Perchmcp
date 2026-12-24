"""End-to-end MCP stdio smoke test."""

import asyncio
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent


async def _smoke():
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "server.py")],
    )

    async with stdio_client(params) as (rd, wr), ClientSession(rd, wr) as session:
        await session.initialize()

        tools = await session.list_tools()
        assert any(t.name == "workspace_status" for t in tools.tools), (
            "workspace_status missing from MCP tool list"
        )

        result = await session.call_tool("workspace_status", {})
        is_error = getattr(
            result, "isError", getattr(result, "is_error", False)
        )
        assert not is_error, f"workspace_status failed: {result.content}"
        assert result.content, "workspace_status returned no content"


def test_stdio_smoke():
    asyncio.run(_smoke())
