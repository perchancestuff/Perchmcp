"""
Browser-free Perchance API access.

Stable public endpoints (documented in platform plugins):
  - GET /api/getGeneratorsAndDependencies?generatorNames=NAME
      → JSON { success, generators: { NAME: { name, code, imports } } }
      `code` is the lists pane (main.pjs). Public + backwards-compatible.
  - GET /api/downloadGenerator?generatorName=NAME&listsOnly=true
      → plain-text lists (fallback)
  - GET /api/generatorPageDataVersion/NAME
  -> { lastEditTime, saveCount, editorPayloadRevision, schema, isPrivate }
- GET /api/generatorPageData/NAME/<lastEditTime>-<saveCount>-<rev>-<schema>
  -> { generator: { modelText, outputTemplate, srcManifest: {path:{key,size}} } }
  Saved src bytes: https://user.uploads.dev/file/<key>
- GET /api/getGeneratorStats?name=NAME -> views, lastEditTime, metaData, publicId
- GET /api/getGeneratorList -> recently updated generators feed
- GET /api/getCommunityData -> community forum post titles
- GET /api/getDynamicMetaData?__generatorName=NAME&... -> rendered dynamic $meta
- POST /api/checkGeneratorOwnership {email, sessionToken, generatorName} (in-page only)
- POST /api/getGeneratorPageData {generatorName} -> authoritative record + dependencies
- GET /api/generatorAppManifest?name=NAME -> PWA manifest (not used)
- GET /api/getGeneratorScreenshot?generatorName=NAME -> 302 to blobs.perchance.org/generator-screenshots/NAME (og:image JPEG)
- Audited, not used: alc/ce/count/cv/ss/aiAgent clientLog (analytics/ad infra),
  getAccessCodeForAdPoweredStuff + serverPluginDevGrant (internal auth plumbing),
  clearCacheIfGeneratorOrImportsHaveBeenUpdated (cache check, returns bool)
- GET /api/getGeneratorHtml?generatorName=NAME
      → HTML panel (output / index.html)
"""

from __future__ import annotations

import hashlib
from urllib.parse import quote as _q
from pathlib import Path
from typing import Any

import httpx

BASE = "https://perchance.org"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


class _DownloadError(ValueError):
    def __init__(self, msg, received=0):
        super().__init__(msg)
        self.received = received

def _api_guard(fn):
    import functools
    @functools.wraps(fn)
    async def wrap(self, *a, **kw):
        try:
            r = await fn(self, *a, **kw)
        except Exception as e:
            out = {"ok": False, "error": str(e)}
            if a and isinstance(a[0], str): out["name"] = a[0]
            return out
        return r if isinstance(r, dict) else {"ok": False, "error": "unexpected response"}
    return wrap


class PerchanceAPI:
    """Browser-free access to generator source."""

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json, text/plain, text/html, */*",
                    "Referer": "https://perchance.org/",
                },
                follow_redirects=False,
            )
        return self._client

    @staticmethod
    def _allowed_url(url: str) -> bool:
        from urllib.parse import urlparse
        u = urlparse(url); host = (u.hostname or "").lower()
        return u.scheme == "https" and (host == "perchance.org" or host.endswith(".perchance.org")
                                        or host == "uploads.dev" or host.endswith(".uploads.dev"))

    async def _send(self, method: str, url: str, **kw):
        """Request with manual redirects; every hop must stay on allowed hosts."""
        from urllib.parse import urljoin
        client = await self._get_client()
        for _ in range(6):
            if not self._allowed_url(url):
                raise ValueError(f"URL host not allowed: {url[:120]}")
            r = await client.request(method, url, **kw)
            loc = r.headers.get("location")
            if r.status_code in (301, 302, 303, 307, 308) and loc:
                url = urljoin(url, loc)
                kw.pop("params", None)
                if r.status_code == 303 or (r.status_code in (301, 302) and method == "POST"):
                    method = "GET"; kw = {k: v for k, v in kw.items() if k in ("headers",)}
                continue
            return r
        raise ValueError("too many redirects")

    async def _download_capped(self, url: str, cap: int = 50_000_000):
        """Stream a download with validated redirects and a hard size cap."""
        from urllib.parse import urljoin
        client = await self._get_client()
        for _ in range(6):
            if not self._allowed_url(url):
                raise ValueError(f"URL host not allowed: {url[:120]}")
            async with client.stream("GET", url) as r:
                loc = r.headers.get("location")
                if r.status_code in (301, 302, 303, 307, 308) and loc:
                    url = urljoin(url, loc); continue
                if r.status_code != 200:
                    return r.status_code, b""
                chunks, total = [], 0
                try:
                    async for chunk in r.aiter_bytes(65536):
                        if total + len(chunk) > cap:
                            raise _DownloadError(
                                f"download exceeds {cap} byte cap", total + len(chunk))
                        total += len(chunk)
                        chunks.append(chunk)
                except _DownloadError:
                    raise
                except Exception as e:
                    raise _DownloadError(str(e), total) from e
                return 200, b"".join(chunks)
        raise ValueError("too many redirects")

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def fetch_lists(self, name: str) -> dict[str, Any]:
        """
        Fetch lists pane (main.pjs) via the stable dependencies API.
        Returns {ok, name, code, imports, source}.
        """
        client = await self._get_client()

        # Primary: official stable endpoint used by dynamic-import-plugin
        primary_error = None
        url = f"{BASE}/api/getGeneratorsAndDependencies?generatorNames={_q(name, safe='')}"
        try:
            r = await self._send("GET", url)
            if r.status_code == 200:
                data = r.json()
                gens = data.get("generators") or {}
                entry = None
                if isinstance(gens, dict):
                    entry = gens.get(name)
                elif isinstance(gens, list):
                    for g in gens:
                        if isinstance(g, dict) and g.get("name") == name:
                            entry = g
                            break
                if entry and entry.get("code") is not None:
                    return {
                        "ok": True,
                        "name": name,
                        "code": entry.get("code") or "",
                        "imports": entry.get("imports") or [],
                        "source": "getGeneratorsAndDependencies",
                        "raw_keys": list(entry.keys()) if isinstance(entry, dict) else [],
                    }
        except Exception as e:
            primary_error = str(e)

        # Fallback: plain-text lists download
        url2 = f"{BASE}/api/downloadGenerator?generatorName={_q(name, safe='')}&listsOnly=true"
        try:
            r2 = await self._send("GET", url2)
            if r2.status_code == 200 and r2.text.strip():
                return {
                    "ok": True,
                    "name": name,
                    "code": r2.text,
                    "imports": [],
                    "source": "downloadGenerator?listsOnly=true",
                }
        except Exception as e:
            return {"ok": False, "name": name, "error": f"{e} (primary: {primary_error})"}

        return {
            "ok": False,
            "name": name,
            "error": f"Generator '{name}' not found or empty via public list APIs (primary: {primary_error})",
        }

    async def fetch_html(self, name: str) -> dict[str, Any]:
        """Fetch HTML panel (index.html / outputTemplate) via getGeneratorHtml."""
        client = await self._get_client()
        url = f"{BASE}/api/getGeneratorHtml?generatorName={_q(name, safe='')}"
        try:
            r = await self._send("GET", url)
            if r.status_code == 200:
                text = r.text
                return {
                    "ok": True,
                    "name": name,
                    "html": text,
                    "length": len(text),
                    "source": "getGeneratorHtml",
                }
            return {
                "ok": False,
                "name": name,
                "error": f"getGeneratorHtml HTTP {r.status_code}",
            }
        except Exception as e:
            return {"ok": False, "name": name, "error": str(e)}

    async def fetch_generator(self, name: str) -> dict[str, Any]:
        """Fetch both panes. modelText = lists code, outputTemplate = HTML panel."""
        lists = await self.fetch_lists(name)
        html = await self.fetch_html(name)

        model = lists.get("code") or "" if lists.get("ok") else ""
        output = html.get("html") or "" if html.get("ok") else ""

        return {
            "ok": bool(lists.get("ok") and html.get("ok")),
            "name": name,
            "modelText": model,
            "outputTemplate": output,
            "imports": lists.get("imports") or [],
            "lists_source": lists.get("source"),
            "html_source": html.get("source"),
            "lists_ok": lists.get("ok"),
            "html_ok": html.get("ok"),
            "lists_error": lists.get("error"),
            "html_error": html.get("error"),
        }

    async def pull(
        self,
        name: str,
        workspace: Path,
        *,
        write_files: bool = True,
        include_src: bool = True,
    ) -> dict[str, Any]:
        """Pull authoritative source into a local workspace.

        include_src also downloads saved src/ files (srcManifest) into
        <workspace>/<name>/src/. Stale local src files not in the
        manifest are reported, never deleted.
        """
        data = await self.fetch_generator(name)
        model = data.get("modelText") or ""
        output = data.get("outputTemplate") or ""

        result: dict[str, Any] = {
            "ok": data.get("ok", False),
            "name": name,
            "model_lines": model.count("\n") + (1 if model else 0),
            "output_lines": output.count("\n") + (1 if output else 0),
            "model_sha256": hashlib.sha256(model.encode()).hexdigest()[:16] if model else None,
            "output_sha256": hashlib.sha256(output.encode()).hexdigest()[:16] if output else None,
            "lists_source": data.get("lists_source"),
            "html_source": data.get("html_source"),
            "imports": data.get("imports") or [],
            "files": {},
        }
        if not data.get("ok"):
            result["error"] = data.get("lists_error") or data.get("html_error") or "pull failed"
            return result

        if write_files:
            workspace.mkdir(parents=True, exist_ok=True)
            gen_dir = workspace / name
            if gen_dir.is_symlink():
                result["error"] = f"generator dir is a symlink, refusing pull: {gen_dir}"; return result
            gen_dir.mkdir(parents=True, exist_ok=True)

            model_path = gen_dir / "main.pjs"
            output_path = gen_dir / "index.html"
            _panes = ((model_path, model), (output_path, output))
            _orig = {p: (p.read_bytes() if p.is_file() else None) for p, _ in _panes}
            try:
                for _path, _text in _panes:
                    _path.with_suffix(_path.suffix + ".tmp").write_text(_text, encoding="utf-8")
                for _path, _text in _panes:
                    _path.with_suffix(_path.suffix + ".tmp").replace(_path)
            except Exception as e:
                _rb_failed = []
                for _path, _old in _orig.items():
                    try:
                        if _old is None:
                            _path.unlink(missing_ok=True)
                        else:
                            _path.write_bytes(_old)
                    except Exception as _re:
                        _rb_failed.append(f"{_path.name}: {_re}")
                    try:
                        _path.with_suffix(_path.suffix + ".tmp").unlink(missing_ok=True)
                    except Exception:
                        pass
                result["ok"] = False
                result["error"] = f"pane write failed: {e}" + (
                    "; ROLLBACK FAILED for " + ", ".join(_rb_failed)
                    if _rb_failed else "; rolled back")
                if _rb_failed:
                    result["rollback_failed"] = _rb_failed
                return result

            result["files"] = {
                "model": str(model_path),
                "output": str(output_path),
            }
            result["workspace"] = str(gen_dir)
        if include_src:
            gen_dir = workspace / name
            result["src"] = await self._pull_src(
                name, gen_dir if write_files else None)
            if not result["src"].get("ok"):
                result["ok"] = False
                result["partial"] = True
                result["error"] = "panes pulled but src incomplete; baseline not updated"
        return result

    async def _pull_src(self, name: str, gen_dir: Path | None) -> dict[str, Any]:
        from pathlib import PurePosixPath
        m = await self._fetch_src_manifest(name)
        if not m.get("ok"):
            return {"ok": False, "error": m.get("error"),
                    "file_count": 0, "files": {}}
        manifest = m["manifest"] or {}
        _total = sum(int((e or {}).get("size") or 0) for e in manifest.values())
        if _total > 200_000_000:
            return {"ok": False, "error": f"src manifest total {_total} bytes exceeds 200MB pull cap",
                    "file_count": 0, "files": {}}
        client = await self._get_client()
        files: dict[str, Any] = {}
        errors: dict[str, str] = {}
        import asyncio, json as _json
        key_cache = {}
        cache_path = gen_dir / ".perch-src-keys.json" if gen_dir else None
        if cache_path and cache_path.is_file():
            try: key_cache = _json.loads(cache_path.read_text())
            except Exception: key_cache = {}
        def _is_link(_p):
            try:
                if _p.is_symlink():
                    return True
                _ij = getattr(_p, "is_junction", None)
                if _ij is not None and _ij():
                    return True
                import os as _os
                return bool(getattr(_os.lstat(_p), "st_file_attributes", 0) & 0x400)
            except OSError:
                return False
        import unicodedata as _ud
        _canon, _dupes = {}, set()
        for _mp in manifest:
            _c = _ud.normalize("NFC", _mp).casefold()
            if _c in _canon: _dupes.update((_canon[_c], _mp))
            else: _canon[_c] = _mp
        sem = asyncio.Semaphore(16)
        budget = [0]  # reserved actual bytes, cap 200MB
        async def one(path, entry):
            pp = PurePosixPath(path)
            if pp.is_absolute() or ".." in pp.parts or chr(92) in path or not pp.parts \
                    or ":" in pp.parts[0]:
                return path, None, "unsafe path rejected"
            if path in _dupes:
                return path, None, "manifest path collides with another entry on case/Unicode-insensitive filesystems"
            if gen_dir is not None:
                if _is_link(gen_dir):
                    return path, None, "symlink/junction generator directory rejected"
                _cur = gen_dir
                for _part in ("src",) + pp.parts:
                    _cur = _cur / _part
                    if _is_link(_cur):
                        return path, None, f"symlink/junction in src path rejected: {_part}"
            key = (entry or {}).get("key")
            if not key or "/" in str(key) or ".." in str(key):
                return path, None, "missing/unsafe key"
            expected0 = (entry or {}).get("size")
            if gen_dir is not None and key_cache.get(path) == key:
                dest0 = gen_dir.joinpath("src", *pp.parts)
                if dest0.is_file() and (expected0 is None or dest0.stat().st_size == int(expected0)):
                    return path, {"key": key, "size": dest0.stat().st_size,
                                  "size_verified": True, "skipped": True,
                                  "local": str(dest0)}, None
            async with sem:
                reserve = min(50_000_000, int(expected0) if expected0 else 50_000_000, 200_000_000 - budget[0])
                if reserve <= 0:
                    return path, None, "aggregate 200MB src download cap reached"
                budget[0] += reserve
                try:
                    status, content = await self._download_capped(
                        f"https://user.uploads.dev/file/{_q(key, safe='')}", cap=reserve)
                    if status != 200:
                        budget[0] -= reserve
                        return path, None, f"uploads HTTP {status}"
                except Exception as e:
                    budget[0] -= reserve - getattr(e, "received", 0)
                    return path, None, str(e)
                budget[0] -= reserve - len(content)
            expected = (entry or {}).get("size")
            if expected is not None and len(content) != int(expected):
                return path, None, f"size mismatch: manifest {expected}, got {len(content)}"
            info = {"key": key, "size": len(content),
                    "size_verified": expected is None or len(content) == int(expected),
                    "sha256": hashlib.sha256(content).hexdigest()}
            if gen_dir is not None:
                dest = gen_dir.joinpath("src", *pp.parts)
                _cur = gen_dir
                for _part in ("src",) + pp.parts:
                    _cur = _cur / _part
                    if _is_link(_cur):
                        return path, None, f"symlink/junction appeared in src path, write refused: {_part}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                _cur = gen_dir
                for _part in ("src",) + pp.parts[:-1]:
                    _cur = _cur / _part
                    if _is_link(_cur):
                        return path, None, f"symlink/junction appeared in src path, write refused: {_part}"
                import os as _os
                _flags = _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC
                _flags |= getattr(_os, "O_NOFOLLOW", 0)
                _fd = _os.open(dest, _flags, 0o644)
                try:
                    _view = memoryview(content)
                    while _view:
                        _n = _os.write(_fd, _view)
                        if _n <= 0: raise OSError("short write to src file")
                        _view = _view[_n:]
                finally:
                    _os.close(_fd)
                info["local"] = str(dest)
            return path, info, None
        for path, info, err in await asyncio.gather(
                *(one(p, e) for p, e in sorted(manifest.items()))):
            if err: errors[path] = err
            else: files[path] = info
        if cache_path and not cache_path.is_symlink():
            cache_path.write_text(_json.dumps(
                {p: i["key"] for p, i in files.items()}, indent=1))
        stale: list[str] = []
        if gen_dir is not None:
            src_dir = gen_dir / "src"
            if src_dir.is_dir():
                for f in sorted(src_dir.rglob("*")):
                    if f.is_file():
                        rel = f.relative_to(src_dir).as_posix()
                        if rel not in manifest:
                            stale.append(rel)
        return {"ok": not errors, "file_count": len(files),
                "total_bytes": sum(f["size"] for f in files.values()),
                "skipped_unchanged": sum(1 for f in files.values() if f.get("skipped")),
                "files": files if len(files) <= 50 else {},
                "files_omitted": 0 if len(files) <= 50 else len(files),
                "errors": errors, "stale_local": stale,
                "source": m.get("source")}

    async def _fetch_src_manifest(self, name: str) -> dict[str, Any]:
        """Saved src/ manifest via generatorPageData (browser-free).

        Flow: generatorPageDataVersion -> lastEditTime/saveCount/
        editorPayloadRevision/schema, then
        generatorPageData/<name>/<lastEditTime>-<saveCount>-<rev>-<schema>
        whose generator.srcManifest maps path -> {key, size}.
        File bytes live at https://user.uploads.dev/file/<key>.
        """
        client = await self._get_client()
        try:
            r = await self._send("GET", f"{BASE}/api/generatorPageDataVersion/{_q(name, safe='')}")
            if r.status_code != 200:
                return {"ok": False, "name": name,
                        "error": f"generatorPageDataVersion HTTP {r.status_code}"}
            v = r.json()
        except Exception as e:
            return {"ok": False, "name": name, "error": str(e)}
        if not isinstance(v, dict):
            return {"ok": False, "name": name, "error": "generatorPageDataVersion: unexpected response"}
        last = v.get("lastEditTime")
        suffix = "{}-{}-{}-{}".format(
            last, v.get("saveCount", 1),
            v.get("editorPayloadRevision", 2), v.get("schema", 2))
        url = f"{BASE}/api/generatorPageData/{_q(name, safe='')}/{_q(suffix, safe='')}"
        try:
            r = await self._send("GET", url)
            if r.status_code != 200:
                return {"ok": False, "name": name, "version": v,
                        "error": f"generatorPageData HTTP {r.status_code}",
                        "source": url}
            data = r.json()
        except Exception as e:
            return {"ok": False, "name": name, "version": v, "error": str(e)}
        if not isinstance(data, dict): data = {}
        gen = data.get("generator") if isinstance(data.get("generator"), dict) else {}
        manifest = gen.get("srcManifest") or data.get("srcManifest") or {}
        if not isinstance(manifest, dict): manifest = {}
        clean = {}
        for _path, _e in manifest.items():
            if not isinstance(_path, str) or not isinstance(_e, dict): continue
            _key = _e.get("key")
            if not isinstance(_key, str) or not _key: continue
            _size = _e.get("size")
            try: _size = int(_size) if _size is not None else None
            except (TypeError, ValueError): _size = None
            if _size is not None and _size < 0: _size = None
            clean[_path] = {"key": _key, "size": _size}
        manifest = clean
        return {"ok": True, "name": name, "version": v,
                "manifest": manifest, "source": url,
                "is_private": v.get("isPrivate", gen.get("isPrivate"))}

    async def list_src(self, name: str) -> dict[str, Any]:
        """Browser-free list of saved src/ files (path -> {key,size}).

        Owner-saved files only; collab-pending/unsaved draft files are
        not in srcManifest and require a live session (list_src_live).
        """
        m = await self._fetch_src_manifest(name)
        if not m.get("ok"):
            return m
        files = m["manifest"]
        return {
            "ok": True, "name": name, "files": files,
            "file_count": len(files),
            "total_bytes": sum(int((e or {}).get("size") or 0)
                               for e in files.values()),
            "last_edit_time": (m.get("version") or {}).get("lastEditTime"),
            "is_private": m.get("is_private"),
            "source": m.get("source"),
        }

    async def fetch_src_file(self, name: str, path: str) -> dict[str, Any]:
        """Browser-free fetch of one saved src/ file by path.

        Resolves path -> key via srcManifest, downloads
        user.uploads.dev/file/<key>, verifies size when known.
        """
        from pathlib import PurePosixPath as _PP
        _pp = _PP(path)
        if _pp.is_absolute() or ".." in _pp.parts or chr(92) in path or not _pp.parts:
            return {"ok": False, "name": name, "path": path, "error": "unsafe src path"}
        m = await self._fetch_src_manifest(name)
        if not m.get("ok"):
            return {**m, "path": path}
        entry = (m["manifest"] or {}).get(path)
        if not entry or not entry.get("key"):
            return {"ok": False, "name": name, "path": path,
                    "error": "path not in saved srcManifest "
                             "(unsaved/collab-pending needs live session)",
                    "available": sorted((m["manifest"] or {}).keys())}
        key = entry["key"]
        if "/" in str(key) or ".." in str(key) or chr(92) in str(key):
            return {"ok": False, "name": name, "path": path, "error": "unsafe key in manifest"}
        url = f"https://user.uploads.dev/file/{_q(key, safe='')}"
        client = await self._get_client()
        try:
            status, content = await self._download_capped(url)
        except Exception as e:
            return {"ok": False, "name": name, "path": path, "error": str(e)}
        if status != 200:
            return {"ok": False, "name": name, "path": path, "key": key,
                    "error": f"uploads HTTP {status}", "source": url}
        expected = entry.get("size")
        if expected is not None and len(content) != int(expected):
            return {"ok": False, "name": name, "path": path, "key": key,
                    "error": f"size mismatch: manifest {expected}, got {len(content)}", "source": url}
        out: dict[str, Any] = {
            "ok": True, "name": name, "path": path, "key": key,
            "size": len(content), "expected_size": expected,
            "size_verified": expected is None or len(content) == int(expected),
            "sha256": hashlib.sha256(content).hexdigest(),
            "source": url,
        }
        try:
            out["content"] = content.decode("utf-8")
            out["binary"] = False
        except UnicodeDecodeError:
            import base64
            out["content"] = None
            out["content_b64"] = base64.b64encode(content).decode()
            out["binary"] = True
        return out

    @_api_guard
    async def generator_stats(self, name: str) -> dict[str, Any]:
        """GET /api/getGeneratorStats?name=NAME -> views, lastEditTime, metaData, publicId."""
        client = await self._get_client()
        r = await self._send("GET", f"{BASE}/api/getGeneratorStats", params={"name": name})
        if r.status_code != 200:
            return {"ok": False, "name": name, "error": f"HTTP {r.status_code}"}
        data = r.json()
        if data.get("status") != "success":
            return {"ok": False, "name": name, "error": data.get("status") or "not found"}
        return {**(data.get("data") if isinstance(data.get("data"), dict) else {}), "ok": True, "name": name}

    @_api_guard
    async def recent_generators(self) -> dict[str, Any]:
        """GET /api/getGeneratorList -> recently updated generators (name, views, lastEditTime, metaData)."""
        client = await self._get_client()
        r = await self._send("GET", f"{BASE}/api/getGeneratorList",
                             headers={"Referer": f"{BASE}/generators"})
        if r.status_code != 200:
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        data = r.json()
        if data.get("status") != "success":
            return {"ok": False, "error": data.get("status") or "unexpected response"}
        return {"ok": True, "generators": data.get("generators") or []}

    @_api_guard
    async def community_posts(self) -> dict[str, Any]:
        """GET /api/getCommunityData -> recent community forum post titles + ages."""
        client = await self._get_client()
        r = await self._send("GET", f"{BASE}/api/getCommunityData")
        if r.status_code != 200:
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        data = r.json()
        if data.get("status") != "success":
            return {"ok": False, "error": data.get("status") or "unexpected response"}
        return {**(data.get("data") if isinstance(data.get("data"), dict) else {}), "ok": True}

    async def generator_screenshot(self, name: str) -> dict[str, Any]:
        """GET blobs.perchance.org/generator-screenshots/NAME -> og:image JPEG bytes."""
        try:
            status, content = await self._download_capped(
                f"https://blobs.perchance.org/generator-screenshots/{_q(name, safe='')}", cap=20_000_000)
        except Exception as e:
            return {"ok": False, "name": name, "error": str(e)}
        if status != 200 or not content:
            return {"ok": False, "name": name, "error": f"HTTP {status} (no screenshot?)"}
        return {"ok": True, "name": name, "bytes": content, "content_type": "image/jpeg"}

    @_api_guard
    async def dynamic_meta(self, name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """GET /api/getDynamicMetaData?__generatorName=NAME&... -> rendered title/description/image."""
        client = await self._get_client()
        q = {**(params or {}), "__generatorName": name}
        r = await self._send("GET", f"{BASE}/api/getDynamicMetaData", params=q)
        if r.status_code != 200:
            return {"ok": False, "name": name, "error": f"HTTP {r.status_code}"}
        data = r.json()
        if not data.get("success"):
            return {"ok": False, "name": name, "error": "no dynamic meta for this generator/params"}
        return {**{k: v for k, v in data.items() if k not in ("success","ok","name")}, "ok": True, "name": name}

    @_api_guard
    async def page_data_meta(self, name: str) -> dict[str, Any]:
        """POST /api/getGeneratorPageData -> authoritative generator record; meta fields only here."""
        client = await self._get_client()
        r = await self._send("POST", f"{BASE}/api/getGeneratorPageData", json={"generatorName": name})
        if r.status_code != 200:
            return {"ok": False, "name": name, "error": f"HTTP {r.status_code}"}
        data = r.json()
        g = data.get("generator") or {}
        if data.get("status") != "success" or not g:
            return {"ok": False, "name": name, "error": data.get("status") or "not found"}
        return {"ok": True, "id": g.get("id"), "imports": g.get("imports") or [],
                "is_private": g.get("isPrivate"), "collab_edit_enabled": g.get("collabEditModeIsEnabled"),
                "save_count": g.get("saveCount"), "rename_revision": g.get("renameRevision"),
                "editor_payload_revision": g.get("editorPayloadRevision"),
                "src_files": sorted((g.get("srcManifest") or {}).keys()),
                "dependencies": [d.get("name") for d in data.get("dependencies") or []]}

    @_api_guard
    async def dependencies(self, name: str) -> dict[str, Any]:
        """POST /api/getGeneratorPageData -> direct imports + dependency source sizes."""
        client = await self._get_client()
        r = await self._send("POST", f"{BASE}/api/getGeneratorPageData", json={"generatorName": name})
        if r.status_code != 200:
            return {"ok": False, "name": name, "error": f"HTTP {r.status_code}"}
        data = r.json()
        g = data.get("generator") or {}
        if data.get("status") != "success" or not g:
            return {"ok": False, "name": name, "error": data.get("status") or "not found"}
        return {"ok": True, "name": name, "imports": g.get("imports") or [],
                "model_chars": len(g.get("modelText") or ""),
                "output_chars": len(g.get("outputTemplate") or ""),
                "dependencies": [{"name": d.get("name"),
                                  "model_chars": len(d.get("modelText") or "")}
                                 for d in data.get("dependencies") or []]}
