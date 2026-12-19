# NexBridge v0.3.4 — Physical LAN Detection & Bash Command Workspace

NexBridge menghubungkan dashboard web pada HP/desktop dengan Python Agent di laptop Ubuntu. Dashboard mengelola proyek lokal di `~/Downloads`, package scripts, proses development, repository Git, dan Bash command blocks yang ditempel langsung dari HP.

## Personal Cloud mode (Cloudflare Dashboard + local Ubuntu Agent)

The Personal architecture hosts the Dashboard and WebSocket relay on Cloudflare while the Python Agent, project files, Git credentials, and command execution remain on your Ubuntu computer. The Agent connects outbound over WSS; do not expose local ports 3001 or 8787 to the internet.

After configuring the Cloudflare Access applications and the owner-only `agent/.env` for the remote relay, start only the local Agent:

```bash
npm run start:agent:remote
```

This command requires a WSS relay URL, the Agent bearer token, a Cloudflare Access Agent Service Token, and `NEXBRIDGE_ACCESS_REQUIRED=true`. It does not start the local Worker or Dashboard, and it does not enable the unsandboxed development mode. Keep the terminal open for local command approvals.

Architecture and setup: [docs/PERSONAL_CLOUD_ARCHITECTURE.md](docs/PERSONAL_CLOUD_ARCHITECTURE.md).

The production deployment workflow remains fail-closed until the remote-access security checklist is independently verified. A successful Cloudflare deployment alone does not make local command execution production-safe.

## Dashboard-only troubleshooting mode

If the Ubuntu host cannot start the Agent sandbox, you can still inspect the dashboard without starting the Agent:

```bash
npm run start:lan:dashboard
```

This starts only the local Worker relay and Next.js dashboard. It deliberately does not start the Python Agent; the dashboard must show **Agent Offline**. The relay rejects dashboard operations with an explicit Agent Offline error while no Agent is connected; requests are not queued or forwarded. This is a diagnostic/UI fallback, not a fix for the sandbox failure and not a security boundary for an Agent that is running elsewhere. Stop it with Ctrl+C. The normal `npm run start:lan` remains fail-closed and unchanged.

## Quick start

```bash
npm install
npm run setup:lan
npm run qa:local
npm run start:lan
```

Tunggu `npm install` sampai selesai. Jika npm meminta persetujuan install scripts, periksa daftar lalu setujui paket tooling yang dikenal dan memang dipakai proyek, seperti `esbuild` dan `workerd`. Jangan membiarkan instalasi terhenti sebelum menjalankan QA.

Buka URL LAN yang dicetak launcher dari HP dan laptop pada Wi-Fi yang sama. Biarkan terminal launcher tetap berjalan.

Panduan lengkap: [`MULAI_DI_UBUNTU.md`](MULAI_DI_UBUNTU.md).

## Fitur v0.3.4

- Dashboard melakukan status handshake eksplisit dan polling status Agent setiap 3 detik selama WebSocket aktif (dan melanjutkan polling saat Agent offline).
- Worker dapat mengganti sesi Agent lama yang stale, tanpa meninggalkan dashboard dalam keadaan offline.
- Mode produksi dapat mewajibkan hostname-based Cloudflare Access untuk relay, memvalidasi email operator terhadap allowlist, dan mencatat identitas tersebut pada perintah yang diteruskan ke Agent.
- Log Worker mencatat role/device ketika autentikasi WebSocket ditolak (tanpa mencatat token).
- Launcher mendeteksi IPv4 LAN dari interface fisik Wi-Fi/Ethernet, bukan hanya source route default yang bisa menunjuk ke VPN/Docker/bridge.
- Semua IPv4 LAN fisik aktif ditambahkan ke `allowedDevOrigins`; launcher mencetak URL untuk setiap alamat yang terdeteksi.
- `NEXBRIDGE_LAN_IP_OVERRIDE` tersedia untuk memilih alamat LAN tertentu secara eksplisit.
- Launcher membersihkan cache `.next` sebelum menjalankan dashboard agar variabel `NEXT_PUBLIC_*` terbaru selalu dikompilasi.

- **Project Manager:** mendeteksi folder langsung di bawah `~/Downloads` yang memiliki `package.json`.
- **Script Explorer:** mendeteksi framework, package manager npm/pnpm/Yarn/Bun, dependency state, dan package scripts.
- **Process Manager:** start, stop, restart, PID, exit code, dan output realtime untuk package scripts serta Bash script.
- **Git Manager:** branch/upstream, ahead/behind, staged/modified/untracked files, remotes, recent commits, fetch, pull, stage all, commit, push, dan switch branch.
- **Bash Paste Console:** paste satu blok perintah lengkap; mendukung multi-line, `&&`, `||`, `;`, pipe, redirect, `cd`, variable, command substitution, loop, conditional, dan heredoc. Setiap eksekusi membutuhkan challenge approval di terminal Agent.
- **Process output:** stdout/stderr Bash script dikirim realtime; proses panjang seperti `npm run dev` bisa dihentikan atau dijalankan ulang.
- **Paste convenience:** editor mendukung Ctrl+Enter/Cmd+Enter dan normalisasi Markdown fences serta prompt terminal umum.

## Contoh Command Console

Pilih `birthday-card`, lalu tempel satu blok seperti ini:

```bash
cd ~/Downloads/birthday-card && git pull --ff-only
npm install
npm run build && npm run lint
npm run dev
```

Seluruh blok dikirim sebagai satu Bash script. Bash menjalankan perintah secara berurutan sesuai operator dan newline yang kamu tulis. `npm run dev` akan tetap berjalan sebagai managed process sehingga log tampil realtime dan proses bisa dihentikan.

## Batasan eksekusi

Command Console v0.3.4 menjalankan Bash non-interaktif (`bash -c`) dengan stdin tertutup. Ini cocok untuk command block development yang dipaste, tetapi belum merupakan terminal PTY interaktif. Prompt password, `sudo` interaktif, editor terminal seperti `vim`, dan TUI yang menunggu input belum didukung.

## Keamanan — baca sebelum menggunakan

- Rilis ini ditujukan untuk satu pengguna pada Wi-Fi pribadi tepercaya. Jangan mengekspos port 3001/8787 ke internet.
- Mode LAN lokal memakai bearer token di browser dan HTTP/`ws://` tanpa TLS. Mode produksi Access tidak mengirim Dashboard bearer token di WebSocket URL; browser memakai cookie Access pada hostname relay.
- Agent menemukan proyek satu tingkat di bawah `~/Downloads`; proyek harus berupa folder non-symlink dengan `package.json` reguler.
- Managed commands dijalankan sebagai transient systemd user service sandbox: hanya proyek terpilih dan cache NexBridge yang writable, dengan NoNewPrivileges dan private user namespace. Proses tetap memakai UID Ubuntu yang sama, masih dapat membaca file yang dapat dibaca akun tersebut, dan tetap memiliki akses jaringan. Ini bukan pengganti dedicated unprivileged Agent account atau container/VM terisolasi.
- Jalankan hanya command dan repository yang kamu percaya. Periksa isi script sebelum menyetujui di dashboard maupun terminal Agent.
- Git menggunakan konfigurasi, credential helper, dan SSH agent milik Ubuntu. Siapkan kredensial dari terminal laptop terlebih dahulu.
- Proses dan output yang disimpan Agent bersifat sementara dan hilang saat Agent restart.
- Verifikasi identitas Cloudflare Access dan pengikatan email operator ke setiap perintah tersedia di relay Worker, tetapi hanya aktif jika Access dikonfigurasi dan `REQUIRE_ACCESS_IDENTITY=true`. Agent memerlukan Service Token Cloudflare Access untuk mode ini. Mode Access membatasi perintah dashboard hingga 10 per menit per operator (limit Cloudflare bersifat perkiraan per lokasi).
- Dashboard HTTP rate limiting, remote tamper-resistant audit, dan dedicated unprivileged Agent account/container masih belum tersedia. Managed commands memakai transient systemd user service sandbox dengan filesystem read-only di luar proyek/cache, NoNewPrivileges, dan private user namespace; local TTY approval tetap diwajibkan.

## QA

```bash
npm run qa:local
```

QA mencakup dependency preflight, ESLint, Next.js production build/TypeScript, bridge tests, Worker/TOML syntax checks, dan Python Agent tests.
