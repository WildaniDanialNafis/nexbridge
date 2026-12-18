# NexBridge v0.3.4 — Physical LAN Detection & Bash Command Workspace

NexBridge menghubungkan dashboard web pada HP/desktop dengan Python Agent di laptop Ubuntu. Dashboard mengelola proyek lokal di `~/Downloads`, package scripts, proses development, repository Git, dan Bash command blocks yang ditempel langsung dari HP.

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
- **Bash Paste Console:** paste satu blok perintah lengkap; mendukung multi-line, `&&`, `||`, `;`, pipe, redirect, `cd`, variable, command substitution, loop, conditional, dan heredoc. Development mode memakai challenge approval di terminal Agent; production mode meminta owner approval melalui Broker.
- **Process output:** package-script process memakai log polling dan dapat dihentikan/dijalankan ulang melalui Executor. One-shot terminal/Bash production mengirim output setelah command selesai dan tidak dapat dihentikan saat berjalan.
- **Paste convenience:** editor mendukung Ctrl+Enter/Cmd+Enter dan normalisasi Markdown fences serta prompt terminal umum.

## Contoh Command Console (development mode)

Pilih `birthday-card`, lalu tempel satu blok seperti ini:

```bash
cd ~/Downloads/birthday-card && git pull --ff-only
npm install
npm run build && npm run lint
npm run dev
```

Contoh ini untuk development mode: seluruh blok dikirim sebagai satu Bash script dan dijalankan berurutan sesuai operator/newline. Pada production mode, Bash Paste adalah one-shot maksimal 120 detik; output baru dikirim setelah selesai dan proses tidak dapat dihentikan. Untuk production, gunakan Git Manager untuk mutasi Git dan Process Manager/terminal package script untuk proses panjang seperti `npm run dev`.

## Batasan eksekusi

Development mode menjalankan Bash non-interaktif (`bash -c`) di systemd user-scope sandbox; production mode menjalankan Bash melalui Broker/Executor one-shot dengan batas 120 detik dan output 48 KiB. Keduanya menutup stdin dan bukan terminal PTY interaktif. Prompt password, `sudo` interaktif, editor terminal seperti `vim`, dan TUI yang menunggu input belum didukung.

## Keamanan — baca sebelum menggunakan

- Rilis ini ditujukan untuk satu pengguna pada Wi-Fi pribadi tepercaya. Jangan mengekspos port 3001/8787 ke internet.
- Mode LAN lokal memakai bearer token di browser dan HTTP/`ws://` tanpa TLS. Mode produksi Access tidak mengirim Dashboard bearer token di WebSocket URL; browser memakai cookie Access pada hostname relay.
- Agent menemukan proyek satu tingkat di bawah `~/Downloads`; proyek harus berupa folder non-symlink dengan `package.json` reguler.
- Managed commands pada development mode dijalankan di systemd user-scope sandbox. Production memiliki Broker/Executor entrypoints, persistent grant replay storage, dan template systemd dengan UID terpisah serta sandbox command scope; semua itu masih template kode, belum dipasang atau diverifikasi di Ubuntu. Immutable snapshots, ACL/project-grant provisioning, multi-UID host tests, dan independent review belum selesai. Production tetap NO-GO.
- Jalankan hanya command dan repository yang kamu percaya. Periksa isi script sebelum menyetujui di dashboard maupun terminal Agent.
- Git development mode menggunakan konfigurasi/credential helper lokal Ubuntu. Production Executor menonaktifkan Git hooks, fsmonitor, system config, dan credential helper; secure remote credential provisioning belum tersedia, sehingga authenticated fetch/push dapat gagal.
- Proses dan output yang disimpan Agent bersifat sementara dan hilang saat Agent restart.
- Verifikasi identitas Cloudflare Access dan pengikatan email operator ke setiap perintah tersedia di relay Worker, tetapi hanya aktif jika Access dikonfigurasi dan `REQUIRE_ACCESS_IDENTITY=true`. Agent memerlukan Service Token Cloudflare Access untuk mode ini. Mode Access membatasi perintah dashboard hingga 10 per menit per operator (limit Cloudflare bersifat perkiraan per lokasi).
- Dashboard/relay rate limiting dan remote audit retention sudah tersedia, tetapi batas Cloudflare bersifat approximate dan audit belum cryptographically immutable. Template service Agent/Executor dengan UID terpisah dan sandbox command scope sudah ada, tetapi belum dipasang atau diuji di Ubuntu. Immutable snapshot, project grant/revoke, host adversarial tests, dan independent review masih wajib; production tetap NO-GO.

## QA

```bash
npm run qa:local
```

QA mencakup dependency preflight, ESLint, Next.js production build/TypeScript, bridge tests, Worker/TOML syntax checks, dan Python Agent tests.
