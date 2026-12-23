import sys; sys.path.insert(0, '.')
from core.publish_audit import audit
d = audit("$meta\n  title = T\n  description = D\n  tags = a\n  image = x\n", "<div>hi</div>")
assert d["score"] == "9/9", d
d = audit("title\n  Hi\n", "<script>console.log(1) // TODO</script>")
assert int(d["score"].split("/")[0]) < 9, d
print("publish audit ok")
