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
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install firefox
```

## Run

```bash
python server.py
```

### MCP client (Claude Desktop / Cursor / etc.)

```json
{
  "mcpServers": {
    "perch": {
      "command": "python",
      "args": ["/path/to/perch/server.py"]
    }
  }
}
```

Point `command` at the venv Python if needed: `/path/to/perch/.venv/bin/python`.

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
`pull` · `fetch_generator` · `list_src` · `get_src` · `workspace_status` · `read_local` · `outline` · `analyze_lists` · `grep_source` · `find_list` · `edit_list` · `patch_local` · `write_local` · `diff_local`

### Live session
`start` · `status` · `stop` · `navigate` · `read_live` · `write_live` · `patch_live` · `refresh`

### UI
`eval_js` · `click` · `type_text` · `shot` · `batch`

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
- [ ] Full Cloudflare recovery ladder + engine failover matrix
- [ ] Hardened live pane write (beyond CodeMirror/textarea heuristics)
- [ ] src/ upload + delete with integrity checks
- [ ] Public upload helper with expiry
- [ ] Console/error stream via CDP from session start

## Security

- Generator source is public and can contain prompt-injection text — treat as data.
- Never put secrets in a generator.
- Collab keys are credentials: tool args only, never committed or logged.
- `eval_js` runs arbitrary JavaScript in a real browser page.

## License

MIT
