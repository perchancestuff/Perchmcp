"""
Playwright browser session for the live Perchance editor.

Default engine: Firefox (best Cloudflare behavior on perchance.org subdomains).
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import time
import pathlib
from pathlib import Path
from typing import Any, Literal

EngineName = Literal["firefox", "chromium", "chrome", "webkit"]

# Raw AI Helper frame capture. The editor client masks server status text
# before display ("continuing on <model>" -> "continuing..."), so perch hooks
# EventSource via an init script and keeps only status/provider/result-note/
# error/connected records: text truncated, no ids, no routing keys, no reply
# or tool content. ai_helper_ask surfaces these as raw_status.
_HELPER_FRAME_HOOK = r"""
(() => {
  if (window.__perchHelperHook) return;
  window.__perchHelperHook = true;
  const frames = [];
  window.__perchHelperFrames = frames;
  const Orig = window.EventSource;
  if (!Orig) return;
  function keep(m) {
    try {
      if (!m || typeof m !== 'object') return;
      let rec = null;
      if (m.t === 'event' && m.ev) {
        const ev = m.ev;
        if (ev.type === 'status') rec = {kind: 'status', text: String(ev.text || '').slice(0, 300),
          reason: ev.reason ? String(ev.reason).slice(0, 120) : undefined};
        else if (ev.type === 'provider-accepted' || ev.type === 'thinking-hidden')
          rec = {kind: ev.type, state: ev.state || undefined};
      } else if (m.t === 'result' && (m.note || m.extraInfo)) {
        rec = {kind: 'result',
          note: m.note ? String(m.note).slice(0, 300) : undefined,
          extraInfo: m.extraInfo ? String(m.extraInfo).slice(0, 300) : undefined};
      } else if (m.t === 'error') {
        rec = {kind: 'error', text: String(m.error || '').slice(0, 300)};
      } else if (m.t === 'connected') {
        rec = {kind: 'connected', busy: !!m.busy};
      }
      if (rec) {
        rec.at = Date.now();
        frames.push(rec);
        if (frames.length > 200) frames.splice(0, frames.length - 200);
      }
    } catch (e) {}
  }
  function Wrapped(url, opts) {
    const es = new Orig(url, opts);
    try {
      const u = String(url);
      if (u.includes('aiAgent') || u.includes('ai-agent')) {
        es.addEventListener('message', e => { try { keep(JSON.parse(e.data)); } catch (_) {} });
      }
    } catch (e) {}
    return es;
  }
  Wrapped.prototype = Orig.prototype;
  Wrapped.CONNECTING = Orig.CONNECTING;
  Wrapped.OPEN = Orig.OPEN;
  Wrapped.CLOSED = Orig.CLOSED;
  Object.defineProperty(window, 'EventSource', {value: Wrapped, writable: true, configurable: true});
})();
"""



class BrowserSession:
    """
    Manages a single Playwright browser + page pointed at a Perchance editor.
    """

    def __init__(
        self,
        *,
        engine: EngineName = "firefox",
        headed: bool = False,
        workspace: Path | None = None,
    ):
        self.engine = engine
        self.headed = headed
        self.workspace = workspace or Path.cwd() / ".perchance-browser"
        self.workspace.mkdir(parents=True, exist_ok=True)
        try:  # remember winning engine/headed across processes
            import json as _json
            _saved = _json.loads((self.workspace / "last-engine.json").read_text())
            if _saved.get("engine") in ("firefox", "chromium", "chrome", "webkit"):
                self.engine = _saved["engine"]
            if isinstance(_saved.get("headed"), bool):
                self.headed = _saved["headed"]
        except Exception:
            pass

        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self.generator_name: str | None = None
        self.collab_key: str | None = None
        self.started_at: float | None = None
        self.last_error: str | None = None
        self.console_log: list[dict[str, Any]] = []
        self.page_errors: list[dict[str, Any]] = []

    @property
    def running(self) -> bool:
        return self._page is not None and not self._page.is_closed()

    def _redact(self, url=None):
        # Also callable unbound as BrowserSession._redact(text) in tests.
        import re as _re
        if isinstance(self, str) and url is None:
            text, key = self, None
        else:
            text, key = url or "", getattr(self, "collab_key", None)
        text = _re.sub(r"(?i)collab(?:=|%3d)[^&#\s]*", "collab=REDACTED", text)
        if key:
            from urllib.parse import quote as _q
            text = text.replace(key, "REDACTED").replace(_q(key, safe=""), "REDACTED")
        return text

    def _redact_obj(self, obj):
        if isinstance(obj, str): return self._redact(obj)
        if isinstance(obj, dict): return {(self._redact(k) if isinstance(k, str) else k): self._redact_obj(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)): return [self._redact_obj(v) for v in obj]
        return obj

    async def start(self, name: str, *, collab_key=None, force=False,
                    width=1500, height=900, headed=None, engine=None):
        """Cloudflare recovery ladder + engine failover matrix."""
        primary = engine or self.engine
        p_headed = self.headed if headed is None else headed
        alt = "firefox" if primary == "chromium" else "chromium"
        engines = [primary] if engine is not None else [primary, alt]
        headeds = [p_headed] if headed is not None else [p_headed, True, False]
        preferred = [(primary, p_headed), (primary, True), (alt, True),
                     (alt, False), (primary, False), (alt, p_headed)]
        matrix = [(e, h) for e, h in preferred if e in engines and h in headeds]
        seen, attempts, result = set(), [], {}
        for eng, hd in matrix:
            if (eng, hd) in seen: continue
            seen.add((eng, hd))
            result = await self._start_once(
                name, collab_key=collab_key, force=force or bool(attempts),
                width=width, height=height, headed=hd, engine=eng,
                _no_fallback=True)
            cf = bool(result.get("cloudflare_challenge")) or \
                "cloudflare" in str(result.get("error", "")).lower()
            attempts.append({"engine": eng, "headed": hd,
                             "ok": bool(result.get("ok")) and not cf,
                             "cloudflare_challenge": cf,
                             "error": result.get("error")})
            if attempts[-1]["ok"]:
                try:
                    import json as _json
                    (self.workspace / "last-engine.json").write_text(
                        _json.dumps({"engine": eng, "headed": hd}))
                except Exception:
                    pass
                break
            if "playwright not installed" in str(result.get("error", "")):
                break
            await self.stop()
        result["ladder_attempts"] = attempts
        if not attempts[-1]["ok"]:
            result["ok"] = False
            result.setdefault("hint",
                "All ladder attempts failed; persistent profile may need "
                "a manual headed pass to earn cf_clearance.")
        return result

    async def open_generator(self, name: str) -> dict[str, Any]:
        """Open generator editor reusing the running session when possible.

        Same generator: status only. Different generator: navigate the
        existing page (no browser relaunch, no engine ladder). No session:
        full start(). Falls back to start(force=True) if navigation fails.
        """
        if self.running and self.generator_name == name and not self.collab_key:
            st = await self.status(); st["reused"] = True; return st
        if self.running:
            from urllib.parse import quote as _quote
            url = f"https://perchance.org/{_quote(name, safe='')}#edit"
            try:
                assert self._page
                await self._page.goto(url, wait_until="domcontentloaded", timeout=60_000)
                await self._wait_for_editor(timeout_ms=45_000)
                self.generator_name = name
                self.collab_key = None
                self.started_at = time.time()
                self.last_error = None
                st = await self.status()
                st["reused"] = True; st["navigated"] = True; st["url"] = self._redact(url)
                return st
            except Exception:
                return await self.start(name, force=True)
        return await self.start(name)

    async def _start_once(
        self,
        name: str,
        *,
        collab_key: str | None = None,
        force: bool = False,
        width: int = 1500,
        height: int = 900,
        headed: bool | None = None,
        engine: EngineName | None = None,
        _no_fallback: bool = False,
    ) -> dict[str, Any]:
        """
        Launch browser and open the generator editor.
        URL shape: https://perchance.org/<name>#edit
        Collab:    https://perchance.org/<name>#edit:collab=<key>
        """
        if headed is not None:
            self.headed = headed
        if engine is not None:
            self.engine = engine

        if (
            self.running
            and not force
            and self.generator_name == name
            and self.collab_key == collab_key
        ):
            return await self.status()

        await self.stop()

        t0 = time.perf_counter()
        try:
            from playwright.async_api import async_playwright
        except ImportError as e:
            return {
                "ok": False,
                "error": "playwright not installed. Run: pip install playwright && playwright install firefox",
                "detail": self._redact(str(e)),
            }

        if os.path.isdir("/data/data/com.termux/files/usr"):
            node = shutil.which("node") or "/data/data/com.termux/files/usr/bin/node"
            if node:
                os.environ.setdefault("PLAYWRIGHT_NODEJS_PATH", node)
            bp = pathlib.Path.home() / "ms-playwright"
            bp.mkdir(exist_ok=True)
            os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(bp))
            os.environ.setdefault("TMPDIR", "/data/data/com.termux/files/usr/tmp")
            if not os.environ.get("DISPLAY") and shutil.which("Xvfb"):
                self._xvfb = subprocess.Popen(
                    ["Xvfb", ":99", "-screen", "0", "1400x1000x24"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                os.environ["DISPLAY"] = ":99"
                self.headed = True
        self._playwright = await async_playwright().start()
        candidates = [self.engine]
        sys_chromium = (os.environ.get("PERCH_BROWSER_PATH")
            or shutil.which("chromium-browser") or shutil.which("chromium")
            or shutil.which("google-chrome"))
        if sys_chromium and not _no_fallback and "chromium" not in candidates:
            candidates.append("chromium")
        errors, launched = [], False
        for cand in candidates:
            launcher = getattr(self._playwright, cand, None)
            if launcher is None:
                errors.append(f"{cand}: unknown engine"); continue
            kwargs = {"headless": not self.headed}
            if cand in ("chromium", "chrome"):
                args = ["--disable-blink-features=AutomationControlled"]
                if sys_chromium:
                    kwargs["executable_path"] = sys_chromium
                    args += ['--disable-gpu', '--disable-dev-shm-usage']
                no_sandbox = bool(os.environ.get('TERMUX_VERSION') or os.path.exists('/data/data/com.termux') or os.environ.get('PERCH_NO_SANDBOX') == '1')
                if no_sandbox:
                    args.append('--no-sandbox')
                kwargs['chromium_sandbox'] = not no_sandbox
                kwargs["args"] = args
            profile = self.workspace / f"profile-{cand}"
            profile.mkdir(parents=True, exist_ok=True)
            kwargs["viewport"] = {"width": width, "height": height}
            if cand == "firefox":
                sys_firefox = os.environ.get("PERCH_FIREFOX_PATH") or shutil.which("firefox")
                if sys_firefox:
                    kwargs["executable_path"] = sys_firefox
                kwargs["user_agent"] = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) "
                                        "Gecko/20100101 Firefox/121.0")
            try:
                self._context = await launcher.launch_persistent_context(str(profile), **kwargs)
                self._browser = None
            except Exception as e:
                errors.append(f"{cand}: {self._redact(str(e))}"); continue
            self.engine, self._launch_errors, launched = cand, errors, True
            break
        if not launched:
            await self.stop()
            return {"ok": False, "error": "All engines failed to launch",
                "attempts": errors,
                "hint": "Desktop: playwright install firefox. Termux: pkg install x11-repo chromium nodejs"}
        try:
            self._page = self._context.pages[0] if self._context.pages else await self._context.new_page()
            self._attach_console_listeners()
            try:
                await self._context.add_init_script(_HELPER_FRAME_HOOK)
            except Exception:
                pass
            try:
                cdp = await self._context.new_cdp_session(self._page)
                await cdp.send("Network.enable")
                await cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
            except Exception:
                pass
        except Exception as e:
            await self.stop()
            return {"ok": False, "error": f"Failed to create page ({self.engine}): {self._redact(str(e))}"}

        # Build editor URL
        from urllib.parse import quote as _quote
        fragment = "edit"
        if collab_key:
            fragment = f"edit:collab={_quote(collab_key, safe='')}"
        url = f"https://perchance.org/{_quote(name, safe='')}#{fragment}"

        try:
            await self._page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            # Wait for editor-ish signals
            await self._wait_for_editor(timeout_ms=45_000)
        except Exception as e:
            self.last_error = self._redact(str(e))
            # Still mark as started so status/recovery tools work
            self.generator_name = name
            self.collab_key = collab_key
            self.started_at = time.time()
            return {
                "ok": False,
                "error": f"Navigation/editor load issue: {self._redact(str(e))}",
                "url": self._redact(url),
                "engine": self.engine,
                "headed": self.headed,
                "ms": int((time.perf_counter() - t0) * 1000),
                "hint": "Try headed=True, force=True, or engine=firefox. Cloudflare may need a retry.",
            }

        self.generator_name = name
        self.collab_key = collab_key
        self.started_at = time.time()
        self.last_error = None

        st = await self.status()
        st["ms"] = int((time.perf_counter() - t0) * 1000)
        st["url"] = self._redact(url)
        return st

    async def _wait_for_editor(self, timeout_ms: int = 45_000) -> None:
        """Best-effort wait until the editor UI is present."""
        assert self._page
        selectors = [".cm-content", "#listsEditor", ".CodeMirror"]
        deadline = time.perf_counter() + timeout_ms / 1000
        last_err = None
        while time.perf_counter() < deadline:
            for sel in selectors:
                try:
                    el = await self._page.query_selector(sel)
                    if el:
                        return
                except Exception as e:
                    last_err = e
            # Cloudflare challenge detection
            content = ""
            try:
                content = (await self._page.content())[:20000].lower()
            except Exception:
                pass
            if any(m in content for m in ("just a moment","cf-browser-verification",
                    "challenges.cloudflare.com","cf-chl","_cf_chl_opt",
                    "checking your browser","verify you are human")):
                await asyncio.sleep(2.0)
                continue
            await asyncio.sleep(0.4)
        if last_err:
            raise TimeoutError(f"Editor not ready: {last_err}")
        raise TimeoutError("Editor selectors never appeared (cloudflare_challenge possible)")

    def _attach_console_listeners(self) -> None:
        """Capture console + page errors from session start (pre-navigation)."""
        if not self._page:
            return
        self.console_log.clear()
        self.page_errors.clear()

        def on_console(msg: Any) -> None:
            try:
                loc = msg.location or {}
            except Exception:
                loc = {}
            self.console_log.append({
                "ts": time.time(), "type": msg.type,
                "text": self._redact(str(msg.text))[:2000],
                "url": self._redact(loc.get("url") or "") or None, "line": loc.get("lineNumber"),
            })
            del self.console_log[:-500]

        def on_pageerror(err: Any) -> None:
            self.page_errors.append({"ts": time.time(), "error": self._redact(str(err))[:2000]})
            del self.page_errors[:-500]

        def on_requestfailed(req: Any) -> None:
            self.page_errors.append({
                "ts": time.time(), "error": self._redact(f"requestfailed: {req.url} {req.failure}"),
            })
            del self.page_errors[:-500]

        self._page.on("console", on_console)
        self._page.on("pageerror", on_pageerror)
        self._page.on("requestfailed", on_requestfailed)

    def console_snapshot(self, clear: bool = False) -> dict[str, Any]:
        snap = {
            "console": list(self.console_log),
            "page_errors": list(self.page_errors),
            "console_count": len(self.console_log),
            "error_count": len(self.page_errors),
        }
        if clear:
            self.console_log.clear(); self.page_errors.clear()
        return snap

    async def stop(self) -> dict[str, Any]:
        errors = []
        for obj, name in (
            (self._page, "page"),
            (self._context, "context"),
            (self._browser, "browser"),
        ):
            if obj is not None:
                try:
                    await obj.close()
                except Exception as e:
                    errors.append(f"{name}: {self._redact(str(e))}")
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception as e:
                errors.append(f"playwright: {self._redact(str(e))}")

        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None
        was = self.generator_name
        self.generator_name = None
        self.collab_key = None
        self.started_at = None
        return {"ok": True, "stopped": was, "errors": errors or None}

    async def status(self) -> dict[str, Any]:
        base = {
            "ok": True,
            "running": self.running,
            "generator": self.generator_name,
            "collab_key_set": bool(self.collab_key),
            "engine": self.engine,
            "headed": self.headed,
            "started_at": self.started_at,
            "last_error": self.last_error,
        }
        if not self.running:
            return base

        assert self._page
        try:
            title = await self._page.title()
            url = self._page.url
            base["title"] = title
            base["url"] = self._redact(url)
            # Probe for Cloudflare
            body_snip = ""
            try:
                body_snip = (await self._page.inner_text("body"))[:400].lower()
            except Exception:
                pass
            base["cloudflare_challenge"] = (
                any(m in body_snip or m in title.lower() for m in
                ("just a moment","checking your browser","verify you are human"))
            )
        except Exception as e:
            base["probe_error"] = self._redact(str(e))
        return base

    async def evaluate(self, js: str, *, frame: str = "page") -> dict[str, Any]:
        """Run JS in page or a named frame (editor / preview)."""
        if not self.running:
            return {"ok": False, "error": "No active session. Call start first."}
        assert self._page
        t0 = time.perf_counter()
        try:
            if frame not in ("page", "preview", "iframe", "output"):
                return {"ok": False, "error": f"unknown frame: {frame!r}", "frame": frame}
            target = self._page
            if frame in ("preview", "iframe", "output"):
                frames = [f for f in self._page.frames
                          if f != self._page.main_frame]
                # Generator runtime lives on a hashed perchance.org
                # subdomain frame; skip about:srcdoc helper frames.
                from urllib.parse import urlparse as _up
                target = next((f for f in frames
                               if (_up(f.url).hostname or "") == "perchance.org"
                               or (_up(f.url).hostname or "").endswith(".perchance.org")), None)
                if target is None:
                    return {"ok": False, "error": "no trusted perchance.org preview frame; refusing arbitrary frame", "frame": frame}
            result = self._redact_obj(await target.evaluate(js))
            return {
                "ok": True,
                "result": result,
                "frame": frame,
                "ms": int((time.perf_counter() - t0) * 1000),
            }
        except Exception as e:
            return {
                "ok": False,
                "error": self._redact(str(e)),
                "frame": frame,
                "ms": int((time.perf_counter() - t0) * 1000),
            }


    def _preview_frame(self):
        if not self.running or not self._page: return None
        frames=[f for f in self._page.frames if f!=self._page.main_frame]
        from urllib.parse import urlparse as _up
        return next((f for f in frames if (_up(f.url).hostname or "")=="perchance.org" or (_up(f.url).hostname or "").endswith(".perchance.org")), None)
    async def _preview_call(self, fn):
        try:
            return await fn()
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}

    async def preview_click(self, selector, timeout=5000):
        fr = self._preview_frame()
        if not fr: return {"ok": False, "error": "no preview frame"}
        async def go():
            await fr.locator(selector).first.click(timeout=timeout); return {"ok": True}
        return await self._preview_call(go)

    async def preview_fill(self, selector, value, timeout=5000):
        fr = self._preview_frame()
        if not fr: return {"ok": False, "error": "no preview frame"}
        async def go():
            await fr.locator(selector).first.fill(str(value), timeout=timeout); return {"ok": True}
        return await self._preview_call(go)

    async def preview_select(self, selector, value, timeout=5000):
        fr = self._preview_frame()
        if not fr: return {"ok": False, "error": "no preview frame"}
        async def go():
            await fr.locator(selector).first.select_option(str(value), timeout=timeout); return {"ok": True}
        return await self._preview_call(go)

    async def preview_press(self, selector, key, timeout=5000):
        fr = self._preview_frame()
        if not fr: return {"ok": False, "error": "no preview frame"}
        async def go():
            await fr.locator(selector).first.press(str(key), timeout=timeout); return {"ok": True}
        return await self._preview_call(go)

    async def preview_wait_for(self, selector, state="visible", timeout=5000):
        fr = self._preview_frame()
        if not fr: return {"ok": False, "error": "no preview frame"}
        async def go():
            await fr.locator(selector).first.wait_for(state=state, timeout=timeout); return {"ok": True}
        return await self._preview_call(go)

    async def preview_read(self, selector=None, attribute=None):
        fr = self._preview_frame()
        if not fr: return {"ok": False, "error": "no preview frame", "url": None}
        async def go():
            out = {"ok": True, "url": self._redact(fr.url)}
            if selector:
                loc = fr.locator(selector); out["count"] = await loc.count()
                if out["count"]:
                    first = loc.first
                    out["visible"] = await first.is_visible()
                    out["text"] = self._redact((await first.inner_text())[:4000])
                    if attribute:
                        v = await first.get_attribute(attribute)
                        out["attribute"] = self._redact(v) if isinstance(v, str) else v
                else:
                    out["visible"] = False; out["text"] = None
            return out
        return await self._preview_call(go)

    async def screenshot(
        self,
        path: str | Path | None = None,
        *,
        what: str = "editor",
        full_page: bool = False,
    ) -> dict[str, Any]:
        if not self.running:
            return {"ok": False, "error": "No active session"}
        assert self._page
        if path is None:
            path = self.workspace / f"shot_{int(time.time())}.png"
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)

        try:
            if what == "preview":
                # Try to screenshot the main generator iframe
                fr = self._preview_frame()
                frame_el = await fr.frame_element() if fr else None
                if frame_el:
                    await frame_el.screenshot(path=str(path))
                else:
                    await self._page.screenshot(path=str(path), full_page=full_page)
            else:
                await self._page.screenshot(path=str(path), full_page=full_page)
            return {"ok": True, "path": str(path), "what": what}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}

    async def click(self, selector: str, *, nth: int = 0, timeout: int = 10_000) -> dict[str, Any]:
        if not self.running:
            return {"ok": False, "error": "No active session"}
        assert self._page
        try:
            loc = self._page.locator(selector)
            await loc.nth(nth).click(timeout=timeout)
            return {"ok": True, "selector": selector, "nth": nth}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e)), "selector": selector}

    async def hover(self, selector: str, *, nth: int = 0, timeout: int = 10_000) -> dict[str, Any]:
        if not self.running:
            return {"ok": False, "error": "No active session"}
        assert self._page
        try:
            await self._page.locator(selector).nth(nth).hover(timeout=timeout)
            return {"ok": True, "selector": selector, "nth": nth}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e)), "selector": selector}

    async def type_text(
        self,
        selector: str,
        text: str,
        *,
        clear: bool = True,
        timeout: int = 10_000,
    ) -> dict[str, Any]:
        if not self.running:
            return {"ok": False, "error": "No active session"}
        assert self._page
        try:
            loc = self._page.locator(selector).first
            if clear:
                await loc.fill(text, timeout=timeout)
            else:
                await loc.type(text, timeout=timeout)
            return {"ok": True, "selector": selector, "length": len(text)}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}

    async def insert_text(self, selector: str, text: str, *, nth: int = 0) -> dict[str, Any]:
        """Click element, select all, insert text as real keyboard input (CM6-safe)."""
        if not self.running:
            return {"ok": False, "error": "No active session"}
        assert self._page
        async def _dismiss_draft_picker():
            try:
                await self._page.evaluate(
                    "() => { const d = document.querySelector('[data-draft-picker],[data-draft-toast]');"
                    " if (d) d.remove(); return !!d; }")
            except Exception:
                pass
        try:
            await _dismiss_draft_picker()
            # Focus via JS: the editor click point is routinely covered by
            # the preview iframe, draft picker, or draft toast.
            focused = await self._page.evaluate(
                """([sel, nth]) => { const el = document.querySelectorAll(sel)[nth];
                    if (!el) return false; el.focus();
                    return document.activeElement === el; }""",
                [selector, nth])
            if not focused:
                await _dismiss_draft_picker()
                await self._page.locator(selector).nth(nth).click(
                    timeout=10_000, force=True)
            await self._page.keyboard.press("Control+A")
            await self._page.evaluate(
                """([sel, nth, text]) => {
                    const el = document.querySelectorAll(sel)[nth];
                    const dt = new DataTransfer();
                    dt.setData('text/plain', text);
                    el.dispatchEvent(new ClipboardEvent('paste',
                        {clipboardData: dt, bubbles: true, cancelable: true}));
                }""", [selector, nth, text])
            await self._page.wait_for_timeout(300)
            return {"ok": True, "method": "paste-event", "length": len(text)}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}

    def _get_page(self):
        for attr in ("page", "_page", "browser_page"):
            pg = getattr(self, attr, None)
            if pg is not None:
                return pg
        ctx = getattr(self, "context", None) or getattr(self, "_context", None)
        if ctx is not None and ctx.pages:
            return ctx.pages[0]
        return None

    async def snapshot(self, *, frame: str = "page", limit: int = 120) -> dict[str, Any]:
        """List visible interactive elements with usable selectors."""
        js = """() => {
          const els = [...document.querySelectorAll(
            'a,button,input,textarea,select,[role=button],[onclick]')];
          const out = [];
          for (const el of els) {
            const r = el.getBoundingClientRect();
            if (r.width === 0 || r.height === 0) continue;
            const style = getComputedStyle(el);
            if (style.visibility === 'hidden' || style.display === 'none') continue;
            let sel = el.tagName.toLowerCase();
            if (el.id) sel += '#' + CSS.escape(el.id);
            else if (el.className && typeof el.className === 'string')
              sel += '.' + el.className.trim().split(/\\s+/).slice(0,2).map(c=>CSS.escape(c)).join('.');
            out.push({
              selector: sel,
              tag: el.tagName.toLowerCase(),
              type: el.getAttribute('type') || undefined,
              text: (el.innerText || el.value || el.placeholder || '').trim().slice(0, 80),
              href: el.href || undefined,
              x: Math.round(r.x), y: Math.round(r.y),
              w: Math.round(r.width), h: Math.round(r.height),
            });
            if (out.length >= LIMIT) break;
          }
          return {url: location.href, title: document.title, count: out.length, elements: out};
        }""".replace("LIMIT", str(int(limit)))
        _res = await self.evaluate(js, frame=frame)
        if isinstance(_res, dict):
            if _res.get("url"): _res["url"] = self._redact(_res["url"])
            for _el in _res.get("elements") or []:
                if isinstance(_el, dict) and _el.get("href"):
                    _el["href"] = self._redact(_el["href"])
        return _res

    async def press(self, key: str, *, selector: str | None = None) -> dict[str, Any]:
        page = self._get_page()
        if page is None:
            return {"ok": False, "error": "no live page; start a session first"}
        try:
            if selector:
                await page.focus(selector, timeout=10_000)
            await page.keyboard.press(key)
            return {"ok": True, "key": key, "selector": selector}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}

    async def set_viewport(self, width: int, height: int) -> dict[str, Any]:
        page = self._get_page()
        if page is None:
            return {"ok": False, "error": "no live page; start a session first"}
        try:
            await page.set_viewport_size({"width": int(width), "height": int(height)})
            return {"ok": True, "width": int(width), "height": int(height)}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}

    async def wait(self, *, selector: str | None = None, ms: int = 0,
                   text: str | None = None, timeout: int = 15_000) -> dict[str, Any]:
        page = self._get_page()
        if page is None:
            return {"ok": False, "error": "no live page; start a session first"}
        try:
            if selector:
                await page.wait_for_selector(selector, timeout=timeout)
                return {"ok": True, "waited_for": selector}
            if text:
                await page.wait_for_function(
                    "t => document.body && document.body.innerText.includes(t)",
                    arg=text, timeout=timeout)
                return {"ok": True, "waited_for_text": text}
            await page.wait_for_timeout(int(ms))
            return {"ok": True, "waited_ms": int(ms)}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}

    async def navigate(self, url: str) -> dict[str, Any]:
        if not self.running:
            return {"ok": False, "error": "No active session"}
        assert self._page
        if '\\' in url:
            return {'ok': False, 'error': 'backslashes are not allowed in URLs'}
        from urllib.parse import urlparse
        _u = urlparse(url)
        _host = (_u.hostname or '').lower()
        if _u.scheme != 'https' or not (_host == 'perchance.org' or _host.endswith('.perchance.org')):
            return {'ok': False, 'error': f'navigate only allows https://perchance.org URLs: {self._redact(url)}'}
        try:
            await self._page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            from urllib.parse import unquote as _uq
            self.generator_name = _uq(_u.path.strip("/")) or None
            _frag = _u.fragment
            self.collab_key = _uq(_frag.split("collab=",1)[1].split("&")[0]) if "collab=" in _frag else None
            return {"ok": True, "url": self._redact(self._page.url)}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}

    async def content(self) -> dict[str, Any]:
        if not self.running:
            return {"ok": False, "error": "No active session"}
        assert self._page
        try:
            html = await self._page.content()
            return {"ok": True, "length": len(html), "html_preview": self._redact(html)[:2000]}
        except Exception as e:
            return {"ok": False, "error": self._redact(str(e))}
