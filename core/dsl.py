"""
Perchance DSL helpers — outline, list analysis, weights, imports.

main.pjs is NOT JavaScript. It is a list-based DSL with JS expressions inside [].

Parsing model (matches typical Perchance source):
  - Blank lines separate list blocks
  - First non-comment line of a block = list name
  - Following non-blank lines until the next blank = items
  - Indented lines are always items of the current list
  - Weighted items: text^0.5  or  text * 2
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ListNode:
    name: str
    line: int
    items: list[str] = field(default_factory=list)
    item_lines: list[int] = field(default_factory=list)
    weights: list[float | None] = field(default_factory=list)
    children: list[str] = field(default_factory=list)
    is_plugin_import: bool = False
    raw_header: str = ""
    kind: str = "list"  # list | assignment | function


class PerchanceDSL:
    """Parse and analyze Perchance list source (main.pjs)."""

    LIST_NAME = re.compile(r"^([a-zA-Z_$][\w$]*)\s*(?://.*)?$")
    WEIGHT_CARET = re.compile(r"\^(\d+(?:\.\d+)?|\.\d+)\s*$")
    WEIGHT_STAR = re.compile(r"\*\s*(\d+(?:\.\d+)?|\.\d+)\s*$")
    IMPORT_RE = re.compile(
        r"\{import:([a-zA-Z0-9_-]+)\}|import\s*[:=]\s*\{?([a-zA-Z0-9_-]+)\}?",
        re.I,
    )
    BRACKET_EXPR = re.compile(r"\[([^\]]+)\]")
    ASSIGN_RE = re.compile(r"^([a-zA-Z_$][\w$]*)\s*=(?![=>])\s*(.*)$")
    FUNC_RE = re.compile(r"^([a-zA-Z_$][\w$]*)\s*\([^)]*\)\s*=>")

    def _parse_lists(self, source: str) -> tuple[list[ListNode], list[dict[str, str]], str | None, int]:
        lines = source.splitlines()
        lists: list[ListNode] = []
        imports: list[dict[str, str]] = []
        title: str | None = None
        comment_count = 0
        current: ListNode | None = None
        expect_name = True  # after blank line / start, next non-empty is list name

        def parse_weight(text: str) -> tuple[str, float | None]:
            m = self.WEIGHT_CARET.search(text)
            if m:
                return text[: m.start()].rstrip(), float(m.group(1))
            m = self.WEIGHT_STAR.search(text)
            if m:
                return text[: m.start()].rstrip(), float(m.group(1))
            return text, None

        def add_item(node: ListNode, raw: str, line_no: int) -> None:
            text, weight = parse_weight(raw.strip())
            node.items.append(text)
            node.item_lines.append(line_no)
            node.weights.append(weight)
            for imp in self.IMPORT_RE.finditer(text):
                imp_name = imp.group(1) or imp.group(2)
                if imp_name:
                    imports.append({"list": node.name, "import": imp_name, "line": line_no})
                    node.is_plugin_import = True
                    node.children.append(imp_name)

        for i, line in enumerate(lines, start=1):
            stripped = line.strip()

            # blank → close block, next identifier is a new list name
            if not stripped:
                expect_name = True
                continue

            if stripped.startswith("//"):
                comment_count += 1
                continue

            indented = line.startswith((" ", "\t"))

            # Indented lines are always items
            if indented and current is not None:
                add_item(current, stripped, i)
                expect_name = False
                continue

            # Unindented
            if expect_name or current is None:
                # Start a new list if it looks like a name
                m = self.LIST_NAME.match(stripped)
                if m and (current is None or expect_name):
                    name = m.group(1)
                    node = ListNode(name=name, line=i, raw_header=stripped)
                    lists.append(node)
                    current = node
                    expect_name = False
                    if name.lower() == "title":
                        title = None
                    continue

            # Top-level assignment/function: new node even without blank line
            fm = self.FUNC_RE.match(stripped)
            am = None if fm else self.ASSIGN_RE.match(stripped)
            if fm or am:
                name = (fm or am).group(1)
                node = ListNode(name=name, line=i, raw_header=stripped,
                                kind="function" if fm else "assignment")
                lists.append(node); current = node; expect_name = False
                if am and am.group(2):
                    add_item(node, am.group(2), i)
                continue

            # Continuation: item of current list
            # New lists only start after a blank line (expect_name), so
            # single-word items like "phoenix" stay as items.
            if current is not None:
                add_item(current, stripped, i)
                if current.name.lower() == "title" and title is None and current.items:
                    title = current.items[0]
            else:
                node = ListNode(name="_orphan", line=i, raw_header="")
                lists.append(node)
                current = node
                add_item(current, stripped, i)

        if title is None:
            for node in lists:
                if node.name.lower() == "title" and node.items:
                    title = node.items[0]
                    break
        return lists, imports, title, comment_count

    def outline(self, source: str, *, limit: int = 500) -> dict[str, Any]:
        """Line map of lists + imports + basic stats."""
        limit = max(0, limit)
        lines = source.splitlines()
        lists, imports, title, comment_count = self._parse_lists(source)

        summary = []
        for node in lists[:limit]:
            summary.append(
                {
                    "name": node.name,
                    "line": node.line,
                    "item_count": len(node.items),
                    "has_weights": any(w is not None for w in node.weights),
                    "is_import": node.is_plugin_import,
                        "kind": node.kind,
                    "sample_items": node.items[:5],
                }
            )

        return {
            "ok": True,
            "total_lines": len(lines),
            "list_count": len(lists),
            "comment_lines": comment_count,
            "title": title,
            "imports": imports[:100],
            "lists": summary,
            "truncated": len(lists) > limit,
        }

    def analyze_lists(self, source: str) -> dict[str, Any]:
        """Weights, empty lists, undefined refs, possibly unused lists."""
        lists_list, _imports, _title, _cc = self._parse_lists(source)
        lists = {n.name: n for n in lists_list}  # last wins for defined-set only

        refs: dict[str, list[int]] = {}
        assigned: set[str] = set()
        for node in lists_list:
            for item, line_no in zip(node.items, node.item_lines, strict=False):
                for br in self.BRACKET_EXPR.finditer(item):
                    raw_expr = br.group(1).strip()
                    am = re.match(r"^([a-zA-Z_$][\w$]*)\s*=(?!=)", raw_expr)
                    if am:
                        assigned.add(am.group(1))
                        raw_expr = raw_expr[am.end():].strip()
                    expr = raw_expr.split(".")[0].split("(")[0].strip()
                    if expr and re.match(r"^[a-zA-Z_$]", expr):
                        refs.setdefault(expr, []).append(line_no)

        empty = [node.name for node in lists_list if len(node.items) == 0 and node.name != "_orphan"]
        weighted = []
        for node in lists_list:
            name = node.name
            ws = [w for w in node.weights if w is not None]
            if ws:
                weighted.append(
                    {
                        "name": name,
                        "weights": ws,
                        "min": min(ws),
                        "max": max(ws),
                        "sum": sum(ws),
                        "count": len(node.items),
                    }
                )

        defined = set(lists.keys()) - {"_orphan"}
        referenced = set(refs.keys())
        builtins = {
            "this", "selectOne", "selectMany", "pluralForm", "upperCase",
            "lowerCase", "evaluateItem", "joinItems", "output", "title",
            "import", "true", "false", "null", "undefined", "a", "an", "Math", "JSON", "Date", "Number", "String", "Array", "Object", "parseInt", "parseFloat", "isNaN", "console", "window", "document",
        }
        maybe_orphan_refs = sorted((referenced - defined - assigned) - builtins)
        unused_lists = sorted(defined - referenced - {"output", "title", "meta", "$meta"})

        return {
            "ok": True,
            "list_count": len([n for n in lists_list if n.name != "_orphan"]),
            "empty_lists": empty,
            "weighted_lists": weighted,
            "undefined_references": maybe_orphan_refs[:50],
            "possibly_unused_lists": unused_lists[:50],
            "reference_counts": {
                k: len(v)
                for k, v in sorted(refs.items(), key=lambda x: -len(x[1]))[:40]
            },
        }

    def find_list(self, source: str, list_name: str) -> dict[str, Any]:
        """Return exact range and items for a named list."""
        lists_list, _, _, _ = self._parse_lists(source)
        occurrences = sum(1 for n in lists_list if n.name == list_name)
        for node in lists_list:
            if node.name == list_name:
                items = [
                    {
                        "line": ln,
                        "text": text,
                        "weight": w,
                        "raw": text if w is None else f"{text}^{w}",
                    }
                    for text, ln, w in zip(node.items, node.item_lines, node.weights, strict=False)
                ]
                end_line = items[-1]["line"] if items else node.line
                return {
                    "ok": True,
                    "name": list_name,
                    "start_line": node.line,
                    "end_line": end_line,
                    "item_count": len(items),
                    "occurrences": occurrences,
                    "items": items,
                }
        return {"ok": False, "error": f"List '{list_name}' not found"}

    def patch_list_item(
        self,
        source: str,
        list_name: str,
        *,
        old_text: str | None = None,
        new_text: str | None = None,
        add_item: str | None = None,
        weight: float | None = None,
        index: int | None = None,
    ) -> dict[str, Any]:
        """Structured edit of a list. Returns new full source."""
        if weight is not None and (not math.isfinite(weight) or weight < 0):
            return {"ok": False, "error": "weight must be a finite number >= 0"}
        for label, val in (("add_item", add_item), ("new_text", new_text), ("old_text", old_text)):
            if val is not None and ("\n" in val or "\r" in val):
                return {"ok": False, "error": f"{label} must be a single line"}
        if add_item is not None and (old_text is not None or new_text is not None):
            return {"ok": False, "error": "add_item cannot combine with old_text/new_text"}
        if old_text is not None and index is not None and new_text is not None:
            return {"ok": False, "error": "pass old_text or index with new_text, not both"}
        info = self.find_list(source, list_name)
        if not info.get("ok"):
            return info
        if info.get("occurrences", 1) > 1:
            return {"ok": False, "error": f"list '{list_name}' defined {info['occurrences']} times; ambiguous"}

        raw_lines = source.splitlines()
        ends_with_nl = source.endswith("\n")

        def indent_of(line_no):
            raw = raw_lines[line_no - 1]
            return raw[:len(raw) - len(raw.lstrip())]

        if add_item is not None:
            items = info["items"]
            indent = indent_of(items[-1]["line"]) if items else "  "
            if index is not None:
                if index < 0 or index > len(items):
                    return {"ok": False, "error": f"index {index} out of range (0..{len(items)})"}
                insert_at = items[index]["line"] - 1 if index < len(items) else info["end_line"]
            else:
                insert_at = info["end_line"]  # after last item (1-based) → index in 0-based splice
            item_line = indent + (add_item if weight is None else f"{add_item}^{weight}")
            new_lines = raw_lines[:insert_at] + [item_line] + raw_lines[insert_at:]
            return {
                "ok": True,
                "action": "add_item",
                "list": list_name,
                "new_source": "\n".join(new_lines) + ("\n" if ends_with_nl else ""),
                "inserted_after_line": insert_at,
            }

        if old_text is not None and new_text is not None:
            for it in info["items"]:
                if it["text"] == old_text or it.get("raw") == old_text:
                    idx = it["line"] - 1
                    replacement = indent_of(it["line"]) + (new_text if weight is None else f"{new_text}^{weight}")
                    raw_lines[idx] = replacement
                    return {
                        "ok": True,
                        "action": "replace_item",
                        "list": list_name,
                        "line": it["line"],
                        "new_source": "\n".join(raw_lines) + ("\n" if ends_with_nl else ""),
                    }
            return {
                "ok": False,
                "error": f"Item matching '{old_text}' not found in list '{list_name}'",
                "available": [it["text"] for it in info["items"][:20]],
            }

        if index is not None and new_text is not None:
            if index < 0 or index >= len(info["items"]):
                return {
                    "ok": False,
                    "error": f"index {index} out of range (0..{len(info['items'])-1})",
                }
            it = info["items"][index]
            idx = it["line"] - 1
            replacement = indent_of(it["line"]) + (new_text if weight is None else f"{new_text}^{weight}")
            raw_lines[idx] = replacement
            return {
                "ok": True,
                "action": "replace_by_index",
                "list": list_name,
                "index": index,
                "line": it["line"],
                "new_source": "\n".join(raw_lines) + ("\n" if ends_with_nl else ""),
            }

        if old_text is not None or index is not None:
            if index is not None:
                if index < 0 or index >= len(info["items"]):
                    return {"ok": False, "error": f"index {index} out of range (0..{len(info['items'])-1})"}
                it = info["items"][index]
            else:
                it = next((i for i in info["items"] if i["text"] == old_text or i.get("raw") == old_text), None)
                if it is None:
                    return {"ok": False, "error": f"Item matching '{old_text}' not found in list '{list_name}'",
                            "available": [i["text"] for i in info["items"][:20]]}
            del raw_lines[it["line"] - 1]
            return {"ok": True, "action": "remove_item", "list": list_name, "line": it["line"],
                    "removed": it["text"],
                    "new_source": "\n".join(raw_lines) + ("\n" if ends_with_nl else "")}
        return {
            "ok": False,
            "error": "Provide add_item, or (old_text + new_text), or (index + new_text), or old_text/index alone to remove",
        }

    def grep(
        self,
        source: str,
        pattern: str,
        *,
        ignore_case: bool = True,
        max_matches: int = 50,
    ) -> dict[str, Any]:
        """Regex grep over source with line numbers."""
        if not pattern:
            return {"ok": False, "error": "pattern must not be empty"}
        flags = re.I if ignore_case else 0
        try:
            rx = re.compile(pattern, flags)
        except re.error as e:
            return {"ok": False, "error": f"Invalid regex: {e}"}

        if max_matches < 1:
            return {"ok": False, "error": "max_matches must be >= 1"}
        matches = []
        truncated = False
        for i, line in enumerate(source.splitlines(), start=1):
            if rx.search(line):
                if len(matches) >= max_matches:
                    truncated = True
                    break
                matches.append({"line": i, "text": line[:500]})
        return {
            "ok": True,
            "pattern": pattern,
            "match_count": len(matches),
            "matches": matches,
            "truncated": truncated,
        }
