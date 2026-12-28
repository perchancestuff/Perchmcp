"""Offline HTTP transport test: handshake, auth, profile refusal."""
import json, os, subprocess, sys, time, urllib.request, urllib.error

PORT = 18765
BASE = f"http://127.0.0.1:{PORT}"

def post(path, body, token=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream",
                 **({"Authorization": "Bearer " + token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "1"}}}

def main():
    env = {**os.environ, "PERCH_HTTP_TOKEN": "test123"}
    proc = subprocess.Popen([sys.executable, "server.py", f"--http=127.0.0.1:{PORT}",
                             "--profile=core"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(BASE + "/healthz", timeout=2) as r:
                    assert json.load(r)["ok"]; break
            except Exception:
                time.sleep(0.2)
        else:
            raise AssertionError("server never came up")
        code, _ = post("/mcp", INIT)
        assert code == 401, f"no-token expected 401 got {code}"
        code, body = post("/mcp", INIT, "wrong")
        assert code == 401, f"wrong-token expected 401 got {code}"
        code, body = post("/mcp", INIT, "test123")
        assert code == 200 and '"perch"' in body, body[:300]
        print("http transport ok: healthz, 401s, initialize")
    finally:
        proc.terminate()

    # full profile over HTTP refused without override
    r = subprocess.run([sys.executable, "server.py", "--http=127.0.0.1:18766",
                        "--profile=full"], capture_output=True, text=True, timeout=20)
    assert "refused" in (r.stderr + r.stdout), r.stderr[-300:]
    # non-loopback without token refused
    env2 = {k: v for k, v in os.environ.items() if k != "PERCH_HTTP_TOKEN"}
    r = subprocess.run([sys.executable, "server.py", "--http=0.0.0.0:18767",
                        "--profile=core"], capture_output=True, text=True,
                       timeout=20, env=env2)
    assert "PERCH_HTTP_TOKEN" in (r.stderr + r.stdout), r.stderr[-300:]
    env3 = {**env2, "PERCH_HTTP_ALLOWED_HOSTS": "x.example"}
    r = subprocess.run([sys.executable, "server.py", "--http=127.0.0.1:18768",
                        "--profile=core"], capture_output=True, text=True,
                       timeout=20, env=env3)
    assert "PERCH_HTTP_ALLOWED_HOSTS" in (r.stderr + r.stdout), r.stderr[-300:]
    print("http refusals ok: full profile, non-loopback and tunnel no token")

if __name__ == "__main__":
    main()
