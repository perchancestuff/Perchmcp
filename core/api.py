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
- GET /api/getGeneratorHtml?generatorName=NAME
      → HTML panel (output / index.html)
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import httpx

BASE = "https://perchance.org"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)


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
                follow_redirects=True,
            )
        return self._client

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
        url = f"{BASE}/api/getGeneratorsAndDependencies?generatorNames={name}"
        try:
            r = await client.get(url)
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
        except Exception:
            pass

        # Fallback: plain-text lists download
        url2 = f"{BASE}/api/downloadGenerator?generatorName={name}&listsOnly=true"
        try:
            r2 = await client.get(url2)
            if r2.status_code == 200 and r2.text.strip():
                return {
                    "ok": True,
                    "name": name,
                    "code": r2.text,
                    "imports": [],
                    "source": "downloadGenerator?listsOnly=true",
                }
        except Exception as e:
            return {"ok": False, "name": name, "error": str(e)}

        return {
            "ok": False,
            "name": name,
            "error": f"Generator '{name}' not found or empty via public list APIs",
        }

    async def fetch_html(self, name: str) -> dict[str, Any]:
        """Fetch HTML panel (index.html / outputTemplate) via getGeneratorHtml."""
        client = await self._get_client()
        url = f"{BASE}/api/getGeneratorHtml?generatorName={name}"
        try:
            r = await client.get(url)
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
            "ok": bool(model or output),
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
    ) -> dict[str, Any]:
        """Pull authoritative source into a local workspace."""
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
            gen_dir.mkdir(parents=True, exist_ok=True)

            model_path = gen_dir / "main.pjs"
            output_path = gen_dir / "index.html"
            model_path.write_text(model, encoding="utf-8")
            output_path.write_text(output, encoding="utf-8")

            result["files"] = {
                "model": str(model_path),
                "output": str(output_path),
            }
            result["workspace"] = str(gen_dir)

        return result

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
            r = await client.get(f"{BASE}/api/generatorPageDataVersion/{name}")
            if r.status_code != 200:
                return {"ok": False, "name": name,
                        "error": f"generatorPageDataVersion HTTP {r.status_code}"}
            v = r.json()
        except Exception as e:
            return {"ok": False, "name": name, "error": str(e)}
        last = v.get("lastEditTime")
        suffix = "{}-{}-{}-{}".format(
            last, v.get("saveCount", 1),
            v.get("editorPayloadRevision", 2), v.get("schema", 2))
        url = f"{BASE}/api/generatorPageData/{name}/{suffix}"
        try:
            r = await client.get(url)
            if r.status_code != 200:
                return {"ok": False, "name": name, "version": v,
                        "error": f"generatorPageData HTTP {r.status_code}",
                        "source": url}
            data = r.json()
        except Exception as e:
            return {"ok": False, "name": name, "version": v, "error": str(e)}
        gen = data.get("generator") or {}
        manifest = gen.get("srcManifest") or data.get("srcManifest") or {}
        if not isinstance(manifest, dict):
            manifest = {}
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
        url = f"https://user.uploads.dev/file/{key}"
        client = await self._get_client()
        try:
            r = await client.get(url)
        except Exception as e:
            return {"ok": False, "name": name, "path": path, "error": str(e)}
        if r.status_code != 200:
            return {"ok": False, "name": name, "path": path, "key": key,
                    "error": f"uploads HTTP {r.status_code}", "source": url}
        content = r.content
        expected = entry.get("size")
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
