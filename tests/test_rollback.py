"""Offline guarded-rollback checks: partial publish + opt-in restores snapshot; opt-out does not."""
import asyncio, hashlib, json, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server

def sha(b): return hashlib.sha256(b).hexdigest()

async def run_case(rollback):
    with tempfile.TemporaryDirectory() as td:
        gen = Path(td) / "somegen"; snap = gen / "releases" / "r1"
        (snap / "remote").mkdir(parents=True)
        remote_files = {"main.pjs": b"old-main", "index.html": b"old-html"}
        for rel, data in remote_files.items(): (snap / "remote" / rel).write_bytes(data)
        remote_hashes = {k: sha(v) for k, v in remote_files.items()}
        local_hashes = {"main.pjs": sha(b"new-main"), "index.html": sha(b"old-html"), "src/new.txt": sha(b"new")}
        partial = {"main.pjs": sha(b"new-main"), "index.html": sha(b"old-html")}
        rec = {"release_id": "r1", "generator": "somegen", "local_hashes": local_hashes,
               "remote_hashes": remote_hashes, "deletion_set": [], "delete_remote_only": False,
               "session_epoch": server._SESSION_EPOCH[0]}
        states = iter([partial] * 15 + [remote_hashes, remote_hashes])
        pushes = []
        async def fake_remote(name): return {}, next(states), {}, None
        async def fake_push(name, dry, delete, force, panes, payload=None, delete_allowlist=None):
            pushes.append((payload, delete_allowlist)); return '{"ok": true}'
        async def fake_revalidate(token): return rec, {"main.pjs": b"new-main"}, None
        async def no_sleep(_): return None
        orig = (server._remote_state, server._push_all_impl, server._release_revalidate,
                server._is_dirty, server.WORKSPACE.gen_dir, server.SESSION.generator_name, asyncio.sleep)
        server._remote_state, server._push_all_impl = fake_remote, fake_push
        server._release_revalidate = fake_revalidate
        server._is_dirty = lambda n: False
        server.WORKSPACE.gen_dir = lambda n: gen
        server.SESSION.generator_name = "somegen"
        asyncio.sleep = no_sleep
        server._RELEASE_TOKENS["tok"] = {"generator": "somegen"}
        try:
            out = json.loads(await server.generator_release_confirm("tok", rollback_on_failure=rollback))
        finally:
            (server._remote_state, server._push_all_impl, server._release_revalidate,
             server._is_dirty, server.WORKSPACE.gen_dir, server.SESSION.generator_name, asyncio.sleep) = orig
        return out, pushes, remote_files

async def main():
    out, pushes, remote_files = await run_case(True)
    assert out["release_status"] == "rolled_back", out
    assert out["rollback_performed"] is True and out["rollback_ok"] is True, out
    assert len(pushes) == 2 and pushes[1][0] == remote_files and pushes[1][1] == ["src/new.txt"], pushes
    print("partial publish + opt-in: snapshot restored, added src deleted, original hashes verified OK")
    out, pushes, _ = await run_case(False)
    assert out["release_status"] == "verification_failed" and out["rollback_performed"] is False, out
    assert len(pushes) == 1, pushes
    print("opt-out: no rollback push OK")

if __name__ == "__main__":
    asyncio.run(main())
