![Perchmcp — The Forge for Perchance](assets/brand/readme-banner-dark-1600x500.png)

# perch

![perch](assets/banner.png)

![perch demo](assets/demo.gif)

### The MCP server that lets AI agents *actually* work with Perchance

[![CI](https://github.com/perchancestuff/Perchmcp/actions/workflows/ci.yml/badge.svg)](https://github.com/perchancestuff/Perchmcp/actions/workflows/ci.yml)
[![perch MCP server](https://glama.ai/mcp/servers/perchancestuff/Perchmcp/badges/card.svg)](https://glama.ai/mcp/servers/perchancestuff/Perchmcp)
[![PyPI](https://img.shields.io/pypi/v/perch-mcp)](https://pypi.org/project/perch-mcp/)
[![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue)](https://pypi.org/project/perch-mcp/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Donate-ff5e5b?logo=kofi&logoColor=white)](https://ko-fi.com/forgedonation)

Pull any generator’s source without a browser.  
Edit it on disk with structure-aware tools.  
Push it live. Save it for real. Generate images and text with Perchance’s own AI.  
Then undo everything if you change your mind.

**129 tools. Python. stdio + HTTP.**

Community: [Forge Forum](https://perchance.org/forge-forum) for releases, help, and showcases.

Support development: [Ko-fi](https://ko-fi.com/forgedonation)  
Files on disk are the source of truth — not chat history.

Built for long agent sessions that don’t lose context.

---

![perch demo](assets/demo-live.gif)

| Read & analyze | 23 | No |
| Edit locally | 11 | No |
| Live session | 11 | Yes |
| Sync & save | 15 | Yes |
| UI automation | 12 | Yes |
| Perchance AI | 6 | Yes |
| Plugins | 18 | Yes |
| Account | 25 | Mixed |
| Sharing & meta | 8 | Mixed |
| **Total** | **129** | |

Call `help_tools` for the guided tour. See [tool examples](docs/examples.md) for a demo GIF per group.

| Read & analyze | Edit locally | Live session |
|---|---|---|
| <img src="assets/demo-read.gif" width="280" alt="Read & analyze demo"> | <img src="assets/demo-edit.gif" width="280" alt="Edit locally demo"> | <img src="assets/demo-session.gif" width="280" alt="Live session demo"> |
| **Sync & save** | **UI automation** | **Perchance AI** |
| <img src="assets/demo-sync.gif" width="280" alt="Sync & save demo"> | <img src="assets/demo-ui.gif" width="280" alt="UI automation demo"> | <img src="assets/demo-ai.gif" width="280" alt="Perchance AI demo"> |
| **Plugins** | **Sharing & meta** | **Account** |
| <img src="assets/demo-plugins.gif" width="280" alt="Plugins demo"> | <img src="assets/demo-sharing.gif" width="280" alt="Sharing & meta demo"> | <img src="assets/demo-account.gif" width="280" alt="Account demo"> |


## Why perch exists

Most tools treat Perchance generators as black boxes.  
perch treats them as **editable, versionable, auditable code**.

Agents can now:
- Read and understand the full DSL
- Make precise, reversible changes
- Preview and test in a live browser
- Save with cryptographic verification
- Undo pane pushes in one call (src/ not covered)

This is the missing loop between “I have an idea” and “it’s live and correct.”

## How it flows

```mermaid
flowchart LR
    A[Perchance APIs] -->|pull, browser-free| B[(Workspace on disk)]
    B -->|edit_list / patch_local| B
    B -->|push_all · dry-run first| C[Live editor]
    C -->|save_live · hash-verified| A
    B -.->|snapshot before push| D[history / undo]
```

## What you can actually do

| Capability | What it means in practice |
|---|---|
| **Read any generator** | Lists, HTML, and `src/` files — no browser required |
| **Understand the DSL** | Outline, analyze, grep, surface weights, empty lists, cross-refs |
| **Edit safely** | Semantic list edits or exact patches with full diffs |
| **Undo panes** | Automatic remote snapshots before every push_all. Restores main.pjs + index.html, not src/. |
| **Sync everything** | `push_all` plans the whole change, dry-runs first, verifies by hash |
| **Drive the live editor** | Full Playwright control: screenshots, clicks, eval, console errors |
| **Own your account** | Create, duplicate, rename, privacy, folders, notes, revisions, HTML export |
| **Generate with Perchance AI** | Real text & image generation through the official plugins |
| **Audit before shipping** | Publish checklist + age-gate checks |
| **Brand your generators** | `brand_setup` once (your name/tags/image/icon, fork-friendly), then `brand_generator` / `brand_my_generators` apply $meta branding to one or every workspace generator, with progress and verified publish |

## Quick start

```bash
uvx perch-mcp
uvx perch-mcp doctor
```

That’s it. Register `uvx` with args `["perch-mcp"]` in your MCP client.

Need the live editor?  
```bash
playwright install firefox
```

### From source

```bash
git clone https://github.com/perchancestuff/Perchmcp.git
cd Perchmcp
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install firefox
```

Point your client at the **venv Python** (absolute paths recommended):

```json
{
  "mcpServers": {
    "perch": {
      "command": "/path/to/Perchmcp/.venv/bin/python",
      "args": ["/path/to/Perchmcp/server.py"]
    }
  }
}
```

> **Termux users** — see the dedicated [Termux section](#termux-android). The plain venv above will not work cleanly.

### First things to try

```
Pull the "tutorial" generator and outline its lists.
Add a phoenix (weight 0.5) to the animal list, show the diff, then push it live.
Add image generation and create a zebra on an island.
Undo that last push.
```

---

## Tools at a glance

| Group | Count | Browser? |
|-------|-------|----------|

### Consolidated tools and full-only legacy names

The live profile uses `inspect_src_live(operation="list"|"read")` and
`edit_src_live(operation="write"|"move")`; `delete_src_live` remains separate.
The legacy `list_src_live`, `read_src_live`, `write_src_live`, and
`move_src_live` tools remain available in the full profile only.

Other full-only compatibility or UI tools include `diff`,
`click`, `hover`, `type_text`, `press`, `wait`, `set_viewport`,
`collab_key_regenerate`, and `collab_key_delete`. `autocomplete` is live-only:
it requires a running browser session and is not available in read-only/core.


### Safety modes

```bash
python server.py --read-only     # 11 read-only tools
python server.py --profile=core  # 18 tools
python server.py --profile=live  # 62 tools (default)
python server.py --profile=full  # 129 tools, all legacy/admin/plugin tools
```

`eval_js` is opt-in even in live/full: set `PERCH_ALLOW_EVAL=1` in the server env to enable arbitrary JS in the authenticated editor page.

`ai_helper_ask` drives the editor's built-in AI Helper chat (not ai-text-plugin): it can edit the generator's code and test it live. Changes land in the draft only and are never auto-saved; review with `read_live`/`diff`, then `save_live` to keep them. Fixed JS only, so no `PERCH_ALLOW_EVAL` needed. If the Helper's own draft copy goes stale and overwrites newer code, `ai_helper_reset_draft` discards it (saved content untouched), then stop/start to rebuild.

The read-only profile prevents remote writes, browser access, and eval. Local workspace cache writes are permitted only through pull/auto-pull; inspect operations do not auto-pull. generator_screenshot is a documented local JPEG artifact-write exception.

---

## Core workflows

### Safe edit → push → verify

```
pull → outline / analyze → edit_list or patch_local
     → diff_local → start → push_all (dry-run)
     → push_all (live) → hash-verified save
```

### One-call undo

Before every real `push_all`, perch snapshots the remote panes.  
`undo` restores the previous state (and can be undone itself).

### AI generation

Add the official plugins:

```
generateImage = {import:text-to-image-plugin}
generateText  = {import:ai-text-plugin}
```

Then generate real images and text from your agent, with results saved under `generated/`.

---

## Workspace layout

```
.perchance-workspace/
  <generator>/
    main.pjs          # lists DSL
    index.html        # HTML pane
    src/              # synced source files
    generated/        # AI image output
    .history/         # pre-push snapshots (undo)
.perchance-browser/     # persistent login profile
```

Both folders are gitignored. Never commit `.perchance-browser/`.

---

## Live mode notes

- **Engine**: Firefox by default (best Cloudflare behavior). Automatic recovery + engine failover; the winning engine/headed mode is persisted (`last-engine.json`) so fresh processes skip failed ladder attempts. Batch tools reuse one live session, navigating between generators instead of relaunching the browser.
- **Factory pipeline**: `factory_ship` creates, writes locally, and audits a new generator, then stops; publishing requires generator_release_prepare + confirm.
- **Screenshots browser-free**: `generator_screenshot` downloads a generator's public og:image JPEG with sha256.
- **Regression tests**: `generator_test` runs deterministic JSON suites (`tests/smoke.json` in the workspace) against the preview frame: click/fill/select/press/wait_for plus visible/text/count/attribute/url/console assertions, failure screenshots, no arbitrary JS and no eval opt-in.
- **Guarded release**: `generator_release_prepare` runs the strict check (tests mandatory, screenshots mandatory for visual), stages the exact local payload plus full remote snapshot and screenshot evidence locally, and issues a one-time 10-minute token bound to exact local+remote hashes, the check artifact, and any approved remote-only deletion set; any drift invalidates it. `generator_release_confirm` revalidates under lock, publishes the staged bytes (never a fresh workspace read) through the push pipeline, and double-reads remote until hashes match the prepared content, never auto-rolling back unless confirm is called with rollback_on_failure=true, in which case a known partial remote state (neither expected nor original) is restored from the snapshot, release-added src is deleted, and original hashes are double-read verified (rolled_back / rollback_failed); unknown final state refuses rollback. `generator_release_status` shows release records and pending preparations.
- **Pre-publish check**: `generator_check` runs workspace, stale/divergence, DSL analysis, publish audit, preview refresh + tests, and desktop/mobile screenshots in one remote-read-only pipeline with a local report. `ok:true` means every readiness condition passed: stale/divergence statuses and audit blockers fail the gate, refresh must succeed with a ready preview before tests, requested screenshots gate the result.
- **Live-ops in one call**: `ops_report` ranks every generator you own by views, with top stats, workspace staleness, and community posts.
- **Panes**: `main.pjs` (lists DSL) + `index.html`
- **Editor verification**: Writes are read back and must match exactly. Silent corruption is not possible.
- **Collab keys**: Store links with `collab_link_add` (kept in `~/.perch-collab.json`, chmod 600, outside the workspace); `start(name)` auto-loads the key so it never passes through chat again. Treat keys like passwords.

---

## Termux (Android)

Fully supported. Special setup required:

```bash
pkg update && pkg upgrade
pkg install git python nodejs x11-repo chromium
git clone https://github.com/perchancestuff/Perchmcp.git
cd Perchmcp
python -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py doctor
```

Key points:
- Always use `--system-site-packages`
- Do **not** run `playwright install`
- perch auto-switches to system Chromium
- Use absolute paths in your MCP client
- Run `termux-wake-lock` for long sessions

## HTTP transport (mobile / connector clients)

Stdio needs the client on the same machine. For Claude mobile, claude.ai
connectors, or any remote MCP client, serve perch over HTTP instead:

    PERCH_HTTP_TOKEN=$(openssl rand -hex 24) perch --http --profile=live
    # perch HTTP on http://localhost:8765/mcp profile=live auth=on

- `--http` binds loopback port 8765 by default; `--http=HOST:PORT` overrides.
  `PERCH_HTTP=1`, `PERCH_HTTP_HOST`, `PERCH_HTTP_PORT` work too.
- Every request needs `Authorization: Bearer $PERCH_HTTP_TOKEN`
  (`/healthz` is exempt). Non-loopback binds refuse to start without a token.
- `--profile=full` over HTTP is refused unless `PERCH_HTTP_ALLOW_FULL=1`.
  Prefer `live`, `core`, or `--read-only` for anything reachable.
- Behind a tunnel/reverse proxy with a public hostname, set
  `PERCH_HTTP_ALLOWED_HOSTS=your-host.example` so host validation passes.

On Termux, `scripts/perch-http.sh` does token + Cloudflare quick tunnel + allowed-hosts in one command and prints the connector URL. Otherwise expose it with a tunnel (Cloudflare Tunnel, Tailscale Funnel, ngrok), then
add it in Claude under **Settings → Connectors → Add custom connector**:
paste `https://your-host.example/mcp`, choose **API key**, send as
**Authorization: Bearer**, and enter the token. The same URL + header works
in Claude Code: `claude mcp add --transport http perch https://your-host.example/mcp --header "Authorization: Bearer $PERCH_HTTP_TOKEN"`.

### Perchance generators as MCP clients

[forge-mcp-client](https://perchance.org/forge-mcp-client) is a Streamable HTTP MCP client plugin (`mcp = {import:forge-mcp-client}`, then `root.mcp().create(url, {fetchImpl: root.superFetch, headers})`). Warning: Perchance CSP blocks direct fetch, so requests transit superFetch. Never paste a write-capable token into any generator. Use a read-only/core profile token, or no auth on a server you control.

[forge-mcp-agent](https://perchance.org/forge-mcp-agent) takes the safe path: no token, no tunnel. Tool calls queue through forge-bridge cloud-kv, `scripts/bridge_watcher.py` on your machine polls out and executes only an allowlist of core tools. Pair it with your bridge sync code.

Browser HTTP clients need `PERCH_HTTP_STATELESS=1` and `PERCH_HTTP_CORS_ORIGINS=https://*.perchance.org,https://perchance.org`. `scripts/perch-agent.sh` sets both for the client demo.

The token is the only credential. Anyone holding it can call every tool in
the profile, including live writes. Rotate it by restarting with a new one.

---

## Security model

- Generator source is public and can contain prompt-injection text → treat it as data
- `--read-only` disables remote writes, browser access, and eval. Local workspace cache writes are permitted through `pull`/auto-pull; `inspect` operations do not auto-pull.
- `generator_screenshot` is browser-free but writes a local JPEG artifact, so it is explicitly marked `readOnlyHint=False`.
- `autocomplete` requires a live browser session and sends a POST request; it is excluded from read-only/core profiles.
- Collab keys and browser profile never leave the machine
- `eval_js` is powerful and intentional — use with care

---

## Built with perch

**[Perch Reader](https://perchance.org/perch-reader)**  
A full TTS reader (Kokoro, Pocket, Piper, voice cloning, audiobooks) upgraded to v2.4.0 entirely through perch — including Media Session controls, sleep timer, pronunciation dictionary, and PDF upload. Built from Termux.

**Forge suite** — 12 generators (sudoku, chess, checkers, backgammon, solitaire, calendar, contacts, tasks, CRM, wiki, template, staging) created, synced, and branded entirely through perch; `brand_my_generators` republishes the whole set in ~26 seconds.


**[Forge Bridge](https://perchance.org/forge-bridge)** — queue jobs from your phone (generator check with live stage progress, audit, AI Helper draft) and run them on your own machine through perch. Watcher script and setup in [`examples/forge-bridge`](examples/forge-bridge).

**[Forge Assistant](https://perchance.org/forge-assistant)** — chat app with Markdown, KaTeX, inline image generation, vision, and persistent memory, built end to end through perch. Worked example with the bugs and fixes in [`examples/build-a-chat-assistant`](examples/build-a-chat-assistant), including a 308-rule design audit (23/33 to 30/33) and a baseline-divergence push refusal that caught a real overwrite.

---


## Python library

perch is also a plain Python API for Perchance, no MCP client needed. One core, two front doors: MCP for agents, import for your own code.

    import perch
    api = perch.Perch()
    print(api.generator_stats('forge-crm'))  # sync
    print(await api.aops_report(3))          # async, a- prefix
    print(perch.TOOLS)                       # every tool by name

Live/account tools still need api.start(name) first, same as MCP.

## Credits & Attribution

Inspired by [Nightomaru/perchance-editor-mcp](https://github.com/Nightomaru/perchance-editor-mcp).  
perch is the Python-native, DSL-aware, workspace-durable evolution of the idea.

The TTS/audio tool example took its idea from [free-voice-reader-tts](https://perchance.org/free-voice-reader-tts) by anon-atmoic ([GitHub](https://github.com/anon-atmoic), Reddit u/Anon_atomic). Same tool, with major updates since; credit here is for where the idea came from.

Created and maintained by **Perchmcp** ([@perchancestuff](https://github.com/perchancestuff)).

Mirrors and forks must keep the `LICENSE` + `NOTICE` files and credit the original project with a link to this repository.

## License

MIT — fork it, rename it, ship your own version. Just keep the attribution.
