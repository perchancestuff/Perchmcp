"""Live regression test for the plugin tools against a test generator.

Usage: python tests/test_plugins.py [generator]   (default fyk0m5rtak)
Needs the browser profile logged into an account that can save it.
"""
import asyncio, json, os, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

GEN = sys.argv[1] if len(sys.argv) > 1 else "fyk0m5rtak"
IMPORTS = {
    "superFetch": "super-fetch-plugin",
    "kv": "kv-plugin",
    "upload": "upload-plugin",
    "dynamicImport": "dynamic-import-plugin",
    "generatorStats": "generator-stats-plugin",
    "commentsPlugin": "comments-plugin",
    "createServerSocket": "server-plugin",
}
results = []

def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  {str(detail)[:300]}"))

async def call(s, name, args=None, timeout=120):
    r = await asyncio.wait_for(s.call_tool(name, args or {}), timeout=timeout)
    txt = "\n".join(getattr(c, "text", str(c)) for c in r.content)
    try:
        return json.loads(txt)
    except Exception:
        return {"raw": txt}

async def main():
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).resolve().parent.parent / "server.py")], env={**os.environ, "PERCH_PROFILE": "full"})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            start = await call(s, "start", {"name": GEN})
            check("start", start.get("ok"), start)
            if not start.get("ok"):
                return finish()
            # ensure plugin imports exist in lists pane
            model = await call(s, "read_live", {"pane": "model"})
            content = model.get("content", "")
            missing = [f"{k} = {{import:{v}}}" for k, v in IMPORTS.items()
                       if f"import:{v}" not in content]
            if missing:
                w = await call(s, "write_live", {
                    "pane": "model",
                    "content": content.rstrip() + "\n" + "\n".join(missing) + "\n"})
                check("add imports", w.get("verified"), w)
                await call(s, "save_live")
                await call(s, "refresh", {"mode": "rebuild"})
                await asyncio.sleep(3)

            r = await call(s, "super_fetch", {"url": "https://example.com/"})
            check("super_fetch", r.get("ok") and r.get("status") == 200, r)

            await call(s, "kv_set", {"folder": "perchtest", "key": "k1",
                                     "value_json": '{"n": 42}'})
            r = await call(s, "kv_get", {"folder": "perchtest", "key": "k1"})
            check("kv set/get", r.get("ok") and (r.get("value") or {}).get("n") == 42, r)
            r = await call(s, "kv_keys", {"folder": "perchtest"})
            check("kv_keys", r.get("ok") and "k1" in (r.get("value") or []), r)
            await call(s, "kv_delete", {"folder": "perchtest", "key": "k1"})
            r = await call(s, "kv_get", {"folder": "perchtest", "key": "k1"})
            check("kv_delete", r.get("ok") and r.get("value") is None, r)

            r = await call(s, "editable_set", {"name": "perch-test", "text": "hello editable"})
            check("editable_set", r.get("ok"), r)
            r = await call(s, "editable_get", {"name": "perch-test"})
            check("editable_get", r.get("ok") and r.get("text") == "hello editable", r)

            r = await call(s, "dynamic_import", {"name": "tutorial", "count": 1})
            check("dynamic_import", r.get("ok") and r.get("results"), r)

            r = await call(s, "generator_stats", {"name": GEN})
            check("generator_stats", r.get("ok") and "views" in r, r)

            r = await call(s, "comments_embed", {"channel": "perch-test"})
            check("comments_embed", r.get("ok") and r.get("html"), r)

            code = ('self.rpc = {echo: (ctx, data) => "echo:" + data};\n'
                    'self.onmessage = (e) => { e.conn.send("msg:" + e.data); };\n'
                    'self.onopen = (e) => {};')
            r = await call(s, "server_set_code", {"code": code})
            check("server_set_code", r.get("ok"), r)
            await asyncio.sleep(4)
            r = await call(s, "server_rpc", {"method": "echo", "data": "hi"})
            check("server_rpc", r.get("ok") and r.get("result") == "echo:hi", r)
            r = await call(s, "server_message", {"data": "ping"})
            check("server_message", r.get("ok") and "msg:ping" in (r.get("events") or []), r)

            await call(s, "stop")
    finish()

def finish():
    failed = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed"
          + (f", FAILED: {', '.join(failed)}" if failed else ""))
    sys.exit(1 if failed else 0)

if __name__=="__main__": asyncio.run(main())
