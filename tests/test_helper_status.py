"""ai_helper_ask busy detection vs aiAgentClient.js CLIENT_STATUS lines."""
import os, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
CODE = "import server; print(repr(server._HELPER_BUSY_STATUS))"
out = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True, cwd=ROOT)
assert out.returncode == 0, out.stderr
prefixes = eval(out.stdout.strip())
# Verbatim status lines from aiAgentClient.js CLIENT_STATUS, 2026-12-31.
BUSY = [
    "upgrading chat to the new AI model…",
    "switching to the updated AI model…",
    "switching to backup AI model due to provider outage…",
    "returning chat to primary AI model…",
    "repairing chat session…",
    "resuming after a server restart…",
    "waiting for a free slot…",
    "condensing the conversation (it's getting long)…",
]
for line in BUSY:
    assert line.lower().startswith(prefixes), line
browser_src = (ROOT / "core" / "browser.py").read_text()
assert "_HELPER_FRAME_HOOK" in browser_src
assert "add_init_script(_HELPER_FRAME_HOOK)" in browser_src
hook = browser_src.split("_HELPER_FRAME_HOOK = ", 1)[1].split(chr(10) + "class ", 1)[0]
assert "ev.type === 'status'" in hook
assert "routingKey" not in hook and "text-delta" not in hook
server_src = (ROOT / "server.py").read_text()
assert "raw_status" in server_src and "__perchHelperFrames" in server_src
print("helper status ok", len(prefixes))
