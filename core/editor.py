"""
Live editor operations on top of BrowserSession + Workspace.

Writing to the live editor is inherently fragile (DOM/editor internals change).
We expose best-effort eval-based and clipboard-style paths, and always prefer
local workspace + explicit user save when possible.
"""

from __future__ import annotations

import time
from typing import Any

from .browser import BrowserSession
from .workspace import Workspace


class LiveEditor:
    def __init__(self, session: BrowserSession, workspace: Workspace):
        self.session = session
        self.workspace = workspace

    async def read_live_pane(self, pane: str = "model") -> dict[str, Any]:
        """
        Attempt to read current editor pane content via page JS.
        Falls back to local workspace if live read fails.
        """
        if not self.session.running:
            name = self.session.generator_name
            if name and self.workspace.exists(name):
                text = self.workspace.read_pane(name, pane)
                return {
                    "ok": True,
                    "source": "workspace",
                    "pane": pane,
                    "content": text,
                    "lines": text.count("\n") + (1 if text else 0),
                }
            return {"ok": False, "error": "No session and no local workspace copy"}

        # Heuristic probes — Perchance editor structure changes over time
        idx = 0 if pane in ("model", "main", "lists") else 1
        probes = [
            """(() => {
                const els = document.querySelectorAll('.cm-content');
                if (!els.length) return null;
                const el = els[Math.min(%d, els.length-1)];
                const lines = el.querySelectorAll('.cm-line');
                return lines.length ? [...lines].map(l => l.textContent).join('\\n') : el.innerText;
            })()""" % idx,
            # CodeMirror
            """(() => {
                const cms = document.querySelectorAll('.CodeMirror');
                if (!cms.length) return null;
                const idx = %d;
                const cm = cms[Math.min(idx, cms.length-1)];
                return cm.CodeMirror ? cm.CodeMirror.getValue() : null;
            })()"""
            % (0 if pane in ("model", "main", "lists") else 1),
            # textarea fallback
            """(() => {
                const areas = document.querySelectorAll('textarea');
                if (!areas.length) return null;
                const idx = %d;
                return areas[Math.min(idx, areas.length-1)].value;
            })()"""
            % (0 if pane in ("model", "main", "lists") else 1),
            # contenteditable
            """(() => {
                const els = document.querySelectorAll('[contenteditable=true]');
                if (!els.length) return null;
                return els[0].innerText;
            })()""",
        ]

        for js in probes:
            res = await self.session.evaluate(js, frame="page")
            if res.get("ok") and res.get("result"):
                text = str(res["result"])
                return {
                    "ok": True,
                    "source": "live",
                    "pane": pane,
                    "content": text,
                    "lines": text.count("\n") + (1 if text else 0),
                    "ms": res.get("ms"),
                }

        # Fallback to workspace
        name = self.session.generator_name
        if name and self.workspace.exists(name):
            text = self.workspace.read_pane(name, pane)
            return {
                "ok": True,
                "source": "workspace_fallback",
                "pane": pane,
                "content": text,
                "lines": text.count("\n") + (1 if text else 0),
                "warning": "Live read failed; returned local mirror",
            }

        return {
            "ok": False,
            "error": "Could not read live pane and no workspace mirror available",
            "hint": "Use pull first, or inspect page with eval/snapshot",
        }

    async def write_live_pane(self, pane: str, content: str) -> dict[str, Any]:
        """
        Best-effort write into the live editor via CodeMirror / textarea.
        Always also updates local workspace.
        """
        name = self.session.generator_name
        if name:
            self.workspace.write_pane(name, pane, content)

        if not self.session.running:
            return {
                "ok": True,
                "source": "workspace_only",
                "pane": pane,
                "warning": "No live session — wrote local workspace only",
            }

        # Escape for JS template
        # Use JSON encoding for safety
        import json

        payload = json.dumps(content)
        idx = 0 if pane in ("model", "main", "lists") else 1

        js = f"""(() => {{
            const text = {payload};
            const els = document.querySelectorAll('.cm-content');
            if (els.length) {{
                const el = els[Math.min({idx}, els.length-1)];
                el.focus();
                document.execCommand('selectAll', false, null);
                const ok = document.execCommand('insertText', false, text);
                return {{method: 'CodeMirror6', ok: !!ok}};
            }}
            const cms = document.querySelectorAll('.CodeMirror');
            if (cms.length) {{
                const cm = cms[Math.min({idx}, cms.length-1)];
                if (cm.CodeMirror) {{
                    cm.CodeMirror.setValue(text);
                    return {{method: 'CodeMirror', ok: true}};
                }}
            }}
            const areas = [...document.querySelectorAll('textarea')]
                .filter(a => a.id !== 'aiAgentInputEl');
            if (areas.length) {{
                const a = areas[Math.min({idx}, areas.length-1)];
                a.value = text;
                a.dispatchEvent(new Event('input', {{bubbles: true}}));
                a.dispatchEvent(new Event('change', {{bubbles: true}}));
                return {{method: 'textarea', ok: true}};
            }}
            return {{method: null, ok: false}};
        }})()"""

        probe = await self.session.evaluate(
            "document.querySelectorAll('.cm-content').length", frame="page")
        if probe.get("ok") and probe.get("result"):
            kb = await self.session.insert_text(".cm-content", content, nth=idx)
            res = {"ok": kb.get("ok", False),
                   "result": {"method": "CodeMirror6-paste", "ok": kb.get("ok", False)},
                   "frame": "page", "error": kb.get("error")}
        else:
            res = await self.session.evaluate(js, frame="page")
        if res.get("ok") and isinstance(res.get("result"), dict) and res["result"].get("ok"):
            method = res["result"].get("method")
            want = content.replace("\r\n", "\n").rstrip("\n")
            verified, verify_source, actual_len, diff = False, None, None, None
            for _ in range(3):
                back = await self.read_live_pane(pane)
                verify_source = back.get("source")
                if back.get("ok") and verify_source == "live":
                    actual = str(back.get("content", "")).replace("\r\n", "\n").rstrip("\n")
                    actual_len = len(actual)
                    verified = actual == want
                    if not verified:
                        i = next((k for k in range(min(len(actual),len(want))) if actual[k]!=want[k]), min(len(actual),len(want)))
                        diff = {"at": i, "want": repr(want[max(0,i-40):i+40]), "actual": repr(actual[max(0,i-40):i+40])}
                    if verified:
                        break
            return {
                "ok": verified,
                "source": "live+workspace",
                "pane": pane,
                "method": method,
                "ms": res.get("ms"),
                "verified": verified,
                "verify_source": verify_source,
                "expected_chars": len(want),
                "actual_chars": actual_len,
                "diff": diff,
                "workspace_updated": bool(name),
                **({} if verified else {"error": "Live write did not verify on read-back",
                    "hint": "Workspace copy is correct. Live pane may have normalized, truncated, or rejected the write."}),
            }

        return {
            "ok": False,
            "error": "Live write failed",
            "eval": res,
            "workspace_updated": bool(name),
            "hint": "Content is in local workspace. Paste manually or retry after UI settles.",
        }

    async def apply_patch(
        self,
        pane: str,
        old: str,
        new: str,
        *,
        replace_all: bool = False,
    ) -> dict[str, Any]:
        """Read → replace → write. Uses workspace as source of truth when live read is flaky."""
        t0 = time.perf_counter()
        name = self.session.generator_name
        if not name:
            return {"ok": False, "error": "No generator in session"}

        # Prefer workspace for reliable text ops
        if self.workspace.exists(name):
            text = self.workspace.read_pane(name, pane)
            source = "workspace"
        else:
            live = await self.read_live_pane(pane)
            if not live.get("ok"):
                return live
            text = live["content"]
            source = live.get("source", "live")

        if old not in text:
            return {
                "ok": False,
                "error": "old_string not found",
                "source": source,
                "hint": "Grep the pane or pull a fresh copy",
            }

        count = text.count(old)
        if replace_all:
            updated = text.replace(old, new)
        else:
            updated = text.replace(old, new, 1)

        write = await self.write_live_pane(pane, updated)
        return {
            "ok": write.get("ok", False),
            "replacements": count if replace_all else min(1, count),
            "source_read": source,
            "write": write,
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    async def refresh_preview(self, mode: str = "hot") -> dict[str, Any]:
        """
        mode=hot: try in-page update hooks
        mode=rebuild: harder reload of preview iframe
        """
        if not self.session.running:
            return {"ok": False, "error": "No active session"}

        if mode == "hot":
            js = """(() => {
                if (window.editor && typeof editor.updateOutput === 'function') {
                    editor.updateOutput();
                    return {method: 'editor.updateOutput'};
                }
                if (typeof update === 'function') {
                    update();
                    return {method: 'update()'};
                }
                // click common reload buttons
                const btn = document.querySelector('[title*=reload i], [title*=refresh i], button.reload');
                if (btn) { btn.click(); return {method: 'button'}; }
                return {method: null};
            })()"""
        else:
            js = """(() => {
                const iframe = document.querySelector('iframe');
                if (iframe && iframe.src) {
                    const s = iframe.src;
                    iframe.src = 'about:blank';
                    setTimeout(() => { iframe.src = s; }, 50);
                    return {method: 'iframe_reload'};
                }
                location.reload();
                return {method: 'location.reload'};
            })()"""

        res = await self.session.evaluate(js)
        return {
            "ok": res.get("ok", False),
            "mode": mode,
            "result": res.get("result"),
            "ms": res.get("ms"),
        }

    async def console_errors(self) -> dict[str, Any]:
        """Return console + page errors captured since session start."""
        if not self.session.running:
            return {"ok": False, "error": "No active session"}
        js = """(() => {
            return {
                href: location.href,
                readyState: document.readyState,
                title: document.title,
            };
        })()"""
        res = await self.session.evaluate(js)
        snap = self.session.console_snapshot()
        return {
            "ok": True,
            "page": res.get("result"),
            **snap,
        }
