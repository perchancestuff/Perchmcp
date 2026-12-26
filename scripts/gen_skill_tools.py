#!/usr/bin/env python3
"""Regenerate the per-tool reference in SKILL.md from server.py signatures."""
import ast, pathlib
root = pathlib.Path(__file__).resolve().parent.parent
tree = ast.parse((root / "server.py").read_text())
rows = []
for node in tree.body:
    if not isinstance(node, ast.AsyncFunctionDef):
        continue
    if not any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "tool"
               for d in node.decorator_list):
        continue
    args = []
    defaults = [None] * (len(node.args.args) - len(node.args.defaults)) + node.args.defaults
    for a, d in zip(node.args.args, defaults, strict=False):
        t = ast.unparse(a.annotation) if a.annotation else ""
        s = a.arg + (f": {t}" if t else "")
        if d is not None:
            s += f" = {ast.unparse(d)}"
        args.append(s)
    doc = (ast.get_docstring(node) or "").strip().splitlines()
    rows.append(f"- `{node.name}({', '.join(args)})`"
                + (f" — {doc[0]}" if doc else ""))
print(len(rows), "tools")
block = ("<!-- BEGIN GENERATED TOOL REFERENCE -->\n"
         "## Tool reference (generated)\n\n"
         "Regenerate with `python scripts/gen_skill_tools.py`.\n\n"
         + "\n".join(rows) + "\n"
         "<!-- END GENERATED TOOL REFERENCE -->\n")
skill = root / "SKILL.md"
s = skill.read_text()
b, e = "<!-- BEGIN GENERATED TOOL REFERENCE -->", "<!-- END GENERATED TOOL REFERENCE -->"
if b in s and e in s:
    s = s[:s.index(b)] + block + s[s.index(e) + len(e) + 1:]
else:
    s = s.rstrip() + "\n\n" + block
skill.write_text(s)
print("SKILL.md updated")
