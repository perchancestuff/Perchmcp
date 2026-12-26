"""Generic age-gate audit for Perchance generators.

Pattern-based and brand-free: detects gate imports/invocations and common
hardening signals in source. A client-side gate is a self-declaration
barrier, never age verification; the report says so.
"""
from __future__ import annotations

import re
from typing import Any

_EXPLICIT = re.compile(r"\b(nsfw|porn\w*|erotic\w*|sex\s*chat|sexting|hentai|fetish)\b", re.I)
_GATE_WORD = re.compile(r"(?:^|[-_])gate(?:$|[-_])|age[-_]?gate", re.I)

def _check(cid: str, ok: bool, detail: str, warn: bool = False) -> dict[str, Any]:
    return {"id": cid, "status": "warn" if (warn and not ok) else ("pass" if ok else "fail"),
            "detail": detail}

def audit(model: str, html: str, imported: dict[str, str] | None = None) -> dict[str, Any]:
    model = model if isinstance(model,str) else ""
    html = html if isinstance(html,str) else ""
    imported = {k:v for k,v in imported.items() if isinstance(v,str)} if isinstance(imported,dict) else {}
    combined = model + "\n" + html + "\n" + "\n".join(imported.values())
    low = combined.lower()
    checks = []

    first_lines = [ln.strip() for ln in html.splitlines() if ln.strip()][:3]
    invoked_first = any(re.match(r"\[\s*\w*gate\w*\s*\(", ln, re.I) for ln in first_lines)
    overlay_early = bool(re.search(r"age[-_ ]?gate|\bgate\b", html[:2000], re.I))
    checks.append(_check("gate_runs_first", invoked_first or overlay_early,
                         "gate invoked at top of HTML pane" if invoked_first else
                         "gate code near top of HTML" if overlay_early else
                         "no gate invocation at top of HTML pane; content may render first"))

    imports = re.findall(r"\{import:([\w-]+)\}", model)
    gate_imports = [i for i in imports if _GATE_WORD.search(i)]
    inline = bool(re.search(r"age gate", html, re.I)) or (
        bool(re.search(r"18\+|18 years", html, re.I))
        and bool(re.search(r"<button|checkbox|disabled|localstorage", html, re.I)))
    checks.append(_check("gate_present", bool(gate_imports or inline),
                         f"gate import(s): {', '.join(gate_imports)}" if gate_imports else
                         "inline gate markup" if inline else "no gate import or inline gate found"))

    gate_ok = bool(gate_imports or inline)
    checks.append(_check("attestation_stored", "localstorage" in low,
                         "localStorage attestation" if "localstorage" in low else "no localStorage use found"))
    checks.append(_check("explicit_confirm",
                         bool(re.search(r"checkbox", low)) and bool(re.search(r"18", combined)),
                         "checkbox + 18+ wording" if re.search(r"checkbox", low) else "no explicit checkbox confirm"))
    checks.append(_check("continue_locked_until_confirm",
                         bool(re.search(r"disabled", low)),
                         "continue starts disabled" if "disabled" in low else "no disabled-until-confirm pattern"))
    checks.append(_check("leave_exit",
                         bool(re.search(r"\b(leave|exit)\b", low)),
                         "leave/exit path present" if re.search(r"\b(leave|exit)\b", low) else "no leave/exit path"))
    checks.append(_check("fail_closed",
                         bool(re.search(r"catch", low)) and "localstorage" in low,
                         "storage errors handled (fail-closed pattern)" if "catch" in low else "no storage error handling",
                         warn=True))
    checks.append(_check("tamper_recheck",
                         "mutationobserver" in low or "setinterval" in low,
                         "overlay/storage re-check present" if ("mutationobserver" in low or "setinterval" in low)
                         else "no re-injection or periodic re-check", warn=True))
    checks.append(_check("expiry",
                         bool(re.search(r"forcedays|expir|timestamp|Date\.now", combined, re.I)),
                         "attestation expiry/timestamp" if re.search(r"forcedays|expir", low) else "no expiry; attestation never re-asked",
                         warn=True))
    checks.append(_check("scroll_lock",
                         bool(re.search(r"overflow\s*[:=]\s*['\"]?hidden", low)),
                         "scroll locked while gate active" if "overflow" in low else "no scroll lock", warn=True))

    meta = ""
    m = re.search(r"^\$meta\b(.*?)(?=^\S|\Z)", model, re.M | re.S)
    if m:
        meta = m.group(1)
    meta_hits = sorted(set(x.lower() for x in _EXPLICIT.findall(meta)))
    checks.append(_check("meta_clean", not meta_hits,
                         "no explicit terms in $meta" if not meta_hits else
                         f"explicit terms in $meta (search/preview exposure): {', '.join(meta_hits)}"))

    body_hits = sorted(set(x.lower() for x in _EXPLICIT.findall(html)))
    checks.append(_check("content_not_embedded", not body_hits,
                         "no explicit terms embedded in HTML source" if not body_hits else
                         f"explicit terms in source (anyone can pull them): {', '.join(body_hits)}",
                         warn=True))

    if not gate_ok:
        for c in checks:
            if c["id"] not in ("gate_runs_first", "gate_present", "meta_clean", "content_not_embedded"):
                c["status"] = "fail"
                c["detail"] = "no gate present"
    passed = sum(1 for c in checks if c["status"] == "pass")
    return {
        "ok": True,
        "score": f"{passed}/{len(checks)}",
        "checks": checks,
        "imports": imports,
        "note": "Client-side gate = self-declaration barrier only, not age verification. "
                "Public source can always be pulled or bypassed by a determined user.",
    }
