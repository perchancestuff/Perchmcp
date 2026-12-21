"""
Browser-free Perchance API access.

Stable public endpoints (documented in platform plugins):
  - GET /api/getGeneratorsAndDependencies?generatorNames=NAME
      → JSON { success, generators: { NAME: { name, code, imports } } }
      `code` is the lists pane (main.pjs). Public + backwards-compatible.
  - GET /api/downloadGenerator?generatorName=NAME&listsOnly=true
      → plain-text lists (fallback)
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

    async def list_src(self, name: str) -> dict[str, Any]:
        """Src listing is not a stable public API — be honest."""
        return {
            "ok": False,
            "name": name,
            "error": (
                "No stable public src/ listing API. "
                "Collab pending files require a live editor session."
            ),
            "hint": "Use start + eval_js against window.srcState for room state.",
        }

    async def fetch_src_file(self, name: str, path: str) -> dict[str, Any]:
        """Best-effort single src file fetch."""
        client = await self._get_client()
        candidates = [
            f"{BASE}/api/getSrcFile?generatorName={name}&path={path}",
            f"https://user.uploads.perchance.org/{name}/{path}",
            f"https://user.uploads.dev/file/{path}",
        ]
        for url in candidates:
            try:
                r = await client.get(url)
                if r.status_code == 200 and len(r.content) > 0:
                    try:
                        text = r.text
                    except Exception:
                        text = None
                    return {
                        "ok": True,
                        "name": name,
                        "path": path,
                        "size": len(r.content),
                        "content": text,
                        "binary": text is None,
                        "sha256": hashlib.sha256(r.content).hexdigest()[:16],
                        "source": url,
                    }
            except Exception:
                continue
        return {
            "ok": False,
            "name": name,
            "path": path,
            "error": "Could not fetch src file via public endpoints. Need live session.",
        }
