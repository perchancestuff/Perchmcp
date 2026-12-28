"""Profile sizes after brand tools."""
import os, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE = "import asyncio, server; print(len(asyncio.run(server.mcp.list_tools())))"

def count(env):
    e = {k: v for k, v in os.environ.items()
         if k not in ("PERCH_PROFILE", "PERCH_READ_ONLY")}
    e.update(env)
    out = subprocess.run(
        [sys.executable, "-c", CODE],
        capture_output=True, text=True, env=e, cwd=ROOT
    )
    assert out.returncode == 0, out.stderr
    return int(out.stdout.strip())

for env, want in [
    ({}, 52),
    ({"PERCH_PROFILE": "core"}, 18),
    ({"PERCH_PROFILE": "live"}, 52),
    ({"PERCH_PROFILE": "full"}, 121),
    ({"PERCH_READ_ONLY": "1"}, 11),
]:
    got = count(env)
    assert got == want, (env, got, want)
    print(env or "default", got, "OK")

# TOOL_GROUPS must name every full-profile tool exactly once (banner/README counts)
CODE2 = ("import asyncio, server;"
         "names={t.name for t in asyncio.run(server.mcp.list_tools())};"
         "grouped=[n for _,g in server.TOOL_GROUPS for n in g.split()];"
         "print(sorted(names-set(grouped))); print(sorted(set(grouped)-names));"
         "print(len(grouped)-len(set(grouped)))")
e={k:v for k,v in os.environ.items() if k not in ("PERCH_PROFILE","PERCH_READ_ONLY")}
e["PERCH_PROFILE"]="full"
out=subprocess.run([sys.executable,"-c",CODE2],capture_output=True,text=True,env=e,cwd=ROOT)
assert out.returncode==0, out.stderr
assert out.stdout.strip().splitlines()==["[]","[]","0"], out.stdout
print("TOOL_GROUPS complete OK")
