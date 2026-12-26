from __future__ import annotations
import hashlib, re, time
from pathlib import Path
import httpx

ENDPOINT = "https://litterbox.catbox.moe/resources/internals/api.php"
EXPIRIES = {"1h": 3600, "12h": 43200, "24h": 86400, "72h": 259200}
MAX_BYTES = 200 * 1024 * 1024

async def upload_public(data: bytes, filename: str, expiry: str = "24h") -> dict:
    if expiry not in EXPIRIES:
        raise ValueError(f"expiry must be one of {sorted(EXPIRIES)}, got {expiry!r}")
    if not data:
        raise ValueError("empty upload")
    if len(data) > MAX_BYTES:
        raise ValueError(f"{len(data)} bytes exceeds Litterbox 200MB cap")
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename).name).strip(".") or "file.bin"
    async with httpx.AsyncClient(timeout=120, follow_redirects=False) as c:
        r = await c.post(ENDPOINT,
            data={"reqtype": "fileupload", "time": expiry},
            files={"fileToUpload": (filename, data)})
    r.raise_for_status()
    url = r.text.strip()
    if not re.fullmatch(r"https://[A-Za-z0-9.-]*catbox\.moe/\S+", url):
        raise RuntimeError(f"Litterbox rejected upload: {url[:200]}")
    now = int(time.time())
    return {"ok": True, "url": url, "host": "litterbox.catbox.moe",
            "filename": filename, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "expiry": expiry, "expires_at": now + EXPIRIES[expiry]}
