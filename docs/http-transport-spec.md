# perch HTTP transport spec

Goal: perch usable from clients that cannot spawn stdio servers:
Claude mobile/web custom connectors, RikkaHub, Egolino, remote
Claude Code. Stdio stays default and unchanged.

Status: phase 1 implemented (bearer auth covers Claude custom
connectors via API-key header; OAuth not needed).

## CLI
- `--http` flag, optional `--http=HOST:PORT` (default 127.0.0.1:8765)
- Env: PERCH_HTTP=1, PERCH_HTTP_HOST, PERCH_HTTP_PORT
- main(): http sets mcp.settings.host/port, runs uvicorn over
  wrapped mcp.streamable_http_app(); else mcp.run() as today
- uvicorn/starlette become explicit dependencies

## Auth (non-negotiable)
- PERCH_HTTP_TOKEN required when host is not loopback; refuse start
- Bearer middleware on ASGI app, constant-time compare, 401 JSON,
  /healthz exempt
- Phase 1: Claude Code, RikkaHub, Egolino (custom headers)
- Phase 2 if claude.ai/mobile rejects bearer-only: OAuth 2.1 via
  SDK auth settings, single-user. Spec separately.

## Safety defaults
- Loopback bind default; tunnel (Cloudflare/Tailscale) documented,
  never raw 0.0.0.0
- --profile=full over HTTP refused unless PERCH_HTTP_ALLOW_FULL=1
- --read-only + --http recommended for anything exposed
- allowed_hosts from PERCH_HTTP_ALLOWED_HOSTS for tunnel domains
- Startup banner: URL, profile, tool count, auth on/off, no token

## Session model
- Single global browser session/workspace: single-user by design
- Stateful sessions, max_sessions 4
- Existing push lock serializes writes

## Doctor + docs
- perch doctor reports http config, prints client add commands
- README: local, LAN, tunnel setups with exact client steps

## Tests (offline, CI-safe)
- test_http_transport.py: initialize handshake, tools/list count
  per profile, 401/200 token behavior, full-profile refusal,
  loopback-no-token allowed. No live Perchance calls.

## Out of scope
- Multi-user, per-user workspaces, legacy SSE, hosting for others
