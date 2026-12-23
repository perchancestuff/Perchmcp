import asyncio, json, sys
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
GEN = ROOT / ".perchance-workspace" / "perch-reader"

async def call(s, name, args=None):
    r = await asyncio.wait_for(s.call_tool(name, args or {}), timeout=120)
    txt = "\n".join(getattr(c, "text", str(c)) for c in r.content)
    try: return json.loads(txt)
    except Exception: return {"raw": txt}

async def main():
    params = StdioServerParameters(command=sys.executable,
                                   args=[str(ROOT / "server.py")])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            pull = await call(s, "pull", {"name": "perch-reader"})
            print("pull ok:", pull.get("ok"), "baseline_files:", pull.get("baseline_files"))
            main_pjs = GEN / "main.pjs"
            orig = main_pjs.read_text()
            try:
                main_pjs.write_text(orig + "\n// baseline test comment\n")
                dry = await call(s, "push_all", {"name": "perch-reader", "dry_run": True})
                div = (dry.get("plan") or {}).get("remote_diverged")
                print("local edit only, diverged:", div)
                assert div == [], div

                bp = GEN / ".perch-baseline.json"
                base = json.loads(bp.read_text())
                base["files"]["main.pjs"] = "0" * 64  # simulate browser edit since pull
                bp.write_text(json.dumps(base, indent=2))

                dry2 = await call(s, "push_all", {"name": "perch-reader", "dry_run": True})
                div2 = (dry2.get("plan") or {}).get("remote_diverged")
                print("simulated browser edit, diverged:", div2)
                assert div2 and div2[0]["file"] == "main.pjs", div2

                applied = await call(s, "push_all", {"name": "perch-reader", "dry_run": False})
                print("apply refused:", applied.get("ok") is False,
                      "|", str(applied.get("error"))[:80])
                assert applied.get("ok") is False
                assert "diverged" in str(applied.get("error"))
                # src file in baseline but gone remotely -> re-add flagged
                srcf = GEN / "src" / "baseline-test.txt"
                srcf.parent.mkdir(exist_ok=True)
                srcf.write_text("x")
                base = json.loads(bp.read_text())
                base["files"]["src/baseline-test.txt"] = "a" * 64
                bp.write_text(json.dumps(base, indent=2))
                dry3 = await call(s, "push_all", {"name": "perch-reader", "dry_run": True})
                div3 = (dry3.get("plan") or {}).get("remote_diverged") or []
                print("src re-add diverged:", [d["file"] for d in div3])
                assert any(d["file"] == "src/baseline-test.txt" for d in div3), div3
                srcf.unlink()

                # missing baseline -> flagged, not silently allowed
                bp.unlink()
                dry4 = await call(s, "push_all", {"name": "perch-reader", "dry_run": True})
                div4 = (dry4.get("plan") or {}).get("remote_diverged") or []
                print("missing baseline diverged:", [d["kind"] for d in div4])
                assert any(d["kind"] == "baseline" for d in div4), div4

                print("BASELINE REFUSAL TEST PASSED")
            finally:
                main_pjs.write_text(orig)
                restore = await call(s, "pull", {"name": "perch-reader", "force": True})
                print("restore pull ok:", restore.get("ok"))

if __name__ == "__main__":
    asyncio.run(main())
