#!/usr/bin/env bash
# One-time setup + (re)deploy on an Oracle Cloud Always Free Ubuntu VM.
#   cd ~/docgen-ai-chatbot/deploy/oracle && ./setup.sh
# Needs ../../backend/.env with the API keys (copy it from your PC with scp; it is never in Git).
set -euo pipefail
cd "$(dirname "$0")"
ENV_APP=../../backend/.env

if [ ! -f "$ENV_APP" ]; then
  echo "Missing backend/.env - copy it from your PC first:  scp backend/.env ubuntu@<vm-ip>:~/docgen-ai-chatbot/backend/.env"
  exit 1
fi

# 1. Docker (Ubuntu's own packages)
if ! command -v docker >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y docker.io docker-compose-v2
  sudo systemctl enable --now docker
fi

# 2. Oracle's Ubuntu images block everything but SSH in iptables (on top of the VCN security list)
for port in 80 443; do
  if ! sudo iptables -C INPUT -p tcp --dport "$port" -m state --state NEW -j ACCEPT 2>/dev/null; then
    sudo iptables -I INPUT 1 -p tcp --dport "$port" -m state --state NEW -j ACCEPT
  fi
done
if command -v netfilter-persistent >/dev/null 2>&1; then sudo netfilter-persistent save; fi

# 3. Stack settings: database password and the HTTPS hostname (<ip>.sslip.io resolves to this VM)
if [ ! -f .env ]; then
  ip="${1:-$(curl -fsS https://api.ipify.org)}"
  {
    echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)"
    echo "SITE_ADDRESS=${ip//./-}.sslip.io"
  } > .env
  chmod 600 .env
fi

# 4. Production secrets the app refuses to start without
set_if_missing() {  # name value
  if ! grep -qE "^$1=.+" "$ENV_APP"; then
    sed -i "/^$1=/d" "$ENV_APP"
    echo "$1=$2" >> "$ENV_APP"
    echo "Generated $1 in backend/.env"
  fi
}
set_if_missing JWT_SECRET "$(openssl rand -hex 32)"
set_if_missing PROXY_SECRET "$(openssl rand -hex 24)"
chmod 600 "$ENV_APP"

# 5. Build and start
sudo docker compose up -d --build

site="https://$(grep '^SITE_ADDRESS=' .env | cut -d= -f2)"
echo "Waiting for $site/api/health ..."
for _ in $(seq 1 60); do
  if curl -fsS "$site/api/health" >/dev/null 2>&1; then
    echo
    echo "Backend is live: $site"
    echo "Cloudflare Pages settings:  BACKEND_URL=$site   PROXY_SECRET=(the PROXY_SECRET line in backend/.env)"
    exit 0
  fi
  sleep 5
done
echo "Not answering yet. Check:  sudo docker compose logs --tail 50 api caddy"
exit 1
