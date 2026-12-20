#!/usr/bin/env bash
set -e
ENV_FILE="$HOME/samaritan/.env"
if [ ! -f "$ENV_FILE" ]; then
  echo "Arquivo $ENV_FILE não encontrado."
  exit 1
fi
set -a
. "$ENV_FILE"
set +a
if [ -z "${TELEGRAM_BOT_TOKEN:-}" ] || [ -z "${TELEGRAM_CHAT_ID:-}" ]; then
  echo "Preencha TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID em $ENV_FILE antes de rodar."
  exit 1
fi
pm2 restart samaritan-bridge --update-env
sleep 2
echo "=== HEALTH ==="
curl -s http://127.0.0.1:8082/health && echo ""
echo "=== AUDIT ==="
curl -s "http://127.0.0.1:8082/audit?url=http://127.0.0.1:8081" && echo ""
echo "=== HISTORY ==="
curl -s http://127.0.0.1:8082/history && echo ""
