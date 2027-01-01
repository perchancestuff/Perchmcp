#!/usr/bin/env python3
"""
perch — MCP server for Perchance.org generators.

Full loop: browser-free pull, DSL analysis, workspace-first edits,
live Playwright session (Firefox default), semantic list tools, UI batching.

Run:
  pip install -r requirements.txt
  playwright install firefox
  python server.py
"""

from __future__ import annotations
import inspect as pyinspect

import asyncio, contextlib, os
import base64
import functools
import hashlib
import secrets
import re
import json
import sys
import time
from pathlib import Path
from typing import Annotated, Any
from pydantic import Field
from mcp.types import ToolAnnotations

try:
    from mcp.server.mcpserver import MCPServer as FastMCP  # SDK v2
    try:
        from mcp.server.mcpserver import Context
    except ImportError:
        Context = object  # type: ignore
except ModuleNotFoundError:
    try:
        from mcp.server.fastmcp import Context, FastMCP  # SDK v1
    except ModuleNotFoundError:
        raise SystemExit(
            "perch: 'mcp' not found in this Python (" + sys.executable + ").\n"
            "Run with the venv Python, e.g. ~/perch/.venv/bin/python server.py\n"
            "Install deps there: pip install -r requirements.txt") from None

from core.api import PerchanceAPI
from core.browser import BrowserSession
from core.dsl import PerchanceDSL
from core.gate_audit import audit as _gate_audit
from core.publish_audit import audit as _publish_audit
from core.editor import LiveEditor
from core.upload import upload_public as _upload_public
from core.workspace import Workspace

# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------

mcp = FastMCP(
    "perch",
    log_level="WARNING",
    instructions=(
        "MCP server for reading, analyzing, and live-editing Perchance.org generators. "
        "Prefer pull + local workspace for reads. Use start only when you need live UI, "
        "eval, or live writes. main.pjs is a Perchance DSL, not JavaScript."
    ),
)

# Tool profiles: --read-only / PERCH_READ_ONLY=1 registers browser-free reads
# only, so an agent inspecting a stranger's generator has no eval_js, no
# remote writes, and no logged-in browser to abuse. pull and auto-pulling
# read tools still write the local workspace copy; force is stripped. --profile core|live|full
# (or PERCH_PROFILE) trims context: core is browser-free + local edits,
# live (default) adds session/UI/sync/release tools; full adds account/admin/plugin tools.
import os as _os
_READ_ONLY=set("pull inspect read_local outline analyze_lists audit_age_gate audit_publish grep_source find_list diff generator_screenshot".split())
_CORE=_READ_ONLY|set("edit_list patch_local write_local move_src fork_generator snapshot_generator set_meta".split())
_LIVE=_CORE|set("start status stop navigate read_live write_live copy_lines init_src_draft inspect_src_live edit_src_live delete_src_live push_src push_all save_live undo patch_live refresh console_errors eval_js ai_helper_ask ai_helper_reset_draft perchance_agent perchance_agent_tools shot snapshot batch collab_key collab_link_add collab_link_list collab_link_remove collab_key_regenerate collab_key_delete autocomplete generator_test generator_check generator_release_prepare generator_release_status generator_release_confirm brand_generator brand_my_generators brand_setup forum_login forum_post forge_kit_add".split())
# Prefixes from aiAgentClient.js CLIENT_STATUS (2026-12-31): model
# migration/fallback and recovery lines are busy, not idle. Without
# these, "upgrading chat to the new AI model..." reads as settled.
_HELPER_BUSY_STATUS = ("waiting for a free slot", "starting", "queued", "composing",
                      "continuing", "resuming", "ai hiccup", "condensing",
                      "the conversation is getting long", "saving",
                      "the ai is handling", "delivery of your message",
                      "your message may have started", "recovering a request",
                      "the ai service is restarting", "the ai service restarted",
                      "retrying", "still sending", "upgrading chat",
                      "switching", "returning chat", "repairing chat")
_PROFILE=_os.environ.get("PERCH_PROFILE","live").lower()
_READONLY=False
_HTTP=_os.environ.get('PERCH_HTTP','').strip().lower() in ('1','true','yes','on')
_HTTP_HOST=_os.environ.get('PERCH_HTTP_HOST','127.0.0.1')
_HTTP_PORT=int(_os.environ.get('PERCH_HTTP_PORT','8765'))
_env_ro=_os.environ.get("PERCH_READ_ONLY","").strip().lower()
if _env_ro in ("1","true","yes","on"): _READONLY=True
elif _env_ro not in ("","0","false","no","off"):
    raise SystemExit(f"perch: PERCH_READ_ONLY={_env_ro!r} not understood, use 1/true/yes/on or 0/false/no/off")
_is_cli = _os.path.basename(sys.argv[0]) in ("server.py", "perch", "perch-mcp")
_UI_COMMAND = _is_cli and len(sys.argv) > 1 and sys.argv[1] == "ui"
_args = sys.argv[2:] if _UI_COMMAND else (sys.argv[1:] if _is_cli else [])
_i = 0
while _i<len(_args):
    _a=_args[_i]
    if _a=="--read-only": _READONLY=True
    elif _a=="--http": _HTTP=True
    elif _a.startswith("--http="):
        _HTTP=True
        _hp=_a.split("=",1)[1]
        if ":" in _hp: _HTTP_HOST,_HTTP_PORT=_hp.rsplit(":",1)[0],int(_hp.rsplit(":",1)[1])
        elif _hp: _HTTP_PORT=int(_hp)
    elif _a in ("--tools","doctor","--doctor"): pass
    elif _a.startswith("--profile="): _PROFILE=_a.split("=",1)[1].lower()
    elif _a=="--profile":
        _i+=1
        if _i>=len(_args): raise SystemExit("perch: --profile needs a value: core, live, or full")
        _PROFILE=_args[_i].lower()
    else:
        raise SystemExit(f"perch: unknown flag {_a!r}. Known flags: --read-only, --profile=core|live|full, --http[=HOST:PORT], --tools")
    _i+=1
if _PROFILE not in ("core","live","full"): raise SystemExit(f"perch: unknown profile {_PROFILE!r}, use core, live, or full")
_ENABLED=_READ_ONLY if _READONLY else {"core":_CORE,"live":_LIVE}.get(_PROFILE)
if _ENABLED is not None:
    _orig_tool=mcp.tool
    def _filtered_tool(*args,**kwargs):
        def deco(fn):
            return _orig_tool(*args,**kwargs)(fn) if fn.__name__ in _ENABLED else fn
        return deco
    mcp.tool=_filtered_tool

WORKSPACE = Workspace(Path.cwd() / ".perchance-workspace")
API = PerchanceAPI()
DSL = PerchanceDSL()
SESSION = BrowserSession(engine="firefox", headed=False, workspace=Path.cwd() / ".perchance-browser")
EDITOR = LiveEditor(SESSION, WORKSPACE)

_PUSH_LOCKS: dict = {}
_SESSION_LOCK = asyncio.Lock()
_SESSION_EPOCH = [0]  # bumped on every start/stop; release prepare binds it
def _push_lock(name: str):
    return _PUSH_LOCKS.setdefault(name, asyncio.Lock())

_DRAFT_DIRTY: dict = {}  # name -> {component: reason}; persisted per-generator

def _dirty_file(name):
    try:
        d=WORKSPACE.path_for(name)
        return None if d.is_symlink() else d/".perch-dirty.json"
    except Exception: return None

def _load_dirty(name):
    if name in _DRAFT_DIRTY: return
    f=_dirty_file(name)
    if f and f.is_file():
        try:
            data=json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data,dict) and data: _DRAFT_DIRTY[name]={str(k):str(v) for k,v in data.items()}
        except Exception: _DRAFT_DIRTY[name]={"unknown":"unreadable .perch-dirty.json; reconcile manually"}

def _persist_dirty(name):
    f=_dirty_file(name)
    if not f:
        if _DRAFT_DIRTY.get(name):
            print(f"perch: WARNING dirty state for {name!r} not persisted (no workspace dir); guard is memory-only until restart", file=sys.stderr)
        return
    try:
        f.parent.mkdir(parents=True,exist_ok=True)
        if _DRAFT_DIRTY.get(name):
            tmp=f.with_suffix(".json.tmp"); tmp.write_text(json.dumps(_DRAFT_DIRTY[name]),encoding="utf-8")
            with open(tmp,"rb+") as fh: os.fsync(fh.fileno())
            tmp.replace(f)
        elif f.exists(): f.unlink()
    except Exception as e:
        print(f"perch: WARNING failed to persist dirty state for {name!r}: {e}; guard is memory-only until restart", file=sys.stderr)

def _is_dirty(name):
    _load_dirty(name); return name in _DRAFT_DIRTY

def _mark_dirty(name, comp, reason):
    _load_dirty(name); _DRAFT_DIRTY.setdefault(name, {})[comp] = reason; _persist_dirty(name)

def _dirty_msg(name):
    _load_dirty(name)
    return "; ".join(f"{c}: {r}" for c, r in sorted(_DRAFT_DIRTY.get(name, {}).items()))

def _clear_dirty(name, comps=None):
    _load_dirty(name)
    if comps is None:
        _DRAFT_DIRTY.pop(name, None); _persist_dirty(name); return
    d = _DRAFT_DIRTY.get(name, {})
    for c in comps: d.pop(c, None)
    if not d: _DRAFT_DIRTY.pop(name, None)
    _persist_dirty(name)

def _serialize_session(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        async with _SESSION_LOCK:
            return await fn(*args, **kwargs)
    return wrapper

def _serialize_live(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        _n = SESSION.generator_name
        async with _SESSION_LOCK:
            if isinstance(_n, str) and _n and SESSION.generator_name != _n:
                return _err(f"Live session switched from '{_n}' to '{SESSION.generator_name}' while waiting; retry the operation.")
            if not isinstance(_n, str) or not _n:
                return await fn(*args, **kwargs)
            async with _push_lock(_n):
                return await fn(*args, **kwargs)
    return wrapper

@contextlib.asynccontextmanager
async def _maybe_session(name):
    # Pushes only touch the browser when the session is on this generator;
    # lock then, so pushes to other generators stay parallel.
    if SESSION.generator_name == name:
        async with _SESSION_LOCK:
            yield
    else:
        yield

async def _pull_locked(imp, root):
    if imp == root:
        return
    async with _push_lock(imp):
        if not WORKSPACE.exists(imp):
            await API.pull(imp, WORKSPACE.root)

def _serialize_workspace(fn):
    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        if fn.__name__ == "fork_generator":
            _n = kwargs.get("target") or (args[1] if len(args) > 1 else None)
        else:
            _n = kwargs.get("name") or (args[0] if args else None)
        if not isinstance(_n, str) or not _n:
            return await fn(*args, **kwargs)
        async with _push_lock(_n):
            return await fn(*args, **kwargs)
    return wrapper


def _ok(**kwargs: Any) -> str:
    payload = {"ok": True, **kwargs}
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


def _err(msg: str, **kwargs: Any) -> str:
    payload = {"ok": False, "error": msg, **kwargs}
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


# ===========================================================================
# Browser-free tools
# ===========================================================================


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def pull(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], write_files: Annotated[bool, Field(description='Write fetched source into the local workspace (default true)')] = True, include_src: Annotated[bool, Field(description='Also download saved src/ files into the workspace')] = True,
               force: Annotated[bool, Field(description='Force the operation even if state already exists')] = False) -> str:
    """
    Browser-free: fetch generator source (main.pjs + index.html) into local workspace.
    Conflict check: if local files were edited since the last pull (baseline
    manifest) and differ from remote, refuse and report instead of clobbering.
    force=True overwrites anyway, except in --read-only mode where force is
    ignored so an inspecting agent cannot clobber local edits.
     Not fetch_generator, which returns source inline and writes nothing; pull writes the workspace you then edit."""
    if _READONLY: force=False
    t0 = time.perf_counter()
    try:
        gen = _gen_dir(name)
        baseline_path = gen / ".perch-baseline.json"
        if write_files and not force and gen.is_dir():
            baseline = {}
            if baseline_path.is_file():
                try: baseline = _baseline_files(baseline_path)
                except Exception: baseline = {}
            remote = await API.fetch_generator(name)
            if not remote.get("ok"):
                return _err(remote.get("lists_error") or remote.get("html_error") or "fetch failed", name=name)
            remote_hashes = {
                "main.pjs": hashlib.sha256((remote.get("modelText") or "").encode()).hexdigest(),
                "index.html": hashlib.sha256((remote.get("outputTemplate") or "").encode()).hexdigest(),
            }
            conflicts = []
            for rel, rhash in remote_hashes.items():
                f = gen / rel
                if not f.is_file():
                    if baseline.get(rel): conflicts.append({'file': rel, 'baseline': 'missing locally, edited since last pull'})
                    continue
                lhash = hashlib.sha256(f.read_bytes()).hexdigest()
                if lhash != rhash and baseline.get(rel) != lhash:
                    conflicts.append({"file": rel, "local_sha256": lhash[:16],
                                      "remote_sha256": rhash[:16],
                                      "baseline": "edited since last pull" if rel in baseline
                                                  else "no baseline (pre-check workspace)"})
            src_dir = gen / "src"
            if include_src and src_dir.is_dir():
                _m = await API._fetch_src_manifest(name)
                remote_src = (set((_m.get("manifest") or {}).keys())
                              if _m.get("ok") else None)
                for f in sorted(src_dir.rglob("*")):
                    if not f.is_file(): continue
                    rel = f.relative_to(gen).as_posix()
                    if f.is_symlink():
                        conflicts.append({"file": rel,
                                          "baseline": "symlink in src/, pull refuses to write through it"})
                        continue
                    lhash = hashlib.sha256(f.read_bytes()).hexdigest()
                    if rel in baseline and baseline[rel] != lhash:
                        conflicts.append({"file": rel, "local_sha256": lhash[:16],
                                          "baseline": "edited since last pull, pull may overwrite"})
                    elif rel not in baseline and (remote_src is None
                            or f.relative_to(src_dir).as_posix() in remote_src):
                        conflicts.append({"file": rel, "local_sha256": lhash[:16],
                                          "baseline": "no baseline, remote has this src file, pull may overwrite"})
            if conflicts:
                return json.dumps({"ok": False, "conflict": True, "name": name,
                    "conflicts": conflicts,
                    "hint": "diff_local to inspect, push_all/save to keep local, "
                            "or pull(force=True) to overwrite"},
                    ensure_ascii=False, indent=2)
        result = await API.pull(name, WORKSPACE.root, write_files=write_files, include_src=include_src)
        if write_files and result.get("ok"):
            files = {}
            if baseline_path.is_file():
                try: files = json.loads(baseline_path.read_text()).get("files", {})
                except Exception: files = {}
            for rel in ("main.pjs", "index.html"):
                f = gen / rel
                if f.is_file(): files[rel] = hashlib.sha256(f.read_bytes()).hexdigest()
            if include_src:
                # Baseline src entries = exactly what this pull fetched (key
                # cache), never local-only files that happen to sit in src/.
                _cache = gen / ".perch-src-keys.json"
                _keys = []
                if _cache.is_file() and not _cache.is_symlink():
                    try: _keys = list(json.loads(_cache.read_text()).keys())
                    except Exception: _keys = []
                files = {k: v for k, v in files.items()
                         if not k.startswith("src/") or k[4:] in _keys}
                for _rel in _keys:
                    if ".." in _rel.split("/") or chr(92) in _rel: continue
                    f = gen.joinpath("src", *_rel.split("/"))
                    if f.is_file() and not f.is_symlink():
                        files[f"src/{_rel}"] = hashlib.sha256(f.read_bytes()).hexdigest()
            _tmp = baseline_path.with_suffix(".json.tmp")
            _tmp.write_text(json.dumps({"files": files}, indent=2))
            _tmp.replace(baseline_path)
            result["baseline_files"] = len(files)
        result["ms"] = int((time.perf_counter() - t0) * 1000)
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e), name=name)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def fetch_generator(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """Fetch a generator's source (modelText from main.pjs and outputTemplate from index.html) over HTTP without a browser and without writing any files. Read-only. Use pull instead when you want the source saved into the local workspace for editing. Not pull, which writes main.pjs/index.html into the local workspace; use fetch_generator only to inspect source inline."""
    t0 = time.perf_counter()
    try:
        data = await API.fetch_generator(name)
        # Truncate huge bodies for MCP transport
        for key in ("modelText", "outputTemplate"):
            if key in data and isinstance(data[key], str) and len(data[key]) > 80_000:
                data[key] = data[key][:80_000] + "\n/* …truncated… */"
        data["ms"] = int((time.perf_counter() - t0) * 1000)
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e), name=name)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def list_src(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """
    Browser-free list of saved generator src/ files via srcManifest.
    Collab pending files require a live session.
     Saved server src/ list, browser-free. Not list_src_live, which includes unsaved live changes."""
    try:
        return json.dumps(await API.list_src(name), ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_src(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], path: Annotated[str, Field(description='File path, relative to the generator src/ or workspace folder')]) -> str:
    """Browser-free fetch of a saved src/ file by path (manifest -> uploads key, size+sha256 verified). Saved server copy, browser-free. Not read_src_live, which reads unsaved live-session src/."""
    try:
        data = await API.fetch_src_file(name, path)
        if data.get("content") and len(str(data["content"])) > 60_000:
            data["content"] = str(data["content"])[:60_000] + "\n/* truncated */"
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def workspace_status(name: Annotated[str | None, Field(description='Generator name, the <name> in perchance.org/<name>')] = None) -> str:
    """Show local workspace status for one generator or list all."""
    if name:
        return _ok(**WORKSPACE.status(name))
    gens = WORKSPACE.list_generators()
    return _ok(generators=gens, root=str(WORKSPACE.root))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def read_local(
    name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')],
    pane: Annotated[str, Field(description="Editor pane: model or output")] = "model",
    offset: Annotated[int, Field(description="1-indexed starting line")] = 1,
    limit: Annotated[int, Field(description="Maximum lines or items")] = 200,
    scope: Annotated[str, Field(description="Read target: pane or file")] = "pane",
    path: Annotated[str | None, Field(description="Workspace-relative path; required for file scope")] = None,
    as_b64: Annotated[bool, Field(description="Return file content as Base64")] = False,
) -> str:
    """Read a local generator pane or arbitrary workspace file. Read-only."""
    try:
        if limit < 1:
            return _err("limit must be >= 1")
        if scope == "pane":
            text = WORKSPACE.read_pane(name, pane)
            lines = text.splitlines()
            start_line = max(1, offset)
            end = min(len(lines), start_line + limit - 1)
            numbered = [f"{i}|{lines[i-1]}" for i in range(start_line, end + 1)]
            return _ok(
                name=name, pane=pane, offset=start_line, end=end,
                total_lines=len(lines), lines=numbered,
                truncated=end < len(lines),
            )

        if scope == "file":
            if not path:
                return _err("path is required when scope=file")
            fp = _safe_gen_path(name, path)
            if not fp.is_file():
                return _err(f"no such file: {path}")
            raw = fp.read_bytes()
            out = {
                "ok": True, "name": name, "path": path,
                "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            }
            if as_b64:
                out["content_b64"] = base64.b64encode(raw).decode()
            else:
                try:
                    file_text = raw.decode("utf-8")
                    out["content"] = file_text[:60_000]
                    out["truncated"] = len(file_text) > 60_000
                    out["binary"] = False
                except UnicodeDecodeError:
                    out["content_b64"] = base64.b64encode(raw).decode()
                    out["binary"] = True
            return json.dumps(out, ensure_ascii=False, indent=2)

        return _err("Unknown scope; use 'pane' or 'file'")
    except Exception as e:
        return _err(str(e))
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def outline(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], pane: Annotated[str, Field(description="Editor pane: 'model' (main.pjs DSL) or 'output' (index.html)")] = "model", limit: Annotated[int, Field(description='Maximum number of lines or items to return')] = 200) -> str:
    """
    DSL-aware outline of lists/imports in main.pjs (or raw structure for HTML).
    Prefer over reading entire 40k-line files.
    """
    try:
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        text = WORKSPACE.read_pane(name, pane)
        if pane.lower() in ("model", "main", "lists", "main.pjs"):
            data = DSL.outline(text, limit=limit)
        else:
            data = {
                "ok": True,
                "pane": pane,
                "total_lines": text.count("\n") + 1,
                "note": "HTML pane — use grep/read_local for structure",
                "preview": text[:1500],
            }
        data["name"] = name
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def analyze_lists(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """Analyze main.pjs list structure: empty lists, item weights, undefined [references], and duplicate names. Read-only, auto-pulls the generator if not in the workspace. Use outline for a quick map, find_list for one list's contents."""
    try:
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        text = WORKSPACE.read_model(name)
        data = DSL.analyze_lists(text)
        data["name"] = name
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def audit_age_gate(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """Audit a generator's 18+ age gate: runs first, explicit confirm, stored attestation, leave path, fail-closed, tamper re-check, expiry, clean $meta, content not embedded in source. Follows gate-named imports and audits their source too. Read-only, auto-pulls if missing. A client-side gate is a self-declaration barrier, not age verification; use analyze_lists for list structure instead."""
    try:
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        model = WORKSPACE.read_model(name)
        html = WORKSPACE.read_output(name)
        imported = {}
        for imp in __import__('re').findall(r"\{import:([\w-]+)\}", model):
            if 'gate' in imp.lower():
                if not WORKSPACE.exists(imp):
                    await _pull_locked(imp, name)
                imported[imp] = WORKSPACE.read_model(imp) + "\n" + WORKSPACE.read_output(imp)
        data = _gate_audit(model, html, imported)
        data["name"] = name
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def audit_publish(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """Pre-publish checklist for a generator: $meta title/description/tags/image, TODO markers, console.log, hardcoded secrets, and an age gate if adult signals are present. Read-only, auto-pulls if missing, follows gate-named imports. Use before sharing publicly; audit_age_gate for the deep gate check, analyze_lists for list structure."""
    try:
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        model = WORKSPACE.read_model(name); html = WORKSPACE.read_output(name)
        imported = {}
        for imp in __import__('re').findall(r"\{import:([\w-]+)\}", model):
            if 'gate' in imp.lower():
                if not WORKSPACE.exists(imp):
                    await _pull_locked(imp, name)
                imported[imp] = WORKSPACE.read_model(imp) + "\n" + WORKSPACE.read_output(imp)
        data = _publish_audit(model, html, imported); data["name"] = name
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def fork_generator(source: Annotated[str, Field(description='Existing generator to copy, the <name> in perchance.org/<name>')], target: Annotated[str, Field(description='New generator name for the fork')], overwrite: Annotated[bool, Field(description='Replace an existing local workspace copy of target')] = False) -> str:
    """Fork a generator into the local workspace under a new name: fetches source panes browser-free, writes them as target, ready to edit and push. Perchance has no API to create generators, so create target once in the browser if it does not exist remotely, then start + push_all. Not pull (same name mirror); not push_all (syncs existing workspace copy)."""
    try:
        if WORKSPACE.exists(target) and not overwrite:
            return _err(f"Local copy of '{target}' exists; pass overwrite=true to replace it.")
        remote = await API.fetch_generator(source)
        if not remote.get("ok"):
            return _err(f"Could not fetch '{source}'")
        d = WORKSPACE.gen_dir(target)
        if overwrite:
            import shutil as _sh
            _sh.rmtree(d / "src", ignore_errors=True)
            for _stale in (".perch-baseline.json", ".perch-src-keys.json"):
                (d / _stale).unlink(missing_ok=True)
        (d / "main.pjs").write_text(remote.get("modelText") or "", encoding="utf-8", newline="")
        (d / "index.html").write_text(remote.get("outputTemplate") or "", encoding="utf-8", newline="")
        src = await API._pull_src(source, d)
        exists_remote = bool((await API.fetch_generator(target)).get("ok"))
        return _ok(source=source, target=target, target_exists_remote=exists_remote, src=src,
                   note=("Target exists remotely: start(target) then push_all(target, dry_run=false)."
                         if exists_remote else
                         f"Create perchance.org/{target} in the browser once, then start + push_all."))
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def snapshot_generator(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], label: Annotated[str, Field(description='Label for this snapshot, e.g. before-redesign')] = "manual") -> str:
    """Take an explicit labeled local snapshot of a generator's workspace panes now, kept with automatic pre-push snapshots (newest 20). Restore with undo, list with history. Use before risky edits. Not history (lists only); not undo (restores)."""
    try:
        if not WORKSPACE.exists(name):
            return _err("No local copy. Run pull first.", name=name)
        snap = WORKSPACE.snapshot_history(name, WORKSPACE.read_model(name), WORKSPACE.read_output(name), label)
        return _ok(name=name, snapshot=snap, note="undo(name) restores the newest snapshot")
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def grep_source(
    name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')],
    pattern: Annotated[str, Field(description='Regex pattern to search for')],
    pane: Annotated[str, Field(description="Editor pane: 'model' (main.pjs DSL) or 'output' (index.html)")] = "model",
    ignore_case: Annotated[bool, Field(description='Case-insensitive matching (default true)')] = True,
    max_matches: Annotated[int, Field(description='Maximum matches to return (default 40)')] = 40,
) -> str:
    """Regex-search one pane of a generator in the local workspace, auto-pulling it first if missing. Returns matching lines with line numbers as JSON. Prefer this over read_local when hunting a symbol or string; use find_list when you want a whole named list."""
    try:
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        text = WORKSPACE.read_pane(name, pane)
        data = DSL.grep(text, pattern, ignore_case=ignore_case, max_matches=max_matches)
        data["name"] = name
        data["pane"] = pane
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_workspace
async def find_list(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], list_name: Annotated[str, Field(description='Name of a list defined in main.pjs')]) -> str:
    """Return the line range and items of one named list in main.pjs from the local workspace, auto-pulling the generator first if missing. Read-only. Use outline to see all lists, grep_source to search raw text, edit_list to change the items."""
    try:
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        text = WORKSPACE.read_model(name)
        data = DSL.find_list(text, list_name)
        data["generator"] = name
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_workspace
async def edit_list(
    name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')],
    list_name: Annotated[str, Field(description='Name of a list defined in main.pjs')],
    add_item: Annotated[str | None, Field(description='Item text to append to the list (add mode)')] = None,
    old_text: Annotated[str | None, Field(description='Existing item text to replace (edit mode)')] = None,
    new_text: Annotated[str | None, Field(description='New item text (edit mode)')] = None,
    weight: Annotated[float | None, Field(description='Perchance weight for the item, e.g. 2 makes it twice as likely')] = None,
    index: Annotated[int | None, Field(description='Zero-based position to insert at; omit to append')] = None,
    apply_live: Annotated[bool, Field(description='Also apply the edit to the live editor session')] = False,
) -> str:
    """
    Semantic list edit on main.pjs.
    Modes:
      - add_item: append an item (optional weight)
      - old_text + new_text: replace matching item
      - index + new_text: replace by 0-based item index
    - old_text alone, or index alone: remove that item
    Writes local workspace; set apply_live=True to also push to open editor session.
     Semantic list operation (add/remove/replace items). Not patch_local, which is exact raw-text replacement."""
    try:
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        text = WORKSPACE.read_model(name)
        result = DSL.patch_list_item(
            text,
            list_name,
            old_text=old_text,
            new_text=new_text,
            add_item=add_item,
            weight=weight,
            index=index,
        )
        if not result.get("ok"):
            return json.dumps(result, ensure_ascii=False, indent=2)

        new_source = result["new_source"]
        WORKSPACE.write_model(name, new_source)
        result["workspace_updated"] = True
        result.pop("new_source", None)  # too large for response by default
        result["model_path"] = str(WORKSPACE.model_path(name))

        if apply_live and SESSION.running and SESSION.generator_name == name:
            live = await EDITOR.write_live_pane("model", new_source)
            result["live"] = live
        elif apply_live:
            result["live"] = {
                "ok": False,
                "hint": "No matching live session; workspace updated only",
            }

        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_workspace
async def patch_local(
    name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')],
    pane: Annotated[str, Field(description="Editor pane: 'model' (main.pjs DSL) or 'output' (index.html)")],
    old_string: Annotated[str, Field(description='Exact existing text to find; must match uniquely unless replace_all')],
    new_string: Annotated[str, Field(description='Replacement text')],
    replace_all: Annotated[bool, Field(description='Replace every occurrence instead of requiring a unique match')] = False,
    apply_live: Annotated[bool, Field(description='Also apply the edit to the live editor session')] = False,
) -> str:
    """Exact find-and-replace patch on one local workspace pane (model main.pjs or output index.html). old_string must match exactly once unless replace_all=true; run grep_source first for exact text. Disk only unless apply_live=true with a live session on this generator; nothing reaches Perchance until push_all. Prefer edit_list for list items, write_local for a whole pane, patch_live for the live editor."""
    try:
        if not WORKSPACE.exists(name):
            return _err("No local copy. Run pull first.", name=name)
        text = WORKSPACE.read_pane(name, pane)
        if not old_string:
            return _err("old_string is empty", pane=pane)
        if old_string not in text:
            return _err("old_string not found", pane=pane, hint="Use grep_source first")
        count = text.count(old_string)
        if count > 1 and not replace_all:
            return _err(f"old_string matches {count} times; pass replace_all=true or add context", pane=pane, count=count)
        updated = text.replace(old_string, new_string) if replace_all else text.replace(old_string, new_string, 1)
        WORKSPACE.write_pane(name, pane, updated)
        out: dict[str, Any] = {
            "ok": True,
            "replacements": count if replace_all else 1,
            "pane": pane,
            "workspace": str(WORKSPACE.gen_dir(name)),
        }
        if apply_live and SESSION.running and SESSION.generator_name == name:
            out["live"] = await EDITOR.write_live_pane(pane, updated)
        return json.dumps(out, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_workspace
async def write_local(
    name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')],
    pane: Annotated[str, Field(description="Editor pane: model or output; used when scope=pane")] = "model",
    content: Annotated[str | None, Field(description='Text content to write; use content_b64 for binary')] = None,
    content_b64: Annotated[str | None, Field(description='Base64-encoded content for binary-safe writes')] = None,
    scope: Annotated[str, Field(description="Write target: pane or file")] = "pane",
    path: Annotated[str | None, Field(description="Workspace-relative file path; required when scope=file")] = None,
) -> str:
    """Replace a local pane or write a workspace file. Local only; nothing is published."""
    try:
        if (content is None) == (content_b64 is None):
            return _err("Give exactly one of content / content_b64")

        if scope == "pane":
            if content_b64 is not None:
                raw = base64.b64decode(content_b64, validate=True)
                pane_l = pane.lower()
                if pane_l in ("model", "main", "main.pjs", "lists"):
                    fp = WORKSPACE.model_path(name)
                elif pane_l in ("output", "html", "index", "index.html"):
                    fp = WORKSPACE.output_path(name)
                else:
                    return _err(f"Unknown pane '{pane}'. Use 'model' or 'output'.")
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_bytes(raw)
                result = {
                    "ok": True, "name": name, "pane": pane,
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                    "binary": True,
                }
            else:
                result = WORKSPACE.write_pane(name, pane, content)
            return json.dumps(result, ensure_ascii=False, indent=2)

        if scope == "file":
            if not path:
                return _err("path is required when scope=file")
            raw = (
                content.encode()
                if content is not None
                else base64.b64decode(content_b64, validate=True)
            )
            fp = _safe_gen_path(name, path)
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(raw)
            return _ok(
                name=name, path=path, bytes=len(raw),
                sha256=hashlib.sha256(raw).hexdigest(),
            )

        return _err("Unknown scope; use 'pane' or 'file'")
    except Exception as e:
        return _err(str(e))
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def diff_local(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], pane: Annotated[str, Field(description="Editor pane: 'model' (main.pjs DSL) or 'output' (index.html)")], new_content: Annotated[str, Field(description='Proposed full pane content to diff against current')], context: Annotated[int, Field(description='Lines of context around each diff hunk')] = 2) -> str:
    """Show unified diff of current local pane vs proposed new_content (dry-run). Pane diff, dry-run. Not diff_src, which diffs src/ files against the server manifest."""
    try:
        if not WORKSPACE.exists(name):
            return _err("No local copy. Run pull first.")
        old = WORKSPACE.read_pane(name, pane)
        lines = WORKSPACE.diff_lines(old, new_content, context=context)
        return _ok(name=name, pane=pane, diff=lines[:500], diff_lines=len(lines))
    except Exception as e:
        return _err(str(e))


# ===========================================================================
# Session / live tools
# ===========================================================================


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_session
async def start(
    name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')],
    collab_key: Annotated[str | None, Field(description='Collaboration edit key for generators you do not own')] = None,
    headed: Annotated[bool | None, Field(description='Show the browser window instead of headless')] = None,
    engine: Annotated[str | None, Field(description="Browser engine: 'firefox' (default) or 'chromium'")] = None,
    force: Annotated[bool, Field(description='Force the operation even if state already exists')] = False,
    width: Annotated[int, Field(description='Width in pixels')] = 1500,
    height: Annotated[int, Field(description='Height in pixels')] = 900,
) -> str:
    """
    Start live Playwright session on the generator editor.
    Default: Cloudflare recovery ladder (primary -> headed -> alt engine).
    Pass engine+headed explicitly to force a single attempt.
    """
    if engine is not None and engine not in ("firefox", "chromium", "chrome", "webkit"):
        return _err(f"Unsupported engine '{engine}'")
    if collab_key is None:
        collab_key = _collab_store_get(name)
    _SESSION_EPOCH[0] += 1
    result = await SESSION.start(
        name,
        collab_key=collab_key,
        force=force,
        width=width,
        height=height,
        headed=headed,
        engine=engine,  # type: ignore[arg-type]
    )
    return json.dumps(SESSION._redact_obj(result), ensure_ascii=False, indent=2, default=str)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def status() -> str:
    """Report live session state: whether the browser is running, which generator is open, and Cloudflare probe result. Read-only, safe to call anytime. Call start if nothing is running."""
    return json.dumps(SESSION._redact_obj(await SESSION.status()), ensure_ascii=False, indent=2, default=str)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_session
async def stop() -> str:
    """Close the live browser session and free its resources. Safe to call when nothing is running. Unsaved live edits that were never written to the workspace or saved server-side are lost, so call save_live first if they matter. Use start to reopen."""
    _SESSION_EPOCH[0] += 1
    return json.dumps(await SESSION.stop(), ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_session
async def navigate(url: Annotated[str, Field(description='Full URL to open or fetch')]) -> str:
    """Navigate the live browser page to a full URL. Recovery tool: clear a Cloudflare challenge or return to the editor. Requires a running live session (start first); navigation loses unsaved live-editor state, so save_live first if edits pending. Not start (opens a generator session); not super_fetch (fetches without a browser)."""
    _SESSION_EPOCH[0] += 1  # page context change invalidates check evidence
    return json.dumps(await SESSION.navigate(url), ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def read_live(pane: Annotated[str, Field(description="Editor pane: 'model' (main.pjs DSL) or 'output' (index.html)")] = "model") -> str:
    """Read a pane (model by default, or output) from the live editor, falling back to the workspace copy if the editor cannot be read. Read-only; requires start for true live state. Use read_local when no session is running and you only need the saved workspace version. Live editor pane. Not read_local, which reads the workspace copy on disk."""
    data = await EDITOR.read_live_pane(pane)
    if data.get("ok") and isinstance(data.get("content"), str):
        content = data["content"]
        if len(content) > 60_000:
            data["content"] = content[:60_000] + "\n/* truncated */"
            data["truncated"] = True
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_live
async def write_live(pane: Annotated[str, Field(description="Editor pane: 'model' (main.pjs DSL) or 'output' (index.html)")], content: Annotated[str, Field(description='Full text content to write; use content_b64 instead for binary')]) -> str:
    """Replace the entire content of a live editor pane and mirror it to the workspace, verified by exact read-back. Destructive: everything currently in the pane is overwritten. Prefer patch_live for small edits; call save_live afterwards to persist server-side. Live editor pane, mirrored to workspace. Not write_local, which touches disk only and needs push_all to go live."""
    return json.dumps(await EDITOR.write_live_pane(pane, content), ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_live
async def copy_lines(start_line: Annotated[int, Field(description='First line to copy, 1-indexed inclusive')], end_line: Annotated[int | None, Field(description='Last line to copy, 1-indexed inclusive; omit for one line')] = None,
                     from_pane: Annotated[str, Field(description="Source pane: 'model' or 'output'")] = "model", to_pane: Annotated[str, Field(description="Destination pane: 'model' or 'output'")] = "output",
                     after_line: Annotated[int | None, Field(description='Insert after this 1-indexed line; omit to append at end')] = None) -> str:
    """
    Copy exact lines (1-indexed, inclusive) from one live pane to another.
    after_line: insert after that line in to_pane; 0 = top, omitted = append.
    Byte-exact: line endings and trailing spaces preserved.
    """
    for pane in (from_pane, to_pane):
        if pane not in ("model", "output"):
            return _err(f"pane must be model|output, got {pane!r}")
    src = await EDITOR.read_live_pane(from_pane)
    if not src.get("ok") or src.get("source")!="live" or not isinstance(src.get("content"), str):
        return _err(f"could not read {from_pane} pane: {src.get('error')}")
    lines = src["content"].splitlines(keepends=True)
    end = end_line if end_line is not None else start_line
    if not (1 <= start_line <= end <= len(lines)):
        return _err(f"line range {start_line}-{end} out of bounds, {from_pane} has {len(lines)} lines")
    chunk = "".join(lines[start_line - 1:end])
    if chunk and not chunk.endswith("\n"):
        chunk += "\n"
    dst = await EDITOR.read_live_pane(to_pane)
    if not dst.get("ok") or dst.get("source")!="live" or not isinstance(dst.get("content"), str):
        return _err(f"could not read {to_pane} pane: {dst.get('error')}")
    dst_lines = dst["content"].splitlines(keepends=True)
    at = len(dst_lines) if after_line is None else after_line
    if not (0 <= at <= len(dst_lines)):
        return _err(f"after_line {at} out of bounds, {to_pane} has {len(dst_lines)} lines")
    if at > 0 and dst_lines[at - 1] and not dst_lines[at - 1].endswith("\n"):
        dst_lines[at - 1] += "\n"
    new_content = "".join(dst_lines[:at]) + chunk + "".join(dst_lines[at:])
    written = await EDITOR.write_live_pane(to_pane, new_content)
    return json.dumps({"ok": bool(written.get("ok", True)),
                       "copied_lines": end - start_line + 1,
                       "from": f"{from_pane}:{start_line}-{end}",
                       "to": f"{to_pane} after line {at}",
                       "preview": chunk[:300]}, ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def init_src_draft() -> str:
    """Initialize live src/ working set (local draft if none). Src tools auto-init; call explicitly to check draft state. No server save."""
    return json.dumps(await EDITOR.init_src_draft(), ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def list_src_live() -> str:
    """List the src/ files in the live editor session, including unsaved additions and deletions, read from the editor's in-page srcState. Auto-initializes a local draft if none exists (no server save); requires start. Use list_src instead for the saved server-side manifest without a browser. Live session src/, including unsaved changes. Not list_src, which lists only saved server files."""
    return json.dumps(await EDITOR.list_src_live(), ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def read_src_live(path: Annotated[str, Field(description='File path, relative to the generator src/ or workspace folder')]) -> str:
    """Read one src/ file from the live session, returning content plus sha256 for verification. Auto-initializes a local draft if none exists (no server save); requires start. Use get_src instead for the saved version without a browser session."""
    data = await EDITOR.read_src_live(path)
    if isinstance(data.get("content"), str) and len(data["content"]) > 60_000:
        data["content"] = data["content"][:60_000] + "\n/* truncated */"
        data["truncated"] = True
    return json.dumps(data, ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_live
async def write_src_live(path: Annotated[str, Field(description='File path, relative to the generator src/ or workspace folder')], content: Annotated[str | None, Field(description='Full text content to write; use content_b64 instead for binary')] = None,
                         content_b64: Annotated[str | None, Field(description='Base64-encoded content for binary-safe writes')] = None, save: Annotated[bool, Field(description='Also save server-side after the change (owned/collab generators only)')] = False, force: Annotated[bool, Field(description='Save even if draft is dirty from a failed push, accepting it as-is')] = False) -> str:
    """Write src/ file in live session, verified by sha256 read-back. save=True does a real generator save (draft + app.saveGenerator) and verifies clean."""
    _g = SESSION.generator_name
    if save and _is_dirty(_g) and not force:
        return _err(f"Draft for '{_g}' is dirty ({_dirty_msg(_g)}); refusing to save a possibly partially-applied push. Reconcile with push_all/push_src force=true, or pass force=true here to accept the draft as-is.", draft_dirty=True)
    _r = await EDITOR.write_src_live(path, content, content_b64, save=save)
    if save and _r.get("ok") and force: _clear_dirty(_g)
    return json.dumps(SESSION._redact_obj(_r),
                      ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_live
async def delete_src_live(path: Annotated[str, Field(description='File path, relative to the generator src/ or workspace folder')], save: Annotated[bool, Field(description='Also save server-side after the change (owned/collab generators only)')] = False, force: Annotated[bool, Field(description='Save even if draft is dirty from a failed push, accepting it as-is')] = False) -> str:
    """Delete a src/ file in the live session and verify it is gone from the file list. Destructive and not undoable; set save to also persist server-side. Use list_src_live first to confirm the exact path."""
    _g = SESSION.generator_name
    if save and _is_dirty(_g) and not force:
        return _err(f"Draft for '{_g}' is dirty ({_dirty_msg(_g)}); refusing to save a possibly partially-applied push. Reconcile with push_all/push_src force=true, or pass force=true here to accept the draft as-is.", draft_dirty=True)
    _r = await EDITOR.delete_src_live(path, save=save)
    if save and _r.get("ok") and force: _clear_dirty(_g)
    return json.dumps(SESSION._redact_obj(_r), ensure_ascii=False, indent=2)



def _baseline_files(path):
    try:
        d=json.loads(path.read_text())
        f=d.get("files") if isinstance(d,dict) else None
        return f if isinstance(f,dict) else {}
    except Exception:
        return {}
def _json_payload(data):
    try:
        return json.dumps(json.loads(data)) if data.strip()[:1] in "[{" else json.dumps(data)
    except Exception:
        return json.dumps(data)
def _gen_dir(name: str) -> Path:
    _d=WORKSPACE.path_for(name)
    if _d.is_symlink(): raise ValueError(f"generator dir is a symlink, refusing: {_d}")
    return _d.resolve()

def _write_baseline(gen_dir: Path, preserve: dict | None = None, files_override: dict | None = None) -> int:
    """Record current workspace file hashes as the pull/push baseline."""
    files = dict(files_override) if files_override is not None else {}
    for rel in (() if files_override is not None else ("main.pjs", "index.html")):
        f = gen_dir / rel
        if f.is_file():
            files[rel] = hashlib.sha256(f.read_bytes()).hexdigest()
    src_dir = gen_dir / "src"
    if files_override is None and src_dir.is_dir() and not src_dir.is_symlink():
        for f in sorted(src_dir.rglob("*")):
            if f.is_file() and not f.is_symlink():
                files[f.relative_to(gen_dir).as_posix()] = \
                    hashlib.sha256(f.read_bytes()).hexdigest()
    for _k, _v in (preserve or {}).items():
        files.setdefault(_k, _v)
    _bp = gen_dir / ".perch-baseline.json"
    _tmp = _bp.with_suffix(".json.tmp")
    _tmp.write_text(json.dumps({"files": files}, indent=2))
    _tmp.replace(_bp)
    return len(files)

def _safe_upload_path(path: str) -> Path:
    fp = Path(path).expanduser()
    if not fp.is_absolute():
        fp = WORKSPACE.root / fp
    fp = fp.resolve()
    root = WORKSPACE.root.resolve()
    if root not in fp.parents:
        raise ValueError(f"upload path outside workspace: {path}")
    return fp

def _safe_gen_path(name: str, path: str) -> Path:
    gen = _gen_dir(name)
    fp = (gen / path).resolve()
    if gen not in fp.parents and fp != gen:
        raise ValueError(f"path escapes workspace: {path}")
    return fp

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_workspace
async def write_file_local(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], path: Annotated[str, Field(description='File path, relative to the generator src/ or workspace folder')], content: Annotated[str | None, Field(description='Full text content to write; use content_b64 instead for binary')] = None,
                           content_b64: Annotated[str | None, Field(description='Base64-encoded content for binary-safe writes')] = None) -> str:
    """Write any file under workspace/<name>/, creating folders as needed; content_b64 for binary files like images. Local only, nothing is uploaded; use push_src or upload_perchance to publish. Overwrites existing files. Arbitrary workspace file. Not write_local, which replaces a generator pane."""
    try:
        if (content is None) == (content_b64 is None):
            return _err("Give exactly one of content / content_b64")
        raw = content.encode() if content is not None else base64.b64decode(content_b64, validate=True)
        fp = _safe_gen_path(name, path)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(raw)
        return _ok(name=name, path=path, bytes=len(raw),
                   sha256=hashlib.sha256(raw).hexdigest())
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def read_file_local(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], path: Annotated[str, Field(description='File path, relative to the generator src/ or workspace folder')], as_b64: Annotated[bool, Field(description='Return content base64-encoded (for binary files)')] = False) -> str:
    """Read any file under workspace/<name>/. Binary files return content_b64. Arbitrary workspace file. Not read_local, which reads a generator pane as numbered lines."""
    try:
        fp = _safe_gen_path(name, path)
        if not fp.is_file():
            return _err(f"no such file: {path}")
        raw = fp.read_bytes()
        out = {"ok": True, "name": name, "path": path, "bytes": len(raw),
               "sha256": hashlib.sha256(raw).hexdigest()}
        if as_b64:
            out["content_b64"] = base64.b64encode(raw).decode()
        else:
            try:
                text = raw.decode("utf-8")
                out["content"] = text[:60_000]
                out["truncated"] = len(text) > 60_000
                out["binary"] = False
            except UnicodeDecodeError:
                out["content_b64"] = base64.b64encode(raw).decode()
                out["binary"] = True
        return json.dumps(out, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_workspace
async def move_src(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], old_path: Annotated[str, Field(description='Current file path to rename/move from')], new_path: Annotated[str, Field(description='Destination file path to rename/move to')],
                   overwrite: Annotated[bool, Field(description='Overwrite the destination if it already exists')] = False) -> str:
    """Rename/move a local src/ file (workspace/<name>/src/). Push with push_src after. Local workspace src/ rename, then push_src. Not move_src_live, which renames in the live session."""
    try:
        src = _safe_gen_path(name, f"src/{old_path}")
        dst = _safe_gen_path(name, f"src/{new_path}")
        if src == dst:
            return _err("old_path and new_path are the same")
        if not src.is_file():
            return _err(f"no such src file: {old_path}")
        if dst.exists() and not overwrite:
            return _err(f"destination exists: {new_path} (overwrite=True to replace)")
        dst.parent.mkdir(parents=True, exist_ok=True)
        sha = hashlib.sha256(src.read_bytes()).hexdigest()
        src.replace(dst)
        return _ok(name=name, **{"from": old_path, "to": new_path, "sha256": sha})
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_live
async def move_src_live(old_path: Annotated[str, Field(description='Current file path to rename/move from')], new_path: Annotated[str, Field(description='Destination file path to rename/move to')], save: Annotated[bool, Field(description='Also save server-side after the change (owned/collab generators only)')] = False,
                        overwrite: Annotated[bool, Field(description='Overwrite the destination if it already exists')] = False, force: Annotated[bool, Field(description='Save even if draft is dirty from a failed push, accepting it as-is')] = False) -> str:
    """Rename/move a src/ file in the live session: read, write new (sha-verified), delete old. Live session src/ rename. Not move_src, which renames only the local copy."""
    _g = SESSION.generator_name
    if save and _is_dirty(_g) and not force:
        return _err(f"Draft for '{_g}' is dirty ({_dirty_msg(_g)}); refusing to save a possibly partially-applied push. Reconcile with push_all/push_src force=true, or pass force=true here to accept the draft as-is.", draft_dirty=True)
    if old_path == new_path:
        return _err("old_path and new_path are the same")
    listing = await EDITOR.list_src_live()
    files = listing.get("files") or {}
    if old_path not in files:
        return _err(f"no such src file in live session: {old_path}")
    if new_path in files and not overwrite:
        return _err(f"destination exists: {new_path} (overwrite=True to replace)")
    data = await EDITOR.read_src_live(old_path)
    if not data.get("ok"):
        return json.dumps(data, ensure_ascii=False, indent=2)
    written = await EDITOR.write_src_live(
        new_path, data.get("content"), data.get("content_b64"), save=False)
    if not written.get("ok"):
        return json.dumps({"ok": False, "stage": "write", "detail": written},
                          ensure_ascii=False, indent=2)
    check = await EDITOR.read_src_live(new_path)
    if check.get("sha256") != data.get("sha256"):
        return _err("sha256 mismatch after write, old file kept",
                    expected=data.get("sha256"), actual=check.get("sha256"))
    deleted = await EDITOR.delete_src_live(old_path, save=save)
    if save and deleted.get("ok") and force: _clear_dirty(_g)
    return json.dumps(SESSION._redact_obj({"ok": bool(deleted.get("ok")), "from": old_path,
                       "to": new_path, "sha256": data.get("sha256"),
                       "size": data.get("size"), "deleted": deleted}),
                      ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def inspect_src_live(
    operation: Annotated[str, Field(description="Operation: 'list' or 'read'")],
    path: Annotated[str | None, Field(description="Required for operation=read")] = None,
) -> str:
    """Inspect live editor src/: list files or read one file. Requires a running session. Does not auto-pull."""
    if operation == "list":
        if path is not None:
            return _err("operation='list' does not accept path")
        return await list_src_live()
    if operation == "read":
        if not path:
            return _err("operation='read' requires path")
        return await read_src_live(path)
    return _err("Unknown operation; use 'list' or 'read'")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def edit_src_live(
    operation: Annotated[str, Field(description="Operation: 'write' or 'move'; deletion is a separate tool")],
    path: Annotated[str | None, Field(description="Required for operation=write")] = None,
    content: Annotated[str | None, Field(description="Text content for operation=write")] = None,
    content_b64: Annotated[str | None, Field(description="Base64 content for binary-safe operation=write")] = None,
    save: Annotated[bool, Field(description="Also save server-side after the change")] = False,
    force: Annotated[bool, Field(description="Override dirty-draft protection when saving")] = False,
    old_path: Annotated[str | None, Field(description="Source path for operation=move")] = None,
    new_path: Annotated[str | None, Field(description="Destination path for operation=move")] = None,
    overwrite: Annotated[bool, Field(description="Allow operation=move to replace the destination")] = False,
) -> str:
    """Write or move a live editor src/ file. Uses the original serialized operations, dirty-draft checks, and SHA-256 move verification. Deletion remains separate."""
    if operation == "write":
        if not path:
            return _err("operation='write' requires path")
        if old_path is not None or new_path is not None or overwrite:
            return _err("operation='write' does not accept old_path, new_path, or overwrite")
        return await write_src_live(path, content, content_b64, save, force)

    if operation == "move":
        if not old_path or not new_path:
            return _err("operation='move' requires old_path and new_path")
        if path is not None or content is not None or content_b64 is not None:
            return _err("operation='move' does not accept path or content")
        return await move_src_live(old_path, new_path, save, overwrite, force)

    return _err("Unknown operation; use 'write' or 'move'. Use delete_src_live for deletion.")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def push_src(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], dry_run: Annotated[bool, Field(description='Report what would change without writing anything')] = True, delete: Annotated[bool, Field(description='Also delete remote files that no longer exist locally')] = False, save: Annotated[bool, Field(description='Also save server-side after the change (owned/collab generators only)')] = True, force: Annotated[bool, Field(description='Reconcile a dirty draft left by a failed push')] = False, overwrite_remote: Annotated[bool, Field(description='Overwrite remote src that diverged from pull baseline')] = False) -> str:
    """Sync local src/ up to the generator. Serialized per generator; see push_all for panes+src in one plan."""
    if dry_run:
        return await _push_src_impl(name, dry_run, delete, save, check_baseline=not overwrite_remote)
    async with _maybe_session(name), _push_lock(name):
        if _is_dirty(name) and not force:
            return _err(f"Draft for '{name}' is dirty ({_dirty_msg(name)}); a failed push may have partially applied. Reconcile with force=true after diff_src/pull, or save_live force=true to accept the draft as-is. A src-only push does not clear a panes-dirty flag.", draft_dirty=True)
        return await _push_src_impl(name, dry_run, delete, save, check_baseline=not overwrite_remote)

async def _push_src_impl(name, dry_run=True, delete=False, save=True, payload=None, delete_allowlist=None, check_baseline=False, history_snap_dir=None) -> str:
    """Sync local .perchance-workspace/<name>/src/ up to the generator.

    Diffs local files against the saved srcManifest (browser-free):
    adds / changed (size, then sha256) / unchanged / deletes.
    dry_run=true (default) only reports the plan. Applying requires a
    live session already started on this generator; writes/deletes go
    to the draft, then one save_live, then the manifest is re-checked.
    Remote files missing locally are deleted only with delete=true.
     src/ only. Not push_all, which also syncs panes; not save_live, which saves the live editor state."""
    local: dict[str, dict[str, Any]] = {}
    if payload is not None:  # immutable staged bytes; workspace never read
        for rel in sorted(payload):
            if rel.startswith("src/"):
                data=payload[rel]
                local[rel[4:]]={"size":len(data),"sha256":hashlib.sha256(data).hexdigest(),"data":data}
    else:
        src_dir = _gen_dir(name) / "src"
        if not src_dir.is_dir():
            return _err(f"No local src dir: {src_dir}. Run pull first, or create it.")
        for f in sorted(src_dir.rglob("*")):
            if f.is_symlink():
                return _err(f"Symlink in src dir not supported: {f}")
            if f.is_file():
                data = f.read_bytes()
                local[f.relative_to(src_dir).as_posix()] = {
                    "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                    "data": data}
    remote_res = await API.list_src(name)
    if not remote_res.get("ok"):
        return _err("Could not read saved srcManifest", remote=remote_res)
    remote = remote_res.get("files") or {}
    adds, changed, unchanged, deletes = [], [], [], []
    for path in sorted(set(local) | set(remote)):
        if path not in remote:
            adds.append(path)
        elif path not in local:
            deletes.append(path)
        elif local[path]["size"] != int((remote[path] or {}).get("size") or -1):
            changed.append(path)
        else:
            got = await API.fetch_src_file(name, path)
            if got.get("ok") and got.get("sha256") == local[path]["sha256"]:
                unchanged.append(path)
            else:
                changed.append(path)
    plan = {"adds": adds, "changed": changed, "unchanged": unchanged,
            "deletes": deletes,
            "local_files": {k: {"size": v["size"], "sha256": v["sha256"]}
                            for k, v in local.items()}}
    if dry_run:
            return _ok(name=name, dry_run=True, plan=plan,
                   note="Re-run with dry_run=false to apply"
                        + ("; deletes also need delete=true." if deletes else "."))
    if check_baseline and (adds or changed or (delete and deletes)):
        _bp=_gen_dir(name)/".perch-baseline.json"; _base={}
        if _bp.is_file():
            try: _base=json.loads(_bp.read_text()).get("files",{})
            except Exception: _base={}
        _div=[]
        if not _base: _div.append({"file":".perch-baseline.json","note":"no pull baseline; pull first or overwrite_remote=true"})
        for _path in changed+(deletes if delete else []):
            _got=await API.fetch_src_file(name,_path)
            if not _got.get("ok") or _got.get("sha256")!=_base.get(f"src/{_path}"):
                _div.append({"file":f"src/{_path}","note":"remote src changed since pull or could not verify"})
        for _path in adds:
            if f"src/{_path}" in _base: _div.append({"file":f"src/{_path}","note":"deleted remotely since pull, push would re-add"})
        if _div: return _err("Remote src diverged from pull baseline; pull to inspect or overwrite_remote=true", plan=plan, remote_diverged=_div)
    apply_deletes = deletes if delete else []
    if delete_allowlist is not None and sorted(apply_deletes)!=sorted(delete_allowlist):
        return _err("delete plan differs from prepared allowlist; refusing",
                    planned=sorted(apply_deletes), allowlist=sorted(delete_allowlist))
    skipped_deletes = [] if delete else deletes
    if not adds and not changed and not apply_deletes:
            return _ok(name=name, dry_run=False, applied=False, plan=plan,
                   skipped_deletes=skipped_deletes, note="Nothing to push.")
    if not SESSION.running or SESSION.generator_name != name:
        return _err(f"Live session is not on '{name}' "
                    f"(running={SESSION.running}, generator={SESSION.generator_name}). "
                    f"Call start first.", plan=plan)
    _snap=None
    if adds or changed or apply_deletes:
        import time as _t
        _snap=(Path(history_snap_dir)/"src") if history_snap_dir else _gen_dir(name)/".history"/f"src-pre-push-{int(_t.time())}"
        for _path in changed+apply_deletes:
            if _path.startswith("/") or ".." in _path.split("/"): return _err(f"unsafe remote src path, refusing snapshot: {_path}", plan=plan)
            _got=await API.fetch_src_file(name,_path)
            if not _got.get("ok"): return _err(f"could not snapshot remote src/{_path}; refusing to overwrite", plan=plan)
            _dest=_snap/"files"/_path; _dest.parent.mkdir(parents=True,exist_ok=True)
            _dest.write_bytes(base64.b64decode(_got["content_b64"]) if _got.get("binary") else (_got.get("content") or "").encode())
        _snap.mkdir(parents=True,exist_ok=True)
        (_snap/"manifest.json").write_text(json.dumps({"adds":adds,"changed":changed,"deletes":apply_deletes}),encoding="utf-8")
    results: dict[str, Any] = {}
    for path in adds + changed:
        results[path] = await EDITOR.write_src_live(
            path, content_b64=base64.b64encode(local[path]["data"]).decode(),
            save=False)
    for path in apply_deletes:
        results[path] = await EDITOR.delete_src_live(path, save=False)
    failed = {k: v for k, v in results.items() if not v.get("ok")}
    if failed:
        _mark_dirty(name, "src", "partial src write/delete batch")
        return _err("Some src writes/deletes failed; NOT saved. Draft is dirty: save_live blocked until a reconciling push (force=true) succeeds.", partially_applied=True, draft_dirty=True,
                    plan=plan, failed=failed, results=results)
    if not save:
            return _ok(name=name, dry_run=False, applied=True, saved=False,
                   plan=plan, skipped_deletes=skipped_deletes,
                   results=results, verified=None,
                   note="Src written to draft only; caller must save_live.")
    save_res = await EDITOR.save_live()
    if not save_res.get("ok"):
        _mark_dirty(name, "src", "save failed after src writes")
        return _err("save_live failed after src writes. Draft is dirty: save_live blocked until a reconciling push (force=true) succeeds.", partially_applied=True, draft_dirty=True, plan=plan,
                    results=results, save=SESSION._redact_obj(save_res))
    after = await API.list_src(name)
    after_files = after.get("files") or {}
    expected = set(local) | set(skipped_deletes)
    verified = after.get("ok") and set(after_files) == expected and all(
        int((after_files[k] or {}).get("size") or -1) == local[k]["size"]
        for k in local)
    if verified:
        for _k in local:
            _got=await API.fetch_src_file(name,_k)
            if not _got.get("ok") or _got.get("sha256")!=local[_k]["sha256"]: verified=False; break
    _payload = dict(name=name, dry_run=False, applied=True, plan=plan,
                    skipped_deletes=skipped_deletes, results=results,
                    save=SESSION._redact_obj(save_res), manifest_after=after,
                    verified=bool(verified))
    if not verified:
        _mark_dirty(name, "src", "src push verification failed")
        return _err("Src push applied and saved but verification failed; "
                    "re-pull or diff_src before pushing again.", **_payload)
    _clear_dirty(name, {"src"})
    if payload is None:
        _bp=_gen_dir(name)/".perch-baseline.json"; _merged={}
        if _bp.is_file():
            try: _merged=json.loads(_bp.read_text()).get("files",{})
            except Exception: _merged={}
        for _k,_v in local.items(): _merged[f"src/{_k}"]=_v["sha256"]
        for _k in apply_deletes: _merged.pop(f"src/{_k}",None)
        _payload["baseline_files"]=_write_baseline(_gen_dir(name),files_override=_merged)
    _payload["src_snapshot"]=str(_snap) if _snap else None
    return _ok(**_payload)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def diff_src(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """Diff local workspace src/ against saved srcManifest. No writes.

    Same plan push_src would apply: adds / changed / unchanged / deletes.
    Missing local src/ counts as empty (everything remote = deletes).
     src/ files vs server. Not diff_local, which diffs a pane against proposed content."""
    src_dir = _gen_dir(name) / "src"
    if src_dir.is_dir():
        plan = json.loads(await push_src(name, dry_run=True))
        return _ok(name=name, diff=plan.get("plan"), note=plan.get("note")) \
            if plan.get("ok") else json.dumps(plan, ensure_ascii=False, indent=2)
    remote = await API.list_src(name)
    if not remote.get("ok"):
        return _err("Could not read saved srcManifest", remote=remote)
    return _ok(name=name, diff={
        "adds": [], "changed": [], "unchanged": [],
        "deletes": sorted((remote.get("files") or {}).keys()),
        "local_files": {}}, note="No local src/ dir; treated as empty.")

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def diff(
    name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')],
    target: Annotated[str, Field(description="Comparison target: 'pane' or 'src'")] = "pane",
    pane: Annotated[str | None, Field(description="Required for target=pane: 'model' or 'output'")] = None,
    new_content: Annotated[str | None, Field(description="Required for target=pane: proposed full pane content")] = None,
    context: Annotated[int, Field(description="Lines of context around each pane diff hunk")] = 2,
) -> str:
    """Read-only workspace diff. target=pane compares a local pane with proposed content; target=src compares local src/ files with the saved remote manifest. No writes."""
    if target == "pane":
        if pane is None or new_content is None:
            return _err("target='pane' requires both pane and new_content")
        return await diff_local(name, pane, new_content, context)
    if target == "src":
        if pane is not None or new_content is not None or context != 2:
            return _err("target='src' accepts only name and target; pane, new_content, and non-default context are not valid")
        return await diff_src(name)
    return _err("Unknown diff target; use 'pane' or 'src'")


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def push_all(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], dry_run: Annotated[bool, Field(description='Report what would change without writing anything')] = True, delete: Annotated[bool, Field(description='Also delete remote files that no longer exist locally')] = False, force: Annotated[bool, Field(description='Push even if the remote diverged from the pull baseline (browser edits since pull would be overwritten)')] = False, panes_only: Annotated[bool, Field(description='Push panes only, leave remote src/ untouched (used by undo)')] = False) -> str:
    """Sync panes + src/ from workspace to generator in one reviewed plan, serialized per generator so concurrent pushes cannot interleave. dry_run=true (default) only reports; applying needs a live session on this generator, refuses on baseline divergence unless force=true, deletes remote src only with delete=true, and ok=false if post-save verification fails."""
    if dry_run:
        return await _push_all_impl(name, dry_run, delete, force, panes_only)
    async with _maybe_session(name), _push_lock(name):
        if _is_dirty(name) and not force:
            return _err(f"Draft for '{name}' is dirty ({_dirty_msg(name)}); a failed push may have partially applied. Reconcile with force=true after diff/pull, or save_live force=true to accept the draft as-is. A panes_only push does not clear a src-dirty flag.", draft_dirty=True)
        return await _push_all_impl(name, dry_run, delete, force, panes_only)

async def _push_all_impl(name, dry_run=True, delete=False, force=False, panes_only=False, payload=None, delete_allowlist=None, save_even_if_no_work=False) -> str:
    """Sync panes + src/ from workspace to generator in one reviewed plan.

    Panes: local main.pjs/index.html vs remote (sha256 + unified diff).
    Src: same diff as push_src. dry_run=true (default) only reports.
    Applying needs a live session already on this generator: changed
    panes are written live, src applied via push_src, one server save
    total, then remote panes + manifest re-verified. Remote src files
    missing locally are deleted only with delete=true. Refuses when the
    remote diverged from the pull baseline (browser edits since pull)
    unless force=true; baseline updates after a verified push.
     Panes plus src/ from workspace. Not push_src (src/ only), not save_live (saves live editor, not workspace)."""
    gen_dir = _gen_dir(name)
    local_panes = {}
    for pane, fname in (("model", "main.pjs"), ("output", "index.html")):
        if payload is not None:
            if fname not in payload: return _err(f"Staged payload missing {fname}")
            local_panes[pane] = payload[fname].decode("utf-8")
            continue
        f = gen_dir / fname
        if not f.is_file():
            return _err(f"No local {fname} for '{name}'. Run pull first.")
        local_panes[pane] = f.read_text(encoding="utf-8")
    remote = await API.fetch_generator(name)
    if not remote.get("ok"):
        return _err("Could not fetch remote panes", remote={
            k: remote.get(k) for k in ("lists_error", "html_error")})
    remote_panes = {"model": remote.get("modelText") or "",
                    "output": remote.get("outputTemplate") or ""}
    pane_plan = {}
    for pane in ("model", "output"):
        loc, rem = local_panes[pane], remote_panes[pane]
        diff = WORKSPACE.diff_lines(rem, loc) if loc != rem else []
        pane_plan[pane] = {
            "changed": loc != rem,
            "local_sha256": hashlib.sha256(loc.encode()).hexdigest(),
            "remote_sha256": hashlib.sha256(rem.encode()).hexdigest(),
            "local_lines": loc.count("\n") + (1 if loc else 0),
            "remote_lines": rem.count("\n") + (1 if rem else 0),
            "diff": diff[:200], "diff_truncated": len(diff) > 200}
    if payload is not None:
        _sd = json.loads(await _push_src_impl(name, dry_run=True, payload=payload))
        src_diff = {"ok": True, "diff": _sd.get("plan")} if _sd.get("ok") else _sd
    else:
        src_diff = json.loads(await diff_src(name))
    if not src_diff.get("ok"):
        return json.dumps(src_diff, ensure_ascii=False, indent=2)
    plan = {"panes": pane_plan, "src": src_diff.get("diff")}
    changed_panes = [p for p in ("model", "output") if pane_plan[p]["changed"]]
    src_plan = plan["src"] or {}
    src_work = (not panes_only) and bool(src_plan.get("adds") or src_plan.get("changed")
                    or (delete and src_plan.get("deletes")))
    baseline = {}
    bp = gen_dir / ".perch-baseline.json"
    if bp.is_file():
        try: baseline = _baseline_files(bp)
        except Exception: baseline = {}
    diverged = []
    for pane, fname in (("model", "main.pjs"), ("output", "index.html")):
        base = baseline.get(fname)
        if base and pane_plan[pane]["remote_sha256"] != base \
                and pane_plan[pane]["changed"]:
            diverged.append({"file": fname, "kind": "pane",
                             "baseline_sha256": base[:16],
                             "remote_sha256": pane_plan[pane]["remote_sha256"][:16]})
    if not panes_only:
        risky = list(src_plan.get("changed") or [])
        if delete:
            risky += src_plan.get("deletes") or []
        for path in risky:
            got = await API.fetch_src_file(name, path)
            if not got.get("ok") or got.get("sha256") != baseline.get(f"src/{path}"):
                diverged.append({"file": f"src/{path}", "kind": "src",
                                 "note": "remote src changed since pull or could not verify"})
        for path in src_plan.get("adds") or []:
            if f"src/{path}" in baseline:
                diverged.append({"file": f"src/{path}", "kind": "src",
                                 "note": "deleted remotely since pull, push would re-add"})
    if not baseline and (changed_panes or src_work):
        diverged.append({"file": ".perch-baseline.json", "kind": "baseline",
                         "note": "no pull baseline; pull first or force=true"})
    plan["remote_diverged"] = diverged
    if dry_run:
            return _ok(name=name, dry_run=True, plan=plan,
                   note=("Remote diverged from pull baseline; applying needs force=true and overwrites browser edits. " if diverged else "") + "Re-run with dry_run=false to apply"
                        + ("; src deletes also need delete=true."
                           if src_plan.get("deletes") and not delete else "."))
    if not changed_panes and not src_work and save_even_if_no_work and SESSION.running and SESSION.generator_name == name:
        save_res = await EDITOR.save_live()
        if not save_res.get("ok"):
            _mark_dirty(name, "src", "save failed persisting staged src restore")
            return _err("save_live failed persisting staged src changes; draft dirty.", plan=plan, save=SESSION._redact_obj(save_res))
        return _ok(name=name, dry_run=False, applied=False, verified=True, saved=True, plan=plan,
                   note="No pane/src work to push; saved to persist staged draft changes.")
    if not changed_panes and not src_work:
        if not panes_only and not (src_plan.get("deletes") and not delete):
            _write_baseline(gen_dir, files_override={k:hashlib.sha256(v).hexdigest() for k,v in payload.items()} if payload is not None else None)
            _note = "Nothing to push. Baseline synced to current state."
        else:
            _note = ("Nothing to push. Baseline left as-is: "
                     + ("panes_only push." if panes_only else
                        "remote src files missing locally and delete=false, "
                        "so local state may be an incomplete pull."))
        return _ok(name=name, dry_run=False, applied=False, plan=plan, note=_note)
    if diverged and not force:
        return _err("Remote diverged from pull baseline; push would "
                    "overwrite browser edits since pull. pull to inspect, "
                    "or re-run with force=true to overwrite.",
                    plan=plan, remote_diverged=diverged)
    if not SESSION.running or SESSION.generator_name != name:
        return _err(f"Live session is not on '{name}' "
                    f"(running={SESSION.running}, generator={SESSION.generator_name}). "
                    f"Call start first.", plan=plan)
    if delete_allowlist is not None:
        _planned = sorted("src/"+d for d in (src_plan.get("deletes") or [])) if delete else []
        if _planned != sorted(delete_allowlist):
            return _err("delete plan differs from prepared allowlist; refusing",
                        planned=_planned, allowlist=sorted(delete_allowlist), plan=plan)
    snap = WORKSPACE.snapshot_history(name, remote_panes["model"], remote_panes["output"], "pre-push_all")
        # Src first (draft init can revert unsaved pane edits), panes next,
    # then exactly one save for both.
    (gen_dir / "src").mkdir(parents=True, exist_ok=True)
    src_res = json.loads(await _push_src_impl(name, dry_run=False, delete=delete,
                                        save=False, payload=payload, delete_allowlist=[d[4:] if d.startswith('src/') else d for d in delete_allowlist] if delete_allowlist is not None else None, history_snap_dir=str(gen_dir / ".history" / snap["id"]))) if src_work else {
        "ok": True, "applied": False}
    if not src_res.get("ok"):
        _mark_dirty(name, "src", "push_src failed inside push_all")
        return _err("push_src failed; panes not written, NOT saved. Src draft may be partially applied; save_live blocked until a reconciling push (force=true) succeeds.", partially_applied=True, draft_dirty=True,
                    plan=plan, src=src_res)
    pane_results = {}
    for pane in changed_panes:
        pane_results[pane] = await EDITOR.write_live_pane(pane, local_panes[pane])
        if not pane_results[pane].get("ok"):
            _mark_dirty(name, "panes", f"pane write failed: {pane}"); _mark_dirty(name, "src", "src stage applied before pane failure") if src_work else None
            return _err(f"write_live failed for pane '{pane}'; NOT saved. Draft may be partially applied; save_live blocked until a reconciling push (force=true) succeeds.", partially_applied=True, draft_dirty=True,
                        plan=plan, pane_results=pane_results, src=src_res)
    save_res = await EDITOR.save_live()
    if not save_res.get("ok"):
        _mark_dirty(name, "panes", "save failed after src/pane writes"); _mark_dirty(name, "src", "save failed after src/pane writes") if src_work else None
        return _err("save_live failed after src/pane writes. Draft is dirty; save_live blocked until a reconciling push (force=true) succeeds.", partially_applied=True, draft_dirty=True, plan=plan,
                    pane_results=pane_results, src=src_res, save=SESSION._redact_obj(save_res))
    verified_panes = False
    for _attempt in range(8):  # pane endpoints can lag a save by seconds
        after = await API.fetch_generator(name)
        verified_panes = bool(after.get("ok")) and all(
            hashlib.sha256((after.get(k) or "").encode()).hexdigest()
            == pane_plan[p]["local_sha256"]
            for p, k in (("model", "modelText"), ("output", "outputTemplate")))
        if verified_panes:
            break
        await asyncio.sleep(2)
    after_src = {"ok": True, "files": {}} if panes_only else await API.list_src(name)
    after_files = after_src.get("files") or {}
    local_src = src_plan.get("local_files") or {}
    expected_src = set(local_src) | (set() if delete
                                     else set(src_plan.get("deletes") or []))
    verified_src = True if panes_only else (bool(after_src.get("ok")) and set(after_files) == expected_src and all(
        int((after_files[k] or {}).get("size") or -1) == local_src[k]["size"]
        for k in local_src))
    if verified_src and not panes_only and local_src:
        for _k in local_src:  # M1: remote bytes must hash-match local bytes
            _remote = await API.fetch_src_file(name, _k)
            _local_sha = hashlib.sha256(payload[f"src/{_k}"]).hexdigest() if payload is not None else hashlib.sha256((gen_dir / "src" / _k).read_bytes()).hexdigest()
            if not _remote.get("ok") or _remote.get("sha256") != _local_sha:
                verified_src = False
                break
    if verified_panes and panes_only:
        _bp = gen_dir / ".perch-baseline.json"
        _base = {}
        if _bp.is_file():
            try: _base = json.loads(_bp.read_text()).get("files", {})
            except Exception: _base = {}
        _base["main.pjs"] = pane_plan["model"]["local_sha256"]
        _base["index.html"] = pane_plan["output"]["local_sha256"]
        _btmp = _bp.with_suffix(".json.tmp")
        _btmp.write_text(json.dumps({"files": _base}, indent=2))
        _btmp.replace(_bp)
        baseline_files = len(_base)
    elif verified_panes and verified_src:
        _preserve = {}
        if not delete and src_plan.get("deletes"):
            _bp0 = gen_dir / ".perch-baseline.json"
            if _bp0.is_file():
                try:
                    _old = json.loads(_bp0.read_text()).get("files", {})
                except Exception:
                    _old = {}
                _preserve = {f"src/{d}": _old[f"src/{d}"]
                             for d in src_plan["deletes"]
                             if f"src/{d}" in _old}
        baseline_files = _write_baseline(gen_dir, preserve=_preserve, files_override={k:hashlib.sha256(v).hexdigest() for k,v in payload.items()} if payload is not None else None)
    else:
        baseline_files = None
    _verified = bool(verified_panes and verified_src)
    _payload = dict(name=name, dry_run=False, applied=True, plan=plan,
                    baseline_files=baseline_files,
                    pane_results=pane_results, src=src_res, save=SESSION._redact_obj(save_res),
                    verified_panes=verified_panes, verified_src=verified_src,
                    verified=_verified, history_snapshot=snap["id"],
                    note="undo restores the pre-push state")
    if not _verified:
        if changed_panes and not verified_panes: _mark_dirty(name, "panes", "push_all pane verification failed")
        if src_work and not verified_src: _mark_dirty(name, "src", "push_all src verification failed")
        return _err("Push applied and saved but verification failed; "
                    "baseline not advanced. Re-pull or diff before pushing again.",
                    **_payload)
    _clear_dirty(name, {"panes"} if panes_only else None)
    return _ok(**_payload)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def history(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """List local snapshots for a generator, newest first.

    A snapshot of the remote panes is taken automatically before every
    applied push_all and before every undo, kept under
    .perchance-workspace/<name>/.history/ (newest 20). Use undo to
    restore one. Read-only: lists disk state, touches nothing remote.
     Lists snapshots only, changes nothing. Not undo, which restores one."""
    snaps = WORKSPACE.list_history(name)
    return _ok(name=name, snapshots=snaps, count=len(snaps),
               note="undo(name) restores the newest; undo(name, steps=2) the one before that" if snaps else "No snapshots yet; one is taken before the next applied push_all")

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def undo(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], steps: Annotated[int, Field(description='How many snapshots back to restore; 1 is the most recent pre-push state')] = 1, dry_run: Annotated[bool, Field(description='Report the restore diff and remote divergence without writing anything; set false to apply')] = True) -> str:
    """Restore panes from a pre-push snapshot. Applied undo is serialized with pushes to the same generator, including the workspace restore."""
    if dry_run:
        return await _undo_impl(name, steps, dry_run)
    async with _push_lock(name):
        return await _undo_impl(name, steps, dry_run)


def _load_src_manifest(snap_dir):
    try:
        m=json.loads((snap_dir/"src"/"manifest.json").read_text(encoding="utf-8"))
    except Exception:
        return None
    out={k:list(m.get(k) or []) for k in ("adds","changed","deletes")}
    for paths in out.values():
        for path in paths:
            if not isinstance(path,str) or path.startswith("/") or ".." in path.split("/"):
                raise ValueError(f"unsafe src path in snapshot manifest: {path!r}")
    return out

def _restore_src_workspace(gen_dir, snap_dir, manifest):
    restored=[]; removed=[]
    for path in manifest["changed"]+manifest["deletes"]:
        src=snap_dir/"src"/"files"/path
        if not src.is_file(): raise FileNotFoundError(f"snapshot src file missing: {path}")
        dest=gen_dir/"src"/path; dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(src.read_bytes()); restored.append(path)
    for path in manifest["adds"]:
        dest=gen_dir/"src"/path
        if dest.is_file(): dest.unlink()
        removed.append(path)
    return {"restored":restored,"removed":removed}

def _capture_src_inverse(gen_dir, pre_dir, manifest):
    inv={"adds":list(manifest["deletes"]),"changed":[],"deletes":[]}
    for path in manifest["adds"]+manifest["changed"]:
        cur=gen_dir/"src"/path
        if cur.is_file():
            dest=pre_dir/"src"/"files"/path; dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(cur.read_bytes()); inv["changed"].append(path)
    if inv["adds"] or inv["changed"]:
        (pre_dir/"src").mkdir(parents=True,exist_ok=True)
        (pre_dir/"src"/"manifest.json").write_text(json.dumps(inv),encoding="utf-8")
    return inv

async def _undo_impl(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], steps: Annotated[int, Field(description='How many snapshots back to restore; 1 is the most recent pre-push state')] = 1, dry_run: Annotated[bool, Field(description='Report the restore diff and remote divergence without writing anything; set false to apply')] = True) -> str:
    """Ctrl+Z for agent edits: restore panes from a pre-push snapshot. dry_run=true (default) only reports the diff and whether the remote diverged (browser edit since last push); nothing is written.

    Snapshots current local panes first (so undo is itself undoable),
    restores the chosen snapshot into the workspace, and if a live
    session is on this generator, pushes and saves it with the usual
    hash verification. Without a live session only the workspace is
    restored; start + push_all applies it. Src files recorded in the snapshot manifest are restored too.
     Restores a snapshot. Not history, which only lists them."""
    snaps = WORKSPACE.list_history(name)
    if not snaps:
        return _err(f"No snapshots for '{name}'. One is taken before each applied push_all.")
    if steps < 1 or steps > len(snaps):
        return _err(f"steps={steps} out of range; {len(snaps)} snapshot(s) available.", snapshots=[x["id"] for x in snaps])
    target = snaps[steps - 1]
    gen_dir = _gen_dir(name)
    cur_m = (gen_dir / "main.pjs").read_text(encoding="utf-8") if (gen_dir / "main.pjs").is_file() else ""
    cur_o = (gen_dir / "index.html").read_text(encoding="utf-8") if (gen_dir / "index.html").is_file() else ""
    snap_dir = gen_dir / ".history" / target["id"]
    tgt_m = (snap_dir / "main.pjs").read_text(encoding="utf-8")
    tgt_o = (snap_dir / "index.html").read_text(encoding="utf-8")
    src_manifest = _load_src_manifest(snap_dir)
    remote = await API.fetch_generator(name)
    rem_m = (remote.get("modelText") or "") if remote.get("ok") else None
    rem_o = (remote.get("outputTemplate") or "") if remote.get("ok") else None
    diverged = rem_m is not None and (rem_m, rem_o) != (cur_m, cur_o) and (rem_m, rem_o) != (tgt_m, tgt_o)
    if dry_run:
        return _ok(name=name, dry_run=True, would_restore=target["id"],
               model_changed=cur_m != tgt_m, output_changed=cur_o != tgt_o, src_restore=src_manifest,
               model_diff=WORKSPACE.diff_lines(cur_m, tgt_m)[:200],
               output_diff=WORKSPACE.diff_lines(cur_o, tgt_o)[:200],
               remote_diverged=diverged,
               remote_diff=(WORKSPACE.diff_lines(rem_m, tgt_m)[:200] if diverged else []),
               note="Nothing written. Call undo(dry_run=false) to apply." + (" Remote differs from both local and snapshot: someone may have edited in the browser, applying would overwrite that." if diverged else ""))
    if diverged and SESSION.running and SESSION.generator_name == name:
        return _err("Remote changed since last push (browser edit?); undo would overwrite it. Nothing restored.", remote_diverged=True, model_diff=WORKSPACE.diff_lines(rem_m, tgt_m)[:200], output_diff=WORKSPACE.diff_lines(rem_o, tgt_o)[:200])
    pre = WORKSPACE.snapshot_history(name, cur_m, cur_o, "pre-undo")
    if src_manifest:
        _capture_src_inverse(gen_dir, gen_dir / ".history" / pre["id"], src_manifest)
    restored = WORKSPACE.restore_history(name, target["id"])
    src_restored = _restore_src_workspace(gen_dir, snap_dir, src_manifest) if src_manifest else None
    if SESSION.running and SESSION.generator_name == name:
        if src_manifest:
            src_results={}
            for path in src_manifest["changed"]+src_manifest["deletes"]:
                data=(snap_dir/"src"/"files"/path).read_bytes()
                src_results[path]=await EDITOR.write_src_live(path, content_b64=base64.b64encode(data).decode(), save=False)
            for path in src_manifest["adds"]:
                src_results[path]=await EDITOR.delete_src_live(path, save=False)
            failed={k:v for k,v in src_results.items() if not v.get("ok")}
            if failed:
                _mark_dirty(name, "src", "undo src restore partially failed")
                return _err("Workspace restored but live src restore failed; NOT saved. Draft dirty, reconcile with push_all force=true.", restored=restored, src_restored=src_restored, pre_undo_snapshot=pre["id"], failed=failed)
        pushed = json.loads(await _push_all_impl(name, dry_run=False, force=True, panes_only=True, save_even_if_no_work=bool(src_manifest)))
        if src_manifest and pushed.get("ok") and pushed.get("verified"):
            after=await API.list_src(name); after_files=after.get("files") or {}
            bad=[p for p in src_manifest["adds"] if p in after_files]
            for path in src_manifest["changed"]+src_manifest["deletes"]:
                want=hashlib.sha256((snap_dir/"src"/"files"/path).read_bytes()).hexdigest()
                got=await API.fetch_src_file(name,path)
                if not got.get("ok") or got.get("sha256")!=want: bad.append(path)
            if bad:
                _mark_dirty(name, "src", "undo src verification failed")
                return _err("Undo applied and saved but src verification failed; re-pull or diff_src.", restored=restored, src_restored=src_restored, pre_undo_snapshot=pre["id"], pushed=pushed, src_unverified=bad)
        if not pushed.get("ok") or not pushed.get("verified"):
            return _err("Workspace restored but pane push failed; remote unchanged or partly written, check pushed.", restored=restored, src_restored=src_restored, pre_undo_snapshot=pre["id"], pushed=pushed)
        return _ok(name=name, restored=restored, src_restored=src_restored, pre_undo_snapshot=pre["id"], pushed=pushed)
    return _ok(name=name, restored=restored, src_restored=src_restored, pre_undo_snapshot=pre["id"], pushed=False,
               note="Workspace restored only. start on this generator, then push_all(dry_run=false, delete=true) to apply (delete removes src files the undo took back).")

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def save_live(force: Annotated[bool, Field(description='Save even if draft is dirty from a failed push, accepting it as-is')] = False) -> str:
    """Save generator server-side (owned/collab only, profile must be logged in).
    Chooses a draft if needed, calls app.saveGenerator(), verifies saved+not dirty. Saves live editor server-side. Not push_all, which uploads workspace files; unsaved workspace edits are not included."""
    _g = SESSION.generator_name
    if not isinstance(_g, str) or not _g:
        return json.dumps(SESSION._redact_obj(await EDITOR.save_live()), ensure_ascii=False, indent=2)
    async with _SESSION_LOCK, _push_lock(_g):
        if SESSION.generator_name != _g:
            return _err(f"Live session switched from '{_g}' to '{SESSION.generator_name}' while waiting; retry save_live.")
        if _is_dirty(_g) and not force:
            return _err(f"Draft for '{_g}' is dirty ({_dirty_msg(_g)}); refusing to save a possibly partially-applied push. Reconcile with push_all/push_src force=true, or save_live force=true to accept the draft as-is.", draft_dirty=True)
        _r = await EDITOR.save_live()
        if _r.get("ok"): _clear_dirty(_g)
        return json.dumps(SESSION._redact_obj(_r), ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_live
async def patch_live(
    pane: Annotated[str, Field(description="Editor pane: 'model' (main.pjs DSL) or 'output' (index.html)")],
    old_string: Annotated[str, Field(description='Exact existing text to find; must match uniquely unless replace_all')],
    new_string: Annotated[str, Field(description='Replacement text')],
    replace_all: Annotated[bool, Field(description='Replace every occurrence instead of requiring a unique match')] = False,
) -> str:
    """Patch exact text in a live editor pane, workspace-backed so the edit persists and is verified by read-back. old_string must match uniquely unless replace_all is true; fails without changing anything if not found. If the pane was hand-edited in the browser since perch last read it, the patch rebases onto that live text (rebased_onto_user_edit) instead of overwriting it; if the hand edit removed old_string, it conflicts and writes nothing. Prefer patch_local for offline edits, write_live to replace a whole pane. Exact text patch in live editor. Not patch_local, which edits disk only."""
    return json.dumps(
        await EDITOR.apply_patch(pane, old_string, new_string, replace_all=replace_all),
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def refresh(mode: Annotated[str, Field(description="Refresh mode: 'hot' in-page update (default) or 'rebuild' reload preview iframe")] = "hot") -> str:
    """Refresh the generator preview after edits. mode=hot (default) runs in-page update hooks without reloading, preserving preview state; mode=rebuild reloads the preview iframe from scratch. Use hot first, rebuild when hot does not reflect the change."""
    return json.dumps(await EDITOR.refresh_preview(mode=mode), ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def console_errors() -> str:
    """Console + page errors since session start, plus editor syntax errors."""
    result = await EDITOR.console_errors()
    try:
        syntax = await SESSION.evaluate(
            "() => window.getEditorSyntaxErrors ? window.getEditorSyntaxErrors() : null")
        if isinstance(result, dict):
            result["syntax_errors"] = (syntax.get("result") or []) if isinstance(syntax, dict) else syntax
    except Exception:
        pass
    return json.dumps(SESSION._redact_obj(result), ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def eval_js(js: Annotated[str, Field(description='JavaScript expression or statements to evaluate')], frame: Annotated[str, Field(description="Where to run: 'page' (editor) or 'preview' (generator iframe)")] = "page") -> str:
    """Evaluate JavaScript in the live page and return the result as JSON. frame=page (default) runs in the editor, frame=preview runs inside the generator iframe. Treat generator code as untrusted. Prefer click/type_text/press for UI actions; use eval_js for state inspection and actions with no UI equivalent."""
    if os.environ.get("PERCH_ALLOW_EVAL","").strip().lower() not in ("1","true","yes","on"):
        return _err("eval_js is opt-in: set PERCH_ALLOW_EVAL=1 in the MCP server env to enable arbitrary JS in the authenticated editor page")
    return json.dumps(SESSION._redact_obj(await SESSION.evaluate(js, frame=frame)), ensure_ascii=False, indent=2, default=str)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def ai_helper_ask(prompt: Annotated[str, Field(description='Plain-English request for the Perchance editor AI Helper, e.g. "add a dark mode toggle"')], timeout_s: Annotated[int, Field(description='Max seconds to wait for the reply to settle')] = 180, new_chat: Annotated[bool, Field(description='Clear the Helper conversation first (it forgets everything)')] = False) -> str:
    """Ask the Perchance editor AI Helper (the coding chat in the edit screen).

    This is NOT ai-text-plugin: the Helper can edit this generator's code and
    test it live. Changes land in the live draft only; this tool never saves.
    Review with read_live/diff, then save_live yourself if you want them kept.
    Needs a live session (start first). Fixed JS only, no PERCH_ALLOW_EVAL needed.
    """
    if not SESSION.running:
        return _err("No live session. Call start on the generator first.")
    if not prompt.strip():
        return _err("prompt is empty")
    timeout_s = max(10, min(int(timeout_s), 900))
    for _ in range(30):
        probe = await SESSION.evaluate("!!document.getElementById('aiAgentInputEl')", frame="page")
        if (probe.get('result') if isinstance(probe, dict) else probe):
            break
        await asyncio.sleep(2)
    if new_chat:
        await SESSION.evaluate("document.getElementById('aiAgentNewChatBtn')?.click(); true", frame="page")
        await asyncio.sleep(1)
    send_js = """
    (() => {
      const ta=document.getElementById('aiAgentInputEl');
      const btn=document.getElementById('aiAgentSendBtn');
      if(!ta||!btn) return {ok:false,why:'AI Helper panel not found (not in edit mode?)'};
      if(btn.disabled) return {ok:false,why:'AI Helper is busy with a previous request'};
      const msgs=document.getElementById('aiAgentMsgsEl');
      const before=msgs ? msgs.children.length : 0;
      ta.focus(); ta.value=%s;
      ta.dispatchEvent(new Event('input',{bubbles:true}));
      ta.dispatchEvent(new Event('change',{bubbles:true}));
      btn.click();
      return {ok:true,before};
    })()
    """ % json.dumps(prompt)
    sent = await SESSION.evaluate(send_js, frame="page")
    res = sent.get("result") or {}
    if not sent.get("ok") or not res.get("ok"):
        return _err(res.get("why") or sent.get("error") or "could not send to AI Helper")
    before = res["before"]
    # Parse by DOM, not text: .aa-fold = thinking/tool folds, .aa-md = reply,
    # plain divs = status lines ("waiting for a free slot...", "starting...").
    poll_js = """
    (() => {
      const msgs=document.getElementById('aiAgentMsgsEl');
      const kids=msgs ? [...msgs.children].slice(%d) : [];
      let reply=[], thinking=[], status=[];
      for (const k of kids) {
        if (k.classList?.contains('aa-fold')) {
          const lab=(k.querySelector('.aa-lab')?.innerText||'').trim();
          const body=(k.querySelector('.aa-body')?.innerText||'').trim();
          if (lab.includes('thinking')) { if (body) thinking.push(body); }
          else if (lab || body) reply.push((lab+'\\n'+body).trim());
        } else if (k.classList?.contains('aa-md')) {
          const t=(k.innerText||'').trim(); if (t) reply.push(t);
        } else {
          const t=(k.innerText||'').trim();
          if (t && !k.querySelector('.aa-md,.aa-fold')) status.push(t);
          else {
            k.querySelectorAll(':scope > .aa-md').forEach(m=>{const t=(m.innerText||'').trim(); if(t) reply.push(t);});
          }
        }
      }
      const g=id=>document.getElementById(id);
      return {len:(msgs?.innerText||'').length,
              reply:reply.join('\\n\\n').slice(-60000),
              thinking:thinking.join('\\n\\n').replace(/[\\u202a-\\u202e\\u2066-\\u2069]/g,'').slice(-20000),
              status:status.slice(-3),
              btnDisabled:!!g('aiAgentSendBtn')?.disabled,
              stopVis:!!g('aiAgentStopBtn')?.offsetParent,
              queue:(g('aiAgentQueueRowEl')?.innerText||'').trim(),
              intake:(g('aiAgentIntakeStatusEl')?.innerText||'').trim(),
              above:(g('aiAgentAboveRowEl')?.innerText||'').trim(),
                        raw:(window.__perchHelperFrames||[]).slice(-20)};
    })()
    """ % before
    busy_status = _HELPER_BUSY_STATUS
    t0=time.time(); last=-1; stable=0; st={}
    while time.time()-t0 < timeout_s:
        await asyncio.sleep(2)
        st=(await SESSION.evaluate(poll_js, frame="page")).get("result") or {}
        waiting = any(s.lower().startswith(busy_status) for s in st.get("status", [])) \
            and not st.get("reply")
        busy = st.get("btnDisabled") or st.get("stopVis") or st.get("queue") or waiting
        if st.get("len",0)>0 and st.get("len")==last and not busy \
                and (st.get("reply") or st.get("thinking")):
            stable+=1
            if stable>=3:
                out = dict(reply=st.get("reply",""), thinking=st.get("thinking",""),
                           seconds=round(time.time()-t0), saved=False,
                           note="Draft only. Review, then save_live to keep.")
                if st.get("above"): out["panel_warnings"] = st["above"]
                if st.get("status"): out["status"] = st["status"]
                if st.get("raw"): out["raw_status"] = st["raw"]
                return _ok(**out)
        else:
            stable=0
        last=st.get("len",-1)
    return _err(f"AI Helper did not settle within {timeout_s}s",
                partial=(st.get("reply") or "")[-4000:],
                status=st.get("status", []), raw_status=st.get("raw", []), queue=st.get("queue",""), saved=False)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
@_serialize_live
async def perchance_agent_tools() -> str:
    """List the official Perchance agent bridge tools (window.perchanceAgent)
    available in the live editor session: execute_js sandbox, generate_music,
    server-plugin state backup, page_eval, upload_file, and more. Needs a live
    session (start first). Call them via perchance_agent."""
    if not SESSION.running:
        return _err("No live session. Call start on the generator first.")
    js = """(async () => { const a=window.perchanceAgent;
      if (!a) return {present:false};
      const t=await a.listTools();
      return {present:true, version:a.version,
              tools:t.map(x=>({name:x.name, description:x.description,
                               inputSchema:x.inputSchema}))}; })()"""
    r = await SESSION.evaluate(js, frame="page")
    res = r.get("result") or {}
    if not res.get("present"):
        return _err("window.perchanceAgent not present in this editor session")
    return _ok(version=res.get("version"), count=len(res.get("tools", [])),
               tools=res.get("tools", []))

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_live
async def perchance_agent(tool: Annotated[str, Field(description='Official bridge tool name, e.g. execute_js, generate_music, download_server_plugin_state, page_eval, read_docs')],
                          args_json: Annotated[str, Field(description='JSON object of arguments for the tool')] = "{}",
                          timeout_s: Annotated[int, Field(description='Max seconds to wait, including pending jobs')] = 300) -> str:
    """Call an official Perchance agent bridge tool (window.perchanceAgent.call)
    in the live editor session. This is Perchance's supported agent API: the
    execute_js sandbox (mounted fs + nested tools), generate_music,
    download/upload_server_plugin_state, fetch_url, upload_file, page_eval,
    read_docs, and workspace file tools. Pending jobs are waited on via
    wait_job automatically. Needs a live session (start first). Discover tools
    and schemas with perchance_agent_tools. Changes are draft/live-editor
    state; save_live persists."""
    if not SESSION.running:
        return _err("No live session. Call start on the generator first.")
    try:
        args = json.loads(args_json or "{}")
    except Exception as e:
        return _err(f"args_json is not valid JSON: {e}")
    if not isinstance(args, dict):
        return _err("args_json must be a JSON object")
    timeout_s = max(10, min(int(timeout_s), 900))
    async def call(name, a):
        js = """(async () => { const a=window.perchanceAgent;
          if (!a) return {ok:false,error:'window.perchanceAgent not present'};
          try { const r=await a.call(%s, %s);
                const s=JSON.stringify(r) ?? 'null';
                return {ok:true, json:s.slice(0,60000), truncated:s.length>60000};
          } catch(e) { return {ok:false, error:String(e?.message||e), code:(e&&e.code)||(e&&e.name)||null}; } })()""" % (
            json.dumps(name), json.dumps(a))
        r = await SESSION.evaluate(js, frame="page")
        return r.get("result") or {"ok": False, "error": r.get("error", "evaluate failed")}
    def _bridge_error(msg, code=None):
        text = f"{code or ''} {msg or ''}".upper()
        if "HELPER_BUSY" in text or "BUSY" in text:
            return _err(msg or "bridge busy", tool=tool, code="HELPER_BUSY",
                        retryable=True,
                        hint="Official helper is mid-task; wait, then retry. "
                             "Do not start a parallel bridge call.")
        if "FILE_CONFLICT" in text or "CONFLICT" in text:
            return _err(msg or "file conflict", tool=tool, code="FILE_CONFLICT",
                        retryable=False,
                        hint="Draft diverged from editor/remote. Re-read the file "
                             "via the bridge, merge, then retry; or ai_helper_reset_draft.")
        return _err(msg or "bridge call failed", tool=tool, code=code)

    t0 = time.time()
    res = await call(tool, args)
    while res.get("ok") and not res.get("truncated"):
        try:
            parsed = json.loads(res.get("json", "null"))
        except Exception:
            break
        if not (isinstance(parsed, dict) and parsed.get("pending") and parsed.get("jobId")):
            if isinstance(parsed, dict) and (parsed.get("error") or parsed.get("code")):
                return _bridge_error(parsed.get("error"), parsed.get("code"))
            return _ok(tool=tool, seconds=round(time.time()-t0), result=parsed)
        if time.time()-t0 > timeout_s:
            return _err(f"{tool} still pending after {timeout_s}s", jobId=parsed["jobId"])
        await asyncio.sleep(3)
        res = await call("wait_job", {"jobId": parsed["jobId"]})
    if res.get("ok"):
        return _ok(tool=tool, seconds=round(time.time()-t0), truncated=True,
                   result_json=res.get("json", ""))
    return _bridge_error(res.get("error"), res.get("code"))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
@_serialize_live
async def ai_helper_reset_draft(name: Annotated[str, Field(description='Generator whose AI Helper draft workspace to discard')]) -> str:
    """Discard the AI Helper's stale draft workspace for a generator.

    The Helper keeps its own file copy (IndexedDB aiDraftWorkspaces) and will
    overwrite newer editor/remote code with it. If ai_helper_ask reports code
    that no longer exists, reset here, then stop/start the session so the
    Helper rebuilds its copy from the saved generator. Unsaved Helper draft
    edits are lost; saved generator content is untouched. Fixed JS only.
    """
    if not SESSION.running:
        return _err("No live session. Call start first (any generator; storage is per-origin).")
    js = """
    (async () => {
      const db=await new Promise((res,rej)=>{const r=indexedDB.open('aiDraftWorkspaces');
        r.onsuccess=()=>res(r.result);r.onerror=()=>rej(r.error);});
      const row=await new Promise((res,rej)=>{const q=db.transaction('meta').objectStore('meta').get(%s);
        q.onsuccess=()=>res(q.result);q.onerror=()=>rej(q.error);});
      if(!row) return {existed:false};
      await new Promise((res,rej)=>{const tx=db.transaction('meta','readwrite');
        tx.objectStore('meta').delete(%s);tx.oncomplete=res;tx.onerror=()=>rej(tx.error);});
      return {existed:true,bytes:JSON.stringify(row).length};
    })()
    """ % (json.dumps(name), json.dumps(name))
    res=(await SESSION.evaluate(js, frame="page")).get("result") or {}
    return _ok(name=name, existed=bool(res.get("existed")), discarded_bytes=res.get("bytes",0),
               next="stop then start the generator so the Helper rebuilds from saved code")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def click(selector: Annotated[str, Field(description='CSS selector for the target element in the live page')], nth: Annotated[int, Field(description='Zero-based index when the selector matches multiple elements')] = 0) -> str:
    """Click an element in the live editor page by CSS selector, nth picks among multiple matches. Requires a running session from start. Use snapshot first to discover selectors; use hover for hover-only menus."""
    return json.dumps(await SESSION.click(selector, nth=nth), ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def hover(selector: Annotated[str, Field(description='CSS selector for the target element in the live page')], nth: Annotated[int, Field(description='Zero-based index when the selector matches multiple elements')] = 0) -> str:
    """Hover the mouse over an element in the live editor page by CSS selector, nth picks among multiple matches. Requires a running session from start. Use before click when a menu or tooltip only appears on hover."""
    return json.dumps(await SESSION.hover(selector, nth=nth), ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def type_text(selector: Annotated[str, Field(description='CSS selector for the target element in the live page')], text: Annotated[str, Field(description='Text to type into the field')], clear: Annotated[bool, Field(description='Clear the field before typing')] = True) -> str:
    """Type text into an input or textarea in the live page by CSS selector, clearing the field first by default (clear=true); set clear=false to append. Requires a running session from start. Use eval_js to set a value programmatically when typing does not trigger the page's handlers."""
    return json.dumps(await SESSION.type_text(selector, text, clear=clear), ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def shot(what: Annotated[str, Field(description="What to screenshot: 'editor' page or 'preview' iframe")] = "editor", path: Annotated[str | None, Field(description='File path, relative to the generator src/ or workspace folder')] = None) -> str:
    """Screenshot the live editor page or the preview iframe and save it to a file, returning the path. Requires start. Use snapshot when you need element selectors instead of a picture."""
    try:
        out = _safe_upload_path(path or f"shots/shot_{time.time_ns()}.png")
    except ValueError as e:
        return _err(str(e))
    out.parent.mkdir(parents=True, exist_ok=True)
    return json.dumps(await SESSION.screenshot(path=str(out), what=what), ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
@_serialize_live
async def snapshot(frame: Annotated[str, Field(description="Where to run: 'page' (editor) or 'preview' (generator iframe)")] = "page", limit: Annotated[int, Field(description='Maximum number of lines or items to return')] = 120) -> str:
    """
    List visible interactive elements (buttons, links, inputs) with
    selectors you can pass to click/type_text/press.
    frame: page | preview
     Element list for clicking, no image. Not shot, which returns a screenshot file."""
    return json.dumps(SESSION._redact_obj(await SESSION.snapshot(frame=frame, limit=limit)),
                      ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def press(key: Annotated[str, Field(description='Key or shortcut to press, e.g. Enter, Tab, Escape, ArrowDown, Control+A')], selector: Annotated[str | None, Field(description='CSS selector for the target element in the live page')] = None) -> str:
    """Press a keyboard key or shortcut (Enter, Escape, Tab, arrows, Ctrl+A, etc.) in the live editor page.

    Use this for keyboard input only. Use click instead to press buttons or place the cursor with the mouse, hover to reveal hover-only UI, and eval_js only when no dedicated tool can do the job, such as reading or changing DOM state directly. Do not use press to type long text into a field when a fill or type tool applies.

    If selector is given, that element is focused first and receives the key. If selector is omitted, the key is dispatched to whatever element currently has focus, or to the page itself if nothing is focused, so click or focus the target first when the destination matters.
    """
    return json.dumps(await SESSION.press(key, selector=selector), ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def set_viewport(width: Annotated[int, Field(description='Width in pixels')], height: Annotated[int, Field(description='Height in pixels')]) -> str:
    """Resize the live page viewport to width x height pixels, e.g. 390x844 to check a phone layout, then use shot to see the result. Requires start. This changes only the local browser window, not the generator itself."""
    return json.dumps(await SESSION.set_viewport(width, height), ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def wait(selector: Annotated[str | None, Field(description='CSS selector for the target element in the live page')] = None, text: Annotated[str | None, Field(description='Text to wait for anywhere in the page')] = None,
               ms: Annotated[int, Field(description='Milliseconds to wait')] = 0, timeout: Annotated[int, Field(description='Timeout in milliseconds before giving up')] = 15_000) -> str:
    """Wait in the live page for a CSS selector to appear, for text to appear, or for a fixed number of milliseconds (ms, default 0). Gives up after timeout milliseconds (default 15000) and reports failure instead of hanging. Requires start; use after click or navigate when the page needs time to settle."""
    return json.dumps(await SESSION.wait(selector=selector, text=text, ms=ms, timeout=timeout),
                      ensure_ascii=False, indent=2)

BATCH_ACTIONS = {
    "click":    ({"selector": str}, {"nth": int}),
    "type":     ({"selector": str, "text": str}, {"clear": bool}),
    "eval":     ({"js": str}, {"frame": str}),
    "wait_ms":  ({}, {"ms": int}),
    "wait":     ({}, {"selector": str, "text": str, "ms": int, "timeout": int}),
    "press":    ({"key": str}, {"selector": str}),
    "snapshot": ({}, {"frame": str, "limit": int}),
    "viewport": ({"width": int, "height": int}, {}),
    "shot":     ({}, {"what": str}),
    "refresh":  ({}, {"mode": str}),
    "status":   ({}, {}),
    "hover":    ({"selector": str}, {"nth": int}),
    "errors":   ({}, {}),
    "console":  ({}, {}),
    "read":     ({}, {"pane": str, "offset": int, "limit": int}),
    "grep":     ({"pattern": str}, {"pane": str, "ignore_case": bool, "max_matches": int}),
}

def _validate_batch(steps: Any) -> list[str]:
    errors = []
    if not isinstance(steps, list) or not steps:
        return ["steps_json must be a non-empty JSON array"]
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            errors.append(f"step {i}: not an object")
            continue
        action = step.get("action")
        if action not in BATCH_ACTIONS:
            errors.append(f"step {i}: unknown action {action!r}, "
                          f"valid: {', '.join(sorted(BATCH_ACTIONS))}")
            continue
        required, optional = BATCH_ACTIONS[action]
        for key, typ in required.items():
            if key not in step:
                errors.append(f"step {i} ({action}): missing {key!r}")
            elif not isinstance(step[key], typ) or isinstance(step[key], bool) and typ is int:
                errors.append(f"step {i} ({action}): {key!r} must be {typ.__name__}")
        for key, typ in optional.items():
            if key in step and (not isinstance(step[key], typ)
                                or isinstance(step[key], bool) and typ is int):
                errors.append(f"step {i} ({action}): {key!r} must be {typ.__name__}")
        if "continue_on_error" in step and not isinstance(step["continue_on_error"], bool):
            errors.append(f"step {i} ({action}): 'continue_on_error' must be bool")
        for _k in ("nth", "ms", "timeout", "limit", "offset", "max_matches"):
            if isinstance(step.get(_k), int) and not isinstance(step.get(_k), bool) and step[_k] < 0:
                errors.append(f"step {i} ({action}): {_k!r} must be >= 0")
        for _k in ("width", "height"):
            if isinstance(step.get(_k), int) and not isinstance(step.get(_k), bool) and step[_k] < 1:
                errors.append(f"step {i} ({action}): {_k!r} must be >= 1")
        unknown = set(step) - set(required) - set(optional) - {"action", "continue_on_error"}
        if unknown:
            errors.append(f"step {i} ({action}): unknown keys {sorted(unknown)}")
    return errors

def _truncate(obj: Any, limit: int = 2000) -> Any:
    if isinstance(obj, str) and len(obj) > limit:
        return obj[:limit] + f"... [truncated {len(obj) - limit} chars]"
    if isinstance(obj, dict):
        return {k: _truncate(v, limit) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_truncate(v, limit) for v in obj]
    return obj

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_serialize_live
async def batch(steps_json: Annotated[str, Field(description='JSON array of UI action steps to run in order')], timeout_ms: Annotated[int, Field(description='Overall timeout for the whole chain, milliseconds')] = 120_000,
                step_delay_ms: Annotated[int, Field(description='Delay between steps, milliseconds')] = 0) -> str:
    """
    Run a chain of UI actions in one call. Whole chain is validated
    before anything runs; a bad step anywhere means nothing executes.
    Actions: click, hover, type, eval, wait_ms, wait, press, snapshot,
    viewport, shot, refresh, status, errors, console, read, grep.
    read/grep act on the live pane (pane: model|output). Per-step continue_on_error: true
    keeps going after a failure.
    Example:
      [{"action":"snapshot","limit":20},{"action":"click","selector":"button"},
       {"action":"wait","text":"Done"},{"action":"shot"}]
    """
    import asyncio
    try:
        steps = json.loads(steps_json)
    except json.JSONDecodeError as e:
        return _err(f"Invalid JSON: {e}")
    errors = _validate_batch(steps)
    if any(isinstance(st,dict) and st.get("action")=="eval" for st in steps) and os.environ.get("PERCH_ALLOW_EVAL","").strip().lower() not in ("1","true","yes","on"):
        return _err("batch eval is opt-in: set PERCH_ALLOW_EVAL=1 in the MCP server env")
    if errors:
        return _err("batch validation failed, nothing ran: " + "; ".join(errors))

    async def run_step(step: dict) -> dict:
        action = step["action"]
        if action == "click":
            return await SESSION.click(step["selector"], nth=step.get("nth", 0))
        if action == "type":
            return await SESSION.type_text(step["selector"], step["text"],
                                           clear=step.get("clear", True))
        if action == "eval":
            return await SESSION.evaluate(step["js"], frame=step.get("frame", "page"))
        if action == "wait_ms":
            await asyncio.sleep(step.get("ms", 200) / 1000)
            return {"ok": True, "waited_ms": step.get("ms", 200)}
        if action == "wait":
            return await SESSION.wait(selector=step.get("selector"), text=step.get("text"),
                                      ms=step.get("ms", 0), timeout=step.get("timeout", 15_000))
        if action == "press":
            return await SESSION.press(step["key"], selector=step.get("selector"))
        if action == "snapshot":
            return await SESSION.snapshot(frame=step.get("frame", "page"),
                                          limit=step.get("limit", 120))
        if action == "viewport":
            return await SESSION.set_viewport(step["width"], step["height"])
        if action == "shot":
            out = _safe_upload_path(f"shots/shot_{time.time_ns()}.png"); out.parent.mkdir(parents=True, exist_ok=True); return await SESSION.screenshot(path=str(out), what=step.get("what", "editor"))
        if action == "refresh":
            return await EDITOR.refresh_preview(mode=step.get("mode", "hot"))
        if action == "hover":
            return await SESSION.hover(step["selector"], nth=step.get("nth", 0))
        if action in ("errors", "console"):
            return await EDITOR.console_errors()
        if action in ("read", "grep"):
            data = await EDITOR.read_live_pane(step.get("pane", "model"))
            if not data.get("ok") or not isinstance(data.get("content"), str):
                return data
            lines = data["content"].splitlines()
            if action == "read":
                off = max(1, step.get("offset", 1)); lim = step.get("limit", 100)
                return {"ok": True, "source": data.get("source"), "pane": step.get("pane", "model"),
                        "offset": off, "total_lines": len(lines),
                        "lines": lines[off-1:off-1+lim]}
            flags = re.IGNORECASE if step.get("ignore_case", True) else 0
            try:
                rx = re.compile(step["pattern"], flags)
            except re.error as e:
                return {"ok": False, "error": f"bad regex: {e}"}
            hits = [{"line": i+1, "text": t} for i, t in enumerate(lines) if rx.search(t)]
            return {"ok": True, "pane": step.get("pane", "model"),
                    "matches": hits[:step.get("max_matches", 40)],
                    "total_matches": len(hits)}
        return await SESSION.status()

    results = []
    t0 = time.perf_counter()
    for i, step in enumerate(steps):
        if (time.perf_counter() - t0) * 1000 > timeout_ms:
            results.append({"step": i, "action": step["action"],
                            "result": {"ok": False, "error": f"batch timeout {timeout_ms}ms"}})
            break
        try:
            r = await asyncio.wait_for(
                run_step(step),
                timeout=max(1.0, timeout_ms / 1000 - (time.perf_counter() - t0)))
        except Exception as e:
            r = {"ok": False, "error": str(e)}
        results.append({"step": i, "action": step["action"], "result": _truncate(r)})
        if not r.get("ok", True) and not step.get("continue_on_error"):
            break
        if step_delay_ms and i < len(steps) - 1:
            await asyncio.sleep(step_delay_ms / 1000)
    return _ok(steps=len(steps), completed=len(results), results=results,
               ms=int((time.perf_counter() - t0) * 1000))

# ===========================================================================
# Meta
# ===========================================================================



@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def generate_image(prompt: Annotated[str, Field(description='Image generation prompt describing the picture')], resolution: Annotated[str, Field(description="Image size, e.g. '512x512' or '768x512'")] = "512x512",
                         negative_prompt: Annotated[str, Field(description='Things to avoid in the generated image')] = "", seed: Annotated[int, Field(description='Random seed; -1 or omit for random')] = -1,
                         guidance_scale: Annotated[float, Field(description='How strongly to follow the prompt, typically 1-20')] = 7.0,
                         filename: Annotated[str, Field(description='Filename to save or upload as')] = "") -> str:
    """Generate an image via Perchance text-to-image-plugin, save PNG locally.

    Needs a live session on a generator importing the plugin, e.g.
    `generateImage = {import:text-to-image-plugin}` in its lists pane.
    Resolution: 512x512, 512x768, or 768x512. Saves under
    .perchance-workspace/<name>/generated/ and returns path + sha256;
    the dataUrl itself is not returned (too large).
    """
    if filename and (Path(filename).name != filename or filename in (".", "..")):
        return _err("filename must be a plain file name")
    if not SESSION.running:
        return _err("No live session. Call start on a generator that "
                    "imports text-to-image-plugin first.")
    opts = {"prompt": prompt, "resolution": resolution, "seed": seed,
            "guidanceScale": guidance_scale}
    if negative_prompt:
        opts["negativePrompt"] = negative_prompt
    js = f"""async () => {{
        const fn = (window.root || {{}}).generateImage || (window.root || {{}}).image;
        if (typeof fn !== 'function')
            return {{ok:false, error:'root.generateImage missing: add '
                + 'generateImage = {{import:text-to-image-plugin}} to lists pane, save, refresh'}};
        const r = await fn({json.dumps(opts)});
        return {{ok:true, dataUrl: r.dataUrl || String(r), inputs: r.inputs || null}};
    }}"""
    res = await SESSION.evaluate(js, frame="preview")
    r = res.get("result") or {}
    if not res.get("ok") or not r.get("ok"):
        return _err("generate_image failed", detail=r.get("error") or res.get("error"))
    data_url = r.get("dataUrl") or ""
    if "," not in data_url:
        return _err("Plugin returned no dataUrl", inputs=r.get("inputs"))
    raw = base64.b64decode(data_url.split(",", 1)[1])
    name = SESSION.generator_name or "unknown"
    out_dir = _gen_dir(name) / "generated"
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = filename or f"img_{int(time.time())}.png"
    out = out_dir / fname
    out.write_bytes(raw)
    return _ok(path=str(out), bytes=len(raw),
               sha256=hashlib.sha256(raw).hexdigest(), inputs=r.get("inputs"))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def generate_text(instruction: Annotated[str, Field(description='Instruction/prompt for the AI text generation')], start_with: Annotated[str, Field(description='Text the generated output should start with')] = "",
                        stop_sequences: Annotated[list[str] | None, Field(description='List of strings that stop generation when produced')] = None) -> str:
    """Generate text via Perchance ai-text-plugin in the live generator.

    Needs a live session on a generator importing the plugin, e.g.
    `generateText = {import:ai-text-plugin}` in its lists pane.
    """
    if not SESSION.running:
        return _err("No live session. Call start on a generator that "
                    "imports ai-text-plugin first.")
    opts: dict[str, Any] = {"instruction": instruction}
    if start_with:
        opts["startWith"] = start_with
    if stop_sequences:
        opts["stopSequences"] = stop_sequences
    js = f"""async () => {{
        const root = window.root || {{}};
        const fn = root.generateText || root.ai || root.aiText;
        if (typeof fn !== 'function')
            return {{ok:false, error:'root.generateText missing: add '
                + 'generateText = {{import:ai-text-plugin}} to lists pane, save, refresh'}};
        const r = await fn({json.dumps(opts)});
        return {{ok:true, text: String(r), textProp: r.text || null,
                 generatedText: r.generatedText || null}};
    }}"""
    res = await SESSION.evaluate(js, frame="preview")
    r = res.get("result") or {}
    if not res.get("ok") or not r.get("ok"):
        return _err("generate_text failed", detail=r.get("error") or res.get("error"))
    return _ok(text=r.get("generatedText") or r.get("textProp") or r.get("text"))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def upload_perchance(path: Annotated[str | None, Field(description='File path, relative to the generator src/ or workspace folder')] = None, content: Annotated[str | None, Field(description='Full text content to write; use content_b64 instead for binary')] = None,
                           expires: Annotated[str, Field(description="How long the upload lasts before auto-deletion, e.g. '3mo'")] = "never", content_type: Annotated[str, Field(description='MIME type of the uploaded content')] = "") -> str:
    """
    Upload to Perchance file storage via upload-plugin in the live generator.
    Needs a live session on a generator importing:
      upload = {import:upload-plugin}
    Give exactly one of path / content. expires: never|1h|1d|1w|1mo|3mo|1y
    Returns sha256 of the source and verified=true when a readback of the
    uploaded URL hash-matches it.
    (temporary files get much higher size/quota limits).
    Returns url, size, deletion_url (delete within 3 days via delete_upload).
     Permanent Perchance storage via plugin. Not upload_public, which is a temporary expiring public URL; not editable_set for stable-name text."""
    if not SESSION.running:
        return _err("No live session. Call start on a generator that "
                    "imports upload-plugin first.")
    if sum(bool(x) for x in (path, content)) != 1:
        return _err("Give exactly one of path / content")
    spans = {"never": None, "1h": 3600_000, "1d": 86_400_000, "1w": 604_800_000,
             "1mo": 2_592_000_000, "3mo": 7_776_000_000, "1y": 31_536_000_000}
    if expires not in spans:
        return _err(f"expires must be one of {sorted(spans)}")
    if path:
        try:
            fp = _safe_upload_path(path)
        except ValueError as e:
            return _err(str(e))
        if not fp.is_file():
            return _err(f"no such file: {path}")
        data = fp.read_bytes()
        if not content_type:
            import mimetypes
            content_type = mimetypes.guess_type(fp.name)[0] or "application/octet-stream"
        payload = base64.b64encode(data).decode()
        make_blob = (f"new Blob([Uint8Array.from(atob({json.dumps(payload)}), "
                     f"c => c.charCodeAt(0))], {{type: {json.dumps(content_type)}}})")
        sha = hashlib.sha256(data).hexdigest()
    else:
        make_blob = json.dumps(content)
        sha = hashlib.sha256(content.encode()).hexdigest()
    opts = "{}" if spans[expires] is None else f"{{expires: Date.now() + {spans[expires]}}}"
    js = f"""async () => {{
      const fn = (typeof root !== 'undefined') ? root.upload : undefined;
      if (typeof fn !== 'function')
        return {{ok:false, error:'root.upload missing: add '
          + 'upload = {{import:upload-plugin}} to lists pane, save, refresh'}};
      const r = await fn({make_blob}, {opts});
      return {{ok: !r.error, url: r.url ? String(r.url) : null, size: r.size ?? null,
               error: r.error || null, deletion_url: r.deletionUrl ? String(r.deletionUrl) : null}};
    }}"""
    result = await SESSION.evaluate(js, frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        out = result["result"]
        out["sha256"] = sha
        out["expires"] = expires
        if out.get("ok") and out.get("url"):
            import urllib.request
            try:
                from urllib.parse import urlparse as _up
                _u = _up(out["url"]); _host = (_u.hostname or "").lower()
                if _u.scheme != "https" or not (_host == "perchance.org" or _host.endswith(".perchance.org") or _host == "uploads.dev" or _host.endswith(".uploads.dev")):
                    raise ValueError(f"readback URL host not allowed: {_host}")
                req = urllib.request.Request(out["url"], headers={"User-Agent": "perch-mcp"})
                with _open_no_redirect(req, timeout=60) as resp:
                    back = resp.read(50_000_001)
                out["verified"] = hashlib.sha256(back).hexdigest() == sha
                out["readback_bytes"] = len(back)
            except Exception as e:
                out["verified"] = False
                out["verify_error"] = str(e)
        return json.dumps(out, ensure_ascii=False, indent=2)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

def _open_no_redirect(req_or_url, timeout):
    import urllib.request
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    return urllib.request.build_opener(_NoRedirect).open(req_or_url, timeout=timeout)

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_upload(deletion_url: Annotated[str, Field(description='Deletion URL returned when the file was uploaded')]) -> str:
    """Delete a Perchance upload via its deletion_url (within 3 days of upload)."""
    if '\\' in deletion_url:
        return _err('backslashes are not allowed in URLs')
    from urllib.parse import urlparse
    _u = urlparse(deletion_url)
    _host = (_u.hostname or "").lower()
    if _u.scheme != "https" or not (_host == "perchance.org" or _host.endswith(".perchance.org") or _host == "uploads.dev" or _host.endswith(".uploads.dev")):
        return _err("deletion_url does not look like a Perchance upload URL")
    js = f"""async () => {{
      const r = await fetch({json.dumps(deletion_url)});
      let body = null;
      try {{ body = await r.json(); }} catch (e) {{}}
      return {{ok: !!(body && body.success), status: r.status, body}};
    }}"""
    if SESSION.running:
        result = await SESSION.evaluate(js)
        if isinstance(result, dict) and isinstance(result.get("result"), dict):
            return json.dumps(result["result"], ensure_ascii=False, indent=2)
        return json.dumps(result, ensure_ascii=False, indent=2, default=str)
    try:
        with _open_no_redirect(deletion_url, timeout=30) as resp:
            body = json.loads(resp.read().decode() or "{}")
        return json.dumps({"ok": bool(body.get("success")), "body": body}, indent=2)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def super_fetch(url: Annotated[str, Field(description='Full URL to open or fetch')], method: Annotated[str, Field(description='HTTP method: GET, POST, PUT, DELETE, etc.')] = "GET", body: Annotated[str | None, Field(description='Request body text for POST/PUT requests')] = None,
                      headers_json: Annotated[str | None, Field(description='JSON object of extra HTTP headers')] = None) -> str:
    """
    Fetch any URL through super-fetch-plugin (CORS bypass proxy).
    Needs live session on a generator importing:
      superFetch = {import:super-fetch-plugin}
    Returns status, content_type, text (truncated at 60k chars).
     Any URL via CORS proxy. Not fetch_generator, which fetches a Perchance generator's source panes."""
    if not SESSION.running:
        return _err("No live session. Call start first.")
    headers = {}
    if headers_json:
        try: headers = json.loads(headers_json)
        except Exception as e: return _err(f"headers_json invalid: {e}")
    opts = {"method": method.upper(), "headers": headers}
    if body is not None:
        opts["body"] = body
    js = f"""async () => {{
      const fn = (typeof root !== 'undefined')
        ? (root.superFetch || root.superFetchPlugin) : undefined;
      if (typeof fn !== 'function')
        return {{ok:false, error:'root.superFetch missing: add '
          + 'superFetch = {{import:super-fetch-plugin}} to lists pane, save, refresh'}};
      const r = await fn({json.dumps(url)}, {json.dumps(opts)});
      const text = await r.text();
      return {{ok: r.ok, status: r.status,
               content_type: r.headers.get('content-type'),
               bytes: text.length, text: text.slice(0, 60000),
               truncated: text.length > 60000}};
    }}"""
    result = await SESSION.evaluate(js, frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

def _kv_js(folder: str, expr: str, attr: str = 'kv') -> str:
    return f"""async () => {{
      const kv = (typeof root !== 'undefined') ? root[{json.dumps(attr)}] : undefined;
      if (!kv) return {{ok:false, error:'root.{attr} missing: import plugin in lists pane, save, refresh'}};
      const folder = kv[{json.dumps(folder)}];
      const value = await ({expr});
      return {{ok:true, folder:{json.dumps(folder)}, value: value ?? null}};
    }}"""

async def _kv_call(folder: str, expr: str, attr: str = 'kv') -> str:
    import re
    if not SESSION.running:
        return _err("No live session. Call start first.")
    if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", folder):
        return _err("folder must be a JS identifier (letters, digits, _ $)")
    result = await SESSION.evaluate(_kv_js(folder, expr, attr), frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def kv_get(folder: Annotated[str, Field(description='kv-plugin folder name')], key: Annotated[str, Field(description='kv-plugin key inside the folder; for press, the key name (Enter, Tab, Escape)')]) -> str:
    """Get one value from a kv-plugin folder in the live generator's IndexedDB storage, returning the stored JSON value. Read-only; requires start on a generator importing kv-plugin. Use kv_keys to see what exists, kv_set to write."""
    return await _kv_call(folder, f"folder.get({json.dumps(key)})")

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def kv_set(folder: Annotated[str, Field(description='kv-plugin folder name')], key: Annotated[str, Field(description='kv-plugin key inside the folder; for press, the key name (Enter, Tab, Escape)')], value_json: Annotated[str, Field(description='JSON-encoded value to store (string, number, object, or array)')]) -> str:
    """Store a JSON value under folder/key via kv-plugin in the live generator, overwriting any existing value. Requires start on a generator that imports kv-plugin. Read back with kv_get; list keys with kv_keys."""
    try:
        value = json.loads(value_json)
    except Exception as e:
        return _err(f"value_json invalid JSON: {e}")
    return await _kv_call(folder,
        f"folder.set({json.dumps(key)}, {json.dumps(value)}).then(() => ({json.dumps(value)}))")

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def kv_delete(folder: Annotated[str, Field(description='kv-plugin folder name')], key: Annotated[str, Field(description='kv-plugin key inside the folder; for press, the key name (Enter, Tab, Escape)')]) -> str:
    """Delete folder/key via kv-plugin in the live generator. Destructive and not undoable. Check kv_keys first if unsure what exists."""
    return await _kv_call(folder,
        f"folder.delete({json.dumps(key)}).then(() => 'deleted')")

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def kv_keys(folder: Annotated[str, Field(description='kv-plugin folder name')]) -> str:
    """List all keys stored in a kv-plugin folder in the live generator. Read-only. Use kv_get to read a value, kv_set to write one."""
    return await _kv_call(folder, "folder.keys()")

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def cloud_kv_get(folder: Annotated[str, Field(description='cloud-kv folder name')], key: Annotated[str, Field(description='Key inside the folder')]) -> str:
    """Get one value from a cloud-kv-plugin folder in the live generator (server-side storage, sync-code identity). Read-only; requires start on a generator importing cloudKv = {import:cloud-kv-plugin}. Not kv_get (local IndexedDB only)."""
    return await _kv_call(folder, f"folder.get({json.dumps(key)})", attr="cloudKv")

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def cloud_kv_set(folder: Annotated[str, Field(description='cloud-kv folder name')], key: Annotated[str, Field(description='Key inside the folder')], value_json: Annotated[str, Field(description='JSON-encoded value to store')]) -> str:
    """Store a JSON value under folder/key via cloud-kv-plugin in the live generator, overwriting any existing value. Requires start on a generator importing cloud-kv-plugin. Read back with cloud_kv_get."""
    try:
        value = json.loads(value_json)
    except Exception as e:
        return _err(f"value_json invalid JSON: {e}")
    return await _kv_call(folder, f"folder.set({json.dumps(key)}, {json.dumps(value)}).then(() => ({json.dumps(value)}))", attr="cloudKv")

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def cloud_kv_entries(folder: Annotated[str, Field(description='cloud-kv folder name')]) -> str:
    """List all key/value entries in a cloud-kv-plugin folder in the live generator. Read-only. Use for queue/mailbox polling; cloud_kv_get for one key."""
    return await _kv_call(folder, "folder.entries()", attr="cloudKv")

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def cloud_kv_delete(folder: Annotated[str, Field(description='cloud-kv folder name')], key: Annotated[str, Field(description='Key inside the folder')]) -> str:
    """Delete folder/key via cloud-kv-plugin in the live generator. Destructive and not undoable."""
    return await _kv_call(folder, f"folder.delete({json.dumps(key)}).then(() => 'deleted')", attr="cloudKv")

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def cloud_kv_sync(code: Annotated[str | None, Field(description='Sync code to adopt; omit to read current code')] = None) -> str:
    """Read or set the cloud-kv sync code in the live generator. The code is the identity: same code = same cloud data across devices. Setting a code switches identity; existing data under the old code is not moved. Requires start on a generator importing cloud-kv-plugin."""
    if not SESSION.running:
        return _err("No live session. Call start first.")
    call = f"root.cloudKv.setSyncCode({json.dumps(code)})" if code else "root.cloudKv.syncCode()"
    js = f"""async () => {{
            if (typeof root === 'undefined' || !root.cloudKv) return {{ok:false, error:'root.cloudKv missing'}};
            return {{ok:true, sync_code: {call}}};
            }}"""
    result = await SESSION.evaluate(js, frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def editable_set(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], text: Annotated[str, Field(description='Text to store under the stable name')], edit_key: Annotated[str | None, Field(description='Edit key returned on first creation; required to replace later')] = None) -> str:
    """
    upload-plugin editable: create/replace text at a stable name.
    First call creates it and returns an edit_key: SAVE IT, later calls
    need it to replace the text. Needs live session, generator importing
    upload = {import:upload-plugin}.
     Stable-name text that updates in place. Not upload_perchance, which creates a new file URL each time."""
    if not SESSION.running:
        return _err("No live session. Call start first.")
    key_js = json.dumps(edit_key) if edit_key else "undefined"
    js = f"""async () => {{
      const up = (typeof root !== 'undefined') ? root.upload : undefined;
      if (!up || !up.editable) return {{ok:false, error:'root.upload.editable '
        + 'missing: add upload = {{import:upload-plugin}}, save, refresh'}};
      const opts = {key_js} ? {{editKey: {key_js}}} : {{}};
      const r = await up.editable.set({json.dumps(name)}, {json.dumps(text)}, opts);
      return {{ok:true, name:{json.dumps(name)}, result: r ?? null}};
    }}"""
    result = await SESSION.evaluate(js, frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def editable_get(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """Read text stored under a stable name via upload-plugin's editable storage, where the same name always points at the latest version instead of a new URL each upload. Read-only; returns the current text. Use editable_set to create or replace it; use kv_get for structured data inside one generator instead."""
    if not SESSION.running:
        return _err("No live session. Call start first.")
    js = f"""async () => {{
      const up = (typeof root !== 'undefined') ? root.upload : undefined;
      if (!up || !up.editable) return {{ok:false, error:'root.upload.editable missing'}};
      const url = 'https://editable.uploads.dev/file/'
        + encodeURIComponent(window.generatorName) + '/' + encodeURIComponent({json.dumps(name)})
        + '?v=' + Date.now();
      const resp = await fetch(url);
      const text = resp.status === 404 ? null : await resp.text();
      return {{ok:true, name:{json.dumps(name)}, text: text ?? null}};
    }}"""
    result = await SESSION.evaluate(js, frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def dynamic_import(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], list_name: Annotated[str, Field(description='Name of a list defined in main.pjs')] = "output", count: Annotated[int, Field(description='How many items to draw from the imported list')] = 1) -> str:
    """Evaluate a list from another generator at runtime via dynamic-import-plugin, drawing count items (1-50) from list_name (default output). Read-only sampling of an imported generator without forking it. Requires a live session (start first) and dynamicImport = {import:dynamic-import-plugin} in main.pjs. Not pull (copies source to disk); not generate_text (AI model)."""
    if not SESSION.running:
        return _err("No live session. Call start first.")
    count = max(1, min(count, 50))
    js = f"""async () => {{
        const fn = (typeof root !== 'undefined') ? root.dynamicImport : undefined;
        if (typeof fn !== 'function')
            return {{ok:false, error:'root.dynamicImport missing: add '
                + 'dynamicImport = {{import:dynamic-import-plugin}} to lists pane, save, refresh'}};
        const g = await fn({json.dumps(name)});
        let node = g[{json.dumps(list_name)}];
        if (node === undefined && {json.dumps(list_name)} === 'output') node = g;
        if (node === undefined)
            return {{ok:false, error:'no list ' + {json.dumps(list_name)},
                    lists_total: Object.keys(g).length,
                    lists: Object.keys(g).slice(0, 20)}};
        const results = [];
        for (let i = 0; i < {count}; i++) results.push(String(node));
        return {{ok:true, generator:{json.dumps(name)},
                list:{json.dumps(list_name)}, results}};
    }}"""
    result = await SESSION.evaluate(js, frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def generator_stats(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')]) -> str:
    """Public stats for one generator, browser-free: view count, last edit time, $meta title/description/tags/image, publicId, imports/dependencies, is_private, collab_edit_enabled, save_count, src_files. No live session or plugin import needed. Use to check if a generator exists, how active it is, or whether remote changed since pull. Not recent_generators (the recently-updated feed); not workspace_status (local disk state)."""
    try:
        data = await API.generator_stats(name)
        if not data.get("ok"):
            return _err(data.get("error") or "not found", name=name)
        meta = await API.page_data_meta(name)
        if meta.get("ok"):
            data.update({k: v for k, v in meta.items() if k != "ok"})
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def recent_generators(limit: Annotated[int, Field(description='Max results to return, 1-100')] = 20, query: Annotated[str, Field(description='Filter: substring match on name, title, description, or tags')] = "", min_views: Annotated[int, Field(description='Filter: minimum view count')] = 0) -> str:
    """Recently updated public generators on Perchance (the perchance.org/generators feed, roughly the last 9 hours, ~450 entries), newest first with views, last edit time, title, description, tags. Browser-free, no session needed. Filter with query (name/title/description/tags) and min_views to find active projects or check if a name/topic is taken. Not generator_stats (one generator by name); not pull (copies source)."""
    try:
        data = await API.recent_generators()
        if not data.get("ok"):
            return _err(data.get("error") or "recent list unavailable")
        gens = data["generators"]
        q = query.strip().lower()
        out = []
        for g in gens:
            if (g.get("views") or 0) < min_views:
                continue
            meta = g.get("metaData") or {}
            if q:
                hay = " ".join([g.get("name") or "", meta.get("title") or "",
                                meta.get("description") or "", " ".join(meta.get("tags") or [])]).lower()
                if q not in hay:
                    continue
            out.append({"name": g.get("name"), "views": g.get("views"),
                        "last_edit_ago_s": round((g.get("lastEditTime_ago") or 0) / 1000),
                        "title": meta.get("title"), "tags": meta.get("tags") or [],
                        "description": (meta.get("description") or "")[:200]})
            if len(out) >= max(1, min(limit, 100)):
                break
        return _ok(total_in_feed=len(gens), returned=len(out), generators=out)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def community_posts(limit: Annotated[int, Field(description='Max posts to return, 1-50')] = 10) -> str:
    """Recent Perchance community forum posts (title + age), browser-free. Use to see what the community is discussing, feature requests, or platform issues before building. Titles only, no body or author. Not recent_generators (generator feed); not comments_embed (comments on one generator)."""
    try:
        data = await API.community_posts()
        if not data.get("ok"):
            return _err(data.get("error") or "community data unavailable")
        posts = [{"title": p.get("title"), "age_hours": round((p.get("secondsAgo") or 0) / 3600, 1)}
                 for p in (data.get("posts") or [])[:max(1, min(limit, 50))]]
        return _ok(returned=len(posts), posts=posts)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def generator_screenshot(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], path: Annotated[str, Field(description='Local path to save the JPEG; empty = workspace <name>/screenshot.jpg')] = "") -> str:
    """Download a generator's public screenshot (the og:image Perchance serves for shared links) as a JPEG, browser-free. Use to see what a generator looks like without opening it, or to check its share preview image. Screenshot may lag recent edits. Not shot (live session screenshot of the open preview); not dynamic_meta (share title/description)."""
    try:
        data = await API.generator_screenshot(name)
        if not data.get("ok"):
            return _err(data.get("error") or "no screenshot", name=name)
        raw = data["bytes"]
        dest = _safe_upload_path(path) if path else _gen_dir(name) / "screenshot.jpg"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        return _ok(name=name, path=str(dest), bytes=len(raw),
                   sha256=hashlib.sha256(raw).hexdigest(), content_type=data.get("content_type"))
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def ops_report(top: Annotated[int, Field(description='How many top generators by views to include stats for, 1-20')] = 5) -> str:
    """Live-ops report for your whole account in one call: every generator you own ranked by views, stats for the top ones, workspace staleness, and recent community posts. Requires start first (account list comes from the signed-in session). Use as a morning check on what you shipped: what is getting views, what drifted from your workspace, what the community is discussing. Not list_my_generators (raw account list); not generator_stats (one generator); not stale_check (workspace only)."""
    try:
        mine = json.loads(await list_my_generators())
        if not mine.get("ok", True) and mine.get("error"):
            return json.dumps(mine, ensure_ascii=False, indent=2)
        gens = mine.get("generators") or mine.get("items") or []
        gens = sorted(gens, key=lambda g: g.get("views") or 0, reverse=True)
        top_stats = []
        for g in gens[:max(1, min(top, 20))]:
            try:
                st = json.loads(await generator_stats(g.get("name") or ""))
            except Exception as e:
                st = {"error": str(e)}
            top_stats.append({"name": g.get("name"), "views": g.get("views"),
                              "isPrivate": g.get("isPrivate"), "stats": st})
        try:
            stale = json.loads(await stale_check())
        except Exception as e:
            stale = {"error": str(e)}
        try:
            community = json.loads(await community_posts(5))
        except Exception as e:
            community = {"error": str(e)}
        return _ok(total_generators=len(gens),
                   total_views=sum(g.get("views") or 0 for g in gens),
                   private=sum(1 for g in gens if g.get("isPrivate")),
                   top=top_stats,
                   all_names=[g.get("name") for g in gens],
                   stale=stale, community=community)
    except Exception as e:
        return _err(str(e))

def _load_test_suite(name, suite):
    """Shared suite validation: containment, JSON, schema, types, limits. Returns (data, base, error)."""
    base=WORKSPACE.gen_dir(name).resolve()
    f=(base/suite).resolve()
    if base not in f.parents: return None,base,"suite path escapes workspace"
    if not f.exists(): return None,base,f"suite not found: {suite}"
    try: data=json.loads(f.read_text())
    except Exception as e: return None,base,f"suite JSON invalid: {e}"
    if not isinstance(data,dict) or data.get("schema_version")!=1: return None,base,"unsupported schema_version, need 1"
    defaults=data.get("defaults") or {}
    if not isinstance(defaults,dict): return None,base,"defaults must be object"
    tmo=defaults.get("timeout_ms",5000)
    if not isinstance(tmo,int) or isinstance(tmo,bool) or not (100<=tmo<=10000): return None,base,"timeout_ms must be int 100..10000"
    tests=data.get("tests")
    if not isinstance(tests,list) or not tests or len(tests)>25: return None,base,"tests must be list of 1..25"
    ACTIONS={"click","fill","select","press","wait_for"}
    ASSERTS={"visible","hidden","text_contains","text_equals","count","attribute_equals","url_contains","no_console_errors"}
    for t in tests:
        if not isinstance(t,dict): return None,base,f"test must be object: {t!r:.80}"
        steps=t.get("steps") or []; asserts=t.get("assert") or []
        if not isinstance(steps,list) or not isinstance(asserts,list): return None,base,"steps/assert must be lists"
        if len(steps)>50 or len(asserts)>100: return None,base,f"test {t.get('name')} exceeds limits"
        for st in steps:
            if not isinstance(st,dict) or st.get("action") not in ACTIONS or not isinstance(st.get("selector"),str): return None,base,f"bad step {st!r:.80}"
        for a in asserts:
            if not isinstance(a,dict) or a.get("type") not in ASSERTS: return None,base,f"bad assertion {a!r:.80}"
            if a["type"] not in ("url_contains","no_console_errors") and not isinstance(a.get("selector"),str): return None,base,f"assertion needs selector {a!r:.80}"
    return data,base,None


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def generator_test(name: Annotated[str, Field(description='Generator name; must match the running session')], suite: Annotated[str, Field(description='Suite path under workspace <name>/, e.g. tests/smoke.json')] = "tests/smoke.json", viewport: Annotated[str, Field(description='Optional WxH override, e.g. 390x844')] = "", screenshot_on_failure: Annotated[bool, Field(description='Capture preview screenshot per failed test')] = True) -> str:
    """Run deterministic JSON regression tests against the live preview frame. Requires start(name).
    Suite schema_version 1 in workspace <name>/tests/*.json: defaults {timeout_ms, viewport{width,height}},
    tests[{name, steps[], assert[]}]. Actions: click/fill/select/press/wait_for (preview only).
    Assertions: [STRIPPED 94 bytes].
    No arbitrary JS; works with PERCH_ALLOW_EVAL unset. Not eval_js, not shot."""
    data,base,err=_load_test_suite(name,suite)
    if err: return _err(err)
    tests=data["tests"]
    if not SESSION.running: return _err("no active session; call start first")
    if getattr(SESSION,"generator_name",None)!=name: return _err(f"session is on {SESSION.generator_name}, not {name}")
    for _ in range(50):
        if SESSION._preview_frame() is not None: break
        await asyncio.sleep(0.2)
    if SESSION._preview_frame() is None: return _err("no preview frame after 10s; refusing editor-page fallback")
    defaults=data.get("defaults") or {}
    timeout=min(max(int(defaults.get("timeout_ms",5000)) if str(defaults.get("timeout_ms",5000)).lstrip("-").isdigit() else 5000,100),10000) if isinstance(defaults,dict) else 5000
    vp=None
    if viewport:
        m=re.fullmatch(r"(\d+)x(\d+)",viewport.strip())
        if not m: return _err("viewport must be WxH")
        vp=(int(m.group(1)),int(m.group(2)))
    elif isinstance(defaults.get("viewport"),dict):
        vp=(int(defaults["viewport"].get("width",0) or 0),int(defaults["viewport"].get("height",0) or 0)) if str(defaults["viewport"].get("width","")).isdigit() and str(defaults["viewport"].get("height","")).isdigit() else None
    if vp and (vp[0]>2560 or vp[1]>1600 or vp[0]<50 or vp[1]<50): return _err("viewport out of range")
    prev_vp=SESSION._page.viewport_size if SESSION._page else None
    t_start=time.time(); results=[]
    try:
        if vp: await SESSION.set_viewport(*vp); await asyncio.sleep(0.5)
        for t in tests:
            t0=time.time(); cerr0=sum(1 for c in SESSION.console_log if c.get("type")=="error")+len(SESSION.page_errors)
            failure=None
            try:
                for st in t.get("steps") or []:
                    if time.time()-t_start>60: raise RuntimeError('suite deadline 60s exceeded')
                    act,sel=st["action"],st["selector"]
                    if act=="click": r=await SESSION.preview_click(sel,timeout)
                    elif act=="fill": r=await SESSION.preview_fill(sel,st.get("value",""),timeout)
                    elif act=="select": r=await SESSION.preview_select(sel,st.get("value",""),timeout)
                    elif act=="press": r=await SESSION.preview_press(sel,st.get("key","Enter"),timeout)
                    else: r=await SESSION.preview_wait_for(sel,st.get("state","visible"),timeout)
                    if not r.get("ok"): raise RuntimeError(r.get("error","action failed"))
                for a in t.get("assert") or []:
                    typ=a["type"]; sel=a.get("selector"); exp=a.get("value"); actual=None; ok=False
                    if typ=="no_console_errors":
                        actual=sum(1 for c in SESSION.console_log if c.get("type")=="error")+len(SESSION.page_errors)-cerr0
                        ok=actual==0; exp=0
                    elif typ=="url_contains":
                        rd=await SESSION.preview_read(); actual=rd.get("url"); ok=bool(actual and str(exp) in actual)
                    else:
                        rd=await SESSION.preview_read(sel,a.get("attribute"))
                        if typ=="visible": actual=rd.get("visible"); ok=bool(actual); exp=True
                        elif typ=="hidden": actual=rd.get("visible"); ok=not actual; exp=False
                        elif typ=="count": actual=rd.get("count"); ok=actual==exp
                        elif typ=="text_contains": actual=(rd.get("text") or "")[:200]; ok=str(exp) in (rd.get("text") or "")
                        elif typ=="text_equals":
                            actual=" ".join((rd.get("text") or "").split())[:200]
                            ok=actual==" ".join(str(exp).split())
                        elif typ=="attribute_equals": actual=rd.get("attribute"); ok=actual==exp
                    if not ok:
                        failure={"type":typ,"selector":sel,"expected":exp,"actual":actual}; break
            except Exception as e:
                failure={"type":"action_error","actual":str(e)[:500]}
            entry={"name":t.get("name","unnamed"),"ok":failure is None,"duration_ms":int((time.time()-t0)*1000)}
            if failure:
                entry["failure"]=failure
                if screenshot_on_failure:
                    out=base/"tests"/f"fail-{re.sub(r'[^A-Za-z0-9_-]','_',str(entry['name']))}.png"
                    out.parent.mkdir(parents=True,exist_ok=True)
                    sr=await SESSION.screenshot(path=str(out),what="preview")
                    if sr.get("ok"): entry["screenshot"]=str(out)
            results.append(entry)
            if time.time()-t_start>60: break
    finally:
        if vp and prev_vp: await SESSION.set_viewport(prev_vp["width"],prev_vp["height"])
    passed=sum(1 for r in results if r["ok"])
    return json.dumps({"ok":passed==len(tests),"generator":name,"suite":suite,"passed":passed,"failed":len(results)-passed,"total":len(tests),"tests":results},ensure_ascii=False,indent=2)



@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def generator_check(name: Annotated[str, Field(description='Existing generator name; session must be on it for runtime stages')], run_tests: Annotated[bool, Field(description='Run generator_test suite')] = True, test_suite: Annotated[str, Field(description='Suite path under workspace <name>/')] = "tests/smoke.json", include_screenshot: Annotated[bool, Field(description='Capture desktop+mobile preview screenshots; failure fails the check')] = True, allow_local_changed: Annotated[bool, Field(description='Release prepare only: local-changed vs baseline does not fail; all other divergence does')] = False) -> str:
    """Pre-publish readiness gate for an existing generator. Remote read-only: never creates/writes/pushes/saves.
    ok:true means every required readiness condition passed, not merely that diagnostics ran.
    Stages: workspace, stale/divergence, DSL analysis, publish audit, refresh+tests, screenshots.
    Each stage carries strict passed derived from its findings. Writes only local report/shots.
    Not factory_ship (creates new), not generator_test alone (runtime only)."""
    BAD_STALE={"both-changed","remote-changed","local-changed","diverged-no-baseline","remote-unreachable"}
    def strings(o):
        if isinstance(o,str): yield o
        elif isinstance(o,dict):
            for v in o.values(): yield from strings(v)
        elif isinstance(o,list):
            for v in o: yield from strings(v)
    def audit_blocked(r):
        if any(isinstance(c,dict) and c.get("status")=="fail" and c.get("id") in ("no_secrets","gate_if_adult") for c in (r.get("checks") or [])): return True  # meta/todo/log fails reported, not blocking
        if r.get("passed") is False or r.get("ready") is False: return True
        for k in ("blocking","blockers","critical","errors"):
            v=r.get(k)
            if isinstance(v,(int,float)) and v>0: return True
            if isinstance(v,list) and v: return True
        for k in ("issues","findings","problems","warnings"):
            v=r.get(k)
            if isinstance(v,list):
                for it in v:
                    if isinstance(it,dict) and str(it.get("severity","")).lower() in ("critical","high","error","blocking","blocker"): return True
        return False
    stages={}
    async def stage(key, coro, findings_ok=None):
        try:
            r=json.loads(await coro)
            if not isinstance(r,dict): r={"ok":False,"error":"non-object result","raw":str(r)[:300]}
        except Exception as e:
            r={"ok":False,"error":str(e)[:500]}
        passed = r.get("ok") is True
        if passed and findings_ok is not None:
            try: passed = bool(findings_ok(r))
            except Exception as e: r["findings_error"]=str(e)[:300]; passed=False
        r["passed"]=passed; stages[key]=r
        return passed
    oks=[]
    oks.append(await stage("workspace", workspace_status(name)))
    oks.append(await stage("stale", stale_check(name),
        lambda r: not ((BAD_STALE-({"local-changed"} if allow_local_changed else set())) & set(strings(r)))))
    oks.append(await stage("analyze", analyze_lists(name),
        lambda r: not (isinstance(r.get("errors"),list) and r["errors"])))
    oks.append(await stage("audit", audit_publish(name),
        lambda r: not audit_blocked(r)))
    if run_tests:
        _d,_b,_e=_load_test_suite(name,test_suite)
        if _e:
            stages["tests"]={"ok":False,"passed":False,"error":_e}; oks.append(False)
        elif not SESSION.running or getattr(SESSION,"generator_name",None)!=name:
            stages["tests"]={"ok":False,"passed":False,"error":f"session not on {name}"}; oks.append(False)
        else:
            refresh_ok=await stage("refresh", refresh("rebuild"))
            ready=False
            if refresh_ok:
                _stable=0
                for _i in range(40):
                    fr=SESSION._preview_frame()
                    if fr is not None and not fr.is_detached():
                        _stable+=1
                        if _stable>=6: ready=True; break
                    else:
                        _stable=0
                    await asyncio.sleep(0.5)
            stages["preview_ready"]={"ok":ready,"passed":ready}
            if refresh_ok and ready:
                oks.append(await stage("tests", generator_test(name,test_suite)))
            else:
                stages["tests"]={"ok":False,"passed":False,"error":"refresh failed or preview not ready"}; oks.append(False)
    if include_screenshot:
        if not SESSION.running or getattr(SESSION,"generator_name",None)!=name:
            stages["screenshots"]={"ok":False,"passed":False,"error":f"session not on {name}; requested screenshots not captured"}
            oks.append(False)
        else:
            shots={}; prev=SESSION._page.viewport_size if SESSION._page else None; shot_ok=True
            try:
                for label,(w,h) in (("desktop",(1280,800)),("mobile",(390,844))):
                    await SESSION.set_viewport(w,h); await asyncio.sleep(0.6)
                    out=WORKSPACE.gen_dir(name)/"check-shots"/f"{label}.png"
                    out.parent.mkdir(parents=True,exist_ok=True)
                    r=await SESSION.screenshot(path=str(out),what="preview")
                    if isinstance(r,dict) and r.get("ok") is True: shots[label]=str(out)
                    else: shots[label]=r; shot_ok=False
            except Exception as e:
                shots["error"]=str(e)[:500]; shot_ok=False
            finally:
                if prev: await SESSION.set_viewport(prev["width"],prev["height"])
            shots["ok"]=shot_ok; shots["passed"]=shot_ok
            stages["screenshots"]=shots; oks.append(shot_ok)
    report={"ok":all(oks),"generator":name,"stages":stages,"report_saved":False}
    try:
        out=WORKSPACE.gen_dir(name)/"check-report.json"
        out.parent.mkdir(parents=True,exist_ok=True)
        out.write_text(json.dumps({**report,"report_path":str(out),"report_saved":True},indent=2,default=str))
        report["report_path"]=str(out); report["report_saved"]=True
    except Exception as e:
        report["report_error"]=str(e)[:500]; report["ok"]=False
    return json.dumps(report,ensure_ascii=False,indent=2,default=str)


_RELEASE_TOKENS={}
def _sha(b): return hashlib.sha256(b).hexdigest()
def _local_hashes(name):
    gen=WORKSPACE.gen_dir(name); out={}; links=[]
    for rel in ("main.pjs","index.html"):
        f=gen/rel
        if f.is_symlink(): links.append(rel)
        elif f.is_file(): out[rel]=_sha(f.read_bytes())
    src=gen/"src"
    if src.is_dir():
        for f in sorted(src.rglob("*")):
            if f.is_symlink(): links.append("src/"+f.relative_to(src).as_posix())
            elif f.is_file(): out["src/"+f.relative_to(src).as_posix()]=_sha(f.read_bytes())
    if links: raise ValueError(f"symlinks in workspace, release refused: {links}")
    return out
async def _remote_state(name):
    """Full remote content+hashes, browser-free, strict shapes. (files, hashes, version, error)"""
    remote=await API.fetch_generator(name)
    if not isinstance(remote,dict) or remote.get("ok") is not True:
        return None,None,None,f"fetch_generator failed: {str(remote)[:200]}"
    if not isinstance(remote.get("modelText"),str) or not isinstance(remote.get("outputTemplate"),str):
        return None,None,None,"fetch_generator panes not strings"
    files={"main.pjs":remote["modelText"].encode(),"index.html":remote["outputTemplate"].encode()}
    m=await API._fetch_src_manifest(name)
    if not isinstance(m,dict) or m.get("ok") is not True or not isinstance(m.get("manifest"),dict):
        return None,None,None,f"src manifest failed/malformed: {str(m)[:200]}"
    for path in sorted(m["manifest"].keys()):
        if not isinstance(path,str) or path.startswith("/") or ".." in path.split("/") or chr(92) in path:
            return None,None,None,f"malformed src path in manifest: {path!r}"
        r=await API.fetch_src_file(name,path)
        if not isinstance(r,dict) or r.get("ok") is not True:
            return None,None,None,f"src fetch failed {path}: {str(r)[:200]}"
        import base64 as _b64
        files["src/"+path]=_b64.b64decode(r["content_b64"]) if r.get("binary") else (r.get("content") or "").encode()
    return files,{k:_sha(v) for k,v in files.items()},m.get("version"),None

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def generator_release_prepare(name: Annotated[str, Field(description='Existing generator; session must be on it')], test_suite: Annotated[str, Field(description='Suite path under workspace <name>/')] = "tests/smoke.json", visual: Annotated[bool, Field(description='True: screenshots mandatory. False: explicit non-visual classification, recorded')] = True, delete_remote_only: Annotated[bool, Field(description='Explicitly approve deleting remote-only src files listed in result; default refuse prepare')] = False) -> str:
    """Guarded release stage 1: fresh strict generator_check (tests mandatory, screenshots if visual),
    full remote snapshot, one-time 10-min in-memory token bound to exact local+remote hashes, check artifact, deletion set.
    Refuses on remote-only src unless delete_remote_only. Publishes nothing. Not push_all, not generator_check alone."""
    # check unlocked: its stages take _push_lock via _serialize_workspace.
    # Bind by hashing local before check and re-verifying under lock after.
    try: pre_local=_local_hashes(name)
    except ValueError as e: return _err(str(e))
    if "main.pjs" not in pre_local or "index.html" not in pre_local:
        return _err("local workspace missing main.pjs/index.html; pull first")
    if SESSION.generator_name!=name:
        return _err(f"session not on {name}; start it first")
    epoch=_SESSION_EPOCH[0]
    check=json.loads(await generator_check(name,run_tests=True,test_suite=test_suite,
                                           include_screenshot=visual,allow_local_changed=True))
    if check.get("ok") is not True: return _err("generator_check failed; release refused",check=check)
    async with _SESSION_LOCK, _push_lock(name):
        if SESSION.generator_name!=name or _SESSION_EPOCH[0]!=epoch:
            return _err("session switched/restarted during check; prepare again")
        try: local=_local_hashes(name)
        except ValueError as e: return _err(str(e))
        if local!=pre_local:
            return _err("local content changed during check; prepare again")
        files,remote_hashes,version,err=await _remote_state(name)
        if err: return _err(err)
        _f2,hashes2,version2,err=await _remote_state(name)
        if err: return _err(err)
        if hashes2!=remote_hashes or json.dumps(version,sort_keys=True,default=str)!=json.dumps(version2,sort_keys=True,default=str):
            return _err("remote changed during snapshot (double-read mismatch); prepare again")
        remote_only=sorted(set(remote_hashes)-set(local))
        if remote_only and not delete_remote_only:
            return _err("remote-only src files present; pull/reconcile or prepare with delete_remote_only=true",
                        remote_only=remote_only)
        report_path=check.get("report_path")
        if not report_path or not Path(report_path).is_file():
            return _err("check report artifact missing; release refused")
        report_bytes=Path(report_path).read_bytes()
        release_id=time.strftime("%Y%m%d-%H%M%S")+"-"+secrets.token_hex(3)
        snap=WORKSPACE.gen_dir(name)/"releases"/release_id
        try:
            for rel,data in files.items():
                dest=(snap/"remote"/rel).resolve()
                if snap.resolve() not in dest.parents: return _err(f"unsafe snapshot path {rel}")
                dest.parent.mkdir(parents=True,exist_ok=True); dest.write_bytes(data)
                if _sha(dest.read_bytes())!=remote_hashes[rel]: return _err(f"snapshot verify failed {rel}")
            snap.mkdir(parents=True,exist_ok=True)
            (snap/"check-report.json").write_bytes(report_bytes)
            gen=WORKSPACE.gen_dir(name)
            for rel,h in local.items():
                data=(gen/rel).read_bytes()
                if _sha(data)!=h: return _err(f"local {rel} changed while staging; prepare again")
                dest=(snap/"local"/rel).resolve()
                if snap.resolve() not in dest.parents: return _err(f"unsafe staged path {rel}")
                dest.parent.mkdir(parents=True,exist_ok=True); dest.write_bytes(data)
                if _sha(dest.read_bytes())!=h: return _err(f"staged verify failed {rel}")
            shot_hashes={}
            shots=(check.get("stages") or {}).get("screenshots") or {}
            for label in ("desktop","mobile"):
                sp=shots.get(label)
                if isinstance(sp,str) and Path(sp).is_file():
                    data=Path(sp).read_bytes()
                    (snap/"shots").mkdir(parents=True,exist_ok=True)
                    (snap/"shots"/f"{label}.png").write_bytes(data)
                    shot_hashes[label]=_sha(data)
                elif visual:
                    return _err(f"visual release but {label} screenshot evidence missing; prepare again")
            record={"release_id":release_id,"generator":name,"state":"prepared","visual":visual,
                    "prepared_at":time.time(),"remote_version":version,"session_epoch":epoch,
                    "local_hashes":local,"remote_hashes":remote_hashes,
                    "delete_remote_only":bool(delete_remote_only and remote_only),
                    "deletion_set":remote_only if delete_remote_only else [],
                    "check_sha256":_sha(report_bytes),"screenshot_hashes":shot_hashes}
            (snap/"release.json").write_text(json.dumps(record,indent=2,default=str))
        except Exception as e:
            return _err(f"snapshot failed: {e}")
        token=secrets.token_urlsafe(32)
        _RELEASE_TOKENS[token]={**record,"expires_at":time.time()+600}
        changed=sorted(k for k in set(local)|set(remote_hashes) if local.get(k)!=remote_hashes.get(k))
        return json.dumps({"ok":True,"release_id":release_id,"generator":name,"token":token,
                           "expires_in_s":600,"snapshot":str(snap),"visual":visual,
                           "changed_files":changed,"deletion_set":record["deletion_set"],
                           "local_only":sorted(set(local)-set(remote_hashes)),
                           "next":"review changed_files/deletion_set, then generator_release_confirm(token)"},
                          ensure_ascii=False,indent=2)

async def _release_revalidate(token):
    """Consume token; recompute local+remote+check artifact. (record, error). Any drift invalidates."""
    rec=_RELEASE_TOKENS.pop(token,None)
    if rec is None: return None,None,"unknown or already-used token; prepare again"
    if time.time()>rec["expires_at"]: return None,None,"token expired; prepare again"
    try: local=_local_hashes(rec["generator"])
    except ValueError as e: return None,None,str(e)
    if local!=rec["local_hashes"]:
        return None,None,"local content changed since prepare; token invalidated, prepare again"
    snap=WORKSPACE.gen_dir(rec["generator"])/"releases"/rec["release_id"]
    rep=snap/"check-report.json"
    if not rep.is_file() or _sha(rep.read_bytes())!=rec["check_sha256"]:
        return None,None,"check report artifact changed/missing; token invalidated, prepare again"
    payload={}
    for rel,h in rec["local_hashes"].items():
        f=snap/"local"/rel
        if f.is_symlink() or not f.is_file() or _sha(f.read_bytes())!=h:
            return None,None,f"staged payload {rel} changed/missing; token invalidated, prepare again"
        payload[rel]=f.read_bytes()
    for label,h in (rec.get("screenshot_hashes") or {}).items():
        f=snap/"shots"/f"{label}.png"
        if not f.is_file() or _sha(f.read_bytes())!=h:
            return None,None,f"screenshot evidence {label} changed/missing; token invalidated, prepare again"
    _f,remote_hashes,_v,err=await _remote_state(rec["generator"])
    if err: return None,None,f"remote revalidation failed: {err}"
    if remote_hashes!=rec["remote_hashes"]:
        return None,None,"remote content changed since prepare; token invalidated, prepare again"
    return rec,payload,None

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def generator_release_confirm(token: Annotated[str, Field(description='One-time token from generator_release_prepare')], rollback_on_failure: Annotated[bool, Field(description='Opt-in: on verification failure with known partial remote state, restore pre-release snapshot and verify original hashes')] = False) -> str:
    """Guarded release stage 2: consume token, revalidate exact hashes under lock, publish via push_all pipeline
    (delete only the bound deletion set), poll remote until hashes match prepared local content.
    Rollback only if rollback_on_failure and final remote is known partial state (neither expected nor original); restores snapshot, deletes release-added src, verifies original hashes. Not push_all (unbound)."""
    peek=_RELEASE_TOKENS.get(token)
    if peek is None: return _err("unknown or already-used token; prepare again")
    name=peek["generator"]
    async with _SESSION_LOCK, _push_lock(name):
        rec,payload,err=await _release_revalidate(token)
        if err: return _err(err)
        snap=WORKSPACE.gen_dir(name)/"releases"/rec["release_id"]
        def record(state,**kw):
            rec.update({"state":state,**kw})
            try:
                tmp=snap/"release.json.tmp"
                with open(tmp,"w") as fh:
                    fh.write(json.dumps(
                        {k:v for k,v in rec.items() if k!="expires_at"},indent=2,default=str))
                    fh.flush(); os.fsync(fh.fileno())
                tmp.replace(snap/"release.json")
                dfd=os.open(snap,os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
                return True
            except Exception:
                return False
        if _is_dirty(name):
            _p=record("refused_dirty_draft",error=_dirty_msg(name))
            return _err(f"draft dirty ({_dirty_msg(name)}); reconcile, then prepare again",release_id=rec["release_id"],record_persisted=_p)
        if rec.get("session_epoch") is not None and _SESSION_EPOCH[0]!=rec["session_epoch"]:
            _p=record("refused_epoch_changed")
            return _err("session/page changed since prepare; prepare again",release_id=rec["release_id"],record_persisted=_p)
        if SESSION.generator_name!=name:
            _p=record("refused_no_session")
            return _err(f"session not on {name}; start it, then prepare again",release_id=rec["release_id"],record_persisted=_p)
        try:
            push=json.loads(await _push_all_impl(name,False,rec["delete_remote_only"],False,False,
                                                 payload=payload,delete_allowlist=rec["deletion_set"]))
            expected=rec["local_hashes"]; final=None; ferr=None
            for _ in range(15):
                _f,final,_v,ferr=await _remote_state(name)
                if ferr is None and final==expected:
                    _f2,final2,_v2,ferr2=await _remote_state(name)  # stable double-read
                    if ferr2 is None and final2==expected and json.dumps(_v,sort_keys=True,default=str)==json.dumps(_v2,sort_keys=True,default=str):
                        break
                    final,ferr=final2,ferr2
                await asyncio.sleep(2)
        except Exception as e:
            _p=record("outcome_unknown",error=f"{type(e).__name__}: {e}"[:500],
                      snapshot_available=True,rollback_available=True,rollback_performed=False,
                      confirmed_at=time.time())
            return _err("publish/verify raised; remote state unknown, inspect before retrying",
                        release_status="outcome_unknown" if _p else "outcome_unknown_record_persist_failed",
                        release_id=rec["release_id"],record_persisted=_p,
                        snapshot_available=True,rollback_available=True)
        verified = ferr is None and final==expected
        state="verified" if (verified and push.get("ok") is True) else "verification_failed"
        rb={"rollback_performed":False,"rollback_ok":None,"rollback_error":None}
        if state=="verification_failed" and rollback_on_failure:
            if ferr is not None or final is None:
                rb["rollback_error"]="final remote unknown; rollback refused, inspect first"
            elif final==rec["remote_hashes"]:
                rb["rollback_error"]="remote already at original hashes; nothing to roll back"
            elif final==expected:
                rb["rollback_error"]="remote matches expected but push not ok; rollback refused, inspect first"
            else:
                try:
                    rp={}
                    for rel,h in rec["remote_hashes"].items():
                        f=snap/"remote"/rel
                        if f.is_symlink() or not f.is_file() or _sha(f.read_bytes())!=h:
                            raise ValueError(f"snapshot {rel} changed/missing; rollback refused")
                        rp[rel]=f.read_bytes()
                    added=sorted(k for k in set(rec["local_hashes"])-set(rec["remote_hashes"]) if k.startswith("src/"))
                    rb["rollback_performed"]=True
                    rpush=json.loads(await _push_all_impl(name,False,bool(added),False,False,payload=rp,delete_allowlist=added))
                    rfinal=None; rerr=None
                    for _ in range(15):
                        _f,rfinal,_v,rerr=await _remote_state(name)
                        if rerr is None and rfinal==rec["remote_hashes"]:
                            _f2,rf2,_v2,re2=await _remote_state(name)
                            if re2 is None and rf2==rec["remote_hashes"]: break
                            rfinal,rerr=rf2,re2
                        await asyncio.sleep(2)
                    rb["rollback_ok"]=bool(rpush.get("ok") is True and rerr is None and rfinal==rec["remote_hashes"])
                    rb["rollback_push"]=rpush; rb["rollback_final_hashes"]=rfinal; rb["rollback_verify_error"]=rerr
                    state="rolled_back" if rb["rollback_ok"] else "rollback_failed"
                    final=rfinal
                except Exception as e:
                    rb["rollback_ok"]=False; rb["rollback_error"]=f"{type(e).__name__}: {e}"[:500]
                    if rb["rollback_performed"]: state="rollback_failed"
        persisted=record(state,push_ok=push.get("ok"),remote_matches=verified,
               final_remote_hashes=final,verify_error=ferr,
               snapshot_available=True,rollback_available=True,rollback_requested=bool(rollback_on_failure),
               confirmed_at=time.time(),**rb)
        if not persisted:
            state=state+"_record_persist_failed"
        return json.dumps({"ok":state=="verified","release_status":state,"release_id":rec["release_id"],
                           "generator":name,"push":push,"remote_matches":verified,
                           "record_persisted":persisted,
                           "snapshot_available":True,"rollback_available":True,"rollback_requested":bool(rollback_on_failure),**rb,
                           "snapshot":str(snap)},ensure_ascii=False,indent=2,default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def generator_release_status(name: Annotated[str, Field(description='Generator name')] = "") -> str:
    """Release history: local release records/snapshots under workspace <name>/releases/, plus pending prepared tokens (expiry only, never token values). Read-only."""
    names=[name] if name else WORKSPACE.list_generators()
    out={}
    for n in names:
        rel_dir=WORKSPACE.gen_dir(n)/"releases"; recs=[]
        if rel_dir.is_dir():
            for d in sorted(rel_dir.iterdir()):
                f=d/"release.json"
                if f.is_file():
                    try:
                        r=json.loads(f.read_text())
                        recs.append({k:r.get(k) for k in ("release_id","state","visual","prepared_at","check_report")})
                    except Exception: recs.append({"release_id":d.name,"state":"unreadable"})
        if recs: out[n]=recs
    pending=[{"generator":r["generator"],"release_id":r["release_id"],
              "expires_in_s":max(0,int(r["expires_at"]-time.time()))} for r in _RELEASE_TOKENS.values()]
    return json.dumps({"ok":True,"releases":out,"pending":pending},ensure_ascii=False,indent=2)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def factory_ship(name: Annotated[str, Field(description='New generator name to create and ship')],
                       model: Annotated[str, Field(description='Full main.pjs DSL content; empty keeps template/blank model')] = "",
                       output: Annotated[str, Field(description='Full index.html content; empty keeps template/blank output')] = "",
                       template: Annotated[str, Field(description='Optional template generator to start from; empty = blank')] = "", run_tests: Annotated[bool, Field(description='Deprecated: tests run inside generator_release_prepare; factory_ship no longer publishes')] = False, test_suite: Annotated[str, Field(description='Suite path under workspace <name>/')] = "tests/smoke.json") -> str:
    """Factory staging: create a generator and write model/output panes locally, audit, then STOP. Publishes nothing; publish only via generator_release_prepare + generator_release_confirm with its token. Requires start first (signed-in session). Returns a ship report with each stage result. Creates a NEW generator; for editing an existing one use write_local + push_all. Not create_generator alone (no content, no verify); not duplicate_generator (copies saved state)."""
    stages={}
    try:
        if run_tests:
            _d,_b,_e=_load_test_suite(name,test_suite)
            if _e: return _err(f"test suite invalid before create: {_e}", stages=stages)
        stages["create"]=json.loads(await create_generator(name, template))
        if not stages["create"].get("ok"): return _err("create failed, aborting before any write", stages=stages)
        stages["start"]=json.loads(await start(name)); await asyncio.sleep(5)
        if stages["start"].get("ok") is False: return _err("start failed", stages=stages)
        stages["pull"]=json.loads(await pull(name, force=True))
        if stages["pull"].get("ok") is False: return _err("pull failed", stages=stages)
        if model: stages["write_model"]=json.loads(await write_local(name,"model",model))
        if output: stages["write_output"]=json.loads(await write_local(name,"output",output))
        for _k in ("write_model","write_output"):
            if _k in stages and stages[_k].get("ok") is False: return _err(f"{_k} failed; nothing published", stages=stages)
        stages["audit"]=json.loads(await audit_publish(name))
        _fails=[c for c in stages["audit"].get("checks",[]) if c.get("status")=="fail" and c.get("id") in ("no_secrets","gate_if_adult")]
        if _fails: return _err("publish audit blocking failures; nothing published", blocking=_fails, stages=stages)
        return _ok(name=name, staged=True, published=False, shipped=False,
                   next_step=f"generator_release_prepare(name='{name}') then generator_release_confirm with its token", stages=stages)
    except Exception as e:
        return _err(str(e), stages=stages)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def dynamic_meta(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], params_json: Annotated[str, Field(description='Optional JSON object of URL params the generator reads, e.g. {"char":"luna"}')] = "") -> str:
    """Rendered dynamic $meta for a generator: the title/description/image/robots a shared link with those URL params would show. Browser-free. Use to verify share previews for generators that set dynamic meta from URL params. Not generator_stats (static $meta + views); not audit_publish (local pre-publish checks)."""
    try:
        params = json.loads(params_json) if params_json.strip() else {}
        if not isinstance(params, dict):
            return _err("params_json must be a JSON object")
        data = await API.dynamic_meta(name, params)
        if not data.get("ok"):
            return _err(data.get("error") or "no dynamic meta", name=name)
        return json.dumps(data, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def check_ownership(name: Annotated[str, Field(description='Generator name to check; empty = the generator open in the live session')] = "") -> str:
    """Check whether the account signed into the live browser session owns a generator, using the session's own credentials in-page (token never leaves the browser). Requires a live session (start first) signed into Perchance. Use before push_all/save_live on a generator you may not own, or to confirm which account a session is using. Not generator_stats (public info, no account); not status (session state)."""
    if not SESSION.running:
        return _err("No live session. Call start first.")
    js = f"""async () => {{
        const user = window.app?.store?.data?.user || {{}};
        const gen = {json.dumps(name)} || window.generatorName;
        if (!user.email || !user.sessionToken)
            return {{ok:false, error:'Not signed in in this browser session', generator:gen,
                     owns_open_generator: window.userOwnsThisGenerator ?? null}};
        const r = await fetch('/api/checkGeneratorOwnership', {{method:'POST',
            headers:{{'Content-Type':'application/json'}},
            body: JSON.stringify({{email:user.email, sessionToken:user.sessionToken, generatorName:gen}})}});
        const data = await r.json().catch(() => ({{}}));
        return {{ok:true, generator:gen, account_email_present:!!user.email,
                 owns_open_generator: window.userOwnsThisGenerator ?? null, response:data}};
    }}"""
    result = await SESSION.evaluate(js, frame="page")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

async def _account_call(endpoint, fields_js):
    """POST an account endpoint in-page with session credentials (token never leaves browser)."""
    if not SESSION.running:
        return None, _err("No live session. Call start first.")
    js = f"""async () => {{
        const user = window.app?.store?.data?.user || {{}};
        if (!user.email || !user.sessionToken) return {{ok:false, error:'Not signed in in this browser session'}};
        const r = await fetch({json.dumps(endpoint)}, {{method:'POST', headers:{{'Content-Type':'application/json'}},
            body: JSON.stringify({{email:user.email, sessionToken:user.sessionToken, ...({fields_js})}})}});
        return await r.json().catch(() => ({{status:'http-'+r.status}}));
    }}"""
    result = await SESSION.evaluate(js, frame="page")
    data = result.get("result") if isinstance(result, dict) else None
    if isinstance(data, list):
        data = {"status": "success", "items": data}
    if not isinstance(data, dict):
        return None, _err("Unexpected account response", detail=str(result)[:300])
    return data, None

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def list_my_generators(filter: Annotated[str, Field(description='Optional substring filter on generator name')] = "") -> str:
    """List every generator owned by the account signed into the live session (name, views, isPrivate) plus the folder map. Requires start first. Use to find duplicates, audit the account, or resolve exact names. Not recent_generators (public feed); not workspace_status (local copies only)."""
    data, err = await _account_call("/api/getGeneratorsByUser", "{}")
    if err: return err
    gens = data.get("generators") if isinstance(data.get("generators"),list) else []
    gens=[g for g in gens if isinstance(g,dict)]
    if filter: gens = [g for g in gens if filter.lower() in str(g.get("name") or "").lower()]
    return json.dumps({"ok": data.get("status") == "success", "count": len(gens),
        "generators": gens, "generatorFolderMap": data.get("generatorFolderMap")}, ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def delete_generator(name: Annotated[str, Field(description='Generator name to delete permanently')], force: Annotated[bool, Field(description='Delete even if it has real content (default refuses non-blank generators)')] = False) -> str:
    """Permanently delete an owned generator. Refuses generators with real content unless force=true; blank default-template generators delete directly. Verifies not-found after. Requires start first. Not delete_src_live (one src file); not undoable."""
    if not force:
        data, err = await _account_call("/api/getGeneratorPageData", f"{{generatorName:{json.dumps(name)}}}")
        if err: return err
        gen = data.get("generator") or {}
        if not gen or not (gen.get("name") or gen.get("id")):
            return _err(f"cannot verify {name} is blank (unknown record); refusing", name=name)
        html_len = len(gen.get("outputTemplate") or "")
        model_len = len(gen.get("modelText") or "")
        src = gen.get("srcManifest") or {}
        src_n = len(src.get("files") or src) if isinstance(src, dict) else len(src or [])
        if html_len > 1000 or model_len > 1000 or src_n:
            return _err(f"{name} has real content (output {html_len}B, model {model_len}B, src files {src_n}); pass force=true to delete anyway", name=name)
    data, err = await _account_call("/api/deleteGenerator", f"{{generatorName:{json.dumps(name)}}}")
    if err: return err
    after, _ = await _account_call("/api/getGeneratorPageData", f"{{generatorName:{json.dumps(name)}}}")
    return json.dumps({"ok": data.get("status") == "success" and bool(after) and after.get("status") != "success" and not (after.get("generator") or {}), "name": name,
        "response": data, "after": (after or {}).get("status", "unknown")}, ensure_ascii=False, indent=2)

@mcp.tool()
async def rename_generator(new_name: Annotated[str, Field(description='New name for the generator open in the live session')]) -> str:
    """Rename the generator open in the live session (start it first), then settle the rename server-side. Uses the open generator id + renameRevision, so it cannot rename a generator that is not open. Not fork_generator (copies); name must be free."""
    if not SESSION.running: return _err("No live session. Call start first.")
    js = f"""async () => {{
        const user = window.app?.store?.data?.user || {{}};
        const gen = window.app?.data?.generator || {{}};
        if (!user.sessionToken) return {{status:'not-signed-in'}};
        if (!gen.id) return {{status:'no-open-generator'}};
        const operationId = crypto.randomUUID();
        const editorClientId = localStorage.getItem('perchanceEditorClientId');
        const post = (ep, body) => fetch(ep, {{method:'POST', headers:{{'Content-Type':'application/json'}},
            body: JSON.stringify({{email:user.email, sessionToken:user.sessionToken, ...body}})}}).then(r => r.json()).catch(() => ({{status:'fetch-failed'}}));
        const data = await post('/api/changeGeneratorName', {{currentName:gen.name, newName:{json.dumps(new_name)},
            generatorId:gen.id, expectedRenameRevision:gen.renameRevision, operationId, editorClientId}});
        let settle = null;
        if (data.status === 'success') settle = await post('/api/settleGeneratorRename',
            {{generatorId:gen.id, operationId, expectedRenameRevision:gen.renameRevision}});
        return {{status:data.status, from:gen.name, to:{json.dumps(new_name)}, response:data, settle}};
    }}"""
    result = await SESSION.evaluate(js, frame="page")
    data = result.get("result") if isinstance(result, dict) else result
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


_META_KEYMAP = {"short_title": "shortTitle"}

async def _verify_public_meta(name, fields, tries=8):
    """Poll generator_stats until public metaData matches fields (or tries out)."""
    want = {_META_KEYMAP.get(k, k): v for k, v in fields.items() if v}
    last = {}
    for i in range(tries):
        st = await API.generator_stats(name)
        md = (st.get("metaData") or {}) if isinstance(st, dict) else {}
        mism = {}
        for k, v in want.items():
            if k == "tags":
                got = md.get("tags")
                got_s = ", ".join(got) if isinstance(got, list) else (got or "")
                if got_s and got_s != v: mism[k] = got_s
            elif k in md and md[k] != v:
                mism[k] = md[k]
            elif k not in md and k in ("title", "description", "image"):
                mism[k] = None
        last = {"verified": not mism, "mismatches": mism, "metaData": md,
                "lastEditTime": st.get("lastEditTime") if isinstance(st, dict) else None,
                "attempts": i + 1}
        if not mism: return last
        if i + 1 < tries: await asyncio.sleep(2)
    return last

async def _repair_public_meta(name, fields, force=False):
    """Session open + locked by caller. Verify public meta; re-save, then
    touch-and-revert a marker to force a real save if saveGenerator no-ops."""
    v = await _verify_public_meta(name, fields, tries=4)
    if v["verified"]: return v
    save_res = await EDITOR.save_live()
    v = await _verify_public_meta(name, fields, tries=4)
    v["resave"] = {"server_saved": save_res.get("server_saved"),
                   "save_api": save_res.get("save_api"),
                   "meta_published": save_res.get("meta_published")}
    if v["verified"]: return v
    original = WORKSPACE.read_model(name)
    marker = "\n// perch-meta-sync\n"
    touched = original[:-len(marker)] if original.endswith(marker) else original.rstrip("\n") + marker
    for content in (touched, original):
        WORKSPACE.write_model(name, content)
        async with _push_lock(name):
            pushed = json.loads(await _push_all_impl(name, False, False, True, True, save_even_if_no_work=True))
        v["touch_push_ok"] = pushed.get("ok")
        v2 = await _verify_public_meta(name, fields, tries=4)
        v.update({k: v2[k] for k in ("verified", "mismatches", "metaData", "lastEditTime")})
        if v["verified"] and content == original: break
    if WORKSPACE.read_model(name) != original:
        WORKSPACE.write_model(name, original)
    return v

async def _publish_meta(name, fields, force=False):
    """Start, push panes, save, and verify public meta actually changed."""
    async with _SESSION_LOCK:
        cur = SESSION.generator_name
        if SESSION.running and cur and cur != name and _is_dirty(cur):
            return {"ok": False, "error": f"live session on '{cur}' has unsaved/dirty draft; refusing to navigate away"}
        if not (SESSION.running and cur == name):
            _SESSION_EPOCH[0] += 1
            started = await SESSION.open_generator(name)
            if not started.get("ok"):
                return {"ok": False, "error": "start failed", "start": started}
        async with _push_lock(name):
            if _is_dirty(name) and not force:
                return {"ok": False, "error": f"draft dirty ({_dirty_msg(name)}); reconcile first"}
            pushed = json.loads(await _push_all_impl(name, False, False, force, True, save_even_if_no_work=True))
        if not pushed.get("ok"):
            return {"ok": False, "error": pushed.get("error") or "push failed", "pushed": pushed}
        v = await _repair_public_meta(name, fields, force)
        return {"ok": bool(v["verified"]), "published": bool(v["verified"]),
                "meta_verified": v, "pushed": pushed,
                "snapshot": pushed.get("history_snapshot")}

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def set_meta(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], title: Annotated[str, Field(description='Share/search title; empty keeps current')] = "", short_title: Annotated[str, Field(description='Short title; empty keeps current')] = "", description: Annotated[str, Field(description='Share/search description; empty keeps current')] = "", tags: Annotated[str, Field(description='Comma-separated tags; empty keeps current')] = "", image: Annotated[str, Field(description='Share image URL; empty keeps current')] = "", icon: Annotated[str, Field(description='Icon URL; empty keeps current')] = "", publish: Annotated[bool, Field(description='Also start, push, save, and verify public meta matches; repairs a no-op save automatically')] = False, force: Annotated[bool, Field(description='Force publish push past dirty/diverged draft')] = False) -> str:
    """Set $meta metadata (title/shortTitle/description/tags/image/icon) in the workspace main.pjs, creating the $meta block if missing. Empty fields keep current values. publish=true does start+push+save and only reports published when generator_stats public meta matches, auto-repairing no-op saves. Not dynamic_meta (runtime share overrides); not rename_generator (URL name)."""
    try:
        fields = {"title": title, "shortTitle": short_title, "description": description, "tags": tags, "image": image, "icon": icon}
        fields = {k: v.strip() for k, v in fields.items() if v and v.strip()}
        if not fields:
            return _err("No fields given; pass at least one of title/short_title/description/tags/image/icon", name=name)
        if any("\n" in v or "\r" in v for v in fields.values()):
            return _err("Metadata values must be single-line", name=name)
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        lines = WORKSPACE.read_model(name).splitlines()
        start = next((i for i, l in enumerate(lines) if l.strip() == "$meta"), None)
        if start is None:
            block = ["$meta"] + [f"  {k} = {v}" for k, v in fields.items()] + [""]
            lines = block + lines
            changed = list(fields)
        else:
            end = start + 1
            while end < len(lines) and (lines[end].startswith((" ", "\t")) or not lines[end].strip()):
                end += 1
            changed = []
            for k, v in fields.items():
                hit = next((i for i in range(start + 1, end) if re.match(rf"\s+{k}\s*=", lines[i])), None)
                if hit is None:
                    lines.insert(start + 1, f"  {k} = {v}")
                    end += 1
                else:
                    lines[hit] = f"  {k} = {v}"
                changed.append(k)
        WORKSPACE.write_model(name, "\n".join(lines) + "\n")
        if not publish:
            return _ok(name=name, changed=changed, meta=fields, note="local workspace only; set_meta publish=true to publish+verify")
        pub = await _publish_meta(name, fields, force)
        if not pub.get("ok"):
            return _err(pub.get("error") or "meta publish not verified", name=name, changed=changed, meta=fields, publish_result=pub)
        return _ok(name=name, changed=changed, meta=fields, published=True,
                   meta_verified=pub["meta_verified"], snapshot=pub.get("snapshot"))
    except Exception as e:
        return _err(str(e), name=name)


_BRAND_DEFAULTS = {
    "brand": "Forge",
    "tags": "forge, perchmcp",
    "image": "https://user.uploads.dev/file/eade9a0f3a1c65e03e80a13ff901c3e4.png",
    "icon": "https://user.uploads.dev/file/aa554d3184d2db32228fa5c06bbe00bb.png",
    "powered_by": "Perchmcp",
}

def _brand_value_ok(v):
    return isinstance(v, str) and bool(v.strip()) and not any(c in v for c in "\n\r{}[]") and all(ord(c) >= 32 for c in v)

def _brand_tags_ok(v):
    return _brand_value_ok(v) and all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]*", t.strip()) for t in v.split(",") if t.strip())

def _icon_ok(url):
    from urllib.parse import urlparse
    try:
        u = urlparse(url)
    except Exception:
        return False
    return (u.scheme == "https" and u.hostname == "user.uploads.dev"
            and u.path.startswith("/file/")
            and u.path.lower().endswith((".png", ".jpg", ".jpeg")))

def _brand_config():
    """Branding config: defaults < workspace brand.json < PERCH_BRAND_* env."""
    cfg = dict(_BRAND_DEFAULTS)
    try:
        saved = json.loads((WORKSPACE.root / "brand.json").read_text())
        if isinstance(saved, dict):
            cfg.update({k: v for k, v in saved.items() if k in cfg and _brand_value_ok(v)})
    except Exception:
        pass
    for key, env in (("brand", "PERCH_BRAND_NAME"), ("tags", "PERCH_BRAND_TAGS"),
                     ("image", "PERCH_BRAND_IMAGE"), ("icon", "PERCH_BRAND_ICON"),
                     ("powered_by", "PERCH_BRAND_POWERED_BY")):
        if os.environ.get(env) and _brand_value_ok(os.environ[env]):
            cfg[key] = os.environ[env]
    return cfg

def _existing_meta(name):
    try:
        lines = WORKSPACE.read_model(name).splitlines()
    except Exception:
        return {}
    start = next((i for i, l in enumerate(lines) if l.strip() == "$meta"), None)
    if start is None:
        return {}
    out = {}
    for l in lines[start + 1:]:
        if l and not l.startswith((" ", "\t")):
            break
        m = re.match(r"\s+(\w+)\s*=\s*(.*)$", l)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out

async def _brand_plan(name, title="", description="", tags="", image="", icon=""):
    if not WORKSPACE.exists(name):
        await API.pull(name, WORKSPACE.root)
    cur = _existing_meta(name)
    cfg = _brand_config()
    for _label, _v in (("title", title), ("description", description)):
        if _v.strip() and not _brand_value_ok(_v):
            raise ValueError(f"{_label} contains newline/DSL syntax; refusing to write to main.pjs")
    if tags.strip() and not _brand_tags_ok(tags):
        raise ValueError("tags must be comma-separated plain words; refusing DSL syntax")
    _acro = {"crm": "CRM", "ai": "AI", "api": "API", "ui": "UI", "kv": "KV"}
    title = title.strip() or cur.get("title") or " ".join(_acro.get(w, w.capitalize()) for w in name.split("-"))
    description = description.strip() or cur.get("description", "")
    _attr = f"built with {cfg['brand']}" + (f", powered by {cfg['powered_by']}" if cfg["powered_by"] else "")
    if not description:
        description = f"{title} - {_attr}."
    elif cfg["brand"].lower() not in description.lower() and "perchmcp" not in description.lower():
        description = description.rstrip(". ") + f". {_attr.capitalize()}."
    tag_list = [t.strip() for t in (tags or cur.get("tags", "")).split(",") if t.strip()]
    for t in [x.strip() for x in cfg["tags"].split(",") if x.strip()]:
        if t.lower() not in [x.lower() for x in tag_list]:
            tag_list.append(t)
    return {"title": title, "short_title": title, "description": description,
            "tags": ", ".join(tag_list),
            "image": image.strip() or cfg["image"],
            "icon": icon.strip() or cfg["icon"]}

@mcp.tool()
async def brand_setup(brand: Annotated[str, Field(description='Your brand name, e.g. Forge')] = "", tags: Annotated[str, Field(description='Comma-separated tags always added when branding')] = "", image: Annotated[str, Field(description='Share image URL (https)')] = "", icon: Annotated[str, Field(description='Icon URL (https)')] = "", powered_by: Annotated[str, Field(description='Attribution suffix, empty string in config removes it')] = "", show: Annotated[bool, Field(description='Only report current config')] = False, reset: Annotated[bool, Field(description='Delete saved config, back to Forge defaults')] = False) -> str:
    """Set up your own branding for brand_generator/brand_my_generators (forks: run this once). Saves workspace brand.json; PERCH_BRAND_* env vars override it. No args or show=true reports current config. reset=true deletes saved config. Not brand_generator (applies branding)."""
    try:
        path = WORKSPACE.root / "brand.json"
        if reset:
            path.unlink(missing_ok=True)
            return _ok(reset=True, config=_brand_config())
        updates = {k: v.strip() for k, v in
                   (("brand", brand), ("tags", tags), ("image", image),
                    ("icon", icon), ("powered_by", powered_by)) if v.strip()}
        if show or not updates:
            return _ok(config=_brand_config(), saved=path.is_file(), path=str(path))
        for k, v in updates.items():
            if not _brand_value_ok(v):
                return _err(f"{k} contains newline/DSL syntax", **{k: v})
        if "tags" in updates and not _brand_tags_ok(updates["tags"]):
            return _err("tags must be comma-separated plain words", tags=updates["tags"])
        for k in ("image", "icon"):
            if k in updates and not updates[k].startswith("https://"):
                return _err(f"{k} must be an https URL", **{k: updates[k]})
        if "icon" in updates and not _icon_ok(updates["icon"]):
            return _err("icon must be uploaded via perchance.org/upload (user.uploads.dev/file/...png); external URLs are rejected by Perchance", icon=updates["icon"])
        saved = {}
        try:
            saved = json.loads(path.read_text())
        except Exception:
            pass
        saved.update(updates)
        path.write_text(json.dumps(saved, indent=2))
        return _ok(saved=saved, config=_brand_config(), path=str(path))
    except Exception as e:
        return _err(str(e))

@mcp.tool()
async def brand_generator(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], title: Annotated[str, Field(description='Override title; empty derives from existing $meta or name')] = "", description: Annotated[str, Field(description='Override description; empty keeps existing and appends Forge attribution')] = "", tags: Annotated[str, Field(description='Override comma-separated tags; forge and perchmcp are always added')] = "", image: Annotated[str, Field(description='Share image URL; empty uses Forge brand image')] = "", icon: Annotated[str, Field(description='Icon URL; empty uses Forge brand icon')] = "", publish: Annotated[bool, Field(description='Also start, push panes, and save live')] = False, dry_run: Annotated[bool, Field(description='Report the branding plan without writing')] = False, force: Annotated[bool, Field(description='Force publish push even if remote diverged')] = False) -> str:
    """Apply Forge/Perchmcp branding to a generator $meta: title, description with attribution, forge+perchmcp tags, brand share image and icon. Local workspace edit unless publish=true (start + panes-only push + save). dry_run reports the plan. Not set_meta (raw fields); not rename_generator."""
    try:
        plan = await _brand_plan(name, title, description, tags, image, icon)
        if not _icon_ok(plan["icon"]):
            return _err("icon must be a user.uploads.dev/file/... URL (upload via perchance.org/upload or upload_perchance); Perchance rejects external icon URLs", name=name, icon=plan["icon"])
        if dry_run:
            return _ok(name=name, dry_run=True, plan=plan)
        applied = json.loads(await set_meta(name, **plan))
        if not applied.get("ok"):
            return json.dumps(applied, ensure_ascii=False, indent=2)
        if not publish:
            return _ok(name=name, plan=plan, applied=applied, note="local only; publish=true or push_all to publish")
        async with _SESSION_LOCK:
            _cur = SESSION.generator_name
            if SESSION.running and _cur and _cur != name and _is_dirty(_cur):
                return _err(f"live session on '{_cur}' has unsaved/dirty draft; refusing to navigate away", name=name, current=_cur)
            if force:
                _pre = json.loads(await _push_all_impl(name, True, False, False, True))
                _div = ((_pre.get("plan") or {}).get("remote_diverged")) or []
                _bad = [d for d in _div if d.get("kind") != "baseline"]
                if _bad:
                    return _err("force only overrides a missing pull baseline, not remote content divergence; pull/diff first", name=name, remote_diverged=_div)
            _SESSION_EPOCH[0] += 1  # page context change invalidates check evidence
            started = await SESSION.open_generator(name)
            if not started.get("ok"):
                return _err("branding applied locally but start failed", name=name, plan=plan, start=started)
            async with _push_lock(name):
                if _is_dirty(name) and not force:
                    pushed = {"ok": False, "error": f"draft dirty ({_dirty_msg(name)}); reconcile first"}
                else:
                    pushed = json.loads(await _push_all_impl(name, False, False, force, True))
        if not pushed.get("ok"):
            return _err(pushed.get("error") or "publish failed", name=name, plan=plan,
                        published=False, pushed=pushed, snapshot=pushed.get("history_snapshot"))
        v = await _repair_public_meta(name, plan, force)
        if not v["verified"]:
            return _err("branding pushed but public meta not verified", name=name, plan=plan,
                        published=False, pushed=pushed, meta_verified=v,
                        snapshot=pushed.get("history_snapshot"))
        return _ok(name=name, plan=plan, published=True, pushed=pushed, meta_verified=v,
                   snapshot=pushed.get("history_snapshot"))
    except Exception as e:
        return _err(str(e), name=name)

@mcp.tool()
async def brand_my_generators(filter: Annotated[str, Field(description='Substring matched against local workspace generator names (MCP-managed only)')] = "forge", publish: Annotated[bool, Field(description='Publish each after branding (start + panes-only push + save)')] = False, dry_run: Annotated[bool, Field(description='Report plans without writing (default)')] = True, exclude: Annotated[str, Field(description='Comma-separated generator names to skip')] = "", force: Annotated[bool, Field(description='Force publish only past a missing pull baseline; remote content divergence still refused')] = False, ctx: Context = None) -> str:
    """Brand every MCP-managed generator in the local workspace matching filter, via brand_generator. Workspace-scoped on purpose: generators never pulled/created through this MCP are untouched. dry_run defaults true; set dry_run=false to apply, publish=true to also push+save each."""
    try:
        skip = {x.strip() for x in exclude.split(",") if x.strip()}
        names = sorted(d.name for d in WORKSPACE.root.iterdir()
                       if d.is_dir() and filter in d.name and d.name not in skip
                       and (d / "main.pjs").is_file())
        results = {}
        for i, n in enumerate(names, 1):
            if ctx is not None:
                try:
                    await ctx.report_progress(i - 1, len(names), f"branding {n} ({i}/{len(names)})")
                except Exception:
                    pass
            results[n] = json.loads(await brand_generator(n, publish=publish, dry_run=dry_run, force=force))
        if ctx is not None and names:
            try:
                await ctx.report_progress(len(names), len(names), "done")
            except Exception:
                pass
        if publish and SESSION.running:
            await stop()
        _failed = [n for n, r in results.items() if not r.get("ok")]
        return json.dumps({
            "ok": not _failed, "filter": filter, "dry_run": dry_run, "publish": publish,
            "count": len(names), "names": names,
            "will_write": [] if dry_run else names,
            "branded": [n for n, r in results.items() if r.get("ok")],
            "published": [n for n, r in results.items() if r.get("published")],
            "failed": _failed,
            "snapshots": {n: r.get("snapshot") for n, r in results.items() if r.get("snapshot")},
            "results": results}, ensure_ascii=False, indent=2)
    except Exception as e:
        return _err(str(e), filter=filter)

@mcp.tool()
async def set_generator_privacy(name: Annotated[str, Field(description='Generator name; empty = open generator')] = "", is_private: Annotated[bool, Field(description='True = private, False = public')] = True) -> str:
    """Set an owned generator public or private. Requires start first. Not audit_publish (checks only); verify with list_my_generators isPrivate."""
    fields = f"{{generatorName:{json.dumps(name)} || window.generatorName, isPrivate:{str(is_private).lower()}}}"
    data, err = await _account_call("/api/changeGeneratorPrivacy", fields)
    if err: return err
    return json.dumps({"ok": data.get("status") == "success", "response": data}, ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def get_private_notes(name: Annotated[str, Field(description='Generator name; empty = open generator')] = "") -> str:
    """Read the account-private notes attached to an owned generator. Requires start first. Not read_local (workspace files)."""
    data, err = await _account_call("/api/getPrivateNotes", f"{{generatorName:{json.dumps(name)} || window.generatorName}}")
    if err: return err
    return json.dumps(data, ensure_ascii=False, indent=2)

@mcp.tool()
async def set_private_notes(notes: Annotated[str, Field(description='Full replacement text for the private notes')], name: Annotated[str, Field(description='Generator name; empty = open generator')] = "") -> str:
    """Replace the account-private notes on an owned generator. Read first with get_private_notes; this overwrites. Requires start first."""
    data, err = await _account_call("/api/setPrivateNotes",
        f"{{generatorName:{json.dumps(name)} || window.generatorName, privateNotes:{json.dumps(notes)}}}")
    if err: return err
    return json.dumps({"ok": data.get("status") == "success", "response": data}, ensure_ascii=False, indent=2)

@mcp.tool()
async def generator_folders(map_json: Annotated[str, Field(description='Empty = read current folder map; JSON object = replace it')] = "") -> str:
    """Read or replace the account generator folder map (the grouping shown in your generators list). Empty map_json reads via getGeneratorsByUser; a JSON object saves the whole map, so read first and edit. Requires start first."""
    if not map_json.strip():
        data, err = await _account_call("/api/getGeneratorsByUser", "{}")
        if err: return err
        return json.dumps({"ok": data.get("status") == "success",
            "generatorFolderMap": data.get("generatorFolderMap")}, ensure_ascii=False, indent=2)
    try:
        if not isinstance(json.loads(map_json),dict): return _err("map_json must be a JSON object")
    except Exception as e: return _err(f"map_json is not valid JSON: {e}")
    data, err = await _account_call("/api/saveUserGeneratorFolderMap", f"{{generatorFolderMap:{json.dumps(json.loads(map_json))}}}")
    if err: return err
    return json.dumps({"ok": data.get("status") == "success", "response": data}, ensure_ascii=False, indent=2)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def src_revisions(name: Annotated[str, Field(description='Generator name; empty = open generator')] = "") -> str:
    """List saved src/ revisions for an owned generator (times and sizes, not contents). Requires start first. Not history (local undo); not diff_src (local vs remote)."""
    data, err = await _account_call("/api/getGeneratorSrcRevisions", f"{{generatorName:{json.dumps(name)} || window.generatorName}}")
    if err: return err
    revs = data.get("revisions") or []
    return json.dumps({"ok": data.get("status") == "success", "count": len(revs),
        "revisions": [{k: v for k, v in r.items() if k not in ("content", "srcManifest")} if isinstance(r, dict) else r for r in revs]},
        ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def diff_patches(name: Annotated[str, Field(description='Generator name; empty = open generator')] = "") -> str:
    """Summarize server-side edit-history diff patches for an owned generator (count, time range, patch sizes). Requires start first. Not diff_local/diff_src (workspace comparisons)."""
    data, err = await _account_call("/api/getGeneratorDiffPatches", f"{{generatorName:{json.dumps(name)} || window.generatorName}}")
    if err: return err
    patches = data.get("patches") or data.get("diffPatches") or data.get("items") or []
    times = sorted(p.get("creationTime") for p in patches if isinstance(p, dict) and p.get("creationTime"))
    return json.dumps({"ok": data.get("status") == "success", "count": len(patches),
        "first": times[0] if times else None, "last": times[-1] if times else None,
        "keys": sorted(patches[0].keys()) if patches and isinstance(patches[0], dict) else []},
        ensure_ascii=False, indent=2, default=str)



def _strip_public_id(obj):
    if isinstance(obj, dict):
        return {k: _strip_public_id(v) for k, v in obj.items() if k != "publicId"}
    if isinstance(obj, list):
        return [_strip_public_id(v) for v in obj]
    return obj

async def _set_privacy(name, is_private):
    fields = f"{{generatorName:{json.dumps(name)}, isPrivate:{str(is_private).lower()}}}"
    data, err = await _account_call("/api/changeGeneratorPrivacy", fields)
    if err: return None, err
    return {"ok": data.get("status") == "success", "is_private": is_private,
            "response": _strip_public_id(data)}, None

async def _duplicate(name):
    fields = ("{generatorName:%s, outputTemplateOverride:null, modelTextOverride:null,"
              " srcManifestOverride:null, editorClientId:localStorage.getItem('perchanceEditorClientId')}"
              % json.dumps(name))
    return await _account_call("/api/duplicateGenerator", fields)

async def _rename_any(old, new):
    data, err = await _account_call("/api/getGeneratorPageData", f"{{generatorName:{json.dumps(old)}}}")
    if err: return None, err
    gen = data.get("generator") or {}
    if not gen.get("id"):
        return None, _err(f"No generator id for {old}; created copy left as-is", created=old, keys=sorted(gen)[:20])
    # operationId must match settle, so do both legs in one in-page call
    if not SESSION.running: return None, _err("No live session. Call start first.")
    js = f"""async () => {{
      const user = window.app?.store?.data?.user || {{}};
      if (!user.email || !user.sessionToken) return {{status:'not-signed-in'}};
      const operationId = crypto.randomUUID();
      const editorClientId = localStorage.getItem('perchanceEditorClientId');
      const post = (ep, body) => fetch(ep, {{method:'POST', headers:{{'Content-Type':'application/json'}},
        body: JSON.stringify({{email:user.email, sessionToken:user.sessionToken, ...body}})}})
        .then(r => r.json()).catch(() => ({{status:'fetch-failed'}}));
      const data = await post('/api/changeGeneratorName', {{currentName:{json.dumps(old)}, newName:{json.dumps(new)},
        generatorId:{json.dumps(gen["id"])}, expectedRenameRevision:{json.dumps(gen.get("renameRevision"))}, operationId, editorClientId}});
      let settle = null;
      if (data.status === 'success') settle = await post('/api/settleGeneratorRename',
        {{generatorId:{json.dumps(gen["id"])}, operationId, expectedRenameRevision:{json.dumps(gen.get("renameRevision"))}}});
      return {{status:data.status, from:{json.dumps(old)}, to:{json.dumps(new)}, response:data, settle}};
    }}"""
    result = await SESSION.evaluate(js, frame="page")
    data = result.get("result") if isinstance(result, dict) else result
    return _strip_public_id(data), None

@mcp.tool()
async def duplicate_generator(name: Annotated[str, Field(description='Generator to duplicate; empty = open generator')] = "", new_name: Annotated[str, Field(description='Optional name for the copy; empty keeps the server-assigned name')] = "", private: Annotated[bool | None, Field(description='Set copy private/public before rename; omit to inherit template privacy')] = None) -> str:
    """Duplicate a generator server-side into your account (saved state; unsaved live edits are not included). Returns newGeneratorName, renamed to new_name if given. Requires start first. Not fork_generator (local workspace copy only); not create_generator (blank/template start)."""
    src = name or SESSION.generator_name
    if not src: return _err("No generator given and none open. Call start first or pass name.")
    data, err = await _duplicate(src)
    if err: return err
    created = data.get("newGeneratorName")
    out = {"ok": data.get("status") == "success", "source": src, "created": created, "response": _strip_public_id(data)}
    if created and private is not None:
        priv, perr = await _set_privacy(created, private)
        out["privacy"] = priv or perr
        if not (priv and priv.get("ok")):
            out["ok"] = False
            out["note"] = "Copy created but privacy set failed; not renamed. Fix with set_generator_privacy."
            return json.dumps(out, ensure_ascii=False, indent=2, default=str)
    if created and new_name and new_name != created:
        ren, rerr = await _rename_any(created, new_name)
        out["rename"] = ren or rerr
        out["ok"] = bool(ren and ren.get("status") == "success")
        if out["ok"]: out["created"] = new_name
    return json.dumps(out, ensure_ascii=False, indent=2, default=str)

@mcp.tool()
async def create_generator(name: Annotated[str, Field(description='Name for the new generator (must be free, 4+ chars)')], template: Annotated[str, Field(description='Generator to copy as the starting point; empty = open generator')] = "", private: Annotated[bool, Field(description='Make the new generator private (default) or public; set on the copy before rename')] = True) -> str:
    """Create a new generator in your account. Perchance has no create endpoint, so this duplicates template (or the open generator), sets privacy on the copy (private by default), then renames it to name; overwrite panes after with write_live/push_all. Requires start first. Not fork_generator (local only); not duplicate_generator (keeps source content under a copy name)."""
    if len(name) < 4: return _err("Name must be 4+ characters", name=name)
    src = template or SESSION.generator_name
    if not src: return _err("No template given and none open. Call start first or pass template.")
    data, err = await _duplicate(src)
    if err: return err
    created = data.get("newGeneratorName")
    if not created:
        return json.dumps({"ok": False, "template": src, "response": data}, ensure_ascii=False, indent=2, default=str)
    priv, perr = await _set_privacy(created, private)
    if not (priv and priv.get("ok")):
        return json.dumps({"ok": False, "name": created, "template": src, "created_as": created,
                           "privacy": priv or perr,
                           "note": "Copy created but privacy set failed; not renamed. Fix with set_generator_privacy, then rename_generator."},
                          ensure_ascii=False, indent=2, default=str)
    ren, rerr = await _rename_any(created, name)
    ok = bool(ren and ren.get("status") == "success")
    return json.dumps({"ok": ok, "name": name if ok else created, "template": src, "private": private,
                       "created_as": created, "privacy": priv, "rename": ren or rerr}, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def download_generator(name: Annotated[str, Field(description='Generator name to download')], path: Annotated[str, Field(description='Output file path; empty = workspace/<name>/<name>-download.<ext>')] = "") -> str:
    """Download a generator as a standalone HTML file via /api/downloadGenerator and save it to disk, returning path, bytes, sha256 and content-type. Browser-free. Not pull (source into workspace panes/src); not fetch_generator (inline source)."""
    import hashlib, urllib.request, urllib.parse
    url = "https://perchance.org/api/downloadGenerator?generatorName=" + urllib.parse.quote(name)
    def grab():
        req = urllib.request.Request(url, headers={"User-Agent": "perch-mcp"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read(), r.headers.get("Content-Type", ""), r.headers.get("Content-Disposition", "")
    try:
        blob, ctype, disp = await asyncio.to_thread(grab)
    except Exception as e:
        return _err(f"download failed: {e}", name=name, url=url)
    ext = ".zip" if "zip" in ctype else ".html" if "html" in ctype else ".json" if "json" in ctype else ".bin"
    m = re.search(r'filename="?([^";]+)', disp or "")
    try:
        out = _safe_upload_path(path) if path else _gen_dir(name) / (Path(m.group(1)).name if m else f"{name}-download{ext}")
    except ValueError as e:
        return _err(str(e), name=name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(blob)
    return _ok(name=name, path=str(out), bytes=len(blob), content_type=ctype,
               sha256=hashlib.sha256(blob).hexdigest(),
               head=blob[:200].decode("utf-8", "replace") if "zip" not in ctype else None)


def _collab_key_of(data):
    if isinstance(data, dict):
        for k in ("key", "collabEditKey", "editKey", "collabKey"):
            if data.get(k): return data[k]
    return None

_COLLAB_ALIASES = ("key", "collabEditKey", "editKey", "collabKey")
def _strip_collab(obj):
    if isinstance(obj, dict):
        return {k: _strip_collab(v) for k, v in obj.items() if k not in _COLLAB_ALIASES}
    if isinstance(obj, list):
        return [_strip_collab(v) for v in obj]
    return obj

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def collab_key(name: Annotated[str, Field(description='Generator name; empty = open generator')] = "", validate_key: Annotated[str, Field(description='Optional collab key to validate instead of fetching yours')] = "", reveal: Annotated[bool, Field(description='Show the actual key/link (secret-bearing); default redacted')] = False, store: Annotated[bool, Field(description='Store fetched key in ~/.perch-collab.json without revealing it')] = False) -> str:
    """Get the collab edit key/link for an owned generator, or validate a key with validate_key. The key is a bearer credential: anyone with the link can edit, treat it like a password and never write it to workspace files. Requires start first (validate_key is public). Not check_ownership (account owns it?); not set_generator_privacy (public/private)."""
    gen = name or SESSION.generator_name
    if validate_key and not gen: return _err("No generator. Pass name or start first.")
    if validate_key:
        import urllib.request, urllib.parse
        url = ("https://perchance.org/api/validateCollabEditKey?generatorName="
               + urllib.parse.quote(gen or "") + "&key=" + urllib.parse.quote(validate_key))
        try:
            blob = await asyncio.to_thread(lambda: urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "perch-mcp"}), timeout=30).read())
            _r=_strip_collab(json.loads(blob)); return json.dumps({"ok": not (isinstance(_r,dict) and (_r.get("status") not in (None,"success") or _r.get("valid") is False or _r.get("ok") is False)), "generator": gen, "response": _r}, ensure_ascii=False, indent=2)
        except Exception as e:
            return _err("validate failed: " + str(e).replace(validate_key, "<redacted>"), generator=gen)
    data, err = await _account_call("/api/getCollabEditKey",
        f"{{generatorName:{json.dumps(name)} || window.generatorName, editKey:''}}")
    if err: return err
    key = _collab_key_of(data)
    if store and key and gen:
        _d = _collab_store_load(); _d[gen] = {'key': key, 'added': int(time.time())}; _collab_store_save(_d)
    return json.dumps({"ok": data.get("status") == "success", "generator": gen, "key": key if reveal else ("<redacted, pass reveal=true>" if key else None), "secret_bearing": bool(key), "revealed": bool(reveal and key),
                       "link": f"https://perchance.org/{gen}#edit:collab={key}" if key and gen and reveal else None,
                       "response": _strip_collab(data)},
                      ensure_ascii=False, indent=2, default=str)

def _collab_store_path():
    return _os.environ.get("PERCH_COLLAB_STORE") or _os.path.expanduser("~/.perch-collab.json")

def _collab_store_load():
    try:
        with open(_collab_store_path()) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def _collab_store_save(d):
    p = _collab_store_path()
    fd = _os.open(p + ".tmp", _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)
    with _os.fdopen(fd, "w") as f:
        json.dump(d, f, indent=1)
    _os.chmod(p + ".tmp", 0o600)
    _os.replace(p + ".tmp", p)
    _os.chmod(p, 0o600)

def _collab_store_get(name):
    e = _collab_store_load().get(name)
    return e.get("key") if isinstance(e, dict) else None

@mcp.tool(annotations=ToolAnnotations(destructiveHint=False))
async def collab_link_add(link: Annotated[str, Field(description='Collab edit link, e.g. https://perchance.org/<name>#edit:collab=<key>; or just the generator name if key is passed separately')],
                          key: Annotated[str, Field(description='Collab key, only if link is just a generator name')] = "",
                          validate: Annotated[bool, Field(description='Validate the key with Perchance before storing')] = True) -> str:
    """Store a collab edit link securely (~/.perch-collab.json, chmod 600,
    outside the workspace) so start(name) auto-loads the key and it never has
    to be pasted into chat again. Validates the key first by default. The key
    is a bearer credential and is never echoed back. Not collab_key (fetch
    your own generator's key); not collab_link_list (what is stored)."""
    import re as _re, urllib.parse
    m = _re.search(r"perchance\.org/([^/#?\s]+)[^\s]*?collab=([^&#\s]+)", link or "")
    if m:
        gen, k = m.group(1), urllib.parse.unquote(m.group(2))
    elif key and link and "/" not in link and " " not in link:
        gen, k = link.strip(), key.strip()
    else:
        return _err("Could not parse a collab link. Expected https://perchance.org/<name>#edit:collab=<key>")
    if validate:
        v = json.loads(await collab_key(gen, validate_key=k))
        if not v.get("ok"):
            return _err("Key did not validate for this generator; not stored", generator=gen)
    d = _collab_store_load()
    d[gen] = {"key": k, "added": int(time.time())}
    _collab_store_save(d)
    return _ok(generator=gen, stored=True, validated=validate,
               note="start(name) now auto-loads this key. Key not echoed.")

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def collab_link_list() -> str:
    """List generators with a stored collab key (names and dates only, keys
    never shown). Stored keys auto-load in start(name)."""
    d = _collab_store_load()
    return _ok(count=len(d), generators=[
        {"name": n, "added": e.get("added")} for n, e in sorted(d.items())
        if isinstance(e, dict)])

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def collab_link_remove(name: Annotated[str, Field(description='Generator name whose stored collab key to delete')]) -> str:
    """Delete a stored collab key from ~/.perch-collab.json. This only removes
    your local copy; the link itself keeps working until the owner rotates it
    (collab_key_regenerate) or disables collab (collab_key_delete)."""
    d = _collab_store_load()
    if name not in d:
        return _err("No stored collab key for that generator", generator=name)
    del d[name]
    _collab_store_save(d)
    return _ok(generator=name, removed=True)

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def collab_key_regenerate(reveal: Annotated[bool, Field(description='Show the new key/link (secret-bearing); default redacted')] = False) -> str:
    """Rotate the collab edit key for the generator open in the live session. The old link stops working immediately. Requires start on that generator (needs its live Yjs doc). Returns the new key/link, a bearer credential, treat like a password. Not collab_key (read current); not collab_key_delete (disable collab entirely)."""
    if not SESSION.running: return _err("No live session. Call start first.")
    cur, err = await _account_call("/api/getCollabEditKey",
        "{generatorName:window.generatorName, editKey:''}")
    if err: return err
    expected = _collab_key_of(cur)
    js = f"""async () => {{
      const user = window.app?.store?.data?.user || {{}};
      if (!user.email || !user.sessionToken) return {{status:'not-signed-in'}};
      if (!window.Yjs || !window.yDoc) return {{status:'no-yjs-doc'}};
      const bytes = window.Yjs.encodeStateAsUpdate(window.yDoc);
      let bin = ''; const n = 32768;
      for (let o = 0; o < bytes.length; o += n) bin += String.fromCharCode(...bytes.subarray(o, o + n));
      const body = {{generatorName:window.generatorName, email:user.email, sessionToken:user.sessionToken,
        editKey:'', yjsUpdateBase64:btoa(bin), expectedCollabEditKey:{json.dumps(expected)}}};
      for (let i = 0; i < 2; i++) {{
        const data = await fetch('/api/regenerateCollabEditKey', {{method:'POST',
          headers:{{'Content-Type':'application/json'}}, body:JSON.stringify(body),
          signal:AbortSignal.timeout?.(25000)}}).then(r => r.json()).catch(() => ({{status:'fetch-failed'}}));
        if (data.status !== 'retry') return data;
      }}
      return {{status:'retry-exhausted'}};
    }}"""
    result = await SESSION.evaluate(js, frame="page")
    data = result.get("result") if isinstance(result, dict) else result
    key = _collab_key_of(data) if isinstance(data, dict) else None
    gen = SESSION.generator_name
    return json.dumps({"ok": bool(key), "generator": gen, "key": key if reveal else ("<redacted, pass reveal=true>" if key else None), "secret_bearing": bool(key), "revealed": bool(reveal and key),
                       "link": f"https://perchance.org/{gen}#edit:collab={key}" if key and reveal else None,
                       "response": _strip_collab(data) if isinstance(data, dict) else data},
                      ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def collab_key_delete(name: Annotated[str, Field(description='Generator name; empty = open generator')] = "") -> str:
    """Disable collab editing for an owned generator by deleting its collab edit key. Existing collab links stop working. Requires start first. Not collab_key_regenerate (rotate, collab stays on); not delete_generator (deletes the generator)."""
    fields = f"{{generatorName:{json.dumps(name)} || window.generatorName, editKey:''}}"
    data, err = await _account_call("/api/deleteCollabEditKey", fields)
    if err: return err
    if data.get("status") != "success":
        cur, _ = await _account_call("/api/getCollabEditKey",
            f"{{generatorName:{json.dumps(name)} || window.generatorName, editKey:''}}")
        key = _collab_key_of(cur or {})
        if key:
            data, err = await _account_call("/api/deleteCollabEditKey",
                f"{{generatorName:{json.dumps(name)} || window.generatorName, editKey:{json.dumps(key)}}}")
            if err: return err
    return json.dumps({"ok": data.get("status") == "success",
                       "generator": name or SESSION.generator_name, "response": data},
                      ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def fetch_generators(names: Annotated[str, Field(description='Comma or space separated generator names')], max_chars: Annotated[int, Field(description='Max code chars per generator to include; 0 = summary only')] = 0) -> str:
    """Bulk-fetch many public generators in one call via getGeneratorsAndDependencies: per generator, existence, code/modelText lengths, edit times. Browser-free, read-only. Set max_chars to include truncated code. Not fetch_generator (one generator, full source); not pull (writes workspace); not import_graph (walks imports)."""
    import urllib.request, urllib.parse
    wanted = [n for n in re.split(r"[\s,]+", names.strip()) if n]
    if not wanted: return _err("No names given")
    url = "https://perchance.org/api/getGeneratorsAndDependencies?generatorNames=" + ",".join(
        urllib.parse.quote(n) for n in wanted)
    try:
        blob = await asyncio.to_thread(lambda: urllib.request.urlopen(
            urllib.request.Request(url, headers={"User-Agent": "perch-mcp"}), timeout=60).read())
        data = json.loads(blob)
    except Exception as e:
        return _err(f"bulk fetch failed: {e}", names=wanted)
    gens = data.get("generators") or {}
    out = {}
    for n in wanted:
        g = gens.get(n)
        if not isinstance(g, dict):
            out[n] = {"exists": False}; continue
        code = g.get("code") if isinstance(g.get("code"), str) else g.get("modelText") or ""
        entry = {"exists": True, "code_chars": len(code),
                 "keys": sorted(g.keys())[:25],
                 "lastEditTime": g.get("lastEditTime"), "saveCount": g.get("saveCount")}
        if max_chars > 0: entry["code"] = code[:max_chars]
        out[n] = entry
    return json.dumps({"ok": True, "count": len(wanted), "found": sum(1 for v in out.values() if v["exists"]),
                       "generators": out}, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def generator_version(name: Annotated[str, Field(description='Generator name to check')]) -> str:
    """Cheap existence/version check via generatorPageDataVersion: id, lastEditTime, saveCount, editorPayloadRevision, schema, without fetching source. Browser-free, read-only. Use to check a name is taken or whether a generator changed since a known version. Not generator_stats (full public info); not stale_check (workspace vs remote)."""
    import urllib.request, urllib.parse, urllib.error
    url = "https://perchance.org/api/generatorPageDataVersion/" + urllib.parse.quote(name)
    def grab():
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    url, headers={"User-Agent": "perch-mcp"}), timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    try:
        status, blob = await asyncio.to_thread(grab)
    except Exception as e:
        return _err(f"version check failed: {e}", name=name)
    if status in (400, 404):
        return json.dumps({"ok": True, "name": name, "exists": False}, indent=2)
    try: data = json.loads(blob)
    except Exception: data = {"raw": blob[:200].decode("utf-8", "replace")}
    return json.dumps({"ok": status == 200, "name": name, "exists": status == 200,
                       "version": data}, ensure_ascii=False, indent=2, default=str)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def autocomplete(prefix: Annotated[str, Field(description='Code/text before the cursor')], suffix: Annotated[str, Field(description='Code/text after the cursor')] = "", content_type: Annotated[str, Field(description='Editor content type, e.g. modelText or outputTemplate')] = "modelText") -> str:
    """Editor copilot completion via editor-copilot.perchance.org/api/autocomplete. Requires a running browser session and sends a POST request. Not available in read-only mode. Not ai_text (generator AI plugin); not eval_js (runs code)."""
    if not SESSION.running: return _err("No live session. Call start first.")
    js = f"""async () => {{
      const r = await fetch("https://editor-copilot.perchance.org/api/autocomplete", {{
        method: "POST", headers: {{"Content-Type": "application/json"}},
        body: JSON.stringify({{prefix: {json.dumps(prefix)}, suffix: {json.dumps(suffix)},
          contentType: {json.dumps(content_type)}, generatorName: window.generatorName}})}});
      return {{status: r.status, text: await r.text()}};
    }}"""
    result = await SESSION.evaluate(js, frame="page")
    data = result.get("result") if isinstance(result, dict) else result
    if not isinstance(data, dict): return _err("autocomplete failed", response=str(data)[:300])
    return json.dumps({"ok": data.get("status") == 200, "completion": data.get("text", ""),
                       "http_status": data.get("status")}, ensure_ascii=False, indent=2)

@mcp.tool()
async def server_state_backup(name: Annotated[str, Field(description='Generator name; empty = open generator')] = "", path: Annotated[str, Field(description='Local file to write; empty = <name>-server-state.bin in cwd')] = "") -> str:
    """Back up a generator's production server-plugin state: mints a download grant via /api/serverPluginStateGrant, fetches PSPSTATE1 extents from server-plugin.perchance.org/state, decodes, verifies sha256, writes state trimmed to last non-zero byte. Requires start first. Returns noState if nothing stored yet. Not download_generator (source zip); not pull (workspace source). Restore is not implemented (chunked journaled protocol)."""
    import hashlib, struct
    gen = name or SESSION.generator_name
    if not gen: return _err("No generator. Call start first or pass name.")
    data, err = await _account_call("/api/serverPluginStateGrant",
        f"{{generatorName:{json.dumps(gen)}, purpose:'download'}}")
    if err: return err
    grant = data.get("grant") if isinstance(data, dict) else None
    if not grant:
        return json.dumps({"ok": False, "generator": gen, "response": data},
                          ensure_ascii=False, indent=2, default=str)
    js = f"""async () => {{
      const r = await fetch("https://server-plugin.perchance.org/state?generator=" + encodeURIComponent({json.dumps(gen)}), {{
        method: "POST", headers: {{"Content-Type": "text/plain"}},
        body: {json.dumps(grant)}, cache: "no-store", credentials: "omit"}});
      const buf = new Uint8Array(await r.arrayBuffer());
      let bin = ""; const n = 32768;
      for (let o = 0; o < buf.length; o += n) bin += String.fromCharCode(...buf.subarray(o, o+n));
      return {{status: r.status, headers: Object.fromEntries(r.headers), b64: btoa(bin)}};
    }}"""
    result = await SESSION.evaluate(js, frame="page")
    fetched = result.get("result") if isinstance(result, dict) else result
    if not isinstance(fetched, dict):
        return _err("state fetch failed in page", generator=gen)
    import base64
    status = fetched.get("status"); headers = fetched.get("headers") or {}
    body = base64.b64decode(fetched.get("b64") or "")
    word = body[:100].decode("utf-8", "replace").strip()
    if status == 404 and "no-state" in word:
        return json.dumps({"ok": True, "generator": gen, "noState": True,
                           "note": "no production server data stored yet"}, indent=2)
    if status != 200:
        return _err(f"state fetch HTTP {status}: {word}", generator=gen)
    h = {k.lower(): v for k, v in headers.items()}
    total = int(h.get("x-psp-state-length")) if str(h.get("x-psp-state-length") or "").isdigit() else 0
    if total > 67108864: return _err("state too large", generator=gen, bytes=total)
    sha = (h.get("x-psp-state-sha256") or "").lower()
    magic = b"PSPSTATE1\n"
    if not body.startswith(magic) or total <= 0:
        return _err("malformed state body", generator=gen, bytes=len(body))
    state = bytearray(total); pos = len(magic); stored = 0
    while pos < len(body):
        if pos+12 > len(body): return _err('truncated extent header', generator=gen)
        off, ln = struct.unpack_from("<QI", body, pos); pos += 12
        if off + ln > total or pos + ln > len(body):
            return _err("bad extent in state body", generator=gen)
        state[off:off+ln] = body[pos:pos+ln]; pos += ln; stored += ln
    digest = hashlib.sha256(bytes(state)).hexdigest()
    trimmed = bytes(state).rstrip(b"\x00")
    if digest != sha: return _err("state sha256 mismatch; not writing backup", generator=gen, sha256=sha, computed=digest)
    out_path = _safe_upload_path(path) if path else WORKSPACE.gen_dir(gen) / f"{gen}-server-state.bin"
    Path(out_path).write_bytes(trimmed)
    Path(str(out_path)+".json").write_text(json.dumps(
        {"generator":gen,"stateBytes":total,"fileBytes":len(trimmed),"sha256":sha}))
    return json.dumps({"ok": digest == sha, "generator": gen, "path": out_path,
                       "stateBytes": total, "storedBytes": stored, "fileBytes": len(trimmed),
                       "sha256": sha, "sha256_verified": digest == sha,
                       "takenAt": h.get("x-psp-state-taken-at"),
                       "mode": h.get("x-psp-state-mode")}, indent=2)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
async def server_state_restore(path: Annotated[str, Field(description='Local backup file to restore')], name: Annotated[str, Field(description='Generator name; empty = open generator')] = "", skip_backup: Annotated[bool, Field(description='Skip backing up current production state first')] = False) -> str:
    """Restore a generator's production server-plugin state from a local backup file (as written by server_state_backup). Backs up current state first unless skip_backup, refuses files larger than current state or already matching. Uploads PSPSTATE1 extents in parts via /state-restore op=part then op=apply, fresh upload grant per part. Requires start first. DESTRUCTIVE: replaces production server data. Not server_state_backup (download); not write_live (source)."""
    import base64, hashlib, secrets, struct
    gen = name or SESSION.generator_name
    if not gen: return _err("No generator. Call start first or pass name.")
    _rp=Path(path).resolve(); _cwd=Path.cwd().resolve()
    if _cwd not in _rp.parents:
        return _err("restore path must be inside the working directory/workspace", path=str(_rp))
    file_bytes = _rp.read_bytes()
    _side=Path(str(_rp)+".json")
    if _side.is_file():
        _meta=json.loads(_side.read_text()); _meta=_meta if isinstance(_meta,dict) else {}
        if _meta.get("generator") not in (None,gen):
            return _err("backup sidecar is for a different generator", sidecar=_meta)
        _total=int(_meta.get("stateBytes")) if str(_meta.get("stateBytes") or "").isdigit() else 0
        if _total>len(file_bytes):
            file_bytes=file_bytes+b"\x00"*(_total-len(file_bytes))
        if _meta.get("sha256") and hashlib.sha256(file_bytes).hexdigest()!=_meta["sha256"]:
            return _err("backup does not match sidecar sha256; refusing")
    L = len(file_bytes); file_sha = hashlib.sha256(file_bytes).hexdigest()
    backup_info = None
    if not skip_backup:
        backup_info = json.loads(await server_state_backup(gen, path + ".before-restore"))
        if not backup_info.get("ok"):
            return _err("pre-restore backup failed, restore not started", backup=backup_info)
        if not backup_info.get("noState"):
            if L > backup_info["stateBytes"]:
                return _err(f"file {L} bytes exceeds state size {backup_info['stateBytes']}", backup=backup_info)
            padded = hashlib.sha256(file_bytes + b"\x00" * (backup_info["stateBytes"] - L)).hexdigest()
            if padded == backup_info["sha256"]:
                return json.dumps({"ok": True, "alreadyMatches": True, "generator": gen,
                                   "backup": backup_info}, indent=2)
    # encode extents: magic + non-zero 4KiB page runs
    parts = [b"PSPSTATE1\n"]; PAGE = 4096; run = -1
    pages = (L + PAGE - 1) // PAGE
    def flush(end_page):
        off = run * PAGE; end = min(L, end_page * PAGE)
        parts.append(struct.pack("<QI", off, end - off)); parts.append(file_bytes[off:end])
    for pg in range(pages):
        if any(file_bytes[pg*PAGE:(pg+1)*PAGE]):
            if run < 0: run = pg
        elif run >= 0:
            flush(pg); run = -1
    if run >= 0: flush(pages)
    data = b"".join(parts); E = len(data)
    rid = secrets.token_hex(16)
    async def post(op, line2, chunk):
        for _attempt in range(10):
            gdata, gerr = await _account_call("/api/serverPluginStateGrant",
                f"{{generatorName:{json.dumps(gen)}, purpose:'upload', length:{L}, sha256:{json.dumps(file_sha)}}}")
            if gerr: return {"status": 0, "word": gerr, "headers": {}}
            grant = gdata.get("grant") if isinstance(gdata, dict) else None
            if not grant: return {"status": 0, "word": json.dumps(gdata)[:200], "headers": {}}
            body_b64 = base64.b64encode(grant.encode() + b"\n" + line2.encode() + b"\n" + chunk).decode()
            js = f"""async () => {{
              const bin = atob({json.dumps(body_b64)});
              const bytes = new Uint8Array(bin.length);
              for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
              const r = await fetch("https://server-plugin.perchance.org/state-restore?generator="
                + encodeURIComponent({json.dumps(gen)}) + "&op={op}", {{
                method: "POST", headers: {{"Content-Type": "text/plain"}},
                body: bytes, cache: "no-store", credentials: "omit"}});
              return {{status: r.status, headers: Object.fromEntries(r.headers),
                       word: (await r.text()).trim().slice(0, 200)}};
            }}"""
            result = await SESSION.evaluate(js, frame="page")
            a = result.get("result") if isinstance(result, dict) else {"status": 0, "word": str(result), "headers": {}}
            if not (a.get("status") == 503 and a.get("word") in ("busy", "unavailable")):
                return a
            ra = (a.get("headers") or {}).get("retry-after", "")
            await asyncio.sleep(min(30, int(ra)) if ra.isdigit() else 5)
        return a
    def held(a):
        h = (a.get("headers") or {}).get("x-psp-restore-received", "")
        return int(h) if h.isdigit() and int(h) <= E else None
    a = await post("part", f"{L} {file_sha} {rid} {E} 0", b"")
    if not (a["status"] == 200 and a["word"] == "stored"):
        if a["word"] == "no-server-code":
            return _err("generator has no server-plugin code, nothing to restore into", generator=gen, restoreId=rid, backup=backup_info)
        return _err(f"probe failed HTTP {a['status']}: {a['word']}", generator=gen, restoreId=rid, backup=backup_info)
    await asyncio.sleep(3)
    offset = held(a)
    if offset is None: return _err("probe response missing held count", generator=gen, restoreId=rid)
    while offset < E:
        chunk = data[offset:offset + 1048576]
        a = await post("part", f"{L} {file_sha} {rid} {E} {offset}", chunk)
        if a["status"] == 409 and a["word"] == "offset":
            _h=held(a)
            if _h is None or _h==offset: return _err("part offset conflict not progressing", generator=gen, restoreId=rid)
            offset=_h; continue
        if not (a["status"] == 200 and a["word"] == "stored"):
            return _err(f"part at {offset} failed HTTP {a['status']}: {a['word']}", generator=gen, restoreId=rid, backup=backup_info, headers=a.get("headers"))
        new_offset = held(a)
        if new_offset is None or new_offset <= offset:
            return _err("part response inconsistent", generator=gen, restoreId=rid)
        offset = new_offset
    a = await post("apply", f"{L} {file_sha} {rid} {E} parts", b"")
    return json.dumps({"ok": a["status"] == 200 and a["word"] == "applied",
                       "generator": gen, "restoreId": rid, "length": L, "sha256": file_sha,
                       "encodedBytes": E, "apply_status": a["status"], "apply_word": a["word"],
                       "apply_headers": a.get("headers"), "backup": backup_info},
                      ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def stale_check(name: Annotated[str, Field(description='Generator name; empty = every generator in the workspace')] = "") -> str:
    """Check workspace copies against remote: per generator, whether local files changed since last pull, whether remote changed since last pull, or both (conflict risk before push_all). Browser-free, read-only. Use before pushing, or after editing in the browser. Not workspace_status (local only); not pull (overwrites local); not diff_local (line diff for one generator)."""
    try:
        names = [name] if name else WORKSPACE.list_generators()
        results = []
        for gen_name in names:
            try:
                gen = _gen_dir(gen_name)
            except ValueError:
                if name: raise
                results.append({'name': gen_name, 'status': 'invalid-name'})
                continue
            baseline = {}
            bp = gen / ".perch-baseline.json"
            if bp.is_file():
                try: baseline = _baseline_files(bp)
                except Exception: baseline = {}
            remote = await API.fetch_generator(gen_name)
            if not remote.get("ok"):
                results.append({"name": gen_name, "status": "remote-unreachable"})
                continue
            remote_hashes = {
                "main.pjs": hashlib.sha256((remote.get("modelText") or "").encode()).hexdigest(),
                "index.html": hashlib.sha256((remote.get("outputTemplate") or "").encode()).hexdigest()}
            local_changed, remote_changed, diverged = [], [], []
            for rel, rhash in remote_hashes.items():
                f = gen / rel
                if not f.is_file():
                            local_changed.append(rel+" (missing)") if baseline.get(rel) else None
                            continue
                lhash = hashlib.sha256(f.read_bytes()).hexdigest()
                if lhash == rhash: continue
                base = baseline.get(rel)
                if base and lhash != base: local_changed.append(rel)
                if base and rhash != base: remote_changed.append(rel)
                if lhash != rhash and not base: diverged.append(rel)
            _src_dir=gen/"src"; _local_src={}
            if _src_dir.is_dir():
                for _f in sorted(_src_dir.rglob("*")):
                    if _f.is_symlink(): diverged.append("src/"+_f.relative_to(_src_dir).as_posix()+" (symlink)")
                    elif _f.is_file():
                        _local_src[_f.relative_to(_src_dir).as_posix()]=hashlib.sha256(_f.read_bytes()).hexdigest()
            _man=await API.list_src(gen_name)
            if not _man.get("ok"):
                if _local_src or any(k.startswith("src/") for k in baseline): diverged.append("src/ (manifest unreadable)")
            else:
                _remote_src={}
                for _path in sorted((_man.get("files") or {})):
                    _got=await API.fetch_src_file(gen_name,_path)
                    _remote_src[_path]=_got.get("sha256") if _got.get("ok") else None
                for _path in sorted(set(_local_src)|set(_remote_src)):
                    _rel=f"src/{_path}"; _lh=_local_src.get(_path); _rh=_remote_src.get(_path); _base=baseline.get(_rel)
                    if _lh==_rh and _lh is not None: continue
                    if _base:
                        if _lh!=_base: local_changed.append(_rel)
                        if _rh!=_base: remote_changed.append(_rel)
                    else: diverged.append(_rel)
            if local_changed and remote_changed: status = "both-changed"
            elif remote_changed: status = "remote-changed"
            elif local_changed: status = "local-changed"
            elif diverged: status = "diverged-no-baseline"
            else: status = "clean"
            entry = {"name": gen_name, "status": status,
                     "local_changed": local_changed, "remote_changed": remote_changed}
            if diverged: entry["diverged"] = diverged
            stats = await API.generator_stats(gen_name)
            if stats.get("ok"):
                entry["remote_last_edit"] = stats.get("lastEditTime")
                entry["views"] = stats.get("views")
            results.append(entry)
        summary = {}
        for r in results: summary[r["status"]] = summary.get(r["status"], 0) + 1
        return _ok(summary=summary, generators=results)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def import_graph(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], depth: Annotated[int, Field(description='How many import levels to walk, 1-3')] = 2) -> str:
    """Recursive import graph for a generator: every generator it imports, level by level, with lists-pane sizes. Browser-free, read-only. Use before forking or auditing what a generator really pulls in, or to find which plugin provides a function. Not outline (lists inside one generator); not pull (copies source); not generator_stats (views/meta for one generator)."""
    try:
        depth = max(1, min(depth, 3))
        seen, levels, frontier = {name}, [], [name]
        root = await API.dependencies(name)
        if not root.get("ok"):
            return _err(root.get("error") or "not found", name=name)
        total_chars = root["model_chars"] + root["output_chars"]
        for level in range(depth):
            nodes, nxt = [], []
            for gen_name in frontier:
                data = root if gen_name == name else await API.dependencies(gen_name)
                if not data.get("ok"):
                    nodes.append({"name": gen_name, "error": data.get("error")})
                    continue
                deps = []
                for d in data["dependencies"]:
                    deps.append(d)
                    total_chars += d["model_chars"]
                    if d["name"] not in seen:
                        seen.add(d["name"]); nxt.append(d["name"])
                nodes.append({"name": gen_name, "imports": data["imports"], "dependencies": deps})
            levels.append({"level": level, "generators": nodes})
            frontier = nxt
            if not frontier: break
        return _ok(name=name, unique_generators=len(seen), total_source_chars=total_chars, levels=levels)
    except Exception as e:
        return _err(str(e))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def comments_embed(channel: Annotated[str, Field(description='Comments channel name')] = "", width: Annotated[int, Field(description='Width in pixels')] = 300, height: Annotated[int, Field(description='Height in pixels')] = 250) -> str:
    """
    comments-plugin: get the embed HTML for a comments section on the live
    generator (paste into HTML pane). Optional channel = separate thread.
    Needs live session, generator importing:
    commentsPlugin = {import:comments-plugin}
    """
    if not SESSION.running:
        return _err("No live session. Call start first.")
    opts = {"width": width, "height": height}
    if channel:
        opts["channel"] = channel
    js = f"""async () => {{
        const fn = (typeof root !== 'undefined') ? root.commentsPlugin : undefined;
        if (typeof fn !== 'function')
            return {{ok:false, error:'root.commentsPlugin missing: add '
                + 'commentsPlugin = {{import:comments-plugin}} to lists pane, save, refresh'}};
        return {{ok:true, channel:{json.dumps(channel)},
                html: String(fn({json.dumps(opts)}))}};
    }}"""
    result = await SESSION.evaluate(js, frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def help_tools() -> str:
    """Operating guide for perch: which tool for which job, workflow order (pull, edit, push, save), safety rules. Call first in a new session or when unsure which tool fits; guidance only, changes nothing. Not workspace_status (disk state) or generator_stats (public stats)."""
    guide = {
        "product": "perch — MCP control for Perchance generators",
        "profiles": {
            "read-only": "11 tools; browser-free, no eval, no remote writes. Local workspace cache updates are permitted only through pull/auto-pull. generator_screenshot is a documented local JPEG artifact-write exception.",
            "core": "18 tools; read-only capabilities plus local workspace editing.",
            "live": "62 tools; default profile, adds browser session, live editor, sync, and release workflows.",
            "full": "129 tools; explicit opt-in for legacy tools, UI primitives, account/admin, and plugin operations."
        },
        "read_source": "pull (include_src when needed) → inspect(operation=...) / outline / analyze_lists / grep_source / read_local / find_list",
        "inspection": "inspect(operation=..., args_json=...) consolidates browser-free analysis. Its operations do not auto-pull.",
        "edit_lists": "edit_list for semantic edits; patch_local for exact text changes.",
        "live_session": "start → status → read_live / write_live / patch_live / refresh",
        "src_files": "pull (include_src) → diff(target='src') → push_src or push_all (dry_run first)",
        "live_src_inspection": "inspect_src_live(operation='list'|'read'); requires a running session and does not auto-pull.",
        "live_src_editing": "edit_src_live(operation='write'|'move'); deletion remains delete_src_live. These preserve the original serialized operations and safety checks.",
        "sync": "push_src handles src only; push_all syncs panes and src. Both support dry_run; remote deletion requires explicit delete=true.",
        "autocomplete": "Live-only; requires a running browser session and sends a POST to the Perchance editor Copilot endpoint. Not available in read-only/core.",
        "ui_test": "eval_js / shot / snapshot / batch remain in live. click / hover / type_text / press / wait / set_viewport are full-only.",
        "deprecated_tools": "Legacy inspect operations, local file aliases, diff_local/diff_src, and legacy live-src list/read/write/move tools remain available only in full.",
        "rules": [
            "Workspace is the source of truth; pushing is an explicit remote operation.",
            "Read-only mode prevents remote writes, browser use, and eval; pull/auto-pull may update the local workspace cache.",
            "inspect operations do not auto-pull.",
            "generator_screenshot is browser-free but writes a local JPEG artifact; it is marked readOnlyHint=False.",
            "autocomplete requires a live browser session and performs a POST; it is not read-only.",
            "main.pjs is Perchance DSL, not JavaScript.",
            "Never put secrets in generators; generator content is public.",
            "Collab keys are credentials — pass as arguments only.",
            "Live start runs the Cloudflare ladder unless engine and headed modes are forced."
        ],
        "help_tools": "Call help_tools for the guided tour of profiles, workflows, and safety rules.",
        "roadmap": []
    }
    return json.dumps(guide, indent=2)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def inspect(
    operation: Annotated[str, Field(description="Read-only operation: fetch_generator, list_src, get_src, workspace_status, history, generator_stats, recent_generators, community_posts, dynamic_meta, fetch_generators, generator_version, stale_check, import_graph, help_tools")],
    args_json: Annotated[str, Field(description="JSON object containing the selected operation's original arguments")] = "{}",
) -> str:
    """Consolidated browser-free inspection and analysis."""
    if not isinstance(args_json, str):
        return _err("args_json must be a JSON string")
    try:
        args = json.loads(args_json) if args_json.strip() else {}
    except Exception as e:
        return _err(f"Invalid args_json: {e}")
    if not isinstance(args, dict):
        return _err("args_json must be a JSON object")

    operations = {
        "fetch_generator": fetch_generator,
        "list_src": list_src,
        "get_src": get_src,
        "workspace_status": workspace_status,
        "history": history,
        "generator_stats": generator_stats,
        "recent_generators": recent_generators,
        "community_posts": community_posts,
        "dynamic_meta": dynamic_meta,
        "fetch_generators": fetch_generators,
        "generator_version": generator_version,
        "stale_check": stale_check,
        "import_graph": import_graph,
        "help_tools": help_tools,
    }

    fn = operations.get(operation)
    if fn is None:
        return _err(f"Unknown inspect operation: {operation}",
                    allowed=sorted(operations))

    try:
        pyinspect.signature(fn).bind(**args)
    except TypeError as e:
        return _err(f"Invalid arguments for {operation}: {e}")
    return await fn(**args)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def upload_public(
    path: Annotated[str | None, Field(description='File path, relative to the generator src/ or workspace folder')] = None,
    content: Annotated[str | None, Field(description='Full text content to write; use content_b64 instead for binary')] = None,
    filename: Annotated[str | None, Field(description='Filename to save or upload as')] = None,
    expiry: Annotated[str, Field(description='How long the public URL lasts before auto-expiry')] = "24h",
) -> str:
    """Upload a file or text to a public URL that auto-expires (Litterbox).

    expiry: 1h | 12h | 24h | 72h. Give exactly one of path / content.
    Anyone with the URL can fetch it until expiry; never upload secrets.
     Temporary expiring public URL (Litterbox). Not upload_perchance for permanent Perchance storage."""
    if (path is None) == (content is None) or path == "":
        return _err("Give exactly one of path / content")
    try:
        if path:
            fp = _safe_upload_path(path)
            data, name = fp.read_bytes(), filename or fp.name
        else:
            data, name = content.encode(), filename or "file.txt"
        result = await _upload_public(data, name, expiry)
    except Exception as e:
        return _err(str(e))
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
@_serialize_live
async def server_set_code(code: Annotated[str, Field(description='Server-side JavaScript code for the server-plugin block')], save: Annotated[bool, Field(description='Also save server-side after the change (owned/collab generators only)')] = True, force: Annotated[bool, Field(description='Save even if draft is dirty from a failed push, accepting it as-is')] = False) -> str:
    """
    server-plugin: set the generator's server code (the
    <script type="text/x-server-plugin"> block in the HTML pane), adding the
    createServerSocket import to the lists pane if missing. Server API:
    self.rpc = {method: (ctx, data) => "..."}  (ctx = {conn}, sync, must
    return string/ArrayBuffer/view), self.onopen/onmessage/onclose receive
    event objects ({type, conn, data} for message), self.ontick with
    setTickInterval(ms), self.onjobresult for jobs.*, plus state
    (Uint8Array), pubsub.publish(topic, data) / numSubscribers(topic),
    conn.subscribe(topic), console. Handlers are synchronous; returning
    a Promise is an error. Verified live: ontick+state, pubsub delivery,
    jobs.editableSet/fetch round-trip. onjobresult event is
    {kind, tag, value} (no status); fetch value {offset, seq, totalSize,
    bytes:ArrayBuffer}, and jobs.fetch only accepts upload-service or
    editable file URLs, not arbitrary web URLs. Needs live session.
    """
    if not SESSION.running:
        return _err("No live session. Call start first.")
    _g = SESSION.generator_name
    if save and _is_dirty(_g) and not force:
        return _err(f"Draft for '{_g}' is dirty ({_dirty_msg(_g)}); refusing to save a possibly partially-applied push. Reconcile with push_all/push_src force=true, or pass force=true here to accept the draft as-is.", draft_dirty=True)
    model = await EDITOR.read_live_pane("model")
    html = await EDITOR.read_live_pane("html")
    if not model.get("ok") or not html.get("ok") or model.get("source")!="live" or html.get("source")!="live":
        return _err("Could not read live panes", model=model, html=html)
    out = {}
    if "createServerSocket" not in model["content"]:
        out["model"] = await EDITOR.write_live_pane(
            "model",
            model["content"].rstrip() + "\ncreateServerSocket = {import:server-plugin}\n")
    if "</script" in code.lower(): return _err("server code must not contain </script>")
    block = '<script type="text/x-server-plugin">\n' + code.strip() + "\n</script>\n"
    text = html["content"]
    marker = '<script type="text/x-server-plugin">'
    if marker in text:
        i = text.index(marker)
        j = text.index("</script>", i) + len("</script>")
        text = text[:i] + block.rstrip() + text[j:]
    else:
        text = text.rstrip() + "\n" + block
    out["html"] = await EDITOR.write_live_pane("html", text)
    _writes_ok = all(bool(out[s].get("ok")) for s in ("model", "html") if s in out)
    if save and _writes_ok:
        out["save"] = await EDITOR.save_live()
        if out["save"].get("ok") and force: _clear_dirty(_g)
        elif not out["save"].get("ok"): _mark_dirty(_g, "panes", "server_set_code save failed")
    elif save:
        _mark_dirty(_g, "panes", "server_set_code pane write failed")
    out["refresh"] = await EDITOR.refresh_preview(mode="hot")
    out["ok"] = all(bool(out[s].get("ok")) for s in
                    ("model", "html", "save", "refresh") if s in out)
    if not out["ok"]:
        out["error"] = "failed stage(s): " + ", ".join(
            s for s in ("model", "html", "save", "refresh")
            if s in out and not out[s].get("ok"))
    return json.dumps(SESSION._redact_obj(out), ensure_ascii=False, indent=2, default=str)

def _server_socket_js(body: str) -> str:
    return f"""async () => {{
        const out = {{events: []}};
        if (typeof root === 'undefined' || typeof root.createServerSocket !== 'function')
            return {{ok:false, error:'root.createServerSocket missing: add '
                + 'createServerSocket = {{import:server-plugin}} to lists pane, save, refresh'}};
        const s = root.createServerSocket();
        s.addEventListener('message', e => out.events.push(String(e.data)));
        let closeInfo = null;
        s.addEventListener('close', e => {{ closeInfo = e.code + ':' + e.reason; }});
        try {{
            await s.opened;
            {body}
        }} catch (e) {{
            out.error = String(e && e.message || e);
        }}
        await new Promise(r => setTimeout(r, 300));
        out.close = closeInfo;
        out.readyState = s.readyState;
        try {{ s.close(); }} catch (e) {{}}
        out.ok = !out.error && !closeInfo;
        return out;
    }}"""

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def server_rpc(method: Annotated[str, Field(description='HTTP method: GET, POST, PUT, DELETE, etc.')], data: Annotated[str, Field(description='Payload to send; JSON text is parsed before sending')] = "") -> str:
    """
    server-plugin: open a server socket in the preview, call
    socket.rpc.<method>(data), return the result. Server side:
    self.rpc = {method: (ctx, data) => "..."} in the x-server-plugin
    script (see server_set_code). Needs live session, saved generator
    (production server) or unsaved (editor emulator).
     Call a server function and wait for its reply. Not server_message, which sends without expecting a function result."""
    if not SESSION.running:
        return _err("No live session. Call start first.")
    body = (f"out.result = await s.rpc[{json.dumps(method)}]({_json_payload(data)});")
    result = await SESSION.evaluate(_server_socket_js(body), frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def server_message(data: Annotated[str, Field(description='Payload to send; JSON text is parsed before sending')], wait_ms: Annotated[int, Field(description='Milliseconds to wait for a reply message')] = 1500) -> str:
    """
    server-plugin: open a server socket in the preview, send a plain
    message (server self.onmessage receives {type:'message', conn, data}),
    collect any messages the server sends back for wait_ms. Needs live
    session.
     Send a plain message to the server socket. Not server_rpc, which calls a named function for a return value."""
    if not SESSION.running:
        return _err("No live session. Call start first.")
    wait_ms = max(0, min(wait_ms, 30000))
    body = (f"s.send({_json_payload(data)});"
                                                  f"await new Promise(r => setTimeout(r, {wait_ms}));")
    result = await SESSION.evaluate(_server_socket_js(body), frame="preview")
    if isinstance(result, dict) and isinstance(result.get("result"), dict):
        return json.dumps(result["result"], ensure_ascii=False, indent=2, default=str)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)


_FORUM_STORE = _os.path.expanduser("~/.perch-forum.json")
def _forum_load():
    try: return json.loads(Path(_FORUM_STORE).read_text())
    except Exception: return {}
def _forum_save(d):
    f = Path(_FORUM_STORE); f.write_text(json.dumps(d)); f.chmod(0o600)
_FORUM_JS = """async () => {
  const fid = (Object.keys(localStorage).map(k => /^f3:([^:]+):cfg$/.exec(k)).find(Boolean) || [])[1] || "";
  if (!fid) return {ok:false, error:"no f3 cfg key: is this a forum generator?"};
  if (typeof root === 'undefined' || typeof root.createServerSocket !== 'function')
    return {ok:false, error:"root.createServerSocket missing"};
  const s = root.createServerSocket();
  try {
    await s.opened;
    const ask = async (req) => JSON.parse(await s.rpc.q(JSON.stringify(req)));
    const out = await ACTION;
    return {fid, ...out};
  } catch (e) { return {ok:false, error:String(e && e.message || e)}; }
  finally { try { s.close(); } catch (e) {} }
}"""
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def forum_login(name: Annotated[str, Field(description='Forum username; password read from ~/.perch-forum-pass')]) -> str:
    """Log into the forum in the live session, store token in ~/.perch-forum.json for forum_post. Password file: read -s PW; printf %s "$PW" > ~/.perch-forum-pass; chmod 600 ~/.perch-forum-pass"""
    if not SESSION.running: return _err("No live session. Call start first.")
    pw_file = Path(_os.path.expanduser("~/.perch-forum-pass"))
    if not pw_file.exists(): return _err("~/.perch-forum-pass missing, create it in Termux first")
    password = pw_file.read_text().rstrip("\n")
    action = f"""(async () => {{
      const name = {json.dumps(name)};
      const utf8 = new TextEncoder();
      const key = await crypto.subtle.importKey("raw", utf8.encode({json.dumps(password)}.normalize("NFC")), "PBKDF2", false, ["deriveBits"]);
      const salt = utf8.encode("forum sign-in 1\\n" + fid + "\\n" + name.trim().toLowerCase());
      const bits = new Uint8Array(await crypto.subtle.deriveBits({{name:"PBKDF2", hash:"SHA-256", salt, iterations:600000}}, key, 256));
      let t = ""; for (const b of bits) t += String.fromCharCode(b);
      const proof = btoa(t).replace(/\\+/g,"-").replace(/\\//g,"_").replace(/=+$/,"");
      return await ask({{op:"login", name, proof}});
    }})()"""
    result = None
    for _attempt in range(10):
        result = await SESSION.evaluate(_FORUM_JS.replace("ACTION", action), frame="preview")
        if isinstance(result, dict) and "result" in result: result = result["result"]
        if isinstance(result, dict) and result.get("error") == "starting":
            await asyncio.sleep(max(0.2, min(3.0, (result.get("retryMs") or 1000) / 1000)))
            continue
        break
    if not isinstance(result, dict) or not result.get("ok"):
        return json.dumps(result, ensure_ascii=False, indent=2, default=str)
    store = {k: result.get(k) for k in ("fid","member","name","mod","admin","day","token")}
    store["generator"] = SESSION.generator_name
    _forum_save(store)
    return json.dumps({k: store[k] for k in ("generator","fid","member","name","mod","admin")}, indent=2)
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def forum_post(title: Annotated[str, Field(description='Post title')], body: Annotated[str, Field(description='Post body')], tags: Annotated[str, Field(description='Space-separated tags')] = "", pin: Annotated[bool, Field(description='Pin after posting (mod only)')] = True) -> str:
    """Post to the forum in the live session using the forum_login token: hello, post with autoSection, optional pin. For release announcements."""
    if not SESSION.running: return _err("No live session. Call start first.")
    store = _forum_load()
    if not store.get("token"): return _err("No stored forum token. Call forum_login first.")
    action = f"""(async () => {{
      const hello = await ask({{op:"hello", member:{int(store['member'])}, day:{json.dumps(store['day'])}, token:{json.dumps(store['token'])}}});
      if (!hello.ok) return {{ok:false, stage:"hello", hello}};
      const key = [...crypto.getRandomValues(new Uint8Array(12))].map(b => b.toString(16).padStart(2,"0")).join("");
      let post = await ask({{op:"post", key, title:{json.dumps(title)}, body:{json.dumps(body)}, autoSection:true, tags:{json.dumps(tags.split())}, as:{int(store['member'])}}});
      if (!post.ok && post.error === "ticket") {{
        const plugin = await root.dynamicImport("ai-text-plugin", "async");
        const ticket = await plugin.createTicket();
        post = await ask({{op:"post", key, title:{json.dumps(title)}, body:{json.dumps(body)}, autoSection:true, tags:{json.dumps(tags.split())}, ticket, as:{int(store['member'])}}});
      }}
      let pinOut = null;
      if (post.ok && post.id && {str(pin).lower()}) pinOut = await ask({{op:"pin", post:post.id, on:true, as:{int(store['member'])}}});
      return {{ok: !!post.ok, day:hello.day, token:hello.token, post, pin:pinOut}};
    }})()"""
    result = await SESSION.evaluate(_FORUM_JS.replace("ACTION", action), frame="preview")
    if isinstance(result, dict) and "result" in result: result = result["result"]
    if isinstance(result, dict) and result.get("token"):
        store["day"] = result.pop("day", store.get("day")); store["token"] = result.pop("token")
        _forum_save(store)
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
async def forge_kit_add(name: Annotated[str, Field(description='Generator name, the <name> in perchance.org/<name>')], alias: Annotated[str, Field(description='List name to bind forge-kit to')] = "kit") -> str:
    """Add forge-kit to a generator: inserts `kit = {import:forge-kit}` into its workspace main.pjs (after $meta). Gives saveSlots, undo, shareCard, achievements, seed, aiQueue, toast. Local edit only; push_all to publish. Idempotent."""
    try:
        if not WORKSPACE.exists(name):
            await API.pull(name, WORKSPACE.root)
        path = WORKSPACE.path_for(name) / "main.pjs"
        text = path.read_text(encoding="utf-8")
        if "{import:forge-kit}" in text:
            return _ok(name=name, already=True, note="forge-kit already imported")
        line = f"{alias} = {{import:forge-kit}}"
        lines = text.split("\n")
        insert_at = 0
        if lines and lines[0].strip() == "$meta":
            insert_at = 1
            while insert_at < len(lines) and (lines[insert_at].startswith((" ", "\t")) or not lines[insert_at].strip()):
                insert_at += 1
        lines.insert(insert_at, line)
        path.write_text("\n".join(lines), encoding="utf-8")
        return _ok(name=name, added=line, line=insert_at + 1,
                   modules=["saveSlots", "undo", "shareCard", "achievements", "seed", "aiQueue", "toast"],
                   note="local only; push_all to publish")
    except Exception as e:
        return _err(str(e), name=name)


TOOL_GROUPS = [
    ("Read & analyze", "pull fetch_generator list_src get_src workspace_status read_local outline analyze_lists audit_age_gate audit_publish grep_source find_list history generator_stats recent_generators community_posts generator_screenshot dynamic_meta stale_check import_graph fetch_generators generator_version inspect"),
    ("Edit locally", "edit_list patch_local fork_generator snapshot_generator write_local write_file_local read_file_local move_src diff_local diff_src diff"),
    ("Live session", "start status stop navigate read_live write_live patch_live copy_lines refresh console_errors autocomplete"),
    ("Sync & save", "init_src_draft inspect_src_live edit_src_live delete_src_live push_src push_all save_live undo generator_release_prepare generator_release_status generator_release_confirm list_src_live read_src_live write_src_live move_src_live"),
    ("UI automation", "eval_js snapshot shot batch generator_test generator_check click hover type_text press wait set_viewport"),
    ("Perchance AI", "generate_image generate_text ai_helper_ask ai_helper_reset_draft perchance_agent perchance_agent_tools"),
    ("Plugins", "super_fetch kv_get kv_set kv_delete kv_keys cloud_kv_get cloud_kv_set cloud_kv_entries cloud_kv_delete cloud_kv_sync editable_set editable_get dynamic_import comments_embed server_set_code server_rpc server_message forge_kit_add"),
    ("Sharing & meta", "set_meta brand_generator brand_my_generators brand_setup upload_public upload_perchance delete_upload help_tools"),
    ("Account", "check_ownership list_my_generators delete_generator rename_generator set_generator_privacy get_private_notes set_private_notes generator_folders src_revisions diff_patches duplicate_generator create_generator download_generator collab_key collab_link_add collab_link_list collab_link_remove collab_key_regenerate collab_key_delete forum_login forum_post server_state_backup server_state_restore ops_report factory_ship"),
]

def _pretty_tools() -> None:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    console = Console(stderr=True)
    groups=[(g," ".join(n for n in names.split() if _ENABLED is None or n in _ENABLED)) for g,names in TOOL_GROUPS]
    groups=[(g,n) for g,n in groups if n]
    total = sum(len(names.split()) for _, names in groups)
    console.print(Panel.fit(
        f"[bold]perch[/bold]  MCP server for Perchance.org generators\n"
        f"{total} tools  |  pull, edit on disk, push live, save, generate",
        border_style="green"))
    if console.width < 72:
        for group, names in groups:
            console.print(f"[bold cyan]{group}[/bold cyan]")
            console.print("  " + names.replace(" ", "  "), style="dim")
    else:
        table = Table(show_header=False, border_style="dim", pad_edge=False)
        for group, names in groups:
            table.add_row(f"[bold cyan]{group}[/bold cyan]", names.replace(" ", "  "))
        console.print(table)


def _doctor() -> int:
    """perch doctor: check install, browser, workspace; print MCP config."""
    import importlib.metadata as _md, platform, shutil
    ok = True
    def line(label, good, detail=""):
        nonlocal ok
        ok = ok and good
        print(f"{'ok  ' if good else 'FAIL'} {label}" + (f"  {detail}" if detail else ""))
    print(f"perch doctor  python {platform.python_version()}  {platform.system()} {platform.machine()}")
    line("python >= 3.11", sys.version_info >= (3, 11), sys.executable)
    for pkg in ("mcp", "httpx", "playwright", "pydantic", "rich", "uvicorn"):
        try:
            line(pkg, True, _md.version(pkg))
        except Exception:
            line(pkg, False, "not installed")
    node = shutil.which("node")
    print(f"{'ok  ' if node else 'warn'} node" + (f"  {node}" if node else "  not on PATH (Termux live mode needs it)"))
    bp = _os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(Path.home() / "ms-playwright")
    browsers = [p.name for p in Path(bp).glob("*")] if Path(bp).is_dir() else []
    sys_chrome = _os.environ.get("PERCH_BROWSER_PATH") or shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    line("browser", bool(browsers or sys_chrome),
         ", ".join(browsers) or sys_chrome or "none found: playwright install firefox (Termux: pkg install x11-repo chromium nodejs)")
    if not _os.environ.get("DISPLAY"):
        print(f"{'ok  ' if shutil.which('Xvfb') else 'warn'} Xvfb" + ("" if shutil.which("Xvfb") else "  no DISPLAY and no Xvfb; headed live mode may fail"))
    try:
        WORKSPACE.root.mkdir(parents=True, exist_ok=True)
        probe = WORKSPACE.root / ".doctor-probe"; probe.write_text("x"); probe.unlink()
        line("workspace writable", True, str(WORKSPACE.root))
    except Exception as e:
        line("workspace writable", False, str(e))
    server_py = Path(__file__).resolve()
    cmd = [sys.executable, str(server_py)] if server_py.name == "server.py" and "site-packages" not in str(server_py) else ["perch"]
    print("\nMCP config (Claude Code / Cursor / generic):")
    print(json.dumps({"mcpServers": {"perch": {"command": cmd[0], "args": cmd[1:]}}}, indent=2))
    print("\nRead-only variant: add \"--read-only\" to args. Smaller context: \"--profile=core\".")
    _tok = _os.environ.get("PERCH_HTTP_TOKEN")
    print(f"\nHTTP transport: bind {'localhost' if _HTTP_HOST == '127.0.0.1' else _HTTP_HOST}:{_HTTP_PORT}  token {'set' if _tok else 'not set (loopback only)'}")
    print("  start:  PERCH_HTTP_TOKEN=<secret> perch --http --profile=live")
    print("  client: claude mcp add --transport http perch https://your-host.example/mcp --header \"Authorization: Bearer <secret>\"")
    print("\nAll good." if ok else "\nFix the FAIL lines above, then re-run: perch doctor")
    return 0 if ok else 1

def _run_http() -> None:
    import hmac
    token = _os.environ.get("PERCH_HTTP_TOKEN", "")
    loopback = _HTTP_HOST in ("127.0.0.1", "localhost", "::1")
    if not loopback and not token:
        raise SystemExit("perch: --http on non-loopback host requires PERCH_HTTP_TOKEN")
    if _os.environ.get("PERCH_HTTP_ALLOWED_HOSTS") and not token:
        raise SystemExit("perch: PERCH_HTTP_ALLOWED_HOSTS set (tunnel/proxy) requires PERCH_HTTP_TOKEN")
    if _PROFILE == "full" and not _READONLY and _os.environ.get("PERCH_HTTP_ALLOW_FULL") != "1":
        raise SystemExit("perch: --profile=full over HTTP refused; set PERCH_HTTP_ALLOW_FULL=1 to override")
    mcp.settings.host = _HTTP_HOST
    mcp.settings.port = _HTTP_PORT
    if _os.environ.get("PERCH_HTTP_STATELESS","").strip().lower() in ("1","true","yes","on"):
        mcp.settings.stateless_http = True
        mcp.settings.json_response = True
    allowed = [h.strip() for h in _os.environ.get("PERCH_HTTP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    cors_origins = [o.strip() for o in _os.environ.get("PERCH_HTTP_CORS_ORIGINS", "").split(",") if o.strip()]
    ts = getattr(mcp.settings, "transport_security", None)
    if ts is not None and (allowed or cors_origins):
        if allowed:
            ts.allowed_hosts = allowed
        origins = ["https://" + h for h in allowed] + [o for o in cors_origins if "*" not in o]
        if origins:
            ts.allowed_origins = origins
    app = mcp.streamable_http_app()

    cors_origins = [o.strip() for o in _os.environ.get("PERCH_HTTP_CORS_ORIGINS", "").split(",") if o.strip()]

    async def guarded(scope, receive, send):
        # Browser MCP clients (e.g. a Perchance gen) need CORS.
        # Opt-in only: PERCH_HTTP_CORS_ORIGINS=https://perchance.org
        req_headers = dict(scope.get("headers") or []) if scope.get("type") == "http" else {}
        origin = req_headers.get(b"origin", b"").decode("latin-1")
        cors_ok = bool(origin) and any(__import__("fnmatch").fnmatch(origin, o) for o in cors_origins)
        cors_headers = []
        if cors_ok:
            cors_headers = [
                (b"access-control-allow-origin", origin.encode("latin-1")),
                (b"access-control-expose-headers", b"Mcp-Session-Id"),
                (b"access-control-allow-private-network", b"true"),
                (b"vary", b"Origin"),
            ]
        if cors_ok and scope.get("method") == "OPTIONS":
            await send({"type": "http.response.start", "status": 204,
                        "headers": cors_headers + [
                            (b"access-control-allow-methods", b"GET, POST, DELETE, OPTIONS"),
                            (b"access-control-allow-headers",
                             b"Content-Type, Accept, Authorization, Mcp-Session-Id, MCP-Protocol-Version, Last-Event-ID"),
                            (b"access-control-max-age", b"86400"),
                            (b"content-length", b"0"),
                        ]})
            await send({"type": "http.response.body", "body": b""})
            return
        if cors_headers:
            _send = send
            async def send(message):
                if message.get("type") == "http.response.start":
                    message = dict(message)
                    message["headers"] = list(message.get("headers") or []) + cors_headers
                await _send(message)
        if scope.get("type") == "http" and scope.get("path") == "/healthz":
            body = b'{"ok": true}'
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
        if token and scope.get("type") == "http":
            headers = dict(scope.get("headers") or [])
            given = headers.get(b"authorization", b"").decode("latin-1")
            if not hmac.compare_digest(given, "Bearer " + token):
                body = b'{"error": "unauthorized"}'
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": body})
                return
        if cors_ok:
            scope = dict(scope)
            scope["headers"] = [(k, v) for k, v in scope.get("headers") or [] if k != b"origin"]
        await app(scope, receive, send)

    import uvicorn
    mode = "read-only" if _READONLY else _PROFILE
    print(f"perch HTTP on http://{_HTTP_HOST}:{_HTTP_PORT}/mcp profile={mode} auth={'on' if token else 'off (loopback)'}", file=sys.stderr)
    uvicorn.run(guarded, host=_HTTP_HOST, port=_HTTP_PORT, log_level="warning")

def main() -> None:
    if _UI_COMMAND:
        from ui import serve
        serve(WORKSPACE, _READ_ONLY, _CORE, _LIVE, TOOL_GROUPS)
        return
    if sys.argv[1:2] in (["doctor"], ["--doctor"]):
        raise SystemExit(_doctor())
    if "--tools" in sys.argv[1:]:
        _pretty_tools()
        return
    if _HTTP:
        _run_http()
        return
    if sys.stdin.isatty() and sys.stderr.isatty():
        _pretty_tools()
        print("Waiting for an MCP client on stdio... Ctrl+C to stop.", file=sys.stderr)
    mcp.run()



if __name__ == "__main__":
    main()
