"""
Live editor operations on top of BrowserSession + Workspace.

Writing to the live editor is inherently fragile (DOM/editor internals change).
We expose best-effort eval-based and clipboard-style paths, and always prefer
local workspace + explicit user save when possible.
"""

from __future__ import annotations

import hashlib
import time
import asyncio
from typing import Any

from .browser import BrowserSession
from .workspace import Workspace


class LiveEditor:
    def __init__(self, session: BrowserSession, workspace: Workspace):
        self.session = session
        self.workspace = workspace
        # (generator, pane) -> sha256 of last live content perch read/wrote.
        # A mismatch at write time means a human edited the pane by hand
        # (official bridge calls this userEditedFiles).
        self._last_known: dict[tuple[str, str], str] = {}

    @staticmethod
    def _pane_key(pane: str) -> str:
        return "model" if pane in ("model", "main", "lists") else "output"

    @staticmethod
    def _content_hash(text: str) -> str:
        return hashlib.sha256(
            text.replace("\r\n", "\n").rstrip("\n").encode()).hexdigest()

    async def read_live_pane(self, pane: str = "model", *, _track: bool = True) -> dict[str, Any]:
        """
        Attempt to read current editor pane content via page JS.
        Falls back to local workspace if live read fails.
        """
        if pane not in ("model", "main", "lists", "output", "html", "index"):
            return {"ok": False, "error": f"unknown pane: {pane!r}"}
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
                // CM6 virtualizes: .cm-line only holds rendered lines, so
                // reading the DOM silently truncates long panes. The view's
                // doc is the full text.
                const view = el.cmView && el.cmView.view;
                if (view && view.state && view.state.doc)
                    return view.state.doc.toString();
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
                return els[Math.min(%d, els.length-1)].innerText;
            })()""" % idx,
        ]

        for js in probes:
            res = await self.session.evaluate(js, frame="page")
            if res.get("ok") and res.get("result") is not None:
                text = str(res["result"])
                if _track and self.session.generator_name:
                    self._last_known[(self.session.generator_name,
                                      self._pane_key(pane))] = self._content_hash(text)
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
        if pane not in ("model", "main", "lists", "output", "html", "index"):
            return {"ok": False, "error": f"unknown pane: {pane!r}"}
        name = self.session.generator_name
        drift = None
        if name and self.session.running:
            cur = await self.read_live_pane(pane, _track=False)
            if cur.get("ok") and cur.get("source") == "live":
                key = (name, self._pane_key(pane))
                cur_hash = self._content_hash(str(cur.get("content", "")))
                known = self._last_known.get(key)
                if known is None:
                    self._last_known[key] = cur_hash
                elif cur_hash != known and cur_hash != self._content_hash(content):
                    backup = (self.workspace.gen_dir(name)
                              / f".perch-drift-{key[1]}-{int(time.time())}.txt")
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    backup.write_text(str(cur.get("content", "")), encoding="utf-8")
                    drift = {"pane": key[1], "backup": str(backup),
                             "note": "Live pane was edited outside perch since "
                                     "last read/write; overwritten text preserved."}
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
            for _try in range(12):
                if _try: await asyncio.sleep(0.5)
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
                        if name:
                            self._last_known[(name, self._pane_key(pane))] =                                 self._content_hash(content)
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
                **({"user_edited": drift} if drift else {}),
                **({} if verified else {"error": "Live write did not verify on read-back",
                    "hint": "Workspace copy is correct. Live pane may have normalized, truncated, or rejected the write."}),
            }

        return {
            "ok": False,
            "error": "Live write failed",
            "eval": res,
            "workspace_updated": bool(name),
            **({"user_edited": drift} if drift else {}),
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
        if pane not in ("model", "main", "lists", "output", "html", "index"):
            return {"ok": False, "error": f"unknown pane: {pane!r}"}
        t0 = time.perf_counter()
        name = self.session.generator_name
        if not name:
            return {"ok": False, "error": "No generator in session"}

        # Rebase onto drifted live content: if the pane changed outside
        # perch since our last read/write, patch that text so the hand
        # edit survives instead of being overwritten from stale workspace.
        rebased = None
        live_text_seen = None
        text = None
        source = None
        if self.session.running and old:
            live = await self.read_live_pane(pane, _track=False)
            if live.get("ok") and live.get("source") == "live":
                live_text = str(live.get("content", ""))
                live_text_seen = live_text
                key = (name, self._pane_key(pane))
                known = self._last_known.get(key)
                ws_text = (self.workspace.read_pane(name, pane)
                           if self.workspace.exists(name) else None)
                if (known is not None
                        and self._content_hash(live_text) != known
                        and (ws_text is None
                             or self._content_hash(live_text)
                             != self._content_hash(ws_text))):
                    if old not in live_text:
                        backup = (self.workspace.gen_dir(name)
                                  / f".perch-drift-{key[1]}-{int(time.time())}.txt")
                        backup.parent.mkdir(parents=True, exist_ok=True)
                        backup.write_text(live_text, encoding="utf-8")
                        return {"ok": False,
                                "error": "old_string not found in drifted live pane",
                                "source": "live",
                                "user_edited": {"pane": key[1],
                                                "backup": str(backup)},
                                "hint": "Pane was edited outside perch and the "
                                        "patch target is gone from live text. "
                                        "Nothing written; re-read live and re-patch."}
                    text, source = live_text, "live_rebased"
                    rebased = {"pane": key[1],
                               "note": "Live pane was edited outside perch; "
                                       "patch applied on top of that edit."}
                    self._last_known[key] = self._content_hash(live_text)
        # Prefer workspace for reliable text ops
        if text is not None:
            pass
        elif self.workspace.exists(name):
            text = self.workspace.read_pane(name, pane)
            source = "workspace"
        else:
            live = await self.read_live_pane(pane)
            if not live.get("ok"):
                return live
            text = live["content"]
            source = live.get("source", "live")

        if not old:
            return {"ok": False, "error": "old_string is empty", "source": source}
        if old not in text and live_text_seen and old in live_text_seen:
            # Workspace copy is stale; the patch target only exists live.
            text, source = live_text_seen, "live_fallback"
        if old not in text:
            return {
                "ok": False,
                "error": "old_string not found",
                "source": source,
                "hint": "Grep the pane or pull a fresh copy",
            }

        count = text.count(old)
        if count > 1 and not replace_all:
            return {"ok": False, "error": f"old_string matches {count} times; pass replace_all=true or add context", "source": source, "count": count}
        if replace_all:
            updated = text.replace(old, new)
        else:
            updated = text.replace(old, new, 1)

        write = await self.write_live_pane(pane, updated)
        return {
            "ok": write.get("ok", False),
            "replacements": count if replace_all else min(1, count),
            "source_read": source,
            **({"rebased_onto_user_edit": rebased} if rebased else {}),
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

        if mode not in ("hot", "rebuild"):
            return {"ok": False, "error": f"unknown mode: {mode!r} (hot|rebuild)"}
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
            "ok": bool(res.get("ok")),
            "page": self.session._redact_obj(res.get("result")),
            **snap,
        }

    async def _src_eval(self, js: str) -> dict[str, Any]:
        if not self.session.running:
            return {"ok": False, "error": "No live session. Call start first."}
        res = await self.session.evaluate(js, frame="page")
        err = str(res.get("error") or "")
        if "Cannot convert undefined or null" in err or ("reading '" in err and "null" in err):
            return {"ok": True, "result": {"ok": False,
                    "error": "srcState not initialized for this generator (no draft/working set)",
                    "hint": "Call init_src_draft first, or open a generator you own / collab-edit."}}
        if res.get("ok") and not isinstance(res.get("result"), dict):
            return {"ok": True, "result": {"ok": False, "error": "unexpected srcState result type"}}
        return res

    async def init_src_draft(self) -> dict[str, Any]:
        """Initialize srcState working set (new local draft if none). No server save."""
        res = await self._src_eval("""async () => {
            let ss = window.srcState;
            for (let _i = 0; !ss && _i < 60; _i++) {
                await new Promise(r => setTimeout(r, 500));
                ss = window.srcState;
            }
            if (!ss) return {ok:false, error:'window.srcState missing after 30s wait'};
            await ss.ready();
            let created = false, collab = false;
            if (!ss.getDraftId()) {
                try { await ss.newDraft(); await ss.ready(); created = true; }
                catch (e) {
                    if (!String((e && e.message) || e).includes('live collaboration')) throw e;
                    collab = true;
                }
            }
            return {ok:true, created, collab, draft_id: ss.getDraftId(),
                    generator: ss.generatorName(), files: ss.list()};
        }""")
        return res.get("result") or {"ok": False, "error": res.get("error")}

    async def list_src_live(self) -> dict[str, Any]:
        init = await self.init_src_draft()
        if not init.get("ok"):
            return {"ok": False, "error": "init_src_draft failed", "init": init}
        res = await self._src_eval("""async () => {
            let ss = window.srcState;
            for (let _i = 0; !ss && _i < 60; _i++) {
                await new Promise(r => setTimeout(r, 500));
                ss = window.srcState;
            }
            if (!ss) return {ok:false, error:'window.srcState missing after 30s wait'};
            return {ok:true, files: ss.list(),
                    file_count: typeof ss.fileCount==='function' ? ss.fileCount() : ss.fileCount,
                    total_bytes: typeof ss.totalBytes==='function' ? ss.totalBytes() : ss.totalBytes,
                    has_pending: typeof ss.hasPending==='function' ? ss.hasPending() : ss.hasPending,
                    is_dirty: typeof ss.isDirty==='function' ? ss.isDirty() : ss.isDirty};
        }""")
        return res.get("result") or {"ok": False, "error": res.get("error")}

    async def read_src_live(self, path: str) -> dict[str, Any]:
        import base64, hashlib, json
        init = await self.init_src_draft()
        if not init.get("ok"):
            return {"ok": False, "error": "init_src_draft failed", "init": init}
        res = await self._src_eval(f"""async () => {{
            let ss = window.srcState;
            for (let _i = 0; !ss && _i < 60; _i++) {{
                await new Promise(r => setTimeout(r, 500));
                ss = window.srcState;
            }}
            if (!ss) return {{ok:false, error:'window.srcState missing after 30s wait'}};
            const data = await ss.readFile({json.dumps(path)});
            if (data == null) return {{ok:false, error:'not found'}};
            let bytes;
            if (typeof data === 'string') bytes = new TextEncoder().encode(data);
            else if (data instanceof ArrayBuffer) bytes = new Uint8Array(data);
            else if (ArrayBuffer.isView(data)) bytes = new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
            else if (data.bytes) bytes = new Uint8Array(data.bytes);
            else return {{ok:false, error:'unknown readFile type: ' + Object.prototype.toString.call(data),
                          keys: Object.keys(data).slice(0,20)}};
            let bin=''; for (let i=0;i<bytes.length;i+=8192)
                bin += String.fromCharCode(...bytes.subarray(i,i+8192));
            return {{ok:true, size:bytes.length, b64:btoa(bin)}};
        }}""")
        out = res.get("result") or {"ok": False, "error": res.get("error")}
        if out.get("ok"):
            raw = base64.b64decode(out.pop("b64", ""))
            out["path"] = path
            out["sha256"] = hashlib.sha256(raw).hexdigest()
            try:
                out["content"] = raw.decode("utf-8"); out["binary"] = False
            except UnicodeDecodeError:
                out["content_b64"] = base64.b64encode(raw).decode(); out["binary"] = True
        return out


    async def save_live(self) -> dict[str, Any]:
        """Real generator save: choose draft if needed, app.saveGenerator(), verify clean.

        Draft switch reloads that draft's pane snapshot, which would
        revert unsaved pane edits, so capture live panes first and
        restore any the switch changed before saving.
        """
        captured = {}
        for pane in ("model", "output"):
            r = await self.read_live_pane(pane)
            if r.get("ok") and r.get("source") == "live":
                captured[pane] = r.get("content") or ""
        ensure = await self._src_eval("""async () => {
            let ss = window.srcState;
            for (let _i = 0; !ss && _i < 60; _i++) {
                await new Promise(r => setTimeout(r, 500));
                ss = window.srcState;
            }
            if (!ss) return {ok:false, error:'window.srcState missing after 30s wait'};
            await ss.ready();
            let collab = false;
            if (!ss.getDraftId()) {
                try {
                    const drafts = await ss.listDrafts();
                    const named = drafts.find(d => d.id);
                    if (named) await ss.switchDraft(named.id);
                    else await ss.newDraft();
                    await ss.ready();
                } catch (e) {
                    if (!String((e && e.message) || e).includes('live collaboration')) throw e;
                    collab = true;
                }
            }
            return {ok:true, collab, draft_id:ss.getDraftId()};
        }""")
        eres = ensure.get("result") or {}
        if not eres.get("ok"):
            return {"ok": False, "error": eres.get("error") or ensure.get("error")}
        restored = []
        for pane, want in captured.items():
            r = await self.read_live_pane(pane)
            actual = (r.get("content") or "") if r.get("ok") and r.get("source")=="live" else None
            if actual is not None and actual.replace("\r\n", "\n").rstrip("\n") != want.replace("\r\n", "\n").rstrip("\n"):
                w = await self.write_live_pane(pane, want)
                if not w.get("ok"):
                    return {"ok": False, "error": f"pane restore failed: {pane}", "write": w}
                restored.append(pane)
        res = await self._src_eval("""async () => {
            let ss = window.srcState;
            for (let _i = 0; !ss && _i < 60; _i++) {
                await new Promise(r => setTimeout(r, 500));
                ss = window.srcState;
            }
            if (!ss) return {ok:false, error:'window.srcState missing after 30s wait'};
            await ss.ready();
            await ss.prepareForSave();
            if (window.recomputeSaveState) window.recomputeSaveState();
            const block = window.__generatorAiMutationBlock
                ? window.__generatorAiMutationBlock("saving") : null;
            if (block) return {ok:false, error:block, draft_id:ss.getDraftId()};
            if (!window.app || !window.app.saveGenerator)
                return {ok:false, error:'app.saveGenerator missing'};
            const _cap = {save_api:null, derived_api:null, meta_published:null};
            const _of = window.fetch;
            window.fetch = async (...a) => {
              const url = String((a[0] && a[0].url) || a[0] || '');
              const isSave = url.endsWith('/api/save');
              const isDerived = url.endsWith('/api/saveGeneratorDerivedData');
              if (isDerived) { try { _cap.meta_published = JSON.parse(a[1].body).generatorMetaData || null; } catch(e) {} }
              const r = await _of(...a);
              if (isSave || isDerived) { try { const j = await r.clone().json();
                if (isSave) _cap.save_api = {status:j.status, time:j.time, save_count:j.saveCount, source_revision:j.sourceRevision};
                else _cap.derived_api = {status:j.status};
              } catch(e) {} }
              return r;
            };
            let ret, err = null;
            try { ret = await window.app.saveGenerator(); }
            catch (e) { err = String(e); }
            for (let i=0;i<15;i++) {
                if (window.perchanceSaveState === 'saved' && !ss.isDirty() && (!_cap.save_api || _cap.derived_api)) break;
                await new Promise(r=>setTimeout(r,2000));
            }
            window.fetch = _of;
            return {ok: window.perchanceSaveState==='saved' && !ss.isDirty(),
                ret: String(ret), err, state: window.perchanceSaveState,
                dirty: ss.isDirty(), draft_id: ss.getDraftId(),
                    server_saved: !!(_cap.save_api && _cap.save_api.status === 'saved'),
                    save_api: _cap.save_api, derived_api: _cap.derived_api,
                    meta_published: _cap.meta_published, files: ss.list()};
        }""")
        out = res.get("result") or {"ok": False, "error": res.get("error")}
        out["restored_panes"] = restored
        return out

    async def write_src_live(self, path: str, content: str | None = None,
                             content_b64: str | None = None, save: bool = False) -> dict[str, Any]:
        import base64, hashlib, json
        if content is not None and content_b64 is not None:
            return {"ok": False, "error": "pass content or content_b64, not both"}
        if content is not None:
            raw = content.encode("utf-8")
        elif content_b64 is not None:
            try:
                raw = base64.b64decode(content_b64, validate=True)
            except Exception as e:
                return {"ok": False, "error": f"invalid content_b64: {e}"}
        else:
            return {"ok": False, "error": "content or content_b64 required"}
        init = await self.init_src_draft()
        if not init.get("ok"):
            return {"ok": False, "error": "init_src_draft failed", "init": init}
        b64 = base64.b64encode(raw).decode()
        res = await self._src_eval(f"""async () => {{
            let ss = window.srcState;
            for (let _i = 0; !ss && _i < 60; _i++) {{
                await new Promise(r => setTimeout(r, 500));
                ss = window.srcState;
            }}
            if (!ss) return {{ok:false, error:'window.srcState missing after 30s wait'}};
            const bin = atob({json.dumps(b64)});
            const bytes = new Uint8Array(bin.length);
            for (let i=0;i<bin.length;i++) bytes[i] = bin.charCodeAt(i);
            await ss.writeFile({json.dumps(path)}, bytes);
            let saved = false;
            if ({str(save).lower()}) {{ await ss.prepareForSave(); saved = true; }}
            return {{ok:true, saved, entry: ss.list()[{json.dumps(path)}] || null}};
        }}""")
        out = res.get("result") or {"ok": False, "error": res.get("error")}
        if not out.get("ok"):
            return out
        back = await self.read_src_live(path)
        want = hashlib.sha256(raw).hexdigest()
        verified = back.get("ok") and back.get("sha256") == want
        save_res = await self.save_live() if (save and verified) else None
        if save_res is not None:
            out["saved"] = bool(save_res.get("ok"))
            out["entry"] = (save_res.get("files") or {}).get(path, out.get("entry"))
        return {"ok": bool(verified) and (save_res is None or bool(save_res.get("ok"))),
                "path": path, "size": len(raw),
                **({"save": save_res} if save_res is not None else {}),
                "sha256": want, "verified": bool(verified),
                "saved": out.get("saved"), "entry": out.get("entry"),
                **({} if verified else {"error": "src write did not verify on read-back",
                                         "actual_sha256": back.get("sha256")})}

    async def delete_src_live(self, path: str, save: bool = False) -> dict[str, Any]:
        import json
        init = await self.init_src_draft()
        if not init.get("ok"):
            return {"ok": False, "error": "init_src_draft failed", "init": init}
        res = await self._src_eval(f"""async () => {{
            let ss = window.srcState;
            for (let _i = 0; !ss && _i < 60; _i++) {{
                await new Promise(r => setTimeout(r, 500));
                ss = window.srcState;
            }}
            if (!ss) return {{ok:false, error:'window.srcState missing after 30s wait'}};
            const existed = !!ss.list()[{json.dumps(path)}];
            await ss.deleteFile({json.dumps(path)});
            let saved = false;
            if ({str(save).lower()}) {{ await ss.prepareForSave(); saved = true; }}
            return {{ok:true, existed, saved, present_after: !!ss.list()[{json.dumps(path)}]}};
        }}""")
        out = res.get("result") or {"ok": False, "error": res.get("error")}
        if out.get("ok") and save:
            save_res = await self.save_live()
            out["saved"] = bool(save_res.get("ok"))
            out["save"] = save_res
            if not save_res.get("ok"):
                out["ok"] = False
        if out.get("ok") or save:
            out["path"] = path
            out["verified"] = not out.get("present_after")
            out["ok"] = bool(out["verified"]) and (not save or bool(out.get("saved")))
        return out
