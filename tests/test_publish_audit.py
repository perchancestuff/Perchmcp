import sys; sys.path.insert(0, '.')
from core.publish_audit import audit

d = audit("$meta\n  title = T\n  description = D\n  tags = a\n  image = x\n", "<div>hi</div>")
assert d["score"] == "10/10", d
assert d["docs_hints"] == [], d

d = audit("title\n  Hi\n", "<script>console.log(1) // TODO</script>")
assert int(d["score"].split("/")[0]) < 10, d

# Official skill docs hints: known plugins hinted, own imports ignored
d = audit("$meta\n  title = T\ngenerateText = {import:ai-text-plugin}\n"
          "kv = {import:kv-plugin}\nfoo = {import:my-own-thing}\n", "<div>hi</div>")
assert [h["plugin"] for h in d["docs_hints"]] == ["ai-text-plugin", "kv-plugin"], d
assert d["docs_hints"][0]["read_docs"] == "skills/ai-text-plugin.md", d

print("publish audit ok")
