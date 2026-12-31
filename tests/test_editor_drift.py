import asyncio, pathlib, sys, tempfile
sys.path.insert(0, '.')
from core.editor import LiveEditor
from core.workspace import Workspace

class FakeSession:
    running = True
    generator_name = "drift-test"
    def __init__(self): self.panes = ["v1 model", "v1 html"]
    async def evaluate(self, js, frame=None):
        if js.strip().endswith(".length"):
            return {"ok": True, "result": 2}
        idx = 1 if "Math.min(1" in js else 0
        return {"ok": True, "result": self.panes[idx]}
    async def insert_text(self, sel, content, nth=0):
        self.panes[nth] = content
        return {"ok": True}

async def main():
    with tempfile.TemporaryDirectory() as td:
        ws = Workspace(root=pathlib.Path(td))
        fake = FakeSession()
        ed = LiveEditor(fake, ws)

        r = await ed.read_live_pane("model")
        assert r["content"] == "v1 model", r

        fake.panes[0] = "HAND EDITED by human"   # manual edit in browser
        w = await ed.write_live_pane("model", "v3 from perch")
        assert w["ok"] and w["verified"], w
        assert "user_edited" in w, w
        backup = pathlib.Path(w["user_edited"]["backup"])
        assert backup.read_text() == "HAND EDITED by human", backup
        assert fake.panes[0] == "v3 from perch"

        w2 = await ed.write_live_pane("model", "v4 from perch")
        assert w2["ok"] and "user_edited" not in w2, w2

        # First sight of output pane: no false drift
        w3 = await ed.write_live_pane("output", "new html")
        assert w3["ok"] and "user_edited" not in w3, w3
        # patch_live rebases onto a hand edit instead of clobbering it
        await ed.read_live_pane("model")
        fake.panes[0] = "v4 from perch + HAND NOTE"
        pr = await ed.apply_patch("model", "v4", "v5")
        assert pr["ok"] and pr["source_read"] == "live_rebased", pr
        assert "rebased_onto_user_edit" in pr, pr
        assert "user_edited" not in pr["write"], pr
        assert fake.panes[0] == "v5 from perch + HAND NOTE", fake.panes[0]

        # patch target removed by hand edit: conflict, nothing written
        fake.panes[0] = "completely rewritten by human"
        pr2 = await ed.apply_patch("model", "v5", "v6")
        assert not pr2["ok"] and "drifted" in pr2["error"], pr2
        assert fake.panes[0] == "completely rewritten by human", fake.panes[0]
        assert pathlib.Path(pr2["user_edited"]["backup"]).read_text() == fake.panes[0]

        # no drift: normal path unchanged
        await ed.read_live_pane("model")
        pr3 = await ed.apply_patch("model", "rewritten", "redone")
        assert pr3["ok"] and "rebased_onto_user_edit" not in pr3, pr3

    print("editor drift ok")

asyncio.run(main())
