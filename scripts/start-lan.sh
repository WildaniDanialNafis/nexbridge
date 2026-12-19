#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
LOG_DIR="$ROOT/.local-logs"
mkdir -p "$LOG_DIR"
WORKER_LOG="$LOG_DIR/worker.log"
AGENT_LOG="$LOG_DIR/agent.log"
WEB_LOG="$LOG_DIR/web.log"
WORKER_PID=""
AGENT_PID=""
WEB_PID=""
TAIL_PID=""

fail() { printf '\n[NexBridge] ERROR: %s\n' "$*" >&2; exit 1; }
cleanup() {
  trap - INT TERM EXIT
  printf '\n[NexBridge] Menghentikan semua service...\n'
  for pid in "$TAIL_PID" "$WEB_PID" "$AGENT_PID" "$WORKER_PID"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then kill "$pid" 2>/dev/null || true; fi
  done
  for pid in "$WEB_PID" "$AGENT_PID" "$WORKER_PID"; do
    if [[ -n "$pid" ]]; then wait "$pid" 2>/dev/null || true; fi
  done
  printf '[NexBridge] Semua service dihentikan.\n'
}
trap cleanup INT TERM EXIT

if [[ "${EUID}" -eq 0 ]]; then fail "Jangan jalankan NexBridge sebagai root. Gunakan akun Ubuntu biasa."; fi

for cmd in node npm python3 git curl ss ip openssl bash; do
  command -v "$cmd" >/dev/null 2>&1 || fail "Perintah '$cmd' belum terpasang."
done
if [[ "${NEXBRIDGE_DEV_MODE:-0}" != "1" ]]; then
  command -v systemd-run >/dev/null 2>&1 || fail "Perintah systemd-run belum terpasang."
fi
[[ -x "$ROOT/node_modules/.bin/next" ]] || fail "Dependencies Node belum terpasang. Jalankan: npm install"
[[ -x "$ROOT/node_modules/.bin/wrangler" ]] || fail "Wrangler belum terpasang. Jalankan: npm install"

# First launch creates three local secret files automatically.
if [[ ! -f "$ROOT/.env.local" || ! -f "$ROOT/worker/.dev.vars" || ! -f "$ROOT/agent/.env" ]]; then
  "$ROOT/scripts/setup-lan.sh"
fi

# Read simple KEY=value local files. setup-lan generates values safe for shell sourcing.
set -a
# shellcheck disable=SC1091
source "$ROOT/worker/.dev.vars"
# shellcheck disable=SC1091
source "$ROOT/.env.local"
# shellcheck disable=SC1091
source "$ROOT/agent/.env"
set +a

[[ -n "${AGENT_TOKEN:-}" && -n "${DASHBOARD_TOKEN:-}" ]] || fail "AGENT_TOKEN/DASHBOARD_TOKEN kosong di worker/.dev.vars."
[[ -n "${NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN:-}" ]] || fail "Dashboard token kosong di .env.local."
[[ -n "${NEXBRIDGE_AGENT_TOKEN:-}" ]] || fail "Agent token kosong di agent/.env."
[[ "$DASHBOARD_TOKEN" == "$NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN" ]] || fail "Token dashboard tidak cocok antar konfigurasi. Jalankan setup ulang setelah backup file lokal."
[[ "$AGENT_TOKEN" == "$NEXBRIDGE_AGENT_TOKEN" ]] || fail "Token agent tidak cocok antar konfigurasi. Jalankan setup ulang setelah backup file lokal."

DEVICE_WEB="${NEXT_PUBLIC_BRIDGE_DEVICE_ID:-ubuntu-main}"
DEVICE_AGENT="${NEXBRIDGE_DEVICE_ID:-ubuntu-main}"
[[ "$DEVICE_WEB" == "$DEVICE_AGENT" ]] || fail "Device ID dashboard dan agent harus sama."
[[ "$DEVICE_WEB" =~ ^[a-zA-Z0-9_-]{1,64}$ ]] || fail "Device ID hanya boleh memakai huruf, angka, _ dan -."

# Prefer a real Wi-Fi/Ethernet address over Docker/VPN/bridge addresses.
# Keep all active physical LAN IPs so Next.js accepts whichever address the
# phone uses to open the dashboard. NEXBRIDGE_LAN_IP_OVERRIDE can pin one.
LAN_IPS_CSV="$(node "$ROOT/scripts/detect-lan-address.mjs" --all)" || fail "Tidak bisa mendeteksi IP LAN fisik laptop. Periksa koneksi Wi-Fi/Ethernet."
LAN_IP="$(node "$ROOT/scripts/detect-lan-address.mjs" --primary)" || fail "Tidak bisa menentukan IP LAN utama laptop."
[[ -n "$LAN_IP" && -n "$LAN_IPS_CSV" ]] || fail "Tidak bisa mendeteksi IP LAN laptop."
IFS=',' read -r -a LAN_IP_ARRAY <<< "$LAN_IPS_CSV"

# Browser resolves localhost against the hostname used to open the dashboard.
if grep -q '^NEXT_PUBLIC_BRIDGE_WS_URL=' "$ROOT/.env.local"; then
  sed -i 's|^NEXT_PUBLIC_BRIDGE_WS_URL=.*|NEXT_PUBLIC_BRIDGE_WS_URL=ws://localhost:8787|' "$ROOT/.env.local"
else
  printf '\nNEXT_PUBLIC_BRIDGE_WS_URL=ws://localhost:8787\n' >> "$ROOT/.env.local"
fi
# Ensure Next.js receives the loopback template even if an older shell value was sourced.
export NEXT_PUBLIC_BRIDGE_WS_URL=ws://localhost:8787

if [[ ! -x "$ROOT/agent/.venv/bin/python" ]]; then
  python3 -m venv "$ROOT/agent/.venv"
fi
"$ROOT/agent/.venv/bin/python" -m pip install -q -r "$ROOT/agent/requirements.txt"

for port in 8787 3001; do
  if ss -lntH "sport = :$port" | grep -q .; then
    fail "Port $port sudah digunakan. Hentikan service lama. Periksa: ss -lntp | grep :$port"
  fi
done

: > "$WORKER_LOG"
: > "$AGENT_LOG"
: > "$WEB_LOG"

printf '\n==================================================\n'
printf ' NexBridge v0.3.4 — Physical LAN Detection & Bash Command Workspace\n'
printf '==================================================\n'
printf 'Device ID : %s\n' "$DEVICE_WEB"
printf 'Primary LAN IP : %s\n' "$LAN_IP"
printf 'Dashboard      : http://%s:3001\n' "$LAN_IP"
printf 'Relay host     : derived from the dashboard URL (ws://<same-host>:8787)\n'
if [[ "${#LAN_IP_ARRAY[@]}" -gt 1 ]]; then
  printf 'Other active physical LAN addresses:\n'
  for address in "${LAN_IP_ARRAY[@]}"; do
    [[ "$address" == "$LAN_IP" ]] || printf '  http://%s:3001\n' "$address"
  done
fi
if [[ "${NEXBRIDGE_DEV_MODE:-0}" == "1" ]]; then
  printf 'Execution : DEVELOPMENT MODE — direct local process + terminal approval (NO OS SANDBOX)\n'
else
  printf 'Execution : systemd transient user-service sandbox + local terminal approval\n'
fi
printf 'Projects  : package.json projects directly inside ~/Downloads\n'
printf 'Directory : ~/Downloads\n'
printf 'Log files : %s\n\n' "$LOG_DIR"

# 1. Start Worker relay.
"$ROOT/node_modules/.bin/wrangler" dev --config "$ROOT/worker/wrangler.toml" --ip 0.0.0.0 --port 8787 >"$WORKER_LOG" 2>&1 &
WORKER_PID=$!
worker_ready=0
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8787/ >/dev/null 2>&1; then worker_ready=1; break; fi
  if ! kill -0 "$WORKER_PID" 2>/dev/null; then break; fi
  sleep 1
done
[[ "$worker_ready" == "1" ]] || { tail -n 60 "$WORKER_LOG" >&2 || true; fail "Cloudflare Worker tidak siap pada port 8787."; }
printf '[OK] Cloudflare Worker siap.\n'

# 2. Start the Python Agent and require successful connection before proceeding.
(
  cd "$ROOT/agent"
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
  exec .venv/bin/python -u -m nexbridge_agent.agent
) >"$AGENT_LOG" 2>&1 &
AGENT_PID=$!
agent_ready=0
for _ in $(seq 1 20); do
  if grep -q 'Connected to NexBridge relay' "$AGENT_LOG"; then agent_ready=1; break; fi
  if ! kill -0 "$AGENT_PID" 2>/dev/null; then break; fi
  sleep 1
done
if [[ "$agent_ready" != "1" ]]; then
  tail -n 60 "$AGENT_LOG" >&2 || true
  fail "Python Agent belum terhubung ke Worker. Periksa token, URL, dan log di atas."
fi
printf '[OK] Python Agent terhubung ke Worker.\n'
if [[ "${NEXBRIDGE_DEV_MODE:-0}" == "1" ]]; then
  printf '[WARNING] DEVELOPMENT MODE aktif: perintah berjalan dengan hak akses user Linux.\n'
fi

# 3. Start Next.js with the actual LAN host allow-listed for dev resources.
# Clear stale dev output so NEXT_PUBLIC token/URL values are recompiled from
# the current local configuration, especially after switching release archives.
rm -rf "$ROOT/.next"
export NEXBRIDGE_ALLOWED_DEV_ORIGINS="$LAN_IPS_CSV,localhost,127.0.0.1"
"$ROOT/node_modules/.bin/next" dev --hostname 0.0.0.0 --port 3001 >"$WEB_LOG" 2>&1 &
WEB_PID=$!
web_ready=0
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:3001/ >/dev/null 2>&1; then web_ready=1; break; fi
  if ! kill -0 "$WEB_PID" 2>/dev/null; then break; fi
  sleep 1
done
[[ "$web_ready" == "1" ]] || { tail -n 60 "$WEB_LOG" >&2 || true; fail "Next.js tidak siap pada port 3001."; }
printf '[OK] Next.js siap; origin LAN berikut diizinkan: %s\n' "$LAN_IPS_CSV"
printf '\nBuka dari browser HP pada Wi-Fi yang sama:\n  http://%s:3001\n' "$LAN_IP"
printf '\nBuka URL dashboard dengan IP Wi-Fi/Ethernet yang dapat dijangkau HP.\n'
printf 'Worker harus mencatat dua koneksi WebSocket: role=agent dan role=dashboard.\n'
printf 'Saat menjalankan perintah dari dashboard, periksa prompt persetujuan lokal di terminal ini.\n'
printf 'Biarkan terminal ini tetap berjalan. Tekan Ctrl+C sekali untuk menghentikan semua service.\n\n'

tail -n 20 -f "$WORKER_LOG" "$AGENT_LOG" "$WEB_LOG" &
TAIL_PID=$!

# Exit if any core service unexpectedly stops; cleanup then terminates the rest.
while true; do
  if ! kill -0 "$WORKER_PID" 2>/dev/null; then fail "Worker berhenti. Periksa $WORKER_LOG"; fi
  if ! kill -0 "$AGENT_PID" 2>/dev/null; then fail "Python Agent berhenti. Periksa $AGENT_LOG"; fi
  if ! kill -0 "$WEB_PID" 2>/dev/null; then fail "Next.js berhenti. Periksa $WEB_LOG"; fi
  sleep 1
done
