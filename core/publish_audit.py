"""Pre-publish checklist for a Perchance generator. Pattern-based, read-only."""
from __future__ import annotations
import re
from typing import Any
from core.gate_audit import audit as gate_audit


# Official Perchance agent-docs skills (ai-agent.perchance.org/docs/index.json,
# hash 445ce1df92929017). Import name -> skill doc path for read_docs.
OFFICIAL_SKILLS = {
    "ai-text-plugin", "comments-plugin", "dynamic-metadata", "kv-plugin",
    "music-generation", "perchance-platform", "secret-plugin",
    "server-plugin", "super-fetch-plugin", "text-to-image-plugin",
    "upload-plugin",
}

def docs_hints(model: str, imported: dict[str, str] | None = None) -> list[dict[str, str]]:
    names = set(re.findall(r"\{import:([a-z0-9-]+)\}", model or ""))
    names |= set((imported or {}).keys())
    return [{"plugin": n,
             "read_docs": f"skills/{n}.md",
             "url": f"https://ai-agent.perchance.org/docs/skills/{n}.md"}
            for n in sorted(names & OFFICIAL_SKILLS)]

def audit(model: str, html: str, imported: dict[str, str] | None = None) -> dict[str, Any]:
    model = model if isinstance(model,str) else ""
    html = html if isinstance(html,str) else ""
    checks = []
    def add(cid, ok, detail, warn=False):
        checks.append({"id": cid, "status": "warn" if warn and not ok else ("pass" if ok else "fail"), "detail": detail})
    meta = ""
    m = re.search(r"^\$meta\b(.*?)(?=^\S|\Z)", model, re.M | re.S)
    if m: meta = m.group(1)
    add("meta_present", bool(meta), "$meta block present" if meta else "no $meta block; search/preview will be bare")
    for field in ("title", "description", "tags", "image"):
        ok = bool(re.search(rf"^\s*{field}\s*=\s*\S", meta, re.M))
        add(f"meta_{field}", ok, f"$meta {field} set" if ok else f"$meta {field} missing", warn=(field in ("tags", "image")))
    todo = len(re.findall(r"\b(TODO|FIXME|XXX)\b", model + html))
    add("no_todo", todo == 0, "no TODO/FIXME markers" if not todo else f"{todo} TODO/FIXME marker(s) in source", warn=True)
    logs = len(re.findall(r"console\.log\(", html))
    add("no_console_log", logs == 0, "no console.log" if not logs else f"{logs} console.log call(s)", warn=True)
    secrets = bool(re.search(r"(api[_-]?key|secret|password|access[_-]?token|bearer|private[_-]?key)\s*[:=]\s*['\"][^'\"]{8,}", model + html, re.I))
    add("no_secrets", not secrets, "no hardcoded secret pattern" if not secrets else "possible hardcoded secret; generators are public")
    _html_noscript = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S | re.I)
    _lit = re.findall(r"(?<!\\)\[\s*(?:\{|\.\.\.|['\"])|(?<!\\)\[[^\]]*,\s*\.\.\.\]|(?<!\\)\{\s*[A-Za-z_$][\w$]*\s*:|&#0*12[35];", _html_noscript)
    add("no_literal_brackets", not _lit,
        "no literal [..]/{..} docs outside script" if not _lit else
        f"{len(_lit)} literal bracket/brace(s) in HTML outside <script>; Perchance evaluates brackets and braces, backslash-escape them or reword; HTML entities decode before parsing",
        warn=True)
    gate = gate_audit(model, html, imported)
    adult = bool(re.search(r"18\+|\b(?:nsfw|adult)\b", model + html, re.I))
    gate_ok = any(c.get("id") == "gate_present" and c.get("status") == "pass" for c in gate.get("checks",[]))
    add("gate_if_adult", gate_ok or not adult,
        "adult signals with gate present" if adult and gate_ok else
        "no adult signals" if not adult else "adult signals but no gate; run audit_age_gate")
    passed = sum(1 for c in checks if c["status"] == "pass")
    return {"ok": True, "score": f"{passed}/{len(checks)}", "checks": checks,
            "gate_score": gate["score"],
            "docs_hints": docs_hints(model, imported),
            "note": "Checklist only; source is public, anyone can pull it. "
                    "docs_hints: official skill docs via perchance_agent read_docs."}
