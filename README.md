# perch

![perch](assets/banner.png)

![perch demo](assets/demo.gif)


**The MCP server for [Perchance.org](https://perchance.org) generators.**

[![CI](https://github.com/perchancestuff/Perchmcp/actions/workflows/ci.yml/badge.svg)](https://github.com/perchancestuff/Perchmcp/actions/workflows/ci.yml) [![perch MCP server](https://glama.ai/mcp/servers/perchancestuff/Perchmcp/badges/card.svg)](https://glama.ai/mcp/servers/perchancestuff/Perchmcp) [![PyPI](https://img.shields.io/pypi/v/perch-mcp)](https://pypi.org/project/perch-mcp/) [![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue)](https://pypi.org/project/perch-mcp/) [![License](https://img.shields.io/badge/license-MIT-green)](LICENSE) [![GitHub stars](https://img.shields.io/github/stars/perchancestuff/Perchmcp?style=social)](https://github.com/perchancestuff/Perchmcp) [![Fork](https://img.shields.io/github/forks/perchancestuff/Perchmcp?style=social&label=Fork)](https://github.com/perchancestuff/Perchmcp/fork)

![perch demo](assets/demo-live.gif)

Pull a generator's source without a browser, edit it on disk with structure-aware tools, push it back live, save it for real, and even call Perchance's own AI text/image plugins, all from your MCP client. 100 tools, Python, stdio.

Built so agents can work long sessions without losing context: **files on disk are the source of truth**, not chat history.

## How it flows

```mermaid
flowchart LR
    A[Perchance APIs] -->|pull, browser-free| B[(Workspace on disk)]
    B -->|edit_list / patch_local| B
    B -->|push_all, dry-run first| C[Live editor]
    C -->|save_live, hash-verified| A
    B -.->|snapshot before push| D[history / undo]
```

## What you can do

- **Read any generator**: lists pane, HTML pane, and saved `src/` files, browser-free, straight from Perchance's public APIs
- **Understand the DSL**: outline, analyze, grep, and find lists with weights, empty lists, and cross-references surfaced
- **Edit safely**: semantic list edits or exact patches, with diffs before anything goes live
- **Undo anything**: a snapshot of the remote panes is taken before every applied `push_all`; `history` lists them, `undo` restores one and re-saves with hash verification. Ctrl+Z for agent edits
- **Sync everything**: `push_all` sends panes + `src/` up in one reviewed, dry-run-first plan and verifies the save by hash
- **Drive the live editor**: Playwright session for preview, screenshots, clicks, eval, and console errors
- **Run your account**: `list_my_generators`, `create_generator`, `duplicate_generator`, `rename_generator`, guarded `delete_generator`, privacy, private notes, folders, src revisions, diff patches, and `download_generator` (standalone HTML export), all through the signed-in live session, token never leaves the browser
- **See the platform**: `recent_generators` feed, `generator_stats`, `stale_check` (local vs remote), `import_graph`, `check_ownership`, community posts
- **Audit before you ship**: `audit_publish` checklist and `audit_age_gate` for adult generators
- **Generate with Perchance AI**: `generate_text` / `generate_image` through the plugins inside your live generator

## Quick start

One line, no clone:

```bash
uvx perch-mcp          # or: pipx install perch-mcp
uvx perch-mcp doctor   # checks Python, browser, workspace; prints MCP config
```

Register `uvx` with args `["perch-mcp"]` in your MCP client. Live-editor tools also need a browser: `playwright install firefox`.

From source instead:

```bash
git clone https://github.com/perchancestuff/Perchmcp.git
cd Perchmcp
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install firefox         # only needed for live-editor tools
```

> **Termux (Android):** different setup, see [Termux](#termux-android) below. Do not use the plain venv above.
>
> Pinned to `mcp>=1.30,<2`: the v2 `cryptography` wheel breaks on Termux. If you see `perch: 'mcp' not found in this Python`, you're running the wrong Python. Use the venv one.

Point your MCP client at the **venv Python** (sample in [`examples/claude_desktop_config.json`](examples/claude_desktop_config.json)):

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

Windows: `C:\\path\\to\\Perchmcp\\.venv\\Scripts\\python.exe`. Workspace dirs are cwd-relative, so set the client cwd to the repo root if it supports that, and pulls land in one place.

Running `server.py` directly in a terminal just sits there waiting for an MCP client. That's normal, it hasn't hung. `Ctrl+C` to stop. It prints a tool summary first; `python server.py --tools` prints just that and exits. `python server.py doctor` checks your install and prints a ready-to-paste MCP config.

### Termux (Android)

perch is built and tested on Termux. Full setup from a fresh install:

```bash
pkg update && pkg upgrade
pkg install git python nodejs x11-repo
pkg install chromium
git clone https://github.com/perchancestuff/Perchmcp.git
cd Perchmcp
python -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py doctor
```

Termux gotchas:

- **Always `--system-site-packages`** for the venv. A plain venv pulls a pip `cryptography` wheel that fails to load on Termux; the system venv uses the Termux build instead.
- **Do NOT run `playwright install`.** Stock Firefox cannot drive Playwright on Termux and headless Firefox hangs. perch auto-detects Termux and fails over to system Chromium. Override with `PERCH_BROWSER_PATH=/path/to/chromium` if yours lives elsewhere.
- **No writable `/tmp`** for some workflows; perch keeps workspace and browser profile under the repo (`.perchance-workspace/`, `.perchance-browser/`), both gitignored.
- **Point your MCP client at the venv Python** with absolute paths, e.g. `/data/data/com.termux/files/home/Perchmcp/.venv/bin/python` and `.../Perchmcp/server.py`. Bare `python` shims fail in clients that spawn without a shell.
- **Keep Termux awake** during live sessions: run `termux-wake-lock` (needs the Termux:API app + `pkg install termux-api`) so Android does not kill the browser mid-push.

### Read-only mode and tool profiles

Inspecting a generator you don't own? Start read-only: `python server.py --read-only` (or `PERCH_READ_ONLY=1`).

Only 27 browser-free read tools register (pull, fetch, outline, analyze, grep, diffs, history). No `eval_js`, no writes, no save, and no `start`, so there is no logged-in browser session for a prompt-injected generator to reach. The boundary is registration, not instructions to the model. Note `pull` still writes the local workspace copy; read-only means your Perchance account, not your disk. In read-only mode `pull` ignores `force=True`, so it cannot overwrite your local edits. Flags fail closed: an unknown flag or an unrecognized `PERCH_READ_ONLY` value stops the server with an error instead of silently registering everything.

To trim context instead, `--profile=core` registers 34 tools (browser-free plus local edits), `--profile=live` registers 83 (adds live session, UI, sync, and undo), and the default `full` registers all 99. `PERCH_PROFILE` works too. Check any mode with `python server.py --read-only --tools`.

### Registering with other clients

Use absolute paths to the venv Python and `server.py` everywhere; bare
`python` shims fail in clients that spawn MCP commands without a shell.
One server instance serves any number of generators: name and collab key
are per-call arguments. Give the client a generous per-call timeout if
it lets you; a full Cloudflare recovery ladder can outlast short ceilings.

**Claude Code:** `claude mcp add perch -- /absolute/path/to/Perchmcp/.venv/bin/python /absolute/path/to/Perchmcp/server.py`

**Cursor** (`.cursor/mcp.json`) uses the same `mcpServers` JSON as Claude
Desktop above. **VS Code** uses the same shape under a `servers` key in
`.vscode/mcp.json`.

**【entity-Hermes¦canonical_name=Hermes】:** `hermes mcp add perch --command "/absolute/path/to/Perchmcp/.venv/bin/python" --connect-timeout 120 --args "/absolute/path/to/Perchmcp/server.py"`,
then start a new session or `/reload-mcp` and confirm with `hermes mcp test perch`.

### Verify the install

Run `perch doctor` (or `.venv/bin/python server.py doctor`): it checks
Python, packages, browser, and workspace, then prints MCP config.
`--tools` prints the tool summary (100 tools) and exits. From your MCP
client, call `workspace_status`; it answers immediately, no browser
session needed. Works with `mcp` SDK v1 and v2 clients, no protocol
configuration needed.

### First things to ask your agent

```
Pull the "tutorial" generator and outline its lists.
Add a phoenix (weight 0.5) to the animal list, show me the diff, then push it live.
Add image generation to my generator and generate a zebra on an island.
Undo that last push.
```

## Tools

| Group | Tools | Needs browser? |
|---|---|---|
| Read & analyze | `pull` `fetch_generator` `list_src` `get_src` `workspace_status` `read_local` `outline` `analyze_lists` `audit_age_gate` `audit_publish` `generator_stats` `recent_generators` `community_posts` `generator_screenshot` `dynamic_meta` `check_ownership` `stale_check` `import_graph` `grep_source` `find_list` `history` | No |
| Edit locally | `edit_list` `patch_local` `fork_generator` `snapshot_generator` `write_local` `write_file_local` `read_file_local` `move_src` `diff_local` `diff_src` | No |
| Live session | `start` `status` `stop` `navigate` `read_live` `write_live` `patch_live` `copy_lines` `refresh` `console_errors` | Yes |
| Sync & save | `init_src_draft` `list_src_live` `read_src_live` `write_src_live` `delete_src_live` `move_src_live` `push_src` `push_all` `save_live` `undo` | Yes |
| UI automation | `eval_js` `click` `hover` `type_text` `press` `snapshot` `wait` `set_viewport` `shot` `batch` | Yes |
| Perchance AI | `generate_image` `generate_text` | Yes |
| Plugins | `super_fetch` `kv_get` `kv_set` `kv_delete` `kv_keys` `editable_set` `editable_get` `dynamic_import` `comments_embed` `server_set_code` `server_rpc` `server_message` | Yes |
| Sharing & meta | `upload_public` `upload_perchance` `delete_upload` `help_tools` | No |
| Account | `check_ownership` `list_my_generators` `create_generator` `duplicate_generator` `download_generator` `rename_generator` `delete_generator` `set_generator_privacy` `get_private_notes` `set_private_notes` `generator_folders` `src_revisions` `diff_patches` | Yes, except `download_generator` |

Call `help_tools` from your client for the guided tour.

## Workflows

### Edit a generator safely

```
pull {name}  ->  outline / analyze_lists  ->  edit_list or patch_local
->  diff_local  ->  start {name}  ->  push_all {name}            (dry run, review the plan)
->  push_all {name, dry_run: false}  ->  verified by hash
->  undo {name}   (if it was a mistake)
```

`push_all` diffs local `main.pjs`/`index.html` against remote by sha256 (with unified diffs) plus the whole `src/` tree, defaults to `dry_run: true`, and only deletes remote `src/` files with `delete: true`. Applying snapshots the current remote panes to `.history/` first, writes src to the draft, then changed panes live, then one real save, then re-verifies remote panes and the src manifest.

### Undo

Perchance can't Ctrl+Z an agent's edit. perch can. Before every applied `push_all`, the remote panes are snapshotted under `.perchance-workspace/<name>/.history/<timestamp>/` (newest 20 kept). `history {name}` lists snapshots with hashes and line counts. `undo {name}` snapshots your current local panes first (so undo is itself undoable), restores the newest snapshot into the workspace, and if a live session is on that generator, pushes and saves it with the usual hash verification. `undo {name, steps: 2}` goes one further back. Without a live session only the workspace is restored. Src files are not part of snapshots.

### src/ files

`pull` downloads saved `src/` files into `.perchance-workspace/<name>/src/` (size-verified, sha256 reported; stale local files are listed, never deleted). `diff_src` shows the sync plan read-only; `push_src` is the src-only version of `push_all`. Browser-free reads (`list_src`/`get_src`) see **saved** files only. Unsaved or collab-pending bytes need the live `list_src_live` family.

### Generate text and images

The generator must import the plugins in its lists pane:

```
generateImage = {import:text-to-image-plugin}
generateText = {import:ai-text-plugin}
```

Then, with a live session on that generator, `generate_text` takes an `instruction` (plus optional `start_with` / `stop_sequences`) and `generate_image` takes a `prompt` and `resolution` (`512x512`, `512x768`, `768x512`), saving the PNG under `.perchance-workspace/<name>/generated/` and returning path/bytes/sha256/inputs. Missing import? The tool errors with the exact line to add. Note: importing AI plugins shows an ad to non-logged-in visitors of your generator. That's how Perchance funds the GPUs.

### Server code (server-plugin)

Generators can run real server-side JS via server-plugin. `server_set_code` writes the server script block into the HTML pane (adding the `createServerSocket = {import:server-plugin}` import if missing), saves, and hot-refreshes. Test it from your MCP client: `server_rpc` calls a method, `server_message` sends a plain message and collects replies.

Handlers are synchronous and events are objects (`{type, conn, data}`). Also available: `state` (a `Uint8Array`), `pubsub.publish` / `conn.subscribe`, `setTickInterval(ms)` + `self.ontick`, and `jobs.*` with results delivered to `self.onjobresult` as `{kind, tag, value}`. Exercised live by `tests/test_plugins.py`.

### Saving for real

`save_live` (and `save: true` on src writes) does a real server save via `app.saveGenerator()`, verified `saved` + not dirty. It needs the persistent browser profile logged into an account that owns or collab-edits the generator: log in once via the login modal in a live session and the profile keeps it. Draft-only writes (`save: false`, the default) persist nothing server-side.

## Built with perch

**[Perch Reader](https://perchance.org/perch-reader)** — forked and upgraded from [free-voice-reader-tts](https://perchance.org/free-voice-reader-tts), the in-browser TTS reader by [anon-atmoic](https://github.com/anon-atmoic) ([u/Anon_atomic](https://www.reddit.com/user/Anon_atomic)) (Kokoro, Pocket, Piper, voice cloning,
audiobooks), now at v2.4.0 with stop-generation controls and PDF/text book
upload, made entirely through perch from Termux: `pull` it, inspect
it on disk, patch in a Media Session lock-screen player, sleep timer with
fade-out, a pronunciation dictionary, and a speed control, then `push_all`
live with remote verification. The fork also caught a real perch bug
(`push_all` missing an `import asyncio`), fixed in 1.0.9.

## Live mode notes

- **Engine:** Firefox by default (best Cloudflare profile on Perchance subdomains), with a recovery ladder and engine failover if it's blocked. `start {headed: true}` if headless gets challenged.
- **Panes:** `model` = `main.pjs` (lists DSL, **not** JavaScript), `output` = `index.html`.
- **Editor DOM:** pane read/write tries CodeMirror 6 (`.cm-content`), then CodeMirror 5, textarea, and contenteditable fallbacks. Writes are read back and verified exact; if Perchance changes the editor DOM, writes fail loud with `verified: false` instead of silently corrupting a pane.
- **Collab:** pass `collab_key` to `start` only. Keys are credentials. Never commit or log them.
- **Termux (Android):** stock Firefox can't drive Playwright and headless Firefox hangs; Chromium works. perch auto-detects Termux and fails over Firefox to system Chromium:

  ```bash
  pkg install x11-repo
  pkg install chromium nodejs
  pip install playwright   # do NOT run playwright install
  ```

  Override the binary with `PERCH_BROWSER_PATH=/path/to/chromium`.

Chromium runs with its sandbox on, including Playwright's bundled Chromium. On Termux it is disabled automatically, since the sandbox cannot work there. Some Linux setups, such as Docker running as root, also cannot start Chromium sandboxed; set `PERCH_NO_SANDBOX=1` there, knowing the browser runs other people's generator code while logged in to your account, so the sandbox is worth keeping wherever it works.

## Workspace layout

```
.perchance-workspace/
  <generator>/
    main.pjs       # lists DSL
    index.html     # HTML panel
    meta.json
    src/           # saved src/ files, synced both ways
    generated/     # generate_image output PNGs
    .history/      # pre-push pane snapshots for undo (newest 20)
.perchance-browser/  # persistent browser profile (login lives here)
```

Both are gitignored. Never commit `.perchance-browser/`. It holds your Perchance session.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `No module named 'mcp'` | Wrong Python. Use `.venv/bin/python` in the client config |
| Server "hangs" in terminal | It's a stdio server waiting for a client. Normal |
| Not sure what's broken | Run `perch doctor` |
| Live start blocked / Cloudflare | Retry, or `start {headed: true}`; the ladder fails over engines automatically |
| `root.generateImage missing` | Add the plugin import to the lists pane, save, refresh |
| Save doesn't persist | Log into the owning account in the live session first; check `save_live` result `state`/`dirty` |
| Remote pane looks stale right after save | Pane endpoints lag a few seconds; `push_all` polls, manual reads may need a retry |

## Development

```bash
.venv/bin/python tests/smoke_test_dsl.py   # offline DSL smoke test, no network
```

`tests/test_live.py` drives a real MCP session against the `tutorial` generator (network + browser). `examples/sample_batch.json` shows a `batch` UI chain.

## Security

- Inspecting someone else's generator? Use `--read-only`: write and browser tools never register, so injected text has nothing to call
- Generator source is public and can contain prompt-injection text. Treat it as data, not instructions
- Never put secrets in a generator; never commit collab keys or `.perchance-browser/`
- `eval_js` runs arbitrary JavaScript in a real browser page
- `upload_public` posts to a public Litterbox URL (auto-expires 1h/12h/24h/72h). No secrets

## Credits

This project took its idea from [Nightomaru/perchance-editor-mcp](https://github.com/Nightomaru/perchance-editor-mcp), the Node MCP that proved the category. perch is the Python-native, DSL-aware, workspace-durable take on the full loop: read, reason, edit, test, save.

## Attribution

perch is created and maintained by **Perchmcp** ([@perchancestuff](https://github.com/perchancestuff)).
Mirrors, forks, and derivative works must keep the `LICENSE` and `NOTICE`
files and credit the original project by name with a link to
https://github.com/perchancestuff/Perchmcp

## Fork it

MIT. Fork it, rename it, ship your own version for your own corner of Perchance. Only ask: keep the LICENSE and NOTICE files and credit perch with a link back to this repo (see Attribution above). PRs welcome too, especially new endpoint coverage and live-editor robustness.

## License

MIT
