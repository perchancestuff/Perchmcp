"""Offline checks: symlink src writes, byte-budget refunds, redaction,
push serialization, read-only registration. No network, no browser."""
import asyncio, os, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.api import PerchanceAPI, _DownloadError
from core.browser import BrowserSession

async def symlink_src_rejected():
    api = PerchanceAPI()
    async def manifest(name):
        return {"ok": True, "source": "test",
                "manifest": {"assets/payload.bin": {"key": "k1", "size": 3}}}
    async def download(url, cap=50_000_000):
        return 200, b"abc"
    api._fetch_src_manifest, api._download_capped = manifest, download
    with tempfile.TemporaryDirectory() as td:
        gen = Path(td); outside = Path(td) / "outside"; outside.mkdir()
        (gen / "src").mkdir()
        try:
            (gen / "src" / "assets").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            print("symlink src: skipped, cannot create symlink"); return
        res = await api._pull_src("somegen", gen)
        assert res["ok"] is False, res
        assert "symlink" in res["errors"]["assets/payload.bin"], res
        assert not (outside / "payload.bin").exists()
    print("symlink src write: rejected, nothing written outside OK")

async def failed_download_budget():
    api = PerchanceAPI()
    entries = {f"f{i}.bin": {"key": f"k{i}", "size": 1} for i in range(6)}
    async def manifest(name):
        return {"ok": True, "source": "test", "manifest": entries}
    calls = []
    async def download(url, cap=50_000_000):
        calls.append(cap)
        raise _DownloadError("connection dropped", received=40_000_000)
    api._fetch_src_manifest, api._download_capped = manifest, download
    with tempfile.TemporaryDirectory() as td:
        res = await api._pull_src("somegen", Path(td))
        assert res["ok"] is False
        # 6 x 40MB received = 240MB would exceed budget; later reserves shrink
        assert calls == [50_000_000]*4 + [40_000_000], calls
    print(f"failed downloads count received bytes against budget OK caps={calls}")

def redaction():
    s = BrowserSession._redact
    for raw in ("https://perchance.org/x#edit:collab=SECRET",
                "Navigation failed to https://perchance.org/x#edit:collab=SECRET net::ERR",
                "requestfailed: https://perchance.org/x#edit:collab=SECRET&y=1"):
        out = s(raw)
        assert "SECRET" not in out and "collab=REDACTED" in out, out
    for raw in ("https://perchance.org/x#edit:COLLAB=SECRET",
                "https://perchance.org/x#edit:collab%3DSECRET"):
        assert "SECRET" not in s(raw), s(raw)
    class Fake: collab_key = "SECRETKEY"
    assert "SECRETKEY" not in BrowserSession._redact(Fake(), "bare SECRETKEY here")
    print("collab redaction in URLs and exception strings OK")

async def push_serialized():
    import server
    state = {"active": 0, "peak": 0}
    async def fake_impl(name, dry_run, delete, force, panes_only):
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        await asyncio.sleep(0.05)
        state["active"] -= 1
        return '{"ok": true}'
    orig = server._push_all_impl
    server._push_all_impl = fake_impl
    try:
        await asyncio.gather(
            server.push_all("somegen", dry_run=False),
            server.push_all("somegen", dry_run=False),
            server.push_all("othergen", dry_run=False))
    finally:
        server._push_all_impl = orig
    assert state["peak"] == 2, state  # same gen serialized, other gen parallel
    print("push_all serialized per generator, parallel across generators OK")
    state.update(active=0, peak=0)
    async def fake_undo(name, steps, dry_run):
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        await asyncio.sleep(0.05)
        state["active"] -= 1
        return '{"ok": true}'
    orig_undo = server._undo_impl
    server._undo_impl = fake_undo
    try:
        await asyncio.gather(server.undo("somegen", dry_run=False),
                             server.undo("somegen", dry_run=False),
                             server.undo("othergen", dry_run=False))
    finally:
        server._undo_impl = orig_undo
    assert state["peak"] == 2, state
    print("undo serialized per generator OK")

def readonly_registration():
    code = ("import asyncio, server;"
            "names=sorted(t.name for t in asyncio.run(server.mcp.list_tools()));"
            "print(len(names), sorted(set(names)-server._READ_ONLY),"
            " sorted(server._READ_ONLY-set(names)))")
    env = {**os.environ, "PERCH_READ_ONLY": "1"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, env=env,
                         cwd=str(Path(__file__).resolve().parent.parent))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "23 [] []", out.stdout
    print("read-only registers exactly the 23-tool allowlist OK")

async def gen_dir_symlink_and_dupes():
    api = PerchanceAPI()
    async def manifest(name):
        return {"ok": True, "source": "test",
                "manifest": {"a.bin": {"key": "k1", "size": 1},
                             "A.bin": {"key": "k2", "size": 1}}}
    async def download(url, cap=50_000_000):
        return 200, b"x"
    api._fetch_src_manifest, api._download_capped = manifest, download
    with tempfile.TemporaryDirectory() as td:
        res = await api._pull_src("somegen", Path(td))
        assert res["ok"] is False and len(res["errors"]) == 2, res
    print("case-colliding manifest paths rejected OK")


async def draft_dirty_gate():
    import json, server
    server._DRAFT_DIRTY["g"] = {"src": "test partial"}
    server.SESSION.generator_name = "g"
    r = json.loads(await server.save_live())
    assert r["ok"] is False and r.get("draft_dirty"), r
    r = json.loads(await server.push_src("g", dry_run=False))
    assert r["ok"] is False and r.get("draft_dirty"), r
    r = json.loads(await server.push_all("g", dry_run=False))
    assert r["ok"] is False and r.get("draft_dirty"), r
    server._DRAFT_DIRTY.pop("g", None)
    assert hasattr(server.pull, "__wrapped__") and hasattr(server.write_local, "__wrapped__")
    b = BrowserSession.__new__(BrowserSession); b.collab_key = "SECRETKEY"
    out = b._redact_obj({"a": ["https://x/?collab=SECRETKEY", {"b": "SECRETKEY"}]})
    assert "SECRETKEY" not in str(out), out
    print("draft-dirty gate + workspace serialization + nested redaction OK")

async def main():
    await symlink_src_rejected()
    await failed_download_budget()
    await gen_dir_symlink_and_dupes()
    redaction()
    await push_serialized()
    await draft_dirty_gate()
    readonly_registration()
    print("HARDENING TESTS PASSED")

if __name__ == "__main__":
    asyncio.run(main())

def test_component_dirty_clear():
    import server
    server._DRAFT_DIRTY.clear()
    server._mark_dirty("g", "src", "s"); server._mark_dirty("g", "panes", "p")
    server._clear_dirty("g", {"src"})
    assert server._DRAFT_DIRTY == {"g": {"panes": "p"}}
    server._clear_dirty("g", {"panes"})
    assert server._DRAFT_DIRTY == {}

def test_redact_dict_keys():
    from core.browser import BrowserSession
    b = BrowserSession.__new__(BrowserSession)
    out = b._redact_obj({"https://perchance.org/x?collab=SECRET123": {"a": 1}})
    assert "SECRET123" not in str(out)
