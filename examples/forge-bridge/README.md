# Forge Bridge watcher

Queue jobs from your phone at https://perchance.org/forge-bridge and run
them on your own machine through Perchmcp. Allowlisted job types only:
`ping`, `check`, `audit`, `helper` (AI Helper draft, never saved).

## Setup

1. Install Perchmcp: `pip install perch-mcp`
   (repo: https://github.com/perchancestuff/Perchmcp)
2. Install the MCP client: `pip install mcp`
3. Log into Perchance in the browser profile Perchmcp uses, and open
   forge-bridge once so it can create your sync code.
4. Run the watcher: `python bridge_watcher.py`
   It prints your sync code. On your phone, open forge-bridge and pair
   with that code. Keep the code private: anyone with it can queue jobs.
5. Queue a `ping` job from the phone. You should get `pong` back.

## Config (env)

- `PERCH_MCP_CMD`: MCP server command (default `perch-mcp`).
  From a clone: `PERCH_MCP_CMD=python PERCH_MCP_ARGS="server.py --profile=full" PERCH_DIR=~/Perchmcp`
- `PERCH_MCP_ARGS`: server args (default `--profile=full`).
- `PERCH_DIR`: working directory for the server (default: current).

Optional helper context: `~/helper_rules.txt` and `~/briefs/<generator>.md`
are prepended to helper prompts when present.
