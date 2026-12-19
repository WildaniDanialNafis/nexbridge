#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
AGENT_DIR="$ROOT/agent"
ENV_FILE="$AGENT_DIR/.env"

fail() {
  printf '\n[NexBridge] ERROR: %s\n' "$*" >&2
  exit 1
}

[[ "$(id -u)" -ne 0 ]] || fail "Jangan jalankan Agent sebagai root."
[[ -f "$ENV_FILE" && ! -L "$ENV_FILE" ]] || fail "File agent/.env tidak ada, bukan file reguler, atau berupa symlink."
[[ "$(stat -c '%u' "$ENV_FILE")" == "$(id -u)" ]] || fail "agent/.env harus dimiliki akun Linux yang menjalankan Agent."
mode="$(stat -c '%a' "$ENV_FILE")"
(( (8#$mode & 077) == 0 )) || fail "Permission agent/.env terlalu terbuka. Jalankan: chmod 600 agent/.env"

set -a
# shellcheck disable=SC1091
source "$ENV_FILE"
set +a

[[ "${NEXBRIDGE_WS_URL:-}" =~ ^wss://[A-Za-z0-9.-]+(:[0-9]{1,5})?$ ]] || fail "NEXBRIDGE_WS_URL wajib berupa origin wss:// Cloudflare relay, tanpa path."
[[ "${NEXBRIDGE_DEVICE_ID:-}" =~ ^[A-Za-z0-9_-]{1,64}$ ]] || fail "NEXBRIDGE_DEVICE_ID tidak valid."
[[ "${NEXBRIDGE_AGENT_TOKEN:-}" =~ ^.{32,}$ ]] || fail "NEXBRIDGE_AGENT_TOKEN harus berupa token acak minimal 32 karakter."
[[ "${NEXBRIDGE_ACCESS_REQUIRED:-}" == "true" ]] || fail "Mode remote mewajibkan NEXBRIDGE_ACCESS_REQUIRED=true."
[[ -n "${NEXBRIDGE_ACCESS_CLIENT_ID:-}" ]] || fail "NEXBRIDGE_ACCESS_CLIENT_ID belum diisi."
[[ -n "${NEXBRIDGE_ACCESS_CLIENT_SECRET:-}" ]] || fail "NEXBRIDGE_ACCESS_CLIENT_SECRET belum diisi."
[[ -t 0 && -t 1 ]] || fail "Jalankan dari terminal interaktif agar persetujuan lokal Agent tetap tersedia."
[[ -x "$AGENT_DIR/.venv/bin/python" ]] || {
  python3 -m venv "$AGENT_DIR/.venv"
}
"$AGENT_DIR/.venv/bin/python" -m pip install -q -r "$AGENT_DIR/requirements.txt"

printf '\n[NexBridge] Remote Personal Agent\n'
printf 'Relay : %s\n' "$NEXBRIDGE_WS_URL"
printf 'Device: %s\n' "$NEXBRIDGE_DEVICE_ID"
printf 'Auth  : Cloudflare Access Service Token + Agent bearer token\n'
printf 'Mode  : systemd sandbox required; local TTY approval required\n'
printf 'Projects remain on this computer. Keep this terminal open.\n\n'

cd "$AGENT_DIR"
exec .venv/bin/python -u -m nexbridge_agent.agent
