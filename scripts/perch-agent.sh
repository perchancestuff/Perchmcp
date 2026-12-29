#!/data/data/com.termux/files/usr/bin/bash
# One command: tunnel + perch HTTP (live) for forge-mcp-agent / forge-mcp-client
set -e
cd ~/Perchmcp
PROFILE="${1:-live}"
[ -f ~/.perch-http-token ] || head -c 24 /dev/urandom | base64 | tr -d '/+=' > ~/.perch-http-token
chmod 600 ~/.perch-http-token
pkill -f "server.py --http" || true
pkill -f "cloudflared tunnel" || true
sleep 2
nohup cloudflared tunnel --protocol http2 --url http://localhost:8765 > ~/cloudflared.log 2>&1 &
HOST=""
for i in $(seq 1 30); do
  HOST=$(grep -oE "[a-z0-9-]+\.trycloudflare\.com" ~/cloudflared.log | head -1 || true)
  [ -n "$HOST" ] && break; sleep 2
done
[ -n "$HOST" ] || { echo "tunnel failed"; tail -20 ~/cloudflared.log; exit 1; }
PERCH_HTTP_STATELESS=1 PERCH_HTTP_TOKEN=$(cat ~/.perch-http-token) \
PERCH_HTTP_ALLOWED_HOSTS=$HOST \
PERCH_HTTP_CORS_ORIGINS='https://*.perchance.org,https://perchance.org' \
nohup ~/perch/.venv/bin/python server.py --http --profile=$PROFILE > ~/perch-http.log 2>&1 &
sleep 4
echo "profile: $PROFILE"
echo "URL:     https://$HOST/mcp"
echo "token:   in ~/.perch-http-token (cat it, do not paste in chat)"
tail -2 ~/perch-http.log
