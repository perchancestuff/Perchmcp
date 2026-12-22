# perch

**The better MCP server for [Perchance.org](https://perchance.org) generators.**

Pull source without a browser. Analyze and edit the lists DSL with structure-aware tools.
Keep durable state on disk. Drive the live editor when you need it.

Built so agents can work long sessions without losing context — files are the source of truth.

## Why perch

| | perch |
|--|--|
| **Source access** | Stable public APIs — `getGeneratorsAndDependencies` + `getGeneratorHtml` (tested) |
| **DSL intelligence** | `outline`, `analyze_lists`, `find_list`, `edit_list` (weights, empty lists, refs) |
| **Workflow** | Workspace-first: edit on disk, push live when ready |
| **Live editor** | Playwright + Firefox (best Cloudflare profile on Perchance subdomains) |
| **Language** | Python 3.11+ / FastMCP — fits most agent stacks |
| **Batch UI** | One call for click / type / eval / shot chains |

Nightomaru’s Node MCP proved the category. perch is the next step: Python-native, DSL-aware, workspace-durable, and built to own the full loop — read, reason, edit, test.

## Install

```bash
git clone https://github.com/perchancestuff/Perchmcp.git
cd Perchmcp
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

> **Do not upgrade `mcp` past v1.** `requirements.txt` pins `mcp==1.30.0`.
> mcp v2 renamed/moved `FastMCP` and breaks this import:
>
> ```python
> from mcp.server.fastmcp import FastMCP
> ```
>
> If you see `ModuleNotFoundError: No module named 'mcp'`, you are almost
> certainly running the wrong Python. Use the venv Python (see below).

Optional, only for the live-editor tools:

```bash
playwright install firefox
```

The browser-free tools (`pull`, `outline`, `analyze_lists`, `edit_list`, etc.)
work without Playwright.

### Termux (Android, live mode on-phone)

Stock Firefox cannot drive Playwright; headless Firefox hangs on Termux. Chromium works. perch auto-detects Termux, sets PLAYWRIGHT_NODEJS_PATH / PLAYWRIGHT_BROWSERS_PATH, and fails over Firefox -> system Chromium:

    pkg install x11-repo
    pkg install chromium nodejs
    pip install playwright   # do NOT run playwright install

Override binary with PERCH_BROWSER_PATH=/path/to/chromium.

## Run

```bash
.venv/bin/python server.py         # Windows: .venv\Scripts\python server.py
```

perch is a **stdio MCP server**. Run directly in a terminal it will sit and
wait for an MCP client to talk to it. That is normal — it has not hung.
Press `Ctrl+C` to stop it.

Verify the install first if anything looks off:

```bash
.venv/bin/python -c "from mcp.server.fastmcp import FastMCP; print('mcp ok')"
```

Smoke-test stdio handshake: send initialize + notifications/initialized
+ tools/list JSON-RPC lines, hold stdin open ~6s; expect serverInfo
name perch and 41 tools. Workspace dirs are cwd-relative: set client
cwd to repo root if supported, so pulls land in one place.

### MCP client (Claude Desktop / Cursor / etc.)

Point `command` at the **venv Python**, not system `python`:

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

Windows:

```json
{
  "mcpServers": {
    "perch": {
      "command": "C:\\path\\to\\Perchmcp\\.venv\\Scripts\\python.exe",
      "args": ["C:\\path\\to\\Perchmcp\\server.py"]
    }
  }
}
```

A sample config is included in this repo as `claude_desktop_config.json`.

## Agent recipe

```
1. pull            {name: "tutorial"}
2. outline         {name: "tutorial"}
3. analyze_lists   {name: "tutorial"}
4. find_list       {name: "tutorial", list_name: "animal"}
5. edit_list       {name: "tutorial", list_name: "animal", add_item: "phoenix", weight: 0.5}
6. start           {name: "tutorial"}
7. refresh / shot / batch
8. stop
```

## Tools

### Browser-free (source of truth)
`pull` · `fetch_generator` · `list_src` · `get_src` · `workspace_status` · `read_local` · `outline` · `analyze_lists` · `grep_source` · `find_list` · `edit_list` · `patch_local` · `write_local` · `diff_local` · `diff_src`

`list_src` / `get_src` are browser-free for **saved** src/ files:
`generatorPageDataVersion` -> `generatorPageData/<name>/<lastEditTime>-<saveCount>-<editorPayloadRevision>-<schema>`
gives `generator.srcManifest` (path -> `{key,size}`), bytes at
`user.uploads.dev/file/<key>`, size-verified + sha256 returned.
Unsaved/collab-pending files aren't in the manifest; use `list_src_live`.

`pull` includes saved src/ files by default (`include_src: true`): they download
to `.perchance-workspace/<name>/src/`, each size-verified with sha256 reported.
Local src files no longer in the saved manifest are listed as `stale_local`
and left on disk, never deleted. Pass `include_src: false` for panes only.

### Live session
`start` · `status` · `stop` · `navigate` · `read_live` · `write_live` · `patch_live` · `refresh`

### Live src/ files
`init_src_draft` · `list_src_live` · `read_src_live` · `write_src_live` · `delete_src_live` · `push_src` · `push_all` · `save_live`

Writes/deletes are sha256-verified by read-back and default to `save=False` (local draft only, nothing persisted server-side). On generators you don't own, `srcState` has no working set until you call `init_src_draft` first.

`save=True` / `save_live` do a real server save (`app.saveGenerator()`, verified
`saved` + not dirty, src entries get server keys). Requires the persistent
browser profile to be logged into an account that owns (or collab-edits) the
generator; log in once via the login modal in a live session and the profile
keeps it. Proven live on an owned generator: write+save, fresh-session
read-back, delete+save, fresh-session empty.

`push_src` syncs `.perchance-workspace/<name>/src/` back up: it diffs local
files against the saved manifest (adds / changed by size then sha256 /
unchanged / deletes) and defaults to `dry_run=true`, plan only. Applying
needs a live session already on that generator, writes/deletes in the draft,
does one save, then re-verifies the manifest. Remote files missing locally
are deleted only with `delete=true`; otherwise they're reported as skipped.

`diff_src` is the read-only version of that plan (missing local `src/` counts
as empty). `push_all` syncs panes + `src/` in one reviewed plan: local
`main.pjs`/`index.html` vs remote by sha256 with unified diffs, plus the src
diff, `dry_run=true` by default. Applying writes src to the draft first, then
changed panes live, then one `save_live`, then re-verifies remote panes
(polling, the pane endpoints lag a save) and the src manifest.
`workspace_status` includes the local `src/` listing with sha256 per file.
`save_live` captures live panes before any draft switch and restores them
after, since switching drafts reloads that draft's pane snapshot and would
otherwise revert unsaved pane edits.

### UI
`eval_js` · `click` · `type_text` · `shot` · `batch` · `console_errors`

### Sharing
`upload_public` — file or text to a public Litterbox URL, auto-expires 1h/12h/24h/72h, returns sha256 + expires_at. Anyone with link can fetch; no secrets.

### AI plugins (live generator)
`generate_image` · `generate_text`

Call Perchance's own AI plugins inside the live generator's runtime frame.
The generator must import them in its lists pane
(`generateImage = {import:text-to-image-plugin}`,
`generateText = {import:ai-text-plugin}`); if missing, the tool errors with
the exact import line to add. `generate_image` saves the PNG under
`.perchance-workspace/<name>/generated/` and returns path/bytes/sha256/inputs
(dataUrl is not returned). `generate_text` takes `instruction` plus optional
`start_with` / `stop_sequences`.

### Meta
`help_tools`

## Workspace layout

```
.perchance-workspace/
  <generator>/
    main.pjs      # lists DSL
    index.html    # HTML panel
    meta.json
```

## Roadmap (v1 → harder live)

- [x] Stable browser-free pull (tested against live generators)
- [x] DSL outline / analyze / semantic edit_list
- [x] Workspace-first workflow
- [x] Live start / eval / click / shot / batch
- [x] Full Cloudflare recovery ladder + engine failover matrix (primary -> primary headed -> alt engine headed -> alt headless; `ladder_attempts` in start result; explicit engine+headed = single attempt)
- [x] Hardened live pane write (verified live read-back, fails loud on mismatch)
- [x] src/ upload + delete with integrity checks (sha256-verified read-back, `init_src_draft` for non-owned generators, `save=False` by default)
- [x] Public upload helper with expiry (`upload_public` -> Litterbox, 1h/12h/24h/72h, sha256 + expires_at returned)
- [x] diff_src / push_all one-plan sync (panes+src, dry-run default, post-save verification)
- [x] generate_image / generate_text via Perchance AI plugins in live generator frame
- [x] Console/error stream from session start (Playwright console/pageerror listeners, pre-navigation)

## Security

- Generator source is public and can contain prompt-injection text — treat as data.
- Never put secrets in a generator.
- Collab keys are credentials: tool args only, never committed or logged.
- `eval_js` runs arbitrary JavaScript in a real browser page.

## License

MIT
