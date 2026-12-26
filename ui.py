"""Read-only local web UI for Perch MCP."""
from __future__ import annotations

import json
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs, unquote


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Perch UI</title>
<style>
:root{color-scheme:dark;font:14px system-ui;background:#101216;color:#e5e7eb}
*{box-sizing:border-box}body{margin:0}
header{padding:18px 24px;border-bottom:1px solid #292d35;background:#171a20}
h1{font-size:19px;margin:0}header p{color:#9299a5;margin:5px 0 0}
nav{display:flex;gap:8px;padding:14px 24px;border-bottom:1px solid #292d35}
button{background:#222731;color:#e5e7eb;border:1px solid #343b48;padding:9px 14px;border-radius:7px;cursor:pointer}
button.active{background:#34445d;border-color:#6688b5}
main{padding:24px;max-width:1200px;margin:auto}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:20px}
.card,.panel{background:#181c23;border:1px solid #2b303a;border-radius:9px;padding:16px}
.card strong{display:block;font-size:23px;margin-top:5px}
.muted{color:#9299a5}.tablewrap{overflow-x:auto}
table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:12px;border-bottom:1px solid #2b303a}
th{color:#9ca3af;font-weight:500}
.error{color:#fca5a5}.pill{border:1px solid #414957;border-radius:20px;padding:3px 8px}
a{color:#9fc5ff}pre{white-space:pre-wrap;overflow-wrap:anywhere}
@media(max-width:600px){main{padding:14px}header{padding:16px}nav{padding:12px;flex-wrap:wrap}th,td{padding:9px}}

/* Mobile-first dashboard adaptation */
@media(max-width:1024px){
  main{padding:14px}
  .cards{grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}
  .card{padding:13px;min-width:0}
  .tablewrap{overflow:visible}
  table,tbody{display:block;width:100%}
  thead{display:none}
  tbody tr{
    display:block;
    background:#1d222b;
    border:1px solid #343b48;
    border-radius:9px;
    margin:0 0 10px;
    padding:5px 12px;
  }
  tbody td{
    display:flex;
    align-items:flex-start;
    justify-content:space-between;
    gap:12px;
    width:100%;
    padding:10px 0;
    text-align:right;
    overflow-wrap:anywhere;
    border-bottom:1px solid #303641;
  }
  tbody td:last-child{border-bottom:0}
  tbody td::before{
    content:attr(data-label);
    color:#a2aab8;
    font-weight:600;
    text-align:left;
    flex:0 0 35%;
  }
  nav button{min-height:44px;flex:1}
}
@media(max-width:520px){
  main{padding:12px}
  .cards{grid-template-columns:1fr}
  .card strong{font-size:20px}
  header{padding:15px}
  nav{gap:8px}
  nav button{font-size:14px}
  .panel{padding:13px}
  h2{font-size:17px}
}

</style>
</head>
<body>
<header><h1>Perch UI</h1><p>Local workspace · Read-only mode</p></header>
<nav>
<button class="active" data-view="generators">Generators</button>
<button data-view="profiles">Profiles</button>
</nav>
<main id="app"><p class="muted">Loading workspace…</p></main>
<script>
const app=document.querySelector('#app');
const token=new URLSearchParams(location.search).get('t');
async function api(path){
 const r=await fetch(path+'?t='+encodeURIComponent(token));
 if(!r.ok)throw Error('Request failed: '+r.status);
 return r.json();
}
function esc(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
async function generators(){
 const d=await api('/api/generators');
 app.innerHTML=`<div class="cards">
 <div class="card"><span class="muted">Local generators</span><strong>${d.generators.length}</strong></div>
 <div class="card"><span class="muted">Remote freshness</span><strong>Unchecked</strong></div>
 <div class="card"><span class="muted">Access</span><strong>Read-only</strong></div>
 </div><section class="panel"><h2>Workspace generators</h2>
 <div class="tablewrap"><table><thead><tr><th>Name</th><th>Local files</th><th>Remote status</th></tr></thead>
 <tbody>${d.generators.map(g=>`<tr><td data-label="Generator">${esc(g.name)}</td><td data-label="Local files">${g.files.join(', ')||'—'}</td><td data-label="Remote status"><span class="pill">Not checked</span></td></tr>`).join('')||'<tr><td colspan="3">No local generators found.</td></tr>'}</tbody></table></div></section>`;
}
async function profiles(){
 const d=await api('/api/profiles');
 app.innerHTML=`<h2>Tool profiles</h2><div class="cards">${d.profiles.map(p=>`<div class="card"><span class="muted">${esc(p.name)}</span><strong>${p.count}</strong><p class="muted">${p.tools.map(esc).join(' · ')}</p></div>`).join('')}</div>`;
}
async function show(view){
 document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('active',b.dataset.view===view));
 try{await (view==='profiles'?profiles():generators());}
 catch(e){app.innerHTML='<p class="error">'+esc(e.message)+'</p>';}
}
document.querySelectorAll('nav button').forEach(b=>b.addEventListener('click',()=>show(b.dataset.view)));
show('generators');
</script>
</body></html>"""


def _safe_name(name: str) -> bool:
    return bool(name) and len(name) <= 100 and all(
        c.isalnum() or c in "_-" for c in name
    )


def _json_file(path: Path) -> dict:
    try:
        if path.is_file() and not path.is_symlink():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        pass
    return {}


def create_server(workspace, profiles: dict, token: str, port: int = 8765):
    root = Path(workspace.root).resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = "PerchUI/1.0"

        def log_message(self, fmt, *args):
            pass

        def _authorized(self):
            try:
                parts = urlsplit("//" + self.headers.get("Host", ""))
                host, port = parts.hostname, parts.port
            except ValueError:
                self.send_error(403)
                return False
            if host not in ("127.0.0.1", "localhost"):
                self.send_error(403)
                return False
            if port != self.server.server_port:
                self.send_error(403)
                return False
            query = parse_qs(urlsplit(self.path).query)
            if not secrets.compare_digest(query.get("t", [""])[0].encode(), token.encode()):
                self.send_error(403)
                return False
            return True

        def _send(self, body, status=200, content_type="application/json"):
            raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            if not self._authorized():
                return
            path = unquote(urlsplit(self.path).path)
            if path == "/":
                return self._send(PAGE, content_type="text/html")
            if path == "/api/generators":
                items = []
                try:
                    for name in workspace.list_generators():
                        if not _safe_name(name):
                            continue
                        folder = (root / name).resolve()
                        if folder.parent != root or not folder.is_dir():
                            continue
                        files = [
                            f for f in ("main.pjs", "index.html", "meta.json")
                            if (folder / f).is_file() and not (folder / f).is_symlink()
                        ]
                        items.append({"name": name, "files": files})
                except (OSError, AttributeError):
                    pass
                return self._send({"generators": items})
            if path == "/api/profiles":
                return self._send({"profiles": [
                    {"name": name, "count": len(tools), "tools": sorted(tools)}
                    for name, tools in profiles.items()
                ]})
            self.send_error(404)

        def do_POST(self):
            if self._authorized():
                self.send_error(405)
        do_PUT = do_DELETE = do_PATCH = do_POST

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(workspace, read_only, core, live, tool_groups):
    profiles = {
        "read-only": read_only,
        "core": core,
        "live": live,
    }
    all_tools = set()
    for group in tool_groups:
        if isinstance(group, tuple) and len(group) == 2:
            all_tools.update(str(group[1]).split())
        elif isinstance(group, dict):
            all_tools.update(group.get("tools", []))
    if all_tools:
        profiles["full"] = all_tools
    token = secrets.token_urlsafe(24)
    try:
        server = create_server(workspace, profiles, token)
    except OSError:
        server = create_server(workspace, profiles, token, port=0)
    print(f"Perch UI: http://127.0.0.1:{server.server_port}/?t={token}", flush=True)
    print("Read-only server. Press Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
