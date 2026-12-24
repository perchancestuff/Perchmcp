"""Default profile: full-only tools must be uncallable, not just unlisted."""
import asyncio, os, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
ROOT = Path(__file__).resolve().parent.parent
FULL_ONLY = ["kv_get", "kv_delete", "editable_set", "delete_generator",
             "list_my_generators", "factory_ship", "server_rpc", "create_generator"]

async def probe(env):
    e = {k: v for k, v in os.environ.items() if k not in ("PERCH_PROFILE", "PERCH_READ_ONLY")}
    e.update(env)
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "server.py")], env=e)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            results = {}
            for n in FULL_ONLY:
                try:
                    r = await s.call_tool(n, {})
                    txt = " ".join(getattr(c, "text", str(c)) for c in r.content)
                    results[n] = ("error" if r.isError else "ok", txt[:120])
                except Exception as ex:
                    results[n] = ("exception", str(ex)[:120])
            return names, results

async def main():
    names, results = await probe({})
    assert len(names) == 72, len(names)
    assert not (set(FULL_ONLY) & names), set(FULL_ONLY) & names
    for n, (kind, txt) in results.items():
        assert kind != "ok" and "Unknown tool" in txt, (n, kind, txt)
        print(f"default: {n} uncallable ({kind}) OK")
    names, _ = await probe({"PERCH_PROFILE": "full"})
    assert len(names) == 106 and set(FULL_ONLY) <= names, len(names)
    print("full opt-in: 106 tools, full-only present OK")
    names, results = await probe({"PERCH_READ_ONLY": "1"})
    assert len(names) == 27 and not (set(FULL_ONLY) & names)
    assert all("Unknown tool" in t for _, t in results.values()), results
    print("read-only: 27 tools, full-only uncallable OK")

if __name__ == "__main__":
    asyncio.run(main())
