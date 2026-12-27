"""Offline brand hardening: validation, partial-failure honesty. No network."""
import asyncio, json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server

def validation():
    assert server._icon_ok("https://user.uploads.dev/file/abc123.png")
    assert server._icon_ok("https://user.uploads.dev/file/abc123.jpg")
    for bad in ("http://user.uploads.dev/file/a.png",
                "https://evil.example/file/a.png",
                "https://user.uploads.dev.evil.example/file/a.png",
                "https://user.uploads.dev/file/a.svg",
                "https://user.uploads.dev/other/a.png"):
        assert not server._icon_ok(bad), bad
    assert server._brand_value_ok("Forge")
    for bad in ("a\nb", "a{b}", "a[b]", "", "  "):
        assert not server._brand_value_ok(bad), repr(bad)
    assert server._brand_tags_ok("game, forge, ai-tool")
    assert not server._brand_tags_ok("game, {import:x}")
    os.environ["PERCH_BRAND_NAME"] = "bad\n{import:x}"
    try:
        assert server._brand_config()["brand"] != "bad\n{import:x}"
    finally:
        del os.environ["PERCH_BRAND_NAME"]
    print("brand validation: icon host/scheme/ext, DSL rejection, env ignored OK")

async def partial_failure():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for n in ("forge-a", "forge-b", "forge-c"):
            (root / n).mkdir(); (root / n / "main.pjs").write_text("title\n  x\n")
        old_root, old_fn = server.WORKSPACE.root, server.brand_generator
        async def fake(name, publish=False, dry_run=True, force=False):
            if name == "forge-b":  # remote edit since pull: untouched, reported
                return json.dumps({"ok": False, "published": False,
                                   "error": "remote diverged; pull/diff first"})
            return json.dumps({"ok": True, "published": True, "snapshot": f"snap-{name}"})
        server.WORKSPACE.root, server.brand_generator = root, fake
        try:
            out = json.loads(await server.brand_my_generators(
                filter="forge", publish=True, dry_run=False))
        finally:
            server.WORKSPACE.root, server.brand_generator = old_root, old_fn
    assert out["ok"] is False, out
    assert out["failed"] == ["forge-b"], out
    assert out["published"] == ["forge-a", "forge-c"], out
    assert out["names"] == out["will_write"] == ["forge-a", "forge-b", "forge-c"], out
    assert out["snapshots"] == {"forge-a": "snap-forge-a", "forge-c": "snap-forge-c"}, out
    print("batch partial failure: ok=false, failed named, others published+snapshot OK")

if __name__ == "__main__":
    validation()
    asyncio.run(partial_failure())
    print("BRAND_HARDENING_OK")
