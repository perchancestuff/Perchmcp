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

        assert any(t.name == "inspect" for t in tools.tools), (
            "inspect missing from MCP tool list"
        )

        result = await session.call_tool(
            "inspect",
            {
                "operation": "workspace_status",
                "args_json": "{}",
            },
        )

        is_error = getattr(
            result, "isError", getattr(result, "is_error", False)
        )
        assert not is_error, f"inspect workspace_status failed: {result.content}"
        assert result.content, "inspect workspace_status returned no content"


def test_stdio_smoke():
    asyncio.run(_smoke())
