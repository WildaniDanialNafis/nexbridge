#!/usr/bin/env bash
set -Eeuo pipefail

INSTALL_ROOT="/opt/nexbridge"
PYTHON="$INSTALL_ROOT/agent/.venv/bin/python"
ENV_FILE="/etc/nexbridge/runtime.env"

if [[ "${EUID}" -eq 0 ]]; then
  echo "Jalankan dari terminal owner biasa, bukan sebagai root." >&2
  exit 1
fi
if [[ ! -t 0 || ! -t 1 || ! -e /dev/tty ]]; then
  echo "Owner Broker membutuhkan terminal interaktif (/dev/tty)." >&2
  exit 1
fi
if ! command -v sudo >/dev/null 2>&1; then
  echo "sudo belum tersedia." >&2
  exit 1
fi
if [[ ! -x "$PYTHON" || ! -f "$ENV_FILE" ]]; then
  echo "Runtime NexBridge belum dipasang di /opt/nexbridge atau konfigurasi belum tersedia." >&2
  exit 1
fi

cd "$INSTALL_ROOT/agent"
# sudo switches to the dedicated Broker UID while retaining this controlling
# terminal. The Broker prompts here for each mutating operation; do not daemonize.
exec sudo -u nexbridge-broker -- "$PYTHON" -m nexbridge_agent.broker_main --env-file "$ENV_FILE"
