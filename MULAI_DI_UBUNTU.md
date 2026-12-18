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
- Pada LAN development mode, Fetch/Pull/Push/Stage/Commit/Switch meminta konfirmasi dan memakai konfigurasi Git Ubuntu.
- Pada hardened Broker/Executor mode, Git fetch/pull/push dan stage/commit/checkout sengaja dinonaktifkan. Remote egress dan workspace export/apply belum tersedia; jangan menganggap operasi Git mutasi akan tersimpan.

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

**Sandbox dan batasannya:** LAN development mode saat ini memakai `systemd-run --user --scope` dan masih memiliki network untuk Git/package manager/dev server. Itu bukan batas keamanan produksi dan proses masih dapat membaca file yang bisa dibaca akun Ubuntu.

Hardened Broker/Executor mode (engineering preview) menggunakan full-project SHA-256 snapshot, workspace terpisah, Landlock ABI 6+, seccomp, `PrivateNetwork=yes`, source project read-only, dan fail-closed jika sandbox tidak dapat ditegakkan. Workspace bersifat sementara; perubahan tidak otomatis ditulis ke folder proyek asli. Perintah yang membutuhkan socket/network, termasuk dev server, belum didukung pada mode ini. Jangan menyamakan kedua mode atau mengaktifkan runtime preview sebelum validasi host Ubuntu selesai.

Bash tetap non-interaktif, bukan terminal PTY penuh. stdin command ditutup; prompt password, `sudo` interaktif, `vim`, dan aplikasi TUI belum didukung. Jangan jalankan script yang tidak kamu pahami.

## Isolated runtime skeleton (engineering preview — do not install yet)

The repository contains explicit Broker/Executor entrypoints and hardened systemd templates:

- `python -m nexbridge_agent.executor_main --env-file /etc/nexbridge/runtime.env`
- `python -m nexbridge_agent.broker_main --env-file /etc/nexbridge/runtime.env`
- `packaging/systemd/nexbridge-executor.service`
- `packaging/systemd/nexbridge-agent.service`
- `scripts/run-broker-console.sh`

Three different non-root UIDs are required (Agent, Broker, Executor). Runtime config is root-owned mode 0640. The Ed25519 private signing key is Broker-owned mode 0400; Executor receives only a root-owned public key mode 0644. Agent must not belong to the Broker/Executor shared group. Agent may traverse project directories and read `package.json`; Broker and Executor require read access to every granted project entry to compute and verify the full snapshot digest. All source project directories and files must be read-only to all three service identities.

PR #26 adds the following execution boundary:

- Broker computes a versioned full-project SHA-256 before owner approval and displays it in the prompt. The digest is included in the signed v2 grant.
- Executor independently copies and verifies the exact bytes after grant consumption. Symlink escapes, special files, path races, changed entries, and size/depth/count limit violations fail closed.
- Each command gets an immutable content-addressed snapshot and a separate writable workspace. No workspace changes are automatically written back to the source project. One-shot workspaces are deleted after completion; managed workspaces are deleted after process exit/stop.
- All one-shot and managed user commands use the same Landlock launcher. It requires Landlock ABI 6+, scopes signals and abstract Unix sockets, and applies an inherited seccomp filter. The Executor unit has private networking, AF_UNIX-only sockets, namespace restrictions, read-only project paths, and private snapshot/workspace state directories.
- Git fetch/pull/push and stage/commit/checkout are disabled until destination-bound egress/credentials and an explicit owner-approved workspace export/apply flow exist. User commands cannot create sockets or use network/IPC; dev servers that require listening sockets are not supported in this hardened mode.
- The fixed abstract Broker/Executor socket names still allow pre-bind denial-of-service. Peer UID checks prevent spoofing but do not solve availability attacks.

**This is not an installer or a production deployment procedure. Do not copy/enable the unit templates or create service accounts yet.** There is no automated root-owned application installation, user/group provisioning, project ACL grant/revoke workflow, Ed25519 key generation/rotation, or environment-file installation. The interactive Broker must stay attached to the owner's controlling terminal; it is intentionally not a detached systemd service. Start Executor before Broker. Executor generates a fresh in-memory 256-bit instance ID at each start; restart the foreground Broker after every Executor restart.

CI and Linux integration tests are not proof of real host isolation. Production remains **NO-GO** pending root provisioning, fixed-socket pre-bind mitigation, adversarial multi-UID Ubuntu/kernel/systemd validation, audit/key lifecycle, metadata-isolation decision, safe Git egress/export, dependency advisory remediation, and independent security review. See `docs/OWNER-APPROVAL-BROKER-IPC.md` for the full blocker list.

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

Rilis LAN development tetap hanya untuk jaringan pribadi tepercaya. Hardened Broker/Executor runtime masih engineering preview dan production NO-GO: host provisioning, UID/ACL, IPC pre-bind mitigation, adversarial Ubuntu tests, tamper-evident audit/key lifecycle, Git egress/export, dan independent review belum selesai. Jangan gunakan port forwarding atau public tunnel.
