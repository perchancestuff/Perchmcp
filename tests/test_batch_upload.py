import asyncio, json, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def call(s, name, args=None, timeout=180):
    r = await asyncio.wait_for(s.call_tool(name, args or {}), timeout=timeout)
    txt = "\n".join(getattr(c, "text", str(c)) for c in r.content)
    print(f"\n=== {name} ===\n{txt[:2000]}")
    try: return json.loads(txt)
    except Exception: return {"raw": txt}

async def main():
    params = StdioServerParameters(command=sys.executable,
        args=[str(Path(__file__).resolve().parent.parent / "server.py")])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = [t.name for t in (await s.list_tools()).tools]
            print(len(tools), "tools; hover:", "hover" in tools)
            start = await call(s, "start", {"name": "fyk0m5rtak"})
            if not start.get("ok", True):
                print("START FAILED"); return
            steps = [
                {"action": "read", "pane": "model", "offset": 1, "limit": 3},
                {"action": "grep", "pane": "model", "pattern": "import"},
                {"action": "errors"},
                {"action": "hover", "selector": "body"},
                {"action": "status"},
            ]
            b = await call(s, "batch", {"steps_json": json.dumps(steps)})
            print("\nBATCH completed:", b.get("completed"), "/", b.get("steps"))
            up = await call(s, "upload_perchance",
                {"content": "<h1>perch upload test</h1>", "expires": "1h",
                 "content_type": "text/html"})
            print("\nUPLOAD ok:", up.get("ok"), "verified:", up.get("verified"),
                  "bytes:", up.get("readback_bytes"))
            if up.get("deletion_url"):
                await call(s, "delete_upload", {"deletion_url": up["deletion_url"]})
            await call(s, "stop")

asyncio.run(main())
