import asyncio, json, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
NAME = "fyk0m5rtak"
GEN = ROOT / ".perchance-workspace" / NAME

async def call(s, name, args=None):
    r = await asyncio.wait_for(s.call_tool(name, args or {}), timeout=300)
    txt = "\n".join(getattr(c, "text", str(c)) for c in r.content)
    try: return json.loads(txt)
    except Exception: return {"raw": txt}

async def main():
    params = StdioServerParameters(command=sys.executable,
                                   args=[str(ROOT / "server.py")])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            pull = await call(s, "pull", {"name": NAME, "force": True})
            print("pull ok:", pull.get("ok"))
            start = await call(s, "start", {"name": NAME})
            print("start ok:", start.get("ok", start))
            main_pjs = GEN / "main.pjs"
            orig = main_pjs.read_text()
            try:
                main_pjs.write_text(orig + "\n// baseline push test\n")
                p1 = await call(s, "push_all", {"name": NAME, "dry_run": False})
                print("push1 ok:", p1.get("ok"), "verified:", p1.get("verified"),
                      "baseline_files:", p1.get("baseline_files"))
                assert p1.get("ok") and p1.get("verified"), p1

                main_pjs.write_text(orig + "\n// baseline push test 2\n")
                p2 = await call(s, "push_all", {"name": NAME, "dry_run": False})
                print("push2 ok:", p2.get("ok"), "verified:", p2.get("verified"),
                      "diverged:", (p2.get("plan") or {}).get("remote_diverged"))
                assert p2.get("ok") and p2.get("verified"), p2
                print("TWO PUSHES PASSED")

                undo = await call(s, "undo", {"name": NAME, "dry_run": False})
                print("undo ok:", undo.get("ok"), "|", str(undo.get("note"))[:100])
                assert undo.get("ok"), undo
                assert undo["pushed"]["ok"], undo
                print("UNDO PASSED")
            finally:
                main_pjs.write_text(orig)
                back = await call(s, "push_all", {"name": NAME, "dry_run": False, "force": True})
                print("restore push ok:", back.get("ok"), "verified:", back.get("verified"))
                await call(s, "stop")

if __name__ == "__main__":
    asyncio.run(main())
