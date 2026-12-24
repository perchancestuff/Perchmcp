import inspect
"""Registry contract: banner groups, profiles, and tool functions must agree."""
import sys, re, pathlib, asyncio
sys.argv = [sys.argv[0]]
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
import server

tools = {n for n, f in vars(server).items()
         if inspect.iscoroutinefunction(f) and not n.startswith("_")}
src = pathlib.Path(server.__file__).read_text()
groups = [(n, t.split()) for n, t in
          re.findall(r'\(\s*"(Read & analyze|Edit locally|Live session|Sync & save|UI automation|Perchance AI|Plugins|Sharing & meta|Account)"\s*,\s*"([a-z_ ]+)"\s*\)', src)]
grouped = [t for _, ts in groups for t in ts]
errs = []
if len(grouped) != len(set(grouped)): errs.append("duplicate tool in banner groups")
if set(grouped) != tools:
    errs.append(f"banner vs functions differ: only-banner={sorted(set(grouped)-tools)} only-functions={sorted(tools-set(grouped))}")
for name, s in [("read-only", server._READ_ONLY), ("core", server._CORE), ("live", server._LIVE)]:
    if not s <= tools: errs.append(f"{name} has unregistered: {sorted(s-tools)}")
if not server._READ_ONLY <= server._CORE <= server._LIVE: errs.append("profiles not nested")
banned = {"eval_js","start","save_live","push_all","write_live","delete_generator","factory_ship"}
if server._READ_ONLY & banned: errs.append(f"read-only leaks: {server._READ_ONLY & banned}")
print("tools:", len(tools), "| groups:", [(n, len(t)) for n, t in groups], "sum:", len(grouped))
print("profiles:", len(server._READ_ONLY), len(server._CORE), len(server._LIVE), len(tools))
if errs:
    print("REGISTRY_FAIL"); [print(" -", e) for e in errs]; sys.exit(1)
print("REGISTRY_OK")
