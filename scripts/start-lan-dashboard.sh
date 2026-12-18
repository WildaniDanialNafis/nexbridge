#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
LOG_DIR="$ROOT/.local-logs"
mkdir -p "$LOG_DIR"
WORKER_LOG="$LOG_DIR/worker.log"
WEB_LOG="$LOG_DIR/web.log"
WORKER_PID=""
WEB_PID=""
TAIL_PID=""

fail() { printf '\n[NexBridge] ERROR: %s\n' "$*" >&2; exit 1; }
cleanup() {
  trap - INT TERM EXIT
  printf '\n[NexBridge] Menghentikan Dashboard dan Worker...\n'
  for pid in "$TAIL_PID" "$WEB_PID" "$WORKER_PID"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then kill "$pid" 2>/dev/null || true; fi
  done
  for pid in "$WEB_PID" "$WORKER_PID"; do
    if [[ -n "$pid" ]]; then wait "$pid" 2>/dev/null || true; fi
  done
  printf '[NexBridge] Dashboard dan Worker dihentikan.\n'
}
trap cleanup INT TERM EXIT

if [[ "${EUID}" -eq 0 ]]; then fail "Jangan jalankan NexBridge sebagai root. Gunakan akun Ubuntu biasa."; fi
for cmd in node npm curl ss ip openssl bash; do
  command -v "$cmd" >/dev/null 2>&1 || fail "Perintah '$cmd' belum terpasang."
done
[[ -x "$ROOT/node_modules/.bin/next" ]] || fail "Dependencies Node belum terpasang. Jalankan: npm install"
[[ -x "$ROOT/node_modules/.bin/wrangler" ]] || fail "Wrangler belum terpasang. Jalankan: npm install"

# Reuse the existing first-run setup, but never read or start the Agent.
if [[ ! -f "$ROOT/.env.local" || ! -f "$ROOT/worker/.dev.vars" || ! -f "$ROOT/agent/.env" ]]; then
  "$ROOT/scripts/setup-lan.sh"
fi

set -a
# shellcheck disable=SC1091
source "$ROOT/worker/.dev.vars"
# shellcheck disable=SC1091
source "$ROOT/.env.local"
set +a

[[ -n "${AGENT_TOKEN:-}" && -n "${DASHBOARD_TOKEN:-}" ]] || fail "Token Worker kosong di worker/.dev.vars."
[[ -n "${NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN:-}" ]] || fail "Dashboard token kosong di .env.local."
[[ "$DASHBOARD_TOKEN" == "$NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN" ]] || fail "Token dashboard tidak cocok. Periksa konfigurasi lokal."
DEVICE_WEB="${NEXT_PUBLIC_BRIDGE_DEVICE_ID:-ubuntu-main}"
[[ "$DEVICE_WEB" =~ ^[a-zA-Z0-9_-]{1,64}$ ]] || fail "Device ID hanya boleh memakai huruf, angka, _ dan -."

LAN_IPS_CSV="$(node "$ROOT/scripts/detect-lan-address.mjs" --all)" || fail "Tidak bisa mendeteksi IP LAN fisik laptop."
LAN_IP="$(node "$ROOT/scripts/detect-lan-address.mjs" --primary)" || fail "Tidak bisa menentukan IP LAN utama laptop."
[[ -n "$LAN_IP" && -n "$LAN_IPS_CSV" ]] || fail "Tidak bisa mendeteksi IP LAN laptop."

if grep -q '^NEXT_PUBLIC_BRIDGE_WS_URL=' "$ROOT/.env.local"; then
  sed -i 's|^NEXT_PUBLIC_BRIDGE_WS_URL=.*|NEXT_PUBLIC_BRIDGE_WS_URL=ws://localhost:8787|' "$ROOT/.env.local"
else
  printf '\nNEXT_PUBLIC_BRIDGE_WS_URL=ws://localhost:8787\n' >> "$ROOT/.env.local"
fi
export NEXT_PUBLIC_BRIDGE_WS_URL=ws://localhost:8787

for port in 8787 3001; do
  if ss -lntH "sport = :$port" | grep -q .; then
    fail "Port $port sudah digunakan. Hentikan service lama; periksa: ss -lntp | grep :$port"
  fi
done

: > "$WORKER_LOG"
: > "$WEB_LOG"

printf '\n==================================================\n'
printf ' NexBridge — Dashboard-only troubleshooting mode\n'
printf '==================================================\n'
printf 'Dashboard : http://%s:3001\n' "$LAN_IP"
printf 'Relay     : ws://<dashboard-host>:8787\n'
printf 'Agent     : TIDAK DIJALANKAN (status akan Offline)\n'
printf 'Execution : TIDAK TERSEDIA — jangan gunakan operasi proyek/perintah\n'
printf 'Logs      : %s\n\n' "$LOG_DIR"

"$ROOT/node_modules/.bin/wrangler" dev --config "$ROOT/worker/wrangler.toml" --ip 0.0.0.0 --port 8787 >"$WORKER_LOG" 2>&1 &
WORKER_PID=$!
worker_ready=0
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8787/ >/dev/null 2>&1; then worker_ready=1; break; fi
  if ! kill -0 "$WORKER_PID" 2>/dev/null; then break; fi
  sleep 1
done
[[ "$worker_ready" == "1" ]] || { tail -n 60 "$WORKER_LOG" >&2 || true; fail "Cloudflare Worker tidak siap pada port 8787."; }
printf '[OK] Cloudflare Worker siap. Agent tetap Offline.\n'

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

printf '[OK] Dashboard siap. Origin LAN: %s\n' "$LAN_IPS_CSV"
printf '\nBuka dari browser: http://%s:3001\n' "$LAN_IP"
printf 'Mode ini hanya untuk memeriksa UI/status. Agent tidak berjalan; command, Git, dan operasi proyek tidak tersedia.\n'
printf 'Untuk mencoba eksekusi, hentikan mode ini lalu gunakan launcher normal hanya setelah sandbox host tervalidasi.\n'
printf 'Biarkan terminal ini tetap berjalan. Tekan Ctrl+C untuk menghentikan service.\n\n'

tail -n 20 -f "$WORKER_LOG" "$WEB_LOG" &
TAIL_PID=$!
while true; do
  if ! kill -0 "$WORKER_PID" 2>/dev/null; then fail "Worker berhenti. Periksa $WORKER_LOG"; fi
  if ! kill -0 "$WEB_PID" 2>/dev/null; then fail "Next.js berhenti. Periksa $WEB_LOG"; fi
  sleep 1
done
