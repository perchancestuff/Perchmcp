import asyncio, json, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def call(s, name, args=None):
    print(f"\n=== {name} {args or ''} ===")
    try:
        r = await asyncio.wait_for(s.call_tool(name, args or {}), timeout=90)
        txt = "\n".join(getattr(c, "text", str(c)) for c in r.content)
        print(txt[:3000])
        try: return json.loads(txt)
        except Exception: return {"raw": txt}
    except Exception as e:
        print("FAILED:", type(e).__name__, e)
        return {"ok": False, "error": str(e)}

async def main():
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).resolve().parent.parent / "server.py")])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = [t.name for t in (await s.list_tools()).tools]
            print("tools:", tools)
            print("console_errors exposed:", "console_errors" in tools)

            await call(s, "pull", {"name": "tutorial"})
            start = await call(s, "start", {"name": "tutorial"})
            if not start.get("ok", True):
                print("\nSTART FAILED - stopping test, paste this output")
                return
            await call(s, "status")
            await call(s, "console_errors")
            before = await call(s, "read_live", {"pane": "model"})
            content = before.get("content", "")
            if content:
                marker = "\n// perch verify test\n"
                test = content if marker.strip() in content else content + marker
                w = await call(s, "write_live", {"pane": "model", "content": test})
                print("\nVERIFIED:", w.get("verified"), "| ok:", w.get("ok"),
                      "| source:", w.get("verify_source"),
                      "| expected:", w.get("expected_chars"), "actual:", w.get("actual_chars"))
                # restore original
                await call(s, "write_live", {"pane": "model", "content": content})
            else:
                print("\nNo live content read, skipping write test")
            await call(s, "console_errors")
            await call(s, "stop")
    print("\nTEST DONE")

asyncio.run(main())
