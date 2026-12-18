# Panduan Memulai NexBridge v0.3.4 di Ubuntu

## 1. Prasyarat

- Ubuntu dengan terminal dan systemd user manager aktif (umumnya tersedia pada desktop Ubuntu).
- Node.js 20.9 atau lebih baru dan npm.
- Python 3.11 atau lebih baru.
- Git, `python3-venv`, `python3-pip`, `curl`, `iproute2`, `openssl`, dan `systemd` (`systemd-run`).
- HP dan laptop berada pada Wi-Fi yang sama untuk pengujian LAN.

Pasang komponen Ubuntu yang diperlukan:

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip curl iproute2 openssl systemd
```

Periksa versi:

```bash
node --version
npm --version
python3 --version
git --version
```

## 2. Ekstrak full archive

Letakkan `nexbridge-v0.3.4-full.tar.xz` di `~/Downloads`, lalu jalankan:

```bash
cd ~/Downloads
mkdir -p ~/nexbridge-backups
if [ -d nexbridge ]; then
  mv nexbridge ~/nexbridge-backups/nexbridge-v0.3.3-$(date +%Y%m%d-%H%M%S)
fi
tar -xJf nexbridge-v0.3.4-full.tar.xz
cd ~/Downloads/nexbridge
```

Jangan hapus backup sampai versi baru lolos pengujian manual.

## 3. Install dan setup

```bash
npm install
```

Tunggu sampai selesai dan prompt terminal kembali. Jangan menekan `Ctrl+C` saat proses berjalan. Jika npm menampilkan install scripts yang belum disetujui, periksa nama paketnya. Untuk dependency tooling yang memang digunakan proyek:

```bash
npm install-scripts ls
npm install-scripts approve esbuild
npm install-scripts approve workerd
```

Setelah instalasi selesai, buat token/config lokal:

```bash
npm run setup:lan
```

Setup membuat token acak dan file konfigurasi owner-only. Jangan commit atau membagikan `.env.local`, `worker/.dev.vars`, atau `agent/.env`.

## 4. QA

```bash
npm run qa:local
```

QA menjalankan dependency preflight, ESLint, Next.js production build/TypeScript, bridge tests, Worker JavaScript/TOML checks, dan Python Agent unit tests. Unit tests Agent tidak perlu mengunduh package WebSocket; Agent runtime tetap memasang dependency tersebut melalui virtual environment saat dijalankan.

## 5. Jalankan semua service

```bash
npm run start:lan
```

Satu launcher menjalankan Cloudflare Worker/Durable Object relay (`8787`), Python Agent, dan Next.js Dashboard (`3001`). Buka URL LAN yang dicetak dari HP di Wi-Fi yang sama. Biarkan terminal launcher tetap berjalan.

### Memilih IP LAN secara manual (opsional)

Launcher sekarang mendahulukan alamat IPv4 interface fisik Wi-Fi/Ethernet dan mengabaikan interface virtual umum seperti Docker, VPN, dan bridge. Jika laptop memiliki beberapa jaringan aktif, semua alamat fisik yang terdeteksi akan dicetak. Pilih alamat yang satu jaringan dengan HP.

Untuk memaksa salah satu alamat yang terdeteksi:

```bash
NEXBRIDGE_LAN_IP_OVERRIDE=192.168.18.248 npm run start:lan
```

Ganti alamat contoh dengan IPv4 Wi-Fi/Ethernet laptop yang benar-benar dapat dijangkau HP. Override hanya diterima bila alamat tersebut terdeteksi aktif pada laptop.

## 6. Project Manager dan Git Manager

- Proyek harus berada langsung di `~/Downloads` dan memiliki `package.json` reguler.
- Dari kartu proyek, pilih Git Manager untuk memeriksa branch, upstream, remote, dan perubahan.
- Fetch/Pull/Push/Stage/Commit/Switch meminta konfirmasi.
- Git memakai SSH agent, credential helper, dan config milik Ubuntu. Siapkan autentikasi di terminal laptop terlebih dahulu.

## 7. Bash Paste Console

Pilih proyek, buka **Command Console**, lalu tempel seluruh blok command ke editor. Contoh:

```bash
cd ~/Downloads/birthday-card && git pull --ff-only
npm install
npm run build && npm run lint
npm run dev
```

Tekan **Run Bash script** atau Ctrl+Enter/Cmd+Enter. NexBridge menampilkan isi script untuk konfirmasi. Setelah disetujui di dashboard, terminal laptop akan menampilkan ringkasan perintah dan challenge sekali pakai. Periksa seluruh isi perintah, lalu ketik tepat `APPROVE <kode>` pada prompt terminal untuk melanjutkan. Tanpa terminal interaktif atau jika challenge salah, Agent menolak operasi. Setelah persetujuan lokal diterima, Agent menjalankan seluruh blok sebagai satu proses Bash dan mengirim stdout/stderr secara realtime. Proses panjang seperti development server tetap berjalan sebagai managed process dan dapat di-Stop atau Restart.

Boleh menggunakan multi-line, `&&`, `||`, `;`, pipe, redirect, `cd`, variable, command substitution, loop, conditional, serta heredoc. Markdown fences dan prompt terminal umum seperti `nafis@laptop:~/Downloads$` akan dibersihkan jika ditempel bersama code block.

**Sandbox dan batasannya:** managed command dijalankan dengan `systemd-run --user --scope`, `PrivateUsers=yes`, `NoNewPrivileges=yes`, `ProtectSystem=strict`, serta akses tulis hanya ke proyek terpilih dan cache NexBridge. Saat Agent mulai, preflight mencoba menulis ke folder proyek dan cache (harus berhasil), lalu mencoba menulis ke lokasi lain di home (harus ditolak). Pastikan kernel/user systemd manager mendukung user namespace. Jika sandbox tidak dapat diaktifkan atau preflight tidak membuktikan pembatasan filesystem, Agent tidak akan tersambung dan eksekusi gagal tertutup. Network tetap tersedia agar Git/package manager/dev server berfungsi; proses masih dapat membaca file yang bisa dibaca akun Ubuntu. Ini belum setara dengan dedicated unprivileged Agent account atau container/VM terisolasi.

Bash tetap non-interaktif, bukan terminal PTY penuh. stdin command ditutup; prompt password, `sudo` interaktif, `vim`, dan aplikasi TUI belum didukung. Jangan jalankan script yang tidak kamu pahami.

## Isolated runtime skeleton (engineering preview — do not install yet)

The repository now contains explicit Broker/Executor entrypoints and hardened Agent/Executor systemd templates:

- `python -m nexbridge_agent.executor_main --env-file /etc/nexbridge/runtime.env`
- `python -m nexbridge_agent.broker_main --env-file /etc/nexbridge/runtime.env`
- `packaging/systemd/nexbridge-executor.service`
- `packaging/systemd/nexbridge-agent.service`
- `scripts/run-broker-console.sh`

The runtime requires three different non-root UIDs (Agent, Broker, Executor). Runtime config is root-owned and shared-group-readable mode 0640. The Ed25519 private signing key is owned by the Broker UID and mode 0400; the Executor receives only a root-owned public key mode 0644, so package-script children cannot forge grants. Agent must not belong to the Broker/Executor config group. Agent and Broker need project traversal plus read access to `package.json`; Executor needs read/write access to the configured project tree. The Agent and Executor templates apply separate systemd filesystem restrictions. **Important:** all granted projects currently share one Executor UID and the Executor unit can access the entire configured project root. A script in one project could access other granted projects; there is not yet per-project OS isolation.

**This is not an installer or a production deployment procedure. Do not copy/enable the unit templates or create service accounts yet.** There is no automated root-owned application installation, user/group provisioning, project ACL grant/revoke workflow, Ed25519 key generation/rotation, or environment-file installation. The interactive Broker must stay attached to the owner's controlling terminal; it is intentionally not a detached systemd service. Start Executor before Broker. Executor generates a fresh in-memory 256-bit instance ID at each start and returns it over an authenticated Broker-UID handshake; restart the foreground Broker after every Executor restart. Broker-to-Executor IPC uses `/run/nexbridge/executor.sock` inside a systemd-managed 0750 directory owned by the Executor UID and shared Broker/Executor GID; its socket is 0660 and Broker verifies filesystem metadata plus the exact Executor peer UID. Broker-to-Agent IPC still uses a fixed abstract socket, so an unprivileged local user may pre-bind that endpoint and cause denial of service, although peer UID checks prevent spoofing. These assumptions still require adversarial multi-UID tests on a real Ubuntu host. Immutable project snapshots and TOCTOU closure are also incomplete. Production remains **NO-GO**.

## Remote Access mode (advanced; production deployment remains blocked)

NexBridge now has an optional Cloudflare Access identity mode in the relay Worker. It is not enabled by the LAN launcher and does not make the prototype production-ready by itself.

1. Create a hostname-based Cloudflare Access application for the dashboard hostname. Add an Allow policy restricted to your exact identity and require MFA.
2. Create a separate hostname-based Access application for the relay hostname. Add an Allow policy for your browser identity and a Service Auth policy for a dedicated Agent Service Token. Set GitHub Environment variable `NEXBRIDGE_ACCESS_AGENT_SERVICE_TOKEN_ID` to that token's exact Client ID. The relay Worker accepts the Agent role only from that exact service token, not from a human Access session or another service token. Do not use Worker-level Access policies for WebSocket endpoints.
3. Set the GitHub `production` Environment variables `NEXBRIDGE_DASHBOARD_HOSTNAME`, `NEXBRIDGE_DASHBOARD_ACCESS_READY`, `NEXBRIDGE_RELAY_HOSTNAME`, `NEXBRIDGE_RELAY_ACCESS_READY`, and `NEXBRIDGE_ACCESS_ALLOWED_EMAILS` only after the hostname applications and policies have been tested. Keep `NEXBRIDGE_REMOTE_ACCESS_SECURITY_READY` unset until every item in `docs/CLOUDFLARE_DEPLOYMENT.md` is complete.
4. Create a Cloudflare Access Service Token for the relay's Service Auth policy. On the Ubuntu laptop, edit the owner-only `agent/.env` and set:

```dotenv
NEXBRIDGE_ACCESS_REQUIRED=true
NEXBRIDGE_ACCESS_CLIENT_ID=your-service-token-client-id
NEXBRIDGE_ACCESS_CLIENT_SECRET=your-service-token-client-secret
```

Keep the existing `NEXBRIDGE_AGENT_TOKEN` and `NEXBRIDGE_WS_URL=wss://...` values. Never commit or paste the Service Token into chat.
5. In the same browser you use for the dashboard, open the relay hostname once and complete its Access login. Then open the dashboard hostname and complete its Access login. The browser's relay-host cookie is used for its WebSocket connection.
6. The relay validates the Access email against the configured allowlist and stamps that identity onto each command. The Ubuntu Agent records the email and shows it in the local approval prompt. You must still inspect the command and type its one-time approval challenge on the laptop.

**Important:** do not enable public deployment yet. Dedicated Agent isolation, dashboard HTTP rate limiting, remote tamper-resistant audit, and independent end-to-end security verification remain outstanding. The GitHub production workflow intentionally blocks deployment until the full checklist is satisfied.

## 8. Troubleshooting

- **Project tidak terdeteksi:** folder harus berada langsung di `~/Downloads` dan berisi `package.json` reguler.
- **Git gagal autentikasi:** pastikan SSH agent/credential helper Git berfungsi dari terminal Ubuntu biasa.
- **Bash command gagal:** periksa log dan exit code; pastikan command tersedia di PATH Agent. Perintah yang meminta input interaktif tidak didukung.
- **Proses tidak muncul:** periksa tab Processes dan log pada `.local-logs/`.
- **Dashboard terus Connecting:** gunakan URL IP Wi-Fi/Ethernet yang dicetak launcher, bukan IP Docker/VPN/bridge. Log Worker harus mencatat `WebSocket accepted` untuk `role=agent` dan `role=dashboard`. Jika HP membuka IP LAN kedua, launcher sekarang mengizinkan semua IPv4 fisik aktif melalui `allowedDevOrigins`. Jika perlu, jalankan dengan `NEXBRIDGE_LAN_IP_OVERRIDE=<IP-WIFI> npm run start:lan`. Jika Worker mencatat `authentication rejected`, periksa token konfigurasi lokal.
- **Port bentrok:** periksa `ss -lntp | grep -E ':(3001|8787)\\b'` dan hentikan instance lama.

## 9. Batas keamanan

Rilis ini hanya untuk LAN pribadi tepercaya. Jangan gunakan port forwarding atau public tunnel. Persetujuan lokal dan systemd sandbox mengurangi risiko, tetapi belum menyediakan verified remote identity, dedicated Agent UID, pembatasan jaringan, atau audit jarak jauh yang tahan manipulasi. Akses internet publik tetap diblokir sampai kontrol tersebut dilengkapi dan diverifikasi.
