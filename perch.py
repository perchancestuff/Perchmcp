"""perch as a Python library: the Perchance API without MCP in the middle.

    import perch
    print(perch.run(perch.generator_stats("forge-crm")))   # async tool, sync runner
    api = perch.Perch()                                     # or the client
    print(api.generator_stats("forge-crm"))                 # sync
    print(await api.aops_report(3))                         # async, a- prefix

Every MCP tool is available by name. Results are parsed dicts.
Live/account tools still need start() first, same as MCP.
"""
import asyncio, inspect, json, sys
if not hasattr(sys, "_perch_argv_saved"):
    sys._perch_argv_saved = sys.argv[:]
    sys.argv = [sys.argv[0]]  # keep server.py flag parsing out of your app
import server as _server

def _tools():
    return {n: f for n, f in vars(_server).items()
            if inspect.iscoroutinefunction(f) and not n.startswith("_")}

TOOLS = sorted(_tools())

async def _call(name, *a, **kw):
    r = await _tools()[name](*a, **kw)
    try: return json.loads(r)
    except Exception: return r

def run(coro):
    """Run an async perch call from sync code."""
    return asyncio.run(coro)

class Perch:
    """Sync client; prefix a method with a_ for the async version."""
    def __getattr__(self, name):
        if name.startswith("a") and name[1:] in _tools():
            n = name[1:]
            return lambda *a, **kw: _call(n, *a, **kw)
        if name in _tools():
            return lambda *a, **kw: run(_call(name, *a, **kw))
        raise AttributeError(f"no perch tool {name!r}; see perch.TOOLS")

def __getattr__(name):  # module-level async access: perch.generator_stats(...)
    if name in _tools():
        return lambda *a, **kw: _call(name, *a, **kw)
    raise AttributeError(name)
