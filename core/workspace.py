"""
Local workspace for generator mirrors.

Layout:
  workspace/
    <generator_name>/
      main.pjs
      index.html
      meta.json
"""

from __future__ import annotations

import hashlib
import os
import json
import shutil
import time
from pathlib import Path
from typing import Any


class Workspace:
    def __init__(self, root: Path | str | None = None):
        if root is None:
            root = Path.cwd() / ".perchance-workspace"
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        if path.is_symlink():
            raise ValueError(f"refusing to write through symlink: {path}")
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(content, encoding="utf-8", newline="")
        os.replace(tmp, path)

    def path_for(self, name: str) -> Path:
        if not name or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-' for c in name):
            raise ValueError(f'bad generator name: {name!r}')
        return self.root / name

    def history_path(self, name: str, snap_id: str) -> Path:
        if not snap_id or snap_id in ('.', '..') or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-' for c in snap_id):
            raise ValueError(f'bad snapshot id: {snap_id!r}')
        return self.path_for(name) / '.history' / snap_id

    def gen_dir(self, name: str) -> Path:
        d = self.path_for(name)
        if d.is_symlink(): raise ValueError(f"generator dir is a symlink, refusing: {d}")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def model_path(self, name: str) -> Path:
        return self.path_for(name) / "main.pjs"

    def output_path(self, name: str) -> Path:
        return self.path_for(name) / "index.html"

    def meta_path(self, name: str) -> Path:
        return self.path_for(name) / "meta.json"

    def read_model(self, name: str) -> str:
        p = self.model_path(name)
        if not p.exists():
            raise FileNotFoundError(f"No local main.pjs for '{name}'. Run pull first.")
        return p.read_text(encoding="utf-8")

    def read_output(self, name: str) -> str:
        p = self.output_path(name)
        if not p.exists():
            raise FileNotFoundError(f"No local index.html for '{name}'. Run pull first.")
        return p.read_text(encoding="utf-8")

    def write_model(self, name: str, content: str) -> dict[str, Any]:
        self.gen_dir(name)
        p = self.model_path(name)
        self._atomic_write(p, content)
        self._touch_meta(name, "model")
        return {
            "ok": True,
            "path": str(p),
            "lines": content.count("\n") + (1 if content else 0),
            "sha256": hashlib.sha256(content.encode()).hexdigest()[:16],
        }

    def write_output(self, name: str, content: str) -> dict[str, Any]:
        self.gen_dir(name)
        p = self.output_path(name)
        self._atomic_write(p, content)
        self._touch_meta(name, "output")
        return {
            "ok": True,
            "path": str(p),
            "lines": content.count("\n") + (1 if content else 0),
            "sha256": hashlib.sha256(content.encode()).hexdigest()[:16],
        }

    def read_pane(self, name: str, pane: str) -> str:
        pane = pane.lower()
        if pane in ("model", "main", "main.pjs", "lists"):
            return self.read_model(name)
        if pane in ("output", "html", "index", "index.html"):
            return self.read_output(name)
        raise ValueError(f"Unknown pane '{pane}'. Use 'model' or 'output'.")

    def write_pane(self, name: str, pane: str, content: str) -> dict[str, Any]:
        pane = pane.lower()
        if pane in ("model", "main", "main.pjs", "lists"):
            return self.write_model(name, content)
        if pane in ("output", "html", "index", "index.html"):
            return self.write_output(name, content)
        raise ValueError(f"Unknown pane '{pane}'. Use 'model' or 'output'.")

    def exists(self, name: str) -> bool:
        return self.model_path(name).exists() or self.output_path(name).exists()

    def status(self, name: str) -> dict[str, Any]:
        info: dict[str, Any] = {"name": name, "workspace": str(self.path_for(name))}
        for label, path in (
            ("model", self.model_path(name)),
            ("output", self.output_path(name)),
        ):
            if path.exists():
                try:
                    text = path.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError) as e:
                    info[label] = {"path": str(path), "error": str(e)}
                    continue
                info[label] = {
                    "path": str(path),
                    "bytes": path.stat().st_size,
                    "lines": text.count("\n") + (1 if text else 0),
                    "sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
                    "mtime": path.stat().st_mtime,
                }
            else:
                info[label] = None
        src_dir = self.path_for(name) / "src"
        src_files = {}
        if src_dir.is_dir():
            for f in sorted(src_dir.rglob("*")):
                if f.is_file() and not f.is_symlink():
                    h = hashlib.sha256(); size = 0
                    with f.open("rb") as fh:
                        for chunk in iter(lambda: fh.read(65536), b""):
                            h.update(chunk); size += len(chunk)
                    src_files[f.relative_to(src_dir).as_posix()] = {
                        "bytes": size,
                        "sha256": h.hexdigest(),
                    }
        info["src"] = {"path": str(src_dir), "exists": src_dir.is_dir(),
                       "file_count": len(src_files),
                       "total_bytes": sum(v["bytes"] for v in src_files.values()),
                       "files": src_files}
        meta = self.meta_path(name)
        if meta.exists():
            try:
                info["meta"] = json.loads(meta.read_text(encoding="utf-8"))
            except Exception:
                info["meta"] = None
        return info

    def diff_lines(self, old: str, new: str, context: int = 2) -> list[str]:
        """Simple unified-ish line diff for agent readability."""
        context = max(0, context)
        old_lines = old.splitlines()
        new_lines = new.splitlines()
        # Minimal LCS-free diff for clarity (not optimal, but fine for agents)
        out: list[str] = []
        from difflib import unified_diff

        for line in unified_diff(
            old_lines,
            new_lines,
            fromfile="old",
            tofile="new",
            n=context,
            lineterm="",
        ):
            out.append(line)
        return out

    def list_generators(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            p.name
            for p in self.root.iterdir()
            if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")
        )

    def _touch_meta(self, name: str, pane: str) -> None:
        meta_path = self.meta_path(name)
        data: dict[str, Any] = {}
        if meta_path.exists():
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
        data["last_write"] = {"pane": pane, "ts": time.time()}
        data["name"] = name
        self._atomic_write(meta_path, json.dumps(data, indent=2))

    def snapshot_history(self, name: str, model: str, output: str, label: str) -> dict[str, Any]:
        """Save panes under <name>/.history/<ts>/, prune to newest 20."""
        ts = time.strftime("%Y%m%d-%H%M%S")
        base = self.path_for(name) / ".history"
        d = base / ts
        n = 1
        while d.exists():
            n += 1
            d = base / f"{ts}-{n}"
        d.mkdir(parents=True)
        self._atomic_write(d / "main.pjs", model)
        self._atomic_write(d / "index.html", output)
        meta = {"id": d.name, "label": label, "ts": time.time(),
                "model_sha256": hashlib.sha256(model.encode()).hexdigest()[:16],
                "output_sha256": hashlib.sha256(output.encode()).hexdigest()[:16],
                "model_lines": model.count("\n") + (1 if model else 0),
                "output_lines": output.count("\n") + (1 if output else 0)}
        self._atomic_write(d / "meta.json", json.dumps(meta, indent=2))
        def snap_key(p: Path):
            head, _, tail = p.name.rpartition("-")
            return (head, int(tail)) if tail.isdigit() and len(head) == 15 else (p.name, 0)
        snaps = sorted((p for p in base.iterdir() if p.is_dir() and not p.is_symlink()
                        and (p / "main.pjs").is_file() and (p / "index.html").is_file()), key=snap_key)
        for old in snaps[:-20]:
            shutil.rmtree(old, ignore_errors=True)
        src_snaps = sorted((p for p in base.iterdir() if p.is_dir() and not p.is_symlink()
                            and p.name.startswith("src-pre-push-")), key=lambda p: p.name)
        for old in src_snaps[:-20]:
            shutil.rmtree(old, ignore_errors=True)
        return meta

    def list_history(self, name: str) -> list[dict[str, Any]]:
        base = self.path_for(name) / ".history"
        if not base.is_dir():
            return []
        out = []
        for d in sorted((p for p in base.iterdir() if p.is_dir() and (p/"main.pjs").is_file() and (p/"index.html").is_file()), reverse=True):
            try:
                out.append(json.loads((d / "meta.json").read_text(encoding="utf-8")))
            except Exception:
                out.append({"id": d.name})
        return out

    def restore_history(self, name: str, snap_id: str) -> dict[str, Any]:
        d = self.history_path(name, snap_id)
        if not d.is_dir():
            raise FileNotFoundError(f"No snapshot '{snap_id}' for '{name}'. Run history first.")
        model = (d / "main.pjs").read_text(encoding="utf-8")
        output = (d / "index.html").read_text(encoding="utf-8")
        try: _meta=json.loads((d/"meta.json").read_text(encoding="utf-8"))
        except Exception: _meta={}
        for _k,_t in (("model_sha256",model),("output_sha256",output)):
            if _meta.get(_k) and _meta[_k]!=hashlib.sha256(_t.encode()).hexdigest()[:16]:
                raise ValueError(f"snapshot {snap_id} corrupt: {_k} mismatch, refusing restore")
        self.write_model(name, model)
        self.write_output(name, output)
        if self.read_model(name)!=model or self.read_output(name)!=output:
            raise IOError(f"restore readback mismatch for '{name}' from {snap_id}")
        return {"id": snap_id, "verified": True,
                "model_sha256": hashlib.sha256(model.encode()).hexdigest()[:16],
                "output_sha256": hashlib.sha256(output.encode()).hexdigest()[:16]}
