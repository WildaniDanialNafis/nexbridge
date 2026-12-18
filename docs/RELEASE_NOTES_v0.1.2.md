# NexBridge v0.1.2 — LAN Runtime Fix

## Root-cause clarification

v0.1.1 mengharuskan tiga proses dijalankan di terminal terpisah dan tetap aktif bersamaan. Log yang hanya menunjukkan satu `GET /ws/ubuntu-main 101` membuktikan hanya satu koneksi WebSocket yang berhasil dibuat pada saat log tersebut diambil; satu handshake biasanya milik Agent atau dashboard, bukan keduanya. Jika proses dihentikan dengan `Ctrl+C`, koneksi akan ditutup dan dashboard tidak dapat memuat daftar folder.

## Changes

- Added `scripts/start-lan.sh` and `npm run start:lan` to start Worker, Agent, and Next.js concurrently, validate credentials/Device ID, wait for readiness, print the mobile URL, and stream all logs.
- Added LAN IP to Next.js `allowedDevOrigins`, addressing the Next.js 16 development-resource cross-origin warning seen when opening from a phone.
- Rewrote local dashboard relay URL to `ws://localhost:8787` before startup; browser code resolves it to the hostname used to open the page.
- Changed Python QA runner to use `agent/.venv`, fixing system-Python `ModuleNotFoundError: websockets`.
- Kept the product scope unchanged: list and create folders only under `~/Downloads`.

## QA scope

Lint, Next.js production build, JavaScript unit tests, and Python unit tests are run in the release QA command. Actual device-to-device browser testing still requires the user's laptop and phone on the same LAN.
