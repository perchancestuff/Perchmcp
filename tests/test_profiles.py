"""Profile sizes after v1.28 inspect and local-file consolidation."""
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
    ({}, 56),
    ({"PERCH_PROFILE": "core"}, 18),
    ({"PERCH_PROFILE": "live"}, 56),
    ({"PERCH_PROFILE": "full"}, 108),
    ({"PERCH_READ_ONLY": "1"}, 12),
]:
    got = count(env)
    assert got == want, (env, got, want)
    print(env or "default", got, "OK")
