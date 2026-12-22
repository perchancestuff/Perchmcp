import sys
sys.path.insert(0, '.')
from core.gate_audit import audit

gated_model = "gate = {import:some-gate-plugin}\ntitle\n  Story\n"
gated_html = "[gate()]\n<div>story</div>"
gate_src = ("localStorage.getItem('k'); checkbox 18 disabled leave "
            "try{}catch(e){} MutationObserver forceDays overflow:hidden")
d = audit(gated_model, gated_html, {"some-gate-plugin": gate_src})
assert d["score"].split("/")[0] in ("11", "12"), d

d = audit("title\n  Hi\n", "<div>hello</div><script>localStorage</script>")
assert int(d["score"].split("/")[0]) <= 3, d

d = audit("$meta\n  description = nsfw sex chat\n", "[gate()]")
meta = [c for c in d["checks"] if c["id"] == "meta_clean"][0]
assert meta["status"] == "fail", d
print("gate audit ok")
