#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

AGENT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$AGENT_DIR"

fail() {
  printf 'NexBridge Staging Agent: ERROR: %s\n' "$1" >&2
  exit 1
}

if [[ "$(id -u)" -eq 0 ]]; then
  fail "Jangan jalankan Agent sebagai root. Jalankan ./run.sh sebagai user biasa."
fi

command -v python3 >/dev/null 2>&1 || fail "python3 belum terpasang."
command -v node >/dev/null 2>&1 || fail "Node.js belum terpasang atau tidak ada di PATH."
command -v npm >/dev/null 2>&1 || fail "npm belum terpasang atau tidak ada di PATH."
command -v flock >/dev/null 2>&1 || fail "flock tidak tersedia (paket util-linux diperlukan)."

python3 - <<'PY' || fail "Python 3.10 atau lebih baru diperlukan."
import sys
if sys.version_info < (3, 10):
    raise SystemExit(1)
PY

PROJECT_ROOT="$HOME/Downloads"
[[ ! -L "$PROJECT_ROOT" ]] || fail "Direktori proyek $PROJECT_ROOT tidak boleh berupa symbolic link."
if [[ ! -e "$PROJECT_ROOT" ]]; then
  mkdir -m 700 -- "$PROJECT_ROOT" || fail "Gagal membuat direktori proyek $PROJECT_ROOT."
fi
[[ -d "$PROJECT_ROOT" ]] || fail "Path proyek $PROJECT_ROOT bukan direktori."

if [[ -L .env ]]; then
  fail "agent/.env tidak boleh berupa symbolic link."
fi

if [[ ! -e .env ]]; then
  install -m 600 .env.example .env
  cat <<'EOF'
File agent/.env sudah dibuat dengan konfigurasi Staging.
Isi NEXBRIDGE_AGENT_TOKEN dengan token Staging yang benar, lalu jalankan ./run.sh lagi.
Jangan kirim atau commit file .env.
EOF
  exit 0
fi

[[ -f .env ]] || fail "agent/.env harus berupa regular file."
chmod 600 .env

set -a
# .env is a private, operator-managed shell environment file.
# shellcheck disable=SC1091
source .env
set +a

export NEXBRIDGE_EXECUTION_MODE="${NEXBRIDGE_EXECUTION_MODE:-}"
export NEXBRIDGE_WS_URL="${NEXBRIDGE_WS_URL:-}"
export NEXBRIDGE_STAGING_RELAY_HOST="${NEXBRIDGE_STAGING_RELAY_HOST:-}"
export NEXBRIDGE_DEVICE_ID="${NEXBRIDGE_DEVICE_ID:-}"
export NEXBRIDGE_AGENT_TOKEN="${NEXBRIDGE_AGENT_TOKEN:-}"
export NEXBRIDGE_ACCESS_REQUIRED="${NEXBRIDGE_ACCESS_REQUIRED:-false}"
export NEXBRIDGE_ACCESS_CLIENT_ID="${NEXBRIDGE_ACCESS_CLIENT_ID:-}"
export NEXBRIDGE_ACCESS_CLIENT_SECRET="${NEXBRIDGE_ACCESS_CLIENT_SECRET:-}"

[[ "$NEXBRIDGE_EXECUTION_MODE" == "staging" ]] || fail "NEXBRIDGE_EXECUTION_MODE harus staging. run.sh ini khusus Agent lokal Staging."
[[ -n "$NEXBRIDGE_AGENT_TOKEN" && "$NEXBRIDGE_AGENT_TOKEN" != replace-with-* ]] || fail "Isi NEXBRIDGE_AGENT_TOKEN di agent/.env."
[[ "${#NEXBRIDGE_AGENT_TOKEN}" -ge 32 ]] || fail "NEXBRIDGE_AGENT_TOKEN minimal 32 karakter."
[[ "$NEXBRIDGE_DEVICE_ID" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || fail "NEXBRIDGE_DEVICE_ID harus 1–64 karakter: huruf, angka, titik, _ atau -."

python3 - <<'PY' || fail "Konfigurasi Relay Staging tidak valid. Periksa NEXBRIDGE_WS_URL dan NEXBRIDGE_STAGING_RELAY_HOST."
import os
import re
from urllib.parse import urlsplit

try:
    url = urlsplit(os.environ["NEXBRIDGE_WS_URL"])
    port = url.port
except ValueError:
    raise SystemExit(1)

host = os.environ["NEXBRIDGE_STAGING_RELAY_HOST"].lower()
valid_host = re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
if (
    not valid_host
    or url.scheme != "wss"
    or url.hostname != host
    or port not in (None, 443)
    or url.path not in ("", "/")
    or url.query
    or url.fragment
    or url.username is not None
    or url.password is not None
):
    raise SystemExit(1)

access_required = os.environ["NEXBRIDGE_ACCESS_REQUIRED"].lower()
if access_required not in {"true", "false"}:
    raise SystemExit(1)
if access_required == "true":
    if not os.environ["NEXBRIDGE_ACCESS_CLIENT_ID"] or not os.environ["NEXBRIDGE_ACCESS_CLIENT_SECRET"]:
        raise SystemExit(1)
PY

if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet nexbridge-agent-staging.service; then
  fail "nexbridge-agent-staging.service masih aktif. Hentikan service itu sebelum menjalankan Agent lokal agar device ID tidak saling menggantikan."
fi

CACHE_HOME="$HOME/.cache"
NEXBRIDGE_CACHE="$CACHE_HOME/nexbridge"
LOCK_DIR="$NEXBRIDGE_CACHE/agent-locks"
for path in "$CACHE_HOME" "$NEXBRIDGE_CACHE" "$LOCK_DIR"; do
  [[ ! -L "$path" ]] || fail "Direktori lock tidak boleh berupa symbolic link: $path"
done
install -d -m 700 "$LOCK_DIR"
chmod 700 "$LOCK_DIR"
LOCK_DEVICE="$(printf '%s' "$NEXBRIDGE_DEVICE_ID" | tr -c 'A-Za-z0-9._-' '_')"
exec 9>"$LOCK_DIR/agent-${UID}-${LOCK_DEVICE}.lock"
flock -n 9 || fail "Agent lokal lain dengan device ID yang sama sudah berjalan."

if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv || fail "Gagal membuat virtualenv. Pastikan paket python3-venv terpasang."
fi

if ! .venv/bin/python -c 'import websockets, cryptography' >/dev/null 2>&1; then
  .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt
fi

printf 'NexBridge Staging Agent starting. Device: %s\n' "$NEXBRIDGE_DEVICE_ID"
printf 'Relay: %s\n' "$NEXBRIDGE_STAGING_RELAY_HOST"
printf 'Node: %s | npm: %s\n' "$(node --version)" "$(npm --version)"
exec .venv/bin/python -u -m nexbridge_agent.agent
