import asyncio, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
    p = StdioServerParameters(command=sys.argv[1] if len(sys.argv)>1 else sys.executable, args=["server.py"])
    async with stdio_client(p) as (rd, wr):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("tools:", len(tools.tools))
            r = await s.call_tool("workspace_status", {})
            print("call ok:", not getattr(r, "is_error", getattr(r, "isError", False)), str(r.content)[:120])
asyncio.run(main())
