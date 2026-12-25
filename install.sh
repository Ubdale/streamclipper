#!/usr/bin/env bash
# Usage: sudo bash install.sh [your.domain.com]
# Without a domain it uses a free <your-ip>.sslip.io address.
set -euo pipefail
cd "$(dirname "$0")"
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
if [ ! -f .env ]; then
  DOMAIN="${1:-}"
  if [ -z "$DOMAIN" ]; then
    IP="$(curl -4fsS https://api.ipify.org)"
    DOMAIN="${IP//./-}.sslip.io"
  fi
  PORT=8080
  while ss -ltnH "sport = :$PORT" | grep -q .; do PORT=$((PORT + 1)); done
  PROFILE=https
  if ss -ltnH '( sport = :80 or sport = :443 )' | grep -q .; then PROFILE=""; fi
  umask 077
  cat > .env <<EOF
DOMAIN=$DOMAIN
PUBLIC_URL=https://$DOMAIN
APP_USERNAME=admin
APP_PASSWORD=$(head -c 18 /dev/urandom | base64 | tr '+/' '-_')
APP_PORT=$PORT
WHISPER_MODEL=small
COMPOSE_PROFILES=$PROFILE
EOF
fi
. ./.env
docker compose up -d --build
echo
echo "Panel:    $PUBLIC_URL"
echo "Username: ${APP_USERNAME:-admin}"
echo "Password: $APP_PASSWORD"
if [ -z "$COMPOSE_PROFILES" ]; then
  echo
  echo "Ports 80/443 are already used by another web server, so nothing of yours was touched."
  echo "Point $DOMAIN at http://127.0.0.1:$APP_PORT in that server, with HTTPS. For nginx:"
  echo "  server { server_name $DOMAIN; location / { proxy_pass http://127.0.0.1:$APP_PORT; proxy_set_header Host \$host; } }"
  echo "  then: certbot --nginx -d $DOMAIN"
fi
