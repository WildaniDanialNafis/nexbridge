#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
umask 077

for cmd in openssl; do
  command -v "$cmd" >/dev/null 2>&1 || {
    printf '[NexBridge] ERROR: %s belum tersedia. Pasang dengan: sudo apt install openssl\n' "$cmd" >&2
    exit 1
  }
done

CONFIGS=("$ROOT/.env.local" "$ROOT/worker/.dev.vars" "$ROOT/agent/.env")
EXISTING=0
for file in "${CONFIGS[@]}"; do
  [[ -f "$file" ]] && ((EXISTING+=1)) || true
done

if [[ "$EXISTING" -eq 3 ]]; then
  if [[ -L "$ROOT/worker/.dev.vars" ]]; then
    printf '[NexBridge] ERROR: worker/.dev.vars tidak boleh berupa symbolic link.\n' >&2
    exit 1
  fi
  if ! grep -q '^ALLOW_LOCAL_DASHBOARD_AUTH=' "$ROOT/worker/.dev.vars"; then
    printf '\nALLOW_LOCAL_DASHBOARD_AUTH=true\n' >> "$ROOT/worker/.dev.vars"
    chmod 600 "$ROOT/worker/.dev.vars"
    printf '[NexBridge] Local-only Dashboard auth mode ditambahkan ke worker/.dev.vars.\n'
  fi
  printf '[NexBridge] Konfigurasi lokal sudah lengkap. Secret tidak diubah.\n'
  printf '[NexBridge] Jalankan: npm run start:lan\n'
  exit 0
fi

if [[ "$EXISTING" -ne 0 ]]; then
  printf '[NexBridge] ERROR: Konfigurasi hanya terisi sebagian. Demi keamanan, setup tidak menimpa atau mencampur token.\n' >&2
  printf 'Periksa dan backup lalu hapus ketiga file konfigurasi lokal berikut, kemudian jalankan npm run setup:lan:\n' >&2
  printf '  .env.local\n  worker/.dev.vars\n  agent/.env\n' >&2
  exit 1
fi

AGENT_TOKEN="$(openssl rand -hex 32)"
DASHBOARD_TOKEN="$(openssl rand -hex 32)"
DEVICE_ID="ubuntu-main"

mkdir -p "$ROOT/worker" "$ROOT/agent"
cat > "$ROOT/worker/.dev.vars" <<EOF2
AGENT_TOKEN=$AGENT_TOKEN
DASHBOARD_TOKEN=$DASHBOARD_TOKEN
ALLOW_LOCAL_DASHBOARD_AUTH=true
EOF2

cat > "$ROOT/.env.local" <<EOF2
NEXT_PUBLIC_BRIDGE_WS_URL=ws://localhost:8787
NEXT_PUBLIC_BRIDGE_DEVICE_ID=$DEVICE_ID
NEXT_PUBLIC_BRIDGE_DASHBOARD_TOKEN=$DASHBOARD_TOKEN
EOF2

cat > "$ROOT/agent/.env" <<EOF2
NEXBRIDGE_WS_URL=ws://127.0.0.1:8787
NEXBRIDGE_DEVICE_ID=$DEVICE_ID
NEXBRIDGE_AGENT_TOKEN=$AGENT_TOKEN
NEXBRIDGE_EXECUTION_MODE=development
EOF2

chmod 600 "$ROOT/.env.local" "$ROOT/worker/.dev.vars" "$ROOT/agent/.env"
printf '[NexBridge] Konfigurasi lokal berhasil dibuat.\n'
printf '[NexBridge] Token dibuat otomatis dan tidak ditampilkan.\n'
printf '[NexBridge] Direktori agent dibatasi ke ~/Downloads.\n'
printf '[NexBridge] Berikutnya jalankan: npm run start:lan\n'
