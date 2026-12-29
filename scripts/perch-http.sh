#!/data/data/com.termux/files/usr/bin/bash
# perch over HTTP + Cloudflare quick tunnel, one command.
# Usage: scripts/perch-http.sh [profile]   (default live)
set -e
PROFILE="${1:-live}"
TOKEN_FILE="$HOME/.perch-http-token"
[ -s "$TOKEN_FILE" ] || { umask 077; python3 -c "import secrets;open('$TOKEN_FILE','w').write(secrets.token_hex(24))"; chmod 600 "$TOKEN_FILE"; }
termux-wake-lock 2>/dev/null || true
cloudflared tunnel --protocol http2 --url http://localhost:8765 > "$HOME/.perch-tunnel.log" 2>&1 &
TUNNEL_PID=$!
trap 'kill $TUNNEL_PID 2>/dev/null' EXIT
for i in $(seq 1 30); do
  HOST=$(grep -o "[a-z][a-z-]*[a-z]\.trycloudflare\.com" "$HOME/.perch-tunnel.log" | head -1)
  [ -n "$HOST" ] && break; sleep 1
done
[ -n "$HOST" ] || { echo "tunnel failed, see ~/.perch-tunnel.log"; exit 1; }
echo "Connector URL: https://$HOST/mcp"
echo "Auth: API key, Authorization: Bearer, token in $TOKEN_FILE"
PERCH_HTTP_ALLOWED_HOSTS="$HOST" PERCH_HTTP_CORS_ORIGINS="https://*.perchance.org,https://perchance.org" PERCH_HTTP_TOKEN="$(cat "$TOKEN_FILE")" \
  exec "${PERCH_PYTHON:-$HOME/perch/.venv/bin/python}" server.py --http --profile="$PROFILE"
